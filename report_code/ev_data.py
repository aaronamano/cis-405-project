"""
EV charging route planner: real-data pipeline (Michigan).

Turns the two datasets into an Instance that ev_algorithms can solve:

    data/mi_stations.csv     public charging stations (NREL / AFDC)
    data/mi_roads.graphml    Michigan road graph from OpenStreetMap (OSMnx)

Steps for one trip
------------------
1. Clean the stations: keep open stations ("E") with a connector a
   CCS-equipped car can use, and give each one a charging power.
2. Snap the start, the destination and every station to its nearest
   road-graph node (haversine distance, done with numpy).
3. Find the fastest start->destination route and keep only stations within
   a corridor of that route (default 5 miles). This keeps n small.
4. Run Dijkstra (weight = travel_time) from the start and from every
   candidate charger to get t[i][j] (hours) and d[i][j] (miles).
5. Order the chargers by drive time from the start and build the Instance.

Only steps that draw maps need osmnx; everything else uses networkx,
numpy and pandas, so the module also works on a small test graph.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import networkx as nx
import numpy as np
import pandas as pd

from ev_algorithms import Instance, Plan

INF = float("inf")
EARTH_RADIUS_MI = 3958.8
METERS_PER_MILE = 1609.344

DC_FAST_KW = 150.0      # assumed power at a DC fast (CCS) station
LEVEL2_KW = 7.2         # assumed power at a Level 2 (J1772) station

# Trip endpoints used in the report (latitude, longitude).
CITIES = {
    "Dearborn": (42.3223, -83.1763),
    "Grand Rapids": (42.9634, -85.6681),
    "Traverse City": (44.7631, -85.6206),
    "Marquette": (46.5436, -87.3954),
}


@dataclass
class Vehicle:
    """Vehicle parameters (energies in kWh)."""
    name: str = "Mid-size EV (75 kWh)"
    capacity: float = 75.0          # usable battery, kWh
    consumption: float = 0.30       # kWh per mile (about 250 miles of range)
    start_fraction: float = 0.90    # leave home at 90 %
    reserve_fraction: float = 0.10  # never arrive below 10 %
    delta: float = 1.0              # battery step for the DP, kWh
    stop_overhead_min: float = 10.0 # minutes lost per charging stop (exit, park, plug in)

    @property
    def start_charge(self) -> float:
        return self.capacity * self.start_fraction

    @property
    def reserve(self) -> float:
        return self.capacity * self.reserve_fraction


# ---------------------------------------------------------------------------
# 1. Stations
# ---------------------------------------------------------------------------

def load_stations(path: str = "data/mi_stations.csv") -> pd.DataFrame:
    """Read the AFDC export and keep stations a CCS car can actually use.

    Returns columns: name, network, lat, lon, kind ("DC fast"/"Level 2"), power_kw.
    A station with a CCS (J1772COMBO) plug counts as DC fast; otherwise a
    J1772 plug counts as Level 2. Tesla-only and planned/temporarily closed
    stations are dropped.
    """
    df = pd.read_csv(path, low_memory=False)
    df = df[df["Status Code"] == "E"]                      # open now
    if "Access Code" in df:
        df = df[df["Access Code"].str.lower() == "public"]

    plugs = df["EV Connector Types"].fillna("").str.split()
    dc_count = df["EV DC Fast Count"].fillna(0)
    has_ccs = plugs.apply(lambda p: "J1772COMBO" in p) & (dc_count > 0)
    has_j1772 = plugs.apply(lambda p: "J1772" in p)

    out = pd.DataFrame({
        "name": df["Station Name"],
        "network": df["EV Network"].fillna("Unknown"),
        "lat": df["Latitude"],
        "lon": df["Longitude"],
    })
    out["kind"] = np.where(has_ccs, "DC fast", np.where(has_j1772, "Level 2", ""))
    out["power_kw"] = np.where(has_ccs, DC_FAST_KW, np.where(has_j1772, LEVEL2_KW, 0.0))
    out = out[out["power_kw"] > 0].reset_index(drop=True)
    return out


# ---------------------------------------------------------------------------
# 2. Road graph and snapping
# ---------------------------------------------------------------------------

def load_graph(path: str = "data/mi_roads.graphml") -> nx.MultiDiGraph:
    """Load the saved OSMnx graph and keep its largest strongly connected part.

    Keeping only the strongly connected part guarantees every node can reach
    every other node, so t[i][j] is always finite.
    """
    import osmnx as ox
    G = ox.load_graphml(path)
    return largest_strong_component(G)


def largest_strong_component(G: nx.MultiDiGraph) -> nx.MultiDiGraph:
    biggest = max(nx.strongly_connected_components(G), key=len)
    return G.subgraph(biggest).copy()


def haversine_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance in miles. Works on numpy arrays (broadcasting)."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = (np.sin((lat2 - lat1) / 2) ** 2
         + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2)
    return 2 * EARTH_RADIUS_MI * np.arcsin(np.sqrt(a))


class NodeIndex:
    """Nearest-node lookup for a graph whose nodes carry x (lon) and y (lat).

    Brute force with numpy: one vectorized distance computation per query,
    O(V) each. Fast enough for a few hundred queries on a state-sized graph,
    and it avoids the scikit-learn dependency osmnx needs for unprojected graphs.
    """

    def __init__(self, G: nx.MultiDiGraph):
        self.nodes = np.array(list(G.nodes))
        self.lat = np.array([G.nodes[v]["y"] for v in self.nodes], dtype=float)
        self.lon = np.array([G.nodes[v]["x"] for v in self.nodes], dtype=float)

    def nearest(self, lat: float, lon: float) -> tuple:
        """Return (node id, distance in miles) of the closest node."""
        dist = haversine_miles(lat, lon, self.lat, self.lon)
        k = int(np.argmin(dist))
        return self.nodes[k].item(), float(dist[k])


# ---------------------------------------------------------------------------
# 3. Corridor candidates
# ---------------------------------------------------------------------------

def fastest_route(G, source, target) -> list:
    return nx.shortest_path(G, source, target, weight="travel_time")


def corridor_stations(G, stations: pd.DataFrame, route: list, index: NodeIndex,
                      corridor_miles: float = 5.0, max_chargers: int = 80,
                      max_snap_miles: float = 2.0) -> pd.DataFrame:
    """Stations within corridor_miles of the fastest route, snapped to the graph.

    Several stations often snap to the same road node (e.g. a mall with three
    networks); only the most powerful one is kept per node. If more than
    max_chargers remain, DC fast stations are kept first, then the Level 2
    stations closest to the route.
    """
    rlat = np.array([G.nodes[v]["y"] for v in route])
    rlon = np.array([G.nodes[v]["x"] for v in route])
    # thin very long routes so the distance matrix stays small
    step = max(1, len(route) // 1500)
    rlat, rlon = rlat[::step], rlon[::step]

    slat = stations["lat"].to_numpy()[:, None]
    slon = stations["lon"].to_numpy()[:, None]
    off_route = haversine_miles(slat, slon, rlat[None, :], rlon[None, :]).min(axis=1)

    near = stations[off_route <= corridor_miles].copy()
    near["off_route_mi"] = off_route[off_route <= corridor_miles]

    snapped = [index.nearest(la, lo) for la, lo in zip(near["lat"], near["lon"])]
    near["node"] = [s[0] for s in snapped]
    near["snap_mi"] = [s[1] for s in snapped]
    near = near[near["snap_mi"] <= max_snap_miles]

    near = (near.sort_values(["power_kw", "off_route_mi"], ascending=[False, True])
                .drop_duplicates("node"))
    if len(near) > max_chargers:
        near = near.head(max_chargers)       # DC fast first, then closest Level 2
    return near.reset_index(drop=True)


# ---------------------------------------------------------------------------
# 4. Drive times and distances between stops
# ---------------------------------------------------------------------------

def _edge_length(G, u, v) -> float:
    """Length (m) of the u->v edge that has the smallest travel time."""
    best = min(G[u][v].values(), key=lambda e: e.get("travel_time", INF))
    return float(best.get("length", 0.0))


def leg_matrices(G, stop_nodes: list) -> tuple[list[list[float]], list[list[float]]]:
    """t (hours) and d (miles) between every pair of stops, by Dijkstra.

    One Dijkstra run per stop (weight = travel_time). The distance of each
    leg is the length along that fastest path, found by walking the
    predecessor links back from the target. Total cost: O(m (V + E) log V)
    for m stops.
    """
    m = len(stop_nodes)
    t = [[INF] * m for _ in range(m)]
    d = [[INF] * m for _ in range(m)]
    for i, src in enumerate(stop_nodes):
        pred, dist = nx.dijkstra_predecessor_and_distance(G, src, weight="travel_time")
        for j, dst in enumerate(stop_nodes):
            if i == j or dst not in dist:
                continue
            meters, v = 0.0, dst
            while v != src:
                u = pred[v][0]
                meters += _edge_length(G, u, v)
                v = u
            t[i][j] = dist[dst] / 3600.0
            d[i][j] = meters / METERS_PER_MILE
    return t, d


# ---------------------------------------------------------------------------
# 5. One trip -> Instance
# ---------------------------------------------------------------------------

@dataclass
class Trip:
    """Everything about one real trip: the Instance plus how to draw it."""
    name: str
    instance: Instance
    stop_nodes: list            # graph node of every stop, same order as the instance
    chargers: pd.DataFrame      # station rows, same order as stops 1..n
    route: list                 # fastest start->destination route (no charging)
    corridor_miles: float = 5.0 # station corridor width used to build it


def build_trip(G, stations: pd.DataFrame, start: str, end: str,
               vehicle: Vehicle = Vehicle(), index: NodeIndex | None = None,
               corridor_miles: float = 5.0, max_chargers: int = 80,
               max_snap_miles: float = 2.0) -> Trip:
    """Build the planning Instance for a trip between two CITIES."""
    index = index or NodeIndex(G)
    s_node, _ = index.nearest(*CITIES[start])
    e_node, _ = index.nearest(*CITIES[end])
    route = fastest_route(G, s_node, e_node)

    cand = corridor_stations(G, stations, route, index, corridor_miles, max_chargers,
                             max_snap_miles)
    cand = cand[~cand["node"].isin([s_node, e_node])]
    nodes = [s_node] + cand["node"].tolist() + [e_node]
    t, d = leg_matrices(G, nodes)

    # Keep chargers that are strictly between start and destination in drive
    # time, ordered by drive time from the start. Stops then only move forward.
    last = len(nodes) - 1
    keep = [k for k in range(1, last) if t[0][k] < t[0][last]]
    keep.sort(key=lambda k: t[0][k])
    order = [0] + keep + [last]

    t2 = [[t[a][b] for b in order] for a in order]
    d2 = [[d[a][b] for b in order] for a in order]
    chargers = cand.iloc[[k - 1 for k in keep]].reset_index(drop=True)
    names = ([start]
             + [f"{r.name} ({r.kind})" for r in chargers.itertuples()]
             + [end])
    power = [0.0] + chargers["power_kw"].tolist() + [0.0]

    inst = Instance(names, t2, d2, power, vehicle.capacity, vehicle.consumption,
                    vehicle.start_charge, vehicle.reserve, vehicle.delta,
                    vehicle.stop_overhead_min / 60.0)
    return Trip(f"{start} -> {end}", inst, [nodes[k] for k in order], chargers, route,
                corridor_miles)


def build_feasible_trip(G, stations, start, end, vehicle: Vehicle = Vehicle(),
                        index: NodeIndex | None = None,
                        corridors=(5.0, 10.0, 20.0), max_chargers: int = 80, **kw):
    """Build a trip, widening the station corridor until the DP finds a plan.

    Rural stretches (the Upper Peninsula especially) can have long gaps
    between fast chargers right on the route; a wider corridor lets the plan
    detour to a charger a few miles off the highway.
    """
    from ev_algorithms import dp_plan
    index = index or NodeIndex(G)
    for w in corridors:
        trip = build_trip(G, stations, start, end, vehicle, index, w, max_chargers, **kw)
        if dp_plan(trip.instance).feasible:
            return trip
    return trip


# ---------------------------------------------------------------------------
# Maps
# ---------------------------------------------------------------------------

def plan_route_nodes(G, trip: Trip, plan: Plan) -> list[list]:
    """Road-node paths for each leg the plan actually drives."""
    legs = []
    for a, b in zip(plan.path, plan.path[1:]):
        legs.append(nx.shortest_path(G, trip.stop_nodes[a], trip.stop_nodes[b],
                                     weight="travel_time"))
    return legs


def plot_plan(G, trip: Trip, plan: Plan, path: str, title: str = ""):
    """Save a map: the planned legs in color, candidate chargers as dots,
    chosen charging stops as large stars."""
    import matplotlib.pyplot as plt
    import osmnx as ox

    legs = plan_route_nodes(G, trip, plan)
    colors = ["tab:red", "tab:blue", "tab:green", "tab:orange", "tab:purple"]
    route_colors = [colors[k % len(colors)] for k in range(len(legs))]
    if len(legs) == 1:
        fig, ax = ox.plot_graph_route(G, legs[0], route_color=route_colors[0],
                                      route_linewidth=4, node_size=0, edge_color="#bbbbbb",
                                      edge_linewidth=0.4, bgcolor="white", show=False, close=False)
    else:
        fig, ax = ox.plot_graph_routes(G, legs, route_colors=route_colors,
                                       route_linewidths=4, node_size=0, edge_color="#bbbbbb",
                                       edge_linewidth=0.4, bgcolor="white", show=False, close=False)

    ch = trip.chargers
    dc = ch[ch["kind"] == "DC fast"]
    l2 = ch[ch["kind"] == "Level 2"]
    ax.scatter(l2["lon"], l2["lat"], s=10, c="gray", label="Level 2 candidate", zorder=4)
    ax.scatter(dc["lon"], dc["lat"], s=14, c="black", label="DC fast candidate", zorder=4)
    for st in plan.stops:
        row = ch.iloc[st.index - 1]
        ax.scatter([row["lon"]], [row["lat"]], s=220, marker="*", c="gold",
                   edgecolors="black", zorder=5)
    for k in (0, len(trip.stop_nodes) - 1):
        v = trip.stop_nodes[k]
        ax.scatter([G.nodes[v]["x"]], [G.nodes[v]["y"]], s=80, c="red", zorder=6)
    ax.set_title(title or trip.name, color="black")
    ax.legend(loc="lower left", fontsize=8)
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path


def summarize_trips(results: list[dict]) -> pd.DataFrame:
    """Turn a list of per-trip result dicts into a table for the report."""
    return pd.DataFrame(results)

"""Run the four Michigan trips on the major-road graph and again with local streets added."""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "report_code"))

import pandas as pd

import ev_data as D
from ev_algorithms import Instance, bnb_plan, dp_plan, format_plan, greedy_plan
from local_streets import add_local_streets, download_major_roads

GRAPH = os.path.join(HERE, "data", "mi_roads.graphml")
STATIONS = os.path.join(HERE, "..", "report_code", "data", "mi_stations.csv")
RESULTS = os.path.join(HERE, "results", "real_trips_compare.csv")

TRIPS = [("Dearborn", "Grand Rapids"),
         ("Dearborn", "Traverse City"),
         ("Dearborn", "Marquette"),
         ("Grand Rapids", "Marquette")]


def stop_summary(plan):
    stops = [f"{s.name} {s.arrive_kwh:.0f}->{s.depart_kwh:.0f} kWh" for s in plan.stops]
    return "; ".join(stops) or "no stop"


def run_trips(G, stations, graph_name):
    index = D.NodeIndex(G)
    car = D.Vehicle()
    rows, built = [], {}
    for k, (a, b) in enumerate(TRIPS, start=1):
        start = time.perf_counter()
        trip = D.build_feasible_trip(G, stations, a, b, car, index)
        build_s = time.perf_counter() - start
        inst = trip.instance

        start = time.perf_counter()
        greedy = greedy_plan(inst)
        greedy_s = time.perf_counter() - start

        start = time.perf_counter()
        dp = dp_plan(inst)
        dp_s = time.perf_counter() - start

        assert dp.feasible, f"I{k}: no feasible DP plan"
        assert dp.total_hours <= greedy.total_hours + 1e-9, f"I{k}: DP is worse than greedy"

        print(f"=== [{graph_name}] Trip I{k}: {trip.name} ===")
        print(format_plan(inst, greedy, "Greedy"))
        print(format_plan(inst, dp, "Dynamic programming"))
        print()

        built[k] = trip
        rows.append({
            "graph": graph_name,
            "trip": f"I{k}",
            "route": trip.name,
            "start_snap_mi": round(index.nearest(*D.CITIES[a])[1], 2),
            "end_snap_mi": round(index.nearest(*D.CITIES[b])[1], 2),
            "n_chargers": inst.n_stops - 2,
            "corridor_mi": trip.corridor_miles,
            "miles": round(inst.d[0][-1], 1),
            "drive_h": round(inst.t[0][-1], 2),
            "greedy_h": round(greedy.total_hours, 2),
            "greedy_stops": stop_summary(greedy),
            "dp_h": round(dp.total_hours, 2),
            "dp_stops": stop_summary(dp),
            "time_saved_min": round(60 * (greedy.total_hours - dp.total_hours), 1),
            "greedy_ms": round(1000 * greedy_s, 2),
            "dp_ms": round(1000 * dp_s, 1),
            "build_s": round(build_s, 1),
        })
    return rows, built


def bnb_check(trip):
    inst = trip.instance
    dc = [i for i in range(1, inst.n_stops - 1) if inst.power[i] >= D.DC_FAST_KW]
    closest = sorted(dc, key=lambda i: trip.chargers.iloc[i - 1]["off_route_mi"])[:8]
    keep = [0] + sorted(closest) + [inst.n_stops - 1]
    small = Instance([inst.names[i] for i in keep],
                     [[inst.t[a][b] for b in keep] for a in keep],
                     [[inst.d[a][b] for b in keep] for a in keep],
                     [inst.power[i] for i in keep],
                     inst.capacity, inst.consumption, inst.start_charge, inst.reserve,
                     delta=3.0, stop_overhead=inst.stop_overhead)
    dp = dp_plan(small)
    bnb = bnb_plan(small, node_limit=2_000_000)
    assert bnb.complete and abs(dp.total_hours - bnb.total_hours) < 1e-9, "DP and branch-and-bound disagree"
    print(f"Reduced I2: DP = branch-and-bound = {dp.total_hours:.2f} h, {bnb.nodes:,} B&B nodes")


def main():
    if not os.path.exists(GRAPH):
        start = time.perf_counter()
        download_major_roads(GRAPH)
        print(f"Downloaded major roads in {time.perf_counter() - start:.0f} s")
    G = D.load_graph(GRAPH)
    stations = D.load_stations(STATIONS)
    print(f"Major roads: {G.number_of_nodes():,} nodes, {G.number_of_edges():,} edges")

    start = time.perf_counter()
    G_local = add_local_streets(G, D.CITIES.values())
    print(f"With local streets: {G_local.number_of_nodes():,} nodes, {G_local.number_of_edges():,} edges "
          f"({time.perf_counter() - start:.0f} s to download and merge)\n")

    rows = []
    for graph, name in [(G, "major roads"), (G_local, "local streets")]:
        trip_rows, built = run_trips(graph, stations, name)
        bnb_check(built[2])
        rows += trip_rows

    for k, trip in built.items():
        path = os.path.join(HERE, "results", f"map_I{k}.png")
        D.plot_plan(G_local, trip, dp_plan(trip.instance), path, f"I{k}: {trip.name} (DP plan)")

    table = pd.DataFrame(rows)
    table.to_csv(RESULTS, index=False)
    pd.set_option("display.width", 200)
    print(table[["graph", "trip", "start_snap_mi", "end_snap_mi", "n_chargers", "miles",
                 "greedy_h", "dp_h", "time_saved_min", "dp_ms", "build_s"]].to_string(index=False))


if __name__ == "__main__":
    main()

"""Michigan stations and online road routing for the EV algorithms."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
from ev_algorithms import Instance

EARTH_RADIUS_MI = 3958.8
METERS_PER_MILE = 1609.344
DC_FAST_KW = 150.0
LEVEL2_KW = 7.2

class RoutingError(RuntimeError):
    """The routing service could not supply road data."""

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


def load_stations(path: str = "mi_stations.csv") -> pd.DataFrame:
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
    out['lat'] = pd.to_numeric(out['lat'], errors='coerce')
    out['lon'] = pd.to_numeric(out['lon'], errors='coerce')
    out = out[(out['power_kw'] > 0) & out['lat'].between(41, 49) & out['lon'].between(-91, -82)].reset_index(drop=True)
    return out



def haversine_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2-lat1)/2)**2 + np.cos(lat1)*np.cos(lat2)*np.sin((lon2-lon1)/2)**2
    return 2 * EARTH_RADIUS_MI * np.arcsin(np.sqrt(np.clip(a, 0, 1)))

@lru_cache(maxsize=64)
def road_request(service, points, options):
    """Cache bounded OSRM responses in memory; points are (lat, lon)."""
    base = os.environ.get('OSRM_URL', 'https://router.project-osrm.org').rstrip('/')
    coordinates = ';'.join(f'{lon:.6f},{lat:.6f}' for lat, lon in points)
    query = urlencode(dict(options))
    url = f'{base}/{service}/v1/driving/{coordinates}?{query}'
    try:
        with urlopen(Request(url, headers={'User-Agent': 'CIS405-EV-Planner/1.0'}), timeout=45) as response:
            result = json.load(response)
    except (URLError, TimeoutError, OSError, ValueError) as error:
        raise RoutingError('Road routing is unavailable. Check your internet connection or try again later.') from error
    if result.get('code') != 'Ok':
        raise RoutingError('The routing service could not find roads for these locations.')
    return result

def road_route(points):
    result = road_request('route', tuple(points), (('overview', 'full'), ('geometries', 'geojson'), ('continue_straight', 'false')))
    if any(w['distance'] > 2 * METERS_PER_MILE for w in result['waypoints']):
        raise RoutingError('A location is more than two miles from a routable road.')
    return result['routes'][0]

@dataclass
class Trip:
    instance: Instance
    chargers: pd.DataFrame
    points: list


def build_trip(stations, start, end, start_point, end_point, vehicle,
               corridor_miles=5.0, max_chargers=20):
    """Build road matrices for chargers near the direct road route.

    Candidate order is distance along that route. Algorithms move forward
    through this restricted set, so the result is not a global optimum.
    """
    route = road_route([start_point, end_point])
    coords = np.array(route['geometry']['coordinates'])
    # Measure distance to every route segment in a local miles projection.
    scale = np.array([69.0 * np.cos(np.radians(coords[:, 1].mean())), 69.0])
    xy = coords * scale
    a, segment = xy[:-1], np.diff(xy, axis=0)
    lengths = np.linalg.norm(segment, axis=1)
    cumulative = np.r_[0, np.cumsum(lengths)]
    candidates = stations.copy()
    offsets, progress = [], []
    for row in candidates.itertuples():
        point = np.array([row.lon, row.lat]) * scale
        fraction = np.clip(np.sum((point-a)*segment, axis=1) / np.maximum(lengths**2, 1e-12), 0, 1)
        distances = np.linalg.norm(point - (a + fraction[:, None]*segment), axis=1)
        k = int(distances.argmin())
        offsets.append(distances[k])
        progress.append(cumulative[k] + fraction[k]*lengths[k])
    candidates['offset'] = offsets
    candidates['progress'] = progress
    candidates = candidates[(candidates.offset <= corridor_miles) & (candidates.progress > .1) & (candidates.progress < cumulative[-1]-.1)]
    candidates = candidates.sort_values(['power_kw', 'offset'], ascending=[False, True]).drop_duplicates(['lat', 'lon'])
    # Spread the limit along the route instead of filling it with one city's chargers.
    if len(candidates) > max_chargers:
        candidates['section'] = np.minimum((candidates.progress / cumulative[-1] * max_chargers).astype(int), max_chargers-1)
        first = candidates.drop_duplicates('section')
        candidates = pd.concat([first, candidates.drop(first.index)]).head(max_chargers)
    candidates = candidates.sort_values('progress').reset_index(drop=True)
    points = [start_point] + list(zip(candidates.lat, candidates.lon)) + [end_point]
    table = road_request('table', tuple(points), (('annotations', 'duration,distance'),))
    if any(w['distance'] > 2 * METERS_PER_MILE for w in table['sources']):
        raise RoutingError('A candidate is too far from a routable road. Try fewer candidates or a narrower corridor.')
    # The algorithms require finite energy values even for unreachable edges.
    def matrix(key, divisor):
        return [[value / divisor if value is not None else 1e12 for value in row] for row in table[key]]
    times, distances = matrix('durations', 3600), matrix('distances', METERS_PER_MILE)
    names = [start] + [f'{r.name} ({r.kind})' for r in candidates.itertuples()] + [end]
    inst = Instance(names, times, distances, [0.] + candidates.power_kw.tolist() + [0.],
                    vehicle.capacity, vehicle.consumption, vehicle.start_charge,
                    vehicle.reserve, vehicle.delta, vehicle.stop_overhead_min/60)
    return Trip(inst, candidates, points)

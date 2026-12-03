"""Add the local streets around each trip endpoint to the major-road graph."""

import networkx as nx
import osmnx as ox

from ev_data import largest_strong_component

MAJOR_ROADS = '["highway"~"motorway|motorway_link|trunk|trunk_link|primary|primary_link"]'
LOCAL_RADIUS_M = 3000
LOCAL_SPEEDS_KPH = {
    "residential": 40.0,
    "living_street": 24.0,
    "unclassified": 48.0,
    "tertiary": 56.0,
    "tertiary_link": 40.0,
}


def download_major_roads(path="data/mi_roads.graphml"):
    ox.settings.max_query_area_size = 1e12
    ox.settings.requests_timeout = 900
    G = ox.graph_from_place("Michigan, USA", custom_filter=MAJOR_ROADS)
    G = ox.add_edge_speeds(G)
    G = ox.add_edge_travel_times(G)
    ox.save_graphml(G, path)
    return G


def local_streets(lat, lon, radius_m=LOCAL_RADIUS_M):
    local = ox.graph_from_point((lat, lon), dist=radius_m, network_type="drive")
    local = ox.add_edge_speeds(local, hwy_speeds=LOCAL_SPEEDS_KPH)
    return ox.add_edge_travel_times(local)


def add_local_streets(G, points, radius_m=LOCAL_RADIUS_M):
    merged = G
    for lat, lon in points:
        merged = nx.compose(local_streets(lat, lon, radius_m), merged)
    return largest_strong_component(merged)

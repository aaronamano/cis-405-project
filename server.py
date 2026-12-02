"""Serve the Leaflet station browser and road-based EV planning API."""
import json
import argparse
import errno
from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import math
from dataclasses import asdict
from functools import lru_cache

from ev_algorithms import greedy_plan, dp_plan, bnb_plan
from ev_data import Vehicle, load_stations, build_trip, road_route, RoutingError
from geocode import geocode_address, GeocodingError

ROOT = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def stations():
    return load_stations(str(ROOT / 'mi_stations.csv'))


def address_point(body, key, who):
    place = geocode_address(body.get(key), who)
    return place.label, (place.lat, place.lon)


def number(body, key, low, high):
    try:
        if isinstance(body.get(key), bool):
            raise ValueError()
        value = float(body.get(key))
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise ValueError(f'{key} must be a number between {low} and {high}.')


def plan_trip(body):
    algorithm = body.get('algorithm')
    if algorithm not in ('greedy', 'dp', 'bnb'):
        raise ValueError('Choose a supported algorithm.')
    capacity = number(body, 'capacity', 5, 200)
    delta = number(body, 'delta', .5, 10)
    if abs(capacity / delta - round(capacity / delta)) > 1e-8:
        raise ValueError('Battery capacity must be a whole multiple of the battery step.')
    initial, reserve = number(body, 'initial', 0, 100), number(body, 'reserve', 0, 100)
    if initial < reserve:
        raise ValueError('Starting charge must be at least the reserve.')
    vehicle = Vehicle(capacity=capacity, delta=delta, start_fraction=initial/100,
                      reserve_fraction=reserve/100, consumption=number(body, 'consumption', .05, 2),
                      stop_overhead_min=number(body, 'overhead', 0, 120))
    limit = number(body, 'candidates', 1, 8 if algorithm == 'bnb' else 40)
    if not limit.is_integer():
        raise ValueError('Candidate limit must be a whole number.')
    corridor = number(body, 'corridor', 1, 20)
    # Look up addresses last so a bad battery setting doesn't cost two Nominatim requests.
    start, start_point = address_point(body, 'start', 'Start')
    end, end_point = address_point(body, 'end', 'End')
    if start_point == end_point:
        raise ValueError('The start and end addresses are the same place.')
    trip = build_trip(stations(), start, end, start_point, end_point, vehicle, corridor, int(limit))
    inst = trip.instance
    plan = {'dp': dp_plan, 'greedy': greedy_plan,
            'bnb': lambda inst: bnb_plan(inst, node_limit=100000)}[algorithm](inst)
    output = dict(feasible=plan.feasible, complete=plan.complete, nodes=plan.nodes,
                  candidates=len(trip.chargers), algorithm=algorithm)
    if not plan.feasible:
        return output
    legs = []
    for a, b in zip(plan.path, plan.path[1:]):
        road = road_route([trip.points[a], trip.points[b]])
        # The route and matrix must use the same road costs for battery feasibility.
        if abs(road['distance']/1609.344 - inst.d[a][b]) > .05:
            raise RoutingError('Road data changed during planning. Please retry the trip.')
        legs.append([[lat, lon] for lon, lat in road['geometry']['coordinates']])
    output.update(total_hours=plan.total_hours, drive_hours=plan.drive_hours,
                  charge_hours=plan.charge_hours,
                  miles=sum(inst.d[a][b] for a,b in zip(plan.path, plan.path[1:])),
                  stops=[dict(asdict(stop), power_kw=inst.power[stop.index],
                              lat=trip.points[stop.index][0], lon=trip.points[stop.index][1]) for stop in plan.stops],
                  endpoints=[dict(name=name, lat=point[0], lon=point[1]) for name,point in ((start,start_point),(end,end_point))],
                  legs=legs)
    return output


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        if self.path.split('?')[0].rstrip('/') == '/api/plan':
            payload = b'{"error":"Use the Plan trip button on the home page to submit a trip."}'
            self.send_response(405)
            self.send_header('Allow', 'POST')
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(payload)
            return
        super().do_GET()

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def do_POST(self):
        if self.path != '/api/plan':
            self.send_error(404)
            return
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 10000:
                raise ValueError('Invalid request size.')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError('Expected a JSON object.')
            result, code = plan_trip(body), 200
        except (ValueError, TypeError) as error:
            result, code = {'error': str(error)}, 400
        except (RoutingError, GeocodingError) as error:
            result, code = {'error': str(error)}, 503
        except Exception:
            import traceback
            traceback.print_exc()
            result, code = {'error': 'Planning failed. Check the server console.'}, 500
        payload = json.dumps(result, allow_nan=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main():
    parser = argparse.ArgumentParser(description='Run the local EV trip planner.')
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        print(f'Port {args.port} is already in use. A planner may already be running.\n'
              f'Open http://localhost:{args.port}/ or start on another port:\n'
              f'  .venv/bin/python server.py --port {args.port + 1 if args.port < 65535 else 8000}')
        return 1
    print(f'EV planner: http://localhost:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nEV planner stopped.')
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

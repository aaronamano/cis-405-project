# CIS 405 EV trip planner

A Leaflet station browser and Python EV planning API using Michigan charging stations.

## Run locally

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py
```

Open http://localhost:8000/. Use `--port 8001` to choose another port.

Station browsing uses `mi_stations.csv`. Leaflet and map tiles require internet.
Trip planning uses the online OSRM routing service for road distances, drive
times, and route shapes. Internet is required and trip coordinates are sent to
that service. No GraphML file is needed. The public service may be unavailable
or rate limited; failures are shown in the interface. Set `OSRM_URL` to use
your own OSRM server. API reference: https://project-osrm.org/docs/v5.24.0/api/

## Addresses

Trips start and end at full Michigan street addresses (house number and street,
city, ZIP code; the state is always Michigan). Each address is checked with
OpenStreetMap's Nominatim service and is only accepted when that exact house
number is found in Michigan near the ZIP code, so made-up addresses and
street-only entries are rejected. Nominatim allows one request per second;
`geocode.py` waits between requests and caches answers. Set `NOMINATIM_URL` to
use another Nominatim server.

City and ZIP code suggestions come from two lists:

- `mi_zipcodes.csv`: the Michigan rows of the GeoNames US postal code file
  (https://download.geonames.org/export/zip/, CC BY 4.0). Each ZIP code has one
  post office city.
- `mi_places.csv`: Michigan cities, villages, census-designated places and
  townships with their center points, from the US Census Bureau 2025 Gazetteer
  place and county subdivision files
  (https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html,
  public domain).

Both are needed because many cities share a post office with a neighbor. For
example, Farmington Hills addresses use Farmington ZIP codes, so Farmington Hills
is only in the Census list, and its ZIP suggestions are the ZIP codes within 5
miles of its center.

## Project files

- `index.html`, `index.css`, `index.js`: station map and trip planning interface.
- `ev_algorithms.py`: greedy, dynamic programming, and branch-and-bound planners.
- `ev_data.py`: station loading and road-based trip construction.
- `server.py`: local web server and planning API.
- `geocode.py`: street address validation and lookup.
- `mi_stations.csv`: Michigan station dataset.
- `mi_zipcodes.csv`: Michigan ZIP codes and their cities.
- `mi_places.csv`: Michigan cities, villages and townships with center points.
- `requirements.txt`: Python dependencies.

Planning uses public CCS/J1772 stations with assumed charging powers of 150 kW
for DC fast and 7.2 kW for Level 2. Candidate stations and battery discretization
limit the solutions; this is an educational model without live traffic or availability.

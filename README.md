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

## Project files

- `index.html`, `index.css`, `index.js`: station map and trip planning interface.
- `ev_algorithms.py`: greedy, dynamic programming, and branch-and-bound planners.
- `ev_data.py`: station loading and road-based trip construction.
- `server.py`: local web server and planning API.
- `mi_stations.csv`: Michigan station dataset.
- `requirements.txt`: Python dependencies.

Planning uses public CCS/J1772 stations with assumed charging powers of 150 kW
for DC fast and 7.2 kW for Level 2. Candidate stations and battery discretization
limit the solutions; this is an educational model without live traffic or availability.

# About
CIS 405 project

# Station map
Run `python3 -m http.server 8000` from this folder, then open
[http://localhost:8000](http://localhost:8000).

The HTML UI loads `mi_stations.csv` directly and displays every station with valid
coordinates. Search by station name, city, or ZIP; click a marker for details.
Leaflet 1.9.4 is loaded from its CDN and the map uses OpenStreetMap tiles, so an
internet connection is required. Use the local server rather than opening the
HTML file directly so the browser can fetch the CSV.

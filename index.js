// Handle quoted commas, escaped quotes, and multiline CSV fields.
function parseCSV(text) {
  const rows = [];
  let row = [], field = '', quoted = false;
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (char === '"') {
      if (quoted && text[i + 1] === '"') { field += '"'; i++; }
      else quoted = !quoted;
    } else if (char === ',' && !quoted) { row.push(field); field = ''; }
    else if ((char === '\n' || char === '\r') && !quoted) {
      if (char === '\r' && text[i + 1] === '\n') i++;
      row.push(field); if (row.some(value => value !== '')) rows.push(row);
      row = []; field = '';
    } else field += char;
  }
  row.push(field); if (row.some(value => value !== '')) rows.push(row);
  const headers = rows.shift();
  return rows.map(values => Object.fromEntries(headers.map((key, i) => [key, values[i] || ''])));
}
const status = document.querySelector('#status');
const search = document.querySelector('#search');
const reset = document.querySelector('#reset');
// TODO: Add a nearest-EV-stations feature for the algorithms class:
// accept a user location, compute Haversine (straight-line geographic) distances,
// select the k nearest stations, and show their distances on the map.
// Compare a brute-force baseline with an optimized selection/search algorithm
// and document time/space complexity. Handle location permission denial or
// manual location entry. Implementation intentionally deferred.
//
// TODO (greedy feature): Plan a trip with the fewest charging stops.
// Add origin, destination, vehicle range, and starting remaining range inputs.
// For a fixed route, order compatible stations by distance along that route;
// repeatedly choose the farthest reachable station toward the destination.
// This minimizes stops only under the simplified assumptions of a fixed route,
// full recharge at every stop, identical vehicle range after each recharge,
// and no charging-time, price, or detour differences. Report an unreachable
// trip if no station allows forward progress. After sorting (O(n log n)),
// a forward scan can select stops in O(n) time.
// Show numbered stops and explain each choice in the UI.
//
// TODO (dynamic programming feature): Optimize charging cost or total trip time.
// Add battery capacity, initial charge, minimum arrival reserve, consumption,
// and explicit station price/charging-rate inputs (or labeled demo values).
// On a fixed route, use state DP[i][b]: minimum cost to arrive at stop i with
// b discrete battery units. From each reachable state, consider buying q units
// and driving to a later reachable stop j; relax DP[j][b + q - energy(i, j)].
// Start at the origin with its initial battery; choose the cheapest destination
// state meeting the reserve. Include origin/destination as route nodes, bound
// b + q by capacity, and round energy use conservatively for discrete units.
// Store predecessor states and charge amounts to reconstruct the itinerary.
// With n route nodes and B battery units, a simple implementation considers
// O(n^2 * B^2) transitions and uses O(n * B) state/predecessor space.
// Explain that battery discretization trades accuracy for runtime. Compare
// against greedy on the SAME objective to show when local choices cost more.
//
// TODO (shared prerequisites and classroom UI): The CSV provides coordinates,
// but road routes, travel energy, reliable numeric prices, and live availability
// need additional data or clearly labeled simulation assumptions. Straight-line
// distance is suitable for nearby search; driving plans need route distances.
// Filter by connector compatibility and access rules before planning. Provide
// a small sample route, algorithm selector, objective label, selected stops,
// and operation counts so students can compare outcomes. For tiny examples,
// check DP against exhaustive search; cover unreachable trips, exact range
// boundaries, and a cheaper station that requires an extra stop.
// All features above are design ideas only; no algorithm is implemented yet.
async function initialize() {
  try {
    if (!window.L) throw new Error('Leaflet could not load. Check your internet connection and reload.');
    const map = L.map('map', { preferCanvas: true }).setView([44.5, -85.5], 6);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);
    const response = await fetch('./mi_stations.csv');
    if (!response.ok) throw new Error(`Could not load station data (${response.status}).`);
    const rows = parseCSV(await response.text());
    const stations = rows.filter(s => s.Latitude.trim() && s.Longitude.trim()
      && Number.isFinite(Number(s.Latitude)) && Number.isFinite(Number(s.Longitude))
      && Math.abs(Number(s.Latitude)) <= 90 && Math.abs(Number(s.Longitude)) <= 180);
    const layer = L.featureGroup().addTo(map);
    const entries = stations.map(station => {
      const marker = L.circleMarker([Number(station.Latitude), Number(station.Longitude)], {
        radius: 6, color: '#fff', weight: 1.5, fillColor: '#187650', fillOpacity: .85
      });
      marker.bindPopup(() => {
        const popup = document.createElement('div');
        const heading = document.createElement('h2');
        heading.textContent = station['Station Name']; popup.append(heading);
        const details = [
          `${station['Street Address']}, ${station.City}, ${station.State} ${station.ZIP}`,
          station['Groups With Access Code'], station['Access Days Time'],
          station['EV Network'] && `Network: ${station['EV Network']}`,
          station['EV Connector Types'] && `Connectors: ${station['EV Connector Types']}`,
          `Ports — Level 1: ${station['EV Level1 EVSE Num'] || 0} · Level 2: ${station['EV Level2 EVSE Num'] || 0} · DC fast: ${station['EV DC Fast Count'] || 0}`,
          station['EV Pricing'] && `Pricing: ${station['EV Pricing']}`,
          station['Station Phone'] && `Phone: ${station['Station Phone']}`
        ];
        details.filter(Boolean).forEach(text => { const p = document.createElement('p'); p.textContent = text; popup.append(p); });
        return popup;
      });
      return { marker, text: [station['Station Name'], station.City, station.ZIP].join(' ').toLowerCase() };
    });
    function render() {
      const query = search.value.trim().toLowerCase();
      layer.clearLayers();
      entries.filter(entry => entry.text.includes(query)).forEach(entry => layer.addLayer(entry.marker));
      const count = layer.getLayers().length;
      const skipped = rows.length - stations.length;
      status.textContent = `${count.toLocaleString()} of ${stations.length.toLocaleString()} stations${skipped ? ` · ${skipped} missing valid coordinates` : ''}`;
      if (count) map.fitBounds(layer.getBounds(), { padding: [28, 28], maxZoom: 14 });
    }
    search.disabled = false; reset.disabled = false;
    search.addEventListener('input', render);
    reset.addEventListener('click', () => { search.value = ''; render(); });
    render();
  } catch (error) {
    status.textContent = `${error.message} Serve this folder with python3 -m http.server 8000 and open http://localhost:8000.`;
    console.error(error);
  }
}
initialize();

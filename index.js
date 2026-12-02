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
    await setupAddressSuggestions(document.querySelector('#trip-form'));
    initializePlanner(map);
  } catch (error) {
    status.textContent = `${error.message} Start the planner with .venv/bin/python server.py and open http://localhost:8000.`;
    console.error(error);
  }
}
initialize();

// City and ZIP suggestions come from two lists:
//   mi_zipcodes.csv  every Michigan ZIP code and its post office city
//   mi_places.csv    every Census city, village, CDP and township, with its center point
// Cities like Farmington Hills have no ZIP codes of their own (the post office is
// Farmington), so their ZIP suggestions are the ZIP codes close to the city's center.
const NEARBY_ZIP_MILES = 5;

// Same rules as city_key() in geocode.py, so "St. Joseph" and "Saint Joseph" match.
function cityKey(name) {
  return name.toLowerCase().replace(/\./g, ' ').split(/\s+/).filter(Boolean).join(' ')
    .replace(/^st /, 'saint ')
    .replace(/^mt /, 'mount ')
    .replace(/ (charter )?(twp|township)$/, ' township');
}

function milesBetween(a, b) {
  const rad = Math.PI / 180;
  const dLat = (b.lat - a.lat) * rad, dLon = (b.lon - a.lon) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * 3958.8 * Math.asin(Math.sqrt(h));
}

async function loadCSV(path, what) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`Could not load ${what} (${response.status}).`);
  const rows = parseCSV(await response.text());
  rows.forEach(row => { row.lat = Number(row.lat); row.lon = Number(row.lon); });
  return rows;
}

async function setupAddressSuggestions(form) {
  const [zips, places] = await Promise.all([
    loadCSV('./mi_zipcodes.csv', 'Michigan ZIP codes'),
    loadCSV('./mi_places.csv', 'Michigan cities')
  ]);
  const option = (value, label) => {
    const element = document.createElement('option');
    element.value = value;
    if (label) element.label = label;
    return element;
  };
  // Post office names win when both lists have the same city.
  const cities = new Map();
  places.forEach(place => cities.set(cityKey(place.name), place.name));
  zips.forEach(zip => cities.set(cityKey(zip.city), zip.city));
  const cityOptions = [...cities.values()].sort().map(city => option(city));
  document.querySelector('#mi-cities').replaceChildren(...cityOptions);

  // The city's own ZIP codes first, then other ZIP codes near the city's center, closest first.
  const zipsFor = city => {
    const key = cityKey(city);
    const own = zips.filter(zip => cityKey(zip.city) === key);
    const centers = places.filter(place => cityKey(place.name) === key);
    const nearby = zips
      .filter(zip => !own.includes(zip))
      .map(zip => ({ zip, miles: Math.min(...centers.map(center => milesBetween(zip, center))) }))
      .filter(item => item.miles <= NEARBY_ZIP_MILES)
      .sort((a, b) => a.miles - b.miles)
      .map(item => item.zip);
    return [...own, ...nearby];
  };

  for (const end of ['start', 'end']) {
    const cityInput = form.elements[`${end}_city`];
    const zipInput = form.elements[`${end}_zip`];
    const zipList = document.querySelector(`#${end}-zips`);
    // With no city (or one we don't know) yet, offer every ZIP code.
    const updateZips = () => {
      const inCity = zipsFor(cityInput.value);
      zipList.replaceChildren(...(inCity.length ? inCity : zips).map(zip => option(zip.zip, zip.city)));
    };
    cityInput.addEventListener('input', updateZips);
    zipInput.addEventListener('input', () => {
      const match = zips.find(zip => zip.zip === zipInput.value.trim());
      if (match && !cityInput.value.trim()) {
        cityInput.value = match.city;
        updateZips();
      }
    });
    updateZips();
  }
}

function readTrip(form) {
  const fields = Object.fromEntries(new FormData(form));
  const trip = {};
  for (const [key, value] of Object.entries(fields)) {
    if (!/^(start|end)_/.test(key)) trip[key] = value;
  }
  for (const end of ['start', 'end']) {
    trip[end] = { street: fields[`${end}_street`], city: fields[`${end}_city`], zip: fields[`${end}_zip`] };
  }
  return trip;
}

function initializePlanner(map) {
  const form = document.querySelector('#trip-form');
  const button = document.querySelector('#plan');
  const message = document.querySelector('#trip-status');
  const itinerary = document.querySelector('#itinerary');
  const route = L.featureGroup().addTo(map);
  let requestId = 0;
  button.disabled = false;
  form.elements.algorithm.addEventListener('change', () => {
    const input = form.elements.candidates;
    input.max = form.elements.algorithm.value === 'bnb' ? '8' : '40';
    if (Number(input.value) > Number(input.max)) input.value = input.max;
  });
  document.querySelector('#clear-route').addEventListener('click', () => {
    requestId++;
    route.clearLayers(); itinerary.replaceChildren(); message.textContent = '';
    button.disabled = false;
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const current = ++requestId;
    route.clearLayers(); itinerary.replaceChildren();
    button.disabled = true;
    message.textContent = 'Checking addresses, finding roads and planning charging stops… This may take a minute.';
    try {
      const response = await fetch('/api/plan', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(readTrip(form))
      });
      if (current !== requestId) return;
      if (response.status === 501 || response.status === 404) throw new Error('Start the Python planner with .venv/bin/python server.py. The static file server cannot run algorithms.');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not plan this trip.');
      const warning = result.complete ? '' : ' Search node limit reached; optimality is not established.';
      if (!result.feasible) {
        message.textContent = (result.complete ? 'No feasible plan among these candidates. Increase starting charge, candidate limit, or corridor width, or reduce the reserve.' : 'Search limit reached without finding a plan. Try dynamic programming.') + warning;
        return;
      }
      const minutes = hours => `${Math.round(hours * 60)} min`;
      message.textContent = `${{ dp: 'Dynamic programming', greedy: 'Greedy', bnb: 'Branch-and-bound' }[result.algorithm]}: ${result.miles.toFixed(1)} miles · total ${minutes(result.total_hours)} · driving ${minutes(result.drive_hours)} · charging + overhead ${minutes(result.charge_hours)} · ${result.stops.length} charging stops · ${result.candidates} candidates.${warning}`;
      result.legs.forEach(points => { if (points.length) L.polyline(points, { color: '#285cce', weight: 5 }).addTo(route); });
      const marker = (point, label, text) => {
        const icon = L.divIcon({ className: 'trip-marker', html: label, iconSize: [28, 28], iconAnchor: [14, 14] });
        const popup = document.createElement('div'); popup.textContent = text;
        L.marker([point.lat, point.lon], { icon }).bindPopup(popup).addTo(route);
      };
      result.endpoints.forEach((point, i) => marker(point, i ? 'E' : 'S', point.name));
      result.stops.forEach((stop, i) => {
        const text = `${i + 1}. ${stop.name}: ${stop.arrive_kwh.toFixed(1)} → ${stop.depart_kwh.toFixed(1)} kWh · ${stop.power_kw} kW · ${minutes(stop.charge_hours)} including overhead`;
        marker(stop, String(i + 1), text);
        const item = document.createElement('li'); item.textContent = text; itinerary.append(item);
      });
      if (!result.stops.length) {
        const item = document.createElement('li'); item.textContent = 'Drive directly to the destination; no charging needed.'; itinerary.append(item);
      }
      map.fitBounds(route.getBounds(), { padding: [30, 30] });
    } catch (error) {
      if (current === requestId) message.textContent = error.message;
    } finally {
      if (current === requestId) button.disabled = false;
    }
  });
}

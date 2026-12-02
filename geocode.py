"""Turn a structured Michigan street address into coordinates.

Addresses are looked up with OpenStreetMap's Nominatim service. An address is
only accepted when Nominatim finds that exact house number, in Michigan, close
to the ZIP code the user entered. A street that exists but has no such house
number, or an address in another state, is rejected the same way a made-up one
is.

City and ZIP code checks use two lists:
    mi_zipcodes.csv  every Michigan ZIP code and its post office city (GeoNames, CC BY 4.0)
    mi_places.csv    every Michigan city, village, CDP and township (US Census Bureau gazetteer)
A ZIP code belongs to one post office city, so a city like Farmington Hills
(whose ZIP codes are listed under Farmington) only appears in the Census list.
"""
import csv
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

NOMINATIM_URL = os.environ.get('NOMINATIM_URL', 'https://nominatim.openstreetmap.org').rstrip('/')
USER_AGENT = 'CIS405-EV-Planner/1.0'
ZIP_FILE = Path(__file__).resolve().parent / 'mi_zipcodes.csv'
PLACES_FILE = Path(__file__).resolve().parent / 'mi_places.csv'
MIN_SECONDS_BETWEEN_REQUESTS = 1.1   # Nominatim allows one request per second
MAX_MILES_FROM_ZIP = 15              # rural ZIP areas, especially in the UP, are large
HOUSE_AND_STREET = re.compile(r'^(\d+[a-z]?)\s+(\S.*)$', re.IGNORECASE)

ONES = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven',
        'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen']
TENS = {'twenty': 20, 'thirty': 30}
NUMBER_WORD = re.compile(
    rf"\b(?:({'|'.join(TENS)})(?:[- ]({'|'.join(ONES[:9])}))?|({'|'.join(ONES)}))\b", re.IGNORECASE)


class AddressError(ValueError):
    """The address is invalid or does not exist."""


class GeocodingError(RuntimeError):
    """The geocoding service could not be reached."""


@dataclass(frozen=True)
class Location:
    label: str
    lat: float
    lon: float


@lru_cache(maxsize=1)
def zip_codes():
    with ZIP_FILE.open(newline='', encoding='utf-8') as source:
        return {row['zip']: row for row in csv.DictReader(source)}


def city_key(name):
    """Comparable form of a city name, so "St. Joseph", "Saint Joseph" and "st joseph" match."""
    key = ' '.join(name.casefold().replace('.', ' ').split())
    key = re.sub(r'^st ', 'saint ', key)
    key = re.sub(r'^mt ', 'mount ', key)
    return re.sub(r' (charter )?(twp|township)$', ' township', key)


@lru_cache(maxsize=1)
def city_names():
    """city_key -> display name, for every Michigan post office city and Census place."""
    names = {city_key(row['city']): row['city'] for row in zip_codes().values()}
    with PLACES_FILE.open(newline='', encoding='utf-8') as source:
        for row in csv.DictReader(source):
            names.setdefault(city_key(row['name']), row['name'])
    return names


def miles_between(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 3958.8 * math.asin(math.sqrt(a))


_lock = threading.Lock()
_last_request = 0.0


@lru_cache(maxsize=256)
def nominatim_search(params):
    """One rate-limited Nominatim search. params is a tuple of (key, value) pairs so it can be cached."""
    global _last_request
    query = urlencode(params + (('countrycodes', 'us'), ('format', 'jsonv2'), ('addressdetails', 1), ('limit', 5)))
    with _lock:
        time.sleep(max(0.0, _last_request + MIN_SECONDS_BETWEEN_REQUESTS - time.monotonic()))
        try:
            request = Request(f'{NOMINATIM_URL}/search?{query}', headers={'User-Agent': USER_AGENT, 'Accept-Language': 'en'})
            with urlopen(request, timeout=20) as response:
                return tuple(json.load(response))
        except (URLError, TimeoutError, OSError, ValueError) as error:
            raise GeocodingError('Address lookup is unavailable. Check your internet connection or try again later.') from error
        finally:
            _last_request = time.monotonic()


def number_words_to_digits(street):
    """"31555 W Eleven Mile Rd" -> "31555 W 11 Mile Rd".

    OpenStreetMap names Metro Detroit's mile roads with digits ("West 11 Mile Road"),
    and Nominatim does not treat "Eleven" and "11" as the same word.
    """
    def to_digits(match):
        tens, ones, small = match.groups()
        if small:
            return str(ONES.index(small.lower()) + 1)
        return str(TENS[tens.lower()] + (ONES.index(ones.lower()) + 1 if ones else 0))
    return NUMBER_WORD.sub(to_digits, street)


def read_fields(fields, who):
    """Check the form fields and return (house number, street, city, ZIP code)."""
    if not isinstance(fields, dict):
        raise AddressError(f'{who}: enter a street address, city and ZIP code.')
    street = ' '.join(str(fields.get('street', '')).split())
    city = ' '.join(str(fields.get('city', '')).split())
    zip_code = str(fields.get('zip', '')).strip()

    match = HOUSE_AND_STREET.match(street)
    if not match:
        raise AddressError(f'{who}: the address needs a house number and a street, for example "20900 Oakwood Blvd".')
    if city_key(city) not in city_names():
        raise AddressError(f'{who}: "{city}" is not a Michigan city, village or township. Choose one from the suggestions.')
    if zip_code not in zip_codes():
        raise AddressError(f'{who}: "{zip_code}" is not a Michigan ZIP code.')
    return match.group(1), street, city_names()[city_key(city)], zip_code


def is_exact_match(place, house_number, zip_code):
    address = place.get('address', {})
    if address.get('ISO3166-2-lvl4') != 'US-MI':
        return False
    if address.get('house_number', '').casefold() != house_number.casefold():
        return False                       # Nominatim fell back to the street or the city
    postcode = address.get('postcode', '')[:5]
    if postcode and postcode != zip_code:
        return False
    zip_area = zip_codes()[zip_code]
    distance = miles_between(float(place['lat']), float(place['lon']), float(zip_area['lat']), float(zip_area['lon']))
    return distance <= MAX_MILES_FROM_ZIP


def geocode_address(fields, who='Address'):
    """Return the Location of a Michigan street address, or raise AddressError."""
    house_number, street, city, zip_code = read_fields(fields, who)
    # Try the street as typed, then with spelled-out numbers as digits ("Eleven Mile" -> "11 Mile").
    spellings = [street]
    if number_words_to_digits(street) != street:
        spellings.append(number_words_to_digits(street))
    for spelling in spellings:
        # The city in a mailing address is not always the name OpenStreetMap uses
        # (a township vs. its post office), so fall back to street + ZIP alone.
        searches = (
            (('street', spelling), ('city', city), ('state', 'Michigan'), ('postalcode', zip_code)),
            (('street', spelling), ('city', city), ('state', 'Michigan')),
            (('street', spelling), ('state', 'Michigan'), ('postalcode', zip_code)),
        )
        for params in searches:
            for place in nominatim_search(params):
                if is_exact_match(place, house_number, zip_code):
                    road = place['address'].get('road', spelling.split(' ', 1)[1])
                    label = f'{house_number} {road}, {city}, MI {zip_code}'
                    return Location(label, float(place['lat']), float(place['lon']))
    raise AddressError(f"{who}: couldn't find {street}, {city}, MI {zip_code}. Check the house number, street and ZIP code.")

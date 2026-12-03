"""Look up structured Michigan street addresses with Nominatim."""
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
MIN_SECONDS_BETWEEN_REQUESTS = 1.1
MAX_MILES_FROM_ZIP = 15
HOUSE_AND_STREET = re.compile(r'^(\d+[a-z]?)\s+(\S.*)$', re.IGNORECASE)

ONES = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven',
        'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen']
TENS = {'twenty': 20, 'thirty': 30}
NUMBER_WORD = re.compile(
    rf"\b(?:({'|'.join(TENS)})(?:[- ]({'|'.join(ONES[:9])}))?|({'|'.join(ONES)}))\b", re.IGNORECASE)


class AddressError(ValueError):
    pass


class GeocodingError(RuntimeError):
    pass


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
    key = ' '.join(name.casefold().replace('.', ' ').split())
    key = re.sub(r'^st ', 'saint ', key)
    key = re.sub(r'^mt ', 'mount ', key)
    return re.sub(r' (charter )?(twp|township)$', ' township', key)


@lru_cache(maxsize=1)
def city_names():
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
    def to_digits(match):
        tens, ones, small = match.groups()
        if small:
            return str(ONES.index(small.lower()) + 1)
        return str(TENS[tens.lower()] + (ONES.index(ones.lower()) + 1 if ones else 0))
    return NUMBER_WORD.sub(to_digits, street)


def read_fields(fields, who):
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
        return False
    postcode = address.get('postcode', '')[:5]
    if postcode and postcode != zip_code:
        return False
    zip_area = zip_codes()[zip_code]
    distance = miles_between(float(place['lat']), float(place['lon']), float(zip_area['lat']), float(zip_area['lon']))
    return distance <= MAX_MILES_FROM_ZIP


def geocode_address(fields, who='Address'):
    house_number, street, city, zip_code = read_fields(fields, who)
    spellings = [street]
    if number_words_to_digits(street) != street:
        spellings.append(number_words_to_digits(street))
    for spelling in spellings:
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

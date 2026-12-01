"""Finding car services near the user via OpenStreetMap (Nominatim + Overpass).

OSM has no ratings, so every result list also gets search links to Yandex Maps
and 2GIS, where the user can read reviews. Data © OpenStreetMap contributors, ODbL.
"""
import asyncio
import logging
import math
import re
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from . import db
from .config import cfg

log = logging.getLogger(__name__)

NOMINATIM = "https://nominatim.openstreetmap.org/search"
PHOTON = "https://photon.komoot.io/api/"
OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

CATEGORIES = {
    "repair": "ТО и ремонт",
    "dealer": "Официальный дилер",
    "tyres": "Шиномонтаж",
    "body": "Кузов и покраска",
    "wash": "Автомойка",
}

# Search words for map links per category.
MAP_QUERY = {
    "repair": "автосервис {brand}",
    "dealer": "официальный дилер {brand}",
    "tyres": "шиномонтаж",
    "body": "кузовной ремонт {brand}",
    "wash": "автомойка",
}

# Latin brand → Cyrillic spellings seen in Russian shop names.
BRAND_ALIASES = {
    "kia": ["киа"], "hyundai": ["хендай", "хёндай", "хундай", "хендэ"], "toyota": ["тойота"],
    "lada": ["лада", "ваз"], "vaz": ["ваз", "лада"], "renault": ["рено"], "volkswagen": ["фольксваген", "vw"],
    "skoda": ["шкода", "škoda"], "nissan": ["ниссан"], "mitsubishi": ["мицубиси", "митсубиси"],
    "mazda": ["мазда"], "honda": ["хонда"], "ford": ["форд"], "chevrolet": ["шевроле"],
    "mercedes-benz": ["мерседес", "mercedes"], "mercedes": ["мерседес", "mercedes-benz"],
    "bmw": ["бмв"], "audi": ["ауди"], "lexus": ["лексус"], "subaru": ["субару"], "suzuki": ["сузуки"],
    "opel": ["опель"], "peugeot": ["пежо"], "citroen": ["ситроен"], "volvo": ["вольво"],
    "chery": ["чери", "чери"], "haval": ["хавал", "хавейл"], "geely": ["джили"], "changan": ["чанган"],
    "exeed": ["эксид"], "omoda": ["омода"], "jetour": ["джетур"], "tank": ["танк"],
    "porsche": ["порше"], "infiniti": ["инфинити"], "land rover": ["ленд ровер", "лэнд ровер"],
    "uaz": ["уаз"], "gaz": ["газ"],
}


@dataclass
class Place:
    name: str
    lat: float
    lon: float
    address: str
    phone: str
    hours: str
    website: str
    brand_match: bool
    distance_km: float
    osm_url: str


def brand_terms(brand: str) -> list[str]:
    b = brand.lower().strip()
    terms = {b}
    terms.update(BRAND_ALIASES.get(b, []))
    for latin, aliases in BRAND_ALIASES.items():
        if b in aliases:
            terms.add(latin)
            terms.update(aliases)
    return [t for t in terms if t]


def matches_brand(tags: dict, brand: str) -> bool:
    terms = brand_terms(brand)
    fields = " ".join(str(tags.get(k, "")) for k in ("name", "name:ru", "name:en", "brand", "operator", "description")).lower()
    if any(re.search(rf"(^|[^\wа-яё]){re.escape(t)}([^\wа-яё]|$)", fields) for t in terms):
        return True
    # e.g. service:vehicle:brand=kia or car:make tags
    for k, v in tags.items():
        if ("brand" in k or "make" in k) and any(t in str(v).lower() for t in terms):
            return True
    return False


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def overpass_query(category: str, lat: float, lon: float, radius_m: int) -> str:
    around = f"(around:{radius_m},{lat},{lon})"
    selectors = {
        "repair": [f'nwr["shop"="car_repair"]{around}'],
        "dealer": [f'nwr["shop"="car"]{around}'],
        "tyres": [f'nwr["shop"="tyres"]{around}', f'nwr["shop"="car_repair"]["service:vehicle:tyres"="yes"]{around}'],
        "body": [f'nwr["shop"="car_repair"]["service:vehicle:body_repair"="yes"]{around}',
                 f'nwr["shop"="car_repair"]["name"~"кузов|покраск|body",i]{around}'],
        "wash": [f'nwr["amenity"="car_wash"]{around}'],
    }[category]
    return "[out:json][timeout:30];(" + ";".join(selectors) + ";);out center tags;"


def _headers() -> dict:
    ua = "svoy-mekhanik-bot/0.1"
    return {"User-Agent": f"{ua} ({cfg.contact_email})" if cfg.contact_email else ua}


async def _nominatim(client: httpx.AsyncClient, city: str) -> tuple[float, float, str] | None:
    r = await client.get(NOMINATIM, params={
        "q": city, "format": "json", "limit": 1, "countrycodes": "ru", "accept-language": "ru",
    })
    r.raise_for_status()
    data = r.json()
    if not data:
        return None
    return float(data[0]["lat"]), float(data[0]["lon"]), data[0].get("display_name", city).split(",")[0]


async def _photon(client: httpx.AsyncClient, city: str) -> tuple[float, float, str] | None:
    r = await client.get(PHOTON, params={"q": city, "limit": 5, "osm_tag": "place"})
    r.raise_for_status()
    for f in r.json().get("features", []):
        props = f.get("properties", {})
        if props.get("countrycode", "").upper() == "RU":
            lon, lat = f["geometry"]["coordinates"]
            return float(lat), float(lon), props.get("name", city)
    return None


async def geocode(city: str) -> tuple[float, float, str] | None:
    key = "geo:" + city.lower().strip()
    cached = db.cache_get(key)
    if cached:
        return tuple(cached)
    result = None
    async with httpx.AsyncClient(headers=_headers(), timeout=20) as client:
        for provider in (_nominatim, _photon):
            try:
                result = await provider(client, city)
            except Exception as ex:
                log.warning("Geocoder %s failed for %s: %r", provider.__name__, city, ex)
                continue
            if result:
                break
    if result:
        db.cache_set(key, list(result), ttl_days=90)
    return result


async def _overpass_one(client: httpx.AsyncClient, url: str, query: str) -> list[dict] | None:
    try:
        r = await client.post(url, data={"data": query})
        if r.status_code == 200:
            return r.json().get("elements", [])
        log.warning("Overpass %s returned %s", url, r.status_code)
    except Exception as ex:
        log.warning("Overpass %s failed: %r", url, ex)
    return None


async def _overpass(query: str, rounds: int = 2) -> list[dict] | None:
    """Ask all mirrors at once; the first good answer wins. Public mirrors are often overloaded."""
    async with httpx.AsyncClient(headers=_headers(), timeout=40) as client:
        for attempt in range(rounds):
            tasks = [asyncio.create_task(_overpass_one(client, url, query)) for url in OVERPASS_MIRRORS]
            try:
                for fut in asyncio.as_completed(tasks):
                    result = await fut
                    if result is not None:
                        return result
            finally:
                for t in tasks:
                    t.cancel()
            await asyncio.sleep(3 * (attempt + 1))
    return None


def to_place(el: dict, brand: str, lat: float, lon: float) -> Place | None:
    tags = el.get("tags", {})
    name = tags.get("name") or tags.get("name:ru") or tags.get("brand")
    if not name:
        return None
    plat = el.get("lat") or el.get("center", {}).get("lat")
    plon = el.get("lon") or el.get("center", {}).get("lon")
    if plat is None or plon is None:
        return None
    street = tags.get("addr:street", "")
    house = tags.get("addr:housenumber", "")
    return Place(
        name=name,
        lat=plat, lon=plon,
        address=f"{street} {house}".strip(),
        phone=tags.get("phone") or tags.get("contact:phone") or "",
        hours=tags.get("opening_hours", ""),
        website=tags.get("website") or tags.get("contact:website") or "",
        brand_match=bool(brand) and matches_brand(tags, brand),
        distance_km=round(haversine_km(lat, lon, plat, plon), 1),
        osm_url=f"https://www.openstreetmap.org/{el['type']}/{el['id']}",
    )


# Not passenger-car services: trucks, catalytic converter buyers, scrap yards.
NOT_FOR_CARS = re.compile(r"груз|truck|камаз|катализ|сдайкат|авторазбор|разборк|металлолом", re.I)


def rank(places: list[Place]) -> list[Place]:
    def score(p: Place):
        completeness = sum(bool(x) for x in (p.phone, p.hours, p.address, p.website))
        # Each filled field is worth ~1.5 km of extra driving.
        return (not p.brand_match, p.distance_km - 1.5 * completeness)
    return sorted((p for p in places if not NOT_FOR_CARS.search(p.name)), key=score)


async def find(category: str, brand: str, lat: float, lon: float, radius_m: int = 15_000) -> list[Place] | None:
    """None means the map service is unavailable; [] means nothing found."""
    key = f"osm:{category}:{round(lat, 2)}:{round(lon, 2)}:{radius_m}"
    elements = db.cache_get(key)
    if elements is None:
        elements = await _overpass(overpass_query(category, lat, lon, radius_m))
        if elements is None:
            elements = db.cache_get(key, allow_stale=True)  # better old data than nothing
            if elements is None:
                return None
        else:
            db.cache_set(key, elements, ttl_days=7)
    seen, places = set(), []
    for el in elements:
        p = to_place(el, brand, lat, lon)
        if p and (p.name, p.address) not in seen:
            seen.add((p.name, p.address))
            places.append(p)
    if category == "dealer":
        places = [p for p in places if p.brand_match]
    return rank(places)


_background: set[asyncio.Task] = set()


def find_in_background(category: str, brand: str, lat: float, lon: float) -> asyncio.Task:
    """Start a search that keeps running (and fills the cache) even if the caller stops waiting."""
    task = asyncio.create_task(find(category, brand, lat, lon))
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def prewarm(brand: str, lat: float, lon: float) -> None:
    """Fetch the usual categories right after onboarding, so the first search is instant."""
    async def run():
        for category in ("repair", "dealer", "tyres"):
            await find(category, brand, lat, lon)
    task = asyncio.create_task(run())
    _background.add(task)
    task.add_done_callback(_background.discard)


def map_links(category: str, brand: str, city: str, lat: float | None = None, lon: float | None = None) -> dict[str, str]:
    text = (MAP_QUERY[category].format(brand=brand) + " " + (city or "")).strip()
    yandex = f"https://yandex.ru/maps/?text={quote(text)}"
    if lat is not None and lon is not None:
        yandex += f"&ll={lon:.5f},{lat:.5f}&z=12"
    return {
        "Яндекс Карты": yandex,
        "2ГИС": f"https://2gis.ru/search/{quote(text)}",
    }

"""Collector for Badatz Beit Yosef (badatz.biz), a national private hechsher.

The site's "national kashrut map" page embeds its whole business list as a
JS variable (`var businessList = {"arr": [...]}`): per business a map icon,
lat/lng, title, link to the business page and the address ("street, city").
One request gives everything (2,221 businesses on 2026-12-25); robots.txt
allows all.

The icon is the business type. Included, per the user's choice
(2026-12-25): restaurants & fast food, bakeries & confectioneries, event
halls & catering, fruit & veg. Left out: factories, wine & spirits brands
and the mixed shops/wholesalers group - mostly producers and suppliers, not
places to visit. An icon not seen before is a markup change: refused.

Every listing is under Badatz supervision, recorded as supervision level
"badatz". Many businesses also hold their local rabbinate's certificate and
come from a council source too - the map export merges those (see
scripts/export_map_data.py), so this collector only reports what Badatz
publishes.

Collector contract (spec section 6.1): no database writes; either the
complete list of canonical records or CollectorError.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import requests

from collectors.common.category_keywords import map_category
from collectors.common.geocoding import (
    GeocodeCache,
    Geocoder,
    NominatimGeocoder,
    geocode_cached,
)
from collectors.common.schema import CollectorError, validate_record

logger = logging.getLogger(__name__)

SOURCE_ID = "badatz"
AUTHORITY = 'בד"ץ בית יוסף'
MAP_URL = "https://www.badatz.biz/%d7%9e%d7%a4%d7%aa-%d7%9b%d7%a9%d7%a8%d7%95%d7%aa-%d7%90%d7%a8%d7%a6%d7%99%d7%aa/"
USER_AGENT = "KosherMapBot/0.1 (public kashrut directory aggregator; +https://github.com/avituriel-sys/kosher-map)"
REQUEST_TIMEOUT_SECONDS = 60
ISRAEL_BOUNDS = (29.4, 33.4, 34.2, 35.9)
MIN_EXPECTED_LISTINGS = 1000  # 2,221 on 2026-12-25; far fewer = broken page
DEFAULT_GEOCODE_CACHE_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "geocode_cache" / "badatz.json"
)

# map icon file -> (included?, default category)
ICONS = {
    "i26.png": (True, "restaurant"),         # מסעדות ומזון מהיר
    "i29.png": (True, "bakery_patisserie"),  # בתי מאפה וקונדיטוריות
    "i24.png": (True, "event_hall"),         # אולמות וקייטרינג
    "i28.png": (True, "greengrocer"),        # פירות וירקות
    "i27.png": (False, None),                # מפעלים
    "i40.png": (False, None),                # יקבים ומשקאות חריפים
    "i0.png": (False, None),                 # shops / wholesalers / suppliers (mixed)
}

_LIST_RE = re.compile(r"var businessList = (\{.*?\});\s*\n", re.S)
_TITLE_SPLIT_RE = re.compile(r"\s*[-–]\s+|\s+[-–]\s*")
_UNKNOWN_CITIES = {"", "אחר"}


def collect(
    session: requests.Session | None = None,
    geocoder: Geocoder | None = None,
    geocode_cache_path: Path = DEFAULT_GEOCODE_CACHE_PATH,
    geocode: bool = True,
) -> list[dict]:
    owns_session = session is None
    session = session or requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    try:
        html = _get(session, MAP_URL)
    finally:
        if owns_session:
            session.close()
    listings = _parse_list(html)

    cache = GeocodeCache(geocode_cache_path) if geocode else None
    geocoder = (geocoder or NominatimGeocoder()) if geocode else None
    records, seen = [], set()
    try:
        for item in listings:
            icon = (item.get("icon") or "").rsplit("/", 1)[-1]
            if icon not in ICONS:
                raise CollectorError(f"badatz: unknown map icon {icon!r} - the site's types changed")
            included, default_category = ICONS[icon]
            if not included:
                continue
            record = _to_record(item, default_category, geocoder, cache)
            if record["source_record_id"] in seen:
                raise CollectorError(f"badatz: duplicate listing {record['source_record_id']!r}")
            seen.add(record["source_record_id"])
            records.append(record)
    finally:
        if cache is not None:
            cache.save()
    for record in records:
        validate_record(record)
    return records


def _get(session: requests.Session, url: str) -> str:
    try:
        response = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise CollectorError(f"badatz: failed to fetch {url}: {exc}") from exc
    return response.text


def _parse_list(html: str) -> list[dict]:
    match = _LIST_RE.search(html)
    if not match:
        raise CollectorError("badatz: map page has no businessList - markup changed")
    try:
        listings = json.loads(match.group(1))["arr"]
    except (ValueError, KeyError, TypeError) as exc:
        raise CollectorError(f"badatz: businessList is not the expected JSON: {exc}") from exc
    if len(listings) < MIN_EXPECTED_LISTINGS:
        raise CollectorError(
            f"badatz: only {len(listings)} businesses on the map page (expected over "
            f"{MIN_EXPECTED_LISTINGS}); refusing to treat it as complete"
        )
    return listings


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _city_and_street(desc: str, title: str) -> tuple[str, str]:
    street, _, city = _clean(desc).rpartition(",")
    street, city = street.strip(" ,/"), city.strip()
    if not _clean(desc).count(","):
        street, city = _clean(desc), ""
    if city in _UNKNOWN_CITIES:
        # "אחר" (other) / blank: the title often ends with the place -
        # "בורגראנץ' - כפר יונה".
        parts = _TITLE_SPLIT_RE.split(_clean(title))
        city = parts[-1].strip() if len(parts) > 1 else "לא ידוע"
    return city, street


def _to_record(item: dict, default_category: str, geocoder, cache) -> dict:
    title = _clean(item.get("title"))
    link = (item.get("bizLink") or "").strip()
    if not title or not link:
        raise CollectorError(f"badatz: listing without title or link: {item!r}")
    city, street = _city_and_street(item.get("desc"), title)

    category, matched = map_category(None, title)
    if not matched:
        category = default_category
    elif default_category == "event_hall" and category not in ("catering", "event_hall"):
        category = default_category
    elif category == "factory":  # "ייצור" in a bakery's name: still a bakery
        category = default_category

    lat = lng = None
    location_source = confidence = None
    try:
        lat, lng = float(item.get("lat")), float(item.get("lng"))
    except (TypeError, ValueError):
        lat = lng = None
    min_lat, max_lat, min_lng, max_lng = ISRAEL_BOUNDS
    if lat is not None and min_lat <= lat <= max_lat and min_lng <= lng <= max_lng:
        location_source, confidence = "published", "high"
    else:
        lat = lng = None
        if geocoder is not None and street:
            query = f"{street}, {city}, ישראל" if city != "לא ידוע" else f"{street}, ישראל"
            try:
                geo = geocode_cached(query, geocoder, cache, ISRAEL_BOUNDS)
                lat, lng, confidence = geo.lat, geo.lng, geo.confidence
                location_source = "geocoded" if lat is not None else None
            except requests.RequestException as exc:
                logger.warning("badatz: geocoding %r failed (%s)", query, exc)

    slug = requests.utils.unquote(link.rstrip("/").rsplit("/", 1)[-1])
    return {
        "source_id": SOURCE_ID,
        "source_record_id": slug,
        "source_url": link,
        "name_raw": title,
        "name_clean": title,
        "branch": None,
        "category_raw": None,
        "category_canonical": category,
        "kosher_type": None,
        "supervision_level": "badatz",
        "certifying_authority": AUTHORITY,
        "additional_hechsher": None,
        "address_raw": street or city,
        "city": city,
        "lat": lat,
        "lng": lng,
        "location_source": location_source,
        "location_confidence": confidence if lat is not None else None,
        "phone": None,
        "supervisor_name": None,
        "supervisor_phone": None,
        "status": "active",
    }

"""Collector for the Even Yehuda religious council's kashrut list.

The council's site (even-yehuda.md.gov.il, the gov.il "MiniSite" platform)
loads the list from a JSON endpoint that its bot protection serves only to
a real browser, so this source is NOT fetched automatically. The list is
read in a browser and saved to data/manual/even_yehuda.json (see the "how"
note in that file); this collector turns the saved copy into canonical
records. Refresh by re-reading the page in a browser and replacing the file
- the user's decision of 2026-12-16 (small list, changes rarely).

Every listing on the page carries a certificate (the page lists certified
businesses only), at one of two levels: "כשרות רבנות" (regular) and
"כשרות מהדרין". Several listings are outside Even Yehuda itself (Wingate,
Netanya, Beit Yehoshua, Tel Yitzhak...) - the council certifies them, so
they are kept with the city their address names.

Supervisors' names and phones are on the page but deliberately not kept.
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

SOURCE_ID = "even_yehuda"
SOURCE_URL = "https://even-yehuda.md.gov.il/home/kashrut/"
AUTHORITY = "המועצה הדתית אבן יהודה"
DEFAULT_CITY = "אבן יהודה"
ISRAEL_BOUNDS = (29.4, 33.4, 34.2, 35.9)

_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LIST_PATH = _ROOT / "data" / "manual" / "even_yehuda.json"
DEFAULT_GEOCODE_CACHE_PATH = _ROOT / "data" / "geocode_cache" / "even_yehuda.json"

SUPERVISION = {"כשרות רבנות": "regular", "כשרות מהדרין": "mehadrin"}
_KOSHER_WORDS = (("בשרי", "meat"), ("חלבי", "dairy"), ("פרווה", "parve"))
_TOWNS = {"אבן יהודה", "נתניה", "בית יהושע", "תל יצחק", "אודים", "משמרת"}
# Places whose address names no town but which are in or around Even Yehuda.
_KNOWN_PLACES = {"קניון קרסו": "אבן יהודה", "מושב משמרת": "משמרת", "משק בן ארצי": "אבן יהודה"}


def collect(
    list_path: Path = DEFAULT_LIST_PATH,
    geocoder: Geocoder | None = None,
    geocode_cache_path: Path = DEFAULT_GEOCODE_CACHE_PATH,
    geocode: bool = True,
) -> list[dict]:
    try:
        saved = json.loads(Path(list_path).read_text(encoding="utf-8"))
        items = saved["items"]
    except (OSError, ValueError, KeyError) as exc:
        raise CollectorError(f"even_yehuda: cannot read the saved list {list_path}: {exc}") from exc
    if not items:
        raise CollectorError("even_yehuda: the saved list is empty")

    lookups = saved.get("google_maps", {}).get("by_listing", {})
    cache = GeocodeCache(geocode_cache_path) if geocode else None
    geocoder = (geocoder or NominatimGeocoder()) if geocode else None
    records, ids, skipped = [], set(), 0
    try:
        for name, address, phone, kosher_text, supervision_text in items:
            lookup = lookups.get(f"{name}|{address}", {})
            record = _to_record(
                name, address, phone, kosher_text, supervision_text, geocoder, cache, lookup
            )
            if record is None:
                skipped += 1
                continue
            if record["source_record_id"] in ids:
                raise CollectorError(f"even_yehuda: duplicate listing {record['source_record_id']!r}")
            ids.add(record["source_record_id"])
            records.append(record)
    finally:
        if cache is not None:
            cache.save()
    if skipped:
        logger.warning("even_yehuda: skipped %d listing(s) with no address", skipped)
    for record in records:
        validate_record(record)
    return records


def _city_of(address: str) -> str:
    for place, city in _KNOWN_PLACES.items():
        if place in address:
            return city
    if "," in address:
        city = address.rsplit(",", 1)[1].strip()
    else:
        city = address
    # "אזה"ת אבן יהודה" = the town's industrial zone
    city = re.sub(r'^אזה"ת\s+|^אזור התעשייה\s+', "", city).strip()
    return city if city in _TOWNS else DEFAULT_CITY


def _to_record(name, address, phone, kosher_text, supervision_text, geocoder, cache, lookup=None):
    lookup = lookup or {}
    name = " ".join((name or "").split())
    if not name:
        raise CollectorError("even_yehuda: a listing has no name")
    if not address:
        return None
    address = " ".join(address.split())
    city = _city_of(address)

    supervision = SUPERVISION.get(supervision_text)
    if supervision is None:
        logger.warning("even_yehuda: unmapped supervision %r treated as unknown", supervision_text)
        supervision = "unknown"
    kosher_type = [c for word, c in _KOSHER_WORDS if word in (kosher_text or "")] or None
    google_type = lookup.get("type")
    category, matched = map_category(google_type, name)
    if not matched and google_type:
        category, _ = map_category(None, name)  # Google's type unknown to us: try the name

    lat = lng = confidence = None
    if lookup.get("lat") is not None:
        # Position looked up on Google Maps (see the saved file's note).
        lat, lng, confidence = lookup["lat"], lookup["lng"], "medium"
    elif geocoder is not None:
        query = address if city in address else f"{address}, {city}"
        try:
            geo = geocode_cached(f"{query}, ישראל", geocoder, cache, ISRAEL_BOUNDS)
            lat, lng, confidence = geo.lat, geo.lng, geo.confidence
        except requests.RequestException as exc:
            logger.warning("even_yehuda: geocoding %r failed (%s)", query, exc)

    return {
        "source_id": SOURCE_ID,
        "source_record_id": re.sub(r"\s+", "-", f"{name} {address}"),
        "source_url": SOURCE_URL,
        "name_raw": name,
        "name_clean": name,
        "branch": None,
        "category_raw": google_type,
        "category_canonical": category,
        "kosher_type": kosher_type,
        "supervision_level": supervision,
        "certifying_authority": AUTHORITY,
        "additional_hechsher": None,
        "address_raw": address,
        "city": city,
        "lat": lat,
        "lng": lng,
        "location_source": "geocoded" if lat is not None else None,
        "location_confidence": confidence if lat is not None else None,
        "phone": phone or None,
        "supervisor_name": None,
        "supervisor_phone": None,
        "status": "active",
    }

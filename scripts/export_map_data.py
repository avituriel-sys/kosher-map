"""Export active, geocoded businesses to web/businesses.json for the map.

Left-joins business_override so a manual correction (see
db/migrations/003_business_override.sql) shows up on the map without
waiting for the source to change - COALESCE prefers the override value
field-by-field, falling back to the collector's scraped value where no
override exists.

This is a static snapshot, not a live query: the map fetches this file
directly rather than calling Supabase at page-load time, so a change
here only reaches the public map after this script re-runs and the
result is committed and redeployed (see spec section 8/9 - the real app
would query live; this is Phase 1's lightweight stand-in for that).

    python -m scripts.export_map_data
"""

import json
import math
import re
import sys
from pathlib import Path

from db.connection import get_connection

OUTPUT_PATH = Path(__file__).resolve().parents[1] / "web" / "businesses.json"


def export() -> int:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                select
                    b.source_id,
                    b.source_record_id,
                    coalesce(o.name_clean, b.name_raw) as name_raw,
                    coalesce(o.category_canonical, b.category_canonical) as category_canonical,
                    coalesce(o.kosher_type, b.kosher_type) as kosher_type,
                    coalesce(o.supervision_level, b.supervision_level) as supervision_level,
                    coalesce(o.address_raw, b.address_raw) as address_raw,
                    b.city,
                    coalesce(o.lat, b.lat) as lat,
                    coalesce(o.lng, b.lng) as lng,
                    b.certifying_authority,
                    b.source_url,
                    coalesce(o.phone, b.phone) as phone,
                    o.cuisine_type,
                    o.cuisine_type_source
                from business b
                left join business_override o
                    on o.source_id = b.source_id and o.source_record_id = b.source_record_id
                where b.status = 'active'
                    and not coalesce(o.hidden, false)
                    and coalesce(o.lat, b.lat) is not null
                    and coalesce(o.lng, b.lng) is not null
            """)
            cols = [d.name for d in cur.description]
            rows = [dict(zip(cols, row)) for row in cur.fetchall()]

    rows, merged = merge_private_hechsher(rows)
    print(f"merged {merged} Badatz listing(s) into the same business from another source",
          file=sys.stderr)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return len(rows)


# --------------------------------------------------------------- merging
# Many Badatz Beit Yosef businesses also hold their local rabbinate's (or
# Tzohar's) certificate and so come from two sources. On the map that is one
# business with two certifiers (user's decision 2026-12-25): the other
# source's row is kept - it carries meat/dairy and the local level - and gets
# the Badatz certificate attached; it then shows under either certifier in
# the map's filter. `bodies` lists the certifier keys the map filters on.
BADATZ_SOURCE = "badatz"
MATCH_RADIUS_M = 120
_NAME_NOISE_RE = re.compile(r'בע"?מ|למהדרין|מהדרין|[\"\'׳״`().,!/&+]')
_DASH_RE = re.compile(r"\s*[-–]\s+|\s+[-–]\s*")


def body_key(authority: str | None) -> str:
    return "tzohar" if "צהר" in (authority or "") else "rabbinate"


_QUOTES_RE = re.compile(r"[\"'׳״`]")
_NAME_STOPWORDS = {"כשר"}


def _name_tokens(name: str) -> set[str]:
    core = _DASH_RE.split(name or "")[0]  # "110 בורגר - שער העיר - בית שמש" -> "110 בורגר"
    core = _QUOTES_RE.sub("", core.lower())  # "יודל'ה" -> "יודלה"
    core = _NAME_NOISE_RE.sub(" ", core)
    # spelling variants: "מאפיית"/"מאפית", "קוואמי"/"קואמי"
    core = core.replace("יי", "י").replace("וו", "ו")
    return {t for t in core.split() if len(t) >= 2 and t not in _NAME_STOPWORDS}


def names_match(a: str, b: str) -> bool:
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return False
    common = ta & tb
    # all of the shorter name's words, or at least two shared words
    return common == min(ta, tb, key=len) or len(common) >= 2


def _distance_m(lat1, lng1, lat2, lng2) -> float:
    dy = (lat2 - lat1) * 111_320
    dx = (lng2 - lng1) * 111_320 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy)


def merge_private_hechsher(rows: list[dict]) -> tuple[list[dict], int]:
    others = [r for r in rows if r["source_id"] != BADATZ_SOURCE]
    badatz = [r for r in rows if r["source_id"] == BADATZ_SOURCE]
    grid: dict[tuple[int, int], list[dict]] = {}
    for r in others:
        r["bodies"] = body_key(r["certifying_authority"])
        grid.setdefault((int(r["lat"] * 500), int(r["lng"] * 500)), []).append(r)

    kept, merged = list(others), 0
    for b in badatz:
        cell = (int(b["lat"] * 500), int(b["lng"] * 500))
        candidates = [
            r for dy in (-1, 0, 1) for dx in (-1, 0, 1)
            for r in grid.get((cell[0] + dy, cell[1] + dx), [])
            if names_match(b["name_raw"], r["name_raw"])
        ]
        candidates = [
            (d, r) for r in candidates
            if (d := _distance_m(b["lat"], b["lng"], r["lat"], r["lng"])) <= MATCH_RADIUS_M
        ]
        if not candidates:
            b["bodies"] = "badatz"
            kept.append(b)
            continue
        _, target = min(candidates, key=lambda c: c[0])
        if "badatz" not in target["bodies"].split(","):
            target["bodies"] += ",badatz"
            target["also_certified"] = b["certifying_authority"]
            target["also_certified_url"] = b["source_url"]
        merged += 1
    return kept, merged


if __name__ == "__main__":
    count = export()
    print(f"exported {count} businesses to {OUTPUT_PATH}", file=sys.stderr)

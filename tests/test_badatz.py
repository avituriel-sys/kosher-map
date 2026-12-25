"""Badatz Beit Yosef collector, and the export's merge of businesses that
hold both a Badatz and a local certificate."""

from pathlib import Path

import pytest

from collectors.badatz import collector
from collectors.common.schema import CollectorError
from scripts.export_map_data import merge_private_hechsher, names_match

FIXTURE = (Path(__file__).parent / "fixtures" / "badatz" / "map.html").read_text(encoding="utf-8")


@pytest.fixture
def records(monkeypatch):
    monkeypatch.setattr(collector, "_get", lambda session, url: FIXTURE)
    monkeypatch.setattr(collector, "MIN_EXPECTED_LISTINGS", 5)
    return collector.collect(geocode=False)


def test_only_the_chosen_types_are_kept(records):
    # 3 listings per icon in the fixture; factories, wine and shops left out
    assert records
    assert {r["category_canonical"] for r in records} <= {
        "restaurant", "pizzeria", "cafe", "falafel_shawarma", "sushi_asian",
        "bakery_patisserie", "event_hall", "catering", "greengrocer",
    }
    assert all(r["supervision_level"] == "badatz" for r in records)
    assert all(r["certifying_authority"] == 'בד"ץ בית יוסף' for r in records)


def test_published_coordinates_and_city(records):
    located = [r for r in records if r["lat"] is not None]
    assert located and all(r["location_source"] == "published" for r in located)
    assert all(r["city"] and r["city"] != "אחר" for r in records)


def test_unknown_icon_is_refused(monkeypatch):
    monkeypatch.setattr(collector, "_get", lambda s, u: FIXTURE.replace("i26.png", "i99.png"))
    monkeypatch.setattr(collector, "MIN_EXPECTED_LISTINGS", 5)
    with pytest.raises(CollectorError):
        collector.collect(geocode=False)


def test_a_short_list_is_refused(monkeypatch):
    monkeypatch.setattr(collector, "_get", lambda s, u: FIXTURE)
    with pytest.raises(CollectorError):
        collector.collect(geocode=False)  # real threshold: 1,000


def _row(source, name, lat, lng, authority="המועצה הדתית אבן יהודה"):
    return {"source_id": source, "source_record_id": name, "name_raw": name, "lat": lat,
            "lng": lng, "certifying_authority": authority, "source_url": "u"}


def test_names_match():
    assert names_match("בוטיק סנטרל - אחוזה", "בוטיק סנטרל")
    assert names_match("110 בורגר – שער העיר – בית שמש", "110 בורגר")
    assert not names_match("פיצה האט - חולון", "דומינוס פיצה")


def test_merge_attaches_badatz_to_the_nearby_same_business():
    rows = [
        _row("even_yehuda", "בוטיק סנטרל", 32.2698, 34.8889),
        _row("badatz", "בוטיק סנטרל - אבן יהודה", 32.2699, 34.8890, 'בד"ץ בית יוסף'),
        _row("badatz", "בוטיק סנטרל - ירושלים", 31.78, 35.21, 'בד"ץ בית יוסף'),  # far: separate
        _row("tlv", "פיצה האט", 32.0800, 34.7800, "רבנות תל אביב"),
        _row("badatz", "דומינוס פיצה", 32.0801, 34.7801, 'בד"ץ בית יוסף'),  # near, other name
    ]
    kept, merged = merge_private_hechsher(rows)
    assert merged == 1
    assert len(kept) == 4
    boutique = next(r for r in kept if r["source_id"] == "even_yehuda")
    assert boutique["bodies"] == "rabbinate,badatz"
    assert boutique["also_certified"] == 'בד"ץ בית יוסף'
    assert {r["bodies"] for r in kept if r["source_id"] == "badatz"} == {"badatz"}


def test_names_match_spelling_variants():
    assert names_match("יודל'ה מתוקים", "יודלה מתוקים / שכטרמן")
    assert names_match("מאפיית המשפחה - רמת השרון", "מאפית המשפחה")
    assert names_match("כשר קפה קפה - תל אביב", "קפה קפה סניף קניון עזריאלי")

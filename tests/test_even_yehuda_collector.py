"""Even Yehuda: records from the browser-saved list (data/manual/)."""

import json

import pytest

from collectors.common.schema import CollectorError
from collectors.even_yehuda import collector


@pytest.fixture
def records():
    return collector.collect(geocode=False)


def test_saved_list_gives_one_record_per_listing_with_an_address(records):
    saved = json.loads(collector.DEFAULT_LIST_PATH.read_text(encoding="utf-8"))["items"]
    assert len(records) == sum(1 for item in saved if item[1])
    assert len({r["source_record_id"] for r in records}) == len(records)


def test_supervision_kosher_type_and_no_supervisor_details(records):
    assert {r["supervision_level"] for r in records} == {"regular", "mehadrin"}
    carrefour = next(r for r in records if r["name_raw"] == "סופר קרפור")
    assert carrefour["kosher_type"] == ["meat", "dairy", "parve"]
    assert all(r["supervisor_name"] is None and r["supervisor_phone"] is None for r in records)


def test_city_comes_from_the_address(records):
    by_name = {r["name_raw"]: r for r in records}
    assert by_name["פטיסארט"]["city"] == "נתניה"
    assert by_name["צ'ופצ'יק קפה"]["city"] == "בית יהושע"
    assert by_name["סימאקי אבן יהודה"]["city"] == "אבן יהודה"
    assert by_name["יקב מונד"]["city"] == "משמרת"


def test_an_empty_saved_list_is_refused(tmp_path):
    path = tmp_path / "list.json"
    path.write_text(json.dumps({"items": []}), encoding="utf-8")
    with pytest.raises(CollectorError):
        collector.collect(list_path=path, geocode=False)


def test_google_maps_lookup_supplies_position_and_type(records):
    bernoulli = next(r for r in records if r["name_raw"] == "מאפיית ברנולי")
    assert bernoulli["lat"] is not None and bernoulli["location_source"] == "geocoded"
    assert bernoulli["location_confidence"] == "medium"
    assert bernoulli["category_canonical"] == "bakery_patisserie"
    # Two listings share a name; the lookup key includes the address.
    tlia = [r for r in records if r["name_raw"] == "גן אירועים תליה"]
    assert {r["category_canonical"] for r in tlia} == {"event_hall", "other"}

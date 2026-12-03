"""
tests/test_static_source_lookup.py — the shared machinery behind the bundled
CoFID, AFCD and CIQUAL tables (numa_app/services/static_source_lookup.py),
on a three-food dataset of its own, so every field can be pinned exactly.
Added in the 2026-12-02 mutation round (59 survivors: few fields pinned,
the id range's ends untested, and a missing data file's fallback).

Docs: README-numa-documentation.md, Test Suite.
"""
import hashlib
import json

import pytest

from numa_app.services.static_source_lookup import StaticSource

_BASE = -5_000_000_000


@pytest.fixture()
def source(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps([
        {"food_code": "A1", "name": "Beans, baked", "nutrients": {"protein_g": 5.0}},
        {"food_code": "A2", "name": "", "nutrients": {}},
        {"food_code": 77, "name": "Black beans, boiled", "nutrients": {"protein_g": 8.9, "fiber_g": 8.7}},
    ]), encoding="utf-8")
    return StaticSource(path, _BASE, "Test table")


def _id(code) -> int:
    return _BASE - int(hashlib.md5(str(code).encode()).hexdigest()[:8], 16) % 1_000_000_000


def test_food_id_is_the_documented_hash_bucket(source):
    assert source.food_id("A1") == _id("A1") and source.food_id(77) == _id(77)


def test_the_id_range_ends(source):
    assert source.is_id(_BASE) and source.is_id(_BASE - 1_000_000_000)
    assert not source.is_id(_BASE + 1) and not source.is_id(_BASE - 1_000_000_001)


def test_search_every_field_and_the_page_size(source):
    assert source.search_foods("BEANS") == [
        {"fdcId": _id("A1"), "description": "Beans, baked", "dataType": "Test table",
         "brandOwner": None, "brandName": None, "_static_code": "A1"},
        {"fdcId": _id(77), "description": "Black beans, boiled", "dataType": "Test table",
         "brandOwner": None, "brandName": None, "_static_code": 77},
    ]
    assert [r["_static_code"] for r in source.search_foods("beans", page_size=1)] == ["A1"]
    assert source.search_foods("  ") == []


def test_detail_every_field(source):
    hit = source.search_foods("black")[0]
    detail = source.get_food_detail(hit)
    assert detail == {
        "fdcId": _id(77), "name": "Black beans, boiled", "dataType": "Test table", "brand": None,
        "servingSize": None, "servingUnit": None, "householdServing": None,
        "nutrients": {"protein_g": 8.9, "fiber_g": 8.7}, "portions": [], "_static_code": 77,
    }
    detail["nutrients"]["protein_g"] = 0          # a copy: the table itself is unchanged
    assert source.get_food_detail(hit)["nutrients"]["protein_g"] == 8.9


def test_detail_without_a_description_takes_the_tables_name(source):
    assert source.get_food_detail({"_static_code": "A1"})["name"] == "Beans, baked"


def test_detail_without_a_code_keeps_the_given_id(source):
    d = source.get_food_detail({"fdcId": -5, "description": "X"})
    assert (d["fdcId"], d["nutrients"], d["_static_code"]) == (-5, {}, None)
    assert source.get_food_detail({})["name"] == "Unknown"


def test_by_id(source):
    assert source.get_food_detail_by_id(_id(77))["name"] == "Black beans, boiled"
    assert source.get_food_detail_by_id(_id("nope")) is None


def test_names_and_foods_for_ranking(source):
    assert source.all_names() == ["Beans, baked", "Black beans, boiled"]
    foods = source.all_foods()
    assert [f["fdc_id"] for f in foods] == [_id("A1"), _id("A2"), _id(77)]
    assert foods[1]["name"] == ""


def test_a_missing_data_file_finds_nothing(tmp_path):
    empty = StaticSource(tmp_path / "missing.json", _BASE, "Test table")
    assert (empty.search_foods("beans"), empty.all_names(), empty.get_food_detail_by_id(_id(77))) == ([], [], None)

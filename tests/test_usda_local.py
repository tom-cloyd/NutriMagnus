"""
Tests for usda_local.py (NuMa's bundled copy of USDA SR Legacy and
Foundation Foods, usda_data.json), scripts/build_usda_data.py (which builds
it), and where the web app uses it: the offline fallback in
_fetch_uncached_food_detail() and Foods rich in…'s USDA list and Add to cache.
"""
import json
import zipfile

import pytest

pytestmark = pytest.mark.usefixtures("usda_table")
from fastapi.testclient import TestClient

import db as _db
import usda as _usda
import usda_local
from numa_app.services import rich_in
from scripts import build_usda_data as build


@pytest.fixture()
def client() -> TestClient:
    from web import backend
    return TestClient(backend.app)


def _first(data_type: str) -> dict:
    return next(f for f in usda_local.all_foods() if f["data_type"] == data_type)


# ── the shipped table ────────────────────────────────────────────────────────

def test_shipped_table_holds_both_datasets_under_real_fdc_ids() -> None:
    src = usda_local.sources()
    assert src["sr_legacy"] == "2018-04" and src["foundation"]
    foods = usda_local.all_foods()
    kinds = {f["data_type"] for f in foods}
    assert kinds == {"SR Legacy", "Foundation"}
    assert len(foods) > 8000
    assert all(f["fdc_id"] > 0 for f in foods)
    assert len({f["fdc_id"] for f in foods}) == len(foods)
    # most carry amino acids, which is why the table is here
    assert sum(_usda.has_amino_acid_data(f["nutrients"]) for f in foods) > 5000


def test_detail_has_get_food_detail_shape_and_is_a_copy() -> None:
    food = _first("SR Legacy")
    detail = usda_local.get_food_detail_by_id(food["fdc_id"])
    assert detail["fdcId"] == food["fdc_id"] and detail["name"] == food["name"]
    assert detail["dataType"] == "SR Legacy" and detail["category"] == food["category"]
    detail["nutrients"]["calories"] = -1
    assert food["nutrients"].get("calories") != -1
    assert usda_local.get_food_detail_by_id(-5) is None
    assert usda_local.has(food["fdc_id"]) and not usda_local.has(-5)


def test_search_needs_every_word() -> None:
    hits = usda_local.search_foods("lentils boiled", page_size=50)
    assert hits and all("lentils" in h["description"].lower() and "boiled" in h["description"].lower()
                        for h in hits)
    assert usda_local.search_foods("   ") == []


def test_no_data_file_finds_nothing(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(usda_local, "_DATA_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(usda_local, "_data_cache", None)
    monkeypatch.setattr(usda_local, "_index_cache", None)
    assert usda_local.all_foods() == [] and usda_local.sources() == {}
    assert usda_local.get_food_detail_by_id(171477) is None


# ── the build script (no network) ────────────────────────────────────────────

_RAW = {
    "fdcId": 999001, "description": "Test beans, boiled", "dataType": "SR Legacy",
    "foodCategory": {"description": "Legume and Legume Products"},
    "foodNutrients": [
        {"nutrient": {"id": 1003, "number": "203"}, "amount": 9.0},
        {"nutrient": {"id": 1008, "number": "208"}, "amount": 116.0},
        {"nutrient": {"id": 1089, "number": "303"}, "amount": 3.3},
    ],
    "foodPortions": [{"amount": 1, "modifier": "cup", "gramWeight": 198.0,
                      "measureUnit": {"name": "undetermined"}}],
}


def _zip(path, top_key, records):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(path.stem + ".json", json.dumps({top_key: records}))
    return path


def test_build_converts_with_the_api_parser(tmp_path) -> None:
    sr = _zip(tmp_path / "FoodData_Central_sr_legacy_food_json_2018-04.zip", "SRLegacyFoods", [_RAW])
    fo = _zip(tmp_path / "FoodData_Central_foundation_food_json_2026-10-29.zip", "FoundationFoods",
              [{**_RAW, "fdcId": 999002, "dataType": "Foundation", "description": "Test kale"}])
    out = tmp_path / "usda_data.json"
    build.build(sr, fo, out)
    data = json.loads(out.read_text())
    assert data["sources"] == {"sr_legacy": "2018-04", "foundation": "2026-10-29"}
    beans = data["foods"][0]
    assert beans == {"fdc_id": 999001, "name": "Test beans, boiled", "data_type": "SR Legacy",
                     "category": _usda.parse_food(_RAW).get("category"),
                     "nutrients": _usda.parse_food(_RAW)["nutrients"],
                     "portions": [{"description": "cup", "gram_weight": 198.0}]}
    assert beans["nutrients"]["iron_mg"] == 3.3
    assert [f["fdc_id"] for f in data["foods"]] == [999001, 999002]
    assert build.bundled_sources(out)["foundation"] == "2026-10-29"


def test_latest_foundation_release_reads_the_download_page() -> None:
    page = ('<a href="fdc-datasets/FoodData_Central_foundation_food_json_2025-12-18.zip">'
            '<a href="fdc-datasets/FoodData_Central_foundation_food_json_2026-10-29.zip">'
            '<a href="fdc-datasets/FoodData_Central_foundation_food_csv_2027-01-01.zip">')
    assert build.latest_foundation_release(page) == "2026-10-29"
    assert build.latest_foundation_release("nothing here") is None


def test_check_reports_a_newer_release(monkeypatch, capsys) -> None:
    monkeypatch.setattr(build, "_fetch", lambda url: (
        b"FoodData_Central_foundation_food_json_2099-04-30.zip"))
    assert build.main(["--check"]) == 1
    assert "2099-04-30" in capsys.readouterr().out
    monkeypatch.setattr(build, "_fetch", lambda url: (
        f"FoodData_Central_foundation_food_json_{usda_local.sources()['foundation']}.zip".encode()))
    assert build.main(["--check"]) == 0


# ── the web app ──────────────────────────────────────────────────────────────

def _usda_down(monkeypatch) -> None:
    def fail(*_a, **_k):
        raise _usda.USDAError("no network")
    monkeypatch.setattr(_usda, "online_food_detail", fail)


def test_sr_legacy_and_foundation_never_go_online(monkeypatch) -> None:
    """usda.get_food_detail() answers from the bundled copy for any food in
    it; only other USDA foods (Branded) go to the API."""
    import usda_api
    calls = []
    monkeypatch.setattr(usda_api, "get_food_detail", lambda fid: calls.append(fid) or {"fdcId": fid})
    monkeypatch.setattr(_usda, "online_food_detail", usda_api.get_food_detail)
    for kind in ("SR Legacy", "Foundation"):
        food = _first(kind)
        assert _usda.get_food_detail(food["fdc_id"])["name"] == food["name"]
    assert calls == []
    assert _usda.get_food_detail(99_999_999) == {"fdcId": 99_999_999}   # a branded id: online
    assert calls == [99_999_999]


def test_search_takes_sr_legacy_and_foundation_from_disk_and_only_branded_online(monkeypatch) -> None:
    from web import backend
    asked = []

    def online(query, page_size=15, data_types=None):
        asked.append(data_types)
        return [{"fdcId": 99_000_001, "description": "Lentil chips", "dataType": "Branded"}]
    monkeypatch.setattr(_usda, "search_foods", online)
    rows = backend._fetch_usda_candidates("lentils", 25)
    assert asked == [["Branded"]]
    kinds = [r["dataType"] for r in rows]
    assert kinds[-1] == "Branded" and set(kinds[:-1]) <= {"SR Legacy", "Foundation"} and len(kinds) > 5


def test_search_with_no_internet_shows_local_results_and_says_so(client, monkeypatch) -> None:
    def offline(*_a, **_k):
        raise _usda.USDAError("Connection failed")
    monkeypatch.setattr(_usda, "search_foods", offline)
    from web import backend
    backend._live_search_cache.clear()
    resp = client.get("/food/search-api-results", params={"query": "lentils raw"})
    assert resp.status_code == 200
    assert "Lentils, raw" in resp.text                       # from the bundled copy
    from urllib.parse import unquote
    assert unquote(resp.headers["X-Numa-Offline"]) == "USDA branded foods"
    page = client.get("/food/search", params={"query": "lentils raw"}).text
    assert 'id="offline-search-banner"' in page


def test_a_search_with_everything_reachable_shows_no_offline_message(client, monkeypatch) -> None:
    monkeypatch.setattr(_usda, "search_foods", lambda *a, **k: [])
    from web import backend
    backend._live_search_cache.clear()
    assert "X-Numa-Offline" not in client.get("/food/search-api-results", params={"query": "lentils"}).headers
    banner = client.get("/").text.split('id="offline-search-banner"')[1].split(">")[0]
    assert "hidden" in banner


def test_search_marks_amino_acid_data_from_the_bundled_copy(monkeypatch) -> None:
    from web import backend
    monkeypatch.setattr(_usda, "search_foods", lambda *a, **k: [])
    backend._live_search_cache.clear()
    rows = backend._external_food_search_results("lentils raw", set(), "lentils raw", "relevance",
                                                 sources=["usda"])
    lentils = next(r for r in rows if r["name"] == "Lentils, raw")
    assert lentils["aa"] == _usda.aa_indicator(usda_local.get_food_detail_by_id(lentils["fdc_id"])["nutrients"])


def test_rich_in_lists_usda_foods_and_adds_one_offline(client, monkeypatch) -> None:
    _usda_down(monkeypatch)   # the bundled copy needs no network
    page = client.get("/analysis/rich-in", params={"nutrient": "aa_lysine_g", "limit": 100}).text
    assert "SR Legacy" in page or "Foundation" in page
    import re
    ids = [int(i) for i in re.findall(r'name="fdc_id" value="(\d+)"', page)]
    assert ids, "no USDA food offered"
    resp = client.post("/analysis/rich-in/add", data={"fdc_id": ids[0], "query": "nutrient=aa_lysine_g"},
                       follow_redirects=True)
    assert resp.status_code == 200 and f"U{ids[0]}" in resp.text
    with _db.get_db() as conn:
        assert _db.get_cached_food(conn, ids[0])["data_type"] in ("SR Legacy", "Foundation")


def test_rich_in_skips_impossible_amino_acid_figures(client) -> None:
    page = client.get("/analysis/rich-in", params={"nutrient": "aa_lysine_g", "limit": 100}).text
    assert 'id="rich-in-skipped"' in page
    assert "Mushroom, crimini" not in page.split('id="rich-in-skipped"')[1].split("</p>", 1)[1]


def test_implausible_and_category_filters() -> None:
    assert rich_in.implausible({"protein_g": 3.0, "aa_lysine_g": 1.8}, "aa_lysine_g")
    assert rich_in.implausible({"aa_lysine_g": 0.1}, "aa_lysine_g")              # no protein to check
    assert not rich_in.implausible({"protein_g": 20.0, "aa_lysine_g": 1.6}, "aa_lysine_g")
    assert not rich_in.implausible({"protein_g": 1.0, "iron_mg": 50.0}, "iron_mg")
    assert rich_in.hidden_by_filter({"name": "Pepper, black", "category": "Spices and Herbs"})
    assert rich_in.hidden_by_filter({"name": "Radishes, oriental, dried",
                                     "category": "Vegetables and Vegetable Products"})
    assert not rich_in.hidden_by_filter({"name": "Potatoes, au gratin, dry mix, prepared with water",
                                         "category": "Vegetables and Vegetable Products"})
    assert not rich_in.hidden_by_filter({"name": "Cinnamon buns, frosted", "category": "Baked Products"})


def test_rich_in_estimates_missing_calories_for_per_kcal() -> None:
    n = {"protein_g": 10.0, "carbs_g": 0.0, "fat_g": 0.0, "iron_mg": 2.0}   # ~40 kcal
    assert rich_in.score(n, "iron_mg", "kcal") == pytest.approx(5.0, rel=0.05)


# ── when to suggest a personal USDA key ──────────────────────────────────────

def _http_429(monkeypatch):
    import urllib.error
    import usda_api

    def raise_429(req, timeout=10):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(usda_api.urllib.request, "urlopen", raise_429)


def test_demo_key_limit_is_told_apart_from_other_failures(monkeypatch) -> None:
    import usda_api
    _http_429(monkeypatch)
    monkeypatch.setattr(usda_api, "get_api_key", lambda: None)
    with pytest.raises(_usda.USDAError) as shared:
        usda_api._get("foods/search", {})
    assert _usda.demo_limit_hit(shared.value) and "Settings → 6" in str(shared.value)
    monkeypatch.setattr(usda_api, "get_api_key", lambda: "MYOWNKEY")
    with pytest.raises(_usda.USDAError) as own:
        usda_api._get("foods/search", {})
    assert not _usda.demo_limit_hit(own.value)            # a personal key: nothing to suggest
    assert not _usda.demo_limit_hit(_usda.USDAError("Network error: no route"))


def test_search_that_hits_the_demo_limit_suggests_a_key_not_the_internet(client, monkeypatch) -> None:
    import usda_api
    _http_429(monkeypatch)
    monkeypatch.setattr(usda_api, "get_api_key", lambda: None)
    monkeypatch.setattr(_usda, "search_foods", usda_api.search_foods)
    from web import backend
    backend._live_search_cache.clear()
    resp = client.get("/food/search-api-results", params={"query": "lentils raw"})
    assert resp.headers.get("X-Numa-Usda-Key") == "1"
    assert "X-Numa-Offline" not in resp.headers
    assert "Lentils, raw" in resp.text                    # the bundled foods still listed
    banner = client.get("/").text.split('id="usda-key-banner"')[1].split(">")[0]
    assert "hidden" in banner                             # nothing to suggest on an ordinary page

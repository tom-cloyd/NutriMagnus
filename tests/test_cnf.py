"""
Tests for cnf_api.py — id assignment, local name-search over a mocked food
list, and nutrient mapping. All network calls are mocked via _http_get, so
none of this hits the real Canadian Nutrient File API.
"""

import pytest

import cnf_api as _cnf


@pytest.fixture(autouse=True)
def no_cnf():
    """Shadow conftest's autouse no_cnf stub for this file only — these tests
    exercise the real cnf_api functions, with the network mocked via
    _http_get instead of the whole module being stubbed out."""
    yield


@pytest.fixture(autouse=True)
def reset_food_list_cache():
    """_food_list() caches its result at module scope — reset it around every
    test so one test's mocked data can't leak into the next."""
    _cnf.__dict__["_food_list_cache"] = None
    yield
    _cnf.__dict__["_food_list_cache"] = None


@pytest.fixture(autouse=True)
def reset_nutrient_symbol_cache():
    """_nutrient_symbols() caches its result at module scope too — same
    reset-around-every-test reasoning as reset_food_list_cache above."""
    _cnf.__dict__["_nutrient_symbol_cache"] = None
    yield
    _cnf.__dict__["_nutrient_symbol_cache"] = None


SAMPLE_FOODS = [
    {"food_code": 1704, "food_description": "Banana, raw"},
    {"food_code": 1705, "food_description": "Banana, dehydrated, or banana powder"},
    {"food_code": 2, "food_description": "Chicken, broiler, breast, meat only, cooked, roasted"},
]

# The real /nutrientamount/ endpoint (found live, TESTING-ROADMAP.md item #1,
# 2026-09-11) carries only a numeric nutrient_name_id, NOT a nutrient_symbol
# field — despite what this module was originally written against. The
# symbol only exists in the separate /nutrientname/ reference table below,
# joined by nutrient_name_id. IDs here are arbitrary but distinct/consistent
# with SAMPLE_NUTRIENT_NAMES.
SAMPLE_NUTRIENT_AMOUNTS = [
    {"nutrient_name_id": 1, "nutrient_value": 89.0},     # KCAL
    {"nutrient_name_id": 2, "nutrient_value": 1.09},     # PROT
    {"nutrient_name_id": 3, "nutrient_value": 22.8},     # CARB
    {"nutrient_name_id": 4, "nutrient_value": 0.0091},   # TRP
    {"nutrient_name_id": 5, "nutrient_value": 0.0678},   # LEU
    {"nutrient_name_id": 6, "nutrient_value": 0.027},    # 18:3undiff
    {"nutrient_name_id": 7, "nutrient_value": 999.0},    # unmapped symbol
    {"nutrient_name_id": 8, "nutrient_value": None},     # CA — null value, must be skipped not crash
    {"nutrient_name_id": 999, "nutrient_value": 1.0},    # id with no entry in SAMPLE_NUTRIENT_NAMES at all
]

SAMPLE_NUTRIENT_NAMES = [
    {"nutrient_name_id": 1, "nutrient_symbol": "KCAL"},
    {"nutrient_name_id": 2, "nutrient_symbol": "PROT"},
    {"nutrient_name_id": 3, "nutrient_symbol": "CARB"},
    {"nutrient_name_id": 4, "nutrient_symbol": "TRP"},
    {"nutrient_name_id": 5, "nutrient_symbol": "LEU"},
    {"nutrient_name_id": 6, "nutrient_symbol": "18:3undiff"},
    {"nutrient_name_id": 7, "nutrient_symbol": "SOME_UNMAPPED_SYMBOL"},
    {"nutrient_name_id": 8, "nutrient_symbol": "CA"},
]


def _mock_cnf_http_get(monkeypatch):
    """Route the two CNF detail endpoints to their respective sample data,
    matching how get_food_detail() actually calls _http_get twice."""
    def fake(url):
        if "nutrientname" in url:
            return SAMPLE_NUTRIENT_NAMES
        if "nutrientamount" in url:
            return SAMPLE_NUTRIENT_AMOUNTS
        return SAMPLE_FOODS
    monkeypatch.setattr(_cnf, "_http_get", fake)


class TestIdAssignment:
    def test_round_trip(self):
        fdc_id = _cnf.cnf_id(1704)
        assert _cnf.is_cnf_id(fdc_id)

    def test_distinct_codes_distinct_ids(self):
        assert _cnf.cnf_id(1704) != _cnf.cnf_id(1705)

    def test_in_reserved_range(self):
        # See numa_app.services.food_ids._SYNTHETIC_ID_RANGES: CNF reserved
        # -4_000_000_000 .. -3_000_000_000.
        fdc_id = _cnf.cnf_id(1704)
        assert -4_000_000_000 <= fdc_id <= -3_000_000_000

    def test_not_off_range(self):
        import openfoodfacts as _off
        fdc_id = _cnf.cnf_id(1704)
        assert not _off.is_off_id(fdc_id)

    def test_positive_usda_id_not_cnf_id(self):
        assert not _cnf.is_cnf_id(12345)


class TestSearchFoods:
    def test_matches_by_substring(self, monkeypatch):
        monkeypatch.setattr(_cnf, "_http_get", lambda url: SAMPLE_FOODS)
        results = _cnf.search_foods("banana")
        assert len(results) == 2
        assert all("banana" in r["description"].lower() for r in results)

    def test_all_query_words_must_match(self, monkeypatch):
        monkeypatch.setattr(_cnf, "_http_get", lambda url: SAMPLE_FOODS)
        results = _cnf.search_foods("banana dehydrated")
        assert len(results) == 1
        assert results[0]["description"] == "Banana, dehydrated, or banana powder"

    def test_no_match_returns_empty(self, monkeypatch):
        monkeypatch.setattr(_cnf, "_http_get", lambda url: SAMPLE_FOODS)
        assert _cnf.search_foods("nonexistent food xyz") == []

    def test_empty_query_returns_empty(self, monkeypatch):
        monkeypatch.setattr(_cnf, "_http_get", lambda url: SAMPLE_FOODS)
        assert _cnf.search_foods("") == []

    def test_result_shape(self, monkeypatch):
        monkeypatch.setattr(_cnf, "_http_get", lambda url: SAMPLE_FOODS)
        r = _cnf.search_foods("banana")[0]
        assert r["_from_cnf"] is True
        assert r["dataType"] == "Canadian Nutrient File"
        assert _cnf.is_cnf_id(r["fdcId"])

    def test_respects_page_size(self, monkeypatch):
        monkeypatch.setattr(_cnf, "_http_get", lambda url: SAMPLE_FOODS)
        assert len(_cnf.search_foods("banana", page_size=1)) == 1

    def test_network_error_returns_empty(self, monkeypatch):
        def _raise(url):
            raise _cnf.CNFError("network error")
        monkeypatch.setattr(_cnf, "_http_get", _raise)
        assert _cnf.search_foods("banana") == []

    def test_food_list_fetched_once(self, monkeypatch):
        calls = []
        def _tracked(url):
            calls.append(url)
            return SAMPLE_FOODS
        monkeypatch.setattr(_cnf, "_http_get", _tracked)
        _cnf.search_foods("banana")
        _cnf.search_foods("chicken")
        assert len(calls) == 1


class TestGetFoodDetail:
    def test_maps_known_symbols(self, monkeypatch):
        _mock_cnf_http_get(monkeypatch)
        detail = _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        assert detail["nutrients"]["calories"] == pytest.approx(89.0)
        assert detail["nutrients"]["protein_g"] == pytest.approx(1.09)
        assert detail["nutrients"]["carbs_g"] == pytest.approx(22.8)
        assert detail["nutrients"]["aa_tryptophan_g"] == pytest.approx(0.0091)
        assert detail["nutrients"]["aa_leucine_g"] == pytest.approx(0.0678)

    def test_resolves_via_nutrient_name_id_not_a_symbol_field(self, monkeypatch):
        # The regression this whole class exists to guard: TESTING-ROADMAP.md
        # item #1 (2026-09-11) found live that /nutrientamount/ items carry
        # only nutrient_name_id, never a "nutrient_symbol" key — every CNF
        # food lookup was silently returning zero nutrients as a result.
        # SAMPLE_NUTRIENT_AMOUNTS above deliberately has no "nutrient_symbol"
        # key on any item, so this test only passes if resolution genuinely
        # goes through the /nutrientname/ id->symbol table, not a shortcut.
        assert all("nutrient_symbol" not in item for item in SAMPLE_NUTRIENT_AMOUNTS)
        _mock_cnf_http_get(monkeypatch)
        detail = _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        assert detail["nutrients"] != {}
        assert detail["nutrients"]["protein_g"] == pytest.approx(1.09)

    def test_nutrient_name_id_missing_from_reference_table_ignored(self, monkeypatch):
        # nutrient_name_id 999 has no matching row in SAMPLE_NUTRIENT_NAMES —
        # must be silently skipped, not crash.
        _mock_cnf_http_get(monkeypatch)
        detail = _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        assert 1.0 not in detail["nutrients"].values()

    def test_nutrient_symbol_table_fetched_once(self, monkeypatch):
        calls = []
        def fake(url):
            calls.append(url)
            if "nutrientname" in url:
                return SAMPLE_NUTRIENT_NAMES
            return SAMPLE_NUTRIENT_AMOUNTS
        monkeypatch.setattr(_cnf, "_http_get", fake)
        _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1705})
        name_calls = [u for u in calls if "nutrientname" in u]
        assert len(name_calls) == 1, "the small static reference table should only be fetched once per process"

    def test_g_to_mg_conversion_for_omega3(self, monkeypatch):
        _mock_cnf_http_get(monkeypatch)
        detail = _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        assert detail["nutrients"]["omega3_ala_mg"] == pytest.approx(27.0)

    def test_unmapped_symbol_ignored(self, monkeypatch):
        _mock_cnf_http_get(monkeypatch)
        detail = _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        assert "SOME_UNMAPPED_SYMBOL" not in detail["nutrients"]
        assert set(detail["nutrients"]) <= set(v[0] for v in _cnf._NUTRIENT_MAP.values())

    def test_null_value_skipped_not_crashed(self, monkeypatch):
        _mock_cnf_http_get(monkeypatch)
        detail = _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        assert "calcium_mg" not in detail["nutrients"]

    def test_result_shape(self, monkeypatch):
        _mock_cnf_http_get(monkeypatch)
        detail = _cnf.get_food_detail({"description": "Banana, raw", "_cnf_code": 1704})
        assert detail["fdcId"] == _cnf.cnf_id(1704)
        assert detail["name"] == "Banana, raw"
        assert detail["dataType"] == "Canadian Nutrient File"
        assert detail["portions"] == []
        assert detail["_from_cnf"] is True

    def test_missing_code_raises(self):
        with pytest.raises(_cnf.CNFError):
            _cnf.get_food_detail({"description": "no code here"})


class TestGetFoodDetailById:
    def test_recovers_food_code_and_fetches_detail(self, monkeypatch):
        _mock_cnf_http_get(monkeypatch)
        fdc_id = _cnf.cnf_id(1704)
        detail = _cnf.get_food_detail_by_id(fdc_id)
        assert detail is not None
        assert detail["name"] == "Banana, raw"
        assert detail["nutrients"]["calories"] == pytest.approx(89.0)

    def test_unknown_id_returns_none(self, monkeypatch):
        monkeypatch.setattr(_cnf, "_http_get", lambda url: SAMPLE_FOODS)
        detail = _cnf.get_food_detail_by_id(_cnf.cnf_id(999999))
        assert detail is None

    def test_network_error_returns_none(self, monkeypatch):
        def _raise(url):
            raise _cnf.CNFError("network error")
        monkeypatch.setattr(_cnf, "_http_get", _raise)
        assert _cnf.get_food_detail_by_id(_cnf.cnf_id(1704)) is None


# ── Whole-output tests (mutation round 2026-12-02: a skipped list entry
# could become a stop, and most fields and the omega conversion were
# unpinned). ────────────────────────────────────────────────────────────

def _stub(monkeypatch, routes: dict):
    urls = []

    def fake(url):
        urls.append(url)
        for part, reply in routes.items():
            if part in url:
                if isinstance(reply, Exception):
                    raise reply
                return reply
        raise AssertionError(url)
    monkeypatch.setattr(_cnf, "_http_get", fake)
    return urls


class TestSearchWhole:
    def test_unusable_entries_are_skipped_and_the_rest_still_searched(self, monkeypatch):
        urls = _stub(monkeypatch, {"/food/?": [
            {"food_code": 1, "food_description": ""},           # no name
            {"food_description": "Beans, no code"},             # no code
            {"food_code": 2, "food_description": " Beans, kidney, red "},
            {"food_code": 3, "food_description": "Rice"},
            {"food_code": 4, "food_description": "Baked beans"},
        ]})
        assert _cnf.search_foods("BEANS") == [
            {"fdcId": _cnf.cnf_id(2), "description": "Beans, kidney, red", "dataType": "Canadian Nutrient File",
             "brandOwner": None, "brandName": None, "_from_cnf": True, "_cnf_code": 2},
            {"fdcId": _cnf.cnf_id(4), "description": "Baked beans", "dataType": "Canadian Nutrient File",
             "brandOwner": None, "brandName": None, "_from_cnf": True, "_cnf_code": 4},
        ]
        assert urls == [f"{_cnf._BASE_URL}/food/?type=json"]

    def test_a_reply_that_isnt_a_list_finds_nothing(self, monkeypatch):
        _stub(monkeypatch, {"/food/?": {"error": "x"}})
        assert _cnf.search_foods("beans") == []


class TestDetailWhole:
    def test_every_field_and_the_omega_conversion(self, monkeypatch):
        urls = _stub(monkeypatch, {
            "/nutrientamount/": [
                {"nutrient_name_id": 1, "nutrient_value": 21.5},   # PROT
                {"nutrient_name_id": 2, "nutrient_value": 0.25},   # EPA, g -> mg
                {"nutrient_name_id": 3, "nutrient_value": 7},      # not one NuMa keeps
                {"nutrient_name_id": 1, "nutrient_value": None},   # no value: the 21.5 stands
                {"nutrient_name_id": 4, "nutrient_value": "n/a"},  # unreadable
                {"nutrient_name_id": 5, "nutrient_value": 12},     # KCAL, after the bad ones
            ],
            "/nutrientname/": [
                {"nutrient_name_id": 1, "nutrient_symbol": "PROT"},
                {"nutrient_name_id": 2, "nutrient_symbol": "20:5n-3EPA"},
                {"nutrient_name_id": 3, "nutrient_symbol": "ODDITY"},
                {"nutrient_name_id": 4, "nutrient_symbol": "FAT"},
                {"nutrient_name_id": 5, "nutrient_symbol": "KCAL"},
                {"nutrient_symbol": "NO_ID"}, "junk",
            ],
        })
        assert _cnf.get_food_detail({"description": "Salmon", "_cnf_code": 42}) == {
            "fdcId": _cnf.cnf_id(42), "name": "Salmon", "dataType": "Canadian Nutrient File", "brand": None,
            "servingSize": None, "servingUnit": None, "householdServing": None,
            "nutrients": {"protein_g": 21.5, "omega3_epa_mg": 250.0, "calories": 12.0},
            "portions": [], "_from_cnf": True, "_cnf_code": 42,
        }
        assert urls[0] == f"{_cnf._BASE_URL}/nutrientamount/?type=json&id=42"

    def test_no_code_is_an_error(self):
        with pytest.raises(_cnf.CNFError, match="^missing CNF food_code$"):
            _cnf.get_food_detail({"description": "X"})

    def test_by_id_finds_the_food_in_the_cached_list(self, monkeypatch):
        _stub(monkeypatch, {"/food/?": [{"food_code": 42, "food_description": "Salmon"}],
                            "/nutrientamount/": [], "/nutrientname/": []})
        r = _cnf.get_food_detail_by_id(_cnf.cnf_id(42))
        assert (r["name"], r["_cnf_code"]) == ("Salmon", 42)
        assert _cnf.get_food_detail_by_id(_cnf.cnf_id(43)) is None

    def test_by_id_gives_none_when_the_detail_fails(self, monkeypatch):
        _stub(monkeypatch, {"/food/?": [{"food_code": 42, "food_description": "Salmon"}],
                            "/nutrientamount/": _cnf.CNFError("HTTP 500")})
        assert _cnf.get_food_detail_by_id(_cnf.cnf_id(42)) is None

    def test_the_id_range_ends(self):
        base = _cnf._CNF_ID_BASE
        assert _cnf.is_cnf_id(base) and _cnf.is_cnf_id(base - 1_000_000_000)
        assert not _cnf.is_cnf_id(base + 1) and not _cnf.is_cnf_id(base - 1_000_000_001)
        assert _cnf.cnf_id(1_000_000_005) == base - 5

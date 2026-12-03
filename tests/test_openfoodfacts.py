"""
Tests for openfoodfacts.py — nutrient-key mapping and product parsing.
_parse_product()/get_food_detail() never touch the network (a search result
already embeds the product's own nutriment data), so nothing here needs
mocking beyond the module's own no_off autouse fixture (which only stubs
search_foods/lookup_by_barcode, not the parsing path used here).
"""

import pytest

import openfoodfacts as _off


class TestParseProduct:
    def _off_result(self, nutriments: dict, fdc_id: int = -2000000001) -> dict:
        return {"fdcId": fdc_id, "_off_data": {
            "product_name": "Test Product",
            "brands": "TestBrand,OtherBrand",
            "code": "1234567890",
            "serving_size": "30 g",
            "nutriments": nutriments,
        }}

    def test_maps_every_nutrient_key_to_the_canonical_name(self):
        # A mutation-testing-adjacent finding (TESTING-ROADMAP.md item #1,
        # 2026-09-11): carbohydrates_100g mapped to "carb_g", not the
        # canonical "carbs_g" used everywhere else in the app (usda_api.py's
        # NUTRIENT_MAP, cnf_api.py, docs/claude/data-shapes.md's Nutrients Dict) —
        # every Open Food Facts food's carb value was silently unreadable
        # by the rest of the app. Caught only because a real fixture-
        # recording run surfaced it, not by any existing test. This test
        # pins every mapped key to its canonical name so a future typo like
        # this fails immediately instead of silently dropping data.
        nutriments = {
            "energy-kcal_100g": 200.0, "proteins_100g": 10.0, "fat_100g": 5.0,
            "carbohydrates_100g": 25.0, "fiber_100g": 3.0, "sugars_100g": 8.0,
            "saturated-fat_100g": 2.0, "monounsaturated-fat_100g": 1.5,
            "polyunsaturated-fat_100g": 0.8, "sodium_100g": 0.4,
            "calcium_100g": 0.1, "iron_100g": 0.002, "magnesium_100g": 0.03,
            "potassium_100g": 0.5, "zinc_100g": 0.001, "vitamin-c_100g": 0.01,
        }
        result = _off._parse_product(self._off_result(nutriments)["_off_data"], -1)
        expected = {
            "calories": 200.0, "protein_g": 10.0, "fat_g": 5.0, "carbs_g": 25.0,
            "fiber_g": 3.0, "sugar_g": 8.0, "saturated_fat_g": 2.0,
            "mono_fat_g": 1.5, "poly_fat_g": 0.8,
            "sodium_mg": pytest.approx(400.0), "calcium_mg": pytest.approx(100.0),
            "iron_mg": pytest.approx(2.0), "magnesium_mg": pytest.approx(30.0),
            "potassium_mg": pytest.approx(500.0), "zinc_mg": pytest.approx(1.0),
            "vitamin_c_mg": pytest.approx(10.0),
        }
        for key, value in expected.items():
            assert result["nutrients"].get(key) == value, f"missing/wrong: {key}"
        assert set(result["nutrients"].keys()) == set(expected.keys())

    def test_get_food_detail_matches_direct_parse(self):
        nutriments = {"proteins_100g": 12.0, "carbohydrates_100g": 30.0}
        off_result = self._off_result(nutriments)
        result = _off.get_food_detail(off_result)
        assert result["nutrients"]["protein_g"] == 12.0
        assert result["nutrients"]["carbs_g"] == 30.0
        assert result["fdcId"] == -2000000001

    def test_missing_nutrient_key_omitted(self):
        result = _off._parse_product(self._off_result({"proteins_100g": 5.0})["_off_data"], -1)
        assert result["nutrients"] == {"protein_g": 5.0}

    def test_unparseable_nutrient_value_skipped_not_crashed(self):
        result = _off._parse_product(
            self._off_result({"proteins_100g": "not a number"})["_off_data"], -1
        )
        assert "protein_g" not in result["nutrients"]


# ── Whole-output tests (mutation round 2026-12-02: 85 survivors in
# _parse_product(), none of its fields but the nutrient keys pinned) ──────

class TestParseProductWhole:
    def test_a_full_product_in_grams(self):
        p = {"product_name": "  Oat Crackers ", "brands": "Acme Foods, Acme Group", "code": "0123456789012",
             "serving_size": "30 g",
             "nutriments": {"proteins_100g": 10, "sodium_100g": 0.4, "fiber_100g": "n/a",
                            "energy-kcal_100g": None, "unknown_100g": 5}}
        assert _off._parse_product(p, -2000000007) == {
            "fdcId": -2000000007, "name": "Oat Crackers", "dataType": "Open Food Facts",
            "brand": "Acme Foods", "servingSize": 30.0, "servingUnit": "g",
            "householdServing": "30 g",
            "nutrients": {"protein_g": 10.0, "sodium_mg": 400.0},
            "portions": [{"description": "30 g", "gram_weight": 30.0}],
            "_from_off": True, "_off_code": "0123456789012",
        }

    def test_a_serving_that_isnt_in_grams_gives_no_portion(self):
        r = _off._parse_product({"product_name": "Milk", "serving_size": "1 cup (240ml)"}, -2000000001)
        assert (r["servingSize"], r["servingUnit"], r["householdServing"], r["portions"]) == (
            1.0, "cup", "1 cup (240ml)", [])

    @pytest.mark.parametrize("serving", ["28 GRAMS", "28gr", "28 Gram"])
    def test_every_spelling_of_grams_gives_a_portion(self, serving):
        r = _off._parse_product({"product_name": "X", "serving_size": serving}, -2000000001)
        assert r["portions"] == [{"description": serving, "gram_weight": 28.0}]

    def test_a_bare_product_has_safe_defaults(self):
        r = _off._parse_product({}, -2000000001)
        assert (r["name"], r["brand"], r["_off_code"], r["servingSize"], r["servingUnit"],
                r["householdServing"], r["nutrients"], r["portions"]) == (
            "Unknown", None, "", None, None, None, {}, [])

    def test_a_serving_with_no_number_is_ignored(self):
        r = _off._parse_product({"product_name": "X", "serving_size": "one bar"}, -2000000001)
        assert (r["servingSize"], r["servingUnit"], r["portions"]) == (None, None, [])


class TestOffId:
    def test_a_numeric_barcode_maps_to_its_last_nine_digits(self):
        assert _off.off_id("0123456789012") == _off._OFF_ID_BASE - 456789012
        assert _off.is_off_id(_off.off_id("0123456789012"))

    def test_a_non_numeric_code_still_gets_a_stable_id_in_range(self):
        a = _off.off_id("abc-123")
        assert a == _off.off_id("abc-123") and _off.is_off_id(a)

    def test_the_range_ends(self):
        base = _off._OFF_ID_BASE
        assert _off.is_off_id(base) and _off.is_off_id(base - 1_000_000_000)
        assert not _off.is_off_id(base + 1) and not _off.is_off_id(base - 1_000_000_001)


# ── search_foods() and lookup_by_barcode() with only the HTTP call stubbed.
# conftest's autouse no_off replaces both functions in every test, so they
# had never run under test (mutation round 2026-12-02). ──────────────────────────────────────

# Taken when this file is imported, before conftest's no_off replaces them.
_REAL_SEARCH_FOODS = _off.search_foods
_REAL_LOOKUP_BY_BARCODE = _off.lookup_by_barcode


def _fresh_off(monkeypatch, reply=None, error=False):
    """The module with its real search_foods()/lookup_by_barcode() back and
    only _http_get() stubbed. (A second copy of the module would work too,
    but mutmut doesn't count calls through one.)"""
    mod = _off
    monkeypatch.setattr(mod, "search_foods", _REAL_SEARCH_FOODS)
    monkeypatch.setattr(mod, "lookup_by_barcode", _REAL_LOOKUP_BY_BARCODE)
    urls = []

    def fake_get(url):
        urls.append(url)
        if error:
            raise mod.OFFError("HTTP 503")
        return reply
    monkeypatch.setattr(mod, "_http_get", fake_get)
    return mod, urls


class TestSearchFoods:
    def test_results_are_built_from_named_products_with_a_barcode(self, monkeypatch):
        products = [
            {"product_name": " Oat Bar ", "code": " 0123456789012 ", "brands": "Acme, Other"},
            {"product_name": "", "code": "111"},           # no name: left out
            {"product_name": "No code"},                    # no barcode: left out
            {"product_name": "Plain", "code": "222"},       # no brand
        ]
        mod, urls = _fresh_off(monkeypatch, {"products": products})
        results = mod.search_foods("oat bar", page_size=5)
        assert results == [
            {"fdcId": mod.off_id("0123456789012"), "description": "Oat Bar", "dataType": "Open Food Facts",
             "brandOwner": "Acme", "brandName": "Acme", "_from_off": True,
             "_off_code": "0123456789012", "_off_data": products[0]},
            {"fdcId": mod.off_id("222"), "description": "Plain", "dataType": "Open Food Facts",
             "brandOwner": None, "brandName": None, "_from_off": True, "_off_code": "222",
             "_off_data": products[3]},
        ]
        import urllib.parse
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(urls[0]).query)
        assert (q["search_terms"], q["page_size"], q["sort_by"], q["json"], q["action"]) == (
            ["oat bar"], ["5"], ["unique_scans_n"], ["1"], ["process"])
        assert set(q["fields"][0].split(",")) >= {"product_name", "brands", "nutriments", "serving_size", "code"}

    def test_a_failed_request_gives_no_results(self, monkeypatch):
        mod, _ = _fresh_off(monkeypatch, error=True)
        assert mod.search_foods("oats") == []

    def test_a_reply_without_products_gives_none(self, monkeypatch):
        mod, _ = _fresh_off(monkeypatch, {})
        assert mod.search_foods("oats") == []


class TestLookupByBarcode:
    def test_a_found_product_is_parsed_under_its_barcode_id(self, monkeypatch):
        mod, urls = _fresh_off(monkeypatch, {"status": 1, "product": {"product_name": "Oat Bar",
                                                                       "serving_size": "40 g"}})
        r = mod.lookup_by_barcode(" 0123456789012 ")
        assert urls == [f"{mod._PRODUCT_URL}/0123456789012"]
        assert (r["fdcId"], r["name"], r["_off_code"], r["portions"]) == (
            mod.off_id("0123456789012"), "Oat Bar", "0123456789012",
            [{"description": "40 g", "gram_weight": 40.0}])

    @pytest.mark.parametrize("reply", [
        {"status": 0, "product": {"product_name": "X"}},     # not found
        {"status": 1},                                        # no product
        {"status": 1, "product": {"product_name": "  "}},    # nameless
    ])
    def test_nothing_usable_gives_none(self, monkeypatch, reply):
        mod, _ = _fresh_off(monkeypatch, reply)
        assert mod.lookup_by_barcode("123") is None

    def test_a_failed_request_gives_none(self, monkeypatch):
        mod, _ = _fresh_off(monkeypatch, error=True)
        assert mod.lookup_by_barcode("123") is None

"""
Tests for numa_app/services/diet_filter.py (which dietary preference a food
fits, from its name and USDA food group) and its use on Foods rich in…,
which starts from the saved preference and has its own switch that never
changes the setting.
"""
import pytest
from fastapi.testclient import TestClient

from numa_app.services import diet_filter as F

pytestmark = pytest.mark.usefixtures("usda_table")


@pytest.fixture()
def client() -> TestClient:
    from web import backend
    return TestClient(backend.app)


@pytest.mark.parametrize("name, category, expected", [
    # meat and fish, by name or by USDA group
    ("Beef, ground, 80% lean meat / 20% fat, raw", None, F.MEAT),
    ("Sardines, flesh only, grilled", None, F.MEAT),
    ("Beans, baked, canned, with pork", "Legumes and Legume Products", F.MEAT),
    ("Gelatin desserts, dry mix", None, F.MEAT),
    ("Fish sauce", None, F.MEAT),
    ("Pâté with green pepper", None, F.MEAT),
    ("Goat, cooked, roasted", None, F.MEAT),
    ("Frankfurter, low sodium", "Sausages and Luncheon Meats", F.MEAT),
    ("Some odd name", "Finfish and Shellfish Products", F.MEAT),
    # dairy, eggs, honey
    ("Milk, whole, UHT", None, F.ANIMAL),
    ("Egg, duck, whole, fresh, raw", None, F.ANIMAL),
    ("Milk, goat, fluid", None, F.ANIMAL),
    ("Buffalo mozzarella", None, F.ANIMAL),
    ("Honey", None, F.ANIMAL),
    ("Some odd name", "Dairy and Egg Products", F.ANIMAL),
    # plant, including names that only look animal
    ("Beans, kidney, red, mature seeds, raw", None, F.PLANT),
    ("Hearts of palm, canned", None, F.PLANT),
    ("Mushrooms, oyster, raw", None, F.PLANT),
    ("Eggplant, raw", None, F.PLANT),
    ("Peanut butter, smooth style", None, F.PLANT),
    ("Soymilk, original", None, F.PLANT),
    ("Beverages, almond milk, unsweetened", None, F.PLANT),
    ("Lamb's lettuce, raw", None, F.PLANT),
    ("Chickpeas (garbanzo beans), mature seeds, raw", None, F.PLANT),
    ("Butternut squash, raw", None, F.PLANT),
    ("Melon, honey dew, yellow skin, peeled, raw", None, F.PLANT),
    ("Cereals, CREAM OF WHEAT, 1 minute cook time", None, F.PLANT),
    ("Vegan cheese", None, F.PLANT),
    ("Sausage, vegetarian style, unfortified, raw", None, F.PLANT),
    ("Marrow, raw", None, F.PLANT),
    ("Lentils, raw", "Legumes and Legume Products", F.PLANT),
])
def test_kind(name, category, expected) -> None:
    assert F.kind(name, category) == expected


def test_allowed() -> None:
    assert F.allowed(F.MEAT, "all") and not F.allowed(F.MEAT, "vegetarian")
    assert F.allowed(F.ANIMAL, "vegetarian") and not F.allowed(F.ANIMAL, "plant_only")
    assert all(F.allowed(F.PLANT, p) for p in ("all", "vegetarian", "plant_only"))


def test_rich_in_starts_from_the_saved_preference(client) -> None:
    client.post("/settings/diet", data={"diet_pref": "plant_only"})
    page = client.get("/analysis/rich-in", params={"nutrient": "b12_mcg", "limit": 50}).text
    assert 'value="plant_only" selected' in page and "(your setting)" in page
    tables = page.split("Food tables")[1]
    assert "Liver" not in tables and "Milk" not in tables.split("</table>")[0]


def test_rich_in_switch_changes_only_the_page(client) -> None:
    from web import backend
    client.post("/settings/diet", data={"diet_pref": "plant_only"})
    page = client.get("/analysis/rich-in", params={"nutrient": "b12_mcg", "diet": "all", "limit": 50}).text
    assert 'value="all" selected' in page
    assert "Liver" in page.split("Food tables")[1]
    assert backend._current_diet_pref() == "plant_only"           # the setting is unchanged


# ── food search ──────────────────────────────────────────────────────────────

def _cache(fdc_id, name):
    import db as _db
    with _db.get_db() as conn:
        _db.cache_food(conn, fdc_id=fdc_id, name=name, data_type="SR Legacy", brand=None,
                       serving_size=None, serving_unit=None, nutrients={"protein_g": 10.0})


def _search(client, query):
    from web import backend
    backend._live_search_cache.clear()
    return client.get("/food/search-api-results", params={"query": query, "source": "cache"}).text


def test_food_search_follows_the_dietary_preference(client, monkeypatch) -> None:
    import usda as _usda
    monkeypatch.setattr(_usda, "search_foods", lambda *a, **k: [])
    _cache(990101, "Test spread, chicken liver")
    _cache(990102, "Test spread, chickpea and lemon")
    _cache(990103, "Test spread, cream cheese")
    everything = _search(client, "test spread")
    assert all(n in everything for n in ("chicken liver", "chickpea", "cream cheese"))
    assert "hidden by your dietary preference" not in everything

    client.post("/settings/diet", data={"diet_pref": "vegetarian"})
    veg = _search(client, "test spread")
    assert "chicken liver" not in veg and "chickpea" in veg and "cream cheese" in veg
    assert "1 food hidden by your dietary preference (Vegetarian" in veg

    client.post("/settings/diet", data={"diet_pref": "plant_only"})
    plant = _search(client, "test spread")
    assert "chickpea" in plant and "cream cheese" not in plant and "chicken liver" not in plant
    assert "2 foods hidden by your dietary preference" in plant
    assert 'href="/settings#diet-preferences"' in plant


def test_a_typed_code_finds_its_food_whatever_the_preference(client) -> None:
    _cache(990104, "Test spread, chicken liver")
    client.post("/settings/diet", data={"diet_pref": "plant_only"})
    assert "chicken liver" in _search(client, "U990104")


def test_usda_food_group_decides_when_the_name_does_not(client) -> None:
    from web import backend
    import usda_local
    frank = next(f for f in usda_local.all_foods() if f["category"] == "Sausages and Luncheon Meats"
                 and F.kind(f["name"]) == F.PLANT)          # a name that says nothing meaty
    rows, hidden, _hid_best = backend._drop_off_diet([{"fdc_id": frank["fdc_id"], "name": frank["name"],
                                                       "source": "usda"}], "vegetarian", ["usda"], [])
    assert rows == [] and hidden == 1


def _off_diet_eggs(client, monkeypatch):
    """Plant-based only, two eggs and a whole wheat bread in the cache."""
    import usda as _usda
    from web import backend
    monkeypatch.setattr(_usda, "search_foods", lambda *a, **k: [])
    monkeypatch.setattr(backend, "_diet_bypass_query", "")
    _cache(990111, "Zzq egg, whole, raw")
    _cache(990112, "Zzq egg, whole, fried")
    _cache(990113, "Zzq bread, whole wheat")
    client.post("/settings/diet", data={"diet_pref": "plant_only"})


def test_the_diet_note_comes_before_the_results(client, monkeypatch) -> None:
    # Reported 2026-11-25: at the bottom of ~50 rows the note went unseen.
    _off_diet_eggs(client, monkeypatch)
    html = _search(client, "zzq whole")
    assert html.index("hidden by your dietary preference") < html.index("Zzq bread, whole wheat")


def test_hiding_every_full_match_is_a_warning_with_a_way_round(client, monkeypatch) -> None:
    _off_diet_eggs(client, monkeypatch)
    # "zzq egg whole" matched only eggs, and all of them were hidden.
    html = _search(client, "zzq egg whole")
    assert "hid every food matching all of “zzq egg whole”" in html
    assert "Zzq egg" not in html.split("</tr>", 1)[1]
    # A search whose full matches weren't all hidden gets the quiet note.
    quiet = _search(client, "zzq whole")
    assert "hid every food matching" not in quiet and "2 foods hidden by your dietary preference" in quiet


def test_show_them_for_this_search_lasts_until_another_search(client, monkeypatch) -> None:
    _off_diet_eggs(client, monkeypatch)
    assert client.post("/search/diet-bypass", data={"q": "Zzq  EGG whole !fried"}).status_code == 204
    html = _search(client, "zzq egg whole")
    assert "Zzq egg, whole, raw" in html and "apply it again" in html
    _search(client, "zzq bread")                      # a different search ends it
    assert "Zzq egg, whole, raw" not in _search(client, "zzq egg whole")


def test_a_bypassed_search_with_nothing_off_diet_has_no_note(client, monkeypatch) -> None:
    # Reported 2026-12-01: a vegetarian's mayonnaise search, with "show
    # them" still on, said it included foods outside the preference when
    # none were, so the mayonnaise looked off-diet.
    _off_diet_eggs(client, monkeypatch)
    client.post("/search/diet-bypass", data={"q": "zzq whole"})
    html = _search(client, "zzq whole")
    assert "2 of them are outside your dietary preference" in html
    client.post("/search/diet-bypass", data={"q": "zzq bread"})
    assert "Showing every food for this search" not in _search(client, "zzq bread")

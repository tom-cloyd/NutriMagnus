"""
Tests for numa_app/services/rich_in.py (Foods rich in…: ranking by one
nutrient, the concentrated-food filter) and its page, /analysis/rich-in,
which ranks the Food Cache first and then the bundled national tables.
"""
import re

import pytest

pytestmark = pytest.mark.usefixtures("usda_table")
from fastapi.testclient import TestClient

import db as _db
from numa_app.services import rich_in


@pytest.fixture()
def client() -> TestClient:
    from web import backend
    return TestClient(backend.app)


def _food(fdc_id, name, **nutrients):
    return {"fdc_id": fdc_id, "name": name, "nutrients": nutrients}


@pytest.mark.parametrize("name", [
    "Cumin, seed", "Fenugreek, seed", "Seed, poppy", "Pepper, black, ground",
    "Oregano, dried", "Herbes de Provence, dried", "Seaweed, nori, dried",
    "Yeast extract", "Milk shake, powder", "Baby milk, infant formula, powder", "Stock cubes, beef", "Salt, table, iodised",
    "Broth or stock, beef, dehydrated", "Wheat bran", "Chewing gum, sugar-free",
])
def test_concentrated_names_are_hidden(name) -> None:
    assert rich_in.is_concentrated(name)


@pytest.mark.parametrize("name", [
    "Spinach, boiled in unsalted water", "Parsley, fresh", "Gouda cheese, with cumin seed",
    "Salmon, smoked, with spices", "Orange juice, from concentrate", "Hemp, seed, hulled",
    "Peas, dried, boiled in unsalted water", "Stock cubes, chicken, made up with water",
    "Breakfast cereal, wheat bran, flakes, added vitamins & minerals (Kellogg's Bran Flakes)",
    "Rice bran oil", "Salt-cured pork belly with lentils, prepacked",
    "Still soft drink with tea extract, flavoured", "Fig, dried",
    "Milk powder, skimmed", "Milk, dry, nonfat, instant, with added vitamin A and vitamin D",
    "Milk, cow, powder, regular fat",
])
def test_ordinary_foods_are_kept(name) -> None:
    assert not rich_in.is_concentrated(name)


def test_score_per_100_kcal_and_per_100_g() -> None:
    n = {"iron_mg": 3.0, "calories": 50.0}
    assert rich_in.score(n, "iron_mg", "kcal") == pytest.approx(6.0)
    assert rich_in.score(n, "iron_mg", "g") == 3.0
    # too few calories to divide by, no value, a zero: not ranked
    assert rich_in.score({"iron_mg": 1.0, "calories": 2.0}, "iron_mg", "kcal") is None
    assert rich_in.score({"iron_mg": 1.0, "calories": 2.0}, "iron_mg", "g") == 1.0
    assert rich_in.score({"calories": 50.0}, "iron_mg", "g") is None
    assert rich_in.score({"iron_mg": 0.0, "calories": 50.0}, "iron_mg", "g") is None
    # calories are always ranked per 100 g
    assert rich_in.score({"calories": 300.0}, "calories", "kcal") == 300.0


def test_rank_orders_filters_and_limits() -> None:
    foods = [
        _food(1, "Spinach", iron_mg=2.7, calories=23),
        _food(2, "Beef", iron_mg=2.6, calories=250),
        _food(3, "Cumin, seed", iron_mg=66.0, calories=375),
        _food(4, "Lentils, boiled", iron_mg=3.3, calories=116),
        {**_food(5, "Iron tablet", iron_mg=18.0, calories=0), "is_supplement": True},
    ]
    per_kcal = rich_in.rank(foods, "iron_mg", "kcal", limit=10)
    assert [r["name"] for r in per_kcal] == ["Spinach", "Lentils, boiled", "Beef"]
    per_g = rich_in.rank(foods, "iron_mg", "g", limit=2, hide_concentrated=False)
    assert [r["name"] for r in per_g] == ["Cumin, seed", "Lentils, boiled"]   # never the supplement
    assert [r["name"] for r in rich_in.rank(foods, "iron_mg", "g", limit=10, name_words=["lent"])] \
        == ["Lentils, boiled"]


def test_page_without_a_nutrient_shows_only_the_form(client) -> None:
    resp = client.get("/analysis/rich-in")
    assert resp.status_code == 200
    assert 'id="rich-in-form"' in resp.text and "Your Food Cache" not in resp.text


def test_page_ranks_the_cache_first_then_the_bundled_tables(client) -> None:
    with _db.get_db() as conn:
        _db.cache_food(conn, fdc_id=990001, name="Test liver", data_type="SR Legacy", brand=None,
                       serving_size=None, serving_unit=None,
                       nutrients={"b12_mcg": 70.0, "calories": 130.0})
    resp = client.get("/analysis/rich-in", params={"nutrient": "b12_mcg"})
    assert resp.status_code == 200
    text = resp.text
    assert text.index("Your Food Cache") < text.index("Test liver") < text.index("Food tables")
    assert "U990001" in text
    # the bundled tables' own liver ranks too, each with an Add button
    assert re.search(r"Liver, (ox|lamb|heifer|calf)", text[text.index("Food tables"):])
    assert "Add to cache" in text


def test_hide_box_shows_spices_when_unticked(client) -> None:
    base = {"nutrient": "iron_mg", "basis": "g", "limit": 10}
    shown = client.get("/analysis/rich-in", params={**base, "hide": "0"}).text
    hidden = client.get("/analysis/rich-in", params={**base, "hide": ["0", "1"]}).text
    assert "Thyme, dried" in shown and "Thyme, dried" not in hidden


def test_add_to_cache_caches_the_food_and_returns_to_the_list(client) -> None:
    import cofid_lookup
    food = cofid_lookup.all_foods()[0]
    resp = client.post("/analysis/rich-in/add",
                       data={"fdc_id": food["fdc_id"], "query": "nutrient=iron_mg&basis=g&added=1"},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].endswith(f"nutrient=iron_mg&basis=g&added={food['fdc_id']}")
    with _db.get_db() as conn:
        assert _db.get_cached_food(conn, food["fdc_id"])["name"] == food["name"]
    page = client.get(resp.headers["location"]).text
    assert 'id="rich-in-added"' in page


def test_add_to_cache_refuses_a_food_not_from_a_bundled_table(client) -> None:
    assert client.post("/analysis/rich-in/add", data={"fdc_id": 99_999_999}).status_code == 400


def test_nutrient_list_has_focus_and_is_the_alt_shift_i_target(client) -> None:
    for params in ({}, {"nutrient": "iron_mg"}):
        page = client.get("/analysis/rich-in", params=params).text
        tag = page.split('id="rich-in-nutrient"')[1].split(">")[0]
        assert "autofocus" in tag and 'data-ak="i"' in tag
        assert len(re.findall(r"<[^>]*data-ak=\"i\"", page)) == 1
        assert "milk powder is kept" in page

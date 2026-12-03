"""Where a food or recipe is used: db.item_uses(), the "Used in" count on a
food's and a recipe's page, and the /analysis/used-in list behind it."""
import pytest
from fastapi.testclient import TestClient

import db as _db


@pytest.fixture()
def client() -> TestClient:
    from web import backend
    return TestClient(backend.app)


@pytest.fixture()
def world():
    """Oats sit directly in Porridge, which sits in Breakfast bowl (so Oats
    reach it only through Porridge). Meals: one logs Oats, one Porridge, one
    Breakfast bowl, one neither."""
    with _db.get_db() as conn:
        _db.cache_food(conn, 900001, "Oats", "Foundation", None, None, None, {"protein": 13.0})
        _db.cache_food(conn, 900002, "Salt", "Foundation", None, None, None, {"sodium": 38000.0})
        porridge = _db.recipe_create(conn, "Porridge", "", 1, "")
        _db.recipe_add_ingredient(conn, porridge, 900001, "Oats", 50, "g")
        bowl = _db.recipe_create(conn, "Breakfast bowl", "", 1, "")
        _db.recipe_add_ingredient(conn, bowl, 0, "Porridge", 1, "servings", ref_recipe_id=porridge)
        m_oats = _db.meal_create(conn, "Oats meal", "2026-11-01")
        _db.meal_add_food(conn, m_oats, 900001, "Oats", 40, "g")
        m_porr = _db.meal_create(conn, "Porridge meal", "2026-11-02")
        _db.meal_add_recipe(conn, m_porr, porridge, "Porridge", 1)
        m_bowl = _db.meal_create(conn, "Bowl meal", "2026-11-03")
        _db.meal_add_recipe(conn, m_bowl, bowl, "Breakfast bowl", 1)
        m_none = _db.meal_create(conn, "Salt meal", "2026-11-04")
        _db.meal_add_food(conn, m_none, 900002, "Salt", 1, "g")
    return {"porridge": porridge, "bowl": bowl, "m_oats": m_oats, "m_porr": m_porr,
            "m_bowl": m_bowl, "m_none": m_none}


def test_food_uses_count_recipes_and_meals_through_recipes(world):
    with _db.get_db() as conn:
        uses = _db.item_uses(conn, fdc_id=900001)
    assert [(r["name"], r["via"]) for r in uses["recipes"]] == [
        ("Breakfast bowl", ["Porridge"]), ("Porridge", [])]
    assert [(m["id"], m["via"]) for m in uses["meals"]] == [
        (world["m_bowl"], ["Breakfast bowl"]), (world["m_porr"], ["Porridge"]), (world["m_oats"], [])]


def test_recipe_uses_leave_out_the_recipe_itself(world):
    with _db.get_db() as conn:
        uses = _db.item_uses(conn, recipe_id=world["porridge"])
    assert [(r["name"], r["via"]) for r in uses["recipes"]] == [("Breakfast bowl", [])]
    assert [(m["id"], m["via"]) for m in uses["meals"]] == [
        (world["m_bowl"], ["Breakfast bowl"]), (world["m_porr"], [])]


def test_unused_food_has_no_uses(world):
    with _db.get_db() as conn:
        assert _db.item_uses(conn, recipe_id=world["bowl"]) == {
            "recipes": [], "meals": [{"id": world["m_bowl"], "name": "Bowl meal",
                                      "meal_date": "2026-11-03", "via": []}]}
        assert _db.item_uses(conn, fdc_id=900002)["recipes"] == []


def test_food_page_shows_count_linking_to_list(client, world):
    html = client.get("/food/900001").text
    assert 'href="/analysis/used-in?food=900001"' in html
    assert "Used in\n    2 recipes &middot; 3 meals" in html


def test_recipe_page_shows_count_linking_to_list(client, world):
    html = client.get(f"/recipe/{world['porridge']}").text
    assert f'href="/analysis/used-in?recipe={world["porridge"]}"' in html
    assert "1 recipe &middot; 2 meals" in html


def test_unused_item_page_says_so_without_a_link(client, world):
    with _db.get_db() as conn:
        _db.cache_food(conn, 900003, "Unused seed", "Foundation", None, None, None, {"protein": 20.0})
    html = client.get("/food/900003").text
    assert "Not used in any recipe or meal yet." in html
    assert "/analysis/used-in?food=900003" not in html


def test_used_in_page_links_every_recipe_and_meal(client, world):
    r = client.get("/analysis/used-in?food=900001")
    assert r.status_code == 200
    html = r.text
    assert "In 2 recipes" in html and "In 3 meals" in html
    for rid in (world["porridge"], world["bowl"]):
        assert f'href="/recipe/{rid}"' in html
    for mid in (world["m_oats"], world["m_porr"], world["m_bowl"]):
        assert f'href="/meal/{mid}"' in html
    assert f'href="/meal/{world["m_none"]}"' not in html
    assert "(through Porridge)" in html


def test_used_in_page_for_missing_item_redirects(client):
    assert client.get("/analysis/used-in?recipe=999999", follow_redirects=False).headers["location"] == "/recipes"
    assert client.get("/analysis/used-in?food=999999", follow_redirects=False).headers["location"] == "/food/cache"

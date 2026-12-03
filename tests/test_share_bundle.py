"""
test_share_bundle.py — sharing foods and recipes as one CSV file
(numa_app/services/share_bundle.py) and remembering what the user decided
about each incoming item (numa_app/services/incoming_decisions.py), shared
with starter-data updates (demo_data.py).
"""
import csv
import datetime
import io
import json
import pathlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

import db as _db
import web.backend as backend
from numa_app.services import demo_data
from numa_app.services import incoming_decisions as dec
from numa_app.services import share_bundle as sb

GROUPS = backend._EDIT_NUTRIENT_GROUPS


@pytest.fixture(autouse=True)
def use_test_marker_file(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demo_data, "_MARKER_FILE", tmp_path / "demo_data.json")
    monkeypatch.setattr(demo_data, "_SEED_ATTEMPTED_MARKER", tmp_path / "demo_data_seed_attempted")


@pytest.fixture
def client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    prefs_file = tmp_path / "web_prefs.json"
    prefs_file.write_text(json.dumps({}))
    monkeypatch.setattr(backend, "_PREFS_FILE", prefs_file)
    return TestClient(backend.app)


def _nut(protein=10.0, calories=100.0, iron=1.0) -> dict:
    return {"calories": calories, "protein_g": protein, "carbs_g": 5.0, "fat_g": 2.0, "iron_mg": iron}


def _custom_food(conn, name: str, nutrients: dict, portions=None) -> int:
    fid = _db.next_user_drafted_fdc_id(conn)
    _db.cache_food(conn, fid, name, "User Drafted", None, None, None, nutrients, portions or [],
                   user_drafted=True)
    return fid


def _recipe(conn, name: str, ingredients: list[tuple], servings=2.0) -> int:
    """ingredients: (fdc_id or None, name, amount, unit, sub-recipe id or None)."""
    rid = _db.recipe_create(conn, name, "", servings, "Stir.")
    for fid, iname, amount, unit, ref in ingredients:
        _db.recipe_add_ingredient(conn, rid, fid or 0, iname, amount, unit, ref_recipe_id=ref)
    return rid


def _wipe(conn) -> None:
    for table in ("recipe_ingredients", "recipes", "foods"):
        conn.execute(f"DELETE FROM {table}")


def _bundle(foods: list[dict] = (), recipes: list[dict] = ()) -> str:
    """A shared file written by hand: foods {name, key, nutrients, portions},
    recipes {name, key, ingredients: [(name, amount, unit, is_sub)]}."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=sb.BUNDLE_COLUMNS, extrasaction="ignore")
    w.writeheader()
    for f in foods:
        w.writerow({"kind": "food", "key": f.get("key", ""), "name": f["name"],
                    "portions": json.dumps(f.get("portions", [])), "marks": " ".join(f.get("marks", [])),
                    **f["nutrients"]})
    for r in recipes:
        base = {"kind": "recipe", "key": r.get("key", ""), "name": r["name"], "servings": r.get("servings", 2),
                "instructions": r.get("instructions", "Stir.")}
        for n, a, u, sub in r["ingredients"]:
            w.writerow({**base, "ingredient_food_name": n, "ingredient_amount": a, "ingredient_unit": u,
                        "ingredient_is_subrecipe": "1" if sub else ""})
    return buf.getvalue()


def _plan(conn, text: str):
    foods, recipes, warnings = sb.parse_bundle(text)
    return foods, recipes, sb.plan_import(conn, foods, recipes, GROUPS), warnings


def _nutrients(conn, fid: int) -> dict:
    return json.loads(_db.get_cached_food(conn, fid)["nutrients_json"])


# ── Export ────────────────────────────────────────────────────────────────

def test_export_holds_ticked_items_and_everything_the_recipes_need(db_conn: sqlite3.Connection) -> None:
    oats = _custom_food(db_conn, "Oats", _nut())
    milk = _custom_food(db_conn, "Milk", _nut(protein=3.0))
    _custom_food(db_conn, "Not ticked", _nut())
    lone = _custom_food(db_conn, "Lone food", _nut())
    base = _recipe(db_conn, "Porridge base", [(oats, "Oats", 50, "g", None)])
    top = _recipe(db_conn, "Porridge", [(None, "Porridge base", 1, "serving", base), (milk, "Milk", 100, "g", None)])

    text, counts = sb.build_bundle(db_conn, [lone], [top])
    rows = list(csv.DictReader(io.StringIO(text)))
    assert counts == {"foods": 3, "recipes": 2}
    assert {r["name"] for r in rows if r["kind"] == "food"} == {"Oats", "Milk", "Lone food"}
    assert {r["name"] for r in rows if r["kind"] == "recipe"} == {"Porridge", "Porridge base"}
    assert "Not ticked" not in text


def test_export_names_ingredients_as_their_food_is_named_now(db_conn: sqlite3.Connection) -> None:
    oats = _custom_food(db_conn, "Oats", _nut())
    rid = _recipe(db_conn, "Porridge", [(oats, "old name for oats", 50, "g", None)])
    text, _ = sb.build_bundle(db_conn, [], [rid])
    row = next(r for r in csv.DictReader(io.StringIO(text)) if r["kind"] == "recipe")
    assert row["ingredient_food_name"] == "Oats"


def test_export_keys_usda_food_by_id_and_starter_copy_by_starter_id(db_conn: sqlite3.Connection) -> None:
    _db.cache_food(db_conn, 171287, "Egg, whole, raw", "SR Legacy", None, None, None, _nut(), [])
    starter = _custom_food(db_conn, "* Tofu", _nut())
    db_conn.execute("UPDATE foods SET starter_key = '-42' WHERE fdc_id = ?", (starter,))
    own = _custom_food(db_conn, "My granola", _nut())
    text, _ = sb.build_bundle(db_conn, [171287, starter, own], [])
    keys = {r["name"]: r["key"] for r in csv.DictReader(io.StringIO(text))}
    assert keys == {"Egg, whole, raw": "food:171287", "* Tofu": "starter-food:-42", "My granola": ""}


# ── Reading ───────────────────────────────────────────────────────────────

def test_a_file_that_isnt_a_shared_file_is_refused_with_a_reason() -> None:
    foods, recipes, warnings = sb.parse_bundle("name,calories\nOats,100\n")
    assert (foods, recipes) == ([], [])
    assert "isn't a NuMa shared file" in warnings[0]


def test_keys_that_mean_nothing_elsewhere_are_dropped() -> None:
    text = _bundle([{"name": "A", "key": "food:-5", "nutrients": _nut()},
                    {"name": "B", "key": "junk", "nutrients": _nut()},
                    {"name": "C", "key": "food:123", "nutrients": _nut()}])
    foods, _r, _w = sb.parse_bundle(text)
    assert [f["key"] for f in foods] == ["", "", "food:123"]


# ── Round trip ────────────────────────────────────────────────────────────

def test_round_trip_into_an_empty_database_recreates_recipes_and_links(db_conn: sqlite3.Connection) -> None:
    oats = _custom_food(db_conn, "Oats", _nut())
    base = _recipe(db_conn, "Porridge base", [(oats, "Oats", 50, "g", None)])
    top = _recipe(db_conn, "Porridge", [(None, "Porridge base", 1, "serving", base)])
    text, _ = sb.build_bundle(db_conn, [], [top])
    _wipe(db_conn)

    foods, recipes, plan, warnings = _plan(db_conn, text)
    assert warnings == []
    assert {p["status"] for p in plan["foods"] + plan["recipes"]} == {"new"}
    out = sb.apply_import(db_conn, foods, recipes, plan, {})
    assert (out["foods_added"], out["recipes_added"], out["warnings"]) == (1, 2, [])

    top_id = db_conn.execute("SELECT id FROM recipes WHERE name = 'Porridge'").fetchone()["id"]
    base_id = db_conn.execute("SELECT id FROM recipes WHERE name = 'Porridge base'").fetchone()["id"]
    ing = _db.recipe_get_ingredients(db_conn, top_id)
    assert [i["ref_recipe_id"] for i in ing] == [base_id]
    oats_id = _db.recipe_get_ingredients(db_conn, base_id)[0]["fdc_id"]
    assert _db.get_cached_food(db_conn, oats_id)["name"] == "Oats"

    # Brought in again: everything matches, nothing is asked.
    _f, _r, plan2, _w = _plan(db_conn, text)
    assert {p["status"] for p in plan2["foods"] + plan2["recipes"]} == {"same"}


def test_an_unticked_new_item_is_left_out(db_conn: sqlite3.Connection) -> None:
    text = _bundle([{"name": "A", "nutrients": _nut()}, {"name": "B", "nutrients": _nut()}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    sb.apply_import(db_conn, foods, recipes, plan, {"foods": {1: {"action": "skip"}}})
    assert [r["name"] for r in _db.list_cached_foods(db_conn)] == ["A"]


# ── A food you already have ───────────────────────────────────────────────

def test_update_writes_only_the_ticked_values(db_conn: sqlite3.Connection) -> None:
    mine = _custom_food(db_conn, "Oats", _nut(protein=10.0, calories=100.0))
    text = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0, calories=380.0)}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    p = plan["foods"][0]
    assert p["status"] == "conflict" and p["local_id"] == mine
    assert p["default"] == "keep"  # someone else's version never wins by default
    offered = {f["key"] for g in p["groups"] for f in g["fields"]}
    assert offered == {"protein_g", "calories"}

    sb.apply_import(db_conn, foods, recipes, plan,
                    {"foods": {0: {"action": "update", "keys": ["protein_g"]}}})
    n = _nutrients(db_conn, mine)
    assert (n["protein_g"], n["calories"]) == (13.0, 100.0)


def test_the_same_version_is_never_asked_about_twice(db_conn: sqlite3.Connection) -> None:
    _custom_food(db_conn, "Oats", _nut(protein=10.0))
    text = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0)}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {"action": "keep"}}})

    _f, _r, plan2, _w = _plan(db_conn, text)
    assert plan2["foods"][0]["status"] == "settled"


def test_a_newer_version_offers_only_what_changed_since(db_conn: sqlite3.Connection) -> None:
    _custom_food(db_conn, "Oats", _nut(protein=10.0, calories=100.0, iron=1.0))
    v1 = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0, calories=380.0, iron=1.0)}])
    foods, recipes, plan, _w = _plan(db_conn, v1)
    sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {"action": "keep"}}})  # both turned down

    # v2 changes only iron: calories and protein were turned down at these
    # same figures, so only iron is asked about.
    v2 = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0, calories=380.0, iron=4.0)}])
    _f, _r, plan2, _w = _plan(db_conn, v2)
    p = plan2["foods"][0]
    assert p["status"] == "conflict"
    assert {f["key"] for g in p["groups"] for f in g["fields"]} == {"iron_mg"}
    assert p["offered_before"] == 2


def test_always_keep_mine_silences_every_later_version_until_asked_again(db_conn: sqlite3.Connection) -> None:
    _custom_food(db_conn, "Oats", _nut(protein=10.0))
    foods, recipes, plan, _w = _plan(db_conn, _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0)}]))
    sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {"action": "always"}}})

    later = _bundle([{"name": "Oats", "nutrients": _nut(protein=20.0)}])
    _f, _r, plan2, _w = _plan(db_conn, later)
    assert (plan2["foods"][0]["status"], plan2["foods"][0]["always"]) == ("settled", True)
    assert [r["name"] for r in dec.always_kept(db_conn)] == ["Oats"]

    dec.ask_again(db_conn, plan2["foods"][0]["key"])
    _f, _r, plan3, _w = _plan(db_conn, later)
    assert plan3["foods"][0]["status"] == "conflict"


def test_rename_adds_a_separate_food_that_the_files_recipes_use(db_conn: sqlite3.Connection) -> None:
    mine = _custom_food(db_conn, "Oats", _nut(protein=10.0))
    text = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0)}],
                   [{"name": "Porridge", "ingredients": [("Oats", 50, "g", False)]}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    sb.apply_import(db_conn, foods, recipes, plan,
                    {"foods": {0: {"action": "rename", "name": "Oats (Ann's)"}}})
    assert _nutrients(db_conn, mine)["protein_g"] == 10.0
    theirs = db_conn.execute("SELECT fdc_id FROM foods WHERE name = ?", ("Oats (Ann's)",)).fetchone()["fdc_id"]
    assert _nutrients(db_conn, theirs)["protein_g"] == 13.0
    rid = db_conn.execute("SELECT id FROM recipes WHERE name = 'Porridge'").fetchone()["id"]
    assert _db.recipe_get_ingredients(db_conn, rid)[0]["fdc_id"] == theirs


def test_an_unedited_starter_copy_defaults_to_the_incoming_version(db_conn: sqlite3.Connection) -> None:
    fid = _custom_food(db_conn, "* Tofu", _nut(protein=8.0))
    db_conn.execute("UPDATE foods SET starter_key = '-42' WHERE fdc_id = ?", (fid,))
    demo_data._MARKER_FILE.write_text(json.dumps({"fdc_ids": [fid], "recipe_ids": [],
                                                  "fingerprints": demo_data._fingerprints(db_conn, [fid], [])}))
    text = _bundle([{"name": "* Tofu", "key": "starter-food:-42", "nutrients": _nut(protein=12.0)}])
    _f, _r, plan, _w = _plan(db_conn, text)
    p = plan["foods"][0]
    assert (p["status"], p["default"], p["starter"], p["edited"]) == ("conflict", "update", True, False)

    _db.update_food_nutrients_partial(db_conn, fid, {"protein_g": 9.0})  # the user edits it
    _f, _r, plan2, _w = _plan(db_conn, text)
    assert (plan2["foods"][0]["default"], plan2["foods"][0]["edited"]) == ("keep", True)


def test_a_starter_copy_is_found_by_its_starter_id_after_a_rename(db_conn: sqlite3.Connection) -> None:
    fid = _custom_food(db_conn, "My tofu", _nut(protein=8.0))
    db_conn.execute("UPDATE foods SET starter_key = '-42' WHERE fdc_id = ?", (fid,))
    text = _bundle([{"name": "* Tofu", "key": "starter-food:-42", "nutrients": _nut(protein=12.0)}])
    _f, _r, plan, _w = _plan(db_conn, text)
    assert (plan["foods"][0]["status"], plan["foods"][0]["local_id"]) == ("conflict", fid)


# ── A recipe you already have ─────────────────────────────────────────────

def test_replace_rewrites_a_recipe_in_place(db_conn: sqlite3.Connection) -> None:
    oats = _custom_food(db_conn, "Oats", _nut())
    rid = _recipe(db_conn, "Porridge", [(oats, "Oats", 50, "g", None)])
    text = _bundle([{"name": "Oats", "nutrients": _nut()}],
                   [{"name": "Porridge", "servings": 4, "ingredients": [("Oats", 80, "g", False)]}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    p = plan["recipes"][0]
    assert p["status"] == "conflict" and p["default"] == "keep"
    assert "Servings: 2 → 4" in p["changes"] and "Oats: 50 g → 80 g" in p["changes"]

    out = sb.apply_import(db_conn, foods, recipes, plan, {"recipes": {0: {"action": "replace"}}})
    assert out["recipes_replaced"] == 1
    row = _db.recipe_get(db_conn, rid)
    assert (row["name"], row["servings"]) == ("Porridge", 4)
    assert [i["amount"] for i in _db.recipe_get_ingredients(db_conn, rid)] == [80]
    assert db_conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0] == 1


def test_recipe_rename_adds_a_second_recipe(db_conn: sqlite3.Connection) -> None:
    oats = _custom_food(db_conn, "Oats", _nut())
    _recipe(db_conn, "Porridge", [(oats, "Oats", 50, "g", None)])
    text = _bundle([], [{"name": "Porridge", "ingredients": [("Oats", 80, "g", False)]}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    sb.apply_import(db_conn, foods, recipes, plan,
                    {"recipes": {0: {"action": "rename", "name": "Porridge (Ann's)"}}})
    new = db_conn.execute("SELECT id FROM recipes WHERE name = ?", ("Porridge (Ann's)",)).fetchone()["id"]
    assert _db.recipe_get_ingredients(db_conn, new)[0]["fdc_id"] == oats  # your own Oats


# ── One memory with starter updates ───────────────────────────────────────

def test_a_starter_food_has_the_same_identity_in_both_routes(db_conn: sqlite3.Connection) -> None:
    fid = _custom_food(db_conn, "* Tofu", _nut())
    db_conn.execute("UPDATE foods SET starter_key = '-42' WHERE fdc_id = ?", (fid,))
    assert sb.local_food_key(_db.get_cached_food(db_conn, fid)) == demo_data.starter_food_memory_key({"fdc_id": -42})
    _db.cache_food(db_conn, 171287, "Egg", "SR Legacy", None, None, None, _nut(), [])
    assert sb.local_food_key(_db.get_cached_food(db_conn, 171287)) == demo_data.starter_food_memory_key({"fdc_id": 171287})


def test_an_answer_in_a_shared_file_stops_the_update_offer(db_conn: sqlite3.Connection, monkeypatch) -> None:
    def starter(protein):
        return {"fdc_id": 171287, "name": "* Egg", "data_type": "SR Legacy",
                "nutrients": _nut(protein=protein), "portions": []}
    monkeypatch.setattr(demo_data, "DEMO_PANTRY", [])
    monkeypatch.setattr(demo_data, "DEMO_RECIPES", [])
    monkeypatch.setattr(demo_data, "DEMO_FOODS", [starter(10.0)])
    demo_data.load_demo_data(db_conn)
    demo_data.record_version_changes()
    monkeypatch.setattr(demo_data, "DEMO_FOODS", [starter(13.0)])
    assert demo_data.pending_changes(db_conn)["improved_foods"]

    text = _bundle([{"name": "* Egg", "key": "food:171287", "nutrients": _nut(protein=13.0)}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {"action": "keep"}}})
    assert demo_data.pending_changes(db_conn)["improved_foods"] == []


def test_keep_mine_on_an_update_also_settles_the_shared_file(db_conn: sqlite3.Connection, monkeypatch) -> None:
    def starter(protein):
        return {"fdc_id": 171287, "name": "* Egg", "data_type": "SR Legacy",
                "nutrients": _nut(protein=protein), "portions": []}
    monkeypatch.setattr(demo_data, "DEMO_PANTRY", [])
    monkeypatch.setattr(demo_data, "DEMO_RECIPES", [])
    monkeypatch.setattr(demo_data, "DEMO_FOODS", [starter(10.0)])
    demo_data.load_demo_data(db_conn)
    demo_data.record_version_changes()
    monkeypatch.setattr(demo_data, "DEMO_FOODS", [starter(13.0)])
    assert demo_data.pending_changes(db_conn)["improved_foods"]  # Settings → 12 lists it
    demo_data.decline_improvements(db_conn)

    text = _bundle([{"name": "* Egg", "key": "food:171287", "nutrients": _nut(protein=13.0)}])
    _f, _r, plan, _w = _plan(db_conn, text)
    assert plan["foods"][0]["status"] == "settled"


# ── The pages ─────────────────────────────────────────────────────────────

def test_share_page_export_and_import_through_the_web(client: TestClient) -> None:
    with _db.get_db() as conn:
        oats = _custom_food(conn, "Oats", _nut())
        rid = _recipe(conn, "Porridge", [(oats, "Oats", 50, "g", None)])
    page = client.get("/share")
    assert page.status_code == 200 and "Porridge" in page.text and "Oats" in page.text

    resp = client.post("/share/export.csv", data={"recipe": [str(rid)]})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    text = resp.text

    with _db.get_db() as conn:
        conn.execute("UPDATE recipes SET servings = 6 WHERE id = ?", (rid,))
    preview = client.post("/share/import", data={"action": "preview", "bundle_text": text})
    assert preview.status_code == 200
    assert "Recipe: Porridge" in preview.text and "Replace mine" in preview.text

    done = client.post("/share/import", data={"action": "confirm", "bundle_text": text,
                                              "recipe-0-action": "replace"})
    assert "1 recipe replaced" in done.text
    with _db.get_db() as conn:
        assert _db.recipe_get(conn, rid)["servings"] == 2


def test_export_with_nothing_ticked_says_so(client: TestClient) -> None:
    resp = client.post("/share/export.csv", data={}, follow_redirects=True)
    assert "Nothing was ticked" in resp.text


def test_settings_lists_always_kept_items_and_ask_again_works(client: TestClient) -> None:
    with _db.get_db() as conn:
        dec.record(conn, "food-name:oats", "Oats", "abc", always_keep=True)
    assert "Ask me again" in client.get("/settings").text
    client.post("/share/ask-again", data={"item_key": "food-name:oats"})
    with _db.get_db() as conn:
        assert dec.always_kept(conn) == []


def test_food_choices_through_the_web(client: TestClient) -> None:
    with _db.get_db() as conn:
        mine = _custom_food(conn, "Oats", _nut(protein=10.0, calories=100.0))
    text = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0, calories=380.0)},
                    {"name": "Rye", "nutrients": _nut()}])
    preview = client.post("/share/import", data={"action": "preview", "bundle_text": text})
    assert "Food: Oats" in preview.text and "Update my copy with the values I tick" in preview.text
    assert 'name="food-0-keys" value="protein_g"' in preview.text
    assert 'name="food-1-add"' in preview.text

    # Rye unticked (sends nothing); only protein taken for Oats.
    done = client.post("/share/import", data={"action": "confirm", "bundle_text": text,
                                              "food-0-action": "update", "food-0-keys": ["protein_g"]})
    assert "1 food updated" in done.text
    with _db.get_db() as conn:
        n = _nutrients(conn, mine)
        assert (n["protein_g"], n["calories"]) == (13.0, 100.0)
        assert [r["name"] for r in _db.list_cached_foods(conn)] == ["Oats"]
    again = client.post("/share/import", data={"action": "preview", "bundle_text": text})
    assert "you already decided about this version" in again.text


# ── Data-check marks, older versions, past meals (2026-12-02) ─────────────

def _marks(conn, fid: int) -> set:
    return _db.food_data_ignores(conn).get(fid, set())


def test_export_carries_the_foods_data_check_marks(db_conn: sqlite3.Connection) -> None:
    fid = _custom_food(db_conn, "Wine", _nut())
    for key in ("aa", "calories_ok", "iodine_mcg", "not_a_mark"):
        _db.set_food_data_ignore(db_conn, fid, key, True)
    text, _ = sb.build_bundle(db_conn, [fid], [])
    foods, _r, _w = sb.parse_bundle(text)
    assert foods[0]["marks"] == ["aa", "calories_ok", "iodine_mcg"]


def test_each_mark_is_offered_on_its_own_and_only_ticked_ones_are_written(db_conn: sqlite3.Connection) -> None:
    mine = _custom_food(db_conn, "Wine", _nut())
    _db.set_food_data_ignore(db_conn, mine, "vitamins", True)  # the user's own mark
    text = _bundle([{"name": "Wine", "nutrients": _nut(), "marks": ["aa", "minerals", "vitamins", "calories_ok"]}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    p = plan["foods"][0]
    # Values all the same; the marks alone make it a different version, and
    # only marks the user lacks are offered, each unticked (not a starter).
    assert p["status"] == "conflict"
    assert [(m["key"], m["checked"]) for m in p["mark_rows"]] == [
        ("aa", False), ("calories_ok", False), ("minerals", False)]
    assert p["mark_rows"][0]["label"] == "Amino Acids: not needed"

    out = sb.apply_import(db_conn, foods, recipes, plan,
                          {"foods": {0: {"action": "update", "marks": ["aa", "bogus"]}}})
    assert out["foods_updated"] == 1
    assert _marks(db_conn, mine) == {"vitamins", "aa"}

    # The turned-down marks, unchanged, aren't asked about again.
    _f, _r, plan2, _w = _plan(db_conn, text)
    assert plan2["foods"][0]["status"] == "settled"


def test_a_mark_turned_down_is_offered_again_only_beside_a_new_one(db_conn: sqlite3.Connection) -> None:
    _custom_food(db_conn, "Wine", _nut())
    v1 = _bundle([{"name": "Wine", "nutrients": _nut(), "marks": ["aa"]}])
    foods, recipes, plan, _w = _plan(db_conn, v1)
    sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {"action": "keep"}}})
    v2 = _bundle([{"name": "Wine", "nutrients": _nut(), "marks": ["aa", "minerals"]}])
    _f, _r, plan2, _w = _plan(db_conn, v2)
    p = plan2["foods"][0]
    assert [m["key"] for m in p["mark_rows"]] == ["minerals"] and p["offered_before"] == 1


def test_a_new_food_arrives_with_its_marks(db_conn: sqlite3.Connection) -> None:
    text = _bundle([{"name": "Wine", "nutrients": _nut(), "marks": ["aa", "calories_ok"]}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    sb.apply_import(db_conn, foods, recipes, plan, {})
    fid = _db.list_cached_foods(db_conn)[0]["fdc_id"]
    assert _marks(db_conn, fid) == {"aa", "calories_ok"}


def test_a_food_without_marks_hashes_as_before_marks_were_shared() -> None:
    assert dec.food_hash(_nut(), []) == dec.food_hash(_nut(), [], []) != dec.food_hash(_nut(), [], ["aa"])


def test_an_older_version_is_shared_by_name_never_by_its_number(db_conn: sqlite3.Connection) -> None:
    """Older versions are numbered per install from -8,000,000,000: sent by
    number, sender's Oats matched the recipient's Milk."""
    _db.cache_food(db_conn, 111, "Oats", "SR Legacy", None, None, None, _nut(protein=13.0))
    meal = _db.meal_create(db_conn, "B", "2026-01-01")
    _db.meal_add_food(db_conn, meal, 111, "Oats", 50, "g")
    v = _db.create_food_version(db_conn, 111, "2026-06-01")["fdc_id"]
    text, _ = sb.build_bundle(db_conn, [v], [])
    assert f"food:{v}" not in text

    for t in ("food_versions", "meal_items", "foods"):
        db_conn.execute(f"DELETE FROM {t}")
    _db.cache_food(db_conn, 222, "Milk", "SR Legacy", None, None, None, _nut(protein=3.4))
    meal2 = _db.meal_create(db_conn, "L", "2026-01-01")
    _db.meal_add_food(db_conn, meal2, 222, "Milk", 200, "g")
    assert _db.create_food_version(db_conn, 222, "2026-06-01")["fdc_id"] == v  # same number here
    _f, _r, plan, _w = _plan(db_conn, text)
    assert plan["foods"][0]["status"] == "new"
    # A file written by hand with that number is read as having no key.
    hand = _bundle([{"name": "Oats", "key": f"food:{v}", "nutrients": _nut()}])
    assert sb.parse_bundle(hand)[0][0]["key"] == ""


def test_share_page_leaves_out_older_versions(client: TestClient) -> None:
    with _db.get_db() as conn:
        _db.cache_food(conn, 111, "Oats Quaker", "SR Legacy", None, None, None, _nut())
        meal = _db.meal_create(conn, "B", "2026-01-01")
        _db.meal_add_food(conn, meal, 111, "Oats Quaker", 50, "g")
        v = _db.create_food_version(conn, 111, "2026-06-01")["fdc_id"]
    page = client.get("/share").text
    assert 'value="111"' in page and f'value="{v}"' not in page


def test_updating_a_logged_food_can_keep_past_meals_as_eaten(db_conn: sqlite3.Connection) -> None:
    mine = _custom_food(db_conn, "Oats", _nut(protein=10.0))
    old_meal = _db.meal_create(db_conn, "B", "2026-01-01")
    _db.meal_add_food(db_conn, old_meal, mine, "Oats", 50, "g")
    text = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0)}])
    foods, recipes, plan, _w = _plan(db_conn, text)
    p = plan["foods"][0]
    assert p["meal_items_before"] == 1 and p["today"] == datetime.date.today().isoformat()

    out = sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {
        "action": "update", "keys": ["protein_g"], "keep_before": p["today"]}}})
    assert out["meal_items_kept"] == 1
    item = _db.meal_get_items(db_conn, old_meal)[0]
    assert _db.is_version_id(item["fdc_id"]) and _nutrients(db_conn, item["fdc_id"])["protein_g"] == 10.0
    assert _nutrients(db_conn, mine)["protein_g"] == 13.0


def test_without_keep_past_meals_take_the_new_values(db_conn: sqlite3.Connection) -> None:
    mine = _custom_food(db_conn, "Oats", _nut(protein=10.0))
    old_meal = _db.meal_create(db_conn, "B", "2026-01-01")
    _db.meal_add_food(db_conn, old_meal, mine, "Oats", 50, "g")
    foods, recipes, plan, _w = _plan(db_conn, _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0)}]))
    out = sb.apply_import(db_conn, foods, recipes, plan,
                          {"foods": {0: {"action": "update", "keys": ["protein_g"]}}})
    assert out["meal_items_kept"] == 0
    assert _db.meal_get_items(db_conn, old_meal)[0]["fdc_id"] == mine


def test_review_page_offers_marks_and_keeping_past_meals(client: TestClient) -> None:
    with _db.get_db() as conn:
        mine = _custom_food(conn, "Oats", _nut(protein=10.0))
        meal = _db.meal_create(conn, "B", "2026-01-01")
        _db.meal_add_food(conn, meal, mine, "Oats", 50, "g")
    text = _bundle([{"name": "Oats", "nutrients": _nut(protein=13.0), "marks": ["aa"]}])
    preview = client.post("/share/import", data={"action": "preview", "bundle_text": text}).text
    assert 'name="food-0-marks" value="aa"' in preview
    assert 'name="food-0-keep_version"' in preview and "1 meal item before today" in preview
    done = client.post("/share/import", data={
        "action": "confirm", "bundle_text": text, "food-0-action": "update", "food-0-keys": "protein_g",
        "food-0-marks": "aa", "food-0-keep_version": "1",
        "food-0-keep_before": datetime.date.today().isoformat()}).text
    assert "1 logged meal item keeps the values it was eaten with" in done
    with _db.get_db() as conn:
        assert "aa" in _marks(conn, mine)


# ── GI and DIAAS estimates (2026-12-02) ───────────────────────────────────

_GI_2008 = "Atkinson 2008 international GI tables: Oats, rolled"
_GI_2021 = "Atkinson 2021 international GI tables: Oats, rolled"


def _bundle_with_estimates(**cols) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=sb.BUNDLE_COLUMNS, extrasaction="ignore")
    w.writeheader()
    w.writerow({"kind": "food", "key": "", "name": "Oats", "portions": "[]", **_nut(), **cols})
    return buf.getvalue()


def test_export_carries_shareable_estimates_and_withholds_a_2021_gi(db_conn: sqlite3.Connection) -> None:
    shared = _custom_food(db_conn, "Oats", _nut())
    _db.upsert_food_annotation(db_conn, shared, gi_estimate=55, gi_source=_GI_2008,
                               diaas_estimate=0.57, diaas_source="FAO 2013")
    held = _custom_food(db_conn, "Rye", _nut())
    _db.upsert_food_annotation(db_conn, held, gi_estimate=48, gi_source=_GI_2021, gi_no_prompt=1)
    text, _ = sb.build_bundle(db_conn, [shared, held], [])
    assert "Atkinson 2021" not in text
    foods, _r, _w = sb.parse_bundle(text)
    oats, rye = sorted(foods, key=lambda f: f["name"])
    assert oats["estimates"] == {"gi": (55.0, _GI_2008), "diaas": (0.57, "FAO 2013")}
    assert not oats["gi_withheld"]
    assert rye["estimates"] == {} and rye["gi_withheld"] and "gi" in rye["marks"]


def test_a_new_food_arrives_with_its_estimates_and_gi_mark(db_conn: sqlite3.Connection) -> None:
    text = _bundle_with_estimates(gi_estimate="55", gi_source="", diaas_estimate="0.6", marks="gi")
    foods, recipes, plan, _w = _plan(db_conn, text)
    sb.apply_import(db_conn, foods, recipes, plan, {})
    fid = _db.list_cached_foods(db_conn)[0]["fdc_id"]
    ann = _db.get_food_annotation(db_conn, fid)
    assert (ann["gi_estimate"], ann["gi_source"]) == (55.0, sb.SHARED_SOURCE)
    assert (ann["diaas_estimate"], ann["gi_no_prompt"]) == (0.6, 1)


def test_each_estimate_is_offered_and_only_ticked_ones_are_written(db_conn: sqlite3.Connection) -> None:
    mine = _custom_food(db_conn, "Oats", _nut())
    _db.upsert_food_annotation(db_conn, mine, diaas_estimate=0.5, diaas_source="mine")
    text = _bundle_with_estimates(gi_estimate="55", gi_source=_GI_2008, diaas_estimate="0.57")
    foods, recipes, plan, _w = _plan(db_conn, text)
    p = plan["foods"][0]
    # The values are the same: the estimates alone make it another version.
    assert p["status"] == "conflict"
    rows = {e["key"]: (e["status"], e["checked"], e["current"], e["incoming"]) for e in p["estimate_rows"]}
    assert rows == {"gi": ("fill", True, None, 55.0), "diaas": ("differs", False, 0.5, 0.57)}

    sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {"action": "update", "estimates": ["gi", "x"]}}})
    ann = _db.get_food_annotation(db_conn, mine)
    assert (ann["gi_estimate"], ann["gi_source"], ann["diaas_estimate"]) == (55.0, _GI_2008, 0.5)
    # The DIAAS turned down, unchanged, isn't asked about again.
    _f, _r, plan2, _w = _plan(db_conn, text)
    assert plan2["foods"][0]["status"] == "settled"


def test_a_gi_change_can_leave_past_meals_as_eaten(db_conn: sqlite3.Connection) -> None:
    mine = _custom_food(db_conn, "Oats", _nut())
    _db.upsert_food_annotation(db_conn, mine, gi_estimate=60, gi_source=_GI_2008)
    meal = _db.meal_create(db_conn, "B", "2026-01-01")
    _db.meal_add_food(db_conn, meal, mine, "Oats", 50, "g")
    foods, recipes, plan, _w = _plan(db_conn, _bundle_with_estimates(gi_estimate="55", gi_source=_GI_2008))
    p = plan["foods"][0]
    assert p["meal_items_before"] == 1
    out = sb.apply_import(db_conn, foods, recipes, plan, {"foods": {0: {
        "action": "update", "estimates": ["gi"], "keep_before": p["today"]}}})
    item = _db.meal_get_items(db_conn, meal)[0]
    assert out["meal_items_kept"] == 1
    assert _db.get_food_annotation(db_conn, item["fdc_id"])["gi_estimate"] == 60
    assert _db.get_food_annotation(db_conn, mine)["gi_estimate"] == 55


def test_a_food_without_estimates_hashes_as_before() -> None:
    assert dec.food_hash(_nut(), [], [], {}) == dec.food_hash(_nut(), []) != dec.food_hash(_nut(), [], [], {"gi": 55})


def test_review_page_offers_estimates_and_says_why_a_gi_is_missing(client: TestClient) -> None:
    with _db.get_db() as conn:
        mine = _custom_food(conn, "Oats", _nut())
    text = _bundle_with_estimates(diaas_estimate="0.57", gi_withheld="1")
    preview = client.post("/share/import", data={"action": "preview", "bundle_text": text}).text
    assert 'name="food-0-estimates" value="diaas"' in preview
    assert "2021 international GI tables" in preview
    client.post("/share/import", data={"action": "confirm", "bundle_text": text,
                                       "food-0-action": "update", "food-0-estimates": "diaas"})
    with _db.get_db() as conn:
        assert _db.get_food_annotation(conn, mine)["diaas_estimate"] == 0.57

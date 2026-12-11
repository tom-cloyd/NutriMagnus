"""
test_web.py — smoke tests for the FastAPI web app (web/backend.py).

Uses fastapi.testclient.TestClient (requires httpx — not in requirements.txt,
same as pytest; install separately: pip install httpx).

Reuses the shared autouse fixtures (use_test_db, use_test_profile) from
conftest.py for DB/profile isolation, plus a web-specific fixture below
since web/backend.py keeps its own _PREFS_FILE module constant.
"""
import datetime
import io
import json
import pathlib
import re
import urllib.parse
import zipfile

import pytest
from fastapi.testclient import TestClient

import db as _db
from numa_app.services.recipe_nutrients import recipe_aa_indicator
import diaas as _diaas
import profile as _profile
import usda as _usda
import web.backend as backend
from tests.conftest import SAMPLE_NUTRIENTS, _mock_api


@pytest.fixture(autouse=True)
def use_test_web_prefs(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect web/backend.py's own _PREFS_FILE constant to a temp path."""
    prefs_file = tmp_path / "web_prefs.json"
    prefs_file.write_text(json.dumps({"include_animal_foods": True}))
    monkeypatch.setattr(backend, "_PREFS_FILE", prefs_file)


@pytest.fixture()
def client() -> TestClient:
    return TestClient(backend.app)


def test_web_app_self_migrates_without_cli(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression test: the web server used to depend on the CLI having called
    db.init_db() first (they're separate processes). A web server launched on
    its own against a brand-new or un-migrated database would 500 with
    'no such column: archived' (or any other pending migration). The web app's
    lifespan handler must run init_db() itself so it's self-sufficient."""
    fresh_db = tmp_path / "never_touched_by_cli.db"
    monkeypatch.setattr(_db, "_DB_PATH", fresh_db)
    assert not fresh_db.exists()
    with TestClient(backend.app) as fresh_client:
        resp = fresh_client.get("/recipes")
        assert resp.status_code == 200
    assert fresh_db.exists()


# GET routes that take no path params — smoke-test that each renders without error.
_SMOKE_ROUTES = [
    "/",
    "/food/search",
    "/food/analyze-portion",
    "/food/convert",
    "/food/cache",
    "/food/cache/prune",
    "/food/cache/db-check",
    "/pantry",
    "/food/custom-profiles",
    "/food/annotate",
    "/meals",
    "/meals/search",
    "/settings",
    "/recipes",
    "/recipe/new",
    "/summary",
    "/analysis/food-use",
    "/analysis/food-use-recipes",
    "/analysis/whatif",
    "/analysis/whatif-recipes",
    "/analysis/rich-in",
]


@pytest.mark.parametrize("path", _SMOKE_ROUTES)
def test_page_renders(client: TestClient, path: str) -> None:
    resp = client.get(path)
    assert resp.status_code == 200


def test_food_search_by_name(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_api(monkeypatch)
    resp = client.get("/food/search", params={"query": "Chicken"})
    assert resp.status_code == 200
    assert "Chicken" in resp.text


def test_search_results_marked_for_alt_shift_i_clear(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Alt+Shift+I (base.html) hides every [data-search-output] region.
    _mock_api(monkeypatch)
    assert "<div data-search-output>" in client.get("/food/search", params={"query": "Chicken"}).text
    assert "<div data-search-output>" in client.get("/food/cache", params={"q": "Chicken"}).text
    assert "<div data-search-output>" not in client.get("/food/cache").text
    assert "numa-search-cleared" in client.get("/").text


def test_every_main_search_box_lands_on_its_results() -> None:
    # base.html's data-search-form handling is opt-in per form: a page that
    # gains an Alt+Shift+I search box has to join it. The landing itself is
    # tests/e2e/test_search_lands_on_results_e2e.py.
    templates = pathlib.Path(__file__).resolve().parent.parent / "web" / "templates"
    for path in templates.glob("*.html"):
        for form in re.findall(r"<form\b.*?</form>", path.read_text(), re.DOTALL):
            if 'data-ak="i"' in form:
                assert "data-search-form" in form, path.name


def test_food_search_page_defers_usda_off_to_async_endpoint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The initial /food/search response must not block on USDA/OFF — those
    results are fetched by the browser afterward from /food/search-api-results
    (see _search_logic's cache-only fast path)."""
    _mock_api(monkeypatch)
    resp = client.get("/food/search", params={"query": "Chicken"})
    assert resp.status_code == 200
    assert "broilers or fryers" not in resp.text
    assert "search-api-results" in resp.text  # JS fetch call is present

    api_resp = client.get("/food/search-api-results", params={"query": "Chicken"})
    assert api_resp.status_code == 200
    assert "broilers or fryers" in api_resp.text


def test_analyze_portion_page_defers_usda_off_to_async_endpoint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_api(monkeypatch)
    resp = client.post("/food/analyze-portion", data={"query": "Chicken"})
    assert resp.status_code == 200
    assert "broilers or fryers" not in resp.text
    assert "analyze-portion-api-results" in resp.text

    api_resp = client.get("/food/analyze-portion-api-results", params={"query": "Chicken"})
    assert api_resp.status_code == 200
    assert "broilers or fryers" in api_resp.text


def test_food_search_source_filter_isolates_usda(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Source dropdown should let a user isolate one data source — here,
    nothing is cached/pantried, so 'usda' keeps the mocked USDA hit and
    'off' (stubbed to return nothing by the autouse no_off fixture) hides it."""
    _mock_api(monkeypatch)
    usda_only = client.get("/food/search-api-results", params={"query": "Chicken", "source": "usda"})
    assert usda_only.status_code == 200
    assert "broilers or fryers" in usda_only.text

    off_only = client.get("/food/search-api-results", params={"query": "Chicken", "source": "off"})
    assert off_only.status_code == 200
    assert "broilers or fryers" not in off_only.text


def test_food_search_source_filter_option_labels_show_abbreviation_and_full_name(client: TestClient) -> None:
    resp = client.get("/food/search", params={"query": "Chicken"})
    assert resp.status_code == 200
    assert "USDA — USDA FoodData Central" in resp.text
    assert "OFF — Open Food Facts" in resp.text


def test_search_suggestions_endpoint(client: TestClient) -> None:
    """The shared "did you mean" endpoint (see base.html's
    numaInitSearchSuggestions, called by every search box's no-results
    element) — a misspelling of a word in the bundled static datasets gets
    corrected without needing anything cached locally first."""
    resp = client.get("/search/suggestions", params={"query": "brocoli"})
    assert resp.status_code == 200
    assert "broccoli" in resp.json()["suggestions"]

    resp = client.get("/search/suggestions", params={"query": ""})
    assert resp.status_code == 200
    assert resp.json()["suggestions"] == []


def test_meal_add_food_source_filter_isolates_usda(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same source filter, wired into the meal add-food search's async endpoint."""
    import datetime as _dt
    _mock_api(monkeypatch)
    with _db.get_db() as conn:
        meal_id = _db.meal_create(conn, "Test meal", _dt.date.today().isoformat())

    usda_only = client.get(f"/meal/{meal_id}/search-api-results", params={"q": "Chicken", "source": "usda"})
    assert usda_only.status_code == 200
    assert "broilers or fryers" in usda_only.text

    off_only = client.get(f"/meal/{meal_id}/search-api-results", params={"q": "Chicken", "source": "off"})
    assert off_only.status_code == 200
    assert "broilers or fryers" not in off_only.text


def test_food_search_by_barcode_found_via_off(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    barcode = "012345678905"  # UPC-A, 12 digits

    def fake_lookup(bc: str) -> dict:
        assert bc == barcode
        return {
            "fdcId": -2000000001, "name": "Test Bar", "dataType": "Open Food Facts",
            "brand": "Acme", "servingSize": 40.0, "servingUnit": "g",
            "nutrients": {"protein_g": 10.0}, "portions": [],
        }

    monkeypatch.setattr("web.backend._off.lookup_by_barcode", fake_lookup)
    resp = client.get("/food/search", params={"query": barcode})
    assert resp.status_code == 200
    assert "Test Bar" in resp.text

    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, -2000000001)
    assert cached is not None
    assert cached["name"] == "Test Bar"


def test_food_cache_export_csv(client: TestClient) -> None:
    with _db.get_db() as conn:
        _db.cache_food(
            conn, 111111, "Exportable Bar", "Foundation",
            "Test Brand", 40.0, "g", {"protein_g": 5.0, "calories": 120.0},
            [{"description": "1 bar", "gram_weight": 40.0}],
        )
    resp = client.get("/food/cache/export.csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    body = resp.text
    assert "Exportable Bar" in body
    assert "Test Brand" in body
    assert "1 bar" in body
    header = body.splitlines()[0]
    assert "protein_g" in header
    assert "portions" in header


def test_food_cache_import_csv_preview_then_confirm(client: TestClient) -> None:
    csv_text = (
        "name,calories,protein_g,portions\r\n"
        'Imported Bar,150,6.0,"[{""description"": ""1 bar"", ""gram_weight"": 45.0}]"\r\n'
    )
    preview = client.post("/food/cache/import-csv", data={"action": "preview", "csv_text": csv_text})
    assert preview.status_code == 200
    assert "Imported Bar" in preview.text
    assert "Import 1 food into cache" in preview.text

    confirm = client.post(
        "/food/cache/import-csv", data={"action": "confirm", "csv_text": csv_text}, follow_redirects=False
    )
    assert confirm.status_code == 303
    assert "imported=1" in confirm.headers["location"]

    with _db.get_db() as conn:
        rows = _db.list_cached_foods(conn)
    imported = [r for r in rows if r["name"] == "Imported Bar"]
    assert len(imported) == 1
    assert imported[0]["fdc_id"] < 0
    nutrients = json.loads(imported[0]["nutrients_json"])
    assert nutrients["calories"] == 150.0
    portions = json.loads(imported[0]["portions_json"])
    assert portions == [{"description": "1 bar", "gram_weight": 45.0}]


def test_food_cache_import_csv_bad_row_shows_warning_not_500(client: TestClient) -> None:
    resp = client.post("/food/cache/import-csv", data={"action": "preview", "csv_text": "a,b\n1,2\n"})
    assert resp.status_code == 200
    assert "No valid food records" in resp.text
    assert "name" in resp.text


def test_recipe_export_csv_then_import_round_trip(client: TestClient) -> None:
    with _db.get_db() as conn:
        _db.cache_food(conn, 222222, "Round Trip Quinoa", "Foundation", None, None, None,
                        {"calories": 100.0, "protein_g": 5.0}, [])
        sub_id = _db.recipe_create(conn, "Round Trip Cooked Quinoa", "", 2, "Boil it.")
        _db.recipe_add_ingredient(conn, sub_id, 222222, "Round Trip Quinoa", 100.0, "100 g")
        main_id = _db.recipe_create(conn, "Round Trip Quinoa Bowl", "tasty", 1, "Combine.")
        _db.recipe_add_ingredient(conn, main_id, 0, "Round Trip Cooked Quinoa", 1.0,
                                   "1 serving", ref_recipe_id=sub_id)

    export_resp = client.get(f"/recipe/{main_id}/export.csv")
    assert export_resp.status_code == 200
    assert export_resp.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(export_resp.content))
    recipes_text = zf.read("recipes.csv").decode("utf-8")
    foods_text = zf.read("foods.csv").decode("utf-8")
    assert "Round Trip Quinoa Bowl" in recipes_text
    assert "Round Trip Cooked Quinoa" in recipes_text
    assert "Round Trip Quinoa" in foods_text

    # Import into a database that doesn't have any of this yet — delete the originals first.
    with _db.get_db() as conn:
        _db.recipe_delete(conn, main_id)
        _db.recipe_delete(conn, sub_id)
        _db.delete_cached_food(conn, 222222)

    preview = client.post("/recipe/import-csv", data={
        "action": "preview", "recipes_text": recipes_text, "foods_text": foods_text,
    })
    assert preview.status_code == 200
    assert "Round Trip Quinoa Bowl" in preview.text
    assert "Round Trip Cooked Quinoa" in preview.text

    confirm = client.post("/recipe/import-csv", data={
        "action": "confirm", "recipes_text": recipes_text, "foods_text": foods_text,
    }, follow_redirects=False)
    assert confirm.status_code == 303
    assert "recipes_created=2" in confirm.headers["location"]

    with _db.get_db() as conn:
        recipes = {r["name"]: r["id"] for r in _db.recipe_list(conn)}
        assert "Round Trip Quinoa Bowl" in recipes
        assert "Round Trip Cooked Quinoa" in recipes
        bowl_ings = _db.recipe_get_ingredients(conn, recipes["Round Trip Quinoa Bowl"])
        assert bowl_ings[0]["ref_recipe_id"] == recipes["Round Trip Cooked Quinoa"]
        sub_ings = _db.recipe_get_ingredients(conn, recipes["Round Trip Cooked Quinoa"])
        assert sub_ings[0]["food_name"] == "Round Trip Quinoa"
        foods = [f["name"] for f in _db.list_cached_foods(conn)]
        assert "Round Trip Quinoa" in foods


def test_recipe_edit_running_totals_include_subrecipe_ingredient(client: TestClient) -> None:
    with _db.get_db() as conn:
        _db.cache_food(conn, 222223, "Running Totals Quinoa", "Foundation", None, None, None,
                        {"calories": 100.0, "protein_g": 5.0}, [])
        sub_id = _db.recipe_create(conn, "Running Totals Cooked Quinoa", "", 2, "Boil it.")
        _db.recipe_add_ingredient(conn, sub_id, 222223, "Running Totals Quinoa", 100.0, "100 g")
        main_id = _db.recipe_create(conn, "Running Totals Quinoa Bowl", "", 1, "Combine.")
        _db.recipe_add_ingredient(conn, main_id, 0, "Running Totals Cooked Quinoa", 1.0,
                                   "1 serving", ref_recipe_id=sub_id)

    resp = client.get(f"/recipe/{main_id}/edit")
    assert resp.status_code == 200
    # Sub-recipe is 2 servings of 100 g quinoa (5 g protein/100 g) = 5 g protein
    # for the whole batch; the main recipe uses 1 of those 2 servings, so its
    # running total must include 2.5 g of protein from the sub-recipe alone —
    # a hand-rolled direct-ingredients-only loop would show 0 g here.
    assert "2.5&thinsp;g" in resp.text


def test_recipe_edit_total_volume_persists_across_other_saves(client: TestClient, db_conn) -> None:
    """Total yield volume is a recipe-level "portion size" field (alongside
    servings and total yield weight) set on the Edit Recipe page. It must
    survive later saves from the Instructions and Introduction forms, which
    each re-save the whole recipe row — a prior bug omitted total_volume (and
    serving_size) from those calls, silently wiping them back to null."""
    resp = client.post("/recipe/new", data={"name": "Soup", "servings": 4}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    client.post(f"/recipe/{recipe_id}/edit", data={
        "name": "Soup", "servings": 4,
        "total_weight": "1000", "total_weight_unit": "g",
        "total_volume": "1200",
    }, follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["total_volume"] == 1200.0
    assert recipe["total_volume_unit"] == "ml"

    client.post(f"/recipe/{recipe_id}/instructions", data={"instructions": "Simmer."}, follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["total_volume"] == 1200.0

    client.post(f"/recipe/{recipe_id}/instructions", data={"instructions": "Then season."}, follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["total_volume"] == 1200.0


def test_data_entry_safety_note_and_guard_on_every_edit_page(
    client: TestClient, cached_food, db_conn
) -> None:
    """Every page with a substantial edit form shows the "Data-entered
    safety" note AND marks that form with data-leave-guard — the note
    describes base.html's leave guard, so a page showing one without the
    other would promise a rescue that never happens."""
    resp = client.post("/recipe/new", data={"name": "Guarded", "servings": 2}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    meal_id = _db.meal_create(db_conn, "Guarded meal", datetime.date.today().isoformat())
    db_conn.commit()

    pages = [
        f"/recipe/{recipe_id}/edit",
        f"/meal/{meal_id}",
        f"/food/custom-profiles/{cached_food['fdcId']}/edit",
        f"/food/annotate/{cached_food['fdcId']}",
        "/settings",
    ]
    for path in pages:
        page = client.get(path)
        assert page.status_code == 200, path
        assert "Data-entered safety:" in page.text, path
        assert "data-leave-guard=" in page.text, path


def test_custom_profile_autosave_undo_restores_exactly(
    client: TestClient, cached_food, db_conn
) -> None:
    """Edit Custom Profile opts into base.html's data-leave-guard-autosave:
    running a search saves pending edits first, and the Undo re-posts the
    form's page-load values. That Undo is only honest if re-posting those
    values is an exact revert — i.e. the POST rewrites every field from
    what is submitted. Pin that premise."""
    from html.parser import HTMLParser

    class _PostForm(HTMLParser):
        def __init__(self):
            super().__init__()
            self.in_form, self.fields, self._ta = False, [], None
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "form" and a.get("method") == "post" and "data-leave-guard" in a:
                self.in_form = True
                assert "data-leave-guard-autosave" in a
            elif self.in_form and tag == "input" and a.get("name") and a.get("type") != "submit":
                self.fields.append((a["name"], a.get("value") or ""))
            elif self.in_form and tag == "textarea" and a.get("name"):
                self._ta = [a["name"], ""]
        def handle_data(self, data):
            if self._ta is not None:
                self._ta[1] += data
        def handle_endtag(self, tag):
            if tag == "textarea" and self._ta is not None:
                self.fields.append(tuple(self._ta)); self._ta = None
            elif tag == "form":
                self.in_form = False

    fdc_id = cached_food["fdcId"]
    url = f"/food/custom-profiles/{fdc_id}/edit"
    # Make it a user-drafted profile first, so the before-state is one the
    # edit form itself produced.
    parser = _PostForm(); parser.feed(client.get(url).text)
    client.post(url, data=dict(parser.fields))
    before = dict(_db.get_cached_food(db_conn, fdc_id))

    parser = _PostForm(); parser.feed(client.get(url).text)
    baseline = dict(parser.fields)
    assert parser.fields, "no fields parsed from the guarded form"
    edited = dict(baseline, name=baseline["name"] + " EDITED", protein_g="99")
    client.post(url, data=edited)
    assert _db.get_cached_food(db_conn, fdc_id)["name"].endswith(" EDITED")

    client.post(url, data=baseline)  # what the Undo button sends
    after = dict(_db.get_cached_food(db_conn, fdc_id))
    for col in ("name", "serving_size", "serving_unit", "notes", "nutrients_json", "portions_json"):
        assert after[col] == before[col], col


def test_recipe_notes_round_trip_and_survive_other_saves(client: TestClient, db_conn) -> None:
    """"Notes and documentation" is a free-text recipe field on the Edit
    Recipe page (below Instructions) for anything the user wants on record
    about a recipe — sources, substitutions tried, changes to make. It must
    round-trip through the edit form, show on the recipe detail page, and
    survive the Instructions and Introduction saves, which each re-save the
    whole recipe row (same bug class as total_volume above)."""
    resp = client.post("/recipe/new", data={"name": "Stew", "servings": 4}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    client.post(f"/recipe/{recipe_id}/edit", data={
        "name": "Stew", "servings": 4,
        "notes": "Adapted from Grandma. Halve the salt next time.",
    }, follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["notes"] == "Adapted from Grandma. Halve the salt next time."

    edit_resp = client.get(f"/recipe/{recipe_id}/edit")
    assert "Notes and documentation" in edit_resp.text
    assert "Halve the salt next time." in edit_resp.text

    detail_resp = client.get(f"/recipe/{recipe_id}")
    assert "Notes and Documentation" in detail_resp.text
    assert "Halve the salt next time." in detail_resp.text
    # Last section on the page: no other analysis section follows it.
    assert detail_resp.text.index('id="sec-notes"') > detail_resp.text.index('id="sec-procedure"')
    assert detail_resp.text.rfind('<section id="sec-') == detail_resp.text.index('<section id="sec-notes"')

    client.post(f"/recipe/{recipe_id}/instructions", data={"instructions": "Simmer."}, follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["notes"] == "Adapted from Grandma. Halve the salt next time."

    # Copying a recipe carries its notes over with everything else.
    copy_resp = client.post(f"/recipe/{recipe_id}/copy", follow_redirects=False)
    copy_id = int(copy_resp.headers["location"].split("/recipe/")[1].split("/")[0])
    copied = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (copy_id,)).fetchone()
    assert copied["notes"] == "Adapted from Grandma. Halve the salt next time."


def test_recipe_notes_section_hidden_when_empty(client: TestClient) -> None:
    resp = client.post("/recipe/new", data={"name": "Plain", "servings": 1}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    detail_resp = client.get(f"/recipe/{recipe_id}")
    assert "Notes and Documentation" not in detail_resp.text


def test_recipe_serving_description_shows_everywhere_servings_appear(client: TestClient, db_conn) -> None:
    """Serving description (e.g. "1 muffin") answers "what actually is one
    serving of this recipe" — set once on the Edit Recipe page, it must then
    show up wherever the recipe's serving count is displayed: the Edit Recipe
    field itself, the recipe detail page header, and the Convert tool's named
    portion for this recipe."""
    resp = client.post("/recipe/new", data={"name": "Muffins", "servings": 12}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    client.post(f"/recipe/{recipe_id}/edit", data={
        "name": "Muffins", "servings": 12,
        "total_weight": "600", "total_weight_unit": "g",
        "serving_size": "1 muffin",
    }, follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["serving_size"] == "1 muffin"

    edit_resp = client.get(f"/recipe/{recipe_id}/edit")
    assert 'value="1 muffin"' in edit_resp.text

    detail_resp = client.get(f"/recipe/{recipe_id}")
    assert "1 serving = 1 muffin" in detail_resp.text

    convert_resp = client.get(f"/food/convert/recipe/{recipe_id}")
    assert "1 serving (1 muffin)" in convert_resp.text

    # Surviving other recipe-detail saves (regression, same bug class as
    # total_volume above).
    client.post(f"/recipe/{recipe_id}/instructions", data={"instructions": "Bake."}, follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["serving_size"] == "1 muffin"


def test_food_search_by_barcode_prefers_cache_over_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    barcode = "012345678905"
    import openfoodfacts as _off
    off_fdc_id = _off.off_id(barcode)
    with _db.get_db() as conn:
        _db.cache_food(
            conn, off_fdc_id, "Already Cached Bar", "Open Food Facts",
            None, None, None, {"protein_g": 5.0}, None,
        )

    def fail_lookup(bc: str) -> None:
        raise AssertionError("should not hit Open Food Facts when already cached")

    monkeypatch.setattr("web.backend._off.lookup_by_barcode", fail_lookup)
    resp = client.get("/food/search", params={"query": barcode})
    assert resp.status_code == 200
    assert "Already Cached Bar" in resp.text


def test_barcode_search_on_meal_and_recipe_pages(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every search box on the shared pipeline (_run_food_search) finds a
    typed barcode: the instant local pass only checks the cache, the online
    pass asks Open Food Facts and caches the product. Each page also shows
    the barcode hint under its search box."""
    import datetime as _dt
    import openfoodfacts as _off
    barcode = "012345678905"
    calls: list[str] = []

    def fake_lookup(bc: str) -> dict:
        calls.append(bc)
        return {
            "fdcId": _off.off_id(bc), "name": "Pipeline Test Bar", "dataType": "Open Food Facts",
            "brand": "Acme", "servingSize": 40.0, "servingUnit": "g",
            "nutrients": {"protein_g": 10.0}, "portions": [],
        }

    monkeypatch.setattr("web.backend._off.lookup_by_barcode", fake_lookup)
    with _db.get_db() as conn:
        meal_id = _db.meal_create(conn, "Barcode meal", _dt.date.today().isoformat())
        rid = _db.recipe_create(conn, "Barcode Recipe", "", 1, "")

    # Instant render: not cached yet, so no network call and no name search.
    page = client.get(f"/meal/{meal_id}", params={"q": barcode})
    assert page.status_code == 200
    assert calls == []
    assert "12/13-digit barcode finds that one item" in page.text and "<code>!</code> before a word" in page.text

    resp = client.get(f"/meal/{meal_id}/search-api-results", params={"q": barcode})
    assert resp.status_code == 200
    assert "Pipeline Test Bar" in resp.text
    assert calls == [barcode]

    # Now cached: the recipe page's local pass finds it, OFF not asked again.
    page = client.get(f"/recipe/{rid}/edit", params={"q": barcode})
    assert "Pipeline Test Bar" in page.text
    assert "12/13-digit barcode finds that one item" in page.text and "<code>!</code> before a word" in page.text
    rows = client.get("/search-rows/recipe", params={"q": barcode, "id": rid})
    assert "Pipeline Test Bar" in rows.text
    assert calls == [barcode]


def test_food_search_by_barcode_not_found(client: TestClient) -> None:
    resp = client.get("/food/search", params={"query": "012345678905"})
    assert resp.status_code == 200
    assert "not found" in resp.text.lower()


def test_food_detail_page(client: TestClient, cached_food) -> None:
    resp = client.get(f"/food/{cached_food['fdcId']}")
    assert resp.status_code == 200


def test_food_detail_shows_current_gi_diaas_beside_annotate_button(
    client: TestClient, cached_food, db_conn
) -> None:
    """Once a GI or DIAAS value exists, the Annotate button moves to its own
    row after a "DIAAS set at N" line (GI too, unless the GI / GL paragraph
    above already shows it), so coming back from the
    Annotate page shows whether the save took. With neither set, the button
    stays in the main button row and no status line appears."""
    url = f"/food/{cached_food['fdcId']}"
    import re
    def status(html):
        m = re.search(r'id="annotation-status">(.*?)</div>', html, re.S)
        return re.sub(r"<[^>]+>|\s+", " ", m.group(1)) if m else ""
    page = client.get(url).text
    assert 'id="annotation-status"' not in page
    assert "Add or edit GI / DIAAS estimates" in page

    _db.upsert_food_annotation(db_conn, cached_food["fdcId"], gi_estimate=54.6, diaas_estimate=0.873)
    db_conn.commit()
    after = status(client.get(url).text)
    # A set GI is shown in the GI / GL paragraph, so the status line omits it.
    assert "GI set at" not in after and "GI not set" not in after
    assert "GI 55" in client.get(url).text
    assert "DIAAS set at 0.87" in re.sub(r"\s+", " ", after)
    assert "Add or edit GI / DIAAS estimates" in after

    _db.set_food_annotation(db_conn, cached_food["fdcId"], gi_estimate=None, gi_no_prompt=False,
                            diaas_estimate=0.873, diaas_no_prompt=False, prep_context=None)
    db_conn.commit()
    assert "GI not set" in re.sub(r"\s+", " ", status(client.get(url).text))


def test_food_detail_offers_copy_as_draft_and_starter_toggle_for_real_food(
    client: TestClient, cached_food
) -> None:
    """A real (non-drafted) food's own detail page had no "copy as draft"
    entry point at all -- only Food Search/Cache/Pantry rows had one -- and
    no way to mark it as starter content short of hand-editing its name
    (which also wrongly marks it user-modified, blocking future USDA
    refreshes -- see the toggle-starter test below)."""
    resp = client.get(f"/food/{cached_food['fdcId']}")
    assert resp.status_code == 200
    assert "Copy as custom-food draft" in resp.text
    # The starter toggle moved to the Food Cache list (owner's request,
    # 2026-09-30); see test_starter_food_toggle_is_on_food_cache_...
    assert "Edit nutrients" not in resp.text  # that's only for already-drafted foods


def test_toggle_starter_renames_without_marking_user_drafted(
    client: TestClient, cached_food, db_conn
) -> None:
    """The starter-data "* " prefix toggle must be a plain rename -- it must
    NOT set user_drafted, or marking a real USDA food as starter content
    would silently block it from ever refreshing from USDA again."""
    fdc_id = cached_food["fdcId"]
    before = db_conn.execute("SELECT name, user_drafted FROM foods WHERE fdc_id = ?", (fdc_id,)).fetchone()
    assert before["user_drafted"] == 0

    resp = client.post(f"/food/{fdc_id}/toggle-starter", follow_redirects=False)
    assert resp.status_code == 303
    after = db_conn.execute("SELECT name, user_drafted FROM foods WHERE fdc_id = ?", (fdc_id,)).fetchone()
    assert after["name"] == f"* {before['name']}"
    assert after["user_drafted"] == 0  # unchanged -- the key safety property

    # Toggling again removes the prefix and restores the original name.
    resp = client.post(f"/food/{fdc_id}/toggle-starter", follow_redirects=False)
    assert resp.status_code == 303
    restored = db_conn.execute("SELECT name, user_drafted FROM foods WHERE fdc_id = ?", (fdc_id,)).fetchone()
    assert restored["name"] == before["name"]
    assert restored["user_drafted"] == 0


def test_food_detail_protein_summary_uses_default_digestibility_without_diaas_reference(
    client: TestClient, db_conn
) -> None:
    """A food with full amino acid data but no name match in diaas.py's
    curated/category digestibility tables (e.g. a custom draft with an
    unusual name) still gets the 0.82 overall-default digestibility estimate
    (see diaas.get_digestibility()'s fallback order) and a computed DCP --
    same as meal-level DIAAS falls back for unrecognized ingredients. It must
    not show "No amino acid data -- quality analysis unavailable"."""
    fdc_id = 999001
    nutrients = dict(SAMPLE_NUTRIENTS)
    db_conn.execute("""
        INSERT OR REPLACE INTO foods
            (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (fdc_id, "Zorbnuggle Fizzlewort Extract", "User Drafted", None,
          100.0, "g", json.dumps(nutrients), json.dumps([])))
    db_conn.commit()

    resp = client.get(f"/food/{fdc_id}")
    assert resp.status_code == 200
    assert "No amino acid data" not in resp.text
    assert "Digestible Complete Protein (DCP)" in resp.text
    # 0.82 is the digestibility (it was labelled "DIAAS" before 2026-10-10).
    assert "digestibility&thinsp;0.82" in resp.text or "digestibility 0.82" in resp.text


def _insert_aa_food(db_conn, fdc_id: int, name: str, nutrients: dict) -> None:
    db_conn.execute("""
        INSERT OR REPLACE INTO foods
            (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (fdc_id, name, "SR Legacy", None, 100.0, "g", json.dumps(nutrients), json.dumps([])))
    db_conn.commit()


# Buckwheat groats (USDA 170686), per 100 g: every amino acid meets the FAO
# reference in the food (Leucine lowest, 1.028), but at digestibility 0.79
# Leucine and Lysine fall short after digestion — incomplete by DIAAS.
_BUCKWHEAT = {
    "protein_g": 3.38, "aa_tryptophan_g": 0.052, "aa_threonine_g": 0.129,
    "aa_isoleucine_g": 0.127, "aa_leucine_g": 0.212, "aa_lysine_g": 0.172,
    "aa_methionine_g": 0.044, "aa_cystine_g": 0.058, "aa_phenylalanine_g": 0.132,
    "aa_tyrosine_g": 0.064, "aa_valine_g": 0.173, "aa_histidine_g": 0.079,
}


def test_protein_section_scores_after_digestion():
    """The amino acid table's Status follows the after-digestion score (what
    the complete/incomplete verdict is judged on), and "diaas" is the real
    DIAAS — the lowest after-digestion score — not the digestibility."""
    p = backend._protein_section("Buckwheat groats, roasted, cooked", _BUCKWHEAT)
    dig = p["digestibility"]
    assert dig == pytest.approx(0.79)
    assert p["complete"] is False
    assert all(r["score"] >= 1.0 for r in p["aa_rows"])          # all met in the food
    for r in p["aa_rows"]:
        assert r["dig_score"] == pytest.approx(r["score"] * dig, abs=1e-3)
        assert r["met"] == (r["score"] * dig >= 1.0)
    assert p["diaas"] == pytest.approx(min(r["score"] for r in p["aa_rows"]) * dig, abs=1e-3)
    assert p["digestion_limited"] is True
    assert p["short_after_digestion"][:2] == ["Leucine", "Lysine"]


def test_food_page_explains_incomplete_with_every_amino_acid_met(client: TestClient, db_conn) -> None:
    _insert_aa_food(db_conn, 170686, "Buckwheat groats, roasted, cooked", _BUCKWHEAT)
    resp = client.get("/food/170686")
    assert resp.status_code == 200
    assert "After digestion" in resp.text
    assert "Why &ldquo;incomplete&rdquo; when every amino acid is met in the food?" in resp.text
    assert "limited by digestion, not by any one amino acid" in resp.text


def test_food_page_near_gap_shows_diaas_boosters(client: TestClient, db_conn) -> None:
    """Leucine 0.991 after digestion: too small a gap for a gap-closer, so the
    page offers DIAAS boosters — the note above points to them — instead of
    saying every amino acid is covered."""
    near = {k: (v * 1.22 if k.startswith("aa_") else v) for k, v in _BUCKWHEAT.items()}
    _insert_aa_food(db_conn, 170688, "Buckwheat groats, roasted, cooked", near)
    resp = client.get("/food/170688")
    assert resp.status_code == 200
    assert "(see the DIAAS boosters below)" in resp.text
    assert "within 5% of the reference" in resp.text
    assert "no complement needed" not in resp.text
    assert 'id="sec-diaas-boost"' in resp.text
    assert 'id="recalc-complements-btn"' in resp.text   # the boosters' Ignore boxes need it


def test_food_page_no_digestion_note_when_an_amino_acid_is_short_in_the_food(
    client: TestClient, db_conn
) -> None:
    lysine_poor = dict(_BUCKWHEAT, aa_lysine_g=0.08)   # Lysine short even before digestion
    _insert_aa_food(db_conn, 170687, "Buckwheat groats, lysine-poor test", lysine_poor)
    resp = client.get("/food/170687")
    assert "After digestion" in resp.text
    assert "Why &ldquo;incomplete&rdquo;" not in resp.text
    assert "score in the food" in resp.text


def test_food_detail_ul_column_has_footnote(client: TestClient, cached_food) -> None:
    resp = client.get(f"/food/{cached_food['fdcId']}")
    assert resp.status_code == 200
    assert ">UL<" in resp.text
    assert "Tolerable Upper Intake Level" in resp.text
    assert "Nutrient Targets" in resp.text


def test_unknown_food_detail_404s_gracefully(client: TestClient) -> None:
    resp = client.get("/food/999999999")
    assert resp.status_code in (200, 404)


def test_food_print_defaults_to_all_available_sections(client: TestClient, cached_food) -> None:
    resp = client.get(f"/food/{cached_food['fdcId']}/print")
    assert resp.status_code == 200
    assert "Nutrient Table" in resp.text
    assert "Protein Summary" in resp.text
    assert "Protein Quality" in resp.text


def test_food_print_section_selection_is_remembered(client: TestClient, cached_food) -> None:
    fdc_id = cached_food["fdcId"]
    resp = client.get(f"/food/{fdc_id}/print", params={
        "sections": ["protein_summary"], "sections_submitted": "1",
    })
    assert resp.status_code == 200
    assert "Nutrient Table" not in resp.text
    assert "Protein Summary" in resp.text

    resp2 = client.get(f"/food/{fdc_id}/print")
    assert "Nutrient Table" not in resp2.text
    assert "Protein Summary" in resp2.text


# ---------------------------------------------------------------------------
# POST routes — mutating workflows (pantry, meals, recipes, settings, cache)
# ---------------------------------------------------------------------------

def test_pantry_add_and_remove(client: TestClient, db_conn) -> None:
    resp = client.post("/pantry/add", data={"food_name": "Oats"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/pantry?added=1"
    row = db_conn.execute("SELECT * FROM pantry WHERE food_name = 'Oats'").fetchone()
    assert row is not None

    resp = client.post(f"/pantry/remove/{row['id']}", follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute("SELECT * FROM pantry WHERE id = ?", (row["id"],)).fetchone() is None


def test_pantry_search_shows_remove_button_for_food_already_in_pantry(client: TestClient, cached_food, db_conn) -> None:
    """Regression test: searching My Pantry for a food already there used to
    just label the row "Already in pantry" with no action — removing it
    meant scrolling to the pantry list below. The row should offer a Remove
    from pantry button that posts to the existing per-row remove route."""
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)",
        (cached_food["name"], cached_food["fdcId"]),
    )
    db_conn.commit()
    pantry_id = db_conn.execute(
        "SELECT id FROM pantry WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone()["id"]

    resp = client.get("/pantry", params={"search": cached_food["name"]})
    assert resp.status_code == 200
    assert "Remove from pantry" in resp.text
    assert f"/pantry/remove/{pantry_id}" in resp.text
    assert "Already in pantry" not in resp.text


def test_meals_list_complete_box_saves_in_place(client: TestClient, db_conn) -> None:
    """Meals & Log: each row's Complete column is a checkbox showing the meal's
    flag; it sets (never toggles) the flag, in place (X-Numa-Ajax -> JSON), and
    reloads the list after (data-reload) so Day DCP's "*" catches up."""
    resp = client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-11"},
                       follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])

    page = client.get("/meals").text
    action = f'action="/meal/{meal_id}/set-complete" class="js-row-toggle'
    assert action in page
    box = page.split(f'action="/meal/{meal_id}/set-complete"')[1].split("</form>")[0]
    assert 'name="complete"' in box and "checked" not in box and "data-reload" in box

    for _ in range(2):   # sets, not toggles: sending it twice keeps it on
        assert client.post(f"/meal/{meal_id}/set-complete", data={"complete": "1"},
                           headers={"X-Numa-Ajax": "1"}).json() == {"ok": True}
    assert db_conn.execute("SELECT complete FROM meals WHERE id = ?", (meal_id,)).fetchone()[0] == 1
    box = client.get("/meals").text.split(f'action="/meal/{meal_id}/set-complete"')[1].split("</form>")[0]
    assert "checked" in box

    # Unticked sends nothing: clears it. Without the script, back to the same list.
    resp = client.post(f"/meal/{meal_id}/set-complete", data={"next": "/meals?sort=date"},
                       follow_redirects=False)
    assert resp.headers["location"] == "/meals?sort=date"
    assert db_conn.execute("SELECT complete FROM meals WHERE id = ?", (meal_id,)).fetchone()[0] == 0
    assert client.post("/meal/999999/set-complete", data={"complete": "1"},
                       headers={"X-Numa-Ajax": "1"}).json() == {"ok": False}


def test_meal_create_add_food_complete_delete(client: TestClient, cached_food, db_conn) -> None:
    resp = client.post(
        "/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])

    resp = client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    items = db_conn.execute("SELECT * FROM meal_items WHERE meal_id = ?", (meal_id,)).fetchall()
    assert len(items) == 1
    assert items[0]["amount"] == 150.0

    resp = client.post(f"/meal/{meal_id}/complete", follow_redirects=False)
    assert resp.status_code == 303
    meal = db_conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    assert meal["complete"] == 1

    resp = client.post(f"/meal/{meal_id}/delete", follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone() is None


def test_meal_item_records_and_shows_time_entered(client: TestClient, cached_food, db_conn,
                                                 monkeypatch) -> None:
    """An added meal item is stamped with the computer's clock (HH:MM) and the
    meal page's Items list shows it; items from before the column show a dash."""
    import db as _db
    monkeypatch.setattr(_db, "_now_hhmm", lambda: "07:42")
    resp = client.post("/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
                       follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    row = db_conn.execute("SELECT added_time FROM meal_items WHERE meal_id = ?", (meal_id,)).fetchone()
    assert row["added_time"] == "07:42"
    html = client.get(f"/meal/{meal_id}").text
    assert ">Time</th>" in html and "07:42" in html

    db_conn.execute("UPDATE meal_items SET added_time = NULL WHERE meal_id = ?", (meal_id,))
    db_conn.commit()
    assert "07:42" not in client.get(f"/meal/{meal_id}").text


def test_now_hhmm_format() -> None:
    import re, db as _db
    assert re.fullmatch(r"\d\d:\d\d", _db._now_hhmm())


def test_meal_update_item_to_zero_grams(client: TestClient, cached_food, db_conn) -> None:
    resp = client.post(
        "/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )
    item_id = db_conn.execute(
        "SELECT id FROM meal_items WHERE meal_id = ?", (meal_id,)
    ).fetchone()["id"]

    resp = client.post(
        f"/meal/{meal_id}/update/{item_id}", data={"amount": "0"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    item = db_conn.execute("SELECT * FROM meal_items WHERE id = ?", (item_id,)).fetchone()
    assert item["amount"] == 0.0


def test_meal_remove_item_keeps_search(client: TestClient, cached_food, db_conn) -> None:
    """Removing an item returns to the meal with the search still in the URL.
    Without it, the page's persist-search script reloads a second time to put
    the search back, and that lost the scroll position."""
    resp = client.post(
        "/meals/create", data={"name": "Lunch", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )
    item_id = db_conn.execute(
        "SELECT id FROM meal_items WHERE meal_id = ?", (meal_id,)
    ).fetchone()["id"]

    page = client.get(f"/meal/{meal_id}", params={"q": "chicken soup"}).text
    assert f'action="/meal/{meal_id}/remove/{item_id}"' in page
    resp = client.post(
        f"/meal/{meal_id}/remove/{item_id}", data={"q": "chicken soup"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/meal/{meal_id}?q=chicken+soup"
    assert db_conn.execute("SELECT 1 FROM meal_items WHERE id = ?", (item_id,)).fetchone() is None
    # No search: a bare return, as before.
    resp = client.post(f"/meal/{meal_id}/remove/{item_id}", follow_redirects=False)
    assert resp.headers["location"] == f"/meal/{meal_id}"


def test_recipe_new_edit_and_add_ingredient(client: TestClient, cached_food, db_conn) -> None:
    resp = client.post(
        "/recipe/new",
        data={"name": "Lentil Soup", "servings": 4},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    resp = client.post(
        f"/recipe/{recipe_id}/edit",
        data={"name": "Lentil Soup", "description": "Hearty", "servings": 6},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["servings"] == 6
    assert recipe["description"] == "Hearty"

    resp = client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "200 g"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    ingredients = db_conn.execute(
        "SELECT * FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,)
    ).fetchall()
    assert len(ingredients) == 1
    assert ingredients[0]["amount"] == 200.0


def test_recipe_introduction_save_and_display(client: TestClient, db_conn) -> None:
    resp = client.post("/recipe/new", data={"name": "Chili", "servings": 4}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    # Introduction is an ordinary field of the Recipe details form — it has
    # no separate save route or button of its own.
    resp = client.post(
        f"/recipe/{recipe_id}/edit",
        data={"name": "Chili", "servings": 4, "introduction": "A family recipe from grandma."},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["introduction"] == "A family recipe from grandma."

    # Shows on the edit page, within Recipe details (before Ingredients).
    edit_resp = client.get(f"/recipe/{recipe_id}/edit")
    assert edit_resp.text.index("sec-introduction") < edit_resp.text.index("sec-ingredients")
    assert "A family recipe from grandma." in edit_resp.text

    # Shows on the detail page and the print page, right after the title.
    detail_resp = client.get(f"/recipe/{recipe_id}")
    assert "A family recipe from grandma." in detail_resp.text

    print_resp = client.get(f"/recipe/{recipe_id}/print")
    assert print_resp.text.index("Chili") < print_resp.text.index("A family recipe from grandma.")
    assert "Introduction" in print_resp.text  # section checkbox label

    # Unchecking "Introduction" in the print section picker hides it — it is
    # not mandatory.
    hidden_resp = client.get(f"/recipe/{recipe_id}/print", params={
        "sections": ["ingredients"], "sections_submitted": "1",
    })
    assert "A family recipe from grandma." not in hidden_resp.text

    # The recipe page's own "Save instructions" form re-saves the whole
    # recipe row, so it must not clobber the introduction.
    client.post(f"/recipe/{recipe_id}/instructions", data={"instructions": "Simmer."},
                follow_redirects=False)
    recipe = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert recipe["introduction"] == "A family recipe from grandma."
    assert recipe["instructions"] == "Simmer."


def test_print_page_uses_no_grey_body_text(client: TestClient, cached_food) -> None:
    """Printable pages set no light-grey text colour anywhere: mid-greys that
    read fine on screen come out faint on paper. De-emphasis is carried by
    size and italics instead. The two status colours are allowed — they carry
    meaning, and are dark enough to print as dark ink."""
    resp = client.post("/recipe/new", data={"name": "Ink", "servings": 1}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )
    html = client.get(f"/recipe/{recipe_id}/print").text

    allowed = {"#0f5222", "#7a4400", "#fff", "#c00"}
    for colour in re.findall(r"color\s*:\s*(#[0-9a-fA-F]{3,6})", html):
        lowered = colour.lower()
        if lowered in allowed:
            continue
        # Everything else must be dark ink — each channel below 0x66.
        expanded = lowered[1:]
        if len(expanded) == 3:
            expanded = "".join(c * 2 for c in expanded)
        channels = [int(expanded[i:i + 2], 16) for i in (0, 2, 4)]
        assert max(channels) < 0x66, f"light text colour {colour} on a printable page"


def test_print_shows_ingredient_amounts_as_entered(client: TestClient, cached_food, db_conn) -> None:
    """A printable recipe lists each ingredient the way the user typed it
    ("1/2 t"), not the gram weight numa derived from it — "3 g of vanilla
    extract" is not how anyone measures vanilla. The gram weight still backs
    every calculation; it just isn't what prints."""
    resp = client.post("/recipe/new", data={"name": "Spoons", "servings": 1}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "1/2 t"},
        follow_redirects=False,
    )
    ing = _db.recipe_get_ingredients(db_conn, recipe_id)[0]
    assert ing["unit"] == "0.5 t"      # stored as typed…
    assert ing["amount"] != 0.5        # …with grams underneath, as before

    print_html = client.get(f"/recipe/{recipe_id}/print").text
    i = print_html.index("<h2>Ingredients</h2>")
    table = print_html[i:print_html.index("</table>", i)]
    assert "1/2 t" in table            # decimal shown as a cook's fraction
    assert f"{ing['amount']:.1f}&thinsp;g" not in table


def test_print_names_the_limiting_amino_acid_in_plain_words(client: TestClient, db_conn) -> None:
    """A printable analysis whose protein is incomplete used to append the
    limiting amino acid's bare name ("DCP: 1.4 g · Lysine"), which reads as
    though the number itself were somehow Lysine. It now says what the name
    means."""
    nutrients = dict(SAMPLE_NUTRIENTS)
    nutrients["aa_lysine_g"] = 0.05
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?,?,?,?,?)",
        (777001, "Low Lysine Grain", "SR Legacy", json.dumps(nutrients), "[]"),
    )
    db_conn.commit()
    resp = client.post("/recipe/new", data={"name": "Limited", "servings": 1}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": 777001, "food_name": "Low Lysine Grain", "portion_str": "200 g"},
        follow_redirects=False,
    )

    print_html = client.get(f"/recipe/{recipe_id}/print").text
    # Both the one-line header and the Protein Summary section.
    assert print_html.count("(limited by Lysine)") == 2
    assert "&middot; Lysine" not in print_html


def test_recipe_print_protein_summary_says_servings_not_daily_target(client: TestClient, db_conn) -> None:
    """A recipe printout's Protein Summary says how many servings its figures
    describe and how many the recipe makes, and leaves out the % of daily
    target line, which a printed recipe has no use for."""
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?,?,?,?,?)",
        (777002, "Plain Grain", "SR Legacy", json.dumps(SAMPLE_NUTRIENTS), "[]"),
    )
    db_conn.commit()
    resp = client.post("/recipe/new", data={"name": "Pot", "servings": 7}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": 777002, "food_name": "Plain Grain", "portion_str": "700 g"},
        follow_redirects=False,
    )

    body = client.get(f"/recipe/{recipe_id}/print").text.split("</form>")[-1]
    i = body.index("<h2>Protein Summary</h2>")
    section = body[i:body.index("<h2>", i + 1)]
    assert "For 1 serving (recipe makes 7)" in section
    assert "of daily target" not in section


def test_recipe_notes_print_last_and_can_be_unchecked(client: TestClient, cached_food) -> None:
    """Notes and documentation is an optional print section like the others,
    and prints at the very bottom — after the nutritional analysis — matching
    its position on the recipe detail page."""
    resp = client.post("/recipe/new", data={"name": "Chili", "servings": 6}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "200 g"},
        follow_redirects=False,
    )
    client.post(f"/recipe/{recipe_id}/edit", data={
        "name": "Chili", "servings": 6, "notes": "Doubled the cumin, worth keeping.",
    }, follow_redirects=False)

    print_resp = client.get(f"/recipe/{recipe_id}/print")
    body = print_resp.text.split("</form>")[-1]  # past the section-picker checkboxes
    assert "Doubled the cumin, worth keeping." in body
    assert body.index("Notes and Documentation") > body.index("Nutrient Table")

    hidden = client.get(f"/recipe/{recipe_id}/print", params={
        "sections": ["ingredients"], "sections_submitted": "1",
    })
    assert "Doubled the cumin, worth keeping." not in hidden.text


def test_recipe_print_defaults_to_all_available_sections(client: TestClient, cached_food, db_conn) -> None:
    resp = client.post("/recipe/new", data={"name": "Chicken Bowl", "servings": 2}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "200 g"},
        follow_redirects=False,
    )

    resp = client.get(f"/recipe/{recipe_id}/print")
    assert resp.status_code == 200
    assert "Ingredients" in resp.text
    assert "Nutrient Table" in resp.text
    assert "Protein Summary" in resp.text

    resp2 = client.get(f"/recipe/{recipe_id}/print", params={
        "sections": ["ingredients"], "sections_submitted": "1",
    })
    assert "Nutrient Table" not in resp2.text
    assert "Ingredients" in resp2.text

    resp3 = client.get(f"/recipe/{recipe_id}/print")
    assert "Nutrient Table" not in resp3.text
    assert "Ingredients" in resp3.text


def test_recipe_print_exports_html_and_markdown(client: TestClient, cached_food, db_conn, tmp_path) -> None:
    """A recipe printout's export saves an HTML or Markdown file, with the
    sections checked and without the page's controls, in recipe-output/, and
    the printout page comes back saying where the file went."""
    recipe_id = _create_recipe_with_ingredient(client, cached_food)
    page = client.get(f"/recipe/{recipe_id}/print").text
    assert 'value="html"' in page and 'value="md"' in page
    params = {"sections": ["ingredients"], "sections_submitted": "1"}
    out = tmp_path / "recipe-output"

    resp = client.get(f"/recipe/{recipe_id}/print", params={**params, "export": "html"})
    saved = out / "Chicken_Bowl.html"
    assert str(saved) in resp.text and "Update selection" in resp.text
    html = saved.read_text()
    assert "<h1>Chicken Bowl</h1>" in html and "Ingredients" in html
    assert "Nutrient Table" not in html and "Update selection" not in html

    resp = client.get(f"/recipe/{recipe_id}/print", params={**params, "export": "md"})
    saved = out / "Chicken_Bowl.md"
    assert str(saved) in resp.text
    md = saved.read_text()
    assert md.startswith("# Chicken Bowl\n")
    assert "## Ingredients" in md and cached_food["name"] in md
    assert "<" not in md.replace("<br>", "")


def test_recipe_export_asks_for_a_folder_when_none_is_set(client: TestClient, cached_food, monkeypatch, tmp_path) -> None:
    """With no export folder set (Settings → 17), an export saves nothing and
    the printout asks for one; a relative path is refused; a full path is
    saved as the setting (created if missing), the export goes ahead, and the
    notice says the setting was saved (only that once)."""
    import web.backend as backend
    monkeypatch.setattr(backend, "_recipe_output_dir", backend._configured_recipe_output_dir)
    recipe_id = _create_recipe_with_ingredient(client, cached_food)
    params = {"sections": ["ingredients"], "sections_submitted": "1", "export": "md"}

    page = client.get(f"/recipe/{recipe_id}/print", params=params).text
    assert "Where should NuMa save exported recipes?" in page and 'name="output_dir"' in page
    assert 'name="export" value="md"' in page and "Saved:" not in page

    page = client.get(f"/recipe/{recipe_id}/print", params={**params, "output_dir": "relative/dir"}).text
    assert "full path" in page and "Saved:" not in page
    assert backend._configured_recipe_output_dir() is None

    out = tmp_path / "my exports"
    page = client.get(f"/recipe/{recipe_id}/print", params={**params, "output_dir": str(out)}).text
    assert str(out / "Chicken_Bowl.md") in page
    assert "Setting saved:" in page and "Settings &rarr; 17, Recipe Export Folder" in page
    assert (out / "Chicken_Bowl.md").read_text().startswith("# Chicken Bowl\n")
    assert backend._configured_recipe_output_dir() == out

    # Later exports just use the saved folder.
    page = client.get(f"/recipe/{recipe_id}/print", params={**params, "export": "html"}).text
    assert str(out / "Chicken_Bowl.html") in page and "Where should NuMa" not in page
    assert "Setting saved:" not in page


def test_settings_recipe_export_folder_saves_clears_and_refuses_relative(client: TestClient, tmp_path) -> None:
    """Settings → 17 saves the export folder (creating it), refuses a relative
    path without saving it, and clears it when left empty."""
    import web.backend as backend
    out = tmp_path / "exports"
    resp = client.post("/settings/recipe-output", data={"recipe_output_dir": str(out)}, follow_redirects=False)
    assert resp.headers["location"] == "/settings?saved=recipe-output#recipe-output"
    assert out.is_dir() and backend._configured_recipe_output_dir() == out
    assert f'value="{out}"' in client.get("/settings?saved=recipe-output").text

    resp = client.post("/settings/recipe-output", data={"recipe_output_dir": "not/absolute"})
    assert "full path" in resp.text and 'value="not/absolute"' in resp.text
    assert backend._configured_recipe_output_dir() == out

    client.post("/settings/recipe-output", data={"recipe_output_dir": ""})
    assert backend._configured_recipe_output_dir() is None


def _create_recipe_with_ingredient(client: TestClient, cached_food: dict) -> int:
    resp = client.post("/recipe/new", data={"name": "Chicken Bowl", "servings": 2}, follow_redirects=False)
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "200 g"},
        follow_redirects=False,
    )
    return recipe_id


def test_recipe_translate_flow_saves_and_prints(client: TestClient, cached_food) -> None:
    recipe_id = _create_recipe_with_ingredient(client, cached_food)

    resp = client.get(f"/recipe/{recipe_id}/translate", params={"language": "Spanish"})
    assert resp.status_code == 200
    assert "Spanish" in resp.text
    assert "Copy prompt" in resp.text

    reply = json.dumps({
        "name": "Tazón de Pollo",
        "description": "",
        "introduction": "",
        "instructions": "",
        "disclaimer": "Esta es una traducción al español...",
        "ingredients": [
            {"food_name": cached_food["name"] + " (ES)", "notes": "", "volume_display": ""},
        ],
    })
    resp = client.post(
        f"/recipe/{recipe_id}/translate/import",
        data={"response_text": reply, "language": "Spanish", "action": "preview"},
    )
    assert resp.status_code == 200
    assert "Preview" in resp.text
    assert "Tazón de Pollo" in resp.text
    assert "Save this translation" in resp.text

    resp = client.post(
        f"/recipe/{recipe_id}/translate/import",
        data={"response_text": reply, "language": "Spanish", "action": "save"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert f"/recipe/{recipe_id}/translation/" in location

    resp = client.get(location)
    assert resp.status_code == 200
    assert "Tazón de Pollo" in resp.text
    assert "Spanish translation" in resp.text

    resp = client.get(f"/recipe/{recipe_id}")
    assert "Tazón de Pollo" not in resp.text  # original recipe untouched
    assert "Spanish" in resp.text  # listed under Translations

    translation_id = int(location.rstrip("/print").rsplit("/", 1)[-1])
    client.post(f"/recipe/{recipe_id}/translation/{translation_id}/delete", follow_redirects=False)
    resp = client.get(f"/recipe/{recipe_id}")
    assert "Spanish" not in resp.text


def test_recipe_translate_ingredient_count_mismatch_hard_fails(client: TestClient, cached_food) -> None:
    recipe_id = _create_recipe_with_ingredient(client, cached_food)

    reply = json.dumps({
        "name": "Tazón de Pollo",
        "description": "", "introduction": "", "instructions": "", "disclaimer": "",
        "ingredients": [],  # recipe has 1 ingredient — this is a mismatch
    })
    resp = client.post(
        f"/recipe/{recipe_id}/translate/import",
        data={"response_text": reply, "language": "Spanish", "action": "preview"},
    )
    assert resp.status_code == 200
    assert "Could not read that reply" in resp.text
    assert "Save this translation" not in resp.text


def test_meal_print_defaults_to_all_available_sections(client: TestClient, cached_food) -> None:
    resp = client.post(
        "/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )

    resp = client.get(f"/meal/{meal_id}/print")
    assert resp.status_code == 200
    assert "Foods &amp; Recipes" in resp.text
    assert "Nutrient Table" in resp.text


def test_meal_day_print_smoke(client: TestClient, cached_food) -> None:
    resp = client.post(
        "/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )

    resp = client.get(f"/meal/{meal_id}/day/print")
    assert resp.status_code == 200
    assert "Meals" in resp.text
    assert "Nutrient Table" in resp.text


def test_recipe_edit_ingredient_search_shows_id_and_brand(client: TestClient, cached_food) -> None:
    """The ingredient-search table on a recipe's edit page must show each
    result's FDC ID and brand — otherwise same-named foods (e.g. many
    Branded "Tomato Sauce" entries) are indistinguishable in the list."""
    resp = client.post(
        "/recipe/new",
        data={"name": "Chicken Dish", "servings": 2},
        follow_redirects=False,
    )
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    resp = client.get(f"/recipe/{recipe_id}/edit", params={"q": "chicken"})
    assert resp.status_code == 200
    assert 'class="col-id' in resp.text
    assert str(cached_food["fdcId"]) in resp.text


def test_recipe_edit_search_focus_script_covers_recipe_rows_and_defers(client: TestClient, cached_food) -> None:
    """Regression: the cursor-to-first-result autofocus script used to query
    only input[name="portion_str"] — if the first search result was a
    recipe (its row uses name="amount" instead — "servings" before 2026-10-11), focus landed on whatever
    later food row happened to have a portion_str field, or nowhere at all.
    It also used to focus synchronously, which base.html's later
    autofocus-to-Search-button script (search box already has a value on
    this results page) would immediately steal back — same race meal.html's
    version was already written to dodge with setTimeout(0). Both must be
    fixed: the selector must include both field names, and the focus call
    must be deferred."""
    resp = client.post(
        "/recipe/new",
        data={"name": "Chicken Dish", "servings": 2},
        follow_redirects=False,
    )
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    resp = client.get(f"/recipe/{recipe_id}/edit", params={"q": "chicken"})
    assert resp.status_code == 200
    text = resp.text
    assert 'input[name="portion_str"], .add-food-form input[name="amount"]' in text
    assert "addEventListener('DOMContentLoaded', focusFirstResultField)" in text


def test_recipe_ingredient_add_error_preserves_search_results(client: TestClient, cached_food) -> None:
    """Regression test: a bad portion string (e.g. a volume unit with no
    density data) used to redirect back to the edit page without the search
    query, wiping the whole result list and forcing the user to re-search
    from scratch. The redirect must carry `q` through so results stay put."""
    resp = client.post(
        "/recipe/new",
        data={"name": "Chicken Dish", "servings": 2},
        follow_redirects=False,
    )
    recipe_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])

    resp = client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={
            "fdc_id": cached_food["fdcId"],
            "food_name": cached_food["name"],
            "portion_str": "1 zz",
            "q": "chicken",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert "q=chicken" in location
    assert "error=" in location

    resp = client.get(location)
    assert resp.status_code == 200
    assert str(cached_food["fdcId"]) in resp.text
    assert "not recognized" in resp.text


def test_custom_profile_create(client: TestClient, db_conn) -> None:
    resp = client.post(
        "/food/custom-profiles/create", data={"name": "My Homemade Granola"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    row = db_conn.execute(
        "SELECT * FROM foods WHERE name = 'My Homemade Granola' AND user_drafted = 1"
    ).fetchone()
    assert row is not None


def test_food_detail_bare_gram_amount_recovers_piece_portion_label(client: TestClient, db_conn) -> None:
    import json as _json
    # A "piece" food whose portion gram_weight is a scaling placeholder, not
    # a literal weight — e.g. a supplement where "1 tablet" == 100 g so its
    # per-100g nutrients scale to "1 tablet" correctly.
    fdc_id = 999004
    portions = [{"description": "1 tablet", "gram_weight": 100.0}]
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Vitamin D Tablets", "User Drafted", None, None, None,
         _json.dumps({"vitamin_d_mcg": 25.0}), _json.dumps(portions)),
    )
    db_conn.commit()

    # A recipe/meal ingredient link passes only a bare gram total (no
    # portion_str) — here, 2 tablets' worth.
    resp = client.get(f"/food/{fdc_id}", params={"amount": "200"})
    assert resp.status_code == 200
    assert "2 × 1 tablet" in resp.text
    assert "200 g" not in resp.text


def test_nutrient_sections_ul_css_reflects_near_and_over_limit() -> None:
    max_limits = {"sodium_mg": 2300.0}
    # Under 90% of the limit: no warning at all.
    rows = backend._nutrient_sections(
        {"sodium_mg": 500.0}, daily_nutrients={"sodium_mg": 1000.0}, max_limits=max_limits,
    )
    row = next(r for s in rows for r in s["rows"] if r["label"].lower().startswith("sodium"))
    assert row["ul_css"] is None

    # 95% of the limit: "near" warning.
    rows = backend._nutrient_sections(
        {"sodium_mg": 500.0}, daily_nutrients={"sodium_mg": 2185.0}, max_limits=max_limits,
    )
    row = next(r for s in rows for r in s["rows"] if r["label"].lower().startswith("sodium"))
    assert row["ul_css"] == "limit-near"

    # At/over the limit: "over" warning.
    rows = backend._nutrient_sections(
        {"sodium_mg": 500.0}, daily_nutrients={"sodium_mg": 2400.0}, max_limits=max_limits,
    )
    row = next(r for s in rows for r in s["rows"] if r["label"].lower().startswith("sodium"))
    assert row["ul_css"] == "limit-over"


def test_custom_profile_copy_nutrients_overwrites_with_source_values(
    client: TestClient, db_conn, cached_food: dict
) -> None:
    resp = client.post(
        "/food/custom-profiles/create", data={"name": "Blank Draft"}, follow_redirects=False,
    )
    draft_id = int(resp.headers["location"].rsplit("/", 1)[-1].split("?")[0])

    resp = client.post(
        f"/food/custom-profiles/{draft_id}/copy-nutrients",
        data={"source_fdc_id": cached_food["fdcId"], "keys": list(cached_food["nutrients"].keys())},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "nutrients_applied=ok" in resp.headers["location"]

    row = db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = ?", (draft_id,)).fetchone()
    copied = json.loads(row["nutrients_json"])
    # A raw, unscaled copy of the source's per-100g values — not scaled to
    # the draft's own (nonexistent) protein content.
    assert copied["protein_g"] == cached_food["nutrients"]["protein_g"]
    assert copied["aa_lysine_g"] == cached_food["nutrients"]["aa_lysine_g"]


def test_custom_profile_copy_nutrients_select_page_lists_source_fields(
    client: TestClient, cached_food: dict
) -> None:
    resp = client.post("/food/custom-profiles/create", data={"name": "Blank Draft"}, follow_redirects=False)
    draft_id = int(resp.headers["location"].rsplit("/", 1)[-1].split("?")[0])

    resp = client.get(
        f"/food/custom-profiles/{draft_id}/copy-nutrients/select",
        params={"source_fdc_id": cached_food["fdcId"]},
    )
    assert resp.status_code == 200
    assert "Choose fields to copy" in resp.text
    assert "Protein" in resp.text
    assert f'value="{cached_food["nutrients"]["protein_g"]}"' not in resp.text  # sanity: not a raw dump
    assert "data-group-select-all" in resp.text  # per-group select/deselect checkbox
    assert 'name="keys" value="protein_g"' in resp.text


def test_custom_profile_copy_nutrients_selective_leaves_other_fields_alone(
    client: TestClient, db_conn, cached_food: dict
) -> None:
    """Selecting only some fields must merge into the target, not wholesale-replace it."""
    resp = client.post("/food/custom-profiles/create", data={"name": "Blank Draft"}, follow_redirects=False)
    draft_id = int(resp.headers["location"].rsplit("/", 1)[-1].split("?")[0])
    db_conn.execute(
        "UPDATE foods SET nutrients_json = ? WHERE fdc_id = ?",
        (json.dumps({"calcium_mg": 999.0, "protein_g": 1.0}), draft_id),
    )
    db_conn.commit()

    resp = client.post(
        f"/food/custom-profiles/{draft_id}/copy-nutrients",
        data={"source_fdc_id": cached_food["fdcId"], "keys": ["protein_g"]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "nutrients_applied=ok" in resp.headers["location"]

    row = db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = ?", (draft_id,)).fetchone()
    updated = json.loads(row["nutrients_json"])
    assert updated["protein_g"] == cached_food["nutrients"]["protein_g"]
    assert updated["calcium_mg"] == 999.0  # untouched — not part of the selection
    assert "aa_lysine_g" not in updated  # not selected, so not pulled in from source


def test_custom_profile_copy_nutrients_none_selected(client: TestClient, cached_food: dict) -> None:
    resp = client.post("/food/custom-profiles/create", data={"name": "Blank Draft"}, follow_redirects=False)
    draft_id = int(resp.headers["location"].rsplit("/", 1)[-1].split("?")[0])

    resp = client.post(
        f"/food/custom-profiles/{draft_id}/copy-nutrients",
        data={"source_fdc_id": cached_food["fdcId"]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "nutrients_applied=none_selected" in resp.headers["location"]


def test_copy_from_search_creates_draft_from_cached_food(
    client: TestClient, db_conn, cached_food: dict
) -> None:
    """Food Search's "Copy as draft to add AA data" shortcut for a food
    already in the local cache — should skip the fetch and go straight to
    duplicating it as an editable draft."""
    resp = client.post(
        "/food/custom-profiles/copy-from-search",
        data={"fdc_id": cached_food["fdcId"]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    draft_id = int(resp.headers["location"].rsplit("/", 2)[-2])
    row = db_conn.execute(
        "SELECT name, user_drafted, nutrients_json FROM foods WHERE fdc_id = ?", (draft_id,)
    ).fetchone()
    assert row is not None
    assert row["user_drafted"] == 1
    assert row["name"] == f"Copy of {cached_food['name']}"
    copied = json.loads(row["nutrients_json"])
    assert copied["protein_g"] == cached_food["nutrients"]["protein_g"]


def test_copy_from_search_fetches_uncached_food_first(client: TestClient, db_conn, monkeypatch) -> None:
    """Same shortcut for a live search result not yet in the local cache —
    fetches and caches it first (same path pantry-add/meal-add-food use for
    uncached results), then duplicates the now-cached food as a draft."""
    from tests.conftest import SAMPLE_FOOD_DETAIL

    monkeypatch.setattr(backend._usda, "get_food_detail", lambda fdc_id: SAMPLE_FOOD_DETAIL)
    resp = client.post(
        "/food/custom-profiles/copy-from-search",
        data={"fdc_id": SAMPLE_FOOD_DETAIL["fdcId"]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    draft_id = int(resp.headers["location"].rsplit("/", 2)[-2])
    row = db_conn.execute(
        "SELECT name, user_drafted FROM foods WHERE fdc_id = ?", (draft_id,)
    ).fetchone()
    assert row is not None
    assert row["user_drafted"] == 1
    assert row["name"] == f"Copy of {SAMPLE_FOOD_DETAIL['name']}"


def test_settings_profile_update(client: TestClient) -> None:
    resp = client.post(
        "/settings",
        data={"age": 40, "sex": "female", "weight": 65, "activity_level": "moderate"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=profile#profile-saved"

    profile = _profile.load_profile()
    assert profile.age == 40
    assert profile.sex == "female"


def test_settings_height_takes_a_half_inch_at_eleven(client: TestClient) -> None:
    """The inches box allowed 0-11, so the browser refused 5 ft 11.5 in."""
    page = client.get("/settings").text
    box = re.search(r'<input[^>]*name="height_in"[^>]*>', page).group(0)
    assert 'max="11.9"' in box and 'step="0.1"' in box
    client.post("/settings", data={"age": 40, "sex": "male", "weight": 80, "activity_level": "moderate",
                                   "height_unit": "imperial", "height_ft": 5, "height_in": 11.5})
    assert _profile.load_profile().height_cm == round(_profile.ftin_to_cm(5, 11.5), 1)


def test_summary_shows_diet_aware_notes_for_plant_only(client: TestClient, cached_food) -> None:
    client.post("/settings/diet", data={"diet_pref": "plant_only"}, follow_redirects=False)

    resp = client.post(
        "/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )

    resp = client.get("/summary/2026-07-11")
    assert resp.status_code == 200
    assert "iron and zinc" in resp.text.lower()
    # SAMPLE_NUTRIENTS has no b12_mcg key → 0 intake → well under 50% of RDA
    assert "B12" in resp.text
    assert "supplement or fortified food" in resp.text


def test_summary_shows_no_diet_notes_for_all_animal_foods(client: TestClient, cached_food) -> None:
    resp = client.post(
        "/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )

    resp = client.get("/summary/2026-07-11")
    assert resp.status_code == 200
    assert "iron and zinc" not in resp.text.lower()
    assert "supplement or fortified food" not in resp.text


def test_optimal_and_max_limit_columns_render(client: TestClient, cached_food, db_conn) -> None:
    """Configuring a Profile Optimal target and a max limit adds the corresponding
    columns/rows to the food, meal, and daily-summary nutrient tables without error."""
    profile = _profile.load_profile()
    profile.optimal_targets = {"vitamin_d_mcg": 50.0}
    profile.max_limits = {"sodium_mg": 0.01}  # trivially low — always triggers the warning
    _profile.save_profile(profile)

    resp = client.get(f"/food/{cached_food['fdcId']}")
    assert resp.status_code == 200
    assert "Revised Optimal goal" in resp.text
    assert "% of Revised Optimal" in resp.text

    resp = client.post(
        "/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )

    resp = client.get(f"/meal/{meal_id}")
    assert resp.status_code == 200
    assert "Revised Optimal goal" in resp.text
    assert "limit-near" in resp.text or "limit-over" in resp.text

    resp = client.get("/summary/2026-07-11")
    assert resp.status_code == 200
    assert "Revised Optimal goal" in resp.text


def test_settings_nutrient_target_set_and_clear(client: TestClient) -> None:
    resp = client.get("/settings")
    assert resp.status_code == 200
    assert "Nutrient Targets" in resp.text

    resp = client.post(
        "/settings/nutrient-target",
        data={"key": "vitamin_d_mcg", "optimal": "50", "limit": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=nutrient_target#nutrient-targets"
    profile = _profile.load_profile()
    assert profile.optimal_targets == {"vitamin_d_mcg": 50.0}

    # A row with a saved value says so, on any visit: its button reads
    # "Saved", in red; rows with nothing saved still read "Save".
    resp = client.get("/settings")
    assert "value=\"50.0\"" in resp.text
    assert resp.text.count(">Saved</button>") == 1
    assert 'text-danger js-nt-saved">Saved</button>' in resp.text

    # Clearing: empty optimal field removes the entry
    client.post(
        "/settings/nutrient-target",
        data={"key": "vitamin_d_mcg", "optimal": "", "limit": ""},
        follow_redirects=False,
    )
    profile = _profile.load_profile()
    assert profile.optimal_targets == {}
    assert ">Saved</button>" not in client.get("/settings").text


def test_settings_nutrient_target_reads_units_and_reports_errors(client: TestClient) -> None:
    """Settings -> 5 used to drop an unreadable value without a word."""
    client.post("/settings/nutrient-target",
                data={"key": "vitamin_d_mcg", "optimal": "2,000 IU", "limit": ""}, follow_redirects=False)
    assert _profile.load_profile().optimal_targets == {"vitamin_d_mcg": 50.0}
    resp = client.post("/settings/nutrient-target",
                       data={"key": "vitamin_d_mcg", "optimal": "60", "limit": "lots"}, follow_redirects=False)
    assert "target_error=" in resp.headers["location"]
    # Nothing saved — not even the readable target beside the bad limit.
    assert _profile.load_profile().optimal_targets == {"vitamin_d_mcg": 50.0}
    page = client.get(resp.headers["location"]).text
    assert "Not saved:" in page and "has no number" in page


def test_settings_nutrient_target_load_defaults(client: TestClient) -> None:
    resp = client.post("/settings/nutrient-target/load-defaults", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=nutrient_target_defaults#nutrient-targets"
    profile = _profile.load_profile()
    expected = {"omega3_epa_mg": 250.0, "omega3_dha_mg": 250.0}
    if profile.age >= 75:
        expected["vitamin_d_mcg"] = 23.0
    assert profile.optimal_targets == expected

    resp = client.get("/settings?saved=nutrient_target_defaults")
    assert "Loaded recommended Revised Optimal targets" in resp.text


def test_settings_nutrient_target_load_defaults_skips_customized(client: TestClient) -> None:
    client.post(
        "/settings/nutrient-target",
        data={"key": "vitamin_d_mcg", "optimal": "99", "limit": ""},
        follow_redirects=False,
    )
    client.post("/settings/nutrient-target/load-defaults", follow_redirects=False)
    profile = _profile.load_profile()
    assert profile.optimal_targets["vitamin_d_mcg"] == 99.0
    assert profile.optimal_targets["omega3_epa_mg"] == 250.0


def test_settings_demo_data_load_and_clear(client: TestClient, tmp_path: pathlib.Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    from numa_app.services import demo_data
    monkeypatch.setattr(demo_data, "_MARKER_FILE", tmp_path / "demo_data.json")

    resp = client.get("/settings")
    assert "Load starter data" in resp.text
    assert "Clear starter data" not in resp.text

    resp = client.post("/settings/starter-data/load", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=starter_data_loaded"

    with _db.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == len(demo_data.DEMO_FOODS)
        assert conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0] == len(demo_data.DEMO_RECIPES)

    resp = client.get("/settings")
    assert "Clear starter data" in resp.text

    resp = client.post("/settings/starter-data/clear", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=starter_data_cleared"

    with _db.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 0

    resp = client.get("/settings")
    assert "Load starter data" in resp.text


def test_settings_starter_data_restore_selected(client: TestClient, tmp_path: pathlib.Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    from numa_app.services import demo_data
    monkeypatch.setattr(demo_data, "_MARKER_FILE", tmp_path / "demo_data.json")

    food = demo_data.DEMO_FOODS[0]
    resp = client.get("/settings")
    assert f"{backend._food_code(food['fdc_id'])} — {food['name']}" in resp.text

    resp = client.post(
        "/settings/starter-data/restore",
        data={"food_fdc_id": [str(food["fdc_id"])]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=starter_data_restored#starter-data"

    with _db.get_db() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM foods WHERE fdc_id=?", (food["fdc_id"],)
        ).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 1

    resp = client.get("/settings")
    # No longer offered as a restore checkbox (it's present now)...
    assert f'value="{food["fdc_id"]}"' not in resp.text
    # ...but still listed in the always-visible "View all starter data" list.
    assert f"{backend._food_code(food['fdc_id'])} — {food['name']}" in resp.text


def test_settings_meal_nutrients_save_and_render(client: TestClient, cached_food) -> None:
    """Saving Sodium at position 1 in Settings shows it as a column on /meals."""
    resp = client.post(
        "/settings/meal-nutrients", data={"pos_sodium_mg": "1"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    prefs_data = json.loads(backend._PREFS_FILE.read_text())
    assert prefs_data["meal_list_nutrients"] == ["sodium_mg"]

    resp = client.get("/settings")
    assert resp.status_code == 200
    assert "Meals &amp; Log columns" in resp.text

    client.post(
        "/meals/create", data={"name": "Dinner", "meal_date": "2026-07-11"}, follow_redirects=False,
    )
    resp = client.get("/meals")
    assert resp.status_code == 200
    assert "Sodium" in resp.text


def test_settings_meal_nutrients_caps_and_orders(client: TestClient) -> None:
    """Positions are sanitized (unknown/duplicate/over-cap) and applied in order."""
    from numa_app.services.meal_list_columns import MAX_MEAL_LIST_NUTRIENTS
    client.post(
        "/settings/meal-nutrients",
        data={"pos_fiber_g": "1", "pos_sodium_mg": "2"},
        follow_redirects=False,
    )
    prefs_data = json.loads(backend._PREFS_FILE.read_text())
    assert prefs_data["meal_list_nutrients"] == ["fiber_g", "sodium_mg"]
    assert len(prefs_data["meal_list_nutrients"]) <= MAX_MEAL_LIST_NUTRIENTS


def test_meal_nutrients_default_until_saved_and_restore(client: TestClient) -> None:
    """With no saved choice the defaults apply; a saved empty choice stays
    empty; Restore default columns puts the defaults back."""
    from numa_app.services.meal_list_columns import DEFAULT_MEAL_LIST_NUTRIENTS, saved_or_default
    assert DEFAULT_MEAL_LIST_NUTRIENTS == ["protein_g", "calories", "carbs_g", "fiber_g", "sugar_g"]
    assert saved_or_default({}) == DEFAULT_MEAL_LIST_NUTRIENTS
    assert saved_or_default({"meal_list_nutrients": []}) == []

    resp = client.get("/settings")
    assert 'name="pos_sugar_g"' in resp.text
    assert "Protein (raw, not DCP)" in resp.text
    assert 'value="5"' in resp.text  # Sugars sits at position 5 by default

    client.post("/settings/meal-nutrients", data={}, follow_redirects=False)
    assert json.loads(backend._PREFS_FILE.read_text())["meal_list_nutrients"] == []

    resp = client.post("/settings/meal-nutrients/restore-defaults", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].endswith("#meal-list-nutrients")
    assert json.loads(backend._PREFS_FILE.read_text())["meal_list_nutrients"] == DEFAULT_MEAL_LIST_NUTRIENTS


def test_nutrient_target_load_defaults_returns_to_section_7(client: TestClient) -> None:
    """Load recommended targets redirects back to section 7, which renders open."""
    resp = client.post("/settings/nutrient-target/load-defaults", follow_redirects=False)
    assert resp.headers["location"].endswith("#nutrient-targets")
    resp = client.get("/settings?saved=nutrient_target_defaults")
    assert '<details id="nutrient-targets" open>' in resp.text


def test_settings_browser_lists_chromium_once(client: TestClient) -> None:
    resp = client.get("/settings")
    assert resp.text.count(">Chromium</label>") == 1
    # A pref saved under the old second entry still validates.
    client.post("/settings/browser", data={"preferred_browser": "chromium-browser"}, follow_redirects=False)
    assert json.loads(backend._PREFS_FILE.read_text())["preferred_browser"] == "chromium-browser"
    # ...and shows as the single Chromium choice, checked.
    import re
    radio = re.search(r'<input[^>]*id="browser-chromium"[^>]*>', client.get("/settings").text).group(0)
    assert "checked" in radio


def test_system_issues_alert_shows_on_every_page_until_dismissed(client: TestClient, db_conn) -> None:
    for page in ("/", "/recipes", "/settings"):
        assert 'id="system-issues-banner"' not in client.get(page).text
    _db.log_recompute_error(db_conn, "recipe", 5, "something failed")
    db_conn.commit()
    for page in ("/", "/recipes", "/pantry", "/settings"):
        text = client.get(page).text
        assert 'id="system-issues-banner"' in text, page
        assert "1 recalculation failed" in text
    # Dismissing returns to the page it was dismissed on, and hides it everywhere.
    resp = client.post("/recompute-errors/ack-banner", data={"return_to": "/recipes?q=oat"},
                       follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/recipes?q=oat"
    for page in ("/", "/recipes"):
        assert 'id="system-issues-banner"' not in client.get(page).text
    # Still listed in Settings until actually resolved.
    assert "1 unresolved" in client.get("/settings").text
    # An outside address is never a redirect target.
    resp = client.post("/recompute-errors/ack-banner", data={"return_to": "//evil.example"},
                       follow_redirects=False)
    assert resp.headers["location"] == "/"


def test_settings_sections_order_and_shortcut_keys(client: TestClient) -> None:
    """The seventeen Settings sections, in order, each with its Alt+Shift key:
    digits for 1-10 (0 = 10), a letter of its name for 11-17."""
    import re
    text = client.get("/settings").text
    found = [(k, re.sub(r"<[^>]+>", "", t).strip())
             for k, t in re.findall(r'<summary data-ak="(\w)">.*?<strong>(.*?)</strong>', text, re.S)]
    assert found == [
        ("1", "Your Profile"), ("2", "Your Computed Daily Targets"),
        ("3", "Dietary Preferences"), ("4", "Protein Digestibility Overrides"),
        ("5", "Nutrient Targets - Researched"), ("6", "USDA API Key"),
        ("7", "Glycemic Index Reference Table"), ("8", "Glycemic Load"),
        ("9", "Water Tracking"), ("0", "Daily Starting Items"),
        ("l", "Meals &amp; Log columns"),
        ("t", "Starter Data"), ("b", "Browser to Launch"),
        ("d", "Data Quality Reminder"), ("e", "Keyboard Shortcuts"),
        ("y", "System Issues"), ("x", "Recipe Export Folder"),
    ]
    # No letter may collide with a main-nav shortcut.
    nav_keys = {"f", "r", "c", "m", "n", "s", "a", "k"}
    assert not nav_keys & {k for k, _ in found}


def test_settings_contents_sidebar_lists_every_section(client: TestClient) -> None:
    """Settings has a Contents sidebar with one entry per section, in order,
    each linking to an id the page has, on a <details> the script opens."""
    import re
    text = client.get("/settings").text
    toc = text.split('id="settings-toc"', 1)[1].split("</aside>", 1)[0]
    entries = re.findall(r'<a class="sb-toggle" href="#([\w-]+)">(\d+)\. ', toc)
    assert [int(n) for _, n in entries] == list(range(1, 18))
    for anchor, _n in entries:
        assert re.search(r'<details[^>]*\bid="' + anchor + '"', text), anchor
    assert "el.tagName === 'DETAILS') el.open = true" in text


def test_daily_start_items_save_and_show(client: TestClient, cached_food) -> None:
    """Settings → 10 saves codes and amounts, shows what each names, and
    drops a row ticked Remove or left without a code."""
    import web.backend as backend
    fdc = cached_food["fdcId"]
    rid = _make_recipe(client, "Morning Mix", 1, fdc, cached_food["name"], "300 g")
    resp = client.post("/settings/daily-start", follow_redirects=False, data={
        "code": [f"u{fdc}", f"R{rid}", "R999999", ""], "amount": ["50 g", "1 serving", "1 serving", ""],
        "remove": ["2"]})
    assert resp.headers["location"] == "/settings?saved=daily-start#daily-start"
    assert backend._daily_start_items() == [{"code": f"u{fdc}", "amount": "50 g"},
                                            {"code": f"R{rid}", "amount": "1 serving"}]
    page = client.get("/settings?saved=daily-start").text
    section = page.split('id="daily-start"', 1)[1]
    assert "Daily starting items saved." in section
    assert f'{cached_food["name"]} <span class="muted">&mdash; 50 g</span>' in section
    assert 'Morning Mix <span class="muted">&mdash; 1 serving (300 g)</span>' in section


def test_daily_start_lookup_finds_foods_and_recipes(client: TestClient, cached_food) -> None:
    """Settings → 10's Find a code: foods from the Food Cache and recipes by
    every word of the name, each with its code; nothing typed finds nothing,
    and archived recipes are left out."""
    fdc = cached_food["fdcId"]
    rid = _make_recipe(client, "Morning Mix", 1, fdc, cached_food["name"], "300 g")
    old = _make_recipe(client, "Morning Old", 1, fdc, cached_food["name"], "100 g")
    with _db.get_db() as conn:
        conn.execute("UPDATE recipes SET archived = 1 WHERE id = ?", (old,))
    word = cached_food["name"].split(",")[0]
    foods = client.get("/settings/daily-start/lookup", params={"kind": "food", "q": word}).json()
    assert {"code": f"U{fdc}", "name": cached_food["name"]}.items() <= foods["results"][0].items()
    recipes = client.get("/settings/daily-start/lookup", params={"kind": "recipe", "q": "morning"}).json()
    assert [(r["code"], r["name"], r["detail"]) for r in recipes["results"]] == [
        (f"R{rid}", "Morning Mix", "1 serving = 300 g")]
    assert client.get("/settings/daily-start/lookup", params={"kind": "recipe", "q": "morning !mix"}).json() == {
        "results": [], "more": 0}
    assert client.get("/settings/daily-start/lookup", params={"q": " "}).json() == {"results": [], "more": 0}
    page = client.get("/settings").text
    assert 'id="daily-start-lookup"' in page and 'data-lookup="recipe"' in page


def test_daily_start_items_bad_row_saves_nothing(client: TestClient, cached_food) -> None:
    """A code or amount that can't be used refuses the whole save: the saved
    list is unchanged, and the form shows why with what was typed."""
    import web.backend as backend
    fdc = cached_food["fdcId"]
    client.post("/settings/daily-start", data={"code": [f"U{fdc}"], "amount": ["20 g"]})
    resp = client.post("/settings/daily-start", data={
        "code": [f"U{fdc}", "zz9", f"U{fdc}"], "amount": ["30 g", "1", "3 flurbs"]})
    assert backend._daily_start_items() == [{"code": f"U{fdc}", "amount": "20 g"}]
    section = resp.text.split('id="daily-start"', 1)[1]
    assert "Nothing was saved." in section
    assert "is not a food or recipe code" in section
    assert f"U{fdc} ({cached_food['name']}):" in section
    assert 'name="code" value="zz9"' in section and 'name="amount" value="3 flurbs"' in section


def test_first_meal_of_a_day_gets_daily_start_items(client: TestClient, cached_food, db_conn) -> None:
    """The first meal created on a date gets the daily starting items, and
    its page names them with an Undo; a second meal that day gets nothing."""
    import db as _db
    fdc = cached_food["fdcId"]
    rid = _make_recipe(client, "Morning Mix", 1, fdc, cached_food["name"], "300 g")
    client.post("/settings/daily-start", data={"code": [f"U{fdc}", f"R{rid}"],
                                               "amount": ["50 g", "2 servings"]})
    resp = client.post("/meals/create", data={"name": "Breakfast", "meal_date": "2026-11-01"},
                       follow_redirects=False)
    loc = resp.headers["location"]
    meal_id = int(loc.split("/meal/")[1].split("?")[0])
    items = _db.meal_get_items(db_conn, meal_id)
    assert [(i["item_type"], i["amount"], i["unit"]) for i in items] == [
        ("food", 50.0, "50 g"), ("recipe", 2.0, "2 servings")]
    page = client.get(loc).text
    assert "First meal of the day: added your daily starting items:" in page
    import re
    notice = re.sub(r"<[^>]+>", "", page.split('id="daily-start-added"', 1)[1].split("</ul>", 1)[0])
    assert cached_food["name"] in notice and "Morning Mix" in notice
    assert "&mdash; 50 g;" in notice and "&mdash; 2 servings." in notice
    assert 'name="name" value="your daily starting items"' in page
    second = client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-11-01"},
                         follow_redirects=False).headers["location"]
    assert "?" not in second
    assert _db.meal_get_items(db_conn, int(second.split("/meal/")[1])) == []


def test_daily_start_item_that_no_longer_works_is_reported(client: TestClient, cached_food, db_conn) -> None:
    """An item that can't be added any more (its recipe deleted) is named on
    the meal page; the other items are still added."""
    import db as _db
    import web.backend as backend
    fdc = cached_food["fdcId"]
    backend._save_prefs_file({"daily_start_items": [
        {"code": "R999999", "amount": "1 serving"}, {"code": f"U{fdc}", "amount": "10 g"}]})
    loc = client.post("/meals/create", data={"name": "Breakfast", "meal_date": "2026-11-02"},
                      follow_redirects=False).headers["location"]
    items = _db.meal_get_items(db_conn, int(loc.split("/meal/")[1].split("?")[0]))
    assert [i["fdc_id"] for i in items] == [fdc]
    page = client.get(loc).text
    assert "Daily starting item not added: R999999: no recipe has this code." in page


def test_no_daily_start_items_means_a_plain_new_meal(client: TestClient) -> None:
    """With nothing saved, creating a day's first meal adds nothing and the
    meal page shows no daily-start notice."""
    loc = client.post("/meals/create", data={"name": "Breakfast", "meal_date": "2026-11-03"},
                      follow_redirects=False).headers["location"]
    assert "?" not in loc
    assert 'id="daily-start-added"' not in client.get(loc).text


def test_items_section_shortcut(client: TestClient, cached_food, db_conn) -> None:
    """Alt+Shift+Y (data-ak="y" data-ak-focus) marks the Items section on a
    meal, on Compare and on a recipe's Edit page (its Ingredients), and the handler focuses it rather than clicking it."""
    meal_id = _db.meal_create(db_conn, "Lunch", "2026-10-01")
    _db.meal_add_food(db_conn, meal_id, cached_food["fdcId"], cached_food["name"], 100.0, "g")
    db_conn.commit()
    meal = client.get(f"/meal/{meal_id}").text
    assert 'data-ak="y" data-ak-focus data-ak-label="Items in this meal" tabindex="-1">Items (1)' in meal
    rid = _make_recipe(client, "Y Stew", 1, cached_food["fdcId"], cached_food["name"], "300 g")
    compare = client.get(f"/compare?items=r{rid},f{cached_food['fdcId']}").text
    assert 'id="compare-items" data-ak="y" data-ak-focus' in compare
    edit = client.get(f"/recipe/{rid}/edit").text
    assert '<summary data-ak="y" data-ak-focus><strong>Ingredients (1)' in edit
    base = (pathlib.Path(backend.__file__).parent / "templates" / "base.html").read_text()
    assert "target.hasAttribute('data-ak-focus')" in base


def test_nutritional_analysis_sidebar_shortcut(client: TestClient, cached_food, db_conn) -> None:
    """Alt+Shift+U (data-ak="u") clicks the Contents sidebar's Nutritional
    Analysis entry on a meal, a recipe and a food page, its u underlined."""
    meal_id = _db.meal_create(db_conn, "Lunch", "2026-10-01")
    _db.meal_add_food(db_conn, meal_id, cached_food["fdcId"], cached_food["name"], 100.0, "g")
    db_conn.commit()
    rid = _make_recipe(client, "U Stew", 1, cached_food["fdcId"], cached_food["name"], "300 g")
    link = ('data-ak="u" data-ak-label="Nutritional Analysis (Contents sidebar)">'
            'N<u class="ak">u</u>tritional Analysis</a>')
    for url in (f"/meal/{meal_id}", f"/recipe/{rid}"):
        page = client.get(url).text
        assert '<a class="sb-toggle" href="#sec-nutrients" ' + link in page, url
        assert page.count('data-ak="u"') == 1, url
    food = client.get(f"/food/{cached_food['fdcId']}").text
    assert ('<button class="sb-toggle" type="button" data-ak="u" data-ak-label="Nutritional '
            'Analysis (Contents sidebar)"><span class="sb-chevron">&#9660;</span>'
            'N<u class="ak">u</u>tritional Analysis</button>') in food
    assert food.count('data-ak="u"') == 1


def test_nav_memory_skips_own_section() -> None:
    """Clicking the nav link of the section you're already in goes to its
    list instead of memory-restoring the page you're on."""
    base = (pathlib.Path(backend.__file__).parent / "templates" / "base.html").read_text()
    assert "if (key === here) return;" in base


def test_meal_nutrient_column_shows_computed_value(client: TestClient, cached_food, db_conn) -> None:
    """After a meal is analyzed (its detail page visited), the chosen nutrient
    column shows the persisted snapshot value on /meals rather than n/a or —."""
    client.post("/settings/meal-nutrients", data={"pos_sodium_mg": "1"}, follow_redirects=False)

    resp = client.post(
        "/meals/create", data={"name": "Dinner", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )
    # Visiting the meal detail page computes and persists the nutrient snapshot
    # (same as _compute_and_store_meal_bcp does for bcp_g/calories).
    client.get(f"/meal/{meal_id}")

    row = db_conn.execute("SELECT nutrients_snapshot_json FROM meals WHERE id = ?", (meal_id,)).fetchone()
    assert row["nutrients_snapshot_json"] is not None
    snapshot = json.loads(row["nutrients_snapshot_json"])
    assert snapshot["sodium_mg"] == pytest.approx(74.0 * 1.5)

    resp = client.get("/meals")
    assert "111" in resp.text


def test_meals_list_shows_each_nutrient_as_share_of_day_goal(client: TestClient, db_conn) -> None:
    """Under each meal's nutrient figure on /meals: "(N%)" of that date's
    daily goal, from the date's pinned profile; none where there's no goal."""
    import db as _db
    meal_id = _db.meal_create(db_conn, "Lunch", "2026-10-01")
    _db.meal_set_bcp(db_conn, meal_id, 10.0, 500.0,
                     nutrients={"protein_g": 20.0, "calories": 500.0, "fiber_g": 7.0, "sugar_g": 12.0})
    db_conn.commit()
    rda = _profile.compute_rda(_profile.load_profile())
    resp = client.get("/meals")
    assert f"({round(20.0 / rda['protein_g'][0] * 100)}%)</small>" in resp.text
    assert f"({round(7.0 / rda['fiber_g'][0] * 100)}%)</small>" in resp.text
    # Sugar has no daily goal: its raw figure stands alone, so only protein
    # and fiber get a percentage.
    assert "sugar_g" not in rda
    assert resp.text.count("day&rsquo;s goal for this nutrient") == 2
    # Calories sits after "% of goal" and carries its own share of the day's calorie goal.
    assert f"({round(500.0 / rda['calories'][0] * 100)}%)</small>" in resp.text
    assert resp.text.index("goal (min)</th>") < resp.text.index('<th class="num-col">Calories</th>')


def test_summary_trend_no_meals(client: TestClient) -> None:
    resp = client.get("/summary/trend")
    assert resp.status_code == 200
    assert "No meals logged between" in resp.text


def test_summary_trend_averages_across_logged_days(client: TestClient, cached_food) -> None:
    today = datetime.date.today().isoformat()
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()

    for i, meal_date in enumerate((today, yesterday)):
        resp = client.post(
            "/meals/create", data={"name": f"Meal {i}", "meal_date": meal_date},
            follow_redirects=False,
        )
        meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
        client.post(
            f"/meal/{meal_id}/add",
            data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
            follow_redirects=False,
        )

    resp = client.get("/summary/trend?days=7")
    assert resp.status_code == 200
    assert "Averaging over 2 logged day(s) out of the last 7" in resp.text
    assert "2-Day Avg" in resp.text
    assert "Protein" in resp.text

    # Invalid days value falls back to 7, not a 500
    resp = client.get("/summary/trend?days=999")
    assert resp.status_code == 200


def test_complement_graduated_table_shows_daily_dcp_goal_column(client: TestClient) -> None:
    """The graduated complement tables end with a "% daily DCP goal" column,
    on the meal page and on a food's page (whose context had no daily goal
    before the column was added); its header names the goal it divides by."""
    low_lysine = dict(SAMPLE_NUTRIENTS)
    low_lysine["aa_lysine_g"] = 0.6
    fdc_id = 900004

    with _db.get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO foods (fdc_id, name, data_type, nutrients_json) VALUES (?, ?, ?, ?)",
            (fdc_id, "Low-lysine test food", "SR Legacy", json.dumps(low_lysine)),
        )
        meal_id = _db.meal_create(conn, "Lunch", datetime.date.today().isoformat())
        _db.meal_add_food(conn, meal_id, fdc_id, "Low-lysine test food", 150.0, "g")

    for url in (f"/meal/{meal_id}", f"/food/{fdc_id}"):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "% daily<br>DCP goal</th></tr></thead>" in resp.text, url
        assert re.search(r'<th title="(Your|The) [\d.]+ g (daily|standard adult) DCP goal', resp.text), url


def test_meal_complement_sort_toggle_and_persistence(client: TestClient) -> None:
    """comp_sort/diaas_sort query params reorder the meal's suggestion sections
    and are remembered on later requests that omit them (like other list sorts,
    e.g. Food Cache's sort dropdown)."""
    low_lysine = dict(SAMPLE_NUTRIENTS)
    low_lysine["aa_lysine_g"] = 0.6
    fdc_id = 900003

    with _db.get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO foods (fdc_id, name, data_type, nutrients_json) VALUES (?, ?, ?, ?)",
            (fdc_id, "Low-lysine test food", "SR Legacy", json.dumps(low_lysine)),
        )
        conn.commit()
        meal_id = _db.meal_create(conn, "Lunch", datetime.date.today().isoformat())
        _db.meal_add_food(conn, meal_id, fdc_id, "Low-lysine test food", 150.0, "g")
        conn.commit()

    resp = client.get(f"/meal/{meal_id}")
    assert resp.status_code == 200
    assert "dcp achieved" in resp.text.lower()
    assert '<option value="dcp" selected>' in resp.text

    resp = client.get(f"/meal/{meal_id}?comp_sort=grams")
    assert resp.status_code == 200
    assert "smallest addition" in resp.text.lower()
    assert '<option value="grams" selected>' in resp.text

    # A later request that omits comp_sort still reflects the remembered choice.
    resp = client.get(f"/meal/{meal_id}")
    assert resp.status_code == 200
    assert '<option value="grams" selected>' in resp.text


def test_settings_diet_pref_raises_iron_zinc_rda(client: TestClient) -> None:
    # Baseline: use_test_web_prefs defaults to include_animal_foods=True → "all"
    resp = client.get("/settings")
    assert resp.status_code == 200
    assert "<td>Iron</td>\n        <td class=\"num-col\">8.0</td>" in resp.text
    assert "<td>Zinc</td>\n        <td class=\"num-col\">11.0</td>" in resp.text

    client.post("/settings/diet", data={"diet_pref": "plant_only"}, follow_redirects=False)
    resp = client.get("/settings")
    assert resp.status_code == 200
    # male_35 fixture profile: iron 8.0*1.8=14.4, zinc 11.0*1.5=16.5
    assert "<td>Iron</td>\n        <td class=\"num-col\">14.4</td>" in resp.text
    assert "<td>Zinc</td>\n        <td class=\"num-col\">16.5</td>" in resp.text


def test_settings_browser_pref_set_and_render(client: TestClient) -> None:
    resp = client.get("/settings")
    assert resp.status_code == 200
    auto_block = resp.text.split('id="browser-auto"')[1].split(">")[0]
    assert "checked" in auto_block  # default is auto-detect

    resp = client.post(
        "/settings/browser", data={"preferred_browser": "firefox"}, follow_redirects=False
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=browser"

    resp = client.get("/settings")
    assert resp.status_code == 200
    firefox_block = resp.text.split('id="browser-firefox"')[1].split(">")[0]
    assert "checked" in firefox_block


def test_settings_app_window_checkbox_saves_both_ways(client: TestClient) -> None:
    import re
    box = lambda: re.search(r'<input[^>]*id="browser-app-window"[^>]*>',
                            client.get("/settings").text).group(0)
    assert "checked" in box()  # on by default
    client.post("/settings/browser", data={"preferred_browser": "", "app_window_shown": "1"},
                follow_redirects=False)
    assert json.loads(backend._PREFS_FILE.read_text())["app_window"] is False
    assert "checked" not in box()
    client.post("/settings/browser",
                data={"preferred_browser": "", "app_window_shown": "1", "app_window": "1"},
                follow_redirects=False)
    assert json.loads(backend._PREFS_FILE.read_text())["app_window"] is True
    assert "checked" in box()


def test_app_window_start_paths_and_favicon(client: TestClient) -> None:
    for path in ("/nutrimagnus", "/nutrimagnus-source"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 302 and resp.headers["location"] == "/?numa_window=1"
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200 and resp.content[:4] == b"\x89PNG"
    assert 'rel="icon"' in client.get("/").text


def test_new_tab_notice_pref(client: TestClient) -> None:
    """The new-tab notice (base.html) is on by default, its "Don't show this
    again" box turns it off, and Settings -> 13 turns it back on."""
    assert "var noticeOn = true;" in client.get("/").text
    assert client.post("/prefs/new-tab-notice", data={"on": "0"}).status_code == 204
    assert json.loads(backend._PREFS_FILE.read_text())["new_tab_notice"] is False
    assert "var noticeOn = false;" in client.get("/").text
    box = lambda: client.get("/settings").text.split('id="browser-new-tab-notice"')[1].split(">")[0]
    assert "checked" not in box()
    client.post("/settings/browser",
                data={"preferred_browser": "", "app_window_shown": "1", "new_tab_notice": "1"},
                follow_redirects=False)
    assert json.loads(backend._PREFS_FILE.read_text())["new_tab_notice"] is True
    assert "checked" in box()


def test_settings_browser_pref_rejects_unknown_value(client: TestClient) -> None:
    resp = client.post(
        "/settings/browser", data={"preferred_browser": "not-a-real-browser"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    resp = client.get("/settings")
    auto_block = resp.text.split('id="browser-auto"')[1].split(">")[0]
    assert "checked" in auto_block


def test_settings_profile_update_preserves_nutrient_targets(client: TestClient) -> None:
    """Saving the basic profile form must not wipe previously-set nutrient targets."""
    client.post(
        "/settings/nutrient-target",
        data={"key": "sodium_mg", "optimal": "", "limit": "2000"},
        follow_redirects=False,
    )
    client.post(
        "/settings",
        data={"age": 40, "sex": "female", "weight": 65, "activity_level": "moderate"},
        follow_redirects=False,
    )
    profile = _profile.load_profile()
    assert profile.max_limits == {"sodium_mg": 2000.0}


def test_food_cache_delete_and_prune(client: TestClient, cached_food, db_conn) -> None:
    resp = client.post("/food/cache/delete", data={"fdc_id": cached_food["fdcId"]}, follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute(
        "SELECT * FROM foods WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone() is None


def test_food_page_delete_button(client: TestClient, cached_food, db_conn) -> None:
    """A food's own page offers Delete (reported 2026-11-11: UD12 could only
    be deleted from a list). It lands on the Food Cache list naming the
    deleted food; a still-used food is refused there as from any list."""
    fid = cached_food["fdcId"]
    page = client.get(f"/food/{fid}").text
    assert "Delete this food" in page and 'name="return_to" value="food-page"' in page
    resp = client.post("/food/cache/delete", data={"fdc_id": fid, "return_to": "food-page"},
                       follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/food/cache?deleted=")
    assert db_conn.execute("SELECT 1 FROM foods WHERE fdc_id = ?", (fid,)).fetchone() is None
    assert f"Deleted {cached_food['name']}." in client.get(resp.headers["location"]).text

def test_food_cache_add_to_pantry_button(client: TestClient, cached_food, db_conn) -> None:
    """Each Food Cache row offers "Add to pantry" until the food is in the
    Pantry, then "In pantry"; adding from there returns to the Food Cache
    (possibly via the annotation prompt), not the Pantry page."""
    fdc_id = cached_food["fdcId"]
    assert "Add to<br>pantry" in client.get("/food/cache").text
    resp = client.post("/pantry/add", data={
        "food_name": cached_food["name"], "fdc_id": str(fdc_id),
        "next": f"/food/cache?q=&sort=name#food-{fdc_id}",
    }, follow_redirects=False)
    assert resp.status_code == 303
    assert "/food/cache?" in urllib.parse.unquote(resp.headers["location"])
    assert db_conn.execute("SELECT 1 FROM pantry WHERE fdc_id = ?", (fdc_id,)).fetchone()
    page = client.get("/food/cache").text
    assert "In<br>pantry" in page and "Add to<br>pantry" not in page


def test_food_cache_row_buttons_return_to_same_list(client: TestClient, cached_food) -> None:
    """Add to pantry / Refresh / starter toggle come back to the same
    filtered, sorted, archived-or-not list (no #row anchor, which would move
    the scroll position), and are marked for base.html's keep-scroll."""
    fdc_id = cached_food["fdcId"]
    q = cached_food["name"].split()[0]
    page = client.get(f"/food/cache?q={q}&sort=name&show_archived=1").text
    list_url = f"/food/cache?q={urllib.parse.quote(q)}&amp;sort=name&amp;show_archived=1"
    assert f'name="next" value="{list_url}"' in page
    assert f'data-return-to="{list_url}"' in page
    assert f"#food-{fdc_id}" not in page
    assert 'class="js-keep-scroll"' in page


def test_pantry_and_recipe_row_fallbacks_keep_filter(client: TestClient, db_conn) -> None:
    """A full (non-fetch) Archive/Remove/Delete submit lands back on the
    filtered list it came from, not the unfiltered default."""
    _db.pantry_add(db_conn, "Filter Me Oats")
    pid = db_conn.execute("SELECT id FROM pantry WHERE food_name = 'Filter Me Oats'").fetchone()[0]
    rid = _db.recipe_create(db_conn, "Filter Me Bowl", "", 1, "")
    db_conn.commit()
    assert 'name="next" value="/pantry?filter=Filter%20Me"' in client.get("/pantry?filter=Filter Me").text
    resp = client.post(f"/pantry/{pid}/archive", data={"next": "/pantry?filter=Filter%20Me"},
                       follow_redirects=False)
    assert resp.headers["location"] == "/pantry?filter=Filter%20Me&archived=1"
    resp = client.post(f"/pantry/remove/{pid}", data={"next": "/pantry?filter=x"}, follow_redirects=False)
    assert resp.headers["location"] == "/pantry?filter=x"
    resp = client.post(f"/recipe/{rid}/archive", data={"next": "/recipes?q=Filter&sort=name&show_archived=0"},
                       follow_redirects=False)
    assert resp.headers["location"] == "/recipes?q=Filter&sort=name&show_archived=0&archived=1"
    resp = client.post(f"/recipe/{rid}/delete", data={"next": "//evil.example/"}, follow_redirects=False)
    assert resp.headers["location"] == "/recipes"


def test_pantry_add_ignores_offsite_next(client: TestClient) -> None:
    resp = client.post("/pantry/add", data={"food_name": "Thing", "next": "//evil.example/"},
                       follow_redirects=False)
    assert resp.headers["location"].startswith("/pantry?")


def test_food_cache_sort_by_id(client: TestClient, db_conn) -> None:
    for fid, name in ((300, "Aaa"), (100, "Zzz"), (200, "Mmm")):
        _db.cache_food(db_conn, fid, name, "Foundation", None, None, None, {}, [])
    db_conn.commit()
    page = client.get("/food/cache?sort=id").text
    assert page.index("Zzz") < page.index("Mmm") < page.index("Aaa")


def test_food_cache_delete_preserves_search_filter(client: TestClient, cached_food, db_conn) -> None:
    """Regression test: deleting from a filtered /food/cache?q=... view previously
    redirected to the unfiltered list, dropping q/sort/show_archived — making a
    successful delete look like it silently failed."""
    resp = client.post(
        "/food/cache/delete",
        data={"fdc_id": cached_food["fdcId"], "q": "chicken", "sort": "type", "show_archived": 1},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert "q=chicken" in location
    assert "sort=type" in location
    assert "show_archived=1" in location
    assert db_conn.execute(
        "SELECT * FROM foods WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone() is None


def test_food_cache_id_column_labels_user_drafted_food_ud_not_off(client: TestClient, db_conn) -> None:
    """Regression test: the ID column used to show 'OFF' for every negative
    fdc_id, including small user-drafted ones nowhere near OFF's id range."""
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json, user_drafted) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        (-3, "Copy of Bread, white, commercial", "User Drafted", json.dumps({}), "[]"),
    )
    db_conn.commit()
    resp = client.get("/food/cache", params={"q": "Copy of Bread"})
    assert resp.status_code == 200
    assert "UD3" in resp.text
    # The table only, not the code key under it (which names every prefix).
    assert ">OFF<" not in resp.text.split("Code</strong> = the item", 1)[0]


def test_food_cache_delete_refuses_when_still_referenced(client: TestClient, cached_food, db_conn) -> None:
    """Regression test: deleting a food still used by a pantry entry used to
    silently orphan that pantry entry — opening its food page later 400'd
    trying to re-fetch the (often negative, non-USDA) fdc_id from USDA."""
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)",
        (cached_food["name"], cached_food["fdcId"]),
    )
    db_conn.commit()
    resp = client.post("/food/cache/delete", data={"fdc_id": cached_food["fdcId"]}, follow_redirects=False)
    assert resp.status_code == 303
    assert "delete_blocked=1" in resp.headers["location"]
    assert db_conn.execute(
        "SELECT * FROM foods WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone() is not None

    # Regression test: the refusal used to give a generic "still used" message
    # with no way to find which pantry entry/recipe/meal was blocking it. The
    # redirect should carry the blocking pantry id, and the Food Cache page
    # should render it as a link to /pantry.
    assert "blocked_pantry=" in resp.headers["location"]
    follow = client.get(resp.headers["location"])
    assert follow.status_code == 200
    assert 'href="/pantry"' in follow.text


def test_food_cache_delete_blocked_ajax_returns_explanation(client: TestClient, cached_food, db_conn) -> None:
    """A refused delete sent by base.html's row fetch used to reply just
    {"ok": false}, making the page fall back to a full reload that lost the
    list's place. It must now carry the rendered explanation to show in place."""
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)",
        (cached_food["name"], cached_food["fdcId"]),
    )
    db_conn.commit()
    resp = client.post("/food/cache/delete", data={"fdc_id": cached_food["fdcId"]},
                       headers={"X-Numa-Ajax": "1"})
    data = resp.json()
    assert data["ok"] is False
    assert "Deletion not possible" in data["blocked_html"]
    assert 'href="/pantry"' in data["blocked_html"]
    assert db_conn.execute(
        "SELECT 1 FROM foods WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone() is not None


def test_food_cache_delete_blocked_check_is_current_and_read_only(client: TestClient, cached_food, db_conn) -> None:
    """The Food Cache re-asks this on return for each refused delete it
    remembers, so the warning must reflect what uses the food now: shown
    while still used, null once nothing does. It must never delete."""
    fid = cached_food["fdcId"]
    db_conn.execute("INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)", (cached_food["name"], fid))
    db_conn.commit()
    data = client.get(f"/food/cache/{fid}/delete-blocked").json()
    assert "Deletion not possible" in data["blocked_html"]
    db_conn.execute("DELETE FROM pantry WHERE fdc_id = ?", (fid,))
    db_conn.commit()
    assert client.get(f"/food/cache/{fid}/delete-blocked").json() == {"blocked_html": None}
    assert db_conn.execute("SELECT 1 FROM foods WHERE fdc_id = ?", (fid,)).fetchone() is not None


def test_food_cache_delete_blocked_offers_bulk_replace_link(client: TestClient, cached_food, db_conn) -> None:
    """The delete-blocked message must not only explain how to remove the
    food from each blocking recipe/meal one at a time — it should also link
    to the existing Food Use substitution tools, pre-selected to exactly the
    blocking recipes/meals with this food as the thing to replace, so a
    bulk swap is one click away instead of requiring the user to hunt for
    the substitution feature and re-enter the same IDs."""
    rid = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Soup', 1)").lastrowid
    db_conn.execute(
        "INSERT INTO recipe_ingredients (recipe_id, fdc_id, food_name, amount, unit) VALUES (?, ?, ?, 100, 'g')",
        (rid, cached_food["fdcId"], cached_food["name"]),
    )
    meal_id = db_conn.execute("INSERT INTO meals (name, meal_date) VALUES ('Lunch', '2026-01-01')").lastrowid
    db_conn.execute(
        "INSERT INTO meal_items (meal_id, item_type, fdc_id, food_name, amount, unit) VALUES (?, 'food', ?, ?, 100, 'g')",
        (meal_id, cached_food["fdcId"], cached_food["name"]),
    )
    db_conn.commit()

    resp = client.post("/food/cache/delete", data={"fdc_id": cached_food["fdcId"]}, follow_redirects=False)
    assert resp.status_code == 303
    assert f"blocked_fdc_id={cached_food['fdcId']}" in resp.headers["location"]

    follow = client.get(resp.headers["location"])
    assert follow.status_code == 200
    expected_recipe_link = (
        f"/analysis/food-use-recipes?mode=ids&amp;recipe_ids={rid}"
        f"&amp;sub_kind=food&amp;sub_id={cached_food['fdcId']}"
    )
    expected_meal_link = (
        f"/analysis/food-use?mode=ids&amp;meal_ids={meal_id}"
        f"&amp;sub_kind=food&amp;sub_id={cached_food['fdcId']}"
    )
    assert expected_recipe_link in follow.text
    assert expected_meal_link in follow.text

    # Following the recipe-replace link pre-selects those recipes and
    # pre-fills the substitute form with this food as "old".
    replace_resp = client.get(
        f"/analysis/food-use-recipes?mode=ids&recipe_ids={rid}&sub_kind=food&sub_id={cached_food['fdcId']}"
    )
    assert replace_resp.status_code == 200
    assert f'value="U{cached_food["fdcId"]}"' in replace_resp.text
    assert "<details class=\"mb-3\" id=\"substitute-panel\" open>" in replace_resp.text

    # Regression test: the usage table below the substitute form lists every
    # food/recipe currently used in the selection, including the one being
    # replaced — that row must be clearly marked as the replace target, not
    # left looking like a candidate to replace *with*, and the panel must
    # point the user at a real way to find a replacement's ID (Food Search /
    # Recipes) rather than leaving them to guess.
    assert "replacing this" in replace_resp.text
    assert 'href="/food/search"' in replace_resp.text
    assert 'href="/recipes"' in replace_resp.text


def test_custom_profile_delete_refuses_when_still_referenced(client: TestClient, db_conn) -> None:
    """Same blocked-delete treatment as Food Cache: naming exactly which
    pantry entry/recipe/meal is blocking deletion, with a link to it, rather
    than a generic "remove it from those places first" with no way to find
    where "those places" are."""
    create_resp = client.post(
        "/food/custom-profiles/create", data={"name": "My Homemade Granola"}, follow_redirects=False,
    )
    fdc_id = int(create_resp.headers["location"].rsplit("/", 1)[-1])
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES ('My Homemade Granola', ?)", (fdc_id,)
    )
    db_conn.commit()

    resp = client.post(f"/food/custom-profiles/delete/{fdc_id}", follow_redirects=False)
    assert resp.status_code == 303
    assert "delete_blocked=1" in resp.headers["location"]
    assert "blocked_pantry=" in resp.headers["location"]
    assert db_conn.execute("SELECT * FROM foods WHERE fdc_id = ?", (fdc_id,)).fetchone() is not None

    follow = client.get(resp.headers["location"])
    assert follow.status_code == 200
    assert 'href="/pantry"' in follow.text
    assert "click that entry" in follow.text


def test_food_cache_db_check_and_repair(client: TestClient, cached_food, db_conn) -> None:
    # An fdc_id that is not in the cache: the orphan shape a pre-guard delete
    # left behind. Deleting a referenced food is refused now, in the route and
    # by trg_foods_no_delete_when_referenced, so the rows are written directly.
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)",
        (cached_food["name"], 999_999_999),
    )
    db_conn.commit()

    resp = client.get("/food/cache/db-check")
    assert resp.status_code == 200
    assert "1</strong> problem" in resp.text

    resp = client.post("/food/cache/db-check/repair", follow_redirects=False)
    assert resp.status_code == 303
    assert "repaired=1" in resp.headers["location"]
    assert db_conn.execute("SELECT * FROM pantry WHERE fdc_id = ?", (cached_food["fdcId"],)).fetchone() is None


def test_food_cache_db_check_repair_scoped_to_one_category(client: TestClient, cached_food, db_conn) -> None:
    """Each problem category has its own "Remove these" button — posting
    category=orphaned_pantry must not touch an orphaned recipe ingredient
    found in the same scan."""
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)",
        (cached_food["name"], 999_999_999),
    )
    rid = db_conn.execute(
        "INSERT INTO recipes (name, servings) VALUES ('Soup', 1)"
    ).lastrowid
    db_conn.execute(
        "INSERT INTO recipe_ingredients (recipe_id, fdc_id, food_name, amount, unit) VALUES (?, ?, ?, 100, 'g')",
        (rid, 999_999_999, cached_food["name"]),
    )
    db_conn.commit()

    resp = client.post(
        "/food/cache/db-check/repair", data={"category": "orphaned_pantry"}, follow_redirects=False
    )
    assert resp.status_code == 303
    assert "repaired=1" in resp.headers["location"]
    assert db_conn.execute("SELECT * FROM pantry WHERE fdc_id = ?", (999_999_999,)).fetchone() is None
    assert db_conn.execute(
        "SELECT * FROM recipe_ingredients WHERE fdc_id = ?", (999_999_999,)
    ).fetchone() is not None


def test_food_cache_fetch_column_labeled_and_button_colored_when_fetchable(
    client: TestClient, cached_food, db_conn
) -> None:
    """The Fetch checkbox column had no header label at all (only Compare
    did), and the "Fetch missing data from Claude AI" button was always
    btn-primary even with nothing eligible to fetch. cached_food has full AA
    data (has_aa=True); insert a second food with none so at least one
    fetchable food exists here."""
    import json as _json
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?, ?, ?, ?, ?)",
        (900001, "No AA Food", "SR Legacy", _json.dumps({"protein_g": 8.0}), "[]"),
    )
    db_conn.commit()
    resp = client.get("/food/cache")
    assert resp.status_code == 200
    assert '<th title="Select for Fetch missing data from Claude AI">Fetch</th>' in resp.text
    assert 'form="claude-fetch-form" class="btn btn-sm btn-primary"' in resp.text
    assert 'id="compare-btn"' in resp.text
    assert "compare-cb" in resp.text


def test_claude_fetch_warns_when_too_many_foods_ticked(client: TestClient, db_conn) -> None:
    """One prompt about many foods gets a cut-off reply: the Food Cache's
    Select all missing AA data ticks at most MAX_PROMPT_FOODS, and the prompt
    page warns when more were ticked by hand."""
    import json as _json
    from numa_app.services import claude_fetch
    n = claude_fetch.MAX_PROMPT_FOODS
    ids = list(range(920001, 920002 + n))
    for fid in ids:
        db_conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
                        "VALUES (?, ?, 'SR Legacy', ?, '[]')",
                        (fid, f"Gap food {fid}", _json.dumps({"protein_g": 8.0})))
    db_conn.commit()
    assert f"var MAX_PICKS = {n};" in client.get("/food/cache").text
    assert 'id="too-many-foods"' in client.post("/food/cache/claude-fetch", data={"fdc_id": ids}).text
    assert 'id="too-many-foods"' not in client.post("/food/cache/claude-fetch", data={"fdc_id": ids[:n]}).text


def test_food_cache_fetch_button_not_colored_when_nothing_fetchable(client: TestClient, cached_food) -> None:
    """cached_food alone has full AA data -- with no food missing AA data,
    the Fetch button should not be styled as an actionable primary button."""
    resp = client.get("/food/cache")
    assert resp.status_code == 200
    assert 'form="claude-fetch-form" class="btn btn-sm btn-outline-secondary"' in resp.text


def test_food_cache_explains_claude_fetch_before_the_buttons(client: TestClient, cached_food) -> None:
    """Regression test: the checkbox/button pair for "Fetch missing data from
    Claude AI" used to appear with no explanation of what it does — confusing
    on its own. There must be a brief inline explanation plus a manual link
    right above those buttons."""
    resp = client.get("/food/cache")
    assert resp.status_code == 200
    assert "Fetch missing data from Claude AI" in resp.text
    assert "/manual#fetch" in resp.text


def test_claude_fetch_builds_prompt_for_selected_cached_foods(client: TestClient, cached_food) -> None:
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [cached_food["fdcId"]]})
    assert resp.status_code == 200
    assert str(cached_food["fdcId"]) in resp.text
    assert cached_food["name"] in resp.text
    assert "1 food" in resp.text


def test_edit_page_ask_ai_box_comes_last_and_writes_prompts(client: TestClient, cached_food) -> None:
    """Edit Custom Profile's Ask Claude AI box sits after the two searches;
    "whole profile" asks only for what's missing (cached_food lacks water,
    omega and phytonutrients; it has amino acids),
    and "every value" for one group asks for all of it, filled or not."""
    fid = cached_food["fdcId"]
    page = client.get(f"/food/custom-profiles/{fid}/edit").text
    assert page.index('id="sec-copy-nutrients"') < page.index('id="sec-estimate-aa"') < page.index('id="sec-ask-ai"')
    assert "/manual#fix-food-data" in page
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [fid], "group": [""]})
    prompt = resp.text.split("Foods (")[-1]
    assert "water_g" in prompt and "lycopene_mcg" in prompt and "aa_lysine_g" not in prompt
    resp = client.post("/food/cache/claude-fetch", data={
        "fdc_id": [fid], "group": ["aa"], "replace": "1",
        "back": f"/food/custom-profiles/{fid}/edit#sec-ask-ai"})
    assert "may be wrong or estimated" in resp.text and "aa_lysine_g" in resp.text
    assert "calcium_mg" not in resp.text.split("Foods (")[-1]
    assert "/food/cache/claude-import?replace=1" in resp.text
    assert f'href="/food/custom-profiles/{fid}/edit#sec-ask-ai"' in resp.text


def test_food_page_no_aa_box_lists_claude_last(client: TestClient, db_conn, monkeypatch) -> None:
    _mock_api(monkeypatch)
    import json as _json
    db_conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?,?,?,?,?)",
                    (557, "Chocolate, dark, 45- 59% cacao solids", "SR Legacy",
                     _json.dumps({"calories": 546, "protein_g": 4.9, "carbs_g": 61, "fat_g": 31}), "[]"))
    db_conn.commit()
    page = client.get("/food/557").text
    box = page[page.index("No amino acid data for this food."):]
    assert box.index("Search for") < box.index("Estimate them") < box.index("Write a prompt for Claude AI")
    assert 'name="group" value="aa"' in box


def test_claude_import_replace_starts_with_replace_ticked(client: TestClient, cached_food) -> None:
    assert 'name="replace" value="1"' in client.get("/food/cache/claude-import?replace=1").text
    text = ('```json\n{"name": "x", "fdc_id": %d, "fdc_type": "SR Legacy", "protein_g": 99.0}\n```'
            % cached_food["fdcId"])
    resp = client.post("/food/cache/claude-import", data={"response_text": text, "action": "preview", "replace": "1"})
    assert 'id="overwrite" checked' in resp.text
    resp = client.post("/food/cache/claude-import", data={"response_text": text, "action": "preview"})
    assert 'id="overwrite" checked' not in resp.text


def test_claude_fetch_no_matching_foods_shows_warning(client: TestClient) -> None:
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [999999]})
    assert resp.status_code == 200
    assert "could be found" in resp.text


def test_claude_import_preview_shows_review_without_saving(client: TestClient, db_conn) -> None:
    response_text = '```json\n{"name": "Chicken breast", "fdc_id": 171477, "fdc_type": "SR Legacy", "protein_g": 31.0}\n```'
    resp = client.post("/food/cache/claude-import", data={"response_text": response_text, "action": "preview"})
    assert resp.status_code == 200
    assert "Chicken breast" in resp.text
    assert db_conn.execute("SELECT * FROM foods WHERE fdc_id = 171477").fetchone() is None


def test_claude_import_confirm_saves_to_cache(client: TestClient, db_conn) -> None:
    response_text = '```json\n{"name": "Chicken breast", "fdc_id": 171477, "fdc_type": "SR Legacy", "protein_g": 31.0}\n```'
    resp = client.post(
        "/food/cache/claude-import",
        data={"response_text": response_text, "action": "confirm"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "imported=1" in resp.headers["location"]
    row = db_conn.execute("SELECT * FROM foods WHERE fdc_id = 171477").fetchone()
    assert row is not None
    assert row["name"] == "Chicken breast"


def _blank_custom_food(db_conn, fdc_id: int, name: str) -> None:
    db_conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json, user_drafted)"
                    " VALUES (?, ?, 'User Drafted', '{}', '[]', 1)", (fdc_id, name))
    db_conn.commit()


_NO_ID_REPLY = ('```json\n{"name": "Scarlet runner beans (Phaseolus coccineus), boiled", "fdc_id": null,'
                ' "fdc_type": "User Drafted", "calories": 116, "protein_g": 7.8}\n```')


def test_claude_import_without_id_offers_the_likeliest_food(client: TestClient, db_conn) -> None:
    _blank_custom_food(db_conn, -12, "Scarlet runner beans, cooked")
    resp = client.post("/food/cache/claude-import", data={"response_text": _NO_ID_REPLY, "action": "preview"})
    assert "missing/invalid" not in resp.text
    assert "Claude left out the ID" in resp.text
    assert '<option value="0:-12" selected>' in resp.text
    assert '<option value="0:new">a new custom food</option>' in resp.text


def test_claude_import_without_id_fills_the_chosen_food(client: TestClient, db_conn) -> None:
    _blank_custom_food(db_conn, -12, "Scarlet runner beans, cooked")
    resp = client.post("/food/cache/claude-import", follow_redirects=False,
                       data={"response_text": _NO_ID_REPLY, "action": "confirm", "assign": "0:-12"})
    assert resp.status_code == 303
    row = db_conn.execute("SELECT name, nutrients_json FROM foods WHERE fdc_id = -12").fetchone()
    assert row["name"] == "Scarlet runner beans, cooked"
    assert json.loads(row["nutrients_json"])["protein_g"] == 7.8
    assert db_conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 1


def test_claude_import_no_json_shows_no_blocks_error_not_crash(client: TestClient) -> None:
    resp = client.post("/food/cache/claude-import", data={"response_text": "Sorry, no data available.", "action": "preview"})
    assert resp.status_code == 200
    assert "No food data found" in resp.text


def test_food_cache_prune_deletes_checked(client: TestClient, cached_food, db_conn) -> None:
    """The preview page's checkboxes are named delete_ids; only checked ones are removed."""
    resp = client.post(
        "/food/cache/prune", data={"delete_ids": str(cached_food["fdcId"])}, follow_redirects=False
    )
    assert resp.status_code == 303
    assert "pruned=1" in resp.headers["location"]
    assert db_conn.execute(
        "SELECT * FROM foods WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone() is None


def test_food_cache_prune_keeps_unchecked(client: TestClient, cached_food, db_conn) -> None:
    """Unchecking a food on the preview page (omitting it from delete_ids) keeps it."""
    resp = client.post("/food/cache/prune", data={}, follow_redirects=False)
    assert resp.status_code == 303
    assert "pruned=0" in resp.headers["location"]
    assert db_conn.execute(
        "SELECT * FROM foods WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone() is not None


def test_food_cache_archive_hides_and_restore_reveals(client: TestClient, cached_food, db_conn) -> None:
    fdc_id = cached_food["fdcId"]
    resp = client.post(f"/food/cache/{fdc_id}/archive", follow_redirects=False)
    assert resp.status_code == 303
    assert "archived=1" in resp.headers["location"]
    assert db_conn.execute(
        "SELECT archived FROM foods WHERE fdc_id = ?", (fdc_id,)
    ).fetchone()["archived"] == 1

    resp = client.get("/food/cache")
    assert cached_food["name"] not in resp.text

    resp = client.get("/food/cache?show_archived=1")
    assert cached_food["name"] in resp.text
    assert "Archived" in resp.text

    resp = client.post(f"/food/cache/{fdc_id}/archive", follow_redirects=False)
    assert resp.status_code == 303
    assert "restored=1" in resp.headers["location"]
    assert db_conn.execute(
        "SELECT archived FROM foods WHERE fdc_id = ?", (fdc_id,)
    ).fetchone()["archived"] == 0

    resp = client.get("/food/cache")
    assert cached_food["name"] in resp.text


def test_food_cache_search_by_query_renders(client: TestClient, cached_food) -> None:
    """Regression test: search_cached_foods() previously omitted nutrients_json,
    which crashed /food/cache?q=... with a 500 as soon as any result was returned."""
    resp = client.get("/food/cache?q=chicken")
    assert resp.status_code == 200
    assert cached_food["name"] in resp.text


def test_food_cache_archive_referenced_food_still_flags_still_used(client: TestClient, cached_food, db_conn) -> None:
    fdc_id = cached_food["fdcId"]
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)", (cached_food["name"], fdc_id)
    )
    db_conn.commit()
    resp = client.post(f"/food/cache/{fdc_id}/archive", follow_redirects=False)
    assert "still_used=1" in resp.headers["location"]


def test_pantry_archive_hides_and_restore_reveals(client: TestClient, cached_food, db_conn) -> None:
    add_resp = client.post(
        "/pantry/add", data={"food_name": cached_food["name"], "fdc_id": cached_food["fdcId"]},
        follow_redirects=False,
    )
    assert add_resp.status_code == 303
    pid = db_conn.execute("SELECT id FROM pantry").fetchone()["id"]

    resp = client.post(f"/pantry/{pid}/archive", follow_redirects=False)
    assert resp.status_code == 303
    assert "archived=1" in resp.headers["location"]

    resp = client.get("/pantry")
    assert cached_food["name"] not in resp.text

    resp = client.get("/pantry?show_archived=1")
    assert cached_food["name"] in resp.text
    assert "Archived" in resp.text

    resp = client.post(f"/pantry/{pid}/archive", follow_redirects=False)
    assert "restored=1" in resp.headers["location"]
    resp = client.get("/pantry")
    assert cached_food["name"] in resp.text


def test_compare_add(client: TestClient, cached_food) -> None:
    resp = client.post(
        "/compare/add", data={"kind": "food", "item_id": cached_food["fdcId"]}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert f"items=f{cached_food['fdcId']}" in resp.headers["location"]


@pytest.fixture()
def second_cached_food(db_conn) -> dict:
    """A second cache food (distinct fdc_id) for tests that need >=2 foods."""
    row = {"fdcId": 999001, "name": "Second Test Food"}
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?, ?, 'SR Legacy', '{}', '[]')",
        (row["fdcId"], row["name"]),
    )
    db_conn.commit()
    return row


def test_recipe_ingredient_edit_and_move(client: TestClient, cached_food, second_cached_food, db_conn) -> None:
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Salad", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": second_cached_food["fdcId"], "food_name": second_cached_food["name"], "portion_str": "50 g"},
        follow_redirects=False,
    )
    ings = db_conn.execute(
        "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY id", (recipe_id,)
    ).fetchall()
    assert len(ings) == 2
    first_id, second_id = ings[0]["id"], ings[1]["id"]

    resp = client.post(
        f"/recipe/{recipe_id}/ingredient/{first_id}/edit",
        data={"portion_str": "200 g", "food_name": cached_food["name"]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    updated = db_conn.execute("SELECT * FROM recipe_ingredients WHERE id = ?", (first_id,)).fetchone()
    assert updated["amount"] == 200.0

    resp = client.post(
        f"/recipe/{recipe_id}/ingredient/{second_id}/move",
        data={"direction": "up"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    reordered = db_conn.execute(
        "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY COALESCE(sort_order, id), id",
        (recipe_id,),
    ).fetchall()
    assert reordered[0]["id"] == second_id
    # Edit Recipe's arrows move the row themselves: a background move gets
    # {"ok"} rather than a redirect, and the page has both arrows on every
    # row, the first row's up and the last row's down hidden.
    resp = client.post(f"/recipe/{recipe_id}/ingredient/{second_id}/move", data={"direction": "down"},
                       headers={"X-Numa-Ajax": "1"}, follow_redirects=False)
    assert resp.status_code == 200 and resp.json() == {"ok": True}
    assert db_conn.execute("SELECT id FROM recipe_ingredients WHERE recipe_id = ? "
                           "ORDER BY COALESCE(sort_order, id), id", (recipe_id,)).fetchone()[0] == first_id
    page = client.get(f"/recipe/{recipe_id}/edit").text
    assert page.count('class="js-ing-move"') == 4
    assert page.count('class="js-ing-move" style="display:inline" hidden') == 2


def test_meal_item_move_and_copy_to_another_meal(client: TestClient, cached_food, db_conn) -> None:
    """Items' Move to meal / Copy to meal: the page lists the other meals,
    latest first; a move takes the item (same row) to the other meal, a copy
    leaves it and adds a copy there, and the page says so with a link."""
    older = _db.meal_create(db_conn, "Older meal", "2026-11-01")
    here = _db.meal_create(db_conn, "This meal", "2026-12-05")
    newer = _db.meal_create(db_conn, "Newer meal", "2026-12-06")
    item = _db.meal_add_food(db_conn, here, cached_food["fdcId"], cached_food["name"], 150.0, "150 g",
                             notes="with lemon")
    db_conn.commit()
    page = client.get(f"/meal/{here}?item_view=logged").text
    assert f'js-to-meal" data-items="{item}" data-mode="move"' in page
    assert 'data-mode="copy"' in page and 'id="to-meal-panel"' in page
    # Every view has them, and the list (2026-12-06: the remembered view was
    # Foods & recipes, and the buttons were only in As logged).
    for view in ("whole", "foods"):
        other = client.get(f"/meal/{here}?item_view={view}").text
        assert f'js-to-meal" data-items="{item}" data-mode="move"' in other and 'id="to-meal-panel"' in other
    panel = page.split('id="to-meal-panel"', 1)[1]   # data-meal is used only there
    assert panel.index(f'data-meal="{newer}"') < panel.index(f'data-meal="{older}"')
    assert f'data-meal="{here}"' not in panel

    r = client.post(f"/meal/{here}/items/to-meal", data={"item_ids": str(item), "target_meal_id": newer,
                                                          "mode": "copy", "name": cached_food["name"]},
                    follow_redirects=False)
    assert "to_meal_mode=copy" in r.headers["location"]
    rows = db_conn.execute("SELECT meal_id, amount, notes FROM meal_items WHERE fdc_id = ? ORDER BY id",
                           (cached_food["fdcId"],)).fetchall()
    assert [(x["meal_id"], x["amount"], x["notes"]) for x in rows] == [(here, 150.0, "with lemon"),
                                                                       (newer, 150.0, "with lemon")]
    note = client.get(r.headers["location"]).text
    assert "Copied" in note and f'to <a href="/meal/{newer}">Newer meal, 2026-12-06</a>' in note
    just = note.split('id="just-to-meal"', 1)[1].split("</p>", 1)[0]
    assert cached_food["name"] in just and str(cached_food["fdcId"]) in just

    client.post(f"/meal/{here}/items/to-meal", data={"item_ids": str(item), "target_meal_id": older, "mode": "move"})
    assert db_conn.execute("SELECT meal_id FROM meal_items WHERE id = ?", (item,)).fetchone()[0] == older
    # Not this meal's item any more, or a meal that isn't there: nothing happens.
    r = client.post(f"/meal/{here}/items/to-meal", data={"item_ids": str(item), "target_meal_id": newer, "mode": "move"},
                    follow_redirects=False)
    assert "to_meal" not in r.headers["location"]
    assert _db.meal_item_to_meal(db_conn, item, older, 999999) is None
    # In the Foods view a food logged twice is one row: its buttons move both.
    a = _db.meal_add_food(db_conn, here, cached_food["fdcId"], cached_food["name"], 20.0, "20 g")
    b = _db.meal_add_food(db_conn, here, cached_food["fdcId"], cached_food["name"], 30.0, "30 g")
    db_conn.commit()
    assert f'data-items="{a},{b}" data-mode="move"' in client.get(f"/meal/{here}?item_view=foods").text
    client.post(f"/meal/{here}/items/to-meal", data={"item_ids": f"{a},{b}", "target_meal_id": newer, "mode": "move"})
    assert {r[0] for r in db_conn.execute("SELECT meal_id FROM meal_items WHERE id IN (?, ?)", (a, b))} == {newer}


def test_recipe_ingredient_volume_display_never_guesses(
    client: TestClient, cached_food, second_cached_food, db_conn
) -> None:
    """The ingredient amount display must be calculated purely from the
    food's own known portions (never a generic density guess), and must
    prompt the user to add portion data — with a working link — instead of
    guessing when a linked food has none at all."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Bowl", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    # cached_food's only portion is "1 breast" = 174 g — half that amount
    # must scale to "1/2 breast", calculated from the real portion weight.
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "87 g"},
        follow_redirects=False,
    )
    # second_cached_food has portions_json = "[]" — no portion data at all.
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": second_cached_food["fdcId"], "food_name": second_cached_food["name"], "portion_str": "50 g"},
        follow_redirects=False,
    )

    resp = client.get(f"/recipe/{recipe_id}")
    assert "1/2 breast" in resp.text
    assert "No portion/weight data exists" in resp.text
    assert f'href="/food/cache/{second_cached_food["fdcId"]}/portions"' in resp.text


def test_recipe_page_amount_shows_what_was_typed(
    client: TestClient, second_cached_food, db_conn
) -> None:
    """The recipe page's Amount column shows the grams NuMa uses plus what the
    user typed ("2 T"), not a portion-derived hint that ignores the typed
    amount (or says "No portion/weight data" for a food with no portions)."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Shake", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": second_cached_food["fdcId"], "food_name": second_cached_food["name"],
              "portion_str": "15 g"},
        follow_redirects=False,
    )
    # A stored entry carrying both a spoon measure and its weighed grams, as
    # recipes built from typed or imported "2 T (15 gr)" amounts have.
    db_conn.execute("UPDATE recipe_ingredients SET unit = '2 T (15 gr)' WHERE recipe_id = ?", (recipe_id,))
    db_conn.commit()
    resp = client.get(f"/recipe/{recipe_id}")
    assert '15.0&thinsp;g <span class="muted">(2 T)</span>' in resp.text
    assert "No portion/weight data exists" not in resp.text


@pytest.mark.parametrize("typed,expected", [
    ("14.7 gr (2 T)", "2 T"), ("2 T (15 gr)", "2 T"), ("2 cups (250 g)", "2 cups"),
    ("1/3 c", "1/3 c"), ("1 large egg", "1 large egg"),
    ("33 g", None), ("100g", None), ("90 grams", None), ("", None),
])
def test_typed_amount_note(typed, expected) -> None:
    from web.backend import _typed_amount_note
    assert _typed_amount_note(typed) == expected


def test_recipe_delete_and_copy(client: TestClient, cached_food, db_conn) -> None:
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Stew", "servings": 3}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )

    resp = client.post(f"/recipe/{recipe_id}/copy", follow_redirects=False)
    assert resp.status_code == 303
    new_id = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    assert new_id != recipe_id
    copied = db_conn.execute("SELECT * FROM recipes WHERE id = ?", (new_id,)).fetchone()
    assert copied["name"] == "Copy of Stew"
    copied_ings = db_conn.execute(
        "SELECT * FROM recipe_ingredients WHERE recipe_id = ?", (new_id,)
    ).fetchall()
    assert len(copied_ings) == 1

    resp = client.post(f"/recipe/{recipe_id}/delete", follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone() is None


def test_recipe_delete_refused_while_used_offers_archive(client: TestClient, db_conn) -> None:
    """A recipe logged in a meal or used as a sub-recipe can't be deleted:
    the Delete button skips the confirm, and the server refuses, names the
    uses, and offers Archive — on its own page, or as a row note (ajax)."""
    used = _db.recipe_create(db_conn, "Tom's Chili", "", 4, "")
    unused = _db.recipe_create(db_conn, "Plain Rice", "", 2, "")
    parent = _db.recipe_create(db_conn, "Chili Bowl", "", 1, "")
    _db.recipe_add_ingredient(db_conn, parent, 0, "Tom's Chili", 1, "servings", ref_recipe_id=used)
    for d in ("2026-10-01", "2026-10-05"):
        _db.meal_add_recipe(db_conn, _db.meal_create(db_conn, "Lunch", d), used, "Tom's Chili", 1)
    db_conn.commit()

    listing = client.get("/recipes").text
    assert 'data-confirm="Delete recipe &#34;Plain Rice&#34;? This cannot be undone."' in listing
    assert "Tom\\u0027s Chili" not in listing          # no confirm for a used recipe

    page = client.post(f"/recipe/{used}/delete").text
    assert "can&rsquo;t be deleted while it&rsquo;s in use" in page
    assert "logged in 2 meals" in page and "from 2026-10-01 to 2026-10-05" in page
    assert ">Chili Bowl</a>" in page and f"R{used}" in page
    assert f'action="/recipe/{used}/archive"' in page
    assert _db.recipe_get(db_conn, used) is not None

    resp = client.post(f"/recipe/{used}/delete", headers={"X-Numa-Ajax": "1"},
                       data={"next": "/recipes?q=chili"})
    data = resp.json()
    assert data["ok"] is False and "Archive" in data["blocked_html"]
    assert 'value="/recipes?q=chili"' in data["blocked_html"]
    assert _db.recipe_get(db_conn, used) is not None

    # A parent nothing uses deletes normally.
    client.post(f"/recipe/{parent}/delete", follow_redirects=False)
    assert _db.recipe_get(db_conn, parent) is None
    assert client.post(f"/recipe/{unused}/delete", follow_redirects=False).status_code == 303


def test_recipe_archive_hides_and_restore_reveals(client: TestClient, db_conn) -> None:
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Soup", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )

    resp = client.post(f"/recipe/{recipe_id}/archive", follow_redirects=False)
    assert resp.status_code == 303
    assert "archived=1" in resp.headers["location"]
    assert db_conn.execute(
        "SELECT archived FROM recipes WHERE id = ?", (recipe_id,)
    ).fetchone()["archived"] == 1

    resp = client.get("/recipes")
    assert "Soup" not in resp.text

    resp = client.get("/recipes?show_archived=1")
    assert "Soup" in resp.text
    assert "Archived" in resp.text

    resp = client.post(f"/recipe/{recipe_id}/archive", follow_redirects=False)
    assert "restored=1" in resp.headers["location"]
    resp = client.get("/recipes")
    assert "Soup" in resp.text


def test_recipe_page_archive_button_sits_between_copy_and_delete(client: TestClient, db_conn) -> None:
    """The recipe's own page has an Archive/Restore toggle between Copy recipe
    and Delete recipe; it lands back on the recipe page with a notice."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Stew", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    page = client.get(f"/recipe/{recipe_id}").text
    copy_at, arch_at, del_at = (page.index("Copy recipe</button>"),
                                page.index("Archive recipe</button>"),
                                page.index("Delete recipe</button>"))
    assert copy_at < arch_at < del_at

    resp = client.post(f"/recipe/{recipe_id}/archive",
                       data={"next": f"/recipe/{recipe_id}"}, follow_redirects=False)
    assert resp.headers["location"].startswith(f"/recipe/{recipe_id}?archived=1")
    page = client.get(resp.headers["location"]).text
    assert "Archived — hidden from default lists" in page
    assert "Restore recipe</button>" in page

    resp = client.post(f"/recipe/{recipe_id}/archive",
                       data={"next": f"/recipe/{recipe_id}"}, follow_redirects=False)
    page = client.get(resp.headers["location"]).text
    assert "Restored." in page
    assert "Archive recipe</button>" in page


@pytest.mark.parametrize("url,noun", [
    ("/recipes", "recipes"), ("/food/cache", "foods"), ("/pantry", "pantry items"),
])
def test_archived_toggle_button_hides_again_after_showing(client: TestClient, url, noun) -> None:
    """The show/hide-archived control is a link with an explicit show_archived=0|1.
    It used to be a checkbox, and an unticked checkbox submits nothing, so the
    remembered "show" pref won and unticking changed nothing."""
    resp = client.get(f"{url}?show_archived=1")
    assert f"Hide archived {noun}" in resp.text
    assert "show_archived=0" in resp.text
    resp = client.get(url)  # no param: the remembered pref
    assert f"Hide archived {noun}" in resp.text
    resp = client.get(f"{url}?show_archived=0")
    assert f"Show archived {noun}" in resp.text
    resp = client.get(url)
    assert f"Show archived {noun}" in resp.text


def test_recipe_archive_and_delete_ajax_row_action_returns_json(client: TestClient, db_conn) -> None:
    """Row-action forms on list pages (recipes/pantry/food cache) submit via
    fetch with an X-Numa-Ajax header so the list doesn't reload and lose its
    current search/sort/filter state — see the js-row-archive/js-row-remove
    handler in base.html. That path gets a small JSON reply instead of the
    normal redirect."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Soup", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )

    resp = client.post(f"/recipe/{recipe_id}/archive", headers={"X-Numa-Ajax": "1"})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "archived": True, "still_used": False}
    assert db_conn.execute(
        "SELECT archived FROM recipes WHERE id = ?", (recipe_id,)
    ).fetchone()["archived"] == 1

    resp = client.post(f"/recipe/{recipe_id}/delete", headers={"X-Numa-Ajax": "1"})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert db_conn.execute("SELECT id FROM recipes WHERE id = ?", (recipe_id,)).fetchone() is None


def _make_recipe(client: TestClient, name: str, servings: float, fdc_id: int, food_name: str,
                  portion_str: str) -> int:
    recipe_id = int(
        client.post("/recipe/new", data={"name": name, "servings": servings}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": fdc_id, "food_name": food_name, "portion_str": portion_str},
        follow_redirects=False,
    )
    return recipe_id


def test_compare_add_remove_and_cap(client: TestClient, cached_food) -> None:
    r1 = _make_recipe(client, "Recipe One", 1, cached_food["fdcId"], cached_food["name"], "100 g")
    r2 = _make_recipe(client, "Recipe Two", 1, cached_food["fdcId"], cached_food["name"], "100 g")

    resp = client.post(
        "/compare/add", data={"kind": "recipe", "item_id": r1, "items": ""}, follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert f"items=r{r1}" in location

    resp = client.post(
        "/compare/add", data={"kind": "recipe", "item_id": r2, "items": f"r{r1}"}, follow_redirects=False,
    )
    items_param = resp.headers["location"].split("items=")[1].split("&")[0]
    assert items_param == f"r{r1},r{r2}"

    resp = client.get(f"/compare?items=r{r1},r{r2}")
    assert resp.status_code == 200
    assert "Recipe One" in resp.text
    assert "Recipe Two" in resp.text
    assert "Nutrient comparison" in resp.text

    resp = client.post(
        "/compare/remove",
        data={"remove_kind": "recipe", "remove_id": r1, "items": f"r{r1},r{r2}"},
        follow_redirects=False,
    )
    items_param = resp.headers["location"].split("items=")[1].split("&")[0]
    assert items_param == f"r{r2}"

    # Cap at _MAX_COMPARE_ITEMS (8): pad items with dummy recipe ids just under the cap.
    padded_items = ",".join(f"r{i}" for i in range(100, 108))
    resp = client.post(
        "/compare/add", data={"kind": "recipe", "item_id": r1, "items": padded_items}, follow_redirects=False,
    )
    assert "error=Maximum" in resp.headers["location"]


def test_compare_mixes_food_and_recipe(client: TestClient, cached_food, second_cached_food) -> None:
    """The whole point of the unified /compare page: a recipe and a plain
    food can sit in the same comparison."""
    r1 = _make_recipe(client, "A Recipe", 1, cached_food["fdcId"], cached_food["name"], "100 g")

    resp = client.get(f"/compare?items=r{r1},f{second_cached_food['fdcId']}")
    assert resp.status_code == 200
    assert "A Recipe" in resp.text
    assert second_cached_food["name"] in resp.text
    assert "Nutrient comparison" in resp.text


def test_compare_save_load_rename_delete(client: TestClient, cached_food, db_conn) -> None:
    r1 = _make_recipe(client, "Recipe One", 1, cached_food["fdcId"], cached_food["name"], "100 g")
    r2 = _make_recipe(client, "Recipe Two", 1, cached_food["fdcId"], cached_food["name"], "100 g")

    resp = client.post(
        "/compare/save",
        data={"name": "My Recipe Comparison", "items": f"r{r1},r{r2}"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    row = db_conn.execute("SELECT * FROM saved_mixed_comparisons WHERE name = 'My Recipe Comparison'").fetchone()
    assert row is not None
    cmp_id = row["id"]

    # A single-item "comparison" isn't saved — need at least 2 to compare.
    resp = client.post(
        "/compare/save", data={"name": "Too Few", "items": f"r{r1}"},
        follow_redirects=False,
    )
    assert db_conn.execute("SELECT * FROM saved_mixed_comparisons WHERE name = 'Too Few'").fetchone() is None

    resp = client.get(f"/compare/load/{cmp_id}", follow_redirects=False)
    assert resp.status_code == 303
    assert f"r{r1}" in resp.headers["location"]
    assert f"r{r2}" in resp.headers["location"]

    # The saved-list panel shows up on the plain, no-items landing page too.
    resp = client.get("/compare")
    assert resp.status_code == 200
    assert "My Recipe Comparison" in resp.text
    assert "/compare/load/" in resp.text

    resp = client.post(
        "/compare/saved/rename", data={"cmp_id": cmp_id, "name": "Renamed Comparison"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    renamed = db_conn.execute("SELECT * FROM saved_mixed_comparisons WHERE id = ?", (cmp_id,)).fetchone()
    assert renamed["name"] == "Renamed Comparison"

    resp = client.post("/compare/saved/delete", data={"cmp_id": cmp_id}, follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute("SELECT * FROM saved_mixed_comparisons WHERE id = ?", (cmp_id,)).fetchone() is None


def test_compare_ingredient_table_shows_shared_and_unique(
    client: TestClient, cached_food, second_cached_food,
) -> None:
    """Ingredient amounts are rescaled to 100g of the finished recipe, so a
    shared ingredient can show a different figure in each recipe even when
    its raw amount differs — 300g chicken in a 500g batch (60g/100g) vs
    400g chicken alone (100g/100g)."""
    r1 = _make_recipe(client, "Shares Chicken", 1, cached_food["fdcId"], cached_food["name"], "300 g")
    client.post(
        f"/recipe/{r1}/ingredient/add",
        data={"fdc_id": second_cached_food["fdcId"], "food_name": second_cached_food["name"], "portion_str": "200 g"},
        follow_redirects=False,
    )
    r2 = _make_recipe(client, "Also Chicken", 1, cached_food["fdcId"], cached_food["name"], "400 g")

    resp = client.get(f"/compare?items=r{r1},r{r2}")
    assert resp.status_code == 200
    # Shared ingredient (chicken) rescaled differently per recipe's own batch size.
    assert "60 g" in resp.text
    assert "100 g" in resp.text
    # Unique-to-one-recipe ingredient still listed, with a "—" for the other.
    assert second_cached_food["name"] in resp.text
    assert "—" in resp.text


def test_compare_tables_show_every_items_code(client: TestClient, cached_food) -> None:
    """Every table on Compare names each food/recipe with its code: the
    column headings of all four tables, and each ingredient row."""
    import re
    rid = _make_recipe(client, "Coded Stew", 1, cached_food["fdcId"], cached_food["name"], "300 g")
    text = client.get(f"/compare?items=r{rid},f{cached_food['fdcId']}").text
    food_tag = re.escape(f"(U{cached_food['fdcId']}")
    # Four tables' headings each carry both codes, plus one food ingredient row each side.
    assert len(re.findall(r"\(R%d\)" % rid, text)) >= 4
    assert len(re.findall(food_tag, text)) >= 6


def test_compare_nutrient_normalizes_to_100g(client: TestClient, cached_food, second_cached_food) -> None:
    """Nutrient values are always per 100g of the finished item, regardless
    of the recipe's batch size or serving count — diluting 100g of chicken
    (31.0 g protein/100g) with 100g of a zero-nutrient filler halves its
    protein density once rescaled to 100g of the resulting 200g batch."""
    r1 = _make_recipe(client, "Diluted Recipe", 4, cached_food["fdcId"], cached_food["name"], "100 g")
    client.post(
        f"/recipe/{r1}/ingredient/add",
        data={"fdc_id": second_cached_food["fdcId"], "food_name": second_cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )
    r2 = _make_recipe(client, "Plain Chicken", 1, cached_food["fdcId"], cached_food["name"], "100 g")

    resp = client.get(f"/compare?items=r{r1},r{r2}")
    assert resp.status_code == 200
    assert "15.5" in resp.text  # diluted recipe: 31g protein in a 200g batch -> 15.5g/100g
    assert "31.0" in resp.text  # plain chicken: unchanged at 100g


def test_compare_groups_cover_every_food_analysis_nutrient() -> None:
    """The comparison table offers every nutrient a food's own analysis table
    shows — Omega Fatty Acids, iodine and selenium were once missing from it."""
    from web import backend
    compare_keys = {k for _g, keys in backend._COMPARE_GROUPS for k in keys}
    split_rows = {backend._water.DRINKS_KEY, backend._water.FOOD_KEY}  # day/meal totals only
    analysis_keys = {k for _g, keys in backend._NUTRIENT_GROUPS for k in keys} - split_rows
    assert analysis_keys <= compare_keys, analysis_keys - compare_keys


def test_compare_shows_omegas_and_names_nutrients_left_out(client: TestClient, db_conn) -> None:
    for fid, name, n in [(999101, "Omega Food", {"protein_g": 5.0, "omega3_ala_mg": 120.0}),
                         (999102, "Plain Food", {"protein_g": 3.0})]:
        db_conn.execute(
            "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
            "VALUES (?, ?, 'SR Legacy', ?, '[]')", (fid, name, json.dumps(n)))
    db_conn.commit()
    resp = client.get("/compare?items=f999101,f999102")
    assert resp.status_code == 200
    assert "Omega Fatty Acids" in resp.text
    assert "120.0" in resp.text
    assert "none of these items has data for them" in resp.text
    note = resp.text.split("none of these items has data for them")[1].split("</div>")[0]
    assert "Selenium" in note and "Iodine" in note
    assert "ALA" not in note  # it has a row, so it is not listed as left out


def test_compare_protein_quality_section(client: TestClient, cached_food) -> None:
    r1 = _make_recipe(client, "AA Recipe One", 1, cached_food["fdcId"], cached_food["name"], "100 g")
    r2 = _make_recipe(client, "AA Recipe Two", 1, cached_food["fdcId"], cached_food["name"], "200 g")

    resp = client.get(f"/compare?items=r{r1},r{r2}")
    assert resp.status_code == 200
    assert "Protein quality comparison" in resp.text
    assert "Composite DIAAS score" in resp.text
    assert "Digestible complete protein (DCP)" in resp.text
    assert "Limiting amino acid" in resp.text


def test_recreated_recipe_offers_relink_to_broken_refs(client: TestClient, db_conn) -> None:
    """Deleting a recipe used in a meal leaves a dangling reference; a
    re-created recipe with a fuzzily-matching name (shares 2+ words, not
    necessarily identical) should surface a relink offer on its edit page,
    and posting to /relink should reattach the meal item. A single shared
    word (e.g. both names merely containing "stew") is deliberately too weak
    a signal and must not match — see db.MIN_RELINK_SHARED_WORDS."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Beef Noodle Stew", "servings": 3}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add-recipe",
        data={"recipe_id": recipe_id, "recipe_name": "Beef Noodle Stew", "servings": 1, "mode": "recipe"},
        follow_redirects=False,
    )
    # A used recipe can no longer be deleted through the app; this stands in
    # for one deleted before that rule.
    with _db.get_db() as _c:
        _db.recipe_delete(_c, recipe_id)

    unrelated_id = int(
        client.post("/recipe/new", data={"name": "Chicken Stew", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    resp = client.get(f"/recipe/{unrelated_id}/edit")
    assert "still reference a deleted recipe" not in resp.text

    new_id = int(
        client.post("/recipe/new", data={"name": "Chicken Noodle Stew", "servings": 4}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    assert new_id != recipe_id

    resp = client.get(f"/recipe/{new_id}/edit")
    assert resp.status_code == 200
    assert "still reference a deleted recipe" in resp.text
    assert "Beef Noodle Stew" in resp.text

    resp = client.post(
        f"/recipe/{new_id}/relink",
        data={"matched_name": "Beef Noodle Stew", "target_recipe_id": new_id},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/recipe/{new_id}/edit?relinked=1%2C0&relinked_to=Chicken+Noodle+Stew"

    item = db_conn.execute("SELECT * FROM meal_items WHERE meal_id = ?", (meal_id,)).fetchone()
    assert item["recipe_id"] == new_id

    resp = client.get(f"/recipe/{new_id}/edit?relinked=1,0")
    assert "Relinked 1 meal item(s)" in resp.text
    assert "still reference a deleted recipe" not in resp.text


def test_relink_offers_alternative_target_recipe(client: TestClient, db_conn) -> None:
    """The relink form isn't locked to the recipe currently being edited —
    the user may be recreating a different recipe than the one they happen
    to have open, so relinking should be able to target any live recipe that
    plausibly matches, or any recipe at all via the "All recipes" picker."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Beef Noodle Stew", "servings": 3}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add-recipe",
        data={"recipe_id": recipe_id, "recipe_name": "Beef Noodle Stew", "servings": 1, "mode": "recipe"},
        follow_redirects=False,
    )
    # A used recipe can no longer be deleted through the app; this stands in
    # for one deleted before that rule.
    with _db.get_db() as _c:
        _db.recipe_delete(_c, recipe_id)

    # A second, unrelated-by-name recipe is the one the user actually meant
    # to relink to.
    actual_target_id = int(
        client.post("/recipe/new", data={"name": "Pork Chili", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    editing_id = int(
        client.post("/recipe/new", data={"name": "Chicken Noodle Stew", "servings": 4}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )

    resp = client.get(f"/recipe/{editing_id}/edit")
    assert resp.status_code == 200
    assert 'value="{}"'.format(actual_target_id) in resp.text

    resp = client.post(
        f"/recipe/{editing_id}/relink",
        data={"matched_name": "Beef Noodle Stew", "target_recipe_id": actual_target_id},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/recipe/{editing_id}/edit?relinked=1%2C0&relinked_to=Pork+Chili"

    item = db_conn.execute("SELECT * FROM meal_items WHERE meal_id = ?", (meal_id,)).fetchone()
    assert item["recipe_id"] == actual_target_id


def test_disclaimer_page_renders(client: TestClient) -> None:
    """The standalone /disclaimer route renders DISCLAIMER.md's content, and
    every page's footer links to it."""
    resp = client.get("/disclaimer")
    assert resp.status_code == 200
    assert "Not medical advice" in resp.text

    resp = client.get("/")
    assert '<a href="/disclaimer">Disclaimer</a>' in resp.text


def test_home_page_rebuilds_stale_manual_before_reading_its_stamp(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The home page's "Current manual version" is read from the built
    user-manual.html, so the home route must rebuild a stale one first —
    otherwise an edit to user-manual.md shows up in the home-page text but
    not in the stamp beside it."""
    from numa_app.services import manual_build as _manual_build
    from numa_app.services import manual_update as _manual_update
    calls: list[str] = []
    monkeypatch.setattr(_manual_build, "rebuild_manual_if_stale", lambda: calls.append("rebuild"))
    real_get_active = _manual_update.get_active_manual
    monkeypatch.setattr(
        _manual_update, "get_active_manual",
        lambda path: calls.append("stamp") or real_get_active(path),
    )
    resp = client.get("/")
    assert resp.status_code == 200
    assert calls[:2] == ["rebuild", "stamp"]


def test_home_page_shows_db_integrity_banner(client: TestClient, cached_food, db_conn) -> None:
    """The opening page should surface a referential-integrity problem
    without the user having to know to visit /food/cache/db-check."""
    resp = client.get("/")
    assert "UPDATE:" not in resp.text

    # An fdc_id that is not in the cache: the orphan shape a pre-guard delete
    # left behind. Deleting a referenced food is refused now, in the route and
    # by trg_foods_no_delete_when_referenced, so the rows are written directly.
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)",
        (cached_food["name"], 999_999_999),
    )
    db_conn.commit()

    resp = client.get("/")
    assert "UPDATE:" in resp.text
    assert "/food/cache/db-check" in resp.text


def test_home_page_never_shows_version_note(client: TestClient) -> None:
    """NEW_VERSION_NOTE is not printed on the home page (it goes into the
    manual's updates log as the "Version overview" at commit time instead).
    The "see what changed" link next to the version date stays, pointing at
    the newest release summary in the manual's updates log."""
    from version import NEW_VERSION_NOTE

    resp = client.get("/")
    assert NEW_VERSION_NOTE not in resp.text
    assert "Version note:" not in resp.text
    assert "NEW VERSION NOTE:" not in resp.text
    assert f'/manual#{backend._latest_release_anchor()}"' in resp.text


def test_see_what_changed_links_to_newest_release_summary(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The home page's "see what changed" link targets the newest
    "Release <tag> summary" heading in the manual's updates log — not the top
    of the log, which leads with the still-unreleased "Next release summary to
    this point" — and falls back to the section heading if the built manual
    has no release summary in it at all."""
    manual = tmp_path / "user-manual.html"
    manual.write_text(
        '<h4 id="next-release-summary-to-this-point">Next release summary to this point</h4>\n'
        '<h4 id="release-v2026-09-21-0647-summary">Release v2026-09-21-0647 summary</h4>\n'
        '<h4 id="release-v2026-09-21-0526-summary">Release v2026-09-21-0526 summary</h4>\n',
        encoding="utf-8")
    monkeypatch.setattr(backend, "_MANUAL", manual)
    backend._release_anchor_cache.clear()
    assert backend._latest_release_anchor() == "release-v2026-09-21-0647-summary"

    manual.write_text("<h4 id=\"next-release-summary-to-this-point\">Next release summary to this point</h4>\n",
                      encoding="utf-8")
    backend._release_anchor_cache.clear()
    assert backend._latest_release_anchor() == "updates-log"


def test_update_available_banner_has_no_version_note(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The update-available banner doesn't print NEW_VERSION_NOTE either.
    Like every other notice it sits above the page title."""
    from numa_app.services import update_check as _update_check
    from version import NEW_VERSION_NOTE

    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://github.com/tom-cloyd/NutriMagnus/releases/tag/v2099-01-01-0000"},
    )
    resp = client.get("/")
    assert NEW_VERSION_NOTE not in resp.text
    assert "NEW VERSION NOTE:" not in resp.text
    assert resp.text.index("UPDATE AVAILABLE:") < resp.text.index("Welcome to NutriMagnus")


def test_home_page_shows_update_available_banner(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A newer GitHub release should surface as a dismissable-by-upgrading
    banner; no_update_check (conftest.py) keeps this off by default."""
    from numa_app.services import update_check as _update_check

    resp = client.get("/")
    assert "UPDATE AVAILABLE:" not in resp.text

    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://github.com/tom-cloyd/NutriMagnus/releases/tag/v2099-01-01-0000"},
    )
    resp = client.get("/")
    assert "UPDATE AVAILABLE:" in resp.text
    assert "v2099-01-01-0000" in resp.text
    assert "https://github.com/tom-cloyd/NutriMagnus/releases/tag/v2099-01-01-0000" in resp.text
    assert "Restore individual starter items" in resp.text
    # Not running as a packaged install in tests, so no self-update button —
    # just the plain link to what's new.
    assert "Update now" not in resp.text


def test_update_notice_keeps_showing_until_dismissed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The banner must not silently disappear before you've acted on it —
    it shows on every page load for as long as the release is current,
    with no time-based throttling, until explicitly dismissed."""
    from numa_app.services import update_check as _update_check

    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://example.invalid/v2099-01-01-0000"},
    )
    resp = client.get("/")
    assert "UPDATE AVAILABLE:" in resp.text

    # Same release again, immediately: still shown — no throttling.
    resp = client.get("/")
    assert "UPDATE AVAILABLE:" in resp.text


def test_update_notice_dismiss_checkbox_hides_only_that_release(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Checking "Don't show this again for this version" hides the banner
    for that exact release, but a later, different release still shows —
    dismissing one release must never hide a newer one."""
    from numa_app.services import update_check as _update_check

    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://example.invalid/v2099-01-01-0000"},
    )
    resp = client.get("/")
    assert "UPDATE AVAILABLE:" in resp.text

    resp = client.post("/update-notice/ack-banner", data={"tag": "v2099-01-01-0000"}, follow_redirects=True)
    assert "UPDATE AVAILABLE:" not in resp.text

    resp = client.get("/")
    assert "UPDATE AVAILABLE:" not in resp.text

    # A newer release than the dismissed one must still get through.
    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-02-02-0000", "url": "https://example.invalid/v2099-02-02-0000"},
    )
    resp = client.get("/")
    assert "UPDATE AVAILABLE:" in resp.text
    assert "v2099-02-02-0000" in resp.text


def test_check_for_updates_now_undoes_a_dismissal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing your mind after dismissing a release: "Check for updates
    now" clears the dismissal (and the check's own cache) so the same
    still-current release surfaces again immediately."""
    from numa_app.services import update_check as _update_check

    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://example.invalid/v2099-01-01-0000"},
    )
    client.get("/")
    client.post("/update-notice/ack-banner", data={"tag": "v2099-01-01-0000"})
    resp = client.get("/")
    assert "UPDATE AVAILABLE:" not in resp.text
    assert "Check for updates now" in resp.text

    resp = client.post("/check-for-updates", follow_redirects=True)
    assert "UPDATE AVAILABLE:" in resp.text
    assert "v2099-01-01-0000" in resp.text


def test_update_now_button_shown_only_for_packaged_install(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from numa_app.services import update_check as _update_check
    from numa_app.services import self_update as _self_update

    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://github.com/tom-cloyd/NutriMagnus/releases/tag/v2099-01-01-0000"},
    )
    monkeypatch.setattr(_self_update, "is_available", lambda: True)
    resp = client.get("/")
    assert "Update now" in resp.text
    assert 'action="/update-now"' in resp.text
    # Confirmation is asked in the page: a browser can block confirm() boxes,
    # and a blocked one answers Cancel silently, so the button did nothing.
    assert 'id="update-now-yes"' in resp.text
    form = resp.text.split('id="update-now-form"', 1)[1].split("</script>", 1)[0]
    assert "confirm(" not in form


def test_no_page_uses_the_browsers_own_dialog_boxes() -> None:
    """Confirmations and messages use NuMa's in-page box (numaConfirm,
    numaAlert, data-confirm in base.html), never confirm()/alert()/prompt():
    a browser told to block a page's dialogs answers confirm() with Cancel
    without showing anything, so the button silently did nothing (Update
    Now, 2026-11-23). Comments may still name them."""
    root = pathlib.Path(__file__).resolve().parent.parent
    call = re.compile(r"(?<![\w.$])(?:window\.)?(?:confirm|alert|prompt)\s*\(")
    sources = sorted((root / "web" / "templates").glob("*.html"))
    sources += sorted((root / "web" / "static").glob("*.js"))
    sources.append(root / "scripts" / "build_manual.py")
    offenders = []
    for path in sources:
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)   # Jinja comments
        for n, line in enumerate(text.splitlines(), 1):
            code = line.split("//", 1)[0] if "://" not in line else line
            if call.search(code):
                offenders.append(f"{path.name}:{n}: {line.strip()[:80]}")
    assert offenders == []


def test_updated_banner_says_to_refresh_manual_tabs(client: TestClient) -> None:
    resp = client.get("/?updated=1")
    assert "UPDATED:" in resp.text
    assert "press the F5 key" in resp.text


def test_windows_update_banner_links_to_manual_steps(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A packaged Windows install can't self-replace, so its banner must send
    the user to the manual's by-hand update steps — and name the folder
    their current copy runs from, which the manual can't know."""
    from numa_app.services import update_check as _update_check
    from numa_app.services import self_update as _self_update

    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://example.invalid/v2099-01-01-0000",
                          "download_url": "https://example.invalid/nutrimagnus.exe"},
    )
    resp = client.get("/")
    assert "/manual#update-windows" not in resp.text

    monkeypatch.setattr(_self_update, "windows_exe_dir", lambda: r"C:\Users\pat\Documents\NutriMagnus")
    resp = client.get("/")
    assert "/manual#update-windows" in resp.text
    assert r"C:\Users\pat\Documents\NutriMagnus" in resp.text
    assert "https://example.invalid/nutrimagnus.exe" in resp.text
    assert "Update now" not in resp.text


def test_setup_checklist_links(client: TestClient) -> None:
    """Settings always links to the manual's setup checklist. The home page
    says the profile isn't set, with the same link, until a profile exists
    or the user ticks "Don't remind me". use_test_profile (conftest)
    pre-populates one; deleting it gives the fresh-install view."""
    notice = "YOUR PROFILE ISN&rsquo;T SET YET:"
    assert "/manual#first-setup" in client.get("/settings").text
    assert notice not in client.get("/").text

    for f in _profile._PROFILES_DIR.glob("*.json"):
        f.unlink()
    assert _profile.load_profile() is None
    resp = client.get("/")
    assert notice in resp.text
    assert "/manual#first-setup" in resp.text
    assert 'action="/profile-notice/ack-banner"' in resp.text

    client.post("/profile-notice/ack-banner", follow_redirects=False)
    assert notice not in client.get("/").text


def _starter_v1_then_v2(monkeypatch: pytest.MonkeyPatch, db_conn) -> None:
    """Simulate running one version, then updating to a newer one whose
    starter set improves food 1 and adds food 2 and a recipe."""
    from numa_app.services import demo_data as _dd
    import web.backend as _backend_mod
    # The notice is for users of the packaged program; from source (the
    # curator) it's recorded silently — see backend._is_curator().
    monkeypatch.setattr(_backend_mod, "_is_curator", lambda: False)

    def _f(fdc_id, name, protein=9.0):
        return {"fdc_id": fdc_id, "name": name, "data_type": "SR Legacy", "portions": [],
                "nutrients": {"calories": 100.0, "protein_g": protein, "carbs_g": 20.0, "fat_g": 1.0}}

    monkeypatch.setattr(_dd, "DEMO_PANTRY", [])
    monkeypatch.setattr(_dd, "DEMO_FOODS", [_f(1, "* Old Beans")])
    monkeypatch.setattr(_dd, "DEMO_RECIPES", [])
    _dd.restore_selected(db_conn, [1], [], [])
    db_conn.commit()
    _dd.record_version_changes()
    monkeypatch.setattr(_dd, "DEMO_FOODS", [_f(1, "* Old Beans", 14.0), _f(2, "* New Lentils")])
    monkeypatch.setattr(_dd, "DEMO_RECIPES", [{"source_recipe_id": 1, "name": "* New Bowl", "description": "",
                                               "servings": 1, "instructions": "",
                                               "ingredients": [["* New Lentils", 100, "g", "food"]]}])


def test_home_notice_for_new_starter_items_until_acknowledged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_conn,
) -> None:
    assert "NEW STARTER ITEMS:" not in client.get("/").text
    _starter_v1_then_v2(monkeypatch, db_conn)
    resp = client.get("/")
    assert "NEW STARTER ITEMS:" in resp.text
    assert "adds 1 new starter food and 1 new starter recipe" in resp.text
    assert "improved versions of 1 starter food you already have" in resp.text

    client.post("/starter-notice/ack")
    assert "NEW STARTER ITEMS:" not in client.get("/").text
    # Still offered in Settings until acted on.
    settings = client.get("/settings").text
    assert "Improved in this version of NuMa" in settings
    assert "(new in this version)" in settings


def test_settings_shows_what_each_starter_change_would_do(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_conn,
) -> None:
    _starter_v1_then_v2(monkeypatch, db_conn)
    settings = client.get("/settings").text
    box = settings.split('id="starter-data-improved"')[1].split("</form>")[0]
    assert "Updating would change your copy like this" in box
    assert "Protein per 100 g</td><td>9 g</td><td>14 g</td>" in box
    assert "SR Legacy · 100 kcal, 9 g protein per 100 g" in settings          # the new food
    assert "Ingredients: * New Lentils: 100 g" in settings


def test_curator_gets_no_starter_notice_and_pending_changes_are_dropped(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_conn,
) -> None:
    import web.backend as _backend_mod
    from numa_app.services import demo_data as _dd
    _starter_v1_then_v2(monkeypatch, db_conn)
    monkeypatch.setattr(_backend_mod, "_is_curator", lambda: True)
    assert "NEW STARTER ITEMS:" not in client.get("/").text
    assert "Improved in this version of NuMa" not in client.get("/settings").text
    state = _dd.record_version_changes()
    assert state["acknowledged"] and not any(state["changes"].values())


def test_settings_updates_an_improved_starter_food(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_conn,
) -> None:
    import json as _json
    _starter_v1_then_v2(monkeypatch, db_conn)
    client.get("/")
    resp = client.post("/settings/starter-data/improve", data={"improve_fdc_id": "1"}, follow_redirects=True)
    assert "now match this version" in resp.text
    assert "Improved in this version of NuMa" not in resp.text
    row = db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = 1").fetchone()
    assert _json.loads(row["nutrients_json"])["protein_g"] == 14.0


def test_settings_updates_all_improved_starter_items(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_conn,
) -> None:
    import json as _json
    from numa_app.services import demo_data as _dd
    _starter_v1_then_v2(monkeypatch, db_conn)
    client.get("/")
    pending = _dd.pending_changes(db_conn)
    count = len(pending["improved_foods"]) + len(pending["improved_recipes"])
    assert count
    settings = client.get("/settings").text
    assert f"Update all {count} items to the new version</button>" in settings
    resp = client.post("/settings/starter-data/improve-all", follow_redirects=True)
    assert "all the improved starter items now match this version" in resp.text
    assert "Improved in this version of NuMa" not in resp.text
    row = db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = 1").fetchone()
    assert _json.loads(row["nutrients_json"])["protein_g"] == 14.0


def test_settings_keep_mine_declines_improvements(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_conn,
) -> None:
    _starter_v1_then_v2(monkeypatch, db_conn)
    client.get("/")
    resp = client.post("/settings/starter-data/keep-mine", follow_redirects=True)
    assert "Kept your copies as they are" in resp.text
    assert "Improved in this version of NuMa" not in resp.text


def test_update_banner_previews_release_starter_changes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_conn,
) -> None:
    from numa_app.services import update_check as _update_check
    from numa_app.services import demo_data as _dd

    food = dict(_dd.DEMO_FOODS[0])
    release_manifest = _dd.starter_manifest(
        list(_dd.DEMO_FOODS) + [{**food, "fdc_id": 424242, "name": "* Brand New"}], list(_dd.DEMO_RECIPES))
    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://example.invalid/r",
                          "starter_manifest": release_manifest},
    )
    resp = client.get("/")
    assert "this update adds 1 new starter food" in resp.text
    assert "Restore individual starter items" not in resp.text


def test_update_windows_manual_anchor_exists() -> None:
    """The Windows banner links to #update-windows; the built manual must
    actually carry that anchor, or the link silently lands at the top."""
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "user-manual.html").read_text(encoding="utf-8")
    assert 'id="update-windows"' in html


def test_windows_exe_dir_only_for_packaged_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    from numa_app.services import self_update as _self_update

    monkeypatch.setattr(_self_update.sys, "platform", "win32")
    monkeypatch.setattr(_self_update.sys, "frozen", True, raising=False)
    assert _self_update.windows_exe_dir() is not None
    monkeypatch.setattr(_self_update.sys, "platform", "linux")
    assert _self_update.windows_exe_dir() is None
    monkeypatch.setattr(_self_update.sys, "platform", "win32")
    monkeypatch.delattr(_self_update.sys, "frozen")
    assert _self_update.windows_exe_dir() is None


def test_update_now_route_success_and_failure(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from numa_app.services import self_update as _self_update

    from numa_app.services import update_check as _update_check
    monkeypatch.setattr(
        _update_check, "check_for_update",
        lambda *a, **kw: {"tag": "v2099-01-01-0000", "url": "https://github.com/tom-cloyd/NutriMagnus/releases/tag/v2099-01-01-0000"},
    )
    monkeypatch.setattr(_self_update, "perform_update", lambda: {"ok": True})
    resp = client.post("/update-now", follow_redirects=True)
    assert resp.status_code == 200
    assert "UPDATED:" in resp.text
    assert "Close this window (or browser tab), then relaunch" in resp.text
    # The process hasn't restarted, so VERSION in memory is still the old
    # value — the stale "UPDATE AVAILABLE" banner must not linger alongside
    # the just-updated confirmation.
    assert "UPDATE AVAILABLE:" not in resp.text

    monkeypatch.setattr(_self_update, "perform_update", lambda: {"ok": False, "error": "Download failed: offline"})
    resp = client.post("/update-now", follow_redirects=True)
    assert resp.status_code == 200
    assert "UPDATE FAILED:" in resp.text
    assert "Download failed: offline" in resp.text


def test_broken_recipe_refs_listed_in_foods_9(client: TestClient, db_conn) -> None:
    """Meals and recipes still naming a deleted recipe (left from before
    deleting a used recipe was refused) are listed in Foods → 9; the old
    /recipes/broken-refs address redirects there."""
    sub = _db.recipe_create(db_conn, "Chili", "", 3, "")
    parent = _db.recipe_create(db_conn, "Chili Bowl", "", 1, "")
    _db.recipe_add_ingredient(db_conn, parent, 0, "Chili", 1, "servings", ref_recipe_id=sub)
    _db.meal_add_recipe(db_conn, _db.meal_create(db_conn, "Lunch", "2026-07-15"), sub, "Chili", 1)
    _db.recipe_delete(db_conn, sub)
    db_conn.commit()

    resp = client.get("/recipes/broken-refs", follow_redirects=False)
    assert resp.headers["location"] == "/food/cache/db-check#integrity"

    page = client.get("/food/cache/db-check").text
    assert 'id="deleted-recipes"' in page
    assert "Recipe ingredients naming a deleted recipe (1)" in page
    assert f'href="/recipe/{parent}/edit">Chili Bowl</a>' in page
    assert "A deleted recipe can be reconnected instead" in page   # the meal item
    assert "Show broken recipe references" not in client.get("/recipes").text


def test_meal_add_recipe_rename_merge_refresh_aa(client: TestClient, cached_food, db_conn) -> None:
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Chili", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )

    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-11"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    resp = client.post(
        f"/meal/{meal_id}/add-recipe",
        data={"recipe_id": recipe_id, "recipe_name": "Chili", "servings": 1, "mode": "recipe"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    items = db_conn.execute("SELECT * FROM meal_items WHERE meal_id = ?", (meal_id,)).fetchall()
    assert len(items) == 1
    assert items[0]["item_type"] == "recipe"

    resp = client.post(
        f"/meal/{meal_id}/rename", data={"name": "Renamed Dinner", "meal_date": "2026-07-11"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    meal = db_conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    assert meal["name"] == "Renamed Dinner"

    resp = client.post(f"/meal/{meal_id}/notes", data={"notes": "  Ate late.  "}, follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute("SELECT notes FROM meals WHERE id = ?", (meal_id,)).fetchone()["notes"] == "Ate late."
    assert "Ate late.</textarea>" in client.get(f"/meal/{meal_id}").text
    client.post(f"/meal/{meal_id}/notes", data={"notes": "   "}, follow_redirects=False)
    assert db_conn.execute("SELECT notes FROM meals WHERE id = ?", (meal_id,)).fetchone()["notes"] is None

    resp = client.post(f"/meal/{meal_id}/refresh-aa", follow_redirects=False)
    assert resp.status_code == 303

    second_meal_id = int(
        client.post("/meals/create", data={"name": "Leftovers", "meal_date": "2026-07-11"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    resp = client.post(
        f"/meal/{meal_id}/merge",
        data={"new_name": "Combined Meal", "merge_ids": [meal_id, second_meal_id]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    merged_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    merged_items = db_conn.execute("SELECT * FROM meal_items WHERE meal_id = ?", (merged_id,)).fetchall()
    assert len(merged_items) == 1


def test_meal_merge_carries_notes(client: TestClient, db_conn) -> None:
    def make(name, note):
        mid = int(client.post("/meals/create", data={"name": name, "meal_date": "2026-07-12"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
        client.post(f"/meal/{mid}/notes", data={"notes": note})
        return mid

    def merged_note(ids):
        resp = client.post(f"/meal/{ids[0]}/merge", data={"merge_ids": ids}, follow_redirects=False)
        mid = int(resp.headers["location"].rsplit("/", 1)[-1])
        return db_conn.execute("SELECT notes FROM meals WHERE id = ?", (mid,)).fetchone()["notes"]

    a, b, c, d = make("Breakfast", "Ate late."), make("Snack", ""), make("Lunch", "Too salty."), make("Tea", "Ate late.")
    assert merged_note([a, b]) == "Ate late."
    assert merged_note([a, d]) == "Ate late."
    assert merged_note([a, b, c, d]) == "Breakfast: Ate late.\n\nLunch: Too salty."
    assert merged_note([b, b]) is None


def test_food_use_analysis_shows_recipe_current_name_after_rename(client: TestClient) -> None:
    """Regression test: renaming a recipe used in a meal used to make it
    vanish from Food Use in Meals (it was keyed/labeled by the frozen name
    snapshot taken when added to the meal, not the recipe's stable id)."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Chili", "servings": 3}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add-recipe",
        data={"recipe_id": recipe_id, "recipe_name": "Chili", "servings": 1, "mode": "recipe"},
        follow_redirects=False,
    )

    resp = client.get("/analysis/food-use", params={"ranges_raw": "2026-07-01:2026-07-31"})
    assert "Chili" in resp.text

    client.post(
        f"/recipe/{recipe_id}/edit",
        data={"name": "Chili Verde", "description": "", "servings": 3},
        follow_redirects=False,
    )

    resp = client.get("/analysis/food-use", params={"ranges_raw": "2026-07-01:2026-07-31"})
    assert "Chili Verde" in resp.text
    assert "<strong>Chili</strong>" not in resp.text


def test_food_use_analysis_lists_nested_subrecipe_eaten_via_meal(client: TestClient, cached_food: dict) -> None:
    """A sub-recipe eaten only inside a logged recipe must get its own row on
    Food Use in Meals (it was once flattened away into its base foods), and
    its foods must be counted too."""
    sub_id = int(
        client.post("/recipe/new", data={"name": "House Dressing", "servings": 4}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{sub_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )
    outer_id = int(
        client.post("/recipe/new", data={"name": "Salad", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{outer_id}/ingredient/add-recipe",
        data={"ref_recipe_id": sub_id, "recipe_name": "House Dressing", "servings": 1},
        follow_redirects=False,
    )
    meal_id = int(
        client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add-recipe",
        data={"recipe_id": outer_id, "recipe_name": "Salad", "servings": 1, "mode": "recipe"},
        follow_redirects=False,
    )

    resp = client.get("/analysis/food-use", params={"ranges_raw": "2026-07-01:2026-07-31"})
    assert "<strong>Salad</strong>" in resp.text
    assert "<strong>House Dressing</strong>" in resp.text
    assert cached_food["name"] in resp.text


def test_food_use_whole_recipes_lists_only_logged_items(client: TestClient, cached_food: dict) -> None:
    """With Recipes: kept whole, Food and Recipe Use in Meals counts only what
    was logged on each meal: the recipe as itself, not its sub-recipe or
    foods. The choice survives the change panel's redirect back."""
    sub_id = int(
        client.post("/recipe/new", data={"name": "House Dressing", "servings": 4}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{sub_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )
    outer_id = int(
        client.post("/recipe/new", data={"name": "Salad", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{outer_id}/ingredient/add-recipe",
        data={"ref_recipe_id": sub_id, "recipe_name": "House Dressing", "servings": 1},
        follow_redirects=False,
    )
    meal_id = int(
        client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add-recipe",
        data={"recipe_id": outer_id, "recipe_name": "Salad", "servings": 1, "mode": "recipe"},
        follow_redirects=False,
    )

    resp = client.get("/analysis/food-use",
                      params={"ranges_raw": "2026-07-01:2026-07-31", "whole_recipes": "true"})
    assert "<strong>Salad</strong>" in resp.text
    assert "<strong>House Dressing</strong>" not in resp.text
    assert cached_food["name"] not in resp.text
    assert "recipes kept whole" in resp.text

    resp = client.post("/analysis/food-use/substitute",
                       data={"mode": "range", "ranges_raw": "2026-07-01:2026-07-31",
                             "whole_recipes": "true", "action": "remove", "old_code": "U1"},
                       follow_redirects=False)
    assert "whole_recipes=True" in resp.headers["location"]


def test_food_use_analysis_shows_codes_and_key(client: TestClient, cached_food: dict) -> None:
    """Food Use in Meals shows one Code column (U.../R...) in place of the
    old ID + Kind columns, with a key to the prefixes under the table."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Chili", "servings": 3}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add-recipe",
                data={"recipe_id": recipe_id, "recipe_name": "Chili", "servings": 1, "mode": "recipe"},
                follow_redirects=False)
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
                follow_redirects=False)

    html = client.get("/analysis/food-use", params={"ranges_raw": "2026-07-01:2026-07-31"}).text
    assert "<th>Code</th>" in html
    assert "<th>Kind</th>" not in html
    assert f' data-report-recipe="{recipe_id}">R{recipe_id}</span></td>' in html
    assert f">U{cached_food['fdcId']}</span></td>" in html
    assert "<strong>UD</strong> user-drafted food" in html


def test_user_edited_food_shows_edited_beside_code_but_not_in_form_value(
        client: TestClient, cached_food: dict, db_conn) -> None:
    """An edited USDA food keeps its code (U...) but gets "edited" beside it on
    Food Use in Meals; the Substitute box pre-filled with that food gets the
    bare code, since the mark there would not parse."""
    _db.mark_user_edited(db_conn, cached_food["fdcId"])
    db_conn.commit()
    meal_id = int(
        client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
                follow_redirects=False)

    html = client.get("/analysis/food-use", params={
        "ranges_raw": "2026-07-01:2026-07-31", "sub_kind": "food", "sub_id": cached_food["fdcId"]}).text
    code = f"U{cached_food['fdcId']}"
    assert f'{code} <span class="code-edited">edited</span></span>' in html
    assert "USDA FoodData Central food, user-edited" in html
    assert f'value="{code}"' in html


def test_duplicate_foods_page_shows_user_edited(client: TestClient, db_conn) -> None:
    for fid in (999101, 999102):
        _db.cache_food(db_conn, fdc_id=fid, name="Twin Food", data_type="SR Legacy", brand=None,
                       serving_size=100.0, serving_unit="g", nutrients={"calories": 100, "protein_g": 5})
    _db.update_food_portions(db_conn, 999101, [{"description": "1 cup", "gram_weight": 50.0}])
    db_conn.commit()
    html = client.get("/food/cache/duplicates").text
    assert "SR Legacy · user-edited" in html


def test_food_cache_shows_used_in_counts(client: TestClient, db_conn) -> None:
    """Each Food Cache row says how many recipes and meals use the food."""
    for fid, name in ((999121, "Raisin Used"), (999122, "Raisin Unused")):
        _db.cache_food(db_conn, fdc_id=fid, name=name, data_type="SR Legacy", brand=None,
                       serving_size=100.0, serving_unit="g", nutrients={"calories": 300})
    db_conn.commit()
    rid = int(client.post("/recipe/new", data={"name": "Bun", "servings": 2}, follow_redirects=False)
              .headers["location"].split("/recipe/")[1].split("/")[0])
    _db.recipe_add_ingredient(db_conn, rid, 999121, "Raisin Used", 30, "g")
    db_conn.commit()
    html = client.get("/food/cache", params={"q": "raisin"}).text
    assert "1 recipe,<br>0 meals" in html
    assert "not used" in html


def test_food_cache_and_pantry_other_nutrients_column(client: TestClient, db_conn) -> None:
    """The Other nutrients column reads complete or incomplete. Water and the
    amino acids DCP needs both count; a group marked not needed doesn't; a
    supplement isn't checked; a pantry entry with no food shows a dash."""
    full = {"calories": 884, "protein_g": 0, "carbs_g": 0, "fat_g": 100, "water_g": 0,
            "iron_mg": 0.1, "vitamin_e_mg": 14}
    foods = ((999141, "Otherq Complete", full),
             (999142, "Otherq Nowater", {k: v for k, v in full.items() if k != "water_g"}),
             (999143, "Otherq Noaa", {**full, "protein_g": 20}),
             (999144, "Otherq Ignored", {k: v for k, v in full.items() if k != "iron_mg"}),
             (999145, "Otherq Pill", {"vitamin_d_mcg": 25}))
    for fid, name, n in foods:
        _db.cache_food(db_conn, fdc_id=fid, name=name, data_type="SR Legacy", brand=None,
                       serving_size=100.0, serving_unit="g", nutrients=n)
    _db.set_food_data_ignore(db_conn, 999144, "minerals", True)
    _db.set_food_is_supplement(db_conn, 999145, True)
    db_conn.commit()

    def cell(html: str, name: str) -> str:
        row = html[html.index(name):]
        return row[:row.index("</tr>")]

    html = client.get("/food/cache", params={"q": "otherq"}).text
    assert "Other<br>nutrients" in html
    assert ">complete</span>" in cell(html, "Otherq Complete")
    assert "Missing: Water." in cell(html, "Otherq Nowater")
    assert "Missing: Amino acids (needed for DCP)." in cell(html, "Otherq Noaa")
    assert ">complete</span>" in cell(html, "Otherq Ignored")
    assert "complete" not in cell(html, "Otherq Pill")

    client.post("/pantry/add", data={"fdc_id": 999142, "food_name": "Otherq Nowater"}, follow_redirects=False)
    client.post("/pantry/add", data={"food_name": "Otherq Unlinked"}, follow_redirects=False)
    html = client.get("/pantry").text
    body = html[html.index('id="compare-pantry-form"'):]
    assert "Missing: Water." in cell(body, "Otherq Nowater")
    assert "complete" not in cell(body, "Otherq Unlinked")


def test_archived_page_lists_archived_foods_and_recipes_with_gaps(client: TestClient, db_conn) -> None:
    """Foods → 10 lists only archived foods (Food Cache columns) and archived
    recipes; a recipe is incomplete when an ingredient food is. Incomplete
    items used in logged meals come first and are counted in the summary."""
    full = {"calories": 884, "protein_g": 0, "carbs_g": 0, "fat_g": 100, "water_g": 0,
            "iron_mg": 0.1, "vitamin_e_mg": 14}
    nowater = {k: v for k, v in full.items() if k != "water_g"}
    for fid, name, n in ((999211, "Archq Aaa Complete", full), (999212, "Archq Zzz Nowater", nowater),
                         (999213, "Archq Active", full)):
        _db.cache_food(db_conn, fdc_id=fid, name=name, data_type="SR Legacy", brand=None,
                       serving_size=100.0, serving_unit="g", nutrients=n)
    _db.set_food_archived(db_conn, 999211, True)
    _db.set_food_archived(db_conn, 999212, True)
    meal_id = _db.meal_create(db_conn, "Lunch", "2026-10-01")
    _db.meal_add_food(db_conn, meal_id, 999212, "Archq Zzz Nowater", 50.0, "g")
    db_conn.commit()
    rids = {}
    for name, fid in (("Archq Aaa Stew", 999211), ("Archq Zzz Soup", 999212)):
        rids[name] = int(client.post("/recipe/new", data={"name": name, "servings": 2}, follow_redirects=False)
                         .headers["location"].split("/recipe/")[1].split("/")[0])
        _db.recipe_add_ingredient(db_conn, rids[name], fid, "x", 30, "g")
        _db.set_recipe_archived(db_conn, rids[name], True)
        db_conn.commit()
    _db.meal_add_recipe(db_conn, meal_id, rids["Archq Zzz Soup"], "Archq Zzz Soup", 1)
    db_conn.commit()

    html = client.get("/food/archived", params={"q": "archq", "sort": "problems"}).text
    foods = html[html.index('id="archived-foods"'):html.index('id="archived-recipes"')]
    recipes = html[html.index('id="archived-recipes"'):]
    assert "Archq Active" not in html
    # Incomplete and used sorts ahead of the alphabetically first complete one.
    assert foods.index("Archq Zzz Nowater") < foods.index("Archq Aaa Complete")
    assert "Missing: Water." in foods
    assert recipes.index("Archq Zzz Soup") < recipes.index("Archq Aaa Stew")
    soup = recipes[recipes.index("Archq Zzz Soup"):recipes.index("Archq Aaa Stew")]
    assert "incomplete (1)" in soup and "Archq Zzz Nowater</a>" in soup and ": Water</li>" in soup
    assert "1 meal" in soup
    assert ">complete</span>" in recipes[recipes.index("Archq Aaa Stew"):]
    assert "Archived foods: 2, 1 incomplete (1 used in logged meals)." in html
    assert "Archived recipes: 2, 1 with incomplete ingredients (1 used in logged meals)." in html
    assert 'href="/food/archived"' in client.get("/").text


def test_archived_page_restore_and_empty(client: TestClient, db_conn) -> None:
    """A food restored from Foods → 10 leaves the list; with nothing
    archived the page says so for both tables."""
    _db.cache_food(db_conn, fdc_id=999221, name="Archq Restoreme", data_type="SR Legacy", brand=None,
                   serving_size=100.0, serving_unit="g", nutrients={"calories": 10})
    _db.set_food_archived(db_conn, 999221, True)
    db_conn.commit()
    assert "Archq Restoreme" in client.get("/food/archived").text
    client.post("/food/cache/999221/archive", follow_redirects=False)
    html = client.get("/food/archived").text
    assert "Archq Restoreme" not in html
    assert "No archived foods." in html and "No archived recipes." in html


def test_food_cache_and_pantry_sort_by_used_in(client: TestClient, db_conn) -> None:
    """Sort "used" puts the most-used food first, on Food Cache and Pantry;
    Pantry shows the Used in counts too."""
    for fid, name in ((999131, "Aaa Sortfood"), (999132, "Zzz Sortfood")):
        _db.cache_food(db_conn, fdc_id=fid, name=name, data_type="SR Legacy", brand=None,
                       serving_size=100.0, serving_unit="g", nutrients={"calories": 300})
    db_conn.commit()
    rid = int(client.post("/recipe/new", data={"name": "Bun", "servings": 2}, follow_redirects=False)
              .headers["location"].split("/recipe/")[1].split("/")[0])
    _db.recipe_add_ingredient(db_conn, rid, 999132, "Zzz Sortfood", 30, "g")
    db_conn.commit()
    for fid, name in ((999131, "Aaa Sortfood"), (999132, "Zzz Sortfood")):
        client.post("/pantry/add", data={"fdc_id": fid, "food_name": name}, follow_redirects=False)

    html = client.get("/food/cache", params={"q": "sortfood", "sort": "used"}).text
    assert html.index("Zzz Sortfood") < html.index("Aaa Sortfood")
    html = client.get("/food/cache", params={"q": "sortfood", "sort": "name"}).text
    assert html.index("Aaa Sortfood") < html.index("Zzz Sortfood")

    html = client.get("/pantry", params={"sort": "used"}).text
    body = html[html.index('id="compare-pantry-form"'):]
    assert body.index("Zzz Sortfood") < body.index("Aaa Sortfood")
    assert "1 recipe,<br>0 meals" in body
    assert '<option value="used" selected>' in html
    # Remembered: the next plain visit keeps that sort.
    body = client.get("/pantry").text
    body = body[body.index('id="compare-pantry-form"'):]
    assert body.index("Zzz Sortfood") < body.index("Aaa Sortfood")
    body = client.get("/pantry", params={"sort": "name"}).text
    body = body[body.index('id="compare-pantry-form"'):]
    assert body.index("Aaa Sortfood") < body.index("Zzz Sortfood")


def test_duplicate_foods_page_delete_button(client: TestClient, db_conn) -> None:
    """Each unused copy gets a Delete button that comes back to the page; a
    copy still in use gets a disabled one (Keep another copy instead)."""
    for fid in (999111, 999112):
        _db.cache_food(db_conn, fdc_id=fid, name="Triplet Food", data_type="SR Legacy", brand=None,
                       serving_size=100.0, serving_unit="g", nutrients={"calories": 100})
    db_conn.commit()
    client.post("/pantry/add", data={"fdc_id": 999112, "food_name": "Triplet Food"}, follow_redirects=False)
    html = client.get("/food/cache/duplicates").text
    assert html.count('name="return_to" value="/food/cache/duplicates"') == 1
    assert "Keep another copy instead" in html
    r = client.post("/food/cache/delete", data={"fdc_id": 999111, "return_to": "/food/cache/duplicates"},
                    follow_redirects=False)
    assert r.headers["location"] == "/food/cache/duplicates?deleted=1"
    assert _db.get_cached_food(db_conn, 999111) is None
    assert "Food deleted." in client.get(r.headers["location"]).text


def test_food_use_analysis_links_food_and_recipe_names_to_analysis_pages(client: TestClient, cached_food: dict) -> None:
    """Regression test: Food Use in Meals used to list each food/recipe by
    plain name, with no way to jump to its own analysis page short of
    re-searching for it elsewhere."""
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Stew", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )
    client.post(
        f"/meal/{meal_id}/add-recipe",
        data={"recipe_id": recipe_id, "recipe_name": "Stew", "servings": 1, "mode": "recipe"},
        follow_redirects=False,
    )

    resp = client.get("/analysis/food-use", params={"ranges_raw": "2026-07-01:2026-07-31"})
    assert resp.status_code == 200
    assert f'href="/food/{cached_food["fdcId"]}"' in resp.text
    assert f'href="/recipe/{recipe_id}"' in resp.text


def test_food_use_recipes_page_lists_ingredient_usage(client: TestClient, cached_food: dict) -> None:
    recipe_id = int(
        client.post("/recipe/new", data={"name": "Chicken Bowl", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "200 g"},
        follow_redirects=False,
    )

    resp = client.get("/analysis/food-use-recipes")
    assert resp.status_code == 200
    assert cached_food["name"] in resp.text
    assert "Chicken Bowl" not in resp.text  # the container recipe itself isn't a row; its ingredients are


def test_food_use_recipes_name_filter(client: TestClient, cached_food: dict, second_cached_food: dict) -> None:
    """The name box narrows the table to rows whose name has every word typed;
    the substitute form carries it so a substitution returns to the same view."""
    rid = int(
        client.post("/recipe/new", data={"name": "Bowl", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    for f in (cached_food, second_cached_food):
        client.post(f"/recipe/{rid}/ingredient/add",
                    data={"fdc_id": f["fdcId"], "food_name": f["name"], "portion_str": "100 g"},
                    follow_redirects=False)
    resp = client.get("/analysis/food-use-recipes?name=second+FOOD")
    assert "Second Test Food" in resp.text
    assert f'href="/food/{cached_food["fdcId"]}"' not in resp.text
    assert "1 of 2 rows" in resp.text
    assert '<input type="hidden" name="name" value="second FOOD">' in resp.text
    resp = client.get("/analysis/food-use-recipes?name=zzz")
    assert "None of the 2 foods and recipes used in this selection" in resp.text


def test_food_use_meals_name_filter(client: TestClient, cached_food: dict, second_cached_food: dict) -> None:
    """Food Use in Meals' name box narrows the table to rows whose name has
    every word typed (or the one item with a typed code); the change form
    carries it, and a change returns to the same filtered view."""
    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    for f in (cached_food, second_cached_food):
        client.post(f"/meal/{meal_id}/add",
                    data={"fdc_id": f["fdcId"], "food_name": f["name"], "portion_str": "100 g"},
                    follow_redirects=False)
    base = "/analysis/food-use?ranges_raw=2026-07-01:2026-07-31"
    resp = client.get(base + "&name=second+FOOD")
    assert "Second Test Food" in resp.text
    assert f'href="/food/{cached_food["fdcId"]}"' not in resp.text
    assert "1 of 2 rows" in resp.text
    assert '<input type="hidden" name="name" value="second FOOD">' in resp.text
    assert "Clear name filter" in resp.text
    resp = client.get(base + f"&name=U{cached_food['fdcId']}")
    assert f'href="/food/{cached_food["fdcId"]}"' in resp.text
    assert "Second Test Food" not in resp.text
    resp = client.get(base + "&name=zzz")
    assert "None of the 2 foods and recipes eaten in the selected meals" in resp.text
    resp = client.post("/analysis/food-use/substitute",
                       data={"mode": "range", "ranges_raw": "2026-07-01:2026-07-31", "name": "second",
                             "action": "remove", "old_code": "R999999"},
                       follow_redirects=False)
    assert "name=second" in resp.headers["location"]


def test_food_use_meals_names_the_recipe_a_food_is_eaten_inside(client: TestClient, cached_food: dict) -> None:
    """Regression test: a food eaten inside a recipe looked unchanged after a
    replace on Food Use in Meals (which reaches only foods logged directly),
    with nothing on its row saying why. The row now names the recipe that
    holds it and links to Food Use in Recipes, set up to replace it there."""
    rid = int(
        client.post("/recipe/new", data={"name": "Cookies", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(f"/recipe/{rid}/ingredient/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
                follow_redirects=False)
    meal_id = int(
        client.post("/meals/create", data={"name": "Snack", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add-recipe",
                data={"recipe_id": rid, "recipe_name": "Cookies", "servings": 1, "mode": "recipe"},
                follow_redirects=False)
    text = client.get(f"/analysis/food-use?ranges_raw=2026-07-01:2026-07-31&name=U{cached_food['fdcId']}").text
    assert "Eaten only inside" in text
    assert f'<a href="/recipe/{rid}">Cookies</a>' in text
    assert f"recipe_ids={rid}&amp;name=U{cached_food['fdcId']}&amp;sub_kind=food&amp;sub_id={cached_food['fdcId']}" in text
    # Logged directly as well: the note says "Also", and the recipe's own row has none.
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "50 g"},
                follow_redirects=False)
    text = client.get("/analysis/food-use?ranges_raw=2026-07-01:2026-07-31").text
    assert "Also eaten inside" in text
    assert text.count("js-inside-recipes") == 1


def test_food_page_offers_amino_acids_not_needed(client: TestClient, cached_food: dict, db_conn) -> None:
    """A food with no amino acid data can be marked "not needed" from its own
    page -- a food under 1 g of protein never reaches a meal's Missing Amino
    Acid Profiles list, where the other button is."""
    import json
    fid = cached_food["fdcId"]
    row = db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = ?", (fid,)).fetchone()
    nutrients = {k: v for k, v in json.loads(row[0]).items() if not k.startswith("aa_")}
    db_conn.execute("UPDATE foods SET nutrients_json = ? WHERE fdc_id = ?", (json.dumps(nutrients), fid))
    db_conn.commit()
    assert 'id="aa-not-needed"' in client.get(f"/food/{fid}").text
    resp = client.post(f"/food/{fid}/data-ignore", data={"group": "aa"}, follow_redirects=False)
    assert resp.headers["location"] == f"/food/{fid}"
    text = client.get(f"/food/{fid}").text
    assert 'id="aa-not-needed"' not in text
    assert 'id="not-needed-note"' in text
    # Protein Quality says it was marked not needed (with Undo), instead of
    # the steps for filling in the missing amino acids.
    assert "No amino acid data for this food." not in text
    assert "You marked amino acids not needed for this food, so it has no protein quality analysis" in text


def test_food_page_and_printout_show_its_notes_and_prep_context(client: TestClient, cached_food, db_conn) -> None:
    fid = cached_food["fdcId"]
    db_conn.execute("UPDATE foods SET notes = ? WHERE fdc_id = ?", ("Corrected from the package label", fid))
    db_conn.execute("INSERT INTO food_annotations (fdc_id, prep_context) VALUES (?, ?)", (fid, "soaked overnight"))
    db_conn.commit()
    for path in (f"/food/{fid}", f"/food/{fid}/print"):
        text = client.get(path).text
        assert "Corrected from the package label" in text, path
        assert "soaked overnight" in text, path
    assert 'id="sec-food-notes"' in client.get(f"/food/{fid}").text


def test_food_page_without_notes_offers_to_add_them(client: TestClient, cached_food) -> None:
    """With no notes, the Notes section is just a folded "Add your own
    notes" box (so a note can be added to any food), and the printout has
    no Notes heading."""
    fid = cached_food["fdcId"]
    page = client.get(f"/food/{fid}").text
    notes = page.split('id="sec-food-notes"')[1].split("</section>")[0]
    assert "Add your own notes on this food" in notes and "<details class=\"mb-2\">" in notes
    assert "From the food&rsquo;s source" not in notes and "Prep context" not in notes
    assert "<h2>Notes</h2>" not in client.get(f"/food/{fid}/print").text


def test_recipe_portion_analysis_shows_recipe_notes(client: TestClient, cached_food, db_conn) -> None:
    rid = _make_recipe(client, "Noted Stew", 2, cached_food["fdcId"], cached_food["name"], "100 g")
    db_conn.execute("UPDATE recipes SET notes = ? WHERE id = ?", ("Adapted from Grandma's card", rid))
    db_conn.commit()
    text = client.post("/food/analyze-recipe-portion", data={"recipe_id": rid, "servings": "1"}).text
    assert "Adapted from Grandma&#39;s card" in text


def test_food_use_recipes_shows_subrecipe_as_its_own_row(client: TestClient, cached_food: dict) -> None:
    """A sub-recipe used as an ingredient of another recipe should appear as
    its own row (like a directly-added recipe does on Food Use in Meals), not
    just get silently flattened into its base ingredients."""
    sub_id = int(
        client.post("/recipe/new", data={"name": "House Dressing", "servings": 4}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{sub_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )
    outer_id = int(
        client.post("/recipe/new", data={"name": "Salad", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{outer_id}/ingredient/add-recipe",
        data={"ref_recipe_id": sub_id, "recipe_name": "House Dressing", "servings": 1},
        follow_redirects=False,
    )

    resp = client.get("/analysis/food-use-recipes")
    assert "House Dressing" in resp.text
    assert cached_food["name"] in resp.text


def test_add_subrecipe_ingredient_by_grams(client: TestClient, db_conn) -> None:
    """A sub-recipe can be added to a recipe by grams: the amount is converted
    to servings through the sub-recipe's serving weight (here 400 g total over
    4 servings = 100 g/serving, entered in kg to exercise unit conversion).
    With no known serving weight, a grams entry is refused, not guessed."""
    def _new(name, servings, **extra):
        return int(
            client.post("/recipe/new", data={"name": name, "servings": servings, **extra},
                        follow_redirects=False)
            .headers["location"].split("/recipe/")[1].split("/")[0]
        )
    sub_id = _new("Peanut Sauce", 4, total_weight="0.4", total_weight_unit="kg")
    bare_id = _new("Mystery Sauce", 2)
    outer_id = _new("Noodle Bowl", 1)

    resp = client.get(f"/recipe/{outer_id}/edit?q=sauce")
    assert 'name="amount"' in resp.text
    assert "or a weight: a bare number = grams, oz, lb" in resp.text  # Peanut Sauce has a serving weight

    client.post(f"/recipe/{outer_id}/ingredient/add-recipe",
                data={"ref_recipe_id": sub_id, "servings": 150, "amount_unit": "g"},
                follow_redirects=False)
    resp = client.post(f"/recipe/{outer_id}/ingredient/add-recipe",
                       data={"ref_recipe_id": bare_id, "servings": 50, "amount_unit": "g"},
                       follow_redirects=False)
    assert "error=" in resp.headers["location"]

    ings = _db.recipe_get_ingredients(db_conn, outer_id)
    assert len(ings) == 1
    assert ings[0]["ref_recipe_id"] == sub_id
    assert ings[0]["amount"] == pytest.approx(1.5)
    assert ings[0]["unit"] == "1.5 servings"


def test_substitute_food_in_meals(client: TestClient, cached_food: dict, db_conn) -> None:
    """Replacing a food across the currently-selected meals updates the
    meal_items rows in place (by ID, not by re-adding), including relabeling
    them with the replacement food's current name."""
    _db.cache_food(
        db_conn, fdc_id=999001, name="Natural Peanut Butter", data_type="Foundation",
        brand=None, serving_size=100.0, serving_unit="g", nutrients={"calories": 588, "protein_g": 25},
    )
    db_conn.commit()

    meal_id = int(
        client.post("/meals/create", data={"name": "Breakfast", "meal_date": "2026-07-20"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
        follow_redirects=False,
    )

    resp = client.post(
        "/analysis/food-use/substitute",
        data={
            "mode": "range", "ranges_raw": "2026-07-01:2026-07-31",
            "old_code": f"U{cached_food['fdcId']}",
            "new_code": "U999001",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "substituted=1" in resp.headers["location"]

    item = db_conn.execute("SELECT * FROM meal_items WHERE meal_id = ?", (meal_id,)).fetchone()
    assert item["fdc_id"] == 999001
    assert item["food_name"] == "Natural Peanut Butter"
    assert item["amount"] == 150  # amount/unit carry over unchanged


def _food_use_two_meals(client, cached_food) -> tuple[int, int]:
    """Two July meals, each with cached_food logged at 150 g."""
    ids = []
    for name in ("Breakfast", "Lunch"):
        meal_id = int(client.post("/meals/create", data={"name": name, "meal_date": "2026-07-20"},
                                  follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
        client.post(f"/meal/{meal_id}/add",
                    data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                    follow_redirects=False)
        ids.append(meal_id)
    return ids[0], ids[1]


def test_food_use_remove_from_selected_meals(client: TestClient, cached_food: dict, db_conn) -> None:
    """Remove deletes the food's direct lines from the selected meals only."""
    m1, m2 = _food_use_two_meals(client, cached_food)
    resp = client.post("/analysis/food-use/substitute",
                       data={"mode": "ids", "meal_ids": str(m1), "action": "remove",
                             "old_code": f"U{cached_food['fdcId']}"},
                       follow_redirects=False)
    assert "removed=1" in resp.headers["location"]
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id=?", (m1,)).fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id=?", (m2,)).fetchone()[0] == 1
    assert "Removed “" in client.get(resp.headers["location"]).text


def test_food_use_change_limited_to_picked_dates(client: TestClient, cached_food: dict, db_conn) -> None:
    """The table's "pick dates" list sends only_meals: a change then reaches
    just those meals, never ones outside the on-screen selection."""
    ids = []
    for day in ("2026-07-20", "2026-07-21"):
        mid = int(client.post("/meals/create", data={"name": "Lunch", "meal_date": day},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
        client.post(f"/meal/{mid}/add",
                    data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                    follow_redirects=False)
        ids.append(mid)
    page = client.get("/analysis/food-use", params={"mode": "range", "ranges_raw": "2026-07-01:2026-07-31"}).text
    assert "pick dates" in page
    assert f'data-date="2026-07-21" data-meals="{ids[1]}"' in page

    sel = {"mode": "range", "ranges_raw": "2026-07-01:2026-07-31", "action": "remove",
           "old_code": f"U{cached_food['fdcId']}"}
    resp = client.post("/analysis/food-use/substitute", data={**sel, "only_meals": str(ids[1])},
                       follow_redirects=False)
    assert "removed=1" in resp.headers["location"]
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id=?", (ids[0],)).fetchone()[0] == 1
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id=?", (ids[1],)).fetchone()[0] == 0

    outside = client.post("/analysis/food-use/substitute",
                          data={**sel, "ranges_raw": "2026-07-20", "only_meals": str(ids[1])},
                          follow_redirects=False)
    assert "error=" in outside.headers["location"]
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id=?", (ids[0],)).fetchone()[0] == 1


def test_food_use_protein_filter_says_what_it_hides(client: TestClient, cached_food: dict, db_conn) -> None:
    """With "Only protein-containing foods" ticked, the page counts the
    no-protein items it left out and links to the unfiltered view."""
    _db.cache_food(db_conn, fdc_id=999005, name="Tap Water", data_type="Foundation",
                   brand=None, serving_size=100.0, serving_unit="g", nutrients={"water_g": 100})
    db_conn.commit()
    m1, _m2 = _food_use_two_meals(client, cached_food)
    client.post(f"/meal/{m1}/add", data={"fdc_id": 999005, "food_name": "Tap Water", "portion_str": "250 g"},
                follow_redirects=False)
    sel = {"mode": "range", "ranges_raw": "2026-07-01:2026-07-31"}
    page = client.get("/analysis/food-use", params={**sel, "protein_only": "true"}).text
    assert "1 food(s) and recipe(s) with no protein are hidden" in page
    assert "Tap Water" not in page
    page = client.get("/analysis/food-use", params=sel).text
    assert "Tap Water" in page and "hidden-no-protein" not in page


def test_food_use_changes_refresh_stored_meal_totals(client: TestClient, cached_food: dict, db_conn) -> None:
    """Bulk add, replace and remove on Food Use in Meals flag each changed
    meal stale, so its stored nutrient snapshot (Recent Days, trends) is
    recomputed: an added item once stayed out of the stored day total."""
    import json as _json
    _db.cache_food(db_conn, fdc_id=999006, name="Tap Water fu", data_type="Foundation",
                   brand=None, serving_size=100.0, serving_unit="g", nutrients={"water_g": 100})
    db_conn.commit()
    m1, m2 = _food_use_two_meals(client, cached_food)
    client.get(f"/meal/{m1}")          # stores m1's snapshot

    def stored_water() -> float:
        client.get("/summary")         # any page load recomputes stale meals
        snap = db_conn.execute("SELECT nutrients_snapshot_json FROM meals WHERE id=?", (m1,)).fetchone()[0]
        return _json.loads(snap or "{}").get("water_g", 0.0)

    before = stored_water()
    sel = {"mode": "ids", "meal_ids": str(m1)}
    client.post("/analysis/food-use/substitute",
                data={**sel, "action": "add", "new_code": "U999006", "amount": "250 g"}, follow_redirects=False)
    assert stored_water() == pytest.approx(before + 250)
    client.post("/analysis/food-use/substitute",
                data={**sel, "action": "remove", "old_code": "U999006"}, follow_redirects=False)
    assert stored_water() == pytest.approx(before)
    client.post("/analysis/food-use/substitute",
                data={**sel, "old_code": f"U{cached_food['fdcId']}", "new_code": "U999006"}, follow_redirects=False)
    assert stored_water() == pytest.approx(150)   # the 150 g line is now all water


def test_food_use_add_to_every_selected_meal(client: TestClient, cached_food: dict, db_conn) -> None:
    """Add puts a food (at a typed amount) or a recipe (in servings) into
    every selected meal; a bad amount or nothing selected is refused."""
    _db.cache_food(db_conn, fdc_id=999004, name="Nutritional Yeast", data_type="Foundation",
                   brand=None, serving_size=100.0, serving_unit="g", nutrients={"calories": 400, "protein_g": 50})
    db_conn.commit()
    m1, m2 = _food_use_two_meals(client, cached_food)
    sel = {"mode": "range", "ranges_raw": "2026-07-01:2026-07-31", "action": "add"}
    resp = client.post("/analysis/food-use/substitute",
                       data={**sel, "new_code": "U999004", "amount": "10 g"}, follow_redirects=False)
    assert "added=2" in resp.headers["location"]
    rows = db_conn.execute("SELECT meal_id, amount FROM meal_items WHERE fdc_id=999004 ORDER BY meal_id").fetchall()
    assert [(r["meal_id"], r["amount"]) for r in rows] == [(m1, 10), (m2, 10)]

    rid = int(client.post("/recipe/new", data={"name": "Toast", "servings": "2"}, follow_redirects=False)
              .headers["location"].split("/recipe/")[1].split("/")[0])
    resp = client.post("/analysis/food-use/substitute",
                       data={**sel, "new_code": f"R{rid}", "amount": "1 1/2 servings"}, follow_redirects=False)
    assert "added=2" in resp.headers["location"]
    rows = db_conn.execute("SELECT amount, unit FROM meal_items WHERE recipe_id=?", (rid,)).fetchall()
    assert [(r["amount"], r["unit"]) for r in rows] == [(1.5, "1.5 servings")] * 2

    bad = client.post("/analysis/food-use/substitute",
                      data={**sel, "new_code": "U999004", "amount": "lots"}, follow_redirects=False)
    assert "error=" in bad.headers["location"]
    none = client.post("/analysis/food-use/substitute",
                       data={**sel, "ranges_raw": "2020-01-01", "new_code": "U999004", "amount": "10 g"},
                       follow_redirects=False)
    assert "error=" in none.headers["location"]
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE fdc_id=999004").fetchone()[0] == 2


def test_food_use_replace_column_and_replacement_search(client: TestClient, cached_food: dict, db_conn) -> None:
    """Food Use in Meals offers a Replace tick-box only on items logged
    straight onto a meal (an ingredient eaten only inside a recipe can't be
    substituted there), and the replacement type-ahead finds cached foods and
    recipes by name, returning the codes the substitute form takes."""
    _db.cache_food(
        db_conn, fdc_id=999003, name="Natural Peanut Butter", data_type="Foundation",
        brand=None, serving_size=100.0, serving_unit="g", nutrients={"calories": 588, "protein_g": 25},
    )
    db_conn.commit()
    rid = int(
        client.post("/recipe/new", data={"name": "Peanut Toast", "servings": "1"}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(f"/recipe/{rid}/ingredient/add",
                data={"fdc_id": 999003, "food_name": "Natural Peanut Butter", "portion_str": "30 g"},
                follow_redirects=False)
    meal_id = int(
        client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-20"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.post(f"/meal/{meal_id}/add-recipe", data={"recipe_id": rid, "servings": "1"}, follow_redirects=False)

    page = client.get("/analysis/food-use?mode=range&ranges_raw=2026-07-01:2026-07-31").text
    assert f'class="form-check-input js-replace-pick" type="checkbox" value="U{cached_food["fdcId"]}"' in page
    assert f'value="R{rid}"' in page
    assert 'js-replace-pick" type="checkbox" value="U999003"' not in page  # only eaten inside the recipe
    # ...but it can still be the replacement, like everything with a code
    assert 'js-replace-with" type="checkbox" value="U999003"' in page

    hits = client.get("/analysis/food-use/replacement-search?q=peanut").json()["results"]
    codes = [h["code"] for h in hits]
    assert "U999003" in codes and f"R{rid}" in codes
    assert client.get("/analysis/food-use/replacement-search?q=p").json()["results"] == []


def test_food_use_replace_with_column_fills_the_replacement(client: TestClient, cached_food: dict) -> None:
    """Both Food Use pages have a Replace with column: a tick-box per row that
    fills Replacement (code), as the Replace column fills Replace this (code).
    After an error the code typed there comes back, with its row ticked."""
    meal_id = int(
        client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-20"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    code = f'U{cached_food["fdcId"]}'
    base = "/analysis/food-use?mode=range&ranges_raw=2026-07-01:2026-07-31"
    page = client.get(base).text
    assert 'js-with-label">Replace<br>with' in page
    assert f'js-replace-with" type="checkbox" value="{code}"' in page
    assert "tickWith(item.code)" in page            # the name search ticks the row too
    assert f'value="{code}" data-name="{cached_food["name"]}"\n           aria-label="Use' in page
    ticked = client.get(base + f"&error=Nothing+changed&new_code={code}").text
    assert f'value="{code}" data-name="{cached_food["name"]}"\n           aria-label="Use {cached_food["name"]} as the replacement" checked' in ticked

    rid = int(client.post("/recipe/new", data={"name": "Bowl", "servings": "1"}, follow_redirects=False)
              .headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(f"/recipe/{rid}/ingredient/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
                follow_redirects=False)
    page = client.get(f"/analysis/food-use-recipes?mode=ids&recipe_ids={rid}").text
    assert f'js-replace-with" type="checkbox" value="{code}"' in page


def test_food_use_recipes_replace_column(client: TestClient, cached_food: dict, db_conn) -> None:
    """Food Use in Recipes offers Replace only on ingredients listed straight
    in a selected recipe: a sub-recipe's own ingredient gets a dash when the
    sub-recipe isn't itself selected, and a tick-box once it is."""
    _db.cache_food(
        db_conn, fdc_id=999004, name="Natural Peanut Butter", data_type="Foundation",
        brand=None, serving_size=100.0, serving_unit="g", nutrients={"calories": 588, "protein_g": 25},
    )
    db_conn.commit()

    def _new(name):
        return int(client.post("/recipe/new", data={"name": name, "servings": "1"}, follow_redirects=False)
                   .headers["location"].split("/recipe/")[1].split("/")[0])
    inner, outer = _new("Peanut Sauce"), _new("Noodle Bowl")
    client.post(f"/recipe/{inner}/ingredient/add",
                data={"fdc_id": 999004, "food_name": "Natural Peanut Butter", "portion_str": "30 g"},
                follow_redirects=False)
    client.post(f"/recipe/{outer}/ingredient/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
                follow_redirects=False)
    client.post(f"/recipe/{outer}/ingredient/add-recipe", data={"ref_recipe_id": inner, "servings": 1},
                follow_redirects=False)

    page = client.get(f"/analysis/food-use-recipes?mode=ids&recipe_ids={outer}").text
    assert 'id="replacement-search"' in page
    assert f'js-replace-pick" type="checkbox" value="U{cached_food["fdcId"]}"' in page
    assert f'js-replace-pick" type="checkbox" value="R{inner}"' in page
    assert 'js-replace-pick" type="checkbox" value="U999004"' not in page
    assert 'js-replace-with" type="checkbox" value="U999004"' in page

    page = client.get(f"/analysis/food-use-recipes?mode=ids&recipe_ids={outer},{inner}").text
    assert 'js-replace-pick" type="checkbox" value="U999004"' in page


def test_substitute_recipe_ingredient_recomputes_dcp(client: TestClient, cached_food: dict, db_conn) -> None:
    """Replacing an ingredient's underlying food across the selected recipes
    updates recipe_ingredients in place and recomputes the recipe's DCP —
    the same recompute that runs after any manual ingredient edit."""
    _db.cache_food(
        db_conn, fdc_id=999002, name="Chicken Thigh, raw", data_type="Foundation",
        brand=None, serving_size=100.0, serving_unit="g", nutrients=SAMPLE_NUTRIENTS,
    )
    db_conn.commit()

    recipe_id = int(
        client.post("/recipe/new", data={"name": "Dinner Bowl", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(
        f"/recipe/{recipe_id}/ingredient/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "300 g"},
        follow_redirects=False,
    )
    before = db_conn.execute("SELECT dcp_g FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert before["dcp_g"] is not None

    resp = client.post(
        "/analysis/food-use-recipes/substitute",
        data={
            "mode": "ids", "recipe_ids": str(recipe_id),
            "old_code": f"U{cached_food['fdcId']}",
            "new_code": "U999002",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "substituted=1" in resp.headers["location"]

    ing = db_conn.execute("SELECT * FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,)).fetchone()
    assert ing["fdc_id"] == 999002
    assert ing["food_name"] == "Chicken Thigh, raw"
    assert ing["amount"] == 300
    after = db_conn.execute("SELECT dcp_g FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    assert after["dcp_g"] is not None


def test_substitute_rejects_unknown_replacement(client: TestClient, cached_food: dict) -> None:
    meal_id = int(
        client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-20"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(
        f"/meal/{meal_id}/add",
        data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
        follow_redirects=False,
    )
    resp = client.post(
        "/analysis/food-use/substitute",
        data={
            "mode": "range", "ranges_raw": "2026-07-01:2026-07-31",
            "old_code": f"U{cached_food['fdcId']}",
            "new_code": "U424242",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]


def test_food_use_meals_change_always_says_what_happened(client: TestClient, cached_food: dict, db_conn) -> None:
    """A replace on Food Use in Meals whose "Replace this" code wasn't in the
    selected meals used to change nothing and say nothing. Every outcome now
    names what was (or wasn't) changed, lands on the panel, and an error puts
    the typed codes back so a typo can be corrected."""
    import html
    import urllib.parse
    _db.cache_food(db_conn, fdc_id=999003, name="Barley, pearled", data_type="Foundation",
                   brand=None, serving_size=100.0, serving_unit="g", nutrients=SAMPLE_NUTRIENTS)
    _db.cache_food(db_conn, fdc_id=999005, name="Rye, whole", data_type="Foundation",
                   brand=None, serving_size=100.0, serving_unit="g", nutrients=SAMPLE_NUTRIENTS)
    db_conn.commit()
    meal_id = int(client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-20"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add", data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                                              "portion_str": "100 g"}, follow_redirects=False)
    sel = {"mode": "range", "ranges_raw": "2026-07-01:2026-07-31"}

    # Wrong "Replace this" code: a real food, but not in these meals.
    resp = client.post("/analysis/food-use/substitute",
                       data={**sel, "old_code": "U999005", "new_code": "U999003"}, follow_redirects=False)
    loc = resp.headers["location"]
    assert loc.endswith("#substitute-panel")
    page = html.unescape(client.get(loc).text)
    assert "alert-danger" in page and "Nothing was replaced" in page
    assert "Rye, whole" in page and "isn't logged directly in any of the selected meals" in page
    assert 'id="old_code"' in page and 'value="U999005"' in page and 'value="U999003"' in page

    # Wrong replacement code.
    page = client.get(client.post("/analysis/food-use/substitute",
                                  data={**sel, "old_code": f"U{cached_food['fdcId']}", "new_code": "U4242"},
                                  follow_redirects=False).headers["location"]).text
    page = html.unescape(page)
    assert "Nothing was replaced: the replacement code U4242" in page

    # A replace that happened names both items and the meals.
    loc = client.post("/analysis/food-use/substitute",
                      data={**sel, "old_code": f"U{cached_food['fdcId']}", "new_code": "U999003"},
                      follow_redirects=False).headers["location"]
    assert "substituted=1" in loc
    page = html.unescape(client.get(loc).text)
    assert "alert-success" in page
    assert (f"Replaced “{cached_food['name']}” (U{cached_food['fdcId']}) with “Barley, pearled” (U999003) in 1 meal."
            in urllib.parse.unquote(page))


def test_food_use_recipes_change_always_says_what_happened(client: TestClient, cached_food: dict, db_conn) -> None:
    """Food Use in Recipes: a replace that reaches no recipe says so (it used
    to say nothing, and its panel stayed closed), and one that happens names
    both items."""
    import html
    _db.cache_food(db_conn, fdc_id=999003, name="Barley, pearled", data_type="Foundation",
                   brand=None, serving_size=100.0, serving_unit="g", nutrients=SAMPLE_NUTRIENTS)
    db_conn.commit()
    rid = int(client.post("/recipe/new", data={"name": "Bowl", "servings": 1}, follow_redirects=False)
              .headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(f"/recipe/{rid}/ingredient/add", data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                                                       "portion_str": "100 g"}, follow_redirects=False)
    sel = {"mode": "ids", "recipe_ids": str(rid)}
    page = client.get(client.post("/analysis/food-use-recipes/substitute",
                                  data={**sel, "old_code": "U999003", "new_code": f"U{cached_food['fdcId']}"},
                                  follow_redirects=False).headers["location"]).text
    page = html.unescape(page)
    assert 'id="substitute-panel" open' in page
    assert "Nothing was replaced" in page and "isn't an ingredient of any of the selected recipes" in page
    page = client.get(client.post("/analysis/food-use-recipes/substitute",
                                  data={**sel, "old_code": f"U{cached_food['fdcId']}", "new_code": "U999003"},
                                  follow_redirects=False).headers["location"]).text
    page = html.unescape(page)
    assert "alert-success" in page and "with “Barley, pearled” (U999003) in 1 recipe." in page


def test_food_annotate_edit_skip_forever(client: TestClient, cached_food, db_conn) -> None:
    resp = client.post(
        f"/food/annotate/{cached_food['fdcId']}",
        data={"gi_estimate": "55", "diaas_estimate": "0.9"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    ann = db_conn.execute(
        "SELECT * FROM food_annotations WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone()
    assert ann["gi_estimate"] == 55.0
    assert ann["diaas_estimate"] == 0.9

    resp = client.post(f"/food/annotate/{cached_food['fdcId']}/skip-forever", follow_redirects=False)
    assert resp.status_code == 303
    ann = db_conn.execute(
        "SELECT * FROM food_annotations WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone()
    assert ann["gi_no_prompt"] == 1


def test_food_annotate_page_prefills_saved_gi(client: TestClient, cached_food) -> None:
    """Revisiting a food's Annotate page is how you change a GI you already
    entered, so the form must come back carrying the stored value rather than
    blank — a blank box here reads as "no GI was ever saved"."""
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "55"}, follow_redirects=False)

    resp = client.get(f"/food/annotate/{fdc_id}")
    assert resp.status_code == 200
    gi_input = next(l for l in resp.text.splitlines() if 'id="gi_estimate"' in l or 'name="gi_estimate"' in l)
    assert 'value="55.0"' in resp.text, gi_input


def test_annotate_page_warns_raw_versus_cooked_gi(client: TestClient, cached_food, db_conn) -> None:
    """The GI lookup lists raw and cooked forms side by side, and their GIs can
    differ fourfold (raw flour ~20, bread 70-90), so the warning is always shown
    beside the GI box -- and says more when the food's own name is raw/dry/flour."""
    fdc_id = cached_food["fdcId"]
    db_conn.execute("UPDATE foods SET name = ? WHERE fdc_id = ?", ("Lentils, boiled", fdc_id))
    db_conn.commit()
    text = client.get(f"/food/annotate/{fdc_id}").text
    assert 'id="gi-raw-cooked-warning"' in text
    assert "This food&rsquo;s name says it is raw" not in text

    db_conn.execute("UPDATE foods SET name = ? WHERE fdc_id = ?", ("Wheat flour, whole-grain", fdc_id))
    db_conn.commit()
    text = client.get(f"/food/annotate/{fdc_id}").text
    assert "This food&rsquo;s name says it is raw" in text


def test_gi_source_is_saved_and_shown_on_the_food_page(client: TestClient, cached_food) -> None:
    """A GI picked off the reference table is only as good as the row behind it,
    so the row is stored with it and shown wherever the value is -- the Annotate
    form and the food's own page."""
    fdc_id = cached_food["fdcId"]
    source = ('Foster-Powell 2008 reference table, Table A2 (impaired): '
              '"Beans, dried, boiled, type NS (Italy)16" - ref Bread, 2h 76')
    client.post(f"/food/annotate/{fdc_id}",
                data={"gi_estimate": "20", "gi_source": source},
                follow_redirects=False)

    annotate = client.get(f"/food/annotate/{fdc_id}")
    assert "Table A2 (impaired)" in annotate.text
    assert "ref Bread, 2h 76" in annotate.text

    detail = client.get(f"/food/{fdc_id}")
    assert "GI 20" in detail.text
    assert "Value taken from:" in detail.text
    assert "ref Bread, 2h 76" in detail.text


def test_gi_columns_carry_the_source_as_a_tooltip(client: TestClient, cached_food, db_conn) -> None:
    """A GI column is one rounded number wide, which says nothing about where the
    figure came from — so every listing that has the column hangs the provenance
    off it as a tooltip rather than leaving the number unexplained."""
    fdc_id = cached_food["fdcId"]
    source = "Foster-Powell 2008 reference table, Table A1 (normal): x - ref Glucose, 2h 23"
    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "20", "gi_source": source},
                follow_redirects=False)
    name = cached_food["name"]
    _db.pantry_add(db_conn, name, fdc_id)
    db_conn.commit()

    for path in ("/food/cache", "/food/annotate", "/pantry",
                 f"/food/search?query={name}", f"/food/search-api-results?query={name}",
                 f"/food/analyze-portion-api-results?query={name}"):
        assert "taken from: Foster-Powell" in client.get(path).text, path


def test_hand_typed_gi_drops_a_stale_source(client: TestClient, cached_food, db_conn) -> None:
    """Typing your own GI over a looked-up one must not leave the old citation
    behind it: the food's page would then credit a reference-table row for a
    number that did not come from it."""
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/annotate/{fdc_id}",
                data={"gi_estimate": "20", "gi_source": "Foster-Powell 2008, Table A1 (normal): x"},
                follow_redirects=False)
    # The page's JS clears the hidden field on a hand edit, so it posts empty.
    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "35", "gi_source": ""},
                follow_redirects=False)

    row = db_conn.execute("SELECT * FROM food_annotations WHERE fdc_id = ?", (fdc_id,)).fetchone()
    assert row["gi_estimate"] == 35.0
    assert row["gi_source"] is None

    detail = client.get(f"/food/{fdc_id}")
    assert "GI 35" in detail.text
    assert "Value taken from:" not in detail.text


def test_clearing_gi_clears_its_source(client: TestClient, cached_food, db_conn) -> None:
    """A source line describes a value, so it cannot outlive one -- even if the
    form still posts the old text alongside an emptied GI box."""
    fdc_id = cached_food["fdcId"]
    source = "Foster-Powell 2008 reference table, Table A1 (normal): x"
    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "20", "gi_source": source},
                follow_redirects=False)
    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "", "gi_source": source},
                follow_redirects=False)

    row = db_conn.execute("SELECT * FROM food_annotations WHERE fdc_id = ?", (fdc_id,)).fetchone()
    assert row["gi_estimate"] is None
    assert row["gi_source"] is None


def test_annotation_prompt_stops_once_the_form_is_saved(client: TestClient, cached_food) -> None:
    """The add-to-pantry/meal flow detours through Annotate until the user has
    saved that form once, settling the food either way. Saving a GI alone is
    enough even though DIAAS is still blank: the detour is all-or-nothing
    across both estimates, so before this a food the user had deliberately
    dealt with kept interrupting on every add, landing them on a page that
    looked exactly like the GI prompt they had just dismissed. The page still
    reports DIAAS as outstanding — settled is not the same as answered."""
    fdc_id = cached_food["fdcId"]
    assert backend._annotation_prompt_needed(fdc_id) is True

    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "55"}, follow_redirects=False)
    assert backend._annotation_prompt_needed(fdc_id) is False
    with _db.get_db() as conn:
        assert backend._missing_annotations(_db.get_food_annotation(conn, fdc_id)) == ["DIAAS"]

    client.post(
        f"/food/annotate/{fdc_id}",
        data={"gi_estimate": "55", "diaas_estimate": "0.9"},
        follow_redirects=False,
    )
    assert backend._annotation_prompt_needed(fdc_id) is False


def test_annotation_prompt_survives_skip_for_now(client: TestClient, cached_food) -> None:
    """"Skip for now" saves nothing, so the food stays unsettled and is asked
    about again next time — the whole point of it sitting beside Save."""
    fdc_id = cached_food["fdcId"]
    assert backend._annotation_prompt_needed(fdc_id) is True
    client.get(f"/food/annotate/{fdc_id}?next=/pantry")
    assert backend._annotation_prompt_needed(fdc_id) is True


def test_annotation_page_names_which_estimate_it_wants(client: TestClient, cached_food) -> None:
    """When only one of the two estimates is outstanding, the prompt says which
    — the form shows both fields either way, so without this a DIAAS prompt is
    indistinguishable from the GI prompt the user just dealt with."""
    fdc_id = cached_food["fdcId"]
    with _db.get_db() as conn:
        _db.set_food_annotation(conn, fdc_id, gi_estimate=55.0, gi_no_prompt=False,
                                diaas_estimate=None, diaas_no_prompt=False,
                                prep_context=None, reviewed=False)

    page = client.get(f"/food/annotate/{fdc_id}?next=/pantry")
    assert "GI is already settled for this food" in page.text
    assert "Only DIAAS below is still open." in page.text
    # With a GI on file, the DIAAS prompt is a button at the top that takes
    # you down to the DIAAS box, in place of the orange badge beside it.
    assert "DIAAS needed, click to go there" in page.text
    assert "Asking for this one" not in page.text
    assert "Settled — not being asked about" in page.text


def test_annotation_page_opens_at_top(client: TestClient, cached_food) -> None:
    """The Annotate page always opens at its top: no [autofocus] down at the
    Skip / Back button (the browser scrolled to it, putting the DIAAS field at
    the top of the window), and an opt-out from base.html's remembered-scroll
    restore. The cursor starts on Skip annotation, at the top of the form."""
    fdc_id = cached_food["fdcId"]
    page = client.get(f"/food/annotate/{fdc_id}?next=/food/{fdc_id}")
    assert "data-no-scroll-restore" in page.text
    assert 'id="annotate-back-btn">' in page.text
    assert "autofocus>Skip for now" not in page.text
    assert "DIAAS needed, click to go there" not in page.text
    assert "Asking for this one" in page.text
    assert "getElementById('skip-annotation-btn')" in page.text


def test_annotation_page_has_a_skip_beside_each_prompt(client: TestClient, cached_food) -> None:
    """Each "Asking for this one" has its own Skip, so skipping needs no scroll
    to the foot of the form. With both asked for, GI's Skip is a button that
    moves on to the DIAAS box; DIAAS's Skip leaves, like Skip for now. With
    only GI asked for, GI's Skip leaves too."""
    fdc_id = cached_food["fdcId"]
    page = client.get(f"/food/annotate/{fdc_id}?next=/pantry").text
    assert '<button type="button" class="btn btn-sm btn-outline-secondary ms-1 py-0" id="gi-skip-btn"' in page
    assert '<a href="/pantry" class="btn btn-sm btn-outline-secondary ms-1 py-0" id="diaas-skip-btn"' in page

    with _db.get_db() as conn:
        _db.set_food_annotation(conn, fdc_id, gi_estimate=None, gi_no_prompt=False,
                                diaas_estimate=1.0, diaas_no_prompt=False,
                                prep_context=None, reviewed=False)
    page = client.get(f"/food/annotate/{fdc_id}?next=/pantry").text
    assert '<a href="/pantry" class="btn btn-sm btn-outline-secondary ms-1 py-0" id="gi-skip-btn"' in page
    assert 'id="diaas-skip-btn"' not in page

    # A deliberate visit (no next) asks nothing, so offers no Skip.
    page = client.get(f"/food/annotate/{fdc_id}").text
    assert 'id="gi-skip-btn"' not in page and 'id="diaas-skip-btn"' not in page


def test_annotation_page_has_skip_annotation_at_top(client: TestClient, cached_food) -> None:
    """"Skip annotation" sits at the top of the form box, before the GI field,
    and leaves without saving: back to next, or to the list with no next."""
    fdc_id = cached_food["fdcId"]
    page = client.get(f"/food/annotate/{fdc_id}?next=/pantry").text
    assert '<a href="/pantry" class="btn btn-sm btn-outline-secondary"\n       id="skip-annotation-btn"' in page
    assert page.index('id="skip-annotation-btn"') < page.index('id="gi_estimate"')
    page = client.get(f"/food/annotate/{fdc_id}").text
    assert '<a href="/food/annotate" class="btn btn-sm btn-outline-secondary"\n       id="skip-annotation-btn"' in page
    assert backend._annotation_prompt_needed(fdc_id) is True


def test_skip_forever_suppresses_both_prompts(client: TestClient, cached_food) -> None:
    """"Skip forever for this food" means stop asking entirely — suppressing
    only GI would leave the DIAAS prompt still detouring on every add."""
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/annotate/{fdc_id}/skip-forever", follow_redirects=False)
    assert backend._annotation_prompt_needed(fdc_id) is False


def test_add_food_row_links_gi_and_diaas_to_annotate(client: TestClient, cached_food, db_conn) -> None:
    """A stored estimate is never prompted for again, so the GI/DIAAS cells on
    the add-food list have to be the way back in to change one."""
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "55"}, follow_redirects=False)
    meal_id = _db.meal_create(db_conn, "Lunch", datetime.date.today().isoformat())
    db_conn.commit()

    resp = client.get(f"/meal/{meal_id}?q={cached_food['name']}")
    assert resp.status_code == 200
    assert f'href="/food/annotate/{fdc_id}?next=' in resp.text
    assert "annot-cell" in resp.text


def test_recipe_rows_show_amino_acid_status(client: TestClient, cached_food, db_conn) -> None:
    """Regression: recipe rows in the add-food/add-ingredient search lists
    carried no "aa" key at all, so the AA column was always blank for a recipe
    — even one whose ingredients plainly do have amino acid data."""
    rid = _db.recipe_create(db_conn, "AA Status Test Chicken Bake", "", 2.0, "")
    _db.recipe_add_ingredient(db_conn, rid, cached_food["fdcId"], cached_food["name"], 200.0, "g")
    empty_rid = _db.recipe_create(db_conn, "AA Status Test Empty Bake", "", 1.0, "")
    db_conn.commit()

    with _db.get_db() as conn:
        assert recipe_aa_indicator(rid, conn) == "✓"
        # Nothing in it — no nutrient data at all, same as an uncached food.
        assert recipe_aa_indicator(empty_rid, conn) == "⚠"

    meal_id = _db.meal_create(db_conn, "Dinner", datetime.date.today().isoformat())
    db_conn.commit()
    # The recipe-edit search excludes the recipe being edited, so that page is
    # driven from the empty recipe to see the one with AA data listed.
    for path in (f"/meal/{meal_id}?q=AA+Status+Test", f"/recipe/{empty_rid}/edit?q=AA+Status+Test",
                 "/food/search?query=AA+Status+Test"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert 'title="Amino acid data confirmed"' in resp.text, path


def test_serving_amounts_show_their_gram_weight(client: TestClient, cached_food, db_conn) -> None:
    """An amount given in servings says nothing about how much food that is,
    so the gram weight goes alongside it — on a meal's item list and on both
    recipe ingredient lists."""
    rid = _db.recipe_create(db_conn, "Serving Weight Test Stew", "", 2.0, "",
                            total_weight=500.0, total_weight_unit="g")
    _db.recipe_add_ingredient(db_conn, rid, cached_food["fdcId"], cached_food["name"], 500.0, "g")
    meal_id = _db.meal_create(db_conn, "Dinner", datetime.date.today().isoformat())
    _db.meal_add_recipe(db_conn, meal_id, rid, "Serving Weight Test Stew", 2.0)
    # A recipe using that one as a sub-recipe: 1 srv of a 2-serving, 500 g batch.
    parent = _db.recipe_create(db_conn, "Serving Weight Test Parent", "", 1.0, "")
    _db.recipe_add_ingredient(db_conn, parent, 0, "Serving Weight Test Stew", 1.0,
                              "servings", ref_recipe_id=rid)
    db_conn.commit()

    assert "(500&thinsp;g)" in client.get(f"/meal/{meal_id}").text
    for path in (f"/recipe/{parent}", f"/recipe/{parent}/edit", f"/recipe/{parent}/print"):
        assert "(250&thinsp;g)" in client.get(path).text, path


def test_serving_gram_weight_omitted_when_it_cannot_be_computed(client: TestClient, db_conn) -> None:
    """A recipe with no stated weight and no weighable ingredients has no
    serving weight to show — better nothing than a wrong number."""
    rid = _db.recipe_create(db_conn, "No Weight Test Soup", "", 2.0, "")
    meal_id = _db.meal_create(db_conn, "Dinner", datetime.date.today().isoformat())
    _db.meal_add_recipe(db_conn, meal_id, rid, "No Weight Test Soup", 2.0)
    db_conn.commit()

    resp = client.get(f"/meal/{meal_id}")
    assert "No Weight Test Soup" in resp.text
    assert "&thinsp;g)" not in resp.text


def test_food_pages_link_to_annotate(client: TestClient, cached_food, db_conn) -> None:
    """A food's own pages gave no way to reach Annotate, so a GI or DIAAS
    estimate could only be added by going to Foods -> Annotate and filtering
    for the food by name — or not at all, if you didn't know that page existed."""
    fdc_id = cached_food["fdcId"]
    db_conn.execute("UPDATE foods SET user_drafted = 1 WHERE fdc_id = ?", (fdc_id,))
    db_conn.commit()

    for path in (f"/food/{fdc_id}", f"/food/custom-profiles/{fdc_id}/edit"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert f"/food/annotate/{fdc_id}?next=" in resp.text, path


def test_annotate_page_only_prompts_about_what_is_missing(client: TestClient, cached_food) -> None:
    """Arriving with ?next= from a food's own page is a deliberate visit, not
    the post-add prompt: with both estimates already on file there is nothing
    to skip, so the prompt text and "skip forever" button stay out of the way."""
    fdc_id = cached_food["fdcId"]
    nxt = f"/food/{fdc_id}"
    missing = client.get(f"/food/annotate/{fdc_id}?next={nxt}").text
    assert "No GI or DIAAS estimate on file" in missing
    assert "Skip forever for this food" in missing

    client.post(f"/food/annotate/{fdc_id}",
                data={"gi_estimate": "55", "diaas_estimate": "0.9"}, follow_redirects=False)
    filled = client.get(f"/food/annotate/{fdc_id}?next={nxt}").text
    assert "estimate on file" not in filled
    assert "Skip forever for this food" not in filled
    assert "Back without saving" in filled


class TestParseAnchorOverrides:
    # _parse_anchor_overrides() (the "pin a complement suggestion's graduated
    # table to your own serving size" form fields) had zero test coverage.

    def test_zips_names_and_grams(self):
        result = backend._parse_anchor_overrides(["Sesame Seeds"], ["25"])
        assert result == {"sesame seeds": 25.0}

    def test_skips_blank_name_or_grams(self):
        assert backend._parse_anchor_overrides(["", "Chia"], ["10", ""]) == {}

    def test_skips_non_numeric_grams(self):
        assert backend._parse_anchor_overrides(["Chia"], ["not-a-number"]) == {}

    def test_skips_non_positive_grams(self):
        assert backend._parse_anchor_overrides(["Chia", "Sesame"], ["0", "-5"]) == {}

    def test_multiple_pairs(self):
        result = backend._parse_anchor_overrides(
            ["Chia Seeds", "Sesame Seeds"], ["15", "25"]
        )
        assert result == {"chia seeds": 15.0, "sesame seeds": 25.0}


def test_food_annotate_gi_lookup_returns_candidates(client: TestClient, cached_food) -> None:
    resp = client.get(f"/food/annotate/{cached_food['fdcId']}/gi-lookup?q=banana&population=both")
    assert resp.status_code == 200
    body = resp.json()
    assert body["results"]
    assert all("gi_glucose" in r for r in body["results"])


def test_food_annotate_gi_lookup_flags_a_missing_food_and_offers_stand_ins(
        client: TestClient, cached_food, monkeypatch) -> None:
    # Eight rows containing the name fill the result list, as in the real
    # table, so "Peanuts" can only appear as a stand-in.
    rows = [{"name": f"Snack bar {i}, with peanut butter", "gi_glucose": 40.0,
             "population": "normal"} for i in range(8)]
    rows.append({"name": "Peanuts", "gi_glucose": 14.0, "population": "normal"})
    monkeypatch.setattr(backend._gi_lookup, "_data_cache",
                        {"normal": rows, "impaired": [], "unknown": []})
    body = client.get(f"/food/annotate/{cached_food['fdcId']}/gi-lookup?q=peanut+butter").json()
    assert body["direct_match"] is False
    assert body["stand_ins"][0]["rows"][0]["name"] == "Peanuts"
    body = client.get(f"/food/annotate/{cached_food['fdcId']}/gi-lookup?q=peanuts").json()
    assert body["direct_match"] is True
    assert body["stand_ins"] == []


def test_food_annotate_gi_lookup_blank_query(client: TestClient, cached_food) -> None:
    resp = client.get(f"/food/annotate/{cached_food['fdcId']}/gi-lookup?q=&population=both")
    assert resp.status_code == 200
    assert resp.json()["results"] == []


def test_food_annotate_clear(client: TestClient, cached_food, db_conn) -> None:
    client.post(
        f"/food/annotate/{cached_food['fdcId']}",
        data={"gi_estimate": "55"},
        follow_redirects=False,
    )
    resp = client.post(f"/food/annotate/{cached_food['fdcId']}/clear", follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute(
        "SELECT * FROM food_annotations WHERE fdc_id = ?", (cached_food["fdcId"],)
    ).fetchone() is None


def test_settings_diaas_override_set_and_delete(client: TestClient) -> None:
    resp = client.post(
        "/settings/diaas-override",
        data={"food_name": "Lentils, cooked", "digestibility": 0.85, "notes": "test"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?saved=diaas"

    with backend._db.get_db() as conn:
        override = _diaas.diaas_override_get(conn, "Lentils, cooked")
    assert override is not None

    resp = client.post(
        "/settings/diaas-override/delete", data={"food_name": "Lentils, cooked"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    with backend._db.get_db() as conn:
        assert _diaas.diaas_override_get(conn, "Lentils, cooked") is None


def test_compare_add_multiple_and_remove(client: TestClient, cached_food, second_cached_food) -> None:
    resp = client.post(
        "/compare/add-multiple",
        data={"fdc_id": [cached_food["fdcId"], second_cached_food["fdcId"]]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert str(cached_food["fdcId"]) in location
    assert str(second_cached_food["fdcId"]) in location

    resp = client.post(
        "/compare/remove",
        data={"remove_kind": "food", "remove_id": second_cached_food["fdcId"],
              "items": f"f{cached_food['fdcId']},f{second_cached_food['fdcId']}"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert str(second_cached_food["fdcId"]) not in resp.headers["location"]


def test_compare_add_multiple_mixes_foods_and_recipes(client: TestClient, cached_food, db_conn) -> None:
    rid = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Soup', 1)").lastrowid
    db_conn.commit()
    resp = client.post(
        "/compare/add-multiple",
        data={"fdc_id": [cached_food["fdcId"]], "recipe_id": [rid]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert f"f{cached_food['fdcId']}" in location
    assert f"r{rid}" in location


def test_compare_add_multiple_caps_at_8_with_message(client: TestClient) -> None:
    """The compare-checkbox entry points on Foods search / Food Cache / My Pantry /
    Recipes post straight to add-multiple without visiting /compare first, so this
    route — not just the single-add route — must enforce the 8-item cap and say
    what happened rather than silently dropping the rest."""
    fdc_ids = list(range(900001, 900011))  # 10 ids, one over the cap
    resp = client.post(
        "/compare/add-multiple", data={"fdc_id": fdc_ids}, follow_redirects=False
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    items_param = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)["items"][0]
    assert len(items_param.split(",")) == 8
    assert "error=" in location
    assert "skipped+2" in location


def test_compare_add_multiple_nothing_ticked_says_so(client: TestClient) -> None:
    """Clicking "Compare nutrition of selected" with nothing ticked in the
    Compare column (e.g. ticks in Food Cache's Fetch column instead) must say
    so, not open a bare Compare page with no explanation."""
    resp = client.post("/compare/add-multiple", data={}, follow_redirects=False)
    assert resp.status_code == 303
    assert "Nothing+was+ticked" in resp.headers["location"]
    page = client.get(resp.headers["location"])
    assert "Nothing was ticked for comparison" in page.text


def test_compare_clear_button_starts_an_empty_list(client: TestClient, cached_food) -> None:
    """"Clear the list and start over" shows only once there is a list, and
    leads to a Compare page with no items (and no stale items= carried)."""
    import re as _re
    assert "Clear the list and start over" not in client.get("/compare").text
    page = client.get(f"/compare?items=f{cached_food['fdcId']}").text
    m = _re.search(r'<a class="btn btn-outline-secondary" href="([^"]*)"[^>]*>Clear the list and start over</a>', page)
    assert m, "clear button missing on a non-empty Compare list"
    href = m.group(1).replace("&amp;", "&")
    assert href.startswith("/compare") and "items=" not in href
    assert "Clear the list and start over" not in client.get(href).text


def test_food_cache_has_compare_checkbox_and_form(client: TestClient, cached_food) -> None:
    """Regression test: Food Cache rows must offer a way to jump straight into
    Compare with the checked items, without redoing the search there."""
    resp = client.get("/food/cache")
    assert resp.status_code == 200
    assert 'id="compare-form"' in resp.text
    assert 'action="/compare/add-multiple"' in resp.text
    assert f'form="compare-form"' in resp.text
    assert "Compare nutrition of selected (up to 8)" in resp.text


def test_pantry_has_compare_checkbox_and_form(client: TestClient, cached_food, db_conn) -> None:
    db_conn.execute(
        "INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)", (cached_food["name"], cached_food["fdcId"])
    )
    db_conn.commit()
    resp = client.get("/pantry")
    assert resp.status_code == 200
    assert 'id="compare-pantry-form"' in resp.text
    assert 'action="/compare/add-multiple"' in resp.text
    assert "Compare nutrition of selected (up to 8)" in resp.text


def test_online_search_notice_on_async_pages(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pages that fetch online results after rendering show the red notice
    up top (removed by their JS when the results land)."""
    _mock_api(monkeypatch)
    for url, params in [("/food/search", {"query": "Chicken"}), ("/pantry", {"search": "Chicken"})]:
        resp = client.get(url, params=params)
        assert "Online search in progress…" in resp.text, url
        assert "online-search-notice text-danger" in resp.text, url
    # Only local sources ticked: nothing goes online, so no notice
    resp = client.get("/food/search", params={"query": "Chicken", "source": "cache"})
    assert 'id="search-api-loading"' not in resp.text


def test_search_forms_that_wait_on_online_sources_are_marked(client: TestClient, cached_food) -> None:
    """Search forms whose next page waits for USDA/OFF/CNF carry
    data-online-search, so base.html shows the notice on submit; the
    Pantry list filter (local only) must not."""
    import re
    marked = re.compile(r"<form[^>]*\bdata-online-search\b[^>]*>")
    fid = cached_food["fdcId"]
    for url in ["/compare", "/food/convert", f"/food/{fid}/fill-from", "/food/search"]:
        assert marked.search(client.get(url).text), url
    client.post("/pantry/add", data={"food_name": "Oats"})
    pantry_forms = marked.findall(client.get("/pantry").text)
    assert len(pantry_forms) == 1 and "/pantry" in pantry_forms[0]   # the search, not the filter
    assert not marked.search(client.get("/food/cache").text)          # filter only
    assert 'var LIVE = ["usda", "off", "cnf"]' in client.get("/compare").text


def test_food_cache_has_search_online_button(client: TestClient) -> None:
    text = client.get("/food/cache").text
    assert "Filter this list" in text
    assert "location.href = '/food/search?query='" in text


_FAKE_BARCODE = "3017620422003"


def _fake_off(monkeypatch: pytest.MonkeyPatch) -> int:
    """One Open Food Facts product for "hazelnut spread"; returns its code."""
    import openfoodfacts as _off
    fid = _off.off_id(_FAKE_BARCODE)
    monkeypatch.setattr(_off, "search_foods", lambda q, *a, **kw: [{
        "fdcId": fid, "description": "Hazelnut spread", "dataType": "Branded",
        "_from_off": True, "_off_code": _FAKE_BARCODE,
    }] if "hazelnut" in q.lower() else [])
    monkeypatch.setattr(_off, "lookup_by_barcode", lambda code, *a, **kw: {
        "fdcId": fid, "name": "Hazelnut spread", "dataType": "Open Food Facts",
        "nutrients": {"calories": 539, "protein_g": 6.3, "fat_g": 30.9, "carbs_g": 57.5},
        "portions": [],
    } if code == _FAKE_BARCODE else None)
    return fid


def test_every_search_screen_covers_every_ticked_source(
    client: TestClient, db_conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: Compare, Convert and Edit Recipe had their own searches that
    covered only the cache and USDA (Compare also recipes and bundled sets),
    silently skipping the other ticked sources. All now use _run_food_search."""
    _mock_api(monkeypatch)
    _fake_off(monkeypatch)
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Toast', 1)")
    db_conn.commit()
    rid = db_conn.execute("SELECT id FROM recipes").fetchone()["id"]
    for screen, page, field in [("compare", "/compare", "search"), ("convert", "/food/convert", "q"),
                                ("recipe", f"/recipe/{rid}/edit", "q")]:
        params = {field: "hazelnut", "source": ["off", "cofid"]}
        page_text = client.get(page, params=params).text
        assert "source-cofid" in page_text, page            # bundled: instant, in the page
        assert "Hazelnut spread" not in page_text, page     # online: fetched afterwards
        assert f'data-search-results="/search-rows/{screen}?' in page_text, page
        rows = client.get(f"/search-rows/{screen}", params={**params, "id": rid}).text
        assert "source-off" in rows and "Hazelnut spread" in rows and "source-cofid" in rows, screen


def test_off_barcode_travels_with_search_results(client: TestClient, db_conn, monkeypatch: pytest.MonkeyPatch) -> None:
    """An uncached Open Food Facts food can only be fetched by its barcode
    number, so each "pick this result" path carries it and can fetch it."""
    fid = _fake_off(monkeypatch)
    # Food page link from Foods -> Search
    rows = client.get("/food/search-api-results", params={"query": "hazelnut", "source": "off"}).text
    assert f'href="/food/{fid}?off_code={_FAKE_BARCODE}"' in rows
    assert "Could not load food" not in client.get(f"/food/{fid}", params={"off_code": _FAKE_BARCODE}).text
    db_conn.execute("DELETE FROM foods WHERE fdc_id = ?", (fid,))
    db_conn.commit()
    # Convert
    page = client.get("/search-rows/convert", params={"q": "hazelnut", "source": "off"}).text
    assert f"/food/convert/{fid}?off_code={_FAKE_BARCODE}" in page
    assert "Could not load food" not in client.get(f"/food/convert/{fid}", params={"off_code": _FAKE_BARCODE}).text
    db_conn.execute("DELETE FROM foods WHERE fdc_id = ?", (fid,))
    db_conn.commit()
    # Edit Recipe -> Add to recipe
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Toast', 1)")
    db_conn.commit()
    rid = db_conn.execute("SELECT id FROM recipes").fetchone()["id"]
    page = client.get("/search-rows/recipe", params={"q": "hazelnut", "source": "off", "id": rid}).text
    assert f'name="off_code" value="{_FAKE_BARCODE}"' in page
    client.post(f"/recipe/{rid}/ingredient/add",
                data={"fdc_id": fid, "off_code": _FAKE_BARCODE, "portion_str": "30 g"})
    assert db_conn.execute("SELECT food_name FROM recipe_ingredients WHERE recipe_id = ?",
                           (rid,)).fetchone()["food_name"] == "Hazelnut spread"
    db_conn.execute("DELETE FROM recipe_ingredients")
    db_conn.execute("DELETE FROM foods WHERE fdc_id = ?", (fid,))
    db_conn.commit()
    # Compare: the barcode rides along with the checkbox; adding caches it
    page = client.get("/search-rows/compare", params={"search": "hazelnut", "source": "off"}).text
    assert f'name="off_code_{fid}" value="{_FAKE_BARCODE}"' in page
    resp = client.post("/compare/add-multiple", data={"fdc_id": fid, f"off_code_{fid}": _FAKE_BARCODE},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute("SELECT name FROM foods WHERE fdc_id = ?", (fid,)).fetchone()["name"] == "Hazelnut spread"


def _insert_food(db_conn, fdc_id: int, name: str, with_aa: bool) -> None:
    nutrients = {"calories": 116, "protein_g": 9.0, "fat_g": 0.4, "carbs_g": 20.0}
    if with_aa:
        nutrients.update({"aa_lysine_g": 0.6, "aa_leucine_g": 0.65, "aa_valine_g": 0.45,
                          "aa_threonine_g": 0.32, "aa_isoleucine_g": 0.39})
    db_conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
                    "VALUES (?, ?, 'Foundation', ?, '[]')", (fdc_id, name, json.dumps(nutrients)))


def test_source_pickers_use_the_shared_search(client: TestClient, db_conn) -> None:
    """The custom-food AA / nutrient pickers and Fill from use _run_food_search:
    the food being edited is left out, pantry foods count as Food Cache (the
    pickers have no Pantry box), and the AA picker lists foods with (likely)
    amino acid data first."""
    _insert_food(db_conn, 900001, "Lentil target", with_aa=False)
    _insert_food(db_conn, 900002, "Lentil soup", with_aa=False)
    _insert_food(db_conn, 900003, "Lentils raw", with_aa=True)
    db_conn.execute("INSERT INTO pantry (food_name, fdc_id) VALUES ('Lentil soup', 900002)")
    db_conn.commit()
    for screen in ("aa-picker", "nutrient-picker", "fill-from"):
        field = {"aa-picker": "aa_source_q", "nutrient-picker": "nutrient_source_q"}.get(screen, "q")
        src = {"aa-picker": "aa_source", "nutrient-picker": "nutrient_source"}.get(screen, "source")
        rows = client.get(f"/search-rows/{screen}", params={field: "lentil", src: "cache", "id": 900001}).text
        assert "Lentil target" not in rows, screen
        assert "Lentil soup" in rows and "Lentils raw" in rows, screen
    aa_rows = client.get("/search-rows/aa-picker",
                         params={"aa_source_q": "lentil", "aa_source": "cache", "id": 900001}).text
    assert aa_rows.index("Lentils raw") < aa_rows.index("Lentil soup")
    assert "Use as AA source" in aa_rows


def test_source_picker_pages_show_local_matches_then_fetch_online(client: TestClient, db_conn) -> None:
    _insert_food(db_conn, 900001, "Lentil target", with_aa=False)
    _insert_food(db_conn, 900003, "Lentils raw", with_aa=True)
    db_conn.commit()
    page = client.get("/food/900001/fill-from", params={"q": "lentil"}).text
    assert "Lentils raw" in page
    assert 'data-search-results="/search-rows/fill-from?id=900001&' in page
    assert 'id="fill-search-loading"' in page
    # only local sources ticked: nothing to fetch afterwards
    page = client.get("/food/900001/fill-from", params={"q": "lentil", "source": "cache"}).text
    assert 'data-search-results="/search-rows/fill-from' not in page


def test_no_search_no_pending_results_block(client: TestClient, cached_food) -> None:
    """With nothing typed, a search screen shows no results block and
    fetches nothing — even when online sources are ticked."""
    fid = cached_food["fdcId"]
    for url in ["/compare", "/food/convert", f"/food/{fid}/fill-from", f"/food/custom-profiles/{fid}/edit"]:
        assert not re.search(r'data-search-results="/search-rows/[a-z]', client.get(url).text), url
    page = client.get(f"/food/custom-profiles/{fid}/edit", params={"aa_source_q": "chicken"}).text
    assert "/search-rows/aa-picker" in page and "/search-rows/nutrient-picker" not in page


def test_meal_search_rows_show_food_and_recipe_notes(client: TestClient, db_conn) -> None:
    """The meal add-food results show a food's or recipe's own note beside its
    add form."""
    _insert_food(db_conn, 900003, "Lentils raw", with_aa=True)
    db_conn.execute("UPDATE foods SET notes = 'Soak overnight first' WHERE fdc_id = 900003")
    db_conn.execute("INSERT INTO recipes (name, servings, notes) VALUES ('Lentil stew', 4, 'Freezes well')")
    meal_id = db_conn.execute("INSERT INTO meals (name, meal_date) VALUES ('Lunch', '2026-01-01')").lastrowid
    db_conn.commit()
    page = client.get(f"/meal/{meal_id}", params={"q": "lentil", "source": ["cache", "recipe"]}).text
    assert page.count('class="add-food-note"') == 2
    assert "Soak overnight first" in page and "Freezes well" in page


def test_recipe_edit_search_rows_show_recipe_dcp_and_description(client: TestClient, db_conn) -> None:
    """Edit Recipe's ingredient search has DCP/srv and Description columns
    right after Code: a recipe result shows its own; a food shows dashes."""
    _insert_food(db_conn, 900004, "Lentils raw", with_aa=True)
    db_conn.execute("INSERT INTO recipes (name, servings, description, dcp_g)"
                    " VALUES ('Lentil stew', 4, 'Hearty winter pot', 12.34)")
    target = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Dinner', 2)").lastrowid
    db_conn.commit()
    page = client.get(f"/recipe/{target}/edit", params={"q": "lentil", "source": ["cache", "recipe"]}).text
    head = page[page.index('class="col-id">Code</th>'):]
    assert head.index("DCP/srv") < head.index(">Description</th>") < head.index(">AA</th>")
    assert "Hearty winter pot" in page
    assert '<td class="num-col col-dcp">12.3</td>' in page
    assert page.count('class="col-desc muted"><small>—</small>') == 1


def test_search_rows_unknown_screen_is_404(client: TestClient) -> None:
    assert client.get("/search-rows/nope").status_code == 404


def test_compare_fetches_uncached_food_with_no_db_connection_open(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLAUDE.md: never hold a connection open across a network call."""
    import contextlib
    import web.backend as backend
    open_conns = {"n": 0}
    real_get_db = backend._db.get_db

    @contextlib.contextmanager
    def counting_get_db(*a, **kw):
        open_conns["n"] += 1
        try:
            with real_get_db(*a, **kw) as conn:
                yield conn
        finally:
            open_conns["n"] -= 1

    seen = []
    def fake_fetch(fdc_id, off_code=""):
        seen.append(open_conns["n"])
        return {"fdcId": fdc_id, "name": "Fetched food", "dataType": "Foundation",
                "nutrients": {"calories": 100, "protein_g": 5}, "portions": []}
    monkeypatch.setattr(backend._db, "get_db", counting_get_db)
    monkeypatch.setattr(backend, "_fetch_uncached_food_detail", fake_fetch)
    text = client.get("/compare", params={"items": "f123456,f654321"}).text
    assert "Fetched food" in text
    assert seen and all(n == 0 for n in seen), seen


def test_bundled_source_food_opens_without_network(client: TestClient) -> None:
    """Regression: an uncached CoFID/AFCD/CIQUAL/CNF result's food page and
    Convert page used to try USDA only and fail with "Could not load food"."""
    import cofid_lookup as _cofid
    fid = _cofid.search_foods("lentils")[0]["fdcId"]
    assert "Could not load food" not in client.get(f"/food/{fid}").text
    assert "Could not load food" not in client.get(f"/food/convert/{fid}").text


def test_food_cache_filter_links_to_online_search(client: TestClient) -> None:
    resp = client.get("/food/cache", params={"q": "peanut butter"})
    assert resp.status_code == 200
    assert 'href="/food/search?query=peanut%20butter"' in resp.text
    assert "Not here? Search online" not in client.get("/food/cache").text


def test_pantry_search_results_have_compare_checkboxes(client: TestClient, cached_food) -> None:
    """Search results on My Pantry get their own Compare form, separate from
    the pantry list's, so ticking a result doesn't mix with pantry ticks."""
    resp = client.get("/pantry", params={"search": cached_food["name"], "source": "cache"})
    assert resp.status_code == 200
    assert 'id="compare-search-form"' in resp.text
    assert f'form="compare-search-form"\n               name="fdc_id" value="{cached_food["fdcId"]}"' in resp.text


def test_pantry_search_defers_online_sources_to_async_endpoint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """My Pantry renders local matches at once and fetches USDA/OFF/CNF from
    /pantry/search-api-results afterwards, same as Foods -> Search."""
    _mock_api(monkeypatch)
    resp = client.get("/pantry", params={"search": "Chicken"})
    assert resp.status_code == 200
    assert "broilers or fryers" not in resp.text
    assert 'data-search-results="/search-rows/pantry?' in resp.text
    assert 'id="pantry-search-loading"' in resp.text

    api_resp = client.get("/search-rows/pantry", params={"search": "Chicken"})
    assert api_resp.status_code == 200
    assert "broilers or fryers" in api_resp.text
    assert "Add to pantry" in api_resp.text


def test_pantry_search_includes_bundled_sources_and_recipes(
    client: TestClient, db_conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: My Pantry's own search used to cover only cache, USDA and
    OFF, silently ignoring CNF/CoFID/AFCD/CIQUAL even when ticked. It now uses
    the shared search helpers, recipes included: a made batch goes in the
    pantry too (test_pantry_search_offers_recipes_but_not_when_linking)."""
    _mock_api(monkeypatch)
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Peanut butter cookies', 1)")
    db_conn.commit()
    resp = client.get("/pantry", params={"search": "peanut butter", "source": ["cofid", "recipe"]})
    assert resp.status_code == 200
    assert "source-cofid" in resp.text
    assert "Peanut butter cookies" in resp.text
    # cofid is bundled (no network), so nothing is left to fetch
    assert 'id="pantry-search-loading"' not in resp.text


def test_pantry_search_results_keep_link_mode(client: TestClient, db_conn, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_api(monkeypatch)
    db_conn.execute("INSERT INTO pantry (food_name) VALUES ('Chicken thing')")
    db_conn.commit()
    pid = db_conn.execute("SELECT id FROM pantry").fetchone()["id"]
    api_resp = client.get("/search-rows/pantry", params={"search": "Chicken", "link_id": pid})
    assert "Link this" in api_resp.text
    assert f'name="link_id" value="{pid}"' in api_resp.text


def test_pantry_filter_narrows_list_without_searching_online(client: TestClient, db_conn) -> None:
    """Filter my pantry list narrows the existing list by name or notes —
    distinct from the Add search, which looks in the cache and online."""
    db_conn.execute("INSERT INTO pantry (food_name, notes) VALUES ('Peanut butter', '')")
    db_conn.execute("INSERT INTO pantry (food_name, notes) VALUES ('Rolled oats', 'bulk bin')")
    db_conn.commit()
    resp = client.get("/pantry", params={"filter": "peanut"})
    assert resp.status_code == 200
    assert "Peanut butter" in resp.text
    assert "Rolled oats" not in resp.text
    assert "1 of 2 pantry items matching" in resp.text
    # matches notes too
    resp = client.get("/pantry", params={"filter": "bulk"})
    assert "Rolled oats" in resp.text and "Peanut butter" not in resp.text
    # no match: says so, and doesn't claim the pantry is empty
    resp = client.get("/pantry", params={"filter": "zzz"})
    assert "No pantry items match" in resp.text
    assert "Your pantry is empty" not in resp.text


def test_recipes_list_has_compare_checkbox_and_form(client: TestClient, db_conn) -> None:
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Soup', 1)")
    db_conn.commit()
    resp = client.get("/recipes")
    assert resp.status_code == 200
    assert 'id="compare-recipe-form"' in resp.text
    assert 'action="/compare/add-multiple"' in resp.text
    assert "Compare nutrition of selected (up to 8)" in resp.text


def test_recipes_list_complete_and_drink_boxes_show_and_save_in_place(
    client: TestClient, db_conn
) -> None:
    """Every row of the Recipes list (a filtered list too) has a Complete
    and a Drink checkbox showing the recipe's state; ticking one saves at
    once through base.html's js-row-toggle fetch (X-Numa-Ajax -> JSON)."""
    db_conn.execute("INSERT INTO recipes (name, servings, complete, is_drink) VALUES ('Cocoa', 1, 1, 1)")
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Stew', 1)")
    db_conn.commit()
    cocoa, stew = (db_conn.execute("SELECT id FROM recipes WHERE name = ?", (n,)).fetchone()["id"]
                   for n in ("Cocoa", "Stew"))

    page = client.get("/recipes", params={"q": "cocoa"}).text
    for action, field in (("complete", "complete"), ("drink", "is_drink")):
        assert f'action="/recipe/{cocoa}/{action}" class="js-row-toggle' in page
        box = page.split(f'action="/recipe/{cocoa}/{action}"')[1].split("</form>")[0]
        assert f'name="{field}"' in box and "checked" in box

    resp = client.post(f"/recipe/{stew}/complete", data={"complete": "1"}, headers={"X-Numa-Ajax": "1"})
    assert resp.json() == {"ok": True}
    resp = client.post(f"/recipe/{stew}/drink", data={"is_drink": "1"}, headers={"X-Numa-Ajax": "1"})
    assert resp.json() == {"ok": True}
    row = db_conn.execute("SELECT complete, is_drink FROM recipes WHERE id = ?", (stew,)).fetchone()
    assert (row["complete"], row["is_drink"]) == (1, 1)

    # An unticked box sends nothing for its field: that clears it.
    client.post(f"/recipe/{cocoa}/complete", data={}, headers={"X-Numa-Ajax": "1"})
    client.post(f"/recipe/{cocoa}/drink", data={}, headers={"X-Numa-Ajax": "1"})
    row = db_conn.execute("SELECT complete, is_drink FROM recipes WHERE id = ?", (cocoa,)).fetchone()
    assert (row["complete"], row["is_drink"]) == (0, 0)

    # Without the script, a plain submit returns to the same filtered list.
    resp = client.post(f"/recipe/{cocoa}/complete",
                       data={"complete": "1", "next": "/recipes?q=cocoa"}, follow_redirects=False)
    assert resp.headers["location"] == "/recipes?q=cocoa"
    assert client.post("/recipe/999999/complete", data={"complete": "1"},
                       headers={"X-Numa-Ajax": "1"}).json() == {"ok": False}


def test_food_search_has_compare_checkboxes_for_foods_and_recipes(
    client: TestClient, cached_food, db_conn
) -> None:
    """Foods search can return both foods and recipes in one list (matching by
    name) — every row's checkbox now routes to the same unified compare form
    (differing only by field name), since /compare can mix foods and recipes."""
    db_conn.execute(f"INSERT INTO recipes (name, servings) VALUES ('{cached_food['name']}', 1)")
    db_conn.commit()
    resp = client.get("/food/search", params={"query": cached_food["name"]})
    assert resp.status_code == 200
    assert 'id="compare-form"' in resp.text
    assert f'form="compare-form" name="fdc_id" value="{cached_food["fdcId"]}"' in resp.text
    assert 'form="compare-form" name="recipe_id"' in resp.text


def test_food_search_complete_and_drink_boxes(client: TestClient, cached_food, db_conn) -> None:
    """Foods search: a recipe row has a Complete and a Drink box, a food of
    your own a Drink box only (foods are never "complete"); both show the
    current setting, and a food's box saves in place (X-Numa-Ajax -> JSON)."""
    fid, name = cached_food["fdcId"], cached_food["name"]
    db_conn.execute("INSERT INTO recipes (name, servings, complete, is_drink) VALUES (?, 1, 1, 0)", (name,))
    db_conn.commit()
    rid = db_conn.execute("SELECT id FROM recipes WHERE name = ?", (name,)).fetchone()["id"]

    page = client.get("/food/search", params={"query": name}).text
    def box(action):
        assert f'action="{action}" class="js-row-toggle' in page, action
        return page.split(f'action="{action}"')[1].split("</form>")[0]
    assert "checked" in box(f"/recipe/{rid}/complete")
    assert "checked" not in box(f"/recipe/{rid}/drink")
    assert "checked" not in box(f"/food/{fid}/drink")
    assert f'action="/food/{fid}/complete"' not in page

    resp = client.post(f"/food/{fid}/drink", data={"is_drink": "1"}, headers={"X-Numa-Ajax": "1"})
    assert resp.json() == {"ok": True}
    assert db_conn.execute("SELECT is_drink FROM foods WHERE fdc_id = ?", (fid,)).fetchone()["is_drink"] == 1
    page = client.get("/food/search", params={"query": name}).text
    assert "checked" in box(f"/food/{fid}/drink")
    assert client.post("/food/999999999/drink", data={"is_drink": "1"},
                       headers={"X-Numa-Ajax": "1"}).json() == {"ok": False}


def test_add_searches_have_labeled_complete_and_drink_boxes(
    client: TestClient, cached_food, db_conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The add-an-ingredient, add-to-a-meal and My Pantry searches show the
    same instant-save boxes, labeled under each result's name: Complete and
    Drink on a recipe, Drink on a food of your own (pantry has no recipes)."""
    _mock_api(monkeypatch)
    fid, name = cached_food["fdcId"], cached_food["name"]
    db_conn.execute("INSERT INTO recipes (name, servings, complete, is_drink) VALUES (?, 1, 1, 1)", (name,))
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Host', 1)")
    meal_id = db_conn.execute("INSERT INTO meals (name, meal_date) VALUES ('Lunch', '2026-01-01')").lastrowid
    db_conn.commit()
    rid = db_conn.execute("SELECT id FROM recipes WHERE name = ?", (name,)).fetchone()["id"]
    host = db_conn.execute("SELECT id FROM recipes WHERE name = 'Host'").fetchone()["id"]
    src = {"source": ["cache", "recipe"]}

    def box(page, action):
        assert f'action="{action}" class="js-row-toggle' in page, action
        return page.split(f'action="{action}"')[1].split("</form>")[0]

    for page in (client.get("/search-rows/recipe", params={"q": name, "id": host, **src}).text,
                 client.get(f"/meal/{meal_id}/search-api-results", params={"q": name, **src}).text):
        assert "checked" in box(page, f"/recipe/{rid}/complete") and "Complete</label>" in page
        assert "checked" in box(page, f"/recipe/{rid}/drink")
        assert "checked" not in box(page, f"/food/{fid}/drink") and "Drink</label>" in page
        assert f'action="/food/{fid}/complete"' not in page
    pantry = client.get("/search-rows/pantry", params={"search": name, "source": "cache"}).text
    assert "checked" not in box(pantry, f"/food/{fid}/drink")


def test_numa_links_stay_in_numas_window() -> None:
    """No link or form to a NuMa page opens a new window/tab (Print / Save
    pages, Food Search from What-if, Annotate's Claude GI prompt, suggested
    foods): from NuMa's app window, target="_blank" handed the page to the
    system's default browser with no word of warning. Each such page has a
    Back button or link. Outside sites (GitHub, claude.ai) still open in
    the browser, since NuMa's window can't show them."""
    import re
    tpl_dir = pathlib.Path(__file__).parent.parent / "web" / "templates"
    sources = [(t.name, t.read_text(encoding="utf-8")) for t in tpl_dir.glob("*.html")]
    sources.append(("backend.py", (pathlib.Path(__file__).parent.parent / "web" / "backend.py").read_text(encoding="utf-8")))
    offenders = []
    for name, text in sources:
        for tag in re.findall(r"<(?:a|form)\b[^>]*>", text):
            if re.search(r'(?:href|action)="/', tag) and "_blank" in tag:
                offenders.append(f"{name}: {tag}")
    assert not offenders, offenders


class TestCapResultsPreservingLocal:
    """_cap_results_preserving_local() — regression coverage for a real bug:
    a food already in the user's own cache/pantry could vanish from search
    results entirely once merged with a flood of external (USDA/OFF) matches
    that out-ranked it on relevance, because the plain [:limit] slice applied
    to the merged list didn't distinguish "free, already-known local match"
    from "another external result." Reported case: searching "vitamins
    daily" for a cached food named "Complete multivitamin" (no literal
    "daily" in the name) — dozens of branded OFF products literally named
    "Daily Vitamins" ranked higher, burying or (past limit=25) dropping it
    entirely. Local results are now always grouped ahead of external ones —
    each block keeps its own relevance order — so a known food is never
    found only by scrolling past a wall of external near-duplicates."""

    def _mk(self, source: str, n: int) -> list[dict]:
        return [{"source": source, "name": f"{source} {i}"} for i in range(n)]

    def test_under_limit_still_groups_local_first(self):
        results = self._mk("usda", 3) + self._mk("cache", 2)
        capped = backend._cap_results_preserving_local(results, 10)
        assert len(capped) == 5
        assert [r["source"] for r in capped] == ["cache", "cache", "usda", "usda", "usda"]

    def test_local_result_survives_even_when_ranked_last(self):
        """The exact reported scenario: one weak local match buried behind
        many stronger external ones, past the limit."""
        results = self._mk("off", 30) + self._mk("cache", 1)
        capped = backend._cap_results_preserving_local(results, 25)
        assert len(capped) == 25
        assert any(r["source"] == "cache" for r in capped)

    def test_external_results_fill_remaining_slots_in_order(self):
        results = [{"source": "pantry", "name": "P"}] + self._mk("usda", 30)
        capped = backend._cap_results_preserving_local(results, 5)
        assert len(capped) == 5
        assert capped[0]["name"] == "P"
        assert [r["name"] for r in capped[1:]] == ["usda 0", "usda 1", "usda 2", "usda 3"]

    def test_more_local_results_than_limit_keeps_all_of_them(self):
        """The cap bounds external volume, not the user's own data — if
        local matches alone exceed `limit`, none are dropped."""
        results = self._mk("pantry", 10) + self._mk("usda", 10)
        capped = backend._cap_results_preserving_local(results, 5)
        assert len(capped) == 10
        assert all(r["source"] == "pantry" for r in capped)

    def test_no_local_results_behaves_like_plain_slice(self):
        results = self._mk("usda", 10)
        assert backend._cap_results_preserving_local(results, 5) == results[:5]

    def test_local_block_keeps_relevance_order_recipes_included(self):
        """A recipe is not forced ahead of better-matching local foods: the
        local block keeps the sort's order (recipes still win ties there,
        through relevance_key's source tiebreak)."""
        results = (self._mk("cache", 2) + self._mk("usda", 1)
                   + [{"source": "pantry", "name": "P"}] + self._mk("recipe", 2))
        capped = backend._cap_results_preserving_local(results, 25)
        assert [r["name"] for r in capped] == [
            "cache 0", "cache 1", "P", "recipe 0", "recipe 1", "usda 0"]

    def test_full_local_match_sends_partial_local_matches_after_external(self):
        """Reported 2026-11-11: "jam cherry black" listed four recipes
        matching only "black" above USDA's Black Cherry Jam foods. With a
        local food matching every word, partial local matches go after the
        external block (never dropped); without one, the old grouping holds."""
        results = [{"source": "cache", "name": "Black Cherry Jam"},
                   {"source": "recipe", "name": "Black bean meal"},
                   {"source": "usda", "name": "BLACK CHERRY JAM"},
                   {"source": "usda", "name": "Jams and preserves"}]
        capped = backend._cap_results_preserving_local(results, 3, "jam cherry black")
        assert [r["name"] for r in capped] == [
            "Black Cherry Jam", "BLACK CHERRY JAM", "Black bean meal"]
        weak_only = [results[1], results[2]]
        assert [r["name"] for r in backend._cap_results_preserving_local(weak_only, 25, "jam cherry black")] == [
            "Black bean meal", "BLACK CHERRY JAM"]

    def test_meal_page_labels_partial_local_block(self, client, monkeypatch):
        monkeypatch.setattr(backend, "_run_food_search", lambda *a, **k: [
            {"source": "cache", "name": "Black Cherry Jam", "fdc_id": 1, "_type": "food"},
            {"source": "usda", "name": "BLACK CHERRY JAM", "fdc_id": 2, "_type": "food"},
            {"source": "cache", "name": "Black bean meal", "fdc_id": 3, "_type": "food"}])
        with _db.get_db() as conn:
            mid = _db.meal_create(conn, "all day", "2026-11-11")
        resp = client.get(f"/meal/{mid}/search-api-results?q=jam+cherry+black")
        assert resp.status_code == 200, resp.text[:500]
        t = resp.text
        assert t.index("From USDA") < t.index("Partial matches from your") < t.index("Black bean meal")


def test_search_ranking_plural_query_word_matches_singular_name():
    """Reported 2026-11-11: for "green onions", recipe "Hummus, green pea"
    (matching "green") outranked cached "Green onion, (scallion) ..." because
    "onions" didn't count as present in "onion" — both scored one word."""
    from numa_app.services import search_ranking
    wis = search_ranking.word_in_name
    assert wis("onions", "green onion, (scallion), raw")
    assert wis("tomatoes", "tomato, red") and wis("berries", "berry blend") and wis("pies", "pie, apple")
    assert not wis("as", "apple")      # no one-letter stems
    # and the other way: a singular word finds the plural name
    assert wis("onion", "green onions") and wis("tomato", "tomatoes, raw")
    assert wis("berry", "berries, mixed") and wis("cherry", "cherries, sweet")
    q = "green onions"
    food = search_ranking.relevance_key("Green onion, (scallion), bulb and greens, raw", q)
    recipe = search_ranking.relevance_key("Hummus, green pea", q, "recipe")
    assert food < recipe

def test_search_ranking_matches_word_starts_not_fragments():
    """"raw" inside "strawberry" is not a match; "orange" starting "Oranges"
    is. Reported 2026-10-26: a strawberry recipe outranked "Oranges, raw,
    Florida" for "orange raw"."""
    from numa_app.services import search_ranking
    wis = search_ranking.word_in_name
    assert wis("raw", "oranges, raw, florida") and wis("orange", "oranges, raw")
    assert not wis("raw", "english muffin, strawberry") and not wis("sauce", "applesauce")
    assert wis("b12", "vitamin b12") and wis("2%", "milk, 2% fat") and wis("(mandarin", "tangerines, (mandarin oranges)")
    q = "orange raw"
    names = [("English muffin peanut btr sandwich, strawberry - hi-pro. pb#2*", "recipe"),
             ("Oranges, raw, Florida", "cache"), ("Tangerines, (mandarin oranges), raw", "cache")]
    ranked = sorted(names, key=lambda n: search_ranking.relevance_key(n[0], q, n[1]))
    assert ranked[0][0] == "Oranges, raw, Florida" and ranked[-1][1] == "recipe"


def test_meal_search_puts_the_best_cached_food_above_a_weak_recipe_match(client: TestClient, db_conn) -> None:
    """The reported page end to end: a recipe matching one query word must not
    sit above a cached food matching both; a recipe matching only inside a
    word ("raw" in "strawberry") is not offered at all."""
    _db.cache_food(db_conn, 990001, "Oranges, raw, Florida", "SR Legacy", None, None, None,
                   {"carbs_g": 11.5}, [])
    db_conn.commit()
    rid_frag = _db.recipe_create(db_conn, "English muffin sandwich, strawberry", "", 1, "")
    rid_weak = _db.recipe_create(db_conn, "Orange glazed carrots", "", 1, "")
    db_conn.commit()
    rows = backend._run_food_search("orange raw", ["recipe", "cache"], 25, sort="relevance", external=False)
    names = [r["name"] for r in rows]
    assert names.index("Oranges, raw, Florida") < names.index("Orange glazed carrots")
    assert "English muffin sandwich, strawberry" not in names
    assert rid_frag and rid_weak


def test_search_excluded_words_parse_and_match():
    """"!word" in a search box excludes: "beans red !kidney cooked" is red
    beans, cooked, but not kidney beans."""
    from numa_app.services import search_ranking
    split = search_ranking.split_excluded_words
    assert split("beans red !kidney cooked") == ("beans red cooked", ["kidney"])
    assert split("beans !KIDNEY !pinto") == ("beans", ["kidney", "pinto"])
    assert split("beans ! red") == ("beans red", [])          # a bare "!" is ignored
    assert split("!kidney") == ("", ["kidney"])
    has = search_ranking.has_excluded_word
    assert has("Beans, kidney, red, mature seeds, cooked", ["kidney"])
    assert has("Red kidney beans", ["kidneys"])               # plurals, as for searched words
    assert not has("Beans, red, cooked", ["kidney"])
    assert not has("Strawberry jam", ["raw"])                 # word starts only


def test_food_search_drops_results_with_an_excluded_word(client: TestClient, db_conn, monkeypatch) -> None:
    """The excluded word filters local and online rows alike, and never
    reaches the online search as text."""
    for fid, name in ((990101, "Beans, kidney, red, cooked"), (990102, "Beans, small red, cooked")):
        _db.cache_food(db_conn, fid, name, "SR Legacy", None, None, None, {"carbs_g": 20.0}, [])
    db_conn.commit()
    sent: list[str] = []

    def fake_search(query, *a, **kw):
        sent.append(query)
        return [{"fdcId": 990201, "description": "Kidney beans, red, canned", "dataType": "Branded"},
                {"fdcId": 990202, "description": "Red beans, cooked, Mexican style", "dataType": "Branded"}]
    monkeypatch.setattr(_usda, "search_foods", fake_search)
    monkeypatch.setattr(_usda, "get_api_key", lambda: "TESTKEY123")
    rows = backend._run_food_search("beans red !kidney cooked", ["cache", "usda"], 25, sort="relevance")
    names = [r["name"] for r in rows]
    assert "Beans, small red, cooked" in names
    assert not any("kidney" in n.lower() for n in names)
    assert sent and all("kidney" not in q and "!" not in q for q in sent)
    # Prep words aren't sent either, on every screen (2026-11-12): USDA keeps
    # only names holding every word sent, and canned beans aren't "cooked".
    assert all("cooked" not in q for q in sent)
    assert backend._run_food_search("!kidney", ["cache"], 25, external=False) == []


def test_search_api_query_drops_prep_words_but_never_sends_nothing() -> None:
    """The online query leaves out prep-state words whatever their case, and
    source names only when clean_query (the default); a query of nothing but
    prep words is sent whole rather than as an empty search."""
    assert backend._search_api_query("Beans Red Cooked", clean_query=False) == "Beans Red"
    assert backend._search_api_query("usda beans cooked") == "beans"
    assert backend._search_api_query("usda beans cooked", clean_query=False) == "usda beans"
    assert backend._search_api_query("cooked boiled") == "cooked boiled"


def test_food_search_says_how_many_matches_an_excluded_word_hid(client: TestClient, db_conn, monkeypatch) -> None:
    """Reported 2026-11-12: "beans red cooked !kidney" showed no USDA rows
    and no reason — every cooked red bean USDA has is a kidney bean. The
    results now end with "N matches hidden by !kidney", counting only rows
    the Source filter would have shown, and a table with nothing else in it
    still shows that note."""
    _db.cache_food(db_conn, 990111, "Beans, kidney, red, cooked", "SR Legacy", None, None, None,
                   {"carbs_g": 20.0}, [])
    db_conn.commit()
    monkeypatch.setattr(_usda, "search_foods", lambda query, *a, **kw: [
        {"fdcId": 990211, "description": "Beans, kidney, red, mature seeds, cooked", "dataType": "SR Legacy"},
        {"fdcId": 990212, "description": "Beans, kidney, royal red, cooked", "dataType": "SR Legacy"}])
    monkeypatch.setattr(_usda, "get_api_key", lambda: "TESTKEY123")
    rows = backend._run_food_search("beans red cooked !kidney", ["cache", "usda"], 25, sort="relevance")
    assert list(rows) == [] and rows.hidden_by_exclusion == 3 and rows.excluded == ["kidney"]
    assert backend._run_food_search("beans red cooked !kidney", ["usda"], 25).hidden_by_exclusion == 2
    assert backend._run_food_search("beans red cooked", ["cache", "usda"], 25).hidden_by_exclusion == 0

    resp = client.get("/food/search-api-results",
                      params={"query": "beans red cooked !kidney", "source": ["cache", "usda"]})
    assert "3 matches hidden by" in resp.text and "!kidney" in resp.text
    resp = client.get("/food/search-api-results",
                      params={"query": "beans red cooked", "source": ["cache", "usda"]})
    assert "hidden by" not in resp.text


def test_reverse_offer_query_reverses_words_and_keeps_excluded_ones():
    """USDA ranks names holding the words in the order sent far higher, and
    product names read as English: the offer is the typed words reversed."""
    assert backend._reverse_offer_query("beans red small", ["kidney"]) == "small red beans !kidney"
    assert backend._reverse_offer_query("bread wheat whole", []) == "whole wheat bread"
    assert backend._reverse_offer_query("lentils", []) == ""


def _stub_usda_by_query(monkeypatch, by_query: dict[str, list[tuple[int, str]]]) -> list[str]:
    sent: list[str] = []

    def fake_search(query, *a, **kw):
        sent.append(query)
        return [{"fdcId": fid, "description": name, "dataType": "Branded"}
                for fid, name in by_query.get(query, [])]
    monkeypatch.setattr(_usda, "search_foods", fake_search)
    monkeypatch.setattr(_usda, "get_api_key", lambda: "TESTKEY123")
    return sent


def test_food_search_offers_the_reversed_query_after_an_online_search(client: TestClient, monkeypatch) -> None:
    """The offer comes with the online results (not the instant local pass),
    only when USDA was searched and the query has 2+ words; its Replace
    choice only when this search found USDA rows."""
    _stub_usda_by_query(monkeypatch, {"beans red small": [(990301, "Beans, small red, dry")]})
    rows = backend._run_food_search("beans red small !kidney", ["cache", "usda"], 25)
    assert rows.reverse_offer == "small red beans !kidney"
    assert backend._run_food_search("beans red small", ["cache", "usda"], 25, external=False).reverse_offer == ""
    assert backend._run_food_search("beans red small", ["cache"], 25).reverse_offer == ""
    assert backend._run_food_search("beans", ["cache", "usda"], 25).reverse_offer == ""

    resp = client.get("/food/search-api-results", params={"query": "beans red small", "source": ["usda"]})
    assert 'data-reverse-offer data-field="query"' in resp.text and 'value="small red beans"' in resp.text
    assert 'value="replace"' in resp.text
    resp = client.get("/food/search-api-results", params={"query": "peas green", "source": ["usda"]})
    assert 'value="green peas"' in resp.text and 'value="replace"' not in resp.text   # no USDA rows


def test_food_search_appends_new_online_rows_from_a_second_query(client: TestClient, monkeypatch) -> None:
    """<box>_also=<query>: its online rows not already found are appended
    under their own heading, both queries' "!" words applied; no second
    offer once one was taken."""
    _stub_usda_by_query(monkeypatch, {
        "beans red small": [(990311, "Beans, small red, dry")],
        "small red beans": [(990311, "Beans, small red, dry"), (990312, "SMALL RED BEANS"),
                            (990313, "Small red kidney beans"), (990314, "Small red beans, pinto style")],
    })
    rows = backend._run_food_search("beans red small !kidney", ["usda"], 25, also="small red beans !pinto")
    assert [(r["fdc_id"], bool(r.get("also"))) for r in rows] == [(990311, False), (990312, True)]
    assert rows.also == "small red beans" and rows.reverse_offer == "" and rows.hidden_by_exclusion == 2

    resp = client.get("/food/search-api-results",
                      params={"query": "beans red small", "source": ["usda"], "query_also": "small red beans"})
    assert "Also found by searching <code>small red beans</code>" in resp.text
    assert "data-reverse-offer" not in resp.text
    # The base.html-driven screens read <box name>_also from the page's own URL
    resp = client.get("/search-rows/pantry", params={"search": "beans red small", "source": ["usda"],
                                                     "search_also": "small red beans"})
    assert "SMALL RED BEANS" in resp.text and "Also found by searching" in resp.text


def test_search_ranking_tie_break_puts_recipes_before_pantry_and_cache():
    from numa_app.services import search_ranking
    keys = {src: search_ranking.relevance_key("Lentil soup", "lentil soup", src)
            for src in ("recipe", "pantry", "cache", "usda")}
    assert sorted(keys, key=keys.get) == ["recipe", "pantry", "cache", "usda"]


def test_meal_search_api_results_keeps_cached_food_past_result_limit(
    client: TestClient, db_conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end regression test for the same bug: a cached food that only
    weakly matches the query must still appear in the meal page's async
    add-food search results, even when 30 external results rank higher and
    the limit is 25."""
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json, user_drafted) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        (555001, "Complete multivitamin (Equate Adults 50+)", "User Drafted",
         json.dumps({"protein_g": 0}), "[]"),
    )
    meal_id = db_conn.execute(
        "INSERT INTO meals (name, meal_date) VALUES ('Lunch', '2026-01-01')"
    ).lastrowid
    db_conn.commit()

    fake_results = [
        {"fdcId": 900000 + i, "description": f"Daily Vitamins Brand {i}",
         "dataType": "Branded", "brandOwner": "Some Brand"}
        for i in range(30)
    ]
    monkeypatch.setattr(backend._usda, "search_foods", lambda *a, **kw: fake_results)

    resp = client.get(
        f"/meal/{meal_id}/search-api-results",
        params={"q": "vitamins daily", "sort": "relevance",
                "source": ["pantry", "cache", "usda", "off", "cnf"], "limit": 25},
    )
    assert resp.status_code == 200
    assert "Complete multivitamin" in resp.text
    # Local result must lead the list, ahead of the divider into external results.
    local_pos = resp.text.index("Complete multivitamin")
    divider_pos = resp.text.index("search-group-divider")
    assert local_pos < divider_pos


def test_food_search_groups_local_results_before_external_divider(
    client: TestClient, cached_food, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Foods search page renders local-only results synchronously, then JS
    fetches /food/search-api-results for the merged local+external set — the
    divider (and the grouping bug) only shows up in that async response.
    A cached food must render before the "external sources" divider even
    when many external results rank higher on relevance."""
    fake_results = [
        {"fdcId": 900000 + i, "description": f"{cached_food['name']} Brand {i}",
         "dataType": "Branded", "brandOwner": "Some Brand"}
        for i in range(30)
    ]
    monkeypatch.setattr(backend._usda, "search_foods", lambda *a, **kw: fake_results)

    resp = client.get(
        "/food/search-api-results", params={"query": cached_food["name"], "sort": "relevance"}
    )
    assert resp.status_code == 200
    assert "From USDA, Open Food Facts, and other external sources" in resp.text
    local_pos = resp.text.index(cached_food["name"])
    divider_pos = resp.text.index("From USDA, Open Food Facts, and other external sources")
    assert local_pos < divider_pos
    # The local results also get their own heading, above the cached food's
    # own row, so the top section isn't unlabeled the way the bottom one used
    # to be alone in having a caption.
    local_header_pos = resp.text.index("From your recipes, pantry, and food cache")
    assert local_header_pos < local_pos < divider_pos


class TestOmittedSourceLabels:
    """_omitted_source_labels() — surfaces a silently unchecked Source filter
    box directly, rather than leaving a user to conclude a missing result is
    a ranking bug. Regression case: a user's Source filter was missing
    "recipe" (unchecked once, remembered as the sticky default everywhere),
    so a recipe match never appeared in any sort mode — with no on-page
    indication that a source was excluded at all."""

    def test_all_sources_checked_returns_nothing_omitted(self):
        assert backend._omitted_source_labels(list(backend._SEARCH_SOURCE_FILTERS)) == []

    def test_missing_source_reported_uppercase(self):
        sources = [s for s in backend._SEARCH_SOURCE_FILTERS if s != "recipe"]
        assert backend._omitted_source_labels(sources) == ["RECIPE"]

    def test_multiple_missing_sources_reported_in_filter_order(self):
        sources = [s for s in backend._SEARCH_SOURCE_FILTERS if s not in ("cache", "usda", "off")]
        assert backend._omitted_source_labels(sources) == ["CACHE", "USDA", "OFF"]


def test_food_search_shows_omitted_sources_warning_next_to_sort_by(client: TestClient) -> None:
    resp = client.get("/food/search", params={"query": "chicken", "source": ["pantry", "cache"]})
    assert resp.status_code == 200
    assert "Omitted from search:" in resp.text
    assert "RECIPE" in resp.text.split("Omitted from search:")[1][:200]


def test_meal_view_shows_omitted_sources_warning_next_to_sort_by(client: TestClient, db_conn) -> None:
    meal_id = db_conn.execute(
        "INSERT INTO meals (name, meal_date) VALUES ('Lunch', '2026-01-01')"
    ).lastrowid
    db_conn.commit()
    resp = client.get(f"/meal/{meal_id}", params={"q": "chicken", "source": ["pantry", "cache"]})
    assert resp.status_code == 200
    assert "Omitted from search:" in resp.text


def test_search_source_filters_lead_with_usda_and_off(client: TestClient) -> None:
    """USDA and Open Food Facts are the two primary external sources — they
    must appear ahead of the smaller regional datasets (CoFID/AFCD/CIQUAL)
    and Canadian Nutrient File in the Source filter checkbox row."""
    filters = backend._SEARCH_SOURCE_FILTERS
    assert filters.index("usda") < filters.index("cofid")
    assert filters.index("off") < filters.index("cofid")
    assert filters.index("usda") < filters.index("afcd")
    assert filters.index("off") < filters.index("ciqual")


def test_compare_uncached_food_shows_add_button_then_caches(
    client: TestClient, cached_food, monkeypatch, db_conn,
) -> None:
    import usda as _usda
    from tests.conftest import SAMPLE_FOOD_DETAIL

    uncached_fdc_id = 999123
    monkeypatch.setattr(_usda, "get_food_detail", lambda *a, **kw: (_ for _ in ()).throw(Exception("offline")))

    resp = client.get(
        "/compare",
        params={"items": f"f{cached_food['fdcId']},f{uncached_fdc_id}"},
    )
    assert resp.status_code == 200
    assert "Add to food cache" in resp.text
    assert db_conn.execute("SELECT * FROM foods WHERE fdc_id = ?", (uncached_fdc_id,)).fetchone() is None

    fetched_detail = {**SAMPLE_FOOD_DETAIL, "fdcId": uncached_fdc_id}
    monkeypatch.setattr(_usda, "get_food_detail", lambda *a, **kw: fetched_detail)
    resp = client.post(
        "/compare/cache-food",
        data={"fdc_id": uncached_fdc_id,
              "items": f"f{cached_food['fdcId']},f{uncached_fdc_id}"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert db_conn.execute("SELECT * FROM foods WHERE fdc_id = ?", (uncached_fdc_id,)).fetchone() is not None

    resp = client.get(resp.headers["location"])
    assert "In food cache" in resp.text


def test_compare_save_load_rename_delete(client: TestClient, cached_food, second_cached_food, db_conn) -> None:
    resp = client.post(
        "/compare/save",
        data={"name": "My Comparison",
              "items": f"f{cached_food['fdcId']},f{second_cached_food['fdcId']}"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    row = db_conn.execute("SELECT * FROM saved_mixed_comparisons WHERE name = 'My Comparison'").fetchone()
    assert row is not None
    cmp_id = row["id"]

    resp = client.get(f"/compare/load/{cmp_id}", follow_redirects=False)
    assert resp.status_code == 303
    assert f"f{cached_food['fdcId']}" in resp.headers["location"]

    resp = client.post(
        "/compare/saved/rename", data={"cmp_id": cmp_id, "name": "Renamed Comparison"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    renamed = db_conn.execute("SELECT * FROM saved_mixed_comparisons WHERE id = ?", (cmp_id,)).fetchone()
    assert renamed["name"] == "Renamed Comparison"

    resp = client.post("/compare/saved/delete", data={"cmp_id": cmp_id}, follow_redirects=False)
    assert resp.status_code == 303
    assert db_conn.execute("SELECT * FROM saved_mixed_comparisons WHERE id = ?", (cmp_id,)).fetchone() is None


def test_unusable_protein_line_renders_for_incomplete_food(client: TestClient, db_conn):
    import json as _json
    nutrients = dict(SAMPLE_NUTRIENTS)
    nutrients["aa_lysine_g"] = 0.2  # force a limiting amino acid gap
    fdc_id = 999001
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Chicken, broilers or fryers, breast, meat only, raw", "SR Legacy", None, 100.0, "g", _json.dumps(nutrients), "[]"),
    )
    db_conn.commit()
    resp = client.get(f"/food/{fdc_id}", params={"amount": "100"})
    assert resp.status_code == 200
    html = resp.text
    assert "cannot be built into tissue" in html
    assert "unusable-protein-fate" in html
    # Numeric cross-check: the displayed grams and percent must agree with
    # each other and with the 31 g raw protein SAMPLE_NUTRIENTS carries at a
    # 100 g portion — not just that the line renders at all.
    m = re.search(r'([\d.]+)&thinsp;g \((\d+)%\) of that protein cannot be built', html)
    assert m is not None
    unusable_g, unusable_pct = float(m.group(1)), int(m.group(2))
    raw_protein_g = 31.0
    assert 0 < unusable_g < raw_protein_g
    assert unusable_pct == round(100 * unusable_g / raw_protein_g)


def test_food_detail_dcp_summary_line_percent_matches_grams(client: TestClient, db_conn):
    import json as _json
    nutrients = dict(SAMPLE_NUTRIENTS)
    nutrients["aa_lysine_g"] = 0.2  # force a limiting amino acid gap
    fdc_id = 999003
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Chicken, broilers or fryers, breast, meat only, raw", "SR Legacy", None, 100.0, "g", _json.dumps(nutrients), "[]"),
    )
    db_conn.commit()
    resp = client.get(f"/food/{fdc_id}", params={"amount": "100"})
    assert resp.status_code == 200
    html = resp.text
    m = re.search(r'([\d.]+)&thinsp;g digestible complete protein \(DCP\)</strong> &mdash; (\d+)% of ([\d.]+)&thinsp;g raw protein', html)
    assert m is not None
    dcp_g, pct, raw_g = float(m.group(1)), int(m.group(2)), float(m.group(3))
    assert raw_g == 31.0  # SAMPLE_NUTRIENTS protein_g at a 100 g portion
    assert 0 < dcp_g < raw_g
    assert pct == round(100 * dcp_g / raw_g)


def test_meal_and_day_sidebar_titles_show_the_running_dcp(client: TestClient, db_conn):
    """The Contents sidebar's page title on a meal page and its Full Day page
    carries the DCP so far ("all day — 23.4 g DCP"), and it is the same figure
    the Protein Summary shows."""
    import json as _json
    fdc_id = 999006
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Chicken, broilers or fryers, breast, meat only, raw", "SR Legacy", None, 100.0, "g",
         _json.dumps(dict(SAMPLE_NUTRIENTS)), "[]"),
    )
    db_conn.commit()
    resp = client.post("/meals/create", data={"name": "all day", "meal_date": "2026-11-30"},
                       follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    pattern = r'sb-page-title[^>]*>{}\s*<span class="sb-page-dcp"[^>]*>&mdash; ([\d.]+)&thinsp;g DCP</span>'
    # No items yet: no DCP, so the title stands alone.
    assert "sb-page-dcp" not in client.get(f"/meal/{meal_id}").text
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": fdc_id, "food_name": "Chicken breast", "portion_str": "100 g"},
                follow_redirects=False)
    html = client.get(f"/meal/{meal_id}").text
    m = re.search(pattern.format("all day"), html)
    assert m is not None
    assert f'<span class="ps-value">{m.group(1)}&thinsp;g</span>' in html
    day = client.get(f"/meal/{meal_id}/day").text
    m_day = re.search(pattern.format("Full Day — 2026-11-30"), day)
    assert m_day is not None and m_day.group(1) == m.group(1)
    # Alone that day: no day line. With a second meal, the sidebar opens
    # with the day's DCP, the Full Day page's figure, linking that page.
    assert 'id="sb-day-dcp"' not in html
    resp = client.post("/meals/create", data={"name": "second", "meal_date": "2026-11-30"},
                       follow_redirects=False)
    second = int(resp.headers["location"].split("?")[0].rsplit("/", 1)[-1])
    client.post(f"/meal/{second}/add", data={"fdc_id": fdc_id, "food_name": "Chicken breast", "portion_str": "50 g"},
                follow_redirects=False)
    html = client.get(f"/meal/{meal_id}").text
    nav = html.split('id="analysis-sidebar"', 1)[1]
    assert nav.index('id="sb-day-dcp"') < nav.index('class="sb-page-title" href="#analysis-content"')
    m_line = re.search(r'id="sb-day-dcp" href="/meal/(\d+)/day"[^>]*>Day \(2 meals\) <span class="sb-page-dcp">'
                       r'&mdash; ([\d.]+)&thinsp;g DCP', html)
    m_day = re.search(pattern.format("Full Day — 2026-11-30"), client.get(f"/meal/{meal_id}/day").text)
    assert m_line and int(m_line.group(1)) == meal_id and m_line.group(2) == m_day.group(1)
    assert float(m_line.group(2)) > float(m.group(1))


def test_recipe_sidebar_title_shows_the_dcp_of_one_serving(db_conn, client: TestClient):
    """A recipe's page and its Edit page show one serving's DCP after the
    name in the Contents sidebar ("— 7.2 g DCP (1 srvg)"), whatever the
    page's servings box says, and the two pages agree."""
    import json as _json
    fdc_id = 999007
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Chicken, broilers or fryers, breast, meat only, raw", "SR Legacy", None, 100.0, "g",
         _json.dumps(dict(SAMPLE_NUTRIENTS)), "[]"),
    )
    db_conn.commit()
    with _db.get_db() as conn:
        rid = _db.recipe_create(conn, "Sidebar DCP stew", "", 4, "Cook.")
        _db.recipe_add_ingredient(conn, rid, fdc_id, "Chicken breast", 400.0, "g")
    pattern = (r'sb-page-title[^>]*>Sidebar DCP stew\s*<span class="sb-page-dcp"[^>]*>'
               r'&mdash; ([\d.]+)&thinsp;g DCP \(1&nbsp;srvg\)</span>')
    one = re.search(pattern, client.get(f"/recipe/{rid}").text)
    assert one is not None
    per_srv = float(one.group(1))
    # 100 g of chicken a serving: some, but not all, of its 31 g protein.
    assert 0 < per_srv < 31.0
    two = re.search(pattern, client.get(f"/recipe/{rid}?servings=2").text)
    assert two is not None and float(two.group(1)) == per_srv
    edit = re.search(pattern, client.get(f"/recipe/{rid}/edit").text)
    assert edit is not None and float(edit.group(1)) == per_srv


def test_food_detail_explains_missing_dcp_without_aa_data(client: TestClient, db_conn):
    """A food with protein but no amino acid data has no DCP row; the
    Macronutrients table must say why rather than just leave it out — and
    a food with amino acid data must not get that note."""
    import json as _json
    no_aa = {k: v for k, v in SAMPLE_NUTRIENTS.items() if not k.startswith("aa_")}
    for fdc_id, nutrients in ((999004, no_aa), (999005, dict(SAMPLE_NUTRIENTS))):
        db_conn.execute(
            "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (fdc_id, f"Test food {fdc_id}", "SR Legacy", None, 100.0, "g", _json.dumps(nutrients), "[]"),
        )
    db_conn.commit()
    note = "No Digestible Complete Protein (DCP) row, and no DIAAS"
    assert note in client.get("/food/999004").text
    assert note not in client.get("/food/999005").text


def test_nutrient_table_shows_dcp_row_and_color_legend(client: TestClient, db_conn):
    """Weekly-sweep gap: the (Digestible Complete Protein) row added to
    every nutrient table, and the %-of-target color legend added alongside
    it, had no regression test at all."""
    import json as _json
    nutrients = dict(SAMPLE_NUTRIENTS)
    fdc_id = 999004
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Chicken, broilers or fryers, breast, meat only, raw", "SR Legacy", None, 100.0, "g", _json.dumps(nutrients), "[]"),
    )
    db_conn.commit()
    resp = client.get(f"/food/{fdc_id}", params={"amount": "100"})
    assert resp.status_code == 200
    html = resp.text
    assert "(Digestible Complete Protein)" in html
    assert "dcp-row" in html
    assert "Legend" in html
    assert "rda-met" in html or "rda-near" in html or "rda-low" in html


def test_nutrient_table_indents_carb_and_fat_subtypes(client: TestClient, db_conn):
    """Fiber/Sugar are subsets of Carbohydrates, not additional to it, and the
    three fat types are subsets of Total Fat — the nutrient table now marks
    those rows with the subtype-row CSS class (indented) rather than showing
    them as flat, same-looking rows."""
    import json as _json
    nutrients = dict(SAMPLE_NUTRIENTS)
    nutrients.update({
        "fiber_g": 5.0, "sugar_g": 6.0,
        "mono_fat_g": 3.0, "poly_fat_g": 3.0,
    })
    fdc_id = 999005
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Chicken, broilers or fryers, breast, meat only, raw", "SR Legacy", None, 100.0, "g", _json.dumps(nutrients), "[]"),
    )
    db_conn.commit()
    resp = client.get(f"/food/{fdc_id}", params={"amount": "100"})
    assert resp.status_code == 200
    html = resp.text
    assert html.count("subtype-row") == 5  # Fiber, Sugars, Saturated/Mono/Polyunsaturated Fat
    for label in ("Fiber", "Sugars", "Saturated Fat", "Monounsaturated Fat", "Polyunsaturated Fat"):
        assert label in html
    # Carbohydrate and Total Fat themselves are the parent rows, not subtypes.
    carb_row = re.search(r'<tr class="[^"]*">\s*<td>Carbohydrate</td>', html)
    assert carb_row is not None and "subtype-row" not in carb_row.group(0)
    # Each subtype directly follows its own parent, or the indent nests it
    # under the wrong one (Fiber used to follow Total Fat).
    order = [html.index(f"<td>{label}</td>") for label in (
        "Carbohydrate", "Fiber", "Sugars", "Total Fat",
        "Saturated Fat", "Monounsaturated Fat", "Polyunsaturated Fat")]
    assert order == sorted(order)


def test_home_page_layout(client: TestClient) -> None:
    """Disclaimer box, then (conditional notices), then the title, the
    one-line description and the two status lines, then the build line at
    the bottom. No manual Preface excerpt."""
    from version import RELEASE_VERSION

    resp = client.get("/")
    t = resp.text
    assert "NuMa is not medical advice" in t
    assert "<article" not in t
    assert "continued at" not in t
    build = f"NutriMagnus {RELEASE_VERSION} (build"
    assert (t.index("NuMa is not medical advice") < t.index("Welcome to NutriMagnus")
            < t.index("A nutritional analysis tool powered by six nutritional databases")
            < t.index(build))


def test_manual_update_banner_hidden_while_program_update_available(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A program update brings its own manual, so the separate manual-update
    banner is left out while the program-update banner is showing."""
    from numa_app.services import manual_update as _mu
    from numa_app.services import update_check as _update_check

    monkeypatch.setattr(_mu, "check_for_manual_update", lambda *a, **kw: {
        "stamp": "2099-01-01:0000", "requires_program": "2099-01-01:0000",
        "program_too_old": True, "url": _mu.RELEASE_PAGE_URL})
    monkeypatch.setattr(_update_check, "check_for_update", lambda *a, **kw: {
        "tag": "v2099-01-01-0000",
        "url": "https://github.com/tom-cloyd/NutriMagnus/releases/tag/v2099-01-01-0000"})
    resp = client.get("/")
    assert "UPDATE AVAILABLE:" in resp.text
    assert "NEW USER MANUAL AVAILABLE:" not in resp.text


def test_unusable_protein_line_absent_for_complete_food(client: TestClient, db_conn):
    import json as _json
    fdc_id = 999002
    # Milk maps to a true digestibility of 1.00 in diaas.get_digestibility()'s
    # curated table (unlike e.g. chicken's 0.96), so with a fully complete
    # amino acid profile (borrowed from chicken breast — the digestibility
    # lookup only reads the food name) DCP should equal raw protein exactly.
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, brand, serving_size, serving_unit, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (fdc_id, "Milk, whole, 3.25% milkfat", "SR Legacy", None, 100.0, "g", _json.dumps(SAMPLE_NUTRIENTS), "[]"),
    )
    db_conn.commit()
    resp = client.get(f"/food/{fdc_id}", params={"amount": "100"})
    assert resp.status_code == 200
    # A digestibility of 1.00 with a complete amino acid profile leaves
    # unusable_g at 0, and the line must be suppressed entirely — not shown
    # as "0.0 g (0%)".
    assert "cannot be built into tissue" not in resp.text


def test_recipe_complement_shows_per_serving_note(client: TestClient) -> None:
    """Recipe-page complement suggestions note the whole-batch scaling and show
    a per-serving equivalent alongside the whole-batch grams, since suggestion
    amounts are sized to the recipe's full total across all servings."""
    low_lysine = dict(SAMPLE_NUTRIENTS)
    low_lysine["aa_lysine_g"] = 0.6
    fdc_id = 900010

    with _db.get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO foods (fdc_id, name, data_type, nutrients_json) VALUES (?, ?, ?, ?)",
            (fdc_id, "Low-lysine recipe test food", "SR Legacy", json.dumps(low_lysine)),
        )
        conn.commit()
        rid = _db.recipe_create(conn, "Per-serving note test recipe", "", 4, "")
        _db.recipe_add_ingredient(conn, rid, fdc_id, "Low-lysine recipe test food", 300.0, "g", None)
        conn.commit()

    resp = client.get(f"/recipe/{rid}")
    assert resp.status_code == 200
    assert "Protein Complement Suggestions" in resp.text
    assert "sized to the whole recipe" in resp.text
    assert "per serving" in resp.text


# ---------------------------------------------------------------------------
# End-to-end coverage for the /food/custom-profiles/{fdc_id}/copy-aa route —
# item #3 ("cross-source data plausibility") from the 2026-08-28 testing
# discussion, part 2: since CoFID and CIQUAL structurally carry no amino-acid
# data at all (see user-manual.md Part 2E), and Open Food Facts branded items
# rarely do either, this route (backed by
# numa_app/services/aa_estimate.estimate_aa — see its own property tests in
# tests/test_estimate_aa_properties.py) is the ONLY way a food from those
# sources ever ends up with usable AA data. That makes this route load-
# bearing for roughly half of numa's data sources, not a minor convenience
# feature, so it gets its own real route-level test rather than relying on
# estimate_aa()'s unit tests alone to imply the wiring around it works.
# ---------------------------------------------------------------------------

def test_copy_aa_estimates_amino_acids_for_source_with_no_native_aa_data(
    client: TestClient, cached_food, db_conn
) -> None:
    """Simulates the exact scenario a CoFID/CIQUAL food is in: a cached food
    with real protein_g but no amino acid data at all. Using the /copy-aa
    route to borrow AA data from a food that DOES have it (here, the
    standard `cached_food` chicken-breast fixture, same shape as a real USDA
    entry) must leave the target with a full, correctly-scaled AA profile
    and a source note documenting where the estimate came from."""
    # A CoFID-shaped food: has protein and macros, but zero AA fields —
    # exactly what cofid_lookup.py / ciqual_lookup.py return today.
    no_aa_fdc_id = 900001
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?, ?, 'CoFID', ?, '[]')",
        (no_aa_fdc_id, "Cheddar cheese, CoFID sample", json.dumps({
            "protein_g": 25.0, "calories": 400.0, "fat_g": 34.0,
        })),
    )
    db_conn.commit()

    resp = client.post(
        f"/food/custom-profiles/{no_aa_fdc_id}/copy-aa",
        data={"source_fdc_id": cached_food["fdcId"], "off_code": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "aa_applied=ok" in resp.headers["location"]

    row = db_conn.execute(
        "SELECT nutrients_json, notes, user_drafted FROM foods WHERE fdc_id = ?",
        (no_aa_fdc_id,),
    ).fetchone()
    updated_nutrients = json.loads(row["nutrients_json"])

    # The target's own protein_g (25.0) vs the chicken source's (31.0 per
    # SAMPLE_NUTRIENTS in conftest.py) gives a scale factor of 25/31.
    expected_factor = 25.0 / SAMPLE_NUTRIENTS["protein_g"]
    assert updated_nutrients["aa_leucine_g"] == pytest.approx(
        SAMPLE_NUTRIENTS["aa_leucine_g"] * expected_factor, rel=1e-4
    )
    assert updated_nutrients["aa_lysine_g"] == pytest.approx(
        SAMPLE_NUTRIENTS["aa_lysine_g"] * expected_factor, rel=1e-4
    )
    # Non-AA fields the target already had must survive untouched.
    assert updated_nutrients["calories"] == 400.0
    assert updated_nutrients["protein_g"] == 25.0

    assert "estimated by scaling from" in row["notes"]
    assert row["user_drafted"] == 1

    # And the edit page itself should render the applied AA data without error.
    edit_resp = client.get(f"/food/custom-profiles/{no_aa_fdc_id}/edit")
    assert edit_resp.status_code == 200


def test_copy_aa_shows_error_flag_when_source_has_no_aa_data(
    client: TestClient, db_conn
) -> None:
    """Mirror case: if the CHOSEN source also has no AA data (e.g. the user
    picked another CoFID food by mistake), the route must redirect with an
    error flag rather than silently writing empty/zero AA data."""
    target_id, source_id = 900002, 900003
    for fdc_id, name in ((target_id, "Target, no AA"), (source_id, "Source, no AA")):
        db_conn.execute(
            "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
            "VALUES (?, ?, 'CoFID', ?, '[]')",
            (fdc_id, name, json.dumps({"protein_g": 10.0})),
        )
    db_conn.commit()

    resp = client.post(
        f"/food/custom-profiles/{target_id}/copy-aa",
        data={"source_fdc_id": source_id, "off_code": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "aa_applied=error" in resp.headers["location"]

    row = db_conn.execute(
        "SELECT nutrients_json FROM foods WHERE fdc_id = ?", (target_id,)
    ).fetchone()
    # Target's nutrients must be unchanged — no AA keys introduced.
    unchanged = json.loads(row["nutrients_json"])
    assert unchanged == {"protein_g": 10.0}


def test_oxalate_link_page_renders_and_finds_candidates(client: TestClient, cached_food) -> None:
    """Regression: this route didn't exist at all until 2026-09-13 -- the
    "correct if wrong" link on food pages 404'd for every user since the
    oxalate-reporting feature's original commit."""
    resp = client.get(f"/food/{cached_food['fdcId']}/oxalate-link", params={"q": "spinach"})
    assert resp.status_code == 200
    assert "Spinach, Raw" in resp.text
    assert "Correct oxalate match" in resp.text


def test_oxalate_link_page_explains_its_candidate_rows(client: TestClient, cached_food) -> None:
    """A candidate row is a serving size, two possible units, a category and an
    evidence flag on one line, so the page has to say what they mean -- and each
    row has to show the group and whether the value was measured or estimated."""
    resp = client.get(f"/food/{cached_food['fdcId']}/oxalate-link", params={"q": "spinach"})
    assert "Reading a reference entry" in resp.text
    assert "/manual#oxalate-categories" in resp.text
    assert "/manual#oxalate-what-is-stored" in resp.text
    # Spinach, Raw is directly measured and has no per-100g figure.
    assert "measured in this food" in resp.text
    assert "per-serving only" in resp.text
    assert "Vegetables" in resp.text


def test_food_page_says_whether_oxalate_value_was_measured(client: TestClient, cached_food) -> None:
    """Estimated and directly-measured oxalate values carry different weight, and
    the reference table distinguishes them, so a food's page must not show both
    the same way."""
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/{fdc_id}/oxalate-link", data={"choice": "429"}, follow_redirects=False)
    detail = client.get(f"/food/{fdc_id}")
    assert "value measured in this food" in detail.text
    assert "/manual#oxalate-measured" in detail.text


def test_oxalate_link_page_404s_for_unknown_food(client: TestClient) -> None:
    resp = client.get("/food/999999999/oxalate-link")
    assert resp.status_code == 404


def test_oxalate_link_post_saves_confirmed_match(client: TestClient, cached_food, db_conn) -> None:
    fdc_id = cached_food["fdcId"]
    resp = client.post(f"/food/{fdc_id}/oxalate-link", data={"choice": "429"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/food/{fdc_id}"

    link = db_conn.execute(
        "SELECT * FROM oxalate_links WHERE fdc_id = ?", (fdc_id,)
    ).fetchone()
    assert link["oxalate_food_id"] == 429
    assert link["user_confirmed"] == 1
    assert link["no_match"] == 0

    # The food page should now show the corrected reference as confirmed.
    detail = client.get(f"/food/{fdc_id}")
    assert "Spinach, Raw" in detail.text
    assert "auto-matched" not in detail.text


def test_oxalate_link_post_saves_no_match(client: TestClient, cached_food, db_conn) -> None:
    fdc_id = cached_food["fdcId"]
    resp = client.post(f"/food/{fdc_id}/oxalate-link", data={"choice": "no_match"}, follow_redirects=False)
    assert resp.status_code == 303

    link = db_conn.execute(
        "SELECT * FROM oxalate_links WHERE fdc_id = ?", (fdc_id,)
    ).fetchone()
    assert link["no_match"] == 1
    assert link["oxalate_food_id"] is None


def test_oxalate_qualitative_list_sorted_high_to_low_then_alphabetical(monkeypatch) -> None:
    """The 'Categorical report only' anti-nutrients list on meal/recipe pages
    must be sorted by oxalate category (high to low), then alphabetically by
    food name within each category — previously it was left in whatever
    order the ingredients happened to be listed in."""
    import oxalate as _ox

    monkeypatch.setattr(_ox, "is_available", lambda: True)

    # Every item lands in the qualitative branch: a volume-based serving
    # (density unknown) with only mg_per_serving data, no mg_per_100g.
    fake_info = {
        1: {"mg_per_100g": None, "mg_per_serving": 5.0, "serving_size": "1 cup", "category": "low", "confirmed": True},
        2: {"mg_per_100g": None, "mg_per_serving": 5.0, "serving_size": "1 cup", "category": "very high", "confirmed": True},
        3: {"mg_per_100g": None, "mg_per_serving": 5.0, "serving_size": "1 cup", "category": "moderate", "confirmed": True},
        4: {"mg_per_100g": None, "mg_per_serving": 5.0, "serving_size": "1 cup", "category": "very high", "confirmed": True},
        5: {"mg_per_100g": None, "mg_per_serving": 5.0, "serving_size": "1 cup", "category": "low", "confirmed": True},
    }
    names = {1: "Spinach", 2: "Zucchini", 3: "Almonds", 4: "Beets", 5: "Apples"}
    monkeypatch.setattr(backend, "_oxalate_info", lambda fdc_id, name: fake_info[fdc_id])
    monkeypatch.setattr(backend, "_serving_str_to_grams", lambda s: None)  # not a weight → stays qualitative

    items = [{"fdc_id": fdc_id, "food_name": name, "amount_g": 100} for fdc_id, name in names.items()]
    result = backend._oxalate_for_items(items)

    assert [row["name"] for row in result["qualitative"]] == [
        "Beets", "Zucchini",   # very high, alphabetical
        "Almonds",             # moderate
        "Apples", "Spinach",   # low, alphabetical
    ]


def test_oxalate_qualitative_list_deduplicates_repeated_food(monkeypatch) -> None:
    """The same food appearing more than once in a meal/recipe (e.g. used in
    two sub-recipes) must only show up once in the qualitative list, since
    it's a category, not a summed quantity — a repeat here would just be
    visual noise, not a second data point."""
    import oxalate as _ox

    monkeypatch.setattr(_ox, "is_available", lambda: True)
    monkeypatch.setattr(
        backend, "_oxalate_info",
        lambda fdc_id, name: {
            "mg_per_100g": None, "mg_per_serving": 5.0, "serving_size": "1 cup",
            "category": "high", "confirmed": True,
        },
    )
    monkeypatch.setattr(backend, "_serving_str_to_grams", lambda s: None)

    # Same fdc_id twice (two uses of the same cached food), plus a food with
    # no fdc_id (a manually-typed pantry-style entry) repeated by name twice.
    items = [
        {"fdc_id": 42, "food_name": "Spinach", "amount_g": 100},
        {"fdc_id": 42, "food_name": "Spinach", "amount_g": 50},
        {"fdc_id": None, "food_name": "Rhubarb", "amount_g": 100},
        {"fdc_id": None, "food_name": "rhubarb", "amount_g": 100},
    ]
    result = backend._oxalate_for_items(items)

    assert [row["name"] for row in result["qualitative"]] == ["Rhubarb", "Spinach"]


def test_oxalate_quantitative_rows_sum_repeated_food(monkeypatch) -> None:
    """Two servings of the same recipe (or a food logged twice) must produce
    one summed quantitative row per food, not one row per occurrence — and
    the no-data list must not repeat a name either."""
    import oxalate as _ox

    monkeypatch.setattr(_ox, "is_available", lambda: True)
    monkeypatch.setattr(
        backend, "_oxalate_info",
        lambda fdc_id, name: None if name == "Water" else {
            "mg_per_100g": 10.0, "mg_per_serving": None, "serving_size": None,
            "category": "moderate", "confirmed": True,
        },
    )

    items = [
        {"fdc_id": 42, "food_name": "Spinach", "amount_g": 100},
        {"fdc_id": 42, "food_name": "Spinach", "amount_g": 50},
        {"fdc_id": 7, "food_name": "Water", "amount_g": 100},
        {"fdc_id": 7, "food_name": "Water", "amount_g": 100},
    ]
    result = backend._oxalate_for_items(items)

    assert result["rows"] == [{
        "name": "Spinach", "fdc_id": 42, "amount_g": 150.0, "mg": 15.0,
        "category": "moderate", "confirmed": True,
    }]
    assert result["total_mg"] == 15.0
    assert result["missing"] == ["Water"]


def test_recent_days_protein_leads_and_calories_now_optional(client: TestClient, cached_food) -> None:
    """Protein is Recent Days' one truly mandatory column and comes first,
    ahead of Day DCP — Calories/Carbs/Fiber used to be mandatory too but are
    now ordinary Settings-picker choices like any other nutrient (see
    MANDATORY_DAY_COLUMNS/MEALS_LIST_FIXED_KEYS in meal_list_columns.py)."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    r = client.get("/summary")
    assert r.status_code == 200
    text = r.text
    # Column order: Protein header should appear before Day DCP header
    protein_pos = text.index(">Protein<")
    dcp_pos = text.index(">Day DCP<")
    assert protein_pos < dcp_pos, "Protein should come before Day DCP"
    # The date itself links to that day's analysis (no separate link column)
    assert f'<a href="/summary/{today}" title="Full nutrient analysis for {today}">{today}</a>' in text

    # Settings section 8 should now list Calories as pickable
    r2 = client.get("/settings")
    assert 'name="pos_calories"' in r2.text
    assert 'name="pos_protein_g"' in r2.text


def test_recent_days_shows_complete_column(client: TestClient, cached_food) -> None:
    """The Recent Days table (Daily Summary / /summary landing page) had no
    way to see, per date, whether every meal logged that day is marked
    complete — the only place that showed was Meals & Log, one meal at a
    time. A Complete column now flags an incomplete day with a link that
    jumps to Meals & Log around that date to find and complete it."""
    today = datetime.date.today().isoformat()
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()

    resp = client.post("/meals/create", data={"name": "Incomplete Meal", "meal_date": today}, follow_redirects=False)
    incomplete_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{incomplete_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    resp = client.post("/meals/create", data={"name": "Complete Meal", "meal_date": yesterday}, follow_redirects=False)
    complete_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{complete_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.post(f"/meal/{complete_id}/complete", follow_redirects=False)

    r = client.get("/summary")
    assert r.status_code == 200
    assert ">Complete<" in r.text
    # Isolate each date's actual table row (not the unrelated "Today's
    # summary" link elsewhere on the page, which also contains today's date).
    def _row_for(date: str) -> str:
        m = re.search(rf'<tr[^>]*>\s*<td[^>]*><a [^>]*>{date}</a></td>.*?</tr>', r.text, re.DOTALL)
        assert m, f"no table row found for {date}"
        return m.group(0)
    today_row = _row_for(today)
    yesterday_row = _row_for(yesterday)
    # Today's row (incomplete meal) links to Meals & Log to fix it; it has no checkmark.
    assert f'href="/meals?date={today}"' in today_row
    assert "&#10003;" not in today_row
    # Yesterday's row (all meals complete) shows a checkmark, no fix-it link.
    assert f'href="/meals?date={yesterday}"' not in yesterday_row
    assert "&#10003;" in yesterday_row


def test_recent_days_shows_pct_goal_for_every_nutrient_column(client: TestClient, cached_food) -> None:
    """Every nutrient column on Recent Days -- the mandatory Protein column
    and any extra column picked in Settings -- gets its own "% Goal" column
    (that date's own pinned profile's RDA/target/limit for that nutrient),
    not just Day DCP. Previously only Day DCP had a %/goal pair."""
    client.post("/settings/meal-nutrients", data={"pos_sodium_mg": "1"}, follow_redirects=False)

    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Dinner", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.get(f"/meal/{meal_id}")  # triggers the nutrient-snapshot compute Recent Days reads

    r = client.get("/summary")
    assert r.status_code == 200
    text = r.text
    # Header: one "% / Goal" per nutrient column -- mandatory Protein and the
    # picked Sodium column (Day DCP's own %goal column is separate and only
    # appears once a day's DCP has actually been computed).
    assert text.count('<small class="muted">Goal</small>') == 2

    def _row_for(date: str) -> str:
        m = re.search(rf'<tr[^>]*>\s*<td[^>]*><a [^>]*>{date}</a></td>.*?</tr>', text, re.DOTALL)
        assert m, f"no table row found for {date}"
        return m.group(0)
    row = _row_for(today)
    # Both the mandatory Protein column and the picked Sodium column show a
    # real percentage (not a bare "—"), each followed by its goal amount in
    # parens on the second line.
    assert re.search(r'rda-\w+">\d+%</span><br>\s*<small class="muted">\(', row)
    assert row.count('rda-') >= 2


def test_nutrient_plot_home_page_toggle_is_prominent(client: TestClient, cached_food) -> None:
    """The "Show on Home page" control was easy to miss as a plain checkbox
    buried below the download/print buttons — it's now a highlighted alert
    box, and switches to a confirmation state once on."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=calories")
    assert "alert-info" in r.text
    assert "Show on Home page" in r.text

    import html
    import re
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', r.text).group(1))
    r2 = client.post("/summary/nutrient-plot/home-pref", data={"qs": qs, "enabled": "1"}, follow_redirects=True)
    assert "alert-success" in r2.text
    assert "On Home page" in r2.text


def test_nutrient_plot_plot_button_and_wording(client: TestClient, cached_food) -> None:
    """The Plot button and the Home-page toggle sit on the same line as the
    Days back / Highlight nutrient options — associated with the main form
    via the HTML5 form="" attribute, and (for the toggle checkboxes) with a
    separate out-of-tree home-pref form the same way — rather than buried
    below the whole page."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=protein_g")
    text = r.text
    assert 'id="nutrient-plot-form"' in text
    assert 'form="nutrient-plot-form"' in text
    assert 'id="home-pref-form"' in text
    assert 'form="home-pref-form"' in text
    assert "Per-nutrient scaling factors" in text
    assert "step 2" not in text
    assert "Highlight nutrient (make red)" in text
    # Plot button/toggle sit before the Per-nutrient scaling section, on the
    # same options row as Highlight nutrient — not after the closing </form>.
    scaling_section = text.index("Per-nutrient scaling factors")
    plot_btn = text.index('form="nutrient-plot-form"')
    assert plot_btn < scaling_section
    assert "alert-info" in text or "alert-success" in text


def test_nutrient_plot_clear_nutrients_button_and_gap_note(client: TestClient) -> None:
    """The "Clear all nutrient checkmarks" control and the always-visible
    note explaining that only days with no logged meal leave a gap (not
    incomplete-but-logged days) are both present regardless of whether a
    plot is currently showing."""
    r = client.get("/summary/nutrient-plot")
    text = r.text
    assert 'id="clear-nutrient-checkmarks"' in text
    assert "Clear all nutrient checkmarks" in text
    assert "A day with no meal logged at all shows as a break in the line" in text


def test_nutrient_plot_scale_factor_auto_link(client: TestClient, cached_food) -> None:
    """The "Auto" link next to Scale factor only shows once a value has
    actually been set (nothing to reset to auto otherwise) — clicking it
    clears just that field via JS and re-submits the rest of the form
    unchanged, rather than requiring the user to clear everything."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    # No scale_factor set -> no Auto link
    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=protein_g")
    assert 'id="scale-factor-auto"' not in r.text

    # scale_factor explicitly set -> Auto link appears
    r2 = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=protein_g&scale_factor=3.5")
    assert 'id="scale-factor-auto"' in r2.text


# The opening words of the Home page's "you could plot this" nudge
# (web/templates/home.html), used to tell that notice apart from every other
# mention of the Nutrient Plot on that page.
NUTRIENT_PLOT_NOTICE = "You can plot nutrients"


def test_home_page_nutrient_plot_notice(client: TestClient, cached_food) -> None:
    """A brief notice pointing to Nutrient Plot only shows once there's
    actually something to plot (a logged meal) and only until the user has
    already put a plot on the home page — no point nudging them again."""
    # No meals logged yet -> no notice
    r = client.get("/")
    assert NUTRIENT_PLOT_NOTICE not in r.text

    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    # Meals logged, no home plot yet -> notice shows, with both links
    r2 = client.get("/")
    assert NUTRIENT_PLOT_NOTICE in r2.text
    assert "#nutrient-plot" in r2.text
    assert 'href="/summary/nutrient-plot"' in r2.text

    # Once a plot is actually shown on the home page, the nudge goes away
    import html
    import re
    plot_resp = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=protein_g")
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', plot_resp.text).group(1))
    client.post("/summary/nutrient-plot/home-pref", data={"qs": qs, "enabled": "1"}, follow_redirects=False)
    r3 = client.get("/")
    assert NUTRIENT_PLOT_NOTICE not in r3.text


def test_home_page_plot_notes_rolling_to_complete_day(client: TestClient, cached_food) -> None:
    """The Home page's saved plot silently drops any day with an incomplete
    meal (and everything after it) whenever "Roll to last complete day" is
    on — the plot image itself gives no hint this is happening, so the Home
    page must say so explicitly, with a link to Meals & Log to fix it. The
    note is specific to that toggle: a plot saved without "rolling" doesn't
    have this behavior, so it shouldn't show the note."""
    import html
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    plot_resp = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=protein_g")
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', plot_resp.text).group(1))

    # Without rolling -> no caveat note.
    client.post("/summary/nutrient-plot/home-pref", data={"qs": qs, "enabled": "1"}, follow_redirects=False)
    r_no_rolling = client.get("/")
    assert "ends on the most recent day whose meals" not in r_no_rolling.text

    # With rolling -> caveat note appears, linking to Meals & Log.
    client.post("/summary/nutrient-plot/home-pref",
                data={"qs": qs, "enabled": "1", "rolling": "1"}, follow_redirects=False)
    r_rolling = client.get("/")
    assert "ends on the most recent day whose meals" in r_rolling.text
    assert 'href="/meals"' in r_rolling.text
    # Full page width, like the plot above it.
    assert 'style="width:88%;max-width:88%"><small>This plot ends on' in r_rolling.text


def test_smoothing_note_under_home_and_plot_page(client: TestClient, cached_food) -> None:
    """Both pages that show the plot say how it was smoothed. With no meals
    logged before the plot's first day there's nothing to borrow, so the note
    says the start is less smoothed; nothing at all with smoothing off."""
    import html
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.post(f"/meal/{meal_id}/complete")   # only complete days are plotted

    page = client.get("/summary/nutrient-plot?nutrients=protein_g&smoothing=7").text
    assert "How this plot is smoothed" in page and "the 6 logged days before it" in page
    assert "no meals are logged before the plot&rsquo;s first day" in page and "first day plotted is" in page
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', page).group(1))
    client.post("/summary/nutrient-plot/home-pref", data={"qs": qs, "enabled": "1"}, follow_redirects=False)
    home = client.get("/").text
    assert "How this plot is smoothed" in home and "(7-day smoothing)" in home

    page = client.get("/summary/nutrient-plot?nutrients=protein_g&smoothing=0").text
    assert "How this plot is smoothed" not in page


def test_smoothing_borrows_logged_days_before_the_plot(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first plotted points are averaged with logged days from before the
    plot's start (read, not drawn), so they're smoothed like the rest; when
    too few earlier days exist, `short` says how many points fall short."""
    logged = ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-05"]
    values = {d: float(i + 1) for i, d in enumerate(logged)}       # 1, 2, 3, 4, 5
    monkeypatch.setattr(backend._db, "meal_dates_with_bcp",
                        lambda conn, limit=0: [{"meal_date": d, "day_bcp": None} for d in logged])
    monkeypatch.setattr(backend._db, "meal_dates_with_incomplete", lambda conn: set())
    monkeypatch.setattr(backend, "_nutrient_plot_raw_series",
                        lambda conn, chosen, dates, hk: [{"key": "protein_g", "x": dates,
                                                          "y": [values[d] for d in dates]}])
    series, info = backend._smoothed_plot_series(None, ["protein_g"], logged[3:], None, 3)
    assert series[0]["x"] == logged[3:]
    assert series[0]["y"] == [pytest.approx(3.0), pytest.approx(4.0)]   # (2+3+4)/3, (3+4+5)/3
    assert {k: info[k] for k in ("window", "lead_days", "lead_from", "short")} == \
        {"window": 3, "lead_days": 2, "lead_from": "2026-09-02", "short": 0}

    series, info = backend._smoothed_plot_series(None, ["protein_g"], logged[1:], None, 4)
    assert series[0]["y"][0] == pytest.approx(1.5)                       # only one earlier day: (1+2)/2
    assert {k: info[k] for k in ("window", "lead_days", "lead_from", "short")} == \
        {"window": 4, "lead_days": 1, "lead_from": "2026-09-01", "short": 2}


def test_plot_breaks_at_missing_days_and_smooths_over_available_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every calendar day in the span is on the axis; a day with nothing
    logged, or (rolling mode) one with an incomplete meal, is nan — a break
    in the line — and the trailing average uses the days that have data as
    if the missing ones weren't there."""
    import math
    logged = ["2026-09-01", "2026-09-02", "2026-09-04", "2026-09-05"]   # 09-03: nothing logged
    values = {"2026-09-01": 1.0, "2026-09-02": 2.0, "2026-09-04": 4.0, "2026-09-05": 99.0}
    monkeypatch.setattr(backend._db, "meal_dates_with_bcp",
                        lambda conn, limit=0: [{"meal_date": d, "day_bcp": None} for d in logged])
    monkeypatch.setattr(backend._db, "meal_dates_with_incomplete", lambda conn: {"2026-09-05"})
    monkeypatch.setattr(backend, "_nutrient_plot_raw_series",
                        lambda conn, chosen, dates, hk: [{"key": "protein_g", "x": dates,
                                                          "y": [values[d] for d in dates]}])
    series, info = backend._smoothed_plot_series(None, ["protein_g"], logged, None, 2, rolling=True)
    assert series[0]["x"] == ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"]
    y = series[0]["y"]
    assert y[0] == pytest.approx(1.0) and y[1] == pytest.approx(1.5)
    assert math.isnan(y[2])                                   # the break
    assert y[3] == pytest.approx(3.0)                         # (2 + 4) / 2: the gap isn't counted
    assert info["gap_days"] == 1 and info["skipped_incomplete"] == 1 and info["plotted_days"] == 3

    # Without "always end on the last complete day", incomplete days are plotted.
    series, info = backend._smoothed_plot_series(None, ["protein_g"], logged, None, 2, rolling=False)
    assert series[0]["x"][-1] == "2026-09-05" and series[0]["y"][-1] == pytest.approx(51.5)   # (4 + 99) / 2


def test_nutrient_plot_rolling_end_date(client: TestClient, cached_food) -> None:
    """"Roll to last complete day" strips any frozen anchor_date from the
    saved home-page querystring and adds rolling=1, and the image endpoint
    then excludes today's (incomplete) data from the plotted range."""
    import html
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=calories")
    assert "Roll to last complete day" in r.text
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', r.text).group(1))

    r2 = client.post("/summary/nutrient-plot/home-pref",
                      data={"qs": qs, "enabled": "1", "rolling": "1"}, follow_redirects=True)
    assert r2.status_code == 200
    assert "rolling=1" in str(r2.url)
    assert "anchor_date" not in str(r2.url)
    assert "checked" in r2.text

    # Only meal logged is "today", and rolling excludes today (ends
    # yesterday) — so no data falls in range, confirming the filter works.
    img = client.get("/summary/nutrient-plot/image?nutrients=dcp&rolling=1")
    assert img.status_code == 404

    home = client.get("/")
    assert "rolling=1" in home.text


def test_nutrient_plot_rolling_includes_today_once_marked_complete(client: TestClient, cached_food) -> None:
    """Regression: "Roll to last complete day" used to always resolve to
    calendar-yesterday, on the assumption that today's meals are never done
    yet. Once today's meal is actually marked complete, today IS the last
    complete day and rolling should include it, not skip straight past it."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.post(f"/meal/{meal_id}/complete", follow_redirects=False)

    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=calories&rolling=1")
    assert r.status_code == 200
    assert f'value="{today}"' in r.text

    img = client.get("/summary/nutrient-plot/image?nutrients=dcp&rolling=1")
    assert img.status_code == 200


def test_nutrient_plot_image_renders_goal_lines(client: TestClient, cached_food) -> None:
    """The plot image endpoint succeeds when the active profile gives chosen
    nutrients a goal value (Day DCP's protein RDA, plus a user-configured
    Optimal target) — exercising the dashed-goal-line/subtitle code path
    end to end, not just checking it doesn't raise on nutrients with no
    goal at all."""
    profile = _profile.load_profile()
    profile.optimal_targets = {"calories": 2200.0}
    _profile.save_profile(profile)

    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.post(f"/meal/{meal_id}/complete")   # only complete days are plotted

    img = client.get("/summary/nutrient-plot/image?nutrients=dcp&nutrients=calories")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"


def test_coinciding_goal_lines_each_stay_visible(monkeypatch) -> None:
    """Two series whose goals land at (nearly) the same height after scaling
    (seen live: Calories 2424 ÷28.5 = 85.05 against the DCP goal 85.1) used
    to draw one dashed line over the other, so one goal vanished. They now
    share the height in interleaved dashes — one line per series, each in
    its own color, with dash offsets that don't overlap."""
    import matplotlib.axes
    from numa_app.services import plotting

    calls = []
    real = matplotlib.axes.Axes.axhline
    monkeypatch.setattr(matplotlib.axes.Axes, "axhline",
                        lambda self, *a, **kw: calls.append(kw) or real(self, *a, **kw))
    x = ["2026-11-01", "2026-11-02"]
    plotting.line_plot_image([
        {"x": x, "y": [60.0, 90.0], "label": "A", "color": "#ff0000", "goal": 85.1},
        {"x": x, "y": [70.0, 100.0], "label": "B", "color": "#00ff00", "goal": 85.05},
        {"x": x, "y": [10.0, 30.0], "label": "C", "color": "#0000ff", "goal": 14.6},
    ], xlabel="Date", ylabel="")
    assert len(calls) == 3
    shared = [c for c in calls if c["y"] != 14.6]
    assert {c["color"] for c in shared} == {"#ff0000", "#00ff00"}
    assert len({c["y"] for c in shared}) == 1
    assert len({c["linestyle"][0] for c in shared}) == 2   # different dash offsets


def test_nutrient_plot_image_renders_limit_lines(client: TestClient, cached_food) -> None:
    """The plot image endpoint succeeds for a nutrient with a built-in
    Tolerable Upper Intake Level (vitamin C) and picks up a user-configured
    max limit override too — exercising the dotted-limit-line/subtitle code
    path end to end, not just checking it doesn't raise."""
    profile = _profile.load_profile()
    profile.max_limits = {"sodium_mg": 1800.0}
    _profile.save_profile(profile)

    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.post(f"/meal/{meal_id}/complete")   # only complete days are plotted

    img = client.get("/summary/nutrient-plot/image?nutrients=vitamin_c_mg&nutrients=sodium_mg")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"


def test_rolling_plot_with_only_incomplete_days_keeps_controls(client: TestClient, cached_food) -> None:
    """Rolling mode leaves out days with an incomplete meal; when that's every
    day, the page says so instead of drawing an empty plot, and keeps the
    controls (so the mode can be switched off); the Home page explains too."""
    import html
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": yesterday}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    r = client.get("/summary/nutrient-plot?nutrients=protein_g&days_back=30")
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', r.text).group(1))
    r2 = client.post("/summary/nutrient-plot/home-pref",
                     data={"qs": qs, "enabled": "1", "rolling": "1"}, follow_redirects=True)
    assert "Nothing to plot yet" in r2.text and 'id="plot-img"' not in r2.text
    assert 'id="home-plot-rolling"' in r2.text
    home = client.get("/").text
    assert "has nothing to show yet" in home and "/summary/nutrient-plot/image?" not in home


def test_nutrient_plot_home_pref_rolling_with_trailing_params_stays_checked(client: TestClient, cached_food) -> None:
    """Regression for a bug where "Show on Home page" immediately unchecked
    itself whenever rolling was on AND a param that sorts after days_back in
    the qs (e.g. highlight, smoothing) was also present — the home-pref
    handler used to append rolling=1 at the end of the saved qs while
    _nutrient_plot_qs() always places it right after days_back, so the two
    strings never matched and is_home_plot read False on the very next
    render."""
    import html
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": yesterday}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=calories&nutrients=carbs_g"
                    "&nutrients=fiber_g&days_back=30&highlight=dcp&smoothing=3")
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', r.text).group(1))

    r2 = client.post("/summary/nutrient-plot/home-pref",
                      data={"qs": qs, "enabled": "1", "rolling": "1"}, follow_redirects=True)
    assert r2.status_code == 200
    assert 'id="home-plot-toggle"' in r2.text
    toggle = re.search(r'id="home-plot-toggle"[^>]*>', r2.text).group(0)
    assert "checked" in toggle


def test_nutrient_plot_home_page_copy_follows_changes(client: TestClient, cached_food) -> None:
    """While a plot is on the Home page, plotting anything different on the
    Nutrient Plot page saves it as the Home page plot too, so the two never
    drift apart: the toggle stays checked, no "a different plot is on the
    Home page" warning appears, and the Home page shows the new selection.
    Turning the toggle off (posting with no "enabled") still removes it."""
    import html
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": yesterday}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=calories")
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', r.text).group(1))
    client.post("/summary/nutrient-plot/home-pref", data={"qs": qs, "enabled": "1"}, follow_redirects=False)

    r2 = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=protein_g&legend=right")
    assert "Remove it from Home page" not in r2.text
    toggle = re.search(r'id="home-plot-toggle"[^>]*>', r2.text).group(0)
    assert "checked" in toggle
    home = client.get("/")
    assert "nutrients=protein_g" in home.text and "legend=right" in home.text
    assert "nutrients=calories" not in home.text

    new_qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', r2.text).group(1))
    r3 = client.post("/summary/nutrient-plot/home-pref", data={"qs": new_qs}, follow_redirects=False)
    assert r3.status_code == 303
    assert "Your nutrient plot" not in client.get("/").text


def test_nutrient_plot_remove_from_home_page_works_with_no_nutrients_chosen(
    client: TestClient, cached_food,
) -> None:
    """Regression: landing on /summary/nutrient-plot with nothing chosen
    (has_plot False) renders the hidden qs field as value="" -- the "Remove
    it from Home page" button there used to 422 ("Field required") because
    FastAPI's Form(...) treats a submitted empty string as a missing field,
    not an empty one. qs must default to "" instead of being required."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=calories")
    qs = re.search(r'name="qs" value="([^"]*)"', r.text).group(1)
    client.post("/summary/nutrient-plot/home-pref", data={"qs": qs, "enabled": "1"}, follow_redirects=False)

    # A fresh visit with nothing chosen at all -- has_plot is False here, so
    # the hidden qs field is empty, matching what the reported bug hit.
    r2 = client.get("/summary/nutrient-plot?submitted=1")
    assert 'name="qs" value=""' in r2.text

    r3 = client.post("/summary/nutrient-plot/home-pref", data={"qs": ""}, follow_redirects=False)
    assert r3.status_code == 303

    home = client.get("/")
    assert "Your nutrient plot" not in home.text


def test_nutrient_plot_fresh_landing_loads_saved_home_plot(client: TestClient, cached_food) -> None:
    """A bare GET /summary/nutrient-plot (no query string at all) used to
    always render blank -- has_plot False, hiding the "Show on Home page"
    toggle entirely -- even with a plot already pinned to the Home page,
    and it also unconditionally showed the "a different plot is on the Home
    page" warning, which was true of literally every fresh visit rather
    than an actual mismatch. It now redirects to the saved configuration
    instead. A real form submission with everything unchecked (the hidden
    submitted=1 marker present) must NOT be redirected -- that's a
    deliberate empty view."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)

    import html
    r = client.get("/summary/nutrient-plot?nutrients=dcp&nutrients=calories")
    qs = html.unescape(re.search(r'name="qs" value="([^"]*)"', r.text).group(1))
    client.post("/summary/nutrient-plot/home-pref", data={"qs": qs, "enabled": "1"}, follow_redirects=False)

    fresh = client.get("/summary/nutrient-plot", follow_redirects=False)
    assert fresh.status_code == 303
    assert fresh.headers["location"] == f"/summary/nutrient-plot?{qs}"

    followed = client.get("/summary/nutrient-plot")
    assert "Show on Home page" in followed.text or "On Home page" in followed.text
    assert "different plot configuration" not in followed.text

    # A real (if empty) form submission is left alone, not redirected.
    empty_submit = client.get("/summary/nutrient-plot?submitted=1", follow_redirects=False)
    assert empty_submit.status_code == 200


def test_food_cache_portions_move_swaps_order_and_renumbers_shortcuts(client: TestClient, db_conn):
    """Manage Portions page: the up/down move route swaps a portion with its
    neighbor, which changes which pN shortcut points at it. Out-of-range
    moves (first item up, last item down) must be no-ops, not errors."""
    fdc_id = 999010
    portions = [
        {"description": "1 cup", "gram_weight": 100.0},
        {"description": "1 slice", "gram_weight": 30.0},
        {"description": "1 piece", "gram_weight": 50.0},
    ]
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (fdc_id, "Test Food", "SR Legacy", json.dumps({"protein_g": 0}), json.dumps(portions)),
    )
    db_conn.commit()

    resp = client.post(f"/food/cache/{fdc_id}/portions/move",
                        data={"portion_index": 1, "direction": "up"})
    assert resp.status_code == 200
    # A real move gets an on-page confirmation, since the reorder happens
    # instantly on click with no separate Save step.
    assert "Portion order updated." in resp.text
    row = db_conn.execute("SELECT portions_json FROM foods WHERE fdc_id=?", (fdc_id,)).fetchone()
    updated = json.loads(row["portions_json"])
    assert [p["description"] for p in updated] == ["1 slice", "1 cup", "1 piece"]

    # Moving the first item up is a no-op, and gets no confirmation message.
    resp = client.post(f"/food/cache/{fdc_id}/portions/move",
                        data={"portion_index": 0, "direction": "up"})
    assert resp.status_code == 200
    assert "Portion order updated." not in resp.text
    row = db_conn.execute("SELECT portions_json FROM foods WHERE fdc_id=?", (fdc_id,)).fetchone()
    assert [p["description"] for p in json.loads(row["portions_json"])] == ["1 slice", "1 cup", "1 piece"]

    # Moving the last item down is a no-op.
    resp = client.post(f"/food/cache/{fdc_id}/portions/move",
                        data={"portion_index": 2, "direction": "down"})
    assert resp.status_code == 200
    row = db_conn.execute("SELECT portions_json FROM foods WHERE fdc_id=?", (fdc_id,)).fetchone()
    assert [p["description"] for p in json.loads(row["portions_json"])] == ["1 slice", "1 cup", "1 piece"]

    # Shortcuts (rendered as p1/p2/p3 in list order) reflect the new order.
    page = client.get(f"/food/cache/{fdc_id}/portions")
    assert re.search(r'p1</code>\s*</td>\s*<td><input[^>]*value="1 slice"', page.text)
    assert re.search(r'p2</code>\s*</td>\s*<td><input[^>]*value="1 cup"', page.text)


def test_food_cache_portions_edit_updates_in_place_and_rejects_bad_input(client: TestClient, db_conn):
    """Manage Portions page: the edit route changes a portion's description and
    grams in place (keeping its position), and rejects bad input unchanged."""
    fdc_id = 999011
    portions = [{"description": "1 cup", "gram_weight": 100.0},
                {"description": "1 slice", "gram_weight": 30.0}]
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (fdc_id, "Test Food", "SR Legacy", json.dumps({"protein_g": 0}), json.dumps(portions)),
    )
    db_conn.commit()
    url = f"/food/cache/{fdc_id}/portions/edit"
    resp = client.post(url, data={"portion_index": 1, "description": " 2 slices ", "gram_weight": "61.5"})
    assert "Portion updated." in resp.text
    row = db_conn.execute("SELECT portions_json FROM foods WHERE fdc_id=?", (fdc_id,)).fetchone()
    assert json.loads(row["portions_json"]) == [
        {"description": "1 cup", "gram_weight": 100.0},
        {"description": "2 slices", "gram_weight": 61.5}]
    resp = client.post(url, data={"portion_index": 0, "description": "x", "gram_weight": "-3"})
    assert "positive number" in resp.text
    row = db_conn.execute("SELECT portions_json FROM foods WHERE fdc_id=?", (fdc_id,)).fetchone()
    assert json.loads(row["portions_json"])[0]["description"] == "1 cup"



def test_home_page_manual_update_banner_is_separate_and_dismissible(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newer signed manual gets its own banner — independent of the
    program-update banner — with a too-old-program warning and its own
    per-version dismissal."""
    from numa_app.services import manual_update as _mu

    found = {"stamp": "2099-01-01:0000", "requires_program": "2099-01-01:0000",
             "program_too_old": True, "url": _mu.RELEASE_PAGE_URL}
    monkeypatch.setattr(_mu, "check_for_manual_update", lambda *a, **kw: found)
    resp = client.get("/")
    assert "NEW USER MANUAL AVAILABLE:" in resp.text
    assert "UPDATE AVAILABLE:" not in resp.text.replace("NEW USER MANUAL AVAILABLE:", "")
    assert "describes features from a newer version" in resp.text
    assert "Update manual now" in resp.text

    client.post("/manual-notice/ack-banner", data={"stamp": "2099-01-01:0000"})
    assert "NEW USER MANUAL AVAILABLE:" not in client.get("/").text


def test_manual_route_serves_verified_downloaded_manual(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path,
) -> None:
    from numa_app.services import manual_update as _mu

    fake = tmp_path / "dl.html"
    fake.write_text("<html>DOWNLOADED MANUAL</html>", encoding="utf-8")
    monkeypatch.setattr(_mu, "get_active_manual", lambda baked: {"path": fake, "stamp": "2099-01-01:0000",
                                                               "source": "downloaded", "requires_program": "x"})
    assert "DOWNLOADED MANUAL" in client.get("/manual/page").text


def test_meal_add_recipe_mode_ingredients_expands_server_side(client, cached_food, db_conn) -> None:
    """/meal/{id}/add-recipe with mode=ingredients must add each ingredient
    as its own meal item, not the recipe as a single package -- confirms the
    server side of this is correct. (A real-world report of this "not
    working" turned out to be a client-side bug: the meal page's background
    merge of external search results was overwriting the "Individual
    ingredients" radio pick back to its default before Add was clicked --
    see the JS-side fix in meal.html's search-api-results merge, not
    reproducible from a server-only test like this one.)"""
    rid = int(
        client.post("/recipe/new", data={"name": "Mexican coffee", "servings": 2}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    resp = client.post(f"/recipe/{rid}/ingredient/add", data={
        "fdc_id": cached_food["fdcId"], "food_name": "Test Food", "portion_str": "100 g",
    }, follow_redirects=False)
    assert resp.status_code == 303

    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add-recipe", data={
        "recipe_id": rid, "recipe_name": "Mexican coffee", "servings": 1,
        "mode": "ingredients", "amount_mode": "servings",
    }, follow_redirects=False)

    items = db_conn.execute("SELECT * FROM meal_items WHERE meal_id=?", (meal_id,)).fetchall()
    assert items, "expected the recipe's ingredient to be added"
    assert all(it["item_type"] == "food" for it in items), "expected expanded ingredients, got a recipe item"


def test_meal_add_recipe_mode_ingredients_flattens_a_nested_sub_recipe(client, cached_food, db_conn) -> None:
    """A recipe whose ingredient list includes another recipe (a sub-recipe
    reference) must, in "Individual ingredients" mode, expand that
    sub-recipe's own leaf foods too -- not add the sub-recipe itself as a
    whole-recipe meal item. Previously it stopped one level deep, so picking
    "Individual ingredients" for an outer recipe containing a sub-recipe
    added the real ingredients PLUS that sub-recipe as its own package."""
    inner_id = int(
        client.post("/recipe/new", data={"name": "Inner recipe", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(f"/recipe/{inner_id}/ingredient/add", data={
        "fdc_id": cached_food["fdcId"], "food_name": "Test Food", "portion_str": "50 g",
    }, follow_redirects=False)

    outer_id = int(
        client.post("/recipe/new", data={"name": "Outer recipe", "servings": 1}, follow_redirects=False)
        .headers["location"].split("/recipe/")[1].split("/")[0]
    )
    client.post(f"/recipe/{outer_id}/ingredient/add-recipe", data={
        "ref_recipe_id": inner_id, "recipe_name": "Inner recipe", "servings": 1,
    }, follow_redirects=False)

    meal_id = int(
        client.post("/meals/create", data={"name": "Dinner", "meal_date": "2026-07-15"}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add-recipe", data={
        "recipe_id": outer_id, "recipe_name": "Outer recipe", "servings": 1,
        "mode": "ingredients", "amount_mode": "servings",
    }, follow_redirects=False)

    items = db_conn.execute("SELECT * FROM meal_items WHERE meal_id=?", (meal_id,)).fetchall()
    assert items, "expected the inner recipe's leaf ingredient to be added"
    assert all(it["item_type"] == "food" for it in items), (
        "expected the sub-recipe to be flattened to its leaf food, not added as its own recipe item"
    )
    assert [it["fdc_id"] for it in items] == [cached_food["fdcId"]]


def test_settings_clear_starter_data_reports_kept_foods(client: TestClient, db_conn) -> None:
    """Clearing starter data keeps any starter food the user is still using, so
    the Settings page has to say which and why — otherwise a food that stayed
    behind looks like the clear half-failed."""
    from numa_app.services import demo_data as _demo_data

    resp = client.get("/settings?saved=starter_data_cleared&kept=2")
    assert resp.status_code == 200
    assert "2 starter foods were kept" in resp.text
    assert "a food that no longer exists" in resp.text

    # Without any kept food the extra explanation stays out of the way.
    plain = client.get("/settings?saved=starter_data_cleared")
    assert "Starter data cleared" in plain.text
    assert "were kept" not in plain.text


def test_nav_memory_skips_post_rendered_pages(client: TestClient, db_conn) -> None:
    """A POST action that renders its result page in place (rather than
    redirecting) leaves a POST-only URL in the address bar. The nav-memory
    script must not remember it — a section nav link or quick-return chip
    pointing there answers "Method Not Allowed" when followed."""
    import json as _json

    fdc_id = 999101
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (fdc_id, "Potatoes, microwaved", "User Drafted", _json.dumps({"protein_g": 2.0}),
         _json.dumps([{"description": "1 cup", "gram_weight": 150.0}])),
    )
    db_conn.commit()

    got = client.get(f"/food/cache/{fdc_id}/portions")
    assert "var isGetPage = true;" in got.text

    posted = client.post("/food/cache/claude-fetch", data={"fdc_id": [fdc_id]})
    assert posted.status_code == 200
    assert "var isGetPage = false;" in posted.text


def test_portion_changes_redirect_back_to_the_portions_page(client: TestClient, db_conn) -> None:
    """Add/edit/move/remove on a food's Portions page redirect to the page
    itself, so reloading after a Save doesn't hit the POST-only
    /portions/edit ("Method Not Allowed"); the outcome still shows."""
    import json as _json
    fdc_id = 999141
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?, ?, ?, ?, ?)",
        (fdc_id, "Cracker", "User Drafted", _json.dumps({"protein_g": 2.0}),
         _json.dumps([{"description": "2 crackers", "gram_weight": 30.0},
                      {"description": "1 sleeve", "gram_weight": 120.0}])))
    db_conn.commit()
    page = f"/food/cache/{fdc_id}/portions"
    for action, data, note in (
            ("edit", {"portion_index": 0, "description": "1 cracker", "gram_weight": "15"}, "Portion updated."),
            ("add", {"description": "1 box", "gram_weight": "400"}, "Portion saved."),
            ("move", {"portion_index": 1, "direction": "up"}, "Portion order updated."),
            ("delete", {"portion_index": 2}, "Portion removed."),
            ("edit", {"portion_index": 0, "description": "x", "gram_weight": "0"},
             "Gram weight must be a positive number.")):
        r = client.post(f"{page}/{action}", data=data, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith(page + "?"), action
        assert note in client.get(r.headers["location"]).text, action
    assert [p["description"] for p in _json.loads(_db.get_cached_food(db_conn, fdc_id)["portions_json"])] \
        == ["1 sleeve", "1 cracker"]


def test_page_state_memory_panels_are_marked(client: TestClient, cached_food) -> None:
    """The long pages carry data-remember on their disclosure panels so the
    base.html page-state script can restore them, and the inline edit panels
    deliberately do not — reopening one would resurface a discarded edit."""
    resp = client.get("/summary")
    assert resp.status_code == 200
    # The mechanism itself ships on every page.
    assert "details[data-remember]" in resp.text
    assert "numa_ui_open:" in resp.text
    # Jinja must not have eaten the {% for %} mention inside the comment.
    assert "inside a {% for %} loop" in resp.text
    assert 'data-remember="recent-days"' in resp.text

    # The full-day analysis sections only exist on a dated summary that has
    # something in it to analyze.
    today = datetime.date.today().isoformat()
    meal_id = int(
        client.post("/meals/create", data={"meal_date": today, "name": "Lunch"},
                    follow_redirects=False).headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                      "portion_str": "150 g"},
                follow_redirects=False)
    dated = client.get(f"/summary/{today}")
    assert dated.status_code == 200
    for key in ("diaas", "complements", "glycemic-load", "nutrients"):
        assert f'data-remember="{key}"' in dated.text

    # The profile "Change" popup on a dated summary is an edit form — opted out.
    assert 'class="d-inline-block ms-1" data-remember' not in dated.text


def test_summary_meal_items_show_amount_not_just_unit(client: TestClient, cached_food) -> None:
    """The per-meal item list on the Daily Summary (and the Recent Days detail
    it shares markup with) has to show how much of a food was eaten. Every
    meal item carries a unit — "g" for a food, "servings" for a recipe — so a
    template that printed the unit alone showed every item as a bare "— g"."""
    today = datetime.date.today().isoformat()
    meal_id = int(
        client.post("/meals/create", data={"meal_date": today, "name": "Lunch"},
                    follow_redirects=False).headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                      "portion_str": "150 g"},
                follow_redirects=False)

    for url in (f"/summary/{today}", f"/meal/{meal_id}/day"):
        resp = client.get(url)
        assert resp.status_code == 200, url
        assert "150.0&thinsp;g" in resp.text or "150.0\u2009g" in resp.text, url
        # The old bug: the dash followed straight by a bare unit.
        assert "&mdash;\n        g" not in resp.text, url


def test_dcp_row_is_compared_to_the_same_protein_target_as_raw_protein() -> None:
    """The protein RDA (0.8 g/kg) assumes protein "of mixed quality as
    typically consumed" — i.e. highly digestible — so it is effectively
    denominated in reference-quality protein, which is what DCP measures.
    Both the raw-protein row and the DCP row below it therefore compare
    against that same target. Showing a percent only on the raw row
    overstates adequacy for a plant-heavy diet, where the two diverge."""
    rda = {"protein_g": (56.0, "g", "minimum")}

    rows = backend._nutrient_sections({"protein_g": 78.0}, rda=rda, dcp_g=61.2)
    protein = next(r for s in rows for r in s["rows"] if r["label"] == "Protein")
    dcp = next(r for s in rows for r in s["rows"] if r["is_dcp_row"])

    # Same denominator, different numerators.
    assert protein["pct"] == round(78.0 / 56.0 * 100, 0)
    assert dcp["pct"] == round(61.2 / 56.0 * 100, 0)
    assert dcp["rda_minimum"] == protein["rda_minimum"] == "56.0 g"
    assert dcp["rda_type"] == "minimum"
    assert dcp["rda_css"] is not None

    # A low-quality (plant-heavy) day: raw protein clears the target while
    # the protein actually usable does not. Both facts must be visible.
    rows = backend._nutrient_sections({"protein_g": 62.0}, rda=rda, dcp_g=41.0)
    protein = next(r for s in rows for r in s["rows"] if r["label"] == "Protein")
    dcp = next(r for s in rows for r in s["rows"] if r["is_dcp_row"])
    assert protein["pct"] >= 100 and dcp["pct"] < 100

    # No profile set: no target to compare against, so no percent on either.
    rows = backend._nutrient_sections({"protein_g": 78.0}, dcp_g=61.2)
    dcp = next(r for s in rows for r in s["rows"] if r["is_dcp_row"])
    assert dcp["pct"] is None and dcp["rda_minimum"] is None


def test_dcp_row_percent_reaches_the_rendered_page(client: TestClient, cached_food) -> None:
    """The nutrient table template renders row.pct generically, so the DCP
    row's percent appears on every page using it once the backend fills it."""
    today = datetime.date.today().isoformat()
    meal_id = int(
        client.post("/meals/create", data={"meal_date": today, "name": "Lunch"},
                    follow_redirects=False).headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                      "portion_str": "200 g"},
                follow_redirects=False)

    resp = client.get(f"/meal/{meal_id}")
    assert resp.status_code == 200
    assert "(Digestible Complete Protein)" in resp.text

    # Isolate the DCP row itself and confirm it now carries a percent and a
    # goal figure, not the bare gram value it used to show alone.
    import re as _re
    row = _re.search(r'<tr class="[^"]*dcp-row.*?</tr>', resp.text, _re.S)
    assert row, "no DCP row in the rendered nutrient table"
    assert "%" in row.group(0), row.group(0)


def test_protein_adequacy_label_and_value_agree_when_dcp_is_zero() -> None:
    """A DCP of exactly 0.0 (every contributing food lacking amino-acid data)
    is still a DCP figure. Keying the value off truthiness while the label
    used "is not None" put the raw protein number under the DCP label."""
    rda = {"protein_g": (56.0, "g", "minimum")}

    zero = backend._protein_adequacy({"protein_g": 78.0}, 0.0, rda)
    assert zero["label"] == "Digestible complete protein"
    assert zero["intake"] == 0.0

    # No DCP at all still falls back to raw protein, under the raw label.
    none = backend._protein_adequacy({"protein_g": 78.0}, None, rda)
    assert none["label"] == "Protein"
    assert none["intake"] == 78.0


def test_plot_legend_placement_auto_switches_at_one_row() -> None:
    """"Auto" legend placement means above the plot while the legend still
    fits on one row, and below once it would wrap — so it renders
    byte-identically to an explicit "top" at four series (one row) and to an
    explicit "bottom" at five (two rows). An unrecognized value falls back
    to auto rather than raising, since it can arrive from a hand-edited or
    stale saved querystring."""
    from numa_app.services.plotting import LEGEND_MAX_NCOL, line_plot_image

    dates = ["2026-09-01", "2026-09-02", "2026-09-03"]

    def render(n_series: int, legend_pos: str) -> bytes:
        series = [{"x": dates, "y": [1.0 + i, 2.0, 3.0], "label": f"Nutrient {i}"}
                  for i in range(n_series)]
        return line_plot_image(series, xlabel="Date", ylabel="Value",
                               title="T", subtitle="(sub)", legend_pos=legend_pos)

    one_row, two_rows = LEGEND_MAX_NCOL, LEGEND_MAX_NCOL + 1
    assert render(one_row, "auto") == render(one_row, "top")
    assert render(one_row, "auto") != render(one_row, "bottom")
    assert render(two_rows, "auto") == render(two_rows, "right")
    assert render(two_rows, "auto") != render(two_rows, "top")
    assert render(one_row, "sideways") == render(one_row, "auto")
    # A narrow-screen image never gets the side column: "right", asked for or
    # picked by auto, becomes "bottom"; other placements are unaffected.
    def render_narrow(n_series: int, legend_pos: str) -> bytes:
        series = [{"x": dates, "y": [1.0 + i, 2.0, 3.0], "label": f"Nutrient {i}"}
                  for i in range(n_series)]
        return line_plot_image(series, xlabel="Date", ylabel="Value", title="T",
                               subtitle="(sub)", legend_pos=legend_pos, narrow=True)
    assert render_narrow(two_rows, "auto") == render(two_rows, "bottom")
    assert render_narrow(two_rows, "right") == render(two_rows, "bottom")
    assert render_narrow(one_row, "auto") == render(one_row, "top")


def test_nutrient_plot_legend_placement_round_trips(client: TestClient, cached_food) -> None:
    """The legend-placement picker offers all three choices, renders an
    image for an explicit one, and keeps "legend" out of the saved plot
    querystring while it's left on auto — an unconditional param would make
    a home_nutrient_plot_qs saved before this option existed stop matching
    the qs recomputed for the same view."""
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "150 g"},
                follow_redirects=False)
    client.post(f"/meal/{meal_id}/complete")   # only complete days are plotted

    page = client.get("/summary/nutrient-plot?submitted=1&nutrients=calories")
    assert page.status_code == 200
    assert 'name="legend"' in page.text
    for value in ("auto", "top", "bottom"):
        assert f'value="{value}"' in page.text
    assert "legend=" not in page.text

    chosen = client.get("/summary/nutrient-plot?submitted=1&nutrients=calories&legend=top")
    assert 'value="top" selected' in chosen.text
    assert "legend=top" in chosen.text

    img = client.get("/summary/nutrient-plot/image?nutrients=calories&nutrients=protein_g&legend=bottom")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"

    # The wide-screen <source> asks for the image as chosen; the narrow-screen
    # <img> fallback adds narrow=1, which moves a right-hand legend below.
    right = client.get("/summary/nutrient-plot?submitted=1&nutrients=calories&legend=right")
    assert 'value="right" selected' in right.text
    assert 'srcset="/summary/nutrient-plot/image?' in right.text
    srcset = right.text.split('id="plot-src-wide"', 1)[1].split(">", 1)[0]
    img_tag = right.text.split('id="plot-img"', 1)[1].split(">", 1)[0]
    assert "legend=right" in srcset and "narrow=1" not in srcset
    assert "legend=right" in img_tag and "narrow=1" in img_tag
    narrow_img = client.get("/summary/nutrient-plot/image?nutrients=calories&legend=right&narrow=1")
    assert narrow_img.status_code == 200
    img = client.get("/summary/nutrient-plot/image?nutrients=calories&nutrients=protein_g&legend=right")
    assert img.status_code == 200


def test_every_plot_line_gets_its_own_marker_shape(monkeypatch) -> None:
    """Each series, up to the plot's maximum, draws its points (and so its
    legend sample) with a different marker; a hollow point on a stroke-only
    shape (asterisk, "#") gets a ring instead of an unfilled copy."""
    import matplotlib.axes
    from numa_app.services import plotting

    assert len({repr(m[0]) for m in plotting.MARKERS}) == len(plotting.MARKERS) >= plotting.MAX_SERIES
    drawn = []
    real_plot = matplotlib.axes.Axes.plot

    def spy(self, *args, **kwargs):
        drawn.append(kwargs)
        return real_plot(self, *args, **kwargs)
    monkeypatch.setattr(matplotlib.axes.Axes, "plot", spy)
    dates = ["2026-09-01", "2026-09-02"]
    series = [{"x": dates, "y": [1.0 + i, 2.0], "label": f"N{i}", "hollow": [True, False]}
              for i in range(plotting.MAX_SERIES)]
    plotting.line_plot_image(series, xlabel="Date", ylabel="Value")
    lines = [k for k in drawn if "label" in k]
    assert len({repr(k["marker"]) for k in lines}) == plotting.MAX_SERIES
    overlays = [k for k in drawn if "label" not in k]
    stroke_only = [i for i, m in enumerate(plotting.MARKERS[:plotting.MAX_SERIES]) if not m[2]]
    for i in stroke_only:
        assert overlays[i]["marker"] == "o" and overlays[i]["markerfacecolor"] == "none"


def test_right_legend_wraps_names_without_splitting_groups() -> None:
    """The one-column right-of-plot legend wraps long names, but never
    inside a parenthesized group or the scale factor, so no fragment like
    "×8" is left alone on a line."""
    from numa_app.services.plotting import _wrap_legend_label

    lines = _wrap_legend_label("Daily glycemic load (hollow = partial) ÷31.1 ×8").split("\n")
    assert lines[0] == "Daily glycemic load"
    assert lines[1].replace("\u00a0", " ") == "(hollow = partial) ÷31.1 ×8"
    assert _wrap_legend_label("Fiber (g)") == "Fiber (g)"


# ---------------------------------------------------------------------------
# Glycemic load — day-scale banding, portion GL, and the GL trend
# ---------------------------------------------------------------------------

def test_typed_gi_and_diaas_sources_are_saved_and_shown(client: TestClient, cached_food) -> None:
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/annotate/{fdc_id}",
                data={"gi_estimate": "42", "gi_source": "  glycemicindex.com,   lentils  ",
                      "diaas_estimate": "0.62", "diaas_source": "Estimated from pea protein"},
                follow_redirects=False)
    with _db.get_db() as conn:
        ann = _db.get_food_annotation(conn, fdc_id)
    assert (ann["gi_source"], ann["diaas_source"]) == ("glycemicindex.com, lentils", "Estimated from pea protein")
    page = client.get(f"/food/annotate/{fdc_id}").text
    assert 'id="diaas_source"' in page and 'value="Estimated from pea protein"' in page
    assert 'value="glycemicindex.com, lentils"' in page
    food = client.get(f"/food/{fdc_id}").text
    assert "Value taken from: glycemicindex.com, lentils" in food
    assert "value taken from: Estimated from pea protein" in food


def test_a_diaas_source_without_a_diaas_value_is_dropped(client: TestClient, cached_food) -> None:
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/annotate/{fdc_id}", data={"diaas_estimate": "", "diaas_source": "orphan"},
                follow_redirects=False)
    with _db.get_db() as conn:
        assert _db.get_food_annotation(conn, fdc_id)["diaas_source"] is None


def test_annotate_page_says_what_to_do_when_the_gi_lookup_finds_nothing(client: TestClient, cached_food) -> None:
    r = client.get(f"/food/annotate/{cached_food['fdcId']}")
    assert r.status_code == 200
    help_start = r.text.index('<template id="gi-no-match-help">')
    help_html = r.text[help_start:r.text.index("</template>", help_start)]
    for advice in ("Search with fewer, plainer words", "Use a similar food", "glycemicindex.com",
                   "leave the GI blank", "save a low estimate", "#gi-low-carb"):
        assert advice in help_html
    assert "document.getElementById('gi-no-match-help').innerHTML" in r.text


def test_annotate_page_says_where_a_diaas_value_comes_from(client: TestClient, cached_food) -> None:
    r = client.get(f"/food/annotate/{cached_food['fdcId']}")
    assert "no lookup for DIAAS" in r.text
    assert 'href="/manual#diaas-estimate-table"' in r.text


def _gl_rice(db_conn) -> int:
    """A carb-heavy food with a GI annotation, so a logged day has a real GL."""
    db_conn.execute(
        "INSERT OR REPLACE INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?,?,?,?,?)",
        (900001, "Rice, white, cooked", "SR Legacy",
         json.dumps({"calories": 130.0, "protein_g": 2.7, "carbs_g": 28.0, "fat_g": 0.3}), "[]"),
    )
    _db.set_food_annotation(db_conn, 900001, gi_estimate=73.0, gi_no_prompt=False,
                            diaas_estimate=None, diaas_no_prompt=False, prep_context=None)
    db_conn.commit()
    return 900001


def _log_gl_day(client: TestClient, fdc_id: int, meal_date: str, grams: str = "400 g") -> int:
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": meal_date},
                       follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": fdc_id, "food_name": "Rice, white, cooked", "portion_str": grams},
                follow_redirects=False)
    return meal_id


def test_day_gl_uses_the_day_scale_not_the_per_serving_scale(client: TestClient, db_conn) -> None:
    """A whole-day GL total is banded against <80 / 80-120 / >120, not the
    per-serving <=10 / 11-19 / >=20 bands. Until 2026-09-27 the Daily Summary
    used the serving bands, so every real day read "High"."""
    fdc_id = _gl_rice(db_conn)
    today = datetime.date.today().isoformat()
    meal_id = _log_gl_day(client, fdc_id, today)   # 400 g rice -> GL ~81.8

    r = client.get(f"/meal/{meal_id}/day")
    assert r.status_code == 200
    assert "Moderate" in r.text
    # The day-scale caveat is shown, and the per-serving scale is named so the
    # two numbers can't be read against each other by mistake.
    assert "not a validated clinical target" in r.text
    assert "per-serving scale" in r.text


def test_meal_gl_still_uses_the_per_serving_scale(client: TestClient, db_conn) -> None:
    fdc_id = _gl_rice(db_conn)
    today = datetime.date.today().isoformat()
    meal_id = _log_gl_day(client, fdc_id, today, grams="50 g")   # GL ~10.2 -> Medium

    r = client.get(f"/meal/{meal_id}")
    assert r.status_code == 200
    assert "Medium" in r.text
    # The day-scale caveat belongs only to day totals.
    assert "not a validated clinical target" not in r.text


def test_food_detail_shows_gl_for_the_analyzed_portion(client: TestClient, db_conn) -> None:
    """Both halves of GI x carbs / 100 are already on this page; showing only
    GI left the reader to do the arithmetic on the one page where portion
    experiments happen."""
    fdc_id = _gl_rice(db_conn)
    r = client.get(f"/food/{fdc_id}?amount=100")
    assert r.status_code == 200
    assert "GI 73" in r.text
    assert "GL 20.4" in r.text

    # Halving the portion halves the GL; the GI is unchanged.
    r2 = client.get(f"/food/{fdc_id}?amount=50")
    assert "GI 73" in r2.text
    assert "GL 10.2" in r2.text


def test_carb_free_food_without_a_gi_shows_gl_zero(client: TestClient, cached_food) -> None:
    """Chicken has no carbohydrate, so its GL is 0 whatever its GI — no GI needed."""
    r = client.get(f"/food/{cached_food['fdcId']}?amount=100")
    assert r.status_code == 200
    assert "GL 0.0</strong> per 100" in r.text
    assert "almost no carbohydrate, so no GI is needed" in r.text


def _gl_bread(db_conn) -> int:
    """A carb-heavy food with no GI annotation."""
    db_conn.execute(
        "INSERT OR REPLACE INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?,?,?,?,?)",
        (900002, "Bread, plain", "SR Legacy",
         json.dumps({"calories": 265.0, "protein_g": 9.0, "carbs_g": 49.0, "fat_g": 3.2}), "[]"),
    )
    db_conn.commit()
    return 900002


def test_food_without_a_gi_says_gl_is_not_available(client: TestClient, db_conn) -> None:
    fdc_id = _gl_bread(db_conn)
    r = client.get(f"/food/{fdc_id}?amount=100")
    assert "GL per 100" in r.text and "not available" in r.text
    assert "no GI recorded for this food yet" in r.text
    assert f'href="/food/annotate/{fdc_id}"' in r.text


def test_recipe_page_shows_gl_per_serving(client: TestClient, db_conn) -> None:
    """Recipes always lacked a GL: it was read from a saved figure nothing wrote."""
    rice = _gl_rice(db_conn)
    rid = _db.recipe_create(db_conn, name="Rice pot", description="", servings=4, instructions="")
    _db.recipe_add_ingredient(db_conn, rid, rice, "Rice, white, cooked", 400.0, "g")
    db_conn.commit()
    r = client.get(f"/recipe/{rid}")
    assert r.status_code == 200
    # 100 g rice per serving: 28 g carbs x 73 / 100 = 20.4
    assert "Per serving:" in r.text
    assert "<strong>20.4</strong>" in r.text


def test_meal_with_a_missing_gi_shows_an_incomplete_lower_bound(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    bread = _gl_bread(db_conn)
    meal_id = _log_gl_day(client, rice, datetime.date.today().isoformat(), grams="100 g")
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": bread, "food_name": "Bread, plain", "portion_str": "50 g"},
                follow_redirects=False)
    r = client.get(f"/meal/{meal_id}")
    assert "at least 20.4" in r.text
    assert "incomplete, missing GI data" in r.text
    assert "Bread, plain" in r.text and "no GI recorded yet" in r.text


def test_meal_page_shows_estimated_gi_with_its_coverage(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    bread = _gl_bread(db_conn)
    meal_id = _log_gl_day(client, rice, datetime.date.today().isoformat(), grams="100 g")
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": bread, "food_name": "Bread, plain", "portion_str": "50 g"},
                follow_redirects=False)
    r = client.get(f"/meal/{meal_id}")
    assert "Estimated GI:" in r.text and "<strong>73</strong>" in r.text
    # 28 g of 52.5 g carbohydrate has a GI
    assert "GI of the 53% of carbohydrate with a GI value" in r.text
    assert "22&ndash;50% lower" in r.text


def test_meal_under_ten_grams_of_carbohydrate_gives_no_gi(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    meal_id = _log_gl_day(client, rice, datetime.date.today().isoformat(), grams="30 g")   # 8.4 g carbs
    r = client.get(f"/meal/{meal_id}")
    assert "less than 10&thinsp;g of carbohydrate here" in r.text
    assert "Estimated GI:</strong> about" not in r.text


def test_recipe_gi_flags_uncooked_ingredients_until_marked_as_eaten(client: TestClient, db_conn) -> None:
    db_conn.execute(
        "INSERT OR REPLACE INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?,?,?,?,?)",
        (900003, "Wheat flour, white", "SR Legacy", json.dumps({"carbs_g": 76.0, "fiber_g": 2.7}), "[]"))
    _db.set_food_annotation(db_conn, 900003, gi_estimate=70.0, gi_no_prompt=False,
                            diaas_estimate=None, diaas_no_prompt=False, prep_context=None)
    rid = _db.recipe_create(db_conn, name="Flatbread", description="", servings=2, instructions="")
    _db.recipe_add_ingredient(db_conn, rid, 900003, "Wheat flour, white", 200.0, "g")
    db_conn.commit()

    r = client.get(f"/recipe/{rid}")
    assert "Estimated GI:" in r.text
    assert "may not be for the form it&rsquo;s eaten in" in r.text and "Wheat flour, white" in r.text
    assert "stop flagging them" in r.text

    resp = client.post(f"/recipe/{rid}/gi-as-eaten", data={"as_eaten": "1"}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].endswith("#sec-glycemic")
    r = client.get(f"/recipe/{rid}")
    assert "may not be for the form" not in r.text
    assert "Flag uncooked ingredients again" in r.text

    client.post(f"/recipe/{rid}/gi-as-eaten", data={"as_eaten": "0"})
    assert "may not be for the form" in client.get(f"/recipe/{rid}").text


def test_meal_names_the_recipe_an_uncooked_ingredient_is_in(client: TestClient, db_conn) -> None:
    db_conn.execute(
        "INSERT OR REPLACE INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
        "VALUES (?,?,?,?,?)",
        (900003, "Oats, uncooked", "SR Legacy", json.dumps({"carbs_g": 66.0, "fiber_g": 10.0}), "[]"))
    _db.set_food_annotation(db_conn, 900003, gi_estimate=55.0, gi_no_prompt=False,
                            diaas_estimate=None, diaas_no_prompt=False, prep_context=None)
    rid = _db.recipe_create(db_conn, name="Porridge", description="", servings=1, instructions="")
    _db.recipe_add_ingredient(db_conn, rid, 900003, "Oats, uncooked", 50.0, "g")
    db_conn.commit()
    resp = client.post("/meals/create", data={"name": "Breakfast", "meal_date": datetime.date.today().isoformat()},
                       follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    _db_meal_add_recipe(meal_id, rid)
    r = client.get(f"/meal/{meal_id}")
    assert f'(in <a href="/recipe/{rid}#sec-glycemic">Porridge</a>' in r.text
    assert "Oats, uncooked" in r.text
    assert "stop flagging them" not in r.text      # the switch lives on the recipe page


def _db_meal_add_recipe(meal_id: int, rid: int) -> None:
    with _db.get_db() as conn:
        _db.meal_add_recipe(conn, meal_id, rid, "Porridge", 1.0)


def test_meals_list_shows_each_meals_gl_after_calories(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    bread = _gl_bread(db_conn)
    today = datetime.date.today().isoformat()
    complete = _log_gl_day(client, rice, today, grams="100 g")          # GL 20.4
    partial = _log_gl_day(client, rice, today, grams="50 g")            # 10.2 counted
    client.post(f"/meal/{partial}/add",
                data={"fdc_id": bread, "food_name": "Bread, plain", "portion_str": "50 g"},
                follow_redirects=False)
    nogi = _log_gl_day(client, bread, today, grams="10 g")
    r = client.get("/meals?sort=date")
    head = r.text[r.text.index("<thead"):r.text.index("</thead>")]
    assert head.index(">Calories<") < head.index(">GL<")
    assert "20.4<br><small class=\"muted\">High</small>" in r.text
    # 14 g of 38.5 g carbohydrate has a GI
    assert "&ge;&thinsp;10.2" in r.text and "36% with GI" in r.text
    assert "no GI</span>" in r.text
    assert "GL = the meal&rsquo;s glycemic load" in r.text
    assert 'value="gl"' in r.text


def test_meals_list_sorts_by_gl_with_no_figure_last(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    bread = _gl_bread(db_conn)
    today = datetime.date.today().isoformat()
    small = _log_gl_day(client, rice, today, grams="50 g")
    nogi = _log_gl_day(client, bread, today, grams="10 g")
    big = _log_gl_day(client, rice, today, grams="200 g")
    r = client.get("/meals?sort=gl&limit=2")
    rows = r.text[r.text.index("<tbody"):]
    assert f'/meal/{big}"' in rows and f'/meal/{small}"' in rows and f'/meal/{nogi}"' not in rows
    assert rows.index(f'/meal/{big}"') < rows.index(f'/meal/{small}"')


def test_meals_list_hides_gl_when_gi_is_turned_off(client: TestClient, db_conn, monkeypatch) -> None:
    import web.backend as backend
    monkeypatch.setattr(backend, "_gi_opt_out", lambda: True)
    _log_gl_day(client, _gl_rice(db_conn), datetime.date.today().isoformat(), grams="100 g")
    r = client.get("/meals?sort=gl")
    assert ">GL<" not in r.text and 'value="gl"' not in r.text
    assert r.status_code == 200


def test_meal_page_shows_the_days_gl_up_to_this_meal(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    day = datetime.date.today().isoformat()
    first = _log_gl_day(client, rice, day, grams="100 g")     # 20.4
    second = _log_gl_day(client, rice, day, grams="50 g")     # 10.2
    _log_gl_day(client, rice, day, grams="200 g")              # 40.9, later
    r = client.get(f"/meal/{second}")
    assert f"Glycemic load for {day} up to and including this meal (2 of 3 meals):" in r.text
    # 150 g of rice is 30.675: rounded once, 30.7. Adding the meals' already
    # rounded 20.4 + 10.2 gave 30.6 until combine_gl() used total_exact.
    assert "<strong>30.7</strong>" in r.text
    r = client.get(f"/meal/{first}")
    assert "(1 of 3 meals):" in r.text and "<strong>20.4</strong>" in r.text


def test_day_page_shows_the_days_gl_so_far(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    bread = _gl_bread(db_conn)
    day = datetime.date.today().isoformat()
    m = _log_gl_day(client, rice, day, grams="100 g")
    _log_gl_day(client, bread, day, grams="50 g")
    r = client.get(f"/meal/{m}/day")
    assert "Glycemic load for the day so far (2 meals):" in r.text
    assert "&ge;&thinsp;20.4" in r.text and "53% of the carbohydrate has a GI" in r.text


def test_turning_glycemic_load_off_hides_it_everywhere_but_keeps_gi(client: TestClient, db_conn) -> None:
    rice = _gl_rice(db_conn)
    day = datetime.date.today().isoformat()
    meal_id = _log_gl_day(client, rice, day, grams="100 g")
    rid = _db.recipe_create(db_conn, name="Rice pot", description="", servings=4, instructions="")
    _db.recipe_add_ingredient(db_conn, rid, rice, "Rice, white, cooked", 400.0, "g")
    db_conn.commit()
    assert 'id="sec-glycemic"' in client.get(f"/meal/{meal_id}").text

    r = client.post("/settings/gl", data={}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#gl-tracking")
    meal = client.get(f"/meal/{meal_id}").text
    assert 'id="sec-glycemic"' not in meal and "up to and including this meal" not in meal
    assert "Glycemic Load — Full Day" not in client.get(f"/meal/{meal_id}/day").text
    assert "Glycemic load for the day so far" not in client.get(f"/meal/{meal_id}/day").text
    assert 'id="sec-glycemic"' not in client.get(f"/recipe/{rid}").text
    meals = client.get("/meals?sort=gl").text
    assert ">GL<" not in meals and 'value="gl"' not in meals
    food = client.get(f"/food/{rice}?amount=100").text
    assert "GI 73" in food and "GL 20.4" not in food
    settings = client.get("/settings").text
    assert 'id="track-gl"' in settings and 'id="track-gl" checked' not in settings
    # The daily target box is hidden, not removed, so saving the profile keeps it.
    i = settings.index('id="gl_day_target"')
    assert "hidden" in settings[settings.rfind("<div", 0, i):i]

    client.post("/settings/gl", data={"track_gl": "1"}, follow_redirects=False)
    assert 'id="sec-glycemic"' in client.get(f"/meal/{meal_id}").text


def test_nutrient_plot_offers_daily_gl_as_a_series(client: TestClient, db_conn) -> None:
    fdc_id = _gl_rice(db_conn)
    today = datetime.date.today().isoformat()
    _log_gl_day(client, fdc_id, today)

    r = client.get("/summary/nutrient-plot")
    assert 'value="gl"' in r.text
    assert "Daily glycemic load" in r.text

    r2 = client.get("/summary/nutrient-plot?nutrients=gl")
    assert r2.status_code == 200
    assert "Daily glycemic load" in r2.text


def test_nutrient_plot_says_why_a_series_is_missing(client: TestClient, db_conn) -> None:
    """A chosen series with no point in range (here GL: the day's only
    carbohydrate has no GI) gets a note instead of silently not appearing."""
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?,?,?,?,?)",
        (900002, "Bread", "SR Legacy", json.dumps({"carbs_g": 49.0, "protein_g": 9.0}), "[]"),
    )
    db_conn.commit()
    today = datetime.date.today().isoformat()
    resp = client.post("/meals/create", data={"name": "Meal", "meal_date": today}, follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add", data={"fdc_id": 900002, "food_name": "Bread", "portion_str": "100 g"},
                follow_redirects=False)

    r = client.get("/summary/nutrient-plot?submitted=1&nutrients=gl&nutrients=protein_g&smoothing=1")
    assert "Not on the plot:" in r.text
    assert "at least 80% of its carbohydrate" in r.text


def test_nutrient_plot_marks_partial_gl_days(client: TestClient, db_conn) -> None:
    fdc_id = _gl_rice(db_conn)
    db_conn.execute(
        "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?,?,?,?,?)",
        (900002, "Bread", "SR Legacy", json.dumps({"carbs_g": 49.0}), "[]"),
    )
    db_conn.commit()
    today = datetime.date.today().isoformat()
    meal_id = _log_gl_day(client, fdc_id, today)
    client.post(f"/meal/{meal_id}/add", data={"fdc_id": 900002, "food_name": "Bread", "portion_str": "10 g"},
                follow_redirects=False)

    r = client.get("/summary/nutrient-plot?submitted=1&nutrients=gl&smoothing=1")
    assert "Not on the plot:" not in r.text
    assert "1 day is partial (hollow points)" in r.text
    assert client.get("/summary/nutrient-plot/image?nutrients=gl&smoothing=1").status_code == 200


def test_trend_page_averages_daily_gl(client: TestClient, db_conn) -> None:
    fdc_id = _gl_rice(db_conn)
    today = datetime.date.today()
    for back in (0, 1):
        _log_gl_day(client, fdc_id, (today - datetime.timedelta(days=back)).isoformat())

    r = client.get("/summary/trend?days=7")
    assert r.status_code == 200
    assert "Average daily glycemic load" in r.text
    assert "over 2 of 2 day(s)" in r.text
    assert "Moderate" in r.text


def test_trend_gl_skips_days_with_incomplete_gi_coverage(client: TestClient, db_conn) -> None:
    """A day holding an unannotated carbohydrate food has no GL in the trend,
    rather than a partial total that would understate it — and the skipped
    days are named."""
    fdc_id = _gl_rice(db_conn)
    bread = _gl_bread(db_conn)
    today = datetime.date.today()
    _log_gl_day(client, fdc_id, today.isoformat())

    gap_date = (today - datetime.timedelta(days=1)).isoformat()
    resp = client.post("/meals/create", data={"name": "Gap", "meal_date": gap_date},
                       follow_redirects=False)
    gap_meal = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{gap_meal}/add",
                data={"fdc_id": bread, "food_name": "Bread, plain", "portion_str": "150 g"},
                follow_redirects=False)

    r = client.get("/summary/trend?days=7")
    assert "over 1 of 2 day(s)" in r.text
    assert gap_date in r.text


def test_settings_reports_which_gi_reference_table_is_in_use(client: TestClient) -> None:
    """Whether a GI lookup is answered by the bundled 2008 table or a
    locally-built 2021 one is otherwise invisible: the local table supersedes
    the bundled one silently, and deleting it falls back just as silently."""
    import gi_lookup
    info = gi_lookup.active_table_info()
    r = client.get("/settings")
    assert r.status_code == 200
    assert 'id="gi-table"' in r.text
    assert info["path"] in r.text
    if info["edition"] == 2021:
        assert "2021 edition" in r.text
        assert "locally built" in r.text
    else:
        # The fallback state opens itself, since it is the one a user is most
        # likely not to have noticed, and points to Settings' own Build form.
        assert 'id="gi-table" open' in r.text
        assert 'href="#gi-build-form"' in r.text
        assert "Build the 2021 table</h6>" in r.text


def test_annotate_page_badges_the_active_gi_table_edition(client: TestClient,
                                                          cached_food) -> None:
    """Shown on the closed lookup panel's summary, so the edition answering the
    search is visible without opening it."""
    import gi_lookup
    edition = gi_lookup.active_table_info()["edition"]
    r = client.get(f"/food/annotate/{cached_food['fdcId']}")
    assert r.status_code == 200
    assert f"{edition} edition</span>" in r.text
    assert "/settings#gi-table" in r.text


# --- Settings: build the 2021 GI table from uploaded PDFs --------------------

def test_settings_gi_table_build_needs_both_files(client: TestClient) -> None:
    resp = client.post("/settings/gi-table/build",
                       files=[("files", ("t1.pdf", b"%PDF-1.4", "application/pdf"))],
                       follow_redirects=False)
    assert resp.status_code == 303
    assert "gi_build_error=count" in resp.headers["location"]
    page = client.get(resp.headers["location"]).text
    assert "Choose both PDF files" in page


def test_settings_gi_table_build_starts_a_background_build(client: TestClient, monkeypatch, tmp_path) -> None:
    from numa_app.services import gi_table_build
    calls = []
    monkeypatch.setattr(gi_table_build, "start_build",
                        lambda paths, output, cleanup_dir=None: calls.append((paths, output)) or True)
    monkeypatch.setattr(backend._gi_lookup, "user_table_path", lambda: tmp_path / "gi_data_local.json")
    resp = client.post("/settings/gi-table/build", files=[
        ("files", ("b.pdf", b"%PDF-1.4 two", "application/pdf")),
        ("files", ("a.pdf", b"%PDF-1.4 one", "application/pdf")),
    ], follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].endswith("#gi-table")
    (paths, output), = calls
    assert output == tmp_path / "gi_data_local.json"
    assert sorted(p.read_bytes() for p in paths) == [b"%PDF-1.4 one", b"%PDF-1.4 two"]
    import shutil
    shutil.rmtree(paths[0].parent)      # the stubbed build never removes its uploads


def test_settings_shows_gi_build_progress_then_outcome_once(client: TestClient, monkeypatch) -> None:
    from numa_app.services import gi_table_build
    monkeypatch.setitem(gi_table_build._state, "running", True)
    page = client.get("/settings").text
    assert "Building your 2021 table" in page and "location.reload" in page
    monkeypatch.setitem(gi_table_build._state, "running", False)
    monkeypatch.setitem(gi_table_build._state, "error", "Both files are Supplemental Table 2.")
    assert "Both files are Supplemental Table 2." in client.get("/settings").text
    assert "Both files are Supplemental Table 2." not in client.get("/settings").text
    assert "Build my 2021 GI table" in client.get("/settings").text or \
        "Rebuild my 2021 GI table" in client.get("/settings").text


# --- Home-page glycemic index table notice -------------------------------
#
# A user-built 2021 table supersedes the bundled 2008 one silently, and losing
# it falls back just as silently — so the home page says so. The Annotate page
# and Settings report the same thing, but only if you go looking.
#
# These tests switch editions through a mutable dict rather than re-patching:
# monkeypatch.undo() would also revert use_test_web_prefs' _PREFS_FILE patch
# (same monkeypatch instance), sending the notice's own prefs writes to the
# real prefs.json.

def _gi_banner(client: TestClient) -> str:
    """The home page's GI-table banner headline, or "" if there is none."""
    m = re.search(r"<strong>((?:NO GLYCEMIC|YOUR 2021|GLYCEMIC INDEX LOOKUPS)[^<]*)",
                  client.get("/").text)
    return m.group(1) if m else ""


def _gi_edition(monkeypatch: pytest.MonkeyPatch, edition: int | None) -> dict:
    """Pin the active GI table's reported edition; mutate ["edition"] to change it."""
    import gi_lookup
    state = {"edition": edition, "rows": 4386 if edition == 2021 else 2487,
             "path": "/somewhere/gi_data.json"}
    monkeypatch.setattr(gi_lookup, "active_table_info", lambda: dict(state))
    return state


def test_home_says_nothing_when_the_2021_gi_table_is_in_use(client: TestClient,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """The banner is self-clearing: it exists only to report the fallback."""
    _gi_edition(monkeypatch, 2021)
    assert _gi_banner(client) == ""


def test_home_reports_the_2008_fallback_on_a_fresh_install(client: TestClient,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """Never having built a 2021 table is worth mentioning, not warning about."""
    _gi_edition(monkeypatch, 2008)
    assert _gi_banner(client).startswith("GLYCEMIC INDEX LOOKUPS ARE USING THE 2008 TABLE")


def test_home_warns_loudly_and_persistently_when_a_2021_table_goes_missing(
        client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The case the banner exists for. It must keep saying so on every later
    load, not soften to the generic message once the transition has passed."""
    state = _gi_edition(monkeypatch, 2021)
    assert _gi_banner(client) == ""                      # 2021 recorded as seen
    state["edition"] = 2008
    for _ in range(3):
        assert _gi_banner(client).startswith("YOUR 2021 GLYCEMIC INDEX TABLE IS NO LONGER")


def test_home_gi_notice_dismissal_re_arms_if_a_2021_table_returns(
        client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Dismissing silences the notice you have read, not the next disappearance."""
    state = _gi_edition(monkeypatch, 2008)
    assert _gi_banner(client)
    client.post("/gi-table-notice/ack-banner", follow_redirects=False)
    assert _gi_banner(client) == ""

    state["edition"] = 2021
    assert _gi_banner(client) == ""                      # in use: nothing to say
    state["edition"] = 2008
    assert _gi_banner(client).startswith("YOUR 2021 GLYCEMIC INDEX TABLE IS NO LONGER")


def test_home_gi_notice_for_no_table_at_all_cannot_be_dismissed(
        client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """No lookup can return anything in this state, so it is not silenceable."""
    _gi_edition(monkeypatch, None)
    client.post("/gi-table-notice/ack-banner", follow_redirects=False)
    r = client.get("/")
    assert "NO GLYCEMIC INDEX TABLE FOUND" in r.text
    assert "gi-table-notice-dismiss-checkbox" not in r.text


def test_home_gi_notice_can_be_opted_out_of_entirely(client: TestClient,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """For anyone not recording GI data at all: no notice in any state, including
    the missing-table one the per-notice dismissal deliberately cannot silence."""
    state = _gi_edition(monkeypatch, 2008)
    assert _gi_banner(client)
    client.post("/settings/gi-notices", data={"gi_opt_out": "1"}, follow_redirects=False)
    for edition in (2008, None, 2021):
        state["edition"] = edition
        assert _gi_banner(client) == "", f"notice shown despite opt-out (edition {edition})"

    # And it is reversible: the loud case comes back on un-ticking it.
    state["edition"] = 2021
    client.get("/")
    client.post("/settings/gi-notices", data={}, follow_redirects=False)
    state["edition"] = 2008
    assert _gi_banner(client).startswith("YOUR 2021 GLYCEMIC INDEX TABLE IS NO LONGER")


def test_settings_shows_the_gi_notice_opt_out_state(client: TestClient) -> None:
    r = client.get("/settings")
    assert 'id="gi-notices-off"' in r.text
    assert "checked" not in r.text.split('id="gi-notices-off"')[1][:40]
    client.post("/settings/gi-notices", data={"gi_opt_out": "1"}, follow_redirects=False)
    r = client.get("/settings")
    assert "checked" in r.text.split('id="gi-notices-off"')[1][:40]
    assert "not in use" in r.text


def test_gi_opt_out_stops_the_add_a_food_detour_for_a_missing_gi(
        client: TestClient, cached_food, db_conn) -> None:
    """The point of the opt-out: having said no to GI data, adding a food must
    not divert to the Annotate page to ask for a GI value. A food still missing
    a DIAAS estimate must keep diverting, since that was not opted out of."""
    fdc_id = cached_food["fdcId"]
    resp = client.post("/meals/create", data={"name": "Lunch",
                                              "meal_date": datetime.date.today().isoformat()},
                       follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])

    def add() -> str:
        r = client.post(f"/meal/{meal_id}/add",
                        data={"fdc_id": fdc_id, "food_name": cached_food["name"],
                              "portion_str": "100 g"}, follow_redirects=False)
        return r.headers["location"]

    assert "/food/annotate/" in add()          # baseline: asks about GI and DIAAS

    client.post("/settings/gi-notices", data={"gi_opt_out": "1"}, follow_redirects=False)
    # Still diverts, but now only on DIAAS's account — and the page says so.
    location = add()
    assert "/food/annotate/" in location
    page = client.get(f"/food/annotate/{fdc_id}?next=/meal/{meal_id}").text
    assert "Asking for this one" in page                       # DIAAS
    assert page.count("Asking for this one") == 1
    assert "turned off</strong> in" in page                   # the folded-away GI block

    # With DIAAS settled, nothing is left to ask about: no detour at all.
    _db.set_food_annotation(db_conn, fdc_id, gi_estimate=None, gi_source=None,
                            gi_no_prompt=False, diaas_estimate=1.0,
                            diaas_no_prompt=False, prep_context=None)
    db_conn.commit()
    assert "/food/annotate/" not in add()


def test_gi_opt_out_preserves_a_foods_own_gi_prompt_choice(client: TestClient,
                                                           cached_food, db_conn) -> None:
    """Saving the Annotate form while opted out must not clear a per-food
    'never ask about this one' flag — it matters again if the opt-out is
    switched back off, and set_food_annotation() overwrites the column."""
    fdc_id = cached_food["fdcId"]
    _db.set_food_annotation(db_conn, fdc_id, gi_estimate=None, gi_source=None,
                            gi_no_prompt=True, diaas_estimate=None,
                            diaas_no_prompt=False, prep_context=None)
    db_conn.commit()

    client.post("/settings/gi-notices", data={"gi_opt_out": "1"}, follow_redirects=False)
    client.post(f"/food/annotate/{fdc_id}", data={"diaas_estimate": "1.0"},
                follow_redirects=False)
    assert _db.get_food_annotation(db_conn, fdc_id)["gi_no_prompt"] == 1


def test_user_edited_usda_food_shows_origin_and_mark(client: TestClient, cached_food) -> None:
    fdc_id = cached_food["fdcId"]
    with _db.get_db() as conn:
        origin = _db.get_cached_food(conn, fdc_id)["data_type"]
        assert "user-edited" not in client.get(f"/food/{fdc_id}").text
        _db.mark_user_edited(conn, fdc_id)
    assert f"{origin} · user-edited" in client.get(f"/food/{fdc_id}").text
    assert f"{origin} · user-edited" in client.get("/food/cache").text


def test_annotating_a_food_marks_it_user_edited(client: TestClient, cached_food) -> None:
    fdc_id = cached_food["fdcId"]
    client.post(f"/food/annotate/{fdc_id}", data={"gi_estimate": "45", "diaas_estimate": "", "prep_context": ""})
    with _db.get_db() as conn:
        assert fdc_id in _db.user_edited_ids(conn)


def test_starter_food_toggle_is_on_food_cache_and_only_when_running_from_source(
    client: TestClient, cached_food, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Curating the starter set is the project owner's job; the packaged
    program (sys.frozen) neither shows the button nor accepts the request.
    The button lives on the Food Cache list and returns to the same row."""
    import web.backend as _backend
    fdc_id = cached_food["fdcId"]
    assert f'action="/food/{fdc_id}/toggle-starter"' in client.get("/food/cache").text
    assert "toggle-starter" not in client.get(f"/food/{fdc_id}").text  # moved off the food page

    resp = client.post(f"/food/{fdc_id}/toggle-starter",
                       data={"next": "/food/cache?q=&sort=name"}, follow_redirects=False)
    assert resp.headers["location"] == "/food/cache?q=&sort=name"
    with _db.get_db() as conn:
        assert _db.get_cached_food(conn, fdc_id)["name"].startswith("* ")
    assert "Unmark as<br>starter food" in client.get("/food/cache").text

    monkeypatch.setattr(_backend, "_is_curator", lambda: False)
    assert "toggle-starter" not in client.get("/food/cache").text
    resp = client.post(f"/food/{fdc_id}/toggle-starter", follow_redirects=False)
    assert resp.status_code == 404
    with _db.get_db() as conn:
        assert _db.get_cached_food(conn, fdc_id)["name"].startswith("* ")  # unchanged


def test_recipe_details_save_button_is_not_cancelled(client: TestClient, db_conn) -> None:
    """The "Save recipe details" button and "View recipe" link sit inside the
    Recipe details <summary>. A click handler there called preventDefault()
    to stop the section collapsing, which also cancelled the button's submit
    and the link's navigation: from 2026-09-24 the button saved nothing and
    the page then warned about unsaved changes. Browsers don't toggle a
    <details> when a button or link inside its summary is clicked, so no
    handler is needed (checked in Chromium and Firefox, 2026-09-30)."""
    rid = _db.recipe_create(db_conn, name="R", description="", servings=1, instructions="")
    db_conn.commit()
    html = client.get(f"/recipe/{rid}/edit").text
    assert 'id="save-recipe-details"' in html
    assert "summary.addEventListener('click'" not in html


def test_custom_profile_compare_checked_foods_puts_profile_first_with_return(
    client: TestClient, cached_food, db_conn
) -> None:
    """Edit Custom Profile's "Compare checked foods" opens Compare with the
    profile being edited first, then the checked results, plus a "Back to
    editing" button that survives Compare's own add/remove round-trips and
    never points outside numa."""
    fdc_id = cached_food["fdcId"]
    _db.cache_food(db_conn, fdc_id=-777, name="Other draft", data_type="User Drafted",
                   brand=None, serving_size=None, serving_unit=None,
                   nutrients={"protein_g": 5.0}, portions=[])
    db_conn.commit()

    edit = client.get(f"/food/custom-profiles/{fdc_id}/edit?nutrient_source_q=Other")
    assert 'name="pick"' in edit.text and "Compare checked foods with this one" in edit.text

    resp = client.get(f"/food/custom-profiles/{fdc_id}/compare",
                      params={"pick": ["-777|", "-777|", "junk"]}, follow_redirects=False)
    assert resp.status_code == 303
    loc = resp.headers["location"]
    assert loc.startswith(f"/compare?items=f{fdc_id},f-777&return_to=")

    page = client.get(loc)
    assert 'id="compare-return"' in page.text
    assert f"Back to editing {cached_food['name']}" in page.text
    assert 'name="return_to"' in page.text

    removed = client.post("/compare/remove", data={
        "remove_kind": "food", "remove_id": -777, "items": f"f{fdc_id},f-777",
        "return_to": f"/food/custom-profiles/{fdc_id}/edit#sec-copy-nutrients",
    }, follow_redirects=False)
    assert "return_to=" in removed.headers["location"]
    # The edit page's own return link carries a #section fragment.
    assert f"Back to editing {cached_food['name']}" in client.get(removed.headers["location"]).text

    hostile = client.get(f"/compare?items=f{fdc_id}&return_to=//evil.example/x")
    assert 'id="compare-return"' not in hostile.text


def test_compare_from_fill_from_links_to_review(client: TestClient, db_conn, cached_food) -> None:
    """Compare opened from a food's fill-from page offers, for each other
    compared food, a jump to the review screen that fills the first food
    from it; opened from anywhere else, it doesn't."""
    fdc_id = cached_food["fdcId"]
    _db.cache_food(db_conn, fdc_id=-778, name="Fill source", data_type="User Drafted",
                   brand=None, serving_size=None, serving_unit=None,
                   nutrients={"protein_g": 5.0}, portions=[])
    db_conn.commit()
    page = client.get("/compare", params={
        "items": f"f{fdc_id},f-778", "return_to": f"/food/{fdc_id}/fill-from?q=okara"}).text
    assert 'id="compare-fill-from"' in page
    assert (f"/food/{fdc_id}/review-incoming?source=food&source_fdc_id=-778"
            f"&next=/food/{fdc_id}") in page
    assert f"Fill in {cached_food['name']}" in page and "from Fill source" in page
    assert f"source_fdc_id={fdc_id}&" not in page  # never from itself
    plain = client.get("/compare", params={"items": f"f{fdc_id},f-778"}).text
    assert 'id="compare-fill-from"' not in plain


def test_compare_while_filling_in_offers_a_choice_per_nutrient(client: TestClient, db_conn, cached_food) -> None:
    """Opened from Fill in nutrients from another food, Compare lets each
    nutrient's value be picked from any compared food (2026-12-01), always
    per 100 g, without the amount boxes or sort markers."""
    fdc_id = cached_food["fdcId"]
    _db.cache_food(db_conn, fdc_id=-778, name="Fill source", data_type="User Drafted",
                   brand=None, serving_size=None, serving_unit=None,
                   nutrients={"protein_g": 5.0, "water_g": 80.0}, portions=[])
    db_conn.commit()
    page = client.get("/compare", params={
        "items": f"f{fdc_id}@50,f-778", "return_to": f"/food/{fdc_id}/fill-from?q=x"}).text
    assert 'id="fill-many-form"' in page and "Fill in the chosen values" in page
    assert 'name="pick_water_g"' in page and 'value="-778"' in page
    assert 'name="amount_food_' not in page and 'class="sort-badge"' not in page
    plain = client.get("/compare", params={"items": f"f{fdc_id},f-778"}).text
    assert 'id="fill-many-form"' not in plain and 'class="sort-badge"' in plain


def test_compare_fill_mode_offers_highest_for_missing_per_group(client: TestClient, db_conn) -> None:
    """In fill mode each nutrient group has a button that chooses, where the
    food being filled in has no value, the highest among the other foods:
    the target's radio is marked missing only for a nutrient it lacks (a
    stored 0 is a value), and each source's radio carries its value."""
    for fid, name, nuts in [(-811, "Target", {"protein_g": 1.0, "fat_g": 0.0}),
                            (-812, "Low", {"protein_g": 2.0, "water_g": 50.0, "fat_g": 3.0}),
                            (-813, "High", {"protein_g": 3.0, "water_g": 70.0, "fat_g": 4.0})]:
        _db.cache_food(db_conn, fdc_id=fid, name=name, data_type="User Drafted", brand=None,
                       serving_size=None, serving_unit=None, nutrients=nuts, portions=[])
    db_conn.commit()
    page = client.get("/compare", params={"items": "f-811,f-812,f-813",
                                          "return_to": "/food/-811/fill-from?q=x"}).text
    assert "js-fill-group-max" in page and "Choose the highest for its missing values" in page
    radios = {}
    for chunk in page.split('<input type="radio"')[1:]:
        tag = chunk.split(">", 1)[0]
        if 'name="pick_' in tag:
            key = tag.split('name="pick_', 1)[1].split('"', 1)[0]
            radios.setdefault(key, []).append(tag)
    assert "data-missing" in radios["water_g"][0]          # none at all
    assert "data-missing" not in radios["fat_g"][0]        # a stored 0
    assert "data-missing" not in radios["protein_g"][0]
    assert 'data-v="70.0"' in radios["water_g"][2]
    plain = client.get("/compare", params={"items": "f-811,f-812"}).text
    assert "js-fill-group-max" not in plain


def test_compare_fill_mode_copies_gi_and_diaas(client: TestClient, db_conn) -> None:
    """In fill mode the nutrient table ends with a GI and DIAAS group, the
    food being filled in marked missing where it has neither; a pick copies
    the figure into its annotation, saying where it came from."""
    for fid, name in [(-821, "Plain target"), (-822, "Src one"), (-823, "Src two")]:
        _db.cache_food(db_conn, fdc_id=fid, name=name, data_type="User Drafted", brand=None,
                       serving_size=None, serving_unit=None, nutrients={"protein_g": 10.0}, portions=[])
    _db.upsert_food_annotation(db_conn, -822, gi_estimate=40.0, gi_source="Sydney table",
                               diaas_estimate=0.7, diaas_source="A paper")
    _db.upsert_food_annotation(db_conn, -823, gi_estimate=55.0, gi_source="Typed")
    db_conn.commit()
    params = {"items": "f-821,f-822,f-823", "return_to": "/food/-821/fill-from?q=x"}
    page = client.get("/compare", params=params).text
    group = page.split("<strong>GI and DIAAS</strong>", 1)[1].split("</tbody>", 1)[0]
    assert 'name="pick_gi"' in group and 'name="pick_diaas"' in group
    assert group.count("data-missing") == 2 and 'data-v="55"' in group and 'data-v="0.7"' in group
    assert "GI and DIAAS" not in client.get("/compare", params={"items": "f-821,f-822"}).text
    client.post("/food/-821/fill-from-many", data={"pick_gi": "-823", "pick_diaas": "-822"})
    ann = _db.get_food_annotation(db_conn, -821)
    assert ann["gi_estimate"] == 55.0 and ann["gi_source"].startswith("Copied from Src two (#-823): Typed")
    assert ann["diaas_estimate"] == 0.7 and ann["diaas_source"].startswith("Copied from Src one (#-822): A paper")


def test_fill_from_many_takes_each_nutrient_from_its_chosen_food(client: TestClient, db_conn) -> None:
    for fid, name, nuts in [(-801, "Target", {"protein_g": 1.0}),
                            (-802, "Source A", {"protein_g": 9.0, "water_g": 10.0}),
                            (-803, "Source B", {"protein_g": 2.0, "water_g": 70.0})]:
        _db.cache_food(db_conn, fdc_id=fid, name=name, data_type="User Drafted", brand=None,
                       serving_size=None, serving_unit=None, nutrients=nuts, portions=[])
    db_conn.commit()
    r = client.post("/food/-801/fill-from-many",
                    data={"pick_protein_g": "-802", "pick_water_g": "-803", "pick_fat_g": ""},
                    follow_redirects=False)
    assert r.status_code == 303 and "incoming_applied=2" in r.headers["location"]
    with _db.get_db() as conn:
        row = _db.get_cached_food(conn, -801)
        assert not _db.estimated_keys(conn, -801) & {"protein_g", "water_g"}   # copied = the user's edit
    nuts = json.loads(row["nutrients_json"])
    assert nuts["protein_g"] == 9.0 and nuts["water_g"] == 70.0
    assert "Source A" in row["notes"] and "Source B" in row["notes"]


def test_fill_from_offers_a_claude_prompt(client: TestClient, cached_food) -> None:
    """Fill in nutrients from another food offers a Claude AI prompt for when
    no food has the values (reported 2026-12-01: wild blueberries, no amino
    acid source anywhere). It asks for what this food is missing, or only its
    amino acids when that's what the page was opened for."""
    fid = cached_food["fdcId"]
    page = client.get(f"/food/{fid}/fill-from", params={"q": "nothing like this at all"}).text
    box = page.split('id="fill-ask-claude"')[1].split("</div>")[0]
    assert 'action="/food/cache/claude-fetch"' in box
    assert f'name="fdc_id" value="{fid}"' in box and 'name="group"' not in box
    assert "the nutrient groups this food is missing" in box
    aa = client.get(f"/food/{fid}/fill-from", params={"want": "aa"}).text
    aa_box = aa.split('id="fill-ask-claude"')[1].split("</div>")[0]
    assert 'name="group" value="aa"' in aa_box and "amino acids" in aa_box
    assert f'value="/food/{fid}/fill-from?want=aa"' in aa_box
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [fid], "back": f"/food/{fid}/fill-from"})
    assert resp.status_code == 200 and cached_food["name"] in resp.text


@pytest.mark.parametrize("n,folded", [(6, False), (7, True)])
def test_db_check_folds_a_list_longer_than_six(client: TestClient, n: int, folded: bool) -> None:
    """Foods -> 9: a list of more than 6 entries starts folded behind its
    count line; 6 or fewer show open."""
    import db as _dbm
    with _dbm.get_db() as conn:
        for i in range(n):
            _dbm.cache_food(conn, 998900 + i, f"Impossible food {i}", "Branded", None, 100.0, "g",
                            {"calories": 100, "protein_g": -1, "carbs_g": 10, "fat_g": 1})
    html = client.get("/food/cache/db-check").text
    assert "Impossible food 0" in html
    assert ('data-remember="dbcheck-food-problems"' in html) is folded


def test_calorie_note_on_meal_page_and_db_check(client: TestClient, db_conn) -> None:
    """A food with macros but no calories gets estimated calories on save, and
    the meal page + Foods > 9 say so; a food whose calories don't fit its
    macros is flagged on both too."""
    import json as _json
    import db as _dbm
    with _dbm.get_db() as conn:
        _dbm.cache_food(conn, 998801, "Almond test", "Foundation", None, 100.0, "g",
                        {"protein_g": 21.2, "carbs_g": 21.6, "fat_g": 49.9})
        _dbm.cache_food(conn, 998802, "Broken salt test", "Branded", None, 100.0, "g",
                        {"calories": 0, "protein_g": 0, "carbs_g": 1000, "fat_g": 150})
    stored = _json.loads(db_conn.execute(
        "SELECT nutrients_json FROM foods WHERE fdc_id = 998801").fetchone()[0])
    assert stored["calories"] == pytest.approx(620.3, abs=0.1)

    meal_id = int(client.post("/meals/create", data={"name": "Snack", "meal_date": "2026-07-11"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    for fid, name in ((998801, "Almond test"), (998802, "Broken salt test")):
        client.post(f"/meal/{meal_id}/add", data={"fdc_id": fid, "food_name": name, "portion_str": "30 g"},
                    follow_redirects=False)
    html = client.get(f"/meal/{meal_id}").text
    assert "% from measured values" in html
    assert "estimated from its protein, carbs and fat" in html
    assert "far from what its own protein, carbs and fat imply" in html

    html = client.get("/food/cache/db-check").text
    assert 'id="calories"' in html
    assert "Almond test" in html and "Broken salt test" in html
    assert "1000 g of carbohydrate per 100 g" in html   # impossible value
    assert "calories estimated from its protein" in html


def test_missing_aa_not_needed_button_hides_food(client: TestClient) -> None:
    """Missing Amino Acid Profiles: each food gets an "amino acids not
    needed" button that returns to the meal; once marked, the food is no
    longer listed and a footnote counts it."""
    import db as _dbm
    aa = {k: 1.0 for k in ("aa_tryptophan_g", "aa_threonine_g", "aa_isoleucine_g", "aa_leucine_g",
                           "aa_lysine_g", "aa_methionine_g", "aa_phenylalanine_g", "aa_valine_g",
                           "aa_histidine_g")}
    with _dbm.get_db() as conn:
        _dbm.cache_food(conn, 998811, "Lentil test", "Foundation", None, 100.0, "g",
                        {"calories": 350, "protein_g": 25, "carbs_g": 60, "fat_g": 1, **aa})
        _dbm.cache_food(conn, 998812, "Supplement test", "Branded", None, 100.0, "g",
                        {"calories": 300, "protein_g": 20, "carbs_g": 50, "fat_g": 2})
    meal_id = int(client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-12"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    for fid, name in ((998811, "Lentil test"), (998812, "Supplement test")):
        client.post(f"/meal/{meal_id}/add", data={"fdc_id": fid, "food_name": name, "portion_str": "50 g"},
                    follow_redirects=False)
    html = client.get(f"/meal/{meal_id}").text
    section = html[html.index('id="sec-missing-aa"'):]
    assert "Supplement test" in section
    assert 'action="/food/998812/data-ignore"' in section
    assert "#missing-aa-off" in section

    r = client.post("/food/998812/data-ignore",
                    data={"group": "aa", "next": f"/meal/{meal_id}#sec-missing-aa"},
                    follow_redirects=False)
    assert r.headers["location"] == f"/meal/{meal_id}#sec-missing-aa"
    html = client.get(f"/meal/{meal_id}").text
    assert 'id="sec-missing-aa"' not in html

    # An off-site `next` falls back to the food page.
    r = client.post("/food/998812/data-ignore",
                    data={"group": "aa", "ignored": 0, "next": "//evil.example"},
                    follow_redirects=False)
    assert r.headers["location"] == "/food/998812"


def test_small_amount_never_shows_a_nonzero_value_as_zero() -> None:
    """The Top contributions by nutritional element table's amount/% cells: a tiny non-zero share gets extra
    decimals instead of reading as 0.0 (confusing next to a non-zero %)."""
    f = backend._small_amount
    assert f(12.345) == "12.3"
    assert f(0) == "0.0"
    assert f(0.04) == "0.04"
    assert f(0.004) == "0.004"
    assert f(0.0004) == "<0.001"
    assert f(None) == ""


def test_rank_contributors_pct_keeps_tiny_shares() -> None:
    from numa_app.services.top_contributors import rank_contributors
    items = [
        {"food_name": "Lentils", "fdc_id": 1, "nutrients_100g": {"protein_g": 25.0}, "grams": 100},
        {"food_name": "Salt", "fdc_id": 2, "nutrients_100g": {"protein_g": 0.01}, "grams": 100},
    ]
    result = rank_contributors(items, "protein_g")
    salt = next(c for c in result["items"] if c["food_name"] == "Salt")
    assert 0 < salt["pct"] < 0.05
    assert backend._small_amount(salt["pct"]) != "0.0"


def test_portion_amount_resaves_unchanged(client: TestClient, db_conn) -> None:
    """An ingredient entered as "2 p1" is stored as "2 × <portion>"; the Edit
    box offers that text back, and saving it unchanged must work."""
    _db.cache_food(db_conn, 997101, "Egg resave test", "SR Legacy", None, 100.0, "g",
                   {"calories": 143.0, "protein_g": 12.6}, [{"description": "1 large egg", "gram_weight": 50.0}])
    db_conn.commit()
    resp = client.post("/recipe/new", data={"name": "Eggs", "servings": 1}, follow_redirects=False)
    rid = int(resp.headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(f"/recipe/{rid}/ingredient/add",
                data={"fdc_id": 997101, "food_name": "Egg resave test", "portion_str": "2 p1"},
                follow_redirects=False)
    ing = _db.recipe_get_ingredients(db_conn, rid)[0]
    assert (ing["amount"], ing["unit"]) == (100.0, "2 × 1 large egg")
    r = client.post(f"/recipe/{rid}/ingredient/{ing['id']}/edit",
                    data={"portion_str": ing["unit"], "food_name": "Egg resave test"}, follow_redirects=False)
    assert "error=" not in r.headers["location"]
    ing = _db.recipe_get_ingredients(db_conn, rid)[0]
    assert (ing["amount"], ing["unit"]) == (100.0, "2 × 1 large egg")


def _whatif_meal(client: TestClient, cached_food: dict, meal_date: str, grams: str = "200 g") -> int:
    meal_id = int(
        client.post("/meals/create", data={"name": "Lunch", "meal_date": meal_date}, follow_redirects=False)
        .headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": grams},
                follow_redirects=False)
    return meal_id


def test_whatif_remove_shows_before_and_after(client: TestClient, cached_food: dict) -> None:
    """What-if: removing the only food eaten takes protein from its average to 0,
    and the page says which meals the change touched."""
    _whatif_meal(client, cached_food, "2026-07-15")
    resp = client.get("/analysis/whatif", params={
        "ranges_raw": "2026-07-15", "e_op": "remove", "e_item": f"U{cached_food['fdcId']}",
        "e_with": "", "e_amt": "", "e_basis": "grams"})
    assert resp.status_code == 200
    assert "1 meal(s) on 1 day(s)" in resp.text
    assert "found in 1 meal(s) on 1 day(s)" in resp.text
    assert "Protein" in resp.text and "&minus;62" in resp.text   # 200 g x 31 g/100 g


def test_whatif_add_with_portion_text(client: TestClient, cached_food: dict) -> None:
    _whatif_meal(client, cached_food, "2026-07-15")
    _whatif_meal(client, cached_food, "2026-07-16")
    resp = client.get("/analysis/whatif", params={
        "ranges_raw": "2026-07-15:2026-07-16", "e_op": "add", "e_item": f"U{cached_food['fdcId']}",
        "e_with": "", "e_amt": "100 g", "e_basis": "grams"})
    assert "added on 2 day(s)" in resp.text
    assert "+31" in resp.text


def test_whatif_bad_rows_are_explained_not_fatal(client: TestClient, cached_food: dict) -> None:
    _whatif_meal(client, cached_food, "2026-07-15")
    resp = client.get("/analysis/whatif", params={
        "ranges_raw": "2026-07-15", "e_op": ["add", "replace"], "e_item": ["X99", f"U{cached_food['fdcId']}"],
        "e_with": ["", ""], "e_amt": ["", ""], "e_basis": ["grams", "grams"]})
    assert resp.status_code == 200
    assert "Change 1:" in resp.text and "not a food or recipe code" in resp.text
    assert "Change 2: choose what to replace it with" in resp.text


def test_whatif_changes_nothing_in_the_database(client: TestClient, cached_food: dict, db_path) -> None:
    import hashlib
    _whatif_meal(client, cached_food, "2026-07-15")
    client.get("/analysis/whatif", params={"ranges_raw": "2026-07-15"})   # settle any first-visit work
    digest = hashlib.sha256(db_path.read_bytes()).hexdigest()
    client.get("/analysis/whatif", params={
        "ranges_raw": "2026-07-15", "e_op": ["remove", "add"],
        "e_item": [f"U{cached_food['fdcId']}", f"U{cached_food['fdcId']}"],
        "e_with": ["", ""], "e_amt": ["", "50 g"], "e_basis": ["grams", "grams"]})
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest


def test_food_use_bare_date_line_is_a_one_day_range(client: TestClient, cached_food: dict) -> None:
    _whatif_meal(client, cached_food, "2026-07-15")
    _whatif_meal(client, cached_food, "2026-07-16")
    resp = client.get("/analysis/food-use", params={"ranges_raw": "2026-07-16"})
    assert "1 meal(s) across 1 distinct day(s)" in resp.text
    assert "try removing" in resp.text


def test_date_lines_without_leading_zeros_are_not_flipped() -> None:
    """"2026-6-1" once sorted after "2026-10-06" as text, so the range was
    silently swapped and covered only one day."""
    from web.backend import _parse_date_range_lines, _bad_date_lines
    assert _parse_date_range_lines("2026-6-1:2026-10-06") == [("2026-06-01", "2026-10-06")]
    assert _parse_date_range_lines("2026-9-3") == [("2026-09-03", "2026-09-03")]
    assert _parse_date_range_lines("2026-02-30\nnonsense\n") == []
    assert _bad_date_lines("2026-6-1\n2026-02-30\n\nnonsense") == ["2026-02-30", "nonsense"]


def test_whatif_unpadded_range_finds_the_meals(client: TestClient, cached_food: dict) -> None:
    _whatif_meal(client, cached_food, "2026-07-15")
    resp = client.get("/analysis/whatif", params={
        "ranges_raw": "2026-6-1:2026-10-06", "e_op": "remove", "e_item": f"U{cached_food['fdcId']}",
        "e_with": "", "e_amt": "", "e_basis": "grams"})
    assert "found in 1 meal(s) on 1 day(s)" in resp.text
    assert "Dates searched: 2026-06-01 to 2026-10-06" in resp.text


def test_whatif_has_calendar_date_picker(client: TestClient, cached_food: dict) -> None:
    """Dates can be picked on a calendar that marks the days with meals; only the box is submitted."""
    _whatif_meal(client, cached_food, "2026-07-15")
    html = client.get("/analysis/whatif").text
    assert 'class="date-cal" data-box="ranges_raw" data-logged="2026-07-15"' in html
    assert "js-cal-q-add" in html
    form = html[html.index('id="whatif-form"'):html.index("</form>")]
    cal = form[form.index('class="date-cal"'):]
    assert " name=" not in cal[:cal.index("date-cal-foot")]


def test_whatif_eaten_lists_what_the_chosen_meals_hold(client: TestClient, cached_food: dict) -> None:
    """What-if: Meals' food/recipe box lists what was eaten on the chosen days, so no code is needed."""
    _whatif_meal(client, cached_food, "2026-07-15")
    _whatif_meal(client, cached_food, "2026-07-16")
    code = f"U{cached_food['fdcId']}"
    data = client.get("/analysis/whatif/eaten", params={"ranges_raw": "2026-07-15:2026-07-16"}).json()
    assert data["selected"] == 2 and data["days"] == 2
    assert [(r["code"], r["detail"]) for r in data["results"]] == [(code, "eaten on 2 of 2 days")]
    word = cached_food["name"].split()[0].strip(",")
    assert client.get("/analysis/whatif/eaten", params={"ranges_raw": "2026-07-15", "q": word}).json()["results"][0]["code"] == code
    assert client.get("/analysis/whatif/eaten", params={"ranges_raw": "2026-07-15", "q": "zzzz"}).json()["results"] == []
    assert client.get("/analysis/whatif/eaten", params={"ranges_raw": "2020-01-01"}).json()["selected"] == 0


def test_whatif_eaten_names_a_typed_code_even_when_not_eaten(client: TestClient, cached_food: dict) -> None:
    """A typed code is always named, so "nothing to change" can't read as "code not understood"."""
    _whatif_meal(client, cached_food, "2026-07-15")
    code = f"U{cached_food['fdcId']}"
    eaten = client.get("/analysis/whatif/eaten", params={"ranges_raw": "2026-07-15", "q": code.lower()}).json()
    assert eaten["typed"] == {"code": code, "name": cached_food["name"], "kind": "food"} and len(eaten["results"]) == 1
    other_day = client.get("/analysis/whatif/eaten", params={"ranges_raw": "2026-07-15", "q": code}).json()
    assert other_day["typed"]["name"] == cached_food["name"]
    not_eaten = client.get("/analysis/whatif/eaten", params={"ranges_raw": "2026-07-16", "q": code}).json()
    assert not_eaten["selected"] == 0 or not_eaten["results"] == []
    _whatif_meal(client, cached_food, "2026-07-17")
    none_that_day = client.get("/analysis/whatif/eaten", params={"ranges_raw": "2026-07-17", "q": "R999999"}).json()
    assert none_that_day["typed"] == {"code": "R999999", "name": None, "kind": "recipe"} and none_that_day["results"] == []


def test_top_contributors_choice_is_remembered_per_kind_of_page(client: TestClient, cached_food: dict) -> None:
    """Rank by and Show stay as chosen when the meal page reloads for anything
    else (no rank in the address); recipe pages keep their own choice."""
    meal_id = _whatif_meal(client, cached_food, "2026-07-15")
    def picked(html, name):
        sel = html[html.index(f'name="{name}"'):]
        sel = sel[:sel.index("</select>")]
        return sel[sel.index(" selected") - 60:sel.index(" selected")].split('value="')[-1].split('"')[0]
    html = client.get(f"/meal/{meal_id}").text
    assert picked(html, "rank") == "protein_g"
    client.get(f"/meal/{meal_id}", params={"rank": "calories", "top_n": "5"})
    html = client.get(f"/meal/{meal_id}").text
    assert picked(html, "rank") == "calories"
    # (One food: no Show menu is drawn, but the choice is kept for meal pages.)
    assert backend._load_prefs_file()["contributor_top_n_meal"] == "5"
    rid = _make_recipe(client, "Remembered rank soup", 2, cached_food["fdcId"], cached_food["name"], "100 g")
    assert picked(client.get(f"/recipe/{rid}").text, "rank") == "protein_g"


def test_averages_page_lists_the_foods_behind_each_average(client: TestClient, cached_food: dict) -> None:
    """Averages page: Top contributions by nutritional element over the period, each food at its
    average per logged day (so the rows add up to the average) and its share."""
    _whatif_meal(client, cached_food, "2026-07-15", "200 g")
    _whatif_meal(client, cached_food, "2026-07-16", "100 g")
    html = client.get("/summary/range", params={"start": "2026-07-15", "end": "2026-07-16", "rank": "calories"}).text
    sec = html[html.index('id="sec-contributors"'):]
    sec = sec[:sec.index("</section>")]
    per_day = cached_food["nutrients"]["calories"] * 150 / 100       # 300 g over 2 days
    assert cached_food["name"] in sec and "average per day" in sec
    assert f'{per_day:.1f}' in sec.replace(",", "") and "100%" in sec
    assert 'name="start" value="2026-07-15"' in sec            # the form keeps the period
    # The choice is remembered for this page, like on meal pages.
    again = client.get("/summary/range", params={"start": "2026-07-15", "end": "2026-07-16"}).text
    assert '<option value="calories" selected>' in again
    assert 'id="sec-contributors"' not in client.get("/summary/range").text   # nothing chosen yet


def test_food_use_reports_date_lines_it_could_not_read(client: TestClient) -> None:
    resp = client.get("/analysis/food-use", params={"ranges_raw": "2026-13-01:2026-14-01"})
    assert "were left out: 2026-13-01:2026-14-01" in resp.text


def test_whatif_states_which_days_are_averaged(client: TestClient, cached_food: dict) -> None:
    """Day 1 logs a recipe, day 2 the bare food: removing the recipe touches 1 of 2 days."""
    rid = int(client.post("/recipe/new", data={"name": "Stew", "servings": 1}, follow_redirects=False)
              .headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(f"/recipe/{rid}/ingredient/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": "100 g"},
                follow_redirects=False)
    meal_id = int(client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-15"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add-recipe",
                data={"recipe_id": rid, "recipe_name": "Stew", "servings": 1, "mode": "recipe"},
                follow_redirects=False)
    _whatif_meal(client, cached_food, "2026-07-16")
    params = {"ranges_raw": "2026-07-15:2026-07-16", "e_op": "remove", "e_item": f"R{rid}",
              "e_with": "", "e_amt": "", "e_basis": "grams"}
    resp = client.get("/analysis/whatif", params=params)
    assert "all 2 day(s) with meals logged in your selection" in resp.text
    assert "was eaten on 1 of them" in resp.text
    resp = client.get("/analysis/whatif", params={**params, "days": "touched"})
    assert "the 1 day(s) when something you" in resp.text
    assert "out of 2 day(s) with meals logged" in resp.text


def test_whatif_summary_rows_say_before_and_after(client: TestClient, cached_food: dict) -> None:
    _whatif_meal(client, cached_food, "2026-07-15")
    resp = client.get("/analysis/whatif", params={"ranges_raw": "2026-07-15"})
    assert "Before (as logged)" in resp.text and "After your changes" in resp.text
    assert "Protein (DCP)" in resp.text and "Sugars" in resp.text


def _whatif_recipe(client: TestClient, cached_food: dict, name: str, grams: str = "100 g") -> int:
    rid = int(client.post("/recipe/new", data={"name": name, "servings": 2}, follow_redirects=False)
              .headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(f"/recipe/{rid}/ingredient/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"], "portion_str": grams},
                follow_redirects=False)
    return rid


def test_whatif_recipes_shows_per_serving_after_and_change(client: TestClient, cached_food: dict) -> None:
    rid = _whatif_recipe(client, cached_food, "Chicken Bake")
    resp = client.get("/analysis/whatif-recipes", params={
        "mode": "all", "e_op": "scale", "e_item": f"U{cached_food['fdcId']}",
        "e_with": "", "e_amt": "50%", "e_basis": "grams"})
    assert resp.status_code == 200
    assert "found in 1 recipe(s)" in resp.text
    assert "Chicken Bake" in resp.text
    # 100 g x 31 g/100 g over 2 servings = 15.5 g protein; halved -> 7.75 (change -7.75)
    assert "7.75" in resp.text and "&minus;7.75" in resp.text


def test_whatif_recipes_lists_parent_recipes(client: TestClient, cached_food: dict) -> None:
    sub = _whatif_recipe(client, cached_food, "Spice Rub")
    outer = int(client.post("/recipe/new", data={"name": "Roast Dinner", "servings": 1}, follow_redirects=False)
                .headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(f"/recipe/{outer}/ingredient/add-recipe",
                data={"ref_recipe_id": sub, "recipe_name": "Spice Rub", "servings": 1}, follow_redirects=False)
    resp = client.get("/analysis/whatif-recipes", params={
        "mode": "ids", "recipe_ids": str(sub), "e_op": "remove", "e_item": f"U{cached_food['fdcId']}",
        "e_with": "", "e_amt": "", "e_basis": "grams"})
    assert "would change too" in resp.text and "Roast Dinner" in resp.text
    import html, re
    url = html.unescape(re.search(r'<a href="([^"]+)">Show them too</a>', resp.text).group(1))
    assert f"recipe_ids={sub}%2C{outer}" in url and "e_op=remove" in url
    follow = client.get(url)
    assert "found in 2 recipe(s)" in follow.text


def test_whatif_recipes_needs_a_change_first(client: TestClient) -> None:
    resp = client.get("/analysis/whatif-recipes")
    assert "Enter at least one change above" in resp.text


def test_whatif_recipes_select_by_name(client: TestClient, cached_food: dict) -> None:
    """mode=name takes the recipes whose names hold every word ("!" words
    leave names out), here and in the CSV export, which reads the saved query."""
    _whatif_recipe(client, cached_food, "Chicken Soup")
    _whatif_recipe(client, cached_food, "Chicken Bake")
    _whatif_recipe(client, cached_food, "Lentil Soup")
    params = {"mode": "name", "recipe_name": "chicken soup", "e_op": "remove",
              "e_item": f"U{cached_food['fdcId']}", "e_with": "", "e_amt": "", "e_basis": "grams"}
    resp = client.get("/analysis/whatif-recipes", params=params)
    assert "(1 recipe(s) selected)" in resp.text and "Chicken Soup" in resp.text
    assert "found in 1 recipe(s)" in resp.text
    resp = client.get("/analysis/whatif-recipes", params={**params, "recipe_name": "soup !lentil"})
    assert "(1 recipe(s) selected)" in resp.text
    from urllib.parse import urlencode
    csv = client.get("/analysis/whatif-recipes/export.csv?" + urlencode(params)).text
    assert "Chicken Soup" in csv and "Chicken Bake" not in csv


def test_whatif_recipes_name_matches_preview(client: TestClient, cached_food: dict) -> None:
    rid = _whatif_recipe(client, cached_food, "Chicken Soup")
    _whatif_recipe(client, cached_food, "Lentil Soup")
    data = client.get("/analysis/whatif-recipes/name-matches", params={"recipe_name": "soup"}).json()
    assert data["count"] == 2 and {r["name"] for r in data["recipes"]} == {"Chicken Soup", "Lentil Soup"}
    data = client.get("/analysis/whatif-recipes/name-matches", params={"recipe_name": "chicken"}).json()
    assert data == {"count": 1, "recipes": [{"id": rid, "code": f"R{rid}", "name": "Chicken Soup"}]}
    assert client.get("/analysis/whatif-recipes/name-matches").json()["count"] == 0


def test_whatif_recipes_ingredient_list(client: TestClient, cached_food: dict) -> None:
    """The change box's list: every food and sub-recipe in the selected
    recipes, nested ones included, with how many use it; q narrows it."""
    sub = _whatif_recipe(client, cached_food, "Spice Rub")
    outer = int(client.post("/recipe/new", data={"name": "Roast Dinner", "servings": 1}, follow_redirects=False)
                .headers["location"].split("/recipe/")[1].split("/")[0])
    client.post(f"/recipe/{outer}/ingredient/add-recipe",
                data={"ref_recipe_id": sub, "recipe_name": "Spice Rub", "servings": 1}, follow_redirects=False)
    url = "/analysis/whatif-recipes/ingredients"
    data = client.get(url, params={"mode": "name", "recipe_name": "roast"}).json()
    assert data["selected"] == 1
    # Equal counts fall back to name order: "Chicken, ..." before "Spice Rub".
    assert [(r["code"], r["detail"]) for r in data["results"]] == [
        (f"U{cached_food['fdcId']}", "in 1 of 1"), (f"R{sub}", "recipe, in 1 of 1")]
    data = client.get(url, params={"mode": "all"}).json()
    assert data["results"][0] == {"code": f"U{cached_food['fdcId']}", "name": cached_food["name"],
                                  "kind": "food", "detail": "in 2 of 2"}
    assert [r["name"] for r in client.get(url, params={"mode": "all", "q": "spice"}).json()["results"]] == ["Spice Rub"]
    assert client.get(url, params={"mode": "ids", "recipe_ids": ""}).json() == {"selected": 0, "results": []}


def test_whatif_recipes_picker_lists_ingredients(client: TestClient) -> None:
    """The recipes page wires the change box to the ingredient list; the
    meals page keeps searching every food."""
    recipes = client.get("/analysis/whatif-recipes").text
    assert 'value="name"' in recipes and 'id="recipe_name"' in recipes
    assert '"/analysis/whatif-recipes/ingredients"' in recipes
    assert 'var ingredientSource = "/analysis/whatif/eaten"' in client.get("/analysis/whatif").text


def test_food_use_recipes_rows_link_to_whatif(client: TestClient, cached_food: dict) -> None:
    _whatif_recipe(client, cached_food, "Chicken Bake")
    resp = client.get("/analysis/food-use-recipes")
    assert "/analysis/whatif-recipes?mode=ids" in resp.text and "try removing" in resp.text


def test_whatif_recipes_add_per_serving_or_whole_recipe(client: TestClient, cached_food: dict) -> None:
    _whatif_recipe(client, cached_food, "Chicken Bake")      # 2 servings
    base = {"mode": "all", "e_op": "add", "e_item": f"U{cached_food['fdcId']}",
            "e_with": "", "e_amt": "100 g", "e_basis": "grams"}
    per_batch = client.get("/analysis/whatif-recipes", params={**base, "e_per": "batch"}).text
    per_serving = client.get("/analysis/whatif-recipes", params={**base, "e_per": "serving"}).text
    assert "+15.5" in per_batch and "to each recipe&#39;s whole batch" in per_batch.replace("'", "&#39;")
    assert "+31" in per_serving and "to each serving" in per_serving


@pytest.mark.parametrize("factor", ["1.5", "150%", "1 1/2"])
def test_whatif_multiplier_accepts_decimal_and_percent(client: TestClient, cached_food: dict, factor: str) -> None:
    _whatif_recipe(client, cached_food, "Chicken Bake")      # 15.5 g protein per serving
    resp = client.get("/analysis/whatif-recipes", params={
        "mode": "all", "e_op": "scale", "e_item": f"U{cached_food['fdcId']}",
        "e_with": "", "e_amt": factor, "e_basis": "grams"})
    assert "to 150% of the amount used" in resp.text
    assert "+7.75" in resp.text


def test_whatif_picker_supports_arrow_keys(client: TestClient) -> None:
    text = client.get("/analysis/whatif").text
    assert "ArrowDown" in text and "ArrowUp" in text
    assert "Change amount (multiply: 1.5 or 150%)" in text
    assert "Replace (same weight, a multiple of it, or a set amount)" in text


def test_whatif_replace_with_multiple_of_old_weight(client: TestClient, cached_food: dict, db_conn) -> None:
    """Hemp -> pumpkin at 1.1x the weight: 100 g chicken (31 g protein) in a
    2-serving recipe becomes 110 g of a 30 g/100 g food = 16.5 g per serving."""
    import json as _json
    db_conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?,?,?,?,?)",
                    (555, "Pumpkin seeds", "SR Legacy", _json.dumps({"protein_g": 30.0}), "[]"))
    db_conn.commit()
    _whatif_recipe(client, cached_food, "Chicken Bake")
    resp = client.get("/analysis/whatif-recipes", params={
        "mode": "all", "e_op": "replace", "e_item": f"U{cached_food['fdcId']}",
        "e_with": "U555", "e_amt": "110%", "e_basis": "factor"})
    assert "110% of the old weight" in resp.text
    assert "16.50" in resp.text or "16.5" in resp.text


def test_claude_fetch_gi_diaas_option(client: TestClient, cached_food, db_conn) -> None:
    """cached_food has nothing missing, so plain fetch leaves it out; with the
    GI/DIAAS option it's asked for those, and a saved GI drops GI only."""
    fid = cached_food["fdcId"]
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [fid]})
    assert 'name="gi_diaas"' in resp.text and "also wanted" not in resp.text
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [fid], "gi_diaas": "1"})
    assert "also wanted: gi, diaas" in resp.text
    _db.upsert_food_annotation(db_conn, fid, gi_estimate=50.0, gi_source="x")
    db_conn.commit()
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [fid], "gi_diaas": "1"})
    assert "also wanted: diaas (rule 10)" in resp.text


def test_claude_import_preview_shows_gi_diaas(client: TestClient) -> None:
    text = '```json\n{"name": "Potato", "fdc_id": 170115, "fdc_type": "SR Legacy", "gi": 78, "diaas": 0.85}\n```'
    resp = client.post("/food/cache/claude-import", data={"response_text": text, "action": "preview"})
    assert "<th class=\"text-end\">DIAAS</th>" in resp.text
    assert "Saves GI and DIAAS to its annotation." in resp.text


def test_claude_import_bare_json_explained_not_warned(client: TestClient) -> None:
    """Unfenced JSON that was found anyway gets a plain explanation, not a
    bewildering validation warning."""
    text = '{"name": "Potato", "fdc_id": 170115, "fdc_type": "SR Legacy", "protein_g": 2.0}'
    resp = client.post("/food/cache/claude-import", data={"response_text": text, "action": "preview"})
    assert "found the food data anyway" in resp.text
    assert "scanning for bare JSON" not in resp.text
    assert "Notes from validation" not in resp.text


def test_claude_fetch_page_suggests_literature_review(client: TestClient, cached_food) -> None:
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [cached_food["fdcId"]], "gi_diaas": "1"})
    assert "literature review" in resp.text


def test_food_cache_explains_codes_and_edited_mark(client: TestClient, cached_food, db_conn) -> None:
    """The Food Cache's Code column shows a readable "edited" for a
    user-edited food, and the table has the code key explaining it."""
    _db.mark_user_edited(db_conn, cached_food["fdcId"])
    db_conn.commit()
    html = client.get("/food/cache").text
    assert '<span class="code-edited">edited</span>' in html
    assert "after a code means you&rsquo;ve changed that food&rsquo;s data" in html


def test_food_cache_shows_code_once_per_row(client: TestClient, cached_food, db_conn) -> None:
    """The Code column carries the code (and any "edited" tag); the name cell
    no longer repeats it in parentheses."""
    _db.mark_user_edited(db_conn, cached_food["fdcId"])
    db_conn.commit()
    html = client.get("/food/cache").text
    assert html.count('<span class="code-edited">edited</span></span>') == 1
    assert f'food-id-tag" title="USDA FoodData Central food, user-edited">(U{cached_food["fdcId"]}' not in html


class TestParsePortionStrExplicitWeight:
    """A volume followed by a weight ("2 T 50 g") records the typed weight,
    not a density estimate — the user weighed it. Until 2026-10-09 the web
    parser ignored everything after the volume unit, so "2 T 50 g" of milk
    came out as 30 g, and Foods -> 9 never flagged it (a typed weight is
    presumed right)."""

    _CUP = [{"description": "cup", "gram_weight": 240.0}]

    @pytest.mark.parametrize("raw,grams,label", [
        ("2 T 50 g", 50.0, "50 g (2 T)"),
        ("2 T 50g", 50.0, "50 g (2 T)"),
        ("1/4 c 75 g", 75.0, "75 g (1/4 c)"),
        ("1 c 2 oz", 56.7, "2 oz (1 c)"),
        ("2 T 50", 50.0, "50 g (2 T)"),
    ])
    def test_typed_weight_wins(self, raw, grams, label):
        g, lab = backend._parse_portion_str(raw, self._CUP, "Milk")
        assert g == pytest.approx(grams, abs=0.01)
        assert lab == label

    def test_volume_alone_still_uses_density(self):
        g, lab = backend._parse_portion_str("2 T", self._CUP, "Milk")
        assert g == pytest.approx(30.03, abs=0.01)
        assert lab == "2 T"

    def test_typed_weight_needs_no_density(self):
        g, lab = backend._parse_portion_str("2 T 15 g", [], "Zzqx")
        assert (g, lab) == (15.0, "15 g (2 T)")

    def test_volume_of_unknown_food_is_never_refused(self):
        """Regression test: a spoon measure of a herb/spice NuMa has no
        density for was refused ("no density data is available"); it now
        converts with the general figure and is marked ≈ generic."""
        from numa_app.services.portions import generic_density_kind
        g, lab = backend._parse_portion_str("1 t", [{"description": "1 PACKET", "gram_weight": 1.0}], "Zzqx")
        assert g == pytest.approx(4.9 * _usda.LAST_RESORT_DENSITY_G_PER_ML, abs=0.01)
        assert lab == "1 t"
        assert generic_density_kind("1 t", [], "Zzqx") == "typed"

    @pytest.mark.parametrize("raw", ["1 T`", "1 `T", "1 T;", "1 T'"])
    def test_stray_punctuation_is_ignored(self, raw):
        """Regression test: "1 T`" (a stray backtick) was refused as an
        unrecognized unit "T`"."""
        assert backend._parse_portion_str(raw, self._CUP, "Milk") == backend._parse_portion_str("1 T", self._CUP, "Milk")

    def test_junk_after_the_volume_is_an_error(self):
        g, msg = backend._parse_portion_str("2 T 15 bananas", self._CUP, "Milk")
        assert g is None


class TestParsePortionStrWeightWithNote:
    """A weight with a note in brackets ("134.1 g (2/3 c)") — the form NuMa
    itself shows a weighed volume in — keeps the note. Until 2026-11-10
    everything after a weight was silently dropped, so re-saving such an
    amount unchanged lost its volume, and "134.1 g banana" was accepted."""

    _CUP = [{"description": "cup", "gram_weight": 240.0}]

    @pytest.mark.parametrize("raw,grams,label", [
        ("134.1 g (2/3 c)", 134.1, "134.1 g (2/3 c)"),
        ("134.1g (2/3 c)", 134.1, "134.1 g (2/3 c)"),
        ("134.1 (2/3 c)", 134.1, "134.1 g (2/3 c)"),
        ("2 oz (4/5 c)", 56.7, "2 oz (4/5 c)"),
        ("235 g (1 c + 4 1/3 T)", 235.0, "235 g (1 c + 4 1/3 T)"),
        ("50 g (1 slice)", 50.0, "50 g (1 slice)"),
    ])
    def test_weight_counts_and_note_is_kept(self, raw, grams, label):
        g, lab = backend._parse_portion_str(raw, self._CUP, "Milk")
        assert g == pytest.approx(grams, abs=0.01)
        assert lab == label

    def test_shown_form_saves_unchanged(self):
        g, shown = backend._parse_portion_str("2/3 c 134.1 g", self._CUP, "Milk")
        assert backend._parse_portion_str(shown, self._CUP, "Milk") == (g, shown)

    @pytest.mark.parametrize("raw", ["134.1 g 2/3 c", "134.1 g banana", "134.1 g (2/3 c"])
    def test_unbracketed_text_after_a_weight_is_an_error(self, raw):
        g, msg = backend._parse_portion_str(raw, self._CUP, "Milk")
        assert g is None
        assert "in brackets" in msg

    def test_volume_with_bracketed_weight_still_refused(self):
        """"2/3 c (134.1 g)" is the form older NuMa versions wrote their own
        density estimate in, so it isn't read as a weighed amount."""
        assert backend._parse_portion_str("2/3 c (134.1 g)", self._CUP, "Milk")[0] is None


class TestParsePortionStrTolerant:
    """Amount boxes accept the everyday ways people write an amount
    (added 2026-10-09): fraction characters, thousands and decimal commas,
    unit abbreviations with periods, and a count of one of the food's own
    portions by name."""

    _P = [{"description": "1 large egg", "gram_weight": 50.0}, {"description": "slice", "gram_weight": 30.0},
          {"description": "1 tablet", "gram_weight": 100.0}, {"description": "cup", "gram_weight": 240.0}]

    @pytest.mark.parametrize("raw,grams", [
        ("2 eggs", 100.0), ("1 egg", 50.0), ("2 large eggs", 100.0), ("3 slices", 90.0),
        ("1/2 slice", 15.0), ("2 tablets", 200.0), ("1½ c", 360.0), ("½ cup", 120.0),
        ("1,000 g", 1000.0), ("12,5 g", 12.5), ("3 oz.", 85.05), ("2 tbsp.", 30.03),
        ("2 tbs", 30.03), ("1 fl oz", 30.03),
    ])
    def test_reads(self, raw, grams):
        g, _label = backend._parse_portion_str(raw, self._P, "Milk")
        assert g == pytest.approx(grams, abs=0.01)

    def test_an_unknown_word_lists_the_foods_portions(self):
        g, msg = backend._parse_portion_str("2 bananas", self._P, "Milk")
        assert g is None
        assert "p1 = 1 large egg" in msg and "p3 = 1 tablet" in msg

    def test_an_ambiguous_count_is_not_guessed(self):
        portions = [{"description": "1 large egg", "gram_weight": 50.0},
                    {"description": "1 small egg", "gram_weight": 38.0}]
        assert backend._parse_portion_str("2 eggs", portions, "Egg")[0] is None
        assert backend._parse_portion_str("2 small eggs", portions, "Egg")[0] == 76.0


def test_custom_profile_save_converts_units_and_refuses_unreadable(client: TestClient, db_conn) -> None:
    """Edit Custom Profile reads "400 IU" etc.; an unreadable box refuses the
    whole save and keeps what was typed; a 1-tablet serving gets its portion."""
    import db as _dbm
    with _dbm.get_db() as conn:
        _dbm.cache_food(conn, -77, "Vit D3", "User Drafted", None, 1.0, "tablet", {"calories": 1.0})
    bad = client.post("/food/custom-profiles/-77/edit", data={
        "name": "Vit D3", "serving_size": "1", "serving_unit": "tablet",
        "vitamin_d_mcg": "400 IU", "iron_mg": "lots", "calories": "1"})
    assert "Not saved" in bad.text and "Iron" in bad.text and 'value="400 IU"' in bad.text
    stored = json.loads(db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id=-77").fetchone()[0])
    assert "vitamin_d_mcg" not in stored
    ok = client.post("/food/custom-profiles/-77/edit", data={
        "name": "Vit D3", "serving_size": "1", "serving_unit": "tablet",
        "vitamin_d_mcg": "400 IU", "calories": "1"})
    assert "Profile saved" in ok.text and "400 IU = 10 mcg" in ok.text
    row = db_conn.execute("SELECT nutrients_json, portions_json FROM foods WHERE fdc_id=-77").fetchone()
    assert json.loads(row[0])["vitamin_d_mcg"] == 10.0
    assert {"description": "1 tablet", "gram_weight": 100.0} in json.loads(row[1])
    g, _ = backend._parse_portion_str("2 tablets", json.loads(row[1]), "Vit D3")
    assert g == 200.0


def test_item_link_links_suggested_foods_and_recipes():
    """Complement suggestions and DIAAS boosters link each name to its page,
    in a new tab; a generic estimate (no id) stays plain text."""
    assert backend._item_link("Lentils", 172420) == (
        '<a href="/food/172420">Lentils</a>')
    assert 'href="/recipe/21"' in backend._item_link("Lentil soup", None, 21)
    assert 'href="/recipe/21"' in backend._item_link("Lentil soup", 0, 21)
    assert backend._item_link("Hemp seeds", None, None) == "Hemp seeds"
    assert "&lt;b&gt;" in backend._item_link("<b>", 1)


def test_complement_cards_use_item_link_everywhere():
    """No suggestion card, booster, pair or two-step combination prints a
    bare name: each analysis template links it."""
    import re as _re
    from pathlib import Path as _P
    bare = _re.compile(r"\{\{ (?:s|f|combo\.step[12]|p\.foods\[\d\])\.name \}\}</strong>")
    for name in ("food_detail.html", "meal.html", "meal_day.html", "recipe_detail.html",
                 "summary.html", "food_analyze_recipe_portion.html"):
        text = (_P(backend.__file__).parent / "templates" / name).read_text(encoding="utf-8")
        assert not bare.search(text), name


class TestRestartNeeded:
    """Running from source, new templates can meet old in-memory code after an
    update; NuMa now says "please restart" instead of crashing blind."""

    def test_no_banner_when_versions_match(self, client: TestClient, monkeypatch) -> None:
        monkeypatch.setattr(backend, "_disk_version", lambda: backend.VERSION)
        assert "restart-needed-banner" not in client.get("/").text

    def test_banner_when_the_code_on_disk_is_newer(self, client: TestClient, monkeypatch) -> None:
        monkeypatch.setattr(backend, "_disk_version", lambda: "2099-01-01:0000")
        page = client.get("/").text
        assert "restart-needed-banner" in page and "2099-01-01:0000" in page

    def test_packaged_install_asks_once_its_program_file_is_replaced(self, client: TestClient, tmp_path, monkeypatch) -> None:
        """A packaged install ignores version.py; Update Now replacing its
        program file (os.replace, as self_update does) is what counts."""
        import os as _os
        exe = tmp_path / "nutrimagnus"
        exe.write_bytes(b"old program")
        monkeypatch.setattr(backend.sys, "frozen", True, raising=False)
        monkeypatch.setattr(backend.sys, "executable", str(exe))
        monkeypatch.setattr(backend, "_disk_version", lambda: "2099-01-01:0000")
        monkeypatch.setattr(backend, "_STARTED_EXE", backend._exe_identity())
        monkeypatch.setitem(backend.templates.env.globals, "is_frozen", True)
        assert backend._restart_needed() is False          # same file: nothing to say
        assert "restart-needed-banner" not in client.get("/").text
        new = tmp_path / ".nutrimagnus-update-1"
        new.write_bytes(b"new program, a bit longer")
        _os.replace(new, exe)
        assert backend._restart_needed() is True
        page = client.get("/").text
        assert "restart-needed-banner" in page and "A new version has been installed" in page
        assert "Ctrl+Q" in page and "Restart NuMa now" not in page

    def test_packaged_install_without_a_readable_program_file_never_asks(self, monkeypatch) -> None:
        monkeypatch.setattr(backend.sys, "frozen", True, raising=False)
        monkeypatch.setattr(backend, "_STARTED_EXE", None)
        assert backend._restart_needed() is False

    def test_a_crash_after_an_update_shows_the_restart_page(self, client: TestClient, monkeypatch) -> None:
        monkeypatch.setattr(backend, "_disk_version", lambda: "2099-01-01:0000")
        def boom():
            raise RuntimeError("old code, new template")
        monkeypatch.setattr(backend, "_refresh_stale_meals", boom)
        r = client.get("/")
        assert r.status_code == 503 and "please restart it" in r.text

    def test_a_crash_without_an_update_is_still_an_error(self, monkeypatch) -> None:
        monkeypatch.setattr(backend, "_disk_version", lambda: backend.VERSION)
        def boom():
            raise RuntimeError("a real bug")
        monkeypatch.setattr(backend, "_refresh_stale_meals", boom)
        with TestClient(backend.app, raise_server_exceptions=False) as c:
            r = c.get("/")
        assert r.status_code == 500

    def test_an_error_is_written_to_the_error_log(self, monkeypatch) -> None:
        monkeypatch.setattr(backend, "_disk_version", lambda: backend.VERSION)
        def boom():
            raise RuntimeError("a real bug, logged")
        monkeypatch.setattr(backend, "_refresh_stale_meals", boom)
        with TestClient(backend.app, raise_server_exceptions=False) as c:
            assert c.get("/?x=1").status_code == 500
        log = backend._error_log_path()
        text = log.read_text(encoding="utf-8")
        assert "GET /?x=1" in text and f"NuMa {backend.VERSION}" in text
        assert "Traceback" in text and "RuntimeError: a real bug, logged" in text

    def test_disk_version_reads_version_py(self) -> None:
        backend._disk_version_cache = None
        assert backend._disk_version() == backend.VERSION

    def test_restart_button_shown_when_launched_by_launcher(self, client: TestClient, monkeypatch) -> None:
        monkeypatch.setattr(backend, "_disk_version", lambda: "2099-01-01:0000")
        monkeypatch.setattr(backend.sys, "argv", ["/x/web/launcher.py"])
        assert "Restart NuMa now" in client.get("/settings").text
        monkeypatch.setattr(backend.sys, "argv", ["/x/web/launcher.py", "--reload"])
        page = client.get("/settings").text
        assert "Restart NuMa now" not in page and "Quit NuMa completely" in page

    def test_restart_now_schedules_and_returns_the_waiting_page(self, client: TestClient, monkeypatch) -> None:
        calls = []
        monkeypatch.setattr(backend, "_schedule_restart", lambda: calls.append(1))
        monkeypatch.setattr(backend.sys, "argv", ["/x/web/launcher.py"])
        r = client.post("/restart-now", data={"next": "/meals"})
        assert calls == [1] and "Restarting NuMa" in r.text and '"/meals"' in r.text
        r = client.post("/restart-now", data={"next": "//evil.example"})
        assert '"/"' in r.text

    def test_restart_now_refused_when_it_cant_work(self, client: TestClient, monkeypatch) -> None:
        calls = []
        monkeypatch.setattr(backend, "_schedule_restart", lambda: calls.append(1))
        monkeypatch.setattr(backend.sys, "argv", ["uvicorn"])
        r = client.post("/restart-now", data={"next": "/"}, follow_redirects=False)
        assert r.status_code == 303 and calls == []

    def test_restart_status_reports_the_running_version(self, client: TestClient) -> None:
        assert client.get("/restart-status").json() == {"version": backend.VERSION}

    def _run_schedule_restart(self, monkeypatch, argv: list[str]) -> list[tuple]:
        launched, threads = [], []
        monkeypatch.setattr(backend.sys, "argv", argv)
        import subprocess, threading
        monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: launched.append((cmd, kw)))
        monkeypatch.setattr(backend.os, "_exit", lambda code: None)
        monkeypatch.setattr(threading, "Thread", lambda target, daemon: threads.append(target) or type("T", (), {"start": lambda self: None})())
        import time
        monkeypatch.setattr(time, "sleep", lambda s: None)
        backend._schedule_restart()
        threads[0]()
        return launched

    def test_schedule_restart_relaunches_without_a_browser(self, monkeypatch) -> None:
        cmd, _kw = self._run_schedule_restart(monkeypatch, ["/x/web/launcher.py", "--port", "8001"])[0]
        assert cmd[0] == backend.sys.executable and cmd[1].endswith("launcher.py")
        assert cmd[2:] == ["--port", "8001", "--no-browser", "--replace"]

    def test_restarted_launcher_is_cut_loose_from_the_terminal(self, monkeypatch) -> None:
        """Started from a terminal, the new launcher used to inherit it: it
        stopped to ask "Kill the existing process?" unseen, and died with the
        terminal's session (2026-11-28). Now: its own session, no terminal
        input, and its output kept in the restart log."""
        import subprocess
        cmd, kw = self._run_schedule_restart(
            monkeypatch, ["/x/web/launcher.py", "--no-browser", "--replace"])[0]
        assert cmd[2:] == ["--no-browser", "--replace"]      # not doubled up
        assert kw["start_new_session"] is True
        assert kw["stdin"] is subprocess.DEVNULL
        assert kw["stderr"] is subprocess.STDOUT
        assert kw["stdout"].name == str(backend._restart_log_path())
        log = backend._restart_log_path().read_text(encoding="utf-8")
        assert f"restart from {backend.VERSION}" in log


    def test_quit_stops_the_server_after_answering(self, client: TestClient, monkeypatch) -> None:
        import threading, time, signal
        threads, exits, kills, closed = [], [], [], []
        monkeypatch.setattr(threading, "Thread", lambda target, daemon: threads.append(target) or type("T", (), {"start": lambda self: None})())
        monkeypatch.setattr(time, "sleep", lambda s: None)
        monkeypatch.setattr(backend.os, "_exit", lambda code: exits.append(code))
        monkeypatch.setattr(backend.os, "kill", lambda pid, sig: kills.append((pid, sig)))
        monkeypatch.setattr(backend._browser_quit, "close_app_window", lambda path: closed.append(path))
        monkeypatch.setattr(backend.sys, "argv", ["/x/web/launcher.py"])
        assert client.post("/quit").json() == {"stopping": True}
        assert exits == [] and closed == []     # nothing happens until the answer is out
        threads[0]()
        assert exits == [0] and kills == [] and closed == ["/nutrimagnus-source"]
        monkeypatch.setattr(backend.sys, "argv", ["/x/web/launcher.py", "--reload"])
        client.post("/quit")
        threads[1]()
        assert kills == [(backend.os.getppid(), signal.SIGTERM)]

    def test_quit_stops_the_launchers_server_cleanly(self, client: TestClient, monkeypatch) -> None:
        import threading, time
        threads = []
        monkeypatch.setattr(threading, "Thread", lambda target, daemon: threads.append(target) or type("T", (), {"start": lambda self: None})())
        monkeypatch.setattr(time, "sleep", lambda s: None)
        monkeypatch.setattr(backend.os, "_exit", lambda code: None)
        monkeypatch.setattr(backend._browser_quit, "close_app_window", lambda path: None)
        server = type("S", (), {"should_exit": False})()
        monkeypatch.setattr(backend.app.state, "server", server, raising=False)
        client.post("/quit")
        threads[0]()
        assert server.should_exit is True

    def test_pages_tell_the_firefox_watch_which_browser(self, client: TestClient) -> None:
        ff = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
        client.get("/", headers={"user-agent": ff, "accept": "text/html"})
        assert backend._firefox_watch.last_page_firefox is True
        client.get("/", headers={"user-agent": "Mozilla/5.0 Chrome/140.0 Safari/537.36", "accept": "text/html"})
        assert backend._firefox_watch.last_page_firefox is False

    def test_ctrl_q_handler_on_every_page(self, client: TestClient) -> None:
        html = client.get("/").text
        assert "fetch('/quit'" in html and "NuMa has stopped" in html

class TestNutrientTableNoData:
    """Every tracked nutrient gets a row: a recorded 0 shows 0, a value never
    recorded shows "no data" (2026-10-09 — EPA/DHA used to vanish while ALA,
    which has a daily target, showed 0)."""

    def test_rows_for_missing_and_zero(self):
        sections = backend._nutrient_sections({"omega3_ala_mg": 0.0, "protein_g": 10.0})
        rows = {r["label"]: r for s in sections for r in s["rows"]}
        epa = next(r for label, r in rows.items() if "EPA" in label)
        ala = next(r for label, r in rows.items() if "ALA" in label)
        assert epa["value"] is None and epa["missing"] is True
        assert ala["value"] == 0.0 and ala["missing"] is False

    @pytest.mark.parametrize("val,shown", [(250.4, 250), (12.6, 13), (2.44, 2.4), (0.3, 0.3),
                                           (0.04, 0.04), (0.003, 0.003), (0.0, 0.0)])
    def test_small_amounts_are_not_rounded_to_zero(self, val, shown):
        assert backend._display_amount(val) == shown

    def test_food_page_says_no_data(self, client: TestClient, db_conn) -> None:
        import db as _dbm
        with _dbm.get_db() as conn:
            _dbm.cache_food(conn, 998950, "Rye test", "Foundation", None, 100.0, "g",
                            {"calories": 325.0, "protein_g": 10.9, "omega3_ala_mg": 0.0})
        page = client.get("/food/998950").text
        assert "no data" in page

    def test_custom_profile_keeps_a_typed_zero(self, client: TestClient, db_conn) -> None:
        import db as _dbm
        with _dbm.get_db() as conn:
            _dbm.cache_food(conn, -78, "Zero test", "User Drafted", None, 100.0, "g", {"calories": 1.0})
        client.post("/food/custom-profiles/-78/edit", data={"name": "Zero test", "calories": "1", "sodium_mg": "0"})
        stored = json.loads(db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id=-78").fetchone()[0])
        assert stored["sodium_mg"] == 0.0 and "iron_mg" not in stored


def test_usda_parse_keeps_measured_zeros():
    import usda_api
    food = usda_api._parse_food({"fdcId": 1, "description": "X", "dataType": "Foundation",
                                 "foodNutrients": [{"nutrient": {"id": 1003}, "amount": 0},
                                                   {"nutrient": {"id": 1004}, "amount": 3.2}]})
    assert food["nutrients"]["protein_g"] == 0.0 and food["nutrients"]["fat_g"] == 3.2


def test_profile_save_repins_today_and_apply_to_days_and_day_switch(client: TestClient, db_conn) -> None:
    """Saving the profile re-scores today; "apply to days" switches a date
    range to the current profile; each day's switch (day page, Meals & Log)
    flips between the current profile and its own pinned copy."""
    import db as _db
    from numa_app.services import day_profile as _dp
    today = datetime.date.today().isoformat()
    past = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
    for d in (past, today):
        _db.meal_create(db_conn, "Lunch", d)
        _dp.ensure_day_profile(db_conn, d)
        _dp.restore_pinned(db_conn, d)  # new days follow the current profile; these keep their own
    db_conn.commit()
    form = {"age": 40, "sex": "female", "weight": 52, "activity_level": "moderate"}

    resp = client.post("/settings", data=form)
    assert "Today&rsquo;s goals now follow it" in resp.text
    assert 'action="/settings/profile/apply-to-days"' in resp.text
    with _db.get_db() as conn:
        assert _dp.get_profile_for_date(conn, today).weight_kg == 52
        assert _dp.get_profile_for_date(conn, past).weight_kg != 52

    resp = client.post("/settings/profile/apply-to-days", data={"start": past})
    assert "2 days now scored against your current profile" in resp.text  # past and today
    with _db.get_db() as conn:
        assert _dp.get_profile_for_date(conn, past).weight_kg == 52

    # The past day's page and Meals & Log show the switch ticked; switch it back.
    summary = client.get(f"/summary/{past}").text
    assert f'action="/day/{past}/profile-mode"' in summary
    assert 'name="mode" value="pinned"' in summary
    meals = client.get("/meals").text
    assert f'id="dps-{past}" checked' in meals
    assert "Figures in parentheses" in meals
    resp = client.post(f"/day/{past}/profile-mode", data={"mode": "pinned", "next": "/meals"},
                       follow_redirects=False)
    assert resp.headers["location"] == "/meals"
    with _db.get_db() as conn:
        assert _dp.get_profile_for_date(conn, past).weight_kg != 52
    # An outside destination is refused.
    resp = client.post(f"/day/{past}/profile-mode", data={"mode": "current", "next": "https://x.example/"},
                       follow_redirects=False)
    assert resp.headers["location"] == f"/summary/{past}"


def test_meal_recipe_amount_hint_shows_serving_weight(client, db_conn) -> None:
    """The meal page's recipe Amount hint says what one serving is: its
    weight even with no Serving description (4 crackers from 96 g), and the
    description with the weight when there is one."""
    _db.recipe_create(db_conn, "Iced crackers", "", 4, "", total_weight=96.0, total_weight_unit="g")
    _db.recipe_create(db_conn, "Iced muffins", "", 6, "", serving_size="1 muffin",
                      total_weight=510.0, total_weight_unit="g")
    mid = _db.meal_create(db_conn, "Snack", "2026-11-18")
    db_conn.commit()

    page = client.get(f"/meal/{mid}?q=iced&source=recipe").text
    assert "4 total &middot; 1 serving = 24 g)" in page
    assert "6 total &middot; 1 serving = 1 muffin, 85 g)" in page


def test_meal_recipe_amount_box_takes_fractions_and_volumes(client, db_conn) -> None:
    """The meal page's recipe Amount box is text, read by parse_recipe_amount():
    "3/4 c" against a "2/3 cup" serving logs 1.125 servings, and the logged
    item's own Amount box takes "1 1/8" — both were number boxes held to 0.01
    steps, with no way to type a cup amount without a Total yield volume."""
    rid = _db.recipe_create(db_conn, "Marinara", "", 11.74, "", serving_size="2/3 cup",
                            total_weight=1542.0, total_weight_unit="g")
    mid = _db.meal_create(db_conn, "Supper", "2026-10-11")
    db_conn.commit()

    page = client.get(f"/meal/{mid}?q=marinara&source=recipe").text
    assert 'name="amount" value="1 serving"' in page
    assert "or a volume: cup (c), T, t, ml (from the serving size)" in page

    client.post(f"/meal/{mid}/add-recipe", data={"recipe_id": rid, "amount": "3/4 c"},
                follow_redirects=False)
    item = db_conn.execute("SELECT id, amount FROM meal_items WHERE meal_id=?", (mid,)).fetchone()
    assert item["amount"] == pytest.approx(1.125)

    client.post(f"/meal/{mid}/update/{item['id']}", data={"amount": "1 1/2 srv"}, follow_redirects=False)
    assert db_conn.execute("SELECT amount FROM meal_items WHERE id=?",
                           (item["id"],)).fetchone()[0] == pytest.approx(1.5)
    # The Items box shows the amount with its word, so saving it unchanged keeps it.
    assert 'value="1.5 servings"' in client.get(f"/meal/{mid}").text

    # A bare number is grams, as for a food: 131.35 g is one 1542 g / 11.74 serving.
    client.post(f"/meal/{mid}/update/{item['id']}", data={"amount": "131.346"}, follow_redirects=False)
    assert db_conn.execute("SELECT amount FROM meal_items WHERE id=?",
                           (item["id"],)).fetchone()[0] == pytest.approx(1.0, abs=1e-3)
    client.post(f"/meal/{mid}/update/{item['id']}", data={"amount": "1 1/2 srv"}, follow_redirects=False)

    r = client.post(f"/meal/{mid}/update/{item['id']}", data={"amount": "2 handfuls"},
                    follow_redirects=False)
    assert "add_error" in r.headers["location"]
    assert db_conn.execute("SELECT amount FROM meal_items WHERE id=?",
                           (item["id"],)).fetchone()[0] == pytest.approx(1.5)


def test_subrecipe_amount_takes_fractions_weights_and_volumes(client: TestClient, db_conn) -> None:
    """Edit Recipe's sub-recipe Amount box and the ingredient's own Edit box
    both go through parse_recipe_amount(): "3/4 c" against a "2/3 cup"
    serving is 1.125 servings, and an edit to "1 1/8" keeps every digit.
    (Both were number-only; the Edit box's prefill also turned 10.05 into
    "105" through a replace('.0', '').)"""
    sub = _db.recipe_create(db_conn, "Marinara", "", 11.74, "", serving_size="2/3 cup")
    outer = _db.recipe_create(db_conn, "Pasta", "", 4, "")
    db_conn.commit()

    client.post(f"/recipe/{outer}/ingredient/add-recipe",
                data={"ref_recipe_id": sub, "amount": "3/4 c"}, follow_redirects=False)
    ing = _db.recipe_get_ingredients(db_conn, outer)[0]
    assert ing["amount"] == pytest.approx(1.125)
    assert ing["unit"] == "1.125 servings"

    client.post(f"/recipe/{outer}/ingredient/{ing['id']}/edit",
                data={"portion_str": "10.05 servings", "food_name": "Marinara"}, follow_redirects=False)
    assert _db.recipe_get_ingredients(db_conn, outer)[0]["amount"] == pytest.approx(10.05)
    assert 'value="10.05 servings"' in client.get(f"/recipe/{outer}/edit").text

    r = client.post(f"/recipe/{outer}/ingredient/{ing['id']}/edit",
                    data={"portion_str": "200 g", "food_name": "Marinara"}, follow_redirects=False)
    assert "error=" in r.headers["location"]  # no serving weight known
    assert _db.recipe_get_ingredients(db_conn, outer)[0]["amount"] == pytest.approx(10.05)


def test_top_contributors_offers_foods_with_no_data(client: TestClient, db_conn) -> None:
    """Under the Top contributions by nutritional element table, a folded list names the foods with
    no data for the ranked nutrient (key absent, not a stored 0), so their
    share isn't silently missing from the total."""
    for fid, name, nuts in [(990101, "Iron Rich", {"calories": 100, "iron_mg": 5.0}),
                            (990102, "Iron Zero", {"calories": 100, "iron_mg": 0.0}),
                            (990103, "Iron Unknown", {"calories": 100})]:
        _db.cache_food(db_conn, fid, name, "Foundation", None, 100.0, "g", nuts)
    mid = _db.meal_create(db_conn, "Lunch", "2026-10-11")
    for fid, name in [(990101, "Iron Rich"), (990102, "Iron Zero"), (990103, "Iron Unknown")]:
        _db.meal_add_food(db_conn, mid, fid, name, 150.0, "150 g")
    db_conn.commit()

    page = client.get(f"/meal/{mid}?rank=iron_mg").text
    i = page.index('id="contrib-missing"')
    block = page[i:page.index("</details>", i)]
    assert "Show the 1 food with no data for" in block
    assert "Iron Unknown" in block
    assert "Iron Zero" not in block and "Iron Rich" not in block
    assert "150&thinsp;g" in block
    # Each row offers to find the data; the list links to where to look.
    assert '/food/990103/fill-from?q=Iron+Unknown&amp;want=iron_mg' in block
    assert 'href="/manual#key-iron"' in block

    fill = client.get("/food/990103/fill-from?q=Iron&want=iron_mg").text
    assert "You came here for this food" in fill and "<strong>Iron</strong>" in fill
    assert 'href="/manual#key-iron"' in fill
    assert 'name="want" value="iron_mg"' in fill
    assert "You came here for" not in client.get("/food/990103/fill-from?q=Iron&want=bogus").text


def test_top_contributors_no_data_answers(client: TestClient, db_conn) -> None:
    """Each food on the no-data list can be answered in one click: "has none"
    stores a 0 (so it leaves the list and counts), "not needed" moves it to
    an undo line under the table, and undo brings it back. Food pages show
    the single-nutrient mark too."""
    _db.cache_food(db_conn, 990201, "Oil Thing", "Foundation", None, 100.0, "g", {"calories": 800})
    _db.cache_food(db_conn, 990202, "Spice Thing", "Foundation", None, 100.0, "g", {"calories": 300})
    _db.cache_food(db_conn, 990203, "D Rich", "Foundation", None, 100.0, "g", {"calories": 100, "vitamin_d_mcg": 5})
    mid = _db.meal_create(db_conn, "Lunch", "2026-10-11")
    _db.meal_add_food(db_conn, mid, 990203, "D Rich", 100.0, "100 g")
    _db.meal_add_food(db_conn, mid, 990201, "Oil Thing", 10.0, "10 g")
    _db.meal_add_food(db_conn, mid, 990202, "Spice Thing", 2.0, "2 g")
    db_conn.commit()

    def block():
        page = client.get(f"/meal/{mid}?rank=vitamin_d_mcg").text
        if 'id="contrib-missing"' not in page:
            return ""
        i = page.index('id="contrib-missing"')
        return page[i:page.index("</details>", i)]

    b = block()
    assert 'action="/food/990201/data-gap"' in b and "Has none" in b and "Not needed for this food" in b

    back = f"/meal/{mid}?rank=vitamin_d_mcg#contrib-missing"
    r = client.post("/food/990201/data-gap", data={"key": "vitamin_d_mcg", "action": "none", "next": back},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == back
    assert json.loads(_db.get_cached_food(db_conn, 990201)["nutrients_json"])["vitamin_d_mcg"] == 0.0
    assert "Oil Thing" not in block()

    client.post("/food/990202/data-gap", data={"key": "vitamin_d_mcg", "action": "not_needed", "next": back})
    assert "vitamin_d_mcg" in _db.food_data_ignores(db_conn)[990202]
    b = block()
    assert "all marked not needed" in b and "Spice Thing" in b and 'value="needed"' in b
    note = client.get("/food/990202").text.split('id="not-needed-note"')[1].split("</div>")[0]
    assert "Vitamin D" in note

    client.post("/food/990202/data-gap", data={"key": "vitamin_d_mcg", "action": "needed", "next": back})
    assert 990202 not in _db.food_data_ignores(db_conn)
    assert "Show the 1 food with no data for" in block()

    # Nothing is overwritten, and an unknown key or outside `next` does nothing harmful.
    client.post("/food/990201/data-gap", data={"key": "bogus", "action": "not_needed"})
    assert 990201 not in _db.food_data_ignores(db_conn)
    r = client.post("/food/990201/data-gap", data={"key": "iron_mg", "action": "none", "next": "//evil"},
                    follow_redirects=False)
    assert r.headers["location"] == "/food/990201"


def test_db_check_has_none_records_zero_for_group(client: TestClient, db_conn) -> None:
    """Foods -> 9's Missing nutrient data: "has none (0)" records 0 for each
    missing value of the group, leaving existing values alone."""
    _db.cache_food(db_conn, 990301, "Plain Meat", "Foundation", None, 100.0, "g",
                   {"calories": 200, "protein_g": 25, "carbs_g": 0, "fat_g": 10, "iron_mg": 2})
    db_conn.commit()
    page = client.get("/food/cache/db-check?check=phyto").text
    assert 'name="zero" value="990301:phyto"' in page
    r = client.post("/food/cache/db-check/completeness",
                    data={"shown": ["990301:phyto"], "zero": ["990301:phyto"]}, follow_redirects=False)
    assert "zeroed=1" in r.headers["location"]
    nuts = json.loads(_db.get_cached_food(db_conn, 990301)["nutrients_json"])
    assert nuts["lycopene_mcg"] == 0.0 and nuts["isoflavones_mg"] == 0.0 and nuts["iron_mg"] == 2
    assert 'name="zero" value="990301:phyto"' not in client.get("/food/cache/db-check?check=phyto").text


def test_search_by_typed_code_finds_that_one_item(client: TestClient, db_conn, monkeypatch) -> None:
    """Any search box: a typed code (R21, U171477, UD4 ...) or a bare cached
    FDC ID is that one food or recipe, whatever the Source boxes say, even
    archived; anything else is still a name search."""
    import web.backend as backend
    calls = []
    monkeypatch.setattr(backend, "_external_food_search_results", lambda *a, **k: calls.append(a) or [])
    _insert_food(db_conn, 900011, "Lentils raw", with_aa=True)
    db_conn.execute("UPDATE foods SET archived = 1 WHERE fdc_id = 900011")
    rid = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Lentil stew', 4)").lastrowid
    meal_id = db_conn.execute("INSERT INTO meals (name, meal_date) VALUES ('Lunch', '2026-01-01')").lastrowid
    db_conn.commit()

    rows = backend._run_food_search(f"r{rid}", ["usda"], 25)
    assert [(r.get("_type"), r["name"]) for r in rows] == [("recipe", "Lentil stew")]
    for q in ("U900011", " u900011 ", "900011"):
        rows = backend._run_food_search(q, ["usda"], 25)
        assert [r["fdc_id"] for r in rows] == [900011], q
    assert not calls  # no online search for a code
    # Can't be offered here -> normal search (which finds nothing by that name).
    assert backend._run_food_search(f"R{rid}", ["recipe"], 25, foods_only=True) == []
    assert backend._run_food_search("U900011", ["cache"], 25, exclude_fdc_id=900011, external=False) == []
    # Unknown code or number: the usual name search.
    assert backend._run_food_search("R99999", ["recipe"], 25, external=False) == []

    page = client.get(f"/meal/{meal_id}", params={"q": f"R{rid}"}).text
    assert "Lentil stew" in page


def test_recipe_edit_ingredient_names_link_to_their_analysis(client: TestClient, db_conn, cached_food) -> None:
    """Edit Recipe's ingredient names link to the food's analysis at the
    recipe's amount, and a sub-recipe's to that recipe."""
    sub = _db.recipe_create(db_conn, "Sub Sauce", "", 2, "")
    rid = _db.recipe_create(db_conn, "Linked Bowl", "", 1, "")
    _db.recipe_add_ingredient(db_conn, rid, cached_food["fdcId"], cached_food["name"], 200.0, "g")
    _db.recipe_add_ingredient(db_conn, rid, 0, "Sub Sauce", 1, "servings", ref_recipe_id=sub)
    db_conn.commit()
    page = client.get(f"/recipe/{rid}/edit").text
    assert f'<a href="/food/{cached_food["fdcId"]}?amount=200.0&from_context=recipe">{cached_food["name"]}</a>' in page
    assert f'<a href="/recipe/{sub}">Sub Sauce</a>' in page


# ── Daily Summary: date-range / meal-ID totals and blocks of days ─────────

def _log_food_meal(client, cached_food, meal_date: str, grams: int = 150) -> int:
    resp = client.post("/meals/create", data={"name": f"Meal {meal_date}", "meal_date": meal_date},
                       follow_redirects=False)
    meal_id = int(resp.headers["location"].rsplit("/", 1)[-1])
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                      "portion_str": f"{grams} g"},
                follow_redirects=False)
    return meal_id


def test_summary_range_totals_a_date_range(client: TestClient, cached_food) -> None:
    today = datetime.date.today()
    d0, d1 = today.isoformat(), (today - datetime.timedelta(days=1)).isoformat()
    _log_food_meal(client, cached_food, d0)
    _log_food_meal(client, cached_food, d1)

    r = client.get(f"/summary/range?start={d0}&end={d1}")  # reversed: swapped, not refused
    assert r.status_code == 200
    assert "Nutrient averages for a date range" in r.text
    assert "2 meal(s) on 2 logged day(s) out of 2 calendar day(s)" in r.text
    assert '<th class="num-col">Total</th>' in r.text
    assert "Per-day avg (2 days)" in r.text


def test_summary_range_by_meal_ids(client: TestClient, cached_food) -> None:
    today = datetime.date.today().isoformat()
    m1 = _log_food_meal(client, cached_food, today)
    _log_food_meal(client, cached_food, today)

    r = client.get(f"/summary/range?meal_ids={m1},99999")
    assert r.status_code == 200
    assert "Nutrient averages for chosen meals" in r.text
    assert "1 meal(s) on 1 day(s)" in r.text
    assert "No meal with ID 99999" in r.text
    assert f"(ID {m1})" in r.text


def test_summary_range_empty_and_bad_input(client: TestClient) -> None:
    r = client.get("/summary/range")
    assert r.status_code == 200
    assert "Choose a date range or a list of meal IDs" in r.text
    r = client.get("/summary/range?start=2026-02-30&end=2026-03-01")
    assert r.status_code == 200
    assert "Dates must be real dates" in r.text


def test_summary_blocks_groups_days(client: TestClient, cached_food) -> None:
    today = datetime.date.today()
    for back in (0, 1, 8):
        _log_food_meal(client, cached_food, (today - datetime.timedelta(days=back)).isoformat())

    r = client.get("/summary/blocks?size=7&count=3")
    assert r.status_code == 200
    assert "Averages in blocks of 7 days" in r.text
    first_start = (today - datetime.timedelta(days=6)).isoformat()
    second_end = (today - datetime.timedelta(days=7)).isoformat()
    assert f"{first_start} &ndash; {today.isoformat()}" in r.text
    assert f"/summary/range?start={first_start}&amp;end={today.isoformat()}" in r.text
    # Block counts: 2 logged days, then 1, then 0 (no totals link)
    rows = r.text.split("<tbody>")[1].split("</tr>")
    assert '<td class="num-col">2</td>' in rows[0]
    assert second_end in rows[1] and '<td class="num-col">1</td>' in rows[1]
    assert "All nutrients</a>" in rows[0]
    assert "All nutrients" not in rows[2]

    # Out-of-range sizes are clamped, not a 500
    assert client.get("/summary/blocks?size=0&count=999").status_code == 200


def test_pantry_complement_named_as_the_food_is_now(client: TestClient, db_conn) -> None:
    """A pantry line keeps its own copy of the food's name (without the food's
    "* " starter mark, say); a complement suggestion names the food itself."""
    import web.backend as _backend
    _db.cache_food(db_conn, 777001, "* Nutritional Yeast Flakes", "Branded", None, None, None,
                   dict(SAMPLE_NUTRIENTS))
    _db.pantry_add(db_conn, "Nutritional Yeast Flakes", 777001)
    db_conn.commit()
    names = [c["name"] for c in _backend._web_pantry_candidates() if c["fdc_id"] == 777001]
    assert names == ["* Nutritional Yeast Flakes"]


def test_claude_fetch_gi_only(client: TestClient, cached_food, db_conn) -> None:
    """The Annotate page's GI research link asks for the GI alone — no
    nutrients, no DIAAS — even when a GI is already saved."""
    fid = cached_food["fdcId"]
    _db.upsert_food_annotation(db_conn, fid, gi_estimate=50.0, gi_source="x")
    db_conn.commit()
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [fid], "gi_only": "1"})
    assert "also wanted: gi (rule 10)" in resp.text
    assert "provide only: no nutrient keys" in resp.text
    assert 'name="gi_diaas"' not in resp.text
    # Opened in NuMa's own window now, so it links back to the Annotate page.
    assert f'href="/food/annotate/{fid}"' in resp.text
    page = client.get(f"/food/annotate/{fid}")
    assert 'id="gi-claude-form"' in page.text and 'name="gi_only"' in page.text


def test_claude_fetch_diaas_only(client: TestClient, cached_food, db_conn) -> None:
    """The Annotate page's DIAAS research link asks for the DIAAS alone — no
    nutrients, no GI — even when a DIAAS is already saved."""
    fid = cached_food["fdcId"]
    _db.upsert_food_annotation(db_conn, fid, diaas_estimate=0.5, diaas_source="x")
    db_conn.commit()
    resp = client.post("/food/cache/claude-fetch", data={"fdc_id": [fid], "diaas_only": "1"})
    assert "also wanted: diaas (rule 10)" in resp.text
    assert "provide only: no nutrient keys" in resp.text
    assert "weight them by each one&#39;s share" in resp.text or "weight them by each one's share" in resp.text
    assert 'name="gi_diaas"' not in resp.text
    assert "Ask Claude AI for a DIAAS" in resp.text
    assert f'href="/food/annotate/{fid}"' in resp.text
    page = client.get(f"/food/annotate/{fid}")
    assert 'id="diaas-claude-form"' in page.text and 'name="diaas_only"' in page.text
    assert 'form="diaas-claude-form"' in page.text


def test_claude_fetch_gi_and_diaas_together(client: TestClient, cached_food, db_conn) -> None:
    """The Annotate page's "both" button asks for the GI and the DIAAS in one
    prompt — no nutrients — even when both are already saved."""
    fid = cached_food["fdcId"]
    _db.upsert_food_annotation(db_conn, fid, gi_estimate=50.0, gi_source="x",
                               diaas_estimate=0.5, diaas_source="x")
    db_conn.commit()
    resp = client.post("/food/cache/claude-fetch",
                       data={"fdc_id": [fid], "gi_only": "1", "diaas_only": "1"})
    assert "also wanted: gi, diaas (rule 10)" in resp.text
    assert "provide only: no nutrient keys" in resp.text
    assert 'name="gi_diaas"' not in resp.text
    assert "Ask Claude AI for a GI and a DIAAS" in resp.text
    assert f'href="/food/annotate/{fid}"' in resp.text
    page = client.get(f"/food/annotate/{fid}")
    assert 'id="both-claude-form"' in page.text and 'form="both-claude-form"' in page.text


def test_compare_add_multiple_then_search_keeps_ticks_and_runs_search(
    client: TestClient, cached_food, second_cached_food
) -> None:
    """Searching again on Compare with results still ticked posts them to
    add-multiple with the new search as then_search: the ticked items join
    the comparison (none already there are lost) and the new search runs."""
    resp = client.post(
        "/compare/add-multiple",
        data={"items": f"f{cached_food['fdcId']}@150",
              "fdc_id": [second_cached_food["fdcId"]],
              "then_search": "search=lentils&source=cache&limit=20&items=f1&return_to=//evil"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(resp.headers["location"]).query)
    assert qs["items"] == [f"f{cached_food['fdcId']}@150,f{second_cached_food['fdcId']}"]
    assert qs["search"] == ["lentils"] and qs["source"] == ["cache"] and qs["limit"] == ["20"]
    assert "error" not in qs and "return_to" not in qs


def test_compare_search_form_carries_ticks(client: TestClient, cached_food) -> None:
    resp = client.get(f"/compare?items=f{cached_food['fdcId']}&search=chicken&source=cache")
    assert 'id="compare-search-form"' in resp.text
    assert 'id="compare-add-form"' in resp.text
    assert 'name="then_search"' in resp.text


def test_compare_set_amounts_scales_foods_and_recipes(
    client: TestClient, cached_food, second_cached_food
) -> None:
    """The "amount I set" basis: a food at its grams, a recipe at its
    servings — 50 g of chicken (31.0 g protein/100 g) shows 15.5 g; 2 of a
    4-serving 100 g-chicken recipe shows 15.5 g too."""
    rid = _make_recipe(client, "Chicken Batch", 4, cached_food["fdcId"], cached_food["name"], "100 g")
    items = f"f{cached_food['fdcId']},r{rid},f{second_cached_food['fdcId']}"
    resp = client.post(
        "/compare/amounts",
        data={"items": items,
              f"amount_food_{cached_food['fdcId']}": "50",
              f"amount_recipe_{rid}": "2",
              f"amount_food_{second_cached_food['fdcId']}": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    assert qs["items"] == [f"f{cached_food['fdcId']}@50,r{rid}@2,f{second_cached_food['fdcId']}"]
    assert qs["basis"] == ["amounts"]

    page = client.get(location.split("#")[0])
    assert page.status_code == 200
    assert "50 g" in page.text
    assert "2 servings" in page.text
    assert "100 g" in page.text            # blank amount -> default 100 g
    assert "15.5" in page.text
    assert "31.0" not in page.text.split('id="compare-table"')[1]

    # Amounts survive add/remove and a save/load round trip.
    resp = client.post("/compare/remove",
                       data={"remove_kind": "food", "remove_id": second_cached_food["fdcId"],
                             "items": qs["items"][0]}, follow_redirects=False)
    kept = urllib.parse.parse_qs(urllib.parse.urlsplit(resp.headers["location"]).query)["items"][0]
    assert kept == f"f{cached_food['fdcId']}@50,r{rid}@2"
    client.post("/compare/save", data={"name": "Amounts", "items": kept}, follow_redirects=False)
    with _db.get_db() as conn:
        cmp_id = conn.execute("SELECT id FROM saved_mixed_comparisons WHERE name='Amounts'").fetchone()["id"]
    resp = client.get(f"/compare/load/{cmp_id}", follow_redirects=False)
    assert f"items={kept}" in resp.headers["location"]
    client.get("/compare?basis=100g")   # leave the remembered basis as it was


def _search_kept(location: str) -> dict:
    """The query of an add redirect — or of the meal/recipe page it returns
    to via next=, when the add went to the Annotate prompt first."""
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query, keep_blank_values=True)
    if "next" in qs:
        return _search_kept(qs["next"][0])
    return qs


def test_meal_add_keeps_the_search_for_another_pick(client: TestClient, cached_food, db_conn) -> None:
    """Adding a search result to a meal keeps that search's results showing
    (q carried back), naming what was added, so several can be added in turn."""
    meal_id = int(client.post("/meals/create", data={"name": "Lunch", "meal_date": "2026-07-11"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    resp = client.post(f"/meal/{meal_id}/add",
                       data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                             "portion_str": "150 g", "q": "chicken"}, follow_redirects=False)
    qs = _search_kept(resp.headers["location"])
    assert qs["q"] == ["chicken"] and qs["added"] == [cached_food["name"]]
    assert qs["added_amount"] == ["150 g"]
    page = client.get(f"/meal/{meal_id}?q=chicken&added={urllib.parse.quote(cached_food['name'])}"
                      "&added_amount=150+g")
    assert 'id="just-added"' in page.text and "search results stay below" in page.text
    assert "&mdash; 150 g.</strong>" in page.text
    resp = client.post(f"/meal/{meal_id}/add",
                       data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                             "portion_str": "2 oz", "q": "chicken"}, follow_redirects=False)
    assert _search_kept(resp.headers["location"])["added_amount"] == ["2 oz (56.7 g)"]

    rid = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Soup', 2)").lastrowid
    db_conn.commit()
    resp = client.post(f"/meal/{meal_id}/add-recipe",
                       data={"recipe_id": rid, "amount": "1 serving", "q": "soup"}, follow_redirects=False)
    qs = _search_kept(resp.headers["location"])
    assert qs["q"] == ["soup"] and qs["added"] == ["Soup"]
    assert qs["added_amount"] == ["1 serving"]   # no weight known, so no grams

    rid2 = db_conn.execute("INSERT INTO recipes (name, servings, total_weight, total_weight_unit)"
                           " VALUES ('Hummus', 4, 400, 'g')").lastrowid
    db_conn.commit()
    resp = client.post(f"/meal/{meal_id}/add-recipe",
                       data={"recipe_id": rid2, "amount": "1.5 servings", "q": "hummus"}, follow_redirects=False)
    assert _search_kept(resp.headers["location"])["added_amount"] == ["1.5 servings (150 g)"]


def test_recipe_ingredient_add_keeps_the_search(client: TestClient, cached_food, db_conn) -> None:
    recipe_id = int(client.post("/recipe/new", data={"name": "Stew", "servings": 2}, follow_redirects=False)
                    .headers["location"].split("/recipe/")[1].split("/")[0])
    resp = client.post(f"/recipe/{recipe_id}/ingredient/add",
                       data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                             "portion_str": "100 g", "q": "chicken"}, follow_redirects=False)
    qs = _search_kept(resp.headers["location"])
    assert qs["q"] == ["chicken"] and qs["added"] == [cached_food["name"]]

    sub = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Broth', 4)").lastrowid
    db_conn.commit()
    resp = client.post(f"/recipe/{recipe_id}/ingredient/add-recipe",
                       data={"ref_recipe_id": sub, "amount": "1 serving", "q": "broth"}, follow_redirects=False)
    qs = _search_kept(resp.headers["location"])
    assert qs["q"] == ["broth"] and qs["added"] == ["Broth"]


def test_pantry_add_keeps_the_search(client: TestClient, cached_food) -> None:
    resp = client.post("/pantry/add", data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                                            "search": "chicken"}, follow_redirects=False)
    qs = _search_kept(resp.headers["location"])
    assert qs["search"] == ["chicken"] and qs["added"] == ["1"]
    page = client.get("/pantry?added=1&search=chicken")
    assert 'name="search" value="chicken"' in page.text


def test_compare_has_contents_and_highlights_the_requested_basis(
    client: TestClient, cached_food, second_cached_food
) -> None:
    """Compare has a Contents sidebar; the blue (primary) "Show comparison"
    button is the per-100 g one until amounts are set, then the amounts one."""
    items = f"f{cached_food['fdcId']},f{second_cached_food['fdcId']}"
    page = client.get(f"/compare?items={items}&basis=100g").text
    assert 'class="analysis-sidebar' in page and 'href="#cmp-nutrients"' in page
    # With nothing to compare there is no sidebar, and the page keeps the
    # ordinary centred, margined layout.
    empty = client.get("/compare").text
    assert '<div class="container">' in empty and "analysis-sidebar" not in empty
    assert re.search(r'id="compare-show-100g"\s+class="btn btn-sm btn-primary"', page)
    assert "Show comparison for 100 g of each item" in page
    page = client.get(f"/compare?items=f{cached_food['fdcId']}@50,f{second_cached_food['fdcId']}").text
    assert re.search(r'id="compare-show-amounts"\s+class="btn btn-sm btn-primary"', page)
    client.get("/compare?basis=100g")


def test_compare_recipe_amount_in_grams(client: TestClient, cached_food, db_conn) -> None:
    """A recipe with a weight per serving can be set in grams: a 4-serving,
    400 g batch of chicken (31.0 g protein/100 g) at 50 g shows 15.5 g
    protein and "50 g (0.5 servings)"; the unit survives the items string."""
    rid = _make_recipe(client, "Chicken Batch", 4, cached_food["fdcId"], cached_food["name"], "400 g")
    resp = client.post("/compare/amounts",
                       data={"items": f"r{rid},f{cached_food['fdcId']}",
                             f"amount_recipe_{rid}": "50", f"unit_recipe_{rid}": "g"},
                       follow_redirects=False)
    location = resp.headers["location"]
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    assert qs["items"] == [f"r{rid}@50g,f{cached_food['fdcId']}"]
    page = client.get(location.split("#")[0]).text
    assert "50 g (0.5 servings)" in page
    assert 'name="unit_recipe_%d"' % rid in page and "1 serving = 100 g" in page
    table = page.split('id="compare-table"')[1]
    assert "15.5" in table
    client.get("/compare?basis=100g")


def test_compare_recipe_grams_without_serving_weight_says_so(client: TestClient, db_conn, cached_food) -> None:
    rid = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Empty', 2)").lastrowid
    db_conn.commit()
    page = client.get(f"/compare?items=r{rid}@50g,f{cached_food['fdcId']}&basis=amounts").text
    assert "this recipe has no weight per serving" in page
    assert "No weight per serving, so servings only" in page
    client.get("/compare?basis=100g")


def test_compare_per_100g_uses_a_recipes_stated_total_weight(client: TestClient, cached_food, db_conn) -> None:
    """Per 100 g divides by the recipe's stated total weight when it has one
    (cooking loss): 100 g of raw chicken (31.0 g protein) cooked down to a
    stated 50 g gives 62.0 g protein per 100 g, not 31.0."""
    rid = _make_recipe(client, "Roast", 1, cached_food["fdcId"], cached_food["name"], "100 g")
    db_conn.execute("UPDATE recipes SET total_weight = 50, total_weight_unit = 'g' WHERE id = ?", (rid,))
    db_conn.commit()
    page = client.get(f"/compare?items=r{rid},f{cached_food['fdcId']}&basis=100g").text
    table = page.split('id="compare-table"')[1]
    assert "62.0" in table
    assert "200 g" in page.split('id="cmp-ingredients"')[1].split("</table>")[0]


def test_compare_shows_a_recipes_serving_description(client: TestClient, cached_food, db_conn) -> None:
    rid = _make_recipe(client, "Muffins", 4, cached_food["fdcId"], cached_food["name"], "400 g")
    db_conn.execute("UPDATE recipes SET serving_size = '1 muffin' WHERE id = ?", (rid,))
    db_conn.commit()
    page = client.get(f"/compare?items=r{rid}@2,f{cached_food['fdcId']}&basis=amounts").text
    assert "1 serving = 1 muffin (100 g)" in page                       # items list
    assert "(1 serving = 1 muffin)" in page.split('id="compare-table"')[1]  # column heading
    client.get("/compare?basis=100g")


def test_list_filters_find_an_item_by_its_code(client: TestClient, cached_food, second_cached_food, db_conn) -> None:
    """Every list filter takes a display code as well as a name: Recipes (R21),
    Food Cache and Annotate (U171477), My Pantry, Food Use in Recipes."""
    r1 = _make_recipe(client, "Alpha Stew", 1, cached_food["fdcId"], cached_food["name"], "100 g")
    r2 = _make_recipe(client, "Beta Stew", 1, second_cached_food["fdcId"], second_cached_food["name"], "100 g")
    page = client.get(f"/recipes?q=R{r2}").text
    assert "Beta Stew" in page and "Alpha Stew" not in page
    page = client.get(f"/recipes?q=r{r1}").text      # any case
    assert "Alpha Stew" in page and "Beta Stew" not in page

    code = f"U{cached_food['fdcId']}"
    for url in (f"/food/cache?q={code}", f"/food/annotate?q={code}"):
        page = client.get(url).text
        assert cached_food["name"] in page and second_cached_food["name"] not in page, url
    with _db.get_db() as conn:
        assert [r["fdc_id"] for r in _db.search_cached_foods(conn, code)] == [cached_food["fdcId"]]

    for food in (cached_food, second_cached_food):
        db_conn.execute("INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)", (food["name"], food["fdcId"]))
    db_conn.commit()
    page = client.get(f"/pantry?filter=U{second_cached_food['fdcId']}").text
    listed = page.split("Filter my pantry list")[-1]
    assert second_cached_food["name"] in listed and cached_food["name"] not in listed

    page = client.get(f"/analysis/food-use-recipes?mode=ids&recipe_ids={r1},{r2}&name={code}").text
    table = page.split("<tbody")[1] if "<tbody" in page else page
    assert cached_food["name"] in table and second_cached_food["name"] not in table


def test_list_filters_honor_excluded_words(client: TestClient, db_conn) -> None:
    """"!word" works in the filter boxes too, as in a search: Recipes, Food
    Cache, Annotate, My Pantry, Food Use in Recipes, the Substitute box's
    type-ahead and Search meal history all drop names holding the word."""
    kid, small = (990301, "Beans, kidney, red, cooked"), (990302, "Beans, small red, cooked")
    for fid, name in (kid, small):
        _db.cache_food(db_conn, fid, name, "SR Legacy", None, None, None, {"carbs_g": 20.0}, [])
        db_conn.execute("INSERT INTO pantry (food_name, fdc_id) VALUES (?, ?)", (name, fid))
    db_conn.commit()
    r1 = _make_recipe(client, "Kidney bean chili", 1, kid[0], kid[1], "100 g")
    r2 = _make_recipe(client, "Red bean rice", 1, small[0], small[1], "100 g")

    page = client.get("/recipes", params={"q": "bean !kidney"}).text
    assert "Red bean rice" in page and "Kidney bean chili" not in page
    for url in ("/food/cache", "/food/annotate"):
        page = client.get(url, params={"q": "beans red !kidney"}).text
        assert small[1] in page and kid[1] not in page, url
    page = client.get("/food/cache", params={"q": "!kidney"}).text      # only "!" words: all but those
    assert small[1] in page and kid[1] not in page
    listed = client.get("/pantry", params={"filter": "beans !kidney"}).text.split("Filter my pantry list")[-1]
    assert small[1] in listed and kid[1] not in listed
    page = client.get(f"/analysis/food-use-recipes?mode=ids&recipe_ids={r1},{r2}&name=beans !kidney").text
    table = page.split("<tbody")[1] if "<tbody" in page else page
    assert small[1] in table and kid[1] not in table
    names = [r["name"] for r in client.get("/analysis/food-use/replacement-search",
                                           params={"q": "bean !kidney"}).json()["results"]]
    assert small[1] in names and kid[1] not in names and "Kidney bean chili" not in names

    meal_id = int(client.post("/meals/create", data={"name": "Supper", "meal_date": "2026-07-11"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    with _db.get_db() as conn:
        for fid, name in (kid, small):
            _db.meal_add_food(conn, meal_id, fid, name, 100.0, "100 g")
    page = client.get("/meals/search", params={"q": "beans !kidney"}).text
    rows = page.split("<tbody")[1] if "<tbody" in page else ""
    assert small[1] in rows and kid[1] not in rows


def test_recipes_filter_needs_every_word(client: TestClient, cached_food: dict) -> None:
    """The Recipes filter keeps only names holding every word, like the other
    list filters: "coffee 2" finds "Coffee 2", not every recipe with a 2."""
    for name in ("Coffee 2", "Coffee", "Oatmeal 2"):
        _make_recipe(client, name, 1, cached_food["fdcId"], cached_food["name"], "100 g")
    page = client.get("/recipes", params={"q": "coffee 2"}).text
    assert "Coffee 2" in page and "Oatmeal 2" not in page
    assert ">Coffee<" not in page


def test_meal_history_search_by_code(client: TestClient, cached_food, second_cached_food, db_conn) -> None:
    """Search meal history takes a code: U<fdc> finds that food's meal items,
    R<id> that recipe's — nothing else that merely shares a word."""
    meal_id = int(client.post("/meals/create", data={"name": "Supper", "meal_date": "2026-07-11"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    rid = db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Test Food Soup', 2)").lastrowid
    db_conn.commit()
    with _db.get_db() as conn:
        _db.meal_add_food(conn, meal_id, cached_food["fdcId"], cached_food["name"], 100.0, "100 g")
        _db.meal_add_food(conn, meal_id, second_cached_food["fdcId"], second_cached_food["name"], 50.0, "50 g")
        _db.meal_add_recipe(conn, meal_id, rid, "Test Food Soup", 1.0, unit="1 serving")
    page = client.get(f"/meals/search?q=U{second_cached_food['fdcId']}").text
    rows = page.split("<tbody")[1] if "<tbody" in page else ""
    assert second_cached_food["name"] in rows and "Test Food Soup" not in rows
    page = client.get(f"/meals/search?q=r{rid}").text
    rows = page.split("<tbody")[1] if "<tbody" in page else ""
    assert "Test Food Soup" in rows and second_cached_food["name"] not in rows


def test_meal_history_search_lacks(client: TestClient, cached_food, second_cached_food) -> None:
    """mode=lacks lists the meals that DON'T contain the food — by code, by
    bare FDC ID, or by name — and not the ones that do."""
    def new_meal(name):
        return int(client.post("/meals/create", data={"name": name, "meal_date": "2026-07-12"},
                               follow_redirects=False).headers["location"].rsplit("/", 1)[-1])
    with_it, without_it = new_meal("Has it"), new_meal("Lacks it")
    with _db.get_db() as conn:
        _db.meal_add_food(conn, with_it, cached_food["fdcId"], cached_food["name"], 100.0, "100 g")
        _db.meal_add_food(conn, without_it, second_cached_food["fdcId"], second_cached_food["name"], 50.0, "50 g")
    for q in (f"U{cached_food['fdcId']}", str(cached_food["fdcId"]), cached_food["name"]):
        page = client.get("/meals/search", params={"q": q, "mode": "lacks"}).text
        table = page.split("<tbody")[1] if "<tbody" in page else ""
        assert f"/meal/{without_it}\"" in table and f"/meal/{with_it}\"" not in table, q
    page = client.get("/meals/search", params={"q": str(cached_food["fdcId"])}).text
    table = page.split("<tbody")[1] if "<tbody" in page else ""
    assert f"/meal/{with_it}\"" in table and f"/meal/{without_it}\"" not in table


def test_compare_food_portion_amount(client):
    """A food on Compare can be set as a count of one of its portions:
    the unit select posts p<n>, the URL keeps "@2p1", and the comparison
    uses count × the portion's grams."""
    import json as _json
    with _db.get_db() as conn:
        conn.execute(
            "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (990001, "Portion Test Food", "Foundation", _json.dumps({"protein_g": 10.0}),
             _json.dumps([{"description": "1 slice", "gram_weight": 28.0}])))
        conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json) VALUES (?, ?, ?, ?)",
                     (990002, "Second Test Food", "Foundation", _json.dumps({"protein_g": 5.0})))
    r = client.post("/compare/amounts", data={"items": "f990001", "amount_food_990001": "2",
                                              "unit_food_990001": "p1"}, follow_redirects=False)
    assert "f990001@2p1" in r.headers["location"]
    r = client.get("/compare?items=f990001@2p1,f990002&basis=amounts")
    assert '<option value="p1" selected' in r.text
    assert "2 × 1 slice (56 g)" in r.text
    # A portion that no longer exists falls back to the default grams, with a note.
    r = client.get("/compare?items=f990001@2p5,f990002&basis=amounts")
    assert "no longer exists" in r.text


def test_summary_has_no_single_day_control_and_dates_open_their_day(client: TestClient, cached_food) -> None:
    """Daily Summary is a several-days page: no date box or "Today's summary"
    button (they read as if the page were about one day); each date in the
    table links to that day's full analysis instead."""
    today = datetime.date.today().isoformat()
    client.post("/meals/create", data={"meal_date": today, "name": "Lunch"}, follow_redirects=False)
    page = client.get("/summary").text
    assert 'id="summary-date"' not in page
    assert "Today's summary" not in page
    assert f'<a href="/summary/{today}" title="Full nutrient analysis for {today}">' in page


def test_meal_and_day_dcp_line_gives_the_daily_goal_percent_before_raw_protein(client: TestClient, cached_food) -> None:
    """The line under a meal's and a day's title (shared _dcp_summary_line.html):
    DCP grams, then % of the DAILY DCP goal, then % of raw protein (owner's
    order, 2026-10-26) — on a meal page, how much of the day's goal it covers."""
    today = datetime.date.today().isoformat()
    meal_id = int(
        client.post("/meals/create", data={"meal_date": today, "name": "Lunch"},
                    follow_redirects=False).headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                      "portion_str": "150 g"},
                follow_redirects=False)
    for url, count in ((f"/meal/{meal_id}/day", "1 meal"), (f"/meal/{meal_id}", "1 item")):
        html = client.get(url).text
        m = re.search(count + r' &rArr;\s*<strong>([\d.]+)&thinsp;g digestible complete protein \(DCP\)</strong> &mdash;\s*'
                      r'<strong>(\d+)% of (?:your|the) ([\d.]+)&thinsp;g (?:daily|standard adult) DCP goal</strong>,\s*'
                      r'(\d+)% of ([\d.]+)&thinsp;g raw protein', html)
        assert m is not None, url
        dcp, goal_pct, goal, raw_pct, raw = (float(m.group(1)), int(m.group(2)), float(m.group(3)),
                                             int(m.group(4)), float(m.group(5)))
        assert goal_pct == round(100 * dcp / goal), url
        assert raw_pct == round(100 * dcp / raw), url


def test_day_page_same_from_summary_and_meal(client: TestClient, cached_food) -> None:
    """/summary/<date> and /meal/<id>/day are one page (backend._day_context):
    same analysis sections, breadcrumb naming the way in."""
    today = datetime.date.today().isoformat()
    meal_id = int(
        client.post("/meals/create", data={"meal_date": today, "name": "Lunch"},
                    follow_redirects=False).headers["location"].rsplit("/", 1)[-1]
    )
    client.post(f"/meal/{meal_id}/add",
                data={"fdc_id": cached_food["fdcId"], "food_name": cached_food["name"],
                      "portion_str": "150 g"},
                follow_redirects=False)
    via_summary = client.get(f"/summary/{today}").text
    via_meal = client.get(f"/meal/{meal_id}/day").text
    for page in (via_summary, via_meal):
        assert 'id="sec-meals"' in page and 'id="sec-contributors"' in page
        assert 'id="sec-nutrients"' in page
    assert '<a href="/summary">Daily Summary</a>' in via_summary
    assert f'<a href="/meal/{meal_id}">Lunch</a>' in via_meal
    assert client.get(f"/summary/{today}/print").status_code == 200
    # A date with nothing logged says so rather than bouncing back.
    r = client.get("/summary/2001-01-01", follow_redirects=False)
    assert r.status_code == 200 and "No meals are logged for 2001-01-01" in r.text


# ── Online food search: sources asked together, recent results remembered ──

def _stub_live_sources(monkeypatch, delay: float = 0.0, fail: set[str] = frozenset()):
    """Stub USDA/OFF/CNF search with fixed rows; returns the call log."""
    import threading, time
    import cnf_api, openfoodfacts
    calls, lock = [], threading.Lock()

    def make(key, rows):
        def fn(query, *a, **kw):
            with lock:
                calls.append(key)
            time.sleep(delay)
            if key in fail:
                raise RuntimeError("offline")
            return [dict(r) for r in rows]
        return fn

    monkeypatch.setattr(_usda, "search_foods", make("usda", [{"fdcId": 1, "description": "Lemon, raw"}]))
    monkeypatch.setattr(openfoodfacts, "search_foods", make("off", [
        {"fdcId": -101, "description": "lemon, raw", "_from_off": True},      # same name as USDA's
        {"fdcId": -102, "description": "Lemon curd", "_from_off": True},
        {"fdcId": -103, "description": "Lemon curd", "_from_off": True}]))    # repeats itself
    monkeypatch.setattr(cnf_api, "search_foods", make("cnf", [{"fdcId": -201, "description": "Lemon juice", "_from_cnf": True}]))
    return calls


def test_live_sources_are_asked_at_the_same_time(monkeypatch):
    import time
    _stub_live_sources(monkeypatch, delay=0.3)
    t = time.monotonic()
    rows = backend._live_source_rows("lemon", ["usda", "off", "cnf"], 10)
    # USDA's two requests plus OFF and CNF, one after another, would be 1.2 s.
    assert time.monotonic() - t < 0.8
    assert [r["fdcId"] for r in rows] == [1, -102, -201]   # OFF name repeats dropped, order kept


def test_repeated_live_search_is_answered_from_memory(monkeypatch):
    calls = _stub_live_sources(monkeypatch)
    first = backend._live_source_rows("Lemon", ["usda", "off", "cnf"], 10)
    n = len(calls)
    assert backend._live_source_rows("lemon ", ["usda", "off", "cnf"], 10) == first
    assert len(calls) == n
    # A different source selection or limit is a different search.
    backend._live_source_rows("lemon", ["usda"], 10)
    backend._live_source_rows("lemon", ["usda", "off", "cnf"], 20)
    assert len(calls) > n


def test_remembered_live_search_expires(monkeypatch):
    """A remembered online search is reused only within _LIVE_SEARCH_TTL_S;
    after that the same search asks the sources again."""
    calls = _stub_live_sources(monkeypatch)
    backend._live_source_rows("lemon", ["usda", "off", "cnf"], 10)
    n = len(calls)
    monkeypatch.setattr(backend, "_LIVE_SEARCH_TTL_S", 0)
    backend._live_source_rows("lemon", ["usda", "off", "cnf"], 10)
    assert len(calls) > n


def test_live_search_with_a_failed_source_is_not_remembered(monkeypatch):
    calls = _stub_live_sources(monkeypatch, fail={"off"})
    rows = backend._live_source_rows("lemon", ["usda", "off", "cnf"], 10)
    assert [r["fdcId"] for r in rows] == [1, -201]
    n = len(calls)
    backend._live_source_rows("lemon", ["usda", "off", "cnf"], 10)
    assert len(calls) > n


def test_prefs_saved_from_many_threads_keep_every_change(monkeypatch, tmp_path):
    import threading
    monkeypatch.setattr(backend, "_PREFS_FILE", tmp_path / "prefs.json")
    threads = [threading.Thread(target=backend._save_prefs_file, args=({f"k{i}": i},)) for i in range(40)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert backend._load_prefs_file() == {f"k{i}": i for i in range(40)}


def test_nutrient_plot_subtitle_smoothing_note() -> None:
    """The plot's subtitle ends with "Data smoothed over N days." inside its
    parentheses, stands alone when there are no goal/limit lines, and is left
    off when smoothing is off (0 or 1)."""
    from web.backend import _NUTRIENT_PLOT_GOAL_SUBTITLE, _nutrient_plot_add_smoothing_note as note
    assert note(_NUTRIENT_PLOT_GOAL_SUBTITLE, 3) == (
        "(Dashed lines indicate profile goal levels. Data smoothed over 3 days.)")
    assert note("", 7) == "(Data smoothed over 7 days.)"
    assert note(_NUTRIENT_PLOT_GOAL_SUBTITLE, 1) == _NUTRIENT_PLOT_GOAL_SUBTITLE
    assert note("", 0) == ""


def test_manual_opens_in_numa_window_under_menu(client):
    """The manual is framed under NuMa's own menu, with a conspicuous note on
    getting back; no link to it opens a new tab."""
    page = client.get("/manual").text
    assert 'id="manual-frame"' in page and 'src="/manual/page"' in page
    assert 'id="manual-back-note"' in page and "Alt</kbd>+<kbd>&larr;" in page
    # Two ways out: one step back, or straight back to NuMa (Alt+Shift+U).
    assert 'id="manual-back-btn"' in page and 'id="manual-return"' in page
    assert 'data-ak="u"' in page and "<kbd>Shift</kbd>+<kbd>U</kbd>" in page
    assert 'data-section="manual"' in page            # the main menu is there
    assert client.get("/manual/page").status_code == 200
    home = client.get("/").text
    import re
    for tag in re.findall(r'<a\b[^>]*href="/manual[^"]*"[^>]*>', home):
        assert "_blank" not in tag, tag


# ── Settings → 6: the USDA key is checked with USDA before it is saved ──

@pytest.fixture()
def usda_config(tmp_path, monkeypatch):
    """Point the USDA config file (key, last check) at a temp file."""
    import usda_api
    path = tmp_path / "config.json"
    monkeypatch.setattr(usda_api, "_CONFIG_FILE", path)
    return path


def test_check_api_key_sorts_usda_replies(monkeypatch):
    """ok / rejected (401, 403) / unreachable (offline, other errors); the key
    tried is the one given, not the saved one; never raises."""
    import io, urllib.error, usda_api
    seen = []

    def reply(outcome):
        def fake(req, timeout=None):
            seen.append(req.full_url)
            if outcome == "ok":
                return io.BytesIO(b'{"foods": []}')
            if outcome == "offline":
                raise urllib.error.URLError("no route")
            if outcome == "timeout":
                raise TimeoutError("timed out")
            raise urllib.error.HTTPError(req.full_url, outcome, "x", {}, None)
        monkeypatch.setattr(usda_api.urllib.request, "urlopen", fake)

    monkeypatch.setattr(usda_api, "get_api_key", lambda: "SAVEDKEY")
    for outcome, want in (("ok", "ok"), (403, "rejected"), (401, "rejected"), (503, "unreachable"),
                          ("offline", "unreachable"), ("timeout", "unreachable")):
        reply(outcome)
        assert usda_api.check_api_key(" NEWKEY\n")["result"] == want, outcome
    assert all("api_key=NEWKEY" in u for u in seen)


def test_settings_rejected_api_key_is_not_saved(client, usda_config, monkeypatch):
    import usda_api
    usda_api.set_api_key("GOODOLDKEY")
    monkeypatch.setattr(_usda, "check_api_key", lambda k: {"result": "rejected", "detail": "USDA API 403"})
    r = client.post("/settings/api-key", data={"api_key": "TYPOKEY"})
    assert usda_api.get_api_key() == "GOODOLDKEY"
    assert "Not saved: USDA rejected that key" in r.text and "previous key is still in use" in r.text


def test_settings_api_key_save_test_and_clear(client, usda_config, monkeypatch):
    """Saving a key USDA accepts records the check; Test key re-checks the
    saved key and shows the verdict; an offline save still saves; Clear
    drops the key and its check."""
    import usda_api
    verdict = {"result": "ok", "detail": ""}
    tried = []
    monkeypatch.setattr(_usda, "check_api_key", lambda k: (tried.append(k), dict(verdict))[1])

    r = client.post("/settings/api-key", data={"api_key": "  NEWKEY  "})
    assert usda_api.get_api_key() == "NEWKEY" and tried == ["NEWKEY"]
    assert "API key saved, and USDA accepted it." in r.text
    assert "USDA accepted it." in r.text and usda_api.get_api_key_check()["result"] == "ok"

    verdict.update(result="rejected", detail="USDA API 403")
    r = client.post("/settings/api-key/test")
    assert tried[-1] == "NEWKEY"
    assert "USDA rejects your saved key" in r.text and "USDA rejected it." in r.text

    verdict.update(result="unreachable", detail="Network error: no route")
    r = client.post("/settings/api-key", data={"api_key": "OTHERKEY"})
    assert usda_api.get_api_key() == "OTHERKEY"
    assert "couldn&rsquo;t reach USDA to check it" in r.text and "Network error: no route" in r.text

    r = client.post("/settings/api-key", data={"api_key": ""})
    assert usda_api.get_api_key() == "" and usda_api.get_api_key_check() is None
    assert "API key cleared." in r.text


# --- Your own notes on a food, and pantry notes ------------------------------

def test_your_notes_on_a_usda_food_survive_a_refresh(client: TestClient) -> None:
    """Notes → Your notes on any food's page: saved apart from the source's
    notes, so re-caching the food (Refresh from USDA) keeps them; shown in
    the Food Cache's Notes ▸; a blank box clears them."""
    with _db.get_db() as conn:
        _db.cache_food(conn, 997501, "Lentils, test", "SR Legacy", None, 100.0, "g",
                       {"calories": 116.0}, [], notes="USDA source note")
    page = client.get("/food/997501").text
    assert "Add your own notes on this food" in page and "USDA source note" in page
    resp = client.post("/food/997501/my-notes", data={"notes": "  Soak overnight  "}, follow_redirects=False)
    assert resp.headers["location"] == "/food/997501?notes_saved=1#sec-food-notes"
    page = client.get(resp.headers["location"]).text
    assert "Notes saved." in page and ">Soak overnight</textarea>" in page
    with _db.get_db() as conn:
        _db.cache_food(conn, 997501, "Lentils, test", "SR Legacy", None, 100.0, "g",
                       {"calories": 116.0}, [], notes="New USDA note")
        food = _db.get_cached_food(conn, 997501)
    assert (food["user_notes"], food["notes"]) == ("Soak overnight", "New USDA note")
    assert "<strong>Your notes:</strong><br>Soak overnight" in client.get("/food/cache?sort=name").text
    client.post("/food/997501/my-notes", data={"notes": "   "})
    with _db.get_db() as conn:
        assert _db.get_cached_food(conn, 997501)["user_notes"] is None


def test_your_notes_on_a_custom_food_are_its_own_notes(client: TestClient) -> None:
    with _db.get_db() as conn:
        _db.cache_food(conn, -997502, "My granola", "Custom", None, 100.0, "g",
                       {"calories": 450.0}, [], user_drafted=True, notes="old")
    client.post("/food/-997502/my-notes", data={"notes": "Less honey next time"})
    with _db.get_db() as conn:
        food = _db.get_cached_food(conn, -997502)
    assert (food["notes"], food["user_notes"]) == ("Less honey next time", None)
    assert "From the food&rsquo;s source" not in client.get("/food/-997502").text


def test_merging_duplicates_keeps_both_foods_notes() -> None:
    with _db.get_db() as conn:
        for fid in (997503, 997504):
            _db.cache_food(conn, fid, "Oats test", "SR Legacy", None, 100.0, "g", {"calories": 389.0}, [])
        _db.food_set_user_notes(conn, 997503, "kept note")
        _db.food_set_user_notes(conn, 997504, "dropped note")
        _db.merge_food_into(conn, 997503, 997504)
        assert _db.get_cached_food(conn, 997503)["user_notes"] == "kept note\n\ndropped note"


def test_a_pantry_note_can_be_changed_from_the_list(client: TestClient) -> None:
    with _db.get_db() as conn:
        pid = _db.pantry_add(conn, "Rice test", None, "old note")
    page = client.get("/pantry").text
    assert "old note" in page and f'action="/pantry/{pid}/notes"' in page
    resp = client.post(f"/pantry/{pid}/notes", data={"notes": " 5 lb bag ", "next": "/pantry"},
                       follow_redirects=False)
    assert resp.status_code == 303
    with _db.get_db() as conn:
        assert _db.pantry_get(conn, pid)["notes"] == "5 lb bag"
    assert "5 lb bag" in client.get("/pantry").text


def test_recipe_page_header_order(client: TestClient, db_conn) -> None:
    """A recipe's page opens with its title, then **Description:** and its
    text, then the row of buttons, then a solid rule, then "Used in …" and the sub-recipe warning
    on one line, then the My Pantry checkbox before the drink one."""
    db_conn.execute("INSERT INTO recipes (name, servings, description) VALUES ('Bean soup', 4, 'A hearty soup')")
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('French toast', 2)")
    db_conn.commit()
    soup = db_conn.execute("SELECT id FROM recipes WHERE name = 'Bean soup'").fetchone()["id"]
    toast = db_conn.execute("SELECT id FROM recipes WHERE name = 'French toast'").fetchone()["id"]
    db_conn.execute(
        "INSERT INTO recipe_ingredients (recipe_id, fdc_id, food_name, amount, unit, ref_recipe_id)"
        " VALUES (?, 0, 'Bean soup', 1, 'serving', ?)", (toast, soup))
    db_conn.commit()

    page = client.get(f"/recipe/{soup}").text
    body = page.split("<h2", 1)[1]
    desc = body.index("<strong>Description:</strong> A hearty soup")
    rule = body.index('border-top:2px solid #000', desc)
    assert desc < body.index(">Edit recipe</a>") < rule
    uses = body.split('id="recipe-uses"')[1].split("</div>")[0]
    assert "Used in" in uses and "Used as a sub-recipe in:" in uses and "French toast" in uses
    assert rule < body.index('id="recipe-uses"') < body.index('id="pantry-toggle"')
    if 'id="drink-toggle"' in body:
        assert body.index('id="pantry-toggle"') < body.index('id="drink-toggle"')
    assert "font-size:1.15rem;font-weight:bold" not in page


def test_recipe_in_pantry_from_its_page_list_and_pantry(client: TestClient, db_conn) -> None:
    """A made batch of a recipe is food on hand: it can be put in My Pantry
    from the recipe's page, the Recipes list's row button and My Pantry's
    search, is listed under Recipes on hand, and can be taken out again."""
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Protein bread', 21)")
    db_conn.commit()
    rid = db_conn.execute("SELECT id FROM recipes WHERE name = 'Protein bread'").fetchone()["id"]
    on_hand = lambda: db_conn.execute("SELECT on_hand FROM recipes WHERE id = ?", (rid,)).fetchone()[0]

    # The recipe's page box, unticked; ticking it saves and returns to the box.
    page = client.get(f"/recipe/{rid}").text
    box = page.split('id="pantry-toggle"')[1].split("</form>")[0]
    assert 'name="on_hand"' in box and "checked" not in box
    resp = client.post(f"/recipe/{rid}/on-hand", data={"on_hand": "1"}, follow_redirects=False)
    assert resp.headers["location"] == f"/recipe/{rid}#pantry-toggle"
    assert on_hand() == 1

    # Listed under Recipes on hand, with a Remove from pantry button.
    page = client.get("/pantry").text
    assert 'id="recipes-on-hand"' in page
    section = page.split('id="recipes-on-hand"')[1].split("</table>")[0]
    assert "Protein bread" in section and f'action="/recipe/{rid}/on-hand"' in section

    # The Recipes list: no Pantry column (its header scrolls away), but an
    # "In pantry" button first in each row's buttons; it takes the recipe
    # out in place, and the reply says so, for the button to flip.
    page = client.get("/recipes", params={"q": "protein bread"}).text
    assert ">Pantry</th>" not in page
    actions = page.split('class="js-row-pantry"')[1].split(f'/recipe/{rid}/edit"')[0]
    assert 'name="on_hand" value=""' in actions and "In pantry" in actions
    data = client.post(f"/recipe/{rid}/on-hand", data={}, headers={"X-Numa-Ajax": "1"}).json()
    assert data["ok"] is True and data["on_hand"] is False
    assert on_hand() == 0
    actions = client.get("/recipes", params={"q": "protein bread"}).text.split('class="js-row-pantry"')[1]
    assert 'name="on_hand" value="1"' in actions.split("</form>")[0] and "Add to pantry" in actions.split("</form>")[0]
    # The section stays, empty, so it's plain that recipes can go there.
    section = client.get("/pantry").text.split('id="recipes-on-hand"')[1].split("{# ")[0]
    assert "No recipes in your pantry yet" in section
    assert client.post("/recipe/999999/on-hand", data={"on_hand": "1"},
                       headers={"X-Numa-Ajax": "1"}).json()["ok"] is False


def test_pantry_recipe_picker_and_serving_weight_prompt(client: TestClient, db_conn) -> None:
    """My Pantry's "Add a recipe" picker puts a recipe in the pantry. A
    recipe there needs a serving weight: without one the Pantry page, the
    recipe's page, the Recipes list and an in-place tick all ask for it,
    linking to the total-weight box; with one, the serving and DCP show."""
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Lentil soup', 4)")
    db_conn.execute("INSERT INTO recipes (name, servings, serving_size, total_weight, total_weight_unit, dcp_g)"
                    " VALUES ('Bean chili', 4, '1 cup', 1000, 'g', 12.5)")
    db_conn.commit()
    soup = db_conn.execute("SELECT id FROM recipes WHERE name = 'Lentil soup'").fetchone()["id"]
    chili = db_conn.execute("SELECT id FROM recipes WHERE name = 'Bean chili'").fetchone()["id"]
    fix = f'/recipe/{soup}/edit#total_weight'

    picker = client.get("/pantry").text.split('id="pantry-add-recipe"')[1].split("</form>")[0]
    assert "Lentil soup" in picker and "Bean chili" in picker
    resp = client.post("/pantry/recipes/add", data={"recipe_id": str(soup)}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/pantry#recipes-on-hand"
    # An in-place tick (Recipes list) warns, with the fix link.
    data = client.post(f"/recipe/{chili}/on-hand", data={"on_hand": "1"}, headers={"X-Numa-Ajax": "1"}).json()
    assert data == {"ok": True, "on_hand": True, "warning": "", "fix_url": ""}
    data = client.post(f"/recipe/{soup}/on-hand", data={"on_hand": "1"}, headers={"X-Numa-Ajax": "1"}).json()
    assert data["warning"] and data["fix_url"] == fix

    page = client.get("/pantry").text
    warn = page.split('id="recipes-no-weight"')[1].split("</div>")[0]
    assert "1 recipe in your pantry" in warn and fix in warn and "Bean chili" not in warn
    section = page.split('id="recipes-on-hand"')[1].split("</table>")[0]
    assert "1 cup = 250&nbsp;g" in section and "12.5 g" in section
    assert "pantry-add-recipe" not in page            # nothing left to add
    assert fix in client.get(f"/recipe/{soup}").text
    assert f'/recipe/{chili}/edit#total_weight' not in client.get(f"/recipe/{chili}").text
    assert fix in client.get("/recipes").text
    assert 'id="total_weight"' in client.get(f"/recipe/{soup}/edit").text


def test_food_lists_show_diaas_and_dcp_flagging_estimates(client: TestClient, db_conn) -> None:
    """Food Cache, My Pantry and Archived show DIAAS and DCP per 100 g:
    worked out from the food's own amino acids (plain), else an estimate
    flagged ★ (your saved DIAAS) or est. (reference table), with a note."""
    from tests.conftest import SAMPLE_NUTRIENTS
    db_conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) "
                    "VALUES (910001, 'Chicken test breast', 'Foundation', ?, '[]')", (json.dumps(SAMPLE_NUTRIENTS),))
    _insert_food(db_conn, 910002, "Lentils test boiled", with_aa=False)
    _insert_food(db_conn, 910003, "Mystery test bar", with_aa=False)
    db_conn.execute("INSERT INTO pantry (food_name, fdc_id) VALUES ('Lentils test boiled', 910002)")
    _db.upsert_food_annotation(db_conn, 910003, diaas_estimate=0.6)
    db_conn.commit()

    def cells(page, fid):
        row = page.split(f'/food/{fid}"')[1].split("</tr>")[0]
        return row
    page = client.get("/food/cache", params={"q": "test"}).text
    assert 'id="protein-columns-note"' in page and "DCP<br><small>per 100 g" in page
    chicken = cells(page, 910001)
    assert "own amino acid data" in chicken and "est." not in chicken and "&#9733;" not in chicken
    lentils = cells(page, 910002)
    assert '0.75&thinsp;<small><a href="#protein-columns-note" class="text-reset">est.</a></small>' in lentils and "6.8&nbsp;g" in lentils   # 9.0 g × 0.75
    bar = cells(page, 910003)
    assert '0.60&thinsp;<small><a href="#protein-columns-note" class="text-reset">&#9733;</a></small>' in bar and "5.4&nbsp;g" in bar      # 9.0 g × 0.6
    # DCP sort: most usable protein first.
    page = client.get("/food/cache", params={"q": "test", "sort": "dcp"}).text
    assert page.index("Chicken test breast") < page.index("Lentils test boiled") < page.index("Mystery test bar")
    # My Pantry uses the same cells.
    pantry = client.get("/pantry").text
    assert 'id="protein-columns-note"' in pantry and '>est.</a></small>' in pantry


def test_pantry_search_offers_recipes_but_not_when_linking(client: TestClient, db_conn) -> None:
    """My Pantry's search finds recipes, each with Add to pantry (or Remove
    once in it); linking a name-only entry to a food still finds foods only."""
    db_conn.execute("INSERT INTO recipes (name, servings) VALUES ('Whole wheat loaf', 1)")
    db_conn.execute("INSERT INTO pantry (food_name) VALUES ('Mystery flour')")
    db_conn.commit()
    rid = db_conn.execute("SELECT id FROM recipes WHERE name = 'Whole wheat loaf'").fetchone()["id"]
    link_id = db_conn.execute("SELECT id FROM pantry WHERE food_name = 'Mystery flour'").fetchone()["id"]

    page = client.get("/pantry", params={"search": "whole wheat loaf", "source": "recipe"}).text
    row = page.split(f'data-row-key="recipe:{rid}"')[1].split("</tr>")[0]
    assert f'action="/recipe/{rid}/on-hand"' in row and "Add to pantry" in row
    assert 'name="recipe_id"' in row  # its Compare box

    client.post(f"/recipe/{rid}/on-hand", data={"on_hand": "1"})
    page = client.get("/pantry", params={"search": "whole wheat loaf", "source": "recipe"}).text
    assert "Remove from pantry" in page.split(f'data-row-key="recipe:{rid}"')[1].split("</tr>")[0]

    page = client.get("/pantry", params={"search": "whole wheat loaf", "source": "recipe",
                                         "link_id": link_id}).text
    assert f'data-row-key="recipe:{rid}"' not in page


def test_complement_pools_split_recipes_by_pantry(client: TestClient, db_conn) -> None:
    """Complement suggestions count a recipe as on hand only when it's in the
    pantry; other recipes are offered as things you could make, and an
    archived recipe isn't offered at all."""
    import web.backend as _backend
    nuts = json.dumps(dict(SAMPLE_NUTRIENTS))
    for name, on_hand, archived in (("Made loaf", 1, 0), ("Unmade loaf", 0, 0), ("Old loaf", 1, 1)):
        db_conn.execute("INSERT INTO recipes (name, servings, nutrients_json, on_hand, archived)"
                        " VALUES (?, 1, ?, ?, ?)", (name, nuts, on_hand, archived))
    db_conn.commit()
    have, others = _backend._web_complement_pools()
    assert "Made loaf" in [c["name"] for c in have]
    assert [c["name"] for c in others] == ["Unmade loaf"]
    assert "Old loaf" not in [c["name"] for c in have + others]


def _no_calorie_food(db_conn, fdc_id: int = -987001, name: str = "Mystery flour test") -> int:
    db_conn.execute("INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json, user_drafted) "
                    "VALUES (?, ?, 'Custom', ?, '[]', 1)", (fdc_id, name, json.dumps({"protein_g": 10.0})))
    db_conn.commit()
    return fdc_id


def test_db_check_lists_problems_new_since_last_check(client: TestClient, db_conn) -> None:
    """Foods → 9 opens with a box naming the problems that weren't there at
    the last check; it survives a reload, marks a fixed one fixed, and goes
    on Done with these. The Home page's link opens the page at it."""
    import web.backend as backend
    backend._save_prefs_file({"data_check_seen": [], "data_check_last_seen": "2026-11-19"})
    fid = _no_calorie_food(db_conn)
    home = client.get("/").text
    assert 'href="/food/cache/db-check#new-problems">Review them</a>' in home
    page = client.get("/food/cache/db-check").text
    box = page.split('id="new-problems"', 1)[1].split("Done with these", 1)[0]
    assert "New since your last check (2026-11-19)" in box
    assert f'<a href="/food/{fid}">Mystery flour test</a>' in box
    assert "No calorie value" in box and '>Food data problems</a>' in box
    assert f'href="/food/{fid}#food-problems"' in box
    assert "No data for:" in box
    # Several problems, one food: the heading says both, and why.
    assert " in 1 food" in box and "more than one problem" in box
    # Used nowhere: says so, with a Delete that comes back to the box.
    assert "not used" in box and f'name="fdc_id" value="{fid}"' in box
    assert 'name="return_to" value="/food/cache/db-check"' in box
    again = client.get("/food/cache/db-check").text
    assert 'id="new-problems"' in again and "fixed &check;" not in again
    resp = client.post("/food/cache/delete", data={"fdc_id": fid, "return_to": "/food/cache/db-check"},
                       follow_redirects=False)
    assert resp.headers["location"] == "/food/cache/db-check#new-problems"
    fixed = client.get("/food/cache/db-check").text.split('id="new-problems"', 1)[1]
    assert "<s>No calorie value" in fixed and "fixed &check;" in fixed
    fixed_box = fixed.split("Done with these", 1)[0]
    assert ">deleted<" in fixed_box and f'name="fdc_id" value="{fid}"' not in fixed_box
    client.post("/food/cache/db-check/new-done")
    assert 'id="new-problems"' not in client.get("/food/cache/db-check").text


def test_db_check_new_problems_remove_fixed_keeps_the_rest(client: TestClient, db_conn) -> None:
    """Remove fixed, beside Done with these, shown only while a row is marked
    fixed, takes just those rows out of the box (a deleted food's included:
    its problems are fixed); once none are left, the box goes as Done with
    these would clear it."""
    import web.backend as backend
    backend._save_prefs_file({"data_check_seen": [], "data_check_last_seen": "2026-11-19"})
    gone = _no_calorie_food(db_conn)
    kept = _no_calorie_food(db_conn, -987002, "Mystery meal test")
    box = client.get("/food/cache/db-check").text.split('id="new-problems"', 1)[1].split("</div>", 1)[0]
    assert "Remove fixed" not in box
    client.post("/food/cache/delete", data={"fdc_id": gone, "return_to": "/food/cache/db-check"})
    box = client.get("/food/cache/db-check").text.split('id="new-problems"', 1)[1]
    box = box.split('action="/food/cache/db-check/new-remove-fixed"', 1)[1]
    assert "Remove fixed (2)" in box  # its calories row and its no-data row
    resp = client.post("/food/cache/db-check/new-remove-fixed", follow_redirects=False)
    assert resp.headers["location"] == "/food/cache/db-check#new-problems"
    box = client.get("/food/cache/db-check").text.split('id="new-problems"', 1)[1].split("Done with these", 1)[0]
    assert "Mystery meal test" in box and "Mystery flour test" not in box
    assert "fixed &check;" not in box and "New since your last check (2026-11-19)" in box
    client.post("/food/cache/delete", data={"fdc_id": kept, "return_to": "/food/cache/db-check"})
    resp = client.post("/food/cache/db-check/new-remove-fixed", follow_redirects=False)
    assert resp.headers["location"] == "/food/cache/db-check"
    assert 'id="new-problems"' not in client.get("/food/cache/db-check").text
    assert backend._load_prefs_file().get("data_check_new_since") is None


def test_db_check_first_visit_has_no_new_problems_box(client: TestClient, db_conn) -> None:
    """With no earlier check, every problem would be "new", so the box isn't
    shown: the lists themselves are the review."""
    _no_calorie_food(db_conn)
    assert 'id="new-problems"' not in client.get("/food/cache/db-check").text


def test_recipe_edit_fills_blank_total_weight_with_ingredient_sum(client: TestClient, cached_food, db_conn) -> None:
    """With every ingredient's weight known and no stated total weight, Edit
    Recipe fills Total yield weight with their sum; saved unchanged it stays
    unstored (so it follows the ingredients), while a changed figure is kept."""
    rid = _make_recipe(client, "Sum Stew", 2, cached_food["fdcId"], cached_food["name"], "300 g")
    page = client.get(f"/recipe/{rid}/edit").text
    assert 'id="total_weight"\n                     value="300.0"' in page
    assert 'name="total_weight_default" value="300.0"' in page
    form = {"name": "Sum Stew", "servings": 2, "total_weight_unit": "g", "total_weight_default": "300.0"}
    client.post(f"/recipe/{rid}/edit", data={**form, "total_weight": "300.0"})
    assert db_conn.execute("SELECT total_weight FROM recipes WHERE id = ?", (rid,)).fetchone()[0] is None
    client.post(f"/recipe/{rid}/edit", data={**form, "total_weight": "250"})
    assert db_conn.execute("SELECT total_weight FROM recipes WHERE id = ?", (rid,)).fetchone()[0] == 250
    page = client.get(f"/recipe/{rid}/edit").text
    assert 'value="250.0"' in page and 'name="total_weight_default"' not in page


def test_recipe_edit_links_servings_and_yield_effects(client: TestClient, cached_food) -> None:
    """Under Number of servings and Total yield weight, Edit Recipe links to
    the manual section on what changing them affects."""
    rid = _make_recipe(client, "Link Stew", 2, cached_food["fdcId"], cached_food["name"], "300 g")
    page = client.get(f"/recipe/{rid}/edit").text
    assert "servings-yield-effects" in page
    assert "Learn more about what changes in these two fields affect" in page


def _set_recipe_weight(client: TestClient, rid: int, name: str, servings: float, grams: float) -> None:
    client.post(f"/recipe/{rid}/edit", data={"name": name, "servings": servings,
                                             "total_weight": str(grams), "total_weight_unit": "g"})


def test_yield_weight_change_flags_meals_and_keep_grams_settles_them(client: TestClient, cached_food,
                                                                       db_conn) -> None:
    """A meal logged a recipe by weight; halving the recipe's total yield
    weight flags it on the recipe's pages, its review page and Daily Summary
    (whose ⚠ marks the day); Keep the grams doubles its servings and clears
    every flag."""
    import db as _db
    fdc = cached_food["fdcId"]
    rid = _make_recipe(client, "Muffin Test", 4, fdc, cached_food["name"], "400 g")
    _set_recipe_weight(client, rid, "Muffin Test", 4, 400)            # 100 g a serving
    meal_id = _db.meal_create(db_conn, "Breakfast", "2026-11-20")
    db_conn.commit()
    client.post(f"/meal/{meal_id}/add-recipe", data={"recipe_id": rid, "amount": "200 g"})
    item = _db.meal_get_items(db_conn, meal_id)[0]
    assert (item["amount"], item["serving_grams"]) == (2.0, 100.0)
    _set_recipe_weight(client, rid, "Muffin Test", 4, 200)            # cooked: 50 g a serving
    assert "Review them" in client.get(f"/recipe/{rid}").text.split('id="serving-weight-notice"', 1)[1]
    assert 'id="serving-weight-notice"' in client.get(f"/recipe/{rid}/edit").text
    review = client.get(f"/recipe/{rid}/serving-weight").text
    assert f'name="choice_meal_{item["id"]}" value="keep"' in review and "100&thinsp;g &rarr; 50&thinsp;g" in review
    summary = client.get("/summary").text
    assert 'id="serving-weight-meals"' in summary and 'href="#serving-weight-meals"' in summary
    assert f'href="/recipe/{rid}/serving-weight"' in summary
    resp = client.post(f"/recipe/{rid}/serving-weight", data={f"choice_meal_{item['id']}": "keep"},
                       follow_redirects=False)
    assert resp.headers["location"] == f"/recipe/{rid}/serving-weight?applied=1"
    item = _db.meal_get_items(db_conn, meal_id)[0]
    assert (item["amount"], item["unit"], item["serving_grams"]) == (4.0, "4 servings", 50.0)
    assert 'id="serving-weight-notice"' not in client.get(f"/recipe/{rid}").text
    assert 'id="serving-weight-meals"' not in client.get("/summary").text


def test_keep_servings_and_untouched_rows(client: TestClient, cached_food, db_conn) -> None:
    """Keep the servings leaves the amount and records the new weight; a row
    with no choice is left as it is and stays flagged. A meal item logged
    before weights were recorded still gets flagged: the save records the
    old weight first."""
    import db as _db
    fdc = cached_food["fdcId"]
    rid = _make_recipe(client, "Stew Test", 2, fdc, cached_food["name"], "400 g")
    _set_recipe_weight(client, rid, "Stew Test", 2, 400)              # 200 g a serving
    meal_a = _db.meal_create(db_conn, "Lunch", "2026-11-20")
    meal_b = _db.meal_create(db_conn, "Dinner", "2026-11-21")
    a = _db.meal_add_recipe(db_conn, meal_a, rid, "Stew Test", 1.0, unit="1 serving")   # no weight recorded
    b = _db.meal_add_recipe(db_conn, meal_b, rid, "Stew Test", 1.0, unit="1 serving")
    db_conn.commit()
    _set_recipe_weight(client, rid, "Stew Test", 2, 300)              # 150 g a serving
    client.post(f"/recipe/{rid}/serving-weight", data={f"choice_meal_{a}": "accept"})
    items = {i["id"]: i for i in _db.meal_get_items(db_conn, meal_a) + _db.meal_get_items(db_conn, meal_b)}
    assert (items[a]["amount"], items[a]["serving_grams"]) == (1.0, 150.0)
    assert (items[b]["amount"], items[b]["serving_grams"]) == (1.0, 200.0)
    assert f'name="choice_meal_{b}"' in client.get(f"/recipe/{rid}/serving-weight").text


def test_sub_recipe_ingredient_flagged_and_settled(client: TestClient, cached_food, db_conn) -> None:
    """A recipe used as an ingredient records its serving weight; when that
    changes, the review page lists the containing recipe, and Keep the grams
    rescales the ingredient's servings."""
    import db as _db
    fdc = cached_food["fdcId"]
    sub = _make_recipe(client, "Sauce Test", 4, fdc, cached_food["name"], "400 g")
    _set_recipe_weight(client, sub, "Sauce Test", 4, 400)             # 100 g a serving
    outer = _make_recipe(client, "Bowl Test", 1, fdc, cached_food["name"], "100 g")
    client.post(f"/recipe/{outer}/ingredient/add-recipe", data={"ref_recipe_id": sub, "amount": "1 serving"})
    ing = next(i for i in _db.recipe_get_ingredients(db_conn, outer) if i["ref_recipe_id"] == sub)
    assert ing["serving_grams"] == 100.0
    _set_recipe_weight(client, sub, "Sauce Test", 4, 200)             # 50 g a serving
    review = client.get(f"/recipe/{sub}/serving-weight").text
    assert f'name="choice_recipe_{ing["id"]}"' in review and "Bowl Test" in review
    client.post(f"/recipe/{sub}/serving-weight", data={f"choice_recipe_{ing['id']}": "keep"})
    ing = next(i for i in _db.recipe_get_ingredients(db_conn, outer) if i["ref_recipe_id"] == sub)
    assert (ing["amount"], ing["serving_grams"]) == (2.0, 50.0)


def test_every_page_footer_names_its_template_and_address(client) -> None:
    # 2026-12-01: pages with no clear title couldn't be named when asking
    # about one; the footer's Page ID names it exactly.
    html = client.get("/settings?x=1").text
    assert 'id="page-id"' in html and "settings.html · /settings?x=1" in html
    # 2026-12-04: with a button to copy it.
    assert 'id="page-id-copy"' in html


def test_problem_report_lists_the_page_its_foods_and_settings(client, db_conn) -> None:
    """The footer's problem report (2026-12-01): version, page, every food
    and recipe the page shows (found by their codes' data attributes), and
    settings — for pasting into an email."""
    _db.cache_food(db_conn, fdc_id=-779, name="Report food", data_type="User Drafted", brand=None,
                   serving_size=None, serving_unit=None, nutrients={"protein_g": 1.0}, portions=[])
    db_conn.commit()
    page = client.get("/compare", params={"items": "f-779"}).text
    assert 'data-report-food="-779"' in page and "Create a problem report" in page
    assert "tomcloydmsma@gmail.com" in page
    report = client.post("/problem-report", data={"page_id": "compare.html · /compare", "food": ["-779", "-779"]}).json()["report"]
    from version import VERSION
    assert f"NuMa: {VERSION}" in report and "Page: compare.html · /compare" in report
    assert report.count("Report food") == 1 and "Foods on the page (1):" in report
    assert "Recipes on the page: none" in report and "Settings:" in report
    # Also saved, with its foods' share file, for reading without pasting.
    folder = backend._problem_reports_dir()
    [saved] = folder.glob("*.txt")
    assert "Report food" in saved.read_text() and (folder / f"{saved.stem}-foods.csv").exists()


def test_problem_share_file_is_named_for_the_report(client, db_conn) -> None:
    _db.cache_food(db_conn, fdc_id=-780, name="Share food", data_type="User Drafted", brand=None,
                   serving_size=None, serving_unit=None, nutrients={"protein_g": 1.0}, portions=[])
    db_conn.commit()
    r = client.post("/share/export.csv", data={"food": "-780", "purpose": "problem"})
    assert r.status_code == 200 and "numa_problem_foods_" in r.headers["content-disposition"]
    assert "Share food" in r.text

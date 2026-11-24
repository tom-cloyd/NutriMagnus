"""
Tests for numa_app/services/whatif.py — non-destructive what-if analysis
across a set of meals (remove / add / replace / scale, at every depth).
"""
import hashlib
import json

import pytest

import db as _db
from numa_app.services import whatif as _wi
from numa_app.services.whatif import Edit

GROUPS = [
    ("Macronutrients", ["calories", "protein_g"]),
    ("Minerals", ["iron_mg", "iodine_mcg"]),
]

OATS, MILK, LENTILS, KELP = 1, 2, 3, 4


@pytest.fixture()
def data(db_conn):
    """Oats/almond milk/lentils/kelp cached. 'Oat base' (2 servings: 200 g
    oats + 500 g milk, complete weight) inside 'Bowl' (1 serving: 50 g oats +
    1 serving Oat base). Day 1: Bowl x1 and 100 g oats. Day 2: 200 g milk.
    Day 1 therefore holds 250 g oats and 250 g milk; day 2 holds 200 g milk."""
    foods = {
        OATS:    ("Oats", {"calories": 389.0, "protein_g": 13.0, "iron_mg": 4.0, "iodine_mcg": 0.0}),
        MILK:    ("Almond milk", {"calories": 15.0, "protein_g": 0.4, "iron_mg": 0.3, "iodine_mcg": 0.0}),
        LENTILS: ("Lentils", {"calories": 116.0, "protein_g": 9.0, "iron_mg": 3.3}),
        KELP:    ("Kelp", {"calories": 43.0, "iodine_mcg": 1000.0, "polyphenols_mg": 50.0}),
    }
    for fdc_id, (name, nuts) in foods.items():
        db_conn.execute(
            "INSERT INTO foods (fdc_id, name, data_type, nutrients_json, portions_json) VALUES (?,?,?,?,?)",
            (fdc_id, name, "SR Legacy", json.dumps(nuts), "[]"),
        )
    sub = _db.recipe_create(db_conn, name="Oat base", description="", servings=2, instructions="",
                            total_weight=700.0, total_weight_unit="g")
    _db.recipe_add_ingredient(db_conn, sub, OATS, "Oats", 200.0, "g")
    _db.recipe_add_ingredient(db_conn, sub, MILK, "Almond milk", 500.0, "g")
    bowl = _db.recipe_create(db_conn, name="Bowl", description="", servings=1, instructions="",
                             total_weight=400.0, total_weight_unit="g")
    _db.recipe_add_ingredient(db_conn, bowl, OATS, "Oats", 50.0, "g")
    _db.recipe_add_ingredient(db_conn, bowl, 0, "Oat base", 1.0, "serving", ref_recipe_id=sub)
    soup = _db.recipe_create(db_conn, name="Lentil soup", description="", servings=2, instructions="",
                             total_weight=300.0, total_weight_unit="g")
    _db.recipe_add_ingredient(db_conn, soup, LENTILS, "Lentils", 300.0, "g")
    m1 = _db.meal_create(db_conn, "Breakfast", "2026-01-01")
    _db.meal_add_recipe(db_conn, m1, bowl, "Bowl", 1.0)
    m2 = _db.meal_create(db_conn, "Snack", "2026-01-01")
    _db.meal_add_food(db_conn, m2, OATS, "Oats", 100.0, "g")
    m3 = _db.meal_create(db_conn, "Drink", "2026-01-02")
    _db.meal_add_food(db_conn, m3, MILK, "Almond milk", 200.0, "g")
    db_conn.commit()
    meals = [dict(r) for r in db_conn.execute("SELECT * FROM meals ORDER BY id")]
    return {"sub": sub, "bowl": bowl, "soup": soup, "meals": meals, "m1": m1, "m2": m2, "m3": m3}


def run(data, edits):
    with _db.get_db() as conn:
        return _wi.evaluate_meals(conn, data["meals"], edits, groups=GROUPS)


def row(result, key):
    for sec in result["sections"]:
        for r in sec["rows"]:
            if r["key"] == key:
                return r
    return None


class TestNoEdits:
    def test_before_equals_after(self, data):
        res = run(data, [])
        for sec in res["sections"]:
            for r in sec["rows"]:
                assert r["after"] == pytest.approx(r["before"])
                assert not r["changed"]

    def test_daily_average_is_over_logged_days(self, data):
        # Day 1: 250 g oats + 250 g milk; day 2: 200 g milk.
        protein = row(run(data, []), "protein_g")
        day1 = 250 * 0.13 + 250 * 0.004
        day2 = 200 * 0.004
        assert protein["before"] == pytest.approx((day1 + day2) / 2)

    def test_meal_nutrients_matches_meal_page_totals(self, data):
        from web.backend import _meal_expand_for_diaas
        with _db.get_db() as conn:
            for m in data["meals"]:
                _, page_totals, _ = _meal_expand_for_diaas(m["id"], conn)
                mine = _wi.meal_nutrients(m["id"], conn)
                assert mine.keys() == page_totals.keys()
                for k in mine:
                    assert mine[k] == pytest.approx(page_totals[k])


class TestOperations:
    def test_remove_reaches_every_depth(self, data):
        res = run(data, [Edit("remove", ("food", OATS))])
        protein = row(res, "protein_g")
        day1 = 250 * 0.004       # only the milk left
        day2 = 200 * 0.004
        assert protein["after"] == pytest.approx((day1 + day2) / 2)
        assert res["edits"][0]["meals"] == 2 and res["edits"][0]["days"] == 1

    def test_replace_same_weight(self, data):
        res = run(data, [Edit("replace", ("food", OATS), ("food", LENTILS))])
        protein = row(res, "protein_g")
        day1 = 250 * 0.09 + 250 * 0.004
        assert protein["after"] == pytest.approx((day1 + 200 * 0.004) / 2)

    def test_replace_with_a_multiple_of_the_old_weight(self, data):
        res = run(data, [Edit("replace", ("food", OATS), ("food", LENTILS), amount=1.1, basis="factor")])
        protein = row(res, "protein_g")
        day1 = 250 * 1.1 * 0.09 + 250 * 0.004
        assert protein["after"] == pytest.approx((day1 + 200 * 0.004) / 2)

    def test_replace_stated_amount_at_each_place(self, data):
        # Three places hold oats on day 1: the snack, Bowl, and Oat base.
        res = run(data, [Edit("replace", ("food", OATS), ("food", LENTILS),
                              amount=10.0, unit="g", basis="stated")])
        protein = row(res, "protein_g")
        # Bowl and snack: 10 g each; inside half a batch of Oat base: 10 g * 0.5.
        day1 = (10 + 10 + 5) * 0.09 + 250 * 0.004
        assert protein["after"] == pytest.approx((day1 + 200 * 0.004) / 2)

    def test_replace_recipe_by_servings(self, data):
        res = run(data, [Edit("replace", ("recipe", data["bowl"]), ("recipe", data["sub"]), basis="servings")])
        # Day 1: snack oats 100 g + one serving of Oat base (100 g oats, 250 g milk).
        protein = row(res, "protein_g")
        day1 = 200 * 0.13 + 250 * 0.004
        assert protein["after"] == pytest.approx((day1 + 200 * 0.004) / 2)

    def test_replace_food_with_recipe_by_weight(self, data):
        # Every gram of milk becomes a gram of Lentil soup (all lentils).
        res = run(data, [Edit("replace", ("food", MILK), ("recipe", data["soup"]))])
        iron = row(res, "iron_mg")
        day1 = 250 * 0.04 + 250 * 0.033
        day2 = 200 * 0.033
        assert iron["after"] == pytest.approx((day1 + day2) / 2)

    def test_replacement_recipe_containing_target_is_refused(self, data):
        with pytest.raises(_wi.WhatIfError, match="round in circles"):
            run(data, [Edit("replace", ("food", MILK), ("recipe", data["sub"]))])

    def test_scale(self, data):
        res = run(data, [Edit("scale", ("food", OATS), amount=0.5)])
        protein = row(res, "protein_g")
        day1 = 125 * 0.13 + 250 * 0.004
        assert protein["after"] == pytest.approx((day1 + 200 * 0.004) / 2)

    def test_add_lands_once_on_each_logged_day_only(self, data):
        res = run(data, [Edit("add", ("food", KELP), amount=2.0)])
        iodine = row(res, "iodine_mcg")
        # 20 mcg on each of the 2 logged days, nothing for unlogged days.
        assert iodine["after"] - iodine["before"] == pytest.approx(20.0)
        assert res["edits"][0]["days"] == 2

    def test_add_recipe_by_servings(self, data):
        res = run(data, [Edit("add", ("recipe", data["sub"]), amount=1.0, unit="servings")])
        protein = row(res, "protein_g")
        assert protein["delta"] == pytest.approx(100 * 0.13 + 250 * 0.004)

    def test_remove_plus_add_is_a_substitution_on_every_day(self, data):
        res = run(data, [Edit("remove", ("food", MILK)), Edit("add", ("food", LENTILS), amount=100.0)])
        iron = row(res, "iron_mg")
        day1 = 250 * 0.04 + 100 * 0.033
        day2 = 100 * 0.033
        assert iron["after"] == pytest.approx((day1 + day2) / 2)

    def test_edit_that_matches_nothing_is_reported(self, data):
        res = run(data, [Edit("remove", ("food", KELP))])
        assert res["edits"][0]["meals"] == 0


class TestSummary:
    def test_summary_has_dcp_and_sugars(self, data):
        keys = [c["key"] for c in run(data, [])["summary"]]
        assert keys == ["calories", "protein_g", "dcp", "carbs_g", "sugar_g", "fat_g", "fiber_g", "gl"]

    def test_dcp_matches_daily_summary_and_drops_with_removal(self, data, db_conn):
        import web.backend as wb
        from tests.conftest import SAMPLE_NUTRIENTS
        aa = {k: v for k, v in SAMPLE_NUTRIENTS.items() if k.startswith("aa_")}
        nuts = json.loads(db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = ?", (OATS,)).fetchone()[0])
        db_conn.execute("UPDATE foods SET nutrients_json = ? WHERE fdc_id = ?", (json.dumps({**nuts, **aa}), OATS))
        db_conn.commit()
        before = {c["key"]: c for c in run(data, [])["summary"]}["dcp"]
        page = []
        for d in ("2026-01-01", "2026-01-02"):
            res = wb._build_diaas_display(wb._day_analysis(d)[2])
            if res:
                page.append(res["dcp_g"])
        assert before["days"] == len(page)
        assert before["before"] == pytest.approx(sum(page) / len(page), abs=0.1)
        after = {c["key"]: c for c in run(data, [Edit("remove", ("food", OATS))])["summary"]}["dcp"]
        assert after["after"] < after["before"]


def _with_carbs_and_gi(db_conn):
    """Oats 66 g carbs (GI 55), lentils 20 g carbs (no GI), milk none."""
    for fid, carbs in ((OATS, 66.0), (LENTILS, 20.0)):
        nuts = json.loads(db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = ?", (fid,)).fetchone()[0])
        db_conn.execute("UPDATE foods SET nutrients_json = ? WHERE fdc_id = ?",
                        (json.dumps({**nuts, "carbs_g": carbs}), fid))
    _db.set_food_annotation(db_conn, OATS, gi_estimate=55.0, gi_no_prompt=False, diaas_estimate=None,
                            diaas_no_prompt=False, prep_context=None)
    db_conn.commit()


class TestGlycemicLoad:
    def test_gl_before_and_after_reaches_every_depth(self, data, db_conn):
        _with_carbs_and_gi(db_conn)
        res = run(data, [Edit("scale", ("food", OATS), amount=0.5)])
        gl = next(c for c in res["summary"] if c["key"] == "gl")
        # Day 1: 250 g oats -> 165 g carbs x 55 / 100 = 90.75; day 2 has no carbs.
        assert gl["before"] == pytest.approx(90.75, abs=0.1)
        assert gl["after"] == pytest.approx(90.75 / 2, abs=0.1)
        assert (gl["days"], gl["of_days"]) == (1, 2)
        assert gl["band_before"] == "Moderate" and gl["band_after"] == "Low"
        assert gl["coverage_before"] == 100 and gl["gaps_after"] == []

    def test_days_over_daily_gl_target_before_and_after(self, data, db_conn):
        import profile as _profile
        _with_carbs_and_gi(db_conn)
        p = _profile.load_profile()
        p.gl_day_target = 60.0
        _profile.save_profile(p)
        gl = next(c for c in run(data, [Edit("scale", ("food", OATS), amount=0.5)])["summary"] if c["key"] == "gl")
        # Day 1: 90.75 -> 45.4, against 60; day 2 has no carbohydrate.
        assert gl["target_days"] == 2
        assert (gl["days_over_target_before"], gl["days_over_target_after"]) == (1, 0)

    def test_swap_to_a_food_with_no_gi_reports_coverage_drop(self, data, db_conn):
        _with_carbs_and_gi(db_conn)
        res = run(data, [Edit("replace", ("food", OATS), ("food", LENTILS))])
        gl = next(c for c in res["summary"] if c["key"] == "gl")
        assert gl["coverage_before"] == 100 and gl["coverage_after"] == 0
        assert [g["name"] for g in gl["gaps_after"]] == ["Lentils"]
        assert gl["complete_after"] is False

    def test_recipe_gl_row_ends_the_carbs_section(self, data, db_conn):
        _with_carbs_and_gi(db_conn)
        with _db.get_db() as conn:
            rows = [dict(r) for r in _db.recipe_list(conn) if r["id"] == data["bowl"]]
            res = _wi.evaluate_recipes(conn, rows, [Edit("scale", ("food", OATS), amount=0.5)],
                                       groups=[("Macronutrients", ["carbs_g"])])
        macros = next(sec for sec in res["sections"] if sec["name"] == "Macronutrients")
        assert [r["key"] for r in macros["rows"]] == ["carbs_g", "gl"]
        c = cell(res, "gl", data["bowl"])
        # Bowl serving: 150 g oats -> 99 g carbs x 55 / 100 = 54.45.
        assert c["before"] == pytest.approx(54.4, abs=0.1)
        assert c["after"] == pytest.approx(27.2, abs=0.1)
        assert c["band_before"] == "High"


class TestWhichDays:
    def test_touched_averages_only_days_the_item_was_eaten(self, data):
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, data["meals"], [Edit("remove", ("food", OATS))],
                                     groups=GROUPS, days="touched")
        # Oats only on day 1, so day 2 drops out of the average.
        assert res["dates"] == ["2026-01-01"] and res["all_days"] == 2 and res["touched_days"] == 1
        assert row(res, "protein_g")["before"] == pytest.approx(250 * 0.13 + 250 * 0.004)
        assert res["meals"] == 2

    def test_all_is_the_default_and_reports_touched_count(self, data):
        res = run(data, [Edit("remove", ("food", OATS))])
        assert res["days_mode"] == "all" and len(res["dates"]) == 2 and res["touched_days"] == 1

    def test_add_only_scenario_falls_back_to_all_days(self, data):
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, data["meals"], [Edit("add", ("food", KELP), amount=1.0)],
                                     groups=GROUPS, days="touched")
        assert res["days_mode"] == "all" and len(res["dates"]) == 2 and res["touched_days"] is None


class TestDataQuality:
    def test_missing_value_on_added_food_is_flagged_not_silent(self, data):
        res = run(data, [Edit("add", ("food", LENTILS), amount=100.0)])
        assert row(res, "iodine_mcg")["unknown"] == ["Lentils"]
        assert row(res, "iron_mg")["unknown"] == []

    def test_unapplied_replacement_is_not_flagged(self, data):
        res = run(data, [Edit("replace", ("food", KELP), ("food", LENTILS))])
        assert row(res, "iodine_mcg")["unknown"] == []

    def test_new_nutrient_key_shows_under_other(self, data):
        res = run(data, [Edit("add", ("food", KELP), amount=2.0)])
        other = [s for s in res["sections"] if s["name"] == "Other"]
        assert other and other[0]["rows"][0]["key"] == "polyphenols_mg"

    def test_targets_and_days_unmet(self, data):
        res = run(data, [])
        iron = row(res, "iron_mg")
        assert iron["target"] and iron["days_unmet_before"] is not None
        res2 = run(data, [Edit("add", ("food", LENTILS), amount=1000.0)])
        iron2 = row(res2, "iron_mg")
        assert iron2["days_unmet_after"] < iron2["days_unmet_before"] or iron2["days_unmet_before"] == 0
        assert iron2["status_after"] == "met"


class TestValidation:
    def test_replacement_containing_target_is_refused(self, data):
        with pytest.raises(_wi.WhatIfError, match="round in circles"):
            run(data, [Edit("replace", ("food", OATS), ("recipe", data["bowl"]))])

    def test_same_servings_needs_two_recipes(self, data):
        with pytest.raises(_wi.WhatIfError, match="recipe for recipe"):
            run(data, [Edit("replace", ("food", OATS), ("food", LENTILS), basis="servings")])

    def test_food_cannot_be_added_in_servings(self, data):
        with pytest.raises(_wi.WhatIfError, match="not servings"):
            run(data, [Edit("add", ("food", KELP), amount=1.0, unit="servings")])

    def test_recipe_without_serving_weight_by_weight_is_refused(self, data, db_conn):
        bare = _db.recipe_create(db_conn, name="Bare", description="", servings=1, instructions="")
        db_conn.commit()
        with pytest.raises(_wi.WhatIfError, match="serving weight"):
            run(data, [Edit("replace", ("food", MILK), ("recipe", bare))])


def test_never_writes(data, db_path):
    digest = hashlib.sha256(db_path.read_bytes()).hexdigest()
    with _db.get_db() as conn:
        before_changes = conn.total_changes
        _wi.evaluate_meals(conn, data["meals"], [
            Edit("remove", ("food", OATS)),
            Edit("replace", ("food", MILK), ("recipe", data["soup"])),
            Edit("scale", ("recipe", data["bowl"]), amount=2.0),
            Edit("add", ("food", KELP), amount=2.0),
        ], groups=GROUPS)
        assert conn.total_changes == before_changes
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest


# ---------------------------------------------------------------------------
# Recipes
# ---------------------------------------------------------------------------

def run_recipes(data, edits, ids=None):
    with _db.get_db() as conn:
        rows = [dict(r) for r in _db.recipe_list(conn)]
        if ids is not None:
            rows = [r for r in rows if r["id"] in ids]
        return _wi.evaluate_recipes(conn, rows, edits, groups=GROUPS)


def cell(result, key, recipe_id):
    idx = [r["id"] for r in result["recipes"]].index(recipe_id)
    for sec in result["sections"]:
        for r in sec["rows"]:
            if r["key"] == key:
                return r["cells"][idx]
    return None


class TestRecipes:
    def test_remove_shows_only_reached_recipes_per_serving(self, data):
        res = run_recipes(data, [Edit("remove", ("food", OATS))])
        assert {r["id"] for r in res["recipes"]} == {data["sub"], data["bowl"]}
        bowl = cell(res, "protein_g", data["bowl"])
        # Bowl (1 serving): 50 g oats + half of Oat base (100 g oats, 250 g milk).
        assert bowl["before"] == pytest.approx(150 * 0.13 + 250 * 0.004)
        assert bowl["after"] == pytest.approx(250 * 0.004)
        sub = cell(res, "protein_g", data["sub"])   # per serving of a 2-serving batch
        assert sub["after"] == pytest.approx(250 * 0.004)
        assert res["edits"][0]["recipes"] == 2

    def test_average_percent_change_over_reached_recipes(self, data):
        res = run_recipes(data, [Edit("scale", ("food", OATS), amount=0.5)])
        protein = next(r for sec in res["sections"] for r in sec["rows"] if r["key"] == "protein_g")
        pcts = [c["delta_pct"] for c in protein["cells"]]
        assert protein["avg_n"] == 2 and res["changed_count"] == 2
        assert protein["avg_pct"] == pytest.approx(sum(pcts) / 2)

    def test_add_goes_into_the_batch(self, data):
        res = run_recipes(data, [Edit("add", ("food", KELP), amount=10.0)])
        assert len(res["recipes"]) == 3          # add only: every selected recipe
        assert cell(res, "iodine_mcg", data["sub"])["delta"] == pytest.approx(10 * 10 / 2)
        assert cell(res, "iodine_mcg", data["bowl"])["delta"] == pytest.approx(10 * 10)

    def test_replace_inside_recipe(self, data):
        res = run_recipes(data, [Edit("replace", ("food", MILK), ("food", LENTILS))], ids={data["sub"]})
        c = cell(res, "iron_mg", data["sub"])
        assert c["after"] == pytest.approx((200 * 0.04 + 500 * 0.033) / 2)

    def test_parents_that_would_change_are_listed(self, data):
        res = run_recipes(data, [Edit("remove", ("food", MILK))], ids={data["sub"]})
        assert [p["id"] for p in res["parents"]] == [data["bowl"]]

    def test_dcp_row_follows_protein(self, data, db_conn):
        from tests.conftest import SAMPLE_NUTRIENTS
        aa = {k: v for k, v in SAMPLE_NUTRIENTS.items() if k.startswith("aa_")}
        for fid in (OATS, MILK):
            nuts = json.loads(db_conn.execute("SELECT nutrients_json FROM foods WHERE fdc_id = ?", (fid,)).fetchone()[0])
            db_conn.execute("UPDATE foods SET nutrients_json = ? WHERE fdc_id = ?", (json.dumps({**nuts, **aa}), fid))
        db_conn.commit()
        res = run_recipes(data, [Edit("scale", ("food", OATS), amount=0.5)], ids={data["sub"]})
        keys = [r["key"] for sec in res["sections"] for r in sec["rows"]]
        assert keys[keys.index("protein_g") + 1] == "dcp"
        dcp = cell(res, "dcp", data["sub"])
        assert dcp["before"] and dcp["after"] < dcp["before"]

    def test_recipe_dcp_pure_matches_saved(self, data):
        from numa_app.services import recipe_dcp
        with _db.get_db() as conn:
            pure = recipe_dcp.recipe_dcp_per_serving(data["sub"], conn)
            saved = recipe_dcp.recompute_recipe_dcp(data["sub"], conn)
        assert pure[0] == saved

    def test_recipes_never_write(self, data, db_path):
        digest = hashlib.sha256(db_path.read_bytes()).hexdigest()
        with _db.get_db() as conn:
            changes = conn.total_changes
            _wi.evaluate_recipes(conn, [dict(r) for r in _db.recipe_list(conn)], [
                Edit("remove", ("food", OATS)), Edit("add", ("food", KELP), amount=5.0),
                Edit("replace", ("food", MILK), ("recipe", data["soup"]))], groups=GROUPS)
            assert conn.total_changes == changes
        assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest


# ---------------------------------------------------------------------------
# Phase 4: CSV, saved scenarios, apply for real
# ---------------------------------------------------------------------------

class TestRealSubstitutionCheck:
    def test_food_for_food_same_weight_is_allowed(self):
        assert _wi.real_substitution_problems([Edit("replace", ("food", OATS), ("food", LENTILS))]) == []

    def test_recipe_for_recipe_same_servings_is_allowed(self):
        assert _wi.real_substitution_problems(
            [Edit("replace", ("recipe", 1), ("recipe", 2), basis="servings")]) == []

    @pytest.mark.parametrize("page", ["meals", "recipes"])
    @pytest.mark.parametrize("edit", [
        Edit("remove", ("recipe", 1)),
        Edit("add", ("food", OATS), amount=10.0),
        Edit("scale", ("food", OATS), amount=0.5),
    ])
    def test_remove_add_and_scale_are_allowed(self, edit, page):
        assert _wi.real_substitution_problems([edit], page) == []

    def test_scale_to_zero_is_refused(self):
        assert "use Remove" in _wi.real_substitution_problems([Edit("scale", ("food", OATS), amount=0.0)])[0]

    def test_added_recipe_holding_a_changed_item_is_refused(self, data, db_conn):
        edits = [Edit("add", ("recipe", data["bowl"]), amount=1.0, unit="servings"),
                 Edit("remove", ("food", MILK))]
        assert _wi.real_substitution_problems(edits) == []        # no conn: not checked
        assert "contains Almond milk" in _wi.real_substitution_problems(edits, "meals", db_conn)[0]

    def test_removing_what_another_change_brings_in_is_refused(self):
        assert _wi.real_substitution_problems(
            [Edit("replace", ("food", OATS), ("food", MILK)), Edit("remove", ("food", MILK))])

    @pytest.mark.parametrize("edit", [
        Edit("replace", ("food", OATS), ("food", LENTILS), amount=1.2, basis="factor"),
        Edit("replace", ("food", OATS), ("food", LENTILS), amount=30.0, basis="stated"),
        Edit("replace", ("food", OATS), ("recipe", 1)),
    ])
    def test_anything_the_real_substitute_would_do_differently_is_refused(self, edit):
        assert _wi.real_substitution_problems([edit])

    def test_chains_and_duplicates_are_refused(self):
        chain = [Edit("replace", ("food", OATS), ("food", MILK)), Edit("replace", ("food", MILK), ("food", LENTILS))]
        twice = [Edit("replace", ("food", OATS), ("food", MILK)), Edit("replace", ("food", OATS), ("food", LENTILS))]
        assert _wi.real_substitution_problems(chain)
        assert _wi.real_substitution_problems(twice)
        assert _wi.real_substitution_problems([])


def test_meals_csv_has_every_row_and_the_changes(data):
    res = run(data, [Edit("remove", ("food", OATS))])
    text = _wi.meals_csv(res)
    assert "Change,Remove Oats,found in 2 meal(s) on 1 day(s)" in text
    assert "Iodine" in text          # unchanged rows are exported too
    assert text.count("\n") > 10


def test_recipes_csv_uncapped_lists_every_reached_recipe(data, db_conn):
    recipes = [dict(r) for r in db_conn.execute("SELECT * FROM recipes")]
    with _db.get_db() as conn:
        res = _wi.evaluate_recipes(conn, recipes, [Edit("replace", ("food", OATS), ("food", LENTILS))],
                                   groups=GROUPS, max_columns=None)
    text = _wi.recipes_csv(res)
    assert f"R{data['bowl']} Bowl: after" in text and f"R{data['sub']} Oat base: after" in text
    assert "Lentil soup" not in text


@pytest.fixture()
def web():
    from fastapi.testclient import TestClient
    from web import backend
    return TestClient(backend.app)


def _meals_query(op="replace", item=f"U{OATS}", with_=f"U{LENTILS}", basis="grams", amt=""):
    from urllib.parse import urlencode
    return urlencode({"mode": "range", "ranges_raw": "2026-01-01:2026-01-02", "e_op": op,
                      "e_item": item, "e_with": with_, "e_amt": amt, "e_basis": basis, "days": "all"})


def test_saved_scenario_round_trip(data, web, db_conn):
    q = _meals_query()
    web.post("/analysis/whatif/save", data={"page": "meals", "name": "Oats to lentils", "query": q + "&applied=3"},
             follow_redirects=False)
    row = db_conn.execute("SELECT * FROM saved_whatif_scenarios").fetchone()
    assert row["name"] == "Oats to lentils" and row["page"] == "meals" and "applied" not in row["query"]
    resp = web.get(f"/analysis/whatif/load/{row['id']}", follow_redirects=False)
    assert resp.headers["location"] == "/analysis/whatif?" + row["query"]
    assert "Oats to lentils" in web.get("/analysis/whatif?" + q).text
    assert "Oats to lentils" not in web.get("/analysis/whatif-recipes").text   # per page
    web.post("/analysis/whatif/saved/rename", data={"scenario_id": row["id"], "name": "Swap", "page": "meals"})
    assert db_conn.execute("SELECT name FROM saved_whatif_scenarios").fetchone()["name"] == "Swap"
    web.post("/analysis/whatif/saved/delete", data={"scenario_id": row["id"], "page": "meals"})
    assert db_conn.execute("SELECT COUNT(*) FROM saved_whatif_scenarios").fetchone()[0] == 0


def test_csv_routes(data, web):
    resp = web.get("/analysis/whatif/export.csv?" + _meals_query())
    assert resp.headers["content-type"].startswith("text/csv")
    assert "Replace Oats with Lentils (same weight)" in resp.text
    resp = web.get("/analysis/whatif-recipes/export.csv?" + _meals_query().replace("mode=range", "mode=all"))
    assert "Bowl: after" in resp.text


def test_apply_offered_only_for_a_matching_scenario(data, web):
    assert "Apply these changes for real" in web.get("/analysis/whatif?" + _meals_query()).text
    assert "Apply these changes for real" in web.get("/analysis/whatif?" + _meals_query(op="remove")).text
    text = web.get("/analysis/whatif?" + _meals_query(basis="factor", amt="1.2")).text
    assert "Apply these changes for real" not in text and "Apply for real isn't offered" in text
    text = web.get("/analysis/whatif?" + _meals_query() + "&applied=1").text
    assert "Apply these changes for real" not in text and "have just been applied" in text


def test_apply_meals_changes_direct_items_only(data, web, db_conn):
    from urllib.parse import urlencode
    q = _meals_query()
    page = web.get("/analysis/whatif/apply?" + urlencode({"page": "meals", "query": q})).text
    assert f"M{data['m2']}" in page and f"M{data['m1']}<" not in page
    assert "1 other meal(s) have it only inside a recipe" in page
    resp = web.post("/analysis/whatif/apply", data={"page": "meals", "query": q}, follow_redirects=False)
    assert "applied=1" in resp.headers["location"]
    item = db_conn.execute("SELECT * FROM meal_items WHERE meal_id=?", (data["m2"],)).fetchone()
    assert (item["fdc_id"], item["food_name"], item["amount"]) == (LENTILS, "Lentils", 100.0)
    # The oats inside the Bowl recipe are untouched.
    assert db_conn.execute("SELECT COUNT(*) FROM recipe_ingredients WHERE fdc_id=?", (OATS,)).fetchone()[0] == 2


def test_apply_meals_remove_deletes_direct_items_only(data, web, db_conn):
    from urllib.parse import urlencode
    q = _meals_query(op="remove")
    page = web.get("/analysis/whatif/apply?" + urlencode({"page": "meals", "query": q})).text
    assert f"M{data['m2']}" in page and "1 other meal(s) have it only inside a recipe" in page
    resp = web.post("/analysis/whatif/apply", data={"page": "meals", "query": q}, follow_redirects=False)
    assert "applied=1" in resp.headers["location"]
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id=?", (data["m2"],)).fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id=?", (data["m1"],)).fetchone()[0] == 1


def test_apply_meals_remove_recipe_logged_as_ingredients(data, web, db_conn):
    from urllib.parse import urlencode
    mid = _db.meal_create(db_conn, "Lunch", "2026-01-02")
    for fdc_id, name, grams in [(OATS, "Oats", 30.0), (OATS, "Oats", 50.0),
                                (OATS, "Oats", 100.0), (MILK, "Almond milk", 250.0)]:
        _db.meal_add_food(db_conn, mid, fdc_id, name, grams, f"{grams:g} g")
    db_conn.commit()
    q = urlencode({"mode": "ids", "meal_ids": str(mid), "e_op": "remove", "e_item": f"R{data['bowl']}",
                   "e_with": "", "e_amt": "", "e_basis": "grams", "days": "all"})
    page = web.get("/analysis/whatif/apply?" + urlencode({"page": "meals", "query": q})).text
    assert "logged as 3 individual ingredients, all deleted" in page
    resp = web.post("/analysis/whatif/apply", data={"page": "meals", "query": q}, follow_redirects=False)
    assert "applied=1" in resp.headers["location"]
    left = db_conn.execute("SELECT fdc_id, amount FROM meal_items WHERE meal_id=?", (mid,)).fetchall()
    assert [(r["fdc_id"], r["amount"]) for r in left] == [(OATS, 30.0)]
    assert db_conn.execute("SELECT COUNT(*) FROM stale_meals WHERE meal_id=?", (mid,)).fetchone()[0] == 1


def test_apply_recipes_changes_selected_recipes(data, web, db_conn):
    from urllib.parse import urlencode
    q = urlencode({"mode": "ids", "recipe_ids": str(data["sub"]), "e_op": "replace", "e_item": f"U{OATS}",
                   "e_with": f"U{LENTILS}", "e_amt": "", "e_basis": "grams"})
    page = web.get("/analysis/whatif/apply?" + urlencode({"page": "recipes", "query": q})).text
    assert f"R{data['sub']}" in page
    web.post("/analysis/whatif/apply", data={"page": "recipes", "query": q})
    rows = db_conn.execute("SELECT recipe_id, fdc_id FROM recipe_ingredients WHERE fdc_id IN (?, ?)",
                           (OATS, LENTILS)).fetchall()
    assert {(r["recipe_id"], r["fdc_id"]) for r in rows} == {
        (data["sub"], LENTILS), (data["bowl"], OATS), (data["soup"], LENTILS)}


def test_apply_refuses_a_non_matching_scenario(data, web, db_conn):
    before = db_conn.execute("SELECT * FROM meal_items ORDER BY id").fetchall()
    web.post("/analysis/whatif/apply", data={"page": "meals", "query": _meals_query(basis="factor", amt="1.2")})
    assert [dict(r) for r in db_conn.execute("SELECT * FROM meal_items ORDER BY id")] == [dict(r) for r in before]


def test_pages_show_gl_before_after_and_coverage_drop(data, web, db_conn):
    _with_carbs_and_gi(db_conn)
    text = web.get("/analysis/whatif?" + _meals_query()).text
    assert "Glycemic load" in text
    assert "covers 100% of the carbohydrate before and 0% after" in text
    assert f'href="/food/annotate/{LENTILS}"' in text
    assert "#whatif-gl" in text
    text = web.get("/analysis/whatif-recipes?" + _meals_query().replace("mode=range", "mode=all")).text
    # Bowl after oats -> lentils: all its carbohydrate now has no GI.
    assert 'comes from a food with a GI">no GI</span>' in text
    assert "(was High)" not in text


def test_whatif_page_shows_days_over_gl_target(data, web, db_conn):
    import profile as _profile
    _with_carbs_and_gi(db_conn)
    p = _profile.load_profile()
    p.gl_day_target = 60.0
    _profile.save_profile(p)
    text = web.get("/analysis/whatif?" + _meals_query(op="remove", with_="")).text
    assert "Days over your daily glycemic load target:</strong> 1 of 2 before" in text
    assert "#gl-target" in text


class TestRecipeLoggedAsIngredients:
    """A recipe added to a meal "as individual ingredients" has no recipe
    row; removing the recipe removes those ingredient rows as a set."""

    def _meal(self, db_conn, rows):
        mid = _db.meal_create(db_conn, "Lunch", "2026-01-05")
        for fdc_id, name, grams in rows:
            _db.meal_add_food(db_conn, mid, fdc_id, name, grams, f"{grams:g} g")
        db_conn.commit()
        return [dict(r) for r in db_conn.execute("SELECT * FROM meals WHERE id=?", (mid,))], mid

    def test_remove_takes_out_the_set_and_keeps_an_extra(self, data, db_conn):
        # Bowl, 1 serving, as ingredients: 50 g oats, then Oat base's half
        # batch (100 g oats + 250 g milk); plus 30 g oats logged on its own.
        meals, mid = self._meal(db_conn, [(OATS, "Oats", 30.0), (OATS, "Oats", 50.0),
                                          (OATS, "Oats", 100.0), (MILK, "Almond milk", 250.0)])
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, meals, [Edit("remove", ("recipe", data["bowl"]))], groups=GROUPS)
        assert row(res, "calories")["after"] == pytest.approx(389.0 * 0.3)
        rep = res["edits"][0]
        assert rep["meals"] == 1 and rep["as_ingredients"] == 1 and rep["loose_meal_ids"] == []

    def test_scaled_portion_is_matched(self, data, db_conn):
        meals, _ = self._meal(db_conn, [(OATS, "Oats", 100.0), (OATS, "Oats", 200.0),
                                        (MILK, "Almond milk", 500.0)])
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, meals, [Edit("remove", ("recipe", data["bowl"]))], groups=GROUPS)
        assert row(res, "calories")["after"] == pytest.approx(0.0)

    def test_amounts_that_no_longer_match_are_flagged_not_removed(self, data, db_conn):
        meals, mid = self._meal(db_conn, [(OATS, "Oats", 50.0), (OATS, "Oats", 100.0),
                                          (MILK, "Almond milk", 300.0)])
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, meals, [Edit("remove", ("recipe", data["bowl"]))], groups=GROUPS)
        r = row(res, "calories")
        assert r["after"] == pytest.approx(r["before"])
        rep = res["edits"][0]
        assert rep["meals"] == 0 and rep["loose_meal_ids"] == [mid]

    def test_page_explains_both_cases(self, data, db_conn, web):
        meals, mid = self._meal(db_conn, [(OATS, "Oats", 50.0), (OATS, "Oats", 100.0),
                                          (MILK, "Almond milk", 250.0)])
        q = f"/analysis/whatif?mode=ids&meal_ids={mid}&e_op=remove&e_item=r{data['bowl']}&days=all"
        assert "as individual ingredients, which are removed together" in web.get(q).text
        db_conn.execute("UPDATE meal_items SET amount=300 WHERE meal_id=? AND fdc_id=?", (mid, MILK))
        db_conn.commit()
        assert "don't match the recipe as it is now" in web.get(q).text

    def _logged_via_web(self, data, db_conn, web):
        """30 g oats on its own, then Bowl x1 added as individual ingredients
        through the meal page (rows tagged with the recipe)."""
        mid = _db.meal_create(db_conn, "Lunch", "2026-01-05")
        _db.meal_add_food(db_conn, mid, OATS, "Oats", 30.0, "30 g")
        db_conn.commit()
        web.post(f"/meal/{mid}/add-recipe", data={"recipe_id": data["bowl"], "amount": "1 serving",
                                                  "mode": "ingredients"})
        rows = db_conn.execute("SELECT * FROM meal_items WHERE meal_id=? ORDER BY id", (mid,)).fetchall()
        return mid, rows

    def test_logging_as_ingredients_tags_each_row(self, data, db_conn, web):
        mid, rows = self._logged_via_web(data, db_conn, web)
        assert [(r["fdc_id"], r["amount"], r["from_recipe_id"]) for r in rows] == [
            (OATS, 30.0, None), (OATS, 50.0, data["bowl"]), (OATS, 100.0, data["bowl"]),
            (MILK, 250.0, data["bowl"])]
        assert "part of" in web.get(f"/meal/{mid}").text
        # A copied meal keeps the tags.
        mid2 = _db.meal_create(db_conn, "Lunch again", "2026-01-06")
        _db.meal_copy_items(db_conn, mid, mid2)
        db_conn.commit()
        tags = [r["from_recipe_id"] for r in db_conn.execute(
            "SELECT from_recipe_id FROM meal_items WHERE meal_id=? ORDER BY id", (mid2,))]
        assert tags == [None, data["bowl"], data["bowl"], data["bowl"]]

    def test_tagged_set_altered_for_the_meal_is_still_removed(self, data, db_conn, web):
        mid, rows = self._logged_via_web(data, db_conn, web)
        # Altered for this meal: one ingredient dropped, one amount changed,
        # one food swapped, and a food added by hand.
        _db.meal_remove_item(db_conn, rows[2]["id"], mid)
        _db.meal_update_item(db_conn, rows[3]["id"], mid, 300.0, "300 g")
        _db.meal_replace_food(db_conn, rows[1]["id"], mid, LENTILS, "Lentils", 60.0, "60 g")
        _db.meal_add_food(db_conn, mid, KELP, "Kelp", 10.0, "10 g")
        db_conn.commit()
        meals = [{"id": mid, "meal_date": "2026-01-05"}]
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, meals, [Edit("remove", ("recipe", data["bowl"]))], groups=GROUPS)
        assert row(res, "calories")["after"] == pytest.approx(389.0 * 0.3 + 43.0 * 0.1)
        rep = res["edits"][0]
        assert rep["meals"] == 1 and rep["as_ingredients"] == 1 and rep["loose_meal_ids"] == []
        from urllib.parse import urlencode
        q = urlencode({"mode": "ids", "meal_ids": str(mid), "e_op": "remove", "e_item": f"R{data['bowl']}",
                       "e_with": "", "e_amt": "", "e_basis": "grams", "days": "all"})
        confirm, resp = _apply(web, "meals", q)
        assert "logged as 2 individual ingredients, all deleted" in confirm
        left = db_conn.execute("SELECT fdc_id, amount FROM meal_items WHERE meal_id=? ORDER BY id", (mid,)).fetchall()
        assert [(r["fdc_id"], r["amount"]) for r in left] == [(OATS, 30.0), (KELP, 10.0)]

    def test_replace_names_meals_holding_the_recipe_as_ingredients(self, data, db_conn, web):
        from urllib.parse import urlencode
        mid, _ = self._logged_via_web(data, db_conn, web)
        meals = [{"id": mid, "meal_date": "2026-01-05"}]
        edit = Edit("replace", ("recipe", data["bowl"]), replacement=("recipe", data["soup"]), basis="servings")
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, meals, [edit], groups=GROUPS)
        rep = res["edits"][0]
        assert rep["meals"] == 0 and rep["not_replaced_meal_ids"] == [mid]
        r = row(res, "calories")
        assert r["after"] == pytest.approx(r["before"])
        q = urlencode({"mode": "ids", "meal_ids": str(mid), "e_op": "replace", "e_item": f"R{data['bowl']}",
                       "e_with": f"R{data['soup']}", "e_amt": "", "e_basis": "servings", "days": "all"})
        page = web.get("/analysis/whatif?" + q).text
        assert "Replace works only where the recipe itself was logged" in page
        assert "nothing changed: see below" in page
        confirm = web.get("/analysis/whatif/apply?" + urlencode({"page": "meals", "query": q})).text
        assert "won't be replaced" in confirm

    def test_sub_recipe_inside_a_recipe_logged_as_ingredients_is_named(self, data, db_conn, web):
        from urllib.parse import urlencode
        mid, _ = self._logged_via_web(data, db_conn, web)
        meals = [{"id": mid, "meal_date": "2026-01-05"}]
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, meals, [Edit("remove", ("recipe", data["sub"]))], groups=GROUPS)
            both = _wi.evaluate_meals(conn, meals, [Edit("remove", ("recipe", data["sub"])),
                                                    Edit("remove", ("recipe", data["bowl"]))], groups=GROUPS)
        rep = res["edits"][0]
        assert rep["meals"] == 0
        assert rep["inside_ingredients"] == [{"meal_id": mid, "recipes": [{"id": data["bowl"], "name": "Bowl"}]}]
        # Removing the parent too: its foods go, so nothing is missed.
        assert both["edits"][0]["inside_ingredients"] == []
        q = urlencode({"mode": "ids", "meal_ids": str(mid), "e_op": "remove", "e_item": f"R{data['sub']}",
                       "e_with": "", "e_amt": "", "e_basis": "grams", "days": "all"})
        page = web.get("/analysis/whatif?" + q).text
        assert "uses Oat base as a sub-recipe" in page and "wasn't removed there" in page

    def test_rows_tagged_with_another_recipe_are_not_matched_by_contents(self, data, db_conn):
        meals, mid = self._meal(db_conn, [(OATS, "Oats", 50.0), (OATS, "Oats", 100.0),
                                          (MILK, "Almond milk", 250.0)])
        db_conn.execute("UPDATE meal_items SET from_recipe_id=? WHERE meal_id=?", (data["soup"], mid))
        db_conn.commit()
        with _db.get_db() as conn:
            res = _wi.evaluate_meals(conn, meals, [Edit("remove", ("recipe", data["bowl"]))], groups=GROUPS)
        r = row(res, "calories")
        assert r["after"] == pytest.approx(r["before"])


def _apply(web, page, query):
    from urllib.parse import urlencode
    confirm = web.get("/analysis/whatif/apply?" + urlencode({"page": page, "query": query})).text
    resp = web.post("/analysis/whatif/apply", data={"page": page, "query": query}, follow_redirects=False)
    return confirm, resp


def test_apply_meals_scale_direct_items(data, web, db_conn):
    confirm, resp = _apply(web, "meals", _meals_query(op="scale", amt="50%"))
    assert f"M{data['m2']}" in confirm and "1 other meal(s) have it only inside a recipe" in confirm
    assert "applied=1" in resp.headers["location"]
    item = db_conn.execute("SELECT amount, unit FROM meal_items WHERE meal_id=?", (data["m2"],)).fetchone()
    assert (item["amount"], item["unit"]) == (50.0, "50 g")


def test_apply_meals_scale_recipe_logged_as_ingredients(data, web, db_conn):
    from urllib.parse import urlencode
    mid = _db.meal_create(db_conn, "Lunch", "2026-01-02")
    for fdc_id, name, grams in [(OATS, "Oats", 30.0), (OATS, "Oats", 50.0),
                                (OATS, "Oats", 100.0), (MILK, "Almond milk", 250.0)]:
        _db.meal_add_food(db_conn, mid, fdc_id, name, grams, f"{grams:g} g")
    db_conn.commit()
    q = urlencode({"mode": "ids", "meal_ids": str(mid), "e_op": "scale", "e_item": f"R{data['bowl']}",
                   "e_with": "", "e_amt": "2", "e_basis": "grams", "days": "all"})
    with _db.get_db() as conn:
        res = _wi.evaluate_meals(conn, [{"id": mid, "meal_date": "2026-01-02"}],
                                 [Edit("scale", ("recipe", data["bowl"]), amount=2.0)], groups=GROUPS)
    assert row(res, "calories")["after"] == pytest.approx(389.0 * 3.3 + 15.0 * 5.0)
    confirm, _ = _apply(web, "meals", q)
    assert "logged as 3 individual ingredients, all changed" in confirm
    left = db_conn.execute("SELECT amount FROM meal_items WHERE meal_id=? ORDER BY id", (mid,)).fetchall()
    assert [r["amount"] for r in left] == [30.0, 100.0, 200.0, 500.0]


def test_apply_meals_add_goes_into_a_new_meal_each_day(data, web, db_conn):
    confirm, resp = _apply(web, "meals", _meals_query(op="add", item=f"U{LENTILS}", with_="", amt="40 g"))
    assert "Adds a new meal on 2 day(s): 2026-01-01, 2026-01-02" in confirm
    assert "applied=2" in resp.headers["location"]
    rows = db_conn.execute("SELECT m.meal_date, i.fdc_id, i.amount FROM meals m JOIN meal_items i ON i.meal_id=m.id "
                           "WHERE m.name='Added by what-if' ORDER BY m.meal_date").fetchall()
    assert [tuple(r) for r in rows] == [("2026-01-01", LENTILS, 40.0), ("2026-01-02", LENTILS, 40.0)]


def _recipes_query(recipe_ids, **edit):
    from urllib.parse import urlencode
    return urlencode({"mode": "ids", "recipe_ids": ",".join(map(str, recipe_ids)), "e_with": "", "e_amt": "",
                      "e_basis": "grams", **edit})


def test_apply_recipes_remove_and_scale(data, web, db_conn):
    confirm, _ = _apply(web, "recipes", _recipes_query([data["sub"]], e_op="remove", e_item=f"U{MILK}"))
    assert f"R{data['sub']}" in confirm
    assert "logged meal(s) use these recipes" in confirm          # Bowl, built on Oat base, is logged
    assert "total weight 700 g" in confirm
    assert db_conn.execute("SELECT COUNT(*) FROM recipe_ingredients WHERE recipe_id=? AND fdc_id=?",
                           (data["sub"], MILK)).fetchone()[0] == 0
    _apply(web, "recipes", _recipes_query([data["bowl"]], e_op="scale", e_item=f"U{OATS}", e_amt="2"))
    r = db_conn.execute("SELECT amount, unit FROM recipe_ingredients WHERE recipe_id=? AND fdc_id=?",
                        (data["bowl"], OATS)).fetchone()
    assert (r["amount"], r["unit"]) == (100.0, "100 g")
    assert db_conn.execute("SELECT COUNT(*) FROM stale_meals WHERE meal_id=?", (data["m1"],)).fetchone()[0] == 1


def test_apply_recipes_add_per_serving(data, web, db_conn):
    _apply(web, "recipes", _recipes_query([data["soup"]], e_op="add", e_item=f"U{KELP}", e_amt="2 g",
                                          e_per="serving"))
    r = db_conn.execute("SELECT amount, unit FROM recipe_ingredients WHERE recipe_id=? AND fdc_id=?",
                        (data["soup"], KELP)).fetchone()
    assert (r["amount"], r["unit"]) == (4.0, "4 g")               # 2 g x 2 servings


def test_apply_recipes_add_refuses_a_loop(data, web, db_conn):
    confirm, _ = _apply(web, "recipes", _recipes_query([data["sub"]], e_op="add", e_item=f"R{data['bowl']}",
                                                       e_amt="1"))
    assert "is used inside it" in confirm
    assert db_conn.execute("SELECT COUNT(*) FROM recipe_ingredients WHERE recipe_id=? AND ref_recipe_id=?",
                           (data["sub"], data["bowl"])).fetchone()[0] == 0


class TestBreakRecipeIntoIngredients:
    """A recipe logged whole on a meal, turned into its individual
    ingredients: the meal page's "Break into ingredients" button, and the
    "split" change on What-if: Meals (no numbers change; Apply does it)."""

    def _rows(self, db_conn, meal_id):
        return [(r["item_type"], r["fdc_id"], r["amount"], r["from_recipe_id"]) for r in db_conn.execute(
            "SELECT * FROM meal_items WHERE meal_id=? ORDER BY id", (meal_id,))]

    def test_meal_button_breaks_the_recipe_up_and_keeps_the_totals(self, data, web, db_conn):
        with _db.get_db() as conn:
            before, _ = _wi.meal_breakdown(data["m1"], conn)
        item_id = db_conn.execute("SELECT id FROM meal_items WHERE meal_id=?", (data["m1"],)).fetchone()[0]
        resp = web.post(f"/meal/{data['m1']}/item/{item_id}/to-ingredients", follow_redirects=False)
        assert "split=Bowl" in resp.headers["location"]
        bowl = data["bowl"]
        assert self._rows(db_conn, data["m1"]) == [("food", OATS, 50.0, bowl), ("food", OATS, 100.0, bowl),
                                                   ("food", MILK, 250.0, bowl)]
        with _db.get_db() as conn:
            after, _ = _wi.meal_breakdown(data["m1"], conn)
        assert after["calories"] == pytest.approx(before["calories"])
        assert "into its individual ingredients" in web.get(resp.headers["location"]).text

    def test_meal_page_offers_the_button_on_a_recipe_only(self, data, web):
        assert "Break into ingredients" in web.get(f"/meal/{data['m1']}").text
        assert "Break into ingredients" not in web.get(f"/meal/{data['m2']}").text

    def test_split_changes_no_numbers_and_counts_where_it_is_logged(self, data):
        res = run(data, [Edit("split", ("recipe", data["bowl"]))])
        assert row(res, "calories")["after"] == pytest.approx(row(res, "calories")["before"])
        assert res["edits"][0]["meals"] == 1
        # The sub-recipe is only inside Bowl, never logged whole: nothing to break up.
        assert run(data, [Edit("split", ("recipe", data["sub"]))])["edits"][0]["meals"] == 0

    def test_only_a_recipe_can_be_split(self, data):
        with _db.get_db() as conn:
            assert "only a recipe can be broken" in " ".join(_wi.validate([Edit("split", ("food", OATS))], conn))

    def test_apply_split_then_the_ingredient_can_be_changed(self, data, web, db_conn):
        from urllib.parse import urlencode
        q = _meals_query(op="split", item=f"R{data['bowl']}", with_="")
        assert "Break <strong>Bowl</strong> into its individual ingredients" in web.get("/analysis/whatif?" + q).text
        page = web.get("/analysis/whatif/apply?" + urlencode({"page": "meals", "query": q})).text
        assert f"M{data['m1']}" in page
        web.post("/analysis/whatif/apply", data={"page": "meals", "query": q}, follow_redirects=False)
        assert [r[0] for r in self._rows(db_conn, data["m1"])] == ["food", "food", "food"]
        # Now the oats from Bowl are logged on the meal, so removing oats reaches them.
        q = _meals_query(op="remove")
        page = web.get("/analysis/whatif/apply?" + urlencode({"page": "meals", "query": q})).text
        assert "only inside a recipe" not in page
        web.post("/analysis/whatif/apply", data={"page": "meals", "query": q}, follow_redirects=False)
        assert self._rows(db_conn, data["m1"]) == [("food", MILK, 250.0, data["bowl"])]

    def test_split_with_a_change_inside_that_recipe_is_refused(self, data, web):
        from urllib.parse import urlencode
        q = urlencode({"mode": "range", "ranges_raw": "2026-01-01:2026-01-02",
                       "e_op": ["split", "remove"], "e_item": [f"R{data['bowl']}", f"U{OATS}"],
                       "e_with": ["", ""], "e_amt": ["", ""], "e_basis": ["grams", "grams"], "days": "all"}, doseq=True)
        page = web.get("/analysis/whatif/apply?" + urlencode({"page": "meals", "query": q})).text
        assert "Apply the break-up first" in page

    def test_split_is_not_applied_on_the_recipes_page(self, data):
        assert "for meals" in " ".join(_wi.real_substitution_problems([Edit("split", ("recipe", data["bowl"]))],
                                                                       "recipes"))


def test_setup_bar_names_the_open_scenario_and_offers_start_over(data, web, db_conn):
    q = _meals_query()
    assert 'id="start-over-top"' not in web.get("/analysis/whatif").text   # nothing set up
    text = web.get("/analysis/whatif?" + q).text
    assert 'id="start-over-top"' in text and "Using the saved scenario" not in text
    web.post("/analysis/whatif/save", data={"page": "meals", "name": "Oats to lentils", "query": q},
             follow_redirects=False)
    sid = db_conn.execute("SELECT id FROM saved_whatif_scenarios").fetchone()[0]
    loaded = web.get(f"/analysis/whatif/load/{sid}", follow_redirects=False).headers["location"]
    text = web.get(loaded).text
    assert "Using the saved scenario <strong>Oats to lentils</strong>" in text and "closes this scenario" in text

"""
Tests for numa_app/services/recipe_csv.py — recipe CSV export/import,
including sub-recipe closure collection and the two-pass dedup-and-create
import.
"""
import db as _db
from numa_app.services.recipe_csv import (
    collect_recipe_bundle,
    import_recipe_bundle,
    parse_recipes_csv,
    render_recipe_export,
)
from numa_app.services.csv_import import parse_foods_csv


def _make_food(conn, fdc_id: int, name: str, protein_g: float = 5.0) -> None:
    _db.cache_food(conn, fdc_id, name, "Foundation", None, None, None,
                    {"calories": 100.0, "protein_g": protein_g}, [])


class TestCollectAndExport:
    def test_simple_recipe_bundle_includes_its_foods(self) -> None:
        with _db.get_db() as conn:
            _make_food(conn, 1, "Flour")
            rid = _db.recipe_create(conn, "Bread", "", 4, "Mix and bake.")
            _db.recipe_add_ingredient(conn, rid, 1, "Flour", 200.0, "200 g")

            recipes, food_rows = collect_recipe_bundle(conn, [rid])
        assert len(recipes) == 1
        assert recipes[0]["row"]["name"] == "Bread"
        assert len(food_rows) == 1
        assert food_rows[0]["name"] == "Flour"

    def test_bundle_includes_transitive_subrecipes(self) -> None:
        with _db.get_db() as conn:
            _make_food(conn, 1, "Quinoa")
            sub_id = _db.recipe_create(conn, "Cooked Quinoa", "", 2, "Boil it.")
            _db.recipe_add_ingredient(conn, sub_id, 1, "Quinoa", 100.0, "100 g")

            main_id = _db.recipe_create(conn, "Quinoa Bowl", "", 1, "Combine.")
            _db.recipe_add_ingredient(conn, main_id, 0, "Cooked Quinoa", 1.0,
                                      "1 serving", ref_recipe_id=sub_id)

            recipes, food_rows = collect_recipe_bundle(conn, [main_id])
        names = {r["row"]["name"] for r in recipes}
        assert names == {"Quinoa Bowl", "Cooked Quinoa"}
        assert [f["name"] for f in food_rows] == ["Quinoa"]

    def test_notes_export_and_reimport(self) -> None:
        """"Notes and documentation" travels in the recipes.csv
        recipe_notes column, and comes back on import."""
        with _db.get_db() as conn:
            _make_food(conn, 1, "Flour")
            rid = _db.recipe_create(conn, "Bread", "", 4, "Mix and bake.",
                                    notes="Sourdough starter from Ann.")
            _db.recipe_add_ingredient(conn, rid, 1, "Flour", 200.0, "200 g")
            recipes_text, _foods_text = render_recipe_export(conn, [rid])

        assert "recipe_notes" in recipes_text.splitlines()[0]
        assert "Sourdough starter from Ann." in recipes_text

        parsed, warnings = parse_recipes_csv(recipes_text)
        assert warnings == []
        assert parsed[0]["notes"] == "Sourdough starter from Ann."

    def test_csv_without_notes_column_still_imports(self) -> None:
        """A recipes.csv exported before recipe_notes existed has no such
        column — it must import with empty notes, not fail."""
        old_csv = (
            "recipe_name,recipe_description,servings,instructions,"
            "ingredient_food_name,ingredient_amount,ingredient_unit\n"
            "Bread,,4,Mix and bake.,Flour,200,200 g\n"
        )
        parsed, warnings = parse_recipes_csv(old_csv)
        assert warnings == []
        assert parsed[0]["notes"] == ""

    def test_render_recipe_export_round_trips_through_parsers(self) -> None:
        with _db.get_db() as conn:
            _make_food(conn, 1, "Quinoa")
            sub_id = _db.recipe_create(conn, "Cooked Quinoa", "", 2, "Boil it.")
            _db.recipe_add_ingredient(conn, sub_id, 1, "Quinoa", 100.0, "100 g")
            main_id = _db.recipe_create(conn, "Quinoa Bowl", "desc", 1, "Combine.")
            _db.recipe_add_ingredient(conn, main_id, 0, "Cooked Quinoa", 1.0,
                                      "1 serving", ref_recipe_id=sub_id)

            recipes_text, foods_text = render_recipe_export(conn, [main_id])

        recipes, r_warnings = parse_recipes_csv(recipes_text)
        foods, f_warnings = parse_foods_csv(foods_text)
        assert not r_warnings
        assert not f_warnings
        assert {r["name"] for r in recipes} == {"Quinoa Bowl", "Cooked Quinoa"}
        assert {f["name"] for f in foods} == {"Quinoa"}


class TestImportRecipeBundle:
    def test_imports_recipe_with_subrecipe_and_food_from_scratch(self) -> None:
        recipes = [
            {
                "name": "Cooked Quinoa", "description": "", "servings": 2.0,
                "total_weight": None, "total_weight_unit": None, "instructions": "Boil it.",
                "ingredients": [
                    {"food_name": "Quinoa", "amount": 100.0, "unit": "100 g",
                     "notes": None, "is_subrecipe": False},
                ],
            },
            {
                "name": "Quinoa Bowl", "description": "", "servings": 1.0,
                "total_weight": None, "total_weight_unit": None, "instructions": "Combine.",
                "ingredients": [
                    {"food_name": "Cooked Quinoa", "amount": 1.0, "unit": "1 serving",
                     "notes": None, "is_subrecipe": True},
                ],
            },
        ]
        food_valid = [{
            "name": "Quinoa", "data_type": "Foundation", "brand": None,
            "serving_size": None, "serving_unit": None, "notes": None,
            "portions": [], "nutrients": {"calories": 100.0, "protein_g": 5.0},
        }]

        with _db.get_db() as conn:
            result = import_recipe_bundle(conn, recipes, food_valid)
            assert result["recipes_created"] == 2
            assert result["recipes_reused"] == 0
            assert result["foods_created"] == 1
            assert result["warnings"] == []

            all_recipes = {r["name"]: r["id"] for r in _db.recipe_list(conn)}
        assert set(all_recipes) == {"Cooked Quinoa", "Quinoa Bowl"}

        with _db.get_db() as conn:
            bowl_ings = _db.recipe_get_ingredients(conn, all_recipes["Quinoa Bowl"])
            quinoa_ings = _db.recipe_get_ingredients(conn, all_recipes["Cooked Quinoa"])
        assert bowl_ings[0]["ref_recipe_id"] == all_recipes["Cooked Quinoa"]
        assert quinoa_ings[0]["food_name"] == "Quinoa"

    def test_existing_recipe_name_is_reused_not_duplicated(self) -> None:
        with _db.get_db() as conn:
            existing_id = _db.recipe_create(conn, "Cooked Quinoa", "mine", 3, "already here")

        recipes = [{
            "name": "Cooked Quinoa", "description": "imported version", "servings": 2.0,
            "total_weight": None, "total_weight_unit": None, "instructions": "Boil it.",
            "ingredients": [
                {"food_name": "Quinoa", "amount": 100.0, "unit": "100 g",
                 "notes": None, "is_subrecipe": False},
            ],
        }]
        food_valid = [{
            "name": "Quinoa", "data_type": "Foundation", "brand": None,
            "serving_size": None, "serving_unit": None, "notes": None,
            "portions": [], "nutrients": {"calories": 100.0, "protein_g": 5.0},
        }]

        with _db.get_db() as conn:
            result = import_recipe_bundle(conn, recipes, food_valid)
            assert result["recipes_created"] == 0
            assert result["recipes_reused"] == 1
            recipe_rows = _db.recipe_list(conn)
            assert len(recipe_rows) == 1
            unchanged = _db.recipe_get(conn, existing_id)
            assert unchanged["description"] == "mine"
            assert unchanged["servings"] == 3

    def test_existing_food_name_is_reused_not_duplicated(self) -> None:
        with _db.get_db() as conn:
            _make_food(conn, 42, "Quinoa", protein_g=9.0)

        recipes = [{
            "name": "Cooked Quinoa", "description": "", "servings": 2.0,
            "total_weight": None, "total_weight_unit": None, "instructions": "",
            "ingredients": [
                {"food_name": "Quinoa", "amount": 100.0, "unit": "100 g",
                 "notes": None, "is_subrecipe": False},
            ],
        }]
        food_valid = [{
            "name": "Quinoa", "data_type": "Foundation", "brand": None,
            "serving_size": None, "serving_unit": None, "notes": None,
            "portions": [], "nutrients": {"calories": 100.0, "protein_g": 5.0},
        }]

        with _db.get_db() as conn:
            import_recipe_bundle(conn, recipes, food_valid)
            foods = _db.list_cached_foods(conn)
            assert len(foods) == 1
            assert foods[0]["fdc_id"] == 42

    def test_unresolvable_ingredient_is_skipped_with_warning(self) -> None:
        recipes = [{
            "name": "Mystery Dish", "description": "", "servings": 1.0,
            "total_weight": None, "total_weight_unit": None, "instructions": "",
            "ingredients": [
                {"food_name": "Unobtainium", "amount": 10.0, "unit": "10 g",
                 "notes": None, "is_subrecipe": False},
            ],
        }]
        with _db.get_db() as conn:
            result = import_recipe_bundle(conn, recipes, [])
            assert result["recipes_created"] == 1
            assert any("Unobtainium" in w for w in result["warnings"])
            rid = _db.recipe_list(conn)[0]["id"]
            assert _db.recipe_get_ingredients(conn, rid) == []


class TestParseRecipesCsv:
    def test_missing_recipe_name_column(self) -> None:
        recipes, warnings = parse_recipes_csv("a,b\n1,2\n")
        assert recipes == []
        assert any("recipe_name" in w for w in warnings)

    def test_recipe_with_no_ingredients(self) -> None:
        content = "recipe_name,servings\nEmpty Recipe,2\n"
        recipes, warnings = parse_recipes_csv(content)
        assert len(recipes) == 1
        assert recipes[0]["ingredients"] == []
        assert not warnings


# ── Mutation round 2026-12-02: every skip in import_recipe_bundle()
# survived continue -> break (one unusable item would have stopped the
# rest), dropping total_weight_unit survived, and recipe_records()'s
# empty-field defaults were unpinned. ───────────────────────────────────

def _recipe(name, ingredients, **extra) -> dict:
    return {"name": name, "description": "", "servings": 1.0, "total_weight": None,
            "total_weight_unit": None, "instructions": "", "ingredients": ingredients, **extra}


def _ing(name, amount, unit, sub=False) -> dict:
    return {"food_name": name, "amount": amount, "unit": unit, "notes": None, "is_subrecipe": sub}


class TestImportSkipsOnlyWhatItMust:
    def test_unusable_items_are_skipped_and_everything_after_them_still_imports(self) -> None:
        with _db.get_db() as conn:
            _make_food(conn, 1, "Oats")
            toast_id = _db.recipe_create(conn, "Toast", "", 1, "")
            recipes = [
                _recipe("Toast", [_ing("Oats", 10.0, "10 g")]),        # already there: left alone
                _recipe("Porridge", [
                    _ing("Unicorn", 5.0, "5 g"),                        # no such food
                    _ing("Oats", 50.0, "50 g"),
                    _ing("Nope", 1.0, "1 serving", sub=True),           # no such recipe
                    _ing("Toast", 1.0, "1 serving", sub=True),
                ], total_weight=300.0, total_weight_unit="g", notes="Breakfast"),
                _recipe("Muesli", [_ing("Oats", 40.0, "40 g")]),
            ]
            oats_row = {"name": "Oats", "data_type": "Foundation", "brand": None, "serving_size": None,
                        "serving_unit": None, "notes": None, "portions": [],
                        "nutrients": {"calories": 100.0, "protein_g": 5.0}}
            result = import_recipe_bundle(conn, recipes, [oats_row])  # matched to the cached Oats
            by_name = {r["name"]: r["id"] for r in _db.recipe_list(conn)}
            porridge = _db.recipe_get(conn, by_name["Porridge"])
            porridge_ings = [(i["food_name"], i["fdc_id"], i["ref_recipe_id"])
                             for i in _db.recipe_get_ingredients(conn, by_name["Porridge"])]
            muesli = _db.recipe_get(conn, by_name["Muesli"])
            muesli_ings = [i["food_name"] for i in _db.recipe_get_ingredients(conn, by_name["Muesli"])]
            toast_ings = _db.recipe_get_ingredients(conn, toast_id)

        assert (result["recipes_created"], result["recipes_reused"], result["foods_created"]) == (2, 1, 0)
        assert result["warnings"] == [
            "'Porridge': ingredient 'Unicorn' could not be resolved — skipped.",
            "'Porridge': sub-recipe ingredient 'Nope' could not be resolved — skipped.",
        ]
        assert porridge_ings == [("Oats", 1, None), ("Toast", 0, toast_id)]
        assert (porridge["total_weight"], porridge["total_weight_unit"], porridge["notes"]) == (300.0, "g", "Breakfast")
        assert muesli_ings == ["Oats"]
        assert muesli["total_weight"] == 40.0  # worked out from its ingredients
        assert toast_ings == []                # an existing recipe is never added to


class TestRecipeRecordsWhole:
    def test_empty_fields_export_as_blanks(self) -> None:
        from numa_app.services.recipe_csv import recipe_records
        row = {"name": "Soup", "description": None, "servings": 2.0, "total_weight": None,
               "total_weight_unit": None, "instructions": None, "notes": None}
        ings = [{"food_name": "Leek", "amount": 100.0, "unit": None, "notes": None, "ref_recipe_id": None},
                {"food_name": "Stock", "amount": 1.0, "unit": "1 serving", "notes": "homemade",
                 "ref_recipe_id": 7}]
        base = {"recipe_name": "Soup", "recipe_description": "", "servings": 2.0, "total_weight": "",
                "total_weight_unit": "", "instructions": "", "recipe_notes": ""}
        assert recipe_records({"row": row, "ingredients": ings}) == [
            {**base, "ingredient_food_name": "Leek", "ingredient_amount": 100.0, "ingredient_unit": "",
             "ingredient_notes": "", "ingredient_is_subrecipe": ""},
            {**base, "ingredient_food_name": "Stock", "ingredient_amount": 1.0, "ingredient_unit": "1 serving",
             "ingredient_notes": "homemade", "ingredient_is_subrecipe": "1"},
        ]
        assert recipe_records({"row": row, "ingredients": []}) == [base]

    def test_a_filled_recipe_keeps_every_field_and_ingredient_names_can_be_renamed(self) -> None:
        from numa_app.services.recipe_csv import recipe_records
        row = {"name": "Bread", "description": "Rye", "servings": 8.0, "total_weight": 0.0,
               "total_weight_unit": "g", "instructions": "Bake.", "notes": "Old family recipe"}
        ing = {"food_name": "old name", "amount": 500.0, "unit": "500 g", "notes": None, "ref_recipe_id": None}
        rec = recipe_records({"row": row, "ingredients": [ing]}, lambda i: "Rye flour")[0]
        assert (rec["recipe_description"], rec["total_weight"], rec["total_weight_unit"], rec["instructions"],
                rec["recipe_notes"], rec["ingredient_food_name"]) == (
            "Rye", 0.0, "g", "Bake.", "Old family recipe", "Rye flour")


class TestGroupRecipeRowsWhole:
    def test_a_mixed_file_reads_every_usable_row(self) -> None:
        from numa_app.services.recipe_csv import group_recipe_rows
        rows = [
            {"recipe_name": "", "ingredient_food_name": "Lost"},                          # no name: skipped
            {"recipe_name": " Empty ", "servings": "", "recipe_description": " A shell "},  # no ingredients
            {"recipe_name": "Stew", "servings": "two", "total_weight": "heavy",
             "total_weight_unit": " g ", "instructions": " Simmer. ", "recipe_notes": " family ",
             "ingredient_food_name": " Beans ", "ingredient_amount": "200",
             "ingredient_unit": " 200 g ", "ingredient_notes": "  ", "ingredient_is_subrecipe": "0"},
            {"recipe_name": "Stew", "ingredient_food_name": "Broth", "ingredient_amount": "x"},  # bad amount
            {"recipe_name": "Stew", "ingredient_food_name": "Base", "ingredient_amount": "",
             "ingredient_unit": "1 serving", "ingredient_notes": "mine", "ingredient_is_subrecipe": "1"},
            {"recipe_name": "Bread", "servings": "8", "total_weight": "900",
             "ingredient_food_name": "Flour", "ingredient_amount": "500"},
        ]
        warnings: list[str] = []
        recipes = group_recipe_rows(enumerate(rows, 2), warnings)
        assert warnings == [
            "Row 2: missing 'recipe_name' — skipped.",
            "Row 4 ('Stew'): 'servings' value 'two' is not a number — defaulting to 1.",
            "Row 4 ('Stew'): 'total_weight' value 'heavy' is not a number — ignored.",
            "Row 5 ('Stew'): ingredient 'Broth' amount 'x' is not a number — skipped.",
        ]
        empty = {"name": "Empty", "description": "A shell", "servings": 1.0, "total_weight": None,
                 "total_weight_unit": None, "instructions": "", "notes": "", "ingredients": []}
        stew = {"name": "Stew", "description": "", "servings": 1.0, "total_weight": None,
                "total_weight_unit": "g", "instructions": "Simmer.", "notes": "family", "ingredients": [
                    {"food_name": "Beans", "amount": 200.0, "unit": "200 g", "notes": None, "is_subrecipe": False},
                    {"food_name": "Base", "amount": 0.0, "unit": "1 serving", "notes": "mine", "is_subrecipe": True},
                ]}
        bread = {"name": "Bread", "description": "", "servings": 8.0, "total_weight": 900.0,
                 "total_weight_unit": None, "instructions": "", "notes": "", "ingredients": [
                     {"food_name": "Flour", "amount": 500.0, "unit": "", "notes": None, "is_subrecipe": False}]}
        assert recipes == [empty, stew, bread]


class TestImportKeepsWhatItShould:
    def test_an_archived_recipe_of_the_same_name_is_reused_not_duplicated(self) -> None:
        with _db.get_db() as conn:
            rid = _db.recipe_create(conn, "Toast", "", 1, "")
            _db.set_recipe_archived(conn, rid, True)
            result = import_recipe_bundle(conn, [_recipe("Toast", [])], [])
            names = [r["name"] for r in _db.recipe_list(conn, include_archived=True)]
        assert (result["recipes_created"], result["recipes_reused"], names) == (0, 1, ["Toast"])

    def test_description_and_ingredient_notes_come_through(self) -> None:
        with _db.get_db() as conn:
            _make_food(conn, 1, "Oats")
            oats = {"name": "Oats", "data_type": "Foundation", "brand": None, "serving_size": None,
                    "serving_unit": None, "notes": None, "portions": [], "nutrients": {"calories": 100.0}}
            base = _recipe("Base", [])
            bowl = _recipe("Bowl", [
                {**_ing("Oats", 40.0, "40 g"), "notes": "rolled"},
                {**_ing("Base", 1.0, "1 serving", sub=True), "notes": "warm"},
            ], description="Morning bowl")
            import_recipe_bundle(conn, [base, bowl], [oats])
            bowl_id = {r["name"]: r["id"] for r in _db.recipe_list(conn)}["Bowl"]
            notes = [i["notes"] for i in _db.recipe_get_ingredients(conn, bowl_id)]
            description = _db.recipe_get(conn, bowl_id)["description"]
        assert (description, notes) == ("Morning bowl", ["rolled", "warm"])


class TestRowNumbersMatchTheSpreadsheet:
    """Row 1 is the header, so the first recipe or food is row 2, as a
    spreadsheet shows it (both importers counted from 1 until 2026-12-02)."""

    def test_recipes_csv(self) -> None:
        recipes, warnings = parse_recipes_csv("recipe_name,servings\nSoup,lots\n")
        assert warnings == ["Row 2 ('Soup'): 'servings' value 'lots' is not a number — defaulting to 1."]

    def test_recipes_csv_without_its_name_column(self) -> None:
        assert parse_recipes_csv("name\nSoup\n") == ([], ["CSV has no 'recipe_name' column — nothing to import."])

    def test_foods_csv(self) -> None:
        _foods, warnings = parse_foods_csv("name,calories\n,5\n")
        assert "Row 2: missing 'name' — skipped." in warnings

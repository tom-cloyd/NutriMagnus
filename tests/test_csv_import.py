"""
Tests for numa_app/services/csv_import.py — Food Cache CSV import parsing.
"""
import csv
import io
import json

from numa_app.services.csv_export import CSV_COLUMNS, foods_to_csv
from numa_app.services.csv_import import parse_foods_csv


def _row(**overrides) -> str:
    fields = {k: "" for k in CSV_COLUMNS}
    fields.update(overrides)
    header = ",".join(CSV_COLUMNS)
    from csv import writer
    import io
    buf = io.StringIO()
    w = writer(buf)
    w.writerow([fields[k] for k in CSV_COLUMNS])
    return header + "\r\n" + buf.getvalue()


class TestParseFoodsCsv:
    def test_valid_row_parses(self):
        content = _row(name="Test Bar", protein_g="5.0", calories="120")
        valid, warnings = parse_foods_csv(content)
        assert len(valid) == 1
        assert valid[0]["name"] == "Test Bar"
        assert valid[0]["nutrients"]["protein_g"] == 5.0
        assert valid[0]["nutrients"]["calories"] == 120.0
        assert not warnings

    def test_missing_name_column_returns_no_rows(self):
        valid, warnings = parse_foods_csv("a,b,c\n1,2,3\n")
        assert valid == []
        assert any("name" in w for w in warnings)

    def test_row_missing_name_is_skipped_with_warning(self):
        content = _row(name="", protein_g="5.0")
        valid, warnings = parse_foods_csv(content)
        assert valid == []
        assert any("missing 'name'" in w for w in warnings)

    def test_row_with_no_nutrients_is_skipped_with_warning(self):
        content = _row(name="Empty Food")
        valid, warnings = parse_foods_csv(content)
        assert valid == []
        assert any("no usable nutrient values" in w for w in warnings)

    def test_non_numeric_nutrient_dropped_but_row_kept(self):
        content = _row(name="Test Food", protein_g="not-a-number", calories="100")
        valid, warnings = parse_foods_csv(content)
        assert len(valid) == 1
        assert "protein_g" not in valid[0]["nutrients"]
        assert valid[0]["nutrients"]["calories"] == 100.0
        assert any("protein_g" in w and "not a number" in w for w in warnings)

    def test_unknown_column_is_reported_once(self):
        content = "name,mystery_col,calories\nFoo,xyz,100\n"
        valid, warnings = parse_foods_csv(content)
        assert len(valid) == 1
        assert any("mystery_col" in w for w in warnings)

    def test_portions_json_round_trips(self):
        portions = [{"description": "1 bar", "gram_weight": 40.0}]
        content = _row(name="Test Bar", calories="100", portions=json.dumps(portions))
        valid, warnings = parse_foods_csv(content)
        assert valid[0]["portions"] == portions
        assert not warnings

    def test_malformed_portions_json_ignored_with_warning(self):
        content = _row(name="Test Bar", calories="100", portions="not json")
        valid, warnings = parse_foods_csv(content)
        assert valid[0]["portions"] == []
        assert any("not valid JSON" in w for w in warnings)

    def test_portion_missing_gram_weight_skipped(self):
        portions = [{"description": "1 bar"}]
        content = _row(name="Test Bar", calories="100", portions=json.dumps(portions))
        valid, warnings = parse_foods_csv(content)
        assert valid[0]["portions"] == []
        assert any("malformed portion" in w for w in warnings)

    def test_own_fdc_id_column_is_ignored_not_an_error(self):
        content = _row(name="Test Bar", calories="100", fdc_id="999999")
        valid, warnings = parse_foods_csv(content)
        assert len(valid) == 1
        assert "fdc_id" not in valid[0]
        assert not any("fdc_id" in w for w in warnings)

    def test_round_trips_through_foods_to_csv(self):
        row = {
            "fdc_id": 1, "name": "Round Trip Food", "data_type": "Foundation",
            "brand": None, "serving_size": None, "serving_unit": None,
            "notes": None, "nutrients_json": json.dumps({"calories": 50.0, "protein_g": 2.0}),
            "portions_json": json.dumps([{"description": "1 cup", "gram_weight": 120.0}]),
        }
        content = foods_to_csv([row])
        valid, warnings = parse_foods_csv(content)
        assert not warnings
        assert len(valid) == 1
        assert valid[0]["name"] == "Round Trip Food"
        assert valid[0]["nutrients"] == {"calories": 50.0, "protein_g": 2.0}
        assert valid[0]["portions"] == [{"description": "1 cup", "gram_weight": 120.0}]


def test_compare_csv_has_a_column_per_item_and_a_row_per_nutrient() -> None:
    """Compare's CSV download (csv_export.compare_to_csv): untested anywhere
    until the 2026-12-02 mutation round."""
    from numa_app.services import csv_export
    entries = [{"name": "Oats", "basis_label": "40 g"}, {"name": "Rice"}]
    groups = [{"name": "Macros", "rows": [
        {"label": "Protein", "unit": "g", "cells": [{"value": 13.5}, {"value": None}]},
        {"label": "Fat", "unit": "g", "cells": [{"value": 0}, {"value": 0.3}]},
    ]}]
    rows = list(csv.reader(io.StringIO(csv_export.compare_to_csv(entries, groups))))
    assert rows == [
        ["Nutrient", "Unit", "Oats (40 g)", "Rice (100 g)"],
        ["Macros"],
        ["Protein", "g", "13.5", ""],
        ["Fat", "g", "0", "0.3"],
    ]


# ── parse_food_row() / parse_foods_csv() whole output (mutation round
# 2026-12-02: most fields, the "User Drafted" default and every warning's
# wording were unpinned). ───────────────────────────────────────────────

def test_a_food_row_every_field_and_warning() -> None:
    from numa_app.services.csv_import import parse_food_row
    warnings: list[str] = []
    row = {"name": " Granola ", "brand": " Acme ", "serving_size": "40", "serving_unit": " g ",
           "notes": " crunchy ", "data_type": "", "protein_g": "10", "fat_g": "lots",
           "portions": json.dumps([{"description": "1 cup", "gram_weight": "120"}, {"description": "x"},
                                   {"description": "bowl", "gram_weight": "big"}])}
    assert parse_food_row(5, row, warnings) == {
        "name": "Granola", "data_type": "User Drafted", "brand": "Acme", "serving_size": 40.0,
        "serving_unit": "g", "notes": "crunchy", "nutrients": {"protein_g": 10.0},
        "portions": [{"description": "1 cup", "gram_weight": 120.0}],
    }
    assert warnings == [
        "Row 5 ('Granola'): 'fat_g' value 'lots' is not a number — skipped.",
        "Row 5 ('Granola'): skipped a malformed portion entry.",
        "Row 5 ('Granola'): skipped a portion with a non-numeric gram_weight.",
    ]


def test_a_food_row_blank_fields_and_bad_cells() -> None:
    from numa_app.services.csv_import import parse_food_row
    warnings: list[str] = []
    f = parse_food_row(3, {"name": "Tea", "data_type": "SR Legacy", "serving_size": "a cup",
                           "calories": "1", "portions": "not json"}, warnings)
    assert (f["data_type"], f["brand"], f["serving_size"], f["serving_unit"], f["notes"], f["portions"]) == (
        "SR Legacy", None, None, None, None, [])
    assert warnings == ["Row 3 ('Tea'): 'portions' is not valid JSON — ignored.",
                        "Row 3 ('Tea'): 'serving_size' value 'a cup' is not a number — ignored."]
    warnings.clear()
    assert parse_food_row(4, {"name": "Air", "portions": "{}"}, warnings) is None
    assert warnings == ["Row 4 ('Air'): 'portions' is not a list — ignored.",
                        "Row 4 ('Air'): no usable nutrient values — skipped."]


def test_a_foods_file_without_a_name_column_or_with_unknown_columns() -> None:
    assert parse_foods_csv("food,calories\nX,1\n") == ([], ["CSV has no 'name' column — nothing to import."])
    foods, warnings = parse_foods_csv("name,calories,hue,shape\nTea,1,brown,round\n")
    assert [f["name"] for f in foods] == ["Tea"]
    assert warnings == ["Ignoring unrecognized column(s): hue, shape"]


def test_a_food_record_every_field(db_conn) -> None:
    """csv_export.food_record(): one cached food as its CSV row (shared by
    the Food Cache export and the share file)."""
    from numa_app.services.csv_export import food_record
    import db as _db
    _db.cache_food(db_conn, 1, "Granola", "Branded", "Acme", 40.0, "g", {"protein_g": 10.0, "unknown_x": 3},
                   [{"description": "1 cup", "gram_weight": 120.0}], notes="crunchy")
    _db.cache_food(db_conn, 2, "Tea", None, None, None, None, {}, None)
    granola, tea = (food_record(_db.get_cached_food(db_conn, i)) for i in (1, 2))
    assert granola == {"fdc_id": 1, "name": "Granola", "data_type": "Branded", "brand": "Acme",
                       "serving_size": 40.0, "serving_unit": "g", "notes": "crunchy",
                       "portions": '[{"description": "1 cup", "gram_weight": 120.0}]', "protein_g": 10.0}
    assert tea == {"fdc_id": 2, "name": "Tea", "data_type": "", "brand": "", "serving_size": "",
                   "serving_unit": "", "notes": "", "portions": "[]"}


def test_an_imported_food_is_a_new_custom_food_with_every_field(db_conn) -> None:
    from numa_app.services.csv_import import _create_food
    import db as _db
    fid = _create_food(db_conn, {"name": "Granola", "data_type": "Branded", "brand": "Acme",
                                 "serving_size": 40.0, "serving_unit": "g", "notes": "crunchy",
                                 "nutrients": {"protein_g": 10.0},
                                 "portions": [{"description": "1 cup", "gram_weight": 120.0}]})
    row = _db.get_cached_food(db_conn, fid)
    assert fid < 0 and row["user_drafted"] == 1
    assert (row["name"], row["data_type"], row["brand"], row["serving_size"], row["serving_unit"], row["notes"]) == (
        "Granola", "Branded", "Acme", 40.0, "g", "crunchy")
    assert (json.loads(row["nutrients_json"]), json.loads(row["portions_json"])) == (
        {"protein_g": 10.0}, [{"description": "1 cup", "gram_weight": 120.0}])

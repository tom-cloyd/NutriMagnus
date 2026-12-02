"""food_protein.food_protein_quality(): a food's DIAAS and DCP per 100 g for
the Food Cache / My Pantry / Archived lists, worked out from its own amino
acids when it has them, otherwise a flagged estimate."""
from __future__ import annotations

import diaas as _diaas
from numa_app.services.food_protein import food_protein_quality
from tests.conftest import SAMPLE_NUTRIENTS


def test_computed_from_the_foods_own_amino_acids_as_a_meal_would_be(db_conn) -> None:
    meal = _diaas.meal_level_diaas(
        [{"food_name": "Chicken breast", "nutrients_100g": SAMPLE_NUTRIENTS, "grams": 100.0}], db_conn)
    got = food_protein_quality("Chicken breast", SAMPLE_NUTRIENTS, None, db_conn)
    assert got["source"] == "computed"
    assert got["diaas"] == meal["diaas"]
    assert got["dcp_100g"] == meal["digestible_complete_protein_g"]


def test_a_saved_estimate_is_ignored_when_the_food_has_amino_acids(db_conn) -> None:
    """Meals ignore it too, and the list must agree with them."""
    got = food_protein_quality("Chicken breast", SAMPLE_NUTRIENTS, 0.30, db_conn)
    assert got["source"] == "computed" and got["diaas"] != 0.30


def test_no_amino_acids_uses_the_saved_estimate_then_the_table() -> None:
    nuts = {"protein_g": 9.0, "calories": 116}
    saved = food_protein_quality("Lentils, boiled", nuts, 0.6)
    assert saved == {"diaas": 0.6, "dcp_100g": 9.0 * 0.6, "source": "saved"}
    table = food_protein_quality("Lentils, boiled", nuts)
    assert table["source"] == "table" and table["diaas"] == 0.75
    assert abs(table["dcp_100g"] - 9.0 * 0.75) < 1e-9
    # A DIAAS over 1.0 counts as 1.0 for DCP.
    assert food_protein_quality("Mystery", nuts, 1.2)["dcp_100g"] == 9.0


def test_nothing_known_and_supplements_give_no_figure() -> None:
    none = {"diaas": None, "dcp_100g": None, "source": None}
    assert food_protein_quality("Zzyzx widget", {"protein_g": 3.0}) == none
    assert food_protein_quality("Chicken breast", SAMPLE_NUTRIENTS, is_supplement=True) == none

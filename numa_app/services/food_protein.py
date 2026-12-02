"""
food_protein.py — one food's DIAAS and digestible complete protein (DCP) per
100 g, for the Food Cache, My Pantry and Archived lists, saying where each
figure came from so the lists can flag an estimate.

Three sources, best first:
- "computed": the food has amino acid data, so both figures are worked out
  from it by diaas.meal_level_diaas(), exactly as a meal containing 100 g of
  the food would be. A saved DIAAS annotation is not used then: meals ignore
  it too, and the list must agree with them.
- "saved": no amino acid data, but you saved a DIAAS estimate (Annotate).
- "table": no amino acid data and no saved estimate; usda.get_diaas()'s
  keyword reference table matched the name.
For "saved" and "table", DCP per 100 g = protein × min(DIAAS, 1.0): an
estimate, which meal and day totals never use (they count only foods with
amino acid data).

Cheap (about 0.05 ms a food), so it's computed each time a list is shown,
never stored. Reads only.
Docs: README-numa-documentation.md, Architecture: "numa_app/services/food_protein.py"; user-manual.md #cached
"""
from __future__ import annotations

import diaas as _diaas
import usda as _usda


def food_protein_quality(name: str, nutrients: dict, saved_diaas: float | None = None,
                         conn=None, is_supplement: bool = False) -> dict:
    """{"diaas", "dcp_100g", "source"} for one food's per-100 g nutrient dict.

    source is "computed", "saved", "table" or None (no figure at all). A
    supplement gets nothing: it's never scored for protein quality.
    """
    none = {"diaas": None, "dcp_100g": None, "source": None}
    if is_supplement:
        return none
    protein = nutrients.get("protein_g")
    if _usda.has_confirmed_aa_data(nutrients):
        r = _diaas.meal_level_diaas(
            [{"food_name": name, "nutrients_100g": nutrients, "grams": 100.0}], conn)
        if r.get("diaas") is not None:
            return {"diaas": r["diaas"], "dcp_100g": r["digestible_complete_protein_g"],
                    "source": "computed"}
    if saved_diaas is not None:
        diaas, source = float(saved_diaas), "saved"
    else:
        diaas, source = _usda.get_diaas(name), "table"
        if diaas is None:
            return none
    dcp = protein * min(diaas, 1.0) if protein is not None else None
    return {"diaas": diaas, "dcp_100g": dcp, "source": source}

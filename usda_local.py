"""
usda_local.py — NuMa's bundled, offline copy of USDA FoodData Central's SR
Legacy and Foundation Foods (usda_data.json, built by
scripts/build_usda_data.py): about 8,200 foods, most with amino acid data.

Unlike CoFID, AFCD and CIQUAL (static_source_lookup.py), these foods keep
their real FDC ids, and each record is what usda.parse_food() makes of
USDA's own data. So a food taken from here is the same food, with the same
values and portions, as one fetched from the USDA API: it caches under the
same id, shows as U<id>, and a later Refresh from USDA finds it.

These foods never come from the network: usda.get_food_detail() answers
from here for any id in the table (only Branded and other USDA foods go to
the API), and food search (web/backend.py _fetch_usda_candidates) asks the
API for Branded foods only, taking SR Legacy and Foundation from
search_foods() here. Foods rich in… (numa_app/services/rich_in.py) ranks
all of them. The only network step left for them is the quarterly check
for a newer Foundation release (scripts/build_usda_data.py --check).

The whole file is loaded once, on first use, and kept for the life of the
process; with no file (a source checkout that hasn't run the build script)
everything here finds nothing rather than failing.

Docs: README-numa-documentation.md, Architecture: "usda_local.py — bundled USDA SR Legacy and Foundation Foods"
"""
from __future__ import annotations

import json
from pathlib import Path

_DATA_PATH = Path(__file__).parent / "usda_data.json"
_data_cache: dict | None = None
_index_cache: dict[int, dict] | None = None


def _data() -> dict:
    global _data_cache
    if _data_cache is None:
        if _DATA_PATH.exists():
            _data_cache = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
        else:
            _data_cache = {"sources": {}, "foods": []}
    return _data_cache


def _index() -> dict[int, dict]:
    global _index_cache
    if _index_cache is None:
        _index_cache = {f["fdc_id"]: f for f in _data()["foods"]}
    return _index_cache


def sources() -> dict:
    """Which releases the table was built from: {"sr_legacy": "2018-04",
    "foundation": "2026-10-29"} ({} when there's no table)."""
    return dict(_data().get("sources") or {})


def has(fdc_id: int) -> bool:
    return fdc_id in _index()


def category_of(fdc_id: int) -> str | None:
    """USDA's food group for a food in the table ("Beef Products"), else None."""
    rec = _index().get(fdc_id)
    return rec.get("category") if rec else None


def all_foods() -> list[dict]:
    """Every food: {fdc_id, name, data_type, category, nutrients, portions}.
    The table's own dicts: read, don't modify."""
    return _data()["foods"]


def all_names() -> list[str]:
    return [f["name"] for f in all_foods()]


def get_food_detail_by_id(fdc_id: int) -> dict | None:
    """The food in usda.get_food_detail()'s shape, or None if not in the table."""
    rec = _index().get(fdc_id)
    if rec is None:
        return None
    return {
        "fdcId":            rec["fdc_id"],
        "name":             rec["name"],
        "dataType":         rec["data_type"],
        "brand":            None,
        "servingSize":      None,
        "servingUnit":      None,
        "householdServing": None,
        "nutrients":        dict(rec["nutrients"]),
        "portions":         [dict(p) for p in rec.get("portions") or []],
        "category":         rec.get("category"),
    }


def search_foods(query: str, page_size: int = 25) -> list[dict]:
    """Name search, in usda.search_foods()'s result shape (fdcId, description,
    dataType, ...), best first by search_ranking.relevance_key(). Like the
    USDA API search it replaces for these foods: foods with every query word
    when there are any, else those within one word of the best match.
    A word counts at the start of a word in the name (search_ranking.word_in_name).
    page_size 0 = no cap."""
    from numa_app.services.search_ranking import relevance_key, word_in_name
    words = query.lower().split()
    if not words:
        return []
    scored = []
    for rec in all_foods():
        low = rec["name"].lower()
        n = sum(1 for w in words if word_in_name(w, low))
        if n:
            scored.append((n, rec))
    if not scored:
        return []
    best = max(n for n, _rec in scored)
    need = len(words) if best == len(words) else max(1, best - 1)
    hits = [rec for n, rec in scored if n >= need]
    hits.sort(key=lambda r: relevance_key(r["name"], query, "usda", r["data_type"]))
    if page_size:
        hits = hits[:page_size]
    return [{"fdcId": r["fdc_id"], "description": r["name"], "dataType": r["data_type"],
             "brandOwner": None, "brandName": None} for r in hits]

"""
rich_in.py — "Foods rich in…": rank foods by how much of one nutrient they
have, per 100 kcal or per 100 g.

Two pools, ranked separately and shown in this order: the user's own Food
Cache, then the bundled tables: USDA's SR Legacy and Foundation Foods
(usda_local.py) and the national tables CoFID, CIQUAL and AFCD
(static_source_lookup.py), about 16,000 foods in all, offline. A bundled
food already in the cache is listed only with the cache.

Per 100 kcal (the default) favors foods that bring the nutrient without
many calories, so it suits "what should I eat more of"; per 100 g favors
dense foods. Per 100 kcal skips foods with under MIN_KCAL_PER_100G, where
dividing by a near-zero calorie count turns a trace into a huge figure
(tea, water, black coffee). It's not offered for calories themselves.

hide_concentrated drops foods nobody eats by the 100 g — dried herbs and
spices, powders and mixes as sold, stock cubes, yeast extract, dried
seaweed, supplements — which otherwise fill the top of most lists. None of
the national tables has a food-category field, so it reads the name
(is_concentrated()); a USDA food also goes by its category
(CONCENTRATED_CATEGORIES). A cached food marked as a supplement is always left
out: it's stored per tablet, not per 100 g (supplements.py), so its figures
can't be ranked against foods.

Read-only: nothing here writes. Docs: README-numa-documentation.md, Architecture: "numa_app/services/rich_in.py — Foods rich in…"
"""
from __future__ import annotations

import json
import re

import usda as _usda
from numa_app.services import diet_filter as _diet

BASES = ("kcal", "g")
MIN_KCAL_PER_100G = 10.0

# Wording that describes the food as eaten, which keeps it in whatever else
# the name says: "made up with milk", "from concentrate", "soaked", "boiled"
# (dried beans), "stock cubes, made up with water".
_AS_EATEN = re.compile(
    r"\b(made up|reconstituted|as served|as consumed|prepared|diluted|boiled|cooked|"
    r"soaked|stewed|simmered|with water|with milk|in water|from|added \w+ powder)\b", re.I)
# Milk powder ("Milk, dry, nonfat", "Milk powder, skimmed") is an everyday
# food, never hidden, though "powder" and "instant" would otherwise hide it.
# Milk shake powder and baby milk (formula) aren't this.
_MILK_POWDER = re.compile(
    r"^(?:(?:cow'?s |goat'?s )?(?:milk|buttermilk)(?! shake)\b.*\b(?:dry|dried|powder|powdered)\b"
    r"|(?:dry|dried|powdered) milk\b)", re.I)
# Concentrated wherever it appears in the name.
_ANYWHERE = re.compile(
    r"\b(marmite|vegemite|bovril|stock cubes?|bouillon cubes?|gravy granules|baking powder|"
    r"bicarbonate|cream of tartar|gelatine|gelatin|supplements?|curry powder|five spice|"
    r"spirulina|chlorella|brewer'?s yeast|nutritional yeast|chewing gum|royal jelly|"
    r"pollen|psyllium|shrimp paste|paste, shrimp|tablets?|leavening agents?)\b"
    # an extract, unless it's only an ingredient ("soft drink with tea extract")
    r"|(?<!with )\b\w+ extract\b|, (\w+ )?extract\b", re.I)
# Concentrated when it's what the food is (the head of its name, see
# _head()): "Cumin, seed" but not "Gouda cheese, with cumin seed".
_SPICE_HEAD = re.compile(
    r"\b(spices?|seasonings?|garam masala|cumin|caraway|cayenne|cloves|nutmeg|mace|"
    r"allspice|cardamom|saffron|paprika|cinnamon(?! (buns?|rolls?|toast|bread|swirl))|aniseed|anise seeds?|star anise|sumac|"
    r"nigella|bay,? leaf|bay,? leaves|"
    r"(celery|dill|fennel|fenugreek|coriander|mustard|poppy),? seeds?|"
    r"seeds?, (celery|dill|fennel|fenugreek|coriander|mustard|poppy)|"
    r"(wheat|rice|oat) bran(?! oil)|bran, (wheat|rice|oat))\b"
    r"|^(salt|yeast)( |,|$)", re.I)
# Concentrated anywhere unless the name says it's made up / cooked.
_UNLESS_EATEN = re.compile(
    r"\b(powder|powdered|dehydrated|dry mix|freeze[- ]dried|granules|concentrate|instant)\b", re.I)
# Herbs, seaweeds and vegetables at the head of the name: concentrated when
# dried or ground (fresh parsley or seaweed salad is eaten by the handful).
_HERB_HEAD = re.compile(
    r"\b(basil|chervil|chilli|chili|chives?|coriander|curry|dill|fenugreek|ginger|"
    r"marjoram|mint|oregano|parsley|pepper, (black|white)|(black|white) pepper|"
    r"peppercorns?|rosemary|sage|savory|tarragon|thyme|turmeric|herbs?|herbes|"
    r"seaweeds?|nori|kelp|wakame|kombu|dulse|laver|sea lettuce|sea belt|agar|"
    r"carragheen|arame|hijiki|moringa|spinach|garlic|onions?|tomato(es)?|mushrooms?|peppers?|"
    r"radish(es)?)\b", re.I)
_DRIED_OR_GROUND = re.compile(r"\b(dried|dry|ground|powder|flakes)\b", re.I)
# A first part of a name too general to say what the food is on its own:
# "Seed, poppy", "Pepper, black, ground", "Seaweed, nori, dried".
_GENERIC_FIRST = {"seed", "seeds", "seaweed", "spice", "spices", "pepper", "bay",
                  "herbs", "bran", "spread", "mushroom", "mushrooms"}
# A second part that only says which form of the first it is: "Fennel, seed".
_FORM_SECOND = {"seed", "seeds", "leaf", "leaves"}


def _head(name: str) -> str:
    """The part of a name that says what the food is: up to the first comma,
    or the first two parts when the first is general (_GENERIC_FIRST) or
    the second only names a form of it (_FORM_SECOND)."""
    parts = name.split(",")
    if len(parts) > 1 and (parts[0].strip().lower() in _GENERIC_FIRST
                           or parts[1].strip().lower() in _FORM_SECOND):
        return parts[0] + "," + parts[1]
    return parts[0]


def is_concentrated(name: str) -> bool:
    """True for a food name that reads as something eaten a pinch or a
    spoonful at a time, not by the 100 g (see the module docstring)."""
    name = (name or "").strip()
    if _AS_EATEN.search(name) or _MILK_POWDER.search(name):
        return False
    if _ANYWHERE.search(name) or _UNLESS_EATEN.search(name):
        return True
    head = _head(name)
    return bool(_SPICE_HEAD.search(head)
                or (_HERB_HEAD.search(head) and _DRIED_OR_GROUND.search(name)))


def choices() -> list[tuple[str, str]]:
    """(key, "Label (unit)") for every nutrient that can be ranked by."""
    from numa_app.services.meal_list_columns import plot_nutrient_choices
    return plot_nutrient_choices()


def _number(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def score(nutrients: dict, key: str, basis: str) -> float | None:
    """The amount of `key` per 100 kcal or per 100 g, or None when the food
    can't be ranked that way (no value, a zero, or too few calories)."""
    amount = _number(nutrients.get(key))
    if amount is None or amount <= 0:
        return None
    if basis == "g" or key == "calories":
        return amount
    kcal = calories(nutrients)
    if kcal is None or kcal < MIN_KCAL_PER_100G:
        return None
    return amount * 100.0 / kcal


def calories(nutrients: dict) -> float | None:
    """kcal per 100 g: the food's own figure, else estimated from its protein,
    carbs and fat (energy_check.atwater_estimate) — some USDA Foundation foods
    have none, and caching one fills it the same way."""
    kcal = _number(nutrients.get("calories"))
    if kcal is None:
        from numa_app.services.energy_check import atwater_estimate
        kcal = atwater_estimate(nutrients)
    return kcal


# USDA's own categories (usda_local.py records carry one; the other tables
# have none) whose foods the hide box leaves out: spices and herbs, and baby
# foods, mostly cereals and formula weighed dry. A dried vegetable is left
# out too (VEGETABLE_CATEGORY plus "dried" in its name), like dried herbs.
CONCENTRATED_CATEGORIES = frozenset({"Spices and Herbs", "Baby Foods"})
VEGETABLE_CATEGORY = "Vegetables and Vegetable Products"

# An amino acid figure over this share of the food's protein can't be right
# (the most any one makes up is about an eighth, leucine in corn). USDA's
# 2026 Foundation Foods give mushrooms several times that; implausible()
# keeps such figures out of the ranking.
MAX_AA_SHARE_OF_PROTEIN = 0.2


def hidden_by_filter(food: dict) -> bool:
    """What the hide box leaves out: is_concentrated() by name, or a USDA
    category above."""
    name, category = food.get("name") or "", food.get("category")
    if category in CONCENTRATED_CATEGORIES:
        return True
    return is_concentrated(name) or (category == VEGETABLE_CATEGORY and not _AS_EATEN.search(name)
                                     and bool(_DRIED_OR_GROUND.search(name)))


def implausible(nutrients: dict, key: str) -> bool:
    """True when `key` is an amino acid whose figure can't be right: more
    than MAX_AA_SHARE_OF_PROTEIN of the food's protein, or no protein figure
    to check it against."""
    if not key.startswith("aa_"):
        return False
    amount, protein = _number(nutrients.get(key)), _number(nutrients.get("protein_g"))
    return amount is not None and amount > 0 and (not protein or amount > MAX_AA_SHARE_OF_PROTEIN * protein)


def _words_match(name: str, words: list[str]) -> bool:
    low = name.lower()
    return all(w in low for w in words)


def rank(foods: list[dict], key: str, basis: str, *, limit: int,
         hide_concentrated: bool = True, name_words: list[str] | None = None,
         skipped: list[dict] | None = None, diet_pref: str = "all") -> list[dict]:
    """The `limit` foods with the most `key`, best first. Each food is a
    dict with at least fdc_id, name and nutrients (per 100 g), plus an
    optional is_supplement; each result is that dict plus `score` (per
    100 kcal or 100 g), `per_100g` and `kcal`. Foods left out because their
    figure can't be right (implausible()) are appended to `skipped`, if given.
    diet_pref ("all", "vegetarian", "plant_only") leaves out foods that don't
    fit it (diet_filter.kind(), from the name and a USDA food's group)."""
    words = [w.lower() for w in (name_words or []) if w]
    out = []
    for food in foods:
        name = food.get("name") or ""
        if words and not _words_match(name, words):
            continue
        if food.get("is_supplement") or (hide_concentrated and hidden_by_filter(food)):
            continue
        if diet_pref != "all" and not _diet.allowed(_diet.kind(name, food.get("category")), diet_pref):
            continue
        nutrients = food.get("nutrients") or {}
        if implausible(nutrients, key):
            if skipped is not None:
                skipped.append(food)
            continue
        s = score(nutrients, key, basis)
        if s is None:
            continue
        out.append({**food, "score": s, "per_100g": _number(nutrients.get(key)),
                    "kcal": calories(nutrients)})
    out.sort(key=lambda r: (-r["score"], r["name"].lower()))
    return out[:limit]


def cache_foods(rows) -> list[dict]:
    """Food Cache rows (db.list_cached_foods) in rank()'s shape."""
    foods = []
    for r in rows:
        try:
            nutrients = json.loads(r["nutrients_json"] or "{}")
        except (TypeError, ValueError):
            nutrients = {}
        foods.append({"fdc_id": r["fdc_id"], "name": r["name"], "nutrients": nutrients,
                      "is_supplement": bool(r["is_supplement"]), "data_type": r["data_type"] or ""})
    return foods


def unit_of(key: str) -> str:
    return _usda.nutrient_label(key)[1]

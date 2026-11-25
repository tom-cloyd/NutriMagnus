"""
usda_api.py — USDA FoodData Central HTTP client for numa.

Handles API key management, food search, and detail fetching.
Called via usda.py which re-exports everything as usda.<name>.
Docs: README-numa-documentation.md, Architecture: "usda_api.py — USDA HTTP client"
"""
import json
import pathlib
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

import platform_utils as _platform_utils

_CONFIG_FILE = pathlib.Path.home() / ".config" / "numa" / "config.json"
_BASE_URL = "https://api.nal.usda.gov/fdc/v1"

# Core macro keys — used to detect a USDA response that came back with some
# nutrients but no proximates at all (get_food_detail()'s abridged retry) and
# to flag such a food for the user (usda_nutrients.has_macro_data()).
CORE_MACRO_KEYS: set[str] = {"calories", "protein_g", "carbs_g", "fat_g"}

# Nutrients we extract from USDA responses, keyed by USDA nutrient ID.
# Value is (our_key, display_label, unit).
NUTRIENT_MAP: dict[int, tuple[str, str, str]] = {
    # Macros
    1008: ("calories",          "Calories",           "kcal"),
    1003: ("protein_g",         "Protein",            "g"),
    1005: ("carbs_g",           "Carbohydrate",       "g"),
    1004: ("fat_g",             "Total Fat",          "g"),
    1079: ("fiber_g",           "Fiber",              "g"),
    1063: ("sugar_g",           "Sugars",             "g"),
    1258: ("saturated_fat_g",   "Saturated Fat",      "g"),
    1292: ("mono_fat_g",        "Monounsaturated Fat","g"),
    1293: ("poly_fat_g",        "Polyunsaturated Fat","g"),
    # Total water (moisture). Split into "from drinks" / "from food" only when
    # meals and recipes are totalled — see numa_app/services/water.py.
    1051: ("water_g",           "Water",              "g"),
    1404: ("omega3_ala_mg",     "ALA (omega-3)",      "mg"),
    1278: ("omega3_epa_mg",     "EPA (omega-3)",      "mg"),
    1272: ("omega3_dha_mg",     "DHA (omega-3)",      "mg"),
    1269: ("omega6_la_mg",      "Linoleic (omega-6)", "mg"),
    # Minerals
    1087: ("calcium_mg",        "Calcium",            "mg"),
    1089: ("iron_mg",           "Iron",               "mg"),
    1090: ("magnesium_mg",      "Magnesium",          "mg"),
    1091: ("phosphorus_mg",     "Phosphorus",         "mg"),
    1092: ("potassium_mg",      "Potassium",          "mg"),
    1093: ("sodium_mg",         "Sodium",             "mg"),
    1095: ("zinc_mg",           "Zinc",               "mg"),
    1100: ("iodine_mcg",        "Iodine",             "mcg"),
    1103: ("selenium_mcg",      "Selenium",           "mcg"),
    # Vitamins
    1106: ("vitamin_a_mcg",     "Vitamin A",          "mcg RAE"),
    1162: ("vitamin_c_mg",      "Vitamin C",          "mg"),
    1114: ("vitamin_d_mcg",     "Vitamin D",          "mcg"),
    1109: ("vitamin_e_mg",      "Vitamin E",          "mg"),
    # 1185 = phylloquinone (K1), the vitamin K the RDA/AI is based on and the
    # form plant foods carry. Until 2026-10-14 this read 1183, menaquinone-4
    # (a K2 form, mostly in animal foods) — so spinach came through with no
    # vitamin K at all. NUTRIENT_NUMBER_MAP's "430" was always phylloquinone.
    # Foods cached before then are corrected by numa_app/services/vitamin_k_repair.py.
    1185: ("vitamin_k_mcg",     "Vitamin K",          "mcg"),
    1165: ("thiamin_mg",        "Thiamin (B1)",        "mg"),
    1166: ("riboflavin_mg",     "Riboflavin (B2)",     "mg"),
    1167: ("niacin_mg",         "Niacin (B3)",         "mg"),
    1175: ("b6_mg",             "Vitamin B6",          "mg"),
    1177: ("folate_mcg",        "Folate (B9)",         "mcg"),
    1178: ("b12_mcg",           "Vitamin B12",         "mcg"),
    # Phytonutrients / bioactive compounds
    1107: ("beta_carotene_mcg", "Beta-carotene",      "mcg"),
    1108: ("alpha_carotene_mcg","Alpha-carotene",     "mcg"),
    1122: ("lycopene_mcg",      "Lycopene",           "mcg"),
    1123: ("lutein_zeaxanthin_mcg", "Lutein+Zeaxanthin", "mcg"),
    1180: ("choline_mg",        "Choline",            "mg"),
    1285: ("beta_sitosterol_mg","Beta-sitosterol",    "mg"),
    1340: ("isoflavones_mg",    "Isoflavones",        "mg"),
    # Amino acids (essential)
    1210: ("aa_tryptophan_g",   "Tryptophan",         "g"),
    1211: ("aa_threonine_g",    "Threonine",          "g"),
    1212: ("aa_isoleucine_g",   "Isoleucine",         "g"),
    1213: ("aa_leucine_g",      "Leucine",            "g"),
    1214: ("aa_lysine_g",       "Lysine",             "g"),
    1215: ("aa_methionine_g",   "Methionine",         "g"),
    1216: ("aa_cystine_g",      "Cystine",            "g"),
    1217: ("aa_phenylalanine_g","Phenylalanine",      "g"),
    1218: ("aa_tyrosine_g",     "Tyrosine",           "g"),
    1219: ("aa_valine_g",       "Valine",             "g"),
    1221: ("aa_histidine_g",    "Histidine",          "g"),
}

# Nutrients numa works out itself when it totals meals, recipes and days —
# never stored on a food, so not in NUTRIENT_MAP (imports, CSV and the food
# editor ignore them). key -> (label, unit), like NUTRIENT_MAP's values.
# Water's split: see numa_app/services/water.py.
DERIVED_NUTRIENTS: dict[str, tuple[str, str]] = {
    "water_drinks_g": ("Water from drinks", "g"),
    "water_food_g":   ("Water from food",   "g"),
}

# USDA's food/{fdcId} detail endpoint 404s for a subset of otherwise-valid,
# searchable FDC records (a USDA API bug, confirmed against several Foundation
# foods — not predictable from dataType or ID range). get_food_detail() retries
# those with format=abridged, which works for the same records but reports
# nutrients under a completely different "nutrient number" scheme (e.g. "501"
# for Tryptophan) than the nutrient.id scheme NUTRIENT_MAP is keyed on (1210
# for Tryptophan) — the two ID spaces are unrelated and must not be conflated.
# Values below were confirmed empirically against live abridged responses.
NUTRIENT_NUMBER_MAP: dict[str, str] = {
    "208": "calories",
    "203": "protein_g",
    "205": "carbs_g",
    "204": "fat_g",
    "291": "fiber_g",
    "269.3": "sugar_g",
    "606": "saturated_fat_g",
    "645": "mono_fat_g",
    "646": "poly_fat_g",
    "255": "water_g",
    "851": "omega3_ala_mg",
    "629": "omega3_epa_mg",
    "621": "omega3_dha_mg",
    "675": "omega6_la_mg",
    "301": "calcium_mg",
    "303": "iron_mg",
    "304": "magnesium_mg",
    "305": "phosphorus_mg",
    "306": "potassium_mg",
    "307": "sodium_mg",
    "309": "zinc_mg",
    "314": "iodine_mcg",
    "317": "selenium_mcg",
    "320": "vitamin_a_mcg",
    "401": "vitamin_c_mg",
    "328": "vitamin_d_mcg",
    "323": "vitamin_e_mg",
    "430": "vitamin_k_mcg",
    "404": "thiamin_mg",
    "405": "riboflavin_mg",
    "406": "niacin_mg",
    "415": "b6_mg",
    "417": "folate_mcg",
    "418": "b12_mcg",
    "321": "beta_carotene_mcg",
    "322": "alpha_carotene_mcg",
    "337": "lycopene_mcg",
    "338": "lutein_zeaxanthin_mcg",
    "421": "choline_mg",
    # Amino acids
    "501": "aa_tryptophan_g",
    "502": "aa_threonine_g",
    "503": "aa_isoleucine_g",
    "504": "aa_leucine_g",
    "505": "aa_lysine_g",
    "506": "aa_methionine_g",
    "526": "aa_cystine_g",       # reported as "Cysteine" in this scheme
    "508": "aa_phenylalanine_g",
    "509": "aa_tyrosine_g",
    "510": "aa_valine_g",
    "512": "aa_histidine_g",
    # beta_sitosterol_mg / isoflavones_mg have no confirmed number-scheme
    # equivalent (not present as single summed values in sampled abridged
    # responses) — left unmapped; harmless since these foods are otherwise
    # totally inaccessible today.
}

# Essential amino acids (those humans cannot synthesize)
ESSENTIAL_AMINO_ACIDS = [
    "aa_tryptophan_g", "aa_threonine_g", "aa_isoleucine_g", "aa_leucine_g",
    "aa_lysine_g", "aa_methionine_g", "aa_phenylalanine_g", "aa_valine_g",
    "aa_histidine_g",
]

# All tracked amino acids, essential + conditionally non-essential (cystine,
# tyrosine) — used when copying/estimating a food's full AA profile, as
# opposed to ESSENTIAL_AMINO_ACIDS which is used for scoring/completeness.
ALL_AMINO_ACIDS = ESSENTIAL_AMINO_ACIDS + ["aa_cystine_g", "aa_tyrosine_g"]

# FAO 2013 adult reference pattern (mg of IAA per g of total protein)
# Source: FAO Food and Nutrition Paper 92 (2013), Table 6.
# Met+Cys and Phe+Tyr are combined pairs per DIAAS methodology.
# Must stay in sync with diaas.FAO_REFERENCE.
AA_REFERENCE_MG_PER_G_PROTEIN = {
    "aa_tryptophan_g":    6.6,
    "aa_threonine_g":    25,
    "aa_isoleucine_g":   30,
    "aa_leucine_g":      61,
    "aa_lysine_g":       48,
    "aa_methionine_g":   23,   # Met+Cys combined
    "aa_phenylalanine_g":41,   # Phe+Tyr combined
    "aa_valine_g":       40,
    "aa_histidine_g":    16,
}


class USDAError(Exception):
    pass


def _load_config() -> dict:
    if _CONFIG_FILE.exists():
        return json.loads(_CONFIG_FILE.read_text())
    return {}


def _save_config(cfg: dict) -> None:
    _platform_utils.write_text_atomic(_CONFIG_FILE, json.dumps(cfg, indent=2) + "\n")


def get_api_key() -> str | None:
    return _load_config().get("api_key")


def clean_api_key(key: str) -> str:
    """The key as stored: printable characters only, no surrounding spaces."""
    return "".join(c for c in key if c.isprintable()).strip()


def set_api_key(key: str) -> None:
    cfg = _load_config()
    new = clean_api_key(key)
    if new != cfg.get("api_key"):
        cfg.pop("api_key_check", None)   # that check was of a different key
    cfg["api_key"] = new
    _save_config(cfg)


def check_api_key(key: str) -> dict:
    """Ask USDA whether `key` works, with the smallest request there is (a
    one-result search). Returns {"result", "detail"}: "ok"; "rejected" (USDA
    refused the key: 401/403); or "unreachable" (no answer, or any other
    error, so the key's fate is unknown). Never raises.

    Settings → 6 runs this when a key is saved, so a mistyped key is caught
    then rather than by every later USDA search failing; and on Test key.
    Same idea as cmgr's Google Contacts setup, which ticks "connected" only
    once a real request has worked. Docs: README "2. USDA API key".
    """
    try:
        _get("foods/search", {"query": "apple", "pageSize": 1}, api_key=clean_api_key(key))
        return {"result": "ok", "detail": ""}
    except USDAError as e:
        if getattr(e, "status", None) in (401, 403):
            return {"result": "rejected", "detail": str(e)}
        return {"result": "unreachable", "detail": str(e)}
    except (OSError, ValueError) as e:   # a timeout mid-read, or a garbled reply
        return {"result": "unreachable", "detail": f"Network error: {e}"}


def record_api_key_check(check: dict) -> None:
    """Keep the last key check (with the time) so Settings can show it."""
    cfg = _load_config()
    cfg["api_key_check"] = {**check, "at": datetime.now().strftime("%Y-%m-%d %H:%M")}
    _save_config(cfg)


def get_api_key_check() -> dict | None:
    """The last recorded check of the saved key, or None."""
    rec = _load_config().get("api_key_check")
    return rec if isinstance(rec, dict) else None


_DEFAULT_SEARCH_BOOST_PAGE_SIZE = 25


def get_search_boost_page_size() -> int:
    """Result cap for the Foundation/SR Legacy 'boost' pass that guarantees
    plain/raw foods (the ones USDA usually has amino-acid data for) aren't
    buried below tangential matches. 0 means no cap — see _USDA_MAX_PAGE_SIZE."""
    val = _load_config().get("search_boost_page_size", _DEFAULT_SEARCH_BOOST_PAGE_SIZE)
    return val if isinstance(val, int) and val >= 0 else _DEFAULT_SEARCH_BOOST_PAGE_SIZE


def set_search_boost_page_size(n: int) -> None:
    if n < 0:
        raise ValueError("search_boost_page_size must be 0 or a positive integer")
    cfg = _load_config()
    cfg["search_boost_page_size"] = n
    _save_config(cfg)


# With no key of their own, users share USDA's demonstration key, whose limit
# (about 30 requests an hour and 50 a day, counted per internet connection)
# is the one time a personal key is worth getting. A 429 on it raises a
# USDAError with demo_limit=True and this explanation; web/backend.py turns
# a search's into the "get your own key" box (_USDA_KEY_ADVICE).
DEMO_LIMIT_REASON = ("NuMa's built-in USDA key has reached its limit for now (about 30 requests "
                     "an hour, 50 a day). Try again in an hour, or get your own free key, which "
                     "takes a minute: Settings → 6. USDA API Key")


def demo_limit_hit(exc: BaseException) -> bool:
    """True for the error raised when the shared demonstration key's limit is reached."""
    return bool(getattr(exc, "demo_limit", False))


def _get(path: str, params: dict, api_key: str | None = None) -> Any:
    key = api_key or get_api_key() or "DEMO_KEY"
    params["api_key"] = key
    qs = urllib.parse.urlencode(params)
    url = f"{_BASE_URL}/{path}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": "numa/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        _HTTP_REASONS = {
            400: "bad request — query may be malformed",
            401: "API key rejected — check Settings → Advanced → USDA API key",
            403: "API key rejected — check Settings → Advanced → USDA API key",
            404: "endpoint not found — possible API change",
            429: "rate limit hit — too many requests; wait a minute and try again",
            500: "USDA server error — not your key or query; try again shortly",
            503: "USDA server temporarily unavailable — overloaded or under maintenance, not an issue on your end; usually resolves in a few minutes",
        }
        reason = _HTTP_REASONS.get(e.code, f"unexpected HTTP {e.code}")
        if e.code == 429 and key == "DEMO_KEY":
            reason = DEMO_LIMIT_REASON
        err = USDAError(f"USDA API {e.code}: {reason}")
        err.status = e.code
        err.demo_limit = e.code == 429 and key == "DEMO_KEY"
        raise err from e
    except urllib.error.URLError as e:
        raise USDAError(f"Network error: {e.reason}") from e
    except KeyboardInterrupt:
        raise USDAError("Request canceled.") from None


# Foods that the USDA search index fails to surface reliably, mapped to their
# FDC IDs and data type. Add entries here when a food is known to exist but
# search doesn't find it.
_SEARCH_ALIASES: list[tuple[tuple[str, ...], int, str, str]] = [
    # (keywords,                        fdc_id,  description,              data_type)
    # Note: nutritional yeast has no SR Legacy entry; AA data comes from complement table
    (("flax", "linseed"),               169414,  "Seeds, flaxseed",                            "SR Legacy"),
    (("chia",),                         170554,  "Seeds, chia seeds, dried",                   "SR Legacy"),
    # USDA's okara is the wet pulp; say so, since the flour is what's usually
    # wanted. (No dry word such as "flour" in the label: water.dry_word() would
    # then flag the wet food as named dry wherever this label is stored.)
    (("okara",),                        172452,  "Okara (wet pulp, as pressed — about 82% water)", "SR Legacy"),
    (("hemp seed", "hemp protein"),     170148,  "Seeds, hemp seed, hulled",                   "SR Legacy"),
    (("oat",),                          173904,  "Cereals, oats, regular and quick, not fortified, dry", "SR Legacy"),
]


def _alias_matches(query: str) -> list[dict]:
    """Return stub result dicts for any alias entries matching the query."""
    q = query.lower()
    matches = []
    for keywords, fdc_id, description, data_type in _SEARCH_ALIASES:
        if any(kw in q for kw in keywords):
            matches.append({
                "fdcId":        fdc_id,
                "description":  description,
                "dataType":     data_type,
                "brandOwner":   None,
                "brandName":    None,
                "_alias_has_aa": True,   # verified — skip cache lookup for AA status
            })
    return matches


# USDA FoodData Central's documented ceiling on the "pageSize" query param —
# requesting more than this in one call is rejected, so it's also what
# page_size=0 ("get all hits") resolves to.
_USDA_MAX_PAGE_SIZE = 200


def search_foods(query: str, page_size: int = 15,
                 data_types: list[str] | None = None) -> list[dict]:
    """
    Search USDA FoodData Central. Returns a list of result dicts with keys:
        fdcId, description, dataType, brandOwner, servingSize, servingSizeUnit,
        householdServingFullText

    Post-filters results so that every word in the query appears in the food
    description (case-insensitive). Fetches extra results to compensate for
    items removed by the filter.

    page_size=0 means "no cap" — return every match from a single page,
    capped only by _USDA_MAX_PAGE_SIZE (the API's own per-request ceiling).
    """
    if data_types is None:
        data_types = ["Foundation", "SR Legacy", "Branded"]
    uncapped = page_size == 0
    api_page_size = _USDA_MAX_PAGE_SIZE if uncapped else min(page_size * 3, _USDA_MAX_PAGE_SIZE)
    params = {
        "query": query,
        "dataType": ",".join(data_types),
        "pageSize": api_page_size,
        "pageNumber": 1,
    }
    data = _get("foods/search", params)
    all_results = data.get("foods", [])

    # Inject known aliases that the search index may not surface; one it did
    # surface still takes the alias's label (which may clarify USDA's name).
    alias_ids = {r["fdcId"] for r in all_results}
    for alias in _alias_matches(query):
        if alias["fdcId"] not in alias_ids:
            all_results.insert(0, alias)
            alias_ids.add(alias["fdcId"])
        else:
            for r in all_results:
                if r["fdcId"] == alias["fdcId"]:
                    r["description"] = alias["description"]

    if not all_results:
        return []

    query_words = [w for w in query.lower().split() if not w.isdigit()]
    if not query_words:
        return all_results if uncapped else all_results[:page_size]

    def _score(food: dict) -> int:
        desc = food.get("description", "").lower()
        return sum(1 for w in query_words if w in desc)

    scored = sorted(all_results, key=_score, reverse=True)
    best = _score(scored[0])
    # If any result matches all words use strict threshold; otherwise allow within 1 of best
    threshold = len(query_words) if best == len(query_words) else max(1, best - 1)
    filtered = [f for f in scored if _score(f) >= threshold]
    result = filtered or scored
    return result if uncapped else result[:page_size]


def usda_portion_description(p: dict) -> str | None:
    """A household description for one USDA foodPortions entry, or None if
    it has none worth offering.

    The three USDA data types fill different fields:
      - Survey (FNDDS): portionDescription ("1 cup, chopped") — used as is.
      - SR Legacy: amount + modifier (0.5, "cup, chopped"), measureUnit
        "undetermined". The amount must be kept: dropping it stored broccoli's
        half cup (78 g) as "cup, chopped", so every cup counted half its weight.
      - Foundation: amount + measureUnit ("cup") with an empty modifier. These
        used to be dropped altogether (no description at all).
    measureUnit "RACC" (the FDA's reference serving, not a household measure)
    is skipped.
    """
    desc = (p.get("portionDescription") or "").strip()
    if desc:
        # USDA sometimes prepends a redundant count: "1 1 cookie" → "1 cookie"
        # Only strip the leading number when what follows also starts with a digit
        # (so "1 cup" is preserved but "1 1 cookie" becomes "1 cookie")
        return re.sub(r'^\d+\s+(?=\d)', '', desc, count=1)
    unit = ((p.get("measureUnit") or {}).get("name") or "").strip()
    if unit.upper() == "RACC":
        return None
    if unit.lower() == "undetermined":
        unit = ""
    modifier = (p.get("modifier") or "").strip()
    words = ", ".join(w for w in (unit, modifier) if w)
    if not words:
        return None
    try:
        amount = float(p.get("amount") or 1)
    except (TypeError, ValueError):
        amount = 1.0
    if amount != 1 or unit:
        return f"{amount:g} {words}"
    return words


def get_food_portions_raw(fdc_id: int) -> list[dict]:
    """USDA's own foodPortions entries for one food, unparsed — for
    scripts/repair_usda_portions.py, which needs to see each entry as both the
    old and the current parsing read it."""
    return (_get(f"food/{fdc_id}", {}) or {}).get("foodPortions") or []


def _food_category(data: dict) -> str | None:
    """USDA's category for a food, as plain text: foodCategory (Foundation /
    SR Legacy, an object; sometimes a bare string), wweiaFoodCategory (Survey),
    or brandedFoodCategory (Branded). Used only to guess whether a newly
    cached food is a drink (numa_app/services/water.py)."""
    for field in ("foodCategory", "wweiaFoodCategory"):
        cat = data.get(field)
        if isinstance(cat, dict):
            cat = cat.get("description") or cat.get("wweiaFoodCategoryDescription")
        if isinstance(cat, str) and cat.strip():
            return cat.strip()
    cat = data.get("brandedFoodCategory")
    return cat.strip() if isinstance(cat, str) and cat.strip() else None


# USDA's multi-food endpoint (GET foods?fdcIds=...) takes at most 20 ids.
_BATCH_SIZE = 20


def get_nutrient_values(fdc_ids: list[int], number: str) -> dict[int, float | None]:
    """One nutrient (USDA nutrient number, e.g. "255" water, "430" vitamin K)
    for many foods at once, 20 per request in the abridged format so each
    reply stays small: {fdc_id: value per 100 g, or None when USDA returned
    the food without that nutrient}. A food USDA didn't return at all is left
    out. Only foods asked for are kept: an unknown id in a request makes USDA
    answer with unrelated foods. Raises USDAError on a failed request — the
    caller decides whether to keep what earlier batches returned."""
    key = NUTRIENT_NUMBER_MAP[number]
    wanted = set(fdc_ids)
    values: dict[int, float | None] = {}
    for i in range(0, len(fdc_ids), _BATCH_SIZE):
        chunk = fdc_ids[i:i + _BATCH_SIZE]
        data = _get("foods", {"fdcIds": ",".join(str(f) for f in chunk),
                              "format": "abridged", "nutrients": number})
        for food in data or []:
            fid = food.get("fdcId")
            if fid is not None and int(fid) in wanted:
                values[int(fid)] = _parse_food(food)["nutrients"].get(key)
    return values


def get_water_values(fdc_ids: list[int]) -> dict[int, float]:
    """Water (g per 100 g) for many foods at once (get_nutrient_values);
    foods USDA has no water value for, or doesn't return, are left out.
    Used by the Foods → 9 water backfill (numa_app/services/water_backfill.py)."""
    return {f: v for f, v in get_nutrient_values(fdc_ids, "255").items() if v is not None}


def get_food_detail(fdc_id: int) -> dict:
    """
    Fetch full nutrient detail for one food. Returns a normalized dict with:
        fdcId, name, dataType, brand, servingSize, servingUnit,
        householdServing, nutrients (our key → value mapping), category
        (USDA's food category text, or None — see _food_category)

    A subset of valid, searchable FDC records 404 on this default (full)
    endpoint — a USDA API bug, confirmed against several Foundation foods.
    When that happens, retry with format=abridged, which works for the same
    records and still carries full nutrient data including amino acids (see
    NUTRIENT_NUMBER_MAP for why that response needs separate parsing).

    A second, distinct USDA data quirk (found via TESTING-ROADMAP.md item #1's
    fixture recording, 2026-09-11): some Branded records — seen on several
    private-label items — return 200 with a nonempty foodNutrients list where
    every item is `{"type": "FoodNutrient", "id": <row id>, "amount": ...}`,
    missing the `nutrient.id`/`nutrientId` this parser needs, so real data
    silently becomes an empty nutrients dict. The format=abridged response for
    the SAME fdcId carries a `number` field (NUTRIENT_NUMBER_MAP) for these
    same rows and parses fine — so when the primary parse comes back with
    nutrients={} despite raw foodNutrients being non-empty, re-fetch abridged
    and use its nutrients, keeping everything else (portions, brand, etc.)
    from the original full-format response since abridged lacks foodPortions.

    A third quirk (found 2026-09-15 via fdc_id 2758993, "Bread, white,
    commercial"): the full-format response can come back non-empty but
    missing every proximate (calories/protein/carbs/fat) while still
    carrying a handful of minerals/vitamins — so the "nutrients is
    completely empty" check above never fires even though the food is
    unusable for any macro or AA analysis. Retry with abridged the same way;
    if abridged also lacks proximates, keep whatever abridged adds (it may
    still carry AA data) rather than discarding it — the caller surfaces the
    missing-macros condition to the user via has_macro_data() rather than
    this function silently giving up.
    """
    try:
        data = _get(f"food/{fdc_id}", {})
    except USDAError:
        data = _get(f"food/{fdc_id}", {"format": "abridged"})
        return _parse_food(data)

    parsed = _parse_food(data)
    if not parsed["nutrients"] and data.get("foodNutrients"):
        abridged = _get(f"food/{fdc_id}", {"format": "abridged"})
        parsed["nutrients"] = _parse_food(abridged)["nutrients"]
    elif parsed["nutrients"] and not (CORE_MACRO_KEYS & parsed["nutrients"].keys()):
        abridged = _get(f"food/{fdc_id}", {"format": "abridged"})
        abridged_nutrients = _parse_food(abridged)["nutrients"]
        parsed["nutrients"] = {**parsed["nutrients"], **abridged_nutrients}
    return parsed


def _parse_food(data: dict) -> dict:
    """Normalize a USDA food response into our internal format."""
    fdc_id   = data.get("fdcId")
    name     = data.get("description", "Unknown")
    dtype    = data.get("dataType", "")
    brand    = data.get("brandOwner") or data.get("brandName")

    serving_size  = data.get("servingSize")
    serving_unit  = data.get("servingSizeUnit")
    household     = data.get("householdServingFullText")

    nutrients: dict[str, float] = {}

    # USDA returns nutrients as a list of objects; key format varies by endpoint.
    # The detailed/full endpoint nests nutrient.id (NUTRIENT_MAP); the abridged
    # endpoint instead gives a "number" string in a completely different ID
    # space (NUTRIENT_NUMBER_MAP) — these must not be conflated (see its docstring).
    _OMEGA_IDS = {1404, 1278, 1272, 1269}
    _OMEGA_KEYS = {"omega3_ala_mg", "omega3_epa_mg", "omega3_dha_mg", "omega6_la_mg"}
    # Many Foundation foods carry no plain "Energy" (1008 / "208") at all —
    # only the Atwater-factor energies: Specific (2048 / "958") and General
    # (2047 / "957"). Reading 1008 alone left those foods with no calories
    # while their protein/carbs/fat came through, silently understating every
    # meal and recipe that used them (almonds, walnuts, soy milk, ...). Used
    # only when 1008 is absent; Specific beats General as the more accurate.
    atwater: dict[str, float] = {}
    _ATWATER_IDS = {2048: "specific", 2047: "general"}
    _ATWATER_NUMBERS = {"958": "specific", "957": "general"}
    raw_nutrients = data.get("foodNutrients", [])
    for item in raw_nutrients:
        # A measured 0 is data ("this food has none"), not a missing value:
        # `value or amount` used to drop every zero, so a nutrient USDA had
        # measured at 0 looked exactly like one it never measured.
        value = item.get("value")
        if value is None:
            value = item.get("amount")
        if value is None:
            continue
        val = float(value)

        key = None
        if "nutrient" in item or "nutrientId" in item:
            nid = item["nutrient"].get("id") if "nutrient" in item else item["nutrientId"]
            if nid in _ATWATER_IDS:
                atwater[_ATWATER_IDS[nid]] = val
            elif nid in NUTRIENT_MAP:
                key = NUTRIENT_MAP[nid][0]
                # USDA reports omega fatty acids in g; store in mg to match display units
                if nid in _OMEGA_IDS:
                    val *= 1000
        elif "number" in item:
            if item["number"] in _ATWATER_NUMBERS:
                atwater[_ATWATER_NUMBERS[item["number"]]] = val
            key = NUTRIENT_NUMBER_MAP.get(item["number"])
            if key in _OMEGA_KEYS:
                val *= 1000

        if key:
            nutrients[key] = val

    if not nutrients.get("calories"):
        energy = atwater.get("specific", atwater.get("general"))
        if energy is not None:
            nutrients["calories"] = energy

    portions = []
    for p in data.get("foodPortions", []):
        desc = usda_portion_description(p)
        gw = p.get("gramWeight")
        if desc and gw:
            portions.append({"description": desc, "gram_weight": float(gw)})

    # If USDA has no explicit portions but the food has a household serving description
    # (e.g. "1 Cup") paired with a numeric servingSize, synthesize a portion from it.
    # servingSize for Foundation/SR Legacy foods is typically in g or ml (≈g for liquids).
    if not portions and serving_size and household:
        portions.append({"description": household, "gram_weight": float(serving_size)})

    return {
        "fdcId":           fdc_id,
        "name":            name,
        "dataType":        dtype,
        "brand":           brand,
        "servingSize":     serving_size,
        "servingUnit":     serving_unit,
        "householdServing":household,
        "nutrients":       nutrients,
        "portions":        portions,
        "category":        _food_category(data),
    }


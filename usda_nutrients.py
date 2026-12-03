"""
usda_nutrients.py — nutrient math, protein analysis, complement suggestions,
DIAAS scoring, anti-nutrient flags, and density lookup for numa.

Called via usda.py which re-exports everything as usda.<name>.
Docs: README-numa-documentation.md, Architecture: "usda_nutrients.py — nutrient math and data tables"
"""
import re

from usda_api import (
    NUTRIENT_MAP, DERIVED_NUTRIENTS, ESSENTIAL_AMINO_ACIDS, AA_REFERENCE_MG_PER_G_PROTEIN, CORE_MACRO_KEYS,
)

# Type alias for all per-100g nutrient dicts throughout the codebase.
Nutrients = dict[str, float]

# A gap-closer candidate whose own AA/protein ratio only marginally exceeds the
# reference ratio solves for a grams amount that balloons toward the formula's
# asymptote — mathematically valid but not a serving anyone would actually eat
# (e.g. 392 g / 3+ cups of protein powder). This is the practical-serving
# ceiling _score_one_complement() rejects above, well short of the old 500 g
# hard limit which only ever caught outright-impossible amounts.
MAX_PRACTICAL_GAP_CLOSER_GRAMS = 300

# Most of one food a complement suggestion will add to a meal. 300 g of lentils
# is a big but real meal; 300 g of nutritional yeast is 5 cups. Resolved per
# candidate by complement_meal_limit(): the user's own per-food limit
# (food_annotations.max_meal_g), else a multiple of the food's label serving,
# else a default by food type, else MAX_PRACTICAL_GAP_CLOSER_GRAMS.
MEAL_LIMIT_SERVING_MULTIPLE = 3   # label servings are small (2 tbsp, 1 scoop)
MEAL_LIMIT_RECIPE_SERVINGS = 2    # a recipe serving is already a meal portion
_MEAL_LIMIT_DEFAULTS: list[tuple[str, float, str]] = [
    # (regex on the lowercased name, grams, label) — first match wins.
    (r"nutritional yeast|yeast flakes|brewer'?s yeast|yeast extract|spirulina|chlorella"
     r"|seasoning|\bspices?\b", 15, "seasonings and yeast"),
    (r"protein powder|\bisolate\b|\bconcentrate\b|\bpowder\b", 40, "protein powders"),
    (r"\bseeds?\b|\bnuts?\b|hemp|almond|walnut|cashew|pecan|pistachio|hazelnut|peanut"
     r"|nut butter|tahini", 40, "seeds and nuts"),
    (r"cheese|parmesan|cheddar", 60, "cheese"),
]


def complement_meal_limit(
    name: str,
    *,
    user_g: float | None = None,
    serving_g: float | None = None,
    is_recipe: bool = False,
) -> tuple[float, str]:
    """Most grams of a food a complement suggestion will add to one meal, and
    where that figure came from (shown beside a capped suggestion)."""
    if user_g and user_g > 0:
        return float(user_g), "your limit for this food"
    if serving_g and serving_g > 0:
        n = MEAL_LIMIT_RECIPE_SERVINGS if is_recipe else MEAL_LIMIT_SERVING_MULTIPLE
        g = min(serving_g * n, MAX_PRACTICAL_GAP_CLOSER_GRAMS)
        return g, f"{n} servings of {serving_g:g} g"
    low = name.lower()
    for pattern, g, label in _MEAL_LIMIT_DEFAULTS:
        if re.search(pattern, low):
            return float(g), f"the default for {label}"
    return float(MAX_PRACTICAL_GAP_CLOSER_GRAMS), "the general limit"

# Nutrient groupings for the multi-food compare feature (web/backend.py) —
# kept here as the single source of truth for which nutrients are grouped
# together.
COMPARE_GROUPS: list[tuple[str, list[str]]] = [
    # Every nutrient a food's own analysis table shows (_NUTRIENT_GROUPS in
    # web/backend.py), in the same order, plus amino acids — keep the two in
    # step (tests/test_web.py checks it). Water's drinks/food split rows are
    # day/meal totals only, so a per-item comparison has just water_g.
    ("Macronutrients", [
        "calories", "protein_g", "carbs_g", "fiber_g", "sugar_g",
        "fat_g", "saturated_fat_g", "mono_fat_g", "poly_fat_g",
    ]),
    ("Water", ["water_g"]),
    ("Omega Fatty Acids", [
        "omega3_ala_mg", "omega3_epa_mg", "omega3_dha_mg", "omega6_la_mg",
    ]),
    ("Minerals", [
        "calcium_mg", "iron_mg", "magnesium_mg", "phosphorus_mg",
        "potassium_mg", "sodium_mg", "zinc_mg", "iodine_mcg", "selenium_mcg",
    ]),
    ("Vitamins", [
        "vitamin_a_mcg", "vitamin_c_mg", "vitamin_d_mcg", "vitamin_e_mg",
        "vitamin_k_mcg", "thiamin_mg", "riboflavin_mg", "niacin_mg",
        "b6_mg", "folate_mcg", "b12_mcg",
    ]),
    ("Phytonutrients", [
        "beta_carotene_mcg", "alpha_carotene_mcg", "lycopene_mcg",
        "lutein_zeaxanthin_mcg", "choline_mg", "beta_sitosterol_mg", "isoflavones_mg",
    ]),
    ("Amino Acids", [
        "aa_tryptophan_g", "aa_threonine_g", "aa_isoleucine_g", "aa_leucine_g",
        "aa_lysine_g", "aa_methionine_g", "aa_cystine_g", "aa_phenylalanine_g",
        "aa_tyrosine_g", "aa_valine_g", "aa_histidine_g",
    ]),
]

# FAO 2013 specifies Met+Cys and Phe+Tyr as combined pairs.  The reference
# values in AA_REFERENCE_MG_PER_G_PROTEIN are for the combined pair, so we
# must sum both members before scoring against the reference.
_AA_PAIRS: dict[str, str] = {
    "aa_methionine_g":    "aa_cystine_g",   # Met+Cys combined reference = 23 mg/g (FAO 2013)
    "aa_phenylalanine_g": "aa_tyrosine_g",  # Phe+Tyr combined reference = 41 mg/g (FAO 2013)
}

# AAs scoring above this threshold are considered adequate; gaps below it are
# too small to generate practical complement suggestions (e.g. score=0.994 → 1g).
_MIN_GAP_SCORE: float = 0.95


def scale_nutrients(nutrients: Nutrients, amount: float,
                    base_size: float = 100.0) -> Nutrients:
    """
    Scale a nutrient dict from base_size grams to amount grams.
    USDA data is always per 100g unless a serving size is specified.
    Pass base_size=serving_size if you want to scale from per-serving data.
    """
    ratio = amount / base_size
    return {k: v * ratio for k, v in nutrients.items()}


def sum_nutrients(*nutrient_dicts: Nutrients) -> Nutrients:
    """Add together multiple nutrient dicts."""
    total: dict[str, float] = {}
    for nd in nutrient_dicts:
        for key, val in nd.items():
            total[key] = total.get(key, 0.0) + val
    return total


def has_amino_acid_data(nutrients: Nutrients) -> bool:
    """Return True if the nutrients dict contains sufficient amino acid data."""
    if nutrients.get("protein_g", 0) <= 0:
        return True   # no protein — AA data irrelevant
    aa_present = [k for k in ESSENTIAL_AMINO_ACIDS if nutrients.get(k, 0) > 0]
    return len(aa_present) >= 5


def has_macro_data(nutrients: Nutrients) -> bool:
    """Return True if at least one core macro is present in the dict at all
    (regardless of value) — False means the food has no usable nutrient data,
    which has_amino_acid_data() alone can't distinguish from a genuinely
    protein-free food."""
    return any(k in nutrients for k in CORE_MACRO_KEYS)


def aa_indicator(nutrients: Nutrients) -> str:
    """AA-column status for search/list rows: "✓" (AA data confirmed),
    "✗" (protein present, no AA data), or "⚠" (no macro data cached at all —
    has_amino_acid_data()'s "no protein" branch would otherwise misreport
    this as a confirmed ✓)."""
    if not has_macro_data(nutrients):
        return "⚠"
    return "✓" if has_amino_acid_data(nutrients) else "✗"


def has_confirmed_aa_data(nutrients: Nutrients) -> bool:
    """Plain-boolean form of aa_indicator()'s "✓" case — use this (not
    has_amino_acid_data() alone) anywhere a food with no nutrient data at
    all must not be treated the same as one with confirmed amino acid data:
    a checkmark/boolean flag shown to the user, an "already has AA data,
    skip re-fetching" gate, or an "eligible as an AA-estimate source" check.
    has_amino_acid_data()'s own "no protein" branch is correct for judging
    protein-quality math on a food that really is protein-free, so it's
    left as-is for that internal use."""
    return has_macro_data(nutrients) and has_amino_acid_data(nutrients)


def protein_completeness(nutrients: Nutrients, digestibility: float = 1.0) -> dict:
    """
    Assess protein completeness based on essential amino acid profile.

    digestibility: overall protein digestibility factor (e.g. DIAAS score).
        Applied to scores before determining complete/limiting_aa so the
        classification reflects bioavailable amino acids, not just raw content.
        Scores in the returned dict are always raw (pre-digestibility) for display.

    Returns a dict with:
        has_data     bool — True if amino acid data is present
        complete     bool — True if all digestibility-adjusted AA scores ≥ 1.0
        limiting_aa  str | None — name of the most limiting (digestibility-adjusted) AA
        scores       dict — AA key → raw score vs. reference (1.0 = meets reference)
    """
    protein_g = nutrients.get("protein_g", 0)
    if protein_g <= 0:
        return {"has_data": False, "complete": False, "limiting_aa": None, "scores": {}}

    aa_present = [k for k in ESSENTIAL_AMINO_ACIDS if nutrients.get(k, 0) > 0]
    if len(aa_present) < 5:   # not enough AA data with non-zero values
        return {"has_data": False, "complete": False, "limiting_aa": None, "scores": {}}

    scores = {}
    for aa_key in ESSENTIAL_AMINO_ACIDS:
        if aa_key not in nutrients:
            continue
        # Combine paired AAs per FAO 2013 (Met+Cys, Phe+Tyr) before scoring.
        aa_val = nutrients[aa_key]
        if aa_key in _AA_PAIRS:
            aa_val = aa_val + nutrients.get(_AA_PAIRS[aa_key], 0.0)
        aa_mg_per_g_protein = (aa_val / protein_g) * 1000
        ref = AA_REFERENCE_MG_PER_G_PROTEIN.get(aa_key, 1)
        scores[aa_key] = aa_mg_per_g_protein / ref

    if not scores:
        return {"has_data": False, "complete": False, "limiting_aa": None, "scores": {}}

    # Apply digestibility for completeness determination; keep raw scores for display.
    adj = {k: v * digestibility for k, v in scores.items()}
    limiting = min(adj, key=lambda k: adj[k])
    complete = all(v >= 1.0 for v in adj.values())

    return {
        "has_data":    True,
        "complete":    complete,
        "limiting_aa": limiting,
        "scores":      scores,
    }


def nutrient_label(key: str) -> tuple[str, str]:
    """Return (display_name, unit) for a nutrient key, or (key, '') if unknown."""
    for nid, (k, label, unit) in NUTRIENT_MAP.items():
        if k == key:
            return label, unit
    return DERIVED_NUTRIENTS.get(key, (key, ""))


def get_aa_gaps(nutrients: Nutrients, digestibility: float = 1.0,
                threshold: float = _MIN_GAP_SCORE) -> list[tuple[str, float, float]]:
    """
    Return (aa_key, score, deficit_g) for each essential AA scoring below
    `threshold` after applying digestibility, sorted by score ascending (most
    limiting first). The default, _MIN_GAP_SCORE, ignores shortfalls too small
    to size a gap-closer for; threshold=1.0 finds every shortfall (see
    suggest_complements' boost_only).
    deficit_g is the additional grams of that AA (raw) needed to reach score 1.0.
    Returns [] if protein data is missing or insufficient.
    """
    protein_g = nutrients.get("protein_g", 0)
    if protein_g <= 0:
        return []
    gaps = []
    for aa_key in ESSENTIAL_AMINO_ACIDS:
        if aa_key not in nutrients:
            continue
        ref = AA_REFERENCE_MG_PER_G_PROTEIN[aa_key]
        aa_val = nutrients[aa_key]
        if aa_key in _AA_PAIRS:
            aa_val = aa_val + nutrients.get(_AA_PAIRS[aa_key], 0.0)
        aa_mg_per_g = (aa_val / protein_g) * 1000
        score = (aa_mg_per_g / ref) * digestibility
        if score < threshold:
            # Target raw AA needed so that digestible amount meets reference.
            target_g = ref * protein_g / 1000 / digestibility
            deficit_g = target_g - aa_val
            gaps.append((aa_key, score, deficit_g))
    return sorted(gaps, key=lambda x: x[1])


# ---------------------------------------------------------------------------
# Curated complement table — per-100g nutrient profiles for common plant
# protein sources.  Used when a pantry food has no USDA cache entry, and as
# the general-suggestion fallback when pantry coverage is insufficient.
# Values from USDA FDC Foundation / SR Legacy datasets.
# ---------------------------------------------------------------------------

_COMPLEMENT_TABLE: list[dict] = [
    # ---- Plant sources ----
    {
        "name": "Lentils, cooked",
        "fdc_id": 172421,
        "animal": False,
        "diaas": 0.75,
        "nutrients": {
            # Source: USDA SR Legacy FDC 172421
            "protein_g":        9.02,
            "aa_tryptophan_g":  0.077, "aa_threonine_g":   0.355,
            "aa_isoleucine_g":  0.374, "aa_leucine_g":     0.636,
            "aa_lysine_g":      0.624, "aa_methionine_g":  0.077, "aa_cystine_g": 0.089,
            "aa_phenylalanine_g": 0.450, "aa_valine_g":    0.432,
            "aa_histidine_g":   0.254,
        },
    },
    {
        "name": "Chickpeas, cooked",
        "fdc_id": 173756,
        "animal": False,
        "diaas": 0.83,
        "nutrients": {
            # Source: USDA SR Legacy FDC 173756
            "protein_g":        8.86,
            "aa_tryptophan_g":  0.079, "aa_threonine_g":   0.337,
            "aa_isoleucine_g":  0.383, "aa_leucine_g":     0.623,
            "aa_lysine_g":      0.519, "aa_methionine_g":  0.086, "aa_cystine_g": 0.107,
            "aa_phenylalanine_g": 0.471, "aa_valine_g":    0.377,
            "aa_histidine_g":   0.239,
        },
    },
    {
        "name": "Black beans, cooked",
        "fdc_id": 175236,
        "animal": False,
        "diaas": 0.75,
        "nutrients": {
            # Source: USDA SR Legacy FDC 175236
            "protein_g":        8.86,
            "aa_tryptophan_g":  0.099, "aa_threonine_g":   0.355,
            "aa_isoleucine_g":  0.376, "aa_leucine_g":     0.677,
            "aa_lysine_g":      0.535, "aa_methionine_g":  0.117, "aa_cystine_g": 0.111,
            "aa_phenylalanine_g": 0.473, "aa_valine_g":    0.452,
            "aa_histidine_g":   0.264,
        },
    },
    {
        "name": "Kidney beans, cooked",
        "fdc_id": 175200,
        "animal": False,
        "diaas": 0.75,
        "nutrients": {
            # Source: USDA SR Legacy FDC 175200 (pinto used as proxy; kidney similar)
            "protein_g":        8.67,
            "aa_tryptophan_g":  0.096, "aa_threonine_g":   0.366,
            "aa_isoleucine_g":  0.406, "aa_leucine_g":     0.700,
            "aa_lysine_g":      0.598, "aa_methionine_g":  0.111, "aa_cystine_g": 0.107,
            "aa_phenylalanine_g": 0.490, "aa_valine_g":    0.467,
            "aa_histidine_g":   0.276,
        },
    },
    {
        "name": "Tofu, firm",
        "fdc_id": 172479,
        "animal": False,
        "diaas": 0.84,
        "nutrients": {
            # Source: USDA SR Legacy FDC 172479
            "protein_g":        8.08,
            "aa_tryptophan_g":  0.121, "aa_threonine_g":   0.321,
            "aa_isoleucine_g":  0.434, "aa_leucine_g":     0.652,
            "aa_lysine_g":      0.550, "aa_methionine_g":  0.103, "aa_cystine_g": 0.079,
            "aa_phenylalanine_g": 0.393, "aa_valine_g":    0.407,
            "aa_histidine_g":   0.231,
        },
    },
    {
        "name": "Tempeh",
        "fdc_id": 168190,
        "animal": False,
        "diaas": 0.87,
        "nutrients": {
            # Source: USDA SR Legacy FDC 168190
            "protein_g":        20.29,
            "aa_tryptophan_g":  0.287, "aa_threonine_g":   0.861,
            "aa_isoleucine_g":  1.013, "aa_leucine_g":     1.545,
            "aa_lysine_g":      1.171, "aa_methionine_g":  0.274, "aa_cystine_g": 0.222,
            "aa_phenylalanine_g": 1.052, "aa_valine_g":    1.073,
            "aa_histidine_g":   0.582,
        },
    },
    {
        "name": "Edamame, cooked",
        "fdc_id": 168411,
        "animal": False,
        "diaas": 0.84,
        "nutrients": {
            # Source: USDA SR Legacy FDC 168411
            "protein_g":        11.91,
            "aa_tryptophan_g":  0.156, "aa_threonine_g":   0.477,
            "aa_isoleucine_g":  0.534, "aa_leucine_g":     0.911,
            "aa_lysine_g":      0.782, "aa_methionine_g":  0.135, "aa_cystine_g": 0.163,
            "aa_phenylalanine_g": 0.580, "aa_valine_g":    0.559,
            "aa_histidine_g":   0.321,
        },
    },
    {
        "name": "Peas, green, cooked",
        "fdc_id": 170420,
        "animal": False,
        "diaas": 0.79,
        "nutrients": {
            # Source: USDA SR Legacy FDC 170420
            "protein_g":        5.36,
            "aa_tryptophan_g":  0.050, "aa_threonine_g":   0.213,
            "aa_isoleucine_g":  0.238, "aa_leucine_g":     0.370,
            "aa_lysine_g":      0.305, "aa_methionine_g":  0.082, "aa_cystine_g": 0.037,
            "aa_phenylalanine_g": 0.253, "aa_valine_g":    0.264,
            "aa_histidine_g":   0.117,
        },
    },
    {
        "name": "Quinoa, cooked",
        "fdc_id": 168917,
        "animal": False,
        "diaas": 0.85,
        "nutrients": {
            # Source: USDA SR Legacy FDC 168917
            "protein_g":        4.40,
            "aa_tryptophan_g":  0.052, "aa_threonine_g":   0.121,
            "aa_isoleucine_g":  0.152, "aa_leucine_g":     0.257,
            "aa_lysine_g":      0.233, "aa_methionine_g":  0.086, "aa_cystine_g": 0.049,
            "aa_phenylalanine_g": 0.180, "aa_valine_g":    0.175,
            "aa_histidine_g":   0.113,
        },
    },
    {
        "name": "Amaranth, cooked",
        "fdc_id": 170285,
        "animal": False,
        "diaas": 0.76,
        "nutrients": {
            # Source: USDA SR Legacy FDC 170285
            "protein_g":        3.80,
            "aa_tryptophan_g":  0.056, "aa_threonine_g":   0.104,
            "aa_isoleucine_g":  0.131, "aa_leucine_g":     0.237,
            "aa_lysine_g":      0.213, "aa_methionine_g":  0.060, "aa_cystine_g": 0.039,
            "aa_phenylalanine_g": 0.148, "aa_valine_g":    0.163,
            "aa_histidine_g":   0.097,
        },
    },
    {
        "name": "Hemp seeds",
        "fdc_id": 170148,
        "animal": False,
        "diaas": 0.63,
        "nutrients": {
            # Source: USDA SR Legacy FDC 170148 — hulled (shelled) hemp seeds
            "protein_g":        31.56,
            "aa_tryptophan_g":  0.490, "aa_threonine_g":   1.190,
            "aa_isoleucine_g":  1.430, "aa_leucine_g":     2.160,
            "aa_lysine_g":      0.960, "aa_methionine_g":  0.960, "aa_cystine_g": 0.480,
            "aa_phenylalanine_g": 1.440, "aa_valine_g":    1.780,
            "aa_histidine_g":   0.870,
        },
    },
    {
        "name": "Sesame seeds",
        "fdc_id": 12023,
        "animal": False,
        # DIAAS ~0.44: lysine is limiting (34 mg/g vs 45 mg/g reference); digestibility ~0.91
        # Source: USDA SR Legacy FDC 12023 — Seeds, sesame seeds, whole, dried
        "diaas": 0.44,
        "nutrients": {
            "protein_g":        17.73,
            "aa_tryptophan_g":  0.330, "aa_threonine_g":   0.736,
            "aa_isoleucine_g":  0.762, "aa_leucine_g":     1.299,
            "aa_lysine_g":      0.570, "aa_methionine_g":  0.586, "aa_cystine_g": 0.295,
            "aa_phenylalanine_g": 0.940, "aa_valine_g":    0.982,
            "aa_histidine_g":   0.482,
        },
    },
    {
        "name": "Brazil nuts",
        "fdc_id": 12078,
        "animal": False,
        # DIAAS ~0.54: lysine is limiting (34 mg/g vs 45 mg/g reference); digestibility ~0.87
        # Met+Cys/protein ratio ~94 mg/g — highest of any common food.
        # Source: USDA SR Legacy FDC 12078 — Nuts, brazilnuts, dried, unblanched
        "diaas": 0.54,
        "nutrients": {
            "protein_g":        14.32,
            "aa_tryptophan_g":  0.141, "aa_threonine_g":   0.362,
            "aa_isoleucine_g":  0.516, "aa_leucine_g":     1.155,
            "aa_lysine_g":      0.492, "aa_methionine_g":  1.008, "aa_cystine_g": 0.342,
            "aa_phenylalanine_g": 0.630, "aa_valine_g":    0.756,
            "aa_histidine_g":   0.386,
        },
    },
    {
        "name": "Pumpkin seeds",
        "fdc_id": 12014,
        "animal": False,
        "diaas": 0.64,
        "nutrients": {
            # Source: USDA SR Legacy FDC 12014 — Seeds, pumpkin and squash seed kernels, roasted
            "protein_g":        24.54,
            "aa_tryptophan_g":  0.330, "aa_threonine_g":   0.801,
            "aa_isoleucine_g":  1.239, "aa_leucine_g":     2.408,
            "aa_lysine_g":      0.979, "aa_methionine_g":  0.528, "aa_cystine_g": 0.305,
            "aa_phenylalanine_g": 1.558, "aa_valine_g":    1.539,
            "aa_histidine_g":   0.745,
        },
    },
    {
        "name": "Sunflower seeds",
        "fdc_id": 12036,
        "animal": False,
        "diaas": 0.53,
        "nutrients": {
            # Source: USDA SR Legacy FDC 12036 — Seeds, sunflower seed kernels, dried
            "protein_g":        19.33,
            "aa_tryptophan_g":  0.294, "aa_threonine_g":   0.892,
            "aa_isoleucine_g":  0.883, "aa_leucine_g":     1.434,
            "aa_lysine_g":      0.728, "aa_methionine_g":  0.430, "aa_cystine_g": 0.327,
            "aa_phenylalanine_g": 0.988, "aa_valine_g":    1.022,
            "aa_histidine_g":   0.510,
        },
    },
    {
        "name": "Oats",
        "fdc_id": 173904,
        "animal": False,
        "diaas": 0.57,
        "nutrients": {
            # Source: USDA SR Legacy FDC 173904 — Cereals, oats, regular and quick, not fortified, dry
            "protein_g":        13.15,
            "aa_tryptophan_g":  0.182, "aa_threonine_g":   0.382,
            "aa_isoleucine_g":  0.503, "aa_leucine_g":     0.980,
            "aa_lysine_g":      0.637, "aa_methionine_g":  0.207, "aa_cystine_g": 0.321,
            "aa_phenylalanine_g": 0.665, "aa_valine_g":    0.688,
            "aa_histidine_g":   0.275,
        },
    },
    {
        "name": "Nutritional yeast",
        "fdc_id": None,
        "animal": False,
        "diaas": 0.72,
        "nutrients": {
            # Cystine estimate from amino acid composition studies (DIAAS data sparse)
            "protein_g":        52.00,
            "aa_tryptophan_g":  0.660, "aa_threonine_g":   2.460,
            "aa_isoleucine_g":  2.520, "aa_leucine_g":     3.600,
            "aa_lysine_g":      3.110, "aa_methionine_g":  0.860, "aa_cystine_g": 0.240,
            "aa_phenylalanine_g": 2.000, "aa_valine_g":    2.770,
            "aa_histidine_g":   1.180,
        },
    },
    {
        "name": "Soy protein isolate",
        "fdc_id": 174276,
        "animal": False,
        "diaas": 0.97,
        "nutrients": {
            # Source: USDA SR Legacy FDC 174276 — Soy protein isolate
            "protein_g":        86.04,
            "aa_tryptophan_g":  1.143, "aa_threonine_g":   3.579,
            "aa_isoleucine_g":  4.382, "aa_leucine_g":     7.133,
            "aa_lysine_g":      5.379, "aa_methionine_g":  1.145, "aa_cystine_g": 0.833,
            "aa_phenylalanine_g": 4.870, "aa_valine_g":    4.487,
            "aa_histidine_g":   2.425,
        },
    },
    {
        "name": "Pea protein powder",
        "fdc_id": None,
        "animal": False,
        "diaas": 0.82,
        "nutrients": {
            # Cystine estimate for commercial pea protein isolate (~80% protein)
            "protein_g":        80.00,
            "aa_tryptophan_g":  0.730, "aa_threonine_g":   2.700,
            "aa_isoleucine_g":  3.440, "aa_leucine_g":     5.950,
            "aa_lysine_g":      5.360, "aa_methionine_g":  0.930, "aa_cystine_g": 0.600,
            "aa_phenylalanine_g": 3.760, "aa_valine_g":    3.630,
            "aa_histidine_g":   1.550,
        },
    },
    # ---- Animal sources ----
    # dairy_egg=True: allowed for vegetarians. meat/fish entries have animal=True only.
    {
        "name": "Egg, whole, cooked",
        "fdc_id": 173424,
        "animal": True,
        "dairy_egg": True,
        "diaas": 1.13,
        "nutrients": {
            # Source: USDA SR Legacy FDC 173424
            "protein_g":        12.56,
            "aa_tryptophan_g":  0.153, "aa_threonine_g":   0.556,
            "aa_isoleucine_g":  0.671, "aa_leucine_g":     1.086,
            "aa_lysine_g":      0.904, "aa_methionine_g":  0.392, "aa_cystine_g": 0.292,
            "aa_phenylalanine_g": 0.668, "aa_valine_g":    0.858,
            "aa_histidine_g":   0.298,
        },
    },
    {
        "name": "Cheese, cheddar",
        "fdc_id": 171241,
        "animal": True,
        "dairy_egg": True,
        "diaas": 1.08,
        "nutrients": {
            # Source: USDA SR Legacy FDC 171241
            "protein_g":        24.90,
            "aa_tryptophan_g":  0.320, "aa_threonine_g":   0.880,
            "aa_isoleucine_g":  1.220, "aa_leucine_g":     2.380,
            "aa_lysine_g":      1.850, "aa_methionine_g":  0.650, "aa_cystine_g": 0.096,
            "aa_phenylalanine_g": 1.280, "aa_valine_g":    1.600,
            "aa_histidine_g":   0.720,
        },
    },
    {
        "name": "Greek yogurt, plain",
        "fdc_id": 170903,
        "animal": True,
        "dairy_egg": True,
        "diaas": 1.14,
        "nutrients": {
            # Source: USDA SR Legacy FDC 170903
            "protein_g":        9.95,
            "aa_tryptophan_g":  0.049, "aa_threonine_g":   0.338,
            "aa_isoleucine_g":  0.456, "aa_leucine_g":     0.785,
            "aa_lysine_g":      0.699, "aa_methionine_g":  0.253, "aa_cystine_g": 0.028,
            "aa_phenylalanine_g": 0.408, "aa_valine_g":    0.560,
            "aa_histidine_g":   0.230,
        },
    },
    {
        "name": "Whey protein powder",
        "fdc_id": 173218,
        "animal": True,
        "dairy_egg": True,
        "diaas": 1.09,
        "nutrients": {
            # Source: USDA SR Legacy FDC 173218 (whey protein concentrate, ~78g protein)
            "protein_g":        78.00,
            "aa_tryptophan_g":  1.680, "aa_threonine_g":   5.800,
            "aa_isoleucine_g":  5.900, "aa_leucine_g":    10.100,
            "aa_lysine_g":      8.900, "aa_methionine_g":  2.250, "aa_cystine_g": 1.670,
            "aa_phenylalanine_g": 3.100, "aa_valine_g":    5.300,
            "aa_histidine_g":   1.700,
        },
    },
    {
        "name": "Chicken breast, cooked",
        "fdc_id": 171477,
        "animal": True,
        "diaas": 1.08,
        "nutrients": {
            # Source: USDA SR Legacy FDC 171477
            "protein_g":        31.02,
            "aa_tryptophan_g":  0.365, "aa_threonine_g":   1.326,
            "aa_isoleucine_g":  1.452, "aa_leucine_g":     2.476,
            "aa_lysine_g":      2.778, "aa_methionine_g":  0.740, "aa_cystine_g": 0.322,
            "aa_phenylalanine_g": 1.277, "aa_valine_g":    1.566,
            "aa_histidine_g":   0.942,
        },
    },
    {
        "name": "Salmon, cooked",
        "fdc_id": 175168,
        "animal": True,
        "diaas": 1.00,
        "nutrients": {
            # Source: USDA SR Legacy FDC 175168
            "protein_g":        25.44,
            "aa_tryptophan_g":  0.285, "aa_threonine_g":   1.115,
            "aa_isoleucine_g":  1.159, "aa_leucine_g":     2.054,
            "aa_lysine_g":      2.338, "aa_methionine_g":  0.800, "aa_cystine_g": 0.300,
            "aa_phenylalanine_g": 0.990, "aa_valine_g":    1.312,
            "aa_histidine_g":   0.757,
        },
    },
]

# Index for fast keyword lookup of complement table entries
_COMPLEMENT_INDEX: dict[str, dict] = {c["name"].lower(): c for c in _COMPLEMENT_TABLE}


def complement_table_names() -> list[str]:
    """Names of all foods in the internal curated complement table.

    Used by the web backend to search the user's own food cache for a real
    match to each curated entry before falling back to the entry's generic
    literature profile — see suggest_complements()'s cache_candidates parameter.
    """
    return [c["name"] for c in _COMPLEMENT_TABLE]


def _find_complement_by_name(food_name: str) -> dict | None:
    """Match a food name against the complement table by keyword, return entry or None."""
    name_lower = food_name.lower()
    # Exact match first
    if name_lower in _COMPLEMENT_INDEX:
        return _COMPLEMENT_INDEX[name_lower]
    # Keyword substring match
    for entry_name, entry in _COMPLEMENT_INDEX.items():
        # Use first word of entry name as a keyword
        primary_kw = entry_name.split(",")[0].strip()
        if primary_kw in name_lower or name_lower in primary_kw:
            return entry
    return None


def _estimate_aa_from_curated(nutrients: Nutrients, food_name: str) -> Nutrients | None:
    """Merge in amino acid data from the curated complement table, scaled to
    `nutrients`' own protein content. Returns None if `nutrients` already has
    real AA data, no curated entry matches `food_name`, or either side has no
    usable protein figure to scale by.

    This is the "auto-estimate" fallback used by suggest_complements() for a
    real cached/pantry food that lacks its own amino acid panel — distinct
    from the user-driven "estimate amino acids from another food" tool, which
    lets the user pick any food (not just this ~20-entry table) as the source
    and persists the result. This one is recomputed fresh each call and never
    saved, so it can't accidentally preempt that more accurate, user-chosen
    estimate.
    """
    if has_amino_acid_data(nutrients):
        return None
    entry = _find_complement_by_name(food_name)
    if not entry:
        return None
    ref_protein = entry["nutrients"].get("protein_g", 0)
    actual_protein = nutrients.get("protein_g", 0)
    if ref_protein <= 0 or actual_protein <= 0:
        return None
    scale = actual_protein / ref_protein
    merged = dict(nutrients)
    for k, v in entry["nutrients"].items():
        if k.startswith("aa_"):
            merged[k] = v * scale
    return merged


def get_complement_nutrients(food_name: str) -> Nutrients | None:
    """
    Return the nutrient profile from the complement table for a food name,
    or None if not found. Used as a fallback when USDA cache lacks AA data.
    """
    entry = _find_complement_by_name(food_name)
    return entry["nutrients"] if entry else None


def _score_one_complement(
    base_nutrients: Nutrients,
    base_gaps: list,
    base_digestibility: float,
    cand_nutrients: Nutrients,
    cand_diaas: float | None,
    target_aa: str,
    cand_digestibility: float | None = None,
    base_dig_aa: dict[str, float] | None = None,
    max_grams: float | None = None,
) -> dict | None:
    """
    Compute suggestion metrics for one candidate food targeting a specific AA gap
    in base_nutrients.  Returns None if the candidate cannot close that gap.

    cand_digestibility: the candidate's TRUE ILEAL DIGESTIBILITY (diaas.get_digestibility),
        used to weight its amino acids in the pooled solve below.  This must not be
        the candidate's DIAAS score: DIAAS already folds in the food's own
        limiting-AA shortfall, so using it as a digestibility factor double-counts that
        shortfall and makes plant complements look like they drag the pool down when they
        don't (sesame TID 0.84 vs DIAAS 0.44).  When None (a caller with no name to look
        it up from), the solve treats the candidate at base_digestibility — the older
        uniform-pool math — and predicted_diaas falls back to cand_diaas, then 1.0.

    base_dig_aa: the base pool's DIGESTIBLE amino acids (g, paired AAs already
        combined), when the base is itself a mix of sources at different
        digestibilities — _build_pairs passes base*base_digestibility + food A at
        A's own TID.  Default: base_nutrients' AAs × base_digestibility.

    Solves the pooled equation for grams X, each source at its own digestibility:
        (D_base + alpha*X*d_cand) / (base_protein + beta*X) = r
    where D_base = base digestible target AA, alpha = cand_aa/100, beta =
    cand_protein/100, r = reference ratio.  Valid only when alpha*d_cand > r*beta.
    (This used to assume the whole pool, candidate included, was at the base's
    digestibility — which undercounted a well-digested complement such as soy
    isolate, TID 0.95, against a 0.84 meal and sized it out of range.)

    The resulting scores are pooled digestible scores; new_scores carries them
    divided by base_digestibility, so callers' existing "new_scores × digestibility"
    rescaling lands on the pooled value.  target_aa is returned so the display can
    say which gap the amount was sized to close.

    max_grams: the food's per-meal limit (complement_meal_limit).  When closing
    the gap would take more than that (but no more than
    MAX_PRACTICAL_GAP_CLOSER_GRAMS), the result is evaluated AT the limit
    instead: "capped": True, "closing_grams" = what full closure would take,
    and the target gap left only partly closed.

    Extracted from the _score_candidate closure inside suggest_complements so that
    _build_pairs can re-use the same formula with a different base (post-first-food).
    """
    bd = max(base_digestibility, 0.01)
    # base_digestibility 1.0 is the "no digestibility data" default; pooling a
    # real candidate TID against it would penalize every candidate, so that
    # case keeps the uniform math (as the reduction guard below always has).
    pooled = cand_digestibility is not None and base_digestibility < 1.0
    solve_dig = cand_digestibility if pooled else bd
    base_protein = base_nutrients.get("protein_g", 0.0)
    if base_protein <= 0:
        return None

    def _aa(n: Nutrients, k: str) -> float:
        v = n.get(k, 0.0)
        if k in _AA_PAIRS:
            v += n.get(_AA_PAIRS[k], 0.0)
        return v

    if base_dig_aa is None:
        base_dig_aa = {k: _aa(base_nutrients, k) * bd for k in ESSENTIAL_AMINO_ACIDS
                       if k in base_nutrients}

    alpha = _aa(cand_nutrients, target_aa) / 100.0
    beta = cand_nutrients.get("protein_g", 0.0) / 100.0
    r = AA_REFERENCE_MG_PER_G_PROTEIN[target_aa] / 1000.0
    denom = alpha * solve_dig - r * beta
    if denom <= 0:
        return None
    grams = (r * base_protein - base_dig_aa.get(target_aa, 0.0)) / denom
    if grams <= 0 or grams > MAX_PRACTICAL_GAP_CLOSER_GRAMS:
        return None
    closing_grams = grams
    capped = max_grams is not None and grams > max_grams
    if capped:
        grams = max_grams

    def _pooled(X: float, d: float) -> dict[str, float]:
        """Digestible score per AA for base + X g of the candidate at digestibility d."""
        P = base_protein + beta * X
        out: dict[str, float] = {}
        for k in ESSENTIAL_AMINO_ACIDS:
            b = base_dig_aa.get(k)
            c = _aa(cand_nutrients, k) * X / 100.0
            if b is None and c <= 0:
                continue
            out[k] = ((b or 0.0) + c * d) / (AA_REFERENCE_MG_PER_G_PROTEIN[k] / 1000.0 * P)
        return out

    new_adj = _pooled(grams, solve_dig)
    if not capped:
        # The solve lands the target exactly on 1.0; guard against float shortfall.
        new_adj[target_aa] = max(new_adj.get(target_aa, 1.0), 1.0)
    new_gaps = sorted((k for k, v in new_adj.items() if v < _MIN_GAP_SCORE),
                      key=lambda k: new_adj[k])
    if target_aa in new_gaps and not capped:
        return None
    gaps_closed = len(base_gaps) - len(new_gaps)
    original_gap_set = {aa for aa, _, _ in base_gaps}
    opens_new_gap = bool(set(new_gaps) - original_gap_set)
    closes_primary = (target_aa == base_gaps[0][0]) if base_gaps else False
    protein_added = cand_nutrients.get("protein_g", 0) * grams / 100
    dig_added = protein_added * (cand_diaas if cand_diaas is not None else 1.0)
    # Predicted DIAAS for the combined pool, per-source digestibility.  With a TID
    # this is the same pool the solve used; without one it keeps the older
    # cand_diaas fallback (see cand_digestibility above).
    if cand_digestibility is not None:
        comp_dig = cand_digestibility
    else:
        comp_dig = cand_diaas if cand_diaas is not None else 1.0
    pred_scores = new_adj if comp_dig == solve_dig else _pooled(grams, comp_dig)
    predicted_diaas: float | None = min(pred_scores.values()) if pred_scores else None
    # Reject if the addition would leave the pool's DIAAS lower than it is now —
    # i.e. it closes the target gap only by opening a worse one.  Compared against
    # the base's own pooled DIAAS (same measure), not its digestibility: a meal at
    # TID 0.84 but DIAAS 0.69 is improved by anything that lifts it above 0.69.
    base_scores = _pooled(0.0, solve_dig)
    base_diaas = min(base_scores.values()) if base_scores else None
    if (predicted_diaas is not None and base_diaas is not None and base_digestibility < 1.0
            and predicted_diaas < base_diaas):
        return None
    if capped and base_diaas is not None and predicted_diaas is not None \
            and predicted_diaas <= base_diaas:
        return None  # at the limit it doesn't help at all
    return {
        "grams":                    round(grams),
        "capped":                   capped,
        "closing_grams":            round(closing_grams),
        "target_aa":                target_aa,
        "new_scores":               {k: v / bd for k, v in new_adj.items()},
        "new_complete":             bool(new_adj) and all(v >= 1.0 for v in new_adj.values()),
        "gaps_closed":              gaps_closed,
        "opens_new_gap":            opens_new_gap,
        "closes_primary":           closes_primary,
        "remaining_gaps":           len(new_gaps),
        "protein_added":            protein_added,
        "digestible_protein_added": dig_added,
        "diaas":                    cand_diaas,
        "predicted_diaas":          predicted_diaas,
        "comp_nutrients":           cand_nutrients,
    }


def suggest_complements(
    base_nutrients: Nutrients,
    pantry_candidates: list[dict],
    diet_pref: str = "all",
    base_digestibility: float = 1.0,
    base_food_name: str | None = None,
    max_improver_grams: float = 300,
    cache_candidates: list[dict] | None = None,
    exclude_names: set[str] | None = None,
    uncap_names: set[str] | None = None,
    recipe_candidates: list[dict] | None = None,
    boost_only: bool = False,
) -> dict[str, list[dict]]:
    """
    Suggest complement foods to close essential amino acid gaps.

    boost_only: for a base with no gap big enough to close (none below
        _MIN_GAP_SCORE) but some amino acid still under 1.0 after digestion
        (a food held back by digestibility alone). Only the diaas_improvers
        tier is built, and an improver qualifies only if it brings the pooled
        DIAAS to 1.0, i.e. makes the combination complete. Ignored when the
        base has a real gap; returns empty tiers when nothing is short at all.

    pantry_candidates: list of dicts, each with:
        "name": str
        "nutrients": dict | None   (per-100g; None if not in USDA cache)
        "diaas": float | None
    cache_candidates: real foods from the user's broader food cache (not just
        pantry) that match a curated-table entry by name — same dict shape as
        pantry_candidates. When one is found for a given curated entry, it's
        used in place of that entry's generic profile in the "general" tier
        (see complement_table_names() for the names to search the cache for).
    recipe_candidates: the user's recipes that are NOT on hand (not in the
        pantry) — same dict shape as pantry_candidates, plus "recipe_id". They
        join the "general" tier: things the user could make, beside the
        curated table's foods. Recipes that are on hand go in pantry_candidates.
    diet_pref: "all" includes all sources; "vegetarian" allows dairy/eggs but not
        meat/fish; "plant_only" excludes all animal-sourced entries.
    exclude_names: suggestion names (case-insensitive) to omit entirely — e.g. foods
        the user has flagged "ignore" in the UI. Applied to pantry, general, and
        (transitively, since they're built from the same candidate pools) the pairs
        and diaas_improvers tiers.
    base_food_name: used to look up true ileal digestibility for DIAAS-improver
        calculations; falls back to base_digestibility if None.
    Per-meal limits: each candidate may carry "max_meal_g" (the user's own
        limit) and "serving_g" (label serving, grams); see complement_meal_limit().
        A gap-closer that needs more than its limit is offered AT the limit,
        marked "capped" and ranked after the ones that close within theirs.
    uncap_names: suggestion names (case-insensitive) whose limit the user has
        lifted for this one page view — they get the full closing amount.

    Any candidate (pantry or general) that has real nutrient data but lacks its
    own amino acid panel is auto-estimated via the curated table (scaled to its
    own protein content) rather than dropped — see _estimate_aa_from_curated().
    Result dicts carry "estimated": True when this happened.

    Returns {"pantry": [...], "general": [...], "diaas_improvers": [...]}
    Gap-closer dicts contain:
        name, grams, new_scores, new_complete, gaps_closed, estimated,
        remaining_gaps, protein_added, digestible_protein_added, diaas
    DIAAS-improver dicts contain:
        name, steps (list of {grams, new_diaas}), grams (largest step),
        current_diaas, new_diaas (at largest step), estimated,
        protein_added, digestible_protein_added, diaas
    """
    gaps = get_aa_gaps(base_nutrients, digestibility=base_digestibility)
    if gaps:
        boost_only = False
    elif boost_only:
        gaps = get_aa_gaps(base_nutrients, digestibility=base_digestibility, threshold=1.0)
    if not gaps:
        return {"pantry": [], "general": [], "pairs": [], "diaas_improvers": []}

    primary_aa, _primary_score, primary_deficit_g = gaps[0]

    # True ileal digestibility for the base food (separate from DIAAS score).
    # Used only for the DIAAS-improver tier which mirrors diaas.meal_level_diaas().
    from diaas import FAO_REFERENCE as _FAO_REF, _IAA_PAIRS as _DIAAS_PAIRS
    from diaas import get_digestibility as _get_dig
    if base_food_name:
        base_tid, _ = _get_dig(base_food_name)
    else:
        base_tid = base_digestibility  # DIAAS used as TID proxy when name unavailable

    def _cand_tid(name: str | None) -> float | None:
        """Candidate's true ileal digestibility, for the pooled-DIAAS projection.
        None when there's no name to look up — _score_one_complement then falls back."""
        if not name:
            return None
        return _get_dig(name)[0]

    def _score_candidate(nutrients_100g: dict, diaas: float | None,
                         target_aa: str, cand_name: str | None = None,
                         max_grams: float | None = None) -> dict | None:
        """Delegate to the module-level helper using this closure's base context."""
        return _score_one_complement(
            base_nutrients, gaps, base_digestibility,
            nutrients_100g, diaas, target_aa,
            cand_digestibility=_cand_tid(cand_name),
            max_grams=max_grams,
        )

    uncap_lower = {n.lower() for n in (uncap_names or ())}

    def _limit_for(cand: dict) -> tuple[float, str, bool]:
        """(per-meal limit, where it came from, set by the user?) for a candidate."""
        user_g = cand.get("max_meal_g")
        g, src = complement_meal_limit(
            cand["name"], user_g=user_g,
            serving_g=cand.get("serving_weight_g") if cand.get("recipe_id") else cand.get("serving_g"),
            is_recipe=bool(cand.get("recipe_id")),
        )
        return g, src, bool(user_g)

    def _cap_for(cand: dict) -> float | None:
        """The limit to apply, or None when the user lifted it for this page view."""
        if cand["name"].lower() in uncap_lower:
            return None
        return _limit_for(cand)[0]

    def _diaas_improver_score(
        comp_nutrients: dict,
        comp_name: str,
        comp_diaas_val: float | None,
        max_grams: float = 300,
    ) -> dict | None:
        """
        Find a stepped progression of practical servings of comp that improve the
        combined pooled DIAAS (base + complement), using numerical search.

        Uses pooled DIAAS methodology (consistent with diaas.meal_level_diaas):
          pooled_dig_aa_k = base_aa_k * base_tid + comp_aa_k/100 * X * d_comp
          ratio_k(X) = pooled_dig_aa_k / (FAO_ref_k/1000 * (base_protein + comp_protein/100 * X))
          DIAAS(X) = min_k(ratio_k(X))

        The analytical formula can only solve for AAs where the complement's
        digestibility-weighted AA/protein ratio exceeds the target threshold.  Foods
        like nutritional yeast are strong in most AAs but weak in Met+Cys — they
        can still meaningfully raise DIAAS even though they can't analytically close
        every gap.  The numerical approach handles that correctly.

        max_grams: cap on the largest step shown; use 120 for meal/food/daily
            contexts, 300 for recipe contexts.

        Returns None if no step within max_grams achieves ≥ 0.03 DIAAS improvement
        (in boost_only mode: if no step brings the pooled DIAAS to 1.0).
        """
        target = 1.0 if boost_only else 0.90
        base_protein = base_nutrients.get("protein_g", 0.0)
        comp_protein = comp_nutrients.get("protein_g", 0.0)
        if base_protein <= 0 or comp_protein <= 0:
            return None

        d_comp, _ = _get_dig(comp_name)
        P = base_protein
        Q = comp_protein / 100.0  # raw protein per gram of complement

        def _pooled_diaas(X: float) -> float:
            new_protein = P + Q * X
            ratios: dict[str, float] = {}
            for aa_key, ref_mg_per_g in _FAO_REF.items():
                secondary = _DIAAS_PAIRS.get(aa_key)
                base_aa = base_nutrients.get(aa_key, 0.0)
                if secondary:
                    base_aa += base_nutrients.get(secondary, 0.0)
                comp_aa = comp_nutrients.get(aa_key, 0.0)
                if secondary:
                    comp_aa += comp_nutrients.get(secondary, 0.0)
                if base_aa <= 0 and comp_aa <= 0:
                    continue
                pooled = base_aa * base_tid + comp_aa / 100.0 * X * d_comp
                ref_g = ref_mg_per_g / 1000.0 * new_protein
                if ref_g > 0:
                    ratios[aa_key] = pooled / ref_g
            return min(ratios.values()) if ratios else 0.0

        current_diaas_val = _pooled_diaas(0.0)
        if current_diaas_val >= target:
            return None  # base already meets target

        # Standard step sizes; trim to max_grams cap.
        if max_grams <= 120:
            all_steps = [15, 30, 60, 120]
        else:
            all_steps = [30, 60, 100, 150, 200, 300]
        step_sizes = [s for s in all_steps if s <= max_grams]
        if max_grams < all_steps[-1] and (not step_sizes or step_sizes[-1] < max_grams):
            # A per-food limit between the standard steps is itself a step.
            step_sizes.append(round(max_grams))

        # Evaluate pooled DIAAS at each step.
        steps: list[dict] = []
        prev_diaas = current_diaas_val
        best_raw = current_diaas_val
        for X in step_sizes:
            d = _pooled_diaas(X)
            if d > current_diaas_val + 0.005 and d > prev_diaas - 0.005:
                # Capped at the protein absorbed, as diaas.meal_level_diaas
                # caps it: past DIAAS 1.0, protein × min(1, DIAAS) would
                # count protein that is never absorbed.
                dcp = round(min((P + Q * X) * min(1.0, d), P * base_tid + Q * X * d_comp), 1)
                steps.append({"grams": X, "new_diaas": round(d, 2), "dcp": dcp})
                prev_diaas = d
                best_raw = max(best_raw, d)

        if not steps:
            return None
        best_diaas = steps[-1]["new_diaas"]
        if boost_only:
            if best_raw < 1.0:
                return None  # never makes the combination complete within the cap
        elif best_diaas < current_diaas_val + 0.03:
            return None  # no meaningful improvement within the cap

        best_X = steps[-1]["grams"]
        protein_added = Q * best_X
        dig_added = protein_added * (comp_diaas_val if comp_diaas_val is not None else d_comp)
        return {
            "steps":                    steps,
            "grams":                    best_X,   # largest step (for ranking)
            "current_diaas":            round(current_diaas_val, 2),
            "new_diaas":                round(best_diaas, 2),
            "protein_added":            protein_added,
            "digestible_protein_added": dig_added,
            "diaas":                    comp_diaas_val,
            "comp_nutrients":           comp_nutrients,
        }

    def _build_suggestions(candidates: list[dict]) -> tuple[list[dict], list[dict]]:
        gap_closers: list[dict] = []
        diaas_improvers: list[dict] = []
        seen_names: set[str] = set()
        for cand in candidates:
            name = cand["name"]
            fdc_id = cand.get("fdc_id")
            recipe_id = cand.get("recipe_id")
            serving_weight_g = cand.get("serving_weight_g")
            if name in seen_names:
                continue
            cand_nutrients = cand.get("nutrients")
            cand_diaas = cand.get("diaas") or get_diaas(name)
            estimated = False
            # If no nutrients from cache, try the complement table
            if cand_nutrients is None:
                entry = _find_complement_by_name(name)
                if entry:
                    cand_nutrients = entry["nutrients"]
                    cand_diaas = cand_diaas or entry["diaas"]
            elif not has_amino_acid_data(cand_nutrients):
                # Real food, real macros, but no AA panel of its own — auto-estimate
                # from the curated table rather than silently dropping it.
                merged = _estimate_aa_from_curated(cand_nutrients, name)
                if merged is not None:
                    cand_nutrients = merged
                    cand_diaas = cand_diaas or get_diaas(name)
                    estimated = True
            if cand_nutrients is None:
                continue
            # Try gap-closer first (targeted AA-ratio formula), most limiting
            # gap first. A food that would need more than its per-meal limit
            # comes back capped — partway on that gap at the limit — which
            # still beats fully closing a minor gap with a token amount.
            cap = _cap_for(cand)
            limit_g, limit_src, user_limit = _limit_for(cand)
            metrics = None
            for target_aa, _score, _deficit in ([] if boost_only else gaps):
                metrics = _score_candidate(cand_nutrients, cand_diaas, target_aa, name, max_grams=cap)
                if metrics is not None:
                    break
            extra = {"recipe_id": recipe_id, "serving_weight_g": serving_weight_g, "estimated": estimated,
                     "limit_g": round(limit_g), "limit_source": limit_src, "user_limit": user_limit,
                     "uncapped": cap is None and metrics is not None
                                 and metrics["closing_grams"] > limit_g}
            if metrics is not None:
                seen_names.add(name)
                gap_closers.append({"name": name, "fdc_id": fdc_id, **extra, **metrics})
            else:
                # Try DIAAS-improver (pooled DIAAS formula with per-food digestibilities)
                imp = _diaas_improver_score(cand_nutrients, name, cand_diaas,
                                           max_grams=min(max_improver_grams, cap or max_improver_grams))
                if imp is not None:
                    seen_names.add(name)
                    diaas_improvers.append({"name": name, "fdc_id": fdc_id, **extra, **imp})
        # Sort gap-closers: primary-gap first, then most gaps closed, then smallest grams.
        gap_closers.sort(key=lambda r: (r["capped"], not r.get("closes_primary"), -r["gaps_closed"], r["grams"]))
        # Sort DIAAS-improvers: best resulting DIAAS first, then smallest grams.
        diaas_improvers.sort(key=lambda r: (-r["new_diaas"], r["grams"]))
        return gap_closers, diaas_improvers

    def _diet_allows(c: dict) -> bool:
        if not c.get("animal", False):
            return True
        if diet_pref == "all":
            return True
        if diet_pref == "vegetarian":
            return bool(c.get("dairy_egg", False))
        return False  # plant_only

    def _diet_allows_by_name(name: str) -> bool:
        """Like _diet_allows, but for a pantry/recipe candidate that isn't itself a
        curated-table entry — matched against the table by name (same keyword match
        used elsewhere) so real foods like "Organic Eggs" are still diet-filtered.
        Foods with no curated match are allowed through (no basis to exclude them).
        """
        entry = _find_complement_by_name(name)
        return _diet_allows(entry) if entry else True

    exclude_lower = {n.lower() for n in (exclude_names or ())}
    if exclude_lower:
        pantry_candidates = [c for c in pantry_candidates if c["name"].lower() not in exclude_lower]
    if diet_pref != "all":
        pantry_candidates = [c for c in pantry_candidates if _diet_allows_by_name(c["name"])]

    pantry_gap_closers, pantry_diaas_improvers = _build_suggestions(pantry_candidates)

    # General suggestions from the curated table, filtered by dietary preference.
    pantry_names_lower = {c["name"].lower() for c in pantry_candidates}
    pantry_fdc_ids = {c["fdc_id"] for c in pantry_candidates if c.get("fdc_id") is not None}

    # Index cache_candidates (real foods matching a curated entry by name) so the
    # general tier prefers real cached data over the entry's generic profile.
    cache_by_curated_key: dict[str, dict] = {}
    for cc in (cache_candidates or []):
        entry = _find_complement_by_name(cc["name"])
        if entry and entry["name"].lower() not in cache_by_curated_key:
            cache_by_curated_key[entry["name"].lower()] = cc

    general_candidates = []
    for c in _COMPLEMENT_TABLE:
        if c["name"].lower() in pantry_names_lower or c["name"].lower() in exclude_lower or not _diet_allows(c):
            continue
        real = cache_by_curated_key.get(c["name"].lower())
        if real is not None and real["name"].lower() in exclude_lower:
            continue
        if real is not None and real.get("fdc_id") in pantry_fdc_ids:
            # Same cached food already present via pantry/recipe candidates
            # (under a different display name) — don't show it a second time
            # under the general tier.
            continue
        if real is not None:
            general_candidates.append({
                "name": real["name"], "fdc_id": real.get("fdc_id"),
                "nutrients": real.get("nutrients"), "diaas": real.get("diaas") or c["diaas"],
                "max_meal_g": real.get("max_meal_g"), "serving_g": real.get("serving_g"),
            })
        else:
            general_candidates.append(
                {"name": c["name"], "fdc_id": c.get("fdc_id"), "nutrients": c["nutrients"], "diaas": c["diaas"]}
            )
    for r in (recipe_candidates or []):
        name_lower = r["name"].lower()
        if name_lower in pantry_names_lower or name_lower in exclude_lower:
            continue
        if diet_pref != "all" and not _diet_allows_by_name(r["name"]):
            continue
        general_candidates.append(r)
    general_gap_closers, general_diaas_improvers = _build_suggestions(general_candidates)

    # Merge DIAAS-improvers from both sources, excluding names already in gap-closer lists.
    # A candidate can reach both pools (e.g. a pantry item whose name doesn't
    # literally match the curated table entry that also resolves to it via
    # load_cache_candidates) — dedupe by identity (fdc_id/recipe_id, falling
    # back to name) so the same food isn't shown twice.
    gap_closer_names = {s["name"].lower() for s in pantry_gap_closers + general_gap_closers}
    all_diaas_improvers = []
    seen_improver_keys: set = set()
    for s in pantry_diaas_improvers + general_diaas_improvers:
        if s["name"].lower() in gap_closer_names:
            continue
        key = s.get("fdc_id") or s.get("recipe_id") or s["name"].lower()
        if key in seen_improver_keys:
            continue
        seen_improver_keys.add(key)
        all_diaas_improvers.append(s)
    all_diaas_improvers.sort(key=lambda r: (-r["new_diaas"], r["grams"]))

    # --- Gap-cascade pairs ---------------------------------------------------
    # All candidates (pantry first for preference, then general) deduplicated by name.
    all_candidate_names: set[str] = set()
    all_candidates_ordered: list[dict] = []
    for c in pantry_candidates:
        if c["name"] not in all_candidate_names:
            # Resolve nutrients + diaas the same way _build_suggestions does.
            cand_n = c.get("nutrients")
            cand_d = c.get("diaas") or get_diaas(c["name"])
            if cand_n is None:
                entry = _find_complement_by_name(c["name"])
                if entry:
                    cand_n = entry["nutrients"]
                    cand_d = cand_d or entry["diaas"]
            if cand_n is not None:
                all_candidate_names.add(c["name"])
                all_candidates_ordered.append({
                    "name": c["name"], "fdc_id": c.get("fdc_id"),
                    "recipe_id": c.get("recipe_id"),
                    "serving_weight_g": c.get("serving_weight_g"),
                    "nutrients": cand_n, "diaas": cand_d,
                    "max_meal_g": c.get("max_meal_g"), "serving_g": c.get("serving_g"),
                })
    for c in general_candidates:
        if c["name"] not in all_candidate_names and c.get("nutrients"):
            all_candidate_names.add(c["name"])
            all_candidates_ordered.append(c)

    def _build_pairs() -> list[dict]:
        """
        Gap-cascade pairs: food A closes the primary gap but opens a new one;
        food B closes what A left behind.  Both foods together achieve a complete
        amino acid profile.  Each unique unordered pair (A, B) is tested once.
        """
        pairs: list[dict] = []
        seen_pair_keys: set[frozenset] = set()

        for cand_a in all_candidates_ordered:
            a_name = cand_a["name"]
            a_nutrients = cand_a["nutrients"]
            a_diaas = cand_a["diaas"]
            a_fdc_id = cand_a.get("fdc_id")
            a_recipe_id = cand_a.get("recipe_id")
            a_serving_wt = cand_a.get("serving_weight_g")

            # Score A against the original primary gap.
            primary_aa = gaps[0][0]
            a_m = _score_one_complement(
                base_nutrients, gaps, base_digestibility,
                a_nutrients, a_diaas, primary_aa,
                cand_digestibility=_cand_tid(a_name),
                max_grams=_cap_for(cand_a),
            )
            if a_m is None or a_m["capped"]:
                continue
            # Skip A if it alone leaves no gaps — it's already a strong
            # single-food suggestion and pairing adds no value.  (Not "opens no
            # new gap": A can close the primary gap yet leave an original one.)
            if a_m["remaining_gaps"] == 0:
                continue

            combined_after_a: Nutrients = sum_nutrients(
                base_nutrients, scale_nutrients(a_nutrients, a_m["grams"])
            )
            # Pool after A with each source at its own digestibility, so B is
            # sized against what A actually leaves behind (a_m's own scores).
            a_tid = _cand_tid(a_name)
            a_dig = (a_tid if a_tid is not None and base_digestibility < 1.0
                     else max(base_digestibility, 0.01))
            dig_aa_after_a: dict[str, float] = {}
            for k in ESSENTIAL_AMINO_ACIDS:
                pk = _AA_PAIRS.get(k)
                b_v = base_nutrients.get(k, 0.0) + (base_nutrients.get(pk, 0.0) if pk else 0.0)
                a_v = a_nutrients.get(k, 0.0) + (a_nutrients.get(pk, 0.0) if pk else 0.0)
                if k in base_nutrients or a_v > 0:
                    dig_aa_after_a[k] = (b_v * max(base_digestibility, 0.01)
                                         + a_v * a_m["grams"] / 100.0 * a_dig)
            p_after_a = combined_after_a.get("protein_g", 0.0)
            gaps_after_a: list = sorted(
                (
                    (k, v / (AA_REFERENCE_MG_PER_G_PROTEIN[k] / 1000.0 * p_after_a), None)
                    for k, v in dig_aa_after_a.items()
                    if p_after_a > 0
                ),
                key=lambda g: g[1],
            )
            gaps_after_a = [g for g in gaps_after_a if g[1] < _MIN_GAP_SCORE]
            if not gaps_after_a:
                continue

            for cand_b in all_candidates_ordered:
                b_name = cand_b["name"]
                if b_name == a_name:
                    continue
                pair_key: frozenset = frozenset([a_name, b_name])
                if pair_key in seen_pair_keys:
                    continue
                seen_pair_keys.add(pair_key)

                b_nutrients = cand_b["nutrients"]
                b_diaas = cand_b["diaas"]
                b_fdc_id = cand_b.get("fdc_id")
                b_recipe_id = cand_b.get("recipe_id")
                b_serving_wt = cand_b.get("serving_weight_g")

                b_target_aa = gaps_after_a[0][0]
                b_m = _score_one_complement(
                    combined_after_a, gaps_after_a, base_digestibility,
                    b_nutrients, b_diaas, b_target_aa,
                    cand_digestibility=_cand_tid(b_name),
                    base_dig_aa=dig_aa_after_a,
                    max_grams=_cap_for(cand_b),
                )
                if b_m is None or b_m["capped"]:
                    continue
                # Only accept B if it closes all remaining gaps without opening new ones.
                if b_m["remaining_gaps"] > 0 or b_m["opens_new_gap"]:
                    continue

                total_grams = a_m["grams"] + b_m["grams"]
                if total_grams > 600:
                    continue

                a_prot = a_nutrients.get("protein_g", 0) * a_m["grams"] / 100
                b_prot = b_nutrients.get("protein_g", 0) * b_m["grams"] / 100
                a_dig  = a_prot * (a_diaas if a_diaas is not None else 1.0)
                b_dig  = b_prot * (b_diaas if b_diaas is not None else 1.0)

                pairs.append({
                    "foods": [
                        {"name": a_name, "fdc_id": a_fdc_id, "recipe_id": a_recipe_id,
                         "serving_weight_g": a_serving_wt, "diaas": a_diaas,
                         "grams": a_m["grams"],
                         "protein_added": round(a_prot, 1),
                         "dig_added":     round(a_dig,  1),
                         "comp_nutrients": a_nutrients},
                        {"name": b_name, "fdc_id": b_fdc_id, "recipe_id": b_recipe_id,
                         "serving_weight_g": b_serving_wt, "diaas": b_diaas,
                         "grams": b_m["grams"],
                         "protein_added": round(b_prot, 1),
                         "dig_added":     round(b_dig,  1),
                         "comp_nutrients": b_nutrients},
                    ],
                    "total_grams":         total_grams,
                    # gaps_closed: all AAs at score ≥ 0.95 (the gap threshold).
                    # Stronger than new_complete (which requires ≥ 1.0) but the
                    # practically meaningful result for multi-food combinations.
                    "gaps_closed":         b_m["remaining_gaps"] == 0,
                    "new_complete":        b_m["new_complete"],
                    "new_scores":          b_m["new_scores"],
                    "predicted_diaas":     b_m.get("predicted_diaas"),
                    "total_protein_added": round(a_prot + b_prot, 1),
                    "total_dig_added":     round(a_dig  + b_dig,  1),
                })

        # Sort: smallest total grams first; gap-closure bonus only when ≤50 g total.
        pairs.sort(key=lambda p: (
            0.0 if (p["gaps_closed"] and p["total_grams"] <= 50) else 1.0,
            p["total_grams"],
        ))
        return pairs

    complement_pairs = [] if boost_only else _build_pairs()

    return {
        "pantry":          pantry_gap_closers,
        "general":         general_gap_closers,
        "pairs":           complement_pairs,
        "diaas_improvers": all_diaas_improvers,
    }


# ---------------------------------------------------------------------------
# DIAAS (Digestible Indispensable Amino Acid Score) lookup
# ---------------------------------------------------------------------------
# Values from FAO 2013 and peer-reviewed digestion studies.
# Each entry: (keywords_any_match, score).  First matching entry wins.
# Keywords are matched against the lowercased food name.
# More specific entries must come before more general ones.

_DIAAS_TABLE: list[tuple[tuple[str, ...], float]] = [
    # Animal proteins — high digestibility
    (("whey",),                                     1.09),
    (("egg",),                                      1.13),
    (("milk", "dairy", "yogurt", "kefir"),          1.14),
    (("cheese", "casein"),                          1.08),
    (("beef", "bison", "venison"),                  1.00),
    (("chicken", "turkey", "poultry"),              1.08),
    (("pork", "ham", "bacon"),                      0.99),
    (("salmon", "tuna", "cod", "tilapia", "shrimp",
      "fish", "seafood", "clam", "oyster"),         1.00),
    # Collagen/gelatin — near-zero DIAAS: tryptophan is essentially absent
    (("collagen", "gelatin"),                        0.04),
    # Soy — best plant source
    (("soy protein isolate",),                      0.97),
    (("soy protein concentrate",),                  0.92),
    (("tofu", "tempeh", "edamame", "miso",
      "soybeans", "soya"),                          0.84),
    # Other legumes
    (("pea protein",),                              0.82),
    (("quinoa",),                                   0.85),
    (("chickpea", "garbanzo"),                      0.83),
    (("lentil",),                                   0.75),
    (("black bean", "beans, black"),                0.75),
    (("kidney bean", "beans, kidney"),              0.75),
    (("navy bean", "haricot", "beans, navy"),       0.75),
    (("pinto bean", "beans, pinto"),                0.73),
    (("lima bean", "beans, lima"),                  0.72),
    (("mung bean", "beans, mung"),                  0.73),
    (("bean",),                                     0.75),   # generic legume fallback
    (("peas", "split pea"),                         0.79),
    # Yeast — direct DIAAS data is sparse; estimate from PDCAAS literature
    (("nutritional yeast",),                        0.72),
    # Cocoa / cacao — estimate from AA profile and plant protein digestibility
    (("cocoa", "cacao", "chocolate"),               0.78),
    # Spirulina / chlorella — high protein density but limited digestibility
    (("spirulina", "chlorella"),                    0.67),
    # Mushrooms — modest protein, digestibility varies by species
    (("mushroom",),                                 0.60),
    # Nuts and seeds
    (("hemp seed", "hemp protein", "hemp milk"),     0.63),
    (("flax seed", "flaxseed", "linseed"),          0.52),
    (("peanut",),                                   0.52),
    (("almond",),                                   0.40),
    (("sunflower seed",),                           0.53),
    (("pumpkin seed", "pepita"),                    0.64),
    (("chia seed",),                                0.56),
    (("sesame", "tahini"),                          0.42),
    (("walnut", "pecan", "cashew", "pistachio",
      "hazelnut", "macadamia"),                     0.50),
    # Grains
    (("rice protein",),                             0.59),
    (("okara",),                                    0.75),  # soy byproduct; must precede generic "flour" catch-all
    (("lentil pasta", "lentil noodle"),             0.75),  # must precede generic pasta catch-all
    (("chickpea pasta", "chickpea noodle"),         0.83),  # must precede generic pasta catch-all
    (("vital wheat gluten",),                        0.67),  # AA-computed (lysine-limited); SID 0.86 per FAO FNP 92
    (("seitan", "wheat protein", "gluten"),          0.46),
    (("brown rice", "whole grain rice"),            0.59),
    (("white rice",),                               0.62),
    (("oat",),                                      0.57),
    (("wheat", "bread", "pasta", "flour", "noodle",
      "tortilla", "cracker", "cereal"),             0.46),
    (("corn", "maize", "polenta", "grits"),         0.45),
    (("barley",),                                   0.53),
    (("rye",),                                      0.49),
    (("buckwheat",),                                0.75),
    (("amaranth",),                                 0.76),
    (("millet",),                                   0.54),
    # Vegetables with notable protein
    (("potato",),                                   0.71),
    (("broccoli",),                                 0.73),
    (("spinach",),                                  0.52),
    (("pea",),                                      0.79),
]


def get_diaas(food_name: str) -> float | None:
    """
    Return the DIAAS score for a food by keyword matching, or None if unknown.
    Scores > 1.0 are capped at 1.0 (excess doesn't add benefit beyond completeness).
    """
    name = food_name.lower()
    for keywords, score in _DIAAS_TABLE:
        if any(kw in name for kw in keywords):
            return min(score, 1.0)
    return None


# ---------------------------------------------------------------------------
# Anti-nutrient flags
# ---------------------------------------------------------------------------
# Each entry: patterns, suppress_if, problem, group, cause, solution_label,
# solution. A food is flagged when any pattern matches its name and no
# suppress_if pattern does. Patterns are regexes matched as WHOLE WORDS
# (\b on both sides; a trailing s? allows a plural) — plain substrings used
# to flag peaches ("pea"), goat cheese ("oat"), nutmeg and doughnuts ("nut"),
# jelly beans and coffee ("bean") and cornstarch ("corn") until 2026-10-14.
# tests/test_usda.py's TestAntinutrientMatching holds the reviewed examples
# both ways. Entries sharing a `group` merge into one displayed note.
# solution_label / solution may be None for issues with no actionable remedy.
# Sources: manual #antinutrients and its footnotes.

# Not legumes, or not eaten as one, though the name has a legume word in it.
_NOT_LEGUME = (r"jelly", r"coffee", r"cocoa", r"cacao", r"vanilla", r"snap", r"green beans?",
               r"string beans?", r"wax beans?")
# An oil, as against an oil-roasted nut or seed (which keeps its phytate).
_AN_OIL = r"oils?(?![- ]roasted)"

_LEGUME_WORDS = (r"beans?", r"lentils?", r"chickpeas?", r"garbanzos?", r"peas", r"pea",
                 r"split peas?", r"soybeans?", r"soy beans?", r"edamame", r"tofu", r"tempeh",
                 r"hummus", r"falafel", r"dh?al", r"peanuts?", r"peanut butter")

_ANTINUTRIENT_TABLE: list[dict] = [
    {
        "patterns":       _LEGUME_WORDS,
        "suppress_if":    _NOT_LEGUME,
        "problem":        "Mineral absorption problem",
        "group":          "phytate",
        "cause":          "phytates are present",
        "solution_label": "Best reduction",
        "solution":       "soak or sprout before cooking",
    },
    {
        # Raw/dried legumes only: lectin (phytohaemagglutinin, most of all in
        # red kidney beans) and trypsin inhibitors. FDA Bad Bug Book.
        "patterns":       (r"beans?", r"lentils?", r"chickpeas?", r"garbanzos?", r"soybeans?",
                           r"soy beans?"),
        "suppress_if":    _NOT_LEGUME + (r"cooked", r"boiled", r"baked", r"roasted", r"canned",
                                         r"tofu", r"tempeh", r"hummus", r"refried", r"sprouted",
                                         r"soup", r"chili", r"sauce", r"paste", r"pasta",
                                         r"noodles?"),
        "problem":        "Food safety: cook dried beans fully",
        "group":          "lectin",
        "cause":          "raw or dried, they carry lectins and trypsin inhibitors",
        "solution_label": "Required",
        "solution":       ("soak at least 5 hours, pour the water away, and boil in fresh water for "
                           "at least 30 minutes — red kidney beans most of all; a slow cooker "
                           "doesn't get hot enough"),
    },
    {
        "patterns":       (r"oats?", r"oatmeal", r"wheat", r"bran", r"whole[- ]grain", r"rye",
                           r"barley", r"bulgur", r"spelt", r"buckwheat"),
        # Vital wheat gluten is the washed-out protein; the phytate stays in the bran.
        "suppress_if":    (r"wheat starch", r"(vital )?wheat gluten"),
        "problem":        "Mineral absorption problem",
        "group":          "phytate",
        "cause":          "phytates are present",
        "solution_label": "Best reduction",
        "solution":       "fermentation (sourdough) or soaking",
    },
    {
        "patterns":       (r"spinach", r"swiss chard", r"chard", r"beet greens?", r"rhubarb"),
        "suppress_if":    (),
        "problem":        "Mineral absorption problem",
        "group":          "oxalate",
        "cause":          "high oxalate reduces calcium uptake from this food specifically",
        "solution_label": None,
        "solution":       None,
    },
    {
        "patterns":       (r"almonds?",),
        "suppress_if":    (r"almond milk", r"almond extract", r"almond beverage"),
        "problem":        "Mineral absorption problem",
        "group":          "oxalate_phytate",
        "cause":          "oxalate & phytate present",
        "solution_label": "Reduces both",
        "solution":       "roasting or soaking",
    },
    {
        "patterns":       (r"nuts?", r"walnuts?", r"hazelnuts?", r"cashews?", r"pecans?",
                           r"pistachios?", r"macadamias?", r"brazil ?nuts?", r"pine nuts?",
                           r"seeds?", r"sesame", r"tahini", r"sunflower", r"pumpkin seeds?",
                           r"pepitas?", r"chia", r"flax(seeds?)?", r"linseeds?", r"hemp"),
        "suppress_if":    (r"peanuts?", r"chestnuts?", r"almonds?", _AN_OIL, r"dressing"),
        "problem":        "Mineral absorption problem",
        "group":          "phytate",
        "cause":          "phytates are present",
        "solution_label": "Moderate reduction",
        "solution":       "roasting",
    },
    {
        # Dried-corn staples, where pellagra came from; not sweet corn (a
        # vegetable), starch, syrup or oil, nor niacin-fortified cereals.
        "patterns":       (r"corn", r"cornmeal", r"corn flour", r"polenta", r"grits", r"maize"),
        "suppress_if":    (r"tortillas?", r"masa", r"hominy", r"nixtamal\w*", r"sweet", r"cob",
                           r"starch", r"syrup", _AN_OIL, r"flakes", r"cereals?", r"baby corn",
                           r"corned", r"pop ?corn"),
        "problem":        "Vitamin bioavailability problem",
        "group":          "niacin",
        "cause":          "niacin is bound — not usable unless nixtamalized",
        "solution_label": "Nixtamalized forms are fine",
        "solution":       "tortilla, masa, hominy",
    },
]

_SLOW_COOKER_RE = re.compile(r"\b(slow[- ]?cook\w*|crock[- ]?pots?|crockpots?)\b", re.IGNORECASE)


def _word_re(patterns: tuple) -> re.Pattern | None:
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b", re.IGNORECASE) if patterns else None


for _entry in _ANTINUTRIENT_TABLE:
    _entry["_match"] = _word_re(_entry["patterns"])
    _entry["_suppress"] = _word_re(_entry["suppress_if"])


def get_antinutrient_flags(food_name: str) -> list[dict]:
    """
    Return consolidated anti-nutrient flags for a food.

    Each flag dict: {"problem": str, "cause": str, "group": str,
                     "solutions": [(label, description), ...]}
    Entries sharing the same group are merged into one flag.
    """
    name = food_name or ""
    groups: dict[str, dict] = {}
    for entry in _ANTINUTRIENT_TABLE:
        if not entry["_match"].search(name):
            continue
        if entry["_suppress"] and entry["_suppress"].search(name):
            continue
        g = entry["group"]
        if g not in groups:
            groups[g] = {
                "problem":   entry["problem"],
                "cause":     entry["cause"],
                "group":     g,
                "solutions": [],
            }
        if entry["solution"]:
            groups[g]["solutions"].append((entry["solution_label"], entry["solution"]))

    return list(groups.values())


def slow_cooker_bean_risk(ingredient_names: list[str], instructions: str | None) -> list[str]:
    """The ingredients flagged as raw or dried legumes (the lectin note), when
    the instructions mention a slow cooker or Crock-Pot — which the FDA warns
    doesn't get hot enough to destroy kidney-bean lectin. Empty otherwise."""
    if not instructions or not _SLOW_COOKER_RE.search(instructions):
        return []
    out: list[str] = []
    for n in ingredient_names:
        if n not in out and any(f["group"] == "lectin" for f in get_antinutrient_flags(n)):
            out.append(n)
    return out


# ---------------------------------------------------------------------------
# Volume-to-mass density lookup
# ---------------------------------------------------------------------------
# Each entry: (keyword_tuple, grams_per_ml).  First match wins.
# More specific entries must come before more general ones.

_DENSITY_TABLE: list[tuple[tuple[str, ...], float]] = [
    # Specific products first
    (("nutritional yeast",),                                    0.61),
    (("peanut butter", "almond butter", "tahini"),              1.07),
    (("maple syrup",),                                          1.32),
    (("honey",),                                                1.42),
    (("olive oil", "coconut oil", "vegetable oil", "canola oil",
      "avocado oil", "sesame oil"),                             0.92),
    (("butter",),                                              0.91),
    # Powders / flours
    (("cocoa powder",),                                         0.47),
    (("protein powder", "whey powder", "protein isolate",
      "protein concentrate"),                                   0.50),
    (("baking powder", "baking soda"),                          0.90),
    (("powdered sugar", "confectioner",),                       0.56),
    (("brown sugar",),                                          0.93),
    (("sugar",),                                                0.85),
    (("salt, ", "table salt", "sea salt", "kosher salt"),       1.22),
    (("all-purpose flour", "white flour"),                      0.53),
    (("whole wheat flour",),                                    0.52),
    (("vital wheat gluten",),                                   0.51),  # 121 g/cup
    (("flour",),                                                0.53),
    (("cocoa",),                                                0.47),
    # Dried fruits
    (("raisin",),                                                  0.63),  # 149 g/cup; King Arthur Baking weight chart
    (("dried cranberr", "craisin"),                                0.48),  # 114 g/cup; King Arthur Baking weight chart
    (("dried apricot",),                                           0.54),  # 128 g/cup diced; King Arthur Baking weight chart
    (("date",),                                                    0.74),  # 175 g/cup whole pitted; Sweet2Eat baking reference
    # Grains / seeds
    (("rolled oat", "old-fashioned oat", "quick oat"),          0.36),
    (("oat",),                                                  0.36),
    (("quinoa",),                                               0.71),
    (("brown rice", "wild rice"),                               0.85),
    (("white rice",),                                           0.88),
    (("rice",),                                                 0.86),
    (("chia seed",),                                            0.77),
    (("flax seed", "flaxseed"),                                 0.67),
    (("hemp seed",),                                            0.57),
    (("sesame seed",),                                          0.60),
    (("sunflower seed",),                                       0.56),
    (("pumpkin seed", "pepita"),                                0.46),
    (("poppy seed",),                                           0.56),
    # Nuts (whole/chopped)
    (("almond", "walnut", "pecan", "cashew",
      "pistachio", "hazelnut", "macadamia"),                    0.60),
    (("peanut",),                                               0.60),
    # Legumes (cooked) — USDA descriptions use "Beans, [type], mature seeds, cooked" format;
    # cooked beans absorb water and are less dense than dry (~0.72 g/ml vs 0.77 dry).
    (("beans, pinto", "beans, black", "beans, kidney", "beans, navy",
      "beans, great", "beans, garbanzo", "beans, small", "beans, large",
      "lentils, mature", "chickpeas, mature"),                  0.72),
    # Legumes (dried)
    (("lentil",),                                               0.77),
    (("chickpea", "garbanzo"),                                  0.81),
    (("black bean", "kidney bean", "navy bean",
      "pinto bean", "bean"),                                    0.77),
    # Liquids
    (("oil",),                                                  0.92),
    (("milk", "cream", "buttermilk", "kefir"),                  1.03),
    (("juice",),                                                1.04),
    (("broth", "stock"),                                        1.00),
    (("vinegar",),                                              1.01),
    (("water",),                                                1.00),
    # Dried herbs & spices — specific ones first (flaked/leafy herbs are much
    # lighter per volume than ground powders or seeds; values from common
    # spoon-for-spoon weight references, e.g. King Arthur / USDA SR).
    (("pepper flakes", "crushed red pepper", "chili flakes",
      "crushed pepper", "pepper, crushed", "red pepper, crushed"), 0.35),
    (("black pepper", "white pepper", "peppercorn"),            0.44),
    (("pepper, red or cayenne", "cayenne"),                     0.45),
    (("cinnamon",),                                             0.51),
    (("cumin",),                                                0.48),
    (("paprika",),                                              0.45),
    (("garlic powder",),                                        0.45),
    (("onion powder",),                                         0.45),
    (("ginger, ground", "ground ginger"),                       0.43),
    (("nutmeg",),                                                0.48),
    (("allspice",),                                             0.44),
    (("turmeric",),                                             0.44),
    (("chili powder",),                                         0.45),
    (("curry powder",),                                         0.40),
    (("cloves",),                                                0.51),
    (("coriander",),                                            0.45),
    (("oregano",),                                              0.18),
    (("basil",),                                                0.13),
    (("thyme",),                                                0.28),
    (("rosemary",),                                             0.20),
    (("spices, sage",),                                         0.28),
    (("dill weed",),                                            0.18),
    (("parsley",),                                              0.15),
    (("bay leaf", "bay leaves"),                                0.15),
    (("marjoram",),                                             0.16),
    (("tarragon",),                                             0.18),
    (("poultry seasoning", "italian seasoning", "seasoning"),   0.35),
    # Generic fallback for any other dried spice — USDA names these foods
    # "Spices, <name>", so this catches ones not itemized above. Approximate;
    # kept last so any more specific match above always wins.
    (("spices,", "spices ("),                                   0.40),
]

# Last-resort g/ml for a volume someone typed for a food nothing above
# recognizes (density_with_source(last_resort=True)): a spoonful of dried
# herb or spice is the usual case, and refusing the amount outright blocked
# entering seasonings people only ever measure by the spoon. Marked
# "≈ generic" like any table density, so it can be replaced by a real weight.
LAST_RESORT_DENSITY_G_PER_ML = 0.45


# Volume portions measured in a state other than the plain food: get_density_g_per_ml()
# falls back to these only. Word-bounded, so "unsifted" / "unpacked" count as plain.
_QUALIFIED_VOLUME_RE = re.compile(r"\b(?:whipped|packed|heaping|sifted)\b")


def get_density_g_per_ml(food_name: str, portions: list[dict], *,
                         last_resort: bool = False) -> float | None:
    """Estimate g/ml density for a food — see density_with_source()."""
    return density_with_source(food_name, portions, last_resort=last_resort)[0]


def density_with_source(food_name: str, portions: list[dict], *,
                        last_resort: bool = False) -> tuple[float | None, str | None]:
    """
    Estimate g/ml density for a food, and say where it came from:
    (density, "portion") from one of the food's own volume portions,
    (density, "table") from the generic keyword table, or (None, None).
    A "table" density is a guess for that kind of food, which pages mark on
    every amount converted with it (portions.uses_generic_density()).

    1. The food's own portions first — a cup/tablespoon/teaspoon entry that
       yields a plausible density (0.15–1.6 g/ml). Those are facts about
       this particular food (often ones the user set in the Portions
       editor); the static table used to win, so a 99 g cup the user had
       just saved for an okara flour lost to the generic "flour" 0.53 g/ml
       and "1/3 c" came out 41.8 g instead of 33 g.
       A portion qualified as whipped, packed, heaping or sifted ("cup,
       whipped") is used only when no plain one gives a density: heavy
       cream's first cup portion is "cup, whipped" (120 g), so "3/4 c" of
       the liquid came out 90 g instead of 179 g from "cup, fluid".
       Bracketed asides are ignored for this ("cup, fluid (yields 2 cups
       whipped)" is plain).
       Millilitre portions count too ("100 milliliter" = 90.7 g, olive oil).
    2. Static keyword table when the food has no usable volume portion.
    3. With last_resort=True (amount entry, where a volume must never be
       refused): (LAST_RESORT_DENSITY_G_PER_ML, "table").
    4. Otherwise (None, None) if density cannot be determined.
    """
    # The food's own portions first
    _VOL_ANCHORS = [
        ("cup",        236.6),
        ("tablespoon",  14.8),
        ("tbsp",        14.8),
        ("tbs",         14.8),
        ("teaspoon",     4.9),
        ("tsp",          4.9),
        ("fl oz",       29.6),
        ("milliliter",   1.0),
        ("millilitre",   1.0),
    ]
    # Case-sensitive abbreviations expanded before lowercasing (T=tablespoon, t=teaspoon, c=cup)
    _ABBREV = [
        (r"\bT\b", "tablespoon"),
        (r"\bt\b", "teaspoon"),
        (r"\bc\b", "cup"),
    ]
    def _qualified(p: dict) -> bool:
        plain = re.sub(r"\([^)]*\)", " ", p.get("description") or "").lower()
        return bool(_QUALIFIED_VOLUME_RE.search(plain))

    ordered = [p for p in (portions or []) if not _qualified(p)]
    ordered += [p for p in (portions or []) if _qualified(p)]
    for p in ordered:
        raw = p["description"]
        for pat, word in _ABBREV:
            raw = re.sub(pat, word, raw)
        desc = raw.lower()
        gw = p.get("gram_weight", 0)
        if gw <= 0:
            continue
        # Parse leading number so "2 tablespoons" uses 2×14.8 ml, not 1×14.8 ml
        m = re.match(r'^(\d+)/(\d+)', desc.strip())
        if m:
            count = int(m.group(1)) / int(m.group(2))
        else:
            m2 = re.match(r'^(\d+(?:\.\d+)?)', desc.strip())
            count = float(m2.group(1)) if m2 else 1.0
        anchors = list(_VOL_ANCHORS)
        if re.search(r"\bml\b", desc):
            anchors.append(("ml", 1.0))
        for vol_word, ml_val in anchors:
            if vol_word in desc:
                density = gw / (count * ml_val)
                if 0.15 <= density <= 1.6:
                    return density, "portion"


    # Static table when the food's portions don't settle it
    name = food_name.lower()
    for keywords, density in _DENSITY_TABLE:
        if any(kw in name for kw in keywords):
            return density, "table"

    if last_resort:
        return LAST_RESORT_DENSITY_G_PER_ML, "table"
    return None, None

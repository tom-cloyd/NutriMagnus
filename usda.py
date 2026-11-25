# usda.py — backwards-compatible re-export shim.
# To work on this code, edit usda_api.py or usda_nutrients.py directly.
#   usda_api.py      — HTTP client: API key, search_foods, get_food_detail
#   usda_nutrients.py — nutrient math, AA analysis, DIAAS, complements, density
# Docs: README-numa-documentation.md, Architecture: "usda.py — backwards-compatible shim"

from usda_api import (       # noqa: F401
    NUTRIENT_MAP,
    DERIVED_NUTRIENTS,
    ESSENTIAL_AMINO_ACIDS,
    ALL_AMINO_ACIDS,
    AA_REFERENCE_MG_PER_G_PROTEIN,
    USDAError,
    DEMO_LIMIT_REASON,
    demo_limit_hit,
    get_api_key,
    set_api_key,
    clean_api_key,
    check_api_key,
    record_api_key_check,
    get_api_key_check,
    get_search_boost_page_size,
    set_search_boost_page_size,
    search_foods,
    get_nutrient_values,
    get_water_values,
    get_food_portions_raw,
    usda_portion_description,
    _parse_food,             # used by tests
    _alias_matches as search_aliases,
)
from usda_api import get_food_detail as online_food_detail  # noqa: F401
from usda_nutrients import (  # noqa: F401
    Nutrients,
    COMPARE_GROUPS,
    MAX_PRACTICAL_GAP_CLOSER_GRAMS,
    complement_meal_limit,
    scale_nutrients,
    sum_nutrients,
    has_amino_acid_data,
    has_macro_data,
    aa_indicator,
    has_confirmed_aa_data,
    protein_completeness,
    nutrient_label,
    get_aa_gaps,
    get_complement_nutrients,
    complement_table_names,
    suggest_complements,
    get_diaas,
    get_antinutrient_flags,
    slow_cooker_bean_risk,
    get_density_g_per_ml,
    density_with_source,
    LAST_RESORT_DENSITY_G_PER_ML,
)

# The parser for one USDA food record (an API response, or one record of a
# bulk-download file: scripts/build_usda_data.py), under a public name.
parse_food = _parse_food


def get_food_detail(fdc_id: int) -> dict:
    """One USDA food in full. SR Legacy and Foundation foods come from NuMa's
    own bundled copy (usda_local.py), never the network; any other USDA food
    (Branded, Survey) from the USDA API (usda_api.get_food_detail, which
    raises USDAError on failure)."""
    import usda_local
    local = usda_local.get_food_detail_by_id(fdc_id)
    return local if local is not None else online_food_detail(fdc_id)

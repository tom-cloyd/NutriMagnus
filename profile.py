"""
profile.py — User profile and personalized RDA computation for numa.

Profiles are stored in ~/.config/numa/profiles/{name}.json.
The active profile name is recorded in ~/.config/numa/active_profile.txt.
Legacy single-profile installs (profile.json) are migrated automatically to
profiles/Default.json on first run.
RDA targets follow the 2020-2025 USDA Dietary Guidelines and NIH/Institute
of Medicine Dietary Reference Intakes (DRIs).
Docs: README-numa-documentation.md, Architecture: "profile.py — User profile and RDA"
"""

from __future__ import annotations

import json
import pathlib
import re
from dataclasses import asdict, dataclass, field
from typing import Optional

import platform_utils as _platform_utils

_CONFIG_DIR      = _platform_utils.get_config_dir()
_LEGACY_FILE     = _CONFIG_DIR / "profile.json"
_PROFILES_DIR    = _CONFIG_DIR / "profiles"
_ACTIVE_NAME_FILE = _CONFIG_DIR / "active_profile.txt"

# Activity level keys → Mifflin-St Jeor multipliers
ACTIVITY_LEVELS: dict[str, float] = {
    "sedentary":   1.2,
    "light":       1.375,
    "moderate":    1.55,
    "active":      1.725,
    "very_active": 1.9,
}

ACTIVITY_LABELS: dict[str, str] = {
    "sedentary":   "Sedentary (desk job, little exercise)",
    "light":       "Lightly active (1–3 days/week)",
    "moderate":    "Moderately active (3–5 days/week)",
    "active":      "Very active (6–7 days/week)",
    "very_active": "Extra active (daily + physical job)",
}

SEX_VALUES: tuple[str, ...] = ("male", "female", "other")

# PROT-AGE's "older people": from this age compute_rda() raises the daily
# protein minimum (same threshold as protein_per_meal.OLDER_ADULT_AGE).
PROTEIN_OLDER_ADULT_AGE = 65

# Whose reference values set the water goals (compute_rda). Both are adult
# Adequate Intakes for TOTAL water, drinks and food together; neither scales
# with body weight (see nice_water_band() for the one weight-based figure).
WATER_REFERENCES: dict[str, str] = {
    "iom":  "US Institute of Medicine (2004): 3.7 L men, 2.7 L women",
    "efsa": "European Food Safety Authority (2010): 2.5 L men, 2.0 L women",
}


@dataclass
class UserProfile:
    age: int
    sex: str           # "male", "female", or "other"
    weight_kg: float
    height_cm: float
    activity_level: str  # key from ACTIVITY_LEVELS
    weight_unit: str = "kg"        # "kg" or "lb" — controls display
    height_unit: str = "cm"        # "cm" or "imperial" — controls display
    name: str = "Default"          # profile display name; also used as filename stem
    use_oxalate_data: bool = False  # enable Harvard oxalate data lookup for foods
    glucose_tolerance: str = ""    # "", "normal", or "impaired" — default population for GI table lookup
    gl_day_target: float | None = None  # personal daily glycemic load budget (a limit); None = off
    optimal_targets: dict = field(default_factory=dict)  # nutrient_key -> per-day target, native unit
    max_limits: dict = field(default_factory=dict)       # nutrient_key -> per-day cap, native unit
    water_reference: str = "iom"   # key from WATER_REFERENCES — whose figures set the water goals


# ---------------------------------------------------------------------------
# Unit conversion helpers
# ---------------------------------------------------------------------------

def lb_to_kg(lb: float) -> float:
    return lb / 2.20462


def kg_to_lb(kg: float) -> float:
    return kg * 2.20462


def ftin_to_cm(feet: float, inches: float) -> float:
    return (feet * 12.0 + inches) * 2.54


def cm_to_ftin(cm: float) -> tuple[int, float]:
    """Return (whole_feet, decimal_inches) for a cm value."""
    total_inches = cm / 2.54
    feet = int(total_inches // 12)
    inches = total_inches % 12
    return feet, inches


def format_weight(kg: float, unit: str) -> str:
    """Format weight showing preferred unit plus metric in parentheses."""
    if unit == "lb":
        return f"{kg_to_lb(kg):.1f} lb  ({kg:.1f} kg)"
    return f"{kg:.1f} kg"


def format_height(cm: float, unit: str) -> str:
    """Format height showing preferred unit plus metric in parentheses."""
    if unit == "imperial":
        feet, inches = cm_to_ftin(cm)
        return f"{feet}'{inches:.0f}\"  ({cm:.1f} cm)"
    return f"{cm:.1f} cm"


# ---------------------------------------------------------------------------
# Input parsers
# ---------------------------------------------------------------------------

def parse_weight(text: str) -> tuple[Optional[float], str]:
    """
    Parse a weight string. Returns (kg, unit) where unit is "lb" or "kg".
    Returns (None, "") if the input cannot be parsed.

    Accepted formats:
      "80"          → 80.0 kg
      "80 kg"       → 80.0 kg
      "176 lbs"     → 176 / 2.20462 kg, unit "lb"
      "176.4 lb"    → same
      "176 pounds"  → same
    """
    text = text.strip()
    if not text:
        return None, ""
    # Pounds: number + lb/lbs/pound/pounds
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:lbs?|pounds?)$", text, re.IGNORECASE)
    if m:
        return lb_to_kg(float(m.group(1))), "lb"
    # Kilograms: number + optional kg
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:kg)?$", text, re.IGNORECASE)
    if m:
        val = float(m.group(1))
        return val, "kg"
    return None, ""


def parse_height(text: str) -> tuple[Optional[float], str]:
    """
    Parse a height string. Returns (cm, unit) where unit is "imperial" or "cm".
    Returns (None, "") if the input cannot be parsed.

    Accepted formats (imperial):
      "5'10\""    5 feet 10 inches
      "5'10"      same, no trailing quote
      "5 10"      same, space-separated
      "5ft 10in"  same, word units
      "5ft10"     same, no space
      "6'"        6 feet exactly
      "6ft"       same

    Accepted formats (metric):
      "178"       178 cm
      "178.5"     178.5 cm
      "178 cm"    same
    """
    text = text.strip()
    if not text:
        return None, ""

    # Feet + inches: 5'10", 5'10, 5 10, 5ft10in, 5ft 10, etc.
    ftin_patterns = [
        # 5'10" or 5'10 (quote then digits, optional trailing quote)
        r"""^(\d+)\s*[''′]\s*(\d+(?:\.\d+)?)\s*[""″]?$""",
        # 5 ft 10 in / 5ft10in / 5feet10inches
        r"^(\d+)\s*(?:ft|feet|foot)\s*(\d+(?:\.\d+)?)\s*(?:in|inch|inches)?$",
        # bare "5 10" — two plain integers (ambiguous but common)
        r"^(\d{1,1})\s+(\d{1,2})$",
    ]
    for pattern in ftin_patterns:
        m = re.match(pattern, text, re.IGNORECASE)
        if m:
            feet, inches = float(m.group(1)), float(m.group(2))
            # Sanity: feet 3–8, inches 0–11
            if 3 <= feet <= 8 and 0 <= inches <= 11:
                return ftin_to_cm(feet, inches), "imperial"

    # Feet only: 6', 6ft, 6feet
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:ft|feet|foot|[''′])$", text, re.IGNORECASE)
    if m:
        feet = float(m.group(1))
        if 3 <= feet <= 8:
            return ftin_to_cm(feet, 0), "imperial"

    # Metric: number + optional "cm"
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:cm)?$", text, re.IGNORECASE)
    if m:
        val = float(m.group(1))
        return val, "cm"

    return None, ""


# ---------------------------------------------------------------------------
# Profile I/O — multi-profile support
# ---------------------------------------------------------------------------

def _migrate_legacy() -> None:
    """One-time migration: move old profile.json → profiles/Default.json."""
    if not _LEGACY_FILE.exists():
        return
    _PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    dest = _PROFILES_DIR / "Default.json"
    if not dest.exists():
        try:
            data = json.loads(_LEGACY_FILE.read_text())
            data.setdefault("name", "Default")
            dest.write_text(json.dumps(data, indent=2) + "\n")
        except Exception:
            return
    _LEGACY_FILE.rename(_LEGACY_FILE.parent / "profile.json.bak")


def list_profiles() -> list[str]:
    """Return sorted list of profile names (stems of *.json files in profiles dir)."""
    _migrate_legacy()
    if not _PROFILES_DIR.exists():
        return []
    return sorted(p.stem for p in _PROFILES_DIR.glob("*.json"))


def get_active_profile_name() -> str:
    """Return the active profile name, falling back to first available or 'Default'."""
    _migrate_legacy()
    if _ACTIVE_NAME_FILE.exists():
        name = _ACTIVE_NAME_FILE.read_text().strip()
        if name and (_PROFILES_DIR / f"{name}.json").exists():
            return name
    names = list_profiles()
    return names[0] if names else "Default"


def set_active_profile_name(name: str) -> None:
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _ACTIVE_NAME_FILE.write_text(name + "\n")


def load_profile(name: str | None = None) -> Optional[UserProfile]:
    """Load a named profile (or the active profile if name is None).
    Returns None if no profiles exist or the named profile is not found."""
    _migrate_legacy()
    if name is None:
        name = get_active_profile_name()
    path = _PROFILES_DIR / f"{name}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return UserProfile(
            age=int(data["age"]),
            sex=str(data["sex"]),
            weight_kg=float(data["weight_kg"]),
            height_cm=float(data["height_cm"]),
            activity_level=str(data["activity_level"]),
            weight_unit=str(data.get("weight_unit", "kg")),
            height_unit=str(data.get("height_unit", "cm")),
            name=str(data.get("name", name)),
            use_oxalate_data=bool(data.get("use_oxalate_data", False)),
            glucose_tolerance=str(data.get("glucose_tolerance", "")),
            gl_day_target=_positive_or_none(data.get("gl_day_target")),
            optimal_targets=dict(data.get("optimal_targets") or {}),
            max_limits=dict(data.get("max_limits") or {}),
            water_reference=(data.get("water_reference") if data.get("water_reference") in WATER_REFERENCES
                             else "iom"),
        )
    except (KeyError, ValueError, json.JSONDecodeError):
        return None


def _positive_or_none(value) -> float | None:
    """A stored optional number: a positive float, else None (off)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def save_profile(profile: UserProfile) -> None:
    """Save profile to profiles/{profile.name}.json and update active pointer."""
    _PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    path = _PROFILES_DIR / f"{profile.name}.json"
    _platform_utils.write_text_atomic(path, json.dumps(asdict(profile), indent=2) + "\n")


def delete_profile(name: str) -> bool:
    """Delete a profile by name. Returns True if it existed."""
    path = _PROFILES_DIR / f"{name}.json"
    if path.exists():
        path.unlink()
        return True
    return False


def rename_profile(old_name: str, new_name: str) -> bool:
    """Rename a profile file and update the active pointer if needed.
    Returns False if old_name doesn't exist or new_name is already taken."""
    old_path = _PROFILES_DIR / f"{old_name}.json"
    new_path = _PROFILES_DIR / f"{new_name}.json"
    if not old_path.exists() or new_path.exists():
        return False
    data = json.loads(old_path.read_text())
    data["name"] = new_name
    new_path.write_text(json.dumps(data, indent=2) + "\n")
    old_path.unlink()
    if get_active_profile_name() == old_name:
        set_active_profile_name(new_name)
    return True


# Keep for any callers that used the old single-file path
def get_profile_file() -> pathlib.Path:
    return _PROFILES_DIR / f"{get_active_profile_name()}.json"


# ---------------------------------------------------------------------------
# BMR and RDA
# ---------------------------------------------------------------------------

def bmr(profile: UserProfile) -> float:
    """Mifflin-St Jeor basal metabolic rate in kcal/day."""
    base = 10.0 * profile.weight_kg + 6.25 * profile.height_cm - 5.0 * profile.age
    if profile.sex == "male":
        return base + 5.0
    elif profile.sex == "female":
        return base - 161.0
    else:
        # "other": midpoint of male (+5) and female (-161)
        return base - 78.0


# IOM/NIH ODS-cited bioavailability adjustments for diets without heme iron
# (meat/fish/poultry) or with phytate-heavy staples that inhibit zinc
# absorption. Applied as a multiplier on the RDA itself — the standard way
# this guidance is expressed (e.g. "vegetarians may need up to 1.8x the iron
# RDA of non-vegetarians"), not as a discount on measured intake. "all" gets
# no adjustment; "vegetarian" and "plant_only" share the same multipliers —
# lacto-ovo vegetarians still lack heme iron, and legumes/grains (the shared
# staple across both patterns) are the primary source of the phytate effect
# on zinc, not meat's absence specifically.
# Sources: IOM (2001) DRI report for iron/zinc; NIH ODS Iron and Zinc Health
# Professional Fact Sheets — see user-manual.md Notes [^4][^5][^6].
_DIET_AWARE_RDA_MULTIPLIERS: dict[str, dict[str, float]] = {
    "vegetarian": {"iron_mg": 1.8, "zinc_mg": 1.5},
    "plant_only": {"iron_mg": 1.8, "zinc_mg": 1.5},
}


def drinks_floor(profile: UserProfile | None) -> float | None:
    """At 65+, the least a day's drinks should come to (g ≈ mL), else None:
    the ESPEN geriatric guideline's minimum (Volkert et al. 2019) — offer at
    least 2.0 L of drinks to older men, 1.6 L to older women, unless a
    clinical condition calls for otherwise. A WARNING FLOOR, shown on day
    totals only, under the IOM goal: it is not a lower need. Older people's
    need doesn't fall (less food water, weaker urine concentration, more
    protein recommended); the floor exists because thirst fades and many
    drink far too little (manual #water-older)."""
    if profile is None or profile.age < 65:
        return None
    return 2000.0 if profile.sex == "male" else 1600.0 if profile.sex == "female" else 1800.0


def compute_rda(profile: UserProfile, diet_pref: str = "all") -> dict[str, tuple[float, str, str]]:
    """
    Compute personalized Dietary Reference Intake targets from a UserProfile.

    Returns a dict mapping nutrient_key → (value, unit, rda_type) where
    rda_type is one of:
      "target"  — recommended intake (currently just calories)
      "minimum" — Recommended Dietary Allowance or Adequate Intake (includes
                  carbs_g, whose 130 g/day is the brain's minimum glucose
                  requirement — a genuine floor, not a target to hit exactly)
      "limit"   — tolerable upper intake / daily limit
      "goal"    — an amount to reach where going past it gains nothing (water
                  and drinks): coloured like a minimum below it, plain above

    "minimum" here means the DRI/RDA sense of the word: the daily amount
    that meets the needs of ~97-98% of healthy people in that age/sex group
    (NIH Office of Dietary Supplements) — not a bare-survival floor. See
    manual topic ?rda for the full definition and citation shown to users.

    Only nutrients tracked in usda.NUTRIENT_MAP are included, plus
    water_drinks_g (one of usda.DERIVED_NUTRIENTS): the IOM's drinks part of
    water_g's total-water Adequate Intake. (At 65+, drinks_floor() adds a
    warning floor on day totals.)
    Amino acids and phytonutrients without established DRIs are excluded.

    `diet_pref` ("all" | "vegetarian" | "plant_only", default "all") bumps
    the iron and zinc RDA to reflect reduced dietary bioavailability on
    vegetarian/plant-based patterns — see _DIET_AWARE_RDA_MULTIPLIERS and
    manual topic ?diet-bioavailability. This is the same preference value used
    elsewhere for complement-suggestion filtering (stored in the web app's
    prefs file); callers pass it through explicitly since profile.py itself
    has no dependency on app state.

    Sources: NIH Office of Dietary Supplements; USDA 2020-2025 Dietary
    Guidelines; Institute of Medicine Dietary Reference Intakes.
    """
    age = profile.age
    sex = profile.sex
    male = sex == "male"
    female = sex == "female"
    # "other" uses the midpoint of male and female values where they differ

    activity_factor = ACTIVITY_LEVELS.get(profile.activity_level, 1.55)
    calories = round(bmr(profile) * activity_factor)

    # Protein: RDA 0.8 g/kg for sedentary; higher for active individuals.
    # From 65, PROT-AGE (Bauer et al. 2013, manual [^67]): at least
    # 1.0-1.2 g/kg/day for older people, 1.2-1.5 g/kg for the active —
    # older muscle uses protein less efficiently (anabolic resistance).
    older = age >= PROTEIN_OLDER_ADULT_AGE
    if profile.activity_level in ("active", "very_active"):
        protein_g_per_kg = 1.5 if older else 1.2
    elif profile.activity_level == "moderate":
        protein_g_per_kg = 1.2 if older else 1.0
    else:
        protein_g_per_kg = 1.0 if older else 0.8
    protein_g = round(protein_g_per_kg * profile.weight_kg, 1)

    # Fiber (AI): 38g men, 25g women; after 50: 30g men, 21g women
    if male:
        fiber_g = 30.0 if age >= 50 else 38.0
    elif female:
        fiber_g = 21.0 if age >= 50 else 25.0
    else:
        fiber_g = 25.5 if age >= 50 else 31.5

    # Calcium (RDA)
    if male:
        calcium_mg = 1200.0 if age >= 70 else 1000.0
    elif female:
        calcium_mg = 1200.0 if age >= 51 else 1000.0
    else:
        calcium_mg = 1200.0 if age >= 60 else 1000.0

    # Iron (RDA): 8mg men; 18mg premenopausal women; 8mg post-menopausal
    if male:
        iron_mg = 8.0
    elif female:
        iron_mg = 8.0 if age >= 51 else 18.0
    else:
        iron_mg = 8.0 if age >= 51 else 13.0

    # Magnesium (RDA)
    if male:
        magnesium_mg = 420.0 if age >= 31 else 400.0
    elif female:
        magnesium_mg = 320.0 if age >= 31 else 310.0
    else:
        magnesium_mg = 370.0 if age >= 31 else 355.0

    # Potassium (AI)
    potassium_mg = 3400.0 if male else 2600.0 if female else 3000.0

    # Zinc (RDA)
    zinc_mg = 11.0 if male else 8.0 if female else 9.5

    # Iodine (RDA): 150 mcg, adults of any sex
    iodine_mcg = 150.0

    # Selenium (RDA): 55 mcg, adults of any sex
    selenium_mcg = 55.0

    # Vitamin A (RDA, mcg RAE)
    vitamin_a_mcg = 900.0 if male else 700.0 if female else 800.0

    # Vitamin C (RDA)
    vitamin_c_mg = 90.0 if male else 75.0 if female else 82.5

    # Vitamin D (RDA): 15 mcg (<70 yrs), 20 mcg (70+)
    vitamin_d_mcg = 20.0 if age >= 70 else 15.0

    # Vitamin E (RDA)
    vitamin_e_mg = 15.0

    # Vitamin K (AI)
    vitamin_k_mcg = 120.0 if male else 90.0 if female else 105.0

    # B vitamins (RDA)
    thiamin_mg    = 1.2 if male else 1.1
    riboflavin_mg = 1.3 if male else 1.1
    niacin_mg     = 16.0 if male else 14.0

    if age >= 51:
        b6_mg = 1.7 if male else 1.5
    else:
        b6_mg = 1.3

    folate_mcg = 400.0
    b12_mcg    = 2.4

    # Choline (AI)
    choline_mg = 550.0 if male else 425.0 if female else 487.5

    # Phosphorus (RDA)
    phosphorus_mg = 700.0

    # Total water (AI), adults of any age, from profile.water_reference:
    #   IOM 2004: 3.7 L men, 2.7 L women.
    #   EFSA 2010: 2.5 L men, 2.0 L women.
    # TOTAL water — drinks and the water in food together (food supplies
    # roughly a fifth), which is exactly what water_g sums. 1 g ≈ 1 mL.
    # Drinks goal, on the derived water_drinks_g row (numa_app/services/water.py):
    # the IOM's own beverage part of its total-water AI (IOM 2005: 3.0 L men,
    # 2.2 L women); EFSA publishes none, so its drinks goal is 80% of its total,
    # EFSA's own assumption that food supplies about 20%. For 65+ see also
    # drinks_floor() — a warning floor, not a lower goal.
    if getattr(profile, "water_reference", "iom") == "efsa":
        water_g = 2500.0 if male else 2000.0 if female else 2250.0
        water_drinks_g = 2000.0 if male else 1600.0 if female else 1800.0
    else:
        water_g = 3700.0 if male else 2700.0 if female else 3200.0
        water_drinks_g = 3000.0 if male else 2200.0 if female else 2600.0

    # Omega-3 ALA (AI). No official DRI exists for direct EPA/DHA intake —
    # only ALA has an established Adequate Intake. See usda docs / manual
    # topic ?omega3 for the ALA-to-EPA/DHA conversion caveat this implies,
    # especially for plant-based diets relying on ALA as their only source.
    omega3_ala_mg = 1600.0 if male else 1100.0 if female else 1350.0

    # Omega-6 linoleic acid (AI), IOM 2005: 17 g men / 12 g women aged 19-50,
    # 14 g / 11 g at 51+. Set at median US intake; deficiency is essentially
    # unknown on ordinary diets. Stored in mg like the other omega keys.
    if male:
        omega6_la_mg = 14000.0 if age >= 51 else 17000.0
    elif female:
        omega6_la_mg = 11000.0 if age >= 51 else 12000.0
    else:
        omega6_la_mg = 12500.0 if age >= 51 else 14500.0

    diet_multipliers = _DIET_AWARE_RDA_MULTIPLIERS.get(diet_pref, {})
    iron_mg = round(iron_mg * diet_multipliers.get("iron_mg", 1.0), 1)
    zinc_mg = round(zinc_mg * diet_multipliers.get("zinc_mg", 1.0), 1)

    rda = {
        # Macros
        "calories":      (float(calories), "kcal", "target"),
        "protein_g":     (protein_g,       "g",    "minimum"),
        "carbs_g":       (130.0,           "g",    "minimum"),
        "fiber_g":       (fiber_g,         "g",    "minimum"),
        "sodium_mg":     (2300.0,          "mg",   "limit"),
        "water_g":       (water_g,         "g",    "goal"),
        "omega3_ala_mg": (omega3_ala_mg,   "mg",   "minimum"),
        "omega6_la_mg":  (omega6_la_mg,    "mg",   "minimum"),
        # Minerals
        "calcium_mg":    (calcium_mg,      "mg",   "minimum"),
        "iron_mg":       (iron_mg,         "mg",   "minimum"),
        "magnesium_mg":  (magnesium_mg,    "mg",   "minimum"),
        "phosphorus_mg": (phosphorus_mg,   "mg",   "minimum"),
        "potassium_mg":  (potassium_mg,    "mg",   "minimum"),
        "zinc_mg":       (zinc_mg,         "mg",   "minimum"),
        "iodine_mcg":    (iodine_mcg,      "mcg",  "minimum"),
        "selenium_mcg":  (selenium_mcg,    "mcg",  "minimum"),
        # Vitamins
        "vitamin_a_mcg": (vitamin_a_mcg,   "mcg",  "minimum"),
        "vitamin_c_mg":  (vitamin_c_mg,    "mg",   "minimum"),
        "vitamin_d_mcg": (vitamin_d_mcg,   "mcg",  "minimum"),
        "vitamin_e_mg":  (vitamin_e_mg,    "mg",   "minimum"),
        "vitamin_k_mcg": (vitamin_k_mcg,   "mcg",  "minimum"),
        "thiamin_mg":    (thiamin_mg,       "mg",   "minimum"),
        "riboflavin_mg": (riboflavin_mg,   "mg",   "minimum"),
        "niacin_mg":     (niacin_mg,       "mg",   "minimum"),
        "b6_mg":         (b6_mg,           "mg",   "minimum"),
        "folate_mcg":    (folate_mcg,      "mcg",  "minimum"),
        "b12_mcg":       (b12_mcg,         "mcg",  "minimum"),
        "choline_mg":    (choline_mg,      "mg",   "minimum"),
    }
    rda["water_drinks_g"] = (water_drinks_g, "g", "goal")
    return rda


# NICE CG174 (intravenous fluid therapy in adults in hospital): routine
# maintenance starts at 25–30 mL/kg/day of water, capped at about 3 L, using
# ideal body weight in obesity. A resting-patient figure, shown on day pages
# for information only — never a goal (manual #water-weight).
NICE_ML_PER_KG = (25.0, 30.0)
NICE_CAP_ML = 3000.0
NICE_IBW_BMI = 30.0


def ideal_body_weight_kg(profile: UserProfile) -> float | None:
    """Devine formula: 50 kg (men) / 45.5 kg (women) + 2.3 kg per inch of
    height over 5 ft; "other" takes the midpoint. None without a height."""
    if not profile.height_cm or profile.height_cm <= 0:
        return None
    inches_over = max(0.0, profile.height_cm / 2.54 - 60.0)
    base = 50.0 if profile.sex == "male" else 45.5 if profile.sex == "female" else 47.75
    return base + 2.3 * inches_over


def nice_water_band(profile: UserProfile | None) -> dict | None:
    """NICE's 25–30 mL/kg/day for this profile, in mL of total water:
    {"low", "high", "weight_kg", "ideal_weight"} — ideal_weight True when
    BMI ≥ 30 swapped in ideal body weight. Each end capped at NICE_CAP_ML.
    None without a weight."""
    if profile is None or not profile.weight_kg or profile.weight_kg <= 0:
        return None
    weight = profile.weight_kg
    ideal = False
    if profile.height_cm and profile.height_cm > 0:
        bmi = weight / (profile.height_cm / 100.0) ** 2
        ibw = ideal_body_weight_kg(profile)
        if bmi >= NICE_IBW_BMI and ibw:
            weight, ideal = ibw, True
    low, high = (min(weight * r, NICE_CAP_ML) for r in NICE_ML_PER_KG)
    return {"low": low, "high": high, "weight_kg": weight, "ideal_weight": ideal}


def compute_optimal(profile: UserProfile) -> dict[str, tuple[float, str, str]]:
    """
    Return personalized "optimal" targets the user has configured, in the same
    shape as compute_rda(): nutrient_key -> (value, unit, "target").

    Only nutrients present in profile.optimal_targets are included — nutrients
    without a configured optimal target are simply absent from the dict, so
    callers can distinguish "not customized" from "customized to zero".
    """
    import usda as _usda
    result: dict[str, tuple[float, str, str]] = {}
    for key, val in profile.optimal_targets.items():
        _label, unit = _usda.nutrient_label(key)
        result[key] = (float(val), unit, "target")
    return result


# Endocrine Society 2024 (see compute_optimal_defaults): vitamin D above the
# RDA only from 75; 23 mcg = its 75+ trials' weighted-average daily dose.
VITAMIN_D_DEFAULT_MIN_AGE = 75
VITAMIN_D_DEFAULT_75_PLUS_MCG = 23.0


def compute_optimal_defaults(profile: UserProfile) -> dict[str, float]:
    """
    Return a small curated set of "optimal" starting values for nutrients
    where a widely-cited target above (or in place of) the standard RDA
    exists, but isn't itself an official DRI compute_rda() could compute.
    Age-dependent for vitamin D.

    This is a starting point for Settings → Nutrient targets' "load
    recommended optimal targets" action, not personalized medical advice —
    the user can review and adjust every value, or skip nutrients entirely.

    Deliberately narrow: only nutrients with a specific, commonly-cited
    numeric target are included. Amino acids are excluded on purpose — their
    adequacy already depends on total protein intake and is evaluated by the
    app's FAO/DIAAS amino-acid scoring system (see ?diaas, ?fao), not a flat
    daily gram target; a static "optimal" AA value here would duplicate and
    could contradict that more accurate per-meal analysis.

    Sources:
      - Vitamin D, from age 75 only: the Endocrine Society's 2024 guideline
        (Demay et al., JCEM 109(8):1907) suggests empiric supplementation
        above the IOM intake for adults 75 and older, and suggests AGAINST it
        for healthy adults under 75 — so under 75 there is no default and the
        RDA stands. It names no optimal dose ("remains unclear"); 23 mcg is
        the weighted-average daily dose (~900 IU) of the trials behind its
        75+ recommendation. (Until 2026-10-14 this was 50 mcg for everyone,
        from the 2011 guideline the 2024 one replaces.) Its other groups —
        pregnancy, high-risk prediabetes, children — aren't profile fields.
      - EPA + DHA: no official DRI exists (see ?omega3), but ~250-500 mg/day
        combined is common guidance (e.g. ISSFAL); split evenly here.
    """
    defaults = {
        "omega3_epa_mg": 250.0,
        "omega3_dha_mg": 250.0,
    }
    if profile.age >= VITAMIN_D_DEFAULT_MIN_AGE:
        defaults["vitamin_d_mcg"] = VITAMIN_D_DEFAULT_75_PLUS_MCG
    return defaults


def compute_upper_limits(profile: UserProfile) -> dict[str, float]:
    """
    Return built-in Tolerable Upper Intake Levels (UL) — the maximum daily
    amount considered safe for nearly all healthy people — for every tracked
    nutrient that has one, independent of the "limit"-type rows already in
    compute_rda() (currently just sodium; see the sodium note below). These
    apply automatically as the default max limit for any nutrient the user
    hasn't explicitly capped themselves — see get_max_limits().

    Source: NIH Office of Dietary Supplements / Institute of Medicine Dietary
    Reference Intake UL summary tables — see manual topic ?maxlimits for the
    full citation. Age-banded where the DRI tables show a real adult
    difference (calcium, phosphorus); flat across all adult ages otherwise,
    matching the source tables — most ULs simply don't vary by age or sex
    for adults 19+.

    Nutrients tracked by NuMa with NO established adult UL (deliberately
    absent from the dict below, not a bug): potassium, thiamin, riboflavin,
    vitamin B12, vitamin K. The DRI tables mark these "ND" (not determinable
    from available data) — that's different from "no risk at any dose," just
    that no safe upper bound has been established with confidence.

    Magnesium is deliberately excluded even though the DRI table publishes a
    350 mg/day UL: that figure applies only to supplemental (pill-form)
    magnesium, not intake from food — since NuMa sums whole-food magnesium,
    applying it here would flag entirely ordinary diets as "over the limit."

    Niacin and folate are excluded for the same reason. The niacin UL (35
    mg) applies only to synthetic nicotinic acid/nicotinamide (supplements,
    fortified food) — the flushing reaction it guards against doesn't occur
    with niacin naturally present in food. The folate UL (1000 mcg) applies
    only to synthetic folic acid (supplements, fortified food) — naturally
    occurring food folate has no established upper limit. NuMa sums
    whole-food niacin and folate, so applying either UL here would flag
    ordinary diets as "over the limit" for a risk that doesn't apply to them.

    Sodium already has its own dedicated "limit"-type row in compute_rda()
    (2300 mg/day, the Chronic Disease Risk Reduction intake) — a lower, more
    clinically relevant threshold than a formal UL (which the DRI tables
    don't even establish for sodium — "ND"), so it isn't duplicated here.

    Note: the vitamin_a_mcg UL applies specifically to preformed vitamin A
    (retinol); usda.NUTRIENT_MAP's vitamin_a_mcg is mcg RAE, which folds in
    provitamin-A carotenoids that carry no comparable toxicity risk. Treat this
    UL as a conservative approximation, not a precise clinical threshold.
    """
    age = profile.age
    return {
        "calcium_mg":    2000.0 if age >= 51 else 2500.0,
        "phosphorus_mg": 3000.0 if age >= 70 else 4000.0,
        "iron_mg":       45.0,
        "zinc_mg":       40.0,
        "iodine_mcg":    1100.0,
        "selenium_mcg":  400.0,
        "vitamin_a_mcg": 3000.0,
        "vitamin_c_mg":  2000.0,
        "vitamin_d_mcg": 100.0,
        "vitamin_e_mg":  1000.0,
        "b6_mg":         100.0,
        "choline_mg":    3500.0,
    }


def get_max_limits(profile: UserProfile) -> dict[str, float]:
    """Return per-day max limits: built-in Tolerable Upper Intake Levels merged
    with the user's own configured caps, which take precedence where both exist.
    Use profile.max_limits directly (not this function) when you need only the
    user's explicit settings — e.g. the Settings editor."""
    return {**compute_upper_limits(profile), **profile.max_limits}

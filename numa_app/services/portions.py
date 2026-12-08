"""
portions.py — portion-string parsing (_parse_portion_input) for the web app's
recipe ingredients.
Docs: README-numa-documentation.md, Architecture: "numa_app/services/portions.py — portion parsing"
"""
import re

import usda as _usda

_UNIT_TO_GRAMS: dict[str, float] = {
    "g": 1.0, "gr": 1.0, "gram": 1.0, "grams": 1.0,
    "oz": 28.3495, "ounce": 28.3495, "ounces": 28.3495,
    "lb": 453.592, "lbs": 453.592, "pound": 453.592, "pounds": 453.592,
    "kg": 1000.0, "kilogram": 1000.0, "kilograms": 1000.0,
}

_PIECE_UNITS: frozenset[str] = frozenset({
    "pc", "pcs", "piece", "pieces",
    "each", "ea",
    "count", "ct",
    "item", "items",
})

_VOLUME_TO_ML: dict[str, float] = {
    "c": 236.6, "cup": 236.6, "cups": 236.6,
    "T": 14.8, "tbsp": 14.8, "tablespoon": 14.8, "tablespoons": 14.8,
    "t": 4.9, "tsp": 4.9, "teaspoon": 4.9, "teaspoons": 4.9,
    "ml": 1.0, "milliliter": 1.0, "milliliters": 1.0, "cc": 1.0,
    "floz": 29.6,
    "l": 1000.0, "liter": 1000.0, "liters": 1000.0,
}


def _parse_number_tokens(parts: list[str]) -> tuple[float, int] | None:
    """
    Parse a number (plain float, fraction, or mixed number) from the front of a
    token list.  Returns (value, tokens_consumed) or None on failure.
    Examples: ["150"] → (150.0, 1), ["1/8"] → (0.125, 1),
              ["1", "1/2"] → (1.5, 2).
    """
    if not parts:
        return None
    p0 = parts[0]
    if "/" in p0:
        try:
            num, den = p0.split("/", 1)
            return float(num) / float(den), 1
        except (ValueError, ZeroDivisionError):
            return None
    try:
        whole = float(p0)
    except ValueError:
        return None
    # Mixed number: whole part followed by a fraction token (e.g. "1" "1/2")
    if len(parts) > 1 and "/" in parts[1] and not parts[1].startswith("p"):
        try:
            num, den = parts[1].split("/", 1)
            frac = float(num) / float(den)
            return whole + frac, 2
        except (ValueError, ZeroDivisionError):
            pass
    return whole, 1


_FRAC_MAP: list[tuple[float, str]] = [
    (1/8, "1/8"), (1/6, "1/6"), (1/5, "1/5"), (1/4, "1/4"),
    (1/3, "1/3"), (3/8, "3/8"), (2/5, "2/5"), (1/2, "1/2"),
    (3/5, "3/5"), (5/8, "5/8"), (2/3, "2/3"), (3/4, "3/4"),
    (4/5, "4/5"), (7/8, "7/8"),
]


def _nice_fraction(val: float) -> str:
    """Format a positive float as a nice fraction, whole number, or g-format."""
    whole = int(val)
    frac = val - whole
    if abs(frac) < 0.02:
        return str(whole)
    for f_val, f_label in _FRAC_MAP:
        if abs(frac - f_val) < 0.02:
            return f"{whole} {f_label}" if whole > 0 else f_label
    return f"{val:g}"


_WEIGHT_SUFFIX_RE = re.compile(
    r'^(.+?)\s*\((\d[\d.]*)\s*(gr|g|oz|lbs?|kg)\)\s*$',
    re.IGNORECASE,
)


def _normalize_unit_display(label: str) -> str:
    """Normalize stored labels: convert decimal volume measures to compound units,
    replace bare decimal fractions with nice fraction strings, and ensure weight
    is shown before volume when both are present."""
    _ML_PER = {"c": 236.588, "T": 14.787, "t": 4.929}

    def _replace_vol(m: re.Match) -> str:
        num = float(m.group(1))
        unit = m.group(2)
        # Keep the unit that was typed when the number makes a clean fraction:
        # "0.25 c" is "1/4 c", not a spoon count. Only an awkward decimal
        # ("1.56147 c") is rewritten in compound units.
        nice = _nice_fraction(num)
        if '.' not in nice:
            return f"{nice} {unit}"
        return _volume_label(num * _ML_PER[unit])

    def _replace_bare(m: re.Match) -> str:
        return _nice_fraction(float(m.group(0)))

    # First pass: replace decimal+unit combos (e.g. "1.56147 c") with compound labels
    result = re.sub(r'(\d+\.\d+)\s*(c|T|t)\b', _replace_vol, label)
    # Second pass: replace any remaining bare decimals with nice fractions
    result = re.sub(r'\d+\.\d+', _replace_bare, result)
    # Third pass: reorder legacy "volume (weight)" labels to "weight (volume)"
    m = _WEIGHT_SUFFIX_RE.match(result)
    if m:
        result = f"{m.group(2)} {m.group(3)} ({m.group(1).strip()})"
    return result


def _ing_amount_display(unit_label: str | None, grams: float | None, food_name: str = "") -> str:
    """Return a display string for an ingredient amount: exactly what was
    typed (normalized), with no appended estimate. A density-based grams or
    volume estimate looks like a fact but is a guess, and appending it made
    the string this value is re-parsed from (on inline edit) fail unless the
    user manually stripped it back out first.
    """
    label = _normalize_unit_display(unit_label or "")
    if grams and grams > 0 and not re.search(r'\d', label):
        # Legacy rows can store a bare unit ("g", "cup") with no quantity
        # baked into the label; fall back to the known gram weight so the
        # displayed string always starts with a re-parseable number.
        return f"{grams:.4g} g"
    return label


def _volume_label(ml: float) -> str:
    """Return a human-friendly volume string, using compound units where helpful.

    Examples: 78.8 ml → "1/3 c", 34.5 ml → "2 T + 1 t", 4.9 ml → "1 t"
    """
    def _nice(s: str) -> bool:
        return '.' not in s

    # cups territory (>= 1/4 cup; a hair under, so a quarter cup worked out
    # with any cup size, 236.588 or 236.6 ml, still counts)
    if ml >= 59.1:
        s = _nice_fraction(ml / 236.6)
        if _nice(s):
            return f"{s} c"
        # try whole cups + tablespoon remainder
        whole_c = int(ml / 236.6)
        rem = ml - whole_c * 236.6
        prefix = f"{whole_c} c + " if whole_c else ""
        if rem >= 7.4:
            ts = _nice_fraction(rem / 14.8)
            if _nice(ts):
                return f"{prefix}{ts} T"
            # try whole T + teaspoon compound
            whole_t = int(rem / 14.8)
            t_rem = rem - whole_t * 14.8
            if whole_t > 0 and t_rem >= 2.45:
                ts2 = _nice_fraction(t_rem / 4.9)
                if _nice(ts2):
                    return f"{prefix}{whole_t} T + {ts2} t"
            # fallback: round to nearest tablespoon
            rounded_t = round(rem / 14.8)
            if rounded_t > 0:
                return f"{prefix}{rounded_t} T"
        if whole_c > 0:
            return f"{whole_c} c"
        # sub-cup but no nice tablespoon split — express as tablespoons
        return f"{round(ml / 14.8)} T"

    # tablespoon territory (>= half tablespoon)
    if ml >= 7.4:
        whole_t = int(ml / 14.8)
        rem = ml - whole_t * 14.8
        # prefer compound (e.g. "2 T + 1 t") over mixed fractions (e.g. "2 1/3 T")
        if whole_t > 0 and rem >= 2.45:
            ts = _nice_fraction(rem / 4.9)
            if _nice(ts):
                return f"{whole_t} T + {ts} t"
        s = _nice_fraction(ml / 14.8)
        if _nice(s):
            return f"{s} T"
        return f"{round(ml / 14.8)} T"

    # teaspoons
    s = _nice_fraction(ml / 4.9)
    return f"{s} t" if _nice(s) else f"{round(ml / 4.9)} t"


def _split_portion_description(desc: str) -> tuple[float, str]:
    """Split a portion description like "1 cup" into (1.0, "cup") so a target
    amount can be expressed as a multiple of that same named unit. A
    description with no leading quantity (e.g. "slice") is treated as
    already being one unit: (1.0, "slice")."""
    m = re.match(r'^([\d.]+(?:/[\d.]+)?)\s+(.+)$', desc.strip())
    if not m:
        return 1.0, desc.strip()
    num_str, rest = m.group(1), m.group(2)
    try:
        if "/" in num_str:
            n, d = num_str.split("/", 1)
            val = float(n) / float(d)
        else:
            val = float(num_str)
    except (ValueError, ZeroDivisionError):
        return 1.0, desc.strip()
    return (val if val > 0 else 1.0), rest


_WEIGHT_ONLY_DESC_RE = re.compile(
    r'^(\d[\d.,]*)\s*(g|gr|grams?|ml|mL|oz)\.?$', re.IGNORECASE)


def portion_scaled_display(grams: float, portions: list[dict]) -> str | None:
    """Express *grams* as a multiple of one of this food's own USDA/user-set
    portions (e.g. p1 = "1 cup" = 104 g), scaling that known fact to the
    target amount, instead of a generic density-based cup/tbsp guess — which
    is frequently wrong and, worse, can openly contradict a portion the user
    just edited. Returns None only when the food has no portion with a
    usable gram weight at all; there is nothing to calculate from in that
    case."""
    best: str | None = None
    for p in portions:
        gw = p.get("gram_weight")
        desc = (p.get("description") or "").strip()
        if not gw or gw <= 0 or not desc:
            continue
        if _WEIGHT_ONLY_DESC_RE.match(desc):
            # A portion named only by its weight ("125g", a package's serving
            # size) turns grams into nothing a cook measures with: skip it.
            continue
        per_unit_num, unit_desc = _split_portion_description(desc)
        total_units = grams / gw * per_unit_num
        nice = _nice_fraction(total_units)
        if re.search(r'\.\d', nice):
            # Not a clean whole/fraction — fall back to a short decimal
            # rather than _nice_fraction's raw many-digit "%g" form.
            nice = f"{total_units:.2f}".rstrip("0").rstrip(".")
        label = f"{nice} {unit_desc}".strip()
        if not re.search(r'\.\d', nice):
            return label
        if best is None:
            best = label
    return best


def portion_amount_note(grams: float, portions: list[dict] | None, fdc_id: int | None) -> str | None:
    """Human-readable amount hint for *grams*, computed only from this food's
    own known portions (never a generic density guess — see
    portion_scaled_display). When no usable portion data exists, prompts the
    user to add it instead of guessing: with a link to the Food Cache
    portions editor when the food is a known cached food (fdc_id given),
    otherwise a plain notice."""
    display = portion_scaled_display(grams, portions or [])
    if display:
        return display
    if any(_WEIGHT_ONLY_DESC_RE.match((p.get("description") or "").strip())
           and (p.get("gram_weight") or 0) > 0 for p in portions or []):
        # The food's only portions are bare weights: the amount is already in
        # grams, so there is nothing to add, and nothing missing to ask for.
        return None
    if fdc_id:
        from markupsafe import Markup
        return Markup(
            'No portion/weight data exists; '
            f'<a href="/food/cache/{fdc_id}/portions">edit it here</a>.'
        )
    return "No portion/weight data exists for this food."


def amount_note(grams: float, food_name: str, fdc_id: int | None = None,
                 portions: list[dict] | None = None) -> str:
    """Back-compat wrapper around portion_amount_note() — *food_name* is no
    longer used (there is no more name-based density guessing to do with
    it), kept only so existing call sites don't need to drop the argument."""
    return portion_amount_note(grams, portions, fdc_id)


def _tokenize_portion(raw: str) -> list[str]:
    """Split raw input into tokens, separating any attached number+unit pairs."""
    result = []
    for p in raw.split():
        if not p.lower().startswith("p"):
            m = re.match(r'^(\d[\d./]*)\s*([A-Za-z].*)$', p)
            if m:
                result.extend([m.group(1), m.group(2)])
                continue
        result.append(p)
    return result


_TYPED_WEIGHT_RE = re.compile(r"\d\s*(?:g|gr|grams?|oz|ounces?|lbs?|pounds?|kg)\b", re.IGNORECASE)
_BRACKETED_GRAMS_RE = re.compile(r"\(\s*[≈~]?\s*\d[\d.,/]*\s*(?:g|gr|grams?)\.?\s*\)", re.IGNORECASE)


def generic_density_kind(unit: str | None, portions: list[dict], food_name: str) -> str | None:
    """Whether an amount's grams came from the generic density table for
    that kind of food (usda.density_with_source() -> "table"), because it
    was entered as a volume and the food has no cup/spoon/ml portion:

      "typed"      a volume with no weight of its own ("1/3 c", "2 T")
      "bracketed"  a volume with a gram figure in brackets ("2 T (14.7 gr)"),
                   the form older NuMa versions stored their own conversion
                   in — most likely the same generic figure, unless the user
                   weighed it
      None         anything else; a typed weight ("42 g", "2 T 15 g") is
                   presumed right and never counts

    Pages mark such amounts "≈ generic" with a footnote suggesting the
    food's real portion weight be measured and saved; Foods -> 9 lists them
    (data_quality.generic_density_in_use())."""
    unit = (unit or "").strip()
    kind = "typed"
    if _TYPED_WEIGHT_RE.search(unit):
        if not _BRACKETED_GRAMS_RE.search(unit):
            return None
        unit = " ".join(_BRACKETED_GRAMS_RE.sub(" ", unit).split())
        if _TYPED_WEIGHT_RE.search(unit):
            return None
        kind = "bracketed"
    if not unit:
        return None
    tokens = _tokenize_portion(unit)
    parsed = _parse_number_tokens(tokens)
    if parsed is None or len(tokens) <= parsed[1]:
        return None
    vol = tokens[parsed[1]]
    if vol not in _VOLUME_TO_ML and vol.lower() not in _VOLUME_TO_ML:
        return None
    return kind if _usda.density_with_source(food_name, portions, last_resort=True)[1] == "table" else None


_PORTION_LABEL_RE = re.compile(r"^\s*(\d+(?:\.\d+)?|\d+/\d+)\s*[×x]\s*(.+?)\s*$")


def match_portion_label(raw: str, portions: list[dict], *,
                        allow_bare: bool = True) -> tuple[float, str] | None:
    """Read back the label a "pN" entry is stored as: "2 × 1 large egg" (from
    "2 p1") or, with allow_bare, just "1 large egg" (from "p1"), by finding the
    food's portion with that description (case and spacing ignored). Returns
    (grams at the portion's weight now, label) or None — None too when that
    portion has since been renamed or removed. Without this, re-saving an
    amount that was entered as a portion failed: "Unit "×" not recognized"."""
    def _key(text: str) -> str:
        return " ".join(str(text).split()).lower()

    by_desc = {_key(p.get("description", "")): p for p in portions if p.get("gram_weight")}
    m = _PORTION_LABEL_RE.match(raw)
    if m:
        num = m.group(1)
        number = float(num.split("/")[0]) / float(num.split("/")[1]) if "/" in num else float(num)
        p = by_desc.get(_key(m.group(2)))
        if p is not None and number > 0:
            return round(number * float(p["gram_weight"]), 2), f"{number:g} × {p['description']}"
        return None
    if allow_bare:
        p = by_desc.get(_key(raw))
        if p is not None:
            return float(p["gram_weight"]), p["description"]
    return None


def _parse_portion_input(
    raw: str,
    portions: list[dict],
    food_name: str = "",
) -> tuple[float | None, str] | None:
    """_parse_portion_input_raw(), plus reading back a stored portion label
    ("2 × 1 large egg", "1 large egg") — see match_portion_label(). The
    "N × description" form is matched first, since nothing else reads it; a
    bare description only when the input reads as nothing else."""
    hit = match_portion_label(raw, portions, allow_bare=False)
    if hit:
        return hit
    result = _parse_portion_input_raw(raw, portions, food_name)
    if result is None:
        result = match_portion_label(raw, portions)
    return result


def _parse_portion_input_raw(
    raw: str,
    portions: list[dict],
    food_name: str = "",
) -> tuple[float | None, str] | None:
    """
    Parse portion input.

    Returns:
      (grams, display_label)   on success — grams is the weight
      (None, vol_display)      volume recognized but density unknown; caller should ask for weight
      None                     unrecognized / bad input format

    Accepts:
      - plain number                    → grams         e.g. "150"
      - number + weight unit            → grams         e.g. "3 oz", "0.5 lb"
      - number + volume unit            → grams via density  e.g. "2 T", "1/4 cup"
      - number + vol unit + number + weight unit → explicit weight  e.g. "2 T 30g"
      - "pN"                            → USDA portion gram weight
      - "NUMBER pN"                     → multiple of USDA portion  e.g. "1.5 p1"
    """
    raw = raw.strip()
    raw_lower = raw.lower()

    # pN shortcut (bare) — case-insensitive
    if raw_lower.startswith("p") and raw_lower[1:].isdigit():
        idx = int(raw_lower[1:]) - 1
        if 0 <= idx < len(portions):
            p = portions[idx]
            return p["gram_weight"], p["description"]
        return None

    parts = _tokenize_portion(raw)
    if not parts:
        return None

    parsed = _parse_number_tokens(parts)
    if parsed is None:
        return None
    number, consumed = parsed
    remaining = parts[consumed:]

    if not remaining:
        # bare number → pieces/count (no gram weight)
        return 0.0, f"{_nice_fraction(number)} pc"

    unit_token = remaining[0]          # original case — needed to distinguish T vs t
    unit_lower = unit_token.lower()

    # Piece/count unit (pc, pcs, piece, pieces, each, ea, count, …)
    if unit_lower in _PIECE_UNITS:
        return 0.0, f"{_nice_fraction(number)} pc"

    # NUMBER pN  (e.g. "1.5 p1")
    if unit_lower.startswith("p") and unit_lower[1:].isdigit():
        idx = int(unit_lower[1:]) - 1
        if 0 <= idx < len(portions):
            p = portions[idx]
            grams = number * p["gram_weight"]
            return grams, f"{number:g} × {p['description']}"
        return None

    # Weight unit → grams; annotate with volume if density known
    factor = _UNIT_TO_GRAMS.get(unit_lower)
    if factor is not None:
        grams = number * factor
        density = _usda.get_density_g_per_ml(food_name, portions)
        vol = _volume_label(grams / density) if density else None
        label = f"{number:g} {unit_token} ({vol})" if vol else f"{number:g} {unit_token}"
        return grams, label

    # Volume unit — original case checked first so T≠t; fall back to lowercase
    ml_per_unit = _VOLUME_TO_ML.get(unit_token) or _VOLUME_TO_ML.get(unit_lower)
    if ml_per_unit is not None:
        # Preserve original tokens (e.g. "1/3 c" not "0.333333 c")
        vol_display = " ".join(parts[:consumed + 1])
        after_vol = remaining[1:]

        # Check for explicit weight following the volume: "2 T 30g" or "2 T 30 g"
        if after_vol:
            w_parsed = _parse_number_tokens(after_vol)
            if w_parsed is not None:
                w_number, w_consumed = w_parsed
                w_remaining = after_vol[w_consumed:]
                if not w_remaining:
                    # plain number after volume → treat as grams
                    return w_number, f"{w_number:g} gr ({vol_display})"
                w_unit = w_remaining[0]
                w_factor = _UNIT_TO_GRAMS.get(w_unit.lower())
                if w_factor is not None:
                    grams = w_number * w_factor
                    return grams, f"{w_number:g} {w_unit} ({vol_display})"

        # No explicit weight — calculate via density (a generic one if nothing
        # better is known: a volume is never refused)
        density = _usda.get_density_g_per_ml(food_name, portions, last_resort=True)
        grams = number * ml_per_unit * density
        return grams, f"{grams:.4g} gr ({vol_display})"

    return None


_SERVING_WORDS: frozenset[str] = frozenset({"srv", "serving", "servings"})
_SERVINGS_NOTE_RE = re.compile(r"\s*\([^()]*serving[^()]*\)\s*$", re.IGNORECASE)


def _volume_ml(desc: str | None) -> float | None:
    """mL in a measure like "2/3 cup" or "250 ml"; None if it isn't one."""
    if not desc:
        return None
    parts = _tokenize_portion(desc.strip())
    parsed = _parse_number_tokens(parts)
    if parsed is None:
        return None
    number, consumed = parsed
    rest = parts[consumed:]
    if len(rest) != 1:
        return None
    ml = _VOLUME_TO_ML.get(rest[0]) or _VOLUME_TO_ML.get(rest[0].lower())
    return number * ml if ml and number > 0 else None


def parse_recipe_amount(raw: str, recipe, serving_g: float | None) -> tuple[float, str]:
    """Servings of *recipe* in an amount typed for it: servings, always with
    the word ("1 1/8 srv", "2 servings"), a weight ("200 g", "8 oz", or a
    bare number, which is grams as it is for a food) through *serving_g* (one
    serving's grams, from recipe_serving_grams()), or a volume ("3/4 c",
    "250 ml") through the recipe's Total yield volume, else through its
    serving description when that is a measure ("2/3 cup"). A trailing
    "(1.13 servings)" note is ignored, so a shown amount can be re-entered.

    Returns (servings, what was typed, for display). Raises
    entry_parse.EntryError with a sentence for the person when the amount
    can't be read or converted."""
    from numa_app.services.entry_parse import EntryError, normalize

    typed = _SERVINGS_NOTE_RE.sub("", normalize(raw or "")).strip()
    if not typed:
        raise EntryError("Nothing was entered.")
    parts = _tokenize_portion(typed)
    parsed = _parse_number_tokens(parts)
    if parsed is None:
        raise EntryError(f'"{raw}" isn\'t an amount NuMa can read.')
    number, consumed = parsed
    rest = parts[consumed:]
    if number <= 0:
        raise EntryError("The amount must be more than zero.")
    if len(rest) > 1:
        raise EntryError(f'"{raw}" isn\'t an amount NuMa can read.')
    unit = rest[0] if rest else ""
    if unit.lower() in _SERVING_WORDS:
        return number, typed

    total_servings = float(recipe["servings"] or 1)
    # A bare number is grams, the same as for a food (decided 2026-10-12;
    # it used to be servings, so "29" meant to be grams became 29 servings).
    grams_per = _UNIT_TO_GRAMS.get(unit.lower()) if unit else 1.0
    if grams_per is not None:
        if not serving_g:
            raise EntryError("NuMa doesn't know what one serving of this recipe weighs, so it "
                             "can't turn a weight into servings"
                             + (" (a number on its own means grams)" if not unit else "")
                             + ". Give the recipe a Total weight on its Edit Recipe page, "
                             "or enter servings, such as \"1 1/8 srv\".")
        return number * grams_per / serving_g, typed

    ml_per = _VOLUME_TO_ML.get(unit) or _VOLUME_TO_ML.get(unit.lower())
    if ml_per is None:
        raise EntryError(f'NuMa doesn\'t know the unit "{unit}". Use servings, '
                         "g, oz, lb, cup (c), tbsp (T), tsp (t), ml or l.")
    ml = number * ml_per
    vol_unit_ml = _VOLUME_TO_ML.get((recipe["total_volume_unit"] or "ml").lower())
    if recipe["total_volume"] and vol_unit_ml:
        return ml / (float(recipe["total_volume"]) * vol_unit_ml) * total_servings, typed
    serving_ml = _volume_ml(recipe["serving_size"])
    if serving_ml:
        return ml / serving_ml, typed
    raise EntryError("NuMa doesn't know this recipe's volume, so it can't turn a volume into "
                     "servings. Give the recipe a Total yield volume on its Edit Recipe page, "
                     "or a serving description that is a measure (\"2/3 cup\"), or enter "
                     "servings or a weight.")

"""
claude_fetch.py — prompt-building and response-parsing for the Claude AI
amino-acid/nutrient fetch workflow behind the web app's Food Cache pages.

Pure functions only — no HTML output here, so web/backend.py can wrap the
same logic in its own presentation.
Docs: README-numa-documentation.md, Architecture: "numa_app/services/claude_fetch.py — Claude fetch/import workflow"
"""
from __future__ import annotations

import json
import re

from .food_import import VALID_NUTRIENT_KEYS, convert_per_serving, validate_and_strip

META_KEYS = {
    "name", "fdc_id", "fdc_type", "source", "confidence_note",
    "serving_size_g", "nutrition_per_serving",
    "gi", "gi_source", "diaas", "diaas_source",
}

# Annotation estimates a reply can carry beside the nutrients (opt-in on the
# fetch page). Stored in food_annotations, not nutrients_json: GI as on the
# glucose = 100 scale, DIAAS as a fraction (1.0 = 100%), the Annotate page's units.
ANNOTATION_KEYS = ("gi", "diaas")

AA_KEYS = {k for k in VALID_NUTRIENT_KEYS if k.startswith("aa_")}

# Most foods one prompt should ask about. Each food's reply block runs to
# dozens of values, and a claude.ai reply long enough for many more gets cut
# off or comes back with values skipped. The Food Cache's "Select all missing
# AA data" ticks no more than this; the prompt page warns above it.
MAX_PROMPT_FOODS = 10

VALID_FDC_TYPES = {
    "Foundation", "SR Legacy", "Branded", "Survey (FNDDS)", "User Drafted", "OFF",
}

PROMPT_TEMPLATE = """\
{intro}

Output ALL foods in a SINGLE reply — one fenced ```json ... ``` block per food, all in the same response. Do not split your answer across multiple messages. Each block must follow this exact structure — metadata keys first, then {which_keys}:

```json
{{
  "name": "Full food name",
  "fdc_id": 123456,
  "fdc_type": "SR Legacy",
  "source": "USDA FoodData Central FDC 123456 (measured values)",
  "confidence_note": "Brief note on data quality and any estimates made",
  "calories": 0,
  "protein_g": 0
}}
```

All nutrient values are per 100 g edible portion. Use exactly these key names (omit any key whose value is genuinely unknown — never substitute 0 for unknown):

    calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g,
    saturated_fat_g, mono_fat_g, poly_fat_g, water_g,
    omega3_ala_mg, omega3_epa_mg, omega3_dha_mg, omega6_la_mg,
    calcium_mg, iron_mg, magnesium_mg, phosphorus_mg,
    potassium_mg, sodium_mg, zinc_mg, iodine_mcg, selenium_mcg,
    vitamin_a_mcg, vitamin_c_mg, vitamin_d_mcg, vitamin_e_mg,
    vitamin_k_mcg, thiamin_mg, riboflavin_mg, niacin_mg,
    b6_mg, folate_mcg, b12_mcg,
    beta_carotene_mcg, alpha_carotene_mcg, lycopene_mcg,
    lutein_zeaxanthin_mcg, choline_mg, beta_sitosterol_mg, isoflavones_mg,
    aa_tryptophan_g, aa_threonine_g, aa_isoleucine_g, aa_leucine_g,
    aa_lysine_g, aa_methionine_g, aa_cystine_g, aa_phenylalanine_g,
    aa_tyrosine_g, aa_valine_g, aa_histidine_g

Critical rules:
1. Amino acid values are per 100 g FOOD, in grams (not mg, not per g protein).
2. aa_methionine_g and aa_cystine_g are always separate keys — never combined.
3. aa_phenylalanine_g and aa_tyrosine_g are always separate keys — never combined.
4. Omit any key where the value is genuinely unknown; do not estimate 0.
5. For true zeros (e.g. vitamin B12 in plant foods), include the key explicitly with value 0.
6. Source hierarchy: prefer USDA FoodData Central (cite FDC ID), then USDA SR Legacy (cite FDC ID), then peer-reviewed literature (cite paper), then estimate (flag clearly in confidence_note). Note: direct access to the USDA database is not possible — use your training data, which mirrors these sources. Where USDA has no value for a key, do a literature review for it — food-composition studies, other national food tables (e.g. UK CoFID, Australian AFCD, French CIQUAL, Canadian CNF), values for the same food prepared differently, adjusted for moisture — before deciding it is unknown. Omit a key only after that search comes up empty, and say in confidence_note which keys were left out and why.
7. fdc_type must be exactly one of: "Foundation", "SR Legacy", "Branded", "Survey (FNDDS)", "User Drafted".
7b. fdc_id: copy the number shown before each food's name in the Foods list below, exactly as shown, including any minus sign. Negative numbers are the app's own IDs for foods that aren't from USDA, and they are correct. Never drop, change or replace an ID, even if you know the food under a different USDA FDC ID (cite that in "source" instead). Only for a food listed as "(no FDC ID)", use null.
8. If scaling from a non-100 g reference portion, show the calculation in confidence_note — UNLESS rule 9 applies.
{targeted_rule}9. For a packaged/branded product where you have the manufacturer's Nutrition Facts label (per-serving values), do NOT do the per-100g arithmetic yourself. Instead replace the flat nutrient keys with:
     "serving_size_g": 28,
     "nutrition_per_serving": {{ "calories": 120, "protein_g": 3, ... }}
   NuMa converts this to per-100g automatically, which is more reliable than an LLM doing the scaling in prose. Use the same key names as above inside nutrition_per_serving.
{annotation_rule}
Foods ({n} total — each food's ID comes first; copy it into fdc_id exactly{list_note}):
{food_list}"""

_INTRO_FULL = "I need complete nutritional data for {n} food(s), formatted as JSON for direct import into a Python nutrition app."
_INTRO_TARGETED = ("I need specific missing nutrient values for {n} food(s), formatted as JSON for "
                   "direct import into a Python nutrition app. The app already has the other values "
                   "for these foods, so only the keys listed for each food are wanted.")
_INTRO_REPLACE = ("I need nutrient values for {n} food(s), formatted as JSON for direct import into a "
                  "Python nutrition app. The app has figures for some of these keys already but they "
                  "may be wrong or estimated, so give your best-sourced value for every key listed "
                  "for each food, whether or not you think the app has it.")
_ANNOTATION_RULE = """\
10. Where a food's entry below says "also wanted: gi" or "also wanted: diaas", add these keys to that food's JSON block, after confidence_note:
     "gi": 78,                 — glycemic index, glucose = 100 scale
     "gi_source": "...",       — the study or table row (e.g. Atkinson et al. 2021, International Tables), the variety and preparation tested, and how closely it matches this food
     "diaas": 0.85,            — DIAAS as a FRACTION (0.85 means 85%), using the FAO 2013 adult reference pattern
     "diaas_source": "..."     — the study cited, or "calculated from the amino-acid values above with true ileal digestibility X from <source>"; name the limiting amino acid
   If no measured value exists for this exact food, use the closest measured analogue and say so in the *_source text, or omit the key — do not invent a precise-looking number. Do not send gi or diaas for a food that does not ask for them.
   For diaas in particular: a packaged or mixed food rarely has a measured DIAAS of its own. Work it out from its main protein sources (from the ingredients list, or the usual recipe): give each source's measured DIAAS, weight them by each one's share of the food's protein, and show that arithmetic in diaas_source.
"""

_TARGETED_RULE = ("8b. For each food, include ONLY the nutrient keys listed under it in the Foods list "
                  "below (plus the metadata keys). Do not send any other nutrient keys — the app "
                  "already has those values. Groups marked \"not needed\" have been deliberately "
                  "skipped by the user; do not supply them.\n")


def build_prompt(selected: list[tuple[int | None, str]],
                 requests: dict[int, tuple[list[str], list[str]]] | None = None,
                 annotations: dict[int, list[str]] | None = None,
                 replace: bool = False) -> str:
    """Build the Claude prompt text for a list of (fdc_id, name) foods.

    With `requests` (fdc_id -> (nutrient keys wanted, labels of groups the
    user marked not needed)), the prompt asks for only those keys per food
    instead of a complete profile — see data_completeness.py.

    `annotations` (fdc_id -> a subset of ANNOTATION_KEYS) also asks for
    those GI/DIAAS estimates, per food.

    `replace` words the request as a check of every key listed (the user
    doubts the figures the app has) rather than a fill of missing ones."""
    annotations = annotations or {}

    def _line(fdc_id, name):
        head = (f"    {fdc_id}  {_strip_starter_marker(name)}" if fdc_id
                else f"    (no FDC ID)  {_strip_starter_marker(name)}")
        lines = [head]
        if requests is not None and fdc_id in requests:
            keys, skipped = requests[fdc_id]
            lines.append(f"        provide only: {', '.join(keys)}" if keys
                         else "        provide only: no nutrient keys — none are wanted for this food")
            if skipped:
                lines.append(f"        not needed (user's choice, do not supply): {', '.join(skipped)}")
        if annotations.get(fdc_id):
            lines.append(f"        also wanted: {', '.join(annotations[fdc_id])} (rule 10)")
        return "\n".join(lines)

    lines = "\n".join(_line(fdc_id, name) for fdc_id, name in selected)
    n = len(selected)
    targeted = requests is not None
    return PROMPT_TEMPLATE.format(
        n=n, food_list=lines,
        intro=(_INTRO_REPLACE if targeted and replace else
               _INTRO_TARGETED if targeted else _INTRO_FULL).format(n=n),
        which_keys=("only the nutrient keys listed for that food" if targeted
                    else "all available nutrient keys"),
        targeted_rule=_TARGETED_RULE if targeted else "",
        list_note="; each lists the only nutrient keys wanted" if targeted else "",
        annotation_rule=_ANNOTATION_RULE if any(annotations.values()) else "",
    )


def _strip_starter_marker(name: str) -> str:
    """Drop the "* " (or bare "*", if the space was left off) starter-food
    marker prefix — it's a local curation flag, not part of the food's real
    name, and shouldn't be sent to Claude."""
    if name.startswith("* "):
        return name[2:]
    if name.startswith("*"):
        return name[1:]
    return name


# Added to parse_response()'s warnings when it had to fall back to bare JSON.
# Not a problem in itself — the import page shows it as a plain explanation
# (or folds it into its "nothing found" advice) rather than as a warning.
UNFENCED_NOTE = "No fenced JSON blocks found — scanning for bare JSON objects…"


def parse_response(text: str) -> tuple[list[dict], str | None, list[str]]:
    """Parse Claude's response into (food_blocks, curator_text, warnings).

    Handles fenced ```json blocks and bare JSON objects. Any non-JSON text
    (curator notes, recommendations, caveats) is returned as curator_text.
    """
    blocks: list[dict] = []
    spans: list[tuple[int, int]] = []  # character spans of JSON content to strip
    warnings: list[str] = []

    # Primary: fenced ```json ... ``` blocks
    for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                blocks.append(obj)
                spans.append((m.start(), m.end()))
        except json.JSONDecodeError as exc:
            preview = m.group(1)[:60].replace("\n", " ")
            warnings.append(f"JSON parse error in fenced block: {preview!r} ({exc})")

    if not blocks:
        # Fallback: bare JSON objects — brace-match to find each top-level { }
        warnings.append(UNFENCED_NOTE)
        i = 0
        while i < len(text):
            if text[i] != "{":
                i += 1
                continue
            depth, in_str, esc, j = 0, False, False, i
            while j < len(text):
                ch = text[j]
                if esc:
                    esc = False
                elif ch == "\\" and in_str:
                    esc = True
                elif ch == '"':
                    in_str = not in_str
                elif not in_str:
                    if ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            try:
                                obj = json.loads(text[i : j + 1])
                                if isinstance(obj, dict) and _looks_like_food(obj):
                                    blocks.append(obj)
                                    spans.append((i, j + 1))
                            except json.JSONDecodeError:
                                pass
                            break
                j += 1
            i = j + 1

    # Extract non-JSON text (curator notes) by removing JSON spans
    curator_text: str | None = None
    if spans:
        remaining = text
        for start, end in sorted(spans, reverse=True):
            remaining = remaining[:start] + remaining[end:]
        # Keep only lines with words in them. What's left between JSON objects
        # is often bare punctuation: the commas and brackets of a JSON array,
        # or a code fence. Kept, those became every imported food's "curator
        # notes" (",\n  ,\n  ," and so on).
        lines = [ln for ln in remaining.split("\n")
                 if re.search(r"[A-Za-z0-9]", ln) and not ln.strip().startswith("```")]
        curator_text = "\n".join(lines).strip() or None

    return blocks, curator_text, warnings


def _looks_like_food(obj: dict) -> bool:
    """Whether a bare JSON object in a reply is a food block, not incidental
    JSON-looking text: it has an fdc_id, or a name and nutrient figures (a
    block whose fdc_id Claude left out — the import review then asks which
    food it is)."""
    if "fdc_id" in obj:
        return True
    return bool(obj.get("name")) and (
        "nutrition_per_serving" in obj or any(k in VALID_NUTRIENT_KEYS for k in obj))


def validate_block(block: dict, idx: int) -> tuple[dict | None, list[str]]:
    """Validate and clean one food block. Returns (cleaned dict or None, warnings)."""
    warnings: list[str] = []
    name   = block.get("name")
    fdc_id = block.get("fdc_id")

    if not name:
        warnings.append(f"Block {idx}: missing 'name' — skipped.")
        return None, warnings

    if isinstance(fdc_id, str):
        try:
            fdc_id = int(fdc_id)
        except ValueError:
            fdc_id = None
    if not isinstance(fdc_id, int) or isinstance(fdc_id, bool):
        # Kept, not skipped: resolve_missing_ids() finds the food it most
        # likely belongs to, and the review table lets the user choose.
        fdc_id = None

    fdc_type = block.get("fdc_type", "User Drafted")
    if fdc_type not in VALID_FDC_TYPES:
        warnings.append(f"Block {idx} ({name!r}): unknown fdc_type {fdc_type!r} — using 'User Drafted'.")
        fdc_type = "User Drafted"

    nutrients: dict[str, float] = {}
    stripped: list[str] = []
    for k, v in block.items():
        if k in META_KEYS:
            continue
        if k in VALID_NUTRIENT_KEYS:
            if isinstance(v, (int, float)):
                nutrients[k] = float(v)
            else:
                warnings.append(f"Block {idx} ({name!r}): {k!r} is non-numeric — skipped.")
        else:
            stripped.append(k)

    if stripped:
        warnings.append(f"Block {idx} ({name!r}): stripped unrecognized keys: {', '.join(stripped)}")

    confidence_note = block.get("confidence_note")

    estimates: dict[str, float] = {}
    for key, lo, hi in (("gi", 0, 150), ("diaas", 0, 2.0)):
        v = block.get(key)
        if v is None:
            continue
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            warnings.append(f"Block {idx} ({name!r}): {key!r} is non-numeric — skipped.")
            continue
        v = float(v)
        if key == "diaas" and hi < v <= 200:
            # Sent as a percentage despite the prompt asking for a fraction.
            warnings.append(f"Block {idx} ({name!r}): diaas {v:g} read as a percentage — stored as {v / 100:g}.")
            v /= 100
        if not lo <= v <= hi:
            warnings.append(f"Block {idx} ({name!r}): {key!r} {v:g} is outside {lo}–{hi} — skipped.")
            continue
        estimates[key] = v

    # Alternate input shape: per-serving values + serving_size_g, for label-sourced
    # data (e.g. a packaged product's Nutrition Facts panel). Converted to per-100g.
    per_serving = block.get("nutrition_per_serving")
    serving_size_g = block.get("serving_size_g")
    if per_serving is not None:
        if not isinstance(serving_size_g, (int, float)) or serving_size_g <= 0:
            warnings.append(
                f"Block {idx} ({name!r}): 'nutrition_per_serving' given "
                f"without a valid 'serving_size_g' — per-serving values skipped."
            )
        else:
            per_serving_clean, per_serving_stripped = validate_and_strip(per_serving)
            if per_serving_stripped:
                warnings.append(
                    f"Block {idx} ({name!r}): stripped unrecognized per-serving keys: "
                    f"{', '.join(per_serving_stripped)}"
                )
            converted = convert_per_serving(per_serving_clean, float(serving_size_g))
            nutrients.update(converted)
            factor = 100 / float(serving_size_g)
            note = f"Converted from per-{serving_size_g:g}g label values (×{factor:.3f})."
            confidence_note = f"{confidence_note}  {note}" if confidence_note else note

    return {
        "name":            name,
        "fdc_id":          fdc_id,
        "fdc_type":        fdc_type,
        "source":          block.get("source"),
        "confidence_note": confidence_note,
        "nutrients":       nutrients,
        "gi":              estimates.get("gi"),
        "gi_source":       block.get("gi_source") if "gi" in estimates else None,
        "diaas":           estimates.get("diaas"),
        "diaas_source":    block.get("diaas_source") if "diaas" in estimates else None,
    }, warnings


def validate_all(raw_blocks: list[dict]) -> tuple[list[dict], list[str]]:
    """Validate every block, returning (valid_foods, all_warnings)."""
    valid: list[dict] = []
    warnings: list[str] = []
    for i, block in enumerate(raw_blocks, 1):
        result, block_warnings = validate_block(block, i)
        warnings.extend(block_warnings)
        if result:
            valid.append(result)
    return valid, warnings


# Words too general to tell one food from another ("Beans, kidney, boiled"
# and "Beans, pinto, boiled" share "beans" and "boiled" but are different
# foods; "boiled" says nothing about which). Ignored when matching a reply's
# food name to the cache.
_GENERIC_WORDS = {
    "raw", "cooked", "boiled", "drained", "without", "with", "salt", "and",
    "the", "for", "from", "mature", "seeds", "seed", "dry", "dried", "fresh",
    "soaked", "canned", "frozen", "whole", "plain", "unsalted", "salted",
    "added", "prepared", "ready", "eat", "style", "type", "kind", "made",
    "home", "homemade", "generic", "average", "unenriched", "enriched",
}


def _name_words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", _strip_starter_marker(name).lower())
            if len(w) >= 3 and w not in _GENERIC_WORDS}


def id_candidates(conn, name: str, limit: int = 5) -> list[dict]:
    """Cached foods a reply's food block (one with no usable fdc_id) most
    likely belongs to, best first: {"fdc_id", "name", "exact", "score"}.

    A food qualifies when at least half its distinctive words (_name_words)
    are in the reply's name; "score" is that share. An exact name match
    (ignoring case and the starter marker) comes first, then by score, then
    custom foods (the usual target: an empty food made to be filled in),
    then foods with the fewest values."""
    want_name = _strip_starter_marker(name).strip().lower()
    want = _name_words(name)
    rows = conn.execute(
        "SELECT fdc_id, name, user_drafted, nutrients_json FROM foods "
        "WHERE COALESCE(archived, 0) = 0").fetchall()
    found = []
    for r in rows:
        exact = _strip_starter_marker(r["name"]).strip().lower() == want_name
        have = _name_words(r["name"])
        score = len(have & want) / len(have) if have else 0.0
        if not exact and score < 0.5:
            continue
        n_values = len(json.loads(r["nutrients_json"])) if r["nutrients_json"] else 0
        found.append(((not exact, -score, not r["user_drafted"], n_values, r["name"]),
                      {"fdc_id": r["fdc_id"], "name": r["name"],
                       "exact": exact, "score": score}))
    found.sort(key=lambda x: x[0])
    return [c for _, c in found[:limit]]


def resolve_missing_ids(conn, valid: list[dict], assign: dict[int, str] | None = None) -> None:
    """Give each validated food that has no fdc_id (Claude left it out or
    garbled it) a target, in place.

    Sets f["id_choices"] (id_candidates()) and f["id_choice"]: a cached
    food's fdc_id, or "new" (import it as a new custom food). `assign`
    (position in `valid` -> "new" or an fdc_id, the review table's
    choices) wins when it names "new" or one of the candidates; otherwise
    the default is an exact name match, else a candidate all of whose
    distinctive words are in the reply's name, else "new". f["fdc_id"] is
    set to the chosen food, or left None for "new" (import_foods() then
    creates it)."""
    assign = assign or {}
    for i, f in enumerate(valid):
        if f["fdc_id"] is not None:
            continue
        choices = id_candidates(conn, f["name"])
        ids = {c["fdc_id"] for c in choices}
        picked = assign.get(i)
        if picked == "new":
            choice = "new"
        elif picked is not None and picked.lstrip("-").isdigit() and int(picked) in ids:
            choice = int(picked)
        elif choices and (choices[0]["exact"] or choices[0]["score"] >= 1.0):
            choice = choices[0]["fdc_id"]
        else:
            choice = "new"
        f["id_choices"] = choices
        f["id_choice"] = choice
        f["fdc_id"] = None if choice == "new" else choice


def build_notes(food: dict) -> str | None:
    """Build the source/confidence notes string stored with an imported food."""
    parts = []
    if food.get("source"):
        parts.append(f"Source: {food['source']}")
    if food.get("confidence_note"):
        parts.append(f"Confidence: {food['confidence_note']}")
    return "  |  ".join(parts) if parts else None


def plan_import(conn, valid: list[dict], overwrite: bool = False) -> list[dict]:
    """What import_foods() would do with each food, without writing anything:
    {"existing": bool, "add": [keys], "keep": [keys]} per food, in order.
    "keep" is the values the food already has that the reply would have
    changed — left alone unless overwrite=True."""
    import db as _db
    from .data_completeness import is_blank
    plans = []
    for f in valid:
        row = _db.get_cached_food(conn, f["fdc_id"]) if f["fdc_id"] is not None else None
        ann_add, ann_keep = _annotation_plan(conn, f, overwrite)
        if row is None:
            plans.append({"existing": False, "add": list(f["nutrients"]), "keep": [],
                          "ann_add": ann_add, "ann_keep": ann_keep})
            continue
        have = json.loads(row["nutrients_json"]) if row["nutrients_json"] else {}
        add  = [k for k in f["nutrients"] if overwrite or is_blank(k, have)]
        keep = [k for k in f["nutrients"] if k not in add and have.get(k) != f["nutrients"][k]]
        plans.append({"existing": True, "add": add, "keep": keep,
                      "ann_add": ann_add, "ann_keep": ann_keep})
    return plans


def _annotation_plan(conn, food: dict, overwrite: bool) -> tuple[list[str], list[str]]:
    """Which of the reply's GI/DIAAS estimates would be written ("add") and
    which the food's saved annotation already has a different value for
    ("keep" — left alone unless overwrite=True)."""
    import db as _db
    ann = _db.get_food_annotation(conn, food["fdc_id"]) if food["fdc_id"] is not None else None
    add, keep = [], []
    for key, col in (("gi", "gi_estimate"), ("diaas", "diaas_estimate")):
        if food.get(key) is None:
            continue
        have = ann[col] if ann else None
        if overwrite or have is None:
            add.append(key)
        elif have != food[key]:
            keep.append(key)
    return add, keep


def import_foods(conn, valid: list[dict], curator_text: str | None,
                 overwrite: bool = False) -> None:
    """Write validated food blocks to the cache. Final step of the web app's
    Claude AI fetch/import workflow.

    A food not yet cached is stored whole. A food already cached only gains
    the values it was missing (overwrite=True replaces existing values too);
    its name, type, portions, and everything else stay as they are — a reply
    is a fill-in, not a replacement record.

    A food with no fdc_id (resolve_missing_ids() chose "new") becomes a new
    custom food; its new id is written back into the dict, so the caller
    can follow it up (DCP cascade)."""
    import db as _db
    for f in valid:
        if f["fdc_id"] is None:
            f["fdc_id"] = _db.next_user_drafted_fdc_id(conn)
            _db.cache_food(
                conn, fdc_id=f["fdc_id"], name=f["name"], data_type="User Drafted",
                brand=None, serving_size=None, serving_unit=None,
                nutrients=f["nutrients"], portions=[], user_drafted=True,
                notes=build_notes(f), curator_notes=curator_text,
            )
            _import_annotations(conn, f, overwrite)
            continue
        if _db.get_cached_food(conn, f["fdc_id"]) is not None:
            _db.merge_user_supplied_nutrients(
                conn, f["fdc_id"], f["nutrients"], overwrite=overwrite,
                notes=build_notes(f), curator_notes=curator_text,
            )
            _import_annotations(conn, f, overwrite)
            continue
        _db.cache_user_supplied_food(
            conn,
            fdc_id=f["fdc_id"],
            name=f["name"],
            data_type=f["fdc_type"],
            brand=None,
            serving_size=None,
            serving_unit=None,
            nutrients=f["nutrients"],
            notes=build_notes(f),
            curator_notes=curator_text,
        )
        _import_annotations(conn, f, overwrite)


def _import_annotations(conn, food: dict, overwrite: bool) -> None:
    """Save the reply's GI/DIAAS estimates to the food's annotation — filling
    blanks only, like the nutrients, unless overwrite=True."""
    import db as _db
    add, _ = _annotation_plan(conn, food, overwrite)
    if not add:
        return
    gi = "gi" in add
    _db.upsert_food_annotation(
        conn, food["fdc_id"],
        gi_estimate=food["gi"] if gi else None,
        gi_source=(food.get("gi_source") or "Claude AI reply") if gi else None,
        diaas_estimate=food["diaas"] if "diaas" in add else None,
        diaas_source=(food.get("diaas_source") or "Claude AI reply") if "diaas" in add else None,
    )
    _db.refresh_user_edited(conn, food["fdc_id"])

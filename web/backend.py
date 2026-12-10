"""
backend.py — FastAPI web interface for numa nutritional analysis.
Docs: README-numa-documentation.md, Architecture: "web/ — Local web app"
"""
import contextvars
import datetime
import functools
import io
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlparse

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).parent.parent))

import markdown as _md
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import jinja2 as _jinja2
from starlette.concurrency import run_in_threadpool

import afcd_lookup as _afcd
import ciqual_lookup as _ciqual
import cnf_api as _cnf
import cofid_lookup as _cofid
import db as _db
import diaas as _diaas
import gi_lookup as _gi_lookup
import openfoodfacts as _off
import platform_utils as _platform_utils
import profile as _profile
import usda as _usda
import usda_local as _usda_local
from numa_app.services import browser_quit as _browser_quit
from numa_app.services import claude_fetch as _claude_fetch
from numa_app.services import data_completeness as _data_completeness
from numa_app.services import energy_check as _energy_check
from numa_app.services import data_quality as _data_quality
from numa_app.services.food_ids import classify_food_id as _classify_food_id
from numa_app.services.food_ids import code_sort_key as _code_sort_key
from numa_app.services.food_ids import parse_code as _parse_code
from numa_app.services.food_ids import source_key as _food_ids_source_key
from numa_app.services import rich_in as _rich_in
from numa_app.services import diet_filter as _diet_filter
from numa_app.services import complements as _complements
from numa_app.services import food_protein as _food_protein
from numa_app.services import csv_export as _csv_export
from numa_app.services import csv_import as _csv_import
from numa_app.services import recipe_csv as _recipe_csv
from numa_app.services import incoming_decisions as _incoming_decisions
from numa_app.services import share_bundle as _share_bundle
from numa_app.services import recipe_translate as _recipe_translate
from numa_app.services import day_profile as _day_profile
from numa_app.services import gi_table_build as _gi_table_build
from numa_app.services import aa_estimate as _aa_estimate
from numa_app.services import incoming_review as _incoming_review
from numa_app.services.glycemic_load import (PLOT_MIN_GL_COVERAGE_PCT, average_day_gl, combine_gl,
                                             day_gl_plot_values, day_gl_totals, food_gl,
                                             gl_band, gl_band_caveat, looks_uncooked, meal_gl,
                                             recipe_gl)
from numa_app.services.glycemic_load import day_gl as _day_gl
from numa_app.services.glycemic_load import gl_target_status as _gl_target_status
from numa_app.services.glycemic_load import gl_target_options as _gl_target_options
from numa_app.services import protein_per_meal as _ppm
from numa_app.services import meal_item_views as _miv
from numa_app.services.glycemic_load import gi_measured_impaired as _gi_measured_impaired
from numa_app.services.glycemic_load import gl_for_leaves as _gl_for_leaves
from numa_app.services.meal_bcp import recipe_dcp_fallback
from numa_app.services.nutrient_trend import average_from_daily_totals
from numa_app.services.portions import _ing_amount_display, _parse_portion_input, portion_amount_note
from numa_app.services.portions import _parse_number_tokens
from numa_app.services.portions import parse_recipe_amount as _parse_recipe_amount
from numa_app.services.portions import _volume_ml as _portion_volume_ml
from numa_app.services import whatif as _whatif
from numa_app.services import recipe_edit_effects as _effects
from numa_app.services.portions import generic_density_kind as _generic_density_kind
from numa_app.services.portions import match_portion_label as _match_portion_label
from numa_app.services.portions import _UNIT_TO_GRAMS as _PORTION_UNIT_TO_G
from version import VERSION, RELEASE_VERSION
from numa_app.services import update_check as _update_check
from numa_app.services import manual_update as _manual_update
from numa_app.services import starter_update as _starter_update
from numa_app.services import entry_parse as _entry_parse
from numa_app.services import self_update as _self_update
from numa_app.services.portions import _VOLUME_TO_ML as _PORTION_VOL_TO_ML
from numa_app.services.rda_status import rda_status, limit_warning
from numa_app.services.diet_aware import b12_deficiency_note, iron_zinc_bioavailability_note
from numa_app.services.recipe_nutrients import (
    atomic_recipe_ingredients, best_aa_nutrients, expand_recipe_ingredients,
    recipe_aa_indicator, recipe_serving_grams, recipe_total_nutrients,
    cooked_water_info, cooked_water_per_100g, drink_ingredient_water, recipe_water_per_100g,
)
from numa_app.services.top_contributors import rank_contributors, rank_contributors_by_dcp, rank_contributors_by_gl
from numa_app.services.top_contributors import missing_contributors as _missing_contributors
from numa_app.services.top_contributors import fill_url as _contrib_fill_url
from numa_app.services.top_contributors import rank_by_meal_item as _rank_by_meal_item
from numa_app.services.top_contributors import source_anchor as _contrib_source_anchor
from numa_app.services.gl_swaps import suggest_swaps as _suggest_gl_swaps
from numa_app.services import recipe_dcp as _recipe_dcp
from numa_app.services import search_ranking as _search_ranking
from numa_app.services import search_suggest as _search_suggest
from numa_app.services import print_sections as _print_sections
from numa_app.services import water as _water
from numa_app.services import supplements as _supplements
from numa_app.services import water_backfill as _water_backfill
from numa_app.services import vitamin_k_repair as _vitamin_k_repair

# In a PyInstaller onefile build, backend.py is bundled as a flattened
# top-level module — there's no separate web/ subdirectory nested under a
# project root, both collapse to sys._MEIPASS. Source (non-frozen) layout
# still has web/backend.py one level below the real project root.
_WEB_DIR     = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).parent
_PROJECT_ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else _WEB_DIR.parent
_MANUAL     = _PROJECT_ROOT / "user-manual.html"
_MANUAL_MD  = _PROJECT_ROOT / "user-manual.md"
_DISCLAIMER_MD = _PROJECT_ROOT / "DISCLAIMER.md"
_PREFS_FILE = _platform_utils.get_data_dir() / "prefs.json"

# Strip these prep-state words from USDA API queries
_SEARCH_PREP_WORDS = {
    "peeled", "unpeeled", "sliced", "diced", "chopped", "minced", "grated",
    "shredded", "mashed", "pureed", "juiced", "squeezed", "seeded", "pitted",
    "skinless", "boneless", "trimmed", "halved", "quartered", "cubed",
    "cooked", "boiled", "steamed", "baked", "fried", "grilled", "sauteed",
    "blanched", "poached", "braised", "stewed", "microwaved",
    "frozen", "canned", "pickled", "smoked", "cured", "fermented",
    "fresh", "raw", "dried", "dehydrated", "reconstituted",
    "plain", "unseasoned", "seasoned", "marinated",
}
_SEARCH_META_WORDS = {"usda", "off", "openfoodfacts", "cnf"}

# ---------------------------------------------------------------------------
# Portion-string parser (unit tables are numa_app.services.portions' — imported
# above as _PORTION_UNIT_TO_G / _PORTION_VOL_TO_ML — kept as the single source
# of truth for gram/ml conversion factors; the parsing function itself stays
# here since it needs web-specific fallback behavior for bare numbers and
# unknown-density volumes, tailored to the stateless form flow)
# ---------------------------------------------------------------------------


def _supplement_count_unit(portions: list[dict]) -> str | None:
    """"tablet" when `portions` has supplement mode's "1 tablet" portion
    (100 g, see entry_parse.supplement_portion), else None."""
    for p in portions or []:
        desc = str(p.get("description") or "").strip().lower()
        parts = desc.split(" ", 1)
        if (len(parts) == 2 and parts[0] == "1" and parts[1] in _entry_parse.COUNT_UNITS
                and abs(float(p.get("gram_weight") or 0) - 100.0) < 1e-6):
            return parts[1]
    return None


def _added_amount(grams: float, label: str) -> str:
    """The amount shown in an "Added ..." confirmation: what was typed, plus
    its gram weight when the typed amount wasn't already in grams."""
    label = (label or "").strip()
    if not label or re.fullmatch(r"[\d.]+\s*g", label):
        return f"{grams:.4g} g"
    return f"{label} ({grams:.4g} g)"


def _parse_portion_str(
    raw: str,
    portions: list[dict],
    food_name: str = "",
) -> tuple[float, str] | tuple[None, str]:
    """_parse_portion_str_raw(), plus reading back the label a "pN" amount is
    stored as ("2 × 1 large egg", "1 large egg"), so an Edit box showing it
    can be saved unchanged — see portions.match_portion_label().

    For a supplement stored per tablet (a "1 tablet" portion at the internal
    100 g — entry_parse.supplement_portion), a bare number counts tablets:
    "2" is 2 tablets, not 2 g, which would be a fiftieth of one."""
    unit = _supplement_count_unit(portions)
    if unit and re.fullmatch(r"\s*\d+(?:\.\d+)?(?:\s+\d+/\d+)?\s*|\s*\d+/\d+\s*", raw or ""):
        raw = f"{raw.strip()} {unit}"
    hit = _match_portion_label(raw, portions, allow_bare=False)
    if hit:
        return hit
    grams, msg = _parse_portion_str_raw(raw, portions, food_name)
    if grams is None:
        hit = _match_portion_label(raw, portions)
        if hit:
            return hit
    return grams, msg


def _parse_portion_str_raw(
    raw: str,
    portions: list[dict],
    food_name: str = "",
) -> tuple[float, str] | tuple[None, str]:
    """
    Parse a free-form portion string into (grams, display_label).
    Returns (None, error_message) on failure.

    Accepts: plain number (→ g), weight units (oz, lb, kg, g),
    volume units (cup, T, tsp, ml …), fractions (1/4, 1 1/2),
    and USDA preset codes (p1, p2 …).
    """
    raw = _normalize_amount_text(raw)
    if not raw:
        return None, "Enter an amount."

    # A weight with a note in brackets after it — "134.1 g (2/3 c)",
    # "50 g (1 slice)": the weight is the amount, the note is kept as typed.
    # It is the form NuMa itself shows a weighed volume in ("2/3 c 134.1 g"
    # is stored as "134.1 g (2/3 c)"), so an Edit box showing it must save
    # unchanged; the bracketed part used to be silently dropped.
    m = re.fullmatch(r"([^()]*?)\s*\((.*)\)", raw)
    if m and m.group(1).strip() and m.group(2).strip():
        w_grams, w_label = _parse_portion_str_raw(m.group(1), portions, food_name)
        w = re.fullmatch(r"[\d.]+ (\S+)", w_label or "")
        if w_grams is not None and w and w.group(1).lower() in _PORTION_UNIT_TO_G:
            return w_grams, f"{w_label} ({' '.join(m.group(2).split())})"

    # Normalize "6p1" → "6 p1" so number and portion code can be parsed separately
    raw = re.sub(r'(?i)(\d+)(p\d+)', r'\1 \2', raw)

    # pN shortcut — USDA named portion (bare: "p1")
    m = re.fullmatch(r"(?i)p(\d+)", raw)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(portions):
            p = portions[idx]
            return float(p["gram_weight"]), p["description"]
        return None, f"No preset p{idx + 1} for this food."

    # Tokenise: split on whitespace, keep "/" attached to adjacent digits,
    # then split any attached number+unit pairs (e.g. "31g" → ["31", "g"])
    tokens = re.findall(r"\d+/\d+|\S+", raw)
    expanded: list[str] = []
    for tok in tokens:
        if not tok.lower().startswith("p"):
            _m = re.match(r'^(\d[\d./]*)\s*([A-Za-z].*)$', tok)
            if _m:
                expanded.extend([_m.group(1), _m.group(2)])
                continue
        expanded.append(tok)
    tokens = expanded

    def _parse_num(toks: list[str]) -> tuple[float, int] | None:
        if not toks:
            return None
        t = toks[0]
        if re.fullmatch(r"\d+/\d+", t):
            num, den = t.split("/")
            return float(num) / float(den), 1
        try:
            whole = float(t)
        except ValueError:
            return None
        # Mixed number: "1 1/2"
        if len(toks) > 1 and re.fullmatch(r"\d+/\d+", toks[1]):
            num, den = toks[1].split("/")
            return whole + float(num) / float(den), 2
        return whole, 1

    parsed = _parse_num(tokens)
    if parsed is None:
        return None, f'Could not read a number from "{raw}".'
    number, consumed = parsed
    rest = tokens[consumed:]

    # No unit → grams
    if not rest:
        return number, f"{number:g} g"

    unit = rest[0]

    # NUMBER pN — multiple of a USDA named portion (e.g. "6 p1", "1.5 p2")
    pN = re.fullmatch(r"(?i)p(\d+)", unit)
    if pN:
        idx = int(pN.group(1)) - 1
        if 0 <= idx < len(portions):
            p = portions[idx]
            grams = round(number * float(p["gram_weight"]), 2)
            return grams, f"{number:g} × {p['description']}"
        return None, f"No preset p{idx + 1} for this food."

    # Weight unit
    factor = _PORTION_UNIT_TO_G.get(unit.lower())
    if factor is not None:
        grams = round(number * factor, 2)
        if len(rest) > 1:
            # Anything after a weight used to be silently dropped ("134.1 g
            # 2/3 c" saved as "134.1 g"). A note belongs in brackets.
            extra = " ".join(rest[1:])
            return None, (f'NuMa read "{number:g} {unit}" but not "{extra}" after it. To note what '
                          f'that weight is, put it in brackets: "{number:g} {unit} ({extra.strip("()")})".')
        return grams, f"{number:g} {unit}"

    # Volume unit (case-sensitive for T vs t, fall back to lower)
    ml_per = _PORTION_VOL_TO_ML.get(unit) or _PORTION_VOL_TO_ML.get(unit.lower())
    if ml_per is not None:
        # A weight typed after the volume ("2 T 15 g", "1/4 c 60") is one the
        # user weighed: it wins over any density estimate, and the volume is
        # kept as typed in the label — "15 g (2 T)", the same own-weight form
        # data_quality.own_weight_text() writes.
        after = rest[1:]
        if after:
            vol_typed = " ".join(tokens[:consumed + 1])
            w = _parse_num(after)
            if w is not None:
                w_number, w_consumed = w
                w_rest = after[w_consumed:]
                if not w_rest:
                    return w_number, f"{w_number:g} g ({vol_typed})"
                w_factor = _PORTION_UNIT_TO_G.get(w_rest[0].lower())
                if w_factor is not None and len(w_rest) == 1:
                    return round(w_number * w_factor, 2), f"{w_number:g} {w_rest[0]} ({vol_typed})"
            return None, (f'Could not read "{" ".join(after)}" after "{vol_typed}". '
                          f'To give the weight too, type it like "{vol_typed} 15 g".')
        # Never refused: with no density for this food, a generic one is used
        # and the amount is marked "≈ generic" (portions.generic_density_kind())
        # — herbs and spices are often only ever measured by the spoon.
        density = _usda.get_density_g_per_ml(food_name, portions, last_resort=True)
        grams = round(number * ml_per * density, 2)
        # Store exactly what was typed, not "2 T (≈ 27.23 g)" — the estimated
        # gram figure is a density guess, not a fact, and baking it into the
        # stored label meant re-submitting an unedited amount (e.g. re-saving
        # after just fixing a typo in the notes field) could fail to parse.
        return grams, f"{number:g} {unit}"

    # A count of one of the food's own portions, by name: "2 eggs" against
    # "1 large egg", "3 slices" against "slice", "2 tablets" against "1 tablet".
    hit = _match_count_portion(number, " ".join(rest), portions)
    if hit is not None:
        return hit
    return None, (f'Unit "{" ".join(rest)}" not recognized. Try: g, oz, lb, cup, T, tsp, ml, '
                  f'p1, 6 p1{_portion_hint(portions)}.')


# Unit spellings people type that mean a unit NuMa already knows.
_AMOUNT_UNIT_ALIASES = {
    "tbs": "tbsp", "tbl": "tbsp", "tbls": "tbsp", "tblsp": "tbsp", "tbsps": "tbsp", "tb": "T",
    "tsps": "tsp", "ts": "tsp", "teasp": "tsp",
    "fl oz": "floz", "fl. oz": "floz", "fl.oz": "floz", "fluid ounce": "floz", "fluid ounces": "floz",
    "litre": "l", "litres": "l", "millilitre": "ml", "millilitres": "ml", "mls": "ml",
    "gm": "g", "gms": "g", "grm": "g", "kgs": "kg", "ozs": "oz",
}


def _normalize_amount_text(raw: str) -> str:
    """Fraction characters spelled out ("1½" -> "1 1/2"), thousands commas
    dropped ("1,000 g"), a decimal comma read as a point ("12,5 g"), a
    trailing period dropped from a unit ("tbsp.", "oz."), and common unit
    spellings mapped to the ones the parser knows ("tbs", "fl oz", "litre"),
    and stray keystrokes dropped: a backtick anywhere, and punctuation left
    at the end ("1 T`", "2 tsp;") — they never mean anything in an amount."""
    s = _entry_parse.normalize(raw)
    s = re.sub(r"[`'\";:,!?\\]+$", "", s.replace("`", "")).strip()
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    s = re.sub(r"(?<=[A-Za-z])\.(?=\s|$)", "", s)
    low = s.lower()
    for alias in sorted(_AMOUNT_UNIT_ALIASES, key=len, reverse=True):
        m = re.search(rf"(?<![A-Za-z]){re.escape(alias)}(?![A-Za-z])", low)
        if m:
            s = s[:m.start()] + _AMOUNT_UNIT_ALIASES[alias] + s[m.end():]
            low = s.lower()
    return s


def _singular(word: str) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith(("oes", "ches", "shes", "xes")):
        return w[:-2]
    if len(w) > 2 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _portion_words(text: str) -> list[str]:
    """A portion description reduced to comparable words: leading count and
    punctuation dropped, plurals made singular ("1 large egg" -> [large, egg])."""
    words = re.findall(r"[A-Za-z]+", re.sub(r"^\s*[\d./]+\s*", "", str(text)))
    return [_singular(w) for w in words]


def _match_count_portion(number: float, unit_text: str, portions: list[dict]) -> tuple[float, str] | None:
    """number × the food's portion named by unit_text, or None when no
    portion matches. Matches the whole description ("2 large eggs" ->
    "1 large egg") or, failing that, its main word ("2 eggs" -> "1 large
    egg"). Raises nothing: an ambiguous match is left to the caller's
    "not recognized" message, which lists the portions."""
    typed = _portion_words(unit_text)
    if not typed or number <= 0:
        return None
    usable = [p for p in portions if p.get("gram_weight")]
    full = [p for p in usable if _portion_words(p.get("description", "")) == typed]
    pool = full or ([p for p in usable if typed[-1] in _portion_words(p.get("description", ""))]
                    if len(typed) == 1 else [])
    if len(pool) != 1:
        return None
    p = pool[0]
    return round(number * float(p["gram_weight"]), 2), f"{number:g} × {p['description']}"


def _portion_hint(portions: list[dict]) -> str:
    """", or this food's portions: p1 = 1 large egg, p2 = …" for an error."""
    named = [f"p{i} = {p.get('description')}" for i, p in enumerate(portions, 1) if p.get("gram_weight")]
    return (", or this food's portions: " + "; ".join(named[:6])) if named else ""


# ---------------------------------------------------------------------------

_DIET_LABELS = {
    "all":        "All animal foods (meat, fish, dairy, eggs)",
    "vegetarian": "Vegetarian (dairy + eggs only)",
    "plant_only": "Plant-based only",
}
_VALID_DIET_PREFS = {"all", "vegetarian", "plant_only"}

# Keys must match launcher.py's _BROWSER_PROCESSES (the process names it looks
# for with pgrep / launches directly) — "" means auto-detect the running browser.
# Chromium is one choice even though distros install it under either
# "chromium" or "chromium-browser": the launcher tries both (see its
# _BROWSER_ALTERNATES), so listing both here only showed Chromium twice.
_BROWSER_LABELS = {
    "":                 "Ask each time (default)",
    "firefox":          "Firefox",
    "google-chrome":    "Google Chrome",
    "chromium":         "Chromium",
    "brave-browser":    "Brave",
    "vivaldi":          "Vivaldi",
    "opera":            "Opera",
    "microsoft-edge":   "Microsoft Edge",
    "epiphany":         "GNOME Web (Epiphany)",
}
# "chromium-browser" stays valid so a pref saved before the merge still loads.
_VALID_BROWSER_PREFS = set(_BROWSER_LABELS) | {"chromium-browser"}


def _load_prefs_file() -> dict:
    if _PREFS_FILE.exists():
        try:
            data = json.loads(_PREFS_FILE.read_text())
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            pass
    return {}


# Requests run on several threads at once (plain `def` routes), so two can
# save prefs together: the lock stops one save's read-modify-write from
# dropping the other's change, and the atomic write stops a reader from
# seeing a half-written file (and saving that emptiness back).
_prefs_lock = threading.Lock()


def _save_prefs_file(updates: dict) -> None:
    with _prefs_lock:
        data = _load_prefs_file()
        data.update(updates)
        _platform_utils.write_text_atomic(_PREFS_FILE, json.dumps(data, indent=2, sort_keys=True) + "\n")


def _list_return(next_url: str, fallback: str, flags: str = "") -> str:
    """Where a list page's row action (Archive/Remove/Delete) lands after a
    full, non-fetch submit: the list URL the form came from (its hidden
    `next` — same filter/sort), else `fallback`; `flags` ("archived=1" …)
    are appended for the page's notice."""
    url = _local_next(next_url, fallback)
    if flags:
        url += ("&" if "?" in url else "?") + flags
    return url


def _is_ajax_row_action(request: Request) -> bool:
    """True when a row-action form (archive/restore/remove/delete on a list page)
    was submitted via the base.html fetch() handler rather than a normal browser
    POST — see the `js-row-remove`/`js-row-archive` script there. Callers branch
    to a small JSON reply instead of a redirect, so the list page doesn't reload
    and lose its current search/sort/filter state for a single row's change."""
    return request.headers.get("x-numa-ajax") == "1"


def _recipe_delete_warning(name: str, meal_use: dict | None, sub_users: list[str],
                           archive_here: bool = True) -> str | None:
    """The confirmation text for a recipe's Delete button: plain text (the
    template puts it in a data-confirm attribute, autoescaped). None for a recipe still used in a meal or
    another recipe: the delete is refused there (recipe_delete_post), and the
    refusal itself explains why and offers Archive, so there's nothing to
    confirm."""
    if meal_use or sub_users:
        return None
    return f'Delete recipe "{name}"? This cannot be undone.'


def _resolve_sort(sort: str | None, pref_key: str, default: str, valid: set[str]) -> str:
    """Resolve the sort choice for a list view: an explicit `sort` query param wins
    and is remembered as the new default; otherwise fall back to the saved pref."""
    prefs = _load_prefs_file()
    if sort is None:
        saved = prefs.get(pref_key, default)
        return saved if saved in valid else default
    if sort not in valid:
        sort = default
    if prefs.get(pref_key) != sort:
        _save_prefs_file({pref_key: sort})
    return sort


def _sort_meal_items_display(items: list[dict], item_sort: str | None = None) -> list[dict]:
    """Order a meal's items per the saved display preference: alphabetical by
    food/recipe name (default), or entry order (first added to last)."""
    resolved = item_sort or _resolve_sort(None, "sort_meal_items", "alpha", {"alpha", "entry"})
    if resolved == "entry":
        return items
    return sorted(items, key=lambda it: (it["food_name"] or "").lower())


def _resolve_bool_pref(value: bool | None, pref_key: str, default: bool = False) -> bool:
    """Resolve a sticky boolean list-view toggle (e.g. 'show archived'): an explicit
    query param wins and is remembered as the new default; otherwise use the saved pref."""
    prefs = _load_prefs_file()
    if value is None:
        return bool(prefs.get(pref_key, default))
    if bool(prefs.get(pref_key, default)) != value:
        _save_prefs_file({pref_key: value})
    return value


_SEARCH_CATEGORY_RANK = {"recipe": 0, "pantry": 1, "cache": 2, "usda": 3, "off": 3, "cnf": 3,
                          "cofid": 3, "afcd": 3, "ciqual": 3}
_SEARCH_SORT_MODES = {"grouped", "relevance"}

def _fetch_usda_candidates(api_query: str, limit: int) -> list[dict]:
    # SR Legacy and Foundation come from NuMa's bundled copy (usda_local),
    # never the network; only Branded foods are searched online. The local
    # pass is capped by Settings → 6's search depth (0 = no cap) and
    # leads, so plain/raw foods (the ones with amino-acid data) aren't buried
    # under branded products — see _search_logic for the "potato" case. The
    # alias list (usda.search_aliases) adds, or relabels, foods USDA's names
    # hide. If the online Branded search fails, the local results still show.
    local = _usda_local.search_foods(api_query, page_size=_usda.get_search_boost_page_size())
    aliases = {a["fdcId"]: a for a in _usda.search_aliases(api_query)}
    local = ([a for fid, a in aliases.items() if fid not in {f["fdcId"] for f in local}]
             + [aliases.get(f["fdcId"], f) for f in local])
    try:
        branded = _usda.search_foods(api_query, page_size=limit, data_types=["Branded"])
    except Exception as exc:
        if not local:
            raise
        _note_failed_source("usda", exc)
        branded = []
    found_ids = {f["fdcId"] for f in local}
    return local + [f for f in branded if f["fdcId"] not in found_ids]


def _fetch_off_candidates(api_query: str, limit: int) -> list[dict]:
    return _off.search_foods(api_query, page_size=limit)


def _fetch_cnf_candidates(api_query: str, limit: int) -> list[dict]:
    return _cnf.search_foods(api_query, page_size=limit)


def _drop_repeated_names(rows: list[dict], existing: list[dict]) -> list[dict]:
    """Open Food Facts rows minus any whose name exactly repeats a row
    already found (from USDA, or earlier in OFF's own list) — OFF ids never
    match USDA's, so the name is the only way to spot the same food twice."""
    seen = {f.get("description", "").lower() for f in existing}
    kept = []
    for food in rows:
        name_lower = food.get("description", "").lower()
        if name_lower not in seen:
            seen.add(name_lower)
            kept.append(food)
    return kept


# Every live (network-backed) food-search source: (key, human name, fetch
# function). Single source of truth for that name, used both to build the
# "Searching X and Y…" status message (see _external_source_labels()) and by
# _external_food_search_results()'s fetch loop below — adding a future source
# (UK CoFID, etc. — see user-manual.md #food-data) is one entry here, not a
# change to the message or the fetch loop.
# How the "couldn't be reached" message names each live source: for USDA
# only its branded foods are online (SR Legacy and Foundation are on disk).
_OFFLINE_NAMES = {"usda": "USDA branded foods", "off": "Open Food Facts", "cnf": "Canadian Nutrient File"}

_LIVE_SOURCES = [
    ("usda", "USDA FoodData Central",     _fetch_usda_candidates),
    ("off",  "Open Food Facts",           _fetch_off_candidates),
    ("cnf",  "Canadian Nutrient File",    _fetch_cnf_candidates),
]

# Static (bundled-dataset, no network) external sources — searched instantly
# via _search_local_results() rather than the
# async fetch loop _LIVE_SOURCES drives. (key, human name) — no fetch_fn here
# since each caller already knows how to merge its own static-source results
# inline; this list exists for the label, matching _LIVE_SOURCES' role.
_STATIC_SOURCES = [
    ("cofid",  "CoFID (UK Food Composition)"),
    ("afcd",   "AFCD (Australian Food Composition)"),
    ("ciqual", "CIQUAL (French Food Composition)"),
]
_STATIC_SOURCE_MODULES = {"cofid": _cofid, "afcd": _afcd, "ciqual": _ciqual}


def _static_source_candidates(query: str, keys: list[str] | None = None) -> list[dict]:
    """Results from every static (bundled-dataset, no network) source — or
    just `keys` if given — in the shared search-result shape used by
    _search_local_results(). None of these
    sources' search stubs claim amino-acid data (even AFCD, which has real
    AA data for most but not all foods — "✗" here just means "unconfirmed
    until fetched," the same posture used for OFF/CNF search stubs)."""
    active = keys if keys is not None else [key for key, _label in _STATIC_SOURCES]
    results = []
    for key in active:
        module = _STATIC_SOURCE_MODULES.get(key)
        if module is None:
            continue
        for food in module.search_foods(query):
            results.append({
                "fdc_id":    food["fdcId"],
                "name":      food["description"],
                "data_type": food["dataType"],
                "brand":     "",
                "source":    key,
                "off_code":  "",
                "portions":  [],
                "aa":        "✗",
                "gi":        None,
                "diaas":     None,
                "has_notes": False,
            })
    return results

# Data-source filter for search results, offered next to the query box on
# every food-search screen in the app. A user can check any combination of
# sources; checking none is treated the same as checking all (there's no
# useful "show nothing" state). Order here is display/checkbox order — USDA
# and Open Food Facts (the two primary, most-used external sources) lead the
# external group, ahead of the smaller regional static datasets (CoFID/AFCD/
# CIQUAL) and Canadian Nutrient File.
_SEARCH_SOURCE_FILTERS = (["pantry", "cache", "recipe"]
                           + [key for key, _, _fn in _LIVE_SOURCES]
                           + [key for key, _ in _STATIC_SOURCES])
_SEARCH_SOURCE_LABELS = {
    "pantry": "PANTRY — Pantry",
    "cache":  "CACHE — Food Cache",
    "recipe": "RECIPE — Recipes",
    **{key: f"{key.upper()} — {name}" for key, name in _STATIC_SOURCES},
    **{key: f"{key.upper()} — {name}" for key, name, _fn in _LIVE_SOURCES},
}


def _external_source_labels(sources: list[str]) -> list[str]:
    """Human names of whichever live sources are in the current Source filter
    selection, in registry order — used to build an accurate "Searching X and
    Y…" status message that names exactly what's being queried, instead of a
    hardcoded pair. Empty when no live source is selected (nothing to fetch)."""
    return [name for key, name, _fn in _LIVE_SOURCES if key in sources]


def _fetch_uncached_food_detail(fdc_id: int, off_code: str = "") -> dict:
    """Fetch full detail for a search result not yet in the local cache,
    dispatching by which synthetic-ID range fdc_id falls in (or a real
    positive USDA id) — the shared "user clicked/added an external search
    result we haven't fetched before" path used by pantry add, meal add-food,
    and the custom-profile copy pickers. Raises on failure (network error, or
    a source that couldn't resolve the id) so existing callers' try/except
    Exception blocks handle it uniformly, matching usda.get_food_detail()'s
    own raise-on-failure behavior."""
    if fdc_id > 0:
        # SR Legacy / Foundation from NuMa's bundled copy, others (Branded)
        # from the USDA API — usda.get_food_detail() decides.
        return _usda.get_food_detail(fdc_id)
    if _off.is_off_id(fdc_id):
        detail = _off.lookup_by_barcode(off_code) if off_code else None
        if not detail:
            raise _off.OFFError("lookup failed")
        return detail
    if _cnf.is_cnf_id(fdc_id):
        detail = _cnf.get_food_detail_by_id(fdc_id)
        if not detail:
            raise _cnf.CNFError("lookup failed")
        return detail
    if _cofid.is_cofid_id(fdc_id):
        detail = _cofid.get_food_detail_by_id(fdc_id)
        if not detail:
            raise LookupError("CoFID lookup failed")
        return detail
    if _afcd.is_afcd_id(fdc_id):
        detail = _afcd.get_food_detail_by_id(fdc_id)
        if not detail:
            raise LookupError("AFCD lookup failed")
        return detail
    if _ciqual.is_ciqual_id(fdc_id):
        detail = _ciqual.get_food_detail_by_id(fdc_id)
        if not detail:
            raise LookupError("CIQUAL lookup failed")
        return detail
    raise ValueError(f"fdc_id {fdc_id} is not in any known source's id range")


def _get_or_cache_source_food(fdc_id: int, off_code: str = "") -> "sqlite3.Row":
    """Return the cached Row for fdc_id, fetching-and-caching it first via
    _fetch_uncached_food_detail() if it isn't already cached — the shared
    "resolve a copy-aa/copy-nutrients source" step used by both custom-profile
    copy pickers. Raises whatever _fetch_uncached_food_detail() raises on
    failure; callers decide the user-facing redirect."""
    with _db.get_db() as conn:
        source = _db.get_cached_food(conn, fdc_id)
    if source:
        return source
    detail = _fetch_uncached_food_detail(fdc_id, off_code)
    with _db.get_db() as conn:
        _db.cache_food(
            conn, fdc_id=detail["fdcId"], name=detail["name"],
            data_type=detail.get("dataType", ""),
            brand=detail.get("brand"),
            serving_size=detail.get("servingSize"),
            serving_unit=detail.get("servingUnit"),
            nutrients=detail.get("nutrients", {}),
            portions=detail.get("portions", []), category=detail.get("category"),
        )
        _recipe_dcp.cascade_food_change(detail["fdcId"], conn)
        return _db.get_cached_food(conn, fdc_id)


def _resolve_source_filter(raw: list[str] | None, pref_key: str,
                            valid_sources: list[str] = _SEARCH_SOURCE_FILTERS) -> list[str]:
    """Resolve a multi-select source filter: explicit `source` query values
    (possibly several, one per checked checkbox) win and are remembered as
    the new default; otherwise fall back to the saved pref. An empty or
    entirely-invalid selection (nothing checked) reverts to "all sources" —
    there's no point letting a user filter results down to nothing."""
    prefs = _load_prefs_file()
    if raw is None:
        raw = [s for s in prefs.get(pref_key, "").split(",") if s]
    valid = [s for s in raw if s in valid_sources]
    if not valid:
        valid = list(valid_sources)
    joined = ",".join(valid)
    if prefs.get(pref_key, "") != joined:
        _save_prefs_file({pref_key: joined})
    return valid


def _omitted_source_labels(sources: list[str], valid_sources: list[str] = _SEARCH_SOURCE_FILTERS) -> list[str]:
    """Short uppercase codes (PANTRY, USDA, ...) for every source currently
    unchecked in the Source filter, in filter order. The Source filter is
    "sticky" — a box unchecked once stays unchecked on every search box in
    the app until re-checked — which made a food silently and permanently
    missing from results easy to mistake for a search or ranking bug rather
    than a filter setting. Empty when every source is checked."""
    if set(sources) >= set(valid_sources):
        return []
    return [s.upper() for s in valid_sources if s not in sources]


def _filter_search_results_by_source(results: list[dict], sources: list[str] | None) -> list[dict]:
    """Restrict search results to the given data sources ('pantry', 'cache',
    'recipe', 'usda', 'off'), or return everything when sources is empty/unset
    (which _resolve_source_filter() never actually produces, but callers that
    bypass it — e.g. a hand-built filter — get the safe "no filter" behavior).
    Lets a user isolate one or more sources' results — e.g. to check whether
    a ranking oddity comes from a specific source's data rather than the
    ranking logic itself."""
    if not sources or set(sources) >= set(_SEARCH_SOURCE_FILTERS):
        return results
    allowed = set(sources)
    return [r for r in results if r.get("source") in allowed]


_LOCAL_SEARCH_SOURCES = {"pantry", "cache", "recipe"}


def _cap_results_preserving_local(results: list[dict], limit: int, query: str = "") -> list[dict]:
    """Cap a sorted, already-source-filtered result list to `limit`, and group
    it into blocks — every local match first (recipes, pantry and Food Cache
    foods together), then external (USDA/OFF/CNF) matches — each block keeping
    its existing relative (relevance) order. Within the local block a recipe
    leads only where the sort itself puts it there (recipes win ties on
    match quality); until 2026-10-26 every recipe was forced ahead of every
    local food, so a weak recipe match outranked a food matching every word. Templates render these as two visually
    distinct sections (see is_local_source()) so a food you already have
    never has to be found by scrolling past a wall of external results.

    `limit` exists to bound how many *external* results get fetched and
    shown — see _SEARCH_RESULT_LIMIT_DEFAULT's docstring — not to hide a food
    the user already has, so a local match can push the *count* of external
    results shown below `limit`, but a local match is never dropped or
    reordered behind a weaker external one to make room for it. Regression
    case: searching "vitamins daily" for a cached "Complete multivitamin"
    (a weak text match — no literal "daily" in the name) used to bury it,
    or drop it entirely, under dozens of branded USDA/OFF products literally
    named "Daily Vitamins".

    When `query` is given and some local result matches every query word,
    only those full local matches lead; the weaker local matches move to
    a third block after the external results (still never dropped by the
    cap; templates label it "Partial matches from your ..."). Reported
    2026-11-11: "jam cherry black" put four recipes matching only "black"
    above USDA's "Black Cherry Jam" foods, though the cached Black Cherry
    Jam already answered the search.
    """
    words = query.lower().split()
    local = [r for r in results if r.get("source") in _LOCAL_SEARCH_SOURCES]
    full = [r for r in local
            if words and all(_search_ranking.word_in_name(w, (r.get("name") or "").lower()) for w in words)]
    if full:
        pinned = {id(r) for r in full}
        partial = [r for r in local if id(r) not in pinned]
        external = [r for r in results if r.get("source") not in _LOCAL_SEARCH_SOURCES]
        return full + external[:max(0, limit - len(local))] + partial
    if len(results) <= limit:
        return local + [r for r in results if r.get("source") not in _LOCAL_SEARCH_SOURCES]
    if not local:
        return results[:limit]
    external_slots = max(0, limit - len(local))
    external = [r for r in results if r.get("source") not in _LOCAL_SEARCH_SOURCES][:external_slots]
    return local + external


def _is_local_source(source: str) -> bool:
    return source in _LOCAL_SEARCH_SOURCES

# How many results a food search shows by default, and the ceiling a user can
# raise it to via the "Show up to ___ search results" box next to the Source
# filter. Also used as the page_size requested from USDA/OFF, so raising it
# actually fetches more candidates rather than just changing a display cap.
_SEARCH_RESULT_LIMIT_DEFAULT = 25
_SEARCH_RESULT_LIMIT_MAX = 500


def _resolve_result_limit(raw: int | None, pref_key: str = "search_result_limit") -> int:
    """Resolve the "Show up to ___ results" cap: an explicit `limit` query/form
    value wins and is remembered as the new default; otherwise fall back to
    the saved pref. Clamped to [1, _SEARCH_RESULT_LIMIT_MAX] so a stray value
    (blank field, huge number) can't break the page or hammer the APIs."""
    prefs = _load_prefs_file()
    if raw is None:
        try:
            raw = int(prefs.get(pref_key, _SEARCH_RESULT_LIMIT_DEFAULT))
        except (TypeError, ValueError):
            raw = _SEARCH_RESULT_LIMIT_DEFAULT
    val = max(1, min(raw, _SEARCH_RESULT_LIMIT_MAX))
    if prefs.get(pref_key) != val:
        _save_prefs_file({pref_key: val})
    return val

# Matches plotting.MAX_SERIES — the nutrient-plot picker can't offer more
# lines than the fixed categorical color palette has colors for.
MAX_PLOT_NUTRIENTS = 8

# Day DCP isn't a NUTRIENT_MAP entry (it's a separately computed/stored
# column, not part of a meal's nutrient snapshot), so the Nutrient Plot
# picker treats it as a pseudo-nutrient with its own key.
_DCP_PLOT_KEY = "dcp"
_DCP_PLOT_LABEL = "Day DCP (g)"

# Daily glycemic load, same pseudo-nutrient treatment as Day DCP: it isn't a
# NUTRIENT_MAP entry either (it's derived per day from each food's annotated GI
# and the carbohydrate actually eaten), and it's unitless, so it never
# contributes a shared unit to the y-axis label. A day whose GI coverage is
# incomplete plots as a gap, not as a low value.
_GL_PLOT_KEY = "gl"
_GL_PLOT_LABEL = "Daily glycemic load"

# The "highlighted" nutrient (user-selectable, defaults to Day DCP if
# chosen) always draws in this fixed red and solid, so the one figure
# everything else is usually compared against stands out — regardless of
# which nutrient that is this time. In grayscale mode it's still the one
# solid line; everything else switches to a dash pattern instead of color.
_HIGHLIGHT_COLOR = "#e34948"


def _plot_label_for(key: str) -> str:
    if key == _DCP_PLOT_KEY:
        return _DCP_PLOT_LABEL
    if key == _GL_PLOT_KEY:
        return _GL_PLOT_LABEL
    from numa_app.services.meal_list_columns import label_for as _nutrient_label_for
    return _nutrient_label_for(key)


def _sort_search_results(results: list[dict], query: str, mode: str) -> list[dict]:
    """Order search results by match quality: how many query words a name
    contains (all > all-but-one > ...), with ties broken first by which
    specific words matched (earlier query words outrank later ones — see
    numa_app.services.search_ranking) and only then by source category
    (recipe/pantry/cache/external). "Recipes, Pantry, Cache, then Other" mode instead
    breaks match-quality ties by source category before the rest of the
    relevance tiebreakers — own data sorts ahead of external only among
    results that matched the query equally well, never displacing a
    stronger external match."""
    if mode == "grouped":
        def _grouped_key(r):
            rel = _search_ranking.relevance_key(r["name"], query, data_type=r.get("data_type", ""))
            # Match quality (how many query words matched, then which ones)
            # always outranks source category — "own data first" only breaks
            # ties among results matching the query equally well, so a
            # weaker match from your own pantry/cache can never bury a
            # stronger match from an external source.
            return (rel[0], rel[1], _SEARCH_CATEGORY_RANK.get(r["source"], 9), rel)

        return sorted(results, key=_grouped_key)
    return sorted(
        results,
        key=lambda r: _search_ranking.relevance_key(r["name"], query, r["source"], r.get("data_type", "")),
    )


# Raw online-source rows from recent searches, so the same search repeated
# within a few minutes (the page reloading after "Add to meal", Back, a
# re-sort) doesn't wait on USDA/OFF/CNF again. Keyed by everything that
# changes what the sources return; only a search where every source
# answered is kept, so a momentary outage isn't remembered.
_LIVE_SEARCH_TTL_S = 600
_LIVE_SEARCH_CACHE_MAX = 50
_live_search_cache: dict[tuple, tuple[float, list[dict]]] = {}
_live_search_lock = threading.Lock()


def _live_source_rows(api_query: str, sources: list[str], limit: int) -> list[dict]:
    """The selected _LIVE_SOURCES' raw rows, in _LIVE_SOURCES order. The
    sources are asked all at once, so the wait is the slowest one rather
    than all of them added up; a source that fails contributes nothing."""
    selected = [(key, fn) for key, _name, fn in _LIVE_SOURCES if key in sources]
    if not selected:
        return []
    cache_key = (api_query.strip().lower(), tuple(key for key, _fn in selected), limit,
                 _usda.get_search_boost_page_size() if "usda" in sources else None)
    now = time.monotonic()
    with _live_search_lock:
        hit = _live_search_cache.get(cache_key)
        if hit and now - hit[0] < _LIVE_SEARCH_TTL_S:
            return list(hit[1])

    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        # Each runs in this request's context, so _note_offline() reaches it.
        futures = [(key, pool.submit(contextvars.copy_context().run, fn, api_query, limit))
                   for key, fn in selected]
    raw_api: list[dict] = []
    all_answered = True
    for key, fut in futures:
        try:
            rows = fut.result()
        except Exception as exc:
            all_answered = False
            _note_failed_source(key, exc)
            continue
        raw_api.extend(_drop_repeated_names(rows, raw_api) if key == "off" else rows)

    if all_answered:
        with _live_search_lock:
            for k in [k for k, (t, _rows) in _live_search_cache.items() if now - t >= _LIVE_SEARCH_TTL_S]:
                del _live_search_cache[k]
            if len(_live_search_cache) >= _LIVE_SEARCH_CACHE_MAX:
                del _live_search_cache[min(_live_search_cache, key=lambda k: _live_search_cache[k][0])]
            _live_search_cache[cache_key] = (now, list(raw_api))
    return raw_api


def _external_food_search_results(api_query: str, exclude_ids: set[int], q: str, sort: str,
                                   sources: list[str] | None = None,
                                   limit: int = _SEARCH_RESULT_LIMIT_DEFAULT) -> list[dict]:
    """Live-source search: the selected _LIVE_SOURCES, asked all at once and
    remembered for a few minutes (see _live_source_rows; `sources` defaults
    to "all of them", for callers that don't filter by source at all) —
    skipping whichever are unchecked in the current Source filter. Callers on the web should run this out-of-band
    from the initial page render (see /meal/{meal_id}/search-api-results) so
    cached results aren't stuck waiting behind slow external APIs."""
    if sources is None:
        sources = [key for key, _name, _fn in _LIVE_SOURCES]
    raw_api = _live_source_rows(api_query, sources, limit)

    candidate_ids = [f["fdcId"] for f in raw_api if isinstance(f.get("fdcId"), int)]
    with _db.get_db() as conn:
        annotations = _db.annotations_for_fdcids(conn, candidate_ids)
        cached_nutrients: dict[int, str | None] = {}
        for fid in candidate_ids:
            row = _db.get_cached_food(conn, fid)
            if row:
                cached_nutrients[fid] = row["nutrients_json"]

    def _aa_status(fdc_id: int, data_type: str, source: str) -> str:
        nuts_json = cached_nutrients.get(fdc_id)
        if nuts_json:
            return _usda.aa_indicator(json.loads(nuts_json))
        local = _usda_local.get_food_detail_by_id(fdc_id) if source == "usda" else None
        if local:   # SR Legacy / Foundation: the real values are on hand
            return _usda.aa_indicator(local["nutrients"])
        # Foundation/SR Legacy USDA entries reliably carry amino acid data
        # even before the first real fetch, so that guess is safe. OFF
        # (rarely has AA data) and CNF (has it for only a subset of foods —
        # no reliable "always has it" data_type to key off of) can't be
        # guessed with any confidence, so both show unconfirmed until fetched.
        if source == "usda" and data_type in ("Foundation", "SR Legacy"):
            return "~✓"
        return "✗"

    def _ann_gi(fdc_id: int) -> str:
        ann = annotations.get(fdc_id)
        if ann and ann["gi_estimate"] is not None:
            return str(int(round(ann["gi_estimate"])))
        return ""

    def _ann_gi_source(fdc_id: int) -> str:
        """Where a GI estimate came from, for the GI cell's tooltip — a rounded
        number in a narrow column says nothing about how trustworthy it is."""
        ann = annotations.get(fdc_id)
        if ann and ann["gi_estimate"] is not None and "gi_source" in ann.keys():
            return ann["gi_source"] or ""
        return ""

    def _ann_diaas(fdc_id: int) -> str:
        ann = annotations.get(fdc_id)
        if ann and ann["diaas_estimate"] is not None:
            return f"{ann['diaas_estimate']:.2f}"
        return ""

    results = []
    for food in raw_api:
        fid = food.get("fdcId")
        if not fid or fid in exclude_ids:
            continue
        exclude_ids.add(fid)
        if food.get("_from_off"):
            source, dtype = "off", "Open Food Facts"
        elif food.get("_from_cnf"):
            source, dtype = "cnf", "Canadian Nutrient File"
        else:
            source, dtype = "usda", food.get("dataType", "")
        results.append({
            "fdc_id":    fid,
            "name":      food.get("description", ""),
            "data_type": dtype,
            "brand":     food.get("brandOwner") or food.get("brandName") or "",
            "source":    source,
            "off_code":  food.get("_off_code", "") if source == "off" else "",
            "portions":  [],
            "aa":        _aa_status(fid, dtype, source),
            "gi":        _ann_gi(fid),
            "gi_source": _ann_gi_source(fid),
            "diaas":     _ann_diaas(fid),
        })
    return _sort_search_results(results, q, sort)


def _pantry_fdc_ids(conn) -> set[int]:
    return {r["fdc_id"] for r in _db.pantry_list(conn) if r["fdc_id"]}


def _pantry_id_by_fdc(conn) -> dict[int, int]:
    return {r["fdc_id"]: r["id"] for r in _db.pantry_list(conn) if r["fdc_id"]}


def _current_diet_pref() -> str:
    """Return the saved dietary preference, validated, defaulting to 'all'."""
    pref = _load_prefs_file().get("diet_pref", "all")
    return pref if pref in _VALID_DIET_PREFS else "all"


def _should_show_update_notice(tag: str) -> bool:
    """Whether the "update available" banner should be shown on this page
    load — True on every load for a given release, so it can't silently
    disappear before you've acted on it, unless you've explicitly dismissed
    that exact release via the banner's "Don't show this again for this
    version" checkbox. A release newer than the one you dismissed always
    gets through — dismissing one release never hides a later one."""
    return _load_prefs_file().get("update_notice_dismissed_tag") != tag

@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Apply schema/migrations on web server startup, since the web app owns
    # the database and nothing else initializes it first.
    _db.init_db()
    with _db.get_db() as conn:
        from numa_app.services import demo_data as _demo_data
        if not _demo_data.seed_if_fresh_install(conn).get("skipped"):
            _mark_starter_problems_seen(conn)
        _data_quality.convert_keeps(conn)
        _day_profile.backfill_missing_day_profiles(conn)
        # Foods with two pantry entries (made by merging duplicate foods, or
        # by adding a food again, before either stopped doing so); self-
        # limiting, since nothing makes them any more.
        _db.pantry_merge_duplicates(conn)
        # Pantry/recipe/meal lines still showing a name their food no longer
        # has (db.sync_food_name_copies); self-limiting, since a repaired
        # copy no longer differs on later starts.
        for _fid in _db.sync_food_name_copies(conn):
            _recipe_dcp.cascade_food_change(_fid, conn)
        missing_snapshot_meals = _db.meals_missing_nutrient_snapshot(conn)
    # One-time backfill: meals whose bcp_g/calories predate the per-meal
    # nutrient snapshot (added for the Meals & Log / Daily Summary extra
    # columns feature) never got one written, so those columns show blank
    # for every day except ones recomputed since. Self-limiting — meals
    # already backfilled are excluded by the query above on future starts.
    for _meal in missing_snapshot_meals:
        _compute_and_store_meal_bcp(_meal["id"])
    with _db.get_db() as conn:
        missing_pct_dates = _db.dates_missing_day_pct_goal(conn)
    # Same idea for day_pct_goal: dates computed before it counted meals not
    # marked complete never got a value stored, so "% goal" shows blank on
    # the Daily Summary Recent Days table even though Day DCP now has one.
    for _meal_date in missing_pct_dates:
        _refresh_day_pct_goal(_meal_date)
    # Repair pass: give every recipe still showing NC one recompute attempt.
    # A recipe whose ingredient gained amino acid data through a path that
    # didn't cascade (bulk imports, older versions) would otherwise sit at
    # NC in the recipes list while its own /recipe/<id> page computes and
    # displays a real DCP. Genuinely-uncomputable recipes just stay NC, and
    # the cost is bounded by how many recipes are NC, not by the whole list.
    with _db.get_db() as conn:
        _stale_dcp_recipes = [r["id"] for r in _db.recipes_missing_dcp(conn)]
    for _rid in _stale_dcp_recipes:
        with _db.get_db() as conn:
            try:
                _recipe_dcp.recompute_recipe_dcp(_rid, conn)
            except Exception as _exc:
                _db.log_recompute_error(conn, "recipe", _rid,
                                        f"Startup DCP repair failed: {_exc}")
    yield

app = FastAPI(title="NuMa", lifespan=_lifespan)


# ── Online sources that couldn't be reached ────────────────────────────────
# A search's online sources (USDA's branded foods, Open Food Facts, the
# Canadian Nutrient File) need the internet; with no connection each simply
# fails. _note_offline() records which, for this request only (a fresh list
# per request, set by the middleware below; the list object is shared with
# the thread the endpoint runs in, so its appends are seen here). A page
# drawn after the search shows them in base.html (offline_sources()); a
# fragment fetched afterward carries them in the X-Numa-Offline header,
# which base.html's fetch wrapper turns into the same message.
_offline_failures: contextvars.ContextVar[list | None] = contextvars.ContextVar("offline_failures", default=None)


# Recorded in place of a source name when USDA's search failed because the
# shared demonstration key reached its limit: the one time a personal key
# helps, so the page suggests one (base.html #usda-key-banner) instead of
# blaming the internet connection.
_USDA_KEY_ADVICE = "usda-key"


def _note_failed_source(key: str, exc: BaseException) -> None:
    """Record why one live source failed: the demo-key limit, or unreachable."""
    if key == "usda" and _usda.demo_limit_hit(exc):
        _note_offline(_USDA_KEY_ADVICE)
    else:
        _note_offline(_OFFLINE_NAMES.get(key, key))


def _usda_key_advice() -> bool:
    return _USDA_KEY_ADVICE in (_offline_failures.get() or [])


def _note_offline(name: str) -> None:
    failures = _offline_failures.get()
    if failures is not None and name not in failures:
        failures.append(name)


def _offline_sources() -> list[str]:
    return [n for n in (_offline_failures.get() or []) if n != _USDA_KEY_ADVICE]



@app.middleware("http")
async def _offline_middleware(request: Request, call_next):
    failures: list[str] = []
    token = _offline_failures.set(failures)
    try:
        response = await call_next(request)
    finally:
        _offline_failures.reset(token)
    names = [n for n in failures if n != _USDA_KEY_ADVICE]
    if names:
        response.headers["X-Numa-Offline"] = quote(" | ".join(names))
    if _USDA_KEY_ADVICE in failures:
        response.headers["X-Numa-Usda-Key"] = "1"
    return response


@app.middleware("http")
async def _stale_meals_middleware(request: Request, call_next):
    """Before serving any page, recompute meals flagged stale by a food or
    recipe change (see _refresh_stale_meals), so Meals & Log, Daily Summary,
    trends and plots never show a stored DCP/nutrient snapshot computed from
    data that has since been edited."""
    if request.method == "GET" and not request.url.path.startswith("/static"):
        _refresh_stale_meals()
    return await call_next(request)


# ── Restart-needed detection ──────────────────────────────────────────────
# Running from the source folder, NuMa reads its page templates fresh from
# disk but keeps the Python code it started with. After the code is updated
# underneath a running server, new templates meet old code and pages can
# crash with a bare "Internal Server Error" (2026-10-09: the owner hit exactly
# this). So: compare the VERSION this process started with against
# version.py on disk, show a banner on every page when they differ, and turn
# a crash in that state into a plain "please restart" page. A packaged
# install checks its program file instead (see _STARTED_EXE below).
_VERSION_FILE = Path(sys.modules["version"].__file__)  # the file this process loaded VERSION from
_VERSION_RE = re.compile(r'^VERSION\s*=\s*"([^"]+)"', re.MULTILINE)
_disk_version_cache: tuple[float, str | None] | None = None


def _disk_version() -> str | None:
    """VERSION as written in version.py now; None if unreadable. Re-read only
    when the file's modification time changes."""
    global _disk_version_cache
    try:
        mtime = _VERSION_FILE.stat().st_mtime
    except OSError:
        return None
    if _disk_version_cache and _disk_version_cache[0] == mtime:
        return _disk_version_cache[1]
    try:
        m = _VERSION_RE.search(_VERSION_FILE.read_text(encoding="utf-8"))
    except OSError:
        m = None
    _disk_version_cache = (mtime, m.group(1) if m else None)
    return _disk_version_cache[1]


def _exe_identity() -> tuple[int, int, int] | None:
    """The running program file's inode, size and change time, or None."""
    try:
        st = os.stat(sys.executable)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


# A packaged install has no version.py to compare, but Update Now
# (self_update.perform_update) swaps a new program file in with os.replace
# while the old one keeps running — and keeps running old code against a
# database the new version may already have changed (2026-11-10: the owner's
# old install, still running after Update Now, failed on Analysis pages
# reading a column the new version had dropped). So remember the program
# file's identity at start and treat any change to it as "restart needed".
_STARTED_EXE = _exe_identity() if getattr(sys, "frozen", False) else None


def _restart_needed() -> bool:
    """True when the program on disk is newer than the one running: for a
    packaged install, the program file has been replaced since start; from
    source, version.py's VERSION differs from the running one."""
    if getattr(sys, "frozen", False):
        now = _exe_identity()
        return _STARTED_EXE is not None and now is not None and now != _STARTED_EXE
    on_disk = _disk_version()
    return bool(on_disk) and on_disk != VERSION


def _can_restart_in_place() -> bool:
    """Whether the Restart NuMa now button can work: NuMa was started by
    web/launcher.py (which can be run again with --no-browser), not in
    uvicorn's --reload mode and not as a packaged program."""
    if getattr(sys, "frozen", False) or "--reload" in sys.argv:
        return False
    return Path(sys.argv[0] if sys.argv else "").name == "launcher.py"


RESTART_LOG_NAME = "numa-restart.log"


def _restart_log_path() -> Path:
    """Where a restarted NuMa's own output goes (tests redirect this)."""
    return _platform_utils.get_data_dir() / RESTART_LOG_NAME


def _open_restart_log():
    """The restart log, opened for appending with a heading for this restart;
    the log is kept small (over 1 MB it starts afresh, the old one kept as
    .1). None if it can't be opened: the restart goes ahead without it."""
    path = _restart_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            os.replace(path, path.with_name(path.name + ".1"))
        log = open(path, "a", encoding="utf-8")
        log.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S}  restart from {VERSION}"
                  f" (pid {os.getpid()}) to {_disk_version() or '?'} ===\n")
        log.flush()
        return log
    except OSError:
        return None


def _schedule_restart() -> None:
    """Start a fresh launcher (no new browser tab) a moment after this
    response has gone out. The new launcher finds the port taken and stops
    this process itself (launcher.py's "already in use" path, told by
    --replace not to ask); exiting here too, a few seconds later, covers the
    case where it can't.

    The new launcher is cut loose from this process: a session of its own,
    no terminal input, output to the restart log in the data folder. It used
    to share this process's session and inherit its terminal input: a hang-up
    sent to that session could stop it, and with a terminal it stopped to ask
    "Kill the existing process?" where no one could see. Three times NuMa
    never came back after a restart (2026-11-22, -27, -28), with nothing left
    to say why: its output went wherever this process's did, and was lost.
    Now it survives for reading afterwards."""
    import subprocess
    import threading
    import time as _time

    args = [a for a in sys.argv[1:] if a not in ("--no-browser", "--replace")]
    cmd = [sys.executable, str(Path(sys.argv[0]).resolve()), *args, "--no-browser", "--replace"]

    def _go():
        _time.sleep(0.7)
        log = _open_restart_log()
        out = log if log is not None else subprocess.DEVNULL
        try:
            subprocess.Popen(cmd, cwd=str(_PROJECT_ROOT), start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        finally:
            if log is not None:
                log.close()
        _time.sleep(8)
        os._exit(0)

    threading.Thread(target=_go, daemon=True).start()


def _restart_button(next_url: str = "/") -> str:
    """The banner's / restart page's button, or "" where it can't work."""
    if not _can_restart_in_place():
        return ""
    from markupsafe import escape
    return (f'<form method="post" action="/restart-now" style="display:inline">'
            f'<input type="hidden" name="next" value="{escape(next_url)}">'
            f'<button type="submit" class="btn btn-sm btn-warning ms-2" '
            f'style="font-weight:bold">Restart NuMa now</button></form>')


_RESTART_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>NutriMagnus — restart needed</title>
<style>body{{font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem;line-height:1.5}}
.box{{border:2px solid #ca8a04;background:#fef9c3;color:#422006;padding:1rem 1.25rem;border-radius:.5rem}}</style>
</head><body><div class="box"><h2 style="margin-top:0">NuMa has been updated — please restart it</h2>
<p>The program was updated while it was running (now {disk}, running {running}), and this page needs the
new version. Nothing you entered is lost.</p>
<p>{button}</p>
<p><strong>To restart by hand:</strong> quit NuMa completely — close its window or stop it in the terminal — then
start it again the way you usually do. Then reload this page.</p></div></body></html>"""

_RESTARTING_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>NutriMagnus — restarting</title>
<style>body{{font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem;line-height:1.5}}</style>
</head><body><h2>Restarting NuMa…</h2>
<p id="msg">This takes a few seconds. The page reloads by itself when the new version is ready.</p>
<script>
(function () {{
  var old = {old}, next = {next}, tries = 0;
  function check() {{
    tries++;
    fetch("/restart-status", {{cache: "no-store"}}).then(function (r) {{ return r.json(); }})
      .then(function (d) {{
        if (d.version && d.version !== old) {{ location.replace(next); }} else {{ setTimeout(check, 1000); }}
      }})
      .catch(function () {{ setTimeout(check, 1000); }});
    if (tries === 40) {{
      document.getElementById("msg").textContent =
        "NuMa hasn't come back yet. Start it again the way you usually do, then reload this page.";
    }}
  }}
  setTimeout(check, 1500);
}})();
</script></body></html>"""


@app.post("/restart-now", response_class=HTMLResponse)
def restart_now(next: str = Form("/")):
    """The banner's Restart NuMa now button: answer with a page that waits
    for the new version, then restart behind it."""
    import json as _json
    if not _can_restart_in_place():
        return RedirectResponse("/", status_code=303)
    dest = next if next.startswith("/") and not next.startswith("//") else "/"
    _schedule_restart()
    return HTMLResponse(_RESTARTING_PAGE.format(old=_json.dumps(VERSION), next=_json.dumps(dest)))


def _window_path() -> str:
    """The path NuMa's app window was opened at (launcher._window_path)."""
    return "/nutrimagnus" if getattr(sys, "frozen", False) else "/nutrimagnus-source"


def _stop_numa(close_window: bool = False) -> None:
    """Stop NuMa a moment from now, so the current answer still goes out.
    Started by launcher.py, the server stops cleanly (app.state.server); a
    hard exit follows a few seconds later in case something holds it up. In
    --reload (dev) mode this process is uvicorn's worker, and the reloader
    parent would carry on without it, so that is stopped too."""
    import signal

    def _go():
        time.sleep(0.5)
        if close_window:
            _browser_quit.close_app_window(_window_path())
        server = getattr(app.state, "server", None)
        if server is not None:
            server.should_exit = True
            time.sleep(5)
        elif "--reload" in sys.argv:
            try:
                os.kill(os.getppid(), signal.SIGTERM)
            except OSError:
                pass
        os._exit(0)

    threading.Thread(target=_go, daemon=True).start()


@app.post("/quit")
def quit_numa():
    """Ctrl+Q (base.html): close NuMa's window and stop NuMa."""
    _stop_numa(close_window=True)
    return JSONResponse({"stopping": True})


_firefox_watch = _browser_quit.FirefoxWatch(on_quit=_stop_numa)


def start_browser_watch() -> None:
    """Stop NuMa when Firefox quits (Firefox keeps Ctrl+Q for itself). Called
    by launcher.py, never under tests."""
    _firefox_watch.start()


@app.middleware("http")
async def _browser_watch_middleware(request: Request, call_next):
    """Note which browser the latest NuMa page was shown in, for FirefoxWatch."""
    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        _firefox_watch.page_seen(request.headers.get("user-agent", ""))
    return await call_next(request)


@app.get("/restart-status")
def restart_status():
    """Which version is answering — the restarting page polls this."""
    return JSONResponse({"version": VERSION})


# Every unhandled error, with its traceback, also goes to numa-errors.log in
# the data folder. A packaged install shows no terminal, so without this an
# "Internal Server Error" left nothing behind to say what failed (2026-11-10).
# Kept small: rotated at 1 MB, with one older file.
ERROR_LOG_NAME = "numa-errors.log"
_error_logger: "logging.Logger | None" = None


def _error_log_path() -> Path:
    """Where the error log goes (tests redirect this, tests/conftest.py)."""
    return _platform_utils.get_data_dir() / ERROR_LOG_NAME


def _get_error_logger():
    global _error_logger
    import logging
    from logging.handlers import RotatingFileHandler
    path = _error_log_path()
    if _error_logger is not None and getattr(_error_logger, "_numa_path", None) == path:
        return _error_logger
    log = logging.getLogger("numa.errors")
    log.propagate = False
    log.setLevel(logging.ERROR)
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s"))
    log.addHandler(handler)
    log._numa_path = path
    _error_logger = log
    return log


def _log_error(request: Request) -> None:
    """Write the error being handled, with its traceback, to the error log;
    never let the logging itself fail the request further."""
    try:
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        _get_error_logger().exception("%s %s  (NuMa %s%s)", request.method, path, VERSION,
                                      ", restart needed" if _restart_needed() else "")
    except Exception:
        pass


@app.middleware("http")
async def _restart_needed_middleware(request: Request, call_next):
    """Turn a crash into a plain "please restart" page when the code on disk
    has changed since this process started — otherwise let errors through.
    Either way the error is written to the error log (_log_error)."""
    try:
        return await call_next(request)
    except Exception:
        _log_error(request)
        if _restart_needed():
            from markupsafe import escape
            path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return HTMLResponse(_RESTART_PAGE.format(disk=escape(_disk_version() or "a newer version"),
                                                     running=escape(VERSION),
                                                     button=_restart_button(path)), status_code=503)
        raise


app.mount("/static", StaticFiles(directory=_WEB_DIR / "static"), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """NuMa's icon, which a browser shows on the tab and, for NuMa opened
    as its own window, on the window and its taskbar button (on Windows the
    taskbar icon comes from this)."""
    return Response((_WEB_DIR / "static" / "icon-256.png").read_bytes(), media_type="image/png")


# The address launcher.py opens NuMa's own window at (see its
# _app_window_path()). Chromium names such a window after the address's
# host and path, so a path of NuMa's own gives the window a name the
# desktop can match to NuMa's menu entry and icon (release and source
# apart). Both just lead to the Home page, with ?numa_window=1 so base.html
# can name the window (window.name, which lasts across its navigations but
# isn't copied to tabs opened from it) — that is how the page tells NuMa's
# own window from an ordinary browser tab (the new-tab notice).
@app.get("/nutrimagnus", include_in_schema=False)
@app.get("/nutrimagnus-source", include_in_schema=False)
def app_window_start():
    return RedirectResponse("/?numa_window=1", status_code=302)


def _new_tab_notice_on() -> bool:
    """Whether NuMa's own window explains, before it happens, that a
    Ctrl/Shift/middle-clicked NuMa link opens in a browser tab outside it
    (base.html; Settings -> 13 and the notice's own checkbox)."""
    return _load_prefs_file().get("new_tab_notice", True) is not False


@app.post("/prefs/new-tab-notice", include_in_schema=False)
def new_tab_notice_post(on: str = Form("0")):
    """The new-tab notice's "Don't show this again" box (base.html)."""
    _save_prefs_file({"new_tab_notice": on == "1"})
    return Response(status_code=204)
templates = Jinja2Templates(directory=_WEB_DIR / "templates")
templates.env.globals["offline_sources"] = _offline_sources   # see _note_offline()
templates.env.globals["usda_key_advice"] = _usda_key_advice

# Custom Jinja2 filters
templates.env.filters["ftin_ft"]  = lambda cm: _profile.cm_to_ftin(cm)[0]
templates.env.filters["ftin_in"]  = lambda cm: round(_profile.cm_to_ftin(cm)[1], 1)
templates.env.filters["fromjson"] = json.loads
# A saved GI's source says it was measured in people with impaired glucose
# tolerance or diabetes (glycemic_load.gi_measured_impaired()).
templates.env.filters["gi_impaired"] = lambda src: _gi_measured_impaired(src)


def _user_glucose_tolerance() -> str:
    """The active profile's glucose tolerance ("normal", "impaired" or "" —
    Settings -> 1), which tailors the notes on impaired-tolerance GI values."""
    p = _profile.load_profile()
    return p.glucose_tolerance if p else ""


templates.env.globals["user_glucose_tolerance"] = _user_glucose_tolerance


def _small_amount(value, places: int = 1) -> str:
    """Round to `places` decimals, but give a small non-zero value up to two
    more so it never shows as a bare 0 — a "0.0 g" row that still has a
    share of the total reads as an error to anyone not thinking about
    rounding. Anything too small even for that shows as "<0.001"."""
    if value is None:
        return ""
    for p in range(places, places + 3):
        text = f"{value:.{p}f}"
        if value == 0 or float(text) != 0:
            return text
    return "<" + f"{10 ** -(places + 2):.{places + 2}f}"


templates.env.filters["small_amount"] = _small_amount

def _manual_link(anchor: str, text: str = "Learn more") -> str:
    """Render an inline link to a user-manual section (opens in the same window,
    inside NuMa's menu frame — see the /manual route)."""
    from markupsafe import Markup, escape
    return Markup(
        f'<a class="manual-link" href="/manual#{escape(anchor)}">{escape(text)} &rarr;</a>'
    )

templates.env.globals["manual_link"] = _manual_link


@_jinja2.pass_context
def _page_id(ctx) -> str:
    """The page's ID for the footer: its template file and its address,
    e.g. "food_fill_from.html · /food/-2157076434/fill-from?q=mayo" — so a
    page with no clear title can be named exactly when asking about it
    (2026-12-01). Called from base.html, it still names the page's own
    template (the one that extends base.html), not base.html."""
    req = ctx.get("request")
    where = ""
    if req is not None:
        where = req.url.path + (f"?{req.url.query}" if req.url.query else "")
    return " · ".join(x for x in (ctx.name, where, f"NuMa {VERSION}") if x)


templates.env.globals["page_id"] = _page_id

# Where the footer's problem report tells users to send it (as the
# manual's "Getting more help" does).
SUPPORT_EMAIL = "tomcloydmsma@gmail.com"
SUPPORT_TEXT = "435-272-3332"
templates.env.globals["support_email"] = SUPPORT_EMAIL
templates.env.globals["support_text"] = SUPPORT_TEXT

def _problem_reports_dir() -> Path:
    """Where every problem report is also saved, with its foods' share file
    (tests redirect this, tests/conftest.py) — so a report can be read from
    disk ("see the latest problem report") with nothing pasted or emailed."""
    return _platform_utils.get_data_dir() / "problem-reports"


def _save_problem_report(report: str, food_ids: list[int], recipe_ids: list[int]) -> Path | None:
    """Write the report, and the share file of its foods and recipes beside
    it, as problem-reports/<stamp>.txt / <stamp>-foods.csv; keeps the newest
    20 reports. Returns the report's path, or None if it couldn't be saved
    (the report is still shown and copied)."""
    try:
        folder = _problem_reports_dir()
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        path = folder / f"{stamp}.txt"
        path.write_text(report + "\n", encoding="utf-8")
        if food_ids or recipe_ids:
            with _db.get_db() as conn:
                text, _counts = _share_bundle.build_bundle(conn, food_ids, recipe_ids)
            (folder / f"{stamp}-foods.csv").write_text(text, encoding="utf-8")
        for old in sorted(folder.glob("*.txt"))[:-20]:
            old.unlink(missing_ok=True)
            (folder / f"{old.stem}-foods.csv").unlink(missing_ok=True)
        return path
    except OSError:
        return None


# Settings left out of a problem report: long internal bookkeeping lists.
_REPORT_SKIP_PREFS = {"data_check_seen", "data_check_new"}


@app.post("/problem-report")
async def problem_report(request: Request):
    """The footer's "Create and copy a problem report" (2026-12-01): the
    page's ID, NuMa's version, the system, the settings that change what
    pages show (prefs.json, no profile or other personal data), and every
    food and recipe the page shows (base.html collects their IDs from the
    code beside each name). Plain text, for pasting into an email."""
    import platform
    form = await request.form()

    def _ids(name: str) -> list[int]:
        return list(dict.fromkeys(int(v) for v in form.getlist(name) if str(v).lstrip("-").isdigit()))

    food_ids, recipe_ids = _ids("food"), _ids("recipe")
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = ["NuMa problem report", f"Created: {now}",
             f"NuMa: {VERSION} (release {RELEASE_VERSION})",
             f"System: {platform.system()} {platform.release()}, Python {platform.python_version()}",
             f"Page: {form.get('page_id') or '(unknown)'}", ""]
    from numa_app.services.food_ids import classify_food_id
    with _db.get_db() as conn:
        lines.append(f"Foods on the page ({len(food_ids)}):" if food_ids else "Foods on the page: none")
        for fid in food_ids:
            code = (classify_food_id(fid) or ("?",))[0]
            row = _db.get_cached_food(conn, fid)
            if row is None:
                lines.append(f"  {code}  id {fid}  (not in the food cache)")
                continue
            extra = [row["data_type"] or "", "user-edited" if row["user_edited"] else "",
                     "archived" if row["archived"] else ""]
            lines.append(f"  {code}  id {fid}  {row['name']}  — " + ", ".join(x for x in extra if x))
        recipes = {r["id"]: r["name"] for r in _db.recipe_list(conn, include_archived=True)} if recipe_ids else {}
    lines.append(f"Recipes on the page ({len(recipe_ids)}):" if recipe_ids else "Recipes on the page: none")
    for rid in recipe_ids:
        lines.append(f"  R{rid}  {recipes.get(rid, '(not found)')}")
    lines += ["", "Settings:"]
    for key, value in sorted(_load_prefs_file().items()):
        if key not in _REPORT_SKIP_PREFS:
            text = json.dumps(value, ensure_ascii=False)
            lines.append(f"  {key}: {text if len(text) <= 200 else text[:200] + '…'}")
    report = "\n".join(lines)
    saved = _save_problem_report(report, food_ids, recipe_ids)
    return {"report": report, "saved": str(saved) if saved else ""}
templates.env.globals["max_prompt_foods"] = _claude_fetch.MAX_PROMPT_FOODS
templates.env.globals["new_tab_notice_on"] = _new_tab_notice_on
templates.env.globals["contrib_source_anchor"] = _contrib_source_anchor

# The set of user-edited food ids, loaded at most once per request (each
# request runs in its own context, so this never leaks between requests).
_user_edited_ids: contextvars.ContextVar[set[int] | None] = contextvars.ContextVar(
    "_user_edited_ids", default=None)


def _food_type(food, empty: str = "") -> str:
    """A food's type for display: its origin ("SR Legacy", "Branded", ...)
    plus " · user-edited" when the user has changed its data (see
    db.foods.user_edited). Every page that shows a food's type uses this.
    `food` is whatever row the page has (dict, sqlite3.Row or object) with
    a data_type and, ideally, an fdc_id."""
    def _field(key):
        try:
            return food[key]
        except (KeyError, IndexError, TypeError):
            return getattr(food, key, None)

    label = _field("data_type") or empty
    try:
        fid = int(_field("fdc_id"))
    except (TypeError, ValueError):
        return label
    return f"{label} · user-edited" if _is_user_edited(fid) and label else label


def _is_user_edited(fdc_id: int | None) -> bool:
    """db.foods.user_edited for one food, via the once-per-request id set."""
    if fdc_id is None:
        return False
    ids = _user_edited_ids.get()
    if ids is None:
        with _db.get_db() as conn:
            ids = _db.user_edited_ids(conn)
        _user_edited_ids.set(ids)
    return fdc_id in ids

templates.env.globals["food_type"] = _food_type


def _is_curator() -> bool:
    """True when NuMa runs from a source checkout rather than the packaged
    program every ordinary user downloads. Starter-data curation tools (the
    "Mark / Unmark as starter food" button) exist only then: the starter set
    is the project owner's to curate, and only the owner runs from source
    (owner's decision, 2026-09-29). A function, not a constant, so tests
    can switch it."""
    return not getattr(sys, "frozen", False)

templates.env.globals["is_curator"] = lambda: _is_curator()
# Whether a recipe's serving description is a volume ("2/3 cup"), so the
# meal page's recipe Amount box can say volumes are accepted.
templates.env.globals["serving_volume_ml"] = _portion_volume_ml

_RELEASE_ANCHOR_RE = re.compile(r'<h4 id="(release-[^"]+-summary[^"]*)"')
_CHANGELOG_ANCHOR = "updates-log"
_release_anchor_cache: dict[str, tuple[float, str]] = {}

def _latest_release_anchor() -> str:
    """Anchor of the newest "Release <tag> summary" heading in the built manual.

    The home page's "see what changed" link points at what the running version
    actually shipped with — the most recent release summary — rather than the
    top of the log, which leads with the still-unreleased "Next release summary
    to this point". Falls back to the section heading if no release summary is
    found (a freshly pruned log, or a manual that failed to build).
    """
    try:
        path = _manual_update.get_active_manual(_MANUAL)["path"]
        mtime = path.stat().st_mtime
    except OSError:
        return _CHANGELOG_ANCHOR
    cached = _release_anchor_cache.get(str(path))
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        m = _RELEASE_ANCHOR_RE.search(path.read_text(encoding="utf-8"))
    except OSError:
        return _CHANGELOG_ANCHOR
    anchor = m.group(1) if m else _CHANGELOG_ANCHOR
    _release_anchor_cache[str(path)] = (mtime, anchor)
    return anchor
def _food_url(result: dict) -> str:
    """A search result's food-page link. An uncached Open Food Facts result
    carries its barcode, since that's the only way to fetch it (its code is
    a one-way hash of the barcode); every other source fetches by code."""
    off_code = result.get("off_code") or ""
    return f"/food/{result['fdc_id']}" + (f"?{urlencode({'off_code': off_code})}" if off_code else "")


templates.env.globals["is_local_source"] = _is_local_source
templates.env.globals["food_url"] = _food_url
# Network-backed sources, for base.html's "Online search in progress…" notice:
# a search form shows it on submit only if one of these is ticked.
templates.env.globals["live_source_keys"] = [key for key, _name, _fn in _LIVE_SOURCES]

# Beside a code, never part of it. A word, not a symbol: a ✎ at Code-column
# font size read as a smudge.
_EDITED_MARK = '<span class="code-edited">edited</span>'


def _code_display(fdc_id: int | None, recipe_id: int | None) -> tuple[str, str, bool] | None:
    """(code, hover title, edited) for a food/recipe, or None. edited = an
    outside-source food whose data the user has changed (foods.user_edited) —
    shown as a ✎ beside the code, so the code itself stays the same typed
    identifier whether or not the food was edited."""
    from numa_app.services.food_ids import classify_food_id, code_source_name
    classified = classify_food_id(fdc_id, recipe_id)
    if classified is None:
        return None
    code = classified[0]
    edited = recipe_id is None and _is_user_edited(fdc_id)
    title = code_source_name(code) + (", user-edited" if edited else "")
    return code, title, edited


def _food_id_tag(fdc_id: int | None, recipe_id: int | None = None) -> str:
    """Render the '(CODE)' annotation shown on its own line under a food/recipe
    name — the code's prefix already says the source, spelled out on hover;
    a ✎ follows the code on a user-edited food."""
    from markupsafe import Markup, escape
    shown = _code_display(fdc_id, recipe_id)
    if shown is None:
        return ""
    code, title, edited = shown
    mark = f" {_EDITED_MARK}" if edited else ""
    return Markup(f'<span class="food-id-tag" title="{escape(title)}"{_report_attr(fdc_id, recipe_id)}>'
                  f'({escape(code)}{mark})</span>')

templates.env.globals["food_id_tag"] = _food_id_tag


def _item_link(name: str, fdc_id: int | None = None, recipe_id: int | None = None) -> str:
    """A suggested food's or recipe's name, linked to its page — in NuMa's
    own window (Back returns to the analysis; a new tab from NuMa's app
    window would open in the system browser). A generic estimate from the
    built-in complement table has no page: plain name."""
    from markupsafe import Markup, escape
    if recipe_id:
        href = f"/recipe/{int(recipe_id)}"
    elif fdc_id:
        href = f"/food/{int(fdc_id)}"
    else:
        return escape(name)
    return Markup(f'<a href="{href}">{escape(name)}</a>')


templates.env.globals["item_link"] = _item_link
templates.env.globals["restart_needed"] = lambda: _restart_needed()


def _system_issue_count() -> int:
    """Unresolved System Issues (failed recalculations) the alert at the top
    of every page hasn't been dismissed for. 0 if the database can't be read:
    this runs on every page, so it must never be what breaks one."""
    try:
        with _db.get_db() as conn:
            return len(_db.list_unacked_recompute_errors(conn))
    except Exception:
        return 0


templates.env.globals["system_issue_count"] = _system_issue_count


def _nutrient_label_with_unit(key: str) -> str:
    """"Sugars (g)" for sugar_g; the key itself for one NuMa doesn't know."""
    label, unit = _usda.nutrient_label(key)
    return f"{label} ({unit})" if unit else label


templates.env.globals["nutrient_label"] = _nutrient_label_with_unit


def _supplement_unit(fdc_id) -> str | None:
    """"tablet" for a food marked as a supplement and stored per tablet
    (supplements.py), else None — so an add-food row can start at "1 tablet"."""
    try:
        with _db.get_db() as conn:
            row = conn.execute("SELECT is_supplement, serving_size, serving_unit FROM foods WHERE fdc_id = ?",
                               (int(fdc_id),)).fetchone()
    except Exception:
        return None
    if row is None or not row["is_supplement"]:
        return None
    return _supplements.unit_name(row["serving_size"], row["serving_unit"])


templates.env.globals["supplement_unit"] = _supplement_unit
templates.env.globals["running_version"] = VERSION
templates.env.globals["is_frozen"] = bool(getattr(sys, "frozen", False))
templates.env.globals["disk_version"] = lambda: _disk_version()
def _restart_button_markup(next_url: str = "/"):
    from markupsafe import Markup
    return Markup(_restart_button(next_url))


templates.env.globals["restart_button"] = _restart_button_markup

def _food_id_short(fdc_id: int | None, recipe_id: int | None = None) -> str:
    """The display code for a compact standalone Code column (e.g. Food
    Cache), without food_id_tag()'s parentheses — plus the ✎ on a
    user-edited food. For display only: inside an attribute or form value
    use food_code(), which never carries the mark."""
    from markupsafe import Markup, escape
    shown = _code_display(fdc_id, recipe_id)
    if shown is None:
        return ""
    code, title, edited = shown
    attr = _report_attr(fdc_id, recipe_id)
    if not edited:
        return Markup(f'<span{attr}>{escape(code)}</span>')
    return Markup(f'<span title="{escape(title)}"{attr}>{escape(code)} {_EDITED_MARK}</span>')


def _report_attr(fdc_id: int | None, recipe_id: int | None) -> str:
    """The data attribute that lets the footer's problem report find every
    food and recipe a page shows (base.html, /problem-report)."""
    # A template may pass an undefined value; that simply isn't reported.
    for attr, value in (("recipe", recipe_id), ("food", fdc_id)):
        try:
            return f' data-report-{attr}="{int(value)}"'
        except (TypeError, ValueError, _jinja2.UndefinedError):
            continue
    return ""


def _food_code(fdc_id: int | None, recipe_id: int | None = None) -> str:
    """The bare display code (U171477, R21 ...) — for form values and
    attributes, where food_id_short()'s ✎ markup doesn't belong."""
    classified = _classify_food_id(fdc_id, recipe_id)
    return classified[0] if classified else ""

templates.env.globals["food_id_short"] = _food_id_short
templates.env.globals["food_code"] = _food_code
from numa_app.services.food_ids import CODE_PREFIXES as _CODE_PREFIXES
templates.env.globals["code_prefixes"] = _CODE_PREFIXES
templates.env.globals["diet_labels"] = _DIET_LABELS
templates.env.globals["current_diet_pref"] = _current_diet_pref

# ---------------------------------------------------------------------------
# Nutrient display groups (ordered for presentation)
# ---------------------------------------------------------------------------

_NUTRIENT_GROUPS: list[tuple[str, list[str]]] = [
    # Each subtype row (_SUBTYPE_KEYS) directly follows its parent, so the
    # indent nests it under the right one: Fiber/Sugar under Carbohydrate,
    # the three fat types under Total Fat. With fat_g between carbs_g and
    # fiber_g, the indent read as "Fiber is part of fat".
    ("Macronutrients", [
        "calories", "protein_g", "carbs_g", "fiber_g", "sugar_g",
        "fat_g", "saturated_fat_g", "mono_fat_g", "poly_fat_g",
    ]),
    # The two split rows appear only on totals (meal/recipe/day), which are
    # the only nutrients carrying them — see _nutrient_sections().
    ("Water", [_water.WATER_KEY, _water.DRINKS_KEY, _water.FOOD_KEY]),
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
]

# Nutrients that are subsets of another row in the same table (Fiber/Sugar of
# Carbohydrates, the three fat types of Fat) rather than independent totals —
# rendered indented under their parent via the "subtype-row" CSS class.
_SUBTYPE_KEYS: set[str] = {
    "fiber_g", "sugar_g", "saturated_fat_g", "mono_fat_g", "poly_fat_g",
    _water.DRINKS_KEY, _water.FOOD_KEY,
}

# Nutrients offered for Profile Optimal / max-limit configuration in Settings.
_NUTRIENT_TARGET_GROUPS: list[tuple[str, list[str]]] = [
    ("Macronutrients", ["calories", "protein_g", "carbs_g", "fiber_g", "sodium_mg", "water_g", _water.DRINKS_KEY,
                         "omega3_ala_mg", "omega3_epa_mg", "omega3_dha_mg", "omega6_la_mg"]),
    ("Minerals", ["calcium_mg", "iron_mg", "magnesium_mg", "phosphorus_mg",
                  "potassium_mg", "zinc_mg", "iodine_mcg", "selenium_mcg"]),
    ("Vitamins", ["vitamin_a_mcg", "vitamin_c_mg", "vitamin_d_mcg", "vitamin_e_mg",
                  "vitamin_k_mcg", "thiamin_mg", "riboflavin_mg", "niacin_mg",
                  "b6_mg", "folate_mcg", "b12_mcg", "choline_mg"]),
    ("Phytonutrients", ["beta_carotene_mcg", "alpha_carotene_mcg", "lycopene_mcg",
                        "lutein_zeaxanthin_mcg", "beta_sitosterol_mg", "isoflavones_mg"]),
    ("Amino Acids", ["aa_tryptophan_g", "aa_threonine_g", "aa_isoleucine_g", "aa_leucine_g",
                     "aa_lysine_g", "aa_methionine_g", "aa_cystine_g", "aa_phenylalanine_g",
                     "aa_tyrosine_g", "aa_valine_g", "aa_histidine_g"]),
]


def _rda_css(pct: float, rda_type: str) -> str:
    return "rda-" + rda_status(pct, rda_type)


def _water_capped(max_limits: dict | None) -> bool:
    """True when a fluid limit is set on total water or on drinks — a
    clinician's cap (heart failure, kidney disease). Water's goals then stop
    nudging for more: no color on its goal percentages, no 65+ drinks warning."""
    return bool(max_limits) and bool(max_limits.get(_water.WATER_KEY) or max_limits.get(_water.DRINKS_KEY))


_RDA_TYPE_ABBR = {"minimum": "min", "limit": "max", "target": "target", "goal": "goal"}
_RDA_TYPE_TITLE = {
    "minimum": "Minimum — aim to meet or exceed this amount",
    "goal": "Goal — aim to reach this amount; going past it gains nothing, so it is never shown as a success",
    "limit": "Maximum — stay at or under this amount",
    "target": "Target — aim close to this amount, not just above or below it",
}


def _rda_type_abbr(rda_type: str | None) -> str:
    return _RDA_TYPE_ABBR.get(rda_type, "")


def _rda_type_title(rda_type: str | None) -> str:
    return _RDA_TYPE_TITLE.get(rda_type, "")


templates.env.globals["rda_type_abbr"] = _rda_type_abbr
templates.env.globals["rda_type_title"] = _rda_type_title

# GL band classification — "serving" for a food/meal/recipe portion, "day" for a
# whole-day total. Every GL display goes through these so the two scales can
# never drift apart again (they had, until 2026-09-27).
templates.env.globals["gl_band"] = gl_band
templates.env.globals["gl_band_caveat"] = gl_band_caveat


def _static_url(path: str) -> str:
    """/static/<path>?v=<mtime> — the mtime query string makes browsers fetch
    a static file afresh whenever it changes, instead of serving a stale cached
    copy on an ordinary refresh (hit 2026-10-02 with a style.css edit)."""
    try:
        mtime = int((_WEB_DIR / "static" / path).stat().st_mtime)
    except OSError:
        return f"/static/{path}"
    return f"/static/{path}?v={mtime}"


templates.env.globals["static_url"] = _static_url


def _display_amount(val: float) -> float:
    """A nutrient amount rounded for a table without turning a small real
    value into a false 0: whole numbers from 10 up, one decimal from 0.1,
    then enough places to show it (0.04, 0.003)."""
    if val >= 10:
        return round(val)
    if val >= 0.1 or val == 0:
        return round(val, 1)
    for places in (2, 3, 4):
        if round(val, places):
            return round(val, places)
    return round(val, 4)


def _nutrient_sections(nutrients: dict, rda: dict | None = None,
                       daily_nutrients: dict | None = None,
                       optimal: dict | None = None,
                       max_limits: dict | None = None,
                       dcp_g: float | None = None,
                       dcp_missing: list[str] | None = None,
                       drinks_floor: float | None = None) -> list[dict]:
    """dcp_g/dcp_missing insert a "(Digestible Complete Protein)" row right
    below Protein — the digestibility/amino-acid-adjusted figure a user
    actually gets to use, vs. the raw total USDA/OFF/etc. report. Only
    meaningful on pages analyzing what someone's eating (meal/day/recipe/
    food-portion), so callers with no DIAAS data simply pass nothing and get
    the old protein-only behavior. dcp_missing lists foods that had no
    amino-acid data and so were excluded from the DCP total — that makes the
    figure an understatement, flagged with an asterisk and a footnote."""
    max_limits = max_limits or {}
    water_capped = _water_capped(max_limits)
    sections = []
    for group_name, keys in _shown_groups(_NUTRIENT_GROUPS):
        rows = []
        for key in keys:
            if key in (_water.DRINKS_KEY, _water.FOOD_KEY) and key not in nutrients:
                continue  # a single food's own table: no split to show
            # Every tracked nutrient gets a row. A value never recorded
            # shows as "no data" — not hidden (which made EPA/DHA vanish
            # while ALA showed), and not 0, which would claim a measurement.
            raw = nutrients.get(key)
            missing = raw is None
            val = 0.0 if missing else float(raw)
            label, unit = _usda.nutrient_label(key)
            if key == _water.DRINKS_KEY and drinks_floor and val < drinks_floor and not water_capped:
                # A whole day's drinks under ESPEN's 65+ minimum (profile.drinks_floor).
                label += (f" \u2014 below the {drinks_floor / 1000:g} L a day of drinks recommended "
                          "as a minimum from age 65 (ESPEN)")
            if key == _water.FOOD_KEY and not missing and nutrients.get(_water.WATER_KEY):
                # Food's share of the water: ~20% on a typical diet, far more
                # on one heavy in fruit, vegetables and soups.
                label += f" ({round(val / float(nutrients[_water.WATER_KEY]) * 100)}% of the total)"
            pct = rda_type = rda_css_val = None
            rda_minimum = rda_target = rda_maximum = None
            day_pct = day_rda_css = None
            if rda and key in rda:
                rda_val, rda_unit, rda_type = rda[key]
                if rda_val and rda_val > 0:
                    rda_goal = f"{rda_val:.1f} {rda_unit}"
                    if rda_type in ("minimum", "goal"):
                        rda_minimum = rda_goal
                    elif rda_type == "target":
                        rda_target = rda_goal
                    elif rda_type == "limit":
                        rda_maximum = rda_goal
                    pct = round(val / rda_val * 100, 0)
                    rda_css_val = _rda_css(pct, rda_type)
                    if daily_nutrients is not None:
                        day_pct = round(daily_nutrients.get(key, 0.0) / rda_val * 100, 0)
                        day_rda_css = _rda_css(day_pct, rda_type)
                    if water_capped and key in (_water.WATER_KEY, _water.DRINKS_KEY):
                        rda_css_val = day_rda_css = None  # under a fluid limit: no "drink more"

            opt_pct = opt_day_pct = opt_css = opt_day_css = opt_goal = opt_type = None
            if optimal and key in optimal:
                opt_val, opt_unit, opt_type = optimal[key]
                if opt_val and opt_val > 0:
                    opt_goal = f"{opt_val:.1f} {opt_unit}"
                    opt_pct = round(val / opt_val * 100, 0)
                    opt_css = _rda_css(opt_pct, opt_type)
                    if daily_nutrients is not None:
                        opt_day_pct = round(daily_nutrients.get(key, 0.0) / opt_val * 100, 0)
                        opt_day_css = _rda_css(opt_day_pct, opt_type)

            # UL (max limit) — shown as its own always-visible column (the
            # numeric ceiling itself) plus a near/over badge once there's a
            # day total to compare it against. limit_warn (used for the row's
            # own highlight class) and ul_css are the same value — one built-
            # in signal, shown two ways.
            ul_val = max_limits.get(key)
            ul_display = ul_pct = ul_css = None
            if ul_val:
                ul_display = f"{ul_val:.0f} {unit}"
                if daily_nutrients is not None:
                    day_total = daily_nutrients.get(key, 0.0)
                    ul_pct = round(day_total / ul_val * 100, 0)
                    if limit_warning(day_total, ul_val):
                        ul_css = "limit-over" if day_total >= ul_val else "limit-near"
            limit_warn = ul_css

            # How much of it came from supplements (supplements.tag): shown
            # under the amount when some did, and it isn't all of it.
            supp_val = _supplements.supp_amount(nutrients, key)
            supp = None
            if supp_val > 0 and not missing:
                supp = ("all" if supp_val >= val * 0.995 else _display_amount(supp_val))
            rows.append({
                "key":          key,
                "label":        label,
                "value":        None if missing else _display_amount(val),
                "supp":         supp,
                "missing":      missing,
                "unit":         unit,
                "pct":          pct,
                "rda_type":     rda_type,
                "rda_css":      rda_css_val,
                "rda_minimum":  rda_minimum,
                "rda_target":   rda_target,
                "rda_maximum":  rda_maximum,
                "day_pct":      day_pct,
                "day_rda_css":  day_rda_css,
                "optimal_goal":     opt_goal,
                "optimal_type":     opt_type,
                "optimal_pct":      opt_pct,
                "optimal_css":      opt_css,
                "optimal_day_pct":  opt_day_pct,
                "optimal_day_css":  opt_day_css,
                "limit_warn":       limit_warn,
                "ul_val":       ul_val,
                "ul_display":   ul_display,
                "ul_pct":       ul_pct,
                "ul_css":       ul_css,
                "is_dcp_row":   False,
                "dcp_incomplete": False,
                "is_subtype":   key in _SUBTYPE_KEYS,
            })
            if key == "protein_g" and dcp_g is not None:
                # The DCP row is compared against the SAME protein target as
                # the raw-protein row above it. That is the comparison the
                # protein RDA is actually written for: 0.8 g/kg assumes
                # protein "of mixed quality as typically consumed", i.e.
                # highly digestible, so the target is effectively denominated
                # in reference-quality protein — which is exactly what DCP
                # measures. For an omnivore the two rows nearly coincide
                # (pooled DIAAS near 1.0); the gap between them widens as
                # protein quality falls, which is the whole point of showing
                # both. Leaving this row's percent blank (as it was) meant
                # the only percentage on the page was the raw-protein one,
                # which overstates adequacy for a plant-heavy diet.
                dcp_pct = dcp_css = None
                dcp_min = dcp_target = dcp_max = None
                dcp_type = None
                if rda and key in rda:
                    p_val, p_unit, dcp_type = rda[key]
                    if p_val and p_val > 0:
                        p_goal = f"{p_val:.1f} {p_unit}"
                        if dcp_type == "minimum":
                            dcp_min = p_goal
                        elif dcp_type == "target":
                            dcp_target = p_goal
                        elif dcp_type == "limit":
                            dcp_max = p_goal
                        dcp_pct = round(dcp_g / p_val * 100, 0)
                        dcp_css = _rda_css(dcp_pct, dcp_type)
                rows.append({
                    "key":          "dcp",
                    "label":        "(Digestible Complete Protein)" + ("\u00a0*" if dcp_missing else ""),
                    "value":        dcp_g,
                    "unit":         unit,
                    "pct": dcp_pct, "rda_type": dcp_type, "rda_css": dcp_css,
                    "rda_minimum": dcp_min, "rda_target": dcp_target, "rda_maximum": dcp_max,
                    "day_pct": None, "day_rda_css": None,
                    "optimal_goal": None, "optimal_type": None, "optimal_pct": None, "optimal_css": None,
                    "optimal_day_pct": None, "optimal_day_css": None,
                    "limit_warn": None, "ul_val": None, "ul_display": None, "ul_pct": None, "ul_css": None,
                    "is_dcp_row":   True,
                    "dcp_incomplete": bool(dcp_missing),
                    "is_subtype":   False,
                })
        if rows:
            sections.append({"name": group_name, "rows": rows,
                             "has_water": _water.WATER_KEY in keys})
    return sections


def _contributor_rank_options(nutrients: dict) -> list[tuple[str, list[tuple[str, str]]]]:
    """Nutrient picker options for the Top contributions by nutritional element table: grouped like
    the main Nutritional Analysis table, filtered to nutrients with a
    nonzero total (no point offering to rank by something that's all zero)."""
    groups = []
    for group_name, keys in _shown_groups(_NUTRIENT_GROUPS):
        opts = []
        for key in keys:
            if not nutrients.get(key):
                continue
            label, unit = _usda.nutrient_label(key)
            if key == "protein_g":
                label = "Protein — Digestible Complete"
            opts.append((key, f"{label} ({unit})"))
            if key == "carbs_g" and _track_gl():
                opts.append((_GL_RANK_KEY, "Glycemic load (GI × carbs)"))
        if opts:
            groups.append((group_name, opts))
    return groups


def _default_rank_key(options: list[tuple[str, list[tuple[str, str]]]]) -> str | None:
    for _, opts in options:
        for key, _label in opts:
            if key == "protein_g":
                return key
    for _, opts in options:
        if opts:
            return opts[0][0]
    return None


_CONTRIBUTOR_TOP_N_OPTIONS = ["5", "10", "15", "20", "30", "all"]
# The Top contributions by nutritional element table's "rank by glycemic load" option; not a nutrient key.
_GL_RANK_KEY = "gl"


def _contributor_unit(rank: str | None) -> str:
    return "" if not rank or rank == _GL_RANK_KEY else _usda.nutrient_label(rank)[1]


def _gl_swap_whatif_url(scope: dict, item_fdc: int, swap_fdc: int, recent: bool = False) -> str:
    """What-if URL with "replace item with swap, same weight" filled in, for
    this meal (or, recent=True, the last 30 days) or this recipe."""
    from urllib.parse import urlencode
    item_code = (_classify_food_id(item_fdc) or (str(item_fdc),))[0]
    swap_code = (_classify_food_id(swap_fdc) or (str(swap_fdc),))[0]
    edit = {"e_op": "replace", "e_item": item_code, "e_with": swap_code, "e_amt": "", "e_basis": "grams"}
    if scope.get("recipe_id"):
        return "/analysis/whatif-recipes?" + urlencode({"mode": "ids", "recipe_ids": str(scope["recipe_id"]), **edit})
    if recent:
        today = datetime.date.today()
        return "/analysis/whatif?" + urlencode({"mode": "range", "meal_ids": "", "days": "all",
                                                "ranges_raw": f"{today - datetime.timedelta(days=29)}:{today}", **edit})
    return "/analysis/whatif?" + urlencode({"mode": "ids", "meal_ids": str(scope["meal_id"]), "ranges_raw": "", **edit})
_DEFAULT_CONTRIBUTOR_TOP_N = "10"


def _resolve_contributor_top_n(value: str | None, page: str | None = None) -> str:
    """The Top contributions by nutritional element table's Show choice. With `page` ("meal", "day", "recipe"),
    a choice made is remembered for that kind of page and used when the
    address has none, so a reload for anything else on the page (adding a
    food, editing an item) keeps it."""
    if page is None:
        return value if value in _CONTRIBUTOR_TOP_N_OPTIONS else _DEFAULT_CONTRIBUTOR_TOP_N
    return _resolve_sort(value or None, f"contributor_top_n_{page}", _DEFAULT_CONTRIBUTOR_TOP_N,
                         set(_CONTRIBUTOR_TOP_N_OPTIONS))


def _resolve_contributor_rank(rank: str | None, options, page: str) -> str | None:
    """The Top contributions by nutritional element table's Rank by choice, remembered per kind of page like
    the Show choice above. A remembered nutrient this page doesn't offer
    (nothing here has it) falls back to the default, without being forgotten."""
    valid = {k for _, opts in options for k, _ in opts}
    key = f"contributor_rank_{page}"
    if rank and rank in valid:
        if _load_prefs_file().get(key) != rank:
            _save_prefs_file({key: rank})
        return rank
    saved = _load_prefs_file().get(key)
    return saved if saved in valid else _default_rank_key(options)


def _build_contributors(ingredients: list[dict], rank: str | None, top_n: str, conn,
                        gl_scope: dict | None = None, leaves: list[dict] | None = None) -> dict:
    """Rank + slice ingredients for the Top contributions by nutritional element table.

    Returns {"items", "total", "count", "top_n", "top_n_options", "is_dcp"} —
    `items` is sliced to top_n, `count` is how many nonzero contributors
    exist before slicing (for the "N of M shown" hint), `total` is the full
    sum across all contributors regardless of how many are shown.
    `top_n_options` is trimmed to values that would actually show fewer
    items than "all" — no point offering "Show 30" when only 6 foods
    contribute — and `top_n` is normalized to "all" if it wouldn't have
    trimmed anything anyway.

    Ranking by protein_g is special-cased to rank by each food's own
    standalone digestible complete protein (DCP) instead of raw protein
    grams — see rank_contributors_by_dcp() for why that's not the same as
    each food's share of the meal's real (complementarity-boosted) DCP.

    Ranking by _GL_RANK_KEY ranks leaf foods by glycemic load and adds
    "gl_gaps", "gl_coverage", "gl_band" and, when that band is Medium or
    High, "gl_swaps" (lower-GL suggestions, each with What-if links built
    from gl_scope: {"meal_id"} or {"recipe_id"}).

    "missing" lists the foods with no data for the ranked nutrient (or, for
    DCP, no amino acid data) — top_contributors.missing_contributors(), over
    `leaves` (leaf foods) when given, else `ingredients`. Empty for GL,
    whose own "gl_gaps" already name the foods with no GI. Rows marked not
    needed stay in it with "ignored" set, for the template's undo list;
    each row's "has none" / "not needed" buttons post to /food/{id}/data-gap."""
    if not rank:
        return {"items": [], "total": 0.0, "count": 0, "top_n": "all",
                "top_n_options": ["all"], "is_dcp": False, "is_gl": False, "missing": []}
    if rank == _GL_RANK_KEY and not _track_gl():
        return {"items": [], "total": 0.0, "count": 0, "top_n": "all",
                "top_n_options": ["all"], "is_dcp": False, "is_gl": False, "missing": []}
    is_dcp = rank == "protein_g"
    is_gl = rank == _GL_RANK_KEY
    gl_extra = {}
    if is_gl:
        result = rank_contributors_by_gl(ingredients, conn, gi_opt_out=_gi_opt_out())
        band = gl_band(result["total"]) if result["items"] else None
        swaps = []
        if band in ("Medium", "High") and gl_scope:
            swaps = _suggest_gl_swaps(conn, result["items"])
            for group in swaps:
                for sw in group["swaps"]:
                    sw["whatif_url"] = _gl_swap_whatif_url(gl_scope, group["item"]["fdc_id"], sw["fdc_id"])
                    if gl_scope.get("meal_id"):
                        sw["whatif_recent_url"] = _gl_swap_whatif_url(gl_scope, group["item"]["fdc_id"],
                                                                      sw["fdc_id"], recent=True)
        gl_extra = {"gl_gaps": result["gaps"], "gl_coverage": result["coverage_pct"],
                    "gl_band": band, "gl_swaps": swaps}
        if band in ("Medium", "High"):
            # Suggestions only come from foods with a GI; say how many that
            # is, and how many foods in use could join them (Foods -> 9).
            gl_extra["gl_pool_n"] = len(_db.foods_with_gi(conn))
            gl_extra["gl_missing_in_use_n"] = sum(
                1 for r in _data_quality.missing_gi_in_use(conn) if not r["ignored"])
    elif is_dcp:
        result = rank_contributors_by_dcp(ingredients, conn)
    else:
        result = rank_contributors(ingredients, rank)
    items = result["items"]
    count = len(items)
    top_n_options = [o for o in _CONTRIBUTOR_TOP_N_OPTIONS if o == "all" or int(o) < count] or ["all"]
    if top_n != "all" and int(top_n) >= count:
        top_n = "all"
    if top_n not in top_n_options:
        top_n = "all"
    if top_n != "all":
        items = items[:int(top_n)]
    missing = ([] if is_gl else
               _missing_contributors(leaves if leaves is not None else ingredients, rank, is_dcp=is_dcp,
                                     ignores=_db.food_data_ignores(conn)))
    for m in missing:
        # A custom profile fills in on its Edit page, as on its food page.
        cached = _db.get_cached_food(conn, m["fdc_id"]) if m["fdc_id"] else None
        custom = bool(cached and cached["user_drafted"] and m["fdc_id"] < 0)
        m["fill_url"] = _contrib_fill_url(m, rank, is_dcp=is_dcp, custom_profile=custom)
    return {"items": items, "total": result["total"], "count": count,
            "top_n": top_n, "top_n_options": top_n_options, "is_dcp": is_dcp,
            "is_gl": is_gl, "missing": missing, **gl_extra}


def _load_rda(profile=None) -> dict | None:
    """Load the user profile and return computed RDA dict, or None if no profile set.

    Pass an explicit `profile` (e.g. from day_profile.get_profile_for_date)
    when scoring a specific logged date — otherwise this falls back to
    whatever profile is active right now, which is only correct for
    profile-less contexts (recipe/food analysis has no date to pin)."""
    if profile is None:
        profile = _profile.load_profile()
    if profile is None:
        return None
    return _profile.compute_rda(profile, diet_pref=_current_diet_pref())


def _diet_aware_daily_notes(nutrients: dict, rda: dict | None) -> dict:
    """Return {"iron_zinc": str|None, "b12": str|None} for a day's nutrient
    total, shown below the RDA comparison table."""
    diet_pref = _current_diet_pref()
    b12_note = None
    if rda and "b12_mcg" in rda:
        rda_val = rda["b12_mcg"][0]
        pct = (nutrients.get("b12_mcg", 0.0) / rda_val * 100.0) if rda_val > 0 else 0.0
        b12_note = b12_deficiency_note(diet_pref, pct)
    return {
        "iron_zinc": iron_zinc_bioavailability_note(diet_pref),
        "b12":       b12_note,
    }


# A day's protein at or above this multiple of its protein goal gets the
# "protein and water" note (manual #water). A judgment call, not a cited cutoff.
_HIGH_PROTEIN_FACTOR = 1.5


def _water_day_notes(nutrients: dict, rda: dict | None, profile,
                     max_limits: dict | None) -> dict:
    """{"nice": str|None, "protein": str|None} — two notes shown under a day
    page's water rows. "nice": NICE CG174's weight-based figure
    (profile.nice_water_band), for information only, never the goal.
    "protein": a high-protein day raises the water the kidneys need. Both off
    when water tracking is off, without a profile, or under a fluid limit
    (a clinician's cap is followed instead)."""
    out = {"nice": None, "protein": None}
    if not _track_water() or not rda or profile is None or _water_capped(max_limits):
        return out
    band = _profile.nice_water_band(profile)
    goal = rda.get(_water.WATER_KEY, (None,))[0]
    if band:
        weight = (f"an ideal body weight of {band['weight_kg']:.0f} kg, used in place of your weight "
                  "because your BMI is 30 or more" if band["ideal_weight"]
                  else f"your weight of {band['weight_kg']:.0f} kg")
        text = (f"For comparison only: NICE starts routine fluid maintenance for adults in hospital at "
                f"25\u201330 mL per kg a day, capped at about 3 L. At {weight}, that is "
                f"{band['low'] / 1000:.1f}\u2013{band['high'] / 1000:.1f} L of total water a day. It is a "
                "figure for resting patients, not a goal for healthy people, and a per-kilogram rule "
                "understates the need of lighter people and overstates that of heavier ones.")
        if goal and band["high"] < goal:
            ref = "EFSA" if getattr(profile, "water_reference", "iom") == "efsa" else "IOM"
            text += f" It is below your {ref} goal of {goal / 1000:g} L, which stays your goal."
        out["nice"] = text
    protein, protein_goal = nutrients.get("protein_g"), rda.get("protein_g", (None,))[0]
    if protein and protein_goal and protein >= protein_goal * _HIGH_PROTEIN_FACTOR:
        out["protein"] = (f"This day\u2019s protein, {protein:.0f} g, is well above your goal of "
                          f"{protein_goal:.0f} g. Breaking down protein makes urea, which takes water "
                          "to clear, so it is a reason not to run low on drinks. That is physiological "
                          "reasoning; no trial has measured its effect.")
    return out


def _load_optimal(profile=None) -> dict | None:
    """Load the user profile and return computed Profile Optimal dict, or None if no profile set."""
    if profile is None:
        profile = _profile.load_profile()
    if profile is None:
        return None
    return _profile.compute_optimal(profile)


def _load_max_limits(profile=None) -> dict | None:
    """Load the user profile and return configured max limits, or None if no profile set."""
    if profile is None:
        profile = _profile.load_profile()
    if profile is None:
        return None
    return _profile.get_max_limits(profile)


_OXALATE_SCORE_THRESHOLD = 0.50   # minimum fuzzy-match score
_OXALATE_STOP = frozenset({
    "raw", "cooked", "boiled", "baked", "roasted", "fried", "grilled", "steamed",
    "dried", "fresh", "frozen", "canned", "salted", "unsalted", "plain", "regular",
    "sweetened", "unsweetened", "whole", "ground", "crushed", "sliced", "diced",
    "chopped", "mashed", "shredded", "grated", "mixed", "with", "without", "and",
    "or", "the", "of", "in", "from", "for", "a", "an", "de", "mature", "seeds",
    "drained", "salt", "added", "flesh", "skin", "large", "medium", "small", "heat",
    "moist", "light", "dark", "heavy", "type", "types", "style",
})
_OXALATE_SERVING_UNITS: dict[str, float] = {
    "oz": 28.3495, "ounce": 28.3495, "ounces": 28.3495,
    "cup": 240.0, "cups": 240.0,
    "pint": 473.0,
    "tbsp": 15.0, "tbs": 15.0,
    "tsp": 5.0,
    "g": 1.0, "gram": 1.0, "grams": 1.0,
    "ml": 1.0,
    "lb": 453.592, "lbs": 453.592,
}
# Units where serving_size → grams conversion is reliable (true weight, not volume density)
_OXALATE_WEIGHT_UNITS = frozenset({"oz", "ounce", "ounces", "g", "gram", "grams", "lb", "lbs"})


def _parse_serving_qty(s: str):
    """Parse leading quantity from serving-size string. Returns (float, remainder) or (None, s)."""
    import re
    m = re.match(r'^(\d+)\s+(\d+)/(\d+)', s)
    if m:
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3)), s[m.end():]
    m = re.match(r'^(\d+)/(\d+)', s)
    if m:
        return int(m.group(1)) / int(m.group(2)), s[m.end():]
    m = re.match(r'^(\d+\.?\d*)', s)
    if m:
        return float(m.group(1)), s[m.end():]
    return None, s


def _serving_str_to_grams(serving_size: str) -> float | None:
    """Convert a serving-size string like '1/2 cup' or '1 1/2 oz' to grams."""
    if not serving_size:
        return None
    qty, rest = _parse_serving_qty(serving_size.strip().lower())
    if qty is None:
        return None
    unit_word = rest.strip().split()[0] if rest.strip() else ""
    grams_per_unit = _OXALATE_SERVING_UNITS.get(unit_word)
    if grams_per_unit is None:
        return None
    return qty * grams_per_unit


def _serving_is_weight(serving_size: str) -> bool:
    """True if serving_size is expressed in a true weight unit (oz, g, lb) vs volume."""
    if not serving_size:
        return False
    _, rest = _parse_serving_qty(serving_size.strip().lower())
    unit_word = rest.strip().split()[0] if rest.strip() else ""
    return unit_word in _OXALATE_WEIGHT_UNITS


def _oxalate_word_match(query: str, match_name: str) -> bool:
    """True if at least one significant word (≥4 chars, non-stop) from query is in match_name."""
    import re
    q_words = {w for w in re.findall(r'[a-z]+', query.lower())
               if len(w) >= 4 and w not in _OXALATE_STOP}
    m_words = set(re.findall(r'[a-z]+', match_name.lower()))
    return bool(q_words & m_words)


def _ann_source(ann) -> str:
    """The provenance of a row's GI estimate, or "" — for the GI cell tooltips in
    food/pantry/search listings, where the column is too narrow to show it.
    Empty unless there is a GI value for it to describe."""
    if ann is None or ann["gi_estimate"] is None:
        return ""
    return (ann["gi_source"] or "") if "gi_source" in ann.keys() else ""


def _oxalate_info(fdc_id: int | None, food_name: str) -> dict | None:
    """Return oxalate data for one food, auto-linking on first call if not yet linked.

    Returns None when oxalate.db is unavailable, fdc_id is invalid/negative, or no
    good match was found.  Returned dict keys:
        mg_per_100g (float|None), mg_per_serving (float|None), serving_size (str|None),
        category (str), ref_name (str), confirmed (bool), food_group (str),
        directly_measured (bool)

    directly_measured is the reference table's own asterisk: the value was
    measured in that food, rather than estimated from a similar one.
    """
    if not fdc_id or fdc_id < 0:
        return None
    import oxalate as _ox
    if not _ox.is_available():
        return None

    with _db.get_db() as conn:
        link = _db.oxalate_link_get(conn, fdc_id)
        # oxalate_links.fdc_id has a FK to foods(fdc_id) — a recipe/meal can
        # still reference a food that was later pruned from the cache, so
        # skip persisting a link (but still compute a result) in that case.
        food_cached = _db.get_cached_food(conn, fdc_id) is not None

    def _row_to_info(ox_row, confirmed: bool) -> dict | None:
        if ox_row is None:
            return None
        return {
            "mg_per_100g":   ox_row["oxalate_mg_per_100g"],
            "mg_per_serving": ox_row["oxalate_mg_per_serving"],
            "serving_size":  ox_row["serving_size"],
            "category":      ox_row["category"],
            "ref_name":      ox_row["food_name"],
            "confirmed":     confirmed,
            "food_group":    ox_row["food_group"] or "",
            "directly_measured": bool(ox_row["directly_measured"]),
        }

    if link is not None:
        if link["no_match"] or not link["oxalate_food_id"]:
            return None
        with _ox.get_oxalate_db() as ox_conn:
            ox_row = _ox.get_by_id(ox_conn, link["oxalate_food_id"])
        return _row_to_info(ox_row, bool(link["user_confirmed"]))

    # First time: fuzzy-match against the reference DB
    try:
        with _ox.get_oxalate_db() as ox_conn:
            candidates = _ox.search_similar(ox_conn, food_name, top_n=3)
    except Exception:
        return None

    best_match = None
    for score, row in candidates:
        if score >= _OXALATE_SCORE_THRESHOLD and _oxalate_word_match(food_name, row["food_name"]):
            best_match = (score, row)
            break

    if best_match:
        _, best = best_match
        if food_cached:
            with _db.get_db() as conn:
                conn.execute(
                    "INSERT INTO oxalate_links"
                    " (fdc_id, oxalate_food_id, user_confirmed, confirmed_at, no_match)"
                    " VALUES (?, ?, 0, datetime('now'), 0)"
                    " ON CONFLICT(fdc_id) DO NOTHING",
                    (fdc_id, best["id"]),
                )
        return _row_to_info(best, False)

    # No confident match — record to avoid re-querying
    if food_cached:
        with _db.get_db() as conn:
            conn.execute(
                "INSERT INTO oxalate_links"
                " (fdc_id, oxalate_food_id, user_confirmed, confirmed_at, no_match)"
                " VALUES (?, NULL, 0, datetime('now'), 1)"
                " ON CONFLICT(fdc_id) DO NOTHING",
                (fdc_id,),
            )
    return None


def _oxalate_for_items(items: list[dict]) -> dict | None:
    """Compute oxalate totals for a list of food items.

    Each item: {fdc_id, food_name, amount_g}.
    Returns {total_mg (exact portion where calculable), rows, qualitative, missing} or None.
    - rows: foods where mg/100g is known → exact mg computed
    - qualitative: foods with only per-serving data → category + reference serving shown
    - missing: foods with no oxalate data
    """
    import oxalate as _ox
    if not _ox.is_available():
        return None

    total_mg = 0.0
    rows: list[dict] = []
    qualitative: list[dict] = []
    qualitative_seen: set = set()
    missing: list[str] = []
    missing_ids: dict = {}   # name -> fdc_id, so each missing name shows its code
    # The same food can arrive more than once (e.g. two servings of one
    # recipe, or a food both logged directly and inside a recipe) — sum it
    # into one row rather than listing it per occurrence.
    row_by_key: dict = {}

    def _add_row(fdc_id, name, amount_g, mg, info):
        key = fdc_id if fdc_id else name.lower()
        row = row_by_key.get(key)
        if row is None:
            row = {"name": name, "fdc_id": fdc_id, "amount_g": 0.0, "mg": 0.0,
                   "category": info["category"], "confirmed": info["confirmed"]}
            row_by_key[key] = row
            rows.append(row)
        row["amount_g"] += amount_g
        row["mg"] += mg

    for item in items:
        fdc_id   = item.get("fdc_id")
        name     = item.get("food_name", "")
        amount_g = float(item.get("amount_g") or 0)
        if not amount_g:
            continue
        info = _oxalate_info(fdc_id, name)
        if not info:
            missing.append(name)
            missing_ids.setdefault(name, fdc_id)
            continue

        if info["mg_per_100g"] is not None:
            mg = info["mg_per_100g"] * amount_g / 100.0
            total_mg += mg
            _add_row(fdc_id, name, amount_g, mg, info)
        elif info["mg_per_serving"] is not None:
            serving_g = _serving_str_to_grams(info["serving_size"] or "")
            if serving_g and serving_g > 0 and _serving_is_weight(info["serving_size"] or ""):
                # Weight-based serving → derive mg/100g and compute exact portion mg
                mg_per_100g = info["mg_per_serving"] / serving_g * 100.0
                mg = mg_per_100g * amount_g / 100.0
                total_mg += mg
                _add_row(fdc_id, name, amount_g, mg, info)
            else:
                # Volume-based serving — density unknown, category only.
                # It's a category, not a quantity, so the same food showing
                # up more than once in the meal/recipe shouldn't repeat here.
                dedupe_key = fdc_id if fdc_id else name.lower()
                if dedupe_key not in qualitative_seen:
                    qualitative_seen.add(dedupe_key)
                    qualitative.append({
                        "name":      name,
                        "fdc_id":    fdc_id,
                        "category":  info["category"],
                        "confirmed": info["confirmed"],
                    })
        else:
            missing.append(name)
            missing_ids.setdefault(name, fdc_id)

    if not rows and not qualitative:
        return None
    for row in rows:
        row["amount_g"] = round(row["amount_g"], 1)
        row["mg"] = round(row["mg"], 1)
    missing = list(dict.fromkeys(missing))
    cat_rank = {cat: i for i, cat in enumerate(_ox.CATEGORY_ORDER)}
    qualitative.sort(key=lambda r: (cat_rank.get(r["category"], len(cat_rank)), r["name"].lower()))
    return {
        "total_mg":   round(total_mg, 1) if rows else None,
        "rows":       rows,
        "qualitative": qualitative,
        "missing":    missing,
        "missing_ids": missing_ids,
    }


def _protein_section(food_name: str, nutrients: dict) -> dict | None:
    if nutrients.get("protein_g", 0) <= 0:
        return None
    if not _usda.has_amino_acid_data(nutrients):
        return None
    # Use the same pure-digestibility table (and user overrides) as meal-level
    # DIAAS, not usda_nutrients.get_diaas() — that table stores full,
    # already AA-balance-adjusted literature DIAAS scores, and combining it
    # with protein_completeness()'s own limiting-AA ratio double-penalizes
    # amino acid limitation (e.g. bread's DCP came out ~30% low).
    with _db.get_db() as conn:
        digestibility, _digest_source = _diaas.get_digestibility(food_name, conn)
    pc = _usda.protein_completeness(nutrients, digestibility)
    if not pc["has_data"]:
        return None
    limiting_label = _usda.nutrient_label(pc["limiting_aa"])[0] if pc["limiting_aa"] else None
    # Two scores per amino acid: "score" is in the food itself (vs. the FAO
    # reference), "dig_score" is after digestion (score × digestibility) —
    # the DIAAS-style figure the complete/incomplete verdict is judged on, so
    # Status follows dig_score. Showing only the first used to leave every row
    # "Met" on a food the page called incomplete (buckwheat: Leucine 1.028 in
    # the food, 0.812 after digestion at 0.79).
    aa_rows = [
        {
            "label":     _usda.nutrient_label(k)[0],
            "score":     round(v, 3),
            "dig_score": round(v * digestibility, 3),
            "met":       v * digestibility >= 1.0,
        }
        for k, v in sorted(pc["scores"].items(), key=lambda x: x[1])
    ]
    protein_raw = nutrients.get("protein_g", 0.0)
    protein_digestible = round(protein_raw * digestibility, 1)
    limiting_score = min(pc["scores"].values()) if pc["scores"] else None
    dcp_g = None
    if limiting_score is not None:
        dcp_g = round(protein_digestible * min(1.0, limiting_score), 1)
    # True DIAAS: the lowest after-digestion score. (This dict's "diaas" used
    # to hold the digestibility itself, labeled DIAAS on the page.)
    diaas = limiting_score * digestibility if limiting_score is not None else None
    # Incomplete only because of digestion: every amino acid meets the
    # reference in the food, so the absorbed protein is fully in proportion
    # (all of it counts as DCP) — but per gram eaten, some fall short.
    digestion_limited = (not pc["complete"] and limiting_score is not None
                         and limiting_score >= 1.0)
    return {
        "digestibility":      digestibility,
        "diaas":              diaas,
        "diaas_pct":          min(100, round((diaas or 0) * 100)),
        "diaas_level":        ("good" if (diaas or 0) >= 0.90 else ("ok" if (diaas or 0) >= 0.70 else "low")),
        "complete":           pc["complete"],
        "limiting_aa":        limiting_label,
        "limiting_score":     round(limiting_score, 3) if limiting_score is not None else None,
        "limiting_dig_score": round(diaas, 3) if diaas is not None else None,
        "digestion_limited":  digestion_limited,
        "short_after_digestion": [r["label"] for r in aa_rows if not r["met"]],
        "digestibility_pct":  round(digestibility * 100),
        "aa_rows":            aa_rows,
        "protein_raw":        round(protein_raw, 1),
        "protein_digestible": protein_digestible,
        "dcp_g":              dcp_g,
    }


def _effective_ignored(ignore_complements: list[str], unignore: list[str]) -> set[str]:
    """Names in `ignore_complements` minus any the user has just checked to restore
    in the "manage ignored foods" panel. `ignore_complements` includes both the
    hidden inputs carrying forward previously-ignored names and any newly checked
    suggestion-card checkboxes from this submission."""
    unignore_lower = {n.lower() for n in unignore}
    return {n for n in ignore_complements if n.lower() not in unignore_lower}


def _parse_anchor_overrides(anchor_name: list[str], anchor_grams: list[str]) -> dict[str, float]:
    """Zip a complement page's parallel `anchor_name`/`anchor_grams` form fields
    into a {name.lower(): grams} map, skipping blank or non-positive entries.
    See complements.build_complement_display's anchor_overrides docstring."""
    overrides: dict[str, float] = {}
    for name, grams_str in zip(anchor_name, anchor_grams):
        if not name or not grams_str:
            continue
        try:
            grams = float(grams_str)
        except ValueError:
            continue
        if grams > 0:
            overrides[name.lower()] = grams
    return overrides


def _food_complement_section(food_name: str, nutrients: dict, exclude_names: set[str] | None = None,
                              comp_sort: str | None = None, diaas_sort: str | None = None,
                              anchor_overrides: dict[str, float] | None = None,
                              uncap_names: set[str] | None = None) -> dict:
    """Complement suggestions for a single food, using its own digestibility (diaas.get_digestibility, same table meal-level DIAAS uses)."""
    if not _usda.has_amino_acid_data(nutrients) or nutrients.get("protein_g", 0) <= 0:
        return {"no_data": True}
    with _db.get_db() as conn:
        digestibility, _digest_source = _diaas.get_digestibility(food_name, conn)
    prefs = _load_prefs_file()
    diet_pref = prefs.get("diet_pref", "all")
    pantry, other_recipes = _web_complement_pools()
    cache_candidates = _complements.load_cache_candidates({c["name"].lower() for c in pantry})
    comp_sort = comp_sort or _resolve_sort(None, "sort_complements", "dcp", _COMP_SORT_MODES)
    diaas_sort = diaas_sort or _resolve_sort(None, "sort_diaas_improvers", "effect", _DIAAS_SORT_MODES)
    return _complements.build_complement_display(
        nutrients, pantry, diet_pref=diet_pref,
        digestibility=digestibility, base_food_name=food_name,
        max_improver_grams=120, cache_candidates=cache_candidates,
        exclude_names=exclude_names,
        comp_sort=comp_sort,
        diaas_sort=diaas_sort,
        anchor_overrides=anchor_overrides,
        uncap_names=uncap_names,
        recipe_candidates=other_recipes,
        boost_near_gaps=True,
    )


def _gi_opt_out() -> bool:
    """True when the user has said they do not record glycemic index data.

    It means numa stops ASKING: no GI in _missing_annotations(), so adding a
    food never detours to the Annotate page for a GI value alone, and no notice
    about which GI reference table is in use. It is the global form of the
    per-food gi_no_prompt flag, and it hides nothing that is already recorded —
    a GI value already saved is still shown and still used for glycemic load.
    """
    prefs = _load_prefs_file()
    # gi_notices_off was this setting's first, notices-only name.
    return bool(prefs.get("gi_opt_out", prefs.get("gi_notices_off")))


def _track_water() -> bool:
    """Settings → 9: whether numa shows water at all (on unless turned off).
    Off hides every water row, the drink tick-boxes, the water backfill and
    the wet/dry name check; water values stay stored and are still summed,
    so turning it back on shows everything again."""
    return bool(_load_prefs_file().get("track_water", True))


templates.env.globals["track_water"] = _track_water


def _track_gl() -> bool:
    """Settings → 8: whether numa shows glycemic load at all (on unless
    turned off). Off hides every GL figure, column, sort, plot series,
    trend, What-if row, Top contributions by nutritional element ranking and the daily GL target,
    with the estimated GI that rides on them. GI values themselves are still
    shown and stored; nothing is deleted, so turning it back on brings it
    all back. Separate from _gi_opt_out(), which only stops numa asking for
    GI values."""
    return bool(_load_prefs_file().get("track_gl", True))


templates.env.globals["show_gl"] = _track_gl


def _hidden_nutrients() -> frozenset[str]:
    """Nutrient keys no table, picker or plot should offer right now."""
    return frozenset() if _track_water() else _water.ALL_KEYS


def _shown_groups(groups: list[tuple[str, list[str]]]) -> list[tuple[str, list[str]]]:
    """`groups` minus hidden nutrients, dropping a group left empty."""
    hidden = _hidden_nutrients()
    if not hidden:
        return groups
    out = [(name, [k for k in keys if k not in hidden]) for name, keys in groups]
    return [(name, keys) for name, keys in out if keys]


def _gi_table_home_notice() -> dict | None:
    """Home-page notice when GI lookups are NOT being answered by a locally-built
    2021 table. Returns None when they are, so the banner is self-clearing.

    The Annotate page and Settings both report the active table, but only when
    you go looking. The state worth interrupting for is the one you would not go
    looking for: a gi_data_local.json that has been moved, renamed or lost, after
    which every lookup silently falls back to the bundled 2008 edition. So the
    last edition seen is remembered in prefs, and losing a 2021 table is reported
    differently from never having built one.

    A dismissal is cleared again the moment a 2021 table is seen, so it silences
    the notice you have read rather than the next disappearance.
    """
    prefs = _load_prefs_file()
    info = _gi_lookup.active_table_info()
    last_seen = prefs.get("gi_table_last_seen_edition")
    edition = info["edition"]
    # "Lost" is sticky, not a one-load event: the transition is only visible on
    # the first page load after it happens, and softening the wording on the
    # second load would bury the very thing worth reporting.
    lost = bool(prefs.get("gi_table_lost")) or last_seen == 2021
    if edition != last_seen:
        updates = {"gi_table_last_seen_edition": edition}
        if edition == 2021:
            updates["gi_table_lost"] = False
            updates["gi_table_notice_dismissed"] = False
        elif last_seen == 2021:
            updates["gi_table_lost"] = True
        _save_prefs_file(updates)
    # Opted out of glycemic index data altogether: which table would answer a
    # lookup is then of no interest, including the case where none would. Note
    # this is checked AFTER the state above is recorded, not instead of it — a
    # table that goes missing during an opt-out must still be reported as
    # missing if the notices are ever turned back on.
    if _gi_opt_out():
        return None
    if edition == 2021:
        return None
    # A table that cannot be read at all is never silenced: nothing in the
    # program works around it, and no lookup will return anything.
    if edition is not None and prefs.get("gi_table_notice_dismissed"):
        return None
    return {"edition": edition, "rows": info["rows"], "lost": lost,
            "dismissible": edition is not None}


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def index(request: Request, updated: int = 0, update_error: str = "",
                manual_updated: int = 0, manual_update_error: str = "",
                starter_updated: int = 0, starter_update_error: str = ""):
    diet_pref = _current_diet_pref()
    diet_label = _DIET_LABELS.get(diet_pref, diet_pref)
    profile = _profile.load_profile()
    profile_label = None
    if profile:
        profile_label = (
            f"{profile.name} — age {profile.age}, {profile.sex}, "
            f"{_profile.format_weight(profile.weight_kg, profile.weight_unit)}, "
            f"{_profile.format_height(profile.height_cm, profile.height_unit)}, "
            f"{_profile.ACTIVITY_LABELS.get(profile.activity_level, profile.activity_level)}"
        )
    with _db.get_db() as conn:
        db_issues = _db.check_db_integrity(conn)
        has_any_meals = _db.meal_count_recent(conn) > 0
        # Starter foods/recipes this version added or improved since the
        # last version this install ran (see demo_data.record_version_changes).
        from numa_app.services import demo_data as _demo_data
        starter_changes = _demo_data.pending_changes(conn, silent=_is_curator())
    db_issue_count = sum(len(v) for v in db_issues.values())
    if starter_changes["acknowledged"] or not any(
            starter_changes[k] for k in ("new_foods", "improved_foods", "new_recipes", "improved_recipes")):
        starter_changes = None
    # Right after a successful self-update, the running process hasn't
    # restarted yet — VERSION in memory is still the old value, so the
    # check would (correctly, but confusingly) still report the release
    # just installed as "available." Skip it until the next real launch.
    update_available = None if updated else await run_in_threadpool(_update_check.check_for_update, VERSION)
    if update_available and not _should_show_update_notice(update_available["tag"]):
        update_available = None
    # What that release would change in the starter set, for its banner.
    starter_preview = None
    if update_available and update_available.get("starter_manifest"):
        with _db.get_db() as conn:
            starter_preview = _demo_data.preview_changes(conn, update_available["starter_manifest"])
    # Same stale-html rebuild /manual does, so the "Current manual version"
    # stamp below reflects the latest user-manual.md edit, not whatever
    # user-manual.html happened to be built from last.
    from numa_app.services.manual_build import rebuild_manual_if_stale
    await run_in_threadpool(rebuild_manual_if_stale)
    active_manual = _manual_update.get_active_manual(_MANUAL)
    manual_update_available = None if manual_updated else await run_in_threadpool(
        _manual_update.check_for_manual_update, active_manual["stamp"], VERSION)
    if manual_update_available and _load_prefs_file().get("manual_notice_dismissed_stamp") == manual_update_available["stamp"]:
        manual_update_available = None
    # A newer starter set published on its own (starter_update.py), offered
    # only when it would add or improve something for this user, and not
    # alongside a program update (which brings its own set).
    starter_update_available = None
    if not starter_updated and not update_available and _demo_data._downloads_allowed():
        _published = await run_in_threadpool(
            _starter_update.check_for_update, _demo_data.ACTIVE["stamp"], _demo_data.STARTER_FORMAT)
        if _published and _load_prefs_file().get("starter_update_dismissed_stamp") != _published["stamp"]:
            with _db.get_db() as conn:
                _would = _demo_data.preview_changes(conn, _published["items"])
            if _would:
                starter_update_available = {**_published, "text": _demo_data.describe_changes(_would)}
    prefs = _load_prefs_file()
    home_plot_qs = prefs.get("home_nutrient_plot_qs") if prefs.get("home_nutrient_plot_enabled") else None
    # "Roll to last complete day" (see _nutrient_plot_params) truncates the
    # plotted date range at the most recent day whose meals are ALL marked
    # complete — so a day with even one still-incomplete meal, and anything
    # after it, silently disappears from the plot. The plot itself gives no
    # indication this is happening, so the Home page caption below it needs
    # to say so explicitly when this plot has that toggle on.
    plot_rolls_to_complete = bool(home_plot_qs) and parse_qs(home_plot_qs).get("rolling", ["0"])[0] == "1"
    home_plot_smoothing = None
    if home_plot_qs:
        _hq = parse_qs(home_plot_qs)
        _window = _parse_smoothing_window(_hq.get("smoothing", [None])[0])
        with _db.get_db() as conn:
            _chosen, _dates, _a = _nutrient_plot_params(
                conn, _hq.get("nutrients", []), _hq.get("days_back", [None])[0],
                _hq.get("anchor_date", [None])[0], rolling=_hq.get("rolling", ["0"])[0] == "1")
            _rolling = _hq.get("rolling", ["0"])[0] == "1"
            _data, _axis, _skipped = _plot_days(conn, _dates, _rolling)
            _skip = _db.meal_dates_with_incomplete(conn) if _rolling else set()
            _lead = _smoothing_lead_dates(conn, _data[0], _window, _skip) if _data else []
            home_plot_smoothing = _smoothing_info(_window, _lead, _data, _axis, _skipped)
    return templates.TemplateResponse(
        request, "home.html", {
            "home_plot_qs": home_plot_qs,
            "show_plot_notice": has_any_meals and not home_plot_qs,
            "plot_rolls_to_complete": plot_rolls_to_complete,
            "home_plot_smoothing": home_plot_smoothing,
            "version": VERSION, "version_date": VERSION, "release_version": RELEASE_VERSION,
            "profile_notice_dismissed": bool(prefs.get("profile_notice_dismissed")),
            "diet_label": diet_label, "profile_label": profile_label,
            "db_issue_count": db_issue_count,
            "data_check_reminder": _data_check_reminder(),
            "vitamin_k_unchecked": _vitamin_k_unchecked_count(),
            "update_available": update_available,
            "self_update_available": _self_update.is_available(),
            "windows_exe_dir": _self_update.windows_exe_dir(),
            "starter_changes_text": _demo_data.describe_changes(starter_changes) if starter_changes else "",
            "starter_preview_text": _demo_data.describe_changes(starter_preview) if starter_preview else "",
            "updated": updated,
            "update_error": update_error,
            "manual_stamp": active_manual["stamp"],
            "changelog_anchor": _latest_release_anchor(),
            "manual_update_available": manual_update_available,
            "manual_updated": manual_updated,
            "manual_update_error": manual_update_error,
            "starter_update_available": starter_update_available,
            "starter_updated": starter_updated,
            "starter_update_error": starter_update_error,
            "starter_active": _demo_data.ACTIVE,
            "gi_table_notice": _gi_table_home_notice(),
        }
    )


@app.post("/manual-update-now")
async def manual_update_now():
    """Download, verify, and install the newest published User Manual —
    independent of program updates; see numa_app/services/manual_update.py.
    Takes effect immediately (no relaunch)."""
    current = _manual_update.get_active_manual(_MANUAL)["stamp"]
    result = await run_in_threadpool(_manual_update.install_update, current)
    if result["ok"]:
        return RedirectResponse("/?manual_updated=1", status_code=303)
    return RedirectResponse(f"/?{urlencode({'manual_update_error': result['error']})}", status_code=303)


@app.post("/settings/gi-notices", response_class=RedirectResponse)
def settings_gi_notices_post(gi_opt_out: str = Form("")):
    """Opt out of (or back into) glycemic index data entirely: numa stops asking
    for GI values when a food is added, and stops reporting which GI reference
    table is in use. Separate from the home notice's own 'do not remind me
    again', which silences one message that has been read."""
    _save_prefs_file({"gi_opt_out": bool(gi_opt_out)})
    return RedirectResponse("/settings?saved=gi_notices#gi-table", status_code=303)


@app.post("/settings/gl", response_class=RedirectResponse)
def settings_gl_post(track_gl: str = Form("")):
    """Settings → 8: show glycemic load everywhere, or hide all of it.
    Nothing is deleted."""
    _save_prefs_file({"track_gl": bool(track_gl)})
    return RedirectResponse("/settings?saved=gl#gl-tracking", status_code=303)


@app.post("/settings/water", response_class=RedirectResponse)
def settings_water_post(track_water: str = Form("")):
    """Settings → 9: show water (drinks / food split, drink tick-boxes,
    backfill, wet/dry name check) or hide all of it. Nothing is deleted."""
    _save_prefs_file({"track_water": bool(track_water)})
    return RedirectResponse("/settings?saved=water#water-tracking", status_code=303)


_DAILY_START_LOOKUP_MAX = 30


@app.get("/settings/daily-start/lookup", response_class=JSONResponse)
def settings_daily_start_lookup(q: str = "", kind: str = "food"):
    """Settings → 10's Search foods / Search recipes: the Food Cache's foods,
    or your recipes, whose names hold every word of `q` (a list filter's
    rules: "!word" leaves a word out, a whole code finds that one item), as
    {"results": [{"code", "name", "detail"}], "more": n not shown}. Archived
    items are left out. Nothing typed finds nothing."""
    q = (q or "").strip()
    out = []
    if q:
        with _db.get_db() as conn:
            if kind == "recipe":
                for r in _recipes_named(conn, q):
                    if r["archived"]:
                        continue
                    serv = recipe_serving_grams(r["id"], conn)
                    out.append({"code": f"R{r['id']}", "name": r["name"],
                                "detail": f"1 serving = {serv:.4g} g" if serv else ""})
            else:
                for r in _filtered_cached_foods(conn, q):
                    code = _classify_food_id(r["fdc_id"])
                    portions = json.loads(r["portions_json"] or "[]") or []
                    hint = "; ".join(
                        f"p{i} {p.get('description') or ''} ({float(p.get('gram_weight') or 0):.4g} g)"
                        for i, p in enumerate(portions[:3], 1))
                    if len(portions) > 3:
                        hint += "; …"
                    out.append({"code": code[0] if code else str(r["fdc_id"]), "name": r["name"],
                                "detail": " · ".join(x for x in (r["brand"] or "", hint) if x)})
    return {"results": out[:_DAILY_START_LOOKUP_MAX], "more": max(0, len(out) - _DAILY_START_LOOKUP_MAX)}


@app.post("/settings/daily-start", response_class=RedirectResponse)
def settings_daily_start_post(code: list[str] = Form([]), amount: list[str] = Form([]),
                              remove: list[int] = Form([])):
    """Settings → 10: save the daily starting items. Rows come in order
    (code[i], amount[i]); a row with an empty code, or whose index is in
    `remove`, is dropped. If any kept row's code or amount can't be used,
    nothing is saved: the page shows why, with what was typed still there."""
    from urllib.parse import quote

    amounts = list(amount) + [""] * (len(code) - len(amount))
    drop = set(remove)
    items = [{"code": c.strip(), "amount": a.strip()} for i, (c, a) in enumerate(zip(code, amounts))
             if c.strip() and i not in drop]
    errors = []
    with _db.get_db() as conn:
        for item in items:
            try:
                _daily_start_resolve(conn, item["code"], item["amount"])
            except _entry_parse.EntryError as e:
                errors.append(str(e))
    if errors:
        return RedirectResponse(
            f"/settings?start_error={quote(chr(10).join(errors))}"
            f"&start_draft={quote(json.dumps(items))}#daily-start", status_code=303)
    _save_prefs_file({"daily_start_items": items})
    return RedirectResponse("/settings?saved=daily-start#daily-start", status_code=303)


@app.post("/gi-table-notice/ack-banner", response_class=RedirectResponse)
def gi_table_notice_ack_banner():
    """'Do not remind me again' on the home-page GI-table banner. Cleared
    automatically if a locally-built 2021 table is ever seen again, so a later
    disappearance of it is still reported."""
    _save_prefs_file({"gi_table_notice_dismissed": True})
    return RedirectResponse("/", status_code=303)


@app.post("/profile-notice/ack-banner", response_class=RedirectResponse)
def profile_notice_ack_banner():
    """'Don't remind me about this again' on the home-page profile-not-set
    banner."""
    _save_prefs_file({"profile_notice_dismissed": True})
    return RedirectResponse("/", status_code=303)


@app.post("/starter-update-now")
async def starter_update_now():
    """Download, verify, and keep the newest published starter set —
    independent of program updates; see numa_app/services/starter_update.py.
    It becomes the active set at once; nothing in the user's foods or recipes
    changes until they choose items in Settings → 12."""
    from numa_app.services import demo_data as _demo_data
    result = await run_in_threadpool(
        _starter_update.install_update, _demo_data.ACTIVE["stamp"], _demo_data.validate_starter_set)
    if result["ok"]:
        _demo_data.activate_best_set()
        return RedirectResponse("/?starter_updated=1", status_code=303)
    return RedirectResponse(f"/?{urlencode({'starter_update_error': result['error']})}", status_code=303)


@app.post("/starter-update/ack-banner", response_class=RedirectResponse)
def starter_update_ack_banner(stamp: str = Form(...)):
    """'Don't show this again' on the home-page new-starter-foods banner —
    dismisses only that exact published set."""
    _save_prefs_file({"starter_update_dismissed_stamp": stamp})
    return RedirectResponse("/", status_code=303)


@app.post("/manual-notice/ack-banner", response_class=RedirectResponse)
def manual_notice_ack_banner(stamp: str = Form(...)):
    """'Don't show this again' on the home-page manual-update banner —
    dismisses only that exact manual version."""
    _save_prefs_file({"manual_notice_dismissed_stamp": stamp})
    return RedirectResponse("/", status_code=303)


@app.post("/update-now")
async def update_now():
    """Download and install the latest release in place of the running
    packaged binary — see numa_app/services/self_update.py. The current
    session keeps running on its already-loaded binary; a relaunch is
    needed to pick up the new one."""
    result = await run_in_threadpool(_self_update.perform_update)
    if result["ok"]:
        return RedirectResponse("/?updated=1", status_code=303)
    return RedirectResponse(f"/?{urlencode({'update_error': result['error']})}", status_code=303)


@app.post("/recompute-errors/ack-banner", response_class=RedirectResponse)
def recompute_errors_ack_banner(return_to: str = Form("")):
    """'Got it, don't remind again' on the System Issues alert at the top of
    every page (base.html) — silences it for currently-outstanding errors
    without resolving them; they remain visible under Settings > System Issues
    until actually addressed. Returns to the page it was dismissed on."""
    with _db.get_db() as conn:
        _db.ack_recompute_errors_banner(conn)
    return RedirectResponse(_safe_return_to(return_to) or "/", status_code=303)


def _strip_meta_words(q: str) -> str:
    """q without source names typed into the search box (usda, off, ...)."""
    words = [w for w in q.lower().split() if w not in _SEARCH_META_WORDS]
    return " ".join(words) if words else q


def _search_local_results(query: str, *, clean_query: bool = False) -> list[dict]:
    """Local (pantry/cache/recipe, plus the bundled no-network datasets)
    candidates for a food search — the instant part of _run_food_search(),
    which merges these with online results before sorting, so a weak local
    match never outranks a better online one just by rendering first.

    Rows carry every field any search screen's row template needs: a cached
    food's portions (for "add an amount" forms), a recipe's servings and
    weights, the pantry entry id, GI/DIAAS annotations — formatted as
    strings, the same as _external_food_search_results()' rows.
    clean_query=True drops source names typed into the box (usda, off, ...)
    before matching cached foods and bundled datasets."""
    match_query = _strip_meta_words(query) if clean_query else query
    query_words = query.lower().split()
    with _db.get_db() as conn:
        all_recipes = _db.recipe_list(conn)
        cached = _db.search_cached_foods(conn, match_query)
        annotations = _db.annotations_for_fdcids(conn, [row["fdc_id"] for row in cached])
        pantry_id_by_fdc = _pantry_id_by_fdc(conn)
    matching_recipes = [r for r in all_recipes
                        if any(_search_ranking.word_in_name(w, r["name"].lower()) for w in query_words)]
    results = _recipe_search_rows(matching_recipes) + _cached_search_rows(cached, annotations, pantry_id_by_fdc)
    results.extend(_static_source_candidates(match_query))
    return results


def _recipe_search_rows(recipes: list) -> list[dict]:
    """Search-result rows for recipe rows (db.recipe_list() shape)."""
    results: list[dict] = []
    recipe_aa_status = _recipe_aa_status([r["id"] for r in recipes])
    # One serving's weight, for the amount hints ("1 serving = 24 g").
    with _db.get_db() as conn:
        serving_g = {r["id"]: recipe_serving_grams(r["id"], conn) for r in recipes}
    for r in recipes:
        results.append({
            "_type":             "recipe",
            "recipe_id":         r["id"],
            "name":              r["name"],
            "description":       r["description"] or "",
            "dcp_g":             r["dcp_g"],
            "servings":          float(r["servings"] or 1),
            "serving_size":      r["serving_size"],
            "total_weight":      r["total_weight"],
            "total_weight_unit": r["total_weight_unit"] or "g",
            "serving_grams":     serving_g[r["id"]],
            "total_volume":      r["total_volume"],
            "total_volume_unit": r["total_volume_unit"] or "ml",
            "data_type":         "Recipe",
            "brand":             "",
            "source":            "recipe",
            "aa":                recipe_aa_status[r["id"]],
            "gi":                None,
            "diaas":             None,
            "notes":             r["notes"] or "",
            "has_notes":         bool(r["notes"]),
            # The Foods search's Complete / Drink boxes (recipe rows have both).
            "complete":          bool(r["complete"]),
            "is_drink":          bool(r["is_drink"]),
            "on_hand":           bool(r["on_hand"]),
        })
    return results


def _cached_search_rows(cached: list, annotations: dict, pantry_id_by_fdc: dict) -> list[dict]:
    """Search-result rows for cached foods (db.search_cached_foods() shape)."""
    results: list[dict] = []
    for row in cached:
        nutrients = json.loads(row["nutrients_json"]) if row["nutrients_json"] else {}
        ann = annotations.get(row["fdc_id"])
        results.append({
            "fdc_id":    row["fdc_id"],
            "name":      row["name"],
            "data_type": row["data_type"] or "",
            "brand":     row["brand"] or "",
            "source":    "pantry" if row["fdc_id"] in pantry_id_by_fdc else "cache",
            "pantry_id": pantry_id_by_fdc.get(row["fdc_id"]),
            "off_code":  "",
            "portions":  json.loads(row["portions_json"] or "[]") or [],
            "aa":        _usda.aa_indicator(nutrients),
            "gi":        str(int(round(ann["gi_estimate"]))) if ann and ann["gi_estimate"] is not None else "",
            "gi_source": _ann_source(ann),
            "diaas":     f"{ann['diaas_estimate']:.2f}" if ann and ann["diaas_estimate"] is not None else "",
            "notes":     row["notes"] or "",
            "has_notes": bool(row["notes"]),
            "is_drink":  bool(row["is_drink"]),   # the Foods search's Drink box
        })
    return results


def _typed_code(text: str) -> tuple[str, int] | None:
    """("food", fdc_id) or ("recipe", recipe_id) when a list filter's whole
    text is one display code (U171477, UD4, R21, OFF3 ...), else None — so
    every name filter can also find an item by its code."""
    text = (text or "").strip()
    if not text or " " in text:
        return None
    try:
        return _parse_code(text)
    except ValueError:
        return None


def _list_filter(text: str):
    """A list filter box's test, as match(name, extra="") -> bool: every word
    of `text` appears somewhere in the name or
    `extra` (notes, say), and no "!word" is in the name — matched as a
    search's "!" is (search_ranking.has_excluded_word). A filter made only of
    "!" words keeps everything but those. Added 2026-11-14: before then "!"
    worked only in the search boxes, and a filter took "!kidney" literally."""
    words_text, excluded = _search_ranking.split_excluded_words(text or "")
    words = words_text.lower().split()

    def match(name: str, extra: str = "") -> bool:
        hay = f"{name or ''} {extra or ''}".lower()
        if words and not all(w in hay for w in words):
            return False
        return not _search_ranking.has_excluded_word(name or "", excluded)
    return match


def _filtered_cached_foods(conn, text: str, include_archived: bool = False) -> list:
    """db.search_cached_foods() for a filter box's text, with its "!" words
    honored: the rest is searched (every cached food when nothing is left),
    then names holding a "!" word are dropped."""
    words_text, excluded = _search_ranking.split_excluded_words(text.strip())
    rows = (_db.search_cached_foods(conn, words_text, include_archived=include_archived) if words_text
            else _db.list_cached_foods(conn, include_archived=include_archived))
    return [r for r in rows if not _search_ranking.has_excluded_word(r["name"], excluded)]


def _code_search_results(query: str) -> list[dict] | None:
    """The one food or recipe a search box's whole query names by its code
    (food_ids.parse_code: U171477, UD4, R21, OFF3, U171477.1 ...), or by a
    bare number that is a cached food's FDC ID — as a one-row result list,
    like a typed barcode. None when the query isn't such a code, or names
    nothing NuMa has (the normal name search then runs). Archived foods and
    recipes are included: typing the exact code is the request."""
    text = query.strip()
    if not text or " " in text:
        return None
    try:
        kind, item_id = _parse_code(text)
    except ValueError:
        if not text.isdigit():
            return None
        kind, item_id = "food", int(text)
    with _db.get_db() as conn:
        if kind == "recipe":
            recipe = _db.recipe_get(conn, item_id)
            if recipe is None:
                return None
            rows = _recipe_search_rows([recipe])
        else:
            food = conn.execute(
                "SELECT fdc_id, name, data_type, brand, serving_size, serving_unit, "
                "portions_json, notes, nutrients_json, archived, is_drink FROM foods WHERE fdc_id = ?",
                (item_id,)).fetchone()
            if food is None:
                return None
            rows = _cached_search_rows([food], _db.annotations_for_fdcids(conn, [item_id]),
                                       _pantry_id_by_fdc(conn))
    for r in rows:
        r["code_match"] = True
    return rows


def _barcode_digits(query: str) -> str | None:
    """The 12 or 13 digits (UPC-A or EAN-13) a search box's whole query is,
    spaces and hyphens ignored ("0 12345 67890 1" works too), else None."""
    digits = re.sub(r"[\s\-]", "", query or "")
    return digits if digits.isdigit() and len(digits) in (12, 13) else None


def _barcode_search_results(digits: str, *, online: bool = True) -> tuple[list[dict] | None, str | None]:
    """The one food a typed barcode names, as a one-row result list in the
    usual cached-row shape, plus an error message (or None). The food cache
    first; then, when `online`, a real Open Food Facts barcode lookup (not a
    text search, which can't reliably match a GTIN), whose product is cached
    so every page can use it. Typing the exact barcode is itself the
    confirmation, so the match is the search's only result rather than going
    through a separate confirm step. (None, None) when `online` is False and
    the food isn't cached yet: the page's online pass looks it up."""
    fdc_id = _off.off_id(digits)
    fetched = False
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if cached is None:
        if not online:
            return None, None
        try:
            detail = _off.lookup_by_barcode(digits)
        except Exception as exc:
            return [], f"Open Food Facts unavailable: {exc}"
        if detail is None:
            return [], f"Barcode {digits} not found in Open Food Facts. Try searching by product name instead."
        with _db.get_db() as conn:
            _db.cache_food(
                conn, detail["fdcId"], detail["name"], detail.get("dataType", ""),
                detail.get("brand"), detail.get("servingSize"), detail.get("servingUnit"),
                detail.get("nutrients", {}), detail.get("portions"),
                category=detail.get("category"),
            )
            _recipe_dcp.cascade_food_change(detail["fdcId"], conn)
        fdc_id, fetched = detail["fdcId"], True
    with _db.get_db() as conn:
        food = conn.execute(
            "SELECT fdc_id, name, data_type, brand, serving_size, serving_unit, "
            "portions_json, notes, nutrients_json, archived, is_drink FROM foods WHERE fdc_id = ?",
            (fdc_id,)).fetchone()
        rows = _cached_search_rows([food], _db.annotations_for_fdcids(conn, [fdc_id]),
                                   _pantry_id_by_fdc(conn))
    for r in rows:
        r["code_match"] = True
        if fetched:
            r["source"] = "off"
    return rows, None


def _search_api_query(q: str, *, clean_query: bool = True) -> str:
    """The words a search sends to the online sources: prep-state words
    (raw, cooked, canned, ...) dropped, since USDA's own matching does worse
    with them and usda_api.search_foods keeps only names holding every word
    sent — "beans red cooked" lost every canned bean, which is cooked but
    named "canned" (reported 2026-11-12). Ranking still uses the whole
    query, so a name with "cooked" still ranks first. Every search screen
    does this since 2026-11-12; before, only the meal panel did.
    clean_query=True also drops source names typed into the box (usda, off,
    ...) — the meal panel's way. A query of only prep words is sent whole."""
    base = _strip_meta_words(q) if clean_query else q
    api = [w for w in base.split() if w.lower() not in _SEARCH_PREP_WORDS]
    return " ".join(api) if api else base


class _SearchResults(list):
    """_run_food_search's rows, plus how many matches its "!word" terms
    removed (`hidden_by_exclusion`, counting only rows the Source filter
    would have shown) and those words (`excluded`). Results templates show
    "6 matches hidden by !kidney" from these (see _excluded_note.html), so a
    search whose USDA matches were all excluded doesn't look like a search
    that found nothing there. Reported 2026-11-12: "beans red cooked
    !kidney" showed no USDA rows — every cooked red bean USDA has is a
    kidney bean, and nothing said so."""
    hidden_by_exclusion: int = 0
    excluded: list[str] = []
    # Foods left out because they don't fit the dietary preference
    # (Settings → 3; _drop_off_diet), and that preference's label.
    hidden_by_diet: int = 0
    diet_label: str = ""
    # True when the preference hid every food matching all the query's
    # words, leaving only partial matches ("eggs whole" under Plant-based
    # only showed whole wheat breads): the note then sits in a warning box
    # with a "show them for this search" button. `diet_bypassed`: this
    # search is the one shown regardless of the preference
    # (_diet_bypass_query). `query`: the search, for that button.
    diet_hid_best: bool = False
    diet_bypassed: bool = False
    # While bypassed: how many of the rows shown don't fit the preference.
    # The note shows only when some do — with none, "including those outside
    # your dietary preference" made fitting foods look off-diet (2026-12-01:
    # a vegetarian's mayonnaise search).
    diet_shown_off: int = 0
    query: str = ""
    # The word-order offer (_reverse_offer.html): `reverse_offer` is the
    # query to suggest, its words reversed ("" = no offer); `also` is the
    # second query whose online rows were appended (rows marked "also").
    reverse_offer: str = ""
    also: str = ""


def _run_food_search(query: str, source: list[str], limit: int, *, sort: str | None = None,
                     external: bool = True, foods_only: bool = False,
                     exclude_recipe_id: int | None = None, exclude_fdc_id: int | None = None,
                     aa_first: bool = False, clean_query: bool = False, also: str = "") -> list[dict]:
    """The one food-search pipeline every search screen uses: local matches
    (pantry, cache, recipes, bundled datasets), then the online sources
    ticked in `source`, merged, ranked, Source-filtered and capped.

    external=False      local-only pass, for a page's instant first render
                        (its *-search-api-results endpoint then runs the full
                        search, and the rows it returns replace the table)
    foods_only=True     no recipe rows (e.g. a pantry holds foods only)
    exclude_recipe_id   drop that recipe (a recipe can't contain itself)
    exclude_fdc_id      drop that food (a food can't be its own source)
    aa_first            foods with (likely) amino acid data first — ✓ or ~✓ —
                        for the "estimate amino acids from" picker
    clean_query         ignore source names typed into the box — the meal
                        panel's way. Prep-state words ("raw", "cooked") are
                        never sent to the online sources: see _search_api_query
    also                a second query, sent to the online sources only; its
                        rows not already found are appended after the capped
                        results (their own ranking, cap and "!" words, plus
                        the first query's), marked r["also"]. See
                        _reverse_offer_query for why.
    """
    if sort is None:
        sort = _resolve_sort(None, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    # "!word" excludes: "beans red !kidney cooked" searches "beans red
    # cooked" everywhere (local and online), then drops every result whose
    # name has "kidney". Only excluded words, nothing to search for: no rows.
    query, excluded = _search_ranking.split_excluded_words(query)
    if not query:
        return []
    # A typed barcode is that one product: the cache on the instant local
    # pass, Open Food Facts too on the online pass. A barcode never falls
    # through to a name search — a string of digits matches nothing useful.
    digits = _barcode_digits(query)
    if digits is not None:
        bc_rows, _err = _barcode_search_results(digits, online=external)
        if bc_rows is not None:
            return [r for r in bc_rows if r.get("fdc_id") != exclude_fdc_id]
        return []
    # A typed code (R21, U171477, UD4 ...) is that one item, whatever the
    # Source boxes say — unless this search can't offer it.
    code_rows = _code_search_results(query)
    if code_rows is not None:
        code_rows = [r for r in code_rows
                     if not (r.get("_type") == "recipe" and (foods_only or r["recipe_id"] == exclude_recipe_id))
                     and not (exclude_fdc_id is not None and r.get("fdc_id") == exclude_fdc_id)]
        if code_rows:
            return code_rows
    results = _search_local_results(query, clean_query=clean_query)
    if foods_only:
        results = [r for r in results if r.get("_type") != "recipe"]
    if exclude_recipe_id is not None:
        results = [r for r in results
                   if not (r.get("_type") == "recipe" and r["recipe_id"] == exclude_recipe_id)]
    if exclude_fdc_id is not None:
        results = [r for r in results if r.get("fdc_id") != exclude_fdc_id]
    exclude_ids: set[int] = set()
    if external:
        exclude_ids = {r["fdc_id"] for r in results if r.get("fdc_id")}
        if exclude_fdc_id is not None:
            exclude_ids.add(exclude_fdc_id)
        api_query = _search_api_query(query, clean_query=clean_query)
        results = results + _external_food_search_results(api_query, exclude_ids, query, sort,
                                                          sources=source, limit=limit)
    results, hidden = _drop_excluded(results, excluded, source)
    diet = _current_diet_pref()
    bypassed = diet != "all" and _diet_bypassed(query)
    words = (_strip_meta_words(query) if clean_query else query).lower().split()
    results, hidden_diet, hid_best = _drop_off_diet(results, "all" if bypassed else diet, source, words)
    results = _sort_search_results(results, query, sort)
    if aa_first:
        results.sort(key=lambda r: r.get("aa") not in ("✓", "~✓"))   # stable: keeps relevance order
    out = _SearchResults(_cap_results_preserving_local(_filter_search_results_by_source(results, source), limit,
                                                       _strip_meta_words(query) if clean_query else query))
    also_query, also_excluded = _search_ranking.split_excluded_words(also.strip())
    if external and also_query:
        # exclude_ids now holds every row the first query found (excluded
        # ones too), so the appended block is only what's new.
        extra = _external_food_search_results(_search_api_query(also_query, clean_query=clean_query),
                                              exclude_ids, also_query, "relevance", sources=source, limit=limit)
        extra, also_hidden = _drop_excluded(extra, list(dict.fromkeys(excluded + also_excluded)), source)
        hidden += also_hidden
        extra, also_hidden_diet, _hid = _drop_off_diet(extra, "all" if bypassed else diet, source, [])
        hidden_diet += also_hidden_diet
        extra = _filter_search_results_by_source(extra, source)
        if limit:
            extra = extra[:limit]
        for r in extra:
            r["also"] = True
        out.extend(extra)
        out.also = also_query
    elif external and not also_query and "usda" in source:
        out.reverse_offer = _reverse_offer_query(_strip_meta_words(query) if clean_query else query, excluded)
    out.hidden_by_exclusion, out.excluded = hidden, excluded
    out.hidden_by_diet, out.diet_label = hidden_diet, _DIET_LABELS.get(diet, "")
    out.diet_hid_best, out.diet_bypassed, out.query = hid_best, bypassed, query
    if bypassed:
        out.diet_shown_off = _off_diet_count(out, diet)
    return out


def _off_diet_count(rows: list[dict], diet: str) -> int:
    """How many of `rows` don't fit dietary preference `diet` — judged as
    _drop_off_diet() judges them, recipes always fitting."""
    n = 0
    for r in rows:
        if r.get("_type") == "recipe":
            continue
        fid = r.get("fdc_id")
        category = _usda_local.category_of(fid) if isinstance(fid, int) and fid > 0 else None
        n += not _diet_filter.allowed(_diet_filter.kind(r.get("name", ""), category), diet)
    return n


# "Show them for this search" (the warning in _excluded_note.html): the one
# query, normalized, whose searches skip the dietary preference. Searching
# anything else clears it, so it lasts exactly as long as "this search".
# Kept in the server, not the URL, because every search screen fetches its
# rows its own way (meal.html, base.html's [data-search-results], ...).
_diet_bypass_query: str = ""


def _norm_query(query: str) -> str:
    return " ".join(query.lower().split())


def _diet_bypassed(query: str) -> bool:
    """Whether `query` is the search shown regardless of the dietary
    preference; a different query clears that search."""
    global _diet_bypass_query
    if not _diet_bypass_query:
        return False
    if _norm_query(query) == _diet_bypass_query:
        return True
    _diet_bypass_query = ""
    return False


@app.post("/search/diet-bypass")
def search_diet_bypass(q: str = Form("")):
    """Show search `q`'s foods whatever the dietary preference (q="" puts
    the preference back). The page then re-runs its search."""
    global _diet_bypass_query
    _diet_bypass_query = _norm_query(_search_ranking.split_excluded_words(q)[0])
    return Response(status_code=204)


def _drop_off_diet(rows: list[dict], diet: str, source: list[str],
                   words: list[str]) -> tuple[list[dict], int, bool]:
    """(rows without the foods that don't fit dietary preference `diet`, how
    many of those the Source filter would have shown, whether it hid every
    food whose name has all of `words` — the foods the search was after —
    and kept none). Judged by diet_filter.kind() from the name, plus USDA's
    food group for a food in the bundled USDA table. Recipes are the user's
    own and always kept (a name like "Not-chicken soup" would fool the name
    check); so is a food found by its typed code or barcode, which never
    reaches here."""
    if diet == "all":
        return rows, 0, False
    kept, dropped = [], []
    for r in rows:
        fid = r.get("fdc_id")
        if r.get("_type") == "recipe":
            kept.append(r)
            continue
        category = _usda_local.category_of(fid) if isinstance(fid, int) and fid > 0 else None
        fits = _diet_filter.allowed(_diet_filter.kind(r.get("name", ""), category), diet)
        (kept if fits else dropped).append(r)
    dropped = _filter_search_results_by_source(dropped, source)

    def full(r: dict) -> bool:
        low = (r.get("name") or "").lower()
        return all(_search_ranking.word_in_name(w, low) for w in words)
    hid_best = bool(words) and any(map(full, dropped)) and not any(map(full, kept))
    return kept, len(dropped), hid_best


def _drop_excluded(rows: list[dict], excluded: list[str], source: list[str]) -> tuple[list[dict], int]:
    """(rows without those whose name has an excluded word, how many of the
    dropped ones the Source filter would have shown)."""
    if not excluded:
        return rows, 0
    kept, dropped = [], []
    for r in rows:
        (dropped if _search_ranking.has_excluded_word(r.get("name", ""), excluded) else kept).append(r)
    return kept, len(_filter_search_results_by_source(dropped, source))


def _reverse_offer_query(query: str, excluded: list[str]) -> str:
    """The search to offer after an online search: the query's words in
    reverse order, its "!" words kept at the end ("beans red small !kidney"
    -> "small red beans !kidney"); "" for a one-word query.

    Why reversed: USDA's search ranks a name holding the words in the order
    sent far above the same words in any other order. Tried 2026-11-12 on
    every order of three-word queries: five of six orders gave identical
    results; only the one matching how products are named added more —
    "small red beans" 13 more than "beans red small" (branded SMALL RED
    BEANS), "whole wheat bread" 11 more than "bread wheat whole". Product
    names read as ordinary English, the reverse of NuMa's advice to type
    the most important word first, so reversing finds that order.
    Offered, not run automatically: it costs another USDA request."""
    words = query.split()
    if len(words) < 2:
        return ""
    return " ".join(list(reversed(words)) + [f"!{w}" for w in excluded])


# ── Search screens whose online results fill in after the page renders ──
# Each screen's builder reads its own query parameters and returns the
# rows partial plus the context it needs. The page route calls it with
# external=False for the instant local-only render; GET /search-rows/<screen>
# calls it with external=True, and base.html's [data-search-results] script
# swaps those full, re-sorted rows into the table. `ident` is the page's own
# id (recipe, or the food being filled in).

def _param_int(params, name: str) -> int | None:
    try:
        return int(params.get(name) or "")
    except ValueError:
        return None


def _screen_query(params, q_field: str, source_field: str = "source",
                  pref_key: str = "sort_food_search_source",
                  valid: list[str] = _SEARCH_SOURCE_FILTERS) -> tuple[str, list[str], int]:
    q = (params.get(q_field) or "").strip()
    source = _resolve_source_filter(params.getlist(source_field) or None, pref_key, valid)
    return q, source, _resolve_result_limit(_param_int(params, "limit"))


def _also(params, q_field: str) -> str:
    """The second query appended to a search box's online results (see
    _reverse_offer.html): `<box name>_also`, one per box, so a page with two
    search boxes (a custom food's two pickers) keeps them apart."""
    return (params.get(f"{q_field}_also") or "").strip()


def _picker_sources(source: list[str]) -> list[str]:
    """Source pickers offer "Food Cache" but no separate "Pantry" — every
    pantry food is a cached food, so ticking the cache includes them."""
    return source + ["pantry"] if "cache" in source else source


def _rows_ctx(searched: str, results: list[dict], source: list[str], external: bool, **extra) -> dict:
    """`search_pending` names the online sources a page still has to fetch
    rows from — none once they're in, or when nothing was searched."""
    pending = _external_source_labels(source) if searched and not external else []
    return {"search_results": results, "source": source, "search_pending": pending, **extra}


def _screen_pantry(params, external: bool, ident: int | None = None):
    """My Pantry's search: foods, and recipes (a made batch goes in the
    pantry too) — foods only when linking a name-only entry to a food."""
    q, source, limit = _screen_query(params, "search")
    linking = bool(_param_int(params, "link_id"))
    results = (_run_food_search(q, source, limit, external=external, foods_only=linking,
                                also=_also(params, "search")) if q else [])
    return "_pantry_search_rows.html", _rows_ctx(q, results, source, external, search=q,
                                                 limit=limit, link_id=_param_int(params, "link_id"))


def _screen_compare(params, external: bool, ident: int | None = None):
    q, source, limit = _screen_query(params, "search")
    results = _run_food_search(q, source, limit, external=external, also=_also(params, "search")) if q else []
    return "_compare_search_rows.html", _rows_ctx(q, results, source, external, search=q, limit=limit)


def _screen_convert(params, external: bool, ident: int | None = None):
    q, source, limit = _screen_query(params, "q")
    results = _run_food_search(q, source, limit, external=external, also=_also(params, "q")) if q else []
    for r in results:
        if r.get("_type") == "recipe":
            r["convert_url"] = f"/food/convert/recipe/{r['recipe_id']}"
            r["data_type"] = f"{r['servings']:g} serving{'s' if r['servings'] != 1 else ''}"
        else:
            # An Open Food Facts food is fetched by barcode number, not by its code
            off = f"?{urlencode({'off_code': r['off_code']})}" if r.get("off_code") else ""
            r["convert_url"] = f"/food/convert/{r['fdc_id']}{off}"
    return "_convert_search_rows.html", _rows_ctx(q, results, source, external, query=q, limit=limit)


def _screen_recipe(params, external: bool, ident: int | None = None):
    q, source, limit = _screen_query(params, "q")
    results = (_run_food_search(q, source, limit, external=external, exclude_recipe_id=ident,
                                also=_also(params, "q"))
               if q and ident else [])
    return "_recipe_search_rows.html", _rows_ctx(q, results, source, external, q=q,
                                                 limit=limit, recipe={"id": ident})


def _picker_screen(q_field: str, source_field: str, pref_key: str, mode: str, aa_first: bool = False):
    def build(params, external: bool, ident: int | None = None):
        q, source, limit = _screen_query(params, q_field, source_field, pref_key, _SOURCE_PICKER_FILTERS)
        results = (_run_food_search(q, _picker_sources(source), limit, external=external, foods_only=True,
                                    exclude_fdc_id=ident, aa_first=aa_first, also=_also(params, q_field))
                   if q and ident else [])
        return "_source_picker_rows.html", _rows_ctx(q, results, source, external, q=q,
                                                     limit=limit, mode=mode, food={"fdc_id": ident})
    return build


_SEARCH_SCREENS = {
    "pantry":          _screen_pantry,
    "compare":         _screen_compare,
    "convert":         _screen_convert,
    "recipe":          _screen_recipe,
    "aa-picker":       _picker_screen("aa_source_q", "aa_source", "sort_aa_source_filter", "aa", aa_first=True),
    "nutrient-picker": _picker_screen("nutrient_source_q", "nutrient_source", "sort_nutrient_source_filter", "nutrient"),
    "fill-from":       _picker_screen("q", "source", "sort_nutrient_source_filter", "fill"),
}


async def _search_logic(request: Request, query: str, template: str, extra_ctx: dict | None = None,
                         sort: str | None = None, source: list[str] | None = None,
                         limit: int | None = None):
    """Shared search logic for food search and analyze-portion pages."""
    query = query.strip()
    results = []
    error = None
    sort = _resolve_sort(sort, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    source = _resolve_source_filter(source, "sort_food_search_source")
    limit = _resolve_result_limit(limit)

    # A typed barcode resolves right here, online lookup included, so the
    # page renders with its one result (see _barcode_search_results).
    _bc_digits = _barcode_digits(query)
    if _bc_digits is not None:
        results, error = _barcode_search_results(_bc_digits)
        ctx = {"results": results, "query": query, "error": error, "sort": sort, "source": source,
               "limit": limit, "external_source_labels": _external_source_labels(source),
               "source_filters": _SEARCH_SOURCE_FILTERS, "source_labels": _SEARCH_SOURCE_LABELS,
               "omitted_sources": _omitted_source_labels(source)}
        if extra_ctx:
            ctx.update(extra_ctx)
        return templates.TemplateResponse(request, template, ctx)

    if query:
        # USDA/Open Food Facts results are NOT fetched here — they're 2-3
        # blocking network calls that would stall this page behind them.
        # The browser fetches them separately once this (instant, local-only)
        # response has rendered — see /food/search-api-results and
        # /food/analyze-portion-api-results, same pattern as the meal
        # add-food panel's /meal/{meal_id}/search-api-results. Those async
        # endpoints re-fetch these same local results and merge+re-sort them
        # with the external ones, so a weak local match never outranks a
        # much better external one just by rendering first.
        results = _run_food_search(query, source, limit, sort=sort, external=False)

    ctx = {"results": results, "query": query, "error": error, "sort": sort, "source": source,
           "limit": limit, "external_source_labels": _external_source_labels(source),
           "source_filters": _SEARCH_SOURCE_FILTERS, "source_labels": _SEARCH_SOURCE_LABELS,
           "omitted_sources": _omitted_source_labels(source)}
    if extra_ctx:
        ctx.update(extra_ctx)
    return templates.TemplateResponse(request, template, ctx)


@app.get("/food/search", response_class=HTMLResponse)
async def food_search_get(request: Request, query: str = Query(default=""), sort: str | None = None,
                           source: list[str] | None = Query(default=None), limit: int | None = None):
    if query.strip():
        return await _search_logic(request, query, "search.html", sort=sort, source=source, limit=limit)
    sort = _resolve_sort(sort, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    source = _resolve_source_filter(source, "sort_food_search_source")
    limit = _resolve_result_limit(limit)
    return templates.TemplateResponse(request, "search.html", {
        "results": [], "query": "", "sort": sort, "source": source, "limit": limit,
        "external_source_labels": _external_source_labels(source),
        "source_filters": _SEARCH_SOURCE_FILTERS, "source_labels": _SEARCH_SOURCE_LABELS,
    })


@app.post("/food/search", response_class=HTMLResponse)
async def food_search_post(request: Request, query: str = Form(""), limit: int | None = Form(None)):
    return await _search_logic(request, query, "search.html", limit=limit)


@app.post("/search", response_class=HTMLResponse)
async def search(request: Request, query: str = Form(""), limit: int | None = Form(None)):
    """Legacy alias — same as POST /food/search."""
    return await _search_logic(request, query, "search.html", limit=limit)


@app.get("/search-rows/{screen}", response_class=HTMLResponse)
def search_rows(request: Request, screen: str):
    """Full (local + online) result rows for a search screen in
    _SEARCH_SCREENS, fetched by base.html's [data-search-results] script
    after the page has shown its local matches. `id` is the page's own id."""
    build = _SEARCH_SCREENS.get(screen)
    if build is None:
        raise HTTPException(status_code=404, detail="Not found")
    template, ctx = build(request.query_params, True, _param_int(request.query_params, "id"))
    return templates.TemplateResponse(request, template, ctx)


@app.get("/food/search-api-results", response_class=HTMLResponse)
def food_search_api_results(request: Request, query: str = "", sort: str | None = None,
                                   source: list[str] | None = Query(default=None),
                                   limit: int | None = None, query_also: str = ""):
    """Fetched by JS on the Food Search page after the initial (cache-only)
    render. Returns the FULL result set — local results merged with USDA/OFF
    and re-sorted together, not just the external rows appended below — so a
    weak local match never outranks a much better external one just because
    the local pass rendered first. The JS replaces the table body with this
    response rather than appending to it."""
    sort = _resolve_sort(sort, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    source = _resolve_source_filter(source, "sort_food_search_source")
    limit = _resolve_result_limit(limit)
    query = query.strip()
    results: list[dict] = []
    if query:
        results = _run_food_search(query, source, limit, sort=sort, also=query_also)
    return templates.TemplateResponse(request, "_search_api_rows.html", {"results": results})


@app.get("/food/analyze-portion-api-results", response_class=HTMLResponse)
def food_analyze_portion_api_results(request: Request, query: str = "", sort: str | None = None,
                                            source: list[str] | None = Query(default=None),
                                            limit: int | None = None, query_also: str = ""):
    """Same as /food/search-api-results, for the Analyze a Food Portion page."""
    sort = _resolve_sort(sort, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    source = _resolve_source_filter(source, "sort_food_search_source")
    limit = _resolve_result_limit(limit)
    query = query.strip()
    results: list[dict] = []
    if query:
        results = _run_food_search(query, source, limit, sort=sort, also=query_also)
    return templates.TemplateResponse(request, "_analyze_portion_api_rows.html", {"results": results})


@app.get("/search/suggestions")
def search_suggestions_api(query: str = "") -> dict:
    """Did-you-mean suggestions for a search box that came up empty —
    called by JS (see base.html's numaInitSearchSuggestions) once a page's
    own search-no-results element becomes visible. Shared by every search
    box in the app; see numa_app.services.search_suggest for how matches
    are found (fully local, no network call)."""
    with _db.get_db() as conn:
        return {"suggestions": _search_suggest.suggest(conn, query)}


@app.post("/food/confirm-aa", response_class=RedirectResponse)
def food_confirm_aa(
    fdc_ids: list[int] = Form(...),
    query: str = Form(""),
    sort: str = Form(""),
    source: list[str] = Form([]),
    limit: int | None = Form(None),
):
    """Fetch and cache full USDA details for the selected search-result foods,
    so their amino-acid badge changes from the coarse '~✓' guess (search
    results carry no nutrient data, only name/type) to a confirmed ✓ or ✗ —
    without fetching details for every uncached result in the list, which
    would cost one USDA API call per result on every search."""
    for fdc_id in fdc_ids:
        if fdc_id <= 0:
            continue
        with _db.get_db() as conn:
            cached = _db.get_cached_food(conn, fdc_id)
        if cached:
            continue
        try:
            detail = _usda.get_food_detail(fdc_id)
        except Exception:
            continue
        with _db.get_db() as conn:
            _db.cache_food(
                conn, fdc_id=detail["fdcId"], name=detail["name"],
                data_type=detail.get("dataType", ""),
                brand=detail.get("brand"),
                serving_size=detail.get("servingSize"),
                serving_unit=detail.get("servingUnit"),
                nutrients=detail.get("nutrients", {}),
                portions=detail.get("portions", []), category=detail.get("category"),
            )
            _recipe_dcp.cascade_food_change(detail["fdcId"], conn)

    from urllib.parse import urlencode
    params: dict[str, str | list[str]] = {"query": query}
    if sort:
        params["sort"] = sort
    if source:
        params["source"] = source
    if limit:
        params["limit"] = str(limit)
    return RedirectResponse(f"/food/search?{urlencode(params, doseq=True)}", status_code=303)


# ---------------------------------------------------------------------------
# Food sub-pages: analyze portion, analyze recipe portion, convert, compare,
#                 cache, pantry, custom profiles, annotate
# NOTE: /food/{fdc_id} is registered AFTER all literal /food/* paths so that
#       Starlette matches specific paths first (first-match routing).
# ---------------------------------------------------------------------------

@app.get("/food/analyze-portion", response_class=HTMLResponse)
def food_analyze_portion_get(request: Request):
    sort = _resolve_sort(None, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    source = _resolve_source_filter(None, "sort_food_search_source")
    limit = _resolve_result_limit(None)
    return templates.TemplateResponse(request, "food_analyze_portion.html", {
        "results": [], "query": "", "sort": sort, "source": source, "limit": limit,
        "external_source_labels": _external_source_labels(source),
        "source_filters": _SEARCH_SOURCE_FILTERS, "source_labels": _SEARCH_SOURCE_LABELS,
    })


@app.post("/food/analyze-portion", response_class=HTMLResponse)
async def food_analyze_portion_post(request: Request, query: str = Form(""), source: list[str] = Form([]),
                                     limit: int | None = Form(None), query_also: str = Form("")):
    return await _search_logic(request, query, "food_analyze_portion.html", source=source, limit=limit,
                               extra_ctx={"query_also": query_also.strip()})


@app.get("/food/analyze-recipe-portion", response_class=HTMLResponse)
def food_analyze_recipe_portion_get(request: Request):
    with _db.get_db() as conn:
        recipes = [dict(r) for r in _db.recipe_list(conn)]
    return templates.TemplateResponse(request, "food_analyze_recipe_portion.html", {
        "recipes": recipes,
    })


@app.post("/food/analyze-recipe-portion", response_class=HTMLResponse)
def food_analyze_recipe_portion_post(
    request: Request,
    recipe_id: int = Form(...),
    servings: float = Form(1.0),
):
    with _db.get_db() as conn:
        recipes = [dict(r) for r in _db.recipe_list(conn)]
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            return templates.TemplateResponse(request, "food_analyze_recipe_portion.html", {
                "recipes": recipes,
                "error": f"Recipe {recipe_id} not found.",
            })
        per_serving = _recipe_nutrients_per_serving(recipe_id, conn)
        recipe_servings = float(recipe["servings"] or 1)

        all_ings = _db.recipe_get_ingredients(conn, recipe_id)
        display_ingredients = []
        diaas_ingredients = []
        for ing in all_ings:
            if ing["ref_recipe_id"]:
                n = ing["amount"]
                amt_str = f"{n:g} serving{'s' if n != 1 else ''}"
            else:
                amt_str = ing["unit"] or f"{ing['amount']:g} g"
            display_ingredients.append({
                "food_name":      ing["food_name"],
                "amount_str":     amt_str,
                "notes":          ing["notes"] or "",
                "fdc_id":         ing["fdc_id"],
                "ref_recipe_id":  ing["ref_recipe_id"],
                "amount":         ing["amount"],
            })
            if not ing["fdc_id"]:
                continue
            cached = _db.get_cached_food(conn, ing["fdc_id"])
            if not cached or not cached["nutrients_json"]:
                continue
            diaas_ingredients.append({
                "food_name":      ing["food_name"],
                "nutrients_100g": json.loads(cached["nutrients_json"]),
                "grams":          float(ing["amount"]) / recipe_servings * servings,
                "fdc_id":         ing["fdc_id"],
            })
        _mark_water(conn, display_ingredients)

        diaas_result = None
        if diaas_ingredients:
            try:
                diaas_result = _diaas.meal_level_diaas(diaas_ingredients, conn)
            except Exception:
                pass

    factor = servings  # per_serving already divides by recipe_servings
    scaled = {k: v * factor for k, v in per_serving.items()}
    rda = _load_rda()
    optimal = _load_optimal()
    max_limits = _load_max_limits()
    diaas_display = _build_diaas_display(diaas_result)

    return templates.TemplateResponse(request, "food_analyze_recipe_portion.html", {
        "recipes":            recipes,
        "selected_recipe":    dict(recipe),
        "servings_input":     servings,
        "analysis": {
            "recipe_name":       recipe["name"],
            "servings_analyzed": servings,
            "serving_size":      recipe["serving_size"],
        },
        "ingredients":        display_ingredients,
        "nutrient_sections":  _nutrient_sections(scaled, rda, optimal=optimal, max_limits=max_limits,
                                                 dcp_g=diaas_display["dcp_g"] if diaas_display else None,
                                                 dcp_missing=diaas_display["missing"] if diaas_display else None),
        "diaas_display":      diaas_display,
        "dcp_missing_names":  diaas_display["missing"] if diaas_display else [],
        "has_profile":        rda is not None,
        "has_optimal":        bool(optimal),
        "has_ul":             bool(max_limits),
        "protein_adequacy":   _protein_adequacy(scaled, diaas_display["dcp_g"] if diaas_display else None, rda),
        "complements":        _complement_suggestions(scaled, _diaas.pooled_tid(diaas_result) if diaas_result else None, context="recipe", exclude_recipe_id=recipe_id, ingredients=diaas_ingredients),
        "gl":                 _recipe_gl_web(recipe_id, servings),
    })


@app.get("/food/convert", response_class=HTMLResponse)
def food_convert_get(request: Request):
    # Local matches render now; online ones fill in via /search-rows/convert
    _rows_template, search_ctx = _screen_convert(request.query_params, False)
    return templates.TemplateResponse(request, "food_convert.html", {
        **search_ctx,
        "source_filters": _SEARCH_SOURCE_FILTERS,
        "source_labels":  _SEARCH_SOURCE_LABELS,
    })


@app.get("/food/convert/{fdc_id}", response_class=HTMLResponse)
def food_convert_detail(
    request: Request,
    fdc_id: int,
    portion_str: str = Query(default=""),
    off_code: str = Query(default=""),
):
    try:
        cached = _get_or_cache_source_food(fdc_id, off_code)
    except Exception as exc:
        return templates.TemplateResponse(request, "food_convert.html", {
            "search_error": f"Could not load food {fdc_id}: {exc}",
        })
    portions = json.loads(cached["portions_json"] or "[]") or []
    food_data = {"fdc_id": cached["fdc_id"], "name": cached["name"], "brand": cached["brand"] or ""}

    density = _usda.get_density_g_per_ml(food_data["name"], portions)

    # Parse the free-form portion string → grams
    convert_grams: float | None = None
    convert_label: str | None = None
    convert_error: str | None = None
    convert_volume: float | None = None
    closest_portion = None

    if portion_str.strip():
        parsed_g, parsed_label = _parse_portion_str(portion_str.strip(), portions, food_data["name"])
        if parsed_g is None:
            convert_error = parsed_label
        else:
            convert_grams = parsed_g
            convert_label = parsed_label
            if density and convert_grams:
                convert_volume = round(convert_grams / density, 1)
            if convert_grams and portions:
                closest_portion = min(
                    portions, key=lambda p: abs(float(p.get("gram_weight", 0)) - convert_grams)
                )

    return templates.TemplateResponse(request, "food_convert.html", {
        "food":             food_data,
        "portions":         portions,
        "density":          density,
        "portion_str":      portion_str.strip(),
        "convert_grams":    convert_grams,
        "convert_label":    convert_label,
        "convert_error":    convert_error,
        "convert_volume":   convert_volume,
        "closest_portion":  closest_portion,
        "convert_url":      f"/food/convert/{fdc_id}",
    })


@app.get("/food/convert/recipe/{recipe_id}", response_class=HTMLResponse)
def food_convert_recipe(
    request: Request,
    recipe_id: int,
    portion_str: str = Query(default=""),
):
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
    if not recipe:
        return RedirectResponse("/food/convert", status_code=303)

    servings = float(recipe["servings"] or 1)
    total_weight = float(recipe["total_weight"]) if recipe["total_weight"] else None
    total_volume = float(recipe["total_volume"]) if recipe["total_volume"] else None
    vol_unit = (recipe["total_volume_unit"] or "").lower()

    # Build named portions from total_weight / servings
    portions: list[dict] = []
    if total_weight and servings > 0:
        serving_label = f"1 serving ({recipe['serving_size']})" if recipe["serving_size"] else "1 serving"
        portions = [{"description": serving_label, "gram_weight": round(total_weight / servings, 1)}]

    density: float | None = None
    if total_weight and total_volume and vol_unit in ("ml", "mL") and total_volume > 0:
        density = round(total_weight / total_volume, 3)

    food_data = {"name": recipe["name"], "brand": f"{servings:g}-serving recipe"}

    convert_grams: float | None = None
    convert_label: str | None = None
    convert_error: str | None = None
    convert_volume: float | None = None
    closest_portion = None

    if portion_str.strip():
        parsed_g, parsed_label = _parse_portion_str(portion_str.strip(), portions, recipe["name"])
        if parsed_g is None:
            convert_error = parsed_label
        else:
            convert_grams = parsed_g
            convert_label = parsed_label
            if density and convert_grams:
                convert_volume = round(convert_grams / density, 1)
            if convert_grams and portions:
                closest_portion = min(
                    portions, key=lambda p: abs(float(p.get("gram_weight", 0)) - convert_grams)
                )

    return templates.TemplateResponse(request, "food_convert.html", {
        "food":             food_data,
        "portions":         portions,
        "density":          density,
        "portion_str":      portion_str.strip(),
        "convert_grams":    convert_grams,
        "convert_label":    convert_label,
        "convert_error":    convert_error,
        "convert_volume":   convert_volume,
        "closest_portion":  closest_portion,
        "convert_url":      f"/food/convert/recipe/{recipe_id}",
    })


# ---------------------------------------------------------------------------
# Edit-form nutrient groups (key, label, unit) for custom profile editing
# ---------------------------------------------------------------------------

_EDIT_NUTRIENT_GROUPS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("Macronutrients", [
        ("calories",        "Calories",             "kcal"),
        ("protein_g",       "Protein",              "g"),
        ("carbs_g",         "Carbohydrate",         "g"),
        ("fat_g",           "Total Fat",            "g"),
        ("fiber_g",         "Fiber",                "g"),
        ("sugar_g",         "Sugars",               "g"),
        ("saturated_fat_g", "Saturated Fat",        "g"),
        ("mono_fat_g",      "Monounsaturated Fat",  "g"),
        ("poly_fat_g",      "Polyunsaturated Fat",  "g"),
        ("water_g",         "Water",                "g"),
    ]),
    ("Omega Fatty Acids", [
        ("omega3_ala_mg", "ALA (omega-3)",      "mg"),
        ("omega3_epa_mg", "EPA (omega-3)",      "mg"),
        ("omega3_dha_mg", "DHA (omega-3)",      "mg"),
        ("omega6_la_mg",  "Linoleic (omega-6)", "mg"),
    ]),
    ("Minerals", [
        ("calcium_mg",    "Calcium",    "mg"),
        ("iron_mg",       "Iron",       "mg"),
        ("magnesium_mg",  "Magnesium",  "mg"),
        ("phosphorus_mg", "Phosphorus", "mg"),
        ("potassium_mg",  "Potassium",  "mg"),
        ("sodium_mg",     "Sodium",     "mg"),
        ("zinc_mg",       "Zinc",       "mg"),
        ("iodine_mcg",    "Iodine",     "mcg"),
        ("selenium_mcg",  "Selenium",   "mcg"),
    ]),
    ("Vitamins", [
        ("vitamin_a_mcg",  "Vitamin A",       "mcg RAE"),
        ("vitamin_c_mg",   "Vitamin C",       "mg"),
        ("vitamin_d_mcg",  "Vitamin D",       "mcg"),
        ("vitamin_e_mg",   "Vitamin E",       "mg"),
        ("vitamin_k_mcg",  "Vitamin K",       "mcg"),
        ("thiamin_mg",     "Thiamin (B1)",    "mg"),
        ("riboflavin_mg",  "Riboflavin (B2)", "mg"),
        ("niacin_mg",      "Niacin (B3)",     "mg"),
        ("b6_mg",          "Vitamin B6",      "mg"),
        ("folate_mcg",     "Folate (B9)",     "mcg"),
        ("b12_mcg",        "Vitamin B12",     "mcg"),
    ]),
    ("Phytonutrients", [
        ("beta_carotene_mcg",      "Beta-carotene",     "mcg"),
        ("alpha_carotene_mcg",     "Alpha-carotene",    "mcg"),
        ("lycopene_mcg",           "Lycopene",          "mcg"),
        ("lutein_zeaxanthin_mcg",  "Lutein+Zeaxanthin", "mcg"),
        ("choline_mg",             "Choline",           "mg"),
        ("beta_sitosterol_mg",     "Beta-sitosterol",   "mg"),
        ("isoflavones_mg",         "Isoflavones",       "mg"),
    ]),
    ("Amino Acids", [
        ("aa_tryptophan_g",    "Tryptophan",    "g"),
        ("aa_threonine_g",     "Threonine",     "g"),
        ("aa_isoleucine_g",    "Isoleucine",    "g"),
        ("aa_leucine_g",       "Leucine",       "g"),
        ("aa_lysine_g",        "Lysine",        "g"),
        ("aa_methionine_g",    "Methionine",    "g"),
        ("aa_cystine_g",       "Cystine",       "g"),
        ("aa_phenylalanine_g", "Phenylalanine", "g"),
        ("aa_tyrosine_g",      "Tyrosine",      "g"),
        ("aa_valine_g",        "Valine",        "g"),
        ("aa_histidine_g",     "Histidine",     "g"),
    ]),
]

_ALL_NUTRIENT_KEYS: set[str] = {k for _, fields in _EDIT_NUTRIENT_GROUPS for k, _, _ in fields}


# Compare helpers
# ---------------------------------------------------------------------------

# Single source of truth: usda_nutrients.COMPARE_GROUPS
_COMPARE_GROUPS = _usda.COMPARE_GROUPS


def _build_compare_groups(entries: list[dict]) -> list[dict]:
    """Build comparison group rows from a list of {name, nutrients} dicts —
    `nutrients` is always per 100g of the item (see _load_compare_entry)."""
    groups = []
    for group_name, keys in _shown_groups(_COMPARE_GROUPS):
        rows = []
        for key in keys:
            label, unit = _usda.nutrient_label(key)
            values = [round(e["nutrients"].get(key) or 0, 3) for e in entries]
            max_val = max(values) if any(v > 0 for v in values) else None
            # "missing": the item has no value at all (a stored 0 is a value,
            # though shown as a dash) — what Compare's fill mode fills.
            cells = [
                {"value": v if v > 0 else None, "is_max": (max_val is not None and v == max_val and v > 0),
                 "missing": e["nutrients"].get(key) is None}
                for v, e in zip(values, entries)
            ]
            if any(c["value"] is not None for c in cells):
                rows.append({"key": key, "label": label, "unit": unit, "cells": cells})
        if rows:
            groups.append({"name": group_name, "rows": rows})
    return groups


def _compare_omitted(entries: list[dict]) -> list[str]:
    """Labels of the nutrients _build_compare_groups leaves out because no
    item being compared has a value for them — named on the page so a
    missing row reads as "no data", not as the table forgetting it."""
    return [
        _usda.nutrient_label(key)[0]
        for _g, keys in _shown_groups(_COMPARE_GROUPS) for key in keys
        if not any((e["nutrients"].get(key) or 0) > 0 for e in entries)
    ]


def _other_nutrients(nuts: dict, fdc_id, ignores: dict[int, set[str]], is_supplement,
                     track_water: bool) -> list[str] | None:
    """The "Other nutrients" column of the Food Cache and My Pantry: the
    missing nutrient group labels (empty = complete), or None for a
    supplement or a pantry entry with no food, which aren't checked."""
    if not fdc_id or is_supplement:
        return None
    gaps = _data_completeness.other_nutrient_gaps(nuts, ignores.get(fdc_id, set()), track_water=track_water)
    return [_data_completeness.OTHER_NUTRIENT_LABELS[g] for g in gaps]


_FOOD_CACHE_SORT_KEYS = {
    "name":  lambda f: (f["name"] or "").lower(),
    "id":    lambda f: _code_sort_key((_classify_food_id(f["fdc_id"]) or ("",))[0]),
    "type":  lambda f: ((f["data_type"] or "").lower(), (f["name"] or "").lower()),
    "diaas": lambda f: (f["diaas"] is None, -(f["diaas"] or 0), (f["name"] or "").lower()),
    # Most usable protein first: finds the best protein sources.
    "dcp":   lambda f: (f["dcp_100g"] is None, -(f["dcp_100g"] or 0), (f["name"] or "").lower()),
    "gi":    lambda f: (f["gi"] is None, -(f["gi"] or 0), (f["name"] or "").lower()),
    # Most-used first: recipes + meals using the food directly.
    "used":  lambda f: (-(f["use"]["recipes"] + f["use"]["meals"]), (f["name"] or "").lower()),
    # Incomplete first (Other nutrients), most-used first within each half:
    # a used food with gaps is what skews long-run nutrient averages.
    "problems": lambda f: (not f["other_missing"], -(f["use"]["recipes"] + f["use"]["meals"]),
                           (f["name"] or "").lower()),
    # Most meals in the last 90 days, on its own or in a recipe (the
    # default, as on Foods → 9): the foods you actually eat come first.
    "meals90": lambda f: (-f["meals90"], (f["name"] or "").lower()),
}

# Pantry list sorts — the Food Cache's, read off a pantry row (food_name,
# and a pantry entry not linked to a food has no code), plus date added.
_PANTRY_SORT_KEYS = {
    k: (lambda key: lambda i: key({**i, "name": i["food_name"], "fdc_id": i["fdc_id"] or 0}))(fn)
    for k, fn in _FOOD_CACHE_SORT_KEYS.items()
}
_PANTRY_SORT_KEYS["added"] = lambda i: (i["added_at"] or "", (i["food_name"] or "").lower())


def _food_cache_rows(conn, rows) -> list[dict]:
    """The Food Cache table's rows, built from cached-food DB rows — shared
    with the Archived page (Foods → 10), which shows the same columns."""
    fdc_ids = [r["fdc_id"] for r in rows]
    annotations = _db.annotations_for_fdcids(conn, fdc_ids) if fdc_ids else {}
    pantry_fdc_ids = {r["fdc_id"] for r in _db.pantry_list(conn, include_archived=True)}
    usage = _data_quality.usage_counts(conn)
    meals90 = _data_quality.meals_eaten_counts(conn, datetime.date.today().isoformat())
    ignores = _db.food_data_ignores(conn)
    track_water = _track_water()

    foods = []
    for row in rows:
        ann = annotations.get(row["fdc_id"])
        nuts = json.loads(row["nutrients_json"]) if row["nutrients_json"] else {}
        has_aa = _usda.has_confirmed_aa_data(nuts)
        # Worked out from the food's own amino acids when it has them, as a
        # meal would; otherwise an estimate, flagged (food_protein.py).
        pq = _food_protein.food_protein_quality(
            row["name"], nuts, ann["diaas_estimate"] if ann else None, conn, bool(row["is_supplement"]))
        foods.append({
            "fdc_id":         row["fdc_id"],
            "name":           row["name"],
            "data_type":      row["data_type"] or "",
            "brand":          row["brand"] or "",
            "has_aa":         has_aa,
            "gi":             ann["gi_estimate"] if ann else None,
            "gi_source":      _ann_source(ann),
            "diaas":          pq["diaas"],
            "dcp_100g":       pq["dcp_100g"],
            "pq_source":      pq["source"],
            "other_missing":  _other_nutrients(nuts, row["fdc_id"], ignores, row["is_supplement"], track_water),
            "notes":          row["notes"] or "",
            "curator_notes":  row["curator_notes"] or "" if "curator_notes" in row.keys() else "",
            "user_notes":     row["user_notes"] or "" if "user_notes" in row.keys() else "",
            "archived":       bool(row["archived"]),
            "in_pantry":      row["fdc_id"] in pantry_fdc_ids,
            "use":            usage.get(row["fdc_id"], {"recipes": 0, "meals": 0}),
            "meals90":        meals90.get(row["fdc_id"], 0),
        })
    return foods


@app.get("/food/cache", response_class=HTMLResponse)
def food_cache_get(request: Request, q: str = "", pruned: int = 0, sort: str | None = None,
                          show_archived: bool | None = None, archived: int = 0, restored: int = 0,
                          still_used: int = 0, imported: int = 0, delete_blocked: int = 0,
                          blocked_fdc_id: int | None = None,
                          blocked_pantry: str = "", blocked_recipes: str = "", blocked_meals: str = "",
                          impact: str = "", deleted: str = ""):
    sort = _resolve_sort(sort, "sort_food_cache", "meals90", set(_FOOD_CACHE_SORT_KEYS))
    show_archived = _resolve_bool_pref(show_archived, "show_archived_food_cache")
    with _db.get_db() as conn:
        rows = _filtered_cached_foods(conn, q, include_archived=show_archived)
        foods = _food_cache_rows(conn, rows)
    foods.sort(key=_FOOD_CACHE_SORT_KEYS[sort])
    return templates.TemplateResponse(request, "food_cache.html", {
        "foods":         foods,
        "q":             q,
        "pruned":        pruned,
        "sort":          sort,
        "show_archived": show_archived,
        "archived":      archived,
        "restored":      restored,
        "deleted":       deleted,
        "still_used":    still_used,
        "imported":      imported,
        "impact":        _impact_pop(impact),
        "delete_blocked": delete_blocked,
        "blocked_fdc_id":  blocked_fdc_id,
        "blocked_pantry":  [int(i) for i in blocked_pantry.split(",") if i],
        "blocked_recipes": [int(i) for i in blocked_recipes.split(",") if i],
        "blocked_meals":   [int(i) for i in blocked_meals.split(",") if i],
    })


_ARCHIVED_RECIPE_SORT_KEYS = {
    "name":     lambda r: (r["name"] or "").lower(),
    "used":     lambda r: (-r["meals"], (r["name"] or "").lower()),
    "problems": lambda r: (not r["problems"], -r["meals"], (r["name"] or "").lower()),
}


def _archived_recipe_rows(conn, q: str) -> list[dict]:
    """The archived recipes for Foods → 10, filtered as the food list is.
    Each carries `problems`: the ingredient foods (sub-recipes searched too)
    whose Other nutrients check finds gaps, plus any food no longer cached
    and any deleted sub-recipe — each adds nothing, or too little, to a
    logged meal's totals — and how many logged meals use the recipe."""
    recipes = [r for r in _db.recipe_list(conn, include_archived=True) if r["archived"]]
    code = _typed_code(q)
    if code:
        recipes = [r for r in recipes if code == ("recipe", r["id"])]
    elif q.strip():
        match = _list_filter(q)
        recipes = [r for r in recipes if match(r["name"])]
    meal_use = _db.recipe_meal_use(conn)
    sub_users = _db.recipe_subrecipe_users(conn)
    ignores = _db.food_data_ignores(conn)
    track_water = _track_water()
    food_gaps: dict[int, list[str]] = {}
    out = []
    for r in recipes:
        problems, seen = [], set()
        for fid, name, kind, _protein, ref_id in _db.recipe_expand_ingredient_use(conn, r["id"]):
            if kind == "recipe":
                if ref_id is None and ("recipe", name) not in seen:   # a deleted sub-recipe
                    seen.add(("recipe", name))
                    problems.append({"fdc_id": None, "name": name, "missing": ["sub-recipe deleted"]})
                continue
            if not fid or fid in seen:
                continue
            seen.add(fid)
            if fid not in food_gaps:
                row = _db.get_cached_food(conn, fid)
                if row is None:
                    food_gaps[fid] = ["not in the Food Cache"]
                else:
                    nuts = json.loads(row["nutrients_json"]) if row["nutrients_json"] else {}
                    food_gaps[fid] = _other_nutrients(nuts, fid, ignores, row["is_supplement"], track_water) or []
            if food_gaps[fid]:
                problems.append({"fdc_id": fid, "name": name, "missing": food_gaps[fid]})
        use = meal_use.get(r["id"], {})
        out.append({
            "id":           r["id"],
            "name":         r["name"],
            "servings":     r["servings"],
            "serving_size": r["serving_size"],
            "notes":        r["notes"] or "",
            "problems":     problems,
            "meals":        use.get("meals", 0),
            "last_used":    use.get("last"),
            "sub_users":    sub_users.get(r["id"], []),
        })
    return out


@app.get("/food/archived", response_class=HTMLResponse)
def food_archived_get(request: Request, q: str = "", sort: str | None = None):
    """Foods → 10: every archived food (the Food Cache's columns) and every
    archived recipe, incomplete-and-used first by default. Archiving hides
    an item from search, and the completeness checks (data_quality) skip
    archived foods, but meals already logged with it still count in every
    nutrient total and average — so its gaps are found here."""
    sort = _resolve_sort(sort, "sort_food_archived", "problems", set(_FOOD_CACHE_SORT_KEYS))
    with _db.get_db() as conn:
        rows = [r for r in _filtered_cached_foods(conn, q, include_archived=True) if r["archived"]]
        foods = _food_cache_rows(conn, rows)
        recipes = _archived_recipe_rows(conn, q)
    foods.sort(key=_FOOD_CACHE_SORT_KEYS[sort])
    recipes.sort(key=_ARCHIVED_RECIPE_SORT_KEYS.get(sort, _ARCHIVED_RECIPE_SORT_KEYS["name"]))
    return templates.TemplateResponse(request, "food_cache.html", {
        "archived_only":  True,
        "foods":          foods,
        "recipes":        recipes,
        "q":              q,
        "sort":           sort,
        "show_archived":  True,
        "incomplete_foods":  sum(1 for f in foods if f["other_missing"]),
        "incomplete_used":   sum(1 for f in foods if f["other_missing"] and f["use"]["meals"]),
        "incomplete_recipes": sum(1 for r in recipes if r["problems"]),
        "incomplete_recipes_used": sum(1 for r in recipes if r["problems"] and r["meals"]),
    })


@app.get("/food/cache/export.csv")
def food_cache_export_csv(q: str = "", show_archived: bool | None = None):
    show_archived = _resolve_bool_pref(show_archived, "show_archived_food_cache")
    with _db.get_db() as conn:
        rows = _filtered_cached_foods(conn, q, include_archived=show_archived)
    csv_text = _csv_export.foods_to_csv(rows)
    filename = f"numa_food_cache_{datetime.date.today().isoformat()}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _food_delete_blocked_html(fdc_id: int, refs: dict) -> str:
    return templates.env.get_template("_food_delete_blocked.html").render(
        blocked_fdc_id=fdc_id, blocked_pantry=refs["pantry"],
        blocked_recipes=refs["recipes"], blocked_meals=refs["meals"])


@app.get("/food/cache/{fdc_id}/delete-blocked")
def food_cache_delete_blocked(fdc_id: int):
    """Read-only: why this food can't be deleted right now, or null once
    nothing uses it. The Food Cache asks this on return for each refused
    delete it remembers, so the warning comes back current, not stale."""
    with _db.get_db() as conn:
        refs = _db.food_references(conn, fdc_id)
    if refs["pantry"] or refs["recipes"] or refs["meals"]:
        return JSONResponse({"blocked_html": _food_delete_blocked_html(fdc_id, refs)})
    return JSONResponse({"blocked_html": None})


@app.post("/food/cache/delete", response_class=RedirectResponse)
def food_cache_delete(request: Request, fdc_id: int = Form(...), q: str = Form(""),
                             sort: str = Form(""), show_archived: int = Form(0),
                             return_to: str = Form("")):
    """Delete a cached food — refused if a pantry entry, recipe, or meal still
    references it, since that would silently orphan the reference (it would
    keep pointing at an fdc_id with no data behind it, breaking that food's
    page). Use Archive instead to hide a still-referenced food. `return_to`
    (only the Duplicate Foods page, and Foods → 9's New since your last
    check box) sends a successful delete back there;
    "food-page" (the food's own page) lands on the Food Cache list with a
    "Deleted <name>" note, since the page it came from no longer exists."""
    params = {"q": q, "sort": sort, "show_archived": show_archived}
    ajax = _is_ajax_row_action(request)
    with _db.get_db() as conn:
        refs = _db.food_references(conn, fdc_id)
        if refs["pantry"] or refs["recipes"] or refs["meals"]:
            if ajax:
                # The explanation (which pantry entry/recipe/meal is holding
                # it) goes back rendered, for base.html to show under the
                # row — a full reload here would lose the list's place.
                return JSONResponse({"ok": False, "blocked_html": _food_delete_blocked_html(fdc_id, refs)})
            params["delete_blocked"] = 1
            params["blocked_fdc_id"] = fdc_id
            if refs["pantry"]:
                params["blocked_pantry"] = ",".join(str(i) for i in refs["pantry"])
            if refs["recipes"]:
                params["blocked_recipes"] = ",".join(str(i) for i in refs["recipes"])
            if refs["meals"]:
                params["blocked_meals"] = ",".join(str(i) for i in refs["meals"])
            return RedirectResponse(f"/food/cache?{urlencode(params)}", status_code=303)
        deleted_row = _db.get_cached_food(conn, fdc_id)
        _db.delete_cached_food(conn, fdc_id)
    if ajax:
        return JSONResponse({"ok": True})
    if return_to == "food-page":
        name = deleted_row["name"] if deleted_row else ""
        return RedirectResponse(f"/food/cache?{urlencode({'deleted': name or str(fdc_id)})}", status_code=303)
    if return_to == "/food/cache/duplicates":
        return RedirectResponse("/food/cache/duplicates?deleted=1", status_code=303)
    if return_to == "/food/cache/db-check":
        return RedirectResponse("/food/cache/db-check#new-problems", status_code=303)
    return RedirectResponse(f"/food/cache?{urlencode(params)}", status_code=303)


# ---------------------------------------------------------------------------
# Claude AI amino-acid/nutrient fetch workflow — see numa_app/services/
# claude_fetch.py for the prompt-building and response-parsing logic.
# ---------------------------------------------------------------------------

@app.post("/food/cache/claude-fetch", response_class=HTMLResponse)
def food_cache_claude_fetch(request: Request, fdc_id: list[int] = Form(default=[]),
                                  group: list[str] = Form(default=[]),
                                  want: list[str] = Form(default=[]),
                                  gi_diaas: int = Form(0),
                                  gi_only: int = Form(0),
                                  diaas_only: int = Form(0),
                                  replace: int = Form(0),
                                  back: str = Form("")):
    """Build a prompt asking only for each selected food's missing nutrient
    groups (data_completeness.py), less any the user marked not needed for
    that food. `group` limits it to those groups; `want` ("fdc_id:group",
    the Data Completeness page's per-gap checkboxes) picks exact food/group
    pairs instead. `gi_diaas` also asks for each food's GI and DIAAS where
    its annotation has none and isn't set to stop asking. `gi_only` (the
    Annotate page's GI research link) asks for the GI alone — no nutrients,
    and even when a GI is already saved, since the user asked outright.
    `diaas_only` (the Annotate page's DIAAS research link) does the same for
    the DIAAS; both together (its "both" button) ask for the GI and DIAAS.
    `replace` (Edit Custom Profile's "Ask Claude AI" box) asks for every
    value in the `group`s chosen (all groups not marked not needed, when none
    is), filled or not, to check doubtful figures; the import page then
    starts with its replace box ticked. A food with nothing missing is left
    out."""
    # "" is the Edit page's "the whole nutrient profile" choice: no limit.
    checked = {g for g in group if g in _data_completeness.GROUP_LABELS} or None
    wanted: dict[int, set[str]] = {}
    for cell in want:
        fid, _, g = cell.partition(":")
        if g in _data_completeness.GROUP_LABELS and fid.lstrip("-").isdigit():
            wanted.setdefault(int(fid), set()).add(g)
    fdc_id = list(dict.fromkeys(fdc_id + list(wanted)))
    selected, requests, nothing_missing, ann_wanted = [], {}, [], {}
    with _db.get_db() as conn:
        ignores = _db.food_data_ignores(conn)
        anns = _db.annotations_for_fdcids(conn, fdc_id) if gi_diaas and fdc_id else {}
        for fid in fdc_id:
            cached = _db.get_cached_food(conn, fid)
            if not cached:
                continue
            nutrients = json.loads(cached["nutrients_json"] or "{}")
            ignored = ignores.get(fid, set())
            if _supplements.is_supplement(cached):
                ignored = ignored | _data_quality.SUPPLEMENT_SKIPS   # nothing to ask for
            if gi_only or diaas_only:
                selected.append((fid, cached["name"]))
                requests[fid] = ([], [])
                ann_wanted[fid] = (["gi", "diaas"] if gi_only and diaas_only else
                                   ["diaas"] if diaas_only else ["gi"])
                continue
            if replace:
                # Asked for outright, so a group named is asked for even if
                # marked not needed; with none named, every group that isn't.
                groups = ([g for g in _data_completeness.GROUP_KEYS if g in checked] if checked else
                          [g for g in _data_completeness.GROUP_KEYS if g not in ignored])
                keys = _data_completeness.group_keys(groups)
            else:
                gaps = _data_completeness.active_gaps(nutrients, ignored, wanted.get(fid, checked))
                # Single nutrients marked not needed (Top contributions by nutritional element) aren't asked for either.
                keys = [k for k in _data_completeness.requested_keys(nutrients, gaps) if k not in ignored]
            if gi_diaas:
                ann = anns.get(fid)
                est = [k for k, col in (("gi", "gi"), ("diaas", "diaas"))
                       if not ann or (ann[f"{col}_estimate"] is None and not ann[f"{col}_no_prompt"])]
                if est:
                    ann_wanted[fid] = est
            if not keys and fid not in ann_wanted:
                nothing_missing.append(cached["name"])
                continue
            selected.append((fid, cached["name"]))
            requests[fid] = (keys, [_data_completeness.GROUP_LABELS[g]
                                    for g in _data_completeness.missing_groups(nutrients)
                                    if g in ignored])
    prompt = (_claude_fetch.build_prompt(selected, requests, ann_wanted, replace=bool(replace))
              if selected else "")
    _est_labels = {"gi": "GI", "diaas": "DIAAS"}
    return templates.TemplateResponse(request, "claude_fetch.html", {
        "prompt":          prompt,
        "selected":        selected,
        "nothing_missing": nothing_missing,
        "group_labels":    {fid: [_data_completeness.GROUP_LABELS[g] for g in
                                  _data_completeness.groups_for_keys(keys)]
                                 + [_est_labels[k] for k in ann_wanted.get(fid, [])]
                            for fid, (keys, _) in requests.items()},
        # Replayed by the page's own form, which rebuilds the prompt with
        # the GI/DIAAS option toggled.
        "form_fdc_ids":    fdc_id,
        "form_groups":     group,
        "form_wants":      want,
        "gi_diaas":        bool(gi_diaas),
        "gi_only":         bool(gi_only) and not diaas_only,
        "diaas_only":      bool(diaas_only) and not gi_only,
        "both_only":       bool(gi_only) and bool(diaas_only),
        "replace":         bool(replace),
        # The page that sent the user here (a food's page or its Edit
        # page), for a "Back" link; local paths only.
        "back":            back if back.startswith("/") and not back.startswith("//") else "",
    })


@app.get("/food/cache/claude-import", response_class=HTMLResponse)
def food_cache_claude_import_get(request: Request, replace: int = Query(default=0)):
    """`replace` (from a "replace what it has" prompt) starts the review's
    replace box ticked; it is still shown, and can be unticked."""
    return templates.TemplateResponse(request, "claude_import.html", {
        "response_text": "",
        "review":        None,
        "replace":       bool(replace),
    })


@app.post("/food/cache/claude-import", response_class=HTMLResponse)
def food_cache_claude_import_post(request: Request,
                                         response_text: str = Form(...),
                                         action: str = Form("preview"),
                                         overwrite: int = Form(0),
                                         replace: int = Form(0),
                                         assign: list[str] = Form(default=[])):
    """`assign` ("position:fdc_id" or "position:new", the review table's
    menus) says which food a block with no usable fdc_id belongs to — see
    claude_fetch.resolve_missing_ids()."""
    raw_blocks, curator_text, parse_warnings = _claude_fetch.parse_response(response_text)
    valid, validate_warnings = _claude_fetch.validate_all(raw_blocks)
    chosen = {}
    for cell in assign:
        pos, _, target = cell.partition(":")
        if pos.isdigit():
            chosen[int(pos)] = target
    with _db.get_db() as conn:
        _claude_fetch.resolve_missing_ids(conn, valid, chosen)
    # Bare JSON (no ```json fences) isn't a problem when food data was found
    # anyway — the page explains it plainly instead of listing it as a warning.
    unfenced = _claude_fetch.UNFENCED_NOTE in parse_warnings
    parse_warnings = [w for w in parse_warnings if w != _claude_fetch.UNFENCED_NOTE]
    warnings = parse_warnings + validate_warnings

    if action == "confirm" and valid:
        targets = _impact_targets([f["fdc_id"] for f in valid if f["fdc_id"] is not None])
        before = _impact_snapshot(*targets)
        with _db.get_db() as conn:
            _claude_fetch.import_foods(conn, valid, curator_text, overwrite=bool(overwrite))
            # An import changes an existing food's nutrients in place, so
            # every recipe using it needs its DCP recomputed — a food that
            # just gained amino acid data can turn an NC recipe computable.
            for _f in valid:
                _recipe_dcp.cascade_food_change(_f["fdc_id"], conn)
        token = _impact_store("Importing Claude AI's data",
                              before, _impact_snapshot(*targets))
        return RedirectResponse("/food/cache?imported=" + str(len(valid)) + (f"&impact={token}" if token else ""),
                                status_code=303)

    with _db.get_db() as conn:
        plans = _claude_fetch.plan_import(conn, valid)
    review_rows = []
    for i, (f, plan) in enumerate(zip(valid, plans)):
        n = f["nutrients"]
        review_rows.append({
            "pos":        i,
            # Set only for a block with no usable fdc_id: the menu choosing its food.
            "id_choices": f.get("id_choices"),
            "id_choice":  f.get("id_choice"),
            "name":      f["name"],
            "fdc_id":    f["fdc_id"],
            "calories":  int(n["calories"]) if "calories" in n else None,
            "protein_g": round(n["protein_g"], 1) if "protein_g" in n else None,
            "aa_count":  sum(1 for k in _claude_fetch.AA_KEYS if k in n),
            "gi":        f["gi"],
            "diaas":     f["diaas"],
            "existing":  plan["existing"],
            "add_n":     len(plan["add"]),
            "keep":      plan["keep"],
            "ann_add":   [k.upper() for k in plan["ann_add"]],
            "ann_keep":  [k.upper() for k in plan["ann_keep"]],
        })
    return templates.TemplateResponse(request, "claude_import.html", {
        "response_text": response_text,
        "review":        review_rows,
        "any_keep":      any(r["keep"] or r["ann_keep"] for r in review_rows),
        "any_no_id":     any(r["id_choices"] is not None for r in review_rows),
        "any_estimates": any(r["gi"] is not None or r["diaas"] is not None for r in review_rows),
        "warnings":      warnings,
        "curator_text":  curator_text,
        "no_blocks":     not raw_blocks,
        "unfenced":      unfenced and bool(raw_blocks),
        "replace":       bool(replace),
    })


# ---------------------------------------------------------------------------
# CSV import workflow — see numa_app/services/csv_import.py for parsing;
# csv_export.py (same directory) produces the matching export format.
# ---------------------------------------------------------------------------

@app.get("/food/cache/import-csv", response_class=HTMLResponse)
def food_cache_import_csv_get(request: Request):
    return templates.TemplateResponse(request, "food_cache_import_csv.html", {
        "csv_text": "",
        "review":   None,
    })


@app.post("/food/cache/import-csv", response_class=HTMLResponse)
async def food_cache_import_csv_post(request: Request,
                                      action: str = Form("preview"),
                                      csv_text: str = Form(""),
                                      csv_file: UploadFile | None = File(None)):
    if csv_file is not None and csv_file.filename:
        raw_bytes = await csv_file.read()
        csv_text = raw_bytes.decode("utf-8-sig", errors="replace")

    valid, warnings = _csv_import.parse_foods_csv(csv_text)

    if action == "confirm" and valid:
        with _db.get_db() as conn:
            new_ids = _csv_import.import_foods(conn, valid)
        return RedirectResponse("/food/cache?imported=" + str(len(new_ids)), status_code=303)

    with _db.get_db() as conn:
        existing_names = {r["name"].strip().lower() for r in _db.list_cached_foods(conn, include_archived=True)}

    review_rows = []
    for f in valid:
        n = f["nutrients"]
        review_rows.append({
            "name":          f["name"],
            "calories":      int(n.get("calories", 0)),
            "protein_g":     round(n.get("protein_g", 0), 1),
            "portion_count": len(f["portions"]),
            "duplicate":     f["name"].strip().lower() in existing_names,
        })
    return templates.TemplateResponse(request, "food_cache_import_csv.html", {
        "csv_text": csv_text,
        "review":   review_rows,
        "warnings": warnings,
    })


@app.post("/food/{fdc_id}/drink", response_class=RedirectResponse)
def food_set_drink(request: Request, fdc_id: int, is_drink: int = Form(0), next: str = Form("")):
    """Mark a food as a drink or not — moves its water between "from drinks"
    and "from food" in every recipe and meal that uses it. From the food's
    page, or a row of Analysis → Food use in meals (`next`)."""
    with _db.get_db() as conn:
        row = _db.get_cached_food(conn, fdc_id)
        if row:
            _db.set_food_is_drink(conn, fdc_id, bool(is_drink))
            # A drink with no water value (a branded label) gets one estimated
            # by difference, so it counts toward water from drinks at all.
            nutrients = json.loads(row["nutrients_json"]) if row["nutrients_json"] else {}
            est = _water.estimate_water(nutrients) if is_drink and _water.WATER_KEY not in nutrients else None
            if est is not None and _db.fill_source_nutrient(conn, fdc_id, _water.WATER_KEY, est):
                _db.update_estimated_keys(conn, fdc_id, add={_water.WATER_KEY})
            _recipe_dcp.cascade_food_change(fdc_id, conn)
    if _is_ajax_row_action(request):   # the Foods search's Drink box, saved in place
        return JSONResponse({"ok": bool(row)})
    return RedirectResponse(_local_next(next, f"/food/{fdc_id}#drink-toggle"), status_code=303)


@app.post("/food/{fdc_id}/rename", response_class=RedirectResponse)
def food_rename(fdc_id: int, name: str = Form("")):
    """Rename any food from its own page, a USDA food included
    (db.rename_food_by_user): the new name goes to every recipe, meal and
    pantry line using it, and stays the user's through a Refresh."""
    name = " ".join(name.split())[:200]
    if not name:
        return RedirectResponse(f"/food/{fdc_id}?rename_error=1#rename", status_code=303)
    with _db.get_db() as conn:
        copied = _db.rename_food_by_user(conn, fdc_id, name)
        if copied:
            # Digestibility is looked up by the name a line shows, so the
            # recipes and meals using the food are worked out again.
            _recipe_dcp.cascade_food_change(fdc_id, conn)
    return RedirectResponse(f"/food/{fdc_id}?renamed={copied}", status_code=303)


@app.post("/food/{fdc_id}/my-notes", response_class=RedirectResponse)
def food_my_notes(fdc_id: int, notes: str = Form("")):
    """Save the user's own notes on any food, from its page's Notes section
    (db.food_set_user_notes: a custom food's notes, else user_notes, which
    a Refresh from USDA never overwrites)."""
    with _db.get_db() as conn:
        _db.food_set_user_notes(conn, fdc_id, notes[:5000])
    return RedirectResponse(f"/food/{fdc_id}?notes_saved=1#sec-food-notes", status_code=303)


@app.post("/food/{fdc_id}/supplement", response_class=RedirectResponse)
def food_set_supplement(fdc_id: int, is_supplement: int = Form(0), next: str = Form("")):
    """The "This is a supplement" switch on a food's page (supplements.py):
    no food checks, no weight, and its nutrients counted as from supplements.
    Recalculates every recipe and meal using it, so their totals gain or lose
    the from-supplements split."""
    with _db.get_db() as conn:
        if _db.get_cached_food(conn, fdc_id):
            _db.set_food_is_supplement(conn, fdc_id, bool(is_supplement))
            _recipe_dcp.cascade_food_change(fdc_id, conn)
    if next.startswith("/") and not next.startswith("//") and "\\" not in next:
        return RedirectResponse(next, status_code=303)
    return RedirectResponse(f"/food/{fdc_id}", status_code=303)


@app.post("/food/cache/{fdc_id}/archive", response_class=RedirectResponse)
def food_cache_archive(request: Request, fdc_id: int, q: str = Form(""), sort: str = Form(""),
                              show_archived: int = Form(0)):
    """Archive or restore a cached food — flips whichever state it's currently in."""
    params = {"q": q, "sort": sort, "show_archived": show_archived}
    ajax = _is_ajax_row_action(request)
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
        if not cached:
            if ajax:
                return JSONResponse({"ok": False})
            return RedirectResponse(f"/food/cache?{urlencode(params)}", status_code=303)
        newly_archived = not cached["archived"]
        still_used = 0
        if newly_archived:
            refs = _db.food_references(conn, fdc_id)
            still_used = int(bool(refs["pantry"] or refs["recipes"] or refs["meals"]))
        _db.set_food_archived(conn, fdc_id, newly_archived)
    if ajax:
        return JSONResponse({"ok": True, "archived": newly_archived, "still_used": bool(still_used)})
    params["archived" if newly_archived else "restored"] = 1
    if newly_archived and still_used:
        params["still_used"] = 1
    return RedirectResponse(f"/food/cache?{urlencode(params)}", status_code=303)


@app.get("/food/cache/prune", response_class=HTMLResponse)
def food_cache_prune_get(request: Request):
    """Preview foods not referenced by any pantry entry, recipe, or meal before pruning."""
    with _db.get_db() as conn:
        unused = _db.list_unused_cached_foods(conn)
    return templates.TemplateResponse(request, "food_cache_prune.html", {
        "unused": unused,
    })


@app.post("/food/cache/prune", response_class=RedirectResponse)
async def food_cache_prune_post(request: Request):
    """Delete unused cache foods, except any the user unchecked on the preview
    page — `delete_ids` carries only the checked (still-checked) rows."""
    form = await request.form()
    delete_ids = {int(v) for v in form.getlist("delete_ids")}
    with _db.get_db() as conn:
        unused = _db.list_unused_cached_foods(conn)
        keep_ids = {row["fdc_id"] for row in unused if row["fdc_id"] not in delete_ids}
        deleted = _db.prune_unused_cached_foods(conn, keep_ids=keep_ids)
    return RedirectResponse(f"/food/cache?pruned={len(deleted)}", status_code=303)


def _describe_problem_keys(quality: dict, keys) -> list[dict]:
    """Rows for the data-problem keys (data_quality.scan's "keys") in `keys`,
    for Foods → 9's "New since your last check" box: {"keys" (the problem
    keys the row stands for: one food's missing groups share a row), "what"
    (the food, or "" for a database fault), "fdc_id" (the food's, or absent
    for a database fault), "problem", "url" (the item's own
    page, or None), "anchor" (its list on Foods → 9), "where" (that list's
    name)}. Worked out when the problems are found and kept, so a fixed one,
    gone from every list, can still be named."""
    food_issue = {(r["fdc_id"], i["kind"]): (r["name"], i["text"])
                  for r in quality["food_issues"] for i in r["issues"]}
    gap_name = {g["fdc_id"]: g["name"] for g in quality["gaps"]}
    group_label = {k: label.lower() for k, label, _keys in _data_completeness.GROUPS}
    stale = {f"stale:{s['where']}:{s['item_id']}": s for s in quality["stale_amounts"]}
    rows, gaps = [], {}
    for key in sorted(keys):
        kind, _, rest = key.partition(":")
        try:
            if kind == "food":
                fdc, _, issue = rest.rpartition(":")
                name, text = food_issue.get((int(fdc), issue), ("", issue.replace("_", " ")))
                rows.append({"keys": [key], "what": name, "problem": text[:1].upper() + text[1:],
                             "fdc_id": int(fdc), "url": f"/food/{fdc}", "anchor": "calories", "where": "Food data problems"})
            elif kind == "gap":
                fdc, _, group = rest.rpartition(":")
                gaps.setdefault(int(fdc), []).append((key, group_label.get(group, group)))
            elif kind == "stale" and key in stale:
                s = stale[key]
                owner = "meal" if s["where"] == "meal" else "recipe"
                url = f"/meal/{s['owner_id']}" if owner == "meal" else f"/recipe/{s['owner_id']}/edit"
                rows.append({"keys": [key], "what": s["food_name"], "fdc_id": s["fdc_id"],
                             "problem": f"The amount \u201c{s['typed']}\u201d in the {owner} \u201c{s['owner_label']}\u201d "
                                        f"no longer matches the food\u2019s portions",
                             "url": url, "anchor": "stale-amounts", "where": "Amounts that no longer match"})
            elif kind == "integrity":
                cat = rest.partition(":")[0]
                rows.append({"keys": [key], "what": "", "problem": f"Broken reference: {cat.replace('_', ' ')}",
                             "url": None, "anchor": "integrity", "where": "Broken references"})
        except ValueError:
            continue
    for fdc, parts in gaps.items():
        rows.append({"keys": [k for k, _l in parts], "what": gap_name.get(fdc, ""), "fdc_id": fdc,
                     "problem": "No data for: " + ", ".join(label for _k, label in parts),
                     "url": f"/food/{fdc}",
                     "anchor": "completeness", "where": "Missing nutrient data"})
    order = ["integrity", "calories", "completeness", "stale-amounts"]
    rows.sort(key=lambda r: (order.index(r["anchor"]), r["what"].lower()))
    return rows


@app.post("/food/cache/db-check/new-done", response_class=RedirectResponse)
def food_cache_db_check_new_done():
    """"Done with these" on Foods → 9's New since your last check box."""
    _save_prefs_file({"data_check_new": [], "data_check_new_since": None})
    return RedirectResponse("/food/cache/db-check", status_code=303)


def _new_problem_fdc_id(row: dict) -> int | None:
    """The food a New since your last check row is about, or None. Rows saved
    before fdc_id was kept carry it only in their /food/ url."""
    fid = row.get("fdc_id")
    if fid is None and (m := re.fullmatch(r"/food/(-?\d+)", row.get("url") or "")):
        fid = int(m.group(1))
    return fid


@app.post("/food/cache/db-check/new-remove-fixed", response_class=RedirectResponse)
def food_cache_db_check_new_remove_fixed():
    """"Remove fixed" on Foods → 9's New since your last check box: drops the
    rows marked fixed (none of their problems is found any more, which
    includes a deleted food's), keeping the rest. An emptied box is cleared
    as Done with these clears it."""
    rows = _load_prefs_file().get("data_check_new") or []
    with _db.get_db() as conn:
        current = _data_quality.scan(conn)["keys"]
    kept = [r for r in rows if set(r.get("keys", [])) & current]
    if kept:
        _save_prefs_file({"data_check_new": kept})
        return RedirectResponse("/food/cache/db-check#new-problems", status_code=303)
    _save_prefs_file({"data_check_new": [], "data_check_new_since": None})
    return RedirectResponse("/food/cache/db-check", status_code=303)


@app.get("/food/cache/db-check", response_class=HTMLResponse)
def food_cache_db_check_get(request: Request, repaired: int = 0, saved: int = 0, zeroed: int = 0,
                                  amounts_fixed: int = 0,
                                  amounts_kept: int = 0,
                                  fixed: int = 0, fix_stale: int = 0,
                                  impact: str = "",
                                  check: list[str] | None = Query(default=None),
                                  show_ignored: bool | None = None,
                                  gi_show_ignored: bool | None = None,
                                  de_days: str | None = None, de_end: str | None = None,
                                  order: str | None = None):
    """Scan for referential-integrity problems (see db.check_db_integrity),
    then for cached foods missing whole nutrient groups (see
    numa_app/services/data_completeness.py). `check` picks which groups the
    completeness scan looks at; remembered like other list-view toggles.
    `order`: every list of foods by meals eaten in the last 90 days
    ("meals", the default) or by name ("name"); remembered too."""
    show_ignored = _resolve_bool_pref(show_ignored, "data_check_show_ignored")
    order = _resolve_sort(order, "data_check_order", "meals", {"meals", "name"})
    gi_asked = gi_show_ignored is not None
    gi_show_ignored = _resolve_bool_pref(gi_show_ignored, "data_check_gi_show_ignored")
    if check is None:
        check = _load_prefs_file().get("data_check_groups", _data_completeness.DEFAULT_CHECKED)
    else:
        _save_prefs_file({"data_check_groups": check})
    checked = [g for g in _data_completeness.GROUP_KEYS if g in check]
    with _db.get_db() as conn:
        issues = _db.check_db_integrity(conn)
        ignores = _db.food_data_ignores(conn)
        foods = _db.list_cached_foods(conn)
    gap_rows = []
    for row in foods:
        try:
            nutrients = json.loads(row["nutrients_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            continue  # unreadable data is already reported in the bad_json list above
        if not isinstance(nutrients, dict) or row["is_supplement"]:
            continue   # a supplement has no food gaps to fill
        ignored = ignores.get(row["fdc_id"], set())
        missing = [g for g in _data_completeness.missing_groups(nutrients) if g in checked]
        active = [g for g in missing if g not in ignored]
        if active or (show_ignored and missing):
            gap_rows.append({"fdc_id": row["fdc_id"], "name": row["name"],
                             "missing": set(missing), "ignored": ignored & set(missing),
                             "active": bool(active)})
    gap_rows.sort(key=lambda r: r["name"].lower())
    with _db.get_db() as conn:
        quality = _data_quality.scan(conn)
        old_copies = _data_quality.old_usda_copies(conn)
        missing_aa = _data_quality.missing_aa_in_use(conn)
        for r in missing_aa:
            cached = _db.get_cached_food(conn, r["fdc_id"])
            custom = bool(cached and cached["user_drafted"] and r["fdc_id"] < 0)
            r["fill_url"] = _contrib_fill_url({"food_name": r["name"], "fdc_id": r["fdc_id"]}, "protein_g",
                                              is_dcp=True, custom_profile=custom)
        # Per food data problem: the ways to fix it by hand — Refresh from
        # USDA (USDA foods), Fill in nutrients from another food (searching
        # its own name), and Edit values (only a custom food is hand-edited).
        for r in quality["food_issues"]:
            name = r["name"].lstrip("* ").strip()
            custom = r["user_drafted"] and r["fdc_id"] < 0
            r["is_usda"] = (_classify_food_id(r["fdc_id"]) or ("", ""))[1] == "USDA"
            r["edit_url"] = f"/food/custom-profiles/{r['fdc_id']}/edit" if custom else None
            r["fill_url"] = (f"/food/custom-profiles/{r['fdc_id']}/edit?" + urlencode({"nutrient_source_q": name})
                             if custom else f"/food/{r['fdc_id']}/fill-from?" + urlencode({"q": name}))
        fixed_food = _fixed_food(conn, fixed)
        missing_portions = _data_quality.missing_portions_in_use(conn)
        missing_gi = [] if _gi_opt_out() else _data_quality.missing_gi_in_use(conn)
        gi_not_needed = [] if _gi_opt_out() else _data_quality.gi_not_needed(conn)
        generic_density = _data_quality.generic_density_in_use(conn)
        water_missing = len(_water_backfill.candidates(conn))
        vitamin_k_unchecked = len(_vitamin_k_repair.candidates(conn))
        wet_dry = _data_quality.wet_dry_in_use(conn) if _track_water() else []
        # "Foods: days eaten" — blank or unreadable fields fall back to the
        # defaults (30 days ending today) rather than erroring.
        try:
            days_eaten_n = max(1, min(int(de_days), 3650)) if de_days else _data_quality.DAYS_EATEN_DEFAULT
        except ValueError:
            days_eaten_n = _data_quality.DAYS_EATEN_DEFAULT
        try:
            days_eaten_end = datetime.date.fromisoformat(de_end).isoformat() if de_end else None
        except ValueError:
            days_eaten_end = None
        days_eaten_end = days_eaten_end or datetime.date.today().isoformat()
        days_eaten = _data_quality.foods_days_eaten(conn, days_eaten_end, days_eaten_n)
        meals90 = (_data_quality.meals_eaten_counts(conn, datetime.date.today().isoformat())
                   if order == "meals" else None)
    # Every list of foods: most meals in the last 90 days first, or by name.
    # "Foods: days eaten" keeps its own ranking (days, in the span chosen
    # there) unless by name is chosen.
    by = functools.partial(_data_quality.order_by_meals, counts=meals90)
    gap_rows = by(gap_rows)
    wet_dry = by(wet_dry)
    quality["food_issues"] = by(quality["food_issues"])
    missing_aa, missing_portions = by(missing_aa), by(missing_portions)
    missing_gi, gi_not_needed = by(missing_gi), by(gi_not_needed)
    generic_density, old_copies = by(generic_density), by(old_copies)
    quality["stale_amounts"] = by(quality["stale_amounts"], name_key="food_name")
    if meals90 is None:
        days_eaten = by(days_eaten)
    # A finished water backfill's outcome is shown once, then forgotten.
    water_run = _water_backfill.status()
    if not water_run["running"]:
        _water_backfill.clear_status()
    vitamin_k_run = _vitamin_k_repair.status()
    if not vitamin_k_run["running"]:
        _vitamin_k_repair.clear_status()
    # The problems that are new since the last visit (not in data_check_seen)
    # are listed at the top, in "New since your last check", until "Done with
    # these": kept in prefs, with their descriptions, so a reload or coming
    # back after fixing one still shows them (a fixed one marked fixed).
    # Not on a first ever visit: then everything is "new", and the lists are
    # the review.
    prefs = _load_prefs_file()
    new_rows = prefs.get("data_check_new") or []
    new_since = prefs.get("data_check_new_since")
    if prefs.get("data_check_last_seen"):
        listed = {k for r in new_rows for k in r.get("keys", [])}
        fresh = quality["keys"] - set(prefs.get("data_check_seen") or []) - listed
        added = _describe_problem_keys(quality, fresh)
        if added:
            if not new_rows:
                new_since = prefs.get("data_check_last_seen")
            new_rows = new_rows + added
            _save_prefs_file({"data_check_new": new_rows, "data_check_new_since": new_since})
    new_problems = [dict(r, fixed=not (set(r.get("keys", [])) & quality["keys"])) for r in new_rows]
    # Each food's use (recipes, meals, pantry), so one used nowhere can be
    # deleted from the box; "gone" once it's no longer in the Food Cache.
    with _db.get_db() as conn:
        usage = _data_quality.usage_counts(conn)
        cached = {r[0] for r in conn.execute("SELECT fdc_id FROM foods")}
    for r in new_problems:
        fid = r["fdc_id"] = _new_problem_fdc_id(r)
        if fid is not None:
            r["use"] = usage.get(fid, {"recipes": 0, "meals": 0, "pantry": 0, "total": 0})
            r["gone"] = fid not in cached
    # Opening this page counts as reviewing every current problem: the Home
    # page reminder only raises ones that appear after this (_data_check_reminder()).
    _save_prefs_file({"data_check_seen": sorted(quality["keys"]),
                      "data_check_last_seen": datetime.date.today().isoformat()})
    total = sum(len(v) for v in issues.values())
    return templates.TemplateResponse(request, "food_cache_db_check.html", {
        "new_problems":  new_problems,
        "new_since":     new_since,
        "issues": issues,
        "total": total,
        "repairable": total - len(issues["bad_json"]) - len(issues["deleted_subrecipe_refs"]),
        "repaired": repaired,
        "saved": saved,
        "zeroed": zeroed,
        "groups": _data_completeness.GROUPS,
        "checked": checked,
        "show_ignored": show_ignored,
        "gap_rows": gap_rows,
        "active_gap_count": sum(1 for r in gap_rows if r["active"]),
        "food_issue_rows": quality["food_issues"],
        "fixed_food": fixed_food,
        "fix_stale": fix_stale,
        "food_problem_count": sum(1 for r in quality["food_issues"]
                                  if any(i["severity"] == "problem" for i in r["issues"])),
        "stale_amounts": quality["stale_amounts"],
        "old_copies": old_copies,
        "missing_aa": missing_aa,
        "missing_portions": missing_portions,
        "missing_gi": missing_gi,
        "gi_not_needed": gi_not_needed,
        "gi_show_ignored": gi_show_ignored,
        "gi_asked": gi_asked,
        "gi_opt_out": _gi_opt_out(),
        "show_ignored_lists": show_ignored,
        "old_copy_days": _data_quality.OLD_COPY_DAYS,
        "amounts_fixed": amounts_fixed,
        "amounts_kept": amounts_kept,
        "generic_density": generic_density,
        "impact": _impact_pop(impact),
        "water_missing": water_missing,
        "wet_dry": wet_dry,
        "wet_dry_threshold": _water.WET_DRY_THRESHOLD_G,
        "water_run": water_run,
        "vitamin_k_unchecked": vitamin_k_unchecked,
        "vitamin_k_run": vitamin_k_run,
        "days_eaten": days_eaten,
        "days_eaten_asked": bool(de_days or de_end),
        "order": order,
        "meals90": meals90 or {},
        "meals_days": _data_quality.MEALS_EATEN_DAYS,
        "days_eaten_n": days_eaten_n,
        "days_eaten_end": days_eaten_end,
        "days_eaten_start": (datetime.date.fromisoformat(days_eaten_end)
                             - datetime.timedelta(days=days_eaten_n - 1)).isoformat(),
    })


@app.post("/food/cache/water-backfill", response_class=RedirectResponse)
def food_cache_water_backfill():
    """Start filling in USDA's water value for every USDA food lacking one
    (numa_app/services/water_backfill.py); progress shows on Foods → 9."""
    _water_backfill.start()
    return RedirectResponse("/food/cache/db-check#water-backfill", status_code=303)


@app.post("/food/cache/vitamin-k-repair", response_class=RedirectResponse)
def food_cache_vitamin_k_repair():
    """Start correcting the vitamin K of every USDA food cached before the
    2026-10-14 fix (numa_app/services/vitamin_k_repair.py); progress shows on
    Foods → 9."""
    _vitamin_k_repair.start()
    return RedirectResponse("/food/cache/db-check#vitamin-k-repair", status_code=303)


@app.post("/food/cache/db-check/completeness", response_class=RedirectResponse)
def food_cache_completeness_save(shown: list[str] = Form(default=[]),
                                       ignore: list[str] = Form(default=[]),
                                       zero: list[str] = Form(default=[]),
                                       back: str = Form("completeness")):
    """Save the Data Completeness table's "not needed" checkboxes. `shown`
    is every "fdc_id:group" cell the page displayed, so unchecking one
    removes its ignore; cells not on the page are left alone. Group "gi" (the
    no-GI list) sets the food's GI "don't prompt me" flag instead.

    `zero` ("has none (0)") cells record 0 for each of that group's missing
    values (data_completeness.group_none_keys — blanks only), then update the
    recipes and meals using the food."""
    wanted = set(ignore)
    zeroed = 0
    with _db.get_db() as conn:
        changed: set[int] = set()
        for cell in dict.fromkeys(zero):
            fid, _, group = cell.partition(":")
            if not fid.lstrip("-").isdigit() or cell not in shown:
                continue
            food = _db.get_cached_food(conn, int(fid))
            if not food:
                continue
            keys = _data_completeness.group_none_keys(json.loads(food["nutrients_json"] or "{}"), group)
            if keys:
                _db.merge_user_supplied_nutrients(conn, int(fid), {k: 0.0 for k in keys})
                changed.add(int(fid))
                zeroed += 1
        for fid in sorted(changed):
            _recipe_dcp.cascade_food_change(fid, conn)
        for cell in shown:
            fid, _, group = cell.partition(":")
            if not fid.lstrip("-").isdigit():
                continue
            if group == "gi":
                if _db.get_cached_food(conn, int(fid)):
                    _db.upsert_food_annotation(conn, int(fid), gi_no_prompt=1 if cell in wanted else 0)
            elif group in _data_completeness.GROUP_LABELS or group == _data_quality.PORTIONS_IGNORE_KEY:
                _db.set_food_data_ignore(conn, int(fid), group, cell in wanted)
    anchor = back if back in ("completeness", "missing-aa", "missing-portions", "missing-gi") else "completeness"
    return RedirectResponse(f"/food/cache/db-check?saved=1&zeroed={zeroed}#{anchor}", status_code=303)


@app.post("/food/cache/db-check/stale-amounts", response_class=RedirectResponse)
def food_cache_fix_stale_amounts(item: list[str] = Form(default=[]),
                                       portions_fdc_id: int | None = Form(default=None),
                                       action: str = Form(default="update")):
    """Set the ticked recipe ingredients / logged meal foods to the grams
    their typed volume or portion works out to now (data_quality.stale_amounts()),
    keeping what was typed — minus a bracketed gram figure ("1/3 c (42 gr)"),
    which would no longer be right. Recipes are recomputed (and their
    ancestors and meals flagged); meals are flagged stale and the reason
    logged. portions_fdc_id: sent from that food's Portions page, which this
    returns to instead of the Database check page.

    action="keep" instead keeps the ticked amounts' grams and rewrites them
    as a typed own weight (data_quality.keep_as_entered), so they are never
    listed again."""
    wanted = set(item)
    if portions_fdc_id is not None:
        back = f"/food/cache/{portions_fdc_id}/portions"
    else:
        back = "/food/cache/db-check"
    if action == "keep":
        with _db.get_db() as conn:
            rows = [a for a in _data_quality.stale_amounts(conn, fdc_id=portions_fdc_id, include_bracketed=True)
                    if f"{a['where']}:{a['item_id']}" in wanted]
            kept = sum(_data_quality.keep_as_entered(conn, a["where"], a["item_id"]) for a in rows)
        return RedirectResponse(f"{back}?amounts_kept={kept}#stale-amounts", status_code=303)
    with _db.get_db() as conn:
        stale = [a for a in _data_quality.stale_amounts(conn, fdc_id=portions_fdc_id, include_bracketed=True)
                 if f"{a['where']}:{a['item_id']}" in wanted]
        recipe_ids, meal_ids = set(), set()
        for a in stale:
            if a["where"] == "recipe":
                recipe_ids.update(_db.recipe_and_ancestors(conn, a["owner_id"]))
            else:
                meal_ids.add(a["owner_id"])
        meal_ids.update(_db.meals_using_recipes(conn, recipe_ids))
    if not stale:
        return RedirectResponse(f"{back}#stale-amounts", status_code=303)
    before = _impact_snapshot(sorted(recipe_ids), sorted(meal_ids))
    with _db.get_db() as conn:
        for a in stale:
            if a["where"] == "recipe":
                row = conn.execute("SELECT food_name, notes FROM recipe_ingredients WHERE id = ?",
                                   (a["item_id"],)).fetchone()
                if row:
                    _db.recipe_update_ingredient(conn, a["item_id"], a["now_g"], a["unit_after"],
                                                 row["food_name"], row["notes"])
            else:
                _db.meal_update_item(conn, a["item_id"], a["owner_id"], a["now_g"], a["unit_after"])
                _db.mark_meal_stale(conn, a["owner_id"])
                _db.log_meal_recalc(conn, [a["owner_id"]], f"{a['food_name']}: amount corrected")
        for rid in {a["owner_id"] for a in stale if a["where"] == "recipe"}:
            _recipe_dcp.recompute_recipe_dcp(rid, conn)
            _db.log_meal_recalc(conn, _db.meals_using_recipes(conn, _db.recipe_and_ancestors(conn, rid)),
                                "a recipe ingredient amount was corrected")
    after = _impact_snapshot(sorted(recipe_ids), sorted(meal_ids))
    token = _impact_store("Correcting " + (f"{len(stale)} amounts" if len(stale) != 1 else "that amount"),
                          before, after)
    return RedirectResponse(f"{back}?amounts_fixed={len(stale)}&impact={token}#stale-amounts",
                            status_code=303)


def _food_problems(conn, fdc_id: int | None = None) -> list[dict]:
    """data_quality.problems_by_food() with this install's settings: Foods →
    9's chosen nutrient groups, GI opt-out, water tracking."""
    return _data_quality.problems_by_food(
        conn, checked_groups=_load_prefs_file().get("data_check_groups", _data_completeness.DEFAULT_CHECKED),
        gi_opt_out=_gi_opt_out(), track_water=_track_water(), fdc_id=fdc_id)


_PROBLEM_SORTS = {"problems", "used", "name"}


def _fixed_food(conn, fdc_id: int) -> dict | None:
    """The just-corrected food and its newest correction, for the
    "Corrected …" note after a one-click fix (data-fix)."""
    if not fdc_id:
        return None
    food = _db.get_cached_food(conn, fdc_id)
    if not food:
        return None
    return {"fdc_id": fdc_id, "name": food["name"], "corrections": _db.food_corrections(conn, fdc_id)[:1]}


@app.get("/food/cache/problems", response_class=HTMLResponse)
def food_cache_problems_get(request: Request, show_all: bool | None = None, sort: str = "",
                            fixed: int = 0, fix_stale: int = 0):
    """Problems by food: every Foods → 9 check's findings, one entry per
    food (data_quality.problems_by_food). By default only foods with at
    least one problem; show_all adds foods with only suggestions or notes.
    fixed / fix_stale: the outcome of a one-click fix made here (data-fix)."""
    show_all = _resolve_bool_pref(show_all, "problems_by_food_show_all")
    sort = _resolve_sort(sort or None, "sort_problems_by_food", "problems", _PROBLEM_SORTS)
    with _db.get_db() as conn:
        rows = _food_problems(conn)
        fixed_food = _fixed_food(conn, fixed)
    total_foods = len(rows)
    with_problems = sum(1 for r in rows if r["problem_count"])
    if not show_all:
        rows = [r for r in rows if r["problem_count"]]
    if sort == "used":
        rows.sort(key=lambda r: (-r["use"]["total"], -r["problem_count"], r["name"].lower()))
    elif sort == "name":
        rows.sort(key=lambda r: r["name"].lstrip("* ").lower())
    return templates.TemplateResponse(request, "food_cache_problems.html", {
        "rows": rows, "show_all": show_all, "sort": sort,
        "total_foods": total_foods, "with_problems": with_problems,
        "improvement_only": total_foods - with_problems,
        "fixed_food": fixed_food, "fix_stale": fix_stale,
    })


@app.get("/food/cache/duplicates", response_class=HTMLResponse)
def food_cache_duplicates(request: Request, show_dismissed: int = 0, merged: int = 0,
                                dismissed: int = 0, impact: str = "", copied: int = 0,
                                pantry_merged: int = 0, deleted: int = 0):
    """Duplicate foods (data_quality.duplicate_groups), run on request from
    Foods → 9: for each group keep one (the others are replaced by it
    everywhere and deleted, after a review of anything they'd take with
    them) or mark the group "not duplicates". Also foods with more than one
    pantry entry (db.pantry_duplicate_groups), each merged into one."""
    with _db.get_db() as conn:
        groups = _data_quality.duplicate_groups(conn, include_dismissed=bool(show_dismissed))
        # Which Keep buttons go to the review step rather than straight to
        # the merge (so only those skip the "cannot be undone" confirm).
        for g in groups:
            ids = [f["fdc_id"] for f in g["foods"]]
            for f in g["foods"]:
                r = _data_quality.merge_review(conn, f["fdc_id"], ids, _EDIT_NUTRIENT_GROUPS)
                f["needs_review"] = bool(r["groups"] or r["portions"])
        pantry_groups = _db.pantry_duplicate_groups(conn)
    return templates.TemplateResponse(request, "food_duplicates.html", {
        "groups": groups, "show_dismissed": bool(show_dismissed),
        "merged": merged, "dismissed": dismissed, "impact": _impact_pop(impact),
        "copied": copied, "pantry_groups": pantry_groups, "pantry_merged": pantry_merged,
        "deleted": deleted,
    })


def _duplicate_group(conn, group_key: str) -> dict | None:
    return next((g for g in _data_quality.duplicate_groups(conn, include_dismissed=True)
                 if g["key"] == group_key), None)


@app.get("/food/cache/duplicates/review", response_class=HTMLResponse)
def food_cache_duplicates_review(request: Request, group_key: str = "", keep: int = 0):
    """Before keeping one of a group: the values and portions the others
    have that it lacks or has differently (data_quality.merge_review), each
    with a choice of which to keep. Nothing is written here."""
    with _db.get_db() as conn:
        group = _duplicate_group(conn, group_key)
        ids = [f["fdc_id"] for f in group["foods"]] if group else []
        if keep not in ids:
            return RedirectResponse("/food/cache/duplicates", status_code=303)
        review = _data_quality.merge_review(conn, keep, ids, _EDIT_NUTRIENT_GROUPS)
    kept = next(f for f in group["foods"] if f["fdc_id"] == keep)
    others = [f for f in group["foods"] if f["fdc_id"] != keep]
    return templates.TemplateResponse(request, "food_duplicates_review.html", {
        "group": group, "kept": kept, "others": others, **review,
    })


@app.post("/food/cache/duplicates/keep", response_class=RedirectResponse)
async def food_cache_duplicates_keep(request: Request):
    """Keep `keep`; every other food in the group is replaced by it in recipes,
    meals and pantry (db.merge_food_into) and deleted. The group must still
    match what the page showed, so a stale page can't merge the wrong foods.

    If the others have values or portions the kept food lacks or has
    differently, the merge waits for the review screen (reviewed=1): the
    values picked there ("pick_<key>" = the food to take it from) are copied
    into the kept food as the user's own, so a later USDA refresh won't
    quietly replace them, and ticked portions are added after its own."""
    form = await request.form()
    group_key = str(form.get("group_key") or "")
    try:
        keep = int(form.get("keep") or 0)
    except ValueError:
        keep = 0
    with _db.get_db() as conn:
        group = _duplicate_group(conn, group_key)
        ids = [f["fdc_id"] for f in group["foods"]] if group else []
        review = _data_quality.merge_review(conn, keep, ids, _EDIT_NUTRIENT_GROUPS) if keep in ids else None
    if keep not in ids or review is None:
        return RedirectResponse("/food/cache/duplicates", status_code=303)
    if (review["groups"] or review["portions"]) and form.get("reviewed") != "1":
        return RedirectResponse("/food/cache/duplicates/review?" + urlencode({"group_key": group_key, "keep": keep}),
                                status_code=303)
    chosen: dict[int, dict[str, float]] = {}
    for grp in review["groups"]:
        for f in grp["fields"]:
            pick = str(form.get(f"pick_{f['key']}") or "")
            opt = next((o for o in f["options"] if str(o["fdc_id"]) == pick), None)
            if opt is not None:
                chosen.setdefault(opt["fdc_id"], {})[f["key"]] = float(opt["value"])
    picked = set(form.getlist("portion"))
    additions = [p["portion"] for p in review["portions"] if p["id"] in picked]
    drop = [i for i in ids if i != keep]
    names = {f["fdc_id"]: f["name"] for f in group["foods"]}
    targets = _impact_targets(ids)
    before = _impact_snapshot(*targets)
    with _db.get_db() as conn:
        kept_name = _db.get_cached_food(conn, keep)["name"]
        for src, values in chosen.items():
            labels = [_usda.nutrient_label(k)[0] for k in values]
            _db.merge_user_supplied_nutrients(
                conn, keep, values, overwrite=True,
                notes=f"Merged from duplicate {names[src]} ({_food_id_short(src)}): {', '.join(labels)}")
            # An estimate on the copy stays an estimate here.
            est = _db.estimated_keys(conn, src)
            _db.update_estimated_keys(conn, keep, add=[k for k in values if k in est],
                                      remove=[k for k in values if k not in est])
        if additions:
            current = json.loads(_db.get_cached_food(conn, keep)["portions_json"] or "[]") or []
            _db.update_food_fields(conn, keep, portions=current + additions)
            _db.mark_user_edited(conn, keep)
        for d in drop:
            _db.merge_food_into(conn, keep, d)
        _recipe_dcp.cascade_food_change(keep, conn)
        _db.log_meal_recalc(conn, _db.meals_using_food(conn, keep),
                            f"duplicates of {kept_name} merged into it")
    token = _impact_store(f"Merging duplicates into {kept_name}", before, _impact_snapshot(*targets))
    copied = sum(len(v) for v in chosen.values()) + len(additions)
    return RedirectResponse(f"/food/cache/duplicates?merged={len(drop)}" + (f"&copied={copied}" if copied else "")
                            + (f"&impact={token}" if token else ""), status_code=303)


@app.post("/food/cache/duplicates/pantry", response_class=RedirectResponse)
def food_cache_duplicates_pantry(fdc_id: int = Form(...)):
    """Fold one food's pantry entries into one (db.pantry_merge_duplicates)."""
    with _db.get_db() as conn:
        removed = _db.pantry_merge_duplicates(conn, fdc_id)
    return RedirectResponse(f"/food/cache/duplicates?pantry_merged={removed}", status_code=303)


@app.post("/food/cache/duplicates/dismiss", response_class=RedirectResponse)
def food_cache_duplicates_dismiss(group_key: str = Form(...), next: str = Form(default="")):
    """Mark a duplicate group "not duplicates". `next` (a local path) returns
    elsewhere — the Problems by food page or a food's own page."""
    with _db.get_db() as conn:
        _db.dismiss_duplicate_group(conn, group_key)
    return RedirectResponse(_local_next(next, "/food/cache/duplicates?dismissed=1"), status_code=303)


@app.post("/food/{fdc_id}/data-ignore", response_class=RedirectResponse)
def food_data_ignore(fdc_id: int, group: str = Form(...), ignored: int = Form(1),
                           next: str = Form(default="")):
    """Mark (or unmark) one nutrient group not needed for this food, from
    its own page. Also takes data_quality.CALORIES_OK_KEY, "these calories
    are right", from the food's data-problem note; PORTIONS_IGNORE_KEY (no
    portion weights needed); and "gi", the food's GI "don't prompt me" flag,
    as the Foods → 9 lists save them — all three from Problems by food.
    `next` (a local path) returns to the page the button was on — a meal's
    or recipe's Missing Amino Acid Profiles section, Problems by food."""
    with _db.get_db() as conn:
        if _db.get_cached_food(conn, fdc_id):
            if group == "gi":
                _db.upsert_food_annotation(conn, fdc_id, gi_no_prompt=1 if ignored else 0)
            elif (group in _data_completeness.GROUP_LABELS or group == _data_quality.CALORIES_OK_KEY
                  or group == _data_quality.PORTIONS_IGNORE_KEY):
                _db.set_food_data_ignore(conn, fdc_id, group, bool(ignored))
    if next.startswith("/") and not next.startswith("//") and "\\" not in next:
        return RedirectResponse(next, status_code=303)
    return RedirectResponse(f"/food/{fdc_id}", status_code=303)


@app.post("/food/{fdc_id}/data-fix", response_class=RedirectResponse)
def food_data_fix(fdc_id: int, fix: str = Form(...), next: str = Form(default="")):
    """Apply one of Foods → 9's one-click fixes for a food data problem
    (data_quality.apply_fix: worked out again from the food as it is now,
    logged with its reason), then recalculate whatever uses the food.
    Returns to the list with a note saying what changed; fix_stale=1 when
    the problem had already gone or changed, so nothing was written.
    `next` (a local path, with any #anchor) returns somewhere else — the
    Problems by food page or the food's own page — with the same query."""
    with _db.get_db() as conn:
        applied = _data_quality.apply_fix(conn, fdc_id, fix)
        if applied:
            _recipe_dcp.cascade_food_change(fdc_id, conn)
    query = f"fixed={fdc_id}" if applied else "fix_stale=1"
    target = _local_next(next, "")
    if target:
        path, _, anchor = target.partition("#")
        return RedirectResponse(f"{path}{'&' if '?' in path else '?'}{query}" + (f"#{anchor}" if anchor else ""),
                                status_code=303)
    return RedirectResponse(f"/food/cache/db-check?{query}#calories", status_code=303)


@app.post("/food/{fdc_id}/data-gap", response_class=RedirectResponse)
def food_data_gap(fdc_id: int, key: str = Form(...), action: str = Form(...),
                        dcp: int = Form(0), next: str = Form(default="")):
    """One-click answers for a food on the no-data list under Top
    Contributors (`key` the ranked nutrient; dcp=1 for the DCP ranking):
    action "none" records "this food has none" as 0
    (data_completeness.none_keys — blank values only, never overwriting),
    "not_needed" / "needed" set or clear the food's per-nutrient ignore
    (data_completeness.ignore_key). Returns to `next`."""
    is_dcp = bool(dcp)
    next_url = _local_next(next, f"/food/{fdc_id}")
    if key not in _data_completeness.IGNORE_KEYS and not is_dcp:
        return RedirectResponse(next_url, status_code=303)
    with _db.get_db() as conn:
        food = _db.get_cached_food(conn, fdc_id)
        if not food:
            return RedirectResponse(next_url, status_code=303)
        if action == "none":
            nutrients = json.loads(food["nutrients_json"] or "{}")
            keys = _data_completeness.none_keys(nutrients, key, is_dcp=is_dcp)
            if keys:
                _db.merge_user_supplied_nutrients(conn, fdc_id, {k: 0.0 for k in keys})
                _recipe_dcp.cascade_food_change(fdc_id, conn)
        elif action in ("not_needed", "needed"):
            _db.set_food_data_ignore(conn, fdc_id, _data_completeness.ignore_key(key, is_dcp=is_dcp),
                                     action == "not_needed")
    return RedirectResponse(next_url, status_code=303)


@app.post("/food/cache/db-check/repair", response_class=RedirectResponse)
def food_cache_db_check_repair(category: str = Form(default="")):
    """category: one of db.REPAIRABLE_ISSUE_CATEGORIES to fix just that kind
    of problem, or "" (the "Remove all" button) to fix every repairable kind
    at once."""
    categories = {category} if category else None
    with _db.get_db() as conn:
        counts = _db.repair_db_integrity(conn, categories=categories)
    return RedirectResponse(f"/food/cache/db-check?repaired={sum(counts.values())}", status_code=303)


def _portion_amounts_review(fdc_id: int) -> dict:
    """Template context for the Portions page's "Amounts that no longer
    match" panel: this food's recipe and meal amounts entered as a volume or
    portion whose stored grams differ from what they work out to with the
    portions as they are now. Shown after every portion change (and on a plain
    visit while any remain), so a corrected cup weight leads straight to the
    amounts it affects. Recipe rows start ticked; logged meals (a past
    record) and bracketed-weight rows (the figure may be one the user
    weighed) start unticked."""
    with _db.get_db() as conn:
        rows = _data_quality.stale_amounts(conn, fdc_id=fdc_id, include_bracketed=True)
    for a in rows:
        a["ticked"] = a["where"] == "recipe" and not a["bracketed"]
    rows.sort(key=lambda a: (a["where"] != "recipe", a["bracketed"], a["owner_label"].lower()))
    return {"stale_amounts": rows}


# Portions page changes post, then redirect back to the page itself
# (POST-redirect-GET), so the address bar never sits on a POST-only URL —
# reloading /portions/edit was "Method Not Allowed". The outcome travels as a
# short key, looked up here, never as message text.
_PORTION_DONE = {"added": "Portion saved.", "updated": "Portion updated.",
                 "moved": "Portion order updated.", "removed": "Portion removed."}
_PORTION_ERRORS = {"gram": "Gram weight must be a positive number.",
                   "desc": "Description is required.",
                   "gone": "That portion no longer exists."}


def _portions_redirect(fdc_id: int, done: str = "", error: str | None = None) -> RedirectResponse:
    params = {"error": error} if error else ({"done": done} if done else {})
    return RedirectResponse(f"/food/cache/{fdc_id}/portions" + (f"?{urlencode(params)}" if params else ""),
                            status_code=303)


@app.get("/food/cache/{fdc_id}/portions", response_class=HTMLResponse)
def food_cache_portions_get(request: Request, fdc_id: int, amounts_fixed: int = 0,
                                  amounts_kept: int = 0,
                                  impact: str = "", done: str = "", error: str = ""):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/cache", status_code=303)
    portions = json.loads(cached["portions_json"] or "[]") or []
    return templates.TemplateResponse(request, "food_cache_portions.html", {
        "food":     {"fdc_id": cached["fdc_id"], "name": cached["name"]},
        "portions": portions,
        "saved":    done in _PORTION_DONE,
        "flash_message": _PORTION_DONE.get(done),
        "error":    _PORTION_ERRORS.get(error),
        "amounts_fixed": amounts_fixed,
        "amounts_kept": amounts_kept,
        "impact":   _impact_pop(impact),
        **_portion_amounts_review(fdc_id),
    })


@app.post("/food/cache/{fdc_id}/portions/add", response_class=HTMLResponse)
def food_cache_portions_add(
    request: Request,
    fdc_id: int,
    description: str = Form(...),
    gram_weight: str = Form(...),
):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/cache", status_code=303)
    portions = json.loads(cached["portions_json"] or "[]") or []
    error = None
    try:
        gw = float(gram_weight)
        if gw <= 0:
            raise ValueError
    except (ValueError, TypeError):
        error = "gram"
    desc = description.strip()
    if not desc:
        error = "desc"
    if not error:
        portions.append({"description": desc, "gram_weight": round(gw, 2)})
        with _db.get_db() as conn:
            _db.update_food_portions(conn, fdc_id, portions)
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    portions = json.loads(cached["portions_json"] or "[]") or []
    return _portions_redirect(fdc_id, done="added", error=error)


@app.post("/food/cache/{fdc_id}/portions/edit", response_class=HTMLResponse)
def food_cache_portions_edit(
    request: Request,
    fdc_id: int,
    portion_index: int = Form(...),
    description: str = Form(...),
    gram_weight: str = Form(...),
):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/cache", status_code=303)
    portions = json.loads(cached["portions_json"] or "[]") or []
    error = None
    gw = 0.0
    try:
        gw = float(gram_weight)
        if gw <= 0:
            raise ValueError
    except (ValueError, TypeError):
        error = "gram"
    desc = description.strip()
    if not desc:
        error = "desc"
    if not error and not 0 <= portion_index < len(portions):
        error = "gone"
    if not error:
        portions[portion_index] = {**portions[portion_index], "description": desc,
                                   "gram_weight": round(gw, 2)}
        with _db.get_db() as conn:
            _db.update_food_portions(conn, fdc_id, portions)
    return _portions_redirect(fdc_id, done="updated", error=error)


@app.post("/food/cache/{fdc_id}/portions/delete", response_class=HTMLResponse)
def food_cache_portions_delete(
    request: Request,
    fdc_id: int,
    portion_index: int = Form(...),
):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/cache", status_code=303)
    portions = json.loads(cached["portions_json"] or "[]") or []
    if 0 <= portion_index < len(portions):
        portions.pop(portion_index)
        with _db.get_db() as conn:
            _db.update_food_portions(conn, fdc_id, portions)
    return _portions_redirect(fdc_id, done="removed")


@app.post("/food/cache/{fdc_id}/portions/move", response_class=HTMLResponse)
def food_cache_portions_move(
    request: Request,
    fdc_id: int,
    portion_index: int = Form(...),
    direction: str = Form(...),
):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/cache", status_code=303)
    portions = json.loads(cached["portions_json"] or "[]") or []
    swap_with = portion_index - 1 if direction == "up" else portion_index + 1
    moved = 0 <= portion_index < len(portions) and 0 <= swap_with < len(portions)
    if moved:
        portions[portion_index], portions[swap_with] = portions[swap_with], portions[portion_index]
        with _db.get_db() as conn:
            _db.update_food_portions(conn, fdc_id, portions)
    return _portions_redirect(fdc_id, done="moved" if moved else "")


@app.post("/food/cache/{fdc_id}/refresh", response_class=HTMLResponse)
def food_cache_refresh(request: Request, fdc_id: int):
    """Re-fetch nutrients from USDA and replace all cached nutrient data."""
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/cache", status_code=303)
    if fdc_id < 0:
        return RedirectResponse(f"/food/cache?error=off_no_refresh", status_code=303)
    error = None
    try:
        detail = _usda.get_food_detail(fdc_id)
        new_nutrients = detail.get("nutrients", {})
        new_portions = detail.get("portions") or json.loads(cached["portions_json"] or "[]")
        with _db.get_db() as conn:
            _db.update_cached_food_profile(
                conn, fdc_id,
                name=detail.get("name") or cached["name"],
                nutrients=new_nutrients,
                data_type=detail.get("dataType") or cached["data_type"],
                brand=detail.get("brand") or cached["brand"],
                serving_size=detail.get("servingSize") or cached["serving_size"],
                serving_unit=detail.get("servingUnit") or cached["serving_unit"],
                portions=new_portions,
                notes=cached["notes"],
                user_drafted=False,
            )
            _recipe_dcp.cascade_food_change(fdc_id, conn)
    except Exception as exc:
        error = str(exc)
    if error:
        with _db.get_db() as conn:
            foods = _food_cache_rows(conn, _db.list_cached_foods(conn))
        return templates.TemplateResponse(request, "food_cache.html", {
            "foods":         foods,
            "q":             "",
            "sort":          "name",
            "show_archived": False,
            "refresh_error": f"Refresh failed for FDC {fdc_id}: {error}",
        })
    return RedirectResponse(f"/food/{fdc_id}?refreshed=1", status_code=303)


def _pantry_recipe_rows(conn) -> list[dict]:
    """My Pantry's Recipes on hand: each recipe with its serving (size as
    typed, and weight in grams, or None when NuMa can't weigh a serving) and
    its saved per-serving DCP. A recipe in the pantry needs a serving weight:
    without it, complement suggestions can't say how much of it to eat, so
    the page asks for one (recipes_no_weight)."""
    rows = []
    for r in _db.recipes_on_hand(conn):
        full = _db.recipe_get(conn, r["id"])
        rows.append({
            **dict(r),
            "serving_size": full["serving_size"] or "",
            "serving_g":    recipe_serving_grams(r["id"], conn),
            "dcp_g":        full["dcp_g"],
        })
    return rows


@app.get("/pantry", response_class=HTMLResponse)
def pantry_get(request: Request, added: str = "", linked: str = "",
                      link_id: int = 0, filter: str = "", sort: str | None = None,
                      show_archived: bool | None = None, archived: int = 0, restored: int = 0):
    show_archived = _resolve_bool_pref(show_archived, "show_archived_pantry")
    sort = _resolve_sort(sort, "sort_pantry", "meals90", set(_PANTRY_SORT_KEYS))
    with _db.get_db() as conn:
        rows = _db.pantry_list(conn, include_archived=show_archived)
        usage = _data_quality.usage_counts(conn)
        meals90 = _data_quality.meals_eaten_counts(conn, datetime.date.today().isoformat())
        ignores = _db.food_data_ignores(conn)
        track_water = _track_water()
        fdc_ids = [r["fdc_id"] for r in rows if r["fdc_id"]]
        annotations = _db.annotations_for_fdcids(conn, fdc_ids) if fdc_ids else {}
        items = []
        for r in rows:
            item = dict(r)
            cached = _db.get_cached_food(conn, r["fdc_id"]) if r["fdc_id"] else None
            nuts = json.loads(cached["nutrients_json"]) if cached and cached["nutrients_json"] else {}
            has_aa = _usda.has_confirmed_aa_data(nuts)
            ann = annotations.get(r["fdc_id"])
            pq = (_food_protein.food_protein_quality(
                      cached["name"], nuts, ann["diaas_estimate"] if ann else None, conn,
                      bool(cached["is_supplement"]))
                  if cached else {"diaas": None, "dcp_100g": None, "source": None})
            item.update({
                "data_type":   cached["data_type"] if cached else "",
                "has_aa":      has_aa,
                "gi":          ann["gi_estimate"] if ann else None,
                "gi_source":   _ann_source(ann),
                "diaas":       pq["diaas"],
                "dcp_100g":    pq["dcp_100g"],
                "pq_source":   pq["source"],
                "other_missing": (_other_nutrients(nuts, r["fdc_id"], ignores, cached["is_supplement"], track_water)
                                  if cached else None),
                "use":         usage.get(r["fdc_id"], {"recipes": 0, "meals": 0}),
                "meals90":     meals90.get(r["fdc_id"], 0) if r["fdc_id"] else 0,
            })
            items.append(item)
    items.sort(key=_PANTRY_SORT_KEYS[sort])

    # "Filter my pantry list" narrows the list below — separate from `search`,
    # which looks for new foods to add (cache + online sources). Every word must
    # appear in the name or notes; case-insensitive.
    all_items = items
    pantry_total = len(items)
    filter = filter.strip()
    if _typed_code(filter):
        items = [i for i in items if _typed_code(filter) == ("food", i["fdc_id"])]
    elif filter:
        match = _list_filter(filter)
        items = [i for i in items if match(i["food_name"], i["notes"] or "")]

    # Local matches render now; online ones fill in via /search-rows/pantry
    _rows_template, search_ctx = _screen_pantry(request.query_params, False)

    link_name = next((i["food_name"] for i in all_items if i["id"] == link_id), None) if link_id else None
    with _db.get_db() as conn:
        recipes_on_hand = _pantry_recipe_rows(conn)
        on_hand_ids = {r["id"] for r in recipes_on_hand}
        recipes_to_add = [{"id": r["id"], "name": r["name"], "code": f"R{r['id']}"} for r in _db.recipe_list(conn)
                          if r["id"] not in on_hand_ids]

    return templates.TemplateResponse(request, "pantry.html", {
        "items": items,
        "pantry_total": pantry_total,
        "filter": filter,
        "added": bool(added),
        "linked": bool(linked),
        **search_ctx,
        "link_id": link_id or None,
        "link_name": link_name,
        "show_archived": show_archived,
        "archived": archived,
        "source_filters": _SEARCH_SOURCE_FILTERS,
        "source_labels": _SEARCH_SOURCE_LABELS,
        "restored": restored,
        "sort": sort,
        "recipes_on_hand": recipes_on_hand,
        "recipes_no_weight": [r for r in recipes_on_hand if r["serving_g"] is None],
        "recipes_to_add": recipes_to_add,
    })


@app.post("/pantry/recipes/add", response_class=RedirectResponse)
def pantry_add_recipe(recipe_id: int = Form(0)):
    """My Pantry's "Add a recipe" picker: put a recipe in the pantry (a
    batch is made). The page then asks for a serving weight if it has none."""
    with _db.get_db() as conn:
        if recipe_id and _db.recipe_get(conn, recipe_id):
            _db.set_recipe_on_hand(conn, recipe_id, True)
    return RedirectResponse("/pantry#recipes-on-hand", status_code=303)


@app.post("/pantry/add", response_class=RedirectResponse)
def pantry_add(
    food_name: str = Form(...),
    notes: str = Form(""),
    fdc_id: str = Form(""),
    off_code: str = Form(""),
    link_id: str = Form(""),
    next: str = Form(""),
    search: str = Form(""),
):
    food_name = food_name.strip()
    # Where to land afterwards: Pantry by default, or back on the calling page
    # (the Food Cache's "Add to pantry" button). Local paths only.
    back = next if next.startswith("/") and not next.startswith("//") else ""
    notes = notes.strip() or None
    fdc_id_int: int | None = None
    try:
        fdc_id_int = int(fdc_id) if fdc_id.strip() else None
    except ValueError:
        pass
    link_id_int: int | None = None
    try:
        link_id_int = int(link_id) if link_id.strip() else None
    except ValueError:
        pass

    if fdc_id_int is not None:
        with _db.get_db() as conn:
            cached = _db.get_cached_food(conn, fdc_id_int)
        if not cached:
            try:
                detail = _fetch_uncached_food_detail(fdc_id_int, off_code)
                if detail:
                    with _db.get_db() as conn:
                        _db.cache_food(conn, fdc_id=detail["fdcId"], name=detail["name"],
                                       data_type=detail.get("dataType", ""),
                                       brand=detail.get("brand"),
                                       serving_size=detail.get("servingSize"),
                                       serving_unit=detail.get("servingUnit"),
                                       nutrients=detail.get("nutrients", {}),
                                       portions=detail.get("portions", []), category=detail.get("category"))
                        _recipe_dcp.cascade_food_change(detail["fdcId"], conn)
                    food_name = food_name or detail["name"]
            except Exception:
                pass

    result_flag = "added=1"
    if food_name:
        with _db.get_db() as conn:
            if link_id_int:
                existing = _db.pantry_get(conn, link_id_int)
                existing_notes = existing["notes"] if existing else None
                _db.pantry_update(conn, link_id_int, food_name, fdc_id_int, existing_notes)
                if fdc_id_int is not None:
                    # Linked to a food already in the pantry: one entry, not two.
                    _db.pantry_merge_duplicates(conn, fdc_id_int)
                result_flag = "linked=1"
            else:
                _db.pantry_add(conn, food_name, fdc_id=fdc_id_int, notes=notes)
    # A plain add keeps its search's results showing, so several can be
    # added in turn (each then reads "Already in pantry").
    if not back and result_flag == "added=1" and search.strip():
        result_flag += "&" + urlencode({"search": search.strip()})
    dest = back or f"/pantry?{result_flag}"
    if fdc_id_int is not None and _annotation_prompt_needed(fdc_id_int):
        from urllib.parse import quote
        return RedirectResponse(
            f"/food/annotate/{fdc_id_int}?next={quote(dest)}", status_code=303
        )
    return RedirectResponse(dest, status_code=303)


@app.post("/pantry/remove/{pantry_id}", response_class=RedirectResponse)
def pantry_remove(request: Request, pantry_id: int, next: str = Form("")):
    with _db.get_db() as conn:
        _db.pantry_remove(conn, pantry_id)
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": True})
    return RedirectResponse(_list_return(next, "/pantry"), status_code=303)


@app.post("/pantry/{pantry_id}/notes", response_class=RedirectResponse)
def pantry_notes(pantry_id: int, notes: str = Form(""), next: str = Form("")):
    """Change a pantry entry's note from its row on the Pantry list."""
    with _db.get_db() as conn:
        _db.pantry_set_notes(conn, pantry_id, notes[:1000])
    return RedirectResponse(_list_return(next, "/pantry"), status_code=303)


@app.post("/pantry/{pantry_id}/archive", response_class=RedirectResponse)
def pantry_archive(request: Request, pantry_id: int, next: str = Form("")):
    """Archive or restore a pantry entry — flips whichever state it's currently in."""
    with _db.get_db() as conn:
        row = _db.pantry_get(conn, pantry_id)
        if not row:
            if _is_ajax_row_action(request):
                return JSONResponse({"ok": False})
            return RedirectResponse(_list_return(next, "/pantry"), status_code=303)
        newly_archived = not row["archived"]
        _db.set_pantry_archived(conn, pantry_id, newly_archived)
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": True, "archived": newly_archived})
    flag = "archived=1" if newly_archived else "restored=1"
    return RedirectResponse(_list_return(next, "/pantry", flag), status_code=303)


@app.get("/food/custom-profiles", response_class=HTMLResponse)
def food_custom_profiles_get(request: Request, copy_q: str = Query(default=""),
                                    delete_blocked: int = 0, blocked_fdc_id: int | None = None,
                                    blocked_pantry: str = "",
                                    blocked_recipes: str = "", blocked_meals: str = ""):
    with _db.get_db() as conn:
        rows = _db.list_user_drafted_foods(conn)
        copy_results = []
        if copy_q.strip():
            copy_results = [dict(r) for r in _filtered_cached_foods(conn, copy_q)]
    foods = [dict(r) for r in rows]
    return templates.TemplateResponse(request, "food_custom_profiles.html", {
        "foods": foods,
        "copy_q": copy_q.strip(),
        "copy_results": copy_results,
        "copied": False,
        "delete_blocked": delete_blocked,
        "blocked_fdc_id":  blocked_fdc_id,
        "blocked_pantry":  [int(i) for i in blocked_pantry.split(",") if i],
        "blocked_recipes": [int(i) for i in blocked_recipes.split(",") if i],
        "blocked_meals":   [int(i) for i in blocked_meals.split(",") if i],
    })


@app.post("/food/custom-profiles/create", response_class=RedirectResponse)
def food_custom_profiles_create(name: str = Form(...)):
    name = name.strip()
    if not name:
        return RedirectResponse("/food/custom-profiles", status_code=303)
    with _db.get_db() as conn:
        fdc_id = _db.next_user_drafted_fdc_id(conn)
        _db.cache_food(
            conn,
            fdc_id=fdc_id,
            name=name,
            data_type="User Drafted",
            brand=None,
            serving_size=None,
            serving_unit=None,
            nutrients={},
            portions=[],
            user_drafted=True,
        )
    return RedirectResponse(f"/food/{fdc_id}", status_code=303)


@app.post("/food/custom-profiles/delete/{fdc_id}", response_class=RedirectResponse)
def food_custom_profiles_delete(fdc_id: int):
    """Refused if still referenced — see food_cache_delete()'s docstring for why."""
    with _db.get_db() as conn:
        refs = _db.food_references(conn, fdc_id)
        if refs["pantry"] or refs["recipes"] or refs["meals"]:
            params: dict[str, str] = {"delete_blocked": "1", "blocked_fdc_id": str(fdc_id)}
            if refs["pantry"]:
                params["blocked_pantry"] = ",".join(str(i) for i in refs["pantry"])
            if refs["recipes"]:
                params["blocked_recipes"] = ",".join(str(i) for i in refs["recipes"])
            if refs["meals"]:
                params["blocked_meals"] = ",".join(str(i) for i in refs["meals"])
            return RedirectResponse(f"/food/custom-profiles?{urlencode(params)}", status_code=303)
        _db.delete_cached_food(conn, fdc_id)
    return RedirectResponse("/food/custom-profiles", status_code=303)


_SOURCE_PICKER_FILTERS = (["cache"] + [key for key, _name in _STATIC_SOURCES]
                           + [key for key, _name, _fn in _LIVE_SOURCES])


def _ask_ai_context(fdc_id: int, nutrients: dict) -> dict:
    """Edit Custom Profile's "Ask Claude AI" box: the groups to choose from,
    and which of them this food is missing (less any marked not needed)."""
    with _db.get_db() as conn:
        ignored = _db.food_data_ignores(conn).get(fdc_id, set())
    return {
        "ai_groups":  list(_data_completeness.GROUP_LABELS.items()),
        "ai_missing": [_data_completeness.GROUP_LABELS[g]
                       for g in _data_completeness.active_gaps(nutrients, ignored)],
    }


@app.get("/food/custom-profiles/{fdc_id}/edit", response_class=HTMLResponse)
def food_custom_profiles_edit_get(request: Request, fdc_id: int,
                                        aa_applied: str = Query(default=""),
                                        nutrients_applied: str = Query(default="")):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/custom-profiles", status_code=303)
    # Local matches render now; online ones fill in via /search-rows/<picker>
    _t, aa = _SEARCH_SCREENS["aa-picker"](request.query_params, False, fdc_id)
    _t, nut = _SEARCH_SCREENS["nutrient-picker"](request.query_params, False, fdc_id)

    nutrients = json.loads(cached["nutrients_json"]) if cached["nutrients_json"] else {}
    field_groups = [
        {
            "name": group_name,
            "fields": [
                {"key": k, "label": label, "unit": unit, "value": nutrients.get(k, "")}
                for k, label, unit in fields
            ],
        }
        for group_name, fields in _EDIT_NUTRIENT_GROUPS
    ]
    return templates.TemplateResponse(request, "food_custom_edit.html", {
        "food": dict(cached),
        "field_groups": field_groups,
        "saved": False,
        "aa_source_q": aa["q"],
        "aa_source_results": aa["search_results"],
        "aa_search_pending": aa["search_pending"],
        "aa_applied": aa_applied,
        "aa_block_units": _entry_parse.AA_BLOCK_UNITS,
        "aa_source": aa["source"],
        "aa_omitted_sources": _omitted_source_labels(aa["source"], _SOURCE_PICKER_FILTERS),
        "nutrient_source_q": nut["q"],
        "nutrient_source_results": nut["search_results"],
        "nutrient_search_pending": nut["search_pending"],
        "nutrients_applied": nutrients_applied,
        "nutrient_source": nut["source"],
        "nutrient_omitted_sources": _omitted_source_labels(nut["source"], _SOURCE_PICKER_FILTERS),
        "source_filters": _SOURCE_PICKER_FILTERS,
        "source_labels": _SEARCH_SOURCE_LABELS,
        **_ask_ai_context(fdc_id, nutrients),
    })


def _custom_edit_response(request: Request, food: dict, values: dict, *, saved: bool,
                          impact=None, entry_errors=None, entry_notes=None, aa_block="",
                          aa_block_unit=""):
    """Render Edit Custom Profile after a save attempt. values: key -> what to
    show in each nutrient box (the stored figure after a save, or exactly
    what was typed when the save was refused)."""
    field_groups = [
        {
            "name": group_name,
            "fields": [
                {"key": k, "label": label, "unit": unit, "value": values.get(k, "")}
                for k, label, unit in fields
            ],
        }
        for group_name, fields in _EDIT_NUTRIENT_GROUPS
    ]
    return templates.TemplateResponse(request, "food_custom_edit.html", {
        "food": food,
        "field_groups": field_groups,
        "saved": saved,
        "impact": impact,
        "entry_errors": entry_errors or [],
        "entry_notes": entry_notes or [],
        "aa_block": aa_block,
        "aa_block_unit": aa_block_unit,
        "aa_block_units": _entry_parse.AA_BLOCK_UNITS,
        "aa_source_q": "",
        "aa_source_results": [],
        "aa_applied": "",
        "aa_source": _SOURCE_PICKER_FILTERS,
        "nutrient_source_q": "",
        "nutrient_source_results": [],
        "nutrients_applied": "",
        "nutrient_source": _SOURCE_PICKER_FILTERS,
        "source_filters": _SOURCE_PICKER_FILTERS,
        "source_labels": _SEARCH_SOURCE_LABELS,
        **_ask_ai_context(food["fdc_id"], json.loads(food.get("nutrients_json") or "{}")),
    })


@app.post("/food/custom-profiles/{fdc_id}/edit", response_class=HTMLResponse)
async def food_custom_profiles_edit_post(request: Request, fdc_id: int):
    """Save a custom profile. Every box is read by entry_parse: units are
    converted ("400 IU", "12 mg", "1046 kJ") and named in a note; anything
    that can't be read refuses the whole save and is named, with every box
    still holding what was typed — a typed value is never silently dropped."""
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        return RedirectResponse("/food/custom-profiles", status_code=303)
    form = await request.form()
    errors: list[str] = []
    notes_out: list[str] = []
    name = (form.get("name") or cached["name"]).strip() or cached["name"]
    serving_size: float | None = cached["serving_size"]
    srv_raw = (form.get("serving_size") or "").strip()
    if srv_raw:
        try:
            serving_size = _entry_parse.parse_number(srv_raw)
        except _entry_parse.EntryError as e:
            errors.append(f"Serving size: {e}")
    serving_unit = (form.get("serving_unit") or cached["serving_unit"] or "").strip() or None
    notes = (form.get("notes") or "").strip() or None
    labels = {k: label for _g, fields in _EDIT_NUTRIENT_GROUPS for k, label, _u in fields}
    nutrients: dict[str, float] = {}
    for key in _ALL_NUTRIENT_KEYS:
        raw = (form.get(key) or "").strip()
        if not raw:
            continue
        try:
            v, note = _entry_parse.parse_nutrient(key, raw, labels.get(key, key))
        except _entry_parse.EntryError as e:
            errors.append(str(e))
            continue
        if note:
            notes_out.append(note)
        if v is not None:
            nutrients[key] = v   # a typed 0 is a real zero; a blank box is "no data"
    aa_block = (form.get("aa_block") or "").strip()
    aa_block_unit = (form.get("aa_block_unit") or "").strip()
    if aa_block:
        aa_values, aa_notes, aa_errors = _entry_parse.parse_aa_block(
            aa_block, aa_block_unit, nutrients.get("protein_g"))
        errors.extend(aa_errors)
        notes_out.extend(aa_notes)
        if aa_values and not aa_errors:
            nutrients.update(aa_values)
            notes_out.append(f"{len(aa_values)} amino acid value(s) taken from the pasted table.")
    if errors:
        typed = {k: (form.get(k) or "") for k in _ALL_NUTRIENT_KEYS}
        food = dict(cached) | {"name": name, "serving_size": srv_raw or cached["serving_size"],
                               "serving_unit": serving_unit, "notes": notes}
        return _custom_edit_response(request, food, typed, saved=False, entry_errors=errors,
                                     aa_block=aa_block, aa_block_unit=aa_block_unit)
    portions_json = cached["portions_json"]
    portions: list[dict] = []
    if portions_json and portions_json != "null":
        portions = json.loads(portions_json)
    supp = _entry_parse.supplement_portion(serving_size, serving_unit)
    if supp and not any(str(p.get("description", "")).strip().lower() == supp["description"]
                        for p in portions):
        portions.append(supp)
        notes_out.append(f'Supplement mode: added the portion "{supp["description"]}", so logging '
                         f'"{supp["description"]}" (or "2 {supp["description"][2:]}s") adds exactly '
                         f"the amounts entered here.")
    impact_targets = _impact_targets([fdc_id])
    impact_before = _impact_snapshot(*impact_targets)
    with _db.get_db() as conn:
        renamed = _db.update_cached_food_profile(
            conn, fdc_id, name, nutrients,
            data_type=cached["data_type"] or "User Drafted",
            brand=cached["brand"],
            serving_size=serving_size,
            serving_unit=serving_unit,
            portions=portions,
            notes=notes,
            user_drafted=True,
        )
        if supp and not _supplements.is_supplement(cached):
            # Supplement mode makes it a supplement (supplements.py); unticking
            # the switch on its page is how to undo that.
            _db.set_food_is_supplement(conn, fdc_id, True)
            notes_out.append("Marked as a supplement: NuMa won't check it for calories, amino acids, GI "
                             "or portions, and its nutrients count as from supplements in your totals.")
        _recipe_dcp.cascade_food_change(fdc_id, conn)
    if renamed:
        notes_out.append(f"The new name was also copied to the {renamed} place(s) that use this "
                         f"food in your recipes, logged meals and pantry.")
    impact = _impact_pop(_impact_store(f"Saving {name}", impact_before, _impact_snapshot(*impact_targets)))
    with _db.get_db() as conn:
        updated = _db.get_cached_food(conn, fdc_id)
    nutrients_reload = json.loads(updated["nutrients_json"]) if updated["nutrients_json"] else {}
    return _custom_edit_response(request, dict(updated), nutrients_reload, saved=True,
                                 impact=impact, entry_notes=notes_out)


@app.post("/food/custom-profiles/{fdc_id}/copy-aa", response_class=RedirectResponse)
def food_custom_profiles_copy_aa(fdc_id: int, source_fdc_id: int = Form(...), off_code: str = Form("")):
    """Estimate this food's amino acid profile by scaling a source food's AA
    values to this food's own protein content (see numa_app/services/aa_estimate.py).
    Marks the target user_drafted=True, same as any other in-place edit."""
    with _db.get_db() as conn:
        target = _db.get_cached_food(conn, fdc_id)
        if not target:
            return RedirectResponse("/food/custom-profiles", status_code=303)

    try:
        source = _get_or_cache_source_food(source_fdc_id, off_code)
    except Exception:
        return RedirectResponse(
            f"/food/custom-profiles/{fdc_id}/edit?aa_applied=source_fetch_failed", status_code=303
        )

    target_nutrients = json.loads(target["nutrients_json"]) if target["nutrients_json"] else {}
    source_nutrients = json.loads(source["nutrients_json"]) if source["nutrients_json"] else {}
    updated, factor, err = _aa_estimate.estimate_aa(target_nutrients, source_nutrients)
    if err:
        return RedirectResponse(
            f"/food/custom-profiles/{fdc_id}/edit?aa_applied=error", status_code=303
        )

    portions_json = target["portions_json"]
    portions: list[dict] = json.loads(portions_json) if portions_json and portions_json != "null" else []
    note = _aa_estimate.source_note(source["name"], source_fdc_id, factor)
    with _db.get_db() as conn:
        _db.update_cached_food_profile(
            conn, fdc_id, target["name"], updated,
            data_type=target["data_type"] or "User Drafted",
            brand=target["brand"],
            serving_size=target["serving_size"],
            serving_unit=target["serving_unit"],
            portions=portions,
            notes=note,
            user_drafted=True,
        )
        _recipe_dcp.cascade_food_change(fdc_id, conn)
    return RedirectResponse(f"/food/custom-profiles/{fdc_id}/edit?aa_applied=ok", status_code=303)


@app.get("/food/custom-profiles/{fdc_id}/compare", response_class=RedirectResponse)
def food_custom_profiles_compare(fdc_id: int, pick: list[str] = Query(default=[]),
                                       return_to: str = Query(default="")):
    """The edit page's "Compare checked foods": open Compare with the profile
    being edited first, then each checked search result, and a button back.
    Each `pick` is "<fdc_id>|<off_code>". Compare fetches an uncached USDA food
    live, but has no way to reach the other external sources, so those are
    cached first, exactly as "Choose fields to copy" does; one that can't be
    fetched is left out rather than failing the whole comparison."""
    item_list: list[tuple[str, int]] = [("food", fdc_id)]
    skipped = 0
    for raw in pick:
        id_str, _, off_code = raw.partition("|")
        try:
            pick_id = int(id_str)
        except ValueError:
            continue
        if ("food", pick_id) in item_list:
            continue
        if len(item_list) >= _MAX_COMPARE_ITEMS:
            skipped += 1
            continue
        if pick_id <= 0:
            try:
                _get_or_cache_source_food(pick_id, off_code)
            except Exception:
                skipped += 1
                continue
        item_list.append(("food", pick_id))
    url = f"/compare?items={_compare_items_str(item_list)}"
    if skipped:
        url += (f"&error={skipped}+checked+food{'s' if skipped != 1 else ''}+left+out"
                f"+%E2%80%94+could+not+be+fetched%2C+or+over+the+{_MAX_COMPARE_ITEMS}-item+maximum")
    return RedirectResponse(_with_return(url, return_to or f"/food/custom-profiles/{fdc_id}/edit"),
                            status_code=303)


@app.get("/food/custom-profiles/{fdc_id}/copy-nutrients/select", response_class=HTMLResponse)
def food_custom_profiles_copy_nutrients_select(request: Request, fdc_id: int,
                                                       source_fdc_id: int = Query(...),
                                                       off_code: str = Query("")):
    """Let the user pick exactly which nutrient values to bring in from
    source_fdc_id, rather than an all-or-nothing whole-profile copy — the
    target food may only be missing a few fields (see copy-nutrients below).
    Only fields the source actually has a value for are offered."""
    with _db.get_db() as conn:
        target = _db.get_cached_food(conn, fdc_id)
        if not target:
            return RedirectResponse("/food/custom-profiles", status_code=303)

    try:
        source = _get_or_cache_source_food(source_fdc_id, off_code)
    except Exception:
        return RedirectResponse(
            f"/food/custom-profiles/{fdc_id}/edit?nutrients_applied=source_fetch_failed", status_code=303
        )

    source_nutrients = json.loads(source["nutrients_json"]) if source["nutrients_json"] else {}
    if not source_nutrients:
        return RedirectResponse(
            f"/food/custom-profiles/{fdc_id}/edit?nutrients_applied=error", status_code=303
        )

    target_nutrients = json.loads(target["nutrients_json"]) if target["nutrients_json"] else {}
    field_groups = []
    for group_name, fields in _EDIT_NUTRIENT_GROUPS:
        rows = [
            {
                "key":           k,
                "label":         label,
                "unit":          unit,
                "source_value":  source_nutrients[k],
                "target_value":  target_nutrients.get(k, ""),
            }
            for k, label, unit in fields if k in source_nutrients
        ]
        if rows:
            field_groups.append({"name": group_name, "fields": rows})

    return templates.TemplateResponse(request, "food_custom_copy_select.html", {
        "food":          dict(target),
        "source_name":   source["name"],
        "source_fdc_id": source_fdc_id,
        "off_code":      off_code,
        "field_groups":  field_groups,
    })


@app.post("/food/custom-profiles/{fdc_id}/copy-nutrients", response_class=RedirectResponse)
def food_custom_profiles_copy_nutrients(fdc_id: int, source_fdc_id: int = Form(...),
                                               off_code: str = Form(""), keys: list[str] = Form(default=[])):
    """Copy only the selected nutrient keys from source_fdc_id's per-100g
    values onto this profile, raw and unscaled — everything else already on
    this profile (selected-but-absent-from-source fields aside, which can't
    happen since /copy-nutrients/select only ever offers keys the source
    actually has) is left untouched. Independent of copy-aa: either can
    overwrite the other's fields where they overlap."""
    with _db.get_db() as conn:
        target = _db.get_cached_food(conn, fdc_id)
        if not target:
            return RedirectResponse("/food/custom-profiles", status_code=303)

    try:
        source = _get_or_cache_source_food(source_fdc_id, off_code)
    except Exception:
        return RedirectResponse(
            f"/food/custom-profiles/{fdc_id}/edit?nutrients_applied=source_fetch_failed", status_code=303
        )

    source_nutrients = json.loads(source["nutrients_json"]) if source["nutrients_json"] else {}
    selected_keys = [k for k in keys if k in _ALL_NUTRIENT_KEYS and k in source_nutrients]
    if not selected_keys:
        return RedirectResponse(
            f"/food/custom-profiles/{fdc_id}/edit?nutrients_applied=none_selected", status_code=303
        )

    target_nutrients = json.loads(target["nutrients_json"]) if target["nutrients_json"] else {}
    updated = dict(target_nutrients)
    for k in selected_keys:
        updated[k] = source_nutrients[k]

    field_labels = [label for group_name, fields in _EDIT_NUTRIENT_GROUPS for k, label, unit in fields
                    if k in selected_keys]
    portions_json = target["portions_json"]
    portions: list[dict] = json.loads(portions_json) if portions_json and portions_json != "null" else []
    note = _aa_estimate.copy_nutrients_note(source["name"], source_fdc_id, field_labels)
    with _db.get_db() as conn:
        _db.update_cached_food_profile(
            conn, fdc_id, target["name"], updated,
            data_type=target["data_type"] or "User Drafted",
            brand=target["brand"],
            serving_size=target["serving_size"],
            serving_unit=target["serving_unit"],
            portions=portions,
            notes=note,
            user_drafted=True,
        )
        _recipe_dcp.cascade_food_change(fdc_id, conn)
    return RedirectResponse(f"/food/custom-profiles/{fdc_id}/edit?nutrients_applied=ok", status_code=303)


def _duplicate_food_as_draft(conn, cached) -> int:
    """Create a new user-drafted food that's a nutrient-for-nutrient copy of
    an existing cached food, named "Copy of ...". Returns the new fdc_id."""
    new_id = _db.next_user_drafted_fdc_id(conn)
    nutrients = json.loads(cached["nutrients_json"]) if cached["nutrients_json"] else {}
    portions_json = cached["portions_json"]
    portions: list[dict] = []
    if portions_json and portions_json != "null":
        portions = json.loads(portions_json)
    _db.cache_food(
        conn,
        fdc_id=new_id,
        name=f"Copy of {cached['name']}",
        data_type="User Drafted",
        brand=cached["brand"],
        serving_size=cached["serving_size"],
        serving_unit=cached["serving_unit"],
        nutrients=nutrients,
        portions=portions,
        user_drafted=True,
    )
    _db.set_food_is_drink(conn, new_id, _water.is_drink(cached))
    return new_id


@app.post("/food/custom-profiles/copy/{fdc_id}", response_class=RedirectResponse)
def food_custom_profiles_copy(fdc_id: int):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
        if not cached:
            return RedirectResponse("/food/custom-profiles", status_code=303)
        new_id = _duplicate_food_as_draft(conn, cached)
    return RedirectResponse(f"/food/custom-profiles/{new_id}/edit", status_code=303)


@app.post("/food/custom-profiles/copy-from-search", response_class=RedirectResponse)
def food_custom_profiles_copy_from_search(fdc_id: int = Form(...), off_code: str = Form("")):
    """Shortcut from Food Search results: duplicate a search result as an
    editable custom-profile draft in one step, without a detour through the
    Custom Profiles page's own "copy a cached food as a draft" search box.
    Unlike copy/{fdc_id} above, the result may not be cached yet (a live
    USDA/OFF/etc. hit the user hasn't opened before), so it's fetched first
    same as pantry-add and meal-add-food do for uncached search results.
    Landing on the new draft's edit page, its AA-source search box is the
    next step for copying amino acid data from a different food (see
    numa_app/services/aa_estimate.py)."""
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        try:
            detail = _fetch_uncached_food_detail(fdc_id, off_code)
        except Exception:
            return RedirectResponse("/food/custom-profiles", status_code=303)
        with _db.get_db() as conn:
            _db.cache_food(
                conn, fdc_id=detail["fdcId"], name=detail["name"],
                data_type=detail.get("dataType", ""),
                brand=detail.get("brand"),
                serving_size=detail.get("servingSize"),
                serving_unit=detail.get("servingUnit"),
                nutrients=detail.get("nutrients", {}),
                portions=detail.get("portions", []), category=detail.get("category"),
            )
            _recipe_dcp.cascade_food_change(detail["fdcId"], conn)
            cached = _db.get_cached_food(conn, detail["fdcId"])

    with _db.get_db() as conn:
        new_id = _duplicate_food_as_draft(conn, cached)
    return RedirectResponse(f"/food/custom-profiles/{new_id}/edit", status_code=303)


def _missing_annotations(ann) -> list[str]:
    """Which of GI / DIAAS this food still has no estimate for and hasn't been
    told to stop asking about. Drives both whether to detour to the Annotate
    page after adding a food and what that page says is missing.

    A global GI opt-out removes GI from this list for every food, which is what
    makes the opt-out mean "stop asking me" rather than only "stop warning me
    about the reference table": _annotation_prompt_needed() is built on this, so
    a food lacking nothing but a GI value no longer interrupts an add."""
    ask_gi = not _gi_opt_out()
    if ann is None:
        return ["GI", "DIAAS"] if ask_gi else ["DIAAS"]
    missing = []
    if ask_gi and ann["gi_estimate"] is None and not ann["gi_no_prompt"]:
        missing.append("GI")
    if ann["diaas_estimate"] is None and not ann["diaas_no_prompt"]:
        missing.append("DIAAS")
    return missing


def _annotation_prompt_needed(fdc_id: int) -> bool:
    """True if adding this food should detour to the Annotate page: it is
    still missing a GI or DIAAS estimate the user hasn't suppressed prompts
    for, AND they haven't already saved the Annotate form for it. An estimate
    that's already stored is never prompted for again — it's edited from the
    GI/DIAAS cells on the add-food row, or from Annotate a Food.

    The "reviewed" half matters because the detour is all-or-nothing across
    both estimates: before it existed, saving a GI (even with "don't prompt
    me for a GI again" ticked) still left DIAAS unsettled, so the very same
    food kept interrupting every time it was added, and the page it landed
    on looked exactly like the GI prompt the user thought they had just
    dismissed. Saving the form now means "I have seen both and made my
    choices" — deliberately leaving one blank included. "Skip for now"
    saves nothing, so it still asks again next time."""
    with _db.get_db() as conn:
        ann = _db.get_food_annotation(conn, fdc_id)
    if ann is not None and ann["reviewed"]:
        return False
    return bool(_missing_annotations(ann))


@app.get("/food/annotate", response_class=HTMLResponse)
def food_annotate_list(request: Request, q: str = ""):
    with _db.get_db() as conn:
        rows = _filtered_cached_foods(conn, q)
        fdc_ids = [r["fdc_id"] for r in rows]
        annotations = _db.annotations_for_fdcids(conn, fdc_ids) if fdc_ids else {}

    foods = []
    for row in rows:
        ann = annotations.get(row["fdc_id"])
        foods.append({
            "fdc_id":    row["fdc_id"],
            "name":      row["name"],
            "data_type": row["data_type"] or "",
            "gi":        ann["gi_estimate"] if ann else None,
            "gi_source": _ann_source(ann),
            "diaas":     ann["diaas_estimate"] if ann else None,
        })
    return templates.TemplateResponse(request, "food_annotate.html", {
        "editing": False,
        "foods":   foods,
        "q":       q,
    })


@app.get("/food/annotate/{fdc_id}", response_class=HTMLResponse)
def food_annotate_edit_get(request: Request, fdc_id: int, saved: str = "", next: str = ""):
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
        ann = _db.get_food_annotation(conn, fdc_id)
    food_name = cached["name"] if cached else f"Food {fdc_id}"
    profile = _profile.load_profile()
    gi_default_population = profile.glucose_tolerance if profile and profile.glucose_tolerance else "both"
    return templates.TemplateResponse(request, "food_annotate.html", {
        "editing":   True,
        "fdc_id":    fdc_id,
        "food_name": food_name,
        "annotation": dict(ann) if ann else None,
        "missing":   _missing_annotations(ann),
        "saved":     bool(saved),
        "next":      next,
        "gi_default_population": gi_default_population,
        "gi_table":  _gi_lookup.active_table_info(),
        "gi_opt_out": _gi_opt_out(),
        "looks_uncooked": looks_uncooked(food_name),
    })


@app.get("/food/annotate/{fdc_id}/gi-lookup", response_class=JSONResponse)
def food_annotate_gi_lookup(fdc_id: int, q: str = "", population: str = "both"):
    if population not in ("normal", "impaired", "both"):
        population = "both"
    results = _gi_lookup.search(q, population=population, limit=8)
    # When no row is the food itself (only foods containing it), say so and
    # offer plain rows for its separate words as clearly-labeled stand-ins.
    direct = _gi_lookup.has_direct_match(q, results) if results else False
    stand_ins = [] if direct else _gi_lookup.stand_ins(
        q, population=population, exclude=tuple(r["name"] for r in results))
    return JSONResponse({"results": results, "direct_match": direct,
                         "stand_ins": stand_ins})


@app.post("/food/annotate/{fdc_id}", response_class=RedirectResponse)
def food_annotate_edit_post(
    fdc_id: int,
    gi_estimate:     str = Form(""),
    gi_source:       str = Form(""),
    diaas_estimate:  str = Form(""),
    diaas_source:    str = Form(""),
    prep_context:    str = Form(""),
    gi_no_prompt:    str = Form(""),
    diaas_no_prompt: str = Form(""),
    next:            str = Form(""),
):
    gi   = float(gi_estimate)    if gi_estimate.strip()    else None
    dias = float(diaas_estimate) if diaas_estimate.strip() else None
    prep = prep_context.strip() or None
    # gi_source is filled in by the reference-table lookup on the page (and
    # cleared by it if the GI box is then hand-edited), or typed by the user;
    # diaas_source is always typed. Both arrive as ordinary form text --
    # trimmed to a sane length before they are stored.
    src  = " ".join(gi_source.split())[:300] or None
    dsrc = " ".join(diaas_source.split())[:300] or None
    keep_gi_no_prompt = _gi_opt_out()
    with _db.get_db() as conn:
        if keep_gi_no_prompt:
            # The per-food "don't prompt me for a GI estimate" tick-box is not
            # rendered while the global opt-out is on, so the form cannot carry
            # its value -- and set_food_annotation() overwrites that column on
            # every save. Carry the stored value forward instead of letting an
            # absent checkbox clear a choice that matters again the moment the
            # opt-out is switched back off.
            existing = _db.get_food_annotation(conn, fdc_id)
            gi_no_prompt = bool(existing["gi_no_prompt"]) if existing else False
        _db.set_food_annotation(
            conn, fdc_id,
            gi_estimate=gi,
            gi_source=src,
            gi_no_prompt=bool(gi_no_prompt),
            diaas_estimate=dias,
            diaas_no_prompt=bool(diaas_no_prompt),
            prep_context=prep,
            diaas_source=dsrc,
        )
        # An annotation is an edit (owner's decision) — see foods.user_edited.
        if gi is not None or dias is not None or prep:
            _db.mark_user_edited(conn, fdc_id)
    if next:
        return RedirectResponse(next, status_code=303)
    return RedirectResponse(f"/food/annotate/{fdc_id}?saved=1", status_code=303)


@app.post("/food/annotate/{fdc_id}/skip-forever", response_class=RedirectResponse)
def food_annotate_skip_forever(fdc_id: int, next: str = Form("")):
    """Suppress future GI and DIAAS prompts for this food without touching any
    stored estimate. Both, because the button reads as "stop asking me about
    this food" — suppressing only one would keep the detour appearing."""
    with _db.get_db() as conn:
        _db.upsert_food_annotation(conn, fdc_id, gi_no_prompt=1, diaas_no_prompt=1)
    if next:
        return RedirectResponse(next, status_code=303)
    return RedirectResponse("/food/annotate", status_code=303)


@app.post("/food/annotate/{fdc_id}/clear", response_class=RedirectResponse)
def food_annotate_clear(fdc_id: int):
    with _db.get_db() as conn:
        _db.delete_food_annotation(conn, fdc_id)
    return RedirectResponse(f"/food/annotate/{fdc_id}", status_code=303)


# /food/{fdc_id} must be registered LAST among /food/* routes so literal paths win.
def _food_detail_context(
    fdc_id: int,
    amount: float,
    portion_str: str,
    ignore_complements: list[str],
    unignore: list[str],
    comp_sort: str | None = None,
    diaas_sort: str | None = None,
    anchor_name: list[str] | None = None,
    anchor_grams: list[str] | None = None,
    off_code: str = "",
    uncap: list[str] | None = None,
) -> dict:

    try:
        cached = _get_or_cache_source_food(fdc_id, off_code)
    except Exception as exc:
        return {"error": f"Could not load food {fdc_id}: {exc}"}
    nutrients = json.loads(cached["nutrients_json"]) if cached["nutrients_json"] else {}
    portions = json.loads(cached["portions_json"] or "[]") or []
    food = {
        "fdc_id":        cached["fdc_id"],
        "name":          cached["name"],
        "data_type":     cached["data_type"],
        "brand":         cached["brand"] or "",
        "serving_size":  cached["serving_size"],
        "serving_unit":  cached["serving_unit"] or "",
        "user_drafted":  bool(cached["user_drafted"]),
        "is_drink":      _water.is_drink(cached),
        "is_supplement": _supplements.is_supplement(cached),
        # "tablet" when it is in supplement mode (one unit = the internal 100 g)
        "supp_unit":     _supplements.unit_name(cached["serving_size"], cached["serving_unit"]),
        "water_estimated": (_water.WATER_KEY in nutrients and "estimated_keys_json" in cached.keys()
                            and _water.WATER_KEY in json.loads(cached["estimated_keys_json"] or "[]")),
        "notes":         (cached["notes"] or "").strip() if "notes" in cached.keys() else "",
        # The user's own notes (Notes → Your notes): a custom food's `notes`
        # are already theirs; any other food's are kept in `user_notes`.
        "user_notes":    ((cached["user_notes"] or "").strip()
                          if "user_notes" in cached.keys() else ""),
        "custom":        bool(cached["user_drafted"]) and fdc_id < 0,
    }

    # Resolve portion: free-form string takes priority over plain gram amount
    portion_error: str | None = None
    portion_label: str | None = None
    if portion_str.strip():
        parsed_g, parsed_label = _parse_portion_str(portion_str.strip(), portions, food["name"])
        if parsed_g is None:
            portion_error = parsed_label  # error message
            amount = 100.0
        else:
            amount = parsed_g if parsed_g > 0 else 100.0
            portion_label = parsed_label
    elif amount == 100.0 and food["is_supplement"] and food["supp_unit"]:
        portion_label = f"1 {food['supp_unit']}"   # a supplement reads per tablet, not per 100 g
    elif amount != 100.0 and portions:
        # A bare gram amount with no portion_str (e.g. a recipe/meal
        # ingredient's "view this food" link, which only passes the raw
        # gram total) can exactly match N of this food's defined portions.
        # That matters most for "piece" foods (tablet, egg, slice, …) whose
        # portion gram_weight is an internal scaling placeholder rather than
        # a literal weight — e.g. a user-drafted supplement's "1 tablet"
        # portion set to 100g purely so its per-100g-basis nutrients scale
        # to "1 tablet" correctly. Showing the raw figure there ("200 g")
        # reads as nonsense for something that's really "2 tablets". Recover
        # a portion-based label whenever the match is exact enough to be
        # intentional, not a coincidental round number.
        for _p in portions:
            _gw = _p.get("gram_weight") or 0
            if _gw <= 0:
                continue
            _multiple = amount / _gw
            if abs(_multiple - round(_multiple)) < 0.01:
                _n = round(_multiple)
                portion_label = _p["description"] if _n == 1 else f"{_n:g} × {_p['description']}"
                break

    # Scale nutrient display values; protein analysis uses per-100g ratios so stays unscaled
    display_nutrients = _usda.scale_nutrients(nutrients, amount) if amount != 100.0 else nutrients
    rda = _load_rda()
    optimal = _load_optimal()
    max_limits = _load_max_limits()
    # For RDA / Optimal % on food detail, scale the targets by the same portion factor
    rda_scaled: dict | None = None
    if rda and amount != 100.0:
        rda_scaled = {k: (v * (amount / 100.0), u, t) for k, (v, u, t) in rda.items()}
    optimal_scaled: dict | None = None
    if optimal and amount != 100.0:
        optimal_scaled = {k: (v * (amount / 100.0), u, t) for k, (v, u, t) in optimal.items()}
    antinutrient_flags = _usda.get_antinutrient_flags(food["name"])

    # Foundation fallback: protein present but no AA data — suggest a Foundation Foods search
    suggest_foundation: str | None = None
    if (nutrients.get("protein_g", 0) > 0 and not _usda.has_amino_acid_data(nutrients)
            and not food["is_supplement"]):
        suggest_foundation = food["name"].split(",")[0].strip()

    # No usable nutrient data at all (missing every proximate, even after the
    # abridged-format retry in get_food_detail()) — flag it rather than show
    # a silently blank nutrient table.
    missing_macros = not _usda.has_macro_data(nutrients)

    oxalate = _oxalate_info(food["fdc_id"], food["name"])
    oxalate_mg_portion: float | None = None
    if oxalate and amount and oxalate.get("mg_per_100g") is not None:
        oxalate_mg_portion = round(oxalate["mg_per_100g"] * amount / 100.0, 1)

    with _db.get_db() as conn:
        ann = _db.get_food_annotation(conn, fdc_id)
        data_ignored = _db.food_data_ignores(conn).get(fdc_id, set())
    # Nutrient groups this food has no data for (data_completeness.py), split
    # into ones still to deal with and ones the user marked not needed.
    # A supplement has no food gaps (supplements.py).
    _all_gaps = [] if _supplements.is_supplement(food) else _data_completeness.missing_groups(nutrients)
    data_gaps = [g for g in _all_gaps if g not in data_ignored]
    data_gaps_ignored = [g for g in _all_gaps if g in data_ignored]
    # Single nutrients marked not needed from a Top contributions by nutritional element no-data list.
    _labels = {k: label for _g, fs in _EDIT_NUTRIENT_GROUPS for k, label, _u in fs}
    data_nutrients_ignored = [(k, _labels.get(k, k)) for k in sorted(data_ignored, key=lambda k: _labels.get(k, k))
                              if k in _labels and k not in _data_completeness.GROUP_LABELS
                              and nutrients.get(k) is None]
    gi_estimate = ann["gi_estimate"] if ann else None
    gi_source   = (ann["gi_source"] if ann and "gi_source" in ann.keys() else None) \
                  if gi_estimate is not None else None

    # GL for the portion actually being analyzed. Both halves of the formula are
    # already here — the annotated GI and this portion's carbohydrate grams — so
    # showing only GI would leave the reader to do GI x carbs / 100 by hand on
    # the one page where portion experiments happen.
    gi_opt_out = _gi_opt_out()
    gl_100g = food_gl(food["name"], fdc_id, nutrients, 100.0, ann, gi_opt_out=gi_opt_out)
    gl_portion = food_gl(food["name"], fdc_id, nutrients, amount, ann, gi_opt_out=gi_opt_out)

    protein_section = _protein_section(food["name"], display_nutrients)
    # The food's own notes (food["notes"]) and Annotate's prep context, shown
    # at the head of its analysis and on its printout ("notes" section).
    food["prep_context"] = ((ann["prep_context"] or "").strip()
                            if ann and "prep_context" in ann.keys() else "")

    return {
        "food":               food,
        "amount":             amount,
        "portion_str":        portion_str.strip(),
        "portion_label":      portion_label,
        "portion_error":      portion_error,
        "portions":           portions,
        "nutrient_sections":  _nutrient_sections(display_nutrients, rda_scaled or rda,
                                                 optimal=optimal_scaled or optimal, max_limits=max_limits,
                                                 dcp_g=protein_section["dcp_g"] if protein_section else None),
        "dcp_missing_names":  [],
        # Protein but no usable amino acid data: no DCP row (or DIAAS) can be
        # worked out, so the Macronutrients table says why instead.
        "dcp_unavailable":    (display_nutrients.get("protein_g") or 0) > 0
                              and not (protein_section and protein_section["dcp_g"] is not None),
        "protein":            protein_section,
        "complements":        _food_complement_section(food["name"], display_nutrients, exclude_names=_effective_ignored(ignore_complements, unignore), comp_sort=comp_sort, diaas_sort=diaas_sort, anchor_overrides=_parse_anchor_overrides(anchor_name or [], anchor_grams or []), uncap_names=set(uncap or [])),
        "ignored_complements": sorted(_effective_ignored(ignore_complements, unignore)),
        # Only its daily DCP goal is used (the complement tables' "% daily
        # DCP goal" column); the unscaled rda, since the goal is per day.
        "protein_adequacy":   _protein_adequacy(display_nutrients, None, rda),
        "antinutrients":      antinutrient_flags,
        "has_profile":        rda is not None,
        "has_optimal":        bool(optimal),
        "has_ul":             bool(max_limits),
        "suggest_foundation": suggest_foundation,
        "missing_macros":     missing_macros,
        "data_gaps":          data_gaps,
        "data_gaps_ignored":  data_gaps_ignored,
        "data_nutrients_ignored": data_nutrients_ignored,
        "gap_labels":         _data_completeness.GROUP_LABELS,
        "no_nutrients":       not nutrients,
        "is_usda_food":       (_classify_food_id(fdc_id) or ("", ""))[1] == "USDA",
        "missing_core_macros": [lbl for k, lbl in (("calories", "calories"), ("protein_g", "protein"),
                                                   ("carbs_g", "carbohydrate"), ("fat_g", "fat"))
                                if k not in nutrients],
        "oxalate":            oxalate,
        "oxalate_mg_portion": oxalate_mg_portion,
        "gi_estimate":        gi_estimate,
        "gi_source":          gi_source,
        "diaas_estimate":     ann["diaas_estimate"] if ann else None,
        "diaas_source":       (ann["diaas_source"] if ann and ann["diaas_estimate"] is not None else None),
        "gl_100g":            gl_100g,
        "gl_portion":         gl_portion,
    }


@app.get("/food/{fdc_id}", response_class=HTMLResponse)
def food_detail(
    request: Request,
    fdc_id: int,
    amount: float = Query(default=100.0, gt=0),
    portion_str: str = Query(default=""),
    ignore_complements: list[str] = Query(default=[]),
    unignore: list[str] = Query(default=[]),
    comp_sort: str | None = None,
    diaas_sort: str | None = None,
    anchor_name: list[str] = Query(default=[]),
    anchor_grams: list[str] = Query(default=[]),
    from_context: str = Query(default=""),
    off_code: str = Query(default=""),
    uncap: list[str] = Query(default=[]),
):
    comp_sort = _resolve_sort(comp_sort, "sort_complements", "dcp", _COMP_SORT_MODES)
    diaas_sort = _resolve_sort(diaas_sort, "sort_diaas_improvers", "effect", _DIAAS_SORT_MODES)
    ctx = _food_detail_context(fdc_id, amount, portion_str, ignore_complements, unignore,
                                comp_sort=comp_sort, diaas_sort=diaas_sort,
                                anchor_name=anchor_name, anchor_grams=anchor_grams,
                                off_code=off_code, uncap=uncap)
    if "error" in ctx:
        return templates.TemplateResponse(request, "search.html", {
            "results": [], "query": "", "error": ctx["error"],
        })
    ctx["from_context"] = from_context if from_context in ("recipe", "meal") else ""
    ctx["incoming_applied"] = request.query_params.get("incoming_applied", "")
    ctx["impact"] = _impact_pop(request.query_params.get("impact", ""))
    with _db.get_db() as conn:
        ctx["food_problems"] = next(iter(_food_problems(conn, fdc_id)), None)
        ctx["fixed_food"] = _fixed_food(conn, fdc_id) if request.query_params.get("fixed") == str(fdc_id) else None
        ctx["fix_stale"] = request.query_params.get("fix_stale") == "1"
        ctx["calories_ok"] = _data_quality.CALORIES_OK_KEY in _db.food_data_ignores(conn).get(fdc_id, set())
        ctx["your_changes"] = _your_changes(conn, fdc_id)
        ctx["corrections"] = _db.food_corrections(conn, fdc_id)
        ctx["older_versions"] = _db.food_versions_of(conn, fdc_id)
        ctx["uses"] = _use_counts(_db.item_uses(conn, fdc_id=fdc_id))
        ctx["version_info"] = _db.food_version_info(fdc_id)
        if ctx["version_info"]:
            ctx["version_parent"] = _db.get_cached_food(conn, ctx["version_info"]["parent_fdc_id"])
            ctx["version_meal_items"] = conn.execute(
                "SELECT COUNT(*) FROM meal_items WHERE item_type = 'food' AND fdc_id = ?", (fdc_id,)).fetchone()[0]
    try:
        ctx["version_kept"] = int(request.query_params.get("version_kept", ""))
        ctx["version_moved"] = int(request.query_params.get("version_moved", "0"))
    except ValueError:
        ctx["version_kept"] = None
    return templates.TemplateResponse(request, "food_detail.html", ctx)


def _your_changes(conn, fdc_id: int) -> list[dict] | None:
    """The values the user changed on an outside-source food, each beside the
    source's own (db.food_edited_keys) — [{label, yours, original}] — or
    None when that isn't known (a custom food, or one edited before NuMa
    tracked values one by one)."""
    keys = _db.food_edited_keys(conn, fdc_id)
    if keys is None:
        return None
    row = _db.get_cached_food(conn, fdc_id)
    current = _db._food_state(row)
    source = _db.food_source(conn, fdc_id) or {}
    src_portions = {str(p.get("description", "")).strip().lower(): p for p in source.get("portions") or []}

    def _num(v, unit=""):
        if v in (None, ""):
            return "—"
        return f"{v:g}{(' ' + unit) if unit else ''}" if isinstance(v, (int, float)) else str(v)

    out = []
    for k in keys:
        if k.startswith(_db.PORTION_KEY_PREFIX):
            desc = k[len(_db.PORTION_KEY_PREFIX):]
            mine = next((p for p in current["portions"] if str(p.get("description", "")).strip() == desc), {})
            theirs = src_portions.get(desc.lower(), {})
            out.append({"label": f"Portion: {desc}", "yours": _num(mine.get("gram_weight"), "g"),
                        "original": _num(theirs.get("gram_weight"), "g") if theirs else "(not listed)"})
        elif k in ("serving_size", "serving_unit"):
            out.append({"label": "Serving size" if k == "serving_size" else "Serving unit",
                        "yours": _num(current.get(k)), "original": _num(source.get(k))})
        else:
            label, unit = _usda.nutrient_label(k)
            out.append({"label": label, "yours": _num(current["nutrients"].get(k), unit),
                        "original": _num((source.get("nutrients") or {}).get(k), unit)})
    return out


def _local_next(next_url: str, fallback: str) -> str:
    """A post-action destination, only ever a path inside numa."""
    next_url = (next_url or "").strip()
    if not next_url.startswith("/") or next_url.startswith("//") or "\\" in next_url:
        return fallback
    return next_url


@app.get("/food/{fdc_id}/review-incoming", response_class=HTMLResponse)
def food_review_incoming(request: Request, fdc_id: int, source: str = "usda",
                               source_fdc_id: int | None = None, off_code: str = "",
                               next: str = ""):
    """One review screen for incoming data (incoming_review.py): a fresh USDA
    copy of this food (source=usda, the Refresh buttons) or another food's
    values (source=food, Fill in nutrients from another food). Nothing is
    written here; the incoming values ride along in the form so the apply
    step writes exactly what was reviewed."""
    next = _local_next(next, f"/food/{fdc_id}")
    with _db.get_db() as conn:
        target = _db.get_cached_food(conn, fdc_id)
    if not target:
        return RedirectResponse(next, status_code=303)
    target_nutrients = json.loads(target["nutrients_json"]) if target["nutrients_json"] else {}
    target_portions = json.loads(target["portions_json"] or "[]") or []
    is_custom = _db.is_custom_food_id(fdc_id)
    edited = bool(target["user_edited"])
    with _db.get_db() as conn:
        estimated = _db.estimated_keys(conn, fdc_id)
    ctx = {"food": dict(target), "source": source, "next": next, "error": None,
           "source_name": "", "source_fdc_id": source_fdc_id, "off_code": off_code,
           "aa_note": None, "aa_alt": {}}
    incoming: dict = {}
    if source == "food":
        if source_fdc_id is None or source_fdc_id == fdc_id:
            return RedirectResponse(next, status_code=303)
        try:
            src = _get_or_cache_source_food(source_fdc_id, off_code)
            incoming = {"nutrients": json.loads(src["nutrients_json"]) if src["nutrients_json"] else {},
                        "name": src["name"]}
            ctx["source_name"] = src["name"]
        except Exception as exc:
            ctx["error"] = f"Couldn't fetch that food's details: {exc}"
        prefer_incoming = False
    else:
        source = ctx["source"] = "usda"
        if fdc_id <= 0:
            ctx["error"] = "Only foods from USDA can be refreshed from USDA."
        else:
            try:
                detail = _usda.get_food_detail(fdc_id)
                incoming = {"nutrients": detail.get("nutrients", {}) or {},
                            "name": detail.get("name") or "", "brand": detail.get("brand") or "",
                            "data_type": detail.get("dataType") or "",
                            "serving_size": detail.get("servingSize"),
                            "serving_unit": detail.get("servingUnit") or "",
                            "portions": detail.get("portions") or []}
                ctx["source_name"] = "USDA (fresh copy)"
                ctx["usda_data_type"] = incoming["data_type"]
                ctx["usda_brand"] = incoming["brand"]
            except Exception as exc:
                ctx["error"] = f"Couldn't reach USDA: {exc}"
        prefer_incoming = not edited and not is_custom
    # Which values are the user's own (db.food_edited_keys): known for any
    # food with a source copy. Then default ticks go value by value — USDA's
    # update to a value you never touched is ticked, your own value isn't.
    mine: set[str] | None = None
    if source == "usda" and not ctx["error"] and not is_custom:
        with _db.get_db() as conn:
            _keys = _db.food_edited_keys(conn, fdc_id)
            ctx["edits_left"] = _db.edits_left_after_full_refresh(conn, fdc_id, incoming)
            # A value one of Foods → 9's fixes set: the screen says so, with why.
            ctx["corrected"] = {c["key"]: c["reason"] for c in _db.food_corrections(conn, fdc_id)}
        mine = set(_keys) if _keys is not None else None
    ctx["edits_known"] = mine is not None
    compare_to = incoming.get("nutrients", {}) if not ctx["error"] else {}
    if source == "food" and not ctx["error"]:
        # Amino acids from another food are scaled to protein, never raw:
        # to this food's protein, or the incoming protein if that is ticked
        # too (aa_alt — the screen swaps to those values live).
        raw = incoming["nutrients"]
        aa_keys = [k for k in raw if k.startswith("aa_")]
        if aa_keys and _usda.has_amino_acid_data(raw):
            own_scaled, _f = _aa_estimate.scaled_aa(raw, target_nutrients.get("protein_g"))
            inc_scaled, _f2 = _aa_estimate.scaled_aa(raw, raw.get("protein_g"))
            compare_to = {k: v for k, v in raw.items() if not k.startswith("aa_")}
            if own_scaled:
                compare_to.update(own_scaled)
                ctx["aa_note"] = (f"Amino acids are scaled to this food's protein "
                                  f"({target_nutrients.get('protein_g')} g per 100 g), not copied raw.")
            elif inc_scaled:
                compare_to.update(inc_scaled)
                ctx["aa_note"] = ("This food has no protein value yet, so amino acids are scaled to "
                                  f"{ctx['source_name']}'s protein — tick Protein too, or they can't be written.")
            else:
                ctx["aa_note"] = "Amino acids can't be copied: neither food has a protein value to scale by."
            ctx["aa_alt"] = inc_scaled if own_scaled else {}
            has_some = any(not _data_completeness.is_blank(k, target_nutrients) for k in aa_keys)
            missing_some = any(_data_completeness.is_blank(k, target_nutrients) for k in aa_keys)
            if has_some and missing_some:
                ctx["aa_note"] += (" This food already has some amino acid values: filling only the"
                                   " missing ones mixes two sources, which can skew its profile a little.")
        elif aa_keys:
            compare_to = {k: v for k, v in raw.items() if not k.startswith("aa_")}
    if not ctx["error"]:
        review = _incoming_review.nutrient_review(target_nutrients, compare_to,
                                                  _EDIT_NUTRIENT_GROUPS, prefer_incoming=prefer_incoming,
                                                  estimated=estimated if source == "usda" else frozenset(),
                                                  mine=mine)
        ctx.update(review)
        ctx["meta_rows"] = (_incoming_review.meta_review(dict(target), incoming, prefer_incoming=prefer_incoming,
                                                         mine=mine, name_mine=bool(target["name_by_user"]))
                            if source == "usda" else [])
        ctx["portion_rows"] = (_incoming_review.new_portions(target_portions, incoming.get("portions"))
                               if source == "usda" else [])
        ctx["incoming_json"] = json.dumps(incoming)
        if source == "usda":
            ctx["today"] = datetime.date.today().isoformat()
            with _db.get_db() as conn:
                ctx["meal_items_before_today"] = _db.meal_items_before(conn, fdc_id, ctx["today"])
        ctx["edited"] = edited
        ctx["prefer_incoming"] = prefer_incoming
    return templates.TemplateResponse(request, "food_review_incoming.html", ctx)


@app.post("/food/{fdc_id}/review-incoming", response_class=RedirectResponse)
async def food_review_incoming_apply(request: Request, fdc_id: int):
    """Write the values ticked on the review screen. Nutrients go in through
    merge_user_supplied_nutrients (only the ticked keys, other values left
    alone); descriptive fields through update_food_fields; incoming portions
    are appended, never replacing the food's own. A fill from another food
    is the user's edit; a USDA refresh makes USDA's fresh copy the food's
    source copy (db.rebase_food_source), so user-edited then means exactly
    "some value still differs from USDA's"."""
    form = await request.form()
    source = "food" if form.get("source") == "food" else "usda"
    next_url = _local_next(form.get("next") or "", f"/food/{fdc_id}")
    try:
        incoming = json.loads(form.get("incoming_json") or "{}")
    except ValueError:
        incoming = {}
    inc_nutrients = incoming.get("nutrients") or {}
    chosen: dict[str, float] = {}
    for key in form.getlist("keys"):
        if key in _ALL_NUTRIENT_KEYS and key in inc_nutrients:
            try:
                chosen[key] = float(inc_nutrients[key])
            except (TypeError, ValueError):
                pass
    fields: dict = {}
    if source == "usda":
        for key in form.getlist("meta"):
            if key in dict(_incoming_review.META_FIELDS) and incoming.get(key) not in (None, ""):
                fields[key] = incoming[key]
    impact_targets = _impact_targets([fdc_id]) if chosen else ([], [])
    impact_before = _impact_snapshot(*impact_targets) if chosen else {}
    # "Keep the current version for past meals": before anything is written,
    # the food's values as they are become an older version that meals
    # dated before keep_before now point at (db.create_food_version).
    keep_before = (form.get("keep_before") or "").strip() if form.get("keep_version") else ""
    if keep_before:
        try:
            keep_before = datetime.date.fromisoformat(keep_before).isoformat()
        except ValueError:
            keep_before = ""
    kept = None
    with _db.get_db() as conn:
        target = _db.get_cached_food(conn, fdc_id)
        if not target:
            return RedirectResponse(next_url, status_code=303)
        if source == "usda" and keep_before and (chosen or form.getlist("meta") or form.getlist("portions")):
            kept = _db.create_food_version(conn, fdc_id, keep_before)
        if source == "usda":
            current_portions = json.loads(target["portions_json"] or "[]") or []
            offered = _incoming_review.new_portions(current_portions, incoming.get("portions"))
            picked = {d.strip().lower() for d in form.getlist("portions")}
            additions = [p for p in offered if str(p.get("description", "")).strip().lower() in picked]
            if additions:
                fields["portions"] = current_portions + additions
        note = None
        if source == "food" and chosen:
            # Re-scale ticked amino acids here, never trusting the screen:
            # to the incoming protein if Protein is ticked, else this food's.
            current = json.loads(target["nutrients_json"]) if target["nutrients_json"] else {}
            aa_chosen = [k for k in chosen if k.startswith("aa_")]
            notes = []
            if aa_chosen:
                protein_after = chosen.get("protein_g", current.get("protein_g"))
                scaled, factor = _aa_estimate.scaled_aa(inc_nutrients, protein_after)
                for k in aa_chosen:
                    if k in scaled:
                        chosen[k] = scaled[k]
                    else:
                        del chosen[k]
                if scaled and any(k in chosen for k in aa_chosen):
                    notes.append(_aa_estimate.source_note(incoming.get("name") or "another food",
                                                          form.get("source_fdc_id") or None, factor))
            labels = [label for _g, fs in _EDIT_NUTRIENT_GROUPS for k, label, _u in fs
                      if k in chosen and not k.startswith("aa_")]
            if labels:
                notes.insert(0, _aa_estimate.copy_nutrients_note(incoming.get("name") or "another food",
                                                                 form.get("source_fdc_id") or None, labels))
            note = "  |  ".join(notes) or None
        if chosen:
            _db.merge_user_supplied_nutrients(conn, fdc_id, chosen, overwrite=True, notes=note,
                                              mark_edited=(source == "food"))
            # From another food, every value (scaled amino acids too) is the
            # user's edit, as if typed: not marked estimated, so a Refresh
            # from USDA keeps it unless they tick USDA's (owner's decision,
            # 2026-12-06). A "calories"/"water_g" mark means NuMa works the
            # figure out from the macros: the next save would re-work a
            # copied one. USDA's own values are measured: they clear the mark.
            if source == "usda":
                _db.update_estimated_keys(conn, fdc_id, remove=chosen.keys())
        if fields:
            _db.update_food_fields(conn, fdc_id, **fields)
        if source == "usda":
            # Whatever was or wasn't taken, USDA's fresh copy is now the
            # source copy edits are measured against — so taking all of it
            # ends user-edited status, keeping some of your own doesn't.
            _db.rebase_food_source(conn, fdc_id, incoming)
        if chosen or fields:
            _recipe_dcp.cascade_food_change(fdc_id, conn)
    count = len(chosen) + len(fields) - ("portions" in fields) + len(additions if source == "usda" else [])
    impact = ""
    if chosen:
        impact = _impact_store(f"Updating {target['name']}", impact_before, _impact_snapshot(*impact_targets))
    if next_url == f"/food/{fdc_id}":
        next_url += f"?incoming_applied={count}" + (f"&impact={impact}" if impact else "")
        if kept:
            next_url += f"&version_kept={kept['fdc_id']}&version_moved={kept['meal_items']}"
    return RedirectResponse(next_url, status_code=303)


@app.post("/food/{fdc_id}/fill-from-many", response_class=RedirectResponse)
async def food_fill_from_many(request: Request, fdc_id: int):
    """Compare's fill mode (opened from Fill in nutrients from another food):
    each nutrient row's choice names the food to take that value from
    ("pick_<key>" = its fdc_id; blank keeps this food's own), so one click
    can take protein from one food and water from another (2026-12-01).
    Written as review-incoming's fill from a food writes: amino acids scaled
    to protein (the chosen protein if one was picked, else this food's),
    none marked estimated (the user's edits, as in review-incoming), and a note per source food."""
    form = await request.form()
    next_url = _local_next(form.get("next") or "", f"/food/{fdc_id}")
    picks: dict[int, list[str]] = {}
    extra_picks: dict[str, int] = {}   # "gi" / "diaas" -> source fdc_id
    for name, value in form.multi_items():
        key = name[5:] if name.startswith("pick_") else ""
        if not (str(value).lstrip("-").isdigit() and int(value) != fdc_id):
            continue
        if key in _ALL_NUTRIENT_KEYS:
            picks.setdefault(int(value), []).append(key)
        elif key in ("gi", "diaas"):
            extra_picks[key] = int(value)
    with _db.get_db() as conn:
        target = _db.get_cached_food(conn, fdc_id)
    if not target:
        return RedirectResponse(next_url, status_code=303)
    gi_diaas_written = _fill_gi_diaas_from(fdc_id, extra_picks) if extra_picks else 0
    sources: dict[int, tuple[str, dict]] = {}
    for sid in picks:
        try:
            src = _get_or_cache_source_food(sid)
        except Exception:
            continue
        sources[sid] = (src["name"], json.loads(src["nutrients_json"]) if src["nutrients_json"] else {})
    current = json.loads(target["nutrients_json"]) if target["nutrients_json"] else {}
    chosen: dict[str, float] = {}
    for sid, keys in picks.items():
        if sid not in sources:
            continue
        for k in keys:
            if not k.startswith("aa_") and isinstance(sources[sid][1].get(k), (int, float)):
                chosen[k] = float(sources[sid][1][k])
    protein_after = chosen.get("protein_g", current.get("protein_g"))
    notes: list[str] = []
    for sid, keys in picks.items():
        if sid not in sources:
            continue
        name, nuts = sources[sid]
        aa_keys = [k for k in keys if k.startswith("aa_")]
        if aa_keys:
            scaled, factor = _aa_estimate.scaled_aa(nuts, protein_after)
            took = [k for k in aa_keys if k in scaled]
            for k in took:
                chosen[k] = scaled[k]
            if took:
                notes.append(_aa_estimate.source_note(name, sid, factor))
        labels = [label for _g, fs in _EDIT_NUTRIENT_GROUPS for k, label, _u in fs
                  if k in keys and k in chosen and not k.startswith("aa_")]
        if labels:
            notes.append(_aa_estimate.copy_nutrients_note(name, sid, labels))
    if not chosen:
        if gi_diaas_written and next_url == f"/food/{fdc_id}":
            next_url += f"?incoming_applied={gi_diaas_written}"
        return RedirectResponse(next_url, status_code=303)
    impact_targets = _impact_targets([fdc_id])
    impact_before = _impact_snapshot(*impact_targets)
    with _db.get_db() as conn:
        _db.merge_user_supplied_nutrients(conn, fdc_id, chosen, overwrite=True,
                                          notes="  |  ".join(notes) or None, mark_edited=True)
        _recipe_dcp.cascade_food_change(fdc_id, conn)
    impact = _impact_store(f"Updating {target['name']}", impact_before, _impact_snapshot(*impact_targets))
    if next_url == f"/food/{fdc_id}":
        next_url += (f"?incoming_applied={len(chosen) + gi_diaas_written}"
                     + (f"&impact={impact}" if impact else ""))
    return RedirectResponse(next_url, status_code=303)


def _fill_gi_diaas_from(fdc_id: int, picks: dict[str, int]) -> int:
    """Compare's fill mode, GI and DIAAS: copy each picked one ("gi" /
    "diaas" -> source fdc_id) into this food's annotation as its own figure,
    its source saying where it was copied from (and the source's own
    source, if it had one). Returns how many were written. An edit, like
    any annotation (food_annotate_edit_post)."""
    written = {}
    for key, sid in picks.items():
        try:
            src = _get_or_cache_source_food(sid)
        except Exception:
            continue
        with _db.get_db() as conn:
            nuts = json.loads(src["nutrients_json"]) if src["nutrients_json"] else {}
            info = _food_gi_diaas(conn, sid, src["name"], nuts)
        value = info[key]
        if value is None:
            continue
        origin = info["gi_source"] if key == "gi" else info["diaas_source"]
        note = (f"Copied from {src['name']} (#{sid}){': ' + origin if origin else ''}, "
                f"{datetime.date.today().isoformat()}")[:300]
        written[key] = (float(value), note)
    if not written:
        return 0
    with _db.get_db() as conn:
        kw = {}
        if "gi" in written:
            kw.update(gi_estimate=written["gi"][0], gi_source=written["gi"][1])
        if "diaas" in written:
            kw.update(diaas_estimate=written["diaas"][0], diaas_source=written["diaas"][1])
        _db.upsert_food_annotation(conn, fdc_id, **kw)
        _db.mark_user_edited(conn, fdc_id)
        _recipe_dcp.cascade_food_change(fdc_id, conn)
    return len(written)


@app.get("/food/{fdc_id}/fill-from", response_class=HTMLResponse)
def food_fill_from(request: Request, fdc_id: int):
    """Fill in nutrients from another food, for a food that isn't a custom
    profile (those have the same search on Edit Custom Profile). Search,
    compare checked results with this food, then review values to copy."""
    with _db.get_db() as conn:
        target = _db.get_cached_food(conn, fdc_id)
    if not target:
        return RedirectResponse("/food/cache", status_code=303)
    # Local matches render now; online ones fill in via /search-rows/fill-from
    _t, search_ctx = _SEARCH_SCREENS["fill-from"](request.query_params, False, fdc_id)
    search_ctx.pop("food")
    # want: the nutrient a Top contributions by nutritional element no-data row sent you here for.
    want = request.query_params.get("want", "")
    want_label = None
    if want == "aa":
        want_label = "amino acids"
    elif want and _usda.nutrient_label(want)[1]:  # unit is "" for an unknown key
        want_label = _usda.nutrient_label(want)[0]
    return templates.TemplateResponse(request, "food_fill_from.html", {
        **search_ctx, "food": dict(target), "mode": "fill",
        "want": want if want_label else "", "want_label": want_label,
        "want_anchor": _contrib_source_anchor(want, is_dcp=want == "aa") if want_label else None,
        "source_filters": _SOURCE_PICKER_FILTERS, "source_labels": _SEARCH_SOURCE_LABELS,
        "omitted_sources": _omitted_source_labels(search_ctx["source"], _SOURCE_PICKER_FILTERS),
    })


@app.post("/food/{fdc_id}/toggle-starter", response_class=RedirectResponse)
def food_toggle_starter(fdc_id: int, next: str = Form("")):
    """Add or remove the "* " starter-data name prefix (see
    scripts/export_starter_data.py) on a food -- deliberately a plain rename
    (db.rename_cached_food), NOT a full update_cached_food_profile() edit,
    so marking a real USDA/OFF food as starter content doesn't also mark it
    user_drafted and block it from ever refreshing from USDA again.
    Curator-only: refused in the packaged program (see _is_curator())."""
    if not _is_curator():
        raise HTTPException(status_code=404, detail="Not found")
    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
        if cached is not None:
            name = cached["name"]
            new_name = name[1:].lstrip() if name.startswith("*") else f"* {name}"
            _db.rename_cached_food(conn, fdc_id, new_name)
    # The button lives on the Food Cache list; go back to the same row there.
    if next.startswith("/food/cache"):
        return RedirectResponse(next, status_code=303)
    return RedirectResponse(f"/food/{fdc_id}", status_code=303)


@app.get("/food/{fdc_id}/oxalate-link", response_class=HTMLResponse)
def oxalate_link_get(request: Request, fdc_id: int, q: str | None = None):
    import oxalate as _ox
    with _db.get_db() as conn:
        food = _db.get_cached_food(conn, fdc_id)
        if food is None:
            raise HTTPException(status_code=404, detail="Food not found")
        link = _db.oxalate_link_get(conn, fdc_id)

    current_ox_row = None
    if link is not None and link["oxalate_food_id"]:
        with _ox.get_oxalate_db() as ox_conn:
            current_ox_row = _ox.get_by_id(ox_conn, link["oxalate_food_id"])

    query = q if q is not None else food["name"]
    candidates = []
    if query.strip():
        with _ox.get_oxalate_db() as ox_conn:
            candidates = [row for _score, row in _ox.search_similar(ox_conn, query, top_n=15)]

    return templates.TemplateResponse(request, "oxalate_link.html", {
        "food": food,
        "query": query,
        "candidates": candidates,
        "current_ox_row": current_ox_row,
        "current_confirmed": bool(link and link["user_confirmed"]),
        "current_no_match": bool(link and link["no_match"]),
        "format_oxalate": _ox.format_oxalate,
        "category_label": _ox.category_label,
    })


@app.post("/food/{fdc_id}/oxalate-link", response_class=RedirectResponse)
def oxalate_link_post(
    fdc_id: int,
    choice: str = Form(...),
):
    with _db.get_db() as conn:
        if _db.get_cached_food(conn, fdc_id) is None:
            raise HTTPException(status_code=404, detail="Food not found")
        if choice == "no_match":
            _db.oxalate_link_save(conn, fdc_id, oxalate_food_id=None, no_match=True)
        else:
            _db.oxalate_link_save(conn, fdc_id, oxalate_food_id=int(choice), no_match=False)
    return RedirectResponse(f"/food/{fdc_id}", status_code=303)


def _food_available_sections(ctx: dict) -> list[str]:
    available = []
    food = ctx.get("food") or {}
    if food.get("notes") or food.get("user_notes") or food.get("prep_context"):
        available.append("notes")
    if ctx.get("nutrient_sections"):
        available.append("nutrient_table")
    if _track_gl() and ctx.get("gl_portion") and ctx["gl_portion"]["total"] is not None:
        available.append("glycemic_load")
    if ctx.get("protein"):
        available.append("protein_summary")
        available.append("protein_quality")
    if ctx.get("oxalate") or ctx.get("antinutrients"):
        available.append("antinutrients")
    complements = ctx.get("complements")
    if complements and not complements.get("no_data"):
        available.append("complements")
    return available


@app.get("/food/{fdc_id}/print", response_class=HTMLResponse)
def food_print(
    request: Request,
    fdc_id: int,
    amount: float = Query(default=100.0, gt=0),
    portion_str: str = Query(default=""),
    sections: list[str] = Query(default=[]),
    sections_submitted: bool = Query(default=False),
    layout: str = Query(default=""),
    paper: str = Query(default=""),
    layout_submitted: bool = Query(default=False),
):
    ctx = _food_detail_context(fdc_id, amount, portion_str, [], [])
    if "error" in ctx:
        return templates.TemplateResponse(request, "search.html", {
            "results": [], "query": "", "error": ctx["error"],
        })

    # print.html renders GL from the same result dict the meal/day/recipe
    # print pages pass.
    ctx["gl"] = ctx.get("gl_portion")

    available = _food_available_sections(ctx)
    prefs = _load_prefs_file()
    enabled = _print_sections.resolve_sections("food", available, sections, sections_submitted, prefs)
    layout_ctx = _print_sections.resolve_layout_context(layout, paper, layout_submitted, prefs)
    save_update = layout_ctx.pop("_save_update")
    if sections_submitted or save_update:
        _save_prefs_file({**_print_sections.save_sections("food", enabled, prefs), **save_update})

    subtitle_bits = [b for b in [ctx["food"].get("data_type"),
                                  f"{ctx['portion_label'] or (str(ctx['amount']) + ' g')}"] if b]

    return templates.TemplateResponse(request, "print.html", {
        "title":              ctx["food"]["name"],
        "subtitle":           " · ".join(subtitle_bits),
        "back_url":           f"/food/{fdc_id}",
        "back_label":         "Back to food",
        "fixed_params":       {"amount": amount, "portion_str": portion_str},
        "section_labels":     _print_sections.PRINT_SECTION_LABELS,
        "available_sections": available,
        "enabled":            enabled,
        **layout_ctx,
        **ctx,
    })


# ---------------------------------------------------------------------------
# Meal helpers
# ---------------------------------------------------------------------------

def _recipe_nutrients_per_serving(recipe_id: int, conn) -> dict:
    """Sum ingredient nutrients for one recipe, return per-serving totals. Handles nested recipes."""
    recipe = _db.recipe_get(conn, recipe_id)
    if not recipe:
        return {}
    servings = float(recipe["servings"] or 1)
    total = recipe_total_nutrients(recipe_id, conn)
    return {k: v / servings for k, v in total.items()} if servings else total


def _flatten_recipe_diaas_ingredients(recipe_id: int, conn, target_servings: float) -> list[dict]:
    """Build food-level dicts for a recipe's DIAAS pooling, treating any
    sub-recipe ingredient as one atomic food (see atomic_recipe_ingredients).
    target_servings: how many servings of this recipe to account for."""
    recipe = _db.recipe_get(conn, recipe_id)
    if not recipe:
        return []
    recipe_servings = float(recipe["servings"] or 1)
    return atomic_recipe_ingredients(recipe_id, conn, portion_factor=target_servings / recipe_servings)


def _build_diaas_display(diaas_result: dict | None) -> dict | None:
    """Build the full diaas_display dict from a meal_level_diaas result."""
    if not diaas_result or not diaas_result.get("diaas"):
        return None
    score = diaas_result["diaas"]
    total_p = diaas_result.get("total_protein_g", 0)
    if total_p <= 0:
        return None
    limiting_iaa_key = diaas_result.get("limiting_iaa")
    def _iaa_row(k, v):
        bar_pct = min(round(v / 1.5 * 100, 0), 100)
        is_lim = k == limiting_iaa_key
        if is_lim:
            color = "#ca8a04"   # deep yellow — limiting AA
        elif v >= 1.0:
            color = "#166534"   # dark green — met
        elif v >= 0.80:
            color = "#7f1d1d"   # deep dark red — near miss
        else:
            color = "#dc2626"   # medium red — gap
        return {"label": _usda.nutrient_label(k)[0], "ratio": round(v, 3),
                "met": v >= 1.0, "bar_pct": bar_pct, "bar_color": color,
                "is_limiting": is_lim}
    iaa_rows = sorted(
        [_iaa_row(k, v) for k, v in diaas_result.get("iaa_ratios", {}).items()],
        key=lambda r: r["label"],
    )
    eff_score = min(score, 1.0)
    ing_rows = []
    omitted_low_protein = False
    for ing in diaas_result.get("ingredients", []):
        p = ing.get("protein_g", 0.0)
        if p < 0.1:
            omitted_low_protein = True
            continue
        d = ing.get("digestibility", 1.0)
        has_aa = ing.get("has_aa_data", False)
        dig_p = p * d if has_aa else p
        src = ing.get("dig_source", "")
        src_tag = "user" if "user override" in src else ("~est" if "estimate" in src else "")
        ing_rows.append({
            "food_name":            ing.get("food_name", ""),
            "fdc_id":               ing.get("fdc_id"),
            "recipe_id":            ing.get("recipe_id"),
            "protein_g":            round(p, 1),
            "digestibility":        round(d, 2),
            "digestible_protein_g": round(dig_p, 1),
            "has_aa":               has_aa,
            "src_tag":              src_tag,
            "dcp_g":                round(p * eff_score, 1) if has_aa else None,
        })
    # Highest raw protein first. dcp_g is protein_g times one fixed meal-wide
    # score for every AA-having row, so sorting by protein already reproduces
    # DCP order there for free — and unlike dcp_g (None for no-AA-data foods),
    # protein_g is never missing, so a food that's a big protein contributor
    # but lacks AA data still surfaces near the top instead of at the bottom.
    ing_rows.sort(key=lambda r: r["protein_g"], reverse=True)
    aa_p = diaas_result.get("aa_protein_g") or total_p
    raw_dcp = diaas_result.get("digestible_complete_protein_g") or 0
    dcp_g = round(raw_dcp, 1)
    eff_pct = round(eff_score * 100, 0)
    aa_dig_p = diaas_result.get("aa_dig_protein_g")
    uncapped_dcp = aa_p * eff_score
    dcp_was_capped = aa_dig_p is not None and raw_dcp < uncapped_dcp - 0.05
    avg_digestibility = (aa_dig_p / aa_p) if (dcp_was_capped and aa_p > 0) else None
    protein_by_name = {
        ing.get("food_name", ""): ing.get("protein_g", 0.0)
        for ing in diaas_result.get("ingredients", [])
    }
    all_missing = diaas_result.get("missing_aa_names", [])
    missing_with_protein = [n for n in all_missing if protein_by_name.get(n, 0.0) >= 1.0]
    omitted_zero_protein_missing = len(missing_with_protein) < len(all_missing)
    # Foods whose amino acids are marked "not needed" (Foods -> 9, or the
    # button in the Missing Amino Acid Profiles section) stop being listed;
    # they stay out of the DIAAS pool either way.
    fdc_by_name = {
        ing.get("food_name", ""): ing.get("fdc_id")
        for ing in diaas_result.get("ingredients", [])
        if ing.get("fdc_id") and not ing.get("recipe_id")
    }
    missing_aa_not_needed = 0
    if missing_with_protein:
        with _db.get_db() as conn:
            ignores = _db.food_data_ignores(conn)
            supplements = _db.supplement_ids(conn)
        # A supplement is never asked for amino acids, and isn't counted
        # among those marked not needed either.
        missing_with_protein = [n for n in missing_with_protein if fdc_by_name.get(n) not in supplements]
        kept = [n for n in missing_with_protein
                if "aa" not in ignores.get(fdc_by_name.get(n), set())]
        missing_aa_not_needed = len(missing_with_protein) - len(kept)
        missing_with_protein = kept
    return {
        "score":           round(score, 3),
        "total_protein_g": round(total_p, 1),
        "aa_protein_g":    round(aa_p, 1),
        "dcp_g":           dcp_g,
        "eff_pct":         eff_pct,
        "dcp_was_capped":  dcp_was_capped,
        "uncapped_dcp_g":  round(uncapped_dcp, 1),
        "avg_digestibility": round(avg_digestibility, 2) if avg_digestibility is not None else None,
        "limiting_label":  diaas_result.get("limiting_label"),
        "iaa_rows":        iaa_rows,
        "ing_rows":        ing_rows,
        "omitted_low_protein": omitted_low_protein,
        "missing":         missing_with_protein,
        "missing_fdc_ids": {n: fdc_by_name[n] for n in missing_with_protein if n in fdc_by_name},
        "missing_aa_not_needed": missing_aa_not_needed,
        "omitted_zero_protein_missing": omitted_zero_protein_missing,
        "has_complete":    diaas_result.get("has_complete_data", False),
        "phe_tyr_gap":     diaas_result.get("phe_tyr_gap", False),
    }


_REFERENCE_ADULT_PROTEIN_G = 56.0  # 0.8 g/kg × 70 kg WHO/FAO reference adult

def _protein_per_meal_day(meals: list[dict], profile) -> dict:
    """A day's meals against the per-meal protein amount (protein_per_meal.py),
    from each meal's stored DCP and nutrient snapshot — no re-expansion."""
    amount = _ppm.per_meal_amount(profile)
    rows = []
    for m in meals:
        try:
            snap = json.loads(m.get("nutrients_snapshot_json") or "{}") or {}
        except (TypeError, ValueError):
            snap = {}
        check = _ppm.meal_check(m.get("bcp_g"), snap.get("protein_g") or 0.0, snap.get("aa_leucine_g"), amount)
        rows.append({"id": m["id"], "name": m.get("name") or f"Meal {m['id']}", **check})
    return {"amount": amount, "rows": rows, "reached": sum(1 for r in rows if r["reached"])}


def _protein_adequacy(nutrients: dict, diaas_dcp_g: float | None, rda: dict | None) -> dict:
    """Build protein adequacy dict. Uses DCP when available, else raw protein.
    Falls back to standard adult reference (56 g) when no profile is set."""
    if rda and rda.get("protein_g") and rda["protein_g"][0] > 0:
        target = rda["protein_g"][0]
        personal = True
    else:
        target = _REFERENCE_ADULT_PROTEIN_G
        personal = False
    # Both the value and its label key off the same test. Keying the value
    # off truthiness while the label used "is not None" meant a DCP of
    # exactly 0.0 — every contributing food lacking amino-acid data — showed
    # the raw protein figure under the "Digestible complete protein" label.
    intake = diaas_dcp_g if diaas_dcp_g is not None else nutrients.get("protein_g", 0.0)
    label = "Digestible complete protein" if diaas_dcp_g is not None else "Protein"
    pct = intake / target * 100.0
    return {"target": round(target, 1), "intake": round(intake, 1),
            "pct": round(pct, 0), "personal": personal, "label": label}


def _web_pantry_candidates() -> list[dict]:
    """Load pantry items as complement-suggestion candidates."""
    try:
        with _db.get_db() as conn:
            rows = _db.pantry_list(conn)
            limits = _db.food_meal_limits(conn)
        candidates = []
        for row in rows:
            nutrients = None
            serving_g = None
            if row["fdc_id"] is not None:
                with _db.get_db() as conn:
                    cached = _db.get_cached_food(conn, row["fdc_id"])
                if cached and cached["nutrients_json"]:
                    nutrients = json.loads(cached["nutrients_json"])
                serving_g = _complements.label_serving_g(cached)
            # Named as the food is named now (its "* " starter mark
            # included), not by the pantry line's own copy of the name.
            name = (cached["name"] if row["fdc_id"] is not None and cached else row["food_name"]) or ""
            candidates.append({
                "name":       name,
                "fdc_id":     row["fdc_id"],
                "nutrients":  nutrients,
                "diaas":      _usda.get_diaas(name),
                "max_meal_g": limits.get(row["fdc_id"]),
                "serving_g":  serving_g,
            })
        return candidates
    except Exception:
        return []


def _web_complement_pools(exclude_recipe_id: int | None = None) -> tuple[list[dict], list[dict]]:
    """(on hand, other recipes) for complement suggestions: pantry foods plus
    the recipes in the pantry, then every other recipe, which is offered in
    the general tier as something the user could make."""
    recipes = _web_recipe_candidates(exclude_recipe_id)
    on_hand = [c for c in recipes if c["on_hand"]]
    others = [c for c in recipes if not c["on_hand"]]
    return _web_pantry_candidates() + on_hand, others


def _web_recipe_candidates(exclude_recipe_id: int | None = None) -> list[dict]:
    """Return analyzed, unarchived recipes as complement-suggestion candidates,
    each marked "on_hand" when it's in the pantry (see _web_complement_pools).

    `exclude_recipe_id` leaves a recipe out of its own candidate list when
    suggesting complements for that same recipe.
    """
    try:
        with _db.get_db() as conn:
            rows = conn.execute(
                "SELECT id, name, servings, dcp_g, total_weight, total_weight_unit, nutrients_json, on_hand"
                " FROM recipes WHERE nutrients_json IS NOT NULL AND archived = 0"
            ).fetchall()
    except Exception:
        return []

    candidates: list[dict] = []
    for row in rows:
        if exclude_recipe_id is not None and row["id"] == exclude_recipe_id:
            continue
        try:
            nutrients = json.loads(row["nutrients_json"])
        except Exception:
            continue
        if not nutrients:
            continue

        servings = row["servings"] or 1
        try:
            total_weight = float(row["total_weight"]) if row["total_weight"] else None
        except Exception:
            total_weight = None
        serving_weight_g = (total_weight / servings) if total_weight else None

        diaas_val: float | None = None
        dcp_g = row["dcp_g"]
        if dcp_g and serving_weight_g and nutrients.get("protein_g", 0) > 0:
            protein_per_serving = nutrients["protein_g"] * serving_weight_g / 100
            if protein_per_serving > 0:
                diaas_val = min(1.0, dcp_g / protein_per_serving)

        candidates.append({
            "name": row["name"],
            "fdc_id": None,
            "recipe_id": row["id"],
            "nutrients": nutrients,
            "diaas": diaas_val,
            "serving_weight_g": serving_weight_g,
            "on_hand": bool(row["on_hand"]),
        })
    return candidates


_COMP_SORT_MODES = {"dcp", "digestible_protein", "gap_effect", "grams"}
_DIAAS_SORT_MODES = {"effect", "grams"}


def _complement_suggestions(
    aa_nutrients: dict,
    pooled_tid: float | None,
    context: str = "meal",
    exclude_recipe_id: int | None = None,
    ingredients: list[dict] | None = None,
    exclude_names: set[str] | None = None,
    comp_sort: str | None = None,
    diaas_sort: str | None = None,
    anchor_overrides: dict[str, float] | None = None,
    uncap_names: set[str] | None = None,
) -> dict:
    """Build complement suggestion data. Returns no_data sentinel if AA data unavailable.

    context: "meal", "daily", "food", or "recipe" — controls the max serving cap
        for DIAAS-booster steps (120 g for meal/daily/food, 300 g for recipe).
    exclude_recipe_id: when context is "recipe", pass that recipe's own id so it
        never appears as a complement candidate for itself.

    pooled_tid: protein-weighted average TRUE digestibility across the base's
        ingredients — see diaas.pooled_tid() — passed through as the digestibility
        basis so gaps/DCP projections use the real baseline. Do NOT pass the
        meal's composite DIAAS here instead: DIAAS is the worst-case (limiting)
        AA ratio, and reapplying it as a flat per-AA
        multiplier manufactures gaps in amino acids that were never actually short
        — for a meal with one badly-imbalanced AA and otherwise-fine ones, this can
        make every candidate look unable to close the gap in any practical serving.
        Without pooled_tid, gaps/DCP projections default to digestibility=1.0, which
        overstates the DCP a suggested addition will actually achieve.

    ingredients: the base's real per-food breakdown (food_name/nutrients_100g/grams),
        on the SAME basis/scale as aa_nutrients, when the caller has one. Passed
        through to build_complement_display so DCP-achieved figures are computed by
        an exact diaas.meal_level_diaas recompute rather than approximated with a
        flat digestibility ratio. Must not be passed if its scale doesn't match
        aa_nutrients (e.g. per-serving aa_nutrients with whole-recipe ingredients) —
        that would silently produce a wrong "exact" number instead of a labeled
        estimate, so callers should only wire this through on a basis-matched path.
    """
    prefs = _load_prefs_file()
    diet_pref = prefs.get("diet_pref", "all")
    pantry, other_recipes = _web_complement_pools(exclude_recipe_id)
    cache_candidates = _complements.load_cache_candidates({c["name"].lower() for c in pantry})
    max_improver_grams = 300 if context == "recipe" else 120
    digestibility = min(pooled_tid, 1.0) if pooled_tid else 1.0
    comp_sort = comp_sort or _resolve_sort(None, "sort_complements", "dcp", _COMP_SORT_MODES)
    diaas_sort = diaas_sort or _resolve_sort(None, "sort_diaas_improvers", "effect", _DIAAS_SORT_MODES)
    return _complements.build_complement_display(
        aa_nutrients, pantry, diet_pref=diet_pref,
        digestibility=digestibility, max_improver_grams=max_improver_grams,
        ingredients=ingredients,
        cache_candidates=cache_candidates,
        exclude_names=exclude_names,
        comp_sort=comp_sort,
        diaas_sort=diaas_sort,
        anchor_overrides=anchor_overrides,
        uncap_names=uncap_names,
        recipe_candidates=other_recipes,
    )


def _recipe_gl_web(recipe_id: int, servings: float) -> dict:
    """Glycemic load of `servings` servings of a recipe — a glycemic_load
    result dict ({"total", "complete", "gaps"}), worked out live from its
    ingredients and sub-recipes."""
    with _db.get_db() as conn:
        return recipe_gl(conn, recipe_id, servings, gi_opt_out=_gi_opt_out())


def _compute_gl(meal_id: int) -> dict:
    """Glycemic load of one meal — a glycemic_load result dict."""
    with _db.get_db() as conn:
        return meal_gl(conn, meal_id, gi_opt_out=_gi_opt_out())


def _gl_day_so_far(meal, meal_gl_result: dict) -> dict:
    """The day's glycemic load up to and including `meal`, for the line under
    a meal page's title: {"gl", "count", "of", "target"}. A day's meals are in
    the order they were created (db.meal_list_by_date), which is the order
    they're eaten in all but the rare meal logged after the fact. target is
    gl_target_status() against the daily target pinned to that date."""
    with _db.get_db() as conn:
        ids = [m["id"] for m in _db.meal_list_by_date(conn, meal["meal_date"])]
        day_profile_obj = _day_profile.get_profile_for_date(conn, meal["meal_date"])
    upto = ids[:ids.index(meal["id"]) + 1] if meal["id"] in ids else [meal["id"]]
    so_far = combine_gl([meal_gl_result if mid == meal["id"] else _compute_gl(mid) for mid in upto])
    target = day_profile_obj.gl_day_target if day_profile_obj else None
    return {"gl": so_far, "count": len(upto), "of": len(ids),
            "target": _gl_target_status(so_far["total"], so_far["complete"], target)}


def _recipe_aa_status(recipe_ids) -> dict[int, str]:
    """AA-column status per recipe id, for search-result rows.

    A recipe has no nutrients dict of its own to hand aa_indicator(), so the
    status is derived from its expanded ingredient totals. Recipe rows used to
    carry no "aa" key at all (or, on Food Search, a dcp_g stand-in that said
    nothing about AA data), leaving the column blank for recipes that do have
    amino acid data.
    """
    with _db.get_db() as conn:
        return {rid: recipe_aa_indicator(rid, conn) for rid in recipe_ids}


def _expand_recipe_ingredients(recipe_id: int, portion_factor: float, conn) -> list[dict]:
    """Recursively expand a recipe's ingredients for DIAAS, scaling by portion_factor.
    Thin positional-argument wrapper — the recursion itself lives in
    numa_app.services.recipe_nutrients."""
    return expand_recipe_ingredients(recipe_id, conn, portion_factor=portion_factor)


def _meal_aa_nutrients(meal_id: int) -> dict:
    """Return summed nutrients (scaled) from foods that have AA data, for complement suggestions.
    Expands recipe items recursively and applies complement-table AA fallback."""
    result: dict = {}
    with _db.get_db() as conn:
        items = _db.meal_get_items(conn, meal_id)
        for row in items:
            if row["item_type"] == "food" and row["fdc_id"]:
                cached = _db.get_cached_food(conn, row["fdc_id"])
                if not cached or not cached["nutrients_json"]:
                    continue
                nuts = best_aa_nutrients(json.loads(cached["nutrients_json"]), row["food_name"])
                if nuts:
                    scaled = _usda.scale_nutrients(nuts, float(row["amount"]))
                    for k, v in scaled.items():
                        result[k] = result.get(k, 0.0) + v
            elif row["item_type"] == "recipe" and row["recipe_id"]:
                recipe = _db.recipe_get(conn, row["recipe_id"])
                if not recipe:
                    continue
                recipe_servings = float(recipe["servings"] or 1)
                portion_factor = float(row["amount"]) / recipe_servings
                for ing in _expand_recipe_ingredients(row["recipe_id"], portion_factor, conn):
                    nuts = best_aa_nutrients(ing["nutrients_100g"], ing["food_name"])
                    if nuts:
                        scaled = _usda.scale_nutrients(nuts, ing["grams"])
                        for k, v in scaled.items():
                            result[k] = result.get(k, 0.0) + v
    return result


# ── Change impact ("what this change did") ───────────────────────────────
# After a food's data or an amount is corrected, the page shows which
# recipes and logged meals moved and by how much — the payoff of fixing data,
# made visible. Before/after totals are computed live; the summary rides to
# the next page under a one-time token (single-user app, so an in-process
# dict is enough; a stale token just shows nothing).
_IMPACT_KEYS = (("calories", "kcal", 0.5), ("protein_g", "g protein", 0.05),
                ("carbs_g", "g carbs", 0.05), ("fat_g", "g fat", 0.05))
_IMPACTS: dict[str, dict] = {}


def _impact_targets(fdc_ids) -> tuple[list[int], list[int]]:
    recipe_ids, meal_ids = set(), set()
    with _db.get_db() as conn:
        for fid in fdc_ids:
            recipe_ids.update(_db.recipes_using_food(conn, fid))
            meal_ids.update(_db.meals_using_food(conn, fid))
    return sorted(recipe_ids), sorted(meal_ids)


def _impact_snapshot(recipe_ids, meal_ids) -> dict:
    snap = {}
    with _db.get_db() as conn:
        for rid in recipe_ids:
            r = _db.recipe_get(conn, rid)
            if r:
                snap[("recipe", rid)] = {"label": r["name"],
                                         "values": _recipe_nutrients_per_serving(rid, conn)}
        meals = {mid: _db.meal_get(conn, mid) for mid in meal_ids}
    for mid, m in meals.items():
        if m:
            _items, totals, _d, _i = _meal_totals(mid)
            snap[("meal", mid)] = {"label": f"{m['meal_date']} {m['name']}", "values": totals}
    return snap


def _impact_store(title: str, before: dict, after: dict) -> str:
    """Diff two _impact_snapshot()s; keep the summary and return its token
    ("" when nothing moved)."""
    rows = {"recipe": [], "meal": []}
    for key, b in before.items():
        a = after.get(key)
        if not a:
            continue
        changes = []
        for nk, unit, eps in _IMPACT_KEYS:
            old, new = float(b["values"].get(nk) or 0), float(a["values"].get(nk) or 0)
            if abs(new - old) >= eps:
                changes.append({"unit": unit, "old": old, "new": new})
        if changes:
            kcal = next((c for c in changes if c["unit"] == "kcal"), None)
            rows[key[0]].append({"id": key[1], "label": b["label"], "changes": changes,
                                 "weight": abs(kcal["new"] - kcal["old"]) if kcal else 0})
    if not rows["recipe"] and not rows["meal"]:
        return ""
    for k in rows:
        rows[k].sort(key=lambda r: -r["weight"])
    import secrets
    token = secrets.token_urlsafe(8)
    if len(_IMPACTS) > 50:
        _IMPACTS.clear()
    _IMPACTS[token] = {"title": title, "recipes": rows["recipe"], "meals": rows["meal"]}
    return token


def _impact_pop(token: str) -> dict | None:
    return _IMPACTS.pop(token, None) if token else None


def _recalc_notes(meal_ids) -> list[dict]:
    """Why these meals' totals were last recalculated without the meal
    itself being edited (db.meal_recalc_log), newest first, for the small
    note on meal and Daily Summary pages."""
    with _db.get_db() as conn:
        rows = _db.meal_recalc_notes(conn, meal_ids)
    return [{"reason": r["reason"], "date": (r["logged_at"] or "")[:10]} for r in rows]


def _added_food_check(conn, fdc_id: int) -> str:
    """The `added_check` value to put on the redirect after adding a food to
    a meal or recipe: its id when the food has a data problem worth saying
    so right then (data_quality.food_issues — not mere estimates), else ""."""
    issues = _data_quality.issues_for_food(conn, fdc_id)
    return str(fdc_id) if any(i["severity"] == "problem" for i in issues) else ""


def _added_food_note(added_check: str) -> dict:
    """Template context for _food_quality_note.html after an add."""
    if not added_check.lstrip("-").isdigit():
        return {}
    fid = int(added_check)
    with _db.get_db() as conn:
        food = _db.get_cached_food(conn, fid)
        issues = _data_quality.issues_for_food(conn, fid) if food else []
    if not issues:
        return {}
    return {"quality_issues": issues, "quality_food": {"fdc_id": fid, "name": food["name"]}}


def _calorie_warnings(ingredients: list[dict]) -> dict | None:
    """The calorie-quality note above a meal's/recipe's/day's Nutritional
    Analysis table (_calorie_note.html), or None when every food's calories
    are sound. "items": foods whose calories are "missing" (no value — those
    grams add 0 kcal), "estimated" (filled from protein/carbs/fat, see
    energy_check.py) or "mismatch" (far from what the macros imply);
    "estimated_pct": share of the calorie total that is estimated — the
    trust figure the note leads with. `ingredients` are leaf foods as
    _meal_expand_for_diaas / expand_recipe_ingredients build them; repeats
    are merged first."""
    # A supplement has no calories to check (supplements.py).
    leaves = [i for i in _group_ingredients_by_food(ingredients)
              if i.get("fdc_id") and not i.get("is_supplement")]
    if not leaves:
        return None
    with _db.get_db() as conn:
        estimated = {i["fdc_id"]: _db.estimated_keys(conn, i["fdc_id"]) for i in leaves}
        ignores = _db.food_data_ignores(conn)
    out, total_kcal, est_kcal = [], 0.0, 0.0
    for ing in leaves:
        n = ing.get("nutrients_100g") or {}
        grams = float(ing.get("grams") or 0)
        kcal = float(n.get("calories") or 0) * grams / 100
        total_kcal += kcal
        if "macros" in ignores.get(ing["fdc_id"], set()):
            continue
        expected = _energy_check.atwater_estimate(n)
        kind = None
        if _energy_check.calories_missing(n):
            kind = "missing"
        elif "calories" in estimated.get(ing["fdc_id"], set()):
            kind = "estimated"
            est_kcal += kcal
        elif (_energy_check.calorie_mismatch(n) and expected is not None
              and abs(kcal - expected * grams / 100) >= _energy_check.NOTE_MIN_KCAL):
            kind = "mismatch"
        if kind:
            out.append({"fdc_id": ing["fdc_id"], "name": ing["food_name"], "kind": kind,
                        "grams": grams, "kcal": kcal,
                        "expected_kcal": expected * grams / 100 if expected is not None else None})
    if not out:
        return None
    out.sort(key=lambda w: ("missing", "mismatch", "estimated").index(w["kind"]))
    return {"items": out, "total_kcal": total_kcal,
            "estimated_pct": est_kcal / total_kcal * 100 if total_kcal else 0.0}


def _group_ingredients_by_food(ingredients: list[dict]) -> list[dict]:
    """Merge ingredient dicts that refer to the same food (same fdc_id, or
    same food_name when fdc_id is absent), summing their grams.

    Without this, a food logged/used more than once (e.g. the same fruit
    eaten twice in one meal, or appearing both standalone and inside a
    recipe) shows up as separate rows in Top contributions by nutritional element and the
    Meal-Level Protein Analysis breakdown instead of one combined row.

    A merged row's own item_* tags are only the first meal item it came
    from, so each row also carries "item_parts": [{"item_id", "item_name",
    "item_fdc_id", "item_recipe_id", "grams"}], one per meal item, for
    The Top contributions by nutritional element table's by-item table (top_contributors.rank_by_meal_item()) —
    tap water in two recipes is two parts, not all of it in the first."""
    _ITEM_KEYS = ("item_id", "item_name", "item_fdc_id", "item_recipe_id")
    grouped: dict[object, dict] = {}
    order: list[object] = []
    for ing in ingredients:
        key = ing.get("fdc_id") or ing["food_name"].lower()
        part = ({**{k: ing.get(k) for k in _ITEM_KEYS}, "grams": ing["grams"]}
                if ing.get("item_id") is not None else None)
        if key not in grouped:
            grouped[key] = {**ing, "item_parts": [part] if part else []}
            order.append(key)
        else:
            grouped[key]["grams"] += ing["grams"]
            if part:
                grouped[key]["item_parts"].append(part)
    return [grouped[k] for k in order]


def _serving_weight_changed(logged: float | None, now: float | None) -> bool:
    """True when a logged recipe serving's gram weight and the recipe's
    current one are both known and differ by more than rounding noise."""
    if logged is None or now is None:
        return False
    return abs(now - logged) > max(0.5, 0.01 * logged)


def _serving_weight_changes(conn, recipe_id: int | None = None) -> list[dict]:
    """The uses of a recipe (or of every recipe) entered when one serving
    weighed something else: meal items and sub-recipe ingredients whose
    recorded serving_grams differs from the recipe's serving weight now
    (_serving_weight_changed). db.recipe_weight_uses() rows plus "now_g",
    and "keep_servings": the servings that would keep the grams entered.
    A use with no recorded weight can't be judged and isn't listed."""
    now: dict[int, float | None] = {}
    out = []
    for use in _db.recipe_weight_uses(conn, recipe_id):
        rid = use["recipe_id"]
        if rid not in now:
            now[rid] = recipe_serving_grams(rid, conn) if _db.recipe_get(conn, rid) else None
        if _serving_weight_changed(use["serving_grams"], now[rid]):
            amount = float(use["amount"] or 0)
            out.append(dict(use, now_g=now[rid],
                            keep_servings=round(amount * use["serving_grams"] / now[rid], 3)))
    return out


def _serving_weight_notice(recipe_id: int) -> dict:
    """{"meals", "recipes"}: how many of a recipe's uses are listed by
    _serving_weight_changes(), for _serving_weight_notice.html."""
    with _db.get_db() as conn:
        changes = _serving_weight_changes(conn, recipe_id)
    return {"meals": sum(1 for c in changes if c["kind"] == "meal"),
            "recipes": sum(1 for c in changes if c["kind"] == "recipe")}


def _apply_serving_weight_choices(choices: dict[tuple[str, int], str]) -> int:
    """Settle uses listed by _serving_weight_changes(): {("meal" | "recipe",
    id): "keep" | "accept"}. "keep" rescales the servings so the grams
    entered stay the same; "accept" keeps the servings (and so takes the new
    amount of food). Either way the new serving weight is recorded, so the
    use is no longer flagged. Then the meals' saved totals and the recipes'
    saved DCP are worked out again. Returns how many were settled."""
    done, meals, recipes = 0, {}, set()
    with _db.get_db() as conn:
        for use in _serving_weight_changes(conn):
            choice = choices.get((use["kind"], use["id"]))
            if choice not in ("keep", "accept"):
                continue
            srv = use["keep_servings"]
            unit = f"{srv:g} serving" + ("s" if srv != 1 else "")
            if use["kind"] == "meal":
                if choice == "keep":
                    _db.meal_update_item(conn, use["id"], use["owner_id"], srv, unit)
                _db.meal_item_set_serving_grams(conn, use["id"], use["now_g"])
                meals[use["owner_id"]] = use["meal_date"]
            else:
                if choice == "keep":
                    _db.recipe_ingredient_set_servings(conn, use["id"], srv, unit)
                _db.recipe_ingredient_set_serving_grams(conn, use["id"], use["now_g"])
                recipes.add(use["owner_id"])
            done += 1
        for rid in recipes:
            _recipe_dcp.recompute_recipe_dcp(rid, conn)
    for meal_id in meals:
        _compute_and_store_meal_bcp(meal_id)
    for meal_date in set(meals.values()):
        _refresh_day_pct_goal(meal_date)
    return done


def _annotate_recipe_amounts(items: list[dict], conn, *, id_key: str = "id") -> bool:
    """Give each recipe item in `items` what the shared recipe_amount() macro
    (templates/_recipe_amount.html) needs to show servings AND grams:
    serving_g (one serving's weight now, or None if it can't be worked out —
    see recipe_serving_grams()), grams (the logged amount's total weight, or
    None), and serving_changed ({"logged", "now"} when the serving weight has
    changed since the item was logged, else None).

    A meal stores recipe amounts in servings, so a later change to the
    recipe's servings count or total weight silently changes how much food a
    logged serving means. meal_items.serving_grams records the weight at log
    time; when it's missing (logged before this existed, or added by any path
    that doesn't set it) the current weight is recorded here, lazily, which
    is why this takes a writable connection. Returns True if any item is a
    recipe, so pages know to show the recipe-weight footnote."""
    any_recipe = False
    cache: dict[int, float | None] = {}
    for it in items:
        if it.get("item_type", "recipe" if it.get("recipe_id") else "food") != "recipe" or not it.get("recipe_id"):
            continue
        any_recipe = True
        rid = it["recipe_id"]
        if rid not in cache:
            cache[rid] = recipe_serving_grams(rid, conn) if _db.recipe_get(conn, rid) else None
        now = cache[rid]
        logged = it.get("serving_grams")
        if logged is None and now is not None and it.get(id_key):
            _db.meal_item_set_serving_grams(conn, it[id_key], now)
            logged = now
        amount = float(it.get("amount") or 0)
        it["serving_g"] = now
        it["grams"] = now * amount if now is not None else None
        it["serving_changed"] = (
            {"logged": logged, "now": now} if _serving_weight_changed(logged, now) else None
        )
    return any_recipe


def _annotate_food_amounts(items: list[dict], conn, *, unit_key: str = "unit") -> None:
    """Give each logged food in `items` (meal_items rows, which store the
    grams in amount and what was typed in unit — "1/3 c", "2 × large egg",
    or just "g" for entries made before meals kept it) what the shared
    _food_amount.html macro needs: typed_note (the typed amount when it was
    more than grams, else None), amount_display (re-parseable text for the
    Edit box), generic_density (the "≈ generic" mark, see
    _mark_generic_density()) and supp_count ("2 capsules" for a supplement,
    whose internal 100 g is one unit — shown instead of grams; else None)."""
    for it in items:
        if it.get("recipe_id") or not it.get("fdc_id"):
            continue
        cached = _db.get_cached_food(conn, it["fdc_id"])
        it["supp_count"] = _supplement_count(cached, it.get("amount")) if cached else None
        if it["supp_count"]:
            # The Edit box offers the count when it reads back (the food has
            # its "1 tablet" portion), else the internal grams.
            portions = json.loads(cached["portions_json"] or "[]") or []
            reparses = _parse_portion_str(it["supp_count"], portions, cached["name"])[0] is not None
            it["typed_note"] = it["generic_density"] = None
            it["amount_display"] = it["supp_count"] if reparses else f"{float(it.get('amount') or 0):.4g} g"
            continue
        typed = it.get(unit_key)
        label = _ingredient_amount_display(conn, {"unit": typed, "amount": it.get("amount"),
                                                  "food_name": it.get("food_name") or "",
                                                  "fdc_id": it["fdc_id"]})
        it["typed_note"] = _typed_amount_note(label)
        portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
        # A portion label ("2 × 1 large egg") doesn't parse back, so the Edit
        # box falls back to grams rather than offer text it would reject.
        reparses = _parse_portion_str(label, portions, it.get("food_name") or "")[0] is not None
        it["amount_display"] = label if reparses else f"{float(it.get('amount') or 0):.4g} g"
        it["generic_density"] = (_generic_density_kind(typed, portions, cached["name"])
                                 if cached and typed else None)


def _supplement_count(cached, amount) -> str | None:
    """"2 capsules", "1 tablet", "0.5 tablet" for `amount` (internal grams)
    of a supplement, whose one unit is stored as 100 g (supplements.py);
    None for anything that isn't a supplement."""
    if not _supplements.is_supplement(cached):
        return None
    n = round(float(amount or 0) / 100.0, 2)
    unit = _supplements.display_unit(cached)
    return f"{n:g} {unit}{'' if 0 < n <= 1 else 's'}"


def _meal_expand_for_diaas(meal_id: int, conn) -> tuple[list, dict, list]:
    """Return (items_for_display, total_nutrients, diaas_ingredients) for one meal.

    Shared by _meal_totals (per-meal DIAAS) and _day_analysis (day-level pooled
    DIAAS across every meal on a date) — both need the same per-item nutrient
    scaling and recipe-ingredient expansion; only what they do with the result
    (compute DIAAS per meal vs. accumulate across meals first) differs."""
    raw_items = _db.meal_get_items(conn, meal_id)
    items = []
    ingredients = []
    total_nutrients: dict = {}
    recipe_names: dict[int, str | None] = {}

    def _from_recipe(rid):
        # A food logged as one ingredient of a recipe: (id, name), shown as
        # "part of" on the meal page. None once the recipe is deleted.
        if not rid:
            return None
        if rid not in recipe_names:
            r = _db.recipe_get(conn, rid)
            recipe_names[rid] = r["name"] if r else None
        return {"id": rid, "name": recipe_names[rid]} if recipe_names[rid] else None

    for row in raw_items:
        if row["item_type"] == "food" and row["fdc_id"]:
            cached = _db.get_cached_food(conn, row["fdc_id"])
            nuts_100g = json.loads(cached["nutrients_json"]) if cached and cached["nutrients_json"] else {}
            portions = json.loads(cached["portions_json"]) if cached and cached["portions_json"] else []
            grams = float(row["amount"])
            supp = _supplements.is_supplement(cached)
            scaled = _usda.scale_nutrients(_supplements.tag(_water.tag(nuts_100g, _water.is_drink(cached)), supp),
                                           grams)
            for k, v in scaled.items():
                total_nutrients[k] = total_nutrients.get(k, 0.0) + v
            items.append({
                "id":        row["id"],
                "food_name": row["food_name"],
                "fdc_id":    row["fdc_id"],
                "recipe_id": None,
                "amount":    grams,
                "unit":      "g",
                "typed_unit": row["unit"],
                "notes":     row["notes"] or "",
                "added_time": row["added_time"] or "",
                "has_nuts":  bool(nuts_100g),
                "portions":  portions,
                "from_recipe": _from_recipe(row["from_recipe_id"]),
            })
            if nuts_100g:
                ingredients.append({
                    "food_name":      row["food_name"],
                    "fdc_id":         row["fdc_id"],
                    "nutrients_100g": _supplements.tag(nuts_100g, supp),
                    "grams":          grams,
                    "is_supplement":  supp,
                    # The meal item it is (the by-item table of Top contributions by nutritional element).
                    "item_id":        row["id"],
                    "item_name":      row["food_name"],
                    "item_fdc_id":    row["fdc_id"],
                    "item_recipe_id": None,
                })

        elif row["item_type"] == "recipe" and row["recipe_id"]:
            servings_consumed = float(row["amount"])
            recipe = _db.recipe_get(conn, row["recipe_id"])
            total_servings = float(recipe["servings"] or 1) if recipe else 1.0
            portion_factor = servings_consumed / total_servings
            per_serving = _recipe_nutrients_per_serving(row["recipe_id"], conn)
            scaled = {k: v * servings_consumed for k, v in per_serving.items()}
            for k, v in scaled.items():
                total_nutrients[k] = total_nutrients.get(k, 0.0) + v
            # Expand recipe ingredients into DIAAS ingredient list (handles sub-recipes)
            # Each of the recipe's foods remembers the meal item it came
            # from, so Top contributions by nutritional element can also rank whole recipes.
            ingredients.extend({**leaf, "item_id": row["id"], "item_name": row["food_name"],
                                "item_fdc_id": None, "item_recipe_id": row["recipe_id"]}
                               for leaf in _expand_recipe_ingredients(row["recipe_id"], portion_factor, conn))
            items.append({
                "id":             row["id"],
                "food_name":      row["food_name"],
                "fdc_id":         None,
                "recipe_id":      row["recipe_id"],
                "amount":         servings_consumed,
                "unit":           "serving" + ("s" if servings_consumed != 1 else ""),
                # "grams"/"serving_g"/"serving_changed" are filled in by
                # _annotate_recipe_amounts() below.
                "notes":          row["notes"] or "",
                "added_time":     row["added_time"] or "",
                "has_nuts":       bool(per_serving),
                "recipe_deleted": recipe is None,
                "item_type":      "recipe",
                "serving_grams":  row["serving_grams"],
            })

    _annotate_recipe_amounts(items, conn)
    _annotate_food_amounts(items, conn, unit_key="typed_unit")
    _mark_water(conn, items)
    return items, total_nutrients, _group_ingredients_by_food(ingredients)


def _meal_totals(meal_id: int) -> tuple[list, dict, dict | None, list]:
    """Return (items_with_nutrients, total_nutrients, diaas_result, ingredients)."""
    with _db.get_db() as conn:
        items, total_nutrients, ingredients = _meal_expand_for_diaas(meal_id, conn)
        diaas_result = None
        if ingredients:
            try:
                diaas_result = _diaas.meal_level_diaas(ingredients, conn)
            except Exception:
                pass

    return items, total_nutrients, diaas_result, ingredients


# ---------------------------------------------------------------------------
# Meal routes
# ---------------------------------------------------------------------------

def _compute_and_store_meal_bcp(meal_id: int) -> float | None:
    """Compute DIAAS-based DCP and calories for a meal and persist them. Returns dcp_g or None.

    Falls back to summing recipe items' precomputed dcp_g when ingredient-level
    AA data is unavailable."""
    _, total_nutrients, diaas_result, _ = _meal_totals(meal_id)
    diaas = _build_diaas_display(diaas_result)
    bcp_g = diaas["dcp_g"] if diaas else None
    calories = total_nutrients.get("calories") if total_nutrients else None
    with _db.get_db() as conn:
        if bcp_g is None:
            bcp_g = recipe_dcp_fallback(meal_id, conn)
        _db.meal_set_bcp(conn, meal_id, bcp_g, calories, total_nutrients)
    return bcp_g


def _refresh_stale_meals() -> None:
    """Recompute and persist DCP/calories/nutrient snapshot for every meal in
    stale_meals — flagged when a food it logs (directly or inside a recipe)
    or a recipe it logs (directly or as a sub-recipe) changed — then refresh
    % goal for each affected date. Each meal's flag is cleared before it's
    recomputed, and a failure is logged to recompute_errors rather than
    raised, so one bad meal can't block every page load forever."""
    with _db.get_db() as conn:
        stale_ids = _db.stale_meal_ids(conn)
    if not stale_ids:
        return
    dates = set()
    for meal_id in stale_ids:
        with _db.get_db() as conn:
            _db.clear_stale_meal(conn, meal_id)
            meal = _db.meal_get(conn, meal_id)
        if meal is None:
            continue
        try:
            _compute_and_store_meal_bcp(meal_id)
        except Exception as exc:
            with _db.get_db() as conn:
                _db.log_recompute_error(conn, "meal", meal_id, f"Meal recompute after a food/recipe change failed: {exc}")
            continue
        dates.add(meal["meal_date"])
    for meal_date in dates:
        _refresh_day_pct_goal(meal_date)


def _refresh_day_pct_goal(meal_date: str) -> None:
    """Recompute day_pct_goal for every meal on meal_date from stored bcp_g,
    against the profile pinned to that date (not whatever is active now).

    Includes meals not yet marked complete — DCP is auto-saved as items are
    added, so an in-progress meal already contributes to the day total
    (matches the day-detail page's own pooled DIAAS analysis, and
    db.meal_dates_with_bcp's day_bcp aggregate used by the Daily Summary
    Recent Days table)."""
    with _db.get_db() as conn:
        date_rows = _db.meal_list_by_date(conn, meal_date)
        protein_target = _day_profile.protein_target_for_date(conn, meal_date, diet_pref=_current_diet_pref())
    vals = [r["bcp_g"] for r in date_rows if r["bcp_g"] is not None]
    if not vals or not protein_target:
        pct = None
    else:
        pct = round(sum(vals) / protein_target * 100, 1)
    for dr in date_rows:
        with _db.get_db() as conn:
            _db.meal_set_day_pct_goal(conn, dr["id"], pct)


def _meals_list_ctx(meals_rows, limit: int, total: int, before_date: str | None, sort: str = "date") -> dict:
    """Build template context for the meals list, including day DCP aggregates."""
    meals = [dict(m) for m in meals_rows]
    hidden = max(0, total - len(meals))

    # Extra user-chosen nutrient columns (stored in prefs.json). Drop
    # Calories — this list already shows it via its own fixed column below,
    # so picking it here too would just duplicate it (Recent Days, sharing
    # this same picker, still shows it if chosen — see MEALS_LIST_FIXED_KEYS).
    from numa_app.services.meal_list_columns import (
        saved_or_default as _saved_or_default_meal_nutrients, label_for as _meal_label_for, format_value as _meal_format_value,
        MEALS_LIST_FIXED_KEYS,
    )
    nutrient_keys = [k for k in _saved_or_default_meal_nutrients(_load_prefs_file())
                      if k not in MEALS_LIST_FIXED_KEYS]
    # "Raw protein" here (not just "Protein"), to distinguish it from the
    # digestibility-adjusted Meal/Day DCP columns shown alongside it — the
    # generic "Protein" label from label_for() is fine everywhere else.
    meal_nutrient_cols = [
        {"key": k, "label": "Raw protein (g)" if k == "protein_g" else _meal_label_for(k)}
        for k in nutrient_keys
    ]
    for m in meals:
        snapshot = json.loads(m["nutrients_snapshot_json"]) if m.get("nutrients_snapshot_json") else None
        m["nutrient_values"] = {
            k: (_meal_format_value(k, snapshot[k]) if snapshot and snapshot.get(k) is not None else None)
            for k in nutrient_keys
        }

    # Build day DCP totals from persisted bcp_g (any meal with a computed
    # value counts — DCP is auto-saved as items are added, regardless of
    # whether the meal has been marked complete). A day is flagged
    # provisional if any contributing meal is still incomplete, so the
    # template can mark the total as subject to change.
    dates_in_page = {m["meal_date"] for m in meals}
    day_bcp: dict[str, float | None] = {}
    day_provisional: dict[str, bool] = {}
    # Each date's % goal is scored against the profile pinned to *that* date,
    # not whatever profile is active now — dates in the same page can span a
    # profile switch.
    day_protein_target: dict[str, float | None] = {}
    day_profile_name: dict[str, str | None] = {}
    diet_pref = _current_diet_pref()
    # Each date's daily goals (from its pinned profile), for the "(N%)" under
    # each meal's nutrient figure: that meal's share of the day's goal.
    day_rda: dict[str, dict | None] = {}
    day_follows: dict[str, bool] = {}
    for d in dates_in_page:
        with _db.get_db() as conn:
            date_rows = _db.meal_list_by_date(conn, d)
            day_protein_target[d] = _day_profile.protein_target_for_date(conn, d, diet_pref=diet_pref)
            dp_row = _db.day_profile_get(conn, d)
            day_rda_profile = _day_profile.get_profile_for_date(conn, d)
        day_rda[d] = _load_rda(day_rda_profile) if day_rda_profile else None
        day_profile_name[d] = dp_row["profile_name"] if dp_row else None
        day_follows[d] = _day_profile.follows_current(dp_row)
        contributing = [r for r in date_rows if r["bcp_g"] is not None]
        vals = [r["bcp_g"] for r in contributing]
        day_bcp[d] = round(sum(vals), 1) if vals else None
        day_provisional[d] = any(not r["complete"] for r in contributing)

    show_profile_col = len(_profile.list_profiles()) > 1
    show_pct_col = any(v is not None for v in day_protein_target.values())
    # Cosmetic header figure only ("goal = N g/day") — per-row math always
    # uses each date's own target above, not this.
    header_protein_target = _load_rda()
    header_protein_target = (
        header_protein_target["protein_g"][0]
        if header_protein_target and header_protein_target.get("protein_g") and header_protein_target["protein_g"][0] > 0
        else None
    )

    # Tag each meal with first-of-date flag so template can place Day DCP correctly
    seen_dates: set[str] = set()
    for m in meals:
        d = m["meal_date"]
        m["first_of_date"] = d not in seen_dates
        seen_dates.add(d)
        m["day_bcp"] = day_bcp.get(d)
        m["day_provisional"] = day_provisional.get(d, False)
        m["day_profile_name"] = day_profile_name.get(d)
        m["day_has_profile"] = day_profile_name.get(d) is not None
        m["day_follows_current"] = day_follows.get(d, False)
        rda = day_rda.get(d) or {}
        snapshot = json.loads(m["nutrients_snapshot_json"]) if m.get("nutrients_snapshot_json") else {}
        m["nutrient_pcts"] = {
            k: round(snapshot[k] / rda[k][0] * 100)
            for k in nutrient_keys
            if snapshot.get(k) is not None and k in rda and rda[k][0] and rda[k][0] > 0
        }
        cal_goal = rda["calories"][0] if "calories" in rda else None
        m["calories_pct"] = (round(m["calories"] / cal_goal * 100)
                             if m.get("calories") is not None and cal_goal else None)
        target = day_protein_target.get(d)
        if target and day_bcp.get(d) is not None:
            m["day_pct"] = round(day_bcp[d] / target * 100, 0)  # type: ignore[operator]
        else:
            m["day_pct"] = None

    # Each meal's glycemic load, worked out live (nothing is stored); hidden
    # with every other GL figure when GI is turned off in Settings. The GL
    # sort (meals_list) has usually worked these out already.
    show_gl_col = _track_gl() and not _gi_opt_out()
    if show_gl_col:
        for m in meals:
            if "gl" not in m:
                m["gl"] = _compute_gl(m["id"])

    return {
        "meals":          meals,
        "total":          total,
        "hidden":         hidden,
        "limit":          limit,
        "today":          datetime.date.today().isoformat(),
        "date_filter":    before_date or "",
        "sort":           sort,
        "protein_target": header_protein_target,
        "show_pct_col":   show_pct_col,
        "show_profile_col": show_profile_col,
        "meal_nutrient_cols": meal_nutrient_cols,
        "show_gl_col":    show_gl_col,
    }


_MEALS_SORT_KEYS = {"date", "name", "meal_bcp", "calories", "gl"}


def _meals_sorted_by_gl(limit: int, before_date: str | None) -> list[dict]:
    """The `limit` meals with the highest glycemic load. GL isn't stored, so
    every meal in range is worked out and sorted here rather than in SQL: an
    incomplete figure sorts by the part that could be counted (a lower
    bound), and a meal with no figure at all goes last, newest first."""
    with _db.get_db() as conn:
        rows = [dict(r) for r in _db.meal_list_recent(conn, limit=-1, before_date=before_date)]
    for m in rows:
        m["gl"] = _compute_gl(m["id"])
    # Stable sort: ties keep meal_list_recent()'s newest-first order.
    rows.sort(key=lambda m: (m["gl"]["total"] is None, -(m["gl"]["total"] or 0.0)))
    return rows[:limit]


@app.get("/meals", response_class=HTMLResponse)
def meals_list(request: Request, limit: int = 9, date: str = "", sort: str | None = None):
    sort = _resolve_sort(sort, "sort_meals", "date", _MEALS_SORT_KEYS)
    before_date = date.strip() or None
    limit = max(1, limit)
    if sort == "gl" and (_gi_opt_out() or not _track_gl()):
        sort = "date"
    with _db.get_db() as conn:
        meals_rows = (None if sort == "gl" else
                      _db.meal_list_recent(conn, limit=limit, before_date=before_date, sort=sort))
        total = _db.meal_count_recent(conn, before_date=before_date)
    if sort == "gl":
        meals_rows = _meals_sorted_by_gl(limit, before_date)
    return templates.TemplateResponse(request, "meals.html",
                                      _meals_list_ctx(meals_rows, limit, total, before_date, sort))


@app.post("/meals/compute-bcp", response_class=RedirectResponse)
def meals_compute_bcp(redirect_to: str = Form("/meals"), scope: str = Form("all")):
    """Recompute and persist DCP + calories for complete meals in the chosen scope
    (all meals and days / last 30 days / last 10 days)."""
    with _db.get_db() as conn:
        if scope == "30":
            since = (datetime.date.today() - datetime.timedelta(days=29)).isoformat()
            to_compute = _db.meal_list_complete_since(conn, since)
        elif scope == "10":
            since = (datetime.date.today() - datetime.timedelta(days=9)).isoformat()
            to_compute = _db.meal_list_complete_since(conn, since)
        else:
            to_compute = _db.meal_list_complete(conn)

    for meal in to_compute:
        _compute_and_store_meal_bcp(meal["id"])

    # Each affected date is scored against its own pinned profile, not
    # whatever profile is active now — a bulk recompute spanning many days
    # must not silently reattribute old days to today's profile.
    affected_dates = {meal["meal_date"] for meal in to_compute}
    for meal_date in affected_dates:
        _refresh_day_pct_goal(meal_date)

    return RedirectResponse(redirect_to, status_code=303)


# ── Daily starting items (Settings → 10) ─────────────────────────────────
# Foods and recipe portions added to the first meal created on a date with no
# meals yet (a daily supplement, the morning coffee). Kept in prefs.json as
# [{"code": "U171477", "amount": "1 cup"}, ...]: the code and the amount as
# typed, read again each time they are added, so a food's portions or a
# recipe's serving weight are the ones it has that day.

def _daily_start_items() -> list[dict]:
    """The saved daily starting items, in order: [{"code", "amount"}]."""
    raw = _load_prefs_file().get("daily_start_items") or []
    if not isinstance(raw, list):
        return []
    return [{"code": str(r.get("code", "")).strip(), "amount": str(r.get("amount", "")).strip()}
            for r in raw if isinstance(r, dict) and str(r.get("code", "")).strip()]


def _daily_start_resolve(conn, code: str, amount: str) -> dict:
    """What one daily starting item adds: {"kind": "food"|"recipe", "id",
    "code", "name", "amount" (grams or servings), "unit" (as stored on the
    meal item), "shown"}. Raises entry_parse.EntryError with a sentence for
    the person when the code or the amount can't be used. A food must be in
    the Food Cache already: adding one is never a USDA look-up."""
    try:
        kind, ident = _parse_code(code)
    except ValueError as e:
        raise _entry_parse.EntryError(str(e)) from None
    shown_code = _classify_food_id(ident if kind == "food" else None,
                                   ident if kind == "recipe" else None)
    code = shown_code[0] if shown_code else code.strip()
    if kind == "food":
        cached = _db.get_cached_food(conn, ident)
        if not cached:
            raise _entry_parse.EntryError(
                f"{code}: no food with this code is in your Food Cache. Find it with a search and add it to "
                f"a meal or your pantry once, and it will be.")
        name = cached["name"]
        portions = json.loads(cached["portions_json"] or "[]") or []
        grams, label = _parse_portion_str(amount or "100 g", portions, name)
        if not grams:
            raise _entry_parse.EntryError(f"{code} ({name}): {label}")
        return {"kind": "food", "id": ident, "code": code, "name": name, "amount": grams,
                "unit": label, "shown": _added_amount(grams, label)}
    recipe = _db.recipe_get(conn, ident)
    if not recipe:
        raise _entry_parse.EntryError(f"{code}: no recipe has this code.")
    name = recipe["name"]
    serving_g = recipe_serving_grams(ident, conn)
    try:
        servings, _typed = _parse_recipe_amount(amount or "1 serving", recipe, serving_g)
    except _entry_parse.EntryError as e:
        raise _entry_parse.EntryError(f"{code} ({name}): {e}") from None
    servings = round(servings, 4)
    unit = f"{servings:g} serving" + ("s" if servings != 1 else "")
    shown = unit + (f" ({servings * serving_g:.4g} g)" if serving_g else "")
    return {"kind": "recipe", "id": ident, "code": code, "name": name, "amount": servings,
            "unit": unit, "shown": shown}


def _daily_start_add(conn, meal_id: int) -> tuple[list[int], list[str]]:
    """Add the daily starting items to a meal. Returns (the new meal item
    ids, a sentence for each item that couldn't be added, e.g. a food since
    deleted). Never stops at a bad item: the others are still added."""
    new_ids, problems = [], []
    for item in _daily_start_items():
        try:
            r = _daily_start_resolve(conn, item["code"], item["amount"])
        except _entry_parse.EntryError as e:
            problems.append(str(e))
            continue
        if r["kind"] == "food":
            new_ids.append(_db.meal_add_food(conn, meal_id, r["id"], r["name"], r["amount"], r["unit"]))
        else:
            new_ids.append(_db.meal_add_recipe(conn, meal_id, r["id"], r["name"], r["amount"], unit=r["unit"]))
    return new_ids, problems


def _daily_start_draft(raw: str) -> list[dict]:
    """The rows a refused Settings → 10 save sent back (start_draft), so the
    form shows what was typed rather than the saved list."""
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [{"code": str(r.get("code", "")), "amount": str(r.get("amount", ""))}
            for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _daily_start_rows(items: list[dict]) -> list[dict]:
    """Settings → 10's table: each item with what its code names now, or why
    it can't be added."""
    rows = []
    with _db.get_db() as conn:
        for item in items:
            row = dict(item, name="", shown="", problem="")
            if item["code"]:
                try:
                    r = _daily_start_resolve(conn, item["code"], item["amount"])
                    row.update(name=r["name"], shown=r["shown"])
                except _entry_parse.EntryError as e:
                    row["problem"] = str(e)
            rows.append(row)
    return rows


@app.post("/meals/create", response_class=RedirectResponse)
def meal_create(
    name: str = Form(""),
    meal_date: str = Form(""),
):
    from urllib.parse import urlencode

    name = name.strip() or "Meal"
    meal_date = meal_date.strip() or datetime.date.today().isoformat()
    start_ids, start_problems = [], []
    with _db.get_db() as conn:
        # The first meal of a day gets the daily starting items (Settings → 10).
        first_of_day = not _db.meal_list_by_date(conn, meal_date)
        meal_id = _db.meal_create(conn, name, meal_date)
        _day_profile.ensure_day_profile(conn, meal_date)
        if first_of_day:
            start_ids, start_problems = _daily_start_add(conn, meal_id)
    params = []
    if start_ids:
        params.append(("start_ids", ",".join(str(i) for i in start_ids)))
    params += [("start_problem", p) for p in start_problems]
    qs = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/meal/{meal_id}{qs}", status_code=303)


@app.post("/meal/{meal_id}/refresh-aa", response_class=RedirectResponse)
def meal_refresh_aa(meal_id: int):
    """Fetch AA nutrient data from USDA for all foods in this meal that lack
    it — or whose amino acids are only estimates (db.estimated_keys), which
    USDA's measured values replace. Otherwise fills blanks only."""
    with _db.get_db() as conn:
        items = _db.meal_get_items(conn, meal_id)
    filled, differs = 0, []
    for item in items:
        if item["item_type"] != "food" or not item["fdc_id"]:
            continue
        fdc_id = item["fdc_id"]
        with _db.get_db() as conn:
            cached = _db.get_cached_food(conn, fdc_id)
        if not cached or cached["user_drafted"]:
            continue
        data_type = cached["data_type"] or ""
        if data_type == "Branded":
            continue
        nutrients = json.loads(cached["nutrients_json"])
        if _usda.has_confirmed_aa_data(nutrients):
            continue
        try:
            detail = _usda.get_food_detail(fdc_id)
        except Exception:
            continue
        incoming = detail.get("nutrients", {}) or {}
        if not _usda.has_amino_acid_data(incoming):
            continue
        # Fill blanks only — never overwrite a value the food already has
        # (it may be the user's own edit, amino acids scaled from another
        # food included). Foods where USDA's copy also differs on existing
        # values are listed for a per-value review.
        review = _incoming_review.nutrient_review(nutrients, incoming, _EDIT_NUTRIENT_GROUPS,
                                                  prefer_incoming=False)
        rows = [f for g in review["groups"] for f in g["fields"]]
        fills = {f["key"]: f["incoming"] for f in rows if f["status"] == "fill"}
        if any(f["status"] == "differs" for f in rows):
            differs.append(fdc_id)
        if fills:
            with _db.get_db() as conn:
                _db.merge_user_supplied_nutrients(conn, fdc_id, fills, overwrite=True, mark_edited=False)
                _db.update_estimated_keys(conn, fdc_id, remove=fills.keys())
                _recipe_dcp.cascade_food_change(fdc_id, conn)
            filled += 1
    url = f"/meal/{meal_id}?aa_refreshed={filled}"
    if differs:
        url += "&aa_differs=" + ",".join(str(i) for i in differs)
    return RedirectResponse(url + "#sec-protein-quality", status_code=303)


@app.get("/meal/{meal_id}", response_class=HTMLResponse)
def meal_view(request: Request, meal_id: int, q: str = "", add_error: str = "", sort: str | None = None,
                     item_sort: str | None = None, item_view: str | None = None,
                     source: list[str] | None = Query(default=None),
                     limit: int | None = None,
                     ignore_complements: list[str] = Query(default=[]),
                     unignore: list[str] = Query(default=[]),
                     comp_sort: str | None = None, diaas_sort: str | None = None,
                     anchor_name: list[str] = Query(default=[]),
                     anchor_grams: list[str] = Query(default=[]),
                     uncap: list[str] = Query(default=[]),
                     rank: str | None = None, top_n: str | None = None,
                     aa_refreshed: int | None = None, aa_differs: str = "", added_check: str = ""):
    sort = _resolve_sort(sort, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    item_sort = _resolve_sort(item_sort, "sort_meal_items", "alpha", {"alpha", "entry"})
    item_view = _resolve_sort(item_view, "view_meal_items", "logged", set(_miv.VIEWS))
    # "Refresh from USDA" result: foods it filled, and foods whose USDA copy
    # also differs on values they already have (left alone; review offered).
    aa_differ_foods: list[dict] = []
    for tok in aa_differs.split(","):
        try:
            did = int(tok)
        except ValueError:
            continue
        with _db.get_db() as conn:
            row = _db.get_cached_food(conn, did)
        if row:
            aa_differ_foods.append({"fdc_id": did, "name": row["name"]})
    source = _resolve_source_filter(source, "sort_food_search_source")
    limit = _resolve_result_limit(limit)
    comp_sort = _resolve_sort(comp_sort, "sort_complements", "dcp", _COMP_SORT_MODES)
    diaas_sort = _resolve_sort(diaas_sort, "sort_diaas_improvers", "effect", _DIAAS_SORT_MODES)
    top_n = _resolve_contributor_top_n(top_n, "meal")
    with _db.get_db() as conn:
        meal = _db.meal_get(conn, meal_id)
        if not meal:
            return RedirectResponse("/meals", status_code=303)
        sibling_meals = [
            dict(m) for m in _db.meal_list_by_date(conn, meal["meal_date"])
            if m["id"] != meal_id
        ]
        # Items' Move to meal / Copy to meal list: recent meals, latest first.
        other_meals = [dict(m) for m in _db.meals_recent(conn, exclude_id=meal_id)]
    if not meal:
        return RedirectResponse("/meals", status_code=303)
    # With other meals that day, the sidebar opens with the day's DCP: the
    # Full Day page's figure (every meal's foods pooled, _day_analysis), so
    # the two pages agree.
    day_dcp_g = None
    if sibling_meals:
        _dm, _dn, _day_diaas, _di = _day_analysis(meal["meal_date"])
        _dd = _build_diaas_display(_day_diaas)
        day_dcp_g = _dd["dcp_g"] if _dd else None

    items, total_nutrients, diaas_result, meal_ingredients = _meal_totals(meal_id)
    # Items' other two views (Foods; Foods & recipes) — built from entry order.
    item_view_rows = None
    if item_view != "logged":
        with _db.get_db() as conn:
            item_view_rows = (_miv.foods_view(items, conn) if item_view == "foods"
                              else _miv.whole_view(items))
        item_view_rows = _miv.sort_rows(item_view_rows, item_sort)
    items = _sort_meal_items_display(items, item_sort)

    contributor_options = _contributor_rank_options(total_nutrients)
    rank = _resolve_contributor_rank(rank, contributor_options, "meal")
    with _db.get_db() as conn:
        contributor_result = _build_contributors(meal_ingredients, rank, top_n, conn,
                                                 gl_scope={"meal_id": meal_id})
        # The same ranking with each recipe kept whole — only worth a second
        # table when the meal has a recipe in it.
        contributor_by_item = None
        if rank and any(it.get("recipe_id") for it in items) and not (
                rank == _GL_RANK_KEY and not _track_gl()):
            by_item = _rank_by_meal_item(meal_ingredients, rank, conn, is_dcp=rank == "protein_g",
                                         is_gl=rank == _GL_RANK_KEY, gi_opt_out=_gi_opt_out())
            shown = by_item["items"]
            if contributor_result["top_n"] != "all":
                shown = shown[:int(contributor_result["top_n"])]
            contributor_by_item = {"items": shown, "total": by_item["total"], "count": len(by_item["items"])}

    # Search results for add-food panel
    search_results = []
    if q:
        search_results = _run_food_search(q, source, limit, sort=sort, external=False, clean_query=True)

    with _db.get_db() as conn:
        day_profile_obj = _day_profile.get_profile_for_date(conn, meal["meal_date"])
    rda = _load_rda(day_profile_obj)
    optimal = _load_optimal(day_profile_obj)
    max_limits = _load_max_limits(day_profile_obj)

    # Compute daily totals (this meal + siblings) for the day total % column
    daily_nutrients: dict | None = None
    if rda and total_nutrients:
        day_parts = [total_nutrients]
        for sib in sibling_meals:
            _, sib_nuts, _, _ = _meal_totals(sib["id"])
            if sib_nuts:
                day_parts.append(sib_nuts)
        if len(day_parts) > 1:
            daily_nutrients = {}
            for p in day_parts:
                for k, v in p.items():
                    daily_nutrients[k] = daily_nutrients.get(k, 0.0) + v
        else:
            daily_nutrients = total_nutrients

    diaas_display = _build_diaas_display(diaas_result)

    # Persist the calculated DCP and calories so they show up on Meals & Log.
    _compute_and_store_meal_bcp(meal_id)
    if meal["complete"]:
        _refresh_day_pct_goal(meal["meal_date"])

    aa_nutrients   = _meal_aa_nutrients(meal_id)
    gl = _compute_gl(meal_id)
    gl_so_far = _gl_day_so_far(meal, gl) if _track_gl() else None

    item_antinutrients = []
    seen_names: set[str] = set()
    with _db.get_db() as conn:
        for item in items:
            food_name = item.get("food_name", "")
            if item.get("recipe_id"):
                for ing in _expand_recipe_ingredients(item["recipe_id"], 1.0, conn):
                    n = ing["food_name"]
                    if n not in seen_names:
                        seen_names.add(n)
                        flags = _usda.get_antinutrient_flags(n)
                        if flags:
                            item_antinutrients.append({"food_name": n, "flags": flags,
                                                       "fdc_id": ing.get("fdc_id"), "recipe_id": ing.get("recipe_id")})
            elif item.get("fdc_id") and food_name and food_name not in seen_names:
                seen_names.add(food_name)
                flags = _usda.get_antinutrient_flags(food_name)
                if flags:
                    item_antinutrients.append({"food_name": food_name, "flags": flags, "fdc_id": item["fdc_id"]})

    ox_items = []
    with _db.get_db() as conn:
        for it in items:
            if it.get("recipe_id"):
                portion_factor = float(it["amount"] or 1)
                recipe = _db.recipe_get(conn, it["recipe_id"])
                if recipe:
                    r_servings = float(recipe["servings"] or 1)
                    factor = portion_factor / r_servings
                else:
                    factor = portion_factor
                for ing in _expand_recipe_ingredients(it["recipe_id"], factor, conn):
                    if ing.get("fdc_id") and ing["fdc_id"] > 0:
                        ox_items.append({
                            "fdc_id":    ing["fdc_id"],
                            "food_name": ing["food_name"],
                            "amount_g":  ing["grams"],
                        })
            elif it.get("fdc_id"):
                ox_items.append({
                    "fdc_id":    it["fdc_id"],
                    "food_name": it["food_name"],
                    "amount_g":  it["amount"],
                })
    oxalate = _oxalate_for_items(ox_items)

    return templates.TemplateResponse(request, "meal.html", {
        **_added_food_note(added_check),
        "recalc_notes": _recalc_notes([meal_id]),
        "calorie_warnings": _calorie_warnings(meal_ingredients),
        "aa_refreshed":    aa_refreshed,
        "aa_differ_foods": aa_differ_foods,
        "meal":                dict(meal),
        "items":               items,
        "item_sort":           item_sort,
        "item_view":           item_view,
        "item_view_rows":      item_view_rows,
        # Each logged item by id: the Edit pop-ups on the Foods / Foods &
        # recipes rows and the "Added" line open the item they stand for.
        "items_by_id":         {it["id"]: it for it in items},
        "nutrient_sections":   _nutrient_sections(total_nutrients, rda, daily_nutrients,
                                                  optimal=optimal, max_limits=max_limits,
                                                  dcp_g=diaas_display["dcp_g"] if diaas_display else None,
                                                  dcp_missing=diaas_display["missing"] if diaas_display else None) if total_nutrients else [],
        "diaas":               diaas_display,
        "dcp_missing_names":   diaas_display["missing"] if diaas_display else [],
        "protein_adequacy":    _protein_adequacy(total_nutrients, diaas_display["dcp_g"] if diaas_display else None, rda),
        "protein_per_meal":    _ppm.meal_check(diaas_display["dcp_g"] if diaas_display else None,
                                               total_nutrients.get("protein_g") or 0.0,
                                               total_nutrients.get("aa_leucine_g"),
                                               _ppm.per_meal_amount(day_profile_obj)) if total_nutrients else None,
        "protein_per_meal_amount": _ppm.per_meal_amount(day_profile_obj),
        "complements":         _complement_suggestions(aa_nutrients, _diaas.pooled_tid(diaas_result) if diaas_result else None, context="meal", ingredients=meal_ingredients, exclude_names=_effective_ignored(ignore_complements, unignore), comp_sort=comp_sort, diaas_sort=diaas_sort, anchor_overrides=_parse_anchor_overrides(anchor_name, anchor_grams), uncap_names=set(uncap)),
        "ignored_complements": sorted(_effective_ignored(ignore_complements, unignore)),
        "gl":                  gl,
        "gl_so_far":           gl_so_far,
        "item_antinutrients":  item_antinutrients,
        "oxalate":             oxalate,
        "q":                   q,
        "sort":                sort,
        "source":              source,
        "limit":               limit,
        "external_source_labels": _external_source_labels(source),
        "source_filters":      _SEARCH_SOURCE_FILTERS,
        "source_labels":       _SEARCH_SOURCE_LABELS,
        "omitted_sources":     _omitted_source_labels(source),
        "search_results":      search_results,
        "today":               datetime.date.today().isoformat(),
        "has_profile":         rda is not None,
        "has_optimal":        bool(optimal),
        "has_ul":             bool(max_limits),
        "has_day_pct":         daily_nutrients is not None,
        "sibling_meals":       sibling_meals,
        "day_dcp_g":           day_dcp_g,
        "other_meals":         other_meals,
        "add_error":           add_error,
        "contributor_options": contributor_options,
        "contributor_rank":    rank,
        "contributor_unit":    _contributor_unit(rank),
        "contributor_gl":      contributor_result if contributor_result.get("is_gl") else None,
        "contributor_missing": contributor_result["missing"],
        "contributor_by_item": contributor_by_item,
        "contributors":        contributor_result["items"],
        "contributor_total":   contributor_result["total"],
        "contributor_count":   contributor_result["count"],
        "contributor_top_n":         contributor_result["top_n"],
        "contributor_top_n_options": contributor_result["top_n_options"],
        "contributor_is_dcp":        contributor_result["is_dcp"],
    })


def _meal_print_context(meal_id: int) -> dict | None:
    with _db.get_db() as conn:
        meal = _db.meal_get(conn, meal_id)
    if not meal:
        return None

    items, total_nutrients, diaas_result, meal_ingredients = _meal_totals(meal_id)
    items = _sort_meal_items_display(items)

    with _db.get_db() as conn:
        day_profile_obj = _day_profile.get_profile_for_date(conn, meal["meal_date"])
    rda = _load_rda(day_profile_obj)
    optimal = _load_optimal(day_profile_obj)
    max_limits = _load_max_limits(day_profile_obj)

    diaas_display = _build_diaas_display(diaas_result)
    aa_nutrients = _meal_aa_nutrients(meal_id)
    gl = _compute_gl(meal_id)

    item_antinutrients = []
    seen_names: set[str] = set()
    with _db.get_db() as conn:
        for item in items:
            food_name = item.get("food_name", "")
            if item.get("recipe_id"):
                for ing in _expand_recipe_ingredients(item["recipe_id"], 1.0, conn):
                    n = ing["food_name"]
                    if n not in seen_names:
                        seen_names.add(n)
                        flags = _usda.get_antinutrient_flags(n)
                        if flags:
                            item_antinutrients.append({"food_name": n, "flags": flags,
                                                       "fdc_id": ing.get("fdc_id"), "recipe_id": ing.get("recipe_id")})
            elif item.get("fdc_id") and food_name and food_name not in seen_names:
                seen_names.add(food_name)
                flags = _usda.get_antinutrient_flags(food_name)
                if flags:
                    item_antinutrients.append({"food_name": food_name, "flags": flags, "fdc_id": item["fdc_id"]})

    ox_items = []
    with _db.get_db() as conn:
        for it in items:
            if it.get("recipe_id"):
                portion_factor = float(it["amount"] or 1)
                recipe = _db.recipe_get(conn, it["recipe_id"])
                if recipe:
                    r_servings = float(recipe["servings"] or 1)
                    factor = portion_factor / r_servings
                else:
                    factor = portion_factor
                for ing in _expand_recipe_ingredients(it["recipe_id"], factor, conn):
                    if ing.get("fdc_id") and ing["fdc_id"] > 0:
                        ox_items.append({
                            "fdc_id":    ing["fdc_id"],
                            "food_name": ing["food_name"],
                            "amount_g":  ing["grams"],
                        })
            elif it.get("fdc_id"):
                ox_items.append({
                    "fdc_id":    it["fdc_id"],
                    "food_name": it["food_name"],
                    "amount_g":  it["amount"],
                })
    oxalate = _oxalate_for_items(ox_items)

    return {
        "meal":               dict(meal),
        "meal_items":         items,
        "nutrient_sections":  _nutrient_sections(total_nutrients, rda, optimal=optimal, max_limits=max_limits,
                                                 dcp_g=diaas_display["dcp_g"] if diaas_display else None,
                                                 dcp_missing=diaas_display["missing"] if diaas_display else None) if total_nutrients else [],
        "diaas":              diaas_display,
        "dcp_missing_names":  diaas_display["missing"] if diaas_display else [],
        "protein_adequacy":   _protein_adequacy(total_nutrients, diaas_display["dcp_g"] if diaas_display else None, rda),
        "complements":        _complement_suggestions(aa_nutrients, _diaas.pooled_tid(diaas_result) if diaas_result else None, context="meal", ingredients=meal_ingredients),
        "gl":                 gl,
        "ingredient_antinutrients": item_antinutrients,
        "oxalate_agg":        oxalate,
        "has_profile":        rda is not None,
        "has_optimal":        bool(optimal),
        "has_ul":             bool(max_limits),
    }


def _meal_available_sections(ctx: dict) -> list[str]:
    available = []
    if ctx.get("meal_items"):
        available.append("items")
    if ctx.get("nutrient_sections"):
        available.append("nutrient_table")
    if ctx.get("diaas"):
        available.append("protein_summary")
        available.append("protein_quality")
    gl = ctx.get("gl")
    if _track_gl() and gl and gl.get("total") is not None:
        available.append("glycemic_load")
    if ctx.get("oxalate_agg") or ctx.get("ingredient_antinutrients"):
        available.append("antinutrients")
    complements = ctx.get("complements")
    if complements and not complements.get("no_data"):
        available.append("complements")
    return available


@app.get("/meal/{meal_id}/print", response_class=HTMLResponse)
def meal_print(
    request: Request,
    meal_id: int,
    sections: list[str] = Query(default=[]),
    sections_submitted: bool = Query(default=False),
    layout: str = Query(default=""),
    paper: str = Query(default=""),
    layout_submitted: bool = Query(default=False),
):
    ctx = _meal_print_context(meal_id)
    if ctx is None:
        return RedirectResponse("/meals", status_code=303)

    available = _meal_available_sections(ctx)
    prefs = _load_prefs_file()
    enabled = _print_sections.resolve_sections("meal", available, sections, sections_submitted, prefs)
    layout_ctx = _print_sections.resolve_layout_context(layout, paper, layout_submitted, prefs)
    save_update = layout_ctx.pop("_save_update")
    if sections_submitted or save_update:
        _save_prefs_file({**_print_sections.save_sections("meal", enabled, prefs), **save_update})

    return templates.TemplateResponse(request, "print.html", {
        "title":              ctx["meal"]["name"],
        "subtitle":           ctx["meal"]["meal_date"],
        "back_url":           f"/meal/{meal_id}",
        "back_label":         "Back to meal",
        "fixed_params":       {},
        "section_labels":     _print_sections.PRINT_SECTION_LABELS,
        "available_sections": available,
        "enabled":            enabled,
        "portion_label":      "this meal",
        **layout_ctx,
        **ctx,
    })


@app.get("/meal/{meal_id}/search-api-results", response_class=HTMLResponse)
def meal_search_api_results(request: Request, meal_id: int, q: str = "", sort: str | None = None,
                                   source: list[str] | None = Query(default=None),
                                   limit: int | None = None, q_also: str = ""):
    """Fetched by JS on the meal page after the initial (cache-only) render.
    Returns the FULL result set — local results merged with USDA/OFF and
    re-sorted together, not just the external rows appended below — so a
    weak local match never outranks a much better external one just because
    the local pass rendered first. The JS replaces the table body with this
    response rather than appending to it."""
    sort = _resolve_sort(sort, "sort_food_search", "relevance", _SEARCH_SORT_MODES)
    source = _resolve_source_filter(source, "sort_food_search_source")
    limit = _resolve_result_limit(limit)
    q = q.strip()
    results: list[dict] = []
    if q:
        results = _run_food_search(q, source, limit, sort=sort, clean_query=True, also=q_also)

    return templates.TemplateResponse(request, "_add_food_api_rows.html", {
        "meal_id": meal_id,
        "results": results,
        "q":       q,
    })


@app.post("/meal/{meal_id}/confirm-aa", response_class=RedirectResponse)
def meal_confirm_aa(
    meal_id: int,
    fdc_ids: list[int] = Form(...),
    q: str = Form(""),
    sort: str = Form(""),
    source: list[str] = Form([]),
    limit: int | None = Form(None),
):
    """Same as /food/confirm-aa, for the add-food search results on a meal's
    page — fetches and caches full USDA details for the selected foods so
    their '~✓' guess becomes a confirmed ✓ or ✗."""
    for fdc_id in fdc_ids:
        if fdc_id <= 0:
            continue
        with _db.get_db() as conn:
            cached = _db.get_cached_food(conn, fdc_id)
        if cached:
            continue
        try:
            detail = _usda.get_food_detail(fdc_id)
        except Exception:
            continue
        with _db.get_db() as conn:
            _db.cache_food(
                conn, fdc_id=detail["fdcId"], name=detail["name"],
                data_type=detail.get("dataType", ""),
                brand=detail.get("brand"),
                serving_size=detail.get("servingSize"),
                serving_unit=detail.get("servingUnit"),
                nutrients=detail.get("nutrients", {}),
                portions=detail.get("portions", []), category=detail.get("category"),
            )
            _recipe_dcp.cascade_food_change(detail["fdcId"], conn)

    from urllib.parse import urlencode
    params: dict[str, str | list[str]] = {"q": q}
    if sort:
        params["sort"] = sort
    if source:
        params["source"] = source
    if limit:
        params["limit"] = str(limit)
    return RedirectResponse(f"/meal/{meal_id}?{urlencode(params, doseq=True)}", status_code=303)


@app.post("/meal/{meal_id}/add", response_class=RedirectResponse)
def meal_add_food(
    meal_id: int,
    fdc_id: int = Form(...),
    food_name: str = Form(""),
    portion_str: str = Form("100 g"),
    off_code: str = Form(""),
    q: str = Form(""),
):
    from urllib.parse import quote, urlencode

    def _redirect(error: str | None = None, check: str = "") -> RedirectResponse:
        if error:
            params = {"add_error": error}
            if q:
                params["q"] = q
        else:
            # The search stays (q kept, explicitly even when empty so the
            # persist-search JS in base.html doesn't restore an older one),
            # so several results can be added one after another; `added`
            # names what was just added, above the results.
            params = {"q": q, "added": name, "added_amount": amount_shown,
                      "added_ids": str(new_id)}
            if check:
                params["added_check"] = check
        qs = f"?{urlencode(params)}"
        return RedirectResponse(f"/meal/{meal_id}{qs}", status_code=303)

    with _db.get_db() as conn:
        cached = _db.get_cached_food(conn, fdc_id)
    if not cached:
        try:
            detail = _fetch_uncached_food_detail(fdc_id, off_code)
            with _db.get_db() as conn:
                _db.cache_food(conn, fdc_id=detail["fdcId"], name=detail["name"],
                               data_type=detail.get("dataType", ""),
                               brand=detail.get("brand"),
                               serving_size=detail.get("servingSize"),
                               serving_unit=detail.get("servingUnit"),
                               nutrients=detail.get("nutrients", {}),
                               portions=detail.get("portions", []), category=detail.get("category"))
                _recipe_dcp.cascade_food_change(detail["fdcId"], conn)
            food_name = food_name or detail["name"]
            with _db.get_db() as conn:
                cached = _db.get_cached_food(conn, fdc_id)
        except Exception as e:
            return _redirect(error=f'Could not fetch details for "{food_name or fdc_id}": {e}')

    name = food_name or (cached["name"] if cached else "Unknown food")
    portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
    raw = portion_str.strip() or "100 g"
    grams, label = _parse_portion_str(raw, portions, name)
    if not grams:
        return _redirect(error=label)
    amount_shown = _added_amount(grams, label)
    # Store what was typed ("1/3 c", "2 × large egg") as the unit, the way a
    # recipe ingredient does, so a later portion correction can find it.
    with _db.get_db() as conn:
        new_id = _db.meal_add_food(conn, meal_id, fdc_id, name, grams, label)
        check = _added_food_check(conn, fdc_id)
    if _annotation_prompt_needed(fdc_id):
        # next= carries the search (explicitly, even when empty), so the
        # annotate flow lands back on the same results.
        back = f"/meal/{meal_id}?" + urlencode({"q": q, "added": name, "added_amount": amount_shown,
                                                  "added_ids": str(new_id),
                                                  **({"added_check": check} if check else {})})
        return RedirectResponse(f"/food/annotate/{fdc_id}?next={quote(back)}", status_code=303)
    return _redirect(check=check)


def _meal_add_recipe_as_ingredients(conn, meal_id: int, recipe_id: int, servings: float,
                                    added_time: str | None = None) -> list[int]:
    """Log `servings` of a recipe as its individual ingredients: one food
    row per leaf food, sub-recipes flattened all the way down (shared with
    the nutrient-total code), each remembering the recipe (from_recipe_id),
    so What-if can still find the set after it's been altered for this
    meal. Returns the new meal item ids. Docs: user-manual.md #meal-to-ingredients"""
    recipe = _db.recipe_get(conn, recipe_id)
    if not recipe:
        return []
    scale = servings / float(recipe["servings"] or 1)
    new_ids = []
    for leaf in expand_recipe_ingredients(recipe_id, conn, portion_factor=scale):
        grams = leaf["grams"]
        new_ids.append(_db.meal_add_food(conn, meal_id, leaf["fdc_id"], leaf["food_name"], grams,
                                         f"{grams:.4g} g", added_time=added_time,
                                         from_recipe_id=recipe_id))
    return new_ids


def _meal_split_recipe_row(conn, meal_id: int, row) -> int:
    """Turn one meal item that is a recipe logged whole into that recipe's
    individual ingredients, at the same servings, and remove the recipe row.
    The new rows keep the recipe row's time. Uses the recipe as it is now,
    which is also what the meal's totals use, so the totals don't change.
    Returns how many ingredient rows were added (0 = nothing done: a
    deleted recipe, or one with no foods)."""
    if row["item_type"] != "recipe" or not row["recipe_id"]:
        return 0
    new_ids = _meal_add_recipe_as_ingredients(conn, meal_id, row["recipe_id"], float(row["amount"] or 0),
                                              added_time=row["added_time"])
    if new_ids:
        _db.meal_remove_item(conn, row["id"], meal_id)
        _db.mark_meal_stale(conn, meal_id)
    return len(new_ids)


@app.post("/meal/{meal_id}/item/{item_id}/to-ingredients", response_class=RedirectResponse)
def meal_item_to_ingredients(meal_id: int, item_id: int, q: str = Form("")):
    """A meal's "Break into ingredients" button: the recipe logged whole on
    this row becomes its individual ingredients (_meal_split_recipe_row)."""
    from urllib.parse import urlencode
    with _db.get_db() as conn:
        row = next((it for it in _db.meal_get_items(conn, meal_id) if it["id"] == item_id), None)
        n = _meal_split_recipe_row(conn, meal_id, row) if row else 0
        name = row["food_name"] if row else ""
    params = {"q": q} if q else {}
    if n:
        params["split"] = f"{name} ({n} ingredient{'s' if n != 1 else ''})"
    elif row:
        params["add_error"] = f"{name}: nothing to break up (the recipe is deleted, or has no foods)."
    qs = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/meal/{meal_id}{qs}", status_code=303)


@app.post("/meal/{meal_id}/add-recipe", response_class=RedirectResponse)
def meal_add_recipe_item(
    meal_id: int,
    recipe_id: int = Form(...),
    recipe_name: str = Form(""),
    amount: str = Form(""),
    servings: str = Form(""),
    mode: str = Form("recipe"),
    q: str = Form(""),
):
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        serving_g = recipe_serving_grams(recipe_id, conn) if recipe else None
    if not recipe:
        return RedirectResponse(f"/meal/{meal_id}", status_code=303)
    name = recipe_name or recipe["name"]

    # One text box: servings, a weight or a volume ("1 1/8 srv", "200 g" or
    # "200", "3/4 c"), converted to servings by parse_recipe_amount(). An amount
    # that can't be read or converted is refused with a message. (It used to
    # be three number boxes, which the browser held to 0.01 steps, so 1.125
    # servings couldn't be entered, and volume only through a Total volume.)
    try:
        # `servings` is the older form's plain servings count.
        servings_n, _typed = _parse_recipe_amount(amount or (f"{servings} servings" if servings.strip() else "1 serving"),
                                                  recipe, serving_g)
    except _entry_parse.EntryError as e:
        return RedirectResponse(f"/meal/{meal_id}?{urlencode({'add_error': f'{name}: {e}', 'q': q})}", status_code=303)
    servings = round(servings_n, 4)

    if mode == "ingredients":
        with _db.get_db() as conn:
            new_ids = _meal_add_recipe_as_ingredients(conn, meal_id, recipe_id, servings)
    else:
        unit = f"{servings:g} serving" + ("s" if servings != 1 else "")
        with _db.get_db() as conn:
            new_ids = [_db.meal_add_recipe(conn, meal_id, recipe_id, name, servings, unit=unit)]
            if serving_g:
                _db.meal_item_set_serving_grams(conn, new_ids[0], serving_g)
    # The search stays, so more results can be added (see meal_add_food).
    amount_shown = f"{servings:g} serving" + ("s" if servings != 1 else "")
    if serving_g:
        amount_shown += f" ({servings * serving_g:.4g} g)"
    if mode == "ingredients":
        amount_shown += ", as individual ingredients"
    # added_ids lets the "Added" line's Undo take back exactly these items.
    params = {'q': q, 'added': name, 'added_amount': amount_shown,
              'added_ids': ",".join(str(i) for i in new_ids)}
    return RedirectResponse(f"/meal/{meal_id}?{urlencode(params)}", status_code=303)


@app.post("/meal/{meal_id}/remove-items", response_class=RedirectResponse)
def meal_remove_items(meal_id: int, item_ids: str = Form(""), name: str = Form(""),
                      q: str = Form("")):
    """Remove several of this meal's items at once: the "Added" line's Undo
    (everything one add put in, e.g. a recipe's individual ingredients), and
    the Foods / Foods & recipes views' remove buttons, where one row can stand
    for several logged items. Ids not in this meal are ignored. `name` is
    what the removed notice calls them."""
    from urllib.parse import urlencode

    ids = [int(x) for x in item_ids.replace(" ", "").split(",") if x.isdigit()]
    removed = 0
    with _db.get_db() as conn:
        for item_id in ids:
            removed += _db.meal_remove_item(conn, item_id, meal_id)
    params = {}
    if q:
        params["q"] = q
    if removed and name:
        params["removed"] = name
    qs = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/meal/{meal_id}{qs}", status_code=303)


@app.post("/meal/{meal_id}/scale-items", response_class=RedirectResponse)
def meal_scale_items(meal_id: int, item_ids: str = Form(""), amount: str = Form(""),
                     name: str = Form(""), recipe_id: int | None = Form(None),
                     q: str = Form("")):
    """Edit for a row that stands for several logged foods: a recipe logged
    as individual ingredients (the Foods & recipes view, or the "Added" line
    right after adding it), or one food logged more than once (Foods view).
    `amount` is the new total: a weight ("300", "10 oz"), or, with
    `recipe_id`, servings or a volume of that recipe ("2 srv", "3/4 c") at its
    serving weight now. Every item is scaled by the same factor, so their
    proportions (any changes made to them for this meal included) are kept.
    Ids not in this meal are ignored. Foods only; a recipe item is skipped."""
    from urllib.parse import urlencode

    def _redirect(error: str | None = None) -> RedirectResponse:
        params = {"add_error": error} if error else {}
        if q:
            params["q"] = q
        qs = f"?{urlencode(params)}" if params else ""
        return RedirectResponse(f"/meal/{meal_id}{qs}", status_code=303)

    ids = {int(x) for x in item_ids.replace(" ", "").split(",") if x.isdigit()}
    with _db.get_db() as conn:
        items = [it for it in _db.meal_get_items(conn, meal_id)
                 if it["id"] in ids and it["item_type"] == "food"]
    if not items:
        return _redirect()
    current = sum(float(it["amount"] or 0) for it in items)
    target, msg = _parse_portion_str(amount.strip(), [], name)
    if target is None and recipe_id:
        with _db.get_db() as conn:
            recipe = _db.recipe_get(conn, recipe_id)
            serving_g = recipe_serving_grams(recipe_id, conn) if recipe else None
        if recipe and serving_g:
            try:
                srv, _typed = _parse_recipe_amount(amount, recipe, serving_g)
                target = srv * serving_g
            except _entry_parse.EntryError as e:
                msg = str(e)
    if target is None:
        return _redirect(error=f"{name}: {msg}")
    if target <= 0 or current <= 0:
        return _redirect(error=f"{name}: enter an amount above zero.")
    factor = target / current
    with _db.get_db() as conn:
        for it in items:
            grams = float(it["amount"] or 0) * factor
            # Stored the way a recipe's separately logged ingredients are.
            _db.meal_replace_food(conn, it["id"], meal_id, it["fdc_id"], it["food_name"],
                                  grams, f"{grams:.4g} g", it["notes"])
    return _redirect()


@app.post("/meal/{meal_id}/items/to-meal", response_class=RedirectResponse)
def meal_items_to_meal(meal_id: int, item_ids: str = Form(""), target_meal_id: int = Form(...),
                       mode: str = Form("move"), name: str = Form(""), q: str = Form("")):
    """Items' Move to meal / Copy to meal: these items (one row's: in the
    Foods views a row can stand for several logged items) moved to, or
    copied into, another meal; back to this meal with a note linking that
    one. `name` is what the note calls them (the row's name); ids not in
    this meal are ignored."""
    copy = mode == "copy"
    ids = [int(x) for x in item_ids.replace(" ", "").split(",") if x.isdigit()]
    done, first = 0, None
    with _db.get_db() as conn:
        for item_id in ids:
            row = conn.execute("SELECT food_name, fdc_id, recipe_id, item_type FROM meal_items "
                               "WHERE id = ? AND meal_id = ?", (item_id, meal_id)).fetchone()
            if row and _db.meal_item_to_meal(conn, item_id, meal_id, target_meal_id, copy=copy):
                done += 1
                first = first or row
    params = {"q": q} if q else {}
    if done:
        params.update({"to_meal": target_meal_id, "to_meal_item": name or first["food_name"],
                       "to_meal_mode": "copy" if copy else "move"})
        # The code beside the name, when the row is one food or recipe.
        if len(ids) == 1 or not name or name == first["food_name"]:
            if first["item_type"] == "recipe" and first["recipe_id"]:
                params["to_meal_recipe"] = first["recipe_id"]
            elif first["fdc_id"] is not None:
                params["to_meal_fdc"] = first["fdc_id"]
    return RedirectResponse(f"/meal/{meal_id}" + (f"?{urlencode(params)}" if params else ""), status_code=303)


@app.post("/meal/{meal_id}/remove/{item_id}", response_class=RedirectResponse)
def meal_remove_item(meal_id: int, item_id: int, q: str = Form("")):
    from urllib.parse import urlencode

    with _db.get_db() as conn:
        _db.meal_remove_item(conn, item_id, meal_id)
    # The search, if any, stays as it was. Dropping it made base.html's
    # persist-search script reload the page a second time to put it back,
    # which lost the scroll position the meal page had just restored.
    qs = f"?{urlencode({'q': q})}" if q else ""
    return RedirectResponse(f"/meal/{meal_id}{qs}", status_code=303)


@app.post("/meal/{meal_id}/rename", response_class=RedirectResponse)
def meal_rename_post(meal_id: int, name: str = Form(...), meal_date: str = Form(...)):
    name = name.strip()
    meal_date = meal_date.strip()
    with _db.get_db() as conn:
        if name:
            _db.meal_rename(conn, meal_id, name)
        try:
            datetime.datetime.strptime(meal_date, "%Y-%m-%d")
            _db.meal_set_date(conn, meal_id, meal_date)
        except ValueError:
            pass
    return RedirectResponse(f"/meal/{meal_id}", status_code=303)


@app.post("/meal/{meal_id}/notes", response_class=RedirectResponse)
def meal_notes_post(meal_id: int, notes: str = Form("")):
    with _db.get_db() as conn:
        _db.meal_set_notes(conn, meal_id, notes)
    return RedirectResponse(f"/meal/{meal_id}#meal-note", status_code=303)


@app.post("/meal/{meal_id}/complete", response_class=RedirectResponse)
def meal_toggle_complete(meal_id: int):
    with _db.get_db() as conn:
        meal = _db.meal_get(conn, meal_id)
    if meal:
        with _db.get_db() as conn:
            _db.meal_set_complete(conn, meal_id, not bool(meal["complete"]))
    return RedirectResponse(f"/meal/{meal_id}", status_code=303)


@app.post("/meal/{meal_id}/set-complete", response_class=RedirectResponse)
def meal_set_complete_post(request: Request, meal_id: int, complete: str = Form(""), next: str = Form("")):
    """The Meals & Log list's Complete box: sets (not toggles) the same flag as
    the meal page's "Mark complete" button. An unticked box sends nothing for
    `complete`, which clears it. Saved in place (JSON) from the list."""
    found = False
    with _db.get_db() as conn:
        if _db.meal_get(conn, meal_id):
            found = True
            _db.meal_set_complete(conn, meal_id, bool(complete))
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": found})
    return RedirectResponse(_list_return(next, "/meals"), status_code=303)


@app.post("/meal/{meal_id}/delete", response_class=RedirectResponse)
def meal_delete_post(meal_id: int):
    with _db.get_db() as conn:
        _db.meal_delete(conn, meal_id)
    return RedirectResponse("/meals", status_code=303)


@app.post("/meals/delete-day", response_class=RedirectResponse)
def meals_delete_day_post(meal_date: str = Form(...), redirect_to: str = Form("/meals")):
    with _db.get_db() as conn:
        _db.meal_delete_by_date(conn, meal_date)
    return RedirectResponse(redirect_to, status_code=303)


@app.post("/meal/{meal_id}/update/{item_id}", response_class=RedirectResponse)
def meal_update_item_post(
    meal_id: int,
    item_id: int,
    amount: str = Form(...),
    notes: str = Form(""),
    q: str = Form(""),
):
    from urllib.parse import urlencode

    def _redirect(error: str | None = None) -> RedirectResponse:
        if error:
            params = {"add_error": error}
            if q:
                params["q"] = q
        else:
            # The search, if any, stays as it was.
            params = {"q": q}
        qs = f"?{urlencode(params)}"
        return RedirectResponse(f"/meal/{meal_id}{qs}", status_code=303)

    with _db.get_db() as conn:
        items = _db.meal_get_items(conn, meal_id)
    item = next((it for it in items if it["id"] == item_id), None)
    if not item:
        return _redirect()
    notes_val = notes.strip() or None
    if item["item_type"] == "recipe":
        with _db.get_db() as conn:
            recipe = _db.recipe_get(conn, item["recipe_id"]) if item["recipe_id"] else None
            serving_g = recipe_serving_grams(item["recipe_id"], conn) if recipe else None
        if not recipe:
            return _redirect()
        try:
            srv, _typed = _parse_recipe_amount(amount, recipe, serving_g)
        except _entry_parse.EntryError as e:
            return _redirect(error=f"{item['food_name']}: {e}")
        srv = round(srv, 4)
        if srv > 0:
            unit = f"{srv:g} serving" + ("s" if srv != 1 else "")
            with _db.get_db() as conn:
                _db.meal_update_item(conn, item_id, meal_id, srv, unit)
                # The amount was just typed against the recipe's serving as
                # it is now, so that's the serving weight to remember.
                _db.meal_item_set_serving_grams(conn, item_id, recipe_serving_grams(item["recipe_id"], conn))
    else:
        with _db.get_db() as conn:
            cached = _db.get_cached_food(conn, item["fdc_id"]) if item["fdc_id"] else None
        portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
        grams, label = _parse_portion_str(amount.strip(), portions, item["food_name"])
        if grams is not None:
            with _db.get_db() as conn:
                _db.meal_replace_food(conn, item_id, meal_id, item["fdc_id"],
                                      item["food_name"], grams, label, notes_val)
        else:
            return _redirect(error=label)
    return _redirect()


@app.post("/meal/{meal_id}/item/{item_id}/serving-weight", response_class=RedirectResponse)
def meal_item_serving_weight_post(meal_id: int, item_id: int, choice: str = Form(...)):
    """Resolve a logged recipe whose serving weight changed since it was
    logged. choice="keep": keep the grams originally eaten, by rescaling the
    servings count to the recipe's new serving. choice="accept": keep the
    servings count, i.e. accept the new, different amount of food."""
    with _db.get_db() as conn:
        item = next((it for it in _db.meal_get_items(conn, meal_id) if it["id"] == item_id), None)
        meal = _db.meal_get(conn, meal_id)
        if item is None or meal is None or item["item_type"] != "recipe":
            return RedirectResponse(f"/meal/{meal_id}", status_code=303)
        now = recipe_serving_grams(item["recipe_id"], conn)
        logged = item["serving_grams"]
        if choice == "keep" and _serving_weight_changed(logged, now):
            srv = round(float(item["amount"]) * logged / now, 3)
            unit = f"{srv:g} serving" + ("s" if srv != 1 else "")
            _db.meal_update_item(conn, item_id, meal_id, srv, unit)
        _db.meal_item_set_serving_grams(conn, item_id, now)
    _compute_and_store_meal_bcp(meal_id)
    _refresh_day_pct_goal(meal["meal_date"])
    return RedirectResponse(f"/meal/{meal_id}", status_code=303)


@app.post("/meal/{meal_id}/merge", response_class=RedirectResponse)
async def meal_merge_post(meal_id: int, request: Request):
    form = await request.form()
    new_name = (form.get("new_name") or "").strip()
    delete_originals = bool(form.get("delete_originals"))
    raw_ids = form.getlist("merge_ids")
    try:
        selected_ids = [int(x) for x in raw_ids]
    except (ValueError, TypeError):
        return RedirectResponse(f"/meal/{meal_id}", status_code=303)
    if len(selected_ids) < 2:
        return RedirectResponse(f"/meal/{meal_id}", status_code=303)

    with _db.get_db() as conn:
        meals_to_merge = [_db.meal_get(conn, mid) for mid in selected_ids]
    meals_to_merge = [m for m in meals_to_merge if m is not None]
    if len(meals_to_merge) < 2:
        return RedirectResponse(f"/meal/{meal_id}", status_code=303)

    if not new_name:
        new_name = meals_to_merge[0]["name"]
    meal_date = meals_to_merge[0]["meal_date"]

    with _db.get_db() as conn:
        new_mid = _db.meal_create(conn, new_name, meal_date)
        _day_profile.ensure_day_profile(conn, meal_date)
        for m in meals_to_merge:
            _db.meal_copy_items(conn, m["id"], new_mid)
        # Meal notes carry over: one note as it is; several (identical ones
        # once) each under its meal's name, blank line between.
        notes = [(m["name"], (m["notes"] or "").strip()) for m in meals_to_merge]
        notes = [n for n in notes if n[1]]
        unique = list(dict.fromkeys(text for _, text in notes))
        if len(unique) == 1:
            _db.meal_set_notes(conn, new_mid, unique[0])
        elif unique:
            seen: set[str] = set()
            parts = []
            for name, text in notes:
                if text not in seen:
                    seen.add(text)
                    parts.append(f"{name}: {text}")
            _db.meal_set_notes(conn, new_mid, "\n\n".join(parts))

    if delete_originals:
        with _db.get_db() as conn:
            for m in meals_to_merge:
                _db.meal_delete(conn, m["id"])

    return RedirectResponse(f"/meal/{new_mid}", status_code=303)


@app.get("/meals/search", response_class=HTMLResponse)
def meals_search(request: Request, q: str = "", mode: str = "contains"):
    """Meals that contain (mode "contains") or don't contain (mode "lacks")
    a food or recipe, typed as part of a name, a code (U171477, R21) or a
    cached food's bare FDC ID number."""
    mode = "lacks" if mode == "lacks" else "contains"
    rows: list[dict] = []
    lacking: list[dict] = []
    n_items = n_meals = n_dates = 0
    if q.strip():
        with _db.get_db() as conn:
            # A code (U171477, R21) or a bare FDC ID number finds that one
            # food or recipe; else by name.
            code = _typed_code(q) or (("food", int(q.strip())) if q.strip().isdigit() else None)
            # "!word" drops items whose name has it (_list_filter); the
            # rest of the text is the name search.
            words_text, excluded = _search_ranking.split_excluded_words(q.strip())
            rows = [dict(r) for r in (_db.search_meal_history_by_item(conn, *code) if code
                                      else _db.search_meal_history(conn, words_text))
                    if not _search_ranking.has_excluded_word(r["food_name"], excluded)]
            recipe_ids = {r["recipe_id"] for r in rows if r["item_type"] == "recipe" and r["recipe_id"]}
            deleted_recipe_ids = {rid for rid in recipe_ids if _db.recipe_get(conn, rid) is None}
        for r in rows:
            if r["item_type"] == "recipe":
                r["recipe_deleted"] = r["recipe_id"] in deleted_recipe_ids
        with _db.get_db() as conn:
            _annotate_recipe_amounts(rows, conn, id_key="item_id")
            _annotate_food_amounts(rows, conn)
        n_items = len(rows)
        n_meals = len({r["meal_id"] for r in rows})
        n_dates = len({r["meal_date"] for r in rows})
        if mode == "lacks":
            found = {r["meal_id"] for r in rows}
            with _db.get_db() as conn:
                lacking = [dict(m) for m in _db.meal_list_recent(conn, limit=-1)
                           if m["id"] not in found]
    return templates.TemplateResponse(request, "meals_search.html", {
        "q":       q,
        "mode":    mode,
        "rows":    rows,
        "lacking": lacking,
        "n_items": n_items,
        "n_meals": n_meals,
        "n_dates": n_dates,
    })


def _day_analysis(meal_date: str) -> tuple[list, dict, dict | None, list]:
    """Compute combined nutrients and DIAAS for all meals on a given date.

    Reuses _meal_expand_for_diaas (the same per-meal expansion _meal_totals
    uses) instead of re-walking each meal's items independently, so a fix to
    that expansion logic can't silently apply to per-meal pages but not to
    this day-level rollup (or vice versa)."""
    with _db.get_db() as conn:
        meals = [dict(m) for m in _db.meal_list_by_date(conn, meal_date)]
        combined_nutrients: dict = {}
        all_ingredients: list = []

        for meal in meals:
            _, nutrients, ingredients = _meal_expand_for_diaas(meal["id"], conn)
            for k, v in nutrients.items():
                combined_nutrients[k] = combined_nutrients.get(k, 0.0) + v
            all_ingredients.extend(ingredients)

        all_ingredients = _group_ingredients_by_food(all_ingredients)
        diaas_result = None
        if all_ingredients:
            try:
                diaas_result = _diaas.meal_level_diaas(all_ingredients, conn)
            except Exception:
                pass

    return meals, combined_nutrients, diaas_result, all_ingredients


def _day_context(meal_date: str, from_meal_id: int | None = None,
                 rank: str | None = None, top_n: str | None = None) -> dict:
    """Everything the Full Day page shows for one date — the single builder
    behind both of its URLs, /summary/<date> (reached from Daily Summary) and
    /meal/<id>/day (reached from a meal; from_meal_id sets the breadcrumb).
    It carries the same analysis sections as a meal page, pooled over every
    meal on the date. A date with no meals gets an empty day (meals == [])
    rather than a redirect, so a typed /summary/<date> URL for a day not
    yet logged says so instead of seeming to do nothing."""
    from_meal_name = None
    if from_meal_id is not None:
        with _db.get_db() as conn:
            fm = _db.meal_get(conn, from_meal_id)
        from_meal_name = fm["name"] if fm else None
    base = {
        "meal_date":      meal_date,
        "from_meal_id":   from_meal_id,
        "from_meal_name": from_meal_name,
        "day_url":        f"/meal/{from_meal_id}/day" if from_meal_id is not None else f"/summary/{meal_date}",
        "today":          datetime.date.today().isoformat(),
    }
    meals, combined_nutrients, diaas_result, day_ingredients = _day_analysis(meal_date)
    if not meals:
        return {**base, "meals": []}

    # Attach items list to each meal dict
    with _db.get_db() as conn:
        for m in meals:
            m_items = [dict(it) for it in _db.meal_get_items(conn, m["id"])]
            for it in m_items:
                if it["item_type"] == "recipe":
                    it["recipe_deleted"] = _db.recipe_get(conn, it["recipe_id"]) is None
            _annotate_recipe_amounts(m_items, conn)
            _annotate_food_amounts(m_items, conn)
            _mark_water(conn, m_items)
            m["meal_items"] = _sort_meal_items_display(m_items)

    diaas_display = _build_diaas_display(diaas_result)
    if diaas_display and diaas_display.get("dcp_g") is not None:
        with _db.get_db() as conn:
            _db.day_bcp_cache_set(conn, meal_date, diaas_display["dcp_g"])

    # Pool AA nutrients across all meals on this date (for complement suggestions)
    aa_nutrients: dict = {}
    for m in meals:
        for k, v in _meal_aa_nutrients(m["id"]).items():
            aa_nutrients[k] = aa_nutrients.get(k, 0.0) + v

    # Pool GL across all meals on this date
    gl = combine_gl([_compute_gl(m["id"]) for m in meals])
    meal_ids = [m["id"] for m in meals]

    # Top contributions by nutritional element over the whole day — the meal page's section, with
    # GL swap What-if links scoped to every meal on the date.
    top_n = _resolve_contributor_top_n(top_n, "day")
    contributor_options = _contributor_rank_options(combined_nutrients)
    rank = _resolve_contributor_rank(rank, contributor_options, "day")
    with _db.get_db() as conn:
        contributor_result = _build_contributors(day_ingredients, rank, top_n, conn,
                                                 gl_scope={"meal_id": ",".join(str(i) for i in meal_ids)})
        contributor_by_item = None
        if rank and not (rank == _GL_RANK_KEY and not _track_gl()):
            by_item = _rank_by_meal_item(day_ingredients, rank, conn, is_dcp=rank == "protein_g",
                                         is_gl=rank == _GL_RANK_KEY, gi_opt_out=_gi_opt_out())
            shown = by_item["items"]
            if contributor_result["top_n"] != "all":
                shown = shown[:int(contributor_result["top_n"])]
            contributor_by_item = {"items": shown, "total": by_item["total"], "count": len(by_item["items"])}

    # Anti-nutrients, over the day's leaf foods (recipes already expanded)
    item_antinutrients = []
    seen_names: set[str] = set()
    for ing in day_ingredients:
        n = ing.get("food_name") or ""
        if n and n not in seen_names:
            seen_names.add(n)
            flags = _usda.get_antinutrient_flags(n)
            if flags:
                item_antinutrients.append({"food_name": n, "flags": flags,
                                           "fdc_id": ing.get("fdc_id"), "recipe_id": ing.get("recipe_id")})
    oxalate = _oxalate_for_items([
        {"fdc_id": ing["fdc_id"], "food_name": ing["food_name"], "amount_g": ing["grams"]}
        for ing in day_ingredients if ing.get("fdc_id") and ing["fdc_id"] > 0])

    with _db.get_db() as conn:
        day_profile_obj = _day_profile.get_profile_for_date(conn, meal_date)
        day_profile_row = _db.day_profile_get(conn, meal_date)
    rda = _load_rda(day_profile_obj)
    optimal = _load_optimal(day_profile_obj)
    max_limits = _load_max_limits(day_profile_obj)
    return {
        **base,
        "meals":             meals,
        "calorie_warnings":  _calorie_warnings(day_ingredients),
        "recalc_notes":      _recalc_notes(meal_ids),
        "nutrient_sections": _nutrient_sections(combined_nutrients, rda, combined_nutrients,
                                                optimal=optimal, max_limits=max_limits,
                                                dcp_g=diaas_display["dcp_g"] if diaas_display else None,
                                                dcp_missing=diaas_display["missing"] if diaas_display else None,
                                                drinks_floor=_profile.drinks_floor(day_profile_obj or _profile.load_profile()) if _track_water() else None) if combined_nutrients else [],
        "diaas":             diaas_display,
        "dcp_missing_names": diaas_display["missing"] if diaas_display else [],
        "protein_adequacy":  _protein_adequacy(combined_nutrients, diaas_display["dcp_g"] if diaas_display else None, rda),
        "protein_per_meal_day": _protein_per_meal_day(meals, day_profile_obj),
        "complements":       _complement_suggestions(aa_nutrients, _diaas.pooled_tid(diaas_result) if diaas_result else None, context="daily", ingredients=day_ingredients),
        "gl":                gl,
        "gl_target":         _gl_target_status(gl["total"], gl["complete"],
                                               day_profile_obj.gl_day_target if day_profile_obj else None),
        "item_antinutrients": item_antinutrients,
        "oxalate":           oxalate,
        # print.html's names for the same two
        "ingredient_antinutrients": item_antinutrients,
        "oxalate_agg":       oxalate,
        "diet_notes":        _diet_aware_daily_notes(combined_nutrients, rda) if combined_nutrients else {},
        "water_notes":       _water_day_notes(combined_nutrients, rda, day_profile_obj, max_limits) if combined_nutrients else {},
        "has_profile":       rda is not None,
        "has_optimal":        bool(optimal),
        "has_ul":             bool(max_limits),
        "day_profile_name":  day_profile_row["profile_name"] if day_profile_row else None,
        "day_profile_overridden": bool(day_profile_row["overridden"]) if day_profile_row else False,
        "day_follows_current":    _day_profile.follows_current(day_profile_row),
        "all_profile_names": _profile.list_profiles(),
        "contributor_options": contributor_options,
        "contributor_rank":    rank,
        "contributor_unit":    _contributor_unit(rank),
        "contributor_gl":      contributor_result if contributor_result.get("is_gl") else None,
        "contributor_missing": contributor_result["missing"],
        "contributor_by_item": contributor_by_item,
        "contributors":        contributor_result["items"],
        "contributor_total":   contributor_result["total"],
        "contributor_count":   contributor_result["count"],
        "contributor_top_n":         contributor_result["top_n"],
        "contributor_top_n_options": contributor_result["top_n_options"],
        "contributor_is_dcp":        contributor_result["is_dcp"],
    }


@app.get("/meal/{meal_id}/day", response_class=HTMLResponse)
def meal_day_view(request: Request, meal_id: int, rank: str | None = None, top_n: str | None = None):
    with _db.get_db() as conn:
        meal = _db.meal_get(conn, meal_id)
    if not meal:
        return RedirectResponse("/meals", status_code=303)
    ctx = _day_context(meal["meal_date"], from_meal_id=meal_id, rank=rank, top_n=top_n)
    return templates.TemplateResponse(request, "meal_day.html", ctx)


def _day_available_sections(ctx: dict) -> list[str]:
    available = []
    if ctx.get("meals"):
        available.append("meals_list")
    if ctx.get("nutrient_sections"):
        available.append("nutrient_table")
    if ctx.get("diaas"):
        available.append("protein_summary")
        available.append("protein_quality")
    gl = ctx.get("gl")
    if _track_gl() and gl and gl.get("total") is not None:
        available.append("glycemic_load")
    complements = ctx.get("complements")
    if complements and not complements.get("no_data"):
        available.append("complements")
    if ctx.get("oxalate_agg") or ctx.get("ingredient_antinutrients"):
        available.append("antinutrients")
    return available


def _day_print_response(request: Request, ctx: dict, sections: list[str], sections_submitted: bool,
                        layout: str, paper: str, layout_submitted: bool):
    available = _day_available_sections(ctx)
    prefs = _load_prefs_file()
    enabled = _print_sections.resolve_sections("day", available, sections, sections_submitted, prefs)
    layout_ctx = _print_sections.resolve_layout_context(layout, paper, layout_submitted, prefs)
    save_update = layout_ctx.pop("_save_update")
    if sections_submitted or save_update:
        _save_prefs_file({**_print_sections.save_sections("day", enabled, prefs), **save_update})

    return templates.TemplateResponse(request, "print.html", {
        "title":              f"Daily Summary — {ctx['meal_date']}",
        "subtitle":           f"{ctx['meal_date']}" + (f" · profile: {ctx['day_profile_name']}" if ctx.get("day_profile_name") else ""),
        "back_url":           ctx["day_url"],
        "back_label":         "Back to day",
        "fixed_params":       {},
        "section_labels":     _print_sections.PRINT_SECTION_LABELS,
        "available_sections": available,
        "enabled":            enabled,
        "portion_label":      "full day",
        "gl_scope":           "day",
        "day_meals":          ctx["meals"],
        **layout_ctx,
        # print.html's own "oxalate" is a single food's (food print); the
        # day's goes in as oxalate_agg, like a meal's.
        **{k: v for k, v in ctx.items() if k != "oxalate"},
    })


@app.get("/meal/{meal_id}/day/print", response_class=HTMLResponse)
def meal_day_print(
    request: Request,
    meal_id: int,
    sections: list[str] = Query(default=[]),
    sections_submitted: bool = Query(default=False),
    layout: str = Query(default=""),
    paper: str = Query(default=""),
    layout_submitted: bool = Query(default=False),
):
    with _db.get_db() as conn:
        meal = _db.meal_get(conn, meal_id)
    if not meal:
        return RedirectResponse("/meals", status_code=303)
    ctx = _day_context(meal["meal_date"], from_meal_id=meal_id)
    return _day_print_response(request, ctx, sections, sections_submitted, layout, paper, layout_submitted)


@app.post("/meal/{meal_id}/day/profile", response_class=RedirectResponse)
def meal_day_profile_override(meal_id: int, profile_name: str = Form(...)):
    """Reassign which profile this meal's date is scored against — for when
    illness/travel/a profile switch didn't line up with the calendar day."""
    with _db.get_db() as conn:
        meal = _db.meal_get(conn, meal_id)
        if not meal:
            return RedirectResponse("/meals", status_code=303)
        meal_date = meal["meal_date"]
        _day_profile.set_day_profile_override(conn, meal_date, profile_name)
    _refresh_day_pct_goal(meal_date)
    return RedirectResponse(f"/meal/{meal_id}/day", status_code=303)


# ---------------------------------------------------------------------------
# Settings / profile routes
# ---------------------------------------------------------------------------

@app.get("/settings", response_class=HTMLResponse)
def settings_get(request: Request, saved: str = "", recompute_retry: str = "", kept: int = 0,
                       gi_build_error: str = "", kept_recipes: int = 0, kept_edited: int = 0,
                       target_error: str = "", applied: int = 0, apply_error: int = 0,
                       start_error: str = "", start_draft: str = "",
                       output_dir_error: str = "", output_dir_draft: str = ""):
    profile = _profile.load_profile()
    diet_pref = _current_diet_pref()
    rda = _profile.compute_rda(profile, diet_pref=diet_pref) if profile else None
    rda_rows = []
    if rda:
        for key, (val, unit, rda_type) in rda.items():
            if key in _hidden_nutrients():
                continue
            label, _ = _usda.nutrient_label(key)
            rda_rows.append({"label": label, "value": round(val, 1),
                              "unit": unit, "rda_type": rda_type})
    api_key = _usda.get_api_key()
    search_boost_page_size = _usda.get_search_boost_page_size()
    import oxalate as _ox
    oxalate_available = _ox.is_available()
    from numa_app.services import demo_data as _demo_data
    demo_data_loaded = _demo_data.is_loaded()
    with _db.get_db() as conn:
        diaas_overrides = [dict(r) for r in _diaas.diaas_override_list(conn)]
        recompute_errors = [dict(r) for r in _db.list_unresolved_recompute_errors(conn)]
        starter_status = _demo_data.starter_status(conn)
        starter_changes = _demo_data.pending_changes(conn, silent=_is_curator())
        starter_change_details = _demo_data.change_details(conn, starter_changes)
        always_kept = _incoming_decisions.always_kept(conn)

    nutrient_target_rows = []
    if profile:
        # Every nutrient listed here is settable, not just ones with an
        # established RDA/AI — amino acids, EPA/DHA, and phytonutrients have
        # no official DRI but are still valid Optimal/max-limit candidates.
        for group_name, keys in _shown_groups(_NUTRIENT_TARGET_GROUPS):
            for key in keys:
                label, unit = _usda.nutrient_label(key)
                nutrient_target_rows.append({
                    "key":     key,
                    "label":   label,
                    "unit":    unit,
                    "optimal": profile.optimal_targets.get(key),
                    "limit":   profile.max_limits.get(key),
                })

    from numa_app.services.meal_list_columns import (
        AVAILABLE_NUTRIENTS, MAX_MEAL_LIST_NUTRIENTS, saved_or_default as _saved_or_default_meal_nutrients,
    )
    saved_meal_nutrients = _saved_or_default_meal_nutrients(_load_prefs_file())
    # Protein here is raw protein — DCP is never a picker choice, since both
    # lists already show it as fixed columns — so say so on the row itself.
    meal_list_nutrient_rows = [
        {
            "key": key, "label": "Protein (raw, not DCP)" if key == "protein_g" else label, "unit": unit,
            "position": (saved_meal_nutrients.index(key) + 1) if key in saved_meal_nutrients else None,
        }
        for key, label, unit in AVAILABLE_NUTRIENTS
        if key not in _hidden_nutrients()
    ]

    # A finished 2021-table build's outcome is shown once, then forgotten, so a
    # later visit to Settings doesn't keep announcing an old build.
    gi_build = _gi_table_build.build_status()
    if not gi_build["running"]:
        _gi_table_build.clear_status()

    # "Help me choose" daily GL targets: calories from this profile's targets,
    # the step-down option from the last 30 days' known day GLs.
    today = datetime.date.today()
    with _db.get_db() as conn:
        recent_dates = sorted({m["meal_date"] for m in _db.meal_list_by_date_range(
            conn, (today - datetime.timedelta(days=29)).isoformat(), today.isoformat())})
        recent_avg, recent_n = average_day_gl(day_gl_totals(conn, recent_dates))
    gl_target_options = _gl_target_options(rda["calories"][0] if rda and "calories" in rda else None,
                                           recent_avg, recent_n)

    return templates.TemplateResponse(request, "settings.html", {
        "water_references": _profile.WATER_REFERENCES,
        "profile_applied": applied,
        "profile_apply_error": bool(apply_error),
        "data_check_reminder":  _data_check_reminder_prefs(),
        "recipe_output_dir":    output_dir_draft if output_dir_error else str(_configured_recipe_output_dir() or ""),
        "output_dir_error":     output_dir_error,
        "gl_target_options":    gl_target_options,
        "profile":              profile,
        "rda_rows":             rda_rows,
        "activity_labels":      _profile.ACTIVITY_LABELS,
        "sex_values":           _profile.SEX_VALUES,
        "saved":                saved,
        "target_error":         target_error,
        "daily_start_rows":     _daily_start_rows(_daily_start_draft(start_draft)
                                                  if start_error else _daily_start_items()),
        "daily_start_errors":   [e for e in start_error.split("\n") if e.strip()],
        "starter_foods_kept":   kept,
        "starter_recipes_kept": kept_recipes,
        "starter_edited_kept":  kept_edited,
        "diet_pref":            diet_pref,
        "diet_labels":          _DIET_LABELS,
        # An older saved "chromium-browser" shows as the one Chromium choice.
        "preferred_browser":    (_load_prefs_file().get("preferred_browser", "") or "").replace("chromium-browser", "chromium"),
        "browser_labels":       _BROWSER_LABELS,
        "app_window":           _load_prefs_file().get("app_window", True) is not False,
        "new_tab_notice":       _new_tab_notice_on(),
        "api_key":              api_key,
        "api_key_check":        _usda.get_api_key_check() if api_key else None,
        "search_boost_page_size": search_boost_page_size,
        "diaas_overrides":      diaas_overrides,
        "nutrient_target_rows": nutrient_target_rows,
        "diet_bioavailability_note": iron_zinc_bioavailability_note(diet_pref),
        "meal_list_nutrient_rows": meal_list_nutrient_rows,
        "meal_list_nutrients_max": MAX_MEAL_LIST_NUTRIENTS,
        "oxalate_available":    oxalate_available,
        "starter_data_loaded":  demo_data_loaded,
        "starter_active":       _demo_data.ACTIVE,
        "starter_food_count":   len(_demo_data.DEMO_FOODS),
        "starter_pantry_count": len(_demo_data.DEMO_PANTRY),
        "starter_recipe_count": len(_demo_data.DEMO_RECIPES),
        "starter_gi_count":     sum(1 for f in _demo_data.DEMO_FOODS if f.get("gi")),
        "starter_status":       starter_status,
        "starter_changes":      starter_changes,
        "always_kept":          always_kept,
        "starter_change_details": starter_change_details,
        "starter_new_food_ids": {f["fdc_id"] for f in starter_changes["new_foods"]},
        "recompute_errors":     recompute_errors,
        "recompute_retry":      recompute_retry,
        "gi_table":             _gi_lookup.active_table_info(),
        "gi_table_candidates":  _gi_lookup.local_table_candidates(),
        "gi_opt_out":           _gi_opt_out(),
        "gi_build":             gi_build,
        "gi_build_error":       gi_build_error,
    })


@app.post("/settings", response_class=RedirectResponse)
def settings_post(
    age:            int   = Form(...),
    sex:            str   = Form(...),
    weight:         float = Form(...),
    weight_unit:    str   = Form("kg"),
    height_cm:      float = Form(0.0),
    height_ft:      int   = Form(0),
    height_in:      float = Form(0.0),
    height_unit:    str   = Form("cm"),
    activity_level: str   = Form(...),
    use_oxalate_data: str | None = Form(None),
    glucose_tolerance: str = Form(""),
    gl_day_target: str = Form(""),
    water_reference: str = Form(""),
):
    if height_unit == "imperial":
        height_cm_val = _profile.ftin_to_cm(height_ft, height_in)
    else:
        height_cm_val = height_cm

    weight_kg = _profile.lb_to_kg(weight) if weight_unit == "lb" else weight

    existing = _profile.load_profile()
    profile = _profile.UserProfile(
        # Keep the active profile's own name: without it the dataclass default
        # ("Default") saved the edits to a different file than the one in use.
        name=existing.name if existing else _profile.get_active_profile_name(),
        age=age,
        sex=sex,
        weight_kg=round(weight_kg, 2),
        height_cm=round(height_cm_val, 1),
        activity_level=activity_level,
        weight_unit=weight_unit,
        height_unit=height_unit,
        use_oxalate_data=bool(use_oxalate_data),
        glucose_tolerance=glucose_tolerance if glucose_tolerance in ("normal", "impaired") else "",
        gl_day_target=_profile._positive_or_none(gl_day_target.strip().replace(",", "")),
        optimal_targets=dict(existing.optimal_targets) if existing else {},
        max_limits=dict(existing.max_limits) if existing else {},
        # Not on the form while water tracking is off: keep what was chosen.
        water_reference=(water_reference if water_reference in _profile.WATER_REFERENCES
                         else existing.water_reference if existing else "iom"),
    )
    _profile.save_profile(profile)
    _after_profile_save()
    return RedirectResponse("/settings?saved=profile#profile-saved", status_code=303)


def _after_profile_save() -> int:
    """Every profile save: re-pin today (unless set by hand) and every day
    switched to follow the current profile, then refresh their stored day
    figures. Returns how many days were re-pinned."""
    with _db.get_db() as conn:
        dates = _day_profile.refresh_after_profile_save(conn, datetime.date.today().isoformat())
    for d in dates:
        _refresh_day_pct_goal(d)
    return len(dates)


@app.post("/settings/profile/apply-to-days", response_class=RedirectResponse)
def settings_profile_apply_to_days(start: str = Form("")):
    """Switch every logged day from `start` to today to follow the current
    profile (each keeps its own pinned copy, to switch back on its day page
    or Meals & Log). Days whose profile was set by hand are left alone."""
    today = datetime.date.today().isoformat()
    try:
        start = datetime.date.fromisoformat(start.strip()).isoformat()
    except ValueError:
        return RedirectResponse("/settings?saved=profile&apply_error=1#profile-saved", status_code=303)
    with _db.get_db() as conn:
        dates = _day_profile.follow_current_between(conn, min(start, today), today)
    for d in dates:
        _refresh_day_pct_goal(d)
    return RedirectResponse(f"/settings?saved=profile_applied&applied={len(dates)}#profile-saved",
                            status_code=303)


@app.post("/day/{meal_date}/profile-mode", response_class=RedirectResponse)
def day_profile_mode(meal_date: str, mode: str = Form("pinned"), next: str = Form("")):
    """The per-day switch: mode "current" scores meal_date against the
    current profile (keeping its own pinned copy); anything else puts that
    copy back."""
    with _db.get_db() as conn:
        if mode == "current":
            _day_profile.follow_current(conn, meal_date)
        else:
            _day_profile.restore_pinned(conn, meal_date)
    _refresh_day_pct_goal(meal_date)
    return RedirectResponse(_local_next(next, f"/summary/{meal_date}"), status_code=303)


@app.post("/settings/diet", response_class=RedirectResponse)
def settings_diet_post(diet_pref: str = Form(...), next: str = Form(None)):
    if diet_pref in _VALID_DIET_PREFS:
        _save_prefs_file({"diet_pref": diet_pref})
    if next and next.startswith("/") and not next.startswith("//"):
        return RedirectResponse(next, status_code=303)
    return RedirectResponse("/settings?saved=diet", status_code=303)


@app.post("/complement-limit", response_class=RedirectResponse)
async def complement_limit_post(request: Request):
    """Save (or clear, when left blank) a food's per-meal complement limit —
    the most of it a protein complement suggestion may add to one meal
    (usda_nutrients.complement_meal_limit). Posted from the "Save limit"
    button inside a page's #complements-form, so the grams field is named
    per food (limit_g_<fdc_id>) and the button carries which food it is."""
    form = await request.form()
    try:
        fdc_id = int(form.get("limit_fdc", ""))
    except ValueError:
        raise HTTPException(status_code=400, detail="No food given for the limit.")
    raw = str(form.get(f"limit_g_{fdc_id}", "")).strip()
    grams: float | None = None
    if raw:
        try:
            grams = float(raw)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Couldn't read {raw!r} as grams.")
        if grams <= 0:
            raise HTTPException(status_code=400, detail="The limit must be more than 0 g.")
    with _db.get_db() as conn:
        if _db.get_cached_food(conn, fdc_id) is None:
            raise HTTPException(status_code=404, detail="That food isn't in the Food Cache.")
        _db.set_food_meal_limit(conn, fdc_id, grams)
    next_url = str(form.get("limit_next", ""))
    if not (next_url.startswith("/") and not next_url.startswith("//")):
        next_url = f"/food/{fdc_id}"
    return RedirectResponse(f"{next_url}#limit-{fdc_id}", status_code=303)


@app.post("/update-notice/ack-banner", response_class=RedirectResponse)
def update_notice_ack_banner(tag: str = Form(...)):
    """'Don't show this again for this version' on the home-page "update
    available" banner — dismisses only that exact release; a newer one
    still shows normally, same as the System Issues banner's 'Got it'."""
    _save_prefs_file({"update_notice_dismissed_tag": tag})
    return RedirectResponse("/", status_code=303)


@app.post("/check-for-updates", response_class=RedirectResponse)
def check_for_updates_now():
    """Manually re-check GitHub for a new release right now — for anyone who
    dismissed a release and changed their mind (clears the dismissal) or
    doesn't want to wait for the periodic check's cache to refresh."""
    _update_check.clear_cache()
    _manual_update.clear_cache()
    _starter_update.clear_cache()
    _save_prefs_file({"update_notice_dismissed_tag": "", "manual_notice_dismissed_stamp": "",
                      "starter_update_dismissed_stamp": ""})
    return RedirectResponse("/", status_code=303)


def _data_check_reminder_prefs() -> dict:
    prefs = _load_prefs_file()
    try:
        weeks = max(0, int(prefs.get("data_check_reminder_weeks", 0)))
    except (TypeError, ValueError):
        weeks = 0
    return {"enabled": bool(prefs.get("data_check_reminder", True)), "weeks": weeks}


def _mark_starter_problems_seen(conn) -> None:
    """Record whatever the data checks find in starter foods and recipes as
    already seen, after starter data is loaded, restored or updated. Those
    come with the program (a spice with no amino-acid figures, a USDA record
    with no calories), not from anything the user did, so the Home page
    banner shouldn't greet a new user with them; Foods → 9 still lists them."""
    from numa_app.services import demo_data as _demo_data
    foods, recipes = _demo_data.starter_copies(conn)
    quality = _data_quality.scan(conn)
    keys = {k for k in quality["keys"]
            if k.split(":")[0] in ("food", "gap") and int(k.split(":")[1]) in foods}
    keys |= {f"stale:{s['where']}:{s['item_id']}" for s in quality["stale_amounts"]
             if s["where"] == "recipe" and s["owner_id"] in recipes}
    if keys:
        seen = set(_load_prefs_file().get("data_check_seen") or [])
        _save_prefs_file({"data_check_seen": sorted(seen | keys)})


def _vitamin_k_unchecked_count() -> int:
    """USDA foods still holding the pre-2026-10-14 vitamin K value, for the
    Home page notice (until Foods → 9's repair has run)."""
    with _db.get_db() as conn:
        return len(_vitamin_k_repair.candidates(conn))


def _data_check_reminder() -> dict | None:
    """The Home page's data-quality banner, or None. Issue-driven: shows
    only problems that weren't there when the user last opened Foods → 9
    (prefs data_check_seen, saved by that page), plus — if they asked for a
    routine — a nudge once data_check_reminder_weeks have passed with
    problems still open. Off entirely when the Settings toggle is off."""
    settings = _data_check_reminder_prefs()
    if not settings["enabled"]:
        return None
    with _db.get_db() as conn:
        keys = _data_quality.scan(conn)["keys"]
    if not keys:
        return None
    prefs = _load_prefs_file()
    seen = set(prefs.get("data_check_seen") or [])
    last = prefs.get("data_check_last_seen")
    new = keys - seen
    overdue = False
    if settings["weeks"] and last:
        try:
            age = (datetime.date.today() - datetime.date.fromisoformat(last)).days
            overdue = age >= settings["weeks"] * 7
        except ValueError:
            overdue = True
    if not new and not overdue:
        return None
    return {"new": len(new), "total": len(keys), "last_seen": last, "overdue": overdue and not new}


@app.post("/settings/data-check-reminder", response_class=RedirectResponse)
def settings_data_check_reminder_post(enabled: list[str] = Form(default=[]), weeks: str = Form("0")):
    try:
        w = max(0, min(52, int(weeks or 0)))
    except ValueError:
        w = 0
    _save_prefs_file({"data_check_reminder": "1" in enabled, "data_check_reminder_weeks": w})
    return RedirectResponse("/settings?saved=data-check-reminder#data-check-reminder", status_code=303)


@app.post("/settings/recipe-output", response_class=RedirectResponse)
def settings_recipe_output_post(recipe_output_dir: str = Form("")):
    """Settings → 17: the folder recipe printouts' Export as HTML / Markdown
    save into. Left empty, it's cleared, and the next export asks again."""
    if not recipe_output_dir.strip():
        _save_prefs_file({"recipe_output_dir": ""})
        return RedirectResponse("/settings?saved=recipe-output-cleared#recipe-output", status_code=303)
    error = _set_recipe_output_dir(recipe_output_dir)
    if error:
        return RedirectResponse("/settings?" + urlencode({"output_dir_error": error, "output_dir_draft": recipe_output_dir})
                                + "#recipe-output", status_code=303)
    return RedirectResponse("/settings?saved=recipe-output#recipe-output", status_code=303)


@app.post("/settings/browser", response_class=RedirectResponse)
def settings_browser_post(preferred_browser: str = Form(""), next: str = Form(None),
                          app_window: str = Form(None), app_window_shown: str = Form(None),
                          new_tab_notice: str = Form(None)):
    if preferred_browser in _VALID_BROWSER_PREFS:
        _save_prefs_file({"preferred_browser": preferred_browser})
    # An unticked checkbox sends nothing, so the form's hidden
    # app_window_shown field is what says the checkboxes were on the page.
    if app_window_shown:
        _save_prefs_file({"app_window": bool(app_window), "new_tab_notice": bool(new_tab_notice)})
    if next and next.startswith("/") and not next.startswith("//"):
        return RedirectResponse(next, status_code=303)
    return RedirectResponse("/settings?saved=browser", status_code=303)


@app.post("/settings/api-key", response_class=RedirectResponse)
def settings_api_key_post(api_key: str = Form("")):
    """Save (or clear) the USDA key, testing it with USDA first. A key USDA
    rejects is not saved, so a mistyped key can't quietly break every later
    USDA search; one that can't be checked (offline) is saved anyway, since
    it may well be right. No DB connection is open across the request."""
    key = _usda.clean_api_key(api_key)
    if not key:
        _usda.set_api_key("")
        return RedirectResponse("/settings?saved=api_key_cleared#usda-api-key", status_code=303)
    check = _usda.check_api_key(key)
    if check["result"] == "rejected":
        return RedirectResponse("/settings?saved=api_key_rejected#usda-api-key", status_code=303)
    _usda.set_api_key(key)
    _usda.record_api_key_check(check)
    return RedirectResponse("/settings?saved=api_key#usda-api-key", status_code=303)


@app.post("/settings/api-key/test", response_class=RedirectResponse)
def settings_api_key_test_post():
    """Test key: ask USDA whether the saved key still works, and record it."""
    key = _usda.get_api_key()
    if key:
        _usda.record_api_key_check(_usda.check_api_key(key))
    return RedirectResponse("/settings?saved=api_key_test#usda-api-key", status_code=303)


@app.post("/settings/search-boost", response_class=RedirectResponse)
def settings_search_boost_post(search_boost_page_size: int = Form(...)):
    if search_boost_page_size >= 0:
        _usda.set_search_boost_page_size(search_boost_page_size)
        return RedirectResponse("/settings?saved=search_boost", status_code=303)
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/diaas-override", response_class=RedirectResponse)
def settings_diaas_override_post(
    food_name:     str   = Form(...),
    digestibility: float = Form(...),
    notes:         str   = Form(""),
):
    food_name = food_name.strip()
    if food_name and 0.0 <= digestibility <= 1.0:
        with _db.get_db() as conn:
            _diaas.diaas_override_set(conn, food_name, digestibility, notes.strip() or None)
    return RedirectResponse("/settings?saved=diaas", status_code=303)


@app.post("/settings/diaas-override/delete", response_class=RedirectResponse)
def settings_diaas_override_delete(request: Request, food_name: str = Form(...)):
    with _db.get_db() as conn:
        _diaas.diaas_override_delete(conn, food_name.strip())
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": True})
    return RedirectResponse("/settings?saved=diaas", status_code=303)


@app.post("/settings/nutrient-target", response_class=RedirectResponse)
def settings_nutrient_target_post(
    key:      str   = Form(...),
    optimal:  str   = Form(""),
    limit:    str   = Form(""),
):
    """Set or clear a Profile Optimal target and/or custom max limit for one nutrient.
    An empty field clears that setting; a value sets it — read by
    entry_parse.parse_nutrient(), so "1,000", "600 IU" (vitamin D) and "2 g"
    for a mg nutrient work. A value that can't be read saves nothing and
    says why, instead of being silently ignored."""
    from urllib.parse import quote
    profile = _profile.load_profile()
    if profile is None:
        return RedirectResponse("/settings", status_code=303)

    valid_keys = {k for _g, keys in _NUTRIENT_TARGET_GROUPS for k in keys}
    if key in valid_keys:
        label = _usda.nutrient_label(key)[0]
        parsed: dict[str, float | None] = {}
        for which, raw in (("Revised Optimal target", optimal), ("Max limit", limit)):
            raw = raw.strip()
            if not raw:
                parsed[which] = None
                continue
            try:
                parsed[which] = _entry_parse.parse_nutrient(key, raw, f"{label} {which.lower()}")[0]
            except _entry_parse.EntryError as e:
                return RedirectResponse(f"/settings?target_error={quote(str(e))}#nutrient-targets",
                                        status_code=303)
        for which, store in (("Revised Optimal target", profile.optimal_targets),
                             ("Max limit", profile.max_limits)):
            if parsed[which] is None:
                store.pop(key, None)
            else:
                store[key] = parsed[which]

        _profile.save_profile(profile)
        _after_profile_save()
    return RedirectResponse("/settings?saved=nutrient_target#nutrient-targets", status_code=303)


@app.post("/settings/nutrient-target/load-defaults", response_class=RedirectResponse)
def settings_nutrient_target_load_defaults():
    """Apply profile.compute_optimal_defaults() to any nutrient the user
    hasn't already customized."""
    profile = _profile.load_profile()
    if profile is None:
        return RedirectResponse("/settings", status_code=303)

    defaults = _profile.compute_optimal_defaults(profile)
    for key, val in defaults.items():
        if key not in profile.optimal_targets:
            profile.optimal_targets[key] = val
    _profile.save_profile(profile)
    _after_profile_save()
    return RedirectResponse("/settings?saved=nutrient_target_defaults#nutrient-targets", status_code=303)


_GI_PDF_MAX_BYTES = 20 * 1024 * 1024   # each real supplemental table is ~1.6 MB


@app.post("/settings/gi-table/build", response_class=RedirectResponse)
async def settings_gi_table_build(files: list[UploadFile] = File(...)):
    """Build the user's own 2021 GI table from the two supplemental-table PDFs
    they uploaded. Parsing takes about a minute, so it runs on a background
    thread (gi_table_build.start_build) and Settings polls until it's done.
    The uploads go to a temporary folder the build removes when it finishes."""
    import tempfile
    pdfs = [f for f in files if f.filename]
    if len(pdfs) != 2:
        return RedirectResponse("/settings?gi_build_error=count#gi-table", status_code=303)
    tmp_dir = Path(tempfile.mkdtemp(prefix="numa-gi-"))
    paths: list[Path] = []
    for i, upload in enumerate(pdfs):
        data = await upload.read(_GI_PDF_MAX_BYTES + 1)
        if len(data) > _GI_PDF_MAX_BYTES:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return RedirectResponse("/settings?gi_build_error=size#gi-table", status_code=303)
        path = tmp_dir / f"table_{i}.pdf"
        path.write_bytes(data)
        paths.append(path)
    if not _gi_table_build.start_build(paths, _gi_lookup.user_table_path(), cleanup_dir=tmp_dir):
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return RedirectResponse("/settings#gi-table", status_code=303)


@app.post("/settings/starter-data/load", response_class=RedirectResponse)
def settings_demo_data_load():
    """Populate a fresh install with starter foods/pantry/recipes to explore
    the app with. See numa_app.services.demo_data for what's inserted and
    why — a marker file lets settings_demo_data_clear() undo exactly this."""
    from numa_app.services import demo_data as _demo_data
    with _db.get_db() as conn:
        _demo_data.load_demo_data(conn)
        _mark_starter_problems_seen(conn)
    return RedirectResponse("/settings?saved=starter_data_loaded", status_code=303)


@app.post("/settings/starter-data/clear", response_class=RedirectResponse)
def settings_demo_data_clear():
    """Remove exactly the starter foods/pantry/recipes settings_demo_data_load() added.

    A starter food the user has since used in a meal, recipe, or their pantry is
    kept (see clear_demo_data) — the count comes back so the page can say so
    rather than leaving the food there unexplained."""
    from numa_app.services import demo_data as _demo_data
    with _db.get_db() as conn:
        result = _demo_data.clear_demo_data(conn)
    params = {"saved": "starter_data_cleared"}
    if result.get("foods_kept"):
        params["kept"] = result["foods_kept"]
    if result.get("recipes_kept"):
        params["kept_recipes"] = result["recipes_kept"]
    if result.get("edited_kept"):
        params["kept_edited"] = result["edited_kept"]
    return RedirectResponse(f"/settings?{urlencode(params)}", status_code=303)


@app.post("/settings/starter-data/restore", response_class=RedirectResponse)
async def settings_demo_data_restore(request: Request):
    """Selectively re-add starter foods/pantry items/recipes checked in the
    Settings restore list, skipping anything already present. See
    numa_app.services.demo_data.restore_selected() for the dependency rules
    (a checked pantry item or recipe also restores its underlying food)."""
    from numa_app.services import demo_data as _demo_data
    form = await request.form()
    food_fdc_ids = [int(v) for v in form.getlist("food_fdc_id")]
    pantry_names = form.getlist("pantry_name")
    recipe_names = form.getlist("recipe_name")
    with _db.get_db() as conn:
        _demo_data.restore_selected(conn, food_fdc_ids, pantry_names, recipe_names)
        _mark_starter_problems_seen(conn)
    return RedirectResponse("/settings?saved=starter_data_restored#starter-data", status_code=303)


@app.post("/settings/starter-data/improve", response_class=RedirectResponse)
async def settings_starter_data_improve(request: Request):
    """Replace the user's copies of the checked starter items with this
    version's improved ones, in place — see demo_data.apply_improvements()."""
    from numa_app.services import demo_data as _demo_data
    form = await request.form()
    food_fdc_ids = [int(v) for v in form.getlist("improve_fdc_id")]
    recipe_names = form.getlist("improve_recipe_name")
    with _db.get_db() as conn:
        _demo_data.apply_improvements(conn, food_fdc_ids, recipe_names)
        _mark_starter_problems_seen(conn)
    return RedirectResponse("/settings?saved=starter_data_improved#starter-data", status_code=303)


@app.post("/settings/starter-data/improve-all", response_class=RedirectResponse)
def settings_starter_data_improve_all():
    """Replace the user's copies of every starter item still listed as
    improved. The list comes from pending_changes(), not the form, so it's
    exactly what Settings -> 12 is offering."""
    from numa_app.services import demo_data as _demo_data
    with _db.get_db() as conn:
        pending = _demo_data.pending_changes(conn, silent=_is_curator())
        _demo_data.apply_improvements(
            conn, [f["fdc_id"] for f in pending["improved_foods"]], pending["improved_recipes"])
        _mark_starter_problems_seen(conn)
    return RedirectResponse("/settings?saved=starter_data_improved_all#starter-data", status_code=303)


@app.post("/settings/starter-data/keep-mine", response_class=RedirectResponse)
def settings_starter_data_keep_mine():
    """Decline every pending starter improvement; the user's copies stay as they are."""
    from numa_app.services import demo_data as _demo_data
    with _db.get_db() as conn:
        _demo_data.decline_improvements(conn)
    return RedirectResponse("/settings?saved=starter_data_kept#starter-data", status_code=303)


@app.post("/starter-notice/ack", response_class=RedirectResponse)
def starter_notice_ack():
    """'Got it' on the home page's new/improved starter items notice. The
    items themselves stay listed in Settings -> 12 until dealt with."""
    from numa_app.services import demo_data as _demo_data
    _demo_data.acknowledge_version_changes()
    return RedirectResponse("/", status_code=303)


@app.post("/settings/meal-nutrients", response_class=RedirectResponse)
async def settings_meal_nutrients_post(request: Request):
    """Save the ordered list of extra nutrient columns for the Meals & Log list."""
    from numa_app.services.meal_list_columns import AVAILABLE_NUTRIENTS, sanitize as _sanitize_meal_nutrients
    form = await request.form()
    positioned: list[tuple[int, str]] = []
    for key, _label, _unit in AVAILABLE_NUTRIENTS:
        raw = str(form.get(f"pos_{key}", "")).strip()
        if raw:
            try:
                positioned.append((int(raw), key))
            except ValueError:
                pass
    positioned.sort(key=lambda pair: pair[0])
    keys = _sanitize_meal_nutrients([key for _, key in positioned])
    _save_prefs_file({"meal_list_nutrients": keys})
    return RedirectResponse("/settings?saved=meal_nutrients#meal-list-nutrients", status_code=303)


@app.post("/settings/meal-nutrients/restore-defaults", response_class=RedirectResponse)
def settings_meal_nutrients_restore_defaults():
    """Put the Meals & Log / Recent Days columns back to DEFAULT_MEAL_LIST_NUTRIENTS."""
    from numa_app.services.meal_list_columns import DEFAULT_MEAL_LIST_NUTRIENTS
    _save_prefs_file({"meal_list_nutrients": list(DEFAULT_MEAL_LIST_NUTRIENTS)})
    return RedirectResponse("/settings?saved=meal_nutrients_defaults#meal-list-nutrients", status_code=303)


@app.post("/settings/recompute-error/{error_id}/resolve", response_class=RedirectResponse)
def settings_recompute_error_resolve(error_id: int):
    """Retry the failed recompute right now, and only mark the log entry
    resolved if the retry actually succeeds — clicking this never just hides
    the entry while the underlying stale/uncomputed recipe is still broken."""
    outcome = "not_found"
    with _db.get_db() as conn:
        error = _db.get_recompute_error(conn, error_id)
        if error:
            try:
                if error["entity_type"] == "recipe" and error["entity_id"] is not None:
                    _recipe_dcp.recompute_recipe_dcp(error["entity_id"], conn)
                elif error["entity_type"] == "meal" and error["entity_id"] is not None:
                    _compute_and_store_meal_bcp(error["entity_id"])
                _db.resolve_recompute_error(conn, error_id)
                outcome = "resolved"
            except Exception as exc:
                _db.update_recompute_error(conn, error_id, f"Retry failed again: {exc}")
                outcome = "still_failing"
    return RedirectResponse(f"/settings?recompute_retry={outcome}#system-issues", status_code=303)


@app.post("/recipes/compute-bcp", response_class=RedirectResponse)
def recipes_compute_bcp(redirect_to: str = Form("/recipes")):
    """Recompute and persist DCP/serving for every recipe with resolvable data.

    Recipes missing amino acid data on a significant ingredient, or with 0
    servings, are left as NC — that reflects a real data gap, not a bug."""
    with _db.get_db() as conn:
        all_recipes = [dict(r) for r in _db.recipe_list_recent(conn, limit=10000)]
    for recipe in all_recipes:
        with _db.get_db() as conn:
            try:
                _recipe_dcp.recompute_recipe_dcp(recipe["id"], conn)
            except Exception:
                pass
    return RedirectResponse(redirect_to, status_code=303)


_RECIPE_SORT_KEYS = {
    "name":       lambda r: (r["name"] or "").lower(),
    "recent":     lambda r: r["last_accessed_at"] or r["created_at"] or "",
    "dcp":        lambda r: r["dcp_g"] if r["dcp_g"] is not None else -1.0,
    "id":         lambda r: r["id"],
}


@app.get("/recipes", response_class=HTMLResponse)
def recipes_list(request: Request, q: str = "", sort: str | None = None,
                        show_archived: bool | None = None, archived: int = 0,
                        restored: int = 0, still_used: int = 0,
                        recipes_created: int = 0, recipes_reused: int = 0):
    sort = _resolve_sort(sort, "sort_recipes", "name", set(_RECIPE_SORT_KEYS))
    show_archived = _resolve_bool_pref(show_archived, "show_archived_recipes")
    code = _typed_code(q)
    with _db.get_db() as conn:
        total_count = _db.recipe_count(conn, include_archived=show_archived)
        # A recipe code (R21) finds that recipe, archived or not, however old.
        all_recipes = [dict(r) for r in (
            _db.recipe_list(conn, include_archived=True) if code
            else _db.recipe_list_recent(conn, limit=200, include_archived=show_archived))]
        meal_use = _db.recipe_meal_use(conn)
        sub_users = _db.recipe_subrecipe_users(conn)
        # A recipe in My Pantry needs a serving weight: its Pantry box asks.
        for r in all_recipes:
            r["pantry_no_weight"] = bool(r["on_hand"]) and recipe_serving_grams(r["id"], conn) is None
    for r in all_recipes:
        r["delete_warning"] = _recipe_delete_warning(
            r["name"], meal_use.get(r["id"]), sub_users.get(r["id"], []), archive_here=True)
    if code:
        all_recipes = [r for r in all_recipes if code == ("recipe", r["id"])]
    elif q:
        # Every word must match, as in the other list filters (any one word
        # until 2026-11-16, so "coffee 2" listed every recipe with a 2 in it).
        match = _list_filter(q)
        all_recipes = [r for r in all_recipes if match(r["name"])]
    reverse = sort in ("recent", "dcp")
    all_recipes.sort(key=_RECIPE_SORT_KEYS[sort], reverse=reverse)
    return templates.TemplateResponse(request, "recipes.html", {
        "recipes": all_recipes,
        "total_count": total_count,
        "q": q,
        "sort": sort,
        "show_archived": show_archived,
        "archived": archived,
        "restored": restored,
        "still_used": still_used,
        "recipes_created": recipes_created,
        "recipes_reused": recipes_reused,
    })


@app.get("/recipes/broken-refs", response_class=RedirectResponse)
def recipes_broken_refs():
    """Old address of the broken-recipe-references list, now part of
    Foods → 9 (Check database integrity and completeness)."""
    return RedirectResponse("/food/cache/db-check#integrity", status_code=303)


@app.get("/recipe/import-csv", response_class=HTMLResponse)
def recipe_import_csv_get(request: Request):
    return templates.TemplateResponse(request, "recipe_import_csv.html", {
        "recipes_text": "",
        "foods_text":   "",
        "review":       None,
    })


@app.post("/recipe/import-csv", response_class=HTMLResponse)
async def recipe_import_csv_post(request: Request,
                                  action: str = Form("preview"),
                                  recipes_text: str = Form(""),
                                  foods_text: str = Form(""),
                                  recipes_file: UploadFile | None = File(None),
                                  foods_file: UploadFile | None = File(None)):
    if recipes_file is not None and recipes_file.filename:
        recipes_text = (await recipes_file.read()).decode("utf-8-sig", errors="replace")
    if foods_file is not None and foods_file.filename:
        foods_text = (await foods_file.read()).decode("utf-8-sig", errors="replace")

    recipes, recipe_warnings = _recipe_csv.parse_recipes_csv(recipes_text)
    food_valid, food_warnings = _csv_import.parse_foods_csv(foods_text) if foods_text.strip() else ([], [])
    warnings = recipe_warnings + food_warnings

    if action == "confirm" and recipes:
        with _db.get_db() as conn:
            result = _recipe_csv.import_recipe_bundle(conn, recipes, food_valid)
        params = {
            "recipes_created": result["recipes_created"],
            "recipes_reused":  result["recipes_reused"],
        }
        return RedirectResponse(f"/recipes?{urlencode(params)}", status_code=303)

    with _db.get_db() as conn:
        existing_names = {r["name"].strip().lower() for r in _db.recipe_list(conn, include_archived=True)}
    review_rows = [{
        "name":            r["name"],
        "servings":        r["servings"],
        "ingredient_count": len(r["ingredients"]),
        "duplicate":       r["name"].strip().lower() in existing_names,
    } for r in recipes]
    return templates.TemplateResponse(request, "recipe_import_csv.html", {
        "recipes_text": recipes_text,
        "foods_text":   foods_text,
        "review":       review_rows,
        "warnings":     warnings,
    })


# Share foods & recipes in one file (Recipes → 4; share_bundle.py)
# ---------------------------------------------------------------------------

@app.get("/share", response_class=HTMLResponse)
def share_get(request: Request):
    """Pick any mix of foods and recipes to share as one CSV file."""
    with _db.get_db() as conn:
        # Not an older version of a food (U171477.1): it only keeps past
        # meals' figures here; the food itself is what to share.
        foods = [{"fdc_id": r["fdc_id"], "name": r["name"], "archived": bool(r["archived"])}
                 for r in _db.list_cached_foods(conn, include_archived=True)
                 if not _db.is_version_id(r["fdc_id"])]
        recipes = [{"id": r["id"], "name": r["name"], "archived": bool(r["archived"])}
                   for r in _db.recipe_list(conn, include_archived=True)]
    foods.sort(key=lambda f: f["name"].lower())
    recipes.sort(key=lambda r: r["name"].lower())
    return templates.TemplateResponse(request, "share.html", {"foods": foods, "recipes": recipes})


@app.post("/share/export.csv")
async def share_export_csv(request: Request):
    """The ticked foods and recipes, with everything the recipes need, as
    one CSV download (share_bundle.build_bundle)."""
    form = await request.form()

    def _ids(name: str) -> list[int]:
        out = []
        for v in form.getlist(name):
            try:
                out.append(int(v))
            except (TypeError, ValueError):
                pass
        return out

    food_ids, recipe_ids = _ids("food"), _ids("recipe")
    if not food_ids and not recipe_ids:
        return RedirectResponse("/share?empty=1", status_code=303)
    with _db.get_db() as conn:
        text, _counts = _share_bundle.build_bundle(conn, food_ids, recipe_ids)
    # From the footer's problem report: named so it's easy to find and attach.
    stem = "numa_problem_foods" if form.get("purpose") == "problem" else "numa_shared"
    filename = f"{stem}_{datetime.date.today().isoformat()}.csv"
    return Response(content=text, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _share_import_ctx(text: str) -> dict:
    foods, recipes, warnings = _share_bundle.parse_bundle(text)
    with _db.get_db() as conn:
        plan = _share_bundle.plan_import(conn, foods, recipes, _EDIT_NUTRIENT_GROUPS)
    return {"bundle_text": text, "foods": foods, "recipes": recipes, "plan": plan, "warnings": warnings}


@app.get("/share/import", response_class=HTMLResponse)
def share_import_get(request: Request):
    return templates.TemplateResponse(request, "share_import.html", {"bundle_text": "", "plan": None,
                                                                     "warnings": [], "done": None})


@app.post("/share/import", response_class=HTMLResponse)
async def share_import_post(request: Request):
    """action=preview: read the file and show, item by item, what would
    happen and the choices. action=confirm: re-read the same text (it rides
    along in the form), re-plan against the database as it is now, and
    write the choices."""
    form = await request.form()
    text = form.get("bundle_text") or ""
    upload = form.get("bundle_file")
    if upload is not None and getattr(upload, "filename", ""):
        text = (await upload.read()).decode("utf-8-sig", errors="replace")
    ctx = _share_import_ctx(text) if text.strip() else {"bundle_text": "", "plan": None,
                                                         "warnings": ["Choose a file, or paste its text."]}
    ctx["done"] = None
    if form.get("action") == "confirm" and ctx.get("plan"):
        choices = _share_bundle.choices_from_form(form, ctx["plan"])
        with _db.get_db() as conn:
            ctx["done"] = _share_bundle.apply_import(conn, ctx["foods"], ctx["recipes"], ctx["plan"], choices)
        ctx["plan"] = None
    return templates.TemplateResponse(request, "share_import.html", ctx)


@app.post("/share/ask-again", response_class=RedirectResponse)
def share_ask_again(item_key: str = Form(...)):
    """Undo "always keep mine" for one item (Settings → 12)."""
    with _db.get_db() as conn:
        _incoming_decisions.ask_again(conn, item_key)
    return RedirectResponse("/settings?saved=ask_again#starter-data-always-kept", status_code=303)


@app.get("/recipe/new", response_class=HTMLResponse)
def recipe_new_get(request: Request):
    return templates.TemplateResponse(request, "recipe_new.html", {})


@app.post("/recipe/new", response_class=RedirectResponse)
def recipe_new_post(
    name: str = Form(...),
    description: str = Form(""),
    servings: float = Form(4),
    total_weight: str = Form(""),
    total_weight_unit: str = Form("g"),
):
    name = name.strip()
    if not name:
        return RedirectResponse("/recipe/new", status_code=303)
    tw = float(total_weight) if total_weight.strip() else None
    with _db.get_db() as conn:
        rid = _db.recipe_create(
            conn, name=name, description=description.strip(),
            servings=servings, instructions="",
            total_weight=tw,
            total_weight_unit=total_weight_unit if tw else None,
        )
    return RedirectResponse(f"/recipe/{rid}/edit", status_code=303)


# Compare (foods + recipes, mixed)
# ---------------------------------------------------------------------------

_MAX_COMPARE_ITEMS = 8


def _parse_compare_items(items_str: str) -> list[tuple[str, int]]:
    """Parse the `items` query/form string ("f174,r12@2,f998@150") into
    [(kind, id), ...] pairs — "f" = food (fdc_id), "r" = recipe (recipe_id).
    An "@n" suffix is the item's own amount (see _parse_compare_amounts)."""
    items = []
    for tok in items_str.split(","):
        tok = tok.strip().split("@", 1)[0]
        if not tok:
            continue
        kind = "recipe" if tok[0] == "r" else "food"
        try:
            item = (kind, int(tok[1:]))
        except ValueError:
            continue
        if item not in items:
            items.append(item)
    return items


# One compared item's own amount: (value, unit) — unit "g" (grams), "srv"
# (servings of a recipe; a recipe may also be given in grams), or "p<n>"
# (a food's n-th portion, counted: 2 × "1 slice").
CompareAmount = tuple[float, str]


def _parse_compare_amounts(items_str: str) -> dict[tuple[str, int], CompareAmount]:
    """The amounts set on Compare's "The amount I set" basis, from each
    item token's "@n" suffix: grams for a food ("f174@150"); servings for a
    recipe ("r12@2"), or grams with a trailing g ("r12@150g"); a count of a
    food's n-th portion ("f174@2p1" = 2 × portion 1). Items without
    a (positive) amount are left out — they use the default (100 g of a
    food, 1 serving of a recipe)."""
    amounts = {}
    for tok in items_str.split(","):
        head, sep, amount = tok.strip().partition("@")
        if not sep or not head:
            continue
        kind = "recipe" if head[0] == "r" else "food"
        unit = "g" if kind == "food" or amount.lower().endswith("g") else "srv"
        portion = re.fullmatch(r"(.+?)p(\d+)", amount.strip(), re.IGNORECASE)
        if kind == "food" and portion:
            amount, unit = portion.group(1), f"p{int(portion.group(2))}"
        try:
            id_, value = int(head[1:]), float(amount.rstrip("gG"))
        except ValueError:
            continue
        if value > 0:
            amounts[(kind, id_)] = (value, unit)
    return amounts


def _compare_amount_token(kind: str, amount: CompareAmount) -> str:
    value, unit = amount
    if kind == "food" and unit.startswith("p"):
        return f"@{value:g}{unit}"
    return f"@{value:g}" + ("g" if kind == "recipe" and unit == "g" else "")


def _compare_items_str(items: list[tuple[str, int]],
                       amounts: dict[tuple[str, int], CompareAmount] | None = None) -> str:
    amounts = amounts or {}
    return ",".join(
        f"{'r' if kind == 'recipe' else 'f'}{id_}"
        + (_compare_amount_token(kind, amounts[(kind, id_)]) if (kind, id_) in amounts else "")
        for kind, id_ in items)


def _safe_return_to(return_to: str) -> str:
    """A Compare "return to" target is only ever a path inside numa —
    anything else (another site, a protocol-relative //host) is dropped."""
    return_to = (return_to or "").strip()
    if not return_to.startswith("/") or return_to.startswith("//") or "\\" in return_to:
        return ""
    return return_to


def _with_return(url: str, return_to: str) -> str:
    """Carry Compare's return_to through its own add/remove/save round-trips,
    so the "Back to ..." button survives every action on the page."""
    return_to = _safe_return_to(return_to)
    if not return_to:
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}return_to={quote(return_to, safe='')}"


def _compare_return_label(return_to: str) -> str:
    """Button text for Compare's return button: names the custom profile
    being edited when that is where the user came from."""
    path = re.split(r"[?#]", return_to)[0]
    for pattern, verb in ((r"/food/custom-profiles/(-?\d+)/edit", "editing"),
                          (r"/food/(-?\d+)/fill-from", "filling in")):
        m = re.fullmatch(pattern, path)
        if m:
            with _db.get_db() as conn:
                row = _db.get_cached_food(conn, int(m.group(1)))
            if row:
                return f"Back to {verb} {row['name']}"
    return "Back to the page you came from"


def _compare_fill_target(return_to: str) -> dict | None:
    """The food being filled in, when Compare was opened from its "Fill in
    nutrients from another food" page — so each compared food can offer a
    straight jump to the review screen that copies its values in."""
    m = re.fullmatch(r"/food/(-?\d+)/fill-from", re.split(r"[?#]", return_to or "")[0])
    if not m:
        return None
    with _db.get_db() as conn:
        row = _db.get_cached_food(conn, int(m.group(1)))
    return {"fdc_id": row["fdc_id"], "name": row["name"]} if row else None


# Compare's "Compare amounts" choice (remembered in prefs as compare_basis):
# per 100 g of each item (the default), each recipe per serving or whole,
# as written (a plain food has no recipe amounts: it stays per 100 g), or
# the amount set for each item on the page (grams of a food, servings of a
# recipe; carried in the items string as "@n" — _parse_compare_amounts).
_COMPARE_BASES = {
    "100g":    "Per 100 g of each item",
    "serving": "Per serving of each recipe, as written",
    "recipe":  "Each whole recipe, as written",
    "amounts": "The amount I set for each item",
}
_COMPARE_DEFAULT_GRAMS = 100.0
_COMPARE_DEFAULT_SERVINGS = 1.0


def _compare_basis(basis: str | None = None) -> str:
    """The Compare basis: an explicit choice is remembered; else the saved one."""
    if basis in _COMPARE_BASES:
        _save_prefs_file({"compare_basis": basis})
        return basis
    saved = _load_prefs_file().get("compare_basis")
    return saved if saved in _COMPARE_BASES else "100g"


def _load_compare_entry(conn, kind: str, id_: int, detail: dict | None = None,
                        basis: str = "100g", amount: CompareAmount | None = None) -> dict | None:
    """Load one comparison entry (food or recipe), normalized to a common,
    always-per-100g shape: {kind, id, name, data_type, nutrients,
    ingredients, diaas, cached, has_aa, weight_complete}. Every comparison
    on this page — ingredients, protein quality, nutrients — is judged per
    100g of the item, since a food's natural unit (grams) and a recipe's
    (servings) aren't otherwise a comparable amount to sit side by side.
    `ingredients` is a single self-referencing 100g row for a food (so the
    shared-ingredient table can include it too), or the recipe's own
    ingredients rescaled to what goes into 100g of the finished dish — by
    its stated total weight when it has one, else its ingredients' sum.
    `weight_complete` is False when a recipe has no stated weight and its
    ingredient sum (and so its 100g scaling) is only a lower-bound estimate.
    An uncached food's `detail` is fetched by the caller beforehand (see
    _load_compare_entries), so no network call runs while `conn` is open.
    On the "amounts" basis everything is instead for `amount` — grams of a
    food; servings of a recipe, or grams of it converted to servings by its
    serving weight (recipe_serving_grams, as a meal logs it). Defaults:
    100 g, 1 serving."""
    if kind == "food":
        cached = _db.get_cached_food(conn, id_)
        if cached:
            nutrients_100g = json.loads(cached["nutrients_json"]) if cached["nutrients_json"] else {}
            name = cached["name"]
            data_type = cached["data_type"] or ""
            portions = json.loads(cached["portions_json"] or "[]") or []
        elif detail:
            nutrients_100g = detail.get("nutrients", {})
            name = detail["name"]
            data_type = detail.get("dataType", "")
            portions = detail.get("portions") or []
        else:
            nutrients_100g, name, data_type, portions = {}, str(id_), "", []
        portions = [p for p in portions if (p.get("gram_weight") or 0) > 0]
        grams = (amount[0] if amount else _COMPARE_DEFAULT_GRAMS) if basis == "amounts" else 100.0
        grams_label = f"{grams:g} g"
        food_amount_note = ""
        # A count of one of the food's portions ("2 × 1 slice"), in grams.
        if basis == "amounts" and amount and amount[1].startswith("p"):
            idx = int(amount[1][1:]) - 1
            if 0 <= idx < len(portions):
                p = portions[idx]
                grams = amount[0] * p["gram_weight"]
                grams_label = f"{amount[0]:g} × {p.get('description') or 'portion'} ({round(grams, 1):g} g)"
            else:
                grams = _COMPARE_DEFAULT_GRAMS
                grams_label = f"{grams:g} g"
                food_amount_note = (f"Portion {amount[1]} no longer exists for this food, "
                                    f"so {grams:g} g is used instead.")
        diaas_display = None
        if nutrients_100g:
            try:
                diaas_result = _diaas.meal_level_diaas(
                    [{"food_name": name, "nutrients_100g": nutrients_100g, "grams": grams}], conn,
                )
            except Exception:
                diaas_result = None
            diaas_display = _build_diaas_display(diaas_result)
        ann = _db.get_food_annotation(conn, id_) if cached else None
        return {
            "gi":              ann["gi_estimate"] if ann else None,
            "gi_impaired":     _gi_measured_impaired(_ann_source(ann)) if ann else False,
            "gl":              food_gl(name, id_, nutrients_100g, grams, ann, gi_opt_out=_gi_opt_out())
                               if nutrients_100g else None,
            "kind":            "food",
            "id":              id_,
            "name":            name,
            "data_type":       data_type,
            "nutrients":       {k: v * grams / 100.0 for k, v in nutrients_100g.items()},
            "ingredients":     [{"food_name": name, "fdc_id": id_, "ref_recipe_id": None, "display": grams_label}],
            "diaas":           diaas_display,
            "cached":          cached is not None,
            "has_aa":          _usda.has_confirmed_aa_data(nutrients_100g),
            "weight_complete": True,
            "basis_label":     grams_label,
            "amount":          grams,
            "portions":        portions,
            "amount_note":     food_amount_note,
        }

    recipe = _db.recipe_get(conn, id_)
    if not recipe:
        return None
    servings = float(recipe["servings"] or 0)
    # The recipe's weight: its stated total weight when it has one (which
    # can allow for cooking loss), else its ingredients added up — the same
    # figure a meal logs it by (recipe_serving_grams). Only an incomplete
    # ingredient sum, with no stated weight, is a lower-bound estimate.
    serving_grams = recipe_serving_grams(id_, conn)
    if serving_grams:
        batch_grams, weight_complete = serving_grams * servings, True
    else:
        weight = _db.recipe_compute_weight(conn, id_)
        batch_grams, weight_complete = weight if weight else (0.0, False)
    grams_text = (f"{batch_grams:.0f} g" if weight_complete else f"at least {batch_grams:.0f} g") if batch_grams else ""
    recipe_servings = None
    amount_note = ""
    if basis == "amounts":
        value, unit = amount or (_COMPARE_DEFAULT_SERVINGS, "srv")
        if unit == "g" and serving_grams:
            recipe_servings = value / serving_grams
            basis_label = f"{value:g} g ({round(recipe_servings, 2):g} servings)"
        else:
            if unit == "g":   # grams asked for, but no serving weight to convert by
                amount_note = (f"{value:g} g can't be used: this recipe has no weight per serving, "
                               f"so 1 serving is shown")
                value = _COMPARE_DEFAULT_SERVINGS
            recipe_servings = value
            shown_g = serving_grams * value if serving_grams else None
            basis_label = (f"{value:g} serving{'s' if value != 1 else ''}"
                           + (f" ({_display_amount(shown_g)} g)" if shown_g else ""))
        scale = recipe_servings / servings if servings > 0 else None
        weight_complete = True   # nothing here is scaled by the weight
    elif basis == "serving":
        scale = 1.0 / servings if servings > 0 else None
        basis_label = "1 serving" + (f" ({_display_amount(batch_grams / servings)} g)"
                                     if batch_grams and servings > 0 and weight_complete else "")
        weight_complete = True   # nothing here is scaled by the weight
    elif basis == "recipe":
        scale = 1.0
        basis_label = (f"whole recipe, {servings:g} serving{'s' if servings != 1 else ''}"
                       + (f", {grams_text}" if grams_text else ""))
        weight_complete = True
    else:
        scale = 100.0 / batch_grams if batch_grams else None
        basis_label = "100 g"

    nutrients: dict = {}
    ingredients: list[dict] = []
    diaas_display = None
    gl = None
    if scale:
        gl = _gl_for_leaves(expand_recipe_ingredients(id_, conn, portion_factor=scale), conn,
                            gi_opt_out=_gi_opt_out())
        batch_nutrients = recipe_total_nutrients(id_, conn)
        nutrients = {k: v * scale for k, v in batch_nutrients.items()}
        for ing in _db.recipe_get_ingredients(conn, id_):
            scaled_amount = round(ing["amount"] * scale, 2)
            unit_word = "servings" if ing["ref_recipe_id"] else "g"
            if unit_word == "servings" and scaled_amount == 1:
                unit_word = "serving"
            display = f"{scaled_amount:g} {unit_word}"
            # As written: the measure typed in the recipe too (1/3 c, 2 T).
            typed = (ing["unit"] or "").strip()
            # A measure that's already grams ("g", "1580 g") would just repeat it.
            if (basis == "recipe" and not ing["ref_recipe_id"] and typed
                    and not re.fullmatch(r"[\d.,/\s]*(g|grams?)", typed, re.I)):
                display += f" ({typed})"
            ingredients.append({
                "food_name":     ing["food_name"],
                "fdc_id":        None if ing["ref_recipe_id"] else ing["fdc_id"],
                "ref_recipe_id": ing["ref_recipe_id"],
                "display":       display,
            })
        diaas_ingredients = atomic_recipe_ingredients(id_, conn, portion_factor=scale)
        if diaas_ingredients:
            try:
                diaas_result = _diaas.meal_level_diaas(diaas_ingredients, conn)
            except Exception:
                diaas_result = None
            diaas_display = _build_diaas_display(diaas_result)

    return {
        "kind":            "recipe",
        "id":              id_,
        "name":            recipe["name"],
        "data_type":       "Recipe",
        "gi":              None,
        "gi_impaired":     False,
        "gl":              gl,
        "nutrients":       nutrients,
        "ingredients":     ingredients,
        "diaas":           diaas_display,
        "cached":          True,
        "has_aa":          diaas_display is not None,
        "weight_complete": weight_complete,
        "basis_label":     basis_label,
        "amount":          recipe_servings,
        "amount_note":     amount_note,
        "serving_grams":   serving_grams,
        "serving_size":    (recipe["serving_size"] or "").strip(),
        # A description that is itself a weight ("35 g") needs no "(35 g)" after it.
        "serving_size_is_weight": bool(re.fullmatch(r"[\d.,\s]+(g|gr|grams?)\.?",
                                                    (recipe["serving_size"] or "").strip(), re.I)),
    }


def _load_compare_entries(items: list[tuple[str, int]], basis: str = "100g",
                          amounts: dict[tuple[str, int], CompareAmount] | None = None) -> list[dict]:
    entries = []
    for kind, id_ in items:
        # An uncached food's data comes from its source over the network —
        # fetched here, with no database connection open (see CLAUDE.md).
        detail = None
        if kind == "food":
            with _db.get_db() as conn:
                cached = _db.get_cached_food(conn, id_) is not None
            if not cached:
                try:
                    detail = _fetch_uncached_food_detail(id_)
                except Exception:
                    detail = None
        with _db.get_db() as conn:
            entry = _load_compare_entry(conn, kind, id_, detail, basis,
                                        (amounts or {}).get((kind, id_)))
        if entry:
            entries.append(entry)
    return entries


def _build_protein_quality_rows(entries: list[dict]) -> list[dict]:
    """Build protein-quality comparison rows (DIAAS score, limiting amino acid,
    raw vs. digestible complete protein) — one row per metric, one cell per
    recipe. Highest value per numeric row is flagged for highlighting."""
    def _numeric_row(label, unit, getter):
        values = [e["diaas"].get(getter) if e["diaas"] else None for e in entries]
        numeric = [v for v in values if v is not None]
        max_val = max(numeric) if numeric else None
        cells = [
            {"value": v, "is_max": (v is not None and max_val is not None and v == max_val)}
            for v in values
        ]
        return {"label": label, "unit": unit, "cells": cells}

    for e in entries:
        if e["diaas"] and e["diaas"].get("eff_pct") is not None:
            e["diaas"]["eff_pct"] = int(e["diaas"]["eff_pct"])

    rows = [
        _numeric_row("Composite DIAAS score", "", "score"),
        _numeric_row("Raw protein", "g", "total_protein_g"),
        _numeric_row("Digestible complete protein (DCP)", "g", "dcp_g"),
        _numeric_row("DCP as % of raw protein", "%", "eff_pct"),
    ]
    limiting_cells = [
        {"value": e["diaas"].get("limiting_label") if e["diaas"] else None, "is_max": False}
        for e in entries
    ]
    rows.append({"label": "Limiting amino acid", "unit": "", "cells": limiting_cells})
    return rows if any(e["diaas"] for e in entries) else []


def _build_gl_compare_rows(entries: list[dict]) -> list[dict]:
    """Glycemic rows for Compare, per 100 g like the rest of the page: GI
    (foods only — a recipe has no single GI) and glycemic load per 100 g, the
    lowest GL flagged. An incomplete GL (some carbohydrate with no GI) is a
    lower bound: shown as "≥ x" with its coverage, and never flagged lowest.
    [] when no item has a GI or a GL to show."""
    gi_cells, gl_cells = [], []
    for e in entries:
        gi_cells.append({"value": round(e["gi"]) if e.get("gi") is not None else None,
                         "impaired": e.get("gi_impaired", False), "is_max": False})
        gl = e.get("gl")
        gl_cells.append({"value": gl["total"] if gl else None,
                         "complete": bool(gl and gl["complete"]),
                         "coverage": gl["coverage_pct"] if gl else None,
                         "no_carbs": bool(gl and gl["complete"] and not gl["carbs_g"]),
                         "is_max": False})
    complete = [c["value"] for c in gl_cells if c["complete"] and c["value"] is not None]
    if len(complete) >= 2:
        low = min(complete)
        for c in gl_cells:
            c["is_max"] = c["complete"] and c["value"] == low
    rows = []
    if any(c["value"] is not None for c in gi_cells):
        rows.append({"key": "gi", "label": "Glycemic index (GI)", "unit": "", "cells": gi_cells})
    if any(c["value"] is not None for c in gl_cells):
        rows.append({"key": "gl", "label": "Glycemic load" + ("" if any(e.get("basis_label", "100 g") != "100 g" for e in entries) else " per 100 g"),
                     "unit": "", "cells": gl_cells})
    return rows


def _build_recipe_ingredient_rows(entries: list[dict]) -> list[dict]:
    """Union of ingredient names across the given entries into one row per
    distinct ingredient, one cell per entry holding its (already 100g-scaled)
    display amount, or None if that entry doesn't use it. Ingredients shared
    by 2+ entries are listed first — that's the interesting case for
    spotting why recipes differ — then entry-unique ingredients, both
    alphabetized."""
    # Keyed by the food's or recipe's own ID, so two different foods that
    # share a name stay separate rows, each with its code shown.
    rows_by_name: dict = {}
    for i, entry in enumerate(entries):
        for ing in entry["ingredients"]:
            fdc_id, ref_id = ing.get("fdc_id"), ing["ref_recipe_id"]
            key = ("r", ref_id) if ref_id else ("f", fdc_id) if fdc_id else ("n", ing["food_name"])
            row = rows_by_name.setdefault(key, {
                "name":      ing["food_name"],
                "fdc_id":    fdc_id,
                "recipe_id": ref_id,
                "is_recipe": bool(ref_id),
                "cells":     [None] * len(entries),
            })
            row["cells"][i] = {"display": ing["display"]}
    rows = list(rows_by_name.values())
    for row in rows:
        row["shared_count"] = sum(1 for c in row["cells"] if c is not None)
    rows.sort(key=lambda r: (-r["shared_count"], r["name"].lower()))
    return rows


_DIAAS_SOURCE_LABEL = {"computed": "worked out from its amino acids",
                       "saved": "", "table": "NuMa's DIAAS table"}


def _food_gi_diaas(conn, fdc_id: int, name: str, nutrients_100g: dict) -> dict:
    """A food's stored GI and its DIAAS as NuMa would use it
    (food_protein.food_protein_quality: own amino acids, else the saved
    figure, else the table), each with where it came from: {"gi",
    "gi_source", "diaas", "diaas_from" ("computed"/"saved"/"table"/None),
    "diaas_source"}. For Compare's fill mode, to show and copy them."""
    cached = _db.get_cached_food(conn, fdc_id)
    ann = _db.get_food_annotation(conn, fdc_id) if cached else None
    pq = _food_protein.food_protein_quality(
        name, nutrients_100g, ann["diaas_estimate"] if ann else None, conn,
        bool(cached and cached["is_supplement"]))
    diaas_source = ((ann["diaas_source"] or "") if pq["source"] == "saved" and ann
                    else _DIAAS_SOURCE_LABEL.get(pq["source"] or "", ""))
    return {"gi": ann["gi_estimate"] if ann else None, "gi_source": _ann_source(ann),
            "diaas": pq["diaas"], "diaas_from": pq["source"], "diaas_source": diaas_source}


def _compare_fill_extra_group(entries: list[dict], target_id: int) -> dict | None:
    """Compare's fill mode: a "GI and DIAAS" group for the nutrient table, so
    these can be chosen and copied like nutrients (fill-from-many writes
    them as the food's own GI / DIAAS figures). Cells are shaped as
    _build_compare_groups' are; a recipe gets none. The DIAAS row is
    "readonly" when the food being filled in has amino-acid data: its DIAAS
    is then worked out from those, and a copied figure would never be used."""
    gis, dis, target = [], [], None
    with _db.get_db() as conn:
        for e in entries:
            if e["kind"] != "food":
                gis.append(None), dis.append(None)
                continue
            info = _food_gi_diaas(conn, e["id"], e["name"], e["nutrients"])
            gis.append(info["gi"])
            dis.append(round(info["diaas"], 2) if info["diaas"] is not None else None)
            if e["id"] == target_id:
                target = info
    if target is None:
        return None

    def _row(key, label, values, missing_target):
        top = max((v for v in values if v is not None), default=None)
        cells = [{"value": (round(v) if key == "gi" else v) if v is not None else None,
                  "is_max": key == "diaas" and v is not None and v == top,
                  "missing": (entries[i]["kind"] == "food" and entries[i]["id"] == target_id
                              and missing_target)}
                 for i, v in enumerate(values)]
        return {"key": key, "label": label, "unit": "", "cells": cells}

    rows = []
    if any(v is not None for v in gis) and not _gi_opt_out():
        rows.append(_row("gi", "Glycemic index (GI)", gis, target["gi"] is None))
    if any(v is not None for v in dis):
        row = _row("diaas", "DIAAS", dis, target["diaas"] is None)
        row["readonly"] = target["diaas_from"] == "computed"
        rows.append(row)
    return {"name": "GI and DIAAS", "rows": rows, "extra": True} if rows else None


@app.get("/compare", response_class=HTMLResponse)
def compare_get(
    request: Request,
    items: str = "",
    error: str = "",
    return_to: str = "",
    basis: str = "",
):
    return_to = _safe_return_to(return_to)
    fill_target = _compare_fill_target(return_to)
    # Filling in a food copies per-100 g values, so its comparison is
    # always per 100 g (not remembered as the Compare basis).
    basis = "100g" if fill_target else _compare_basis(basis or None)
    item_list = _parse_compare_items(items)
    amounts = {} if fill_target else _parse_compare_amounts(items)
    entries = _load_compare_entries(item_list, basis, amounts) if item_list else []
    compare_groups = _build_compare_groups(entries) if len(entries) >= 2 else []
    if fill_target and compare_groups:
        extra = _compare_fill_extra_group(entries, fill_target["fdc_id"])
        if extra:
            compare_groups.append(extra)
    ingredient_rows = _build_recipe_ingredient_rows(entries) if len(entries) >= 2 else []
    protein_quality_rows = _build_protein_quality_rows(entries) if len(entries) >= 2 else []
    gl_rows = _build_gl_compare_rows(entries) if len(entries) >= 2 and _track_gl() else []
    items_str = _compare_items_str(item_list, amounts)

    # Local matches render now; online ones fill in via /search-rows/compare
    _rows_template, search_ctx = _screen_compare(request.query_params, False)

    with _db.get_db() as conn:
        saved_lists = _db.saved_mixed_comparison_list(conn)

    return templates.TemplateResponse(request, "compare.html", {
        "entries":              entries,
        "compare_groups":       compare_groups,
        "compare_omitted":      _compare_omitted(entries) if compare_groups else [],
        "ingredient_rows":      ingredient_rows,
        "protein_quality_rows": protein_quality_rows,
        "gl_rows":              gl_rows,
        "items_str":            items_str,
        "error":                error,
        **search_ctx,
        "saved_lists":          saved_lists,
        "source_filters":       _SEARCH_SOURCE_FILTERS,
        "source_labels":        _SEARCH_SOURCE_LABELS,
        "max_items":            _MAX_COMPARE_ITEMS,
        "return_to":            return_to,
        "return_label":         _compare_return_label(return_to) if return_to else "",
        "return_qs":            _with_return("", return_to),
        "fill_target":          fill_target,
        "basis":                basis,
        "compare_bases":        _COMPARE_BASES,
        "any_recipe":           any(e["kind"] == "recipe" for e in entries),
        "amounts":              {f"{kind}:{id_}": {"value": v, "unit": u} for (kind, id_), (v, u) in amounts.items()},
        "default_grams":        _COMPARE_DEFAULT_GRAMS,
        "default_servings":     _COMPARE_DEFAULT_SERVINGS,
    })


@app.get("/compare/export.csv")
def compare_export_csv(items: str = ""):
    item_list = _parse_compare_items(items)
    entries = (_load_compare_entries(item_list, _compare_basis(), _parse_compare_amounts(items))
               if item_list else [])
    compare_groups = _build_compare_groups(entries) if len(entries) >= 2 else []
    csv_text = _csv_export.compare_to_csv(entries, compare_groups)
    filename = f"numa_compare_{datetime.date.today().isoformat()}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/compare/add", response_class=RedirectResponse)
def compare_add(
    kind:    str = Form(...),
    item_id: int = Form(...),
    items:   str = Form(""),    return_to: str = Form(""),
):
    kind = "recipe" if kind == "recipe" else "food"
    item_list = _parse_compare_items(items)
    amounts = _parse_compare_amounts(items)
    if len(item_list) >= _MAX_COMPARE_ITEMS:
        return RedirectResponse(
            _with_return(f"/compare?items={_compare_items_str(item_list, amounts)}"
                         f"&error=Maximum+{_MAX_COMPARE_ITEMS}+items+allowed", return_to),
            status_code=303,
        )
    if (kind, item_id) not in item_list:
        item_list.append((kind, item_id))
    return RedirectResponse(_with_return(f"/compare?items={_compare_items_str(item_list, amounts)}", return_to), status_code=303)


@app.post("/compare/add-multiple", response_class=RedirectResponse)
async def compare_add_multiple(request: Request, items: str = Form(""), return_to: str = Form(""),
                               then_search: str = Form("")):
    """Bulk-add checked foods/recipes to the comparison — used both by
    Compare's own "add via search" panel and by the compare checkboxes on
    Foods search, Food Cache, My Pantry, and the Recipes list (which post
    straight here to jump into a comparison without first landing on this
    page). `then_search` is the query string of Compare's search form when
    a new search was started with results still ticked: those are added
    first, then that search runs — so a comparison can be gathered across
    several searches without losing a tick."""
    form = await request.form()
    fdc_ids = form.getlist("fdc_id")
    recipe_ids = form.getlist("recipe_id")
    # An Open Food Facts food can only be fetched by its barcode, which a
    # bare comparison item code can't carry — so an uncached one is cached
    # now, from the off_code_<id> field its search row posts alongside.
    for id_str in fdc_ids:
        off_code = form.get(f"off_code_{id_str}", "")
        if off_code and id_str.lstrip("-").isdigit():
            try:
                _get_or_cache_source_food(int(id_str), off_code)
            except Exception:
                pass
    item_list = _parse_compare_items(items)
    amounts = _parse_compare_amounts(items)
    added = skipped = 0
    for kind, id_strs in (("food", fdc_ids), ("recipe", recipe_ids)):
        for id_str in id_strs:
            try:
                id_ = int(id_str)
            except (ValueError, TypeError):
                continue
            if (kind, id_) in item_list:
                continue
            if len(item_list) >= _MAX_COMPARE_ITEMS:
                skipped += 1
                continue
            item_list.append((kind, id_))
            added += 1
    url = f"/compare?items={_compare_items_str(item_list, amounts)}"
    search_params = [(k, v) for k, v in parse_qsl(then_search)
                     if k in ("search", "source", "limit")]
    if search_params:
        url += "&" + urlencode(search_params)
    if skipped:
        url += f"&error=Added+{added}%2C+skipped+{skipped}+%E2%80%94+maximum+{_MAX_COMPARE_ITEMS}+items"
    elif not fdc_ids and not recipe_ids and not search_params:
        url += "&error=Nothing+was+ticked+for+comparison+%E2%80%94+tick+the+boxes+in+the+Compare+column+first"
    return RedirectResponse(_with_return(url, return_to), status_code=303)


@app.post("/compare/remove", response_class=RedirectResponse)
def compare_remove(
    remove_kind: str = Form(...),
    remove_id:   int = Form(...),
    items:       str = Form(""),    return_to: str = Form(""),
):
    remove_kind = "recipe" if remove_kind == "recipe" else "food"
    item_list = [it for it in _parse_compare_items(items) if it != (remove_kind, remove_id)]
    amounts = _parse_compare_amounts(items)
    return RedirectResponse(_with_return(f"/compare?items={_compare_items_str(item_list, amounts)}", return_to), status_code=303)


@app.post("/compare/amounts", response_class=RedirectResponse)
async def compare_set_amounts(request: Request, items: str = Form(""), return_to: str = Form("")):
    """Set the amount of each compared item — grams or portions of a food
    (its unit_food_<id> choice: "g" or "p<n>"); servings or
    grams of a recipe (its unit_recipe_<id> choice) — from its
    amount_<kind>_<id> field, and switch the comparison to the "The amount
    I set for each item" basis. A blank or unreadable amount falls back to
    the default (100 g / 1 serving)."""
    form = await request.form()
    item_list = _parse_compare_items(items)
    amounts = {}
    for kind, id_ in item_list:
        raw = (form.get(f"amount_{kind}_{id_}") or "").strip()
        try:
            value = float(raw.replace(",", ".")) if raw else 0.0
        except ValueError:
            value = 0.0
        if value > 0:
            chosen = form.get(f"unit_{kind}_{id_}") or ""
            if kind == "food":
                unit = chosen if re.fullmatch(r"p\d+", chosen) else "g"
            else:
                unit = "g" if chosen == "g" else "srv"
            amounts[(kind, id_)] = (value, unit)
    url = f"/compare?items={_compare_items_str(item_list, amounts)}&basis=amounts"
    return RedirectResponse(_with_return(url, return_to) + "#comparison", status_code=303)


@app.post("/compare/cache-food", response_class=RedirectResponse)
def compare_cache_food(
    fdc_id: int = Form(...),
    items:  str = Form(""),    return_to: str = Form(""),
):
    try:
        _get_or_cache_source_food(fdc_id)
    except Exception:
        pass
    return RedirectResponse(_with_return(f"/compare?items={items}", return_to), status_code=303)


@app.post("/compare/save", response_class=RedirectResponse)
def compare_save(
    name:  str = Form(""),
    items: str = Form(""),    return_to: str = Form(""),
):
    item_list = _parse_compare_items(items)
    amounts = _parse_compare_amounts(items)
    if len(item_list) >= 2:
        with _db.get_db() as conn:
            _db.saved_mixed_comparison_save(
                conn, name.strip() or "Untitled",
                [{"kind": kind, "id": id_,
                  **({"amount": amounts[(kind, id_)][0], "unit": amounts[(kind, id_)][1]}
                     if (kind, id_) in amounts else {})}
                 for kind, id_ in item_list],
            )
    return RedirectResponse(_with_return(f"/compare?items={_compare_items_str(item_list, amounts)}", return_to), status_code=303)


@app.get("/compare/load/{cmp_id}", response_class=RedirectResponse)
def compare_load(cmp_id: int, return_to: str = ""):
    with _db.get_db() as conn:
        row = _db.saved_mixed_comparison_get(conn, cmp_id)
    if not row:
        return RedirectResponse(_with_return("/compare", return_to), status_code=303)
    stored_items = json.loads(row["items"])
    items_str = ",".join(f"{'r' if it['kind'] == 'recipe' else 'f'}{it['id']}"
                         + (_compare_amount_token(it["kind"], (it["amount"], it.get("unit", "srv")))
                            if it.get("amount") else "")
                         for it in stored_items)
    return RedirectResponse(_with_return(f"/compare?items={items_str}", return_to), status_code=303)


@app.post("/compare/saved/rename", response_class=RedirectResponse)
def compare_saved_rename(
    cmp_id: int = Form(...),
    name:   str = Form(""),
    items:  str = Form(""),    return_to: str = Form(""),
):
    new_name = name.strip() or "Untitled"
    with _db.get_db() as conn:
        _db.saved_mixed_comparison_rename(conn, cmp_id, new_name)
    url = f"/compare?items={items}" if items else "/compare"
    return RedirectResponse(_with_return(url, return_to), status_code=303)


@app.post("/compare/saved/delete", response_class=RedirectResponse)
def compare_saved_delete(
    cmp_id: int = Form(...),
    items:  str = Form(""),    return_to: str = Form(""),
):
    with _db.get_db() as conn:
        _db.saved_mixed_comparison_delete(conn, cmp_id)
    items_str = items.strip()
    url = f"/compare?items={items_str}" if items_str else "/compare"
    return RedirectResponse(_with_return(url, return_to), status_code=303)


def _recipe_detail_context(recipe_id: int, servings: float | None,
                            ignore_complements: list[str], unignore: list[str],
                            comp_sort: str | None = None, diaas_sort: str | None = None,
                            rank: str | None = None, top_n: str | None = None,
                            anchor_name: list[str] | None = None,
                            anchor_grams: list[str] | None = None,
                            uncap: list[str] | None = None) -> dict | None:
    top_n = _resolve_contributor_top_n(top_n, "recipe")
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            return None
        _db.recipe_touch(conn, recipe_id)
        ingredients = [dict(i) for i in _db.recipe_get_ingredients(conn, recipe_id)]
        for _ing in ingredients:
            if not _ing["ref_recipe_id"] and _ing["amount"]:
                _ing["volume_display"] = _ingredient_volume_display(conn, _ing)
            if not _ing["ref_recipe_id"]:
                _ing["amount_display"] = _ingredient_amount_display(conn, _ing)
                _ing["typed_note"] = _typed_amount_note(_ing["amount_display"])
        _attach_ref_serving_sizes(conn, ingredients)
        _mark_generic_density(conn, ingredients)
        _mark_water(conn, ingredients)
        referencing_recipes = _db.recipe_referencing_subrecipe(conn, recipe_id)
        delete_warning = _recipe_delete_warning(
            recipe["name"], _db.recipe_meal_use(conn, recipe_id).get(recipe_id),
            [r["name"] for r in referencing_recipes], archive_here=True)
        per_serving = _recipe_nutrients_per_serving(recipe_id, conn)
        recipe_servings = float(recipe["servings"] or 1)
        cooked_water = cooked_water_info(recipe_id, conn) if _track_water() else None
        # Drink foods whose water counts as food here, since the recipe isn't
        # a drink — named in a note by the drink checkbox (manual #water).
        drink_water = drink_ingredient_water(recipe_id, conn) if _track_water() else []
        if servings is None:
            servings = 1.0

        diaas_ingredients = _flatten_recipe_diaas_ingredients(recipe_id, conn, servings)
        # Every leaf food, sub-recipes opened up — diaas_ingredients keeps a
        # sub-recipe atomic, which would hide its foods' calorie problems.
        calorie_leaves = expand_recipe_ingredients(recipe_id, conn,
                                                   portion_factor=servings / recipe_servings)

        diaas_result = None
        if diaas_ingredients:
            try:
                diaas_result = _diaas.meal_level_diaas(diaas_ingredients, conn)
            except Exception:
                pass

        # Complement suggestions are sized against the recipe's own full total
        # (see comment below), so they need the ingredient list at that same
        # whole-recipe basis — not diaas_ingredients above, which is scaled to
        # the "servings to analyze" widget instead.
        full_diaas_ingredients = _flatten_recipe_diaas_ingredients(recipe_id, conn, recipe_servings)

    scaled = {k: v * servings for k, v in per_serving.items()}
    # Complement suggestions are always sized against the recipe's own full total,
    # independent of the "servings to analyze" widget above — the only way to act
    # on a suggestion is to add an ingredient to the whole recipe batch.
    recipe_total_nutrients = {k: v * recipe_servings for k, v in per_serving.items()}
    rda = _load_rda()
    optimal = _load_optimal()
    max_limits = _load_max_limits()
    diaas_display = _build_diaas_display(diaas_result)

    # Dried beans + a slow cooker in this recipe's own instructions: the FDA
    # warns slow cookers don't destroy kidney-bean lectin (manual #antinutrients).
    slow_cooker_beans = _usda.slow_cooker_bean_risk(
        [lf["food_name"] for lf in calorie_leaves], recipe["instructions"])

    ingredient_antinutrients = []
    for ing in ingredients:
        flags = _usda.get_antinutrient_flags(ing["food_name"])
        if flags:
            ingredient_antinutrients.append({
                "food_name": ing["food_name"], "flags": flags,
                "fdc_id": None if ing.get("ref_recipe_id") else ing.get("fdc_id"),
                "recipe_id": ing.get("ref_recipe_id")})

    # Oxalate: build items list from direct-food ingredients (skip sub-recipes)
    ox_items = [
        {"fdc_id": ing["fdc_id"], "food_name": ing["food_name"],
         "amount_g": float(ing["amount"]) * servings}
        for ing in ingredients if ing.get("fdc_id") and not ing.get("ref_recipe_id")
    ]
    oxalate = _oxalate_for_items(ox_items)

    contributor_options = _contributor_rank_options(scaled)
    rank = _resolve_contributor_rank(rank, contributor_options, "recipe")
    with _db.get_db() as conn:
        # GL belongs to foods, so rank by it over every leaf food (sub-recipes
        # opened up); diaas_ingredients keeps a sub-recipe whole.
        contributor_result = _build_contributors(calorie_leaves if rank == _GL_RANK_KEY else diaas_ingredients,
                                                 rank, top_n, conn, gl_scope={"recipe_id": recipe_id},
                                                 leaves=calorie_leaves)

    return {
        "recipe":                   dict(recipe),
        "calorie_warnings":         _calorie_warnings(calorie_leaves),
        "ingredients":              ingredients,
        "servings":                 servings,
        "contributor_options":      contributor_options,
        "contributor_rank":         rank,
        "contributor_unit":         _contributor_unit(rank),
        "contributor_gl":           contributor_result if contributor_result.get("is_gl") else None,
        "contributor_missing":      contributor_result["missing"],
        "contributors":             contributor_result["items"],
        "contributor_total":        contributor_result["total"],
        "contributor_count":        contributor_result["count"],
        "contributor_top_n":        contributor_result["top_n"],
        "contributor_top_n_options": contributor_result["top_n_options"],
        "contributor_is_dcp":       contributor_result["is_dcp"],
        "nutrient_sections":        _nutrient_sections(scaled, rda, optimal=optimal, max_limits=max_limits,
                                                       dcp_g=diaas_display["dcp_g"] if diaas_display else None,
                                                       dcp_missing=diaas_display["missing"] if diaas_display else None) if scaled else [],
        "diaas":                    diaas_display,
        "dcp_missing_names":        diaas_display["missing"] if diaas_display else [],
        "protein_adequacy":         _protein_adequacy(scaled, diaas_display["dcp_g"] if diaas_display else None, rda),
        "complements":              _complement_suggestions(recipe_total_nutrients, _diaas.pooled_tid(diaas_result) if diaas_result else None, context="recipe", exclude_recipe_id=recipe_id, ingredients=full_diaas_ingredients, exclude_names=_effective_ignored(ignore_complements, unignore), comp_sort=comp_sort, diaas_sort=diaas_sort, anchor_overrides=_parse_anchor_overrides(anchor_name or [], anchor_grams or []), uncap_names=set(uncap or [])),
        "ignored_complements":      sorted(_effective_ignored(ignore_complements, unignore)),
        "gl":                       _recipe_gl_web(recipe_id, servings),
        "has_profile":              rda is not None,
        "has_optimal":        bool(optimal),
        "has_ul":             bool(max_limits),
        "ingredient_antinutrients": ingredient_antinutrients,
        "slow_cooker_beans":        slow_cooker_beans,
        "oxalate":                  oxalate,
        "referencing_recipes":      referencing_recipes,
        "delete_warning":           delete_warning,
        "cooked_water":             cooked_water,
        "drink_water":              drink_water,
    }


@app.get("/recipe/{recipe_id}", response_class=HTMLResponse)
def recipe_detail(request: Request, recipe_id: int, servings: float | None = None,
                         ignore_complements: list[str] = Query(default=[]),
                         unignore: list[str] = Query(default=[]),
                         comp_sort: str | None = None, diaas_sort: str | None = None,
                         anchor_name: list[str] = Query(default=[]),
                         anchor_grams: list[str] = Query(default=[]),
                         uncap: list[str] = Query(default=[]),
                         rank: str | None = None, top_n: str | None = None,
                         archived: int = 0, restored: int = 0, still_used: int = 0,
                         cooked_water_error: str = ""):
    comp_sort = _resolve_sort(comp_sort, "sort_complements", "dcp", _COMP_SORT_MODES)
    diaas_sort = _resolve_sort(diaas_sort, "sort_diaas_improvers", "effect", _DIAAS_SORT_MODES)
    ctx = _recipe_detail_context(recipe_id, servings, ignore_complements, unignore,
                                  comp_sort=comp_sort, diaas_sort=diaas_sort, rank=rank, top_n=top_n,
                                  anchor_name=anchor_name, anchor_grams=anchor_grams, uncap=uncap)
    if ctx is None:
        return RedirectResponse("/recipes", status_code=303)
    with _db.get_db() as conn:
        ctx["translations"] = _db.recipe_translation_list(conn, recipe_id)
        ctx["uses"] = _use_counts(_db.item_uses(conn, recipe_id=recipe_id))
        # In My Pantry with no serving weight: the box asks for one.
        ctx["pantry_no_weight"] = (bool(ctx["recipe"]["on_hand"])
                                   and recipe_serving_grams(recipe_id, conn) is None)
    # Notice after the page's own Archive/Restore button (recipe_archive's flags).
    ctx.update(just_archived=bool(archived), just_restored=bool(restored),
               still_used=bool(still_used), cooked_water_error=cooked_water_error)
    ctx["serving_weight_uses"] = _serving_weight_notice(recipe_id)
    return templates.TemplateResponse(request, "recipe_detail.html", ctx)


@app.get("/recipe/{recipe_id}/export.csv")
def recipe_export_csv(recipe_id: int):
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            raise HTTPException(status_code=404, detail="Recipe not found")
        recipes_text, foods_text = _recipe_csv.render_recipe_export(conn, [recipe_id])

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("recipes.csv", recipes_text)
        zf.writestr("foods.csv", foods_text)
    safe_name = re.sub(r"[^\w\s-]", "", recipe["name"]).strip()
    safe_name = re.sub(r"\s+", "_", safe_name)[:60] or "recipe"
    filename = f"{safe_name}_{datetime.date.today().isoformat()}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _recipe_available_sections(ctx: dict) -> list[str]:
    available = []
    if ctx.get("recipe", {}).get("introduction"):
        available.append("introduction")
    if ctx.get("ingredients"):
        available.append("ingredients")
    if ctx.get("recipe", {}).get("instructions"):
        available.append("procedure")
    if ctx.get("nutrient_sections"):
        available.append("nutrient_table")
    if ctx.get("diaas"):
        available.append("protein_summary")
        available.append("protein_quality")
    gl = ctx.get("gl")
    if _track_gl() and gl and gl.get("total") is not None:
        available.append("glycemic_load")
    if ctx.get("oxalate") or ctx.get("ingredient_antinutrients") or ctx.get("slow_cooker_beans"):
        available.append("antinutrients")
    complements = ctx.get("complements")
    if complements and not complements.get("no_data"):
        available.append("complements")
    if ctx.get("recipe", {}).get("notes"):
        available.append("notes")
    return available


@app.get("/recipe/{recipe_id}/print", response_class=HTMLResponse)
def recipe_print(
    request: Request,
    recipe_id: int,
    servings: float | None = None,
    sections: list[str] = Query(default=[]),
    sections_submitted: bool = Query(default=False),
    layout: str = Query(default=""),
    paper: str = Query(default=""),
    layout_submitted: bool = Query(default=False),
    export: str = Query(default=""),
    output_dir: str = Query(default=""),
):
    ctx = _recipe_detail_context(recipe_id, servings, [], [])
    if ctx is None:
        return RedirectResponse("/recipes", status_code=303)

    available = _recipe_available_sections(ctx)
    prefs = _load_prefs_file()
    enabled = _print_sections.resolve_sections("recipe", available, sections, sections_submitted, prefs)
    layout_ctx = _print_sections.resolve_layout_context(layout, paper, layout_submitted, prefs)
    save_update = layout_ctx.pop("_save_update")
    if sections_submitted or save_update:
        _save_prefs_file({**_print_sections.save_sections("recipe", enabled, prefs), **save_update})

    print_ctx = {
        "exporting":          export in ("html", "md"),
        "export_formats":     True,
        "title":              ctx["recipe"]["name"],
        "subtitle":           f"#{recipe_id} / {ctx['servings']} serving{'s' if ctx['servings'] != 1 else ''} analyzed"
                              f"{' · ' + str(ctx['recipe']['servings']) + ' servings per recipe' if ctx['recipe'].get('servings') else ''}"
                              f"{' (1 serving = ' + ctx['recipe']['serving_size'] + ')' if ctx['recipe'].get('serving_size') else ''}",
        "back_url":           f"/recipe/{recipe_id}",
        "back_label":         "Back to recipe",
        "fixed_params":       {"servings": ctx["servings"]},
        "section_labels":     _print_sections.PRINT_SECTION_LABELS,
        "available_sections": available,
        "enabled":            enabled,
        "portion_label":      f"{ctx['servings']} serving{'s' if ctx['servings'] != 1 else ''}",
        "oxalate_agg":        ctx["oxalate"],
        "protein_servings_note": _protein_servings_note(ctx["servings"], ctx["recipe"].get("servings")),
        **layout_ctx,
        **{k: v for k, v in ctx.items() if k != "oxalate"},
    }
    page = templates.TemplateResponse(request, "print.html", print_ctx)
    if export not in ("html", "md"):
        return page
    return _export_printout(request, print_ctx, page, ctx["recipe"]["name"], export, output_dir)


def _protein_servings_note(servings: float, recipe_servings) -> str:
    """The recipe printout's Protein Summary line saying how many servings
    its figures describe, and how many the recipe makes when that's set:
    "For 1 serving (recipe makes 7)". Its presence also drops the daily
    target line there (print.html), which a recipe has no use for."""
    note = f"For {float(servings):g} serving{'s' if float(servings) != 1 else ''}"
    if recipe_servings:
        note += f" (recipe makes {float(recipe_servings):g})"
    return note


def _configured_recipe_output_dir() -> Path | None:
    """The folder the user chose for recipe exports (Settings → 17, or asked
    for on the print page at the first export), or None if none is set yet."""
    raw = (_load_prefs_file().get("recipe_output_dir") or "").strip()
    return Path(raw) if raw else None


def _recipe_output_dir() -> Path | None:
    """Where a recipe printout's Export as HTML / Markdown saves its file.
    None means the user hasn't chosen a folder: the print page asks for one
    instead of exporting (_export_printout())."""
    return _configured_recipe_output_dir()


def _set_recipe_output_dir(raw: str) -> str:
    """Check and save the recipe export folder; returns an error message to
    show (nothing saved), or "" once saved. The folder is created if it isn't
    there yet; a relative path is refused, since it would depend on where NuMa
    happened to be started from."""
    raw = raw.strip().strip('"').strip("'")
    if not raw:
        return "Enter the folder to save exported recipes in."
    path = Path(raw).expanduser()
    if not path.is_absolute():
        return f"Give the folder's full path, starting from the top (for example {Path.home() / 'Documents' / 'NuMa recipes'})."
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return f"NuMa can't use {path} as a folder: {e.strerror or e}."
    _save_prefs_file({"recipe_output_dir": str(path)})
    return ""


def _export_printout(request: Request, print_ctx: dict, page, name: str, fmt: str, output_dir: str):
    """A recipe printout's Export: save it and show the printout again saying
    where it went, or, with no export folder set yet, show the printout
    asking for one (output_dir, sent back with the same export, sets it,
    and the notice then tells the user the setting was saved)."""
    error = _set_recipe_output_dir(output_dir) if output_dir.strip() else ""
    print_ctx["exporting"] = False
    if error or _recipe_output_dir() is None:
        print_ctx.update(ask_output_dir=fmt, output_dir_error=error, output_dir_value=output_dir,
                         output_dir_example=str(Path.home() / "Documents" / "NuMa recipes"))
    else:
        print_ctx["export_saved"] = str(_printout_save(page.body.decode("utf-8"), name, fmt))
        # A folder just given here was saved as the setting: say so.
        print_ctx["output_dir_saved"] = bool(output_dir.strip())
    return templates.TemplateResponse(request, "print.html", print_ctx)


def _printout_save(html: str, name: str, fmt: str) -> Path:
    """Save a printout page (its controls left out) to _recipe_output_dir()
    (the caller has made sure one is set):
    the HTML itself, or the same content as Markdown. A file of the same
    name is replaced, so re-exporting a recipe updates its file."""
    from numa_app.services.html_to_markdown import html_to_markdown
    safe_name = re.sub(r"[^\w\s-]", "", name).strip()
    safe_name = re.sub(r"\s+", "_", safe_name)[:60] or "recipe"
    content = html_to_markdown(html) if fmt == "md" else html
    folder = _recipe_output_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{safe_name}.{fmt}"
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Recipe translation workflow (manual AI paste) — see
# numa_app/services/recipe_translate.py for the prompt-building and
# response-parsing logic. numa never calls a translation API itself: the user
# pastes the generated prompt into their own AI chat tool, translates it, and
# pastes the reply back for review before it's optionally saved.
# ---------------------------------------------------------------------------

def _recipe_ingredients_with_volume(conn, recipe_id: int) -> list[dict]:
    ingredients = [dict(i) for i in _db.recipe_get_ingredients(conn, recipe_id)]
    for ing in ingredients:
        if not ing["ref_recipe_id"] and ing["amount"]:
            ing["volume_display"] = _ingredient_volume_display(conn, ing)
    _attach_ref_serving_sizes(conn, ingredients)
    return ingredients


def _ingredient_volume_display(conn, ing: dict) -> str | None:
    """Scale from the food's own portion data (a known fact, possibly just
    user-edited) rather than a generic density-based guess, which is
    frequently wrong and can even contradict a portion the user just set.
    When the food has no portion data, prompts the user to add it instead of
    guessing. Returns None only when there's no linked food to even point at
    (a freeform-typed ingredient with no fdc_id)."""
    fdc_id = ing.get("fdc_id")
    if not fdc_id:
        return None
    cached = _db.get_cached_food(conn, fdc_id)
    portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
    return portion_amount_note(ing["amount"], portions, fdc_id)


def _attach_ref_serving_sizes(conn, ingredients: list[dict]) -> None:
    """For each ingredient that's a nested sub-recipe (ref_recipe_id set),
    attach that sub-recipe's own serving_size (e.g. "1 muffin") as
    ref_serving_size, so ingredient-list displays showing "N srv" can show
    what a serving of that sub-recipe actually is, right alongside it.

    Also attaches ref_grams — what those N servings weigh — so the same
    displays can say how much food "N srv" is. It stays None when the
    sub-recipe's serving weight can't be worked out (see
    recipe_serving_grams)."""
    ref_ids = {ing["ref_recipe_id"] for ing in ingredients if ing.get("ref_recipe_id")}
    sizes = {}
    serving_grams: dict[int, float | None] = {}
    for rid in ref_ids:
        sub = _db.recipe_get(conn, rid)
        if sub:
            sizes[rid] = sub["serving_size"]
            serving_grams[rid] = recipe_serving_grams(rid, conn)
    for ing in ingredients:
        if ing.get("ref_recipe_id"):
            ing["ref_serving_size"] = sizes.get(ing["ref_recipe_id"])
            per_serving_g = serving_grams.get(ing["ref_recipe_id"])
            ing["ref_grams"] = per_serving_g * float(ing["amount"]) if per_serving_g and ing["amount"] else None


def _ingredient_amount_display(conn, ing: dict) -> str:
    """The amount for this ingredient exactly as the user typed it ("1/2 t",
    "3 T", "90 g"), for pages that present a recipe to read or cook from.

    Those pages used to show the gram weight numa derived from that entry,
    which is nonsense for something measured in spoons — "3 g of vanilla
    extract" is not a thing anyone does. The gram weight is still what every
    calculation uses; it just isn't what gets printed.

    "p1" (shorthand for "this food's first saved portion") is the one entry
    that means nothing to a reader, so it resolves back to that portion's own
    description ("1 large egg"), or to grams if the portion is gone.
    """
    label = _ing_amount_display(ing["unit"], ing["amount"], ing["food_name"])
    if not re.fullmatch(r"(?:[\d.]+\s*(?:x|×)?\s*)?p\d+", label.strip(), re.IGNORECASE):
        return label
    cached = _db.get_cached_food(conn, ing["fdc_id"]) if ing.get("fdc_id") else None
    portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
    parsed = _parse_portion_input(label, portions, ing["food_name"])
    if parsed and parsed[1]:
        return parsed[1]
    return f"{float(ing['amount'] or 0):g} g"


_GRAMS_FRAGMENT_RE = re.compile(r"\(?\s*\d[\d.,/]*\s*(?:g|gr|grams?)\b\.?\s*\)?", re.IGNORECASE)


def _typed_amount_note(label: str | None) -> str | None:
    """What the user typed for an ingredient, minus any gram figure in it,
    for the recipe page's "<grams> g (<this>)" amount column: "14.7 gr (2 T)"
    -> "2 T", "1/3 c" -> "1/3 c". None when the entry was only grams ("33 g"),
    so the caller falls back to the portion-derived hint, which then adds
    something the gram figure doesn't."""
    if not label:
        return None
    rest = _GRAMS_FRAGMENT_RE.sub(" ", label)
    rest = re.sub(r"\(\s*\)", " ", rest)
    rest = " ".join(rest.split()).strip(" ,;()")
    return rest or None


def _mark_generic_density(conn, ingredients: list[dict]) -> None:
    """Set ing["generic_density"] ("typed" / "bracketed" / None) on each food
    ingredient whose grams came from the generic density table, for the
    "≈ generic" mark and footnote (_generic_density.html) — see
    portions.generic_density_kind()."""
    for ing in ingredients:
        if ing.get("ref_recipe_id") or not ing.get("fdc_id"):
            continue
        cached = _db.get_cached_food(conn, ing["fdc_id"])
        if cached is None:
            continue
        portions = json.loads(cached["portions_json"] or "[]") or []
        ing["generic_density"] = _generic_density_kind(ing.get("unit"), portions, cached["name"])


def _mark_water(conn, rows: list[dict]) -> None:
    """For _water_mark.html, on each row of a recipe's ingredients or a
    meal's items: row["water_pct"] (water per 100 g, or None), row["water_amount_g"]
    (grams of water in the row's amount, or None) and, for a food,
    row["wet_dry"] (water.wet_dry_conflict() for the food's own name and the
    name typed for it, or None). A row's "amount" is grams for a food and
    servings for a recipe, on every list this is called for. A recipe row
    gives the water as counted — after cooking, when set. Skipped while
    water tracking is off."""
    if not _track_water():
        return
    per_serving: dict[int, float | None] = {}
    for row in rows:
        amount = row.get("amount")
        try:
            amount = float(amount) if amount is not None else None
        except (TypeError, ValueError):
            amount = None
        # A recipe ingredient's recipe_id is its parent recipe, so only
        # ref_recipe_id marks a sub-recipe; a meal's recipe items have no fdc_id.
        sub_id = row.get("ref_recipe_id") or (row.get("recipe_id") if row.get("item_type") == "recipe" else None)
        if sub_id:
            recipe = _db.recipe_get(conn, sub_id)
            if recipe is None:
                continue
            row["water_pct"] = recipe_water_per_100g(sub_id, conn)
            if sub_id not in per_serving:
                water = recipe_total_nutrients(sub_id, conn).get(_water.WATER_KEY)
                per_serving[sub_id] = water / float(recipe["servings"] or 1) if water is not None else None
            if per_serving[sub_id] is not None and amount is not None:
                row["water_amount_g"] = per_serving[sub_id] * amount
            continue
        if not row.get("fdc_id"):
            continue
        cached = _db.get_cached_food(conn, row["fdc_id"])
        if cached is None:
            continue
        nutrients = json.loads(cached["nutrients_json"] or "{}") or {}
        water = nutrients.get(_water.WATER_KEY)
        row["water_pct"] = float(water) if water is not None else None
        if water is not None and amount is not None and not _supplements.is_supplement(cached):
            row["water_amount_g"] = float(water) * amount / 100.0
        row["wet_dry"] = _water.wet_dry_conflict([row.get("food_name") or "", cached["name"]], nutrients)


def _attach_ingredient_portions(conn, ingredients: list[dict]) -> None:
    """Attach each food ingredient's cached USDA portions (p1, p2, …) so the
    inline amount-edit popup can show them the same way the Add Ingredient
    search results do — without this, editing an amount gives no hint of
    what "p1" etc. actually mean for that specific food."""
    for ing in ingredients:
        if ing.get("ref_recipe_id") or not ing.get("fdc_id"):
            continue
        cached = _db.get_cached_food(conn, ing["fdc_id"])
        ing["portions"] = (json.loads(cached["portions_json"] or "[]") or []) if cached else []


def _original_recipe_fields(recipe: dict, target_language: str) -> dict:
    return {
        "name":         recipe.get("name") or "",
        "description":  recipe.get("description") or "",
        "introduction": recipe.get("introduction") or "",
        "instructions": recipe.get("instructions") or "",
        "notes":        recipe.get("notes") or "",
        "disclaimer":   _recipe_translate.DISCLAIMER_TEMPLATE.format(language=target_language),
    }


def _render_translated_recipe(ctx: dict, translated: dict) -> dict:
    """Overlay translated display strings onto a copy of a recipe detail ctx.
    Never touches amounts, servings, or any nutrient data."""
    new_ctx = dict(ctx)

    recipe = dict(ctx["recipe"])
    for key in ("name", "description", "introduction", "instructions", "notes"):
        if translated.get(key):
            recipe[key] = translated[key]
    new_ctx["recipe"] = recipe

    translated_ingredients = translated.get("ingredients") or []
    new_ingredients = []
    for ing, tr in zip(ctx["ingredients"], translated_ingredients):
        new_ing = dict(ing)
        if tr.get("food_name"):
            new_ing["food_name"] = tr["food_name"]
        if tr.get("notes"):
            new_ing["notes"] = tr["notes"]
        orig_vol = ing.get("volume_display")
        trans_vol = tr.get("volume_display")
        if trans_vol and orig_vol:
            new_ing["volume_display"] = f"{trans_vol} ({orig_vol})"
        elif trans_vol:
            new_ing["volume_display"] = trans_vol
        new_ingredients.append(new_ing)
    new_ctx["ingredients"] = new_ingredients

    new_ctx["disclaimer"] = translated.get("disclaimer")
    new_ctx["translated"] = True
    return new_ctx


@app.get("/recipe/{recipe_id}/translate", response_class=HTMLResponse)
def recipe_translate_get(request: Request, recipe_id: int, language: str = ""):
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            return RedirectResponse("/recipes", status_code=303)
        ingredients = _recipe_ingredients_with_volume(conn, recipe_id)
        translations = _db.recipe_translation_list(conn, recipe_id)

    language = language.strip()
    prompt = ""
    if language:
        original = _original_recipe_fields(dict(recipe), language)
        prompt = _recipe_translate.build_translate_prompt(original, ingredients, language)

    return templates.TemplateResponse(request, "recipe_translate.html", {
        "recipe":       dict(recipe),
        "language":     language,
        "prompt":       prompt,
        "translations": translations,
    })


@app.get("/recipe/{recipe_id}/translate/import", response_class=HTMLResponse)
def recipe_translate_import_get(request: Request, recipe_id: int, language: str = ""):
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            return RedirectResponse("/recipes", status_code=303)
    return templates.TemplateResponse(request, "recipe_translate_import.html", {
        "recipe_id":     recipe_id,
        "language":      language,
        "response_text": "",
        "preview":       None,
    })


@app.post("/recipe/{recipe_id}/translate/import", response_class=HTMLResponse)
def recipe_translate_import_post(
    request: Request,
    recipe_id: int,
    response_text: str = Form(...),
    language: str = Form(...),
    action: str = Form("preview"),
):
    ctx = _recipe_detail_context(recipe_id, None, [], [])
    if ctx is None:
        return RedirectResponse("/recipes", status_code=303)

    original = _original_recipe_fields(ctx["recipe"], language)
    parsed = _recipe_translate.parse_translation_response(response_text)
    clean, warnings, hard_fail = _recipe_translate.validate_translation(
        original, ctx["ingredients"], parsed
    )

    if hard_fail:
        return templates.TemplateResponse(request, "recipe_translate_import.html", {
            "recipe_id":     recipe_id,
            "language":      language,
            "response_text": response_text,
            "preview":       None,
            "hard_fail":     True,
            "warnings":      warnings,
        })

    if action == "save":
        with _db.get_db() as conn:
            translation_id = _db.recipe_translation_create(conn, recipe_id, language, clean)
        return RedirectResponse(
            f"/recipe/{recipe_id}/translation/{translation_id}/print", status_code=303
        )

    preview_ctx = _render_translated_recipe(ctx, clean)
    return templates.TemplateResponse(request, "recipe_translate_import.html", {
        "recipe_id":     recipe_id,
        "language":      language,
        "response_text": response_text,
        "preview":       preview_ctx,
        "hard_fail":     False,
        "warnings":      warnings,
    })


@app.get("/recipe/{recipe_id}/translation/{translation_id}/print", response_class=HTMLResponse)
def recipe_translation_print(
    request: Request,
    recipe_id: int,
    translation_id: int,
    sections: list[str] = Query(default=[]),
    sections_submitted: bool = Query(default=False),
    layout: str = Query(default=""),
    paper: str = Query(default=""),
    layout_submitted: bool = Query(default=False),
    export: str = Query(default=""),
    output_dir: str = Query(default=""),
):
    ctx = _recipe_detail_context(recipe_id, None, [], [])
    if ctx is None:
        return RedirectResponse("/recipes", status_code=303)

    with _db.get_db() as conn:
        row = _db.recipe_translation_get(conn, translation_id)
    if not row or row["recipe_id"] != recipe_id:
        return RedirectResponse(f"/recipe/{recipe_id}", status_code=303)

    translated = json.loads(row["data_json"])
    ctx = _render_translated_recipe(ctx, translated)

    available = _recipe_available_sections(ctx)
    prefs = _load_prefs_file()
    enabled = _print_sections.resolve_sections("recipe", available, sections, sections_submitted, prefs)
    layout_ctx = _print_sections.resolve_layout_context(layout, paper, layout_submitted, prefs)
    save_update = layout_ctx.pop("_save_update")
    if sections_submitted or save_update:
        _save_prefs_file({**_print_sections.save_sections("recipe", enabled, prefs), **save_update})

    print_ctx = {
        "exporting":          export in ("html", "md"),
        "export_formats":     True,
        "title":              ctx["recipe"]["name"],
        "subtitle":           f"{row['language']} translation",
        "back_url":           f"/recipe/{recipe_id}",
        "back_label":         "Back to recipe",
        "fixed_params":       {},
        "section_labels":     _print_sections.PRINT_SECTION_LABELS,
        "available_sections": available,
        "enabled":            enabled,
        "portion_label":      f"{ctx['servings']} serving{'s' if ctx['servings'] != 1 else ''}",
        "oxalate_agg":        ctx["oxalate"],
        "protein_servings_note": _protein_servings_note(ctx["servings"], ctx["recipe"].get("servings")),
        **layout_ctx,
        **{k: v for k, v in ctx.items() if k != "oxalate"},
    }
    page = templates.TemplateResponse(request, "print.html", print_ctx)
    if export not in ("html", "md"):
        return page
    return _export_printout(request, print_ctx, page, f"{ctx['recipe']['name']} {row['language']}", export, output_dir)


@app.post("/recipe/{recipe_id}/translation/{translation_id}/delete", response_class=RedirectResponse)
def recipe_translation_delete(request: Request, recipe_id: int, translation_id: int):
    with _db.get_db() as conn:
        _db.recipe_translation_delete(conn, translation_id)
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": True})
    return RedirectResponse(f"/recipe/{recipe_id}", status_code=303)


@app.get("/recipe/{recipe_id}/edit", response_class=HTMLResponse)
def recipe_edit_get(request: Request, recipe_id: int, q: str = "", saved: str = "", error: str = "",
                           relinked: str = "", relinked_to: str = "", added_check: str = ""):
    # Keep the "Add Ingredient" panel open across a reload triggered from
    # inside it (Search, Reset all sources to ON, Refresh search) even when
    # the query box is empty — otherwise a source-filter change with no q
    # yet typed would collapse the panel the user was just using.
    show_add_section = bool(q) or "source" in request.query_params or "limit" in request.query_params
    # Arriving from any other page starts a new edit session for the
    # "effect of this change" reports; this page's own reloads (after an
    # add, remove, search or save) continue it.
    if urlparse(request.headers.get("referer", "")).path != f"/recipe/{recipe_id}/edit":
        _effects.start_session(recipe_id)
    effects_offer = _effects.take_offer(recipe_id)
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            return RedirectResponse("/recipes", status_code=303)
        broken_refs = _db.find_broken_recipe_refs(conn, recipe["name"])
        _broken_groups: dict[str, dict] = {}
        for _row in broken_refs["meals"]:
            _g = _broken_groups.setdefault(_row["matched_name"], {"matched_name": _row["matched_name"], "meals": [], "recipes": []})
            _g["meals"].append(_row)
        for _row in broken_refs["recipes"]:
            _g = _broken_groups.setdefault(_row["matched_name"], {"matched_name": _row["matched_name"], "meals": [], "recipes": []})
            _g["recipes"].append(_row)
        broken_groups = sorted(_broken_groups.values(), key=lambda g: g["matched_name"])
        for _g in broken_groups:
            _g["candidates"] = _db.find_relink_candidates(conn, _g["matched_name"])
        all_recipes_for_relink = _db.recipe_list(conn) if broken_groups else []
        ingredients = [dict(i) for i in _db.recipe_get_ingredients(conn, recipe_id)]
        for _ing in ingredients:
            if not _ing["ref_recipe_id"]:
                _ing["amount_display"] = _ing_amount_display(_ing["unit"], _ing["amount"], _ing["food_name"])
        _attach_ref_serving_sizes(conn, ingredients)
        _attach_ingredient_portions(conn, ingredients)
        _mark_generic_density(conn, ingredients)
        _mark_water(conn, ingredients)
        # Total yield weight left blank: shown filled in with the ingredients'
        # sum when every one's weight is known (the figure NuMa already uses
        # then, recipe_serving_grams). Saved unchanged it stays blank, so it
        # keeps following the ingredients (recipe_edit_post).
        weight_default = None
        if not recipe["total_weight"]:
            _computed = _db.recipe_compute_weight(conn, recipe_id)
            if _computed and _computed[1] and _computed[0] > 0:
                weight_default = round(_computed[0], 1)

        # Running nutrition totals for edit-page live feedback — reuse the
        # same shared recipe-nutrient helpers the recipe detail page uses
        # (recipe_total_nutrients recurses into sub-recipe ingredients;
        # atomic_recipe_ingredients + meal_level_diaas treats each sub-recipe
        # as one already-computed food for DCP pooling), so a recipe that
        # uses another recipe as an ingredient shows the same totals here as
        # on its detail page — the previous hand-rolled loop here only
        # walked direct food ingredients and silently dropped every
        # sub-recipe ingredient's entire nutrient contribution.
        _ns_total = recipe_total_nutrients(recipe_id, conn)
        _ns_diaas_ings = atomic_recipe_ingredients(recipe_id, conn)
        _ns_dcp: float | None = None
        if _ns_diaas_ings:
            try:
                _ns_result = _diaas.meal_level_diaas(_ns_diaas_ings, conn)
                if _ns_result:
                    _ns_dcp = round(_ns_result.get("digestible_complete_protein_g") or 0, 1)
            except Exception:
                pass
        _ns_srv = float(recipe["servings"] or 1)
        nutrition_summary = {
            "calories":      round(_ns_total.get("calories", 0)),
            "protein_g":     round(_ns_total.get("protein_g", 0), 1),
            "dcp_g":         _ns_dcp,
            "cal_per_srv":   round(_ns_total.get("calories", 0) / _ns_srv),
            "prot_per_srv":  round(_ns_total.get("protein_g", 0) / _ns_srv, 1),
            "dcp_per_srv":   round(_ns_dcp / _ns_srv, 1) if _ns_dcp is not None else None,
            "servings":      _ns_srv,
            "has_data":      bool(_ns_total),
        }

    # Local matches render now; online ones fill in via /search-rows/recipe
    _rows_template, search_ctx = _screen_recipe(request.query_params, False, recipe_id)
    search_ctx.pop("recipe")    # the page has the full recipe row

    return templates.TemplateResponse(request, "recipe_edit.html", {
        "serving_weight_uses": _serving_weight_notice(recipe_id),
        **_added_food_note(added_check),
        "recipe":             dict(recipe),
        "ingredients":        ingredients,
        "weight_default":     weight_default,
        **search_ctx,
        "show_add_section":   show_add_section,
        "saved":              saved,
        "error":              error,
        "nutrition_summary":  nutrition_summary,
        "broken_groups":      broken_groups,
        "all_recipes_for_relink": all_recipes_for_relink,
        "relinked":           relinked,
        "relinked_to":        relinked_to,
        "source_filters":     _SEARCH_SOURCE_FILTERS,
        "source_labels":      _SEARCH_SOURCE_LABELS,
        "effects_offer":      effects_offer,
        "effects_groups":     [name for name, _keys in _shown_groups(_NUTRIENT_GROUPS)],
        "effects_all":        _effects.ALL,
        "effects_all_changed": _effects.ALL_CHANGED,
        "effects_changed_pct": _effects.CHANGED_PCT,
        "effects_has_file":   _effects.has_reports(recipe_id),
    })


def _ing_amount_text(ing) -> str:
    """A recipe ingredient's amount as the Edit page shows it."""
    if ing["ref_recipe_id"]:
        return f"{ing['amount']:g} serving" + ("s" if ing["amount"] != 1 else "")
    return _ing_amount_display(ing["unit"], ing["amount"], ing["food_name"])


@app.post("/recipe/{recipe_id}/edit-effects/report")
def recipe_edit_effects_report(recipe_id: int, choice: list[str] = Form([])):
    """Write an "effect of the changes" report (services/recipe_edit_effects.py)
    on the ingredient changes since the last one."""
    with _db.get_db() as conn:
        path = _effects.write_report(conn, recipe_id, choice, _shown_groups(_NUTRIENT_GROUPS),
                                     include_gl=_track_gl(), gi_opt_out=_gi_opt_out())
    if path is None:
        return JSONResponse({"ok": False, "error": "Choose at least one group of nutrients."
                             if not choice else "There is no change to report since the last report."})
    return JSONResponse({"ok": True, "path": str(path)})


@app.get("/recipe/{recipe_id}/edit-effects")
def recipe_edit_effects_show(recipe_id: int):
    """The reports file's content, as HTML, for the Edit page's Show button."""
    text = _effects.read_file()
    return JSONResponse({"path": str(_effects.file_path()),
                         "html": _md.markdown(text, extensions=["tables"]) if text else ""})


@app.post("/recipe/{recipe_id}/relink", response_class=RedirectResponse)
def recipe_relink_post(recipe_id: int, matched_name: str = Form(...), target_recipe_id: int = Form(...)):
    """recipe_id is only where to redirect back to (the edit page the user was
    on) — target_recipe_id (picked from the candidate/all-recipes dropdown,
    defaulting to recipe_id) is where the broken refs actually get relinked,
    since the user may be recreating a different recipe than the one they
    happen to be editing right now."""
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        target = _db.recipe_get(conn, target_recipe_id)
        if not recipe or not target:
            return RedirectResponse("/recipes", status_code=303)
        m, r = _db.relink_recipe_refs(conn, matched_name, target_recipe_id)
    params = urlencode({"relinked": f"{m},{r}", "relinked_to": target["name"]})
    return RedirectResponse(f"/recipe/{recipe_id}/edit?{params}", status_code=303)


@app.post("/recipe/{recipe_id}/edit", response_class=RedirectResponse)
def recipe_edit_post(
    recipe_id: int,
    name: str = Form(...),
    description: str = Form(""),
    servings: float = Form(1),
    total_weight: str = Form(""),
    total_weight_unit: str = Form("g"),
    total_weight_default: str = Form(""),
    total_volume: str = Form(""),
    total_volume_unit: str = Form("ml"),
    serving_size: str = Form(""),
    introduction: str = Form(""),
    instructions: str = Form(""),
    notes: str = Form(""),
    complete: str = Form(""),
):
    """`total_weight_default`: the ingredients' sum the page filled the blank
    Total yield weight with; saved unchanged (in grams) it stays blank, so
    the weight keeps following the ingredients instead of freezing."""
    tw = float(total_weight) if total_weight.strip() else None
    if (tw is not None and total_weight_default.strip() and total_weight_unit == "g"
            and abs(tw - float(total_weight_default)) < 0.05):
        tw = None
    tv = float(total_volume) if total_volume.strip() else None
    if tv is not None:
        tv *= _PORTION_VOL_TO_ML.get(total_volume_unit.lower(), 1.0)
    with _db.get_db() as conn:
        # Record the serving weight as it is before this save on every use
        # that has none yet, so a change this save makes to it (servings or
        # total weight) is found and offered for review afterwards.
        before_g = recipe_serving_grams(recipe_id, conn)
        if before_g:
            _db.recipe_fill_missing_serving_grams(conn, recipe_id, before_g)
        _db.recipe_update(
            conn, recipe_id,
            name=name.strip(), description=description.strip(),
            servings=max(1.0, servings), instructions=instructions.strip(),
            total_weight=tw, total_weight_unit=total_weight_unit if tw else None,
            total_volume=tv, total_volume_unit="ml" if tv else None,
            complete=bool(complete),
            introduction=introduction.strip() or None,
            notes=notes.strip() or None,
            serving_size=serving_size.strip() or None,
        )
        _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
    return RedirectResponse(f"/recipe/{recipe_id}/edit?saved=1", status_code=303)


@app.get("/recipe/{recipe_id}/serving-weight", response_class=HTMLResponse)
def recipe_serving_weight_get(request: Request, recipe_id: int, applied: int = -1):
    """Every meal and recipe that entered this recipe when one serving weighed
    something else, each with a choice: keep the grams entered, or keep the
    servings. Reached from the recipe's pages, meal pages and Daily Summary."""
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            return RedirectResponse("/recipes", status_code=303)
        changes = _serving_weight_changes(conn, recipe_id)
        uses = len(_db.recipe_weight_uses(conn, recipe_id))
        now_g = recipe_serving_grams(recipe_id, conn)
    return templates.TemplateResponse(request, "recipe_serving_weight.html", {
        "recipe": dict(recipe), "changes": changes, "uses": uses, "now_g": now_g, "applied": applied})


@app.post("/recipe/{recipe_id}/serving-weight", response_class=RedirectResponse)
async def recipe_serving_weight_post(request: Request, recipe_id: int):
    """Apply the review page's choices: fields choice_<meal|recipe>_<id> =
    keep | accept. A use left without a choice is left as it is."""
    form = await request.form()
    choices = {}
    for name, value in form.items():
        parts = name.split("_")
        if len(parts) == 3 and parts[0] == "choice" and parts[1] in ("meal", "recipe") and parts[2].isdigit():
            choices[(parts[1], int(parts[2]))] = str(value)
    done = _apply_serving_weight_choices(choices)
    return RedirectResponse(f"/recipe/{recipe_id}/serving-weight?applied={done}", status_code=303)


@app.post("/recipe/{recipe_id}/delete", response_class=RedirectResponse)
def recipe_delete_post(request: Request, recipe_id: int, next: str = Form("")):
    """Delete a recipe — refused while a logged meal or another recipe still
    uses it, since that would leave them naming a recipe that's gone and
    silently drop its nutrients from their totals. Archive is offered
    instead: it hides the recipe and breaks nothing."""
    ajax = _is_ajax_row_action(request)
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        used_in = [dict(r) for r in _db.recipe_referencing_subrecipe(conn, recipe_id)] if recipe else []
        meal_use = _db.recipe_meal_use(conn, recipe_id).get(recipe_id) if recipe else None
        if recipe and (used_in or meal_use):
            ctx = {"recipe": dict(recipe), "used_in": used_in, "meal_use": meal_use,
                   "next": _local_next(next, f"/recipe/{recipe_id}")}
            if ajax:
                html = templates.env.get_template("_recipe_delete_blocked.html").render(**ctx)
                return JSONResponse({"ok": False, "blocked_html": html})
            return templates.TemplateResponse(request, "recipe_delete_blocked.html", ctx)
        _db.recipe_delete(conn, recipe_id)
    if ajax:
        return JSONResponse({"ok": True})
    return RedirectResponse(_list_return(next, "/recipes"), status_code=303)


@app.post("/recipe/{recipe_id}/drink", response_class=RedirectResponse)
def recipe_set_drink(request: Request, recipe_id: int, is_drink: int = Form(0), next: str = Form("")):
    """Mark a whole recipe as a drink or not (all its water counts as water
    from drinks) — then refresh its saved nutrients and the recipes and
    meals built on it. Also the Recipes list's Drink box (in place, JSON)."""
    found = False
    with _db.get_db() as conn:
        if _db.recipe_get(conn, recipe_id):
            found = True
            _db.set_recipe_is_drink(conn, recipe_id, bool(is_drink))
            _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": found})
    return RedirectResponse(_local_next(next, f"/recipe/{recipe_id}#drink-toggle"), status_code=303)


@app.post("/recipe/{recipe_id}/complete", response_class=RedirectResponse)
def recipe_set_complete(request: Request, recipe_id: int, complete: str = Form(""), next: str = Form("")):
    """The Recipes list's Complete box: the same flag as Edit Recipe's "Mark
    recipe as complete". Saved in place (JSON) from the list."""
    found = False
    with _db.get_db() as conn:
        if _db.recipe_get(conn, recipe_id):
            found = True
            _db.set_recipe_complete(conn, recipe_id, bool(complete))
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": found})
    return RedirectResponse(_list_return(next, "/recipes"), status_code=303)


# A recipe in My Pantry needs a serving weight (see _pantry_recipe_rows).
_NO_SERVING_WEIGHT = ("No serving weight: NuMa can't tell how much of this recipe to suggest. "
                      "Set its total yield weight.")


@app.post("/recipe/{recipe_id}/on-hand", response_class=RedirectResponse)
def recipe_set_on_hand(request: Request, recipe_id: int, on_hand: str = Form(""), next: str = Form("")):
    """Put a recipe in My Pantry (a batch is made) or take it out: the
    recipe page's box, the Recipes list's Add to pantry / In pantry button, My Pantry's
    search results and its Recipes on hand list. Saved in place (JSON) from a list."""
    found = False
    no_weight = False
    with _db.get_db() as conn:
        if _db.recipe_get(conn, recipe_id):
            found = True
            _db.set_recipe_on_hand(conn, recipe_id, bool(on_hand))
            no_weight = bool(on_hand) and recipe_serving_grams(recipe_id, conn) is None
    if _is_ajax_row_action(request):
        # A list's in-place box shows this beside itself (base.html).
        return JSONResponse({"ok": found, "on_hand": bool(on_hand), "warning": _NO_SERVING_WEIGHT if no_weight else "",
                             "fix_url": f"/recipe/{recipe_id}/edit#total_weight" if no_weight else ""})
    return RedirectResponse(_local_next(next, f"/recipe/{recipe_id}#pantry-toggle"), status_code=303)


@app.post("/recipe/{recipe_id}/cooked-water", response_class=RedirectResponse)
def recipe_set_cooked_water(recipe_id: int, value: str = Form(""), next: str = Form("")):
    """Set the recipe's water once cooked, g per 100 g of the finished dish
    (recipe_nutrients.apply_cooked_water) — typed as a number, or as a food
    code (U123456) to copy that food's water; blank clears it. Then refresh
    its saved nutrients and the recipes and meals built on it."""
    back = f"/recipe/{recipe_id}"
    text = value.strip()
    per_100g = None
    with _db.get_db() as conn:
        if not _db.recipe_get(conn, recipe_id):
            return RedirectResponse("/recipes", status_code=303)
        if text:
            try:
                # "40", "40 g", "40%", "40 g/100 g" all mean 40 g per 100 g.
                per_100g = _entry_parse.parse_number(
                    re.sub(r"\s*(g\s*(per|/)\s*100\s*g|g|%)$", "", text, flags=re.I))
            except _entry_parse.EntryError:
                try:
                    kind, fdc_id = _parse_code(text)
                except ValueError as e:
                    return _cooked_water_error(back, str(e))
                cached = _db.get_cached_food(conn, fdc_id) if kind == "food" else None
                water = (json.loads(cached["nutrients_json"] or "{}") or {}).get(_water.WATER_KEY) if cached else None
                if water is None:
                    return _cooked_water_error(
                        back, f"{text.upper()} isn't a cached food with a water value." if kind == "food"
                        else "Give a number, or a food's code (not a recipe's).")
                per_100g = float(water)
            if not 0 <= per_100g <= 100:
                return _cooked_water_error(back, "Water per 100 g has to be between 0 and 100.")
        _db.set_recipe_cooked_water(conn, recipe_id, per_100g)
        _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
    return RedirectResponse(_local_next(next, back + "#cooked-water"), status_code=303)


def _cooked_water_error(back: str, message: str) -> RedirectResponse:
    return RedirectResponse(f"{back}?{urlencode({'cooked_water_error': message})}#cooked-water", status_code=303)


@app.post("/recipe/{recipe_id}/gi-as-eaten", response_class=RedirectResponse)
def recipe_set_gi_as_eaten(recipe_id: int, as_eaten: int = Form(0), next: str = Form("")):
    """Say this recipe's raw/dry/flour ingredients are eaten as they are, so
    its estimated GI stops flagging them — or start flagging them again."""
    with _db.get_db() as conn:
        if _db.recipe_get(conn, recipe_id):
            _db.set_recipe_gi_as_eaten(conn, recipe_id, bool(as_eaten))
    return RedirectResponse(_local_next(next, f"/recipe/{recipe_id}#sec-glycemic"), status_code=303)


@app.post("/recipe/{recipe_id}/archive", response_class=RedirectResponse)
def recipe_archive(request: Request, recipe_id: int, next: str = Form("")):
    """Archive or restore a recipe — flips whichever state it's currently in."""
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            if _is_ajax_row_action(request):
                return JSONResponse({"ok": False})
            return RedirectResponse(_list_return(next, "/recipes"), status_code=303)
        newly_archived = not recipe["archived"]
        still_used = 0
        if newly_archived:
            referencing = _db.recipe_referencing_subrecipe(conn, recipe_id)
            refs = _db.recipe_references(conn, recipe_id)
            still_used = int(bool(referencing or refs["meals"]))
        _db.set_recipe_archived(conn, recipe_id, newly_archived)
    if _is_ajax_row_action(request):
        return JSONResponse({"ok": True, "archived": newly_archived, "still_used": bool(still_used)})
    flag = "archived=1" if newly_archived else "restored=1"
    suffix = f"&still_used={still_used}" if newly_archived and still_used else ""
    return RedirectResponse(_list_return(next, "/recipes", flag + suffix), status_code=303)


@app.post("/recipe/{recipe_id}/copy", response_class=RedirectResponse)
def recipe_copy_post(recipe_id: int):
    with _db.get_db() as conn:
        src = _db.recipe_get(conn, recipe_id)
        if not src:
            return RedirectResponse("/recipes", status_code=303)
        new_id = _db.recipe_create(
            conn,
            name=f"Copy of {src['name']}",
            description=src["description"] or "",
            servings=src["servings"],
            instructions=src["instructions"] or "",
            total_weight=src["total_weight"],
            total_weight_unit=src["total_weight_unit"],
            introduction=src["introduction"],
            notes=src["notes"],
        )
        for ing in _db.recipe_get_ingredients(conn, recipe_id):
            _db.recipe_add_ingredient(
                conn, new_id, ing["fdc_id"], ing["food_name"],
                ing["amount"], ing["unit"], ing["notes"],
                ref_recipe_id=ing["ref_recipe_id"],
                ref_recipe_deleted=bool(ing["ref_recipe_deleted"]),
            )
        _db.set_recipe_cooked_water(conn, new_id, cooked_water_per_100g(src))
        _recipe_dcp.recompute_recipe_dcp(new_id, conn)
    return RedirectResponse(f"/recipe/{new_id}/edit", status_code=303)


@app.post("/recipe/{recipe_id}/confirm-aa", response_class=RedirectResponse)
def recipe_confirm_aa(
    recipe_id: int,
    fdc_ids: list[int] = Form(...),
    q: str = Form(""),
    source: list[str] = Form([]),
    limit: int | None = Form(None),
):
    """Same as /food/confirm-aa, for the ingredient-search results on a
    recipe's edit page — fetches and caches full USDA details for the
    selected foods so their '~✓' guess becomes a confirmed ✓ or ✗."""
    for fdc_id in fdc_ids:
        if fdc_id <= 0:
            continue
        with _db.get_db() as conn:
            cached = _db.get_cached_food(conn, fdc_id)
        if cached:
            continue
        try:
            detail = _usda.get_food_detail(fdc_id)
        except Exception:
            continue
        with _db.get_db() as conn:
            _db.cache_food(
                conn, fdc_id=detail["fdcId"], name=detail["name"],
                data_type=detail.get("dataType", ""),
                brand=detail.get("brand"),
                serving_size=detail.get("servingSize"),
                serving_unit=detail.get("servingUnit"),
                nutrients=detail.get("nutrients", {}),
                portions=detail.get("portions", []), category=detail.get("category"),
            )
            _recipe_dcp.cascade_food_change(detail["fdcId"], conn)

    from urllib.parse import urlencode
    params: dict[str, str | list[str]] = {"q": q}
    if source:
        params["source"] = source
    if limit:
        params["limit"] = str(limit)
    return RedirectResponse(f"/recipe/{recipe_id}/edit?{urlencode(params, doseq=True)}", status_code=303)


@app.post("/recipe/{recipe_id}/ingredient/add", response_class=RedirectResponse)
def recipe_ingredient_add(
    recipe_id: int,
    fdc_id: int = Form(...),
    food_name: str = Form(""),
    portion_str: str = Form("100 g"),
    notes: str = Form(""),
    q: str = Form(""),
    off_code: str = Form(""),
):
    from urllib.parse import urlencode

    def _redirect(error: str | None = None) -> RedirectResponse:
        params = {}
        if q:
            params["q"] = q
        if error:
            params["error"] = error
        qs = f"?{urlencode(params)}" if params else ""
        return RedirectResponse(f"/recipe/{recipe_id}/edit{qs}", status_code=303)

    try:
        cached = _get_or_cache_source_food(fdc_id, off_code)
    except Exception:
        return _redirect()

    name = food_name or (cached["name"] if cached else "Unknown food")
    portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
    grams, msg = _parse_portion_str(portion_str.strip() or "100 g", portions, name)
    if grams is None:
        return _redirect(error=msg)
    with _db.get_db() as conn:
        _effects.before_change(conn, recipe_id, gi_opt_out=_gi_opt_out())
        _db.recipe_add_ingredient(conn, recipe_id, fdc_id, name, grams, msg,
                                   notes.strip() or None)
        _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
        check = _added_food_check(conn, fdc_id)
    _effects.after_change(recipe_id, f"Added {name}, {_added_amount(grams, msg)}")
    # The search stays (q kept, explicitly even when empty so the
    # persist-search JS in base.html doesn't restore an older one), so
    # several results can be added one after another.
    return RedirectResponse(f"/recipe/{recipe_id}/edit?" + urlencode({"q": q, "added": name,
                            "added_amount": _added_amount(grams, msg),
                            **({"added_check": check} if check else {})}), status_code=303)


@app.post("/recipe/{recipe_id}/ingredient/add-recipe", response_class=RedirectResponse)
def recipe_ingredient_add_recipe(
    recipe_id: int,
    ref_recipe_id: int = Form(...),
    recipe_name: str = Form(""),
    amount: str = Form(""),
    servings: str = Form(""),
    amount_unit: str = Form("servings"),
    notes: str = Form(""),
    q: str = Form(""),
):
    """Add a recipe as an ingredient of another recipe. The amount is typed
    as servings, a weight or a volume ("1 1/8 srv", "150 g" or "150", "3/4 c") and
    converted to servings by parse_recipe_amount(), since a sub-recipe
    ingredient is always stored as a servings count. (servings +
    amount_unit="g" is the older form of the same thing, still read.)"""
    from urllib.parse import urlencode

    def _redirect(error: str | None = None) -> RedirectResponse:
        params = {}
        if q:
            params["q"] = q
        if error:
            params["error"] = error
        qs = f"?{urlencode(params)}" if params else ""
        return RedirectResponse(f"/recipe/{recipe_id}/edit{qs}", status_code=303)

    if ref_recipe_id == recipe_id:
        return _redirect(error="Invalid recipe ingredient.")
    raw = amount.strip()
    if not raw and servings.strip():
        raw = f"{servings} g" if amount_unit == "g" else f"{servings} servings"
    raw = raw or "1 serving"
    with _db.get_db() as conn:
        sub = _db.recipe_get(conn, ref_recipe_id)
        if not sub:
            return _redirect(error="Recipe not found.")
        name = recipe_name or sub["name"]
        try:
            servings_n, _typed = _parse_recipe_amount(raw, sub, recipe_serving_grams(ref_recipe_id, conn))
        except _entry_parse.EntryError as e:
            return _redirect(error=f"{name}: {e}")
        servings = round(servings_n, 4)
        unit = f"{servings:g} serving" + ("s" if servings != 1 else "")
        _effects.before_change(conn, recipe_id, gi_opt_out=_gi_opt_out())
        sub_serving_g = recipe_serving_grams(ref_recipe_id, conn)
        _db.recipe_add_ingredient(conn, recipe_id, 0, name, servings, unit,
                                   notes.strip() or None, ref_recipe_id=ref_recipe_id,
                                   serving_grams=sub_serving_g)
        amount_shown = unit + (f" ({servings * sub_serving_g:.4g} g)" if sub_serving_g else "")
        _db.recipe_auto_weight(conn, recipe_id)
        _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
    _effects.after_change(recipe_id, f"Added {name} (recipe), {amount_shown}")
    return RedirectResponse(f"/recipe/{recipe_id}/edit?" + urlencode({"q": q, "added": name, "added_amount": amount_shown}), status_code=303)


@app.post("/recipe/{recipe_id}/ingredient/{ing_id}/remove", response_class=RedirectResponse)
def recipe_ingredient_remove(recipe_id: int, ing_id: int):
    with _db.get_db() as conn:
        ing = next((i for i in _db.recipe_get_ingredients(conn, recipe_id) if i["id"] == ing_id), None)
        if ing:
            _effects.before_change(conn, recipe_id, gi_opt_out=_gi_opt_out())
        _db.recipe_remove_ingredient(conn, ing_id)
        _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
    if ing:
        _effects.after_change(recipe_id, f"Removed {ing['food_name']}, {_ing_amount_text(ing)}")
    return RedirectResponse(f"/recipe/{recipe_id}/edit", status_code=303)


@app.post("/recipe/{recipe_id}/ingredient/{ing_id}/edit", response_class=RedirectResponse)
def recipe_ingredient_edit(
    recipe_id: int,
    ing_id: int,
    portion_str: str = Form(...),
    food_name: str = Form(...),
    notes: str = Form(""),
    q: str = Form(""),
):
    from urllib.parse import urlencode

    def _redirect(error: str | None = None) -> RedirectResponse:
        if error:
            params = {"error": error}
            if q:
                params["q"] = q
        else:
            # Explicit empty q= tells the persist-search JS in base.html to
            # forget the saved query instead of restoring it.
            params = {"q": ""}
        qs = f"?{urlencode(params)}"
        return RedirectResponse(f"/recipe/{recipe_id}/edit{qs}", status_code=303)

    with _db.get_db() as conn:
        ings = _db.recipe_get_ingredients(conn, recipe_id)
        ing = next((i for i in ings if i["id"] == ing_id), None)
        cached = (_db.get_cached_food(conn, ing["fdc_id"])
                  if ing and ing["fdc_id"] and not ing["ref_recipe_id"] else None)

    if ing and ing["ref_recipe_id"]:
        # Sub-recipe ingredients are stored in servings; the amount may be
        # typed as servings, a weight or a volume (parse_recipe_amount()).
        with _db.get_db() as conn:
            sub = _db.recipe_get(conn, ing["ref_recipe_id"])
            sub_serving_g = recipe_serving_grams(ing["ref_recipe_id"], conn) if sub else None
        if not sub:
            return _redirect(error="Recipe not found.")
        try:
            grams, _typed = _parse_recipe_amount(portion_str, sub, sub_serving_g)
        except _entry_parse.EntryError as e:
            return _redirect(error=f"{food_name.strip()}: {e}")
        grams = round(grams, 4)
        label = f"{grams:g} serving" + ("s" if grams != 1 else "")
    else:
        portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
        grams, label = _parse_portion_str(portion_str.strip(), portions, food_name.strip())
        if grams is None:
            return _redirect(error=label)
    amount_changed = bool(ing) and abs(float(ing["amount"]) - grams) > 1e-9
    with _db.get_db() as conn:
        if amount_changed:
            _effects.before_change(conn, recipe_id, gi_opt_out=_gi_opt_out())
        _db.recipe_update_ingredient(conn, ing_id, grams, label,
                                      food_name.strip(), notes.strip() or None)
        if ing and ing["ref_recipe_id"]:
            # A sub-recipe amount typed now is in today's servings.
            _db.recipe_ingredient_set_serving_grams(conn, ing_id, sub_serving_g)
        _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
        new_ing = next((i for i in _db.recipe_get_ingredients(conn, recipe_id) if i["id"] == ing_id), None)
    if amount_changed and new_ing:
        _effects.after_change(recipe_id, f"Changed {new_ing['food_name']} from {_ing_amount_text(ing)} "
                                         f"to {_ing_amount_text(new_ing)}")
    return _redirect()


@app.post("/recipe/{recipe_id}/ingredient/{ing_id}/move", response_class=RedirectResponse)
def recipe_ingredient_move(request: Request, recipe_id: int, ing_id: int, direction: str = Form(...),
                           next: str = Form("edit")):
    """Swap an ingredient with its neighbor. Edit Recipe's arrows send it in
    the background (X-Numa-Ajax) and move the row themselves, so the page
    doesn't reload: they get {"ok"} instead of the redirect."""
    ajax = _is_ajax_row_action(request)
    with _db.get_db() as conn:
        ings = _db.recipe_get_ingredients(conn, recipe_id)
        ids = [i["id"] for i in ings]
        dest = f"/recipe/{recipe_id}" if next == "detail" else f"/recipe/{recipe_id}/edit"
        if ing_id not in ids:
            return JSONResponse({"ok": False}) if ajax else RedirectResponse(dest, status_code=303)
        idx = ids.index(ing_id)
        if direction == "up" and idx > 0:
            ids[idx], ids[idx - 1] = ids[idx - 1], ids[idx]
        elif direction == "down" and idx < len(ids) - 1:
            ids[idx], ids[idx + 1] = ids[idx + 1], ids[idx]
        _db.recipe_reorder_ingredients(conn, ids)
    if ajax:
        return JSONResponse({"ok": True})
    return RedirectResponse(dest + "#sec-ingredients", status_code=303)


@app.post("/recipe/{recipe_id}/instructions", response_class=RedirectResponse)
def recipe_instructions_post(recipe_id: int, instructions: str = Form("")):
    with _db.get_db() as conn:
        recipe = _db.recipe_get(conn, recipe_id)
        if not recipe:
            return RedirectResponse("/recipes", status_code=303)
        _db.recipe_update(
            conn, recipe_id,
            name=recipe["name"], description=recipe["description"] or "",
            servings=recipe["servings"], instructions=instructions.strip(),
            total_weight=recipe["total_weight"],
            total_weight_unit=recipe["total_weight_unit"],
            total_volume=recipe["total_volume"],
            total_volume_unit=recipe["total_volume_unit"],
            complete=bool(recipe["complete"]),
            introduction=recipe["introduction"],
            notes=recipe["notes"],
            serving_size=recipe["serving_size"],
        )
    return RedirectResponse(f"/recipe/{recipe_id}#sec-procedure", status_code=303)


@app.get("/summary/trend", response_class=HTMLResponse)
def summary_trend(request: Request, days: int = Query(7), rank: str | None = Query(None),
                  top_n: str | None = Query(None)):
    """Nutrient averages across the last N days vs. RDA — surfaces chronic
    shortfalls (B12, iron, iodine, vitamin D, ...) a single day's snapshot
    can't."""
    if days not in (7, 14, 30):
        days = 7

    end = datetime.date.today()
    start = end - datetime.timedelta(days=days - 1)

    with _db.get_db() as conn:
        meals = _db.meal_list_by_date_range(conn, start.isoformat(), end.isoformat())
    ctx = _multi_day_context(meals, start.isoformat(), end.isoformat(), rank=rank, top_n=top_n)
    ctx.update({"days": days, "mode": "trend"})
    return templates.TemplateResponse(request, "trend.html", ctx)


@app.get("/summary/range", response_class=HTMLResponse)
def summary_range(request: Request, start: str = Query(""), end: str = Query(""),
                        meal_ids: str = Query(""), rank: str | None = Query(None),
                        top_n: str | None = Query(None)):
    """Full nutrient summation — totals plus the per-day average — for any
    date range, or for a hand-picked set of meals by ID ("N-M" ranges
    allowed). Meal IDs win when both are given."""
    ids = _parse_id_list_tokens(meal_ids) if meal_ids.strip() else []
    error = None
    meals: list = []
    s_iso = e_iso = None
    if ids:
        with _db.get_db() as conn:
            meals = _db.meal_list_by_ids(conn, list(dict.fromkeys(ids)))
        found = {m["id"] for m in meals}
        missing_ids = [i for i in dict.fromkeys(ids) if i not in found]
        if missing_ids:
            error = "No meal with ID " + ", ".join(str(i) for i in missing_ids) + " — left out."
        if meals:
            s_iso, e_iso = meals[0]["meal_date"], meals[-1]["meal_date"]
    elif start.strip() or end.strip():
        s_iso, e_iso = _iso_date(start), _iso_date(end or start)
        if not s_iso or not e_iso:
            error = "Dates must be real dates, written YYYY-MM-DD."
            s_iso = e_iso = None
        else:
            if s_iso > e_iso:
                s_iso, e_iso = e_iso, s_iso
            with _db.get_db() as conn:
                meals = _db.meal_list_by_date_range(conn, s_iso, e_iso)

    ctx = _multi_day_context(meals, s_iso or "", e_iso or "", by_meals=bool(ids),
                             rank=rank, top_n=top_n) if s_iso else {
        "num_days": 0, "start": "", "end": ""}
    span_days = ((datetime.date.fromisoformat(e_iso) - datetime.date.fromisoformat(s_iso)).days + 1
                 if s_iso else 0)
    ctx.update({
        "mode":       "range",
        "by_meals":   bool(ids),
        "chosen":     bool(s_iso),
        "form_start": s_iso if not ids and s_iso else start,
        "form_end":   e_iso if not ids and e_iso else end,
        "form_meal_ids": meal_ids,
        "span_days":  span_days,
        "error":      error,
        "meal_rows":  [{"id": m["id"], "name": m["name"], "meal_date": m["meal_date"]} for m in meals]
                      if ids else [],
    })
    return templates.TemplateResponse(request, "trend.html", ctx)


def _multi_day_context(meals, start: str, end: str, by_meals: bool = False,
                       rank: str | None = None, top_n: str | None = None) -> dict:
    """Template context shared by the nutrient-averages (trend) and range-
    summation pages: per-nutrient totals and per-logged-day averages for
    `meals`, scored against the profile pinned to `end`, with DCP and GL.

    by_meals: the meals are a hand-picked subset, so a date's GL is the GL
    of the chosen meals on it, not of everything logged that day."""
    with _db.get_db() as conn:
        daily_totals: dict[str, dict[str, float]] = {}
        day_dcp: dict[str, float] = {}
        all_ingredients: list[dict] = []
        for meal in meals:
            _, nutrients, _ingredients = _meal_expand_for_diaas(meal["id"], conn)
            all_ingredients.extend(_ingredients)
            if nutrients:
                day = daily_totals.setdefault(meal["meal_date"], {})
                for key, val in nutrients.items():
                    day[key] = day.get(key, 0.0) + val
            if meal["bcp_g"] is not None:
                day_dcp[meal["meal_date"]] = day_dcp.get(meal["meal_date"], 0.0) + meal["bcp_g"]

    avg_nutrients, num_days = average_from_daily_totals(daily_totals)
    total_nutrients: dict[str, float] = {}
    for day in daily_totals.values():
        for key, val in day.items():
            total_nutrients[key] = total_nutrients.get(key, 0.0) + val

    # Average daily GL across the window. Weekly averages are the figure worth
    # acting on -- any single day's GL swings with what happened to be eaten --
    # but a day with incomplete GI coverage has no GL at all, so the count of
    # days that actually contributed is disclosed rather than hidden inside
    # the average.
    if by_meals:
        per_date: dict[str, list] = {}
        for m in meals:
            if m["meal_date"] in daily_totals:
                per_date.setdefault(m["meal_date"], []).append(_compute_gl(m["id"]))
        gl_by_date = {}
        for d, results in per_date.items():
            g = combine_gl(results)
            gl_by_date[d] = g["total"] if g["complete"] and g["total"] is not None else None
    else:
        with _db.get_db() as conn:
            gl_by_date = day_gl_totals(conn, sorted(daily_totals))
    with _db.get_db() as conn:
        # Days over the daily GL target pinned to each day (a target can
        # change, and is pinned per day like the rest of the profile).
        gl_targets = {}
        for d, v in gl_by_date.items():
            p = _day_profile.get_profile_for_date(conn, d) if v is not None else None
            if p and p.gl_day_target:
                gl_targets[d] = p.gl_day_target
    gl_days_over = sum(1 for d, t in gl_targets.items() if gl_by_date[d] > t)
    avg_gl, avg_gl_days = average_day_gl(gl_by_date)
    gl_unknown_dates = sorted(d for d, v in gl_by_date.items() if v is None)

    # RDA targets reflect the profile pinned to the *end* of the window
    # (today, for the common "last N days" case). If any logged day used a
    # different profile at the time, disclose it rather than silently
    # blending profiles into one average.
    with _db.get_db() as conn:
        end_profile_obj = _day_profile.get_profile_for_date(conn, end) if end else None
        end_profile_row = _db.day_profile_get(conn, end) if end else None
        differing_dates = sorted(
            d for d in daily_totals
            if (_db.day_profile_get(conn, d) or {"profile_name": None})["profile_name"]
            != (end_profile_row["profile_name"] if end_profile_row else None)
        )
    rda = _load_rda(end_profile_obj)
    optimal = _load_optimal(end_profile_obj)
    max_limits = _load_max_limits(end_profile_obj)

    # Lead with DCP, not raw protein — raw protein overstates what the body
    # can actually use, and that gap is exactly what this view exists to
    # catch over a chronic window, not just a single day.
    protein_target = rda["protein_g"][0] if rda and rda.get("protein_g") and rda["protein_g"][0] > 0 else None
    avg_dcp = round(sum(day_dcp.values()) / len(day_dcp), 1) if day_dcp else None
    avg_dcp_pct = round(avg_dcp / protein_target * 100, 0) if avg_dcp is not None and protein_target else None
    total_dcp = round(sum(day_dcp.values()), 1) if day_dcp else None

    totals_display = {k: _display_amount(v) for k, v in total_nutrients.items()}
    if total_dcp is not None:
        totals_display["dcp"] = total_dcp

    # Top contributions by nutritional element to the averages: every food eaten in the period (recipes
    # split into their foods, the same food from different meals one row),
    # each at its average per logged day, so the rows add up to the average
    # shown above them and each one's % is its share of that average.
    contributors = None
    if num_days:
        per_day = [dict(ing, grams=ing["grams"] / num_days) for ing in _group_ingredients_by_food(all_ingredients)]
        options = _contributor_rank_options(avg_nutrients)
        rank = _resolve_contributor_rank(rank, options, "range")
        top_n = _resolve_contributor_top_n(top_n, "range")
        with _db.get_db() as conn:
            res = _build_contributors(per_day, rank, top_n, conn,
                                      gl_scope={"meal_id": ",".join(str(m["id"]) for m in meals)})
        contributors = {
            "options": options, "rank": rank, "unit": _contributor_unit(rank),
            "gl": res if res.get("is_gl") else None, "missing": res["missing"],
            "items": res["items"], "total": res["total"], "count": res["count"],
            "top_n": res["top_n"], "top_n_options": res["top_n_options"], "is_dcp": res["is_dcp"],
        }

    return {
        "contributors":      contributors,
        "start":             start,
        "end":               end,
        "num_days":          num_days,
        "num_meals":         len(meals),
        "nutrient_sections": _nutrient_sections(avg_nutrients, rda, avg_nutrients,
                                                optimal=optimal, max_limits=max_limits,
                                                dcp_g=avg_dcp) if num_days else [],
        "totals_display":    totals_display,
        "dcp_missing_names": [],
        "has_profile":       rda is not None,
        "has_optimal":       bool(optimal),
        "has_ul":             bool(max_limits),
        "diet_notes":        _diet_aware_daily_notes(avg_nutrients, rda) if num_days else {},
        "end_profile_name":  end_profile_row["profile_name"] if end_profile_row else None,
        "differing_profile_dates": differing_dates,
        "avg_dcp":           avg_dcp,
        "avg_dcp_pct":       avg_dcp_pct,
        "avg_dcp_days":      len(day_dcp),
        "total_dcp":         total_dcp,
        "protein_target":    protein_target,
        "avg_gl":            avg_gl,
        "avg_gl_days":       avg_gl_days,
        "gl_by_date":        gl_by_date,
        "gl_unknown_dates":  gl_unknown_dates,
        "gl_days_over":      gl_days_over,
        "gl_target_days":    len(gl_targets),
    }


BLOCK_SIZE_MAX = 366
BLOCK_COUNT_MAX = 104


@app.get("/summary/blocks", response_class=HTMLResponse)
def summary_blocks(request: Request, size: int = Query(7), count: int = Query(8),
                         end: str = Query("")):
    """Averages in blocks of N days: one row per block, most recent
    first, each nutrient averaged over the block's logged days (days with no
    meals are left out, not counted as zero — same rule as the trend view).
    Built from each meal's stored nutrient snapshot, like Recent Days, so a
    long run of blocks stays fast; each block links to its full summation."""
    from numa_app.services.meal_list_columns import (
        saved_or_default as _saved_or_default_meal_nutrients, label_for as _meal_label_for,
        day_nutrient_raw_totals, format_value, MANDATORY_DAY_COLUMNS, MANDATORY_DAY_KEYS,
    )
    size = min(max(size, 1), BLOCK_SIZE_MAX)
    count = min(max(count, 1), BLOCK_COUNT_MAX)
    end_iso = _iso_date(end) if end.strip() else None
    end_d = datetime.date.fromisoformat(end_iso) if end_iso else datetime.date.today()

    nutrient_keys = [k for k in _saved_or_default_meal_nutrients(_load_prefs_file())
                     if k not in MANDATORY_DAY_KEYS]
    all_keys = MANDATORY_DAY_KEYS + nutrient_keys
    show_gl = _track_gl() and not _gi_opt_out()
    diet_pref = _current_diet_pref()

    blocks = []
    with _db.get_db() as conn:
        bcp_by_date = {r["meal_date"]: r["day_bcp"]
                       for r in _db.meal_dates_with_bcp(conn, limit=1_000_000)}
        for i in range(count):
            b_end = end_d - datetime.timedelta(days=i * size)
            b_start = b_end - datetime.timedelta(days=size - 1)
            s_iso, e_iso = b_start.isoformat(), b_end.isoformat()
            dates = sorted(d for d in bcp_by_date if s_iso <= d <= e_iso)
            n = len(dates)
            sums: dict[str, float] = {}
            for d in dates:
                for k, v in day_nutrient_raw_totals(conn, d, all_keys).items():
                    sums[k] = sums.get(k, 0.0) + v
            dcp_vals = [bcp_by_date[d] for d in dates if bcp_by_date[d] is not None]
            avg_dcp = round(sum(dcp_vals) / len(dcp_vals), 1) if dcp_vals else None
            # % of goal against the profile pinned to the block's last
            # logged day (or its end date when nothing was logged).
            p = _day_profile.get_profile_for_date(conn, dates[-1] if dates else e_iso)
            rda = _profile.compute_rda(p, diet_pref=diet_pref) if p else None
            pct_goal = {}
            for k in all_keys:
                if rda and k in rda and k in sums and n:
                    r_val = rda[k][0]
                    if r_val and r_val > 0:
                        pct_goal[k] = round(sums[k] / n / r_val * 100)
            goal = rda.get("protein_g", (None,))[0] if rda else None
            avg_gl = gl_days = None
            if show_gl and dates:
                avg_gl, gl_days = average_day_gl(day_gl_totals(conn, dates))
            blocks.append({
                "start":    s_iso,
                "end":      e_iso,
                "days":     n,
                "values":   {k: (format_value(k, sums[k] / n) if k in sums and n else None) for k in all_keys},
                "pct_goal": pct_goal,
                "avg_dcp":  avg_dcp,
                "dcp_pct":  round(avg_dcp / goal * 100) if avg_dcp is not None and goal else None,
                "avg_gl":   avg_gl,
                "gl_days":  gl_days,
            })

    return templates.TemplateResponse(request, "summary_blocks.html", {
        "size":   size,
        "count":  count,
        "end":    end_d.isoformat(),
        "blocks": blocks,
        "cols":   [{"key": k, "label": lbl, "title": tip} for k, lbl, tip in MANDATORY_DAY_COLUMNS]
                  + [{"key": k, "label": _meal_label_for(k), "title": None} for k in nutrient_keys],
        "show_gl": show_gl,
    })


def _nutrient_plot_params(conn, nutrients: list[str], days_back: str | None, anchor_date: str | None,
                           rolling: bool = False):
    """Shared by the plot page and its image endpoint: validate the chosen
    nutrient keys (capped to the plotting palette's 8 colors) and resolve
    which logged dates fall in range. days_back blank/absent/<=0 means "all
    logged days"; otherwise it's the N days ending at anchor_date (default:
    the most recent logged day). days_back arrives as a string (not int)
    because the "blank = all days" form field submits "" when empty, which
    FastAPI's query validation rejects outright for an int-typed param.
    rolling=True ("always end on the last complete day") overrides
    anchor_date with the most recent date where every meal is marked
    complete (falling back to yesterday if there's no such date yet, e.g. a
    brand-new install) and, in "all logged days" mode, drops any dates after
    it — so a saved Home page plot keeps sliding forward as days are
    completed instead of freezing at whatever date it was turned on. This can
    land on today, once today's meals are all marked complete — "complete"
    was never about the calendar date, just the meals' own complete flag."""
    valid_keys = {key for key, _label, _unit in _usda.NUTRIENT_MAP.values()} | {_DCP_PLOT_KEY}
    if _track_gl():
        valid_keys.add(_GL_PLOT_KEY)
    chosen = [k for k in nutrients if k in valid_keys][:MAX_PLOT_NUTRIENTS]

    all_dates = sorted(r["meal_date"] for r in _db.meal_dates_with_bcp(conn, limit=1_000_000))

    if rolling:
        anchor_date = (_db.last_complete_meal_date(conn)
                       or (datetime.date.today() - datetime.timedelta(days=1)).isoformat())

    try:
        days_back_n = int(days_back) if days_back else None
    except ValueError:
        days_back_n = None

    if days_back_n and days_back_n > 0:
        anchor = anchor_date or (all_dates[-1] if all_dates else datetime.date.today().isoformat())
        anchor_d = datetime.date.fromisoformat(anchor)
        start_d = anchor_d - datetime.timedelta(days=days_back_n - 1)
        dates = [d for d in all_dates if start_d.isoformat() <= d <= anchor_d.isoformat()]
    else:
        anchor = anchor_date or (all_dates[-1] if all_dates else "")
        dates = all_dates
        if rolling:
            dates = [d for d in dates if d <= anchor]

    return chosen, dates, anchor


def _plot_variance(values: list[float]) -> float:
    vals = [v for v in values if not math.isnan(v)]
    if len(vals) < 2:
        return 0.0
    m = sum(vals) / len(vals)
    return sum((v - m) ** 2 for v in vals) / len(vals)


def _plot_stdev(values: list[float]) -> float:
    return math.sqrt(_plot_variance(values))


def _default_plot_scale_factor(series: list[dict]) -> float:
    """Auto scale factor: the most-variable series' standard deviation
    divided by the least-variable series'. Dividing the more-variable
    series' values by this factor brings its spread down to roughly match
    the smallest, so neither a small-scale nutrient (e.g. Protein) nor a
    large-scale one (e.g. Carbohydrate) flattens into a barely-visible line
    next to the other. This is the Nutrient Plot page's "Scale factor"
    field default — the user can type their own instead."""
    if len(series) < 2:
        return 1.0
    stds = [_plot_stdev(s["y"]) for s in series]
    positive = [v for v in stds if v > 0]
    if len(positive) < 2:
        return 1.0
    return round(max(positive) / min(positive), 1)


def _fmt_plot_factor(factor: float) -> str:
    return str(int(factor)) if factor == int(factor) else f"{factor:g}"


def _parse_plot_factor(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if v > 0 else None


def _apply_plot_scale_factor(series: list[dict], factor: float) -> list[dict]:
    """Step 1. Divide every series except the least-variable one (the
    reference — left at its natural scale) by `factor`, noting it in that
    series' own legend label. See _default_plot_scale_factor for the auto
    default. A single shared factor can't perfectly equalize more than two
    series at once — see _default_individual_factors (step 2) for the
    per-nutrient top-up this sets up for."""
    if len(series) < 2 or not factor or factor == 1:
        return series
    stds = [_plot_stdev(s["y"]) for s in series]
    reference_i = stds.index(min(stds))
    scaled = []
    for i, s in enumerate(series):
        if i == reference_i:
            scaled.append(s)
        else:
            new_s = {**s, "y": [v / factor for v in s["y"]],
                      "label": f"{s['label']} ÷{_fmt_plot_factor(factor)}", "scaled": True}
            if s.get("goal") is not None:
                new_s["goal"] = s["goal"] / factor
            if s.get("limit") is not None:
                new_s["limit"] = s["limit"] / factor
            scaled.append(new_s)
    return scaled


def _default_individual_factors(series: list[dict]) -> dict[str, float]:
    """Step 2, run after step 1's global factor is already applied. A
    single shared factor can still leave one nutrient nearly flat if its
    own variance is far below the plot's most-variable nutrient — dividing
    two things down to roughly the same level doesn't help a third that's
    smaller than both. Set a variance floor at 25% of the largest variance
    among the (already step-1-scaled) series; any series still under it
    gets its own individual multiplier on top, to bring its variance up to
    that floor. Returns {nutrient_key: multiplier} — 1.0 where no boost is
    needed. This is each nutrient's own "factor_<key>" field default on the
    Nutrient Plot page; the user can type their own instead."""
    variances = {s["key"]: _plot_variance(s["y"]) for s in series}
    max_var = max(variances.values()) if variances else 0.0
    floor = 0.25 * max_var
    factors = {}
    for key, v in variances.items():
        factors[key] = round(math.sqrt(floor / v), 1) if 0 < v < floor else 1.0
    return factors


def _apply_individual_factors(series: list[dict], factors: dict[str, float]) -> list[dict]:
    """Step 2's application: multiply each series by its own factor (see
    _default_individual_factors) on top of whatever step 1 already did to
    it. A multiplier > 1 boosts an otherwise-flat nutrient's visible
    variability; noted in its legend label alongside any step-1 note."""
    out = []
    for s in series:
        k = factors.get(s["key"], 1.0)
        if not k or k == 1.0:
            out.append(s)
        else:
            new_s = {**s, "y": [v * k for v in s["y"]],
                      "label": f"{s['label']} ×{_fmt_plot_factor(k)}", "scaled": True}
            if s.get("goal") is not None:
                new_s["goal"] = s["goal"] * k
            if s.get("limit") is not None:
                new_s["limit"] = s["limit"] * k
            out.append(new_s)
    return out


def _nutrient_plot_factor_params(query_params, chosen: list[str]) -> dict[str, str]:
    """Raw (unparsed) factor_<key> query values actually present, keyed by
    nutrient key — used both to resolve step 2's effective per-nutrient
    factors and to prefill the plot page's per-nutrient input fields."""
    return {k: query_params.get(f"factor_{k}", "") for k in chosen}


def _resolve_highlight(chosen: list[str], highlight: str | None) -> str | None:
    """Which chosen nutrient draws highlighted (fixed red and solid in
    color mode; the one solid line, everything else dashed, in grayscale
    mode). Defaults to Day DCP when it's among the chosen nutrients;
    otherwise no forced highlight — every series just auto-cycles."""
    if highlight and highlight in chosen:
        return highlight
    return _DCP_PLOT_KEY if _DCP_PLOT_KEY in chosen else None


def _nutrient_plot_raw_series(conn, chosen: list[str], dates: list[str],
                               highlight_key: str | None) -> list[dict]:
    from numa_app.services.meal_list_columns import day_nutrient_values

    plain_keys = [k for k in chosen if k not in (_DCP_PLOT_KEY, _GL_PLOT_KEY)]
    day_values = {d: day_nutrient_values(conn, d, plain_keys) for d in dates} if plain_keys else {}
    dcp_by_date: dict[str, float | None] = {}
    if _DCP_PLOT_KEY in chosen:
        dcp_by_date = {r["meal_date"]: r["day_bcp"] for r in _db.meal_dates_with_bcp(conn, limit=1_000_000)}
    # GL plots partial days too (day_gl_plot_values), unlike GL averages.
    gl_by_date = day_gl_plot_values(conn, dates) if _GL_PLOT_KEY in chosen else {}

    series = []
    for key in chosen:
        y = []
        for d in dates:
            if key == _DCP_PLOT_KEY:
                v = dcp_by_date.get(d)
            elif key == _GL_PLOT_KEY:
                v = gl_by_date.get(d, (None, False))[0]
            else:
                v = day_values[d][key]
            y.append(float(v) if v is not None else float("nan"))
        s = {"key": key, "x": dates, "y": y, "label": _plot_label_for(key)}
        if key == _GL_PLOT_KEY:
            s["partial_dates"] = {d for d, (v, partial) in gl_by_date.items() if partial}
            s["thin_dates"] = {d for d, (v, _p) in gl_by_date.items() if v is None}
        if key == highlight_key:
            s["color"] = _HIGHLIGHT_COLOR
            s["highlight"] = True
        series.append(s)
    return series


_NUTRIENT_PLOT_GOAL_SUBTITLE = "(Dashed lines indicate profile goal levels)"
_NUTRIENT_PLOT_LIMIT_SUBTITLE = "(Dotted lines indicate maximum limit levels)"
_NUTRIENT_PLOT_GOAL_AND_LIMIT_SUBTITLE = (
    "(Dashed lines indicate profile goal levels; dotted lines indicate maximum limit levels)"
)


def _plot_legend_pos(value: str | None) -> str:
    """Sanitize the Nutrient Plot legend-placement param to one of
    plotting.LEGEND_POSITIONS. Anything unrecognized (including a hand-edited
    or stale querystring) falls back to "auto", which lets plotting.py pick
    top while the legend fits one row and right once it would wrap."""
    from numa_app.services.plotting import LEGEND_POSITIONS
    cleaned = (value or "auto").strip().lower()
    return cleaned if cleaned in LEGEND_POSITIONS else "auto"


def _nutrient_plot_goal(profile, diet_pref: str, key: str) -> float | None:
    """The single reference value a Nutrient Plot dashed goal line marks for
    one chosen nutrient key, from the currently-active profile (a flat
    reference line isn't meaningfully "per logged day", so this doesn't use
    day_profile's per-date pinned profile the way DCP scoring does). Prefers
    a user-configured Optimal target (profile.compute_optimal) over the
    built-in RDA/AI/limit (profile.compute_rda) when both exist — Optimal is
    the value the user deliberately chose to aim for instead. Returns None
    when no profile is set or the nutrient has neither."""
    if profile is None or key == _GL_PLOT_KEY:
        return None
    if key == _DCP_PLOT_KEY:
        rda = _profile.compute_rda(profile, diet_pref=diet_pref)
        entry = rda.get("protein_g")
        return entry[0] if entry else None
    optimal = _profile.compute_optimal(profile).get(key)
    if optimal:
        return optimal[0]
    rda_entry = _profile.compute_rda(profile, diet_pref=diet_pref).get(key)
    return rda_entry[0] if rda_entry else None


def _nutrient_plot_add_goals(series: list[dict], profile, diet_pref: str) -> list[dict]:
    """Attach each series' flat goal value (see _nutrient_plot_goal) under
    its "goal" key. plotting.line_plot_image draws the dashed reference
    line in whatever color that series' data line ends up in (explicit or
    auto-assigned), so the two always match without this needing to know
    the plot's color-assignment order itself."""
    return [({**s, "goal": goal} if (goal := _nutrient_plot_goal(profile, diet_pref, s["key"])) is not None else s)
            for s in series]


def _nutrient_plot_limit(profile, key: str) -> float | None:
    """The max-limit reference value a Nutrient Plot dotted line marks for
    one chosen nutrient key — profile.get_max_limits() (built-in Tolerable
    Upper Intake Levels merged with the user's own configured caps). None
    for the DCP pseudo-key and for any nutrient with no established/
    user-set limit."""
    if profile is None or key in (_DCP_PLOT_KEY, _GL_PLOT_KEY):
        return None
    return _profile.get_max_limits(profile).get(key)


def _nutrient_plot_add_limits(series: list[dict], profile) -> list[dict]:
    """Attach each series' flat max-limit value (see _nutrient_plot_limit)
    under its "limit" key, drawn as a dotted reference line — distinct from
    the dashed "goal" line so a nutrient with both stays readable as two
    different kinds of reference."""
    return [({**s, "limit": limit} if (limit := _nutrient_plot_limit(profile, s["key"])) is not None else s)
            for s in series]


DEFAULT_SMOOTHING_DAYS = 3


def _nutrient_plot_add_smoothing_note(subtitle: str, window: int) -> str:
    """Append "Data smoothed over N days." inside the plot subtitle's
    parentheses (or as the whole subtitle when there's no goal/limit line
    text). A window of 0 or 1 means no smoothing, so no note."""
    if window <= 1:
        return subtitle
    note = f"Data smoothed over {window} days."
    if not subtitle:
        return f"({note})"
    return f"{subtitle[:-1]}. {note})"


def _parse_smoothing_window(raw: str | None) -> int:
    """Smoothing window in days. Missing/blank/invalid falls back to the
    3-day default (the plot page always pre-fills the field with a concrete
    number, so blank only really happens on a bare first visit); 0 or 1
    means no smoothing — the original, unsmoothed data."""
    if raw is None:
        return DEFAULT_SMOOTHING_DAYS
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_SMOOTHING_DAYS
    return max(n, 0)


def _apply_smoothing(series: list[dict], window: int) -> list[dict]:
    """Trailing moving average over the points that HAVE data: each point
    becomes the average of itself and the (window - 1) data points before
    it, however far back they are, as if the missing days (nan) weren't
    there (owner's choice, 2026-10-04: a gap shouldn't shrink the average).
    Fewer at the very start of the series. A missing point stays missing.
    window <= 1 returns the series unchanged. Runs before the scale factor
    steps, so scaling is calibrated to what's actually displayed."""
    if window <= 1:
        return series
    smoothed = []
    for s in series:
        y = s["y"]
        new_y, seen = [], []
        for v in y:
            if math.isnan(v):
                new_y.append(float("nan"))
                continue
            seen.append(v)
            chunk = seen[-window:]
            new_y.append(sum(chunk) / len(chunk))
        smoothed.append({**s, "y": new_y})
    return smoothed


_GENERIC_PLOT_YLABEL = "Value (see legend for units)"


def _nutrient_plot_ylabel(chosen: list[str], series: list[dict]) -> str:
    # A single shared unit is only a meaningful axis label if nothing was
    # rescaled — a rescaled series is no longer in that unit, even though
    # every chosen nutrient nominally shares it (e.g. Fiber (g) plotted
    # alongside a much larger Total Fat (g) that got divided down).
    if any(s.get("scaled") for s in series):
        return _GENERIC_PLOT_YLABEL
    units = {unit for key, _label, unit in _usda.NUTRIENT_MAP.values() if key in chosen}
    if _DCP_PLOT_KEY in chosen:
        units.add("g")
    if _GL_PLOT_KEY in chosen:
        units.add("")   # unitless — forces the generic label unless GL is alone
    return units.pop() if len(units) == 1 and units != {""} else _GENERIC_PLOT_YLABEL


def _nutrient_plot_default_title(dates: list[str]) -> str:
    return f"Key nutrients consumed, {dates[0]} to {dates[-1]}" if dates else "Key nutrients consumed"


_AUTO_PLOT_TITLE_RE = re.compile(r"^Key nutrients consumed(, \d{4}-\d{2}-\d{2} to \d{4}-\d{2}-\d{2})?$")


def _user_plot_title(title: str | None) -> str | None:
    """A title the user actually typed, as distinct from a `title=` param
    that merely looks like NuMa's own auto-generated one (with some date
    range baked in) — e.g. one echoed back by a stale bookmark, an old saved
    Home-page link, or a resubmitted form. Treating any auto-shaped title as
    "none" here means the date range in it always tracks the plot's current
    range instead of freezing at whatever range was in effect when that
    exact title text first got captured somewhere (a bookmark, a saved
    querystring, ...)."""
    stripped = title.strip() if title else ""
    if not stripped or _AUTO_PLOT_TITLE_RE.match(stripped):
        return None
    return stripped


def _smoothing_lead_dates(conn, first_date: str, window: int, skip: set[str]) -> list[str]:
    """Up to (window - 1) logged dates before the plot's first date (minus
    `skip`): read for the trailing average of the first points plotted,
    never drawn."""
    if window <= 1 or not first_date:
        return []
    earlier = sorted(r["meal_date"] for r in _db.meal_dates_with_bcp(conn, limit=1_000_000)
                     if r["meal_date"] < first_date and r["meal_date"] not in skip)
    return earlier[-(window - 1):]


def _plot_days(conn, dates: list[str], rolling: bool) -> tuple[list[str], list[str], int]:
    """(data_dates, axis_dates, skipped_incomplete) for a plot of the logged
    `dates`. In "always end on the last complete day" mode, a day with a meal
    not marked complete is left out like a day with nothing logged, so a
    partly logged day can't drag the line down; otherwise incomplete days
    are plotted at what's logged (owner's choice, 2026-10-04, "for now").
    The axis runs over every calendar day from the first data day to the
    last, so each missing day shows as a break in the line."""
    skip = _db.meal_dates_with_incomplete(conn) if rolling else set()
    data_dates = [d for d in dates if d not in skip]
    if not data_dates:
        return [], [], len(dates)
    first = datetime.date.fromisoformat(data_dates[0])
    last = datetime.date.fromisoformat(data_dates[-1])
    axis = [(first + datetime.timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    return data_dates, axis, len(dates) - len(data_dates)


def _smoothing_info(window: int, lead: list[str], data_dates: list[str], axis: list[str],
                    skipped_incomplete: int = 0) -> dict:
    """What the notes under a plot say (_smoothing_note.html): the window,
    how many earlier logged days were borrowed (lead_days, from lead_from),
    how many of the first plotted points still average over fewer days
    because that many earlier days don't exist (short), how many calendar
    days in the plotted span have no data (gap_days, breaks in the line)
    and how many logged days were left out for a meal not marked complete
    (skipped_incomplete)."""
    short = max(0, window - 1 - len(lead)) if window > 1 else 0
    return {"window": window, "lead_days": len(lead), "lead_from": lead[0] if lead else None,
            "short": min(short, len(data_dates)), "plotted_days": len(data_dates),
            "gap_days": len(axis) - len(data_dates), "skipped_incomplete": skipped_incomplete}


def _smoothed_plot_series(conn, chosen: list[str], dates: list[str], highlight_key: str | None,
                          window: int, rolling: bool = False) -> tuple[list[dict], dict]:
    """The plot's series over a calendar-day axis, missing days as nan (a
    break in the line), smoothed with a trailing average over the days that
    have data (_apply_smoothing), reaching back into the logged days BEFORE
    the plot's first date so the first points are averaged over as many
    days as the rest (when that many exist). Returns (series, _smoothing_info)."""
    data_dates, axis, skipped = _plot_days(conn, dates, rolling)
    if not data_dates:
        return [], _smoothing_info(window, [], [], [], skipped)
    skip = _db.meal_dates_with_incomplete(conn) if rolling else set()
    lead = _smoothing_lead_dates(conn, data_dates[0], window, skip)
    series = _apply_smoothing(_nutrient_plot_raw_series(conn, chosen, lead + data_dates, highlight_key), window)
    out = []
    info = _smoothing_info(window, lead, data_dates, axis, skipped)
    for s in series:
        by_date = dict(zip(lead + data_dates, s["y"]))
        y = [by_date.get(d, float("nan")) for d in axis]
        new_s = {k: v for k, v in s.items() if k not in ("partial_dates", "thin_dates")}
        new_s.update({"x": axis, "y": y})
        if "partial_dates" in s:
            # Day GL: a point for a day that is only partly annotated draws
            # hollow (plotting.line_plot_image's "hollow"), and the legend
            # says so, since the image also appears on Home and in print.
            hollow = [d in s["partial_dates"] and not math.isnan(v) for d, v in zip(axis, y)]
            if any(hollow):
                new_s["hollow"] = hollow
                new_s["label"] = f"{s['label']} (hollow = partial)"
            info["gl_partial_days"] = sum(1 for d in data_dates if d in s["partial_dates"])
            info["gl_thin_days"] = sum(1 for d in data_dates if d in s["thin_dates"])
            info["gl_min_coverage"] = PLOT_MIN_GL_COVERAGE_PCT
        out.append(new_s)
    # A chosen series with no point at all would otherwise just be missing
    # from the plot, with nothing saying why.
    info["empty_series"] = [s["label"] for s in out if all(math.isnan(v) for v in s["y"])]
    return out, info


def _nutrient_plot_qs(chosen: list[str], days_back: str | None, anchor: str | None,
                       scale_factor: str | None, title: str | None,
                       highlight: str | None, grayscale: bool, smoothing: int,
                       nutrient_factors: dict[str, str] | None = None,
                       rolling: bool = False, legend: str = "auto") -> str:
    from urllib.parse import urlencode
    params = [("nutrients", k) for k in chosen]
    if days_back:
        params.append(("days_back", days_back))
        if anchor and not rolling:
            params.append(("anchor_date", anchor))
    if rolling:
        params.append(("rolling", "1"))
    if scale_factor:
        params.append(("scale_factor", scale_factor))
    if title:
        params.append(("title", title))
    if highlight:
        params.append(("highlight", highlight))
    if grayscale:
        params.append(("grayscale", "1"))
    # Omitted entirely while the legend placement is left on "auto", so a
    # home_nutrient_plot_qs saved before this option existed still matches
    # the qs recomputed for the same view (is_home_plot compares the two
    # with ==, and an unconditional param would make every saved plot read
    # as "not the Home page one" the first time it was reloaded).
    if legend != "auto":
        params.append(("legend", legend))
    params.append(("smoothing", str(smoothing)))
    for key, val in (nutrient_factors or {}).items():
        if val:
            params.append((f"factor_{key}", val))
    return urlencode(params)


@app.get("/summary/nutrient-plot", response_class=HTMLResponse)
def nutrient_plot_page(
    request: Request,
    nutrients: list[str] = Query([]),
    days_back: str | None = Query(None),
    anchor_date: str | None = Query(None),
    scale_factor: str | None = Query(None),
    title: str | None = Query(None),
    highlight: str | None = Query(None),
    grayscale: bool = Query(False),
    legend: str = Query("auto"),
    smoothing: str | None = Query(None),
    rolling: bool = Query(False),
    submitted: bool = Query(False),
):
    """Line plot of one or more Daily Summary nutrients over a chosen set of
    days — reuses the same per-day nutrient totals as the Recent Days table
    and the extra-column picker (numa_app.services.meal_list_columns).

    A genuinely fresh landing here (no `submitted` marker — see the form's
    hidden field) with nothing picked yet redirects to whatever's currently
    saved as the Home page plot, if any, instead of always rendering blank.
    Otherwise the page looked "unset" on every visit even with a Home page
    plot active, which also hid the "Show on Home page" toggle entirely
    (it only renders once something's actually plotted) while still
    showing the "a different plot is on the Home page" warning -- true of
    literally every fresh visit, not just an actual mismatch. A real
    "submitted this form with everything unchecked" request is left alone,
    since that's a deliberate empty view, not a fresh landing."""
    if not submitted and not nutrients:
        prefs = _load_prefs_file()
        if prefs.get("home_nutrient_plot_enabled") and prefs.get("home_nutrient_plot_qs"):
            return RedirectResponse(f"/summary/nutrient-plot?{prefs['home_nutrient_plot_qs']}", status_code=303)

    from numa_app.services.meal_list_columns import plot_nutrient_choices

    smoothing_n = _parse_smoothing_window(smoothing)

    with _db.get_db() as conn:
        chosen, dates, anchor = _nutrient_plot_params(conn, nutrients, days_back, anchor_date, rolling=rolling)
        has_plot = bool(chosen) and bool(dates)
        highlight_key = _resolve_highlight(chosen, highlight) if has_plot else None
        raw_series, smoothing_info = (_smoothed_plot_series(conn, chosen, dates, highlight_key, smoothing_n,
                                                            rolling=rolling)
                                      if has_plot else ([], _smoothing_info(smoothing_n, [], [], [])))
        # Every day in range left out (all have an incomplete meal, in
        # "always end on the last complete day" mode): keep the page's plot
        # controls, so that mode can be switched off, and say why instead of
        # drawing an empty plot.
        plot_empty = has_plot and not raw_series

    # scale_factor (step 1) is a "blank means auto" field, same convention
    # as Days back above it: the input's own value stays empty unless the
    # user actually typed an override, so the field re-syncs to a freshly
    # computed default (e.g. after changing which nutrients/days are
    # plotted) instead of echoing back a stale number forever. The
    # placeholder shows what "blank" currently resolves to. Step 2's
    # per-nutrient factor_<key> fields follow the identical convention.
    user_factor = _parse_plot_factor(scale_factor)
    default_factor = _default_plot_scale_factor(raw_series) if raw_series else None
    effective_factor = user_factor or default_factor or 1.0
    factor_str = _fmt_plot_factor(effective_factor)
    step1_series = _apply_plot_scale_factor(raw_series, effective_factor) if raw_series else []

    raw_factor_params = _nutrient_plot_factor_params(request.query_params, chosen)
    auto_individual = _default_individual_factors(step1_series) if step1_series else {}
    effective_individual = {
        k: (_parse_plot_factor(raw_factor_params.get(k)) or auto_individual.get(k, 1.0))
        for k in chosen
    }
    individual_factor_strs = {k: _fmt_plot_factor(v) for k, v in effective_individual.items()}

    # "blank means auto" convention, same as scale_factor above: only persist
    # a title in the qs when the user actually typed one, so an auto-generated
    # title (which embeds the date range) keeps recomputing itself — with the
    # current dates — on every reload instead of freezing at whatever range
    # was in effect the first time the qs was saved (e.g. when "Roll to last
    # complete day" was turned on).
    user_title = _user_plot_title(title)
    effective_title = user_title or _nutrient_plot_default_title(dates)

    # Same "blank means auto" convention applied to what gets persisted: only
    # bake a scale factor into qs when the user actually set one, so an
    # auto-computed default (which drifts as new meals get logged) can't
    # desync qs from a previously-saved home_nutrient_plot_qs and make the
    # "Show on Home page" checkbox read as unchecked even though the plot is
    # still showing there.
    legend_pos = _plot_legend_pos(legend)
    qs_scale_factor = scale_factor if user_factor else None
    qs_individual_factors = {k: v for k, v in raw_factor_params.items() if _parse_plot_factor(v)}

    qs = (_nutrient_plot_qs(chosen, days_back, anchor, qs_scale_factor, user_title,
                             highlight_key, grayscale, smoothing_n, qs_individual_factors,
                             rolling=rolling, legend=legend_pos)
          if has_plot else "")

    available = [(_DCP_PLOT_KEY, _DCP_PLOT_LABEL)] + ([(_GL_PLOT_KEY, _GL_PLOT_LABEL)] if _track_gl() else []) + [
        (k, lbl) for k, lbl in plot_nutrient_choices() if k not in _hidden_nutrients()]
    available_dicts = [{"key": k, "label": lbl} for k, lbl in available]
    # Split into 2 columns for the checklist (was 3 — narrowed so the
    # checklist box leaves enough width for the Days back/Highlight/Plot
    # options to sit beside it instead of wrapping below it), filled
    # top-to-bottom left-to-right (item 1..k in column 1, k+1..2k in column
    # 2, ...) rather than round-robin, so each column reads as a contiguous
    # chunk of the list.
    _col_size = -(-len(available_dicts) // 2)  # ceil
    available_nutrient_columns = [available_dicts[i:i + _col_size] for i in range(0, len(available_dicts), _col_size)]
    nutrient_factor_rows = [{
        "key":         k,
        "label":       _plot_label_for(k),
        "value":       raw_factor_params.get(k, ""),
        "placeholder": _fmt_plot_factor(auto_individual.get(k, 1.0)),
    } for k in chosen]

    prefs = _load_prefs_file()
    home_plot_enabled = bool(prefs.get("home_nutrient_plot_enabled"))
    # While a plot is on the Home page, it follows whatever is plotted here:
    # any change made on this page is saved as the Home page plot too, so the
    # two never drift apart. (Turning "Show on Home page" off stops this.)
    if has_plot and home_plot_enabled and prefs.get("home_nutrient_plot_qs") != qs:
        _save_prefs_file({"home_nutrient_plot_qs": qs})
        prefs["home_nutrient_plot_qs"] = qs
    is_home_plot = bool(has_plot and home_plot_enabled and prefs.get("home_nutrient_plot_qs") == qs)
    # True when some (possibly different, e.g. stale from before a qs-format
    # change, or just a different nutrient/range selection) plot is enabled
    # on the Home page but doesn't match what's on screen right now — the
    # "Show on Home page" checkbox can only reflect an exact match (checking
    # it always saves *this* view, so it must stay unchecked rather than lie
    # about a different one being shown), which would otherwise leave no way
    # to turn the Home page plot off from here at all.
    home_plot_enabled_elsewhere = home_plot_enabled and not is_home_plot

    return templates.TemplateResponse(request, "nutrient_plot.html", {
        "available_nutrients": available_dicts,
        "available_nutrient_columns": available_nutrient_columns,
        "chosen":     chosen,
        "days_back":  days_back or "",
        "anchor_date": anchor,
        "dates":      dates,
        "plot_first": raw_series[0]["x"][0] if raw_series else "",
        "plot_last":  raw_series[0]["x"][-1] if raw_series else "",
        "has_plot":   has_plot,
        "plot_empty": plot_empty,
        "qs":         qs,
        "is_home_plot": is_home_plot,
        "max_nutrients": MAX_PLOT_NUTRIENTS,
        "scale_factor": scale_factor if user_factor else "",
        "scale_factor_placeholder": _fmt_plot_factor(default_factor) if default_factor else "auto",
        "nutrient_factor_rows": nutrient_factor_rows,
        "title":      user_title or "",
        "title_placeholder": effective_title,
        "highlight":  highlight_key,
        "grayscale":  grayscale,
        "legend_pos": legend_pos,
        "smoothing":  smoothing_n,
        "smoothing_info": smoothing_info,
        "rolling":    rolling,
        "home_plot_enabled_elsewhere": home_plot_enabled_elsewhere,
    })


@app.post("/summary/nutrient-plot/home-pref")
def nutrient_plot_home_pref(qs: str = Form(default=""), enabled: str | None = Form(None),
                                   rolling: str | None = Form(None)):
    """"Show this plot on the Home page" toggle on the Nutrient Plot page —
    stores the full plot querystring in prefs.json so index() can reuse it
    (server-rendered; the home page has no client JS state of its own to
    read a browser-stored preference from). The "always end on the last
    complete day" checkbox sits alongside it: checking it strips any frozen
    anchor_date from the stored querystring and adds rolling=1, so every
    future render (including the Home page's) recomputes the end date as
    the most recent day whose meals are all marked complete (see
    _nutrient_plot_params/_db.last_complete_meal_date) instead of replaying
    whatever date was current when this was saved. When that checkbox is NOT
    checked, anchor_date must be left alone
    — stripping it unconditionally used to silently drop a deliberately-set
    fixed "Ending on" date, making the plot fall back to the most-recent-
    logged-day default (which drifts forward on its own too) even though
    rolling was off, and then making this same checkbox read as unchecked on
    the very next reload since the freshly recomputed qs re-embeds that
    resolved date explicitly while the saved one omitted it."""
    from urllib.parse import parse_qsl, urlencode
    if rolling:
        params = [(k, v) for k, v in parse_qsl(qs) if k not in ("anchor_date", "rolling")]
        # Match _nutrient_plot_qs()'s canonical ordering (rolling sits right
        # after days_back/anchor_date, before scale_factor/title/highlight/...)
        # so the saved qs string is byte-for-byte identical to the qs the next
        # page render recomputes — is_home_plot compares them with `==`, and
        # appending rolling at the end instead used to desync the two the
        # moment any later param (highlight, smoothing, ...) was present,
        # making "Show on Home page" read as unchecked right after saving it.
        insert_at = next((i + 1 for i, (k, _) in enumerate(params) if k == "days_back"), len(params))
        params.insert(insert_at, ("rolling", "1"))
    else:
        params = [(k, v) for k, v in parse_qsl(qs) if k != "rolling"]
    final_qs = urlencode(params)
    if enabled:
        _save_prefs_file({"home_nutrient_plot_qs": final_qs, "home_nutrient_plot_enabled": True})
    else:
        _save_prefs_file({"home_nutrient_plot_enabled": False})
    return RedirectResponse(f"/summary/nutrient-plot?{final_qs}", status_code=303)


@app.get("/summary/nutrient-plot/image")
def nutrient_plot_image(
    request: Request,
    nutrients: list[str] = Query([]),
    days_back: str | None = Query(None),
    anchor_date: str | None = Query(None),
    scale_factor: str | None = Query(None),
    title: str | None = Query(None),
    highlight: str | None = Query(None),
    grayscale: bool = Query(False),
    legend: str = Query("auto"),
    smoothing: str | None = Query(None),
    fmt: str = Query("png"),
    download: bool = Query(False),
    rolling: bool = Query(False),
    narrow: bool = Query(False),
):
    from numa_app.services.plotting import line_plot_image

    image_format = "svg" if fmt == "svg" else "png"

    with _db.get_db() as conn:
        chosen, dates, _anchor = _nutrient_plot_params(conn, nutrients, days_back, anchor_date, rolling=rolling)
        if not chosen or not dates:
            raise HTTPException(status_code=404, detail="No nutrients or days selected")
        highlight_key = _resolve_highlight(chosen, highlight)
        smoothing_n = _parse_smoothing_window(smoothing)
        raw_series, _info = _smoothed_plot_series(conn, chosen, dates, highlight_key,
                                                  smoothing_n, rolling=rolling)
        if not raw_series:
            raise HTTPException(status_code=404, detail="No days with data in range")

    profile = _profile.load_profile()
    raw_series = _nutrient_plot_add_goals(raw_series, profile, _current_diet_pref())
    raw_series = _nutrient_plot_add_limits(raw_series, profile)

    factor = _parse_plot_factor(scale_factor) or _default_plot_scale_factor(raw_series)
    step1_series = _apply_plot_scale_factor(raw_series, factor)

    raw_factor_params = _nutrient_plot_factor_params(request.query_params, chosen)
    auto_individual = _default_individual_factors(step1_series)
    effective_individual = {
        k: (_parse_plot_factor(raw_factor_params.get(k)) or auto_individual.get(k, 1.0))
        for k in chosen
    }
    series = _apply_individual_factors(step1_series, effective_individual)

    plot_title = _user_plot_title(title) or _nutrient_plot_default_title(dates)
    plot_ylabel = _nutrient_plot_ylabel(chosen, series)
    has_goal = any(s.get("goal") is not None for s in series)
    has_limit = any(s.get("limit") is not None for s in series)
    if has_goal and has_limit:
        plot_subtitle = _NUTRIENT_PLOT_GOAL_AND_LIMIT_SUBTITLE
    elif has_goal:
        plot_subtitle = _NUTRIENT_PLOT_GOAL_SUBTITLE
    elif has_limit:
        plot_subtitle = _NUTRIENT_PLOT_LIMIT_SUBTITLE
    else:
        plot_subtitle = ""
    plot_subtitle = _nutrient_plot_add_smoothing_note(plot_subtitle, smoothing_n)

    image_bytes = line_plot_image(series, xlabel="Date", ylabel=plot_ylabel,
                                   title=plot_title, subtitle=plot_subtitle,
                                   image_format=image_format, grayscale=grayscale,
                                   hide_y_values=(plot_ylabel == _GENERIC_PLOT_YLABEL),
                                   legend_pos=_plot_legend_pos(legend), narrow=narrow)
    media_type = "image/svg+xml" if image_format == "svg" else "image/png"
    headers = ({"Content-Disposition": f'attachment; filename="numa-nutrient-plot.{image_format}"'}
               if download else {})
    return Response(content=image_bytes, media_type=media_type, headers=headers)


@app.get("/summary/nutrient-plot/print", response_class=HTMLResponse)
def nutrient_plot_print(
    request: Request,
    nutrients: list[str] = Query([]),
    days_back: str | None = Query(None),
    anchor_date: str | None = Query(None),
    scale_factor: str | None = Query(None),
    title: str | None = Query(None),
    highlight: str | None = Query(None),
    grayscale: bool = Query(False),
    legend: str = Query("auto"),
    smoothing: str | None = Query(None),
    rolling: bool = Query(False),
):
    with _db.get_db() as conn:
        chosen, dates, anchor = _nutrient_plot_params(conn, nutrients, days_back, anchor_date, rolling=rolling)
    if not chosen or not dates:
        return RedirectResponse("/summary/nutrient-plot", status_code=303)

    highlight_key = _resolve_highlight(chosen, highlight)
    raw_factor_params = _nutrient_plot_factor_params(request.query_params, chosen)
    user_title = _user_plot_title(title)
    effective_title = user_title or _nutrient_plot_default_title(dates)
    # Only persist a user-typed title into qs (same "blank means auto"
    # convention as the main nutrient-plot page) so following the "Back to
    # plot" link doesn't freeze the auto title at today's date range.
    qs = _nutrient_plot_qs(chosen, days_back, anchor, scale_factor, user_title,
                            highlight_key, grayscale, _parse_smoothing_window(smoothing), raw_factor_params,
                            rolling=rolling, legend=_plot_legend_pos(legend))

    return templates.TemplateResponse(request, "nutrient_plot_print.html", {
        "labels":     [_plot_label_for(k) for k in chosen],
        "start_date": dates[0],
        "end_date":   dates[-1],
        "title":      effective_title,
        "qs":         qs,
    })


def _build_day_rows(rows, conn) -> tuple[list[dict], list[dict], list[dict]]:
    """Recent-days sidebar rows: % goal read from the stored day_pct_goal
    (already scored against whichever profile was pinned to that date), plus
    that date's profile name and its own goal in grams — never a single
    page-wide profile/target, since different days can be pinned to
    different profiles with different targets. Also attaches the user's
    chosen extra nutrient columns (shared with Meals & Log), aggregated per
    day rather than per meal, plus the mandatory Protein column every Recent
    Days row always shows first. Every nutrient column (mandatory or picked)
    also gets a "% Goal" figure the same way — that date's own pinned
    profile's RDA/target/limit for that nutrient — stored per-row in
    pct_goal_map, keyed by nutrient key."""
    from numa_app.services.meal_list_columns import (
        saved_or_default as _saved_or_default_meal_nutrients, label_for as _meal_label_for, day_nutrient_values,
        day_nutrient_raw_totals, MANDATORY_DAY_COLUMNS, MANDATORY_DAY_KEYS,
    )
    show_profile = len(_profile.list_profiles()) > 1
    # Drop Protein if the user separately picked it as a Meals & Log column
    # (that picker still allows it) — Recent Days already shows it via its
    # own fixed column below, so it would otherwise appear twice. Calories/
    # Carbs/Fiber are no longer mandatory here, so they pass through
    # normally if picked (same as any other nutrient).
    nutrient_keys = [k for k in _saved_or_default_meal_nutrients(_load_prefs_file())
                     if k not in MANDATORY_DAY_KEYS]
    all_keys = MANDATORY_DAY_KEYS + nutrient_keys
    diet_pref = _current_diet_pref()
    day_complete_map = _db.day_completion_map(conn)
    gi_opt_out = _gi_opt_out()
    day_rows = []
    for r in rows:
        d = r["meal_date"]
        bcp = r["day_bcp"]
        profile_name = None
        if show_profile:
            dp = _db.day_profile_get(conn, d)
            profile_name = dp["profile_name"] if dp else None
        # Computed once per day and reused for both the Protein goal below
        # and every other nutrient column's % Goal — each day can be pinned
        # to a different profile, so this can't be hoisted out of the loop.
        day_profile_obj = _day_profile.get_profile_for_date(conn, d)
        rda = _profile.compute_rda(day_profile_obj, diet_pref=diet_pref) if day_profile_obj else None
        goal = rda.get("protein_g", (None,))[0] if rda else None
        raw_totals = day_nutrient_raw_totals(conn, d, all_keys) if rda else {}
        day_gl = None if gi_opt_out else _day_gl(conn, d)
        pct_goal_map = {}
        for key in all_keys:
            if not rda or key not in rda or key not in raw_totals:
                continue
            rda_val, rda_unit, rda_type = rda[key]
            if not rda_val or rda_val <= 0:
                continue
            pct = round(raw_totals[key] / rda_val * 100)
            pct_goal_map[key] = {
                "pct":  pct,
                "goal": f"{rda_val:.1f} {rda_unit}",
                "css":  ("" if key in (_water.WATER_KEY, _water.DRINKS_KEY)
                         and _water_capped(_profile.get_max_limits(day_profile_obj))
                         else _rda_css(pct, rda_type)),
            }
        day_rows.append({
            "meal_date":      d,
            "day_bcp":        round(bcp, 1) if bcp is not None else None,
            "goal":           round(goal, 0) if goal else None,
            "pct_goal":       r["day_pct_goal"],
            "profile_name":   profile_name,
            "day_complete":   day_complete_map.get(d, False),
            "mandatory_values": day_nutrient_values(conn, d, MANDATORY_DAY_KEYS),
            "nutrient_values": day_nutrient_values(conn, d, nutrient_keys),
            "pct_goal_map":   pct_goal_map,
            "day_gl":         day_gl,
            "day_gl_target":  _gl_target_status(day_gl["total"], day_gl["complete"],
                                                day_profile_obj.gl_day_target if day_profile_obj else None)
                              if day_gl else None,
        })
    mandatory_day_cols = [{"key": k, "label": lbl, "title": tip} for k, lbl, tip in MANDATORY_DAY_COLUMNS]
    return day_rows, [{"key": k, "label": _meal_label_for(k)} for k in nutrient_keys], mandatory_day_cols


@app.get("/summary", response_class=HTMLResponse)
def summary_index(request: Request):
    """Summary landing: recent-days table + links to the several-day tools."""
    with _db.get_db() as conn:
        rows = _db.meal_dates_with_bcp(conn, limit=30)
        day_rows, day_nutrient_cols, mandatory_day_cols = _build_day_rows(rows, conn)
        # Every meal holding a recipe entered at another serving weight
        # (any date, not only the days shown), for the box above the table
        # and a mark beside each affected day.
        weight_changes = [c for c in _serving_weight_changes(conn) if c["kind"] == "meal"]
    # One row per recipe in the box, its meals folded under it.
    by_recipe: dict[int, dict] = {}
    for c in weight_changes:
        g = by_recipe.setdefault(c["recipe_id"], {"recipe_id": c["recipe_id"], "recipe_name": c["recipe_name"],
                                                   "now_g": c["now_g"], "then": set(), "meals": []})
        g["then"].add(round(c["serving_grams"], 1))
        g["meals"].append(c)
    weight_groups = sorted(by_recipe.values(), key=lambda g: (-len(g["meals"]), g["recipe_name"].lower()))
    for g in weight_groups:
        g["then"] = sorted(g["then"])
        g["first"] = min(c["meal_date"] for c in g["meals"])
        g["last"] = max(c["meal_date"] for c in g["meals"])

    return templates.TemplateResponse(request, "summary.html", {
        "weight_changes": weight_changes,
        "weight_groups":  weight_groups,
        "weight_change_dates": {c["meal_date"] for c in weight_changes},
        "day_rows":       day_rows,
        "day_nutrient_cols": day_nutrient_cols,
        "mandatory_day_cols": mandatory_day_cols,
        "show_profile_col": len(_profile.list_profiles()) > 1,
        "show_gl_col":    _track_gl() and not _gi_opt_out(),
    })


@app.get("/summary/{meal_date}", response_class=HTMLResponse)
def summary_date(request: Request, meal_date: str, rank: str | None = None, top_n: str | None = None):
    """The Full Day page for a date, reached from Daily Summary — the same
    page as /meal/<id>/day (see _day_context)."""
    try:
        datetime.date.fromisoformat(meal_date)
    except ValueError:
        return RedirectResponse("/summary", status_code=303)
    ctx = _day_context(meal_date, rank=rank, top_n=top_n)
    return templates.TemplateResponse(request, "meal_day.html", ctx)


@app.get("/summary/{meal_date}/print", response_class=HTMLResponse)
def summary_date_print(
    request: Request,
    meal_date: str,
    sections: list[str] = Query(default=[]),
    sections_submitted: bool = Query(default=False),
    layout: str = Query(default=""),
    paper: str = Query(default=""),
    layout_submitted: bool = Query(default=False),
):
    ctx = _day_context(meal_date)
    if not ctx["meals"]:
        return RedirectResponse(f"/summary/{meal_date}", status_code=303)
    return _day_print_response(request, ctx, sections, sections_submitted, layout, paper, layout_submitted)


@app.post("/summary/{meal_date}/profile", response_class=RedirectResponse)
def summary_date_profile_override(meal_date: str, profile_name: str = Form(...)):
    """Reassign which profile meal_date is scored against."""
    with _db.get_db() as conn:
        _day_profile.set_day_profile_override(conn, meal_date, profile_name)
    _refresh_day_pct_goal(meal_date)
    return RedirectResponse(f"/summary/{meal_date}", status_code=303)


def _parse_id_list_tokens(raw: str) -> list[int]:
    """Parse a comma/space-separated list of IDs, with "N-M" range tokens
    expanded — shared by the meal-IDs and recipe-IDs selection boxes on the
    Food Use analysis pages."""
    ids: list[int] = []
    for token in re.split(r"[\s,]+", raw.strip()):
        if not token:
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", token)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo > hi:
                lo, hi = hi, lo
            ids.extend(range(lo, hi + 1))
            continue
        try:
            ids.append(int(token))
        except ValueError:
            pass
    return ids


def _iso_date(text: str) -> str | None:
    """A typed date as zero-padded YYYY-MM-DD, None if it isn't a real date.
    Padding matters: ranges are compared as text, and an unpadded "2026-6-1"
    sorts after "2026-10-06", which once silently flipped a range."""
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text.strip())
    if not m:
        return None
    try:
        return datetime.date(*map(int, m.groups())).isoformat()
    except ValueError:
        return None


def _parse_date_range_lines(raw: str) -> list[tuple[str, str]]:
    """Parse "YYYY-MM-DD:YYYY-MM-DD" lines (one per line) into (start, end)
    tuples, swapping a reversed pair — shared by the Food Use and What-if
    analysis pages. A bare "YYYY-MM-DD" line is a one-day range, so a set of
    separate dates needs no mode of its own. Month and day may be typed
    without a leading zero. Lines that aren't dates are skipped; see
    _bad_date_lines() to report them."""
    ranges: list[tuple[str, str]] = []
    for line in raw.splitlines():
        parts = line.split(":")
        if len(parts) > 2:
            continue
        dates = [_iso_date(p) for p in parts]
        if not all(dates):
            continue
        start, end = dates[0], dates[-1]
        if start > end:
            start, end = end, start
        ranges.append((start, end))
    return ranges


def _bad_date_lines(raw: str) -> list[str]:
    """Non-blank lines of a date box that _parse_date_range_lines() skipped."""
    return [line.strip() for line in (raw or "").splitlines()
            if line.strip() and not _parse_date_range_lines(line)]


def _item_code(e: dict) -> str:
    """A Food Use row's display code (U171477, R21, ...), "" if it has none."""
    classified = _classify_food_id(e["fdc_id"], e["recipe_id"] if e["kind"] == "recipe" else None)
    return classified[0] if classified else ""


def _food_use_recipe_parents(conn, recipe_id: int, cache: dict) -> dict[tuple, set[int]]:
    """Everything a recipe contains, at any depth, keyed as Food Use in
    Meals keys its rows ((fdc_id, "food") / ("recipe", id)), each mapped to
    the recipe(s) whose own ingredient list holds it -- the recipe to change
    to replace or remove it, since a meal-level change can't reach inside a
    recipe. cache is shared across one page's meals (recipe_id -> result)."""
    if recipe_id in cache:
        return cache[recipe_id]
    cache[recipe_id] = {}  # guards a recipe that (wrongly) contains itself
    out: dict[tuple, set[int]] = {}
    for ing in _db.recipe_get_ingredients(conn, recipe_id):
        if ing["ref_recipe_deleted"]:
            continue
        if ing["ref_recipe_id"]:
            out.setdefault(("recipe", ing["ref_recipe_id"]), set()).add(recipe_id)
            for key, parents in _food_use_recipe_parents(conn, ing["ref_recipe_id"], cache).items():
                out.setdefault(key, set()).update(parents)
        elif ing["fdc_id"] is not None:
            out.setdefault((ing["fdc_id"], "food"), set()).add(recipe_id)
    cache[recipe_id] = out
    return out


def _weekday_abbr(date_str: str) -> str:
    """"Mon", "Tue", ... for a YYYY-MM-DD date; "" if it isn't one."""
    try:
        return datetime.date.fromisoformat(str(date_str)[:10]).strftime("%a")
    except ValueError:
        return ""


def _resolve_meals_for_food_use(
    conn, mode: str, ranges_raw: str, meal_ids: str
) -> tuple[dict[int, dict], list[tuple[str, str]], list[int]]:
    """Resolve the mode="range"/"ids" selection on Food Use in Meals into the
    actual set of meals — shared by the analysis page itself and the
    substitution action, so a substitution always applies to exactly the
    meals currently on screen."""
    ranges = _parse_date_range_lines(ranges_raw) if mode == "range" else []
    requested_ids = _parse_id_list_tokens(meal_ids) if mode != "range" else []

    meals_by_id: dict[int, dict] = {}
    missing_ids: list[int] = []
    for start, end in ranges:
        for row in _db.meal_list_by_date_range(conn, start, end):
            meals_by_id[row["id"]] = dict(row)
    if requested_ids:
        found = _db.meal_list_by_ids(conn, requested_ids)
        found_ids = {row["id"] for row in found}
        missing_ids = [i for i in requested_ids if i not in found_ids]
        for row in found:
            meals_by_id[row["id"]] = dict(row)
    return meals_by_id, ranges, missing_ids


@app.get("/analysis/food-use", response_class=HTMLResponse)
def analysis_food_use(
    request: Request,
    mode: str = Query(default="range"),
    ranges_raw: str | None = Query(default=None),
    meal_ids: str = Query(default=""),
    protein_only: bool = Query(default=False),
    name_filter: str = Query(default="", alias="name"),
    whole_recipes: bool = Query(default=False),
    sort: str = Query(default="frequency"),
    substituted: int = Query(default=0),
    removed: int = Query(default=0),
    added: int = Query(default=0),
    error: str = Query(default=""),
    done: str = Query(default=""),
    action: str = Query(default="replace"),
    old_code: str = Query(default=""),
    new_code: str = Query(default=""),
    amount: str = Query(default=""),
    sub_kind: str = Query(default=""),
    sub_id: int | None = Query(default=None),
):
    """Food use in meals: frequency-of-use table across a chosen set of meals.

    mode selects EITHER date range(s) ("range") OR meal IDs ("ids") — never both.
    `name` (name_filter) then narrows the table to foods and recipes whose
    name contains every word typed, or to the one item with a typed code; it
    changes only which rows show, never the selection the counts and
    percentages are taken over (as on Food Use in Recipes).

    whole_recipes counts only what was logged straight onto each meal: a
    recipe as itself, not also its ingredients and sub-recipes (default off:
    recipes are broken into everything inside them).

    sub_kind/sub_id pre-fill the "Replace this" side of the substitute form —
    used to deep-link here from a delete-blocked message (Food Cache, Custom
    Food Profiles) with the blocking food already selected as the thing to
    replace, scoped to exactly the meals that were blocking the deletion.
    """
    if ranges_raw is None:
        today = datetime.date.today()
        ranges_raw = f"{today - datetime.timedelta(days=30)}:{today}"

    with _db.get_db() as conn:
        meals_by_id, ranges, missing_ids = _resolve_meals_for_food_use(conn, mode, ranges_raw, meal_ids)
    requested_ids = _parse_id_list_tokens(meal_ids) if mode != "range" else []

    agg: dict[tuple, dict] = {}
    parents_cache: dict[int, dict] = {}
    with _db.get_db() as conn:
        for meal_id, meal in meals_by_id.items():
            items = _db.meal_expand_food_items(conn, meal_id, expand=not whole_recipes)
            seen: set = set()
            for fdc_id, name, kind, has_protein, deleted, recipe_id in items:
                if fdc_id is not None:
                    key = (fdc_id, kind)
                elif recipe_id is not None:
                    key = (kind, recipe_id)
                else:
                    key = (kind, name)
                if key in seen:
                    continue
                seen.add(key)
                entry = agg.setdefault(key, {
                    "name": name, "fdc_id": fdc_id, "kind": kind, "has_protein": has_protein,
                    "deleted": deleted, "recipe_id": recipe_id, "meal_ids": set(), "days": set(),
                    "date_meals": {},
                })
                entry["meal_ids"].add(meal_id)
                entry["days"].add(meal["meal_date"])
                entry["date_meals"].setdefault(meal["meal_date"], set()).add(meal_id)
            # Only items logged straight onto the meal can be substituted
            # here (see substitute_item_in_meals); mark those rows so the
            # Replace tick-box is offered on them alone.
            for it in _db.meal_get_items(conn, meal_id):
                if it["item_type"] == "recipe":
                    direct_key = ("recipe", it["recipe_id"])
                else:
                    direct_key = (it["fdc_id"], "food")
                if direct_key in agg:
                    agg[direct_key].setdefault("direct_meal_ids", set()).add(meal_id)
                # What this meal eats inside its recipes, and which recipe
                # holds each -- shown on the row, since a change made here
                # can't reach those.
                if (not whole_recipes and it["item_type"] == "recipe" and it["recipe_id"]
                        and _db.recipe_get(conn, it["recipe_id"])):
                    for key, parents in _food_use_recipe_parents(conn, it["recipe_id"], parents_cache).items():
                        if key in agg:
                            agg[key].setdefault("inside_parents", set()).update(parents)
                            agg[key].setdefault("inside_meal_ids", set()).add(meal_id)

    rows_all = list(agg.values())
    hidden_no_protein = 0
    if protein_only:
        hidden_no_protein = sum(1 for r in rows_all if not r["has_protein"])
        rows_all = [r for r in rows_all if r["has_protein"]]
    name_filter = name_filter.strip()
    rows_before_name = len(rows_all)
    name_code = _typed_code(name_filter)
    if name_code:
        rows_all = [r for r in rows_all
                    if name_code == (("recipe", r["recipe_id"]) if r["recipe_id"] else ("food", r["fdc_id"]))]
    elif name_filter:
        match = _list_filter(name_filter)
        rows_all = [r for r in rows_all if match(r["name"])]

    sort_keys = {
        "frequency": lambda e: (-len(e["days"]), -len(e["meal_ids"]), e["name"].lower()),
        "food":      lambda e: (e["name"].lower(),),
        "id":        lambda e: _code_sort_key(_item_code(e)),
    }
    rows_sorted = sorted(rows_all, key=sort_keys.get(sort, sort_keys["frequency"]))
    total_days = len({m["meal_date"] for m in meals_by_id.values()})
    # Each row's "Drink" tick-box (None: nothing to tick — a deleted recipe,
    # or a food no longer cached).
    with _db.get_db() as conn:
        for r in rows_sorted:
            if r["kind"] == "recipe":
                row = _db.recipe_get(conn, r["recipe_id"]) if r["recipe_id"] and not r["deleted"] else None
            else:
                row = _db.get_cached_food(conn, r["fdc_id"]) if r["fdc_id"] else None
            r["is_drink"] = _water.is_drink(row) if row is not None else None
            r["inside_recipes"] = []
            for pid in sorted(r.get("inside_parents", ())):
                prow = _db.recipe_get(conn, pid)
                if prow:
                    r["inside_recipes"].append({"id": pid, "code": _food_code(None, pid), "name": prow["name"]})
    result_rows = [{
        "fdc_id":    r["fdc_id"],
        "code":      _item_code(r),
        "name":      r["name"],
        "kind":      r["kind"],
        "deleted":   r["deleted"],
        "recipe_id": r["recipe_id"],
        "days":      len(r["days"]),
        "meals":     len(r["meal_ids"]),
        "pct":       round(len(r["days"]) / total_days * 100, 0) if total_days else 0,
        "meal_ids":  sorted(r["meal_ids"]),
        "direct_meals": len(r.get("direct_meal_ids", ())),
        # The recipes it's eaten inside (each one whose ingredient list
        # holds it), and in how many meals -- a change made here can't
        # reach those, so the row says where to make it instead.
        "inside_recipes": r.get("inside_recipes", []),
        "inside_meals": len(r.get("inside_meal_ids", ())),
        "is_drink":  r["is_drink"],
        # The row's days, each with its meals, for the "pick dates" list
        # that narrows a replace/remove/add to chosen days.
        "dates":     [{"date": d, "weekday": _weekday_abbr(d), "meal_ids": sorted(m)}
                      for d, m in sorted(r["date_meals"].items())],
    } for r in rows_sorted]

    return templates.TemplateResponse(request, "analysis_food_use.html", {
        "mode":          mode,
        "ranges":        ranges,
        "ranges_raw":    ranges_raw,
        "meal_ids_raw":  meal_ids,
        "protein_only":  protein_only,
        "hidden_no_protein": hidden_no_protein,
        "name":          name_filter,
        "whole_recipes": whole_recipes,
        "rows_before_name": rows_before_name,
        "sort":          sort,
        "missing_ids":   missing_ids,
        "bad_dates":     _bad_date_lines(ranges_raw) if mode == "range" else [],
        "rows":          result_rows,
        "total_meals":   len(meals_by_id),
        "total_days":    total_days,
        "submitted":     bool(ranges or requested_ids),
        "substituted":   substituted,
        "removed":       removed,
        "added":         added,
        "error":         error,
        "done":          done,
        # What was typed into the change form, put back after an error so
        # a mistyped code can be corrected instead of re-entered.
        "action":        action if action in ("replace", "remove", "add") else "replace",
        "old_code":      old_code if error else "",
        "new_code":      new_code if error else "",
        "amount":        amount if error else "",
        "sub_kind":      sub_kind,
        "sub_id":        sub_id,
    })


@app.get("/analysis/food-use/replacement-search", response_class=JSONResponse)
def analysis_food_use_replacement_search(q: str = Query(default="")):
    """Type-ahead for the Substitute panel's "With this" box: cached foods
    and recipes whose names contain every typed word, best match first, so
    the replacement can be picked by name instead of looked up by code.
    Local only -- a food that isn't in the Food Cache yet has no code to
    substitute with, so it has to be added through Food Search first."""
    q = q.strip()
    if len(q) < 2:
        return JSONResponse({"results": []})
    match = _list_filter(q)
    with _db.get_db() as conn:
        foods = _filtered_cached_foods(conn, q)
        code = _typed_code(q)
        recipes = [r for r in _db.recipe_list(conn)
                   if (code == ("recipe", r["id"]) if code else match(r["name"]))]
    results = [{"code": _food_code(f["fdc_id"]), "name": f["name"], "kind": "food",
                "detail": f["brand"] or ""} for f in foods]
    results += [{"code": _food_code(None, r["id"]), "name": r["name"], "kind": "recipe",
                 "detail": "recipe"} for r in recipes]
    results.sort(key=lambda r: (r["kind"] != "recipe", _search_ranking.relevance_key(r["name"], _search_ranking.split_excluded_words(q)[0])))
    return JSONResponse({"results": results[:20]})


def _food_use_back(mode: str, ranges_raw: str, meal_ids: str, protein_only: bool, sort: str,
                   error: str | None = None, name: str = "", message: str = "",
                   typed: dict | None = None, whole_recipes: bool = False,
                   **done: int) -> RedirectResponse:
    """Back to Food Use in Meals with the same selection and name filter,
    plus an error (with what was typed, `typed`, to put back in the form) or
    a count of what was just changed (substituted= / removed= / added=) and
    `message`, a sentence naming it. Lands on the change panel (#substitute-
    panel, which base.html opens), so the outcome is on screen."""
    params = {"mode": mode, "protein_only": protein_only, "sort": sort}
    if whole_recipes:
        params["whole_recipes"] = True
    if name.strip():
        params["name"] = name.strip()
    if mode == "range":
        params["ranges_raw"] = ranges_raw
    else:
        params["meal_ids"] = meal_ids
    if error:
        params["error"] = error
        params.update({k: v for k, v in (typed or {}).items() if v})
    else:
        params.update({k: n for k, n in done.items() if n})
        if message:
            params["done"] = message
    return RedirectResponse(f"/analysis/food-use?{urlencode(params)}#substitute-panel", status_code=303)


@app.post("/analysis/food-use/substitute", response_class=RedirectResponse)
def analysis_food_use_substitute(
    mode: str = Form(...),
    ranges_raw: str = Form(""),
    meal_ids: str = Form(""),
    protein_only: bool = Form(False),
    name: str = Form(""),
    whole_recipes: bool = Form(False),
    sort: str = Form("frequency"),
    action: str = Form("replace"),
    old_code: str = Form(""),
    new_code: str = Form(""),
    amount: str = Form(""),
    only_meals: str = Form(""),
):
    """Change one food or recipe across the meals currently selected on the
    Food Use in Meals page — the same date range(s)/meal-IDs selection already
    on screen, so a change always matches exactly what the user was just
    looking at. action: "replace" every direct occurrence of old_code with
    new_code; "remove" every direct occurrence of old_code; "add" new_code,
    at `amount`, to every selected meal. only_meals (from the table's "pick
    dates" lists) narrows that to the meals on the dates ticked there — never
    widens it past the on-screen selection. Writes at once; no undo."""
    typed = {"action": action, "old_code": old_code.strip(), "new_code": new_code.strip(),
             "amount": amount.strip()}

    def _back(error: str | None = None, message: str = "", **done: int) -> RedirectResponse:
        return _food_use_back(mode, ranges_raw, meal_ids, protein_only, sort, error, name,
                              message, typed, whole_recipes, **done)

    only_ids = set(_parse_id_list_tokens(only_meals)) if only_meals.strip() else None

    def _meals(conn) -> dict[int, dict]:
        meals_by_id, _, _ = _resolve_meals_for_food_use(conn, mode, ranges_raw, meal_ids)
        if only_ids is not None:
            meals_by_id = {mid: m for mid, m in meals_by_id.items() if mid in only_ids}
        return meals_by_id

    if action not in ("replace", "remove", "add"):
        action = "replace"
    try:
        old = _parse_code(old_code) if action != "add" else None
        new = _parse_code(new_code) if action != "remove" else None
    except ValueError as exc:
        return _back(error=str(exc))
    if action == "replace" and old == new:
        return _back(error="Old and new selections are the same item.")

    if action == "add":
        # Read the amount the way the meal page's own add boxes do: a food
        # takes a portion ("1/3 c", "2 oz", "30"); a recipe takes servings,
        # a weight or a volume.
        kind, item_id = new
        with _db.get_db() as conn:
            if kind == "food":
                row = _db.get_cached_food(conn, item_id)
                if not row:
                    return _back(error=f"{new_code.strip()} isn't in your Food Cache.")
                portions = json.loads(row["portions_json"] or "[]") or []
                grams, label = _parse_portion_str(amount.strip() or "100 g", portions, row["name"])
                if not grams:
                    return _back(error=f"{row['name']}: {label}")
            else:
                row = _db.recipe_get(conn, item_id)
                if not row:
                    return _back(error=f"{new_code.strip()} isn't one of your recipes.")
                try:
                    srv, _typed = _parse_recipe_amount(amount.strip() or "1 serving", row,
                                                       recipe_serving_grams(item_id, conn))
                except _entry_parse.EntryError as exc:
                    return _back(error=f"{row['name']}: {exc}")
                srv = round(srv, 4)
            meals_by_id = _meals(conn)
            if not meals_by_id:
                return _back(error="No meals are selected, so there's nothing to add it to.")
            for meal_id in meals_by_id:
                if kind == "food":
                    _db.meal_add_food(conn, meal_id, item_id, row["name"], grams, label)
                else:
                    _db.meal_add_recipe(conn, meal_id, item_id, row["name"], srv,
                                        unit=f"{srv:g} serving" + ("s" if srv != 1 else ""))
                # Its stored DCP/nutrient snapshot (Recent Days, trends) is
                # recomputed before the next page loads.
                _db.mark_meal_stale(conn, meal_id)
        n = len(meals_by_id)
        return _back(added=n, message=f"Added {_food_use_label(row['name'], new_code)} "
                                      f"to {n} meal{'s' if n != 1 else ''}.")

    verb = "removed" if action == "remove" else "replaced"
    try:
        with _db.get_db() as conn:
            meals_by_id = _meals(conn)
            if only_ids is not None and not meals_by_id:
                return _back(error="None of the dates you ticked are in the current selection.")
            old_name = _db.item_current_name(conn, *old)
            if action == "replace":
                new_name = _db.item_current_name(conn, *new)
                if new_name is None:
                    return _back(error=f"Nothing was replaced: the replacement code {new_code.strip()} "
                                       f"isn't a food in your Food Cache or one of your recipes. Check the code, "
                                       f"or pick the replacement by typing part of its name.")
            hit = _db.meals_with_direct_item(conn, list(meals_by_id), *old)
            if not hit:
                what = _food_use_label(old_name, old_code) if old_name else old_code.strip()
                why = ("isn't logged directly in any of the selected meals"
                       if old_name else "isn't a food in your Food Cache or one of your recipes")
                return _back(error=f"Nothing was {verb}: {what} {why}. Check the code, "
                                   f"or tick its row in the table below.")
            if action == "remove":
                n = _db.remove_item_from_meals(conn, list(meals_by_id), *old)
                return _back(removed=n, message=f"Removed {_food_use_label(old_name, old_code)} from "
                                                f"{_meal_count_text(len(hit), n)}.")
            n = _db.substitute_item_in_meals(conn, list(meals_by_id), *old, *new)
    except ValueError as exc:
        return _back(error=str(exc))
    return _back(substituted=n, message=f"Replaced {_food_use_label(old_name, old_code)} with "
                                        f"{_food_use_label(new_name, new_code)} in {_meal_count_text(len(hit), n)}.")


def _food_use_label(name: str | None, code: str) -> str:
    """“Oats, rolled” (U173904): how a change's message names an item."""
    code = code.strip().upper()
    return f"“{name}” ({code})" if name else code


def _meal_count_text(meals: int, items: int) -> str:
    """'3 meals', or '3 meals (4 items)' when some meal had it twice."""
    text = f"{meals} meal{'s' if meals != 1 else ''}"
    return text + (f" ({items} items)" if items != meals else "")


# ---------------------------------------------------------------------------
# What-if analysis (non-destructive) — numa_app/services/whatif.py
# ---------------------------------------------------------------------------

_WHATIF_MAX_EDITS = 12


def _parse_whatif_amount(text: str, item: tuple[str, int], conn) -> tuple[float, str]:
    """An amount typed on a What-if change row, for `item` (the food or
    recipe being added or put in): a food takes anything the meal page's
    amount box does ("1/3 c", "2 oz", "p1", "30"); a recipe takes servings
    ("1", "1 1/2 servings") or grams ("150 g"). Returns (qty, "g"|"servings");
    raises ValueError with a readable message."""
    text = (text or "").strip()
    if not text:
        raise ValueError("give an amount")
    kind, item_id = item
    if kind == "food":
        cached = _db.get_cached_food(conn, item_id)
        portions = (json.loads(cached["portions_json"] or "[]") or []) if cached else []
        grams, msg = _parse_portion_str(text, portions, cached["name"] if cached else "")
        if grams is None:
            raise ValueError(msg)
        return grams, "g"
    tokens = text.replace(",", " ").split()
    parsed = _parse_number_tokens(tokens)
    rest = " ".join(tokens[parsed[1]:]).lower() if parsed else ""
    if not parsed or rest not in ("", "serving", "servings", "srv", "g", "gram", "grams"):
        raise ValueError(f'"{text}": for a recipe, give servings (e.g. 1 or 1 1/2) or grams (e.g. 150 g)')
    return parsed[0], "g" if rest.startswith("g") else "servings"


def _parse_whatif_factor(text: str) -> float:
    text = (text or "").strip()
    pct = text.endswith("%")
    parsed = _parse_number_tokens(text.rstrip("%").split())
    if not parsed:
        raise ValueError("give a multiplier, such as 0.5 or 50%")
    return parsed[0] / 100 if pct else parsed[0]


def _whatif_rows_from_query(e_op, e_item, e_with, e_amt, e_basis, e_per=()) -> list[dict]:
    """The change rows as typed (for re-display), padded to equal length.
    e_per ("serving" | "batch") only comes from the recipes page."""
    n = min(max(len(e_op), len(e_item)), _WHATIF_MAX_EDITS)

    def at(lst, i, default=""):
        return lst[i] if i < len(lst) else default
    return [{"op": at(e_op, i, "remove"), "item": at(e_item, i).strip(), "with": at(e_with, i).strip(),
             "amt": at(e_amt, i).strip(), "basis": at(e_basis, i, "grams"),
             "per": at(e_per, i, "batch")} for i in range(n)]


def _whatif_edits(rows: list[dict], conn) -> tuple[list, list[str]]:
    """Turn typed change rows into whatif.Edit objects; rows with no item
    code are skipped. Returns (edits, errors)."""
    edits, errors = [], []
    for n, r in enumerate(rows, 1):
        if not r["item"]:
            continue
        op = r["op"] if r["op"] in _whatif.OPS else "remove"
        try:
            item = _parse_code(r["item"])
            replacement = amount = None
            unit, basis = "g", r["basis"] if r["basis"] in _whatif.REPLACE_BASES else "grams"
            if op == "replace":
                if not r["with"]:
                    raise ValueError("choose what to replace it with")
                replacement = _parse_code(r["with"])
                if basis == "stated":
                    amount, unit = _parse_whatif_amount(r["amt"], replacement, conn)
                elif basis == "factor":
                    amount = _parse_whatif_factor(r["amt"])
            elif op == "add":
                amount, unit = _parse_whatif_amount(r["amt"], item, conn)
            elif op == "scale":
                amount = _parse_whatif_factor(r["amt"])
            edits.append(_whatif.Edit(op, item, replacement, amount, unit, basis,
                                      per="serving" if r.get("per") == "serving" else "batch"))
        except ValueError as exc:
            errors.append(f"Change {n}: {exc}")
    return edits, errors


def _whatif_meals_compute(conn, mode: str, ranges_raw: str, meal_ids: str,
                          rows: list[dict], days: str) -> dict:
    """Shared by the What-if: Meals page, its CSV export and Apply for real:
    the selection, the parsed edits and (when there's something to show)
    whatif.evaluate_meals()'s result. Reads only."""
    meals_by_id, ranges, missing_ids = _resolve_meals_for_food_use(conn, mode, ranges_raw, meal_ids)
    edits, errors = _whatif_edits(rows, conn)
    submitted = bool(ranges or (mode == "ids" and meal_ids.strip()))
    result = None
    if submitted and not errors:
        try:
            result = _whatif.evaluate_meals(conn, list(meals_by_id.values()), edits,
                                            groups=_shown_groups(_NUTRIENT_GROUPS), diet_pref=_current_diet_pref(),
                                            days=days, gi_opt_out=_gi_opt_out())
            if not _track_gl():
                result["summary"] = [c for c in result["summary"] if c["key"] != "gl"]
        except _whatif.WhatIfError as exc:
            errors = [str(exc)]
    return {"meals_by_id": meals_by_id, "ranges": ranges, "missing_ids": missing_ids,
            "edits": edits, "errors": errors, "submitted": submitted, "result": result}


def _whatif_recipes_compute(conn, mode: str, ranges_raw: str, recipe_ids: str,
                            rows: list[dict], days: str = "", max_columns=_whatif.MAX_RECIPE_COLUMNS,
                            recipe_name: str = "") -> dict:
    """What-if: Recipes' counterpart of _whatif_meals_compute (days unused)."""
    recipes_by_id, ranges, missing_ids = _parse_food_use_recipes_selection(
        conn, mode, ranges_raw, recipe_ids, recipe_name)
    edits, errors = _whatif_edits(rows, conn)
    result = None
    if edits and not errors:
        try:
            result = _whatif.evaluate_recipes(conn, list(recipes_by_id.values()), edits,
                                              groups=_shown_groups(_NUTRIENT_GROUPS), max_columns=max_columns,
                                              gi_opt_out=_gi_opt_out())
            if not _track_gl():
                for sec in result["sections"]:
                    sec["rows"] = [r for r in sec["rows"] if r["key"] != "gl"]
        except _whatif.WhatIfError as exc:
            errors = [str(exc)]
    return {"recipes_by_id": recipes_by_id, "ranges": ranges, "missing_ids": missing_ids,
            "edits": edits, "errors": errors, "result": result}


_WHATIF_PAGES = {"meals": "/analysis/whatif", "recipes": "/analysis/whatif-recipes"}


def _whatif_args(query: str) -> dict:
    """A What-if page's query string back into its arguments (for the
    actions that receive it as one form field: save, apply)."""
    from urllib.parse import parse_qs
    q = parse_qs(query, keep_blank_values=True)

    def one(k, default=""):
        return q.get(k, [default])[0]
    return {
        "mode": one("mode"), "ranges_raw": one("ranges_raw"), "sel_ids": one("meal_ids") or one("recipe_ids"),
        "days": one("days", "all"), "recipe_name": one("recipe_name"),
        "rows": _whatif_rows_from_query(*(q.get(f"e_{k}", []) for k in ("op", "item", "with", "amt", "basis", "per"))),
    }


def _whatif_clean_query(query: str) -> str:
    """A page's query string without one-off flags (the "applied" banner,
    and Start over's "fresh")."""
    from urllib.parse import parse_qsl, urlencode
    return urlencode([(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k not in ("applied", "fresh")])


def _whatif_name_rows(conn, rows: list[dict]) -> None:
    for r in rows:
        for field in ("item", "with"):
            try:
                r[field + "_name"] = _whatif.item_name(conn, _parse_code(r[field])) if r[field] else ""
            except ValueError:
                r[field + "_name"] = ""


def _whatif_page_extras(request: Request, page: str, result, edits) -> dict:
    """Template context both What-if pages share: saved scenarios, the
    current query (for Save / CSV / Apply) and why Apply isn't offered."""
    query = _whatif_clean_query(request.url.query)
    with _db.get_db() as conn:
        saved = [dict(r) for r in _db.saved_whatif_list(conn, page)]
        apply_problems = _whatif.real_substitution_problems(edits, page, conn) if result else []
    if result and request.query_params.get("applied") is not None:
        # Straight after Apply: an Add would be applied a second time.
        apply_problems = ["these changes have just been applied."]
    # The saved scenario this setup came from, if it still matches one, so
    # the page can name it beside Start over.
    open_scenario = next((s["name"] for s in saved if query and _whatif_clean_query(s["query"]) == query), None)
    return {
        "page": page, "query": query, "saved": saved,
        "apply_problems": apply_problems, "open_scenario": open_scenario,
    }


@app.get("/analysis/whatif", response_class=HTMLResponse)
def analysis_whatif(
    request: Request,
    mode: str = Query(default="range"),
    ranges_raw: str | None = Query(default=None),
    meal_ids: str = Query(default=""),
    e_op: list[str] = Query(default=[]),
    e_item: list[str] = Query(default=[]),
    e_with: list[str] = Query(default=[]),
    e_amt: list[str] = Query(default=[]),
    e_basis: list[str] = Query(default=[]),
    sort: str = Query(default="change"),
    show_all: bool = Query(default=False),
    days: str = Query(default="all"),
    applied: int | None = Query(default=None),
):
    """What-if: daily nutrient totals across a chosen set of meals, before and
    after a list of changes (remove / add / replace / scale foods or recipes).
    Nothing is written — see numa_app/services/whatif.py. Everything lives in
    the query string, so a scenario can be bookmarked (or saved by name)."""
    if ranges_raw is None:
        today = datetime.date.today()
        ranges_raw = f"{today - datetime.timedelta(days=13)}:{today}"
    rows = _whatif_rows_from_query(e_op, e_item, e_with, e_amt, e_basis)
    with _db.get_db() as conn:
        c = _whatif_meals_compute(conn, mode, ranges_raw, meal_ids, rows, days)
    result, errors = c["result"], c["errors"]
    if result:
        for sec in result["sections"]:
            sec["rows"] = [dict(r, is_subtype=r["key"] in _SUBTYPE_KEYS,
                                css_before=_rda_css(r["pct_before"], r["target_type"]) if r["target"] else "",
                                css_after=_rda_css(r["pct_after"], r["target_type"]) if r["target"] else "")
                           for r in sec["rows"]]
        if sort == "change":
            # Biggest move against target first; nutrients with no target by
            # their own percent change.
            flat = [r for sec in result["sections"] for r in sec["rows"]]
            flat.sort(key=lambda r: -abs((r["pct_after"] - r["pct_before"]) if r["target"]
                                         else (r["delta_pct"] or 0.0)))
            result["sections"] = [{"name": "All nutrients, largest change first", "rows": flat}]
        result["unchanged"] = sum(1 for sec in result["sections"] for r in sec["rows"] if not r["changed"])
    with _db.get_db() as conn:
        _whatif_name_rows(conn, rows)
        logged_dates = _db.meal_all_dates(conn)
    if not rows:
        rows = [{"op": "remove", "item": "", "with": "", "amt": "", "basis": "grams", "per": "batch",
                 "item_name": "", "with_name": ""}]
    return templates.TemplateResponse(request, "analysis_whatif.html", {
        "mode": mode, "ranges_raw": ranges_raw, "meal_ids_raw": meal_ids, "logged_dates": logged_dates,
        "missing_ids": c["missing_ids"], "rows": rows, "max_rows": _WHATIF_MAX_EDITS,
        "bad_dates": _bad_date_lines(ranges_raw) if mode == "range" else [], "ranges": c["ranges"],
        "errors": errors, "result": result, "submitted": c["submitted"],
        "sort": sort, "show_all": show_all, "days": days, "applied": applied,
        **_whatif_page_extras(request, "meals", result, c["edits"]),
    })


def _recipes_named(conn, text: str) -> list:
    """Recipes whose names hold every word of `text` (a list filter's rules:
    "!word" leaves names with that word out; a whole code such as R21 finds
    that recipe). Nothing typed selects nothing, not everything."""
    text = (text or "").strip()
    if not text:
        return []
    code = _typed_code(text)
    match = _list_filter(text)
    return [r for r in _db.recipe_list(conn)
            if (code == ("recipe", r["id"]) if code else match(r["name"]))]


def _parse_food_use_recipes_selection(
    conn, mode: str, ranges_raw: str, recipe_ids: str, recipe_name: str = ""
) -> tuple[dict[int, dict], list[tuple[str, str]], list[int]]:
    """Resolve Food Use in Recipes' mode="all"/"range"/"ids" selection into
    the actual set of (container) recipes — shared by the analysis page and
    the substitution action. mode="name" (What-if: Recipes) takes the recipes
    whose names hold every word of `recipe_name` (_recipes_named)."""
    if mode == "all":
        recipes_by_id = {row["id"]: dict(row) for row in _db.recipe_list(conn)}
        return recipes_by_id, [], []
    if mode == "name":
        return {row["id"]: dict(row) for row in _recipes_named(conn, recipe_name)}, [], []

    ranges = _parse_date_range_lines(ranges_raw) if mode == "range" else []
    requested_ids = _parse_id_list_tokens(recipe_ids) if mode == "ids" else []

    recipes_by_id: dict[int, dict] = {}
    missing_ids: list[int] = []
    for start, end in ranges:
        for row in _db.recipe_list_by_created_range(conn, start, end):
            recipes_by_id[row["id"]] = dict(row)
    if requested_ids:
        found = _db.recipe_list_by_ids(conn, requested_ids)
        found_ids = {row["id"] for row in found}
        missing_ids = [i for i in requested_ids if i not in found_ids]
        for row in found:
            recipes_by_id[row["id"]] = dict(row)
    return recipes_by_id, ranges, missing_ids


@app.get("/analysis/whatif-recipes", response_class=HTMLResponse)
def analysis_whatif_recipes(
    request: Request,
    mode: str = Query(default="all"),
    ranges_raw: str = Query(default=""),
    recipe_ids: str = Query(default=""),
    recipe_name: str = Query(default=""),
    e_op: list[str] = Query(default=[]),
    e_item: list[str] = Query(default=[]),
    e_with: list[str] = Query(default=[]),
    e_amt: list[str] = Query(default=[]),
    e_basis: list[str] = Query(default=[]),
    e_per: list[str] = Query(default=[]),
    show_all: bool = Query(default=False),
    applied: int | None = Query(default=None),
):
    """What-if for recipes: per-serving nutrients of the recipes a list of
    changes reaches, before and after (numa_app/services/whatif.py,
    evaluate_recipes). Same change rows as the meals page; selection like Food
    Use in Recipes. Nothing is written; the scenario lives in the URL."""
    rows = _whatif_rows_from_query(e_op, e_item, e_with, e_amt, e_basis, e_per)
    with _db.get_db() as conn:
        c = _whatif_recipes_compute(conn, mode, ranges_raw, recipe_ids, rows, recipe_name=recipe_name)
        _whatif_name_rows(conn, rows)
    result, errors = c["result"], c["errors"]
    if result:
        from urllib.parse import urlencode
        result["unchanged"] = sum(1 for sec in result["sections"] for r in sec["rows"] if not r["changed"])
        ids = [r["id"] for r in result["recipes"] + result["more"] + result["parents"]]
        result["with_parents_url"] = "/analysis/whatif-recipes?" + urlencode({
            "mode": "ids", "recipe_ids": ",".join(map(str, ids)),
            **{f"e_{k}": [r[k] for r in rows] for k in ("op", "item", "with", "amt", "basis", "per")},
        }, doseq=True)
    if not rows:
        rows = [{"op": "remove", "item": "", "with": "", "amt": "", "basis": "grams", "per": "batch",
                 "item_name": "", "with_name": ""}]
    return templates.TemplateResponse(request, "analysis_whatif_recipes.html", {
        "mode": mode, "ranges_raw": ranges_raw, "recipe_ids_raw": recipe_ids, "recipe_name": recipe_name,
        "missing_ids": c["missing_ids"], "bad_dates": _bad_date_lines(ranges_raw) if mode == "range" else [],
        "rows": rows, "max_rows": _WHATIF_MAX_EDITS, "errors": errors, "result": result,
        "selected": len(c["recipes_by_id"]), "show_all": show_all, "applied": applied,
        "max_columns": _whatif.MAX_RECIPE_COLUMNS,
        **_whatif_page_extras(request, "recipes", result, c["edits"]),
    })


_WHATIF_NAME_PREVIEW_MAX = 40


@app.get("/analysis/whatif-recipes/name-matches", response_class=JSONResponse)
def analysis_whatif_recipes_name_matches(recipe_name: str = Query(default="")):
    """What-if: Recipes' "By name" box, as you type: how many recipes the
    words select, and the first few of them by name."""
    with _db.get_db() as conn:
        found = _recipes_named(conn, recipe_name)
    return JSONResponse({"count": len(found), "recipes": [
        {"id": r["id"], "code": _food_code(None, r["id"]), "name": r["name"]}
        for r in found[:_WHATIF_NAME_PREVIEW_MAX]]})


@app.get("/analysis/whatif-recipes/ingredients", response_class=JSONResponse)
def analysis_whatif_recipes_ingredients(
    mode: str = Query(default="all"),
    ranges_raw: str = Query(default=""),
    recipe_ids: str = Query(default=""),
    recipe_name: str = Query(default=""),
    q: str = Query(default=""),
):
    """The "Food or recipe" box's list on What-if: Recipes (Remove, Change
    amount): every food and sub-recipe used in the selected recipes,
    at any depth, since those changes reach inside sub-recipes. Each with how
    many of the selected recipes use it, most used first; `q` narrows it by
    name (a list filter's rules) or picks one item by its code."""
    agg: dict[tuple[str, int], dict] = {}
    with _db.get_db() as conn:
        recipes_by_id, _, _ = _parse_food_use_recipes_selection(conn, mode, ranges_raw, recipe_ids, recipe_name)
        for recipe_id in recipes_by_id:
            for fdc_id, name, kind, _protein, ref_id in _db.recipe_expand_ingredient_use(conn, recipe_id):
                key = ("food", fdc_id) if fdc_id is not None else ("recipe", ref_id) if ref_id else None
                if key is None:      # a deleted sub-recipe: nothing left to change
                    continue
                agg.setdefault(key, {"name": name, "kind": kind, "in": set()})["in"].add(recipe_id)
    q = q.strip()
    code = _typed_code(q)
    match = _list_filter(q)
    rows = [(key, e) for key, e in agg.items() if (code == key if code else match(e["name"]))]
    rows.sort(key=lambda ke: (-len(ke[1]["in"]), ke[1]["name"].lower()))
    total = len(recipes_by_id)
    return JSONResponse({"selected": total, "results": [{
        "code": _food_code(key[1]) if key[0] == "food" else _food_code(None, key[1]),
        "name": e["name"], "kind": e["kind"],
        "detail": ("recipe, " if e["kind"] == "recipe" else "") + f"in {len(e['in'])} of {total}",
    } for key, e in rows]})


@app.get("/analysis/whatif/eaten", response_class=JSONResponse)
def analysis_whatif_eaten(
    mode: str = Query(default="range"),
    ranges_raw: str = Query(default=""),
    meal_ids: str = Query(default=""),
    q: str = Query(default=""),
):
    """The "Food or recipe" box's list on What-if: Meals (Remove, Change
    amount, and the "Replace" side): every food and recipe eaten in the meals
    chosen in step 1, including foods and sub-recipes inside recipes, since
    those changes reach them there. Each with the number of days it was
    eaten on, most first; `q` narrows it by name (a list filter's rules) or
    picks one item by its code. So nobody needs a code to hand."""
    agg: dict[tuple[str, int], dict] = {}
    with _db.get_db() as conn:
        meals_by_id, _, _ = _resolve_meals_for_food_use(conn, mode, ranges_raw, meal_ids)
        for meal_id, meal in meals_by_id.items():
            for fdc_id, name, kind, _protein, deleted, recipe_id in _db.meal_expand_food_items(conn, meal_id):
                if deleted:
                    continue
                key = ("food", fdc_id) if fdc_id is not None else ("recipe", recipe_id) if recipe_id else None
                if key is None:
                    continue
                agg.setdefault(key, {"name": name, "kind": kind, "days": set()})["days"].add(meal["meal_date"])
    q = q.strip()
    code = _typed_code(q)
    match = _list_filter(q)
    rows = [(key, e) for key, e in agg.items() if (code == key if code else match(e["name"]))]
    rows.sort(key=lambda ke: (-len(ke[1]["days"]), ke[1]["name"].lower()))
    days = {m["meal_date"] for m in meals_by_id.values()}
    out = {"selected": len(meals_by_id), "days": len(days), "results": [{
        "code": _food_code(key[1]) if key[0] == "food" else _food_code(None, key[1]),
        "name": e["name"], "kind": e["kind"],
        "detail": ("recipe, " if e["kind"] == "recipe" else "") + f"eaten on {len(e['days'])} of {len(days)} days",
    } for key, e in rows]}
    if code is None and re.fullmatch(r"(?:%s)\d+(?:\.\d+)?" % "|".join(p for p, _ in _CODE_PREFIXES), q, re.I):
        # Shaped like a code (OFF99, R7) but naming nothing.
        out["typed"] = {"code": q.upper(), "name": None, "kind": None}
    elif code:
        # A typed code is always named, eaten or not, so "nothing here" can't
        # read as "code not understood".
        with _db.get_db() as conn:
            exists = (_db.recipe_get(conn, code[1]) if code[0] == "recipe"
                      else _db.get_cached_food(conn, code[1])) is not None
            name = _whatif.item_name(conn, code) if exists else None
        out["typed"] = {"code": _food_code(code[1]) if code[0] == "food" else _food_code(None, code[1]),
                        "name": name, "kind": code[0]}
    return JSONResponse(out)


@app.get("/analysis/whatif/export.csv")
def analysis_whatif_csv(request: Request):
    """The What-if: Meals result as CSV — every nutrient, changed or not."""
    return _whatif_csv_response("meals", request.url.query)


@app.get("/analysis/whatif-recipes/export.csv")
def analysis_whatif_recipes_csv(request: Request):
    """The What-if: Recipes result as CSV — every recipe reached, no column cap."""
    return _whatif_csv_response("recipes", request.url.query)


def _whatif_csv_response(page: str, query: str) -> Response:
    a = _whatif_args(query)
    with _db.get_db() as conn:
        if page == "meals":
            c = _whatif_meals_compute(conn, a["mode"] or "range", a["ranges_raw"], a["sel_ids"], a["rows"], a["days"])
            text = _whatif.meals_csv(c["result"]) if c["result"] else ""
        else:
            c = _whatif_recipes_compute(conn, a["mode"] or "all", a["ranges_raw"], a["sel_ids"], a["rows"],
                                        max_columns=None, recipe_name=a["recipe_name"])
            text = _whatif.recipes_csv(c["result"]) if c["result"] else ""
    if not text:
        text = "Nothing to export: " + ("; ".join(c["errors"]) or "no result for this selection") + "\n"
    filename = f"numa_whatif_{page}_{datetime.date.today().isoformat()}.csv"
    return Response(content=text, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# Saved scenarios — like Compare's saved lists (/compare/save), but what's
# stored is the page's whole query string.

def _whatif_back(page: str, query: str, **extra) -> RedirectResponse:
    from urllib.parse import urlencode
    path = _WHATIF_PAGES.get(page, _WHATIF_PAGES["meals"])
    query = _whatif_clean_query(query)
    if extra:
        query = "&".join(filter(None, [query, urlencode(extra)]))
    return RedirectResponse(f"{path}?{query}" if query else path, status_code=303)


@app.post("/analysis/whatif/save", response_class=RedirectResponse)
def analysis_whatif_save(page: str = Form(...), name: str = Form(""), query: str = Form("")):
    if page in _WHATIF_PAGES:
        with _db.get_db() as conn:
            _db.saved_whatif_save(conn, name.strip() or "Untitled", page, _whatif_clean_query(query))
    return _whatif_back(page, query)


@app.get("/analysis/whatif/load/{scenario_id}", response_class=RedirectResponse)
def analysis_whatif_load(scenario_id: int):
    with _db.get_db() as conn:
        row = _db.saved_whatif_get(conn, scenario_id)
    if not row:
        return RedirectResponse("/analysis/whatif", status_code=303)
    return _whatif_back(row["page"], row["query"])


@app.post("/analysis/whatif/saved/rename", response_class=RedirectResponse)
def analysis_whatif_saved_rename(scenario_id: int = Form(...), name: str = Form(""),
                                       page: str = Form("meals"), query: str = Form("")):
    with _db.get_db() as conn:
        _db.saved_whatif_rename(conn, scenario_id, name.strip() or "Untitled")
    return _whatif_back(page, query)


@app.post("/analysis/whatif/saved/delete", response_class=RedirectResponse)
def analysis_whatif_saved_delete(scenario_id: int = Form(...),
                                       page: str = Form("meals"), query: str = Form("")):
    with _db.get_db() as conn:
        _db.saved_whatif_delete(conn, scenario_id)
    return _whatif_back(page, query)


# Apply for real — makes a scenario's changes to the logged meals / the
# recipes themselves (removes, amount changes, replaces through the existing
# Food use substitute, adds), after a confirmation page.

WHATIF_ADDED_MEAL_NAME = "Added by what-if"


def _whatif_add_qty(conn, e, target_servings: float | None = None) -> float:
    """An add edit's amount as stored: grams of a food, servings of a
    recipe; on the recipes page per serving times the recipe's servings."""
    kind, item_id = e.item
    if kind == "food" or e.unit == "servings":
        qty = e.amount
    else:
        per = recipe_serving_grams(item_id, conn)
        if not per:
            raise _whatif.WhatIfError(f"{_whatif.item_name(conn, e.item)} has no known serving weight.")
        qty = e.amount / per
    if target_servings is not None and e.per == "serving":
        qty *= target_servings
    return qty


def _whatif_apply_plan(conn, page: str, query: str) -> dict:
    """What Apply for real would do: per edit, the direct occurrences it
    will change and the ones it can't reach (inside a recipe for meals;
    inside a sub-recipe outside the selection for recipes).

    Meals: a remove/scale of a recipe also lists the meals holding it as
    individual ingredients ("ingredient_rows": meal id -> meal item ids,
    from whatif's own match, so Apply changes exactly what the what-if did);
    an add goes into a new meal on each day the what-if added it to
    ("new_meal_days"). Recipes: an add goes into every selected recipe;
    "weighted" lists changed recipes with a stored total weight or water
    once cooked (applying leaves those as they are), and "meals_affected"
    counts the logged meals that use a changed recipe (or one built on it),
    since a meal follows its recipe."""
    a = _whatif_args(query)
    if page == "meals":
        c = _whatif_meals_compute(conn, a["mode"] or "range", a["ranges_raw"], a["sel_ids"], a["rows"], "all")
        targets = list(c["meals_by_id"])
    else:
        c = _whatif_recipes_compute(conn, a["mode"] or "all", a["ranges_raw"], a["sel_ids"], a["rows"],
                                    recipe_name=a["recipe_name"])
        targets = list(c["recipes_by_id"])
    problems = list(c["errors"])
    if not problems and not c["result"]:
        problems = ["Nothing is selected."]
    if not problems:
        problems = _whatif.real_substitution_problems(c["edits"], page, conn)
    changes = []
    if not problems:
        result = c["result"]
        for n, (e, rep) in enumerate(zip(c["edits"], result["edits"]), 1):
            ingredient_rows, new_meal_days = {}, []
            if e.op == "add":
                if page == "meals":
                    direct, new_meal_days = [], list(result["dates"])
                else:
                    direct = list(targets)
                    if e.item[0] == "recipe":
                        loops = [rid for rid in direct if rid == e.item[1]
                                 or _whatif._contains(conn, e.item[1], ("recipe", rid))]
                        if loops:
                            problems.append(f"Change {n}: {_whatif.item_name(conn, e.item)} can't go into "
                                            f"{_whatif.item_name(conn, ('recipe', loops[0]))}, which is itself "
                                            "or is used inside it; leave that recipe out of the selection.")
                reached = len(direct)
            elif page == "meals":
                direct = _db.meals_with_direct_item(conn, targets, *e.item)
                if e.op in ("remove", "scale"):
                    ingredient_rows = rep.get("ingredient_rows", {})
                    direct = sorted(set(direct) | set(ingredient_rows))
                reached = rep["meals"]
            else:
                direct = _db.recipes_with_direct_ingredient(conn, targets, *e.item)
                if e.op == "replace" and e.replacement[0] == "recipe":
                    direct = [rid for rid in direct if rid != e.replacement[1]]
                reached = rep["recipes"]
            changes.append({"edit": e, "text": _whatif.describe(rep, page), "rep": rep,
                            "direct": direct, "ingredient_rows": ingredient_rows,
                            "new_meal_days": new_meal_days,
                            "nested_only": max(reached - len(direct), 0)})
    weighted, meals_affected = [], 0
    if not problems and page == "recipes":
        # A same-weight food swap keeps a recipe's weight; anything else may not.
        reweighed = {rid for ch in changes for rid in ch["direct"]
                     if not (ch["edit"].op == "replace" and ch["edit"].item[0] == "food")}
        for rid in sorted(reweighed):
            r = _db.recipe_get(conn, rid)
            if r and (r["total_weight"] or r["cooked_water_per_100g"] is not None):
                weighted.append({"id": rid, "name": r["name"], "total_weight": r["total_weight"],
                                 "total_weight_unit": r["total_weight_unit"] or "g",
                                 "cooked_water": r["cooked_water_per_100g"] is not None})
        changed = {rid for ch in changes for rid in ch["direct"]}
        users = changed | _whatif._ancestors(conn, changed)
        if users:
            ph = ",".join("?" * len(users))
            meals_affected = conn.execute(
                f"SELECT COUNT(DISTINCT meal_id) FROM meal_items WHERE item_type='recipe' AND recipe_id IN ({ph})",
                tuple(users)).fetchone()[0]
    return {"problems": problems, "changes": changes, "targets": targets,
            "weighted": weighted, "meals_affected": meals_affected,
            "query": _whatif_clean_query(query), "page": page}


@app.get("/analysis/whatif/apply", response_class=HTMLResponse)
def analysis_whatif_apply_confirm(request: Request, page: str = Query("meals"), query: str = Query("")):
    """Confirmation step for Apply for real: lists exactly what will change."""
    page = page if page in _WHATIF_PAGES else "meals"
    with _db.get_db() as conn:
        plan = _whatif_apply_plan(conn, page, query)
    return templates.TemplateResponse(request, "analysis_whatif_apply.html", {
        **plan, "back_url": f"{_WHATIF_PAGES[page]}?{plan['query']}",
        "added_meal_name": WHATIF_ADDED_MEAL_NAME,
        "total": sum(len(ch["direct"]) + len(ch["new_meal_days"]) for ch in plan["changes"]),
    })


_WHATIF_APPLY_ORDER = ("split", "remove", "scale", "replace", "add")


@app.post("/analysis/whatif/apply", response_class=RedirectResponse)
def analysis_whatif_apply(page: str = Form(...), query: str = Form("")):
    """Do it, all in one transaction: recipes broken into their ingredients
    (meals only), then removes, then amount changes, then
    replaces, then adds — so no change touches a row another one has
    already dealt with (as in the what-if, where removed rows are gone and
    added items aren't rewritten at the top level). Meals: db.remove_item_
    from_meals / scale_item_in_meals / substitute_item_in_meals, plus the
    rows of a recipe logged as individual ingredients, and a new meal per
    day for adds. Recipes: remove_item_from_recipes / scale_item_in_recipes /
    substitute_item_in_recipes / recipe_add_ingredient, then DCP recomputed
    for every recipe changed (which cascades and flags meals stale).
    Re-plans from the query, so it does exactly what the confirmation page
    showed for the data as it is now."""
    page = page if page in _WHATIF_PAGES else "meals"
    with _db.get_db() as conn:
        plan = _whatif_apply_plan(conn, page, query)
        if plan["problems"]:
            return _whatif_back(page, query)
        targets = plan["targets"]
        changed: set[int] = set()
        new_meals: dict[str, int] = {}
        for op in _WHATIF_APPLY_ORDER:
            for ch in plan["changes"]:
                e = ch["edit"]
                if e.op != op:
                    continue
                if page == "meals":
                    for meal_id, row_ids in ch["ingredient_rows"].items():
                        for row_id in row_ids:
                            if op == "remove":
                                _db.meal_remove_item(conn, row_id, meal_id)
                            else:
                                _db.scale_meal_item(conn, row_id, meal_id, e.amount)
                        _db.mark_meal_stale(conn, meal_id)
                    if op == "remove":
                        _db.remove_item_from_meals(conn, targets, *e.item)
                    elif op == "scale":
                        _db.scale_item_in_meals(conn, targets, *e.item, e.amount)
                    elif op == "replace":
                        _db.substitute_item_in_meals(conn, targets, *e.item, *e.replacement)
                    elif op == "split":
                        for mid in ch["direct"]:
                            for row in _db.meal_get_items(conn, mid):
                                if row["item_type"] == "recipe" and row["recipe_id"] == e.item[1]:
                                    _meal_split_recipe_row(conn, mid, row)
                    else:
                        kind, item_id = e.item
                        qty = _whatif_add_qty(conn, e)
                        name = _whatif.item_name(conn, e.item)
                        for day in ch["new_meal_days"]:
                            if day not in new_meals:
                                new_meals[day] = _db.meal_create(conn, WHATIF_ADDED_MEAL_NAME, day)
                            mid = new_meals[day]
                            if kind == "food":
                                _db.meal_add_food(conn, mid, item_id, name, qty, _db.amount_text(kind, qty))
                            else:
                                _db.meal_add_recipe(conn, mid, item_id, name, qty, unit=_db.amount_text(kind, qty))
                            changed.add(mid)
                    changed.update(ch["direct"])
                elif op != "split":     # (refused on the recipes page; see real_substitution_problems)
                    if op == "remove":
                        changed.update(_db.remove_item_from_recipes(conn, targets, *e.item))
                    elif op == "scale":
                        changed.update(_db.scale_item_in_recipes(conn, targets, *e.item, e.amount))
                    elif op == "replace":
                        changed.update(_db.substitute_item_in_recipes(conn, targets, *e.item, *e.replacement))
                    else:
                        kind, item_id = e.item
                        name = _whatif.item_name(conn, e.item)
                        for rid in ch["direct"]:
                            servings = float((_db.recipe_get(conn, rid) or {"servings": 1})["servings"] or 1)
                            qty = _whatif_add_qty(conn, e, servings)
                            if kind == "food":
                                _db.recipe_add_ingredient(conn, rid, item_id, name, qty, _db.amount_text(kind, qty))
                            else:
                                _db.recipe_add_ingredient(conn, rid, 0, name, qty, _db.amount_text(kind, qty),
                                                          ref_recipe_id=item_id)
                            changed.add(rid)
        if page == "recipes":
            for recipe_id in changed:
                _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
    return _whatif_back(page, query, applied=len(changed))


@app.get("/analysis/food-use-recipes", response_class=HTMLResponse)
def analysis_food_use_recipes(
    request: Request,
    mode: str = Query(default="all"),
    ranges_raw: str = Query(default=""),
    recipe_ids: str = Query(default=""),
    protein_only: bool = Query(default=False),
    name_filter: str = Query(default="", alias="name"),
    sort: str = Query(default="frequency"),
    substituted: int = Query(default=0),
    error: str = Query(default=""),
    done: str = Query(default=""),
    old_code: str = Query(default=""),
    new_code: str = Query(default=""),
    sub_kind: str = Query(default=""),
    sub_id: int | None = Query(default=None),
):
    """Food use in recipes: frequency-of-use table across a chosen set of
    (container) recipes — how many of them use a given food or sub-recipe as
    an ingredient, directly or nested. mode selects ALL recipes ("all",
    default), a date range by when the recipe was created ("range"), or
    specific recipe IDs ("ids"). `name` (name_filter: the loop below uses
    `name`) then narrows the table to foods and
    recipes whose name contains every word typed; it changes only which rows
    show, never the selection the counts and percentages are taken over.

    sub_kind/sub_id pre-fill the "Replace this" side of the substitute form —
    used to deep-link here from a delete-blocked message (Food Cache, Custom
    Food Profiles) with the blocking food already selected as the thing to
    replace, scoped to exactly the recipes that were blocking the deletion.
    """
    with _db.get_db() as conn:
        recipes_by_id, ranges, missing_ids = _parse_food_use_recipes_selection(conn, mode, ranges_raw, recipe_ids)
    requested_ids = _parse_id_list_tokens(recipe_ids) if mode == "ids" else []

    agg: dict[tuple, dict] = {}
    with _db.get_db() as conn:
        for recipe_id in recipes_by_id:
            items = _db.recipe_expand_ingredient_use(conn, recipe_id)
            seen: set = set()
            for fdc_id, name, kind, has_protein, ref_recipe_id in items:
                if fdc_id is not None:
                    key = (fdc_id, "food")
                elif ref_recipe_id is not None:
                    key = ("recipe", ref_recipe_id)
                else:
                    key = (kind, name)
                if key in seen:
                    continue
                seen.add(key)
                entry = agg.setdefault(key, {
                    "name": name, "fdc_id": fdc_id, "kind": kind, "has_protein": has_protein,
                    "recipe_id": ref_recipe_id, "container_ids": set(),
                })
                entry["container_ids"].add(recipe_id)
            # Only ingredients listed straight in a selected recipe can be
            # substituted (see substitute_item_in_recipes); a nested
            # sub-recipe's own ingredients are reachable only when that
            # sub-recipe is itself in the selection.
            for ing in _db.recipe_get_ingredients(conn, recipe_id):
                if ing["ref_recipe_id"]:
                    direct_key = ("recipe", ing["ref_recipe_id"])
                else:
                    direct_key = (ing["fdc_id"], "food")
                if direct_key in agg:
                    agg[direct_key].setdefault("direct_container_ids", set()).add(recipe_id)

    rows_all = list(agg.values())
    if protein_only:
        rows_all = [r for r in rows_all if r["has_protein"]]
    name_filter = name_filter.strip()
    rows_before_name = len(rows_all)
    name_code = _typed_code(name_filter)
    if name_code:
        rows_all = [r for r in rows_all
                    if name_code == (("recipe", r["recipe_id"]) if r["recipe_id"] else ("food", r["fdc_id"]))]
    elif name_filter:
        match = _list_filter(name_filter)
        rows_all = [r for r in rows_all if match(r["name"])]

    sort_keys = {
        "frequency": lambda e: (-len(e["container_ids"]), e["name"].lower()),
        "food":      lambda e: (e["name"].lower(),),
        "id":        lambda e: _code_sort_key(_item_code(e)),
    }
    rows_sorted = sorted(rows_all, key=sort_keys.get(sort, sort_keys["frequency"]))
    total_recipes = len(recipes_by_id)
    result_rows = [{
        "fdc_id":      r["fdc_id"],
        "code":        _item_code(r),
        "name":        r["name"],
        "kind":        r["kind"],
        "recipe_id":   r["recipe_id"],
        "count":       len(r["container_ids"]),
        "pct":         round(len(r["container_ids"]) / total_recipes * 100, 0) if total_recipes else 0,
        "recipe_ids":  sorted(r["container_ids"]),
        "direct_recipes": len(r.get("direct_container_ids", ())),
    } for r in rows_sorted]

    return templates.TemplateResponse(request, "analysis_food_use_recipes.html", {
        "mode":           mode,
        "ranges":         ranges,
        "ranges_raw":     ranges_raw,
        "recipe_ids_raw": recipe_ids,
        "protein_only":   protein_only,
        "name":           name_filter,
        "rows_before_name": rows_before_name,
        "sort":           sort,
        "missing_ids":    missing_ids,
        "bad_dates":     _bad_date_lines(ranges_raw) if mode == "range" else [],
        "rows":           result_rows,
        "total_recipes":  total_recipes,
        "submitted":      mode == "all" or bool(ranges or requested_ids),
        "substituted":    substituted,
        "error":          error,
        "done":           done,
        "old_code":       old_code if error else "",
        "new_code":       new_code if error else "",
        "sub_kind":       sub_kind,
        "sub_id":         sub_id,
    })


@app.post("/analysis/food-use-recipes/substitute", response_class=RedirectResponse)
def analysis_food_use_recipes_substitute(
    mode: str = Form(...),
    ranges_raw: str = Form(""),
    recipe_ids: str = Form(""),
    protein_only: bool = Form(False),
    name: str = Form(""),
    sort: str = Form("frequency"),
    old_code: str = Form(...),
    new_code: str = Form(...),
):
    """Replace every ingredient occurrence of (old_kind, old_id) with
    (new_kind, new_id) across the recipes currently selected on the Food Use
    in Recipes page, then recompute DCP for every recipe actually changed
    (recompute_recipe_dcp cascades up to any ancestor recipe on its own)."""
    from urllib.parse import urlencode

    def _back(error: str | None = None, n: int = 0, message: str = "") -> RedirectResponse:
        params = {"mode": mode, "protein_only": protein_only, "sort": sort}
        if name.strip():
            params["name"] = name.strip()
        if mode == "range":
            params["ranges_raw"] = ranges_raw
        elif mode == "ids":
            params["recipe_ids"] = recipe_ids
        if error:
            params["error"] = error
            params.update({k: v.strip() for k, v in (("old_code", old_code), ("new_code", new_code)) if v.strip()})
        elif n:
            params["substituted"] = n
            if message:
                params["done"] = message
        # Lands on the change panel, which base.html opens, so the outcome shows.
        return RedirectResponse(f"/analysis/food-use-recipes?{urlencode(params)}#substitute-panel",
                                status_code=303)

    try:
        old_kind, old_id = _parse_code(old_code)
        new_kind, new_id = _parse_code(new_code)
    except ValueError as exc:
        return _back(error=str(exc))
    if old_kind == new_kind and old_id == new_id:
        return _back(error="Old and new selections are the same item.")
    try:
        with _db.get_db() as conn:
            old_name = _db.item_current_name(conn, old_kind, old_id)
            new_name = _db.item_current_name(conn, new_kind, new_id)
            if new_name is None:
                return _back(error=f"Nothing was replaced: the replacement code {new_code.strip()} "
                                   f"isn't a food in your Food Cache or one of your recipes. Check the code, "
                                   f"or pick the replacement by typing part of its name.")
            recipes_by_id, _, _ = _parse_food_use_recipes_selection(conn, mode, ranges_raw, recipe_ids)
            affected_ids = _db.substitute_item_in_recipes(
                conn, list(recipes_by_id), old_kind, old_id, new_kind, new_id
            )
            for recipe_id in affected_ids:
                _recipe_dcp.recompute_recipe_dcp(recipe_id, conn)
    except ValueError as exc:
        return _back(error=str(exc))
    if not affected_ids:
        what = _food_use_label(old_name, old_code) if old_name else old_code.strip()
        why = ("isn't an ingredient of any of the selected recipes"
               if old_name else "isn't a food in your Food Cache or one of your recipes")
        return _back(error=f"Nothing was replaced: {what} {why}. Check the code, or tick its row in the table below.")
    n = len(affected_ids)
    return _back(n=n, message=f"Replaced {_food_use_label(old_name, old_code)} with "
                              f"{_food_use_label(new_name, new_code)} in {n} recipe{'s' if n != 1 else ''}.")


@app.get("/manual", response_class=HTMLResponse)
def manual(request: Request):
    """The manual inside NuMa's own window, under the main menu.

    The manual is a standalone page (its own sidebar, scroll-spy and search
    all keyed to the whole browser viewport), so rather than restyle it this
    page frames it: the normal menu, a note on getting back, and an iframe of
    /manual/page that fills the rest of the window. A #anchor on /manual is
    passed on to the frame by the page's script."""
    return templates.TemplateResponse(request, "manual_frame.html", {})


@app.get("/manual/page", response_class=HTMLResponse)
def manual_page(request: Request):
    """The manual's own HTML, shown in /manual's frame."""
    from numa_app.services.manual_build import rebuild_manual_if_stale
    # Rebuild only ever applies to the baked-in copy (it has a .md source
    # beside it); a downloaded manual is html-only and must never be rebuilt.
    rebuild_manual_if_stale()
    active = _manual_update.get_active_manual(_MANUAL)
    if not active["path"].exists():
        return HTMLResponse("<p>User manual not found. Run <code>make manual</code> to generate it.</p>", status_code=404)
    return HTMLResponse(active["path"].read_text(encoding="utf-8"))


@app.get("/disclaimer", response_class=HTMLResponse)
def disclaimer(request: Request):
    if not _DISCLAIMER_MD.exists():
        return HTMLResponse("<p>Disclaimer not found.</p>", status_code=404)
    body = _md.markdown(_DISCLAIMER_MD.read_text(encoding="utf-8"), extensions=["footnotes"])
    return templates.TemplateResponse(request, "disclaimer.html", {"body": body})


# ── Foods rich in… (Analysis → 6) ─────────────────────────────────────────────

_RICH_IN_LIMITS = (10, 25, 50, 100)


# The bundled tables Foods rich in… ranks, in display order: (key, name).
_RICH_IN_TABLES = [("usda", "USDA FoodData Central (SR Legacy and Foundation Foods)"), *_STATIC_SOURCES]


def _rich_in_bundled_foods() -> list[dict]:
    """Every food in the bundled tables, tagged with its source key."""
    foods = [{**f, "source": "usda"} for f in _usda_local.all_foods()]
    for key, _name in _STATIC_SOURCES:
        foods += [{**f, "source": key} for f in _STATIC_SOURCE_MODULES[key].all_foods()]
    return foods


def _use_counts(uses: dict) -> dict:
    """{recipes: n, meals: n} from db.item_uses(), for a detail page's
    "Used in" line."""
    return {"recipes": len(uses["recipes"]), "meals": len(uses["meals"])}


@app.get("/analysis/used-in", response_class=HTMLResponse)
def analysis_used_in(request: Request, food: int | None = None, recipe: int | None = None):
    """Every recipe and meal that uses one food or one recipe, directly or
    through a recipe — reached from the "Used in" count on a food's or a
    recipe's page (db.item_uses). Read-only."""
    with _db.get_db() as conn:
        if food is not None:
            row = _db.get_cached_food(conn, food)
            if row is None:
                return RedirectResponse("/food/cache", status_code=303)
            item = {"kind": "food", "id": food, "name": row["name"], "href": f"/food/{food}"}
            uses = _db.item_uses(conn, fdc_id=food)
        elif recipe is not None:
            row = _db.recipe_get(conn, recipe)
            if row is None:
                return RedirectResponse("/recipes", status_code=303)
            item = {"kind": "recipe", "id": recipe, "name": row["name"], "href": f"/recipe/{recipe}"}
            uses = _db.item_uses(conn, recipe_id=recipe)
        else:
            return RedirectResponse("/summary", status_code=303)
    return templates.TemplateResponse(request, "analysis_used_in.html", {"item": item, **uses})


@app.get("/analysis/rich-in", response_class=HTMLResponse)
def analysis_rich_in(
    request: Request,
    nutrient: str = Query(default=""),
    basis: str = Query(default="kcal"),
    hide: list[str] = Query(default=["1"]),
    name: str = Query(default=""),
    limit: int = Query(default=25),
    added: int | None = Query(default=None),
    diet: str = Query(default=""),
):
    """Foods rich in one nutrient: the Food Cache ranked first, then the
    bundled national tables (numa_app/services/rich_in.py). Nothing is
    written here; "Add to cache" posts to /analysis/rich-in/add."""
    choices = [(k, lbl) for k, lbl in _rich_in.choices() if k not in _hidden_nutrients()]
    keys = {k for k, _ in choices}
    nutrient = nutrient if nutrient in keys else ""
    basis = basis if basis in _rich_in.BASES else "kcal"
    if nutrient == "calories":
        basis = "g"
    hide_concentrated = "1" in hide   # the form sends "0" always, plus "1" when ticked
    limit = limit if limit in _RICH_IN_LIMITS else 25
    # The saved dietary preference (Settings → 3) unless this page's own
    # switch picked another; the switch never changes the setting.
    saved_diet = _current_diet_pref()
    diet = diet if diet in _VALID_DIET_PREFS else saved_diet
    words = name.lower().split()
    ctx = {"choices": choices, "nutrient": nutrient, "basis": basis, "hide": hide_concentrated,
           "name": name, "limit": limit, "limits": _RICH_IN_LIMITS,
           "min_kcal": _rich_in.MIN_KCAL_PER_100G, "cache_rows": [], "bundled_rows": [],
           "added_food": None, "source_names": dict(_RICH_IN_TABLES),
           "diet": diet, "saved_diet": saved_diet, "diet_labels": _DIET_LABELS}
    with _db.get_db() as conn:
        if added is not None:
            row = _db.get_cached_food(conn, added)
            if row:
                code = _classify_food_id(row["fdc_id"])
                ctx["added_food"] = {"fdc_id": row["fdc_id"], "name": row["name"],
                                     "code": code[0] if code else ""}
        if not nutrient:
            return templates.TemplateResponse(request, "analysis_rich_in.html", ctx)
        rows = [r for r in _db.list_cached_foods(conn) if not _db.is_version_id(r["fdc_id"])]
        cached_ids = {r["fdc_id"] for r in rows}
        skipped: list[dict] = []
        cache_rows = _rich_in.rank(_rich_in.cache_foods(rows), nutrient, basis, limit=limit,
                                   hide_concentrated=hide_concentrated, name_words=words,
                                   skipped=skipped, diet_pref=diet)
        for r in cache_rows:
            code = _classify_food_id(r["fdc_id"])
            r["code"], r["source_label"] = code if code else ("", "")
    bundled = [f for f in _rich_in_bundled_foods() if f["fdc_id"] not in cached_ids]
    ctx.update({
        "cache_rows": cache_rows,
        "bundled_rows": _rich_in.rank(bundled, nutrient, basis, limit=limit,
                                      hide_concentrated=hide_concentrated, name_words=words,
                                      skipped=skipped, diet_pref=diet),
        "skipped": skipped,
        "label": dict(choices)[nutrient],
        "unit": _rich_in.unit_of(nutrient),
        "bundled_total": len(bundled),
    })
    return templates.TemplateResponse(request, "analysis_rich_in.html", ctx)


@app.post("/analysis/rich-in/add", response_class=RedirectResponse)
def analysis_rich_in_add(fdc_id: int = Form(...), query: str = Form("")):
    """Add one bundled-table food to the Food Cache, then back to the same
    list, which now shows it with the cache's foods."""
    from urllib.parse import urlencode
    if not (_usda_local.has(fdc_id) or _food_ids_source_key(fdc_id) in _STATIC_SOURCE_MODULES):
        raise HTTPException(status_code=400, detail="Not a bundled-table food")
    _get_or_cache_source_food(fdc_id)
    params = [(k, v) for k, v in parse_qsl(query) if k != "added"] + [("added", str(fdc_id))]
    return RedirectResponse("/analysis/rich-in?" + urlencode(params), status_code=303)

"""
share_bundle.py — share any mix of foods and recipes as ONE CSV file, and
bring such a file in, item by item (Recipes → 4, Share foods & recipes).

The file
--------
One CSV, one table: every row has a `kind` ("food" or "recipe") and a `key`
(the item's identity across installs, incoming_decisions.food_key() /
recipe_key(); blank for an item that has none, which is then matched by
name). A food row carries csv_export's columns (name, nutrients per 100 g,
portions as JSON); a recipe has one row per ingredient with recipe_csv's
columns, its name in `name`, and a food its data-check marks in `marks`
(space-separated food_data_ignores keys: a nutrient group or one nutrient
"not needed", "portions", "calories_ok"; mark_keys()). A recipe travels with everything it needs:
every sub-recipe at any depth and every ingredient food
(recipe_csv.collect_recipe_bundle()). Ingredients are written under the
food's or sub-recipe's current name, so each one finds its food in the
same file.

Bringing one in
---------------
plan_import() sorts each incoming item against what the user has, matching
by key first (a starter food's starter_key, a USDA id, a starter recipe's
uid), then by name. Database numbers that differ between installs are
never an identity: a custom food goes by its name, and so does an older
version of a food (db.create_food_version, numbered per install from
-8,000,000,000), whose id would otherwise match an unrelated food elsewhere.

  new       — nothing matches: added, unless unticked.
  same      — the user's copy already holds this version: nothing to do.
  settled   — this version was answered before, or the user said "always
              keep mine" (incoming_decisions); or every differing value was
              offered before and turned down. Nothing is asked.
  conflict  — the user chooses. A food: keep mine / add it under another
              name / update the values I tick in my copy / always keep mine.
              A recipe: keep mine / add under another name / replace mine
              (fields and ingredients, in place, so meals that log it keep
              working) / always keep mine.

The tick list for a food comes from incoming_review.nutrient_review(), less
any value offered before at the same figure, plus each incoming mark the
user's copy lacks (a mark of theirs is never offered for removal, as a value
missing from the incoming copy isn't), less marks offered before. Its
defaults: an unedited starter copy takes the incoming version; anything else
keeps the user's. When ticked values would change a food already logged in
meals, the user can keep its current values for meals before a date, as on a
USDA Refresh (db.create_food_version): what they ate then is their history,
which the sender's file knows nothing about.

apply_import() writes the choices and records each answer in
incoming_decisions, so the same version is never asked about again.

Docs: README-numa-documentation.md, "Sharing foods and recipes in one file"
"""
from __future__ import annotations

import csv
import datetime
import io
import json
import re

import db as _db
from . import demo_data as _demo
from . import incoming_decisions as _dec
from . import incoming_review as _ir
from . import recipe_dcp as _recipe_dcp
from .csv_export import CSV_COLUMNS, NUTRIENT_COLUMNS, food_record
from .csv_import import _create_food, parse_food_row
from .recipe_csv import RECIPE_COLUMNS, collect_recipe_bundle, group_recipe_rows, recipe_records

BUNDLE_COLUMNS: list[str] = (["kind", "key"] + CSV_COLUMNS
                             + [c for c in RECIPE_COLUMNS if c != "recipe_name"]
                             + ["marks", "gi_estimate", "gi_source", "gi_withheld",
                                "diaas_estimate", "diaas_source"])

# "GI not needed" (Foods → 9): unlike the other marks it lives in the food's
# annotation (food_annotations.gi_no_prompt), not in food_data_ignores.
GI_MARK = "gi"
# The food's own estimates, offered one by one like its values (2026-12-02).
ESTIMATES: dict[str, str] = {"gi": "Glycemic index (GI)", "diaas": "DIAAS"}
# Written as the source of a shared estimate that came without one (the
# sender typed it in by hand), so the recipient's copy still says where it's from.
SHARED_SOURCE = "From a shared file (the sender's own estimate)"


def mark_keys() -> frozenset[str]:
    """Every data-check mark a shared food may carry: a nutrient group or one
    nutrient marked not needed, no portions needed, calories confirmed right,
    and GI not needed."""
    from . import data_completeness as _completeness
    from . import data_quality as _quality
    return _completeness.IGNORE_KEYS | {_quality.PORTIONS_IGNORE_KEY, _quality.CALORIES_OK_KEY, GI_MARK}


def mark_label(key: str, nutrient_labels: dict[str, str] | None = None) -> str:
    """A mark in words, for the import review."""
    from . import data_completeness as _completeness
    from . import data_quality as _quality
    if key == _quality.CALORIES_OK_KEY:
        return "These calories are right (no calorie check)"
    if key == _quality.PORTIONS_IGNORE_KEY:
        return "No portions needed"
    if key == GI_MARK:
        return "Glycemic index (GI): not needed"
    name = _completeness.GROUP_LABELS.get(key) or (nutrient_labels or {}).get(key) or key
    return f"{name}: not needed"


def _local_marks(conn, fdc_id: int) -> set[str]:
    marks = set(_db.food_data_ignores(conn).get(fdc_id, set())) & mark_keys()
    ann = _db.get_food_annotation(conn, fdc_id)
    if ann is not None and ann["gi_no_prompt"]:
        marks.add(GI_MARK)
    return marks


def _local_estimates(conn, fdc_id: int) -> dict[str, float | None]:
    ann = _db.get_food_annotation(conn, fdc_id)
    return {"gi": ann["gi_estimate"] if ann else None, "diaas": ann["diaas_estimate"] if ann else None}


def _estimate_columns(conn, fdc_id: int) -> dict:
    """A food's estimates for the file. A GI goes only if NuMa may share it
    (demo_data.shippable_gi(): never a value from the Atkinson 2021 tables,
    whose license forbids passing them on); one held back sets gi_withheld,
    so the recipient's review can say why it's missing."""
    ann = _db.get_food_annotation(conn, fdc_id)
    if ann is None:
        return {}
    out: dict = {}
    gi = _demo.shippable_gi(ann)
    if gi:
        out.update(gi_estimate=_fmt(gi["estimate"]), gi_source=gi["source"] or "")
    elif ann["gi_estimate"] is not None:
        out["gi_withheld"] = "1"
    if ann["diaas_estimate"] is not None:
        out.update(diaas_estimate=_fmt(ann["diaas_estimate"]), diaas_source=ann["diaas_source"] or "")
    return out

_KEY_OK = re.compile(r"^(food:\d+|food:-\d+|starter-food:-?\d+|recipe:[0-9a-f]{8,64})$")


# ── Identity of the user's own items ──────────────────────────────────────

def _starter_ids() -> set[int]:
    return {f["fdc_id"] for f in _demo.DEMO_FOODS}


def local_food_key(row) -> str:
    """The key a food in this database is shared under. A custom food is a
    starter food when it was loaded as one (starter_key), or, in the
    curator's own database, when it is a starred original of one."""
    fid = row["fdc_id"]
    if _db.is_version_id(fid):
        # Numbered per install: the same id is another food elsewhere.
        return _dec.food_key(name=row["name"])
    if row["starter_key"]:
        return _dec.food_key(starter_id=row["starter_key"])
    if _demo._is_local_only(fid):
        if str(row["name"]).startswith("*") and fid in _starter_ids():
            return _dec.food_key(starter_id=fid)
        return _dec.food_key(name=row["name"])
    return _dec.food_key(fdc_id=fid)


def _local_recipe_key(conn, row, *, stamp: bool) -> str:
    uid = row["starter_uid"]
    if not uid and stamp and str(row["name"]).startswith("*"):
        uid = _demo.ensure_recipe_uid(conn, row["id"])
    return _dec.recipe_key(uid=uid, name=row["name"])


# ── Export ────────────────────────────────────────────────────────────────

def build_bundle(conn, food_ids: list[int], recipe_ids: list[int]) -> tuple[str, dict]:
    """CSV text holding the chosen foods and recipes, plus every sub-recipe
    and ingredient food the recipes need. Returns (text, counts), counts
    {"foods", "recipes"} of what went in. A starred recipe of the curator's
    gets its permanent uid here if it has none yet, as the starter export
    does."""
    recipes, ing_food_rows = collect_recipe_bundle(conn, list(dict.fromkeys(recipe_ids)))
    foods: dict[int, object] = {}
    for fid in list(dict.fromkeys(food_ids)):
        row = _db.get_cached_food(conn, fid)
        if row is not None:
            foods[fid] = row
    for row in ing_food_rows:
        foods.setdefault(row["fdc_id"], row)
    food_names = {fid: row["name"] for fid, row in foods.items()}
    recipe_names = {e["row"]["id"]: e["row"]["name"] for e in recipes}

    def ingredient_name(ing) -> str:
        if ing["ref_recipe_id"]:
            return recipe_names.get(ing["ref_recipe_id"], ing["food_name"])
        return food_names.get(ing["fdc_id"], ing["food_name"])

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=BUNDLE_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in sorted(foods.values(), key=lambda r: str(r["name"]).lower()):
        key = local_food_key(row)
        writer.writerow({"kind": "food", "key": "" if key.startswith("food-name:") else key,
                         **food_record(row), "marks": " ".join(sorted(_local_marks(conn, row["fdc_id"]))),
                         **_estimate_columns(conn, row["fdc_id"])})
    for entry in recipes:
        key = _local_recipe_key(conn, entry["row"], stamp=True)
        for rec in recipe_records(entry, ingredient_name):
            name = rec.pop("recipe_name")
            writer.writerow({"kind": "recipe", "key": "" if key.startswith("recipe-name:") else key,
                             "name": name, **rec})
    return buf.getvalue(), {"foods": len(foods), "recipes": len(recipes)}


# ── Reading a file ────────────────────────────────────────────────────────

def _clean_key(raw: str, kind: str) -> str:
    raw = (raw or "").strip()
    if not _KEY_OK.match(raw):
        return ""
    if kind == "food" and raw.startswith("food:"):
        # A custom food's id, or an older version's, means nothing on
        # another install.
        fid = int(raw.split(":", 1)[1])
        return "" if _demo._is_local_only(fid) or _db.is_version_id(fid) else raw
    if kind == "food":
        return raw if raw.startswith(("food:", "starter-food:")) else ""
    return raw if raw.startswith("recipe:") else ""


def parse_bundle(text: str) -> tuple[list[dict], list[dict], list[str]]:
    """(foods, recipes, warnings). Foods are csv_import food dicts, recipes
    recipe_csv recipe dicts, each with its "key" (blank when it has none)."""
    warnings: list[str] = []
    reader = csv.DictReader(io.StringIO(text))
    fields = reader.fieldnames or []
    if "kind" not in fields or "name" not in fields:
        warnings.append("This isn't a NuMa shared file: it has no 'kind' and 'name' columns. "
                        "(A file from Food Cache → Export CSV goes in through Foods → Food Cache → Import CSV, "
                        "and a recipe's .zip through Recipes → 2.)")
        return [], [], warnings
    foods: list[dict] = []
    seen_foods: set[str] = set()
    recipe_rows: list[tuple[int, dict]] = []
    recipe_keys: dict[str, str] = {}
    for i, row in enumerate(reader, 2):  # row 1 is the header
        kind = (row.get("kind") or "").strip().lower()
        if kind == "food":
            food = parse_food_row(i, row, warnings)
            if food is None:
                continue
            norm = _dec.norm_name(food["name"])
            if norm in seen_foods:
                warnings.append(f"Row {i}: a second food named {food['name']!r} — skipped.")
                continue
            seen_foods.add(norm)
            food["key"] = _clean_key(row.get("key"), "food")
            food["marks"] = sorted(set((row.get("marks") or "").split()) & mark_keys())
            food["estimates"] = _read_estimates(i, row, warnings)
            food["gi_withheld"] = (row.get("gi_withheld") or "").strip() == "1"
            foods.append(food)
        elif kind == "recipe":
            name = (row.get("name") or "").strip()
            recipe_rows.append((i, {**row, "recipe_name": name}))
            recipe_keys.setdefault(name, _clean_key(row.get("key"), "recipe"))
        else:
            warnings.append(f"Row {i}: kind {row.get('kind')!r} is neither 'food' nor 'recipe' — skipped.")
    recipes = group_recipe_rows(recipe_rows, warnings)
    for r in recipes:
        r["key"] = recipe_keys.get(r["name"], "")
    return foods, recipes, warnings


def _read_estimates(i: int, row: dict, warnings: list[str]) -> dict:
    """{"gi"/"diaas": (value, source)} for the estimates a food row carries."""
    out = {}
    for key, label in ESTIMATES.items():
        raw = (row.get(f"{key}_estimate") or "").strip()
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            warnings.append(f"Row {i}: {label} {raw!r} isn't a number — left out.")
            continue
        if value < 0:
            warnings.append(f"Row {i}: {label} {raw!r} can't be below 0 — left out.")
            continue
        out[key] = (value, (row.get(f"{key}_source") or "").strip() or None)
    return out


def food_memory_key(food: dict) -> str:
    return food["key"] or _dec.food_key(name=food["name"])


def recipe_memory_key(recipe: dict) -> str:
    return recipe["key"] or _dec.recipe_key(name=recipe["name"])


def incoming_food_hash(food: dict) -> str:
    est = {k: v for k, (v, _src) in (food.get("estimates") or {}).items()}
    return _dec.food_hash(food["nutrients"], food["portions"], food.get("marks"), est)


def _incoming_ingredients(recipe: dict) -> list[tuple]:
    return [(i["food_name"], i["amount"], i["unit"], "recipe" if i["is_subrecipe"] else "food")
            for i in recipe["ingredients"]]


def incoming_recipe_hash(recipe: dict) -> str:
    return _dec.recipe_hash(recipe["description"], recipe["servings"], recipe["instructions"],
                            _incoming_ingredients(recipe))


# ── Matching against this database ────────────────────────────────────────

def _match_food(conn, food: dict, by_name: dict[str, object]):
    key = food["key"]
    if key.startswith("starter-food:"):
        sid = key.split(":", 1)[1]
        row = conn.execute("SELECT * FROM foods WHERE starter_key = ?", (sid,)).fetchone()
        if row is None:
            try:
                own = _db.get_cached_food(conn, int(sid))
            except ValueError:
                own = None
            if own is not None and str(own["name"]).startswith("*"):
                row = own  # the curator's own original
        if row is not None:
            return row
    elif key.startswith("food:"):
        row = _db.get_cached_food(conn, int(key.split(":", 1)[1]))
        if row is not None:
            return row
    return by_name.get(_dec.norm_name(food["name"]))


def _match_recipe(conn, recipe: dict, by_name: dict[str, object]):
    if recipe["key"].startswith("recipe:"):
        row = conn.execute("SELECT * FROM recipes WHERE starter_uid = ?",
                           (recipe["key"].split(":", 1)[1],)).fetchone()
        if row is not None:
            return row
    return by_name.get(_dec.norm_name(recipe["name"]))


def _is_starter_food(row) -> bool:
    return bool(row["starter_key"]) or row["fdc_id"] in _starter_ids()


def _local_ingredients(conn, rid: int) -> list[tuple]:
    """A recipe's ingredients as (name, amount, unit, kind), each named as
    its food or sub-recipe is named now — the way build_bundle() writes them."""
    out = []
    for ing in _db.recipe_get_ingredients(conn, rid):
        name = ing["food_name"]
        if ing["ref_recipe_id"]:
            sub = _db.recipe_get(conn, ing["ref_recipe_id"])
            name = sub["name"] if sub else name
        elif ing["fdc_id"]:
            f = _db.get_cached_food(conn, ing["fdc_id"])
            name = f["name"] if f else name
        out.append((name, ing["amount"], ing["unit"] or "", "recipe" if ing["ref_recipe_id"] else "food"))
    return out


def _local_recipe_hash(conn, row) -> str:
    return _dec.recipe_hash(row["description"], row["servings"], row["instructions"],
                            _local_ingredients(conn, row["id"]))


def _fmt(v) -> str:
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v or "")


def _recipe_changes(conn, row, recipe: dict) -> list[str]:
    """Plain-language differences between the user's recipe and the incoming one."""
    out = []
    if (row["description"] or "").strip() != recipe["description"].strip():
        out.append("Description differs")
    if _fmt(row["servings"]) != _fmt(recipe["servings"]):
        out.append(f"Servings: {_fmt(row['servings'])} → {_fmt(recipe['servings'])}")
    if (row["instructions"] or "").strip() != recipe["instructions"].strip():
        out.append("Instructions differ")
    mine = {_dec.norm_name(n): (n, a, u) for n, a, u, _k in _local_ingredients(conn, row["id"])}
    theirs = {_dec.norm_name(n): (n, a, u) for n, a, u, _k in _incoming_ingredients(recipe)}
    for k, (n, a, u) in theirs.items():
        if k not in mine:
            out.append(f"Ingredient added: {_fmt(a)} {u} {n}".replace("  ", " "))
        elif (_fmt(mine[k][1]), mine[k][2].strip()) != (_fmt(a), u.strip()):
            out.append(f"{n}: {_fmt(mine[k][1])} {mine[k][2]} → {_fmt(a)} {u}")
    for k, (n, a, u) in mine.items():
        if k not in theirs:
            out.append(f"Ingredient removed: {n}")
    return out


def _free_name(name: str, taken: set[str]) -> str:
    base = f"{name} (shared {datetime.date.today().isoformat()})"
    cand, n = base, 2
    while _dec.norm_name(cand) in taken:
        cand, n = f"{base} {n}", n + 1
    return cand


# ── The plan ──────────────────────────────────────────────────────────────

def plan_import(conn, foods: list[dict], recipes: list[dict], groups) -> dict:
    """Sort every incoming item (see the module docstring). groups: the
    nutrient groups the review lists ([(group, [(key, label, unit)])]).
    Returns {"foods": [...], "recipes": [...]}, one plan dict per item, in
    file order; each has idx, name, status, key (the memory key), hash, and
    for a match its local id and name."""
    food_by_name = {}
    for r in _db.list_cached_foods(conn, include_archived=True):
        food_by_name.setdefault(_dec.norm_name(r["name"]), r)
    recipe_by_name = {}
    for r in _db.recipe_list(conn, include_archived=True):
        recipe_by_name.setdefault(_dec.norm_name(r["name"]), r)
    taken_foods = set(food_by_name)
    taken_recipes = set(recipe_by_name)
    nutrient_labels = {k: label for _g, fields in groups for k, label, _u in fields}
    today = datetime.date.today().isoformat()

    food_plans = []
    for idx, food in enumerate(foods):
        key, h = food_memory_key(food), incoming_food_hash(food)
        plan = {"idx": idx, "kind": "food", "name": food["name"], "key": key, "hash": h, "status": "new",
                "local_id": None, "local_name": None, "always": False}
        row = _match_food(conn, food, food_by_name)
        if row is not None:
            row = _db.get_cached_food(conn, row["fdc_id"])  # every column
            plan.update(local_id=row["fdc_id"], local_name=row["name"])
            current = json.loads(row["nutrients_json"]) if row["nutrients_json"] else {}
            portions = json.loads(row["portions_json"] or "[]") or []
            memory = _dec.get(conn, key)
            starter = _is_starter_food(row)
            edited = bool(row["user_edited"]) or (starter and _demo.edited_since_load(conn, "foods", row["fdc_id"]))
            incoming_marks = set(food.get("marks") or [])
            new_marks = incoming_marks - _local_marks(conn, row["fdc_id"])
            mine_est = _local_estimates(conn, row["fdc_id"])
            new_est = {k: (v, src) for k, (v, src) in (food.get("estimates") or {}).items()
                       if mine_est.get(k) is None or not _ir._same(mine_est[k], v)}
            if (_dec.food_hash(current, portions) == _dec.food_hash(food["nutrients"], food["portions"])
                    and not new_marks and not new_est):
                plan["status"] = "same"
            elif memory and (memory["always_keep"] or memory["content_hash"] == h):
                plan.update(status="settled", always=bool(memory["always_keep"]))
            else:
                take = starter and not edited
                review = _ir.nutrient_review(current, food["nutrients"], groups, prefer_incoming=take)
                seen = _dec.seen_values(conn, key)
                kept_groups, offered_before = [], 0
                for g in review["groups"]:
                    fields = []
                    for f in g["fields"]:
                        if f["key"] in seen and _ir._same(seen[f["key"]], f["incoming"]):
                            offered_before += 1
                        else:
                            fields.append(f)
                    if fields:
                        kept_groups.append({**g, "fields": fields})
                new_portions = _ir.new_portions(portions, food["portions"])
                seen_marks = set(seen.get("_marks") or [])
                offered_before += len(new_marks & seen_marks)
                mark_rows = [{"key": k, "label": mark_label(k, nutrient_labels), "checked": take}
                             for k in sorted(new_marks - seen_marks)]
                # Estimates, as values: one the user lacks is ticked; a
                # different one only when the incoming copy should win.
                seen_est = seen.get("_estimates") or {}
                estimate_rows = []
                for k, (v, src) in new_est.items():
                    if k in seen_est and _ir._same(seen_est[k], v):
                        offered_before += 1
                        continue
                    fill = mine_est.get(k) is None
                    estimate_rows.append({"key": k, "label": ESTIMATES[k], "current": mine_est.get(k),
                                          "incoming": v, "source": src,
                                          "status": "fill" if fill else "differs", "checked": fill or take})
                if not kept_groups and not new_portions and not mark_rows and not estimate_rows:
                    plan["status"] = "settled"
                else:
                    plan.update(status="conflict", groups=kept_groups, portion_rows=new_portions,
                                mark_rows=mark_rows, estimate_rows=estimate_rows,
                                gi_withheld=food.get("gi_withheld", False), today=today,
                                meal_items_before=_db.meal_items_before(conn, row["fdc_id"], today)
                                if kept_groups or new_portions or estimate_rows else 0,
                                same_count=review["same_count"], offered_before=offered_before,
                                edited=edited, starter=starter,
                                default="update" if take else "keep",
                                suggested_name=_free_name(food["name"], taken_foods))
        if plan["status"] == "new":
            plan["gi_withheld"] = food.get("gi_withheld", False)
        food_plans.append(plan)

    recipe_plans = []
    for idx, recipe in enumerate(recipes):
        key, h = recipe_memory_key(recipe), incoming_recipe_hash(recipe)
        plan = {"idx": idx, "kind": "recipe", "name": recipe["name"], "key": key, "hash": h, "status": "new",
                "local_id": None, "local_name": None, "always": False,
                "ingredient_count": len(recipe["ingredients"])}
        row = _match_recipe(conn, recipe, recipe_by_name)
        if row is not None:
            row = _db.recipe_get(conn, row["id"])
            plan.update(local_id=row["id"], local_name=row["name"])
            memory = _dec.get(conn, key)
            if _local_recipe_hash(conn, row) == h:
                plan["status"] = "same"
            elif memory and (memory["always_keep"] or memory["content_hash"] == h):
                plan.update(status="settled", always=bool(memory["always_keep"]))
            else:
                starter = bool(row["starter_uid"])
                edited = starter and _demo.edited_since_load(conn, "recipes", row["id"])
                plan.update(status="conflict", changes=_recipe_changes(conn, row, recipe),
                            edited=edited, starter=starter,
                            default="replace" if starter and not edited else "keep",
                            suggested_name=_free_name(recipe["name"], taken_recipes))
        recipe_plans.append(plan)
    return {"foods": food_plans, "recipes": recipe_plans}


# ── Applying the choices ──────────────────────────────────────────────────

FOOD_ACTIONS = {"add", "skip", "keep", "rename", "update", "always"}
RECIPE_ACTIONS = {"add", "skip", "keep", "rename", "replace", "always"}


def _add_food(conn, food: dict, name: str, *, with_identity: bool) -> int:
    """Create the incoming food. with_identity: keep its USDA id / starter
    identity (a renamed copy is a separate food, so it doesn't)."""
    key = food["key"] if with_identity else ""
    if key.startswith("food:"):
        gid = int(key.split(":", 1)[1])
        if _db.get_cached_food(conn, gid) is None:
            _db.cache_food(conn, gid, name, food["data_type"], food["brand"], food["serving_size"],
                           food["serving_unit"], food["nutrients"], food["portions"],
                           notes=food["notes"], from_source=False)
            return gid
    fid = _create_food(conn, {**food, "name": name})
    if key.startswith("starter-food:"):
        sid = key.split(":", 1)[1]
        if conn.execute("SELECT 1 FROM foods WHERE starter_key = ?", (sid,)).fetchone() is None:
            conn.execute("UPDATE foods SET starter_key = ? WHERE fdc_id = ?", (sid, fid))
    return fid


def _seen(food: dict) -> dict:
    """What incoming_decisions keeps as offered: the nutrient values, the
    marks under "_marks" and the estimates under "_estimates" (no nutrient
    key starts with "_")."""
    return {**food["nutrients"], "_marks": list(food.get("marks") or []),
            "_estimates": {k: v for k, (v, _src) in (food.get("estimates") or {}).items()}}


def _write_marks(conn, fdc_id: int, marks) -> None:
    """Add these data-check marks to a food; never removes one."""
    for key in marks or []:
        if key == GI_MARK:
            _db.upsert_food_annotation(conn, fdc_id, gi_no_prompt=1)
        elif key in mark_keys():
            _db.set_food_data_ignore(conn, fdc_id, key, True)


def _write_estimates(conn, fdc_id: int, estimates: dict, keys) -> None:
    """Save these incoming estimates ({key: (value, source)}) as the food's
    own, each with its source (SHARED_SOURCE when the sender typed it in)."""
    for key in keys:
        if key not in estimates:
            continue
        value, source = estimates[key]
        if key == "gi":
            _db.upsert_food_annotation(conn, fdc_id, gi_estimate=value, gi_source=source or SHARED_SOURCE)
        elif key == "diaas":
            _db.upsert_food_annotation(conn, fdc_id, diaas_estimate=value,
                                       diaas_source=source or SHARED_SOURCE)


def _valid_date(value) -> str:
    try:
        return datetime.date.fromisoformat(str(value or "").strip()).isoformat()
    except ValueError:
        return ""


def apply_import(conn, foods: list[dict], recipes: list[dict], plan: dict, choices: dict) -> dict:
    """Write the user's choices. choices: {"foods": {idx: {"action", "name",
    "keys", "portions", "marks", "estimates", "keep_before"}}, "recipes": {idx: {"action", "name"}}}; an item
    with no usable choice gets its plan's default (new: add; conflict: the
    plan's default). Returns counts and warnings."""
    out = {"foods_added": 0, "foods_updated": 0, "foods_kept": 0, "meal_items_kept": 0,
           "recipes_added": 0, "recipes_replaced": 0, "recipes_kept": 0, "warnings": []}
    food_ids: dict[str, int] = {}   # incoming norm name -> local fdc_id
    changed_foods: list[int] = []

    for p in plan["foods"]:
        food = foods[p["idx"]]
        norm = _dec.norm_name(food["name"])
        c = choices.get("foods", {}).get(p["idx"], {})
        action = c.get("action")
        if p["status"] == "new":
            action = action if action in ("add", "skip") else "add"
            if action == "add":
                food_ids[norm] = _add_food(conn, food, food["name"], with_identity=True)
                _write_marks(conn, food_ids[norm], food.get("marks"))
                _write_estimates(conn, food_ids[norm], food.get("estimates") or {}, ESTIMATES)
                _dec.record(conn, p["key"], food["name"], p["hash"], seen=_seen(food))
                out["foods_added"] += 1
            continue
        if p["status"] in ("same", "settled"):
            food_ids[norm] = p["local_id"]
            continue
        action = action if action in FOOD_ACTIONS - {"add", "skip"} else p["default"]
        if action == "rename":
            name = (c.get("name") or "").strip() or p["suggested_name"]
            food_ids[norm] = _add_food(conn, food, name, with_identity=False)
            _write_marks(conn, food_ids[norm], food.get("marks"))
            _write_estimates(conn, food_ids[norm], food.get("estimates") or {}, ESTIMATES)
            out["foods_added"] += 1
        else:
            food_ids[norm] = p["local_id"]
        if action == "update":
            offered = {f["key"] for g in p["groups"] for f in g["fields"]}
            chosen = {k: float(food["nutrients"][k]) for k in c.get("keys", [])
                      if k in offered and k in food["nutrients"]}
            picked = {d.strip().lower() for d in c.get("portions", [])}
            additions = [x for x in p["portion_rows"] if str(x["description"]).strip().lower() in picked]
            marks = [k for k in c.get("marks", []) if k in {m["key"] for m in p.get("mark_rows", [])}]
            ests = [k for k in c.get("estimates", []) if k in {e["key"] for e in p.get("estimate_rows", [])}]
            keep_before = _valid_date(c.get("keep_before"))
            if keep_before and (chosen or additions or ests):
                kept = _db.create_food_version(conn, p["local_id"], keep_before)
                if kept:
                    out["meal_items_kept"] += kept["meal_items"]
            if chosen:
                _db.merge_user_supplied_nutrients(
                    conn, p["local_id"], chosen, overwrite=True,
                    notes=f"Values taken from a shared copy of {food['name']}",
                    mark_edited=not p.get("starter"))
            if additions:
                row = _db.get_cached_food(conn, p["local_id"])
                current = json.loads(row["portions_json"] or "[]") or []
                _db.update_food_fields(conn, p["local_id"], portions=current + additions)
            _write_marks(conn, p["local_id"], marks)
            _write_estimates(conn, p["local_id"], food.get("estimates") or {}, ests)
            if chosen or additions or ests:
                changed_foods.append(p["local_id"])
            if chosen or additions or marks or ests:
                out["foods_updated"] += 1
        elif action in ("keep", "always"):
            out["foods_kept"] += 1
        _dec.record(conn, p["key"], food["name"], p["hash"], seen=_seen(food),
                    always_keep=True if action == "always" else None)

    for fid in changed_foods:
        _recipe_dcp.cascade_food_change(fid, conn)

    recipe_ids: dict[str, int] = {}
    to_fill: list[tuple[int, dict, bool]] = []  # (local id, incoming recipe, replacing)
    for p in plan["recipes"]:
        recipe = recipes[p["idx"]]
        norm = _dec.norm_name(recipe["name"])
        c = choices.get("recipes", {}).get(p["idx"], {})
        action = c.get("action")
        if p["status"] == "new":
            action = action if action in ("add", "skip") else "add"
            if action == "skip":
                continue
            name = recipe["name"]
        elif p["status"] in ("same", "settled"):
            recipe_ids[norm] = p["local_id"]
            continue
        else:
            action = action if action in RECIPE_ACTIONS - {"add", "skip"} else p["default"]
            name = (c.get("name") or "").strip() or p["suggested_name"]
        if action in ("add", "rename"):
            rid = _db.recipe_create(conn, name, recipe["description"], recipe["servings"],
                                    recipe["instructions"], total_weight=recipe["total_weight"],
                                    total_weight_unit=recipe["total_weight_unit"],
                                    notes=recipe.get("notes") or None)
            if action == "add" and recipe["key"].startswith("recipe:"):
                uid = recipe["key"].split(":", 1)[1]
                if conn.execute("SELECT 1 FROM recipes WHERE starter_uid = ?", (uid,)).fetchone() is None:
                    conn.execute("UPDATE recipes SET starter_uid = ? WHERE id = ?", (uid, rid))
            recipe_ids[norm] = rid
            to_fill.append((rid, recipe, False))
            out["recipes_added"] += 1
        elif action == "replace":
            rid = p["local_id"]
            old = _db.recipe_get(conn, rid)
            _db.recipe_update(conn, rid, old["name"], recipe["description"], recipe["servings"],
                              recipe["instructions"], total_volume=old["total_volume"],
                              total_volume_unit=old["total_volume_unit"],
                              total_weight=recipe["total_weight"],
                              total_weight_unit=recipe["total_weight_unit"],
                              serving_size=old["serving_size"], complete=bool(old["complete"]),
                              introduction=old["introduction"],
                              notes=recipe.get("notes") or old["notes"])
            conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (rid,))
            recipe_ids[norm] = rid
            to_fill.append((rid, recipe, True))
            out["recipes_replaced"] += 1
        else:
            recipe_ids[norm] = p["local_id"]
            out["recipes_kept"] += 1
        _dec.record(conn, p["key"], recipe["name"], p["hash"],
                    always_keep=True if action == "always" else None)

    own_foods = {}
    for r in _db.list_cached_foods(conn, include_archived=True):
        own_foods.setdefault(_dec.norm_name(r["name"]), r["fdc_id"])
    own_recipes = {}
    for r in _db.recipe_list(conn, include_archived=True):
        own_recipes.setdefault(_dec.norm_name(r["name"]), r["id"])
    for rid, recipe, _replacing in to_fill:
        for ing in recipe["ingredients"]:
            norm = _dec.norm_name(ing["food_name"])
            if ing["is_subrecipe"]:
                ref = recipe_ids.get(norm) or own_recipes.get(norm)
                if ref is None or ref == rid:
                    out["warnings"].append(f"{recipe['name']}: sub-recipe {ing['food_name']!r} "
                                           "isn't in the file or your recipes — left out.")
                    continue
                _db.recipe_add_ingredient(conn, rid, 0, ing["food_name"], ing["amount"], ing["unit"],
                                          ing["notes"], ref_recipe_id=ref)
            else:
                fid = food_ids.get(norm) or own_foods.get(norm)
                if fid is None:
                    out["warnings"].append(f"{recipe['name']}: ingredient {ing['food_name']!r} "
                                           "isn't in the file or your foods — left out.")
                    continue
                _db.recipe_add_ingredient(conn, rid, fid, ing["food_name"], ing["amount"], ing["unit"],
                                          ing["notes"])
        if recipe["total_weight"] is None:
            _db.recipe_auto_weight(conn, rid)
        _recipe_dcp.recompute_recipe_dcp(rid, conn)
    return out


def choices_from_form(form, plan: dict) -> dict:
    """Read the import screen's fields: for a new item the checkbox
    food-<i>-add / recipe-<i>-add (unticked sends nothing, so it means
    skip); for a conflict food-<i>-action, food-<i>-name, food-<i>-keys
    (several), food-<i>-portions (several), food-<i>-marks (several),
    food-<i>-estimates (several: gi, diaas),
    food-<i>-keep_version with food-<i>-keep_before, recipe-<i>-action,
    recipe-<i>-name."""
    def _action(kind: str, p: dict) -> str:
        if p["status"] == "new":
            return "add" if form.get(f"{kind}-{p['idx']}-add") else "skip"
        return form.get(f"{kind}-{p['idx']}-action") or ""

    out: dict = {"foods": {}, "recipes": {}}
    for p in plan["foods"]:
        i = p["idx"]
        out["foods"][i] = {"action": _action("food", p),
                           "name": form.get(f"food-{i}-name") or "",
                           "keys": [k for k in form.getlist(f"food-{i}-keys") if k in NUTRIENT_COLUMNS],
                           "portions": form.getlist(f"food-{i}-portions"),
                           "marks": [k for k in form.getlist(f"food-{i}-marks") if k in mark_keys()],
                           "estimates": [k for k in form.getlist(f"food-{i}-estimates") if k in ESTIMATES],
                           "keep_before": (form.get(f"food-{i}-keep_before") or "")
                           if form.get(f"food-{i}-keep_version") else ""}
    for p in plan["recipes"]:
        i = p["idx"]
        out["recipes"][i] = {"action": _action("recipe", p),
                             "name": form.get(f"recipe-{i}-name") or ""}
    return out

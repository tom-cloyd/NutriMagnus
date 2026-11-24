"""
whatif.py — non-destructive "what if I removed / added / replaced / scaled X"
analysis across a chosen set of meals: daily nutrient totals before and after
a scenario (a list of edits), without writing anything.

The edits reach every depth through the optional `rewrite` hook on
recipe_nutrients.expand_recipe_ingredients() — a food used inside a recipe
inside a meal is removed or replaced just like one logged on the meal
directly. Removing a recipe also removes it where it was logged "as
individual ingredients" (one meal row per ingredient, no recipe row): the
rows tagged with it when logged (meal_items.from_recipe_id), even if altered
for that meal since; for rows logged before that tag existed, the rows whose
foods and amounts match the recipe's ingredients, all at one scale
(_logged_ingredient_sets). Either way they are taken out together. "add" puts an item on every day in the selection that has at least
one meal logged (never on days with nothing logged, matching
nutrient_trend.average_from_daily_totals: "didn't log" is not "ate nothing").

Read-only by design: meals store nutrient snapshots and recipe edits trigger
DCP recomputes, so nothing here may call a write helper. Even the day-profile
lookup is done without day_profile.ensure_day_profile()'s pinning.
Docs: README-numa-documentation.md, "analysis_whatif.html" and the Architecture tree entry for whatif.py; user-manual.md #whatif
"""
import csv
import io
import json
from dataclasses import dataclass, field

import db as _db
import diaas as _diaas
import profile as _profile
import usda as _usda
from numa_app.services import glycemic_load as _gl
from numa_app.services import water as _water
from numa_app.services import supplements as _supps
from numa_app.services.rda_status import rda_status
from numa_app.services.recipe_dcp import recipe_dcp_per_serving
from numa_app.services.recipe_nutrients import expand_recipe_ingredients, recipe_serving_grams

Item = tuple[str, int]          # ("food", fdc_id) | ("recipe", recipe_id)

OPS = ("remove", "add", "replace", "scale", "split")
REPLACE_BASES = ("grams", "factor", "servings", "stated")

# An added recipe ingredient this share of the recipe's weight or more, with
# no value for a nutrient, marks that nutrient's "after" as possibly low.
_UNKNOWN_SHARE = 0.10

SUMMARY_KEYS = ("calories", "protein_g", "dcp", "carbs_g", "sugar_g", "fat_g", "fiber_g", "gl")


class WhatIfError(ValueError):
    """A scenario that can't be evaluated as written (user-readable message)."""


@dataclass(frozen=True)
class Edit:
    """One change in a scenario.

    remove:  item, wherever it appears.
    scale:   item, wherever it appears, times `amount` (0.5 = half).
    replace: item -> replacement, wherever item appears. basis "grams" keeps
             the same weight, "factor" uses the old weight times `amount`,
             "servings" the same servings count (recipe to recipe only),
             "stated" uses `amount` in `unit` at each place.
    add:     item, `amount` in `unit`, once on every logged day (meals), or
             into each recipe (recipes): per "batch" or per "serving".
    split:   a recipe logged whole on a meal, as its individual ingredients
             instead (What-if: Meals only). The numbers don't change, since
             a logged recipe already counts as its ingredients; it is there
             for Apply for real, so a food inside the recipe can then be
             changed meal by meal.
    unit is "g" or "servings" (servings only for a recipe).
    """
    op: str
    item: Item
    replacement: Item | None = None
    amount: float | None = None
    unit: str = "g"
    basis: str = "grams"
    per: str = "batch"      # recipes page, add: "batch" (whole recipe) | "serving"


@dataclass
class _Ctx:
    conn: object
    edits: list[Edit]
    serving_g: dict[int, float | None] = field(default_factory=dict)
    recipe_servings: dict[int, float | None] = field(default_factory=dict)
    food_nuts: dict[int, dict] = field(default_factory=dict)
    current: int | None = None      # meal or recipe being evaluated, for hits
    hits: dict[int, set[int]] = field(default_factory=dict)   # edit index -> meal/recipe ids
    skip_rows: set[int] = field(default_factory=set)   # meal item ids removed as a recipe's logged ingredients
    row_scale: dict[int, float] = field(default_factory=dict)   # meal item id -> factor (recipe scaled as its logged ingredients)
    as_ingredients: dict[int, dict[int, list[int]]] = field(default_factory=dict)  # edit index -> meal id -> row ids (those removals/scales)
    loose: dict[int, set[int]] = field(default_factory=dict)  # edit index -> meal ids with unmatched-looking ingredients
    not_replaced: dict[int, set[int]] = field(default_factory=dict)  # edit index -> meal ids holding the replaced recipe as ingredients
    containers: dict[int, set[int]] = field(default_factory=dict)  # edit index -> recipes using the edited recipe as a sub-recipe
    inside_logged: dict[int, dict[int, set[int]]] = field(default_factory=dict)  # edit index -> meal id -> those recipes, logged as ingredients there

    def grams_per_serving(self, recipe_id: int) -> float | None:
        if recipe_id not in self.serving_g:
            self.serving_g[recipe_id] = recipe_serving_grams(recipe_id, self.conn)
        return self.serving_g[recipe_id]

    def servings_of(self, recipe_id: int) -> float | None:
        """A recipe's batch servings count, None if the recipe is gone."""
        if recipe_id not in self.recipe_servings:
            row = _db.recipe_get(self.conn, recipe_id)
            self.recipe_servings[recipe_id] = float(row["servings"] or 1) if row else None
        return self.recipe_servings[recipe_id]

    def nutrients_100g(self, fdc_id: int) -> dict:
        if fdc_id not in self.food_nuts:
            cached = _db.get_cached_food(self.conn, fdc_id)
            self.food_nuts[fdc_id] = (_supps.tag(_water.tag(json.loads(cached["nutrients_json"]),
                                                            _water.is_drink(cached)),
                                                 _supps.is_supplement(cached))
                                      if cached and cached["nutrients_json"] else {})
        return self.food_nuts[fdc_id]

    def _to_grams(self, kind: str, item_id: int, qty: float) -> float:
        if kind == "food":
            return qty
        per = self.grams_per_serving(item_id)
        if not per:
            raise WhatIfError(f"{item_name(self.conn, (kind, item_id))} has no known serving weight, "
                              "so it can't be matched by weight. Give it a total weight, or match by servings.")
        return qty * per

    def _from_grams(self, kind: str, item_id: int, grams: float) -> float:
        if kind == "food":
            return grams
        per = self.grams_per_serving(item_id)
        if not per:
            raise WhatIfError(f"{item_name(self.conn, (kind, item_id))} has no known serving weight, "
                              "so it can't be used by weight. Give it a total weight, or use servings.")
        return grams / per

    def rewrite(self, kind: str, item_id: int, qty: float) -> list[tuple[str, int, float]]:
        """The recipe_nutrients.Rewrite hook: every scale edit on this item
        applies, then the first remove/replace. A replacement is not itself
        rewritten at this level (its own ingredients still are, deeper down)."""
        for i, e in enumerate(self.edits):
            if e.op == "scale" and e.item == (kind, item_id):
                qty *= e.amount
                self._hit(i)
        for i, e in enumerate(self.edits):
            if e.item != (kind, item_id) or e.op not in ("remove", "replace"):
                continue
            self._hit(i)
            if e.op == "remove":
                return []
            new_kind, new_id = e.replacement
            if e.basis == "servings":
                new_qty = qty
            elif e.basis == "factor":
                new_qty = self._from_grams(new_kind, new_id, self._to_grams(kind, item_id, qty) * e.amount)
            elif e.basis == "stated":
                new_qty = e.amount if e.unit == "servings" else self._from_grams(new_kind, new_id, e.amount)
            else:
                new_qty = self._from_grams(new_kind, new_id, self._to_grams(kind, item_id, qty))
            return [(new_kind, new_id, new_qty)]
        return [(kind, item_id, qty)]

    def note_logged(self, item: Item) -> None:
        """A recipe logged whole on the current meal: the split edits on it
        reach this meal (they change no numbers, so rewrite() never sees them)."""
        for i, e in enumerate(self.edits):
            if e.op == "split" and e.item == item:
                self._hit(i)

    def _hit(self, i: int) -> None:
        if self.current is not None:
            self.hits.setdefault(i, set()).add(self.current)

    def item_breakdown(self, kind: str, item_id: int, qty: float, *, rewrite,
                       name: str | None = None) -> tuple[dict, list[dict]]:
        """(nutrients, leaf foods) for qty of one item — grams of a food,
        servings of a recipe. Leaves are what diaas.meal_level_diaas() takes;
        `name` is the logged food name (DIAAS overrides are keyed by name)."""
        if kind == "food":
            nuts = self.nutrients_100g(item_id)
            leaves = [{"food_name": name or item_name(self.conn, (kind, item_id)), "fdc_id": item_id,
                       "nutrients_100g": nuts, "grams": qty}] if nuts else []
            return _usda.scale_nutrients(nuts, qty), leaves
        servings = self.servings_of(item_id)
        if servings is None:
            return {}, []
        leaves = expand_recipe_ingredients(item_id, self.conn, portion_factor=qty / servings, rewrite=rewrite)
        total: dict[str, float] = {}
        for leaf in leaves:
            _add(total, _usda.scale_nutrients(leaf["nutrients_100g"], leaf["grams"]))
        return total, leaves


def item_name(conn, item: Item) -> str:
    """A food's or recipe's display name."""
    kind, item_id = item
    if kind == "recipe":
        row = _db.recipe_get(conn, item_id)
        return row["name"] if row else f"recipe {item_id}"
    row = _db.get_cached_food(conn, item_id)
    return row["name"] if row else f"food {item_id}"


def _add(total: dict, more: dict) -> None:
    for k, v in more.items():
        total[k] = total.get(k, 0.0) + v


def meal_breakdown(meal_id: int, conn, ctx: _Ctx | None = None) -> tuple[dict[str, float], list[dict]]:
    """A meal's (nutrient total, leaf foods), with ctx's edits applied when
    ctx is given.

    Without ctx the total equals the total_nutrients of web/backend.py's
    _meal_expand_for_diaas() (tests hold the two together); it is kept
    separate because that function also builds the meal page's display rows
    and records serving weights (a write)."""
    ctx = ctx or _Ctx(conn, [])
    rewrite = ctx.rewrite if ctx.edits else None
    total: dict[str, float] = {}
    leaves: list[dict] = []
    for row in _db.meal_get_items(conn, meal_id):
        if row["id"] in ctx.skip_rows:
            continue
        if row["item_type"] == "food" and row["fdc_id"]:
            entries = [("food", row["fdc_id"], float(row["amount"]) * ctx.row_scale.get(row["id"], 1.0))]
        elif row["item_type"] == "recipe" and row["recipe_id"]:
            entries = [("recipe", row["recipe_id"], float(row["amount"]))]
        else:
            continue
        logged = entries[0][:2]
        if logged[0] == "recipe":
            ctx.note_logged(logged)
        if rewrite:
            entries = rewrite(*entries[0])
        for kind, item_id, qty in entries:
            nuts, item_leaves = ctx.item_breakdown(
                kind, item_id, qty, rewrite=rewrite,
                name=row["food_name"] if (kind, item_id) == logged else None)
            _add(total, nuts)
            leaves.extend(item_leaves)
    return total, leaves


# A logged ingredient's amount may differ from the recipe's (times the
# portion scale) by this share and still count as that ingredient.
_INGREDIENT_TOLERANCE = 0.005


def _logged_ingredient_sets(conn, meal_rows: list, recipe_id: int,
                            used: set[int]) -> tuple[list[int], bool]:
    """Meal item ids that are recipe_id logged "as individual ingredients"
    (backend meal_add_recipe, mode "ingredients": one food row per leaf
    ingredient, amount = leaf grams x portion scale), and whether the meal
    looks like it holds such a set that doesn't match the recipe as it now
    is (most of its foods present, but no complete set at one scale).

    Every leaf needs its own row with the same food and the same scale, so a
    separately logged extra of one of those foods is left alone. Several
    sets (the recipe logged that way twice) are all found. A one-ingredient
    recipe is never matched (it can't be told from the food itself). `used` rows
    (already claimed by another edit) are never matched again."""
    leaves = [lf for lf in expand_recipe_ingredients(recipe_id, conn)
              if lf.get("fdc_id") and lf["grams"] > 0]
    if len(leaves) < 2:
        # One ingredient logged on its own is just that food — nothing tells
        # it apart from the recipe, so it is never taken for one.
        return [], False
    # Newest rows first: the ingredients were added together, after
    # anything logged before them, so an identical older row stays put.
    rows = sorted((r for r in meal_rows if r["item_type"] == "food" and r["fdc_id"] and r["id"] not in used),
                  key=lambda r: -r["id"])
    leaves.sort(key=lambda lf: -lf["grams"])
    found: list[int] = []
    taken: set[int] = set()
    while True:
        match = None
        first = leaves[0]
        for anchor in rows:
            if anchor["id"] in taken or anchor["fdc_id"] != first["fdc_id"]:
                continue
            scale = float(anchor["amount"]) / first["grams"]
            if scale <= 0:
                continue
            picked = []
            for lf in leaves:
                want = lf["grams"] * scale
                row = next((r for r in rows if r["id"] not in taken and r["id"] not in picked
                            and r["fdc_id"] == lf["fdc_id"]
                            and abs(float(r["amount"]) - want) <= _INGREDIENT_TOLERANCE * want), None)
                if row is None:
                    break
                picked.append(row["id"])
            else:
                match = picked
                break
        if match is None:
            break
        taken.update(match)
        found.extend(match)
    if found:
        return found, False
    wanted = {lf["fdc_id"] for lf in leaves}
    present = wanted & {r["fdc_id"] for r in rows}
    return [], len(present) >= max(2, -(-len(wanted) * 6 // 10))


def _logged_set(conn, meal_rows: list, recipe_id: int, claimed: set[int]) -> tuple[list[int], bool]:
    """This meal's rows that are recipe_id logged as individual ingredients,
    and whether there seems to be an unmatched set (see _logged_ingredient_sets).
    Rows tagged with the recipe when it was logged (meal_items.from_recipe_id)
    are its set, however they've been changed since. Untagged rows (logged
    before the tag existed) are matched by contents; a row tagged with any
    recipe is never taken for another one."""
    ids = [r["id"] for r in meal_rows
           if r["from_recipe_id"] == recipe_id and r["item_type"] == "food" and r["id"] not in claimed]
    untagged = [r for r in meal_rows if r["from_recipe_id"] is None]
    more, loose = _logged_ingredient_sets(conn, untagged, recipe_id, claimed)
    return ids + more, loose


def _containers(conn, recipe_id: int) -> set[int]:
    """Every recipe that uses recipe_id as a sub-recipe, at any depth."""
    found: set[int] = set()
    todo = [recipe_id]
    while todo:
        rid = todo.pop()
        for r in conn.execute("SELECT DISTINCT recipe_id FROM recipe_ingredients WHERE ref_recipe_id = ?", (rid,)):
            if r["recipe_id"] not in found and r["recipe_id"] != recipe_id:
                found.add(r["recipe_id"])
                todo.append(r["recipe_id"])
    return found


def _apply_logged_ingredient_removals(conn, ctx: _Ctx, meal_id: int) -> None:
    """For each "remove a recipe" or "change a recipe's amount" edit, mark
    this meal's rows that are that recipe logged as individual ingredients
    (_logged_set): left out, or multiplied by the edit's factor
    (ctx.row_scale).

    What it can't change is noted for the page instead: a "replace a recipe"
    edit where the meal holds that recipe as individual ingredients
    (ctx.not_replaced; Replace needs the recipe row itself), and any recipe
    edit where the meal holds, as individual ingredients, a recipe that uses
    the edited one as a sub-recipe (ctx.inside_logged; its foods carry no
    trace of which sub-recipe they came from)."""
    meal_rows = None
    for i, e in enumerate(ctx.edits):
        if e.op not in ("remove", "scale", "replace") or e.item[0] != "recipe":
            continue
        if meal_rows is None:
            meal_rows = _db.meal_get_items(conn, meal_id)
        claimed = ctx.skip_rows | set(ctx.row_scale)
        ids, loose = _logged_set(conn, meal_rows, e.item[1], claimed)
        if ids and e.op == "replace":
            ctx.not_replaced.setdefault(i, set()).add(meal_id)
        elif ids:
            if e.op == "remove":
                ctx.skip_rows.update(ids)
            else:
                ctx.row_scale.update(dict.fromkeys(ids, e.amount))
            ctx.hits.setdefault(i, set()).add(meal_id)
            ctx.as_ingredients.setdefault(i, {})[meal_id] = ids
        elif loose:
            ctx.loose.setdefault(i, set()).add(meal_id)
    for i, e in enumerate(ctx.edits):
        if e.op not in ("remove", "scale", "replace") or e.item[0] != "recipe":
            continue
        if i not in ctx.containers:
            ctx.containers[i] = _containers(conn, e.item[1])
        if not ctx.containers[i]:
            continue
        if meal_rows is None:
            meal_rows = _db.meal_get_items(conn, meal_id)
        # Rows another edit already removes or changes (e.g. the parent
        # recipe itself) are left out: nothing is missed there.
        claimed = ctx.skip_rows | set(ctx.row_scale)
        for parent in sorted(ctx.containers[i]):
            if _logged_set(conn, meal_rows, parent, claimed)[0]:
                ctx.inside_logged.setdefault(i, {}).setdefault(meal_id, set()).add(parent)


def meal_nutrients(meal_id: int, conn, ctx: _Ctx | None = None) -> dict[str, float]:
    """meal_breakdown()'s nutrient total alone."""
    return meal_breakdown(meal_id, conn, ctx)[0]


def day_dcp(leaves: list[dict], conn) -> float | None:
    """A day's Digestible Complete Protein (g) from all its leaf foods pooled,
    as the Daily Summary computes it; None when it can't be worked out (no
    amino-acid data, no protein)."""
    if not leaves:
        return None
    try:
        result = _diaas.meal_level_diaas(leaves, conn)
    except Exception:
        return None
    if not result or not result.get("diaas") or result.get("total_protein_g", 0) <= 0:
        return None
    return result.get("digestible_complete_protein_g") or 0.0


def _contains(conn, recipe_id: int, item: Item, seen: set[int] | None = None) -> bool:
    """True if `item` is used anywhere inside recipe_id (any depth)."""
    seen = seen if seen is not None else set()
    if recipe_id in seen:
        return False
    seen.add(recipe_id)
    for ing in _db.recipe_get_ingredients(conn, recipe_id):
        if ing["ref_recipe_id"]:
            if item == ("recipe", ing["ref_recipe_id"]) or _contains(conn, ing["ref_recipe_id"], item, seen):
                return True
        elif ing["fdc_id"] and item == ("food", ing["fdc_id"]):
            return True
    return False


def validate(edits: list[Edit], conn) -> list[str]:
    """User-readable problems with a scenario, [] if it can be evaluated."""
    problems = []
    for n, e in enumerate(edits, 1):
        where = f"Change {n}"
        if e.op not in OPS:
            problems.append(f"{where}: unknown action \"{e.op}\".")
            continue
        if e.op == "replace" and e.replacement is None:
            problems.append(f"{where}: choose what to replace it with.")
            continue
        if e.op == "split" and e.item[0] != "recipe":
            problems.append(f"{where}: only a recipe can be broken into its ingredients; "
                            f"{item_name(conn, e.item)} is a food.")
        if e.op == "replace" and e.replacement == e.item:
            problems.append(f"{where}: an item can't replace itself.")
        if e.op == "scale" and (e.amount is None or e.amount < 0):
            problems.append(f"{where}: give a multiplier, such as 0.5 for half.")
        added = e.item if e.op == "add" else e.replacement
        if e.op == "replace" and e.basis == "factor" and (e.amount is None or e.amount <= 0):
            problems.append(f"{where}: give a multiplier for the old weight, such as 1.1 or 110%.")
        needs_amount = e.op == "add" or (e.op == "replace" and e.basis == "stated")
        if needs_amount and (e.amount is None or e.amount <= 0):
            problems.append(f"{where}: give an amount.")
        if needs_amount and e.unit == "servings" and added and added[0] != "recipe":
            problems.append(f"{where}: a food is measured by weight or portion, not servings.")
        if e.op == "replace" and e.basis == "servings" and (e.item[0], e.replacement[0]) != ("recipe", "recipe"):
            problems.append(f"{where}: \"same servings\" only works recipe for recipe; use same weight instead.")
        if e.op == "replace" and e.replacement[0] == "recipe" and _contains(conn, e.replacement[1], e.item):
            problems.append(f"{where}: {item_name(conn, e.replacement)} itself contains "
                            f"{item_name(conn, e.item)}, so the replacement would go round in circles.")
        for kind, item_id in filter(None, (e.item, e.replacement)):
            if kind == "recipe" and _db.recipe_get(conn, item_id) is None:
                problems.append(f"{where}: recipe R{item_id} doesn't exist.")
            elif kind == "food" and _db.get_cached_food(conn, item_id) is None:
                problems.append(f"{where}: that food isn't in your Food Cache.")
    return problems


def _missing_keys(ctx: _Ctx, item: Item, keys: list[str]) -> set[str]:
    """Nutrient keys an added item has no value for (see _UNKNOWN_SHARE)."""
    kind, item_id = item
    if kind == "food":
        nuts = ctx.nutrients_100g(item_id)
        return {k for k in keys if nuts.get(k) is None}
    leaves = [leaf for leaf in expand_recipe_ingredients(item_id, ctx.conn) if not leaf.get("is_supplement")]
    weight = sum(leaf["grams"] for leaf in leaves)
    if weight <= 0:
        return set(keys)
    missing = set()
    for k in keys:
        lacking = sum(leaf["grams"] for leaf in leaves if leaf["nutrients_100g"].get(k) is None)
        if lacking / weight >= _UNKNOWN_SHARE:
            missing.add(k)
    return missing


def _profile_for_date(conn, meal_date: str, fallback):
    """The profile pinned to meal_date, read-only: an unpinned date falls
    back to the active profile without pinning it (pinning writes)."""
    row = _db.day_profile_get(conn, meal_date)
    if row is None:
        return fallback
    return _profile.UserProfile(**json.loads(row["profile_json"]))


def _row_keys(groups: list[tuple[str, list[str]]], *totals: dict) -> list[tuple[str, list[str]]]:
    """Display groups, plus "Other" for any non-amino-acid key present in the
    totals but not in a group — new nutrients show up without code changes."""
    known = {k for _, keys in groups for k in keys}
    # Water is never "Other": when it isn't in `groups`, water tracking is off.
    extra = sorted({k for t in totals for k in t
                    if k not in known and not k.startswith("aa_") and k not in _water.ALL_KEYS})
    return list(groups) + ([("Other", extra)] if extra else [])


def evaluate_meals(conn, meals: list[dict], edits: list[Edit], *,
                   groups: list[tuple[str, list[str]]], diet_pref: str = "all",
                   days: str = "all", gi_opt_out: bool = False) -> dict:
    """Before/after daily totals for `meals` (rows with id, meal_date) under
    `edits`. Raises WhatIfError if an edit can't be applied (e.g. a recipe
    with no serving weight matched by weight). Writes nothing.

    days="all" averages over every day in the selection with a meal logged;
    days="touched" only over the days a remove/replace/scale edit actually
    found its item (an add lands on every day, so it doesn't narrow them).
    With no such edit, "touched" falls back to "all"."""
    problems = validate(edits, conn)
    if problems:
        raise WhatIfError(" ".join(problems))

    base_ctx = _Ctx(conn, [])
    ctx = _Ctx(conn, edits)
    before: dict[str, dict] = {}
    after: dict[str, dict] = {}
    leaves_before: dict[str, list] = {}
    leaves_after: dict[str, list] = {}
    for meal in sorted(meals, key=lambda m: (m["meal_date"], m["id"])):
        d = meal["meal_date"]
        nuts, leaves = meal_breakdown(meal["id"], conn, base_ctx)
        _add(before.setdefault(d, {}), nuts)
        leaves_before.setdefault(d, []).extend(leaves)
        ctx.current = meal["id"]
        _apply_logged_ingredient_removals(conn, ctx, meal["id"])
        nuts, leaves = meal_breakdown(meal["id"], conn, ctx)
        _add(after.setdefault(d, {}), nuts)
        leaves_after.setdefault(d, []).extend(leaves)
    ctx.current = None

    # Like nutrient_trend: a day counts once something with nutrients is logged.
    dates = sorted(d for d in before if before[d])
    rewrite = ctx.rewrite if edits else None
    for i, e in enumerate(edits):
        if e.op != "add" or not dates:
            continue
        kind, item_id = e.item
        qty = e.amount if e.unit == "servings" else ctx._from_grams(kind, item_id, e.amount)
        added, added_leaves = ctx.item_breakdown(kind, item_id, qty, rewrite=rewrite)
        for d in dates:
            _add(after[d], added)
            leaves_after[d].extend(added_leaves)
        ctx.hits[i] = {m["id"] for m in meals}

    all_dates = dates
    date_of = {m["id"]: m["meal_date"] for m in meals}
    targeted = any(e.op != "add" for e in edits)
    touched = sorted({date_of[mid] for i, e in enumerate(edits) if e.op != "add"
                      for mid in ctx.hits.get(i, ())})
    days_mode = "touched" if days == "touched" and targeted else "all"
    if days_mode == "touched":
        dates = touched

    # Targets from each day's own pinned profile.
    active = _profile.load_profile()
    rda_by_day, ul_by_day, gl_target_by_day = {}, {}, {}
    for d in dates:
        p = _profile_for_date(conn, d, active)
        rda_by_day[d] = _profile.compute_rda(p, diet_pref=diet_pref) if p else {}
        ul_by_day[d] = _profile.get_max_limits(p) if p else {}
        if p and getattr(p, "gl_day_target", None):
            gl_target_by_day[d] = p.gl_day_target

    n = len(dates)
    avg_before = {k: sum(before[d].get(k, 0.0) for d in dates) / n for k in _keys(before)} if n else {}
    avg_after = {k: sum(after[d].get(k, 0.0) for d in dates) / n for k in _keys(after)} if n else {}

    sections = _row_keys(groups, avg_before, avg_after)
    all_keys = [k for _, keys in sections for k in keys]
    added_items = [e.item if e.op == "add" else e.replacement for i, e in enumerate(edits)
                   if e.op in ("add", "replace") and ctx.hits.get(i)]
    unknown: dict[str, list[str]] = {}
    for item in dict.fromkeys(added_items):
        for k in _missing_keys(ctx, item, all_keys):
            unknown.setdefault(k, []).append(item_name(conn, item))

    out_sections = []
    for group_name, keys in sections:
        rows = []
        for key in keys:
            row = _nutrient_row(key, dates, before, after, avg_before, avg_after,
                                rda_by_day, ul_by_day, unknown.get(key, []))
            if row:
                rows.append(row)
        if rows:
            out_sections.append({"name": group_name, "rows": rows})

    edit_report = []
    for i, e in enumerate(edits):
        meal_ids = ctx.hits.get(i, set())
        days = {m["meal_date"] for m in meals if m["id"] in meal_ids}
        edit_report.append({"edit": e, "item_name": item_name(conn, e.item),
                            "replacement_name": item_name(conn, e.replacement) if e.replacement else None,
                            "meals": len(meal_ids), "days": len(days),
                            "as_ingredients": len(ctx.as_ingredients.get(i, {})),
                            "ingredient_rows": ctx.as_ingredients.get(i, {}),
                            "loose_meal_ids": sorted(ctx.loose.get(i, set()) - set(meal_ids)),
                            "not_replaced_meal_ids": sorted(ctx.not_replaced.get(i, set())),
                            "inside_ingredients": [
                                {"meal_id": mid, "recipes": [{"id": rid, "name": item_name(conn, ("recipe", rid))}
                                                             for rid in sorted(rids)]}
                                for mid, rids in sorted(ctx.inside_logged.get(i, {}).items())]})

    return {
        "dates":    dates,
        "meals":    sum(1 for m in meals if m["meal_date"] in set(dates)),
        "all_days": len(all_dates),
        "touched_days": len(touched) if targeted else None,
        "days_mode": days_mode,
        "sections": out_sections,
        "summary":  [_dcp_cell(conn, dates, leaves_before, leaves_after) if k == "dcp"
                     else _gl_cell(conn, dates, leaves_before, leaves_after, gi_opt_out, gl_target_by_day)
                     if k == "gl"
                     else _summary_cell(k, avg_before, avg_after) for k in SUMMARY_KEYS],
        "edits":    edit_report,
        "has_profile": any(rda_by_day.values()),
    }


def _keys(by_day: dict[str, dict]) -> set[str]:
    return {k for day in by_day.values() for k in day}


def _dcp_cell(conn, dates, leaves_before, leaves_after) -> dict:
    """Average daily DCP before and after, over the days where it could be
    worked out both times (days lacking amino-acid data are counted in
    `days` vs `of_days` rather than averaged in as zero)."""
    pairs = []
    for d in dates:
        b, a = day_dcp(leaves_before[d], conn), day_dcp(leaves_after[d], conn)
        if b is not None or a is not None:
            pairs.append((b or 0.0, a or 0.0))
    n = len(pairs)
    b = sum(p[0] for p in pairs) / n if n else 0.0
    a = sum(p[1] for p in pairs) / n if n else 0.0
    return {"key": "dcp", "label": "Protein (DCP)", "unit": "g", "before": b, "after": a,
            "delta": a - b, "days": n, "of_days": len(dates)}


def _gl_cell(conn, dates, leaves_before, leaves_after, gi_opt_out: bool = False,
             targets: dict[str, float] | None = None) -> dict:
    """Average daily glycemic load before and after, from each day's leaf
    foods (so the scenario's edits reach GL through the same expansion as
    every nutrient). A day's GL counts only the foods with a GI, so it is a
    lower bound when some carbohydrate has none: coverage_* says how much of
    the carbohydrate the figure covers, and gaps_after names the foods with
    no GI after the change — a swap to such a food makes "after" look better
    than it is unless that is said. Days with no carbohydrate to count are
    left out of the average (`days` of `of_days`).

    `targets` (date -> that day's pinned daily GL target) adds days over it
    before and after — the averages-hide-timing point: an average under the
    target can still have days over it. A day counts as over only when its
    counted GL already exceeds the target (true for certain even when some
    foods lack a GI); `target_unknown_*` counts incomplete days still under."""
    targets = targets or {}

    def side(leaves_by_day):
        per_day = {d: _gl.gl_for_leaves(leaves_by_day[d], conn, gi_opt_out=gi_opt_out) for d in dates}
        counted = [r for r in per_day.values() if r["carbs_g"] > 0]
        avg = sum(r["total"] or 0.0 for r in counted) / len(counted) if counted else None
        over = sum(1 for d, t in targets.items() if d in per_day and (per_day[d]["total"] or 0.0) > t)
        unknown = sum(1 for d, t in targets.items() if d in per_day and not per_day[d]["complete"]
                      and (per_day[d]["total"] or 0.0) <= t)
        return avg, _gl.combine_gl(list(per_day.values())), len(counted), over, unknown
    b, b_all, b_days, b_over, b_unknown = side(leaves_before)
    a, a_all, a_days, a_over, a_unknown = side(leaves_after)
    return {"key": "gl", "label": "Glycemic load", "unit": "day total",
            "before": b or 0.0, "after": a or 0.0, "delta": (a or 0.0) - (b or 0.0),
            "band_before": _gl.gl_band(b, "day"), "band_after": _gl.gl_band(a, "day"),
            "coverage_before": b_all["coverage_pct"], "coverage_after": a_all["coverage_pct"],
            "complete_before": b_all["complete"], "complete_after": a_all["complete"],
            "gaps_after": [g for g in a_all["gaps"] if g["reason"] == _gl.GAP_NO_GI],
            "days": max(b_days, a_days), "of_days": len(dates),
            "target_days": sum(1 for d in dates if d in targets),
            "days_over_target_before": b_over, "days_over_target_after": a_over,
            "target_unknown_before": b_unknown, "target_unknown_after": a_unknown}


def _summary_cell(key: str, avg_before: dict, avg_after: dict) -> dict:
    label, unit = _usda.nutrient_label(key)
    b, a = avg_before.get(key, 0.0), avg_after.get(key, 0.0)
    return {"key": key, "label": label, "unit": unit, "before": b, "after": a, "delta": a - b}


def _nutrient_row(key, dates, before, after, avg_before, avg_after,
                  rda_by_day, ul_by_day, unknown_names) -> dict | None:
    b, a = avg_before.get(key, 0.0), avg_after.get(key, 0.0)
    targets = [rda_by_day[d][key] for d in dates if key in rda_by_day[d] and rda_by_day[d][key][0] > 0]
    if not b and not a and not targets:
        return None
    label, unit = _usda.nutrient_label(key)
    row = {
        "key": key, "label": label, "unit": unit,
        "before": b, "after": a, "delta": a - b,
        "delta_pct": (a - b) / b * 100 if b else None,
        "changed": abs(a - b) > 1e-9,
        "unknown": unknown_names,
        "target": None, "target_type": None,
        "pct_before": None, "pct_after": None,
        "status_before": None, "status_after": None,
        "days_unmet_before": None, "days_unmet_after": None,
        "ul": None, "days_over_ul_before": None, "days_over_ul_after": None,
    }
    if targets:
        rda_type = targets[0][2]
        target = sum(t[0] for t in targets) / len(targets)
        row.update(target=target, target_type=rda_type,
                   pct_before=b / target * 100, pct_after=a / target * 100)
        row["status_before"] = rda_status(row["pct_before"], rda_type)
        row["status_after"] = rda_status(row["pct_after"], rda_type)

        def unmet(by_day):
            count = 0
            for d in dates:
                t = rda_by_day[d].get(key)
                if t and t[0] > 0 and rda_status(by_day[d].get(key, 0.0) / t[0] * 100, t[2]) not in ("met", "reached"):
                    count += 1
            return count
        row["days_unmet_before"], row["days_unmet_after"] = unmet(before), unmet(after)
    uls = [ul_by_day[d][key] for d in dates if ul_by_day[d].get(key)]
    if uls:
        row["ul"] = sum(uls) / len(uls)

        def over(by_day):
            return sum(1 for d in dates
                       if ul_by_day[d].get(key) and by_day[d].get(key, 0.0) > ul_by_day[d][key])
        row["days_over_ul_before"], row["days_over_ul_after"] = over(before), over(after)
    return row


# ---------------------------------------------------------------------------
# Recipes
# ---------------------------------------------------------------------------

MAX_RECIPE_COLUMNS = 8


def _ancestors(conn, recipe_ids: set[int]) -> set[int]:
    """Every recipe that uses one of recipe_ids as a sub-recipe, at any depth."""
    found: set[int] = set()
    todo = list(recipe_ids)
    while todo:
        for row in _db.recipe_referencing_subrecipe(conn, todo.pop()):
            if row["id"] not in found and row["id"] not in recipe_ids:
                found.add(row["id"])
                todo.append(row["id"])
    return found


def _change_size(before: dict, after: dict) -> float:
    """How much a recipe moved overall: summed relative change across nutrients."""
    return sum(abs(after.get(k, 0.0) - v) / v for k, v in before.items()
               if v > 0 and not k.startswith("aa_"))


def _avg_pct(pairs: list[tuple[float, float]]) -> tuple[float | None, int]:
    """Mean percent change over (before, after) pairs with before > 0, and
    how many pairs that was; (None, 0) when there are none."""
    pcts = [(a - b) / b * 100 for b, a in pairs if b and b > 0]
    return (sum(pcts) / len(pcts), len(pcts)) if pcts else (None, 0)


def evaluate_recipes(conn, recipes: list[dict], edits: list[Edit], *,
                     groups: list[tuple[str, list[str]]],
                     max_columns: int | None = MAX_RECIPE_COLUMNS,
                     gi_opt_out: bool = False) -> dict:
    """Per-serving nutrients before and after `edits` for each of `recipes`
    (rows with id, name). An "add" puts its amount into each recipe like one
    more ingredient — per batch (amount / servings per serving) or, with
    Edit.per == "serving", per serving; the servings count never changes.

    Recipes shown: those a remove/replace/scale edit actually reached (or,
    with only add edits, every selected recipe), the max_columns that
    changed most (None: all of them, for the CSV); the rest are listed by
    name. Writes nothing."""
    problems = validate(edits, conn)
    if problems:
        raise WhatIfError(" ".join(problems))
    ctx = _Ctx(conn, edits)
    rewrite = ctx.rewrite if edits else None
    adds = [(i, e) for i, e in enumerate(edits) if e.op == "add"]
    evaluated = []
    for r in recipes:
        rid = r["id"]
        servings = ctx.servings_of(rid)
        if not servings:
            continue
        before, leaves_before = ctx.item_breakdown("recipe", rid, 1.0, rewrite=None)
        ctx.current = rid
        after, leaves_after = ctx.item_breakdown("recipe", rid, 1.0, rewrite=rewrite)
        extra: list[dict] = []
        for i, e in adds:
            kind, item_id = e.item
            qty = e.amount if e.unit == "servings" else ctx._from_grams(kind, item_id, e.amount)
            per_serving = qty if e.per == "serving" else qty / servings
            nuts, leaves = ctx.item_breakdown(kind, item_id, per_serving, rewrite=rewrite)
            _add(after, nuts)
            extra.extend(leaves)
            ctx.hits.setdefault(i, set()).add(rid)
        gl_before = _gl.gl_for_leaves(leaves_before, conn, gi_opt_out=gi_opt_out)
        gl_after = _gl.gl_for_leaves(leaves_after + extra, conn, gi_opt_out=gi_opt_out)
        dcp_before, why_before = recipe_dcp_per_serving(rid, conn)
        dcp_after, why_after = recipe_dcp_per_serving(rid, conn, rewrite=rewrite, extra=extra)
        ctx.current = None
        evaluated.append({"id": rid, "name": r["name"], "servings": servings,
                          "serving_size": r.get("serving_size"),
                          "before": before, "after": after,
                          "dcp_before": dcp_before, "dcp_after": dcp_after,
                          "gl_before": gl_before, "gl_after": gl_after,
                          "dcp_missing_aa": "missing_aa" in (why_before, why_after)})

    targeted = [i for i, e in enumerate(edits) if e.op != "add"]
    reached = set().union(*(ctx.hits.get(i, set()) for i in targeted)) if targeted else None
    candidates = [r for r in evaluated if reached is None or r["id"] in reached]
    candidates.sort(key=lambda r: (-_change_size(r["before"], r["after"]), r["name"].lower()))
    cap = len(candidates) if max_columns is None else max_columns
    shown, more = candidates[:cap], candidates[cap:]

    sections = _row_keys(groups, *(r["before"] for r in shown), *(r["after"] for r in shown))
    all_keys = [k for _, keys in sections for k in keys]
    added_items = [e.item if e.op == "add" else e.replacement for i, e in enumerate(edits)
                   if e.op in ("add", "replace") and ctx.hits.get(i)]
    unknown: dict[str, list[str]] = {}
    for item in dict.fromkeys(added_items):
        for k in _missing_keys(ctx, item, all_keys):
            unknown.setdefault(k, []).append(item_name(conn, item))

    out_sections = []
    for group_name, keys in sections:
        rows = []
        for key in keys:
            cells = [{"before": r["before"].get(key, 0.0), "after": r["after"].get(key, 0.0)} for r in shown]
            if not any(c["before"] or c["after"] for c in cells):
                continue
            for c in cells:
                c["delta"] = c["after"] - c["before"]
                c["delta_pct"] = c["delta"] / c["before"] * 100 if c["before"] else None
            label, unit = _usda.nutrient_label(key)
            avg_pct, avg_n = _avg_pct([(r["before"].get(key, 0.0), r["after"].get(key, 0.0)) for r in candidates])
            rows.append({"key": key, "label": label, "unit": unit, "cells": cells,
                         "changed": any(abs(c["delta"]) > 1e-9 for c in cells),
                         "unknown": unknown.get(key, []), "avg_pct": avg_pct, "avg_n": avg_n})
            if key == "protein_g":
                dcp_cells = [{"before": r["dcp_before"], "after": r["dcp_after"],
                              "delta": (r["dcp_after"] - r["dcp_before"])
                              if r["dcp_before"] is not None and r["dcp_after"] is not None else None,
                              "delta_pct": None} for r in shown]
                for c in dcp_cells:
                    if c["delta"] is not None and c["before"]:
                        c["delta_pct"] = c["delta"] / c["before"] * 100
                avg_pct, avg_n = _avg_pct([(r["dcp_before"], r["dcp_after"]) for r in candidates
                                           if r["dcp_before"] is not None and r["dcp_after"] is not None])
                rows.append({"key": "dcp", "label": "Protein (DCP)", "unit": unit, "cells": dcp_cells,
                             "avg_pct": avg_pct, "avg_n": avg_n,
                             "changed": any(c["delta"] is None or abs(c["delta"]) > 1e-9 for c in dcp_cells
                                            if c["before"] is not None or c["after"] is not None),
                             "unknown": []})
        if "carbs_g" in keys and shown:
            # At the end of the section, not under Carbohydrate, which its
            # Fiber/Sugar sub-rows follow.
            rows.append(_recipe_gl_row(shown, candidates))
        if rows:
            out_sections.append({"name": group_name, "rows": rows})

    edit_report = []
    for i, e in enumerate(edits):
        edit_report.append({"edit": e, "item_name": item_name(conn, e.item),
                            "replacement_name": item_name(conn, e.replacement) if e.replacement else None,
                            "recipes": len(ctx.hits.get(i, set())), "days": None, "meals": None})

    changed_ids = {r["id"] for r in candidates}
    selected_ids = {r["id"] for r in recipes}
    parents = sorted(_ancestors(conn, changed_ids) - selected_ids) if reached is not None else []
    return {
        "recipes":  shown,
        "changed_count": len(candidates),
        "more":     [{"id": r["id"], "name": r["name"]} for r in more],
        "selected": len(recipes),
        "sections": out_sections,
        "edits":    edit_report,
        "parents":  [{"id": pid, "name": item_name(conn, ("recipe", pid))} for pid in parents],
    }


def _recipe_gl_row(shown: list[dict], candidates: list[dict]) -> dict:
    """The per-serving glycemic load row, at the end of carbohydrate's section. A cell's
    figure counts only foods with a GI; coverage_* and gaps_after say how much
    of the carbohydrate that is (see _gl_cell())."""
    cells = []
    for r in shown:
        b, a = r["gl_before"], r["gl_after"]
        cell = {"before": b["total"], "after": a["total"], "delta": None, "delta_pct": None,
                "band_before": _gl.gl_band(b["total"]), "band_after": _gl.gl_band(a["total"]),
                "coverage_before": b["coverage_pct"], "coverage_after": a["coverage_pct"],
                "complete_before": b["complete"], "complete_after": a["complete"],
                "gaps_after": [g for g in a["gaps"] if g["reason"] == _gl.GAP_NO_GI]}
        if b["total"] is not None and a["total"] is not None:
            cell["delta"] = a["total"] - b["total"]
            if b["total"]:
                cell["delta_pct"] = cell["delta"] / b["total"] * 100
        cells.append(cell)
    avg_pct, avg_n = _avg_pct([(r["gl_before"]["total"], r["gl_after"]["total"]) for r in candidates
                               if r["gl_before"]["total"] is not None and r["gl_after"]["total"] is not None])
    return {"key": "gl", "label": "Glycemic load", "unit": "", "cells": cells,
            "avg_pct": avg_pct, "avg_n": avg_n,
            "changed": any(c["delta"] is None or abs(c["delta"]) > 1e-9 for c in cells
                           if c["before"] is not None or c["after"] is not None),
            "unknown": []}


# ---------------------------------------------------------------------------
# Describing, exporting, and the "apply for real" check
# ---------------------------------------------------------------------------

def describe(report_row: dict, page: str = "meals") -> str:
    """One edit_report row (from evaluate_meals / evaluate_recipes) as a
    plain sentence, matching the wording on the What-if pages."""
    e, name = report_row["edit"], report_row["item_name"]
    if e.op == "remove":
        return f"Remove {name}"
    if e.op == "scale":
        return f"Change {name} to {e.amount * 100:g}% of the amount {'eaten' if page == 'meals' else 'used'}"
    if e.op == "split":
        return f"Break {name} into its individual ingredients"
    if e.op == "replace":
        if e.basis in ("grams", "servings"):
            how = "same weight" if e.basis == "grams" else "same servings"
        elif e.basis == "factor":
            how = f"{round(e.amount * 100, 1):g}% of the old weight"
        else:
            how = f"{round(e.amount, 1):g} {'g' if e.unit == 'g' else 'serving(s)'} each time"
        return f"Replace {name} with {report_row['replacement_name']} ({how})"
    where = ("per day" if page == "meals" else
             "to each serving" if e.per == "serving" else "to each recipe's whole batch")
    return f"Add {round(e.amount, 1):g} {'g' if e.unit == 'g' else 'serving(s)'} of {name} {where}"


def _csv_num(v) -> str:
    return "" if v is None else f"{v:.4g}" if abs(v) < 1000 else f"{v:.0f}"


def meals_csv(result: dict) -> str:
    """evaluate_meals()'s result as CSV text: the changes, the summary, then
    every nutrient row (changed or not) in display-group order."""
    buf = io.StringIO()
    w = csv.writer(buf)
    dates = result["dates"]
    w.writerow(["What-if: meals", f"{result['meals']} meal(s) on {len(dates)} day(s)",
                f"{dates[0]} to {dates[-1]}" if dates else ""])
    for r in result["edits"]:
        reach = (f"added on {r['days']} day(s)" if r["edit"].op == "add" else
                 f"logged whole in {r['meals']} meal(s) on {r['days']} day(s)" if r["edit"].op == "split" else
                 f"found in {r['meals']} meal(s) on {r['days']} day(s)") if r["meals"] else "not found"
        w.writerow(["Change", describe(r, "meals"), reach])
    w.writerow([])
    w.writerow(["Average per day", "Unit", "Before", "After", "Change"])
    for c in result["summary"]:
        w.writerow([c["label"], c["unit"], _csv_num(c["before"]), _csv_num(c["after"]), _csv_num(c["delta"])])
    w.writerow([])
    w.writerow(["Group", "Nutrient", "Unit", "Before", "After", "Change", "Change %",
                "Target", "% of target before", "% of target after", "Status before", "Status after",
                "Days target not met before", "Days target not met after",
                "Days over max before", "Days over max after", "After may be low (no value in)"])
    for sec in result["sections"]:
        for r in sec["rows"]:
            w.writerow([sec["name"], r["label"], r["unit"], _csv_num(r["before"]), _csv_num(r["after"]),
                        _csv_num(r["delta"]), _csv_num(r["delta_pct"]), _csv_num(r["target"]),
                        _csv_num(r["pct_before"]), _csv_num(r["pct_after"]),
                        r["status_before"] or "", r["status_after"] or "",
                        "" if r["days_unmet_before"] is None else r["days_unmet_before"],
                        "" if r["days_unmet_after"] is None else r["days_unmet_after"],
                        "" if r["days_over_ul_before"] is None else r["days_over_ul_before"],
                        "" if r["days_over_ul_after"] is None else r["days_over_ul_after"],
                        "; ".join(r["unknown"])])
    return buf.getvalue()


def recipes_csv(result: dict) -> str:
    """evaluate_recipes()'s result (run with max_columns=None, so every
    recipe the changes reach is a column) as CSV text, per serving."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["What-if: recipes", f"{result['changed_count']} recipe(s) changed",
                f"of {result['selected']} selected", "per serving"])
    for r in result["edits"]:
        w.writerow(["Change", describe(r, "recipes"),
                    f"reaches {r['recipes']} recipe(s)" if r["recipes"] else "not found"])
    w.writerow([])
    head = ["Group", "Nutrient", "Unit", "Average change %"]
    for rec in result["recipes"]:
        label = f"R{rec['id']} {rec['name']}"
        head += [f"{label}: before", f"{label}: after", f"{label}: change"]
    w.writerow(head)
    for sec in result["sections"]:
        for row in sec["rows"]:
            line = [sec["name"], row["label"], row["unit"], _csv_num(row["avg_pct"])]
            for c in row["cells"]:
                line += [_csv_num(c["before"]), _csv_num(c["after"]), _csv_num(c["delta"])]
            w.writerow(line)
    return buf.getvalue()


def real_substitution_problems(edits: list[Edit], page: str = "meals", conn=None) -> list[str]:
    """Why this scenario can't be applied for real (web/backend.py's
    analysis_whatif_apply); empty when it can. Applying changes only what is
    logged straight on the selected meals / listed straight in the selected
    recipes, so every edit must mean the same thing there as here:

    replace: food for food at the same weight, or recipe for recipe at the
             same servings — the real substitute keeps the stored amount.
    remove:  as is (on meals, also a recipe logged as individual ingredients).
    scale:   a multiplier above 0 (0 is a remove: use Remove).
    add:     as is (meals: into a new meal on each day; recipes: one more
             ingredient in each selected recipe).

    Refused across edits: an item changed twice, something replaced by an
    item another change removes, replaces, scales or adds, and (with conn)
    an added or replacement recipe that holds an item another change
    changes — the what-if changes it inside that recipe too, which applying
    doesn't. Applied one after another, these wouldn't match the what-if."""
    if not edits:
        return ["There are no changes to apply."]
    problems = []
    for n, e in enumerate(edits, 1):
        if e.op == "split" and page != "meals":
            problems.append(f"Change {n}: breaking a recipe into its ingredients is for meals, on What-if: Meals.")
        elif e.op == "split" and conn is not None:
            inside = [o for o in edits if o is not e and o.item != e.item and _contains(conn, e.item[1], o.item)]
            if inside:
                problems.append(f"Change {n}: {item_name(conn, inside[0].item)} is inside {item_name(conn, e.item)}, "
                                "which another change breaks into its ingredients. Apply the break-up first "
                                "(with only that change), then the change to the ingredient.")
        if e.op == "replace" and (e.item[0], e.replacement[0], e.basis) not in (
                ("food", "food", "grams"), ("recipe", "recipe", "servings")):
            problems.append(f"Change {n}: only a food replaced by a food at the same weight, or a recipe "
                            "by a recipe at the same servings, can be applied for real.")
        elif e.op == "scale" and not (e.amount and e.amount > 0):
            problems.append(f"Change {n}: changing an amount to 0% is a removal; use Remove to apply it.")
    if problems:
        return problems
    items = [e.item for e in edits]
    if len(set(items)) < len(items):
        problems.append("The same item is changed more than once.")
    if any(e.replacement in items for e in edits if e.replacement):
        problems.append("One change replaces an item with something another change also changes; "
                        "apply them one at a time instead.")
    if conn is not None and not problems:
        for n, e in enumerate(edits, 1):
            brought = e.item if e.op == "add" else e.replacement if e.op == "replace" else None
            if not brought or brought[0] != "recipe":
                continue
            inside = [o.item for o in edits if o is not e and _contains(conn, brought[1], o.item)]
            if inside:
                problems.append(f"Change {n}: {item_name(conn, brought)} contains {item_name(conn, inside[0])}, "
                                "which another change also changes. The what-if changes it inside that recipe "
                                "too, but applying it wouldn't; apply them one at a time instead.")
    return problems

"""
incoming_decisions.py — remember what the user decided about a food or
recipe that arrived from outside, so the same version is never asked about
twice.

Two routes bring such items in, and they share this one memory:

  * a shared file (Recipes → 4, share_bundle.py), and
  * an improved starter item in a new NuMa version (Settings → 12,
    demo_data.py).

Each item has an identity that holds across installs (its *item key*, see
food_key() / recipe_key()) and each version of it a *content hash*
(food_hash() / recipe_hash()). Answering about a version records that hash:
the same version arriving again, by either route, asks nothing. A changed
version asks again. For a food, the incoming nutrient values then offered
are kept too (seen_json), so a later version offers only the values that
have changed since: a value turned down once isn't offered again unless it
changes. "Always keep mine" (always_keep) stops the questions for that item
for good, until the user asks for them back (Settings → 12).

Docs: README-numa-documentation.md, "Sharing foods and recipes in one file"
"""
from __future__ import annotations

import json
import re

_STAR = re.compile(r"^\*\s*")


def norm_name(name: str) -> str:
    """A name for matching: case and spacing ignored, and the starter
    marker written one way ("*Foo" and "* Foo" alike)."""
    name = " ".join((name or "").split()).lower()
    return _STAR.sub("* ", name) if name.startswith("*") else name


def bare_name(name: str) -> str:
    """norm_name() without the starter marker."""
    return _STAR.sub("", norm_name(name))


# ── Item keys ─────────────────────────────────────────────────────────────

def food_key(*, fdc_id: int | None = None, starter_id: str | int | None = None, name: str = "") -> str:
    """A food's identity across installs: its starter id if it is a starter
    custom food, its USDA / Open Food Facts id if it has one (the same food
    everywhere), otherwise its name."""
    if starter_id not in (None, ""):
        return f"starter-food:{starter_id}"
    if fdc_id is not None:
        return f"food:{fdc_id}"
    return f"food-name:{norm_name(name)}"


def recipe_key(*, uid: str | None = None, name: str = "") -> str:
    """A recipe's identity across installs: its permanent starter uid if it
    has one, otherwise its name."""
    return f"recipe:{uid}" if uid else f"recipe-name:{norm_name(name)}"


# ── Content hashes ────────────────────────────────────────────────────────

def _num(v) -> str:
    try:
        return f"{float(v):.6g}"
    except (TypeError, ValueError):
        return str(v or "")


def _digest(obj) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:16]


def food_hash(nutrients: dict, portions: list | None, marks=None, estimates=None) -> str:
    """One version of a food's data: its nutrients, portions, data-check
    marks (food_data_ignores keys: "aa" not needed, "calories_ok"...) and
    GI/DIAAS estimates ({"gi": 55, "diaas": 0.8}). The name isn't part of
    it, so a rename alone doesn't count as a new version. No marks and no
    estimates hash as before either was shared, so earlier answers hold."""
    nut = {k: _num(v) for k, v in (nutrients or {}).items() if v is not None}
    por = sorted((str(p.get("description", "")).strip().lower(), _num(p.get("gram_weight")))
                 for p in (portions or []) if isinstance(p, dict))
    data = {"n": nut, "p": por}
    if marks:
        data["m"] = sorted(set(marks))
    est = {k: _num(v) for k, v in (estimates or {}).items() if v is not None}
    if est:
        data["e"] = est
    return _digest(data)


def recipe_hash(description: str | None, servings, instructions: str | None,
                ingredients: list[tuple]) -> str:
    """One version of a recipe: description, servings, instructions and its
    ingredients as (name, amount, unit, kind), in order."""
    ings = [[norm_name(n), _num(a), (u or "").strip(), k] for n, a, u, k in ingredients]
    return _digest({"d": (description or "").strip(), "s": _num(servings),
                    "i": (instructions or "").strip(), "g": ings})


# ── The memory ────────────────────────────────────────────────────────────

def get(conn, key: str):
    return conn.execute("SELECT * FROM incoming_decisions WHERE item_key = ?", (key,)).fetchone()


def is_settled(conn, key: str, content_hash: str) -> bool:
    """True when nothing should be asked about this version of the item:
    the user chose "always keep mine", or already answered this version."""
    row = get(conn, key)
    return bool(row and (row["always_keep"] or row["content_hash"] == content_hash))


def seen_values(conn, key: str) -> dict:
    """The incoming nutrient values last offered for this food, if any."""
    row = get(conn, key)
    if not row or not row["seen_json"]:
        return {}
    try:
        return json.loads(row["seen_json"]) or {}
    except ValueError:
        return {}


def record(conn, key: str, name: str, content_hash: str | None, *,
           seen: dict | None = None, always_keep: bool | None = None) -> None:
    """Remember the user's answer about this version of the item. always_keep
    None leaves an existing "always keep mine" as it is."""
    row = get(conn, key)
    keep = (bool(row["always_keep"]) if row else False) if always_keep is None else always_keep
    conn.execute(
        "INSERT INTO incoming_decisions (item_key, name, content_hash, seen_json, always_keep, decided_at) "
        "VALUES (?, ?, ?, ?, ?, datetime('now')) "
        "ON CONFLICT(item_key) DO UPDATE SET name = excluded.name, content_hash = excluded.content_hash, "
        "seen_json = excluded.seen_json, always_keep = excluded.always_keep, decided_at = excluded.decided_at",
        (key, name, content_hash, json.dumps(seen) if seen is not None else None, 1 if keep else 0),
    )


def always_kept(conn) -> list:
    """Items the user said never to ask about again, by name."""
    return conn.execute(
        "SELECT item_key, name, decided_at FROM incoming_decisions WHERE always_keep = 1 "
        "ORDER BY lower(name)").fetchall()


def ask_again(conn, key: str) -> None:
    """Undo "always keep mine" and forget the answered version, so the item's
    next arrival asks again."""
    conn.execute("DELETE FROM incoming_decisions WHERE item_key = ?", (key,))

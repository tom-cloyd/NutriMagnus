"""
search_suggest.py — "did you mean" suggestions for a food/recipe search that
returned no results.

A lightweight, dependency-free fuzzy match (stdlib difflib) against every
food/recipe name this install already knows — cached foods, pantry, recipes
— plus the food names bundled with NuMa: USDA's SR Legacy and Foundation
Foods (usda_local.py, since 2026-12-02) and the CoFID/AFCD/CIQUAL static
datasets (numa_app.services.static_source_lookup). No network call, so it
works offline and costs nothing to try on every empty search.

This can't suggest a branded product (e.g. a cracker brand) that's never
been searched/cached on this install and isn't in the bundled tables
(which list generic ingredients, not brands) — there's no bundled catalog of every branded product name to check
against. In that case suggest() just returns [], same as "nothing close
enough found".

Docs: README-numa-documentation.md, Architecture: "search_suggest.py — did-you-mean search suggestions"
"""
from __future__ import annotations

import difflib
import functools
import re
import sqlite3

import afcd_lookup as _afcd
import ciqual_lookup as _ciqual
import cofid_lookup as _cofid
import db as _db
import usda_local as _usda_local

_TOKEN_RE = re.compile(r"[a-z']+")
_MIN_TOKEN_LEN = 4
# The local corpus (foods/pantry/recipes you've actually searched or added
# before) is small and low-noise, so a looser cutoff there still gives good
# matches; the bundled static datasets are ~8,000 generic food names — a
# stricter cutoff keeps that larger, noisier corpus from surfacing
# unrelated words that merely share a lot of characters.
_LOCAL_CUTOFF = 0.65
_STATIC_CUTOFF = 0.72


def _tokenize_names(names) -> set[str]:
    tokens = set()
    for name in names:
        if not name:
            continue
        for tok in _TOKEN_RE.findall(name.lower()):
            if len(tok) >= _MIN_TOKEN_LEN:
                tokens.add(tok)
    return tokens


@functools.lru_cache(maxsize=1)
def _static_tokens() -> frozenset[str]:
    """Tokens from the three bundled national food-composition datasets —
    built once per process, since those files never change at runtime."""
    names: list[str] = []
    for mod in (_afcd, _cofid, _ciqual):
        names.extend(mod.all_names())
    return frozenset(_tokenize_names(names))


# The bundled USDA table's words, built once for the table in use (keyed by
# the loaded table itself, so a test that swaps the table in or out never
# sees another table's words).
_usda_cache: tuple[int, frozenset[str]] | None = None


def _usda_tokens() -> frozenset[str]:
    global _usda_cache
    data = _usda_local._data()
    if _usda_cache is None or _usda_cache[0] != id(data):
        _usda_cache = (id(data), frozenset(_tokenize_names(f.get("name") for f in data.get("foods", []))))
    return _usda_cache[1]


def _local_tokens(conn: sqlite3.Connection) -> set[str]:
    names: list[str] = []
    names.extend(r["name"] for r in _db.list_cached_foods(conn))
    names.extend(r["food_name"] for r in _db.pantry_list(conn))
    names.extend(r["name"] for r in _db.recipe_list(conn))
    return _tokenize_names(names)


def suggest(conn: sqlite3.Connection, query: str, limit: int = 3) -> list[str]:
    """Return up to `limit` corrected versions of `query`. [] if the query is
    blank, every word is already a known token, or nothing was close enough.

    When more than one word needs correcting (e.g. "triskitt originle"),
    fixing only one of them at a time would still leave a broken query if
    the suggestion were re-searched — so the first suggestion offered always
    corrects every fixable word at once. Remaining slots (and the sole
    suggestions when only one word needs fixing) swap in each word's other
    close matches one at a time, same as before.

    A word this install has actually seen before (cached foods, pantry,
    recipes) is preferred over one only present in the bundled national
    food-composition name lists — a name you've searched before is more
    likely what you meant, and re-searching it is guaranteed to find
    something, whereas a bundled-dataset word is merely a real word."""
    # "!word" terms exclude, they aren't searched for: don't "correct" them.
    query = " ".join(w for w in (query or "").split() if not w.startswith("!"))
    if not query:
        return []
    local_corpus = _local_tokens(conn)
    static_corpus = _static_tokens() | _usda_tokens()
    words = query.split()
    variants: list[str] = []
    seen: set[str] = {query.lower()}

    def add(new_words: list[str]) -> None:
        variant = " ".join(new_words)
        if variant.lower() not in seen:
            seen.add(variant.lower())
            variants.append(variant)

    candidates_by_index: dict[int, list[str]] = {}
    for i, w in enumerate(words):
        lw = w.lower()
        if len(lw) < _MIN_TOKEN_LEN or lw in local_corpus or lw in static_corpus:
            continue
        candidates = difflib.get_close_matches(lw, local_corpus, n=limit, cutoff=_LOCAL_CUTOFF)
        if len(candidates) < limit:
            for extra in difflib.get_close_matches(lw, static_corpus, n=limit, cutoff=_STATIC_CUTOFF):
                if extra not in candidates:
                    candidates.append(extra)
                if len(candidates) >= limit:
                    break
        if candidates:
            candidates_by_index[i] = candidates

    if len(candidates_by_index) > 1:
        combined = list(words)
        for i, candidates in candidates_by_index.items():
            combined[i] = candidates[0]
        add(combined)

    for i, candidates in candidates_by_index.items():
        for close in candidates:
            new_words = list(words)
            new_words[i] = close
            add(new_words)
            if len(variants) >= limit:
                break
        if len(variants) >= limit:
            break

    return variants[:limit]

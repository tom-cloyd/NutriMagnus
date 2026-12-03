"""
tests/test_american_spelling.py — NuMa is written in American English
everywhere: the manual, the READMEs and other docs, and every page's text.
A common British spelling anywhere in them fails here (owner's rule,
2026-12-02; it had applied to the manual alone, and slips had crept into
the rest).

Allowed, and not checked: the manual's footnotes ("[^" lines), whose
published titles keep their own spelling ("Mechanisms of Ageing and
Development"); Python files, where the bundled UK/Australian/French data
files' column names ("AOAC fibre (g)") and input aliases ("litre",
"millilitre") must stay as they are. Whole words only, so HTML's own
aria-labelledby passes.

Docs: README-numa-documentation.md, Test Suite.
"""
import pathlib
import re
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent

# British form -> American form, for the message.
_BRITISH = {
    "greyed": "grayed", "grey": "gray", "greys": "grays", "colour": "color", "colours": "colors",
    "coloured": "colored", "labelled": "labeled", "labelling": "labeling", "cancelled": "canceled",
    "cancelling": "canceling", "recognised": "recognized", "recognise": "recognize",
    "normalise": "normalize", "normalises": "normalizes", "normalised": "normalized",
    "licence": "license", "fibre": "fiber", "fibres": "fibers", "neighbour": "neighbor",
    "neighbours": "neighbors", "neighbouring": "neighboring", "honour": "honor", "honours": "honors",
    "centre": "center", "centred": "centered", "judgement": "judgment", "sceptical": "skeptical",
    "ageing": "aging", "behaviour": "behavior", "favour": "favor", "favourite": "favorite",
    "flavour": "flavor", "organise": "organize", "organised": "organized", "analyse": "analyze",
    "analysed": "analyzed", "optimise": "optimize", "optimised": "optimized", "minimise": "minimize",
    "summarise": "summarize", "customise": "customize", "prioritise": "prioritize",
    "categorise": "categorize", "catalogue": "catalog", "metre": "meter", "litre": "liter",
    "travelled": "traveled", "modelled": "modeled", "practise": "practice", "whilst": "while",
    "yoghurt": "yogurt", "aluminium": "aluminum", "programme": "program",
}
_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(_BRITISH, key=len, reverse=True)) + r")(?![A-Za-z])",
                 re.IGNORECASE)


def _checked_files() -> list[pathlib.Path]:
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    files = [ROOT / f for f in tracked if f.endswith(".md") or
             (f.startswith("web/templates/") and f.endswith(".html"))]
    return [f for f in files if f.exists()]


def test_no_british_spellings() -> None:
    found = []
    for path in _checked_files():
        is_manual = path.name == "user-manual.md"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if is_manual and line.startswith("[^"):
                continue
            for m in _RE.finditer(line):
                found.append(f"{path.relative_to(ROOT)}:{n}: {m.group(1)!r} -> "
                             f"{_BRITISH[m.group(1).lower()]!r}")
    assert not found, "British spellings (use American):\n" + "\n".join(found)


@pytest.mark.parametrize("text, bad", [
    ("the greyed-out button", True), ("a 5 kcal colour change", True),
    ('aria-labelledby="x"', False), ("realistic and totally", False), ("Ageing", True),
])
def test_the_check_matches_whole_words_only(text, bad) -> None:
    assert bool(_RE.search(text)) == bad

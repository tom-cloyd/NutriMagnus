#!/usr/bin/env python3
"""
build_usda_data.py — regenerate usda_data.json, NuMa's bundled copy of two
USDA FoodData Central datasets: SR Legacy (7,793 foods, USDA's final
Standard Reference, April 2018, never updated again) and Foundation Foods
(about 400 foods, re-released roughly twice a year). Both are US-government
works in the public domain, so bundling them with NuMa is allowed.

Run by a developer, never by NuMa itself. NuMa reads the result through
usda_local.py (see its docstring for how it's used).

Usage:
    python scripts/build_usda_data.py            # download the latest files, build
    python scripts/build_usda_data.py --check    # only report whether USDA has a newer
                                                 # Foundation Foods release than the
                                                 # bundled one (exit 1 if so)
    python scripts/build_usda_data.py SR.zip FOUNDATION.zip   # build from files on hand

Source: https://fdc.nal.usda.gov/download-datasets — the "JSON" downloads,
FoodData_Central_sr_legacy_food_json_2018-04.zip and
FoodData_Central_foundation_food_json_<date>.zip. The zips are read in place
(about 14 MB downloaded; unpacked they'd be about 220 MB, which is never
written to disk) into a temporary folder that's deleted afterward.

Each food goes through usda.parse_food(), the same parser NuMa uses on an
API response, so a bundled food holds exactly what fetching it online would
give: the same nutrient keys and units, the same portion descriptions, and
its real FDC id (unlike the other bundled tables, whose ids are synthetic).
Values are stored as USDA gives them; a food without calories is left
without (NuMa estimates them when the food is cached, and marks the figure).

Output: {"sources": {"sr_legacy": "2018-04", "foundation": "<date>"},
         "foods": [{"fdc_id", "name", "data_type", "category", "nutrients",
                    "portions"}, ...]}  sorted by fdc_id, about 8 MB.
Docs: README-numa-documentation.md, Maintenance: "Quarterly USDA Foundation Foods check"
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import usda as _usda  # noqa: E402

OUTPUT = ROOT / "usda_data.json"
DOWNLOAD_PAGE = "https://fdc.nal.usda.gov/download-datasets"
FILE_BASE = "https://fdc.nal.usda.gov/fdc-datasets/"
SR_LEGACY_FILE = "FoodData_Central_sr_legacy_food_json_2018-04.zip"
_FOUNDATION_RE = re.compile(r"FoodData_Central_foundation_food_json_(\d{4}-\d{2}-\d{2})\.zip")
_RELEASE_RE = re.compile(r"_json_(\d{4}-\d{2}(?:-\d{2})?)\.zip$")
_UA = {"User-Agent": "NuMa-build-script"}


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=120) as resp:
        return resp.read()


def latest_foundation_release(page_html: str) -> str | None:
    """The newest Foundation Foods JSON release date listed on USDA's download page."""
    dates = _FOUNDATION_RE.findall(page_html)
    return max(dates) if dates else None


def bundled_sources(path: Path = OUTPUT) -> dict:
    """{"sr_legacy": ..., "foundation": ...} of the current usda_data.json ({} if none)."""
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("sources", {})


def _records(zip_path: Path) -> list[dict]:
    """The food records in one FDC JSON zip (its single top-level list)."""
    with zipfile.ZipFile(zip_path) as zf:
        data = json.loads(zf.read(zf.namelist()[0]))
    return next(iter(data.values()))


def convert(raw_foods: list[dict]) -> list[dict]:
    """FDC JSON records → usda_data.json food entries, via usda.parse_food()."""
    out = []
    for raw in raw_foods:
        p = _usda.parse_food(raw)
        if p.get("fdcId") is None:
            continue
        out.append({"fdc_id": int(p["fdcId"]), "name": p["name"], "data_type": p["dataType"],
                    "category": p.get("category"), "nutrients": p["nutrients"],
                    "portions": p["portions"]})
    return out


def release_of(zip_path: Path) -> str:
    m = _RELEASE_RE.search(zip_path.name)
    if not m:
        raise SystemExit(f"Can't tell the release date from the file name {zip_path.name}")
    return m.group(1)


def build(sr_zip: Path, foundation_zip: Path, output: Path = OUTPUT) -> dict:
    foods = convert(_records(sr_zip)) + convert(_records(foundation_zip))
    by_id = {f["fdc_id"]: f for f in foods}       # an id in both: the later (Foundation) wins
    data = {"sources": {"sr_legacy": release_of(sr_zip), "foundation": release_of(foundation_zip)},
            "foods": sorted(by_id.values(), key=lambda f: f["fdc_id"])}
    output.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return data


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"]:
        latest = latest_foundation_release(_fetch(DOWNLOAD_PAGE).decode("utf-8", "replace"))
        have = bundled_sources().get("foundation")
        if latest is None:
            print("Couldn't find a Foundation Foods release on USDA's download page; check it by hand:",
                  DOWNLOAD_PAGE)
            return 2
        if have == latest:
            print(f"Up to date: the bundled Foundation Foods is USDA's latest ({latest}).")
            return 0
        print(f"USDA has a newer Foundation Foods release: {latest} (bundled: {have or 'none'}).\n"
              f"Run: python scripts/build_usda_data.py")
        return 1
    if len(argv) == 2:
        data = build(Path(argv[0]), Path(argv[1]))
    elif not argv:
        latest = latest_foundation_release(_fetch(DOWNLOAD_PAGE).decode("utf-8", "replace"))
        if latest is None:
            print("Couldn't find a Foundation Foods release on", DOWNLOAD_PAGE)
            return 2
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in (SR_LEGACY_FILE, f"FoodData_Central_foundation_food_json_{latest}.zip"):
                print("Downloading", name)
                path = Path(tmp) / name
                path.write_bytes(_fetch(FILE_BASE + name))
                paths.append(path)
            data = build(*paths)
    else:
        print(__doc__)
        return 2
    counts = {}
    for f in data["foods"]:
        counts[f["data_type"]] = counts.get(f["data_type"], 0) + 1
    print(f"Wrote {len(data['foods'])} foods ({counts}) from {data['sources']} to {OUTPUT} "
          f"({OUTPUT.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

# After the December 2026 release: planned work

Written 2026-12-02, during the weekly sweep and monthly check. Held back from the release on purpose; start these in the first session after it is cut. Delete each item here once it's done (its changelog entry is the lasting record), and this file once it's empty.

## 1. Share GI and DIAAS estimates in shared files

A shared file (Recipes → 4, `numa_app/services/share_bundle.py`) carries a food's nutrients, portions and data-check marks, but none of its annotations: no GI or DIAAS estimate, no "GI not needed" mark (that one is the annotation's `gi_no_prompt`, not a `food_data_ignores` key, so `share_bundle.mark_keys()` leaves it out).

To do: carry them, and on import offer each one on its own row to keep or take, as values and marks already are (the owner's rule, 2026-12-02: every incoming value or mark is chosen one at a time).

**The license rule comes first.** A GI from the Atkinson 2021 tables must never leave the computer (`gi_data_local.json`'s license forbids redistribution; see `scripts/build_gi_data.py`'s docstring). Use the same allowlist the starter export uses, `demo_data.shippable_gi()`, test it, and have the review say why a food's GI wasn't included.

## 2. Sex "other": midpoint for thiamin, riboflavin and niacin

`profile.compute_rda()` gives "other" the midpoint of the male and female values for every nutrient except thiamin, riboflavin and niacin, which take the female value (1.1 mg, 1.1 mg, 14 mg). The manual's targets table marks them \* with the reason "the tables give nothing but male and female", but that is true of every nutrient, and the rest use the midpoint. Owner's decision (2026-12-02): change them to the midpoint, 1.15 mg, 1.2 mg and 15 mg.

What it touches: `compute_rda()`; `tests/test_profile.py`'s `_FEMALE_VALUE_FOR_OTHER` and `TestEveryTargetAgainstTheDris` (they pin today's values on purpose); the manual's minerals-and-vitamins table (drop the three \* marks, and the note if nothing else needs it); a changelog entry. Days that follow the current profile are re-scored at once for anyone with "other".

## Also pending

- **The seven parked starter foods**: `docs/starter-data-fixes-2026-12-01.md`.
- **Mutation rotation group 2** (data-source parsing, never run) is due 2026-12-05: README → Maintenance → *Quarterly mutation-testing rotation*.

# Starter data: seven foods to fix (found 2026-12-01)

**Resolved 2026-12-02:** all seven fixed in the curator database (data filled in, or groups marked "not needed"), renamed back to `*`, and exported again; `test_shipped_starter_data_has_no_data_problems` passes.

**Parked 2026-12-02:** all seven were renamed `** …` in the curator database, so the export leaves them out and the release could go ahead (README → Maintenance → *Parking a starter item that isn't ready*). Search Foods for `**` to find them. After fixing each one, change its `**` back to `*` and re-export. The one existing user keeps their copies, which won't receive these fixes automatically (see that README paragraph).

`tests/test_demo_data.py::test_shipped_starter_data_has_no_data_problems` fails because seven starter foods bring data problems into a fresh install: one calorie problem and some missing-nutrient flags.

It started on **Nov 23** with commit 6aa3beb ("Starter data: 35 more foods and two Mexican coffee recipes"), which added all seven. The export before it (06a9ba5, Nov 10) passed, and the test has failed at every commit since.

## The calorie problem: Cabernet Sauvignon wine (174833)

`* Alcoholic Beverage, wine, table, red, Cabernet Sauvignon`. NuMa says its 83 kcal per 100 g is far from the 11 kcal its protein, carbs and fat account for.

The 83 is correct: most of wine's calories come from alcohol, which that check doesn't count. **Ignore the fixes NuMa suggests** ("Convert from kilojoules: 19.8 kcal", "Use the estimate: 11 kcal"); both would make the figure wrong. Instead, mark the calories as right ("these calories are right") in Foods → 9.

## The missing-nutrient flags

| Food | ID | Missing |
|---|---|---|
| `* Alcoholic Beverage, wine, table, red, Cabernet Sauvignon` | 174833 | minerals, vitamins, amino acids |
| `* Blueberries, wild, raw (Alaska Native)` | 167640 | amino acids |
| `* DARK CHOCOLATE CHIPS, DARK` | 2577544 | amino acids |
| `* Good Mayonaise` | -2157076434 | vitamins, amino acids |
| `* STRAWBERRY JAM` | 1628000 | vitamins |
| `* TRISCUIT ORIGINAL CRACKERS 8.5 OZ` | 2744038 | amino acids |
| `* Triscuit Organic Original Crackers` | 44000047764 | vitamins, amino acids |

For each one, either fill in the data or mark that group "not needed" in Foods → 9. Some are better marked "not needed": the wine's amino acids, for instance, are close to nil. The crackers and chocolate chips have enough protein that real amino acid data, or an estimate, would be worth having.

Where no food has the values to borrow (the wild blueberries had none), **Fill in nutrients from another food** now has a **Write a prompt for Claude AI** button below its search (added 2026-12-01).

## After fixing them

1. Fix them in your own (curator's) database, as above.
2. Export the starter data again: `make starter-data` (runs `scripts/export_starter_data.py` and says whether `starter_data.json` changed; never hand-edit that file).
3. Check: `.venv/bin/python -m pytest tests/test_demo_data.py -k shipped_starter_data_has_no` should pass. If it still fails, its message lists the remaining problems as keys: `food:<id>:<kind>` is a problem with the food's values, and `gap:<id>:<group>` is a missing nutrient group (`aa` = amino acids).

# After the December 2026 release: planned work

Written 2026-12-02, during the weekly sweep and monthly check. Held back from the release on purpose; start these in the first session after it is cut. Delete each item here once it's done (its changelog entry is the lasting record), and this file once it's empty.

## Pending

- **The seven parked starter foods**: `docs/starter-data-fixes-2026-12-01.md`.
- **Mutation rotation group 2's triage** (data-source parsing). All eight modules were run on 2026-12-02, and the Open Food Facts and USDA parsers, the API-key storage and Compare's CSV export got tests. Still open, module by module, in the log under README → Maintenance → *Quarterly mutation-testing rotation*: `recipe_csv.py` and `usda_api._get()` are done; next `usda_api.search_foods()`, then `cnf_api`, `static_source_lookup`, `csv_import`, `csv_export.food_record()` and `food_import`.

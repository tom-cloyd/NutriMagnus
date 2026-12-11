# NutriMagnus — program updates log, dated details

The detailed, dated record of every user-facing change: what changed, and (in the hidden Scope blocks) the menu path, files touched and technical detail. Moved here from the User Manual's Part 11 on 2026-11-14, when the manual was reorganized: the manual now keeps only the one-line release summaries, in its **What's new** section (`#updates-log`), which is what users and the GitHub release page see.

How entries are written, numbered and rolled into a release: `docs/claude/changelog.md`.

Newest first. Entries made after a release are at the top, above the first "Released in" heading.

<!-- Insert new updates below here -->

#### December 10 updates

**MANUAL: WEEKLY SWEEP**

Part 6's *Getting more help* now describes the Create a problem report button at the foot of every page, and the Page ID under it with its Copy button: neither was in the manual. Searching the manual for everyday words such as *top contributors*, *wrong meal*, *export recipe*, *yield weight* or *DIAAS boosters* now finds the right sections. The Glossary has a new entry for RAE (retinol activity equivalents), the unit vitamin A is shown in on every nutrient table. NuMa's front page (README.md) lists recipe printouts and their HTML/Markdown export, Alt+/ for the command palette, and the problem report. [learn more...](#problem-report)

<!--
```
Scope: docs/updates-log-details.md (entries before Nov 26 pruned); user-manual.md #quickhelp (#problem-report: button and Page ID, both added in bf8bfcc and never documented), #error-log links it, What's new bullet 2 links it; search terms on #new-problems' section, #top-contributors, Meal Items Table, #recipes-menu-web, Settings, #comp, #rda, recipe servings, #csv-share; README.md (Printable reports, Keyboard-friendly, built-in help); tests/test_web.py test_recipe_sidebar_title_shows_the_dcp_of_one_serving (Dec 8's per-serving sidebar DCP had no test); README-numa-documentation.md test count.
Items 1-3: nothing found (Bootstrap 5.3.9 still the latest stable; 6.0.0-alpha.2 is a prerelease). Item 7: the Dec 10 "no jerking" scroll fix has no automated test (checked by hand in Playwright). Link check: internal links pass; no external rot found. ods.od.nih.gov times out on every page (bot-blocking; 403 to HEAD), the doi.org/NAP/jamda/ResearchGate links answer 403, examine.com 429: all inconclusive, check by hand if in doubt.
Longer-cadence, run the same day: quarterly source-fixture refresh (tests/fixtures/ refreshed by the owner; clean, details in the README header line); quarterly glossary audit (RAE added: #gloss-rae, linked from #key-vitamin-a; 20 other candidates noise, listed in the README header line). Churn check: usda_nutrients.py +48/-11 and complements.py +51/-1 (e627922, 1fe5c92) flagged and run: 4 + 2 new tests in tests/test_complements.py (TestNearGapBoosters, TestTwoStepCombo); 272 -> 267 and 546 -> 535 survivors; see the README's mutation log.
```
-->

**PROGRAM: SEARCH: "UNSWEETENED" IS NOT A MATCH FOR "SWEETENED"**

A search no longer lists one of your custom foods for a word its name has only with "un" or "non" before it, such as "sweetened" in "Unsweetened" or "fat" in "Nonfat". [learn more...](#search-ranking)

<!--
```
db.py: search_cached_foods()' any-word fallback for user-drafted foods matched
with LIKE '%word%', so "sweetened" hit "Unsweetened". Filling in U171723
(Cranberries, dried, sweetened) listed drafted U2477360 (Pea Protein Powder
(isolate), Unsweetened) first: it was the only local row left (the food itself
is excluded as its own source), and _cap_results_preserving_local() leads with
all local rows when none matches every word. New _found_unnegated() drops an
OR-fallback row whose every hit follows a word-opening "un"/"non"/"non-".
Moving zero-word local matches below online results was not done: it would
bury the "vitamins daily" -> "Complete multivitamin" case that grouping exists
for. Test: test_search_cached_foods_or_fallback_skips_negated_word.
```
-->

**PROGRAM: TWO-STEP COMBINATIONS: STEP 2 IS ANOTHER FOOD**

In Two-Step Combinations, Step 2 is always a different food from Step 1; a gap-closer with no other food to follow it isn't shown as a combination. [learn more...](#comb)

<!--
```
numa_app/services/complements.py: two_step_combo() adds Step 1's own name to
exclude_names for the Step 2 suggest_complements() call. With Step 1 capped by
a per-meal limit, the capped food's remaining capacity to raise the pooled
DIAAS made it the top diaas_improver (or sub-call gap-closer) for its own
pool, so recipe 81's combination showed one food in both steps. With it
excluded, step2 can be None, and build_complement_display() already drops
such combos. Test: TestTwoStepCombo::test_step2_is_never_the_step1_food.
Manual #comb: the "program says so" sentence was wrong (it was always omitted).
```
-->

**PROGRAM: NEW SINCE YOUR LAST CHECK: REMOVE FIXED**

Foods → 9's New since your last check box has a Remove fixed button beside Done with these, shown once any of its rows is marked fixed: it takes those rows out of the box (a deleted food's problems count as fixed) and keeps the rest. [learn more...](#new-problems)

<!--
```
web/backend.py: POST /food/cache/db-check/new-remove-fixed keeps the prefs
data_check_new rows with a key still in data_quality.scan()'s keys (the page's
own test for "fixed"), returning to #new-problems; none left clears
data_check_new_since too, as new-done does. food_cache_db_check_get's
fdc_id-from-url lookup moved to _new_problem_fdc_id(). food_cache_db_check.html:
the button, with the count of fixed rows, beside Done with these. Test:
test_db_check_new_problems_remove_fixed_keeps_the_rest.
```
-->

**PROGRAM: NO JERKING WHEN A PAGE OPENS AT A PLACE ON IT**

A page that opens at a particular place on it, such as a food's page returning to its Everything to check on this food box after one of its buttons, goes straight there rather than scrolling there, which made the page jerk up and down while it loaded. [learn more...](#problems-by-food)

<!--
```
Bootstrap's :root { scroll-behavior: smooth } animated the browser's own
load-time #fragment jump from the top while the page still changed height
(fitWideTables, sidebar section restores, the problems box closing), and
base.html's load-time fragment reassertion (scrollIntoView) started a second
smooth scroll against it. base.html's <head> script now adds
html.numa-loading (style.css: scroll-behavior: auto !important), the
fragment scrollIntoView uses behavior 'instant', and a load listener removes
the class a frame later, so in-page link clicks still scroll smoothly.
Checked with Playwright on /food/-2742132914#food-problems: Chromium went
0 -> 312 over 17 frames before, in one step after.
```
-->

#### December 9 updates

**PROGRAM: CHOOSE THE FOLDER RECIPE EXPORTS GO IN**

Settings → 17, Recipe Export Folder, sets where a recipe printout's Export as HTML and Export as Markdown save their files. With none set, the first export asks for a folder on the print page, then exports there, saves that folder as the setting and says so. [learn more...](#recipes-menu-web)

<!--
```
web/backend.py: _recipe_output_dir() now returns the prefs.json
recipe_output_dir (_configured_recipe_output_dir()) or None, replacing the
fixed recipe-output/ (project folder; data folder when frozen).
_set_recipe_output_dir() checks a path (full path only, ~ expanded, created if
missing) and saves it. _export_printout(), shared by recipe_print and
recipe_translation_print (new output_dir query param): with no folder, renders
the printout with ask_output_dir instead of saving; print.html shows a field
(form="print-sections-form") and a "Save folder and export" button resending
the same export; the Saved notice then says the setting was saved
(output_dir_saved). POST /settings/recipe-output (empty clears); settings.html
section 17 (Alt+Shift+X, Contents entry). Tests:
test_recipe_export_asks_for_a_folder_when_none_is_set,
test_settings_recipe_export_folder_saves_clears_and_refuses_relative; the two
Settings section-list tests now expect 17.
```
-->

**PROGRAM: RECIPE PRINTOUT'S PROTEIN SUMMARY NAMES ITS SERVINGS, DROPS THE DAILY TARGET**

On a recipe's printout, the Protein Summary says how many servings its figures describe and how many the recipe makes, such as "For 1 serving (recipe makes 7)", and leaves out the % of daily target line. Meal and day printouts keep that line. [learn more...](#recipes-menu-web)

<!--
```
web/backend.py: _protein_servings_note(); recipe_print and
recipe_translation_print pass it to print.html as protein_servings_note.
web/templates/print.html: the DIAAS Protein Summary shows the note under its
heading and skips the protein_adequacy line when the note is set.
Test: test_recipe_print_protein_summary_says_servings_not_daily_target.
```
-->

#### December 8 updates

**MANUAL: WHAT'S NEW: SUMMARY NUMBERED TO MATCH THE FULL LIST, DETAILS MERGED INTO IT**

The Version overview's summary items now carry the number of their change in the full list below them, where each change is described once, in full; the separate list of details is gone. [learn more...](#updates-log)

<!--
```
user-manual.md What's new: the running overview keeps only SUMMARY, with an
italic note under it; its bullets are "* **N.** ...", N = the change's number
in "Every change in this release". The DETAILS list was merged into those
change bullets. version.py: NEW_VERSION_NOTE is now that SUMMARY copied
exactly plus a pointer line; no DETAILS part. scripts/create_release.py
skips lines between "SUMMARY:" and its first bullet. Rules:
docs/claude/changelog.md, CLAUDE.md steps 1, 3 and 5.
```
-->

**PROGRAM: EXPORT A RECIPE PRINTOUT AS HTML OR MARKDOWN**

A recipe's print page has Export as HTML and Export as Markdown, which save the printout, with the sections you've ticked, as a web page or a plain-text Markdown file, in the recipe-output folder in NuMa's program folder, and the print page then says where the file was saved. A translated recipe's print page has them too. On the printout, a food's code now has a space before it. [learn more...](#recipes-menu-web)

<!--
```
web/backend.py: recipe_print and recipe_translation_print take export=html|md;
the page renders with exporting set (print.html leaves out its .no-print
controls) and _printout_save() writes it, named after the recipe, to
recipe-output/ (_recipe_output_dir(): the project folder, gitignored; the data
folder when frozen; replaced if it exists), then the page re-renders with an
export_saved notice giving the path. Content is the page as is or through numa_app/services/html_to_markdown.py (new; standard
library HTMLParser: headings, paragraphs, breaks, bold/italic, pipe tables,
lists; pre-wrap text keeps its lines; Markdown markers escaped). The buttons
submit the sections form (name="export"), so unsaved ticks apply. print.html
and _gl_result.html: a space before food_id_tag() (it is inline there; on
screen pages it is display:block, so the space doesn't show).
Tests: tests/test_html_to_markdown.py, test_web.py
test_recipe_print_exports_html_and_markdown, test_create_release_notes.py.
```
-->

**PROGRAM: A RECIPE'S SIDEBAR SHOWS THE DCP OF ONE SERVING**

On a recipe's page and its Edit page, the Contents sidebar shows the DCP of one serving after the recipe's name, such as 28.7 g DCP (1 srvg). [learn more...](#recipes-menu-web)

<!--
```
recipe_detail.html: diaas.dcp_g / servings (the page's servings box), as the
Protein Summary works it out. recipe_edit.html: nutrition_summary.dcp_per_srv,
the Running totals figure. Both use .sb-page-dcp, as the meal and day pages.
```
-->

**PROGRAM: DAILY STARTING ITEMS NOTE: ONE ITEM PER LINE**

The note on a day's first meal listing the daily starting items just added now shows one item per line, each with its code and amount together. The note after moving or copying an item to another meal keeps the item's code on the same line, after a space. [learn more...](#daily-start)

<!--
```
meal.html #daily-start-added: heading, Undo and Settings link in the flex
row, items in a <ul> below; a space before food_id_tag(). style.css:
.food-id-tag is display:inline inside #daily-start-added and #just-to-meal
(it is display:block elsewhere, under a name), which had split each item
into three lines.
```
-->

#### December 7 updates

**PROGRAM: NO "SERVINGS" HINT ON AN AMOUNT ENTERED IN GRAMS**

An amount entered in grams no longer gets a confusing note in parentheses, such as 432 g (3.46 125g), when the food's only saved portion is just a weight copied from its label. The note appears only when it adds a kitchen measure, such as 439 g (1.83 cup). [learn more...](#recipe-ingredients)

<!--
```
numa_app/services/portions.py: portion_scaled_display skips a portion whose
description is only a weight ("125g", "125 g", "250 ml"; _WEIGHT_ONLY_DESC_RE),
usually an Open Food Facts serving size. _split_portion_description needs a
space after the number, so "125g" had been taken whole as the unit:
"3.46 125g". portion_amount_note returns None when the food's only portions are
such weights, rather than "No portion/weight data exists" (there is data; it
just adds nothing). Every caller already treats a missing note as none.
Tests: tests/test_portions.py.
```
-->

**PROGRAM: A QUARTER CUP SHOWS AS 1/4 C, NOT 3 TBSP + 3 TSP**

An amount entered as a clean fraction of a cup, tablespoon or teaspoon now shows in that unit: 1/4 c stays 1/4 c, where it had come out as 3 T + 3 t. [learn more...](#recipe-ingredients)

<!--
```
numa_app/services/portions.py: _normalize_unit_display rewrote every decimal
volume ("0.25 c", how a typed "1/4 c" can be stored) through _volume_label in
ml. 0.25 c = 59.147 ml (236.588 ml cup), under _volume_label's cup cutoff of
59.15 (a 236.6 ml cup), so it fell to spoons. Now a decimal that makes a clean
fraction keeps its own unit ("0.5 T" -> "1/2 T"); only an awkward one
("1.56147 c") is still rewritten in compound units. The cup cutoff is also
59.1 ml, so a quarter cup worked out with either cup size counts.
Tests: tests/test_portions.py.
```
-->

#### December 6 updates

**PROGRAM: A MEAL PAGE'S SIDEBAR OPENS WITH THE DAY'S DCP**

On a meal's page, when there are other meals that day, the Contents sidebar now begins with the day's digestible complete protein, above the meal's own name and DCP: "Day (3 meals) — 112.4 g DCP", linking the Full Day page. It is that page's figure (the day's foods pooled), so the two agree. [learn more...](#meal-detail)

<!--
```
Scope: web/backend.py (meal page: day_dcp_g from _day_analysis + _build_diaas_display, only when sibling_meals), meal.html (#sb-day-dcp), style.css (.sb-day-dcp), manual (#meal-detail sidebar paragraph), tests/test_web.py (sidebar DCP test extended).
```
-->

**PROGRAM: MOVE OR COPY A MEAL ITEM TO ANOTHER MEAL**

Each row of a meal's Items list, in every view, has **Move to meal** and **Copy to meal**; a row standing for several logged items (Foods view, Foods & recipes' separately logged recipe) moves or copies them all. Either opens a list of recent meals, latest first, six showing and the rest by scrolling; ↑/↓ move through it and Esc closes it. Picking a meal moves the item there, or adds a copy (same amount, note and time) while this meal keeps its own, and the page says which, linking the other meal. [learn more...](#meal-to-meal)

<!--
```
Scope: db.py (meals_recent, meal_item_to_meal: move keeps the row and its id; copy copies every column but id/meal_id), web/backend.py (POST /meal/{id}/items/to-meal with item_ids; other_meals on the meal page, 60 most recent), meal.html (to_meal_buttons macro in all three views, one shared #to-meal-panel outside the views' branches, moved to body and positioned under the clicked button, scroll keeper covers to-meal), manual (#meal-to-meal), tests/test_web.py, tests/e2e/test_meal_to_meal_e2e.py (new), README (counts, e2e list).
First shipped in the As logged view only; the owner's remembered view was Foods & recipes, so no buttons showed (2026-12-06). Now in all three.
```
-->

**PROGRAM: MOVING AN INGREDIENT NO LONGER MAKES THE PAGE JUMP**

On Edit Recipe, an ingredient's ↑ and ↓ arrows used to reload the whole page, which jumped to the Ingredients section and then scrolled back to where you were. Now the move is saved in the background and the row swaps with its neighbor in place: nothing scrolls, the numbers in the # column are updated, and the arrow you clicked keeps the focus (the other arrow, once the row reaches the top or bottom). With unsaved Recipe details, the move still asks to save them first and reloads, as before.

<!--
```
Scope: web/backend.py (recipe_ingredient_move: X-Numa-Ajax -> {"ok"}), recipe_edit.html (both arrows always rendered, first/last hidden; js-ing-move script, falls back to an ordinary submit on any failure), tests/test_web.py, tests/e2e/test_recipe_edit_layout_e2e.py (new browser test), README (test counts, e2e list).
Cause: the redirect carried #sec-ingredients, so the browser jumped there before the scroll keeper's restore on load.
```
-->

**PROGRAM: COMPARE'S FILL MODE COPIES GI AND DIAAS TOO**

When filling in a food from Compare, the nutrient table now ends with a **GI and DIAAS** group showing each food's GI and DIAAS, where it has them, to be chosen and copied like any nutrient (and by the group's **Choose the highest for its missing values**). A copy is saved as the food's own GI or DIAAS figure, as if typed on its Annotate page, with a source naming the food it came from. DIAAS is shown as NuMa uses it (own amino acids, else the saved figure, else the table); when the food being filled in has its own amino acids its DIAAS row can't be picked, as a copy would never be used. The GI row is left out when GI tracking is switched off. [learn more...](#review-incoming)

<!--
```
Scope: web/backend.py (_food_gi_diaas, _compare_fill_extra_group appended to compare_groups in fill mode; food_fill_from_many: pick_gi / pick_diaas -> _fill_gi_diaas_from, upsert_food_annotation with "Copied from <name> (#id): <source's source>", mark_user_edited, cascade_food_change), compare.html (readonly row), manual, README test count, tests/test_web.py.
```
-->

**PROGRAM: COMPARE CAN CHOOSE THE HIGHEST VALUE FOR EACH MISSING NUTRIENT**

In Compare, when filling in a food (opened from Fill in nutrients from another food), each nutrient group's heading has **Choose the highest for its missing values**. For each nutrient in the group that the food has no value for, it chooses the highest among the other compared foods; the choices can be changed, and nothing is written until **Fill in the chosen values**. A value the food already has, a stored 0 included, is left alone. The page's note no longer says copied values are marked as estimates (they count as your edits since today's earlier change). [learn more...](#review-incoming)

<!--
```
Scope: web/backend.py (_build_compare_groups: per-cell "missing" = no stored value), compare.html (group button, data-missing / data-v on the fill radios, script), manual (Fill in nutrients from another food), README test count, tests/test_web.py.
Checked by hand in headless Chromium: water missing -> highest source chosen; stored 0 fat and own protein kept; Fill button enabled.
```
-->

**PROGRAM: NEW-PROBLEMS BOX LINKS EACH FOOD'S OWN CHECKLIST**

In Foods → 9's **New since your last check** box, each food's row now offers **On its page**, opening the food's page at **Everything to check on this food** (all its problems, each with its fix), above the existing link to its place in the full list below. The column is now headed **See it**. [learn more...](#new-problems)

<!--
```
Scope: food_cache_db_check.html (See it column: /food/<id>#food-problems for a row whose food is still cached), manual (#new-problems), tests/test_web.py.
Why: the list link lands on a folded list the user then has to open and search (owner, 2026-12-06).
```
-->

**PROGRAM: A BLANK TOTAL YIELD WEIGHT SHOWS THE INGREDIENTS' SUM**

On Edit Recipe, when **Total yield weight** is blank and every ingredient's weight is known, the box now shows those weights added up, with a note. Saving it unchanged stores nothing, so the weight keeps following the ingredients as they change (as it already did behind the scenes); a different figure you type, such as the weighed cooked dish, is kept.

<!--
```
Scope: web/backend.py (recipe_edit_get: weight_default from db.recipe_compute_weight when complete and no stated weight; recipe_edit_post: total_weight_default, a submitted weight equal to it in g is stored as None), recipe_edit.html, manual (serving weight section), README test count, tests/test_web.py.
Why not store it: recipe_serving_grams already falls back to the complete ingredient sum; a stored copy would go stale on the next ingredient change.
```
-->

**PROGRAM: NEW-PROBLEMS BOX SHOWS EACH FOOD'S USE, AND DELETES UNUSED FOODS**

Foods → 9's **New since your last check** box has two new columns: **Used in**, giving each food's count of recipes and meals (plus "pantry" if it's in your pantry), linked to the list of them, and a **Delete** button for a food used nowhere, which returns you to the box. A food still in use shows the button grayed out; a food already deleted says "deleted". [learn more...](#new-problems)

<!--
```
Scope: web/backend.py (_describe_problem_keys keeps fdc_id; food_cache_db_check_get adds use/gone per row from data_quality.usage_counts, older saved rows' id read from their /food/<id> url; food_cache_delete accepts return_to=/food/cache/db-check), food_cache_db_check.html, manual (#new-problems), tests/test_web.py.
```
-->

**PROGRAM: VALUES COPIED FROM ANOTHER FOOD ARE YOUR EDITS, NOT ESTIMATES**

A value you copy into a food from another food, scaled amino acids included, now counts as your own edit, just as if you'd typed it: a Refresh from USDA keeps it unless you tick USDA's figure, and a meal's Refresh from USDA no longer replaces copied amino acids. Copied calories or water are no longer described as calculated from protein, carbs and fat, and stay as copied when the food is next saved. "Estimated" now means only a figure NuMa works out from a food's own protein, carbs and fat: calories, and a drink's water. [learn more...](#review-incoming)

<!--
```
Scope: web/backend.py (review-incoming apply and fill-from-many no longer add estimated marks; meal_refresh_aa fills foods with no AA data only, no estimated-AA replacement), db.py (unmark_copied_estimates(), one-time startup step 'unmark-copied-estimates': keeps calories only while equal to 4/4/9, water only on a drink, drops every other mark, AA included), incoming_review.py docstring, README, manual (Workflow step 2, a similar food, Refresh's "Estimates give way", Option 2), tests/test_incoming_review.py, tests/test_web.py.
Root cause (reported 2026-12-06, raisins #2758980): copied calories were added to estimated_keys, which _calorie_check reads as a 4/4/9 estimate, so the food page's note called them calculated and the next save would have re-worked 299 kcal to ~333. Copied water had the same fault (food page's "water estimated by difference"). Owner's decision: copying is an edit, scaled amino acids too, so no refresh overwrites them unasked.
```
-->

**PROGRAM: TOP CONTRIBUTORS RENAMED TOP CONTRIBUTIONS BY NUTRITIONAL ELEMENT**

The table that ranks which foods supply a nutrient is now titled **Top contributions by nutritional element**, with its Rank by and Show menus on the line below the title. Page text and the manual use the new name; the side menus' entries keep the short one. [learn more...](#top-contributors)

<!--
```
Scope: web/templates/_top_contributors.html (heading on its own line; form and manual link in the row below), page text in meal/recipe/day templates, food_detail.html, settings.html; manual, README, comments. Unchanged: sb-toggle sidebar entries, the #top-contributors anchor, past changelog entries.
```
-->

**PROGRAM: COPY BUTTON FOR THE PAGE ID**

The Page ID at the foot of every page has a **Copy** button, for pasting it into a problem report or a message. [learn more...](#problem-report)

#### December 3 updates

**PROGRAM: ALT+/ OPENS THE COMMAND PALETTE; ITS LIST IN TWO PARTS**

Press Alt+/ (or Alt+Shift+K, or Ctrl+K) to open the command palette, and again to close it; Alt+/ works even with shortcuts turned off. The list now has two headed parts: **On this page**, the page's own shortcuts, then **Everywhere**, the menu pages and actions. cmgr and wmgr have the same palette and keys. [learn more...](#command-palette)

<!--
```
Scope: web/templates/base.html (palette: Alt+/ in the Ctrl+K listener, both toggling; render() builds two .palette-group headings, here / everywhere; page entries lose the "This page: " prefix, gain a "this page" tag), web/static/style.css (.palette-group), tests/e2e/test_command_palette_e2e.py (headings, Alt+/ open and close and with shortcuts off, Settings fits 1280x720), README and manual.
```
-->

## Release v2026-12-03-1346 — dated entries released in it

#### December 3 updates

**PROGRAM: A FOOD'S COMPLEMENT SUGGESTIONS COUNT ONLY ABSORBED PROTEIN**

On a food's page, every digestible complete protein (DCP) figure in the complement suggestions, from the starting figure to each amount's result, now counts only the protein your body absorbs, so the section starts from the same DCP the page shows. Some had counted unabsorbed protein too, putting them above it. [learn more...](#comp)

<!--
```
Food page (/food/{id}) and print view. complements.build_complement_display(): with base_food_name and no ingredients (only the food page passes base_food_name), the food goes to exact_dcp()/base_dcp() as a one-item list (was: near-gap case only), so all DCP figures come from diaas.meal_level_diaas, capped at absorbed protein. The flat fallbacks, protein × min(1, DIAAS), overcounted whenever the food's own scores passed 1.0 or a pooled DIAAS did: chickpea rotini started at 17.0 g against the page's 16.1 g. usda_nutrients.suggest_complements' booster step dcp is capped at P × base_tid + Q × X × d_comp for callers without ingredients. Tests: TestSingleFoodDcpCountsOnlyAbsorbed (test_complements.py).
```
-->

**PROGRAM: DIAAS BOOSTERS FOR A FOOD HELD BACK BY DIGESTIBILITY**

When a food has every amino acid in the right proportion but absorbs poorly, leaving one or two just short of the reference after digestion (buckwheat, for one), its page now lists more digestible proteins that bring the combination to DIAAS 1.00, as its protein note promises. It used to say "no complement needed", contradicting the note above it. [learn more...](#comp)

<!--
```
Food page (/food/{id}) and its print view. usda_nutrients.get_aa_gaps() takes threshold (default _MIN_GAP_SCORE); suggest_complements(boost_only=True): when no gap is under 0.95 but some are under 1.0, builds only diaas_improvers, target 1.0, keeping only foods whose pooled DIAAS reaches 1.0; no gap-closers or pairs. complements.build_complement_display(boost_near_gaps=True) returns no_gaps + near_gaps + gaps + diaas_improvers, and passes the base as a one-item ingredient list so DCP comes from exact_dcp() (capped at absorbed protein: 8.8 g for 100 g buckwheat, not 10.8 g). backend._food_complement_section passes the flag; meal/recipe/daily don't. Templates: food_detail.html near_gaps branch, new _complement_ignore_controls.html (the boosters' Ignore boxes need the Recalculate button, which sat only in the gap-closer branch), _protein_quality_note.html points to "the DIAAS boosters below" only when there are some, print.html lists the boosters. Tests: TestNearGapBoosters (test_complements.py), test_food_page_near_gap_shows_diaas_boosters (test_web.py).
```
-->

**PROGRAM: SEE WHERE A FOOD OR RECIPE IS USED**

A food's page and a recipe's page now show how many recipes and meals use it, such as "Used in 3 recipes · 12 meals". Click the count for a list of them, each linked to its own page; anything that uses it only through a recipe names that recipe. [learn more...](#used-in)

<!--
```
Analysis (not on the menu): /analysis/used-in?food=<fdc_id> | ?recipe=<id>. Files: db.py (item_uses), web/backend.py (_use_counts, analysis_used_in, food_detail and recipe_detail ctx["uses"]), web/templates/analysis_used_in.html, _used_in_count.html (included in food_detail.html and recipe_detail.html), tests/test_used_in.py. Recipes come from recipes_using_food() / recipe_and_ancestors(), so nesting at any depth counts; a meal counts if it logs the item or any of those recipes. Each entry's via lists the recipes it comes through (empty when direct). Read-only.
```
-->

#### December 2 updates

**PROGRAM: A STARTER FOOD NEWLY MARKED "NOT NEEDED" COUNTS AS IMPROVED**

When a new version's starter food comes marked "not needed" for a nutrient group, or with its calories confirmed right, Settings → 12 now offers it as improved even if its values haven't changed, and updating adds the mark to your copy. [learn more...](#starter-data)

<!--

```
Scope: numa_app/services/demo_data.py (starter_manifest/_manifest_food, diff_manifests, _relevant/_would_change, _food_differences, _mark_label); tests/test_demo_data.py. Food "ignores" stay out of the content hash (_item_hash) but the manifest entry now lists them as "marks"; diff_manifests reports a food improved when the new set adds a mark. Older manifests have no marks, so every marked food looks newly marked once: _relevant() now offers an improved food only when apply_improvements() would change the user's copy (a rewritten field differs, or a shipped mark is missing). preview_changes() trusts a release manifest whose content hash differs from the running set, and uses its marks when it doesn't. Settings shows a "Marked not needed (adds)" row. Prompted by the starter wine (174833), fixed only by marks, which a user on the Nov 29 set would otherwise never receive.
```

-->

**PROGRAM: THE SEVEN PARKED STARTER FOODS ARE BACK**

The wine, wild blueberries, dark chocolate chips, mayonnaise, strawberry jam and two Triscuit crackers held out of the last release are back in the starter set, with their missing data filled in or marked not needed. [learn more...](#starter-data)

<!--

```
Scope: numa_app/services/starter_data.json (make starter-data); docs/starter-data-fixes-2026-12-01.md marked resolved. Fixed in the curator database, renamed ** back to *, exported; test_shipped_starter_data_has_no_data_problems passes again.
```

-->

**PROGRAM: A FOOD'S PAGE SAYS WHAT YOU MARKED "NOT NEEDED"**

A food's page now shows the nutrient groups you marked not needed on their own line with a check mark, at the top of each Nutritional Analysis block you marked, and in Protein Quality, which no longer offers ways to fill in amino acids you said aren't needed. [learn more...](#data-completeness)

<!--

```
Scope: web/templates/food_detail.html; tests/test_data_completeness.py, tests/test_web.py. The "Marked not needed" text had been a small gray tail on the "No data for…" note. Now #not-needed-note (groups and single nutrients, each with Undo), a note under each marked section's heading, the DCP note, the protein summary card, and Protein Quality (.not-needed-aa, with Undo, in place of the "Try these in order" box) all say it.
```

-->

**PROGRAM: CHECKBOX LIMITS ARE ENFORCED WITH A MESSAGE**

Compare checkboxes (up to 8, or 7 beside a custom profile) and Nutrient Plot's nutrient boxes (up to 8) now refuse a tick past the limit, with a message in the page saying why. [learn more...](#compare-picks)

<!--

```
Scope: web/templates/base.html (Compare picks change handler), web/templates/nutrient_plot.html; tests/e2e/test_compare_picks_e2e.py, tests/e2e/test_nutrient_plot_e2e.py. Uses numaAlert (an in-page Bootstrap modal), never a browser pop-up, which a browser can block. Before, Compare used only the first 8 picks and Nutrient Plot silently dropped a ninth nutrient.
```

-->

**PROGRAM: ANNOTATE OPENS ON SKIP ANNOTATION**

The Annotate page now opens with the cursor on **Skip annotation**, so Enter leaves at once. [learn more...](#annotate)

<!--

```
Scope: web/templates/food_annotate.html (start-focus script); tests/e2e/test_annotate_skip_e2e.py, tests/test_web.py. Replaces the GI box / DIAAS-needed / Skip-for-now choice of starting focus.
```

-->

**PROGRAM: CSV IMPORT WARNINGS NAME THE ROW AS A SPREADSHEET SHOWS IT**

A warning from importing a food or recipe CSV file now names the row as your spreadsheet numbers it: the first food or recipe is row 2, under the header. It said row 1. [learn more...](#csv-transfer)

<!--

```
Scope: csv_import.parse_foods_csv() and recipe_csv.parse_recipes_csv() count rows from 2, as share_bundle.parse_bundle() already did; tests/test_recipe_csv.py TestRowNumbersMatchTheSpreadsheet. Found by recipe_csv's mutation survivors (enumerate(reader, 1) -> 2 survived: no test read a row number). Same round: TestImportSkipsOnlyWhatItMust, TestRecipeRecordsWhole, TestGroupRecipeRowsWhole, TestImportKeepsWhatItShould (an archived recipe of the same name is reused, description and ingredient notes kept).
```

-->

**PROGRAM: A REJECTED USDA KEY POINTS TO THE RIGHT SETTING**

When USDA rejects your API key, the message now says to check **Settings → 6. USDA API Key**; it named a "Settings → Advanced" that no longer exists. [learn more...](#usda-api-key)

<!--

```
Scope: usda_api._get() (401/403 reasons); README (two "Settings → Advanced settings" paths -> Settings → 4), a backend.py comment. Found by the group 2 mutation round's _get() survivors; tests/test_usda.py TestGet pins every message, the request (key, DEMO_KEY, User-Agent, timeout) and the demo-limit error.
```

-->

**PROGRAM: SHARED FILES CARRY GI AND DIAAS ESTIMATES**

A shared file now carries each food's glycemic index and DIAAS estimates, with where each came from, and its "GI not needed" mark. Bringing it in offers each one on its own row, yours beside the sender's, to take or leave. A GI from the 2021 international GI tables is never sent, since their license doesn't allow it; the review says so. [learn more...](#share-estimates)

<!--

```
Scope: numa_app/services/share_bundle.py (BUNDLE_COLUMNS + gi_estimate, gi_source, gi_withheld, diaas_estimate, diaas_source; _estimate_columns() through demo_data.shippable_gi(); GI_MARK "gi" in mark_keys(), read from and written to food_annotations.gi_no_prompt; ESTIMATES, _read_estimates(), estimate_rows in plan_import, _write_estimates() with SHARED_SOURCE for a sourceless value, seen_json["_estimates"]; a GI change counts toward "keep current values for meals before"); incoming_decisions.food_hash(estimates=) (unchanged hash without them); share_import.html (Estimates rows, withheld-GI notes); user-manual.md #csv-share (#share-estimates); README; tests/test_share_bundle.py (6). docs/next-cycle-2026-12.md item 1.
```

-->

**PROGRAM: SEX "OTHER" GETS THE MIDPOINT FOR EVERY TARGET**

With sex "other" in your profile, the targets for thiamin, riboflavin, niacin and (from 51) vitamin B6 are now halfway between the male and female values, as every other target already was: 1.15 mg, 1.2 mg, 15 mg and 1.6 mg. They had taken the female value. Days that follow your current profile are scored with the new targets at once. [learn more...](#rda)

<!--

```
Scope: profile.compute_rda() (thiamin, riboflavin, niacin, b6 at 51+); tests/test_profile.py (_dri_other: the midpoint everywhere; B6 boundary test adds "other"); user-manual.md minerals-and-vitamins table (the four * marks and their note gone). Owner's decision, 2026-12-02 (docs/next-cycle-2026-12.md): the stated reason, "the tables give nothing but male and female", held for every nutrient. B6 at 51+ was a fourth such row, found while making the change.
```

-->

## Release v2026-12-02-1945 — dated entries released in it

#### December 2 updates

**PROGRAM: "DID YOU MEAN" KNOWS THE USDA FOODS THAT COME WITH NUMA**

A misspelled search now gets a "Did you mean" suggestion from the USDA foods that come with NuMa too, such as **adzuki beans** for *adzukki beans*. Before, suggestions drew only on your own foods and the UK, Australian and French tables. [learn more...](#search-suggestions)

<!--

```
Scope: numa_app/services/search_suggest.py (_usda_tokens(): words of the loaded usda_local table, cached by table identity so tests that swap the table don't leak words; added to the static corpus, same 0.72 cutoff; about 1,400 words the three tables lack; 0.14 s to build once); user-manual.md #search-suggestions; README; tests/test_search_suggest.py (2). Found in the monthly check.
```

-->

**PROGRAM: A HEIGHT OF 5 FT 11.5 IN CAN BE ENTERED**

Your Profile's inches box takes up to 11.9; it stopped at 11, so a height such as 5 ft 11.5 in was refused. [learn more...](#profile-setup)

<!--

```
Scope: web/templates/settings.html (height_in max 11 -> 11.9, step 0.1 unchanged); tests/test_web.py (test_settings_height_takes_a_half_inch_at_eleven). Found while looking at profile.parse_height()'s mutation survivors: that function is used nowhere since the command line was removed (2026-08-04); the form has its own number boxes. Deleted then, with parse_weight() and their 22 tests (profile.py).
```

-->

**MANUAL: MONTHLY CHECK**

The manual now says correctly what your dietary preference hides: only what searches and suggestions offer, never a food you already have, and a search's own **show them for this search** button means there's no need to change the setting and back. The Recipes list's column guide describes its **Add to pantry** button (the Pantry column is gone), the what-if workflow mentions the calendar and the list of what you ate, and more sections are found by a manual search for everyday words. [learn more...](#diet)

<!--

```
Scope: user-manual.md: #diet ("It hides nothing you already have"), #ts-search-empty troubleshooting, Settings menu overview and Step 1 list (food searches only; code/barcode always found); Recipes column guide (Pantry column -> row buttons, ⚠ weight); Workflow 8 (calendar, eaten list, "Apply these changes for real…"); Archiving -> Foods → 10; tips list -> Share foods & recipes; "Print / save recipe" label; search terms: 61 lines pruned of words their own section already has, new lines on #color-coding and Volumes, update words on #home-page-tour; Last full audit. README-numa-documentation.md: Project Structure (11 templates added, _excluded_note, claude_fetch, usda_api descriptions), Route reference (count 142 -> 255; What-if, Share, Foods rich in, review/fill-from, Problems by food, pantry recipes, meal break-up, updates, problem report), Template reference (10 page templates; manual_frame.html replaces a manual.html that no longer existed; usda_local and offline-banner sections moved to Searching for a food), usda_api/usda sections (branded only, demo limit, line counts), Setup (no API key needed), Menu Structure (Foods rich in…), Test infrastructure (6 autouse fixtures). tests/test_profile.py: TestEveryTargetAgainstTheDris (4) and TestBoundariesMutationRound20261202 (5), from the profile.py mutation round (249 -> 106 survivors; README mutation log).
Method: the manual audit was change-driven (every behavior changed since the last audit, 2026-11-10, searched across the whole manual) plus mechanical checks of every menu path, bold interface label and shortcut; not a line-by-line read.
```

-->

**PROGRAM: SHARED FILES CARRY "NOT NEEDED" MARKS, AND CAN LEAVE PAST MEALS AS EATEN**

A shared file now carries each food's data check choices ("amino acids not needed", "these calories are right" and the like), and bringing it in offers each one on its own row beside the changed values, to take or leave. When you update a food you've already logged, you can keep its current values for meals before a date, as a USDA update of a food already lets you. And an older version of a food is never matched, by its number, to a different food of yours. [learn more...](#share-past-meals)

<!--

```
Scope: numa_app/services/share_bundle.py (BUNDLE_COLUMNS + "marks", mark_keys(), mark_label(), plan mark_rows / meal_items_before / today, apply_import marks + keep_before -> db.create_food_version, meal_items_kept; local_food_key and _clean_key never use an older version's id); incoming_decisions.food_hash(marks=) (unchanged hash with no marks); demo_data.starter_food_hash passes ignores; web/backend.py share page leaves out older versions; share_import.html (marks rows, keep-version box, result line); user-manual.md #csv-share (#share-past-meals, identity paragraph); README sharing section; tests/test_share_bundle.py (10).
Found in the sweep: older versions are numbered per install from -8,000,000,000, and were exported as food:<id>, so a recipient's import matched the sender's older Oats to its own older Milk (reproduced). Marks: only those the recipient lacks are offered (a recipient's own mark is never removed, as a value missing from the file isn't); remembered in seen_json["_marks"], so a turned-down mark isn't offered again unless a new one arrives. Keep-version: default unticked, as on Refresh.
```

-->

**PROGRAM: A SEARCH LANDS ON ITS RESULTS AGAIN ON ANALYZE PORTION AND CONVERT**

Running a search brings its results to the top of the window again on every page, Analyze Portion and Convert included, where since November 24 they could stop part way down. [learn more...](#search-keys)

<!--

```
Scope: web/templates/base.html (search-landing script: after the numa:search-rows swap, land again on the next tick, unless the page was scrolled since landing). Caught by tests/e2e/test_search_lands_on_results_e2e.py, failing since 5e000e4 (bundled USDA foods): the instant first render holds fewer rows than the full search, so on a short page the section could only rise part way; the full rows then made the page taller, and the swap restores the old scroll position. The e2e suite runs separately from the default pytest run, so this went unnoticed for a week.
```

-->

**MANUAL: WEEKLY SWEEP**

The Glossary's *API* and *SR* entries now say that USDA's SR Legacy and Foundation Foods come with NuMa and need no internet connection; only USDA's branded foods are looked up online. Searching the manual for everyday words such as *no connection*, *too many requests*, *meat-free*, *usable protein*, *pick dates* or *where used* now finds the right sections. The page framework NuMa is built with, Bootstrap, is updated to 5.3.9, a bug-fix release. [learn more...](#gloss-sr)

<!--

```
Scope: docs/updates-log-details.md (entries before Nov 18 pruned); user-manual.md Glossary (gloss-api, gloss-sr), search terms on #search-ranking, #food-search, #food-cache-web, #diet, #whatif, #ts-usda-slow, and a new line on #fooduse-recipes; README.md (offline: ~16,000 foods ship with the program; search follows the dietary preference; new Foods rich in… and Sharing lines; starter items between program updates; developer note on the demo key); web/static/vendor/bootstrap/ 5.3.8 -> 5.3.9 (released 2026-11-11: reduced-motion placeholder animations, carousel and ScrollSpy fixes, tooltip/popover text from data attributes kept literal); README-numa-documentation.md sweep item 3 version.
Items 1, 2, 7: nothing found; every entry since the last sweep has its tests. Link check: the only external URL new since the last sweep, footnote 67's jamda.com PROT-AGE paper, answers 403 to automated requests (publisher bot-blocking; check by hand). glycemicindex.com, flagged last sweep, answers 200 again.
Longer-cadence: monthly deep check due (README accuracy, full manual audit; last 2026-11-10) — not run in this sweep. Mutation rotation group 2 (data-source parsing) due 2026-12-05. Churn check: profile.py +12/-4 since the last sweep (protein target from 65), covered by test_protein_per_kg_rises_from_65, not yet mutation-tested.
Not fixed here: the seven starter foods failing test_shipped_starter_data_has_no_data_problems (docs/starter-data-fixes-2026-12-01.md).
```

-->

#### December 1 updates

**PROGRAM: ASK CLAUDE AI FROM FILL IN NUTRIENTS FROM ANOTHER FOOD**

When no food has the values to borrow, Fill in nutrients from another food now offers **Write a prompt for Claude AI** below its search. The prompt asks Claude for the nutrients this food is missing, or only its amino acids when you came for those; you review Claude's answer before anything is saved. [learn more...](#fetch)

<!--
```
Scope: Foods → a food → Fill in nutrients from another food (web/templates/food_fill_from.html); tests/test_web.py.

A form posting to the existing /food/cache/claude-fetch (fdc_id; group=aa when want=aa; back = this page with its q/want). Always shown, not only on an empty search: online results arrive after the page loads, and a close match may still lack the wanted values.
```
-->

**PROGRAM: UNSAVED PROFILE CHANGES ARE OFFERED A SAVE BEFORE ANOTHER SETTING IS SAVED**

If you type in Your Profile (Settings → 1) and then click another Save button on the Settings page, such as Dietary Preferences' Save preference, NuMa now asks whether to save your profile first; it then saves both. You can also go on without the profile changes, or go back to them. Every page with a "Data-entered safety" note now does the same. [learn more...](#profile-setup)

<!--
```
Scope: web/templates/base.html (leave guard), settings.html (profile form now data-leave-guard, with the Data-entered safety note), _failsafe_note.html (note wording); tests/e2e/test_settings_profile_guard_e2e.py, tests/test_web.py.

Reported from Windows as "saving a dietary preference wipes the profile". Reproduced in the Windows VM: the profile had been typed but never saved; section 3's form reloaded the page, which showed the saved (empty) profile. Not Windows-specific. The generic dirty tracker (numaDirtyGuard) clears every unsaved flag on any submit, so nothing warned. The leave guard now has a window-level bubble submit listener: when another form's submit (not already canceled by a page handler) would reload the page while a guarded form is dirty, it asks; OK checks validity, fetch()-POSTs the guarded form and, if that succeeds, resubmits the original form with its submitter (marked _numaConfirmed so a data-confirm question isn't repeated); Cancel offers "Save without them" or going back (re-checking numaDirtyGuard's flags).
```
-->

**PROGRAM: RUNNING DCP TOTAL BESIDE THE MEAL'S NAME IN THE CONTENTS SIDEBAR**

On a meal's page, the meal's name at the top of the Contents sidebar now shows the digestible complete protein (DCP) eaten so far, such as "all day — 78.5 g DCP", so it stays in view however far down the page you are. The Full Day page does the same for the whole day. [learn more...](#meal-detail)

<!--

```
Scope: web/templates/meal.html and meal_day.html (sb-page-title gains a span.sb-page-dcp with diaas.dcp_g when it is not None), web/static/style.css (.sb-page-dcp: normal weight, no wrap). Same figure as the Protein Summary card; updates on every reload, which every add/edit/remove does. Test: test_meal_and_day_sidebar_titles_show_the_running_dcp.
```

-->

#### November 30 updates

**PROGRAM: RECIPES IN MY PANTRY: EASIER TO ADD, AND A SERVING WEIGHT ASKED FOR**

My Pantry's Recipes on hand section used to vanish when empty, so nothing on the Pantry page showed that recipes can go there (the ways in were the recipe page's box, the Recipes list's Pantry column and the Pantry search). It is now always shown, with a "No recipes in your pantry yet" line when empty and an **Add a recipe** picker. Each recipe lists its serving (size as described, and grams) and its DCP per serving. A recipe in the pantry needs a serving weight, or complement suggestions can't say how much of it to eat: a recipe without one (no total yield weight, and not every ingredient weighed) is listed in a yellow note on the Pantry page, flagged under In My Pantry on its page, and shown as "⚠ weight" beside its pantry button on the Recipes list, appearing as soon as it's put in. Each links to the Total yield weight box on Edit Recipe. The Recipes list's Pantry column, whose header scrolled out of sight on a long list, is replaced by a button that labels itself on every row: **Add to pantry**, or **✓ In pantry** (green) once it's there, the first of the buttons at the end of each row. Clicking it saves at once and flips the button.

<!--

```
Scope: web/backend.py (_pantry_recipe_rows, POST /pantry/recipes/add, recipe_set_on_hand JSON warning/fix_url, _NO_SERVING_WEIGHT, recipe_detail pantry_no_weight, recipes_list pantry_no_weight); pantry.html Recipes on hand; recipe_detail.html; recipes.html (Pantry column replaced by a js-row-pantry "Add to pantry"/"✓ In pantry" button, first in the row actions); recipe_edit.html id="total_weight"; base.html js-row-pantry flips the button from the reply's on_hand and shows data.warning; recipe_set_on_hand's JSON adds on_hand. Tests: test_web.py test_pantry_recipe_picker_and_serving_weight_prompt, test_recipe_in_pantry_from_its_page_list_and_pantry updated.
```

-->

**PROGRAM: DCP PER 100 G IN THE FOOD LISTS; DIAAS FROM THE FOOD'S OWN AMINO ACIDS**

Food Cache, My Pantry and Archived gain a **DCP per 100 g** column, and can be sorted by it, most first, to find the best protein sources. Their DIAAS column used to show a saved annotation or else a value matched from a reference table by the food's name, even for foods with amino acid data; on the owner's data that differed from NuMa's own computed DIAAS by more than 0.15 for 51 of 176 such foods (raw spinach 0.52 shown, 0.95 computed). Both columns now come from the food's own amino acid data whenever it has some, computed exactly as a meal containing 100 g of it would be, so the lists agree with meal pages. A food with no amino acid data gets an estimate, flagged ★ (your saved DIAAS estimate) or "est." (the reference table), with an explanatory note under the table and in each cell's tooltip; its DCP is protein × DIAAS, and meal and day totals never count it. Computed on each page load (about 0.05 ms a food), not stored.

<!--

```
Scope: numa_app/services/food_protein.py (new); web/backend.py (_food_cache_rows, pantry_get, "dcp" sort key); web/templates/_protein_cells.html (new), food_cache.html (colspan 13), pantry.html. Tests: tests/test_food_protein.py (new), test_web.py test_food_lists_show_diaas_and_dcp_flagging_estimates.
```

-->

**MANUAL: FINDING A FOOTNOTE AND GETTING BACK**

A new paragraph in How to read this manual, "Footnotes, and getting back from one", tells a new reader what the raised numbers are, that the notes all sit at the end of the manual, and that **← Back one step** (Alt+←) in the yellow bar returns to the exact sentence; many readers don't know their browser's back button. It warns that a note cited in several places has one identical ↩ arrow per citation, so ↩ may lead to the wrong place. Getting back to where you were (Part 4 J) points to it.

<!--

```
Scope: user-manual.md only (#footnotes-howto in How to read this manual; #manual-back cross-reference; search terms). Checked in user-manual.html: Python-Markdown's footnotes extension gives a note cited N times N backrefs (fn:16 has 12).
```

-->

**MANUAL: ESSENTIAL AND INDISPENSABLE AMINO ACIDS: ONE THING, TWO NAMES**

The Glossary gains *Essential amino acid* (the main entry: the nine, why they matter, and a "Two names, one thing" note) and *Indispensable amino acid* (a short entry pointing to it, explaining the term is the FAO's and the "I" in DIAAS). The EAA and IAA entries now just expand the abbreviation and link to these. Every mention of "essential amino acid(s)" in the manual (about 35) now links to the main entry, including the former links to the Essential Amino Acids section, and the mentions of "indispensable amino acids" link to theirs. Left as they were: DIAAS's full name, "non-essential", section-title links, search-terms lines, and quotations in the notes.

<!--

```
Scope: user-manual.md only (Glossary, DIAAS terminology note, Table I-2 caption, link retargeting).
```

-->

**MANUAL: AMINO ACID DEFINED; DIAAS AND DCP SHOWN WITH A WORKED EXAMPLE**

A new Glossary entry, *Amino acid*, explains the term for a reader with no science background (building blocks of protein, beads on a string, nine that must come from food), and Part 2 B now opens its protein paragraph with the same short explanation. Every prose mention of "amino acid(s)" in the manual now links to the Glossary entry; headings, code blocks, button names, quoted messages and the phrase "limiting amino acid" are left as they were. Part 2 B also gains a worked example: 2 tablespoons of peanut butter and ½ cup of black beans, each about 7.6 g of protein, give 3.5 g and 6.1 g of DCP; it explains that DIAAS grades protein quality while DCP is an amount, and that the two together give 10.4 g, not 9.6 g. Four passages that disagreed with NuMa's own calculation were corrected to match it: Part 2 D's peanut butter figures (now 6.7 g digested, 3.5 g complete); the Step 2 formula under Limiting-Amino-Acid Scoring (DCP = food protein × min(DIAAS, 1.0), never more than digestible protein, not digestible protein × DIAAS, which counted digestibility twice); the DIAAS table's beans, lentils and chickpeas row (0.7–0.9, from NuMa's figures for the starter legumes, was 0.5–0.7); and the DCP-cap section's claim that a single food's DIAAS never exceeds its digestibility (black beans do).

<!--

```
Scope: user-manual.md only (Part 2 B, Glossary, ~290 link insertions). Figures from diaas.meal_level_diaas on the starter foods "* Peanut butter, creamy" (32 g) and "* Beans, black, mature seeds, cooked, boiled, with salt" (86 g).
```

-->

**PROGRAM: CLAUDE REPLIES WITH NO FOOD ID ARE NO LONGER SKIPPED**

When Claude AI's reply leaves out a food's ID, the import review now asks which food it is instead of skipping it with "missing/invalid 'fdc_id'". The Code column shows a menu of your foods whose names match, plus "a new custom food", with the likeliest already chosen. The prompt now also tells Claude to copy each food's ID exactly, minus sign included. [learn more...](#import-no-id)

<!--

```
Scope: numa_app/services/claude_fetch.py (prompt rule 7b + Foods-list header; validate_block keeps a block with no usable fdc_id as fdc_id None; _looks_like_food for the bare-JSON fallback; _name_words/_GENERIC_WORDS, id_candidates, resolve_missing_ids; plan_import/_annotation_plan guard None; import_foods creates a new custom food via next_user_drafted_fdc_id for "new"), web/backend.py (claude-import POST: assign form list, resolve_missing_ids, review rows pos/id_choices/id_choice, any_no_id; impact targets skip None), claude_import.html (table inside the confirm form; Code-cell menu re-reviews on change via requestSubmit; replace kept on confirm), tests (test_claude_fetch.py, test_web.py), manual #import-no-id, README Claude fetch section.
Cause: custom foods have negative ids; Claude, seeing -12 in the Foods list, sent "fdc_id": null and the block was skipped. Matching: exact name, else at least half the cached name's distinctive words in the reply's name; default only on exact or full-word match, else new; ties go to custom foods, then emptiest.
```

-->

#### November 29 updates

**MANUAL: A FOOD NO DATABASE HAS: ASKING CLAUDE AI FOR THE WHOLE PROFILE**

The manual now gives step-by-step instructions for a food none of NuMa's databases has: create a custom food with just its name, have NuMa write the request to Claude AI for its whole nutrient profile, then review and import the answer. It also warns to make sure the name and Claude's figures agree on whether the food is dry or cooked. [learn more...](#custom-food-from-claude)

<!--

```
Scope: user-manual.md, Part 4 Foods → Custom food profiles (new ##### subsection #custom-food-from-claude, before Dietary supplements); pointer line added to Workflow 5 (#wf-unknown-food). No program change.
```

-->

**PROGRAM: NEW STARTER FOODS WITHOUT A PROGRAM UPDATE**

New starter foods and recipes can now arrive between program updates. When a newer set would give you something, the home page shows **NEW STARTER FOODS AVAILABLE** and says what it adds; **Get the new starter foods** downloads it after a safety check, and you then choose what you want in Settings → 12, as after an update. Nothing in your data changes on its own. Settings → 12 says which starter set is in use. [learn more...](#starter-updates)

<!--

```
Scope: numa_app/services/starter_update.py (new), demo_data.py (validate_starter_set, write_starter_file, activate_best_set, ACTIVE, STARTER_FORMAT), scripts/publish_starter_data.py (new), make upload-starter, export/refresh_starter_data.py, web/backend.py (home banner, POST /starter-update-now, /starter-update/ack-banner, Check for updates now), home.html, settings.html, starter_data.json (+format, +stamp), tests/test_starter_update.py.
Same pattern and key as manual_update.py: a rolling "starter-latest" prerelease holding starter_data.json + a signed manifest (stamp, starter_format, sha256, size, per-item summary). A downloaded set is active only in the packaged program, while it re-verifies, passes the content check (format, structure, known nutrient keys, empty pantry, shareable GI only) and is newer than the built-in set; the swap needs no restart because every caller reads demo_data.DEMO_FOODS by attribute. From there the existing per-version change tracking lists its new and improved items. The NEW STARTER ITEMS notice now reads "NuMa's starter set has changed" rather than "This version of NuMa".
```

-->

## Release v2026-11-29-1911 — dated entries released in it

#### November 28 updates

**PROGRAM: FOOD AND RECIPE USE IN MEALS CAN KEEP RECIPES WHOLE; BOTH FOOD USE PAGES RENAMED**

Food Use in Meals and Food Use in Recipes are now called Food and Recipe Use in Meals and Food and Recipe Use in Recipes, since both list recipes as well as foods. Food and Recipe Use in Meals has a new **Recipes:** choice. **Broken into their foods** (the default, as before) counts a logged recipe as itself and as every food and sub-recipe in it. **Kept whole** lists only what you logged on each meal, so a recipe counts as a dish and nothing inside it is listed. [learn more...](#fooduse-whole-recipes)

<!--

```
Scope: Analysis → 2; db.meal_expand_food_items(expand=False), web/backend.py (analysis_food_use whole_recipes query param, skips the "eaten inside" annotation when on; analysis_food_use_substitute + _food_use_back carry it), analysis_food_use.html (radio pair, every self-link and the change form's hidden field, heading note, footer note), renamed labels in analysis_food_use*.html, base.html, _replace_picker.html, meal.html, user-manual.md (not What's new), README; tests/test_web.py (test_food_use_whole_recipes_lists_only_logged_items).
Anchors #fooduse / #fooduse-recipes unchanged so old links work; new #fooduse-whole-recipes. Prompted by wanting to see which days one recipe (R85) was eaten: that already worked via the code in the name filter; the gap was the label and a whole-recipes view.
```

-->

**PROGRAM: HIGHER DAILY PROTEIN TARGET FROM AGE 65**

From age 65 your daily protein target follows the PROT-AGE Study Group's advice for older people: 1.0 g per kg of body weight if you're sedentary or lightly active, 1.2 g if moderately active, 1.5 g if active or very active. Settings → 1 Your Profile has a new table showing how the targets of four example people (women and men aged 45 and 75) differ. [learn more...](#profile-examples)

<!--

```
Scope: profile.py (compute_rda protein, new PROTEIN_OLDER_ADULT_AGE = 65, matching protein_per_meal.OLDER_ADULT_AGE), tests/test_profile.py (test_protein_per_kg_rises_from_65, 5 cases), user-manual.md (#profile-examples table, #goals protein block, Part 7 protein paragraph, PROT-AGE glossary), README (compute_rda line, test count).
Under 65 unchanged (0.8 / 1.0 / 1.2 g/kg). PROT-AGE (Bauer et al. 2013, [^67]): >= 1.0-1.2 g/kg/day for older people, 1.2-1.5 g/kg for the active; NuMa takes 1.0 / 1.2 / 1.5 by activity band. Days following the current profile re-score at once; pinned days keep their snapshot.
```

-->

**PROGRAM: PICK THE REPLACEMENT FROM THE TABLE ON THE FOOD USE PAGES**

On Food Use in Meals and Food Use in Recipes, a new **Replace with** column lets you tick the replacement in the table, just as you tick the item to replace: its code goes into **Replacement (code)**, so there's no need to search for it by name. [learn more...](#fooduse-substitute)

<!--

```
Scope: Analysis → Food Use in Meals, Food Use in Recipes; web/templates/_replace_picker.html (with_header, with_cell, script), analysis_food_use.html, analysis_food_use_recipes.html, tests/test_web.py.
Every row with a code (not a deleted recipe) gets a js-replace-with tick-box, including items eaten only inside recipes, which can't be replaced but can be the replacement. Ticking one fills new_code and the search box like a search pick; unticking clears them; typing a code or picking from the search ticks the matching row; one at a time. On Food Use in Meals the column is headed "Add this" for Add and hidden for Remove. After an error, the returned new_code ticks its row. The Food column got min-width 13rem and Meal IDs went 24rem → 18rem, since the extra column had squeezed Food to about 90 px.
```

-->

**PROGRAM: RESTART NUMA NOW NO LONGER CRASHES THE WINDOW OR LEAVES NUMA STOPPED**

**Restart NuMa now** brings NuMa back reliably, however NuMa was started, and what the restart reports is kept in `numa-restart.log` in the data folder. [learn more...](#error-log)

<!--

```
Scope: web/backend.py (_schedule_restart, _open_restart_log, _restart_log_path), web/launcher.py (_DETACHED, --replace), web/launch-web.sh, tests/test_web.py, tests/test_launcher.py, tests/conftest.py.
Root cause, as far as found: the Chromium app window and the restarted launcher shared the session/process group NuMa was started in. The snap Chromium crashes on SIGHUP (SIGTRAP core dump, same stack as the 2026-11-22, -27 and -28 dumps; reproduced by sending SIGHUP to a test Chromium; SIGTERM exits cleanly), and each time no server came back on port 8000. What sent the hang-up was not identified: the owner starts NuMa only from the menu (launch-web.sh), where a restart worked live on 2026-11-28, yet that day's failing server had written nothing to web-server.log (a Dropbox swap of the log is one possibility). A related flaw, fixed too: started with a terminal on stdin, the restarted launcher blocked on an unseen input("Kill the existing process and restart?").
Fix: browsers start with start_new_session=True and stdin DEVNULL (CREATE_NEW_PROCESS_GROUP on Windows); the restarted launcher gets its own session, stdin DEVNULL, --replace (never prompts), and output appended to numa-restart.log (rotated at 1 MB). launch-web.sh keeps the previous web-server.log as web-server.log.1, so relaunching after a failure no longer wipes the evidence.
```

-->

**PROGRAM: ONE CLAUDE AI PROMPT FOR BOTH GI AND DIAAS ON THE ANNOTATE PAGE**

The top of a food's Annotate page form has an **Ask Claude AI for both GI and DIAAS** button, beside **Skip annotation**. It opens one ready-made prompt asking Claude for the food's glycemic index and its DIAAS together, instead of one prompt from under each box. Not shown when GI data is turned off in Settings. [learn more...](#annotate)

<!--
```
Scope: web/templates/food_annotate.html (new both-claude-form posting gi_only=1 + diaas_only=1; button #both-claude-btn in the Skip annotation row, hidden when gi_opt_out); web/backend.py food_cache_claude_fetch: both flags -> ann_wanted ["gi","diaas"], new both_only context flag (diaas_only now excludes gi_only); web/templates/claude_fetch.html: heading, explanation and back link for both_only, GI/DIAAS toggle hidden. Test: test_claude_fetch_gi_and_diaas_together.
```
-->

#### November 27 updates

**PROGRAM: COMPLEMENT SUGGESTION TABLES SHOW % OF THE DAILY DCP GOAL**

Each graduated table of protein complement suggestions, on a food's, meal's or recipe's page, now ends with a **% daily DCP goal** column: the DCP achieved at that amount as a share of your daily DCP goal (your profile's protein target, or the standard 56 g adult figure without a profile). [learn more...](#comp)

<!--
```
Scope: web/templates/_dcp_goal_pct.html (new; head/cell macros), food_detail.html, meal.html, recipe_detail.html (graduated tables; rightmost, after recipe's optional Single serving DCP); web/backend.py food detail context gains protein_adequacy (unscaled rda, so the daily goal). Goal is _protein_adequacy()'s target; header title names it. Test: test_complement_graduated_table_shows_daily_dcp_goal_column.
```
-->

#### November 26 updates

**PROGRAM: HELP WITH A MISSING DIAAS ON THE ANNOTATE PAGE, AND A PLAIN STEP-BY-STEP METHOD IN THE MANUAL**

Under the DIAAS box on a food's Annotate page, **give me a prompt asking Claude AI** writes a request asking Claude to find the food's DIAAS, or estimate it from the food's protein sources, as the GI box's link already did for GI. The manual's DIAAS estimating section is rewritten as five plain steps: check whether the food needs a DIAAS at all, find its protein sources on the ingredients list, look each up in a longer table, combine them, and save. [learn more...](#diaas-estimate-table)

<!--
```
Foods > Annotate a Food > a food. web/templates/food_annotate.html: hidden #diaas-claude-form (diaas_only=1) beside #gi-claude-form; DIAAS note reworded, with the link. web/backend.py food_cache_claude_fetch(): new diaas_only form field, the DIAAS counterpart of gi_only (asks for the DIAAS alone, even when one is saved). claude_fetch.html: heading and intro for diaas_only; GI/DIAAS options form hidden for it. claude_fetch.py _ANNOTATION_RULE: extra line telling Claude to weight a mixed food's protein sources by protein share and show the arithmetic. user-manual.md #diaas-estimate-table rewritten (anchor kept; title "Finding a DIAAS for a food, step by step"); table extended with dairy, egg, meat, beans, rice, nuts, corn as ranges. Test: test_claude_fetch_diaas_only.
```
-->

**PROGRAM: SKIP ANNOTATION BUTTON AT THE TOP OF THE ANNOTATE PAGE**

A food's Annotate page now has a Skip annotation button at the top of its form: it leaves without saving anything, back where you came from (or to the list of foods), so you don't have to scroll down past the GI lookup to the buttons at the bottom. [learn more...](#annotate)

<!--
```
Foods > Annotate a Food > a food. web/templates/food_annotate.html: link #skip-annotation-btn at the top of the card body, href = next or /food/annotate; the form's leave guard still warns about unsaved edits. Test: test_annotation_page_has_skip_annotation_at_top.
```
-->

---

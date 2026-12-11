# NutriMagnus — Nutritional Analysis for Individuals and Families

**NutriMagnus ("nutrition wizard")** is a free, open-source nutritional analysis program for individuals and families — with particular depth for people eating plant-based diets.

It analyzes individual foods, recipes, and full daily meals using data from the USDA FoodData Central database (300,000+ foods) and Open Food Facts (millions of packaged products worldwide), as well as 4 other international data sources, plus several more that are internal to the program. No subscription or account is needed for any of this access. About 16,000 foods ship with the program (USDA's SR Legacy and Foundation Foods, and the UK, Australian and French tables), so they can be searched with no internet connection. The online sources (USDA's branded foods, Open Food Facts, the Canadian Nutrient File) need one the first time a food is looked up; anything already looked up is cached locally and works offline from then on.

---

## Disclaimer

NutriMagnus is an informational tool only. It is not a substitute for advice from a qualified dietitian, physician, or other healthcare professional. Nutritional needs vary by individual — always consult a professional before making significant dietary changes. Use of this software is entirely at your own risk.

---

## Who it's for

Anyone who wants to understand what they're actually eating — especially people on plant-based diets, where standard nutrition tools fall short on protein quality analysis.

---

## Key features

- **Food search** — search six nutrition databases from five countries (USDA FoodData Central, Open Food Facts, the Canadian Nutrient File, and the UK, Australian, and French national food composition tables); view detailed macro and micronutrient profiles; searches follow your dietary preference (vegetarian or plant-based), with one click to see what it hid
- **Portion analysis** — analyze any quantity of any food against your personal RDA targets
- **Recipes** — build, save, and fully analyze recipes; develop them interactively with live nutritional feedback
- **Meal logging** — log meals by date; view and analyze what you ate; daily nutrition summary, or totals for any date range or chosen meals
- **Protein completeness (DIAAS)** — see not just how much protein a food contains, but how much your body can actually use, adjusted for digestibility and amino acid balance
- **Complement suggestions** — NutriMagnus identifies which essential amino acids are missing and suggests specific foods — drawn from your personal pantry first — to fill the gap, each within a realistic most-per-meal amount
- **Protein per meal** — see whether each meal carries the amount of usable protein research recommends for muscle, personalized from your weight and age, and how many of a day's meals reached it
- **Water tracking** — water from everything you log, split into water from drinks and water from food, against daily goals from the IOM or EFSA, with an older-adult drinks minimum and an optional clinician's fluid limit
- **Supplements** — mark a food as a supplement and it reads per tablet, weighs nothing, and every nutrient table shows how much of each nutrient came from supplements
- **Oxalate tracking** — flags high-oxalate foods with practical notes (relevant for kidney stone risk and calcium absorption)
- **Multiple user profiles** — different RDA targets for different household members (age, sex, weight, activity level)
- **Personalized nutrient targets** — set a custom "optimal" target above the standard RDA for any nutrient (e.g. higher Vitamin D for older adults), and custom max limits that warn you as you approach them
- **Personal pantry** — keep a list of the foods you have on hand, and batches of recipes you've made; the complement advisor draws from it first
- **Glycemic load tracking** — see the glycemic load of foods, recipes, full meals and whole days (a day judged on the daily scale, not the per-meal one), with an estimated GI for meals and recipes; set an optional daily target, plot daily glycemic load over time, or average it across 7, 14 or 30 days; get lower-GI swap suggestions from your own foods
- **Glycemic index lookup** — search the published GI reference tables by food name, for normal or impaired glucose tolerance, and attach a value to any food in one click. The 2008 edition (~2,500 entries) is built in; the 2021 edition (over 4,000 foods) can be added from Settings in a few clicks — its license doesn't allow it to ship with the program
- **Nutrient trends over time** — average your intake over 7, 14, or 30 days, or plot any nutrient across your logged days, to catch a chronic shortfall a single day's numbers would hide
- **Foods rich in…** — pick any nutrient and see the foods highest in it, per 100 kcal or per 100 g, from your own foods and the roughly 16,000 that ship with the program, filtered to your dietary preference
- **Sharing foods and recipes** — save any mix of foods and recipes as one file for someone else, who sees what it holds and chooses, item by item, what to take; or move them by CSV and edit them in a spreadsheet
- **Archive** — hide a food, pantry entry, or recipe you're not currently using without deleting it
- **Side-by-side comparison** — compare up to 8 foods and/or recipes at once, in any mix, nutrient by nutrient; jump in directly from any search or list page
- **Food use analysis** — see how often a food shows up across your logged meals or saved recipes, and replace it, remove it, or add another food alongside it across those meals in one step, on every date or just the dates you pick
- **Data checks** — one page lists every problem in your food data, with a fix beside each: broken references, missing nutrient groups, missing or implausible calories, impossible values, recipe and meal amounts that no longer match a food's portions, duplicate foods, and old USDA copies; after a fix, NutriMagnus shows which recipes and meals changed and by how much, and the Home page says when new problems turn up
- **What-if analysis** — see how removing, adding, replacing or cutting down a food would change your daily nutrition over a set of days, or a recipe's nutrition per serving, before changing anything; save a scenario, download the results, and apply any of those changes for real when you're ready
- **Printable reports** — generate a print/PDF-ready report for any food, recipe, meal, or full day, with a checkbox choice of which sections to include; save a recipe's as a web page or Markdown file
- **Recipe translation for printing** — translate a recipe's name, description, instructions, and ingredients into another language (via an AI chat tool of your choice) and print the result, with the English original kept alongside translated units
- **Starter foods and recipes** — a new install comes with a set of starter foods and recipes to explore, and a setup checklist to walk you through first-time setup; each update says which starter items it adds or improves and lets you choose which to take; new starter items can also arrive between program updates; nothing is changed without your say-so
- **Runs like a desktop program** — opens in its own window, with its own icon and no browser tabs or address bar (with Chrome, Chromium, Brave, Edge or Vivaldi installed; otherwise in a normal browser tab), and Ctrl+Q quits it
- **Keyboard-friendly** — keyboard shortcuts throughout, and Alt+/ opens a list of every page and shortcut that you filter by typing
- **Extensive built-in help** — "Learn more" links throughout the app jump straight to the relevant section of the full User Manual, built in and readable without leaving the app; a button on every page makes a problem report about it, ready to send

---

## Download

**Linux (Ubuntu):** Download the latest release from the [Releases page](https://github.com/tom-cloyd/NutriMagnus/releases). Built and tested on Ubuntu 24.04 LTS; it should run on most other modern Linux distros too, but only Ubuntu is verified. If the prebuilt binary doesn't run on yours, see [For developers](#for-developers) below to run it from source instead.

**Windows:** Download `nutrimagnus.exe` from the same [Releases page](https://github.com/tom-cloyd/NutriMagnus/releases).

A User Manual is built into the app — open it anytime from the nav bar, or follow a "Learn more" link from the relevant page.

**Want to know when a new version ships?** Click **Watch → Custom → Releases** at the top of this page — GitHub will notify you directly, and it's the only way to hear about updates without checking back yourself.

---

## For developers

Built with Python 3.12, FastAPI, and SQLite. No external services or API keys required for basic use — food search works out of the box: most foods ship with the program, and USDA's branded foods are searched online on a shared USDA demo key; add your own free key in Settings for higher rate limits.

```bash
git clone https://github.com/tom-cloyd/NutriMagnus
cd NutriMagnus
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python web/launcher.py
```

Full architecture documentation: [README-numa-documentation.md](README-numa-documentation.md)

---

## License

Copyright © 2026 Tom Cloyd. Released under the [PolyForm Noncommercial License 1.0.0](LICENSE) — free to use and modify; commercial use prohibited.

VERSION = "2026-12-08:0904"

# RELEASE_VERSION is the human-facing SemVer identifier (MAJOR.MINOR.PATCH,
# optionally with a -rc.N/-beta.N/-alpha.N pre-release suffix) shown to users
# alongside the VERSION build stamp above. It's purely a display label —
# release tagging and the update-available check both key off VERSION (the
# build timestamp), not this, so bumping it doesn't affect either. The
# -rc.N/-beta.N/-alpha.N counter advances only when an actual release is cut
# (decided 2026-09-21 -- previously scripts/bump_version.py auto-incremented
# it on every dev-session bump, which drifted it away from the real release
# count); bump the MAJOR.MINOR.PATCH part by hand only for a deliberate
# milestone (e.g. reaching 1.0.0).
RELEASE_VERSION = "0.1.0-rc.33"

# A short, plain-language note shown next to VERSION on the home page and
# used to describe this build in the update-available banner (see
# numa_app/services/update_check.py). Hand-updated at the same time as
# VERSION, alongside the changelog entry it summarizes — pick
# whichever of these best matches that entry's size, or write a short one
# of your own in the same spirit. Don't point readers at "the manual" or
# "the top of the manual" here — home.html already appends its own link to
# the manual's What's new section right after this note, so the note itself only
# needs to describe the change, not say where to read more:
#   "minor problem fixes"
#   "minor function added or improved"
#   "significant improvements implemented"
# Once the note grows past a sentence or two, write it in two parts:
# "SUMMARY:" then a short bulleted list of the most important changes, one
# "* " bullet per line, then "DETAILS: <the full note>" on one line. Copy it
# into the manual's "Version overview:" as is (docs/claude/changelog.md).
# The labels are in capitals. Each time the details change, re-check the
# summary against them: every claim must still be true and must not
# overstate the details.
NEW_VERSION_NOTE = (
    "SUMMARY:\n"
    "* Alt+/ opens the command palette too, as in cmgr and wmgr, and the palette now shows this page's commands and everything else under two headings\n"
    "* Values you copy into a food from another food, amino acids included, now count as your edits: a USDA refresh keeps them unless you choose USDA's\n"
    "* Calories or water copied from another food are no longer called estimated, or recalculated on the next save\n"
    "* The Top Contributors table is now called Top contributions by nutritional element\n"
    "* The New since your last check box shows each food's recipe and meal count, with Delete for a food used nowhere\n"
    "* On Edit Recipe, a blank Total yield weight shows the ingredients' weights added up, and keeps following them if saved unchanged\n"
    "* The New since your last check box links each food's own page, where all its problems and their fixes are together\n"
    "* When filling in a food from Compare, each nutrient group can choose the highest value among the other foods for every nutrient the food is missing\n"
    "* Compare's fill mode shows each food's GI and DIAAS, so they can be copied across too\n"
    "* Moving an ingredient up or down on Edit Recipe no longer makes the page jump\n"
    "* Each item in a meal's Items list can be moved or copied to another meal, chosen from a list of recent meals\n"
    "* A meal page's sidebar opens with the day's DCP when the day has other meals\n"
    "DETAILS: Alt+/ opens the command palette (as do Alt+Shift+K and Ctrl+K), and pressing it again closes it; like Ctrl+K it works with the Alt+Shift shortcuts turned off. The palette's list now comes in two parts under headings: On this page (the page's own shortcuts, which used to be marked \"This page:\") and Everywhere (menu pages, the manual's keyboard section, the Disclaimer and Quit). cmgr and wmgr have the same palette, keys and headings. Values copied into a food from another food (Fill in nutrients from another food, or picked in Compare) now count as your own edits, as if typed, scaled amino acids included; they used to be marked estimated, so a USDA refresh ticked its figures over them and a meal's Refresh from USDA replaced copied amino acids without asking. Now both keep them, the food's Refresh offering USDA's differing figures unticked. Copied calories or water had been described on the food's page as calculated from protein, carbs and fat, and the next save of the food would have recalculated them (copied raisin calories of 299 kcal would have become about 333). \"Estimated\" now means only what NuMa works out from a food's own protein, carbs and fat: calories, and a drink's water. A one-time step at startup takes the old marks off foods copied into before. The table that ranks which foods supply a nutrient is now called Top contributions by nutritional element, with its Rank by and Show menus on the line below the title; the manual and page text use the new name. The footer's Page ID has a Copy button. Foods → 9's New since your last check box shows how many recipes and meals each food is used in (and pantry, if there), linked to the list of them, and a Delete button for a food used nowhere, which comes back to the box; one in use has the button grayed out. On Edit Recipe, a blank Total yield weight is filled in with the ingredients' weights added up when every ingredient has one, with a note; saved unchanged it isn't stored, so it keeps following the ingredients (the figure NuMa already used for a recipe with no stated weight), while a different figure, such as the weighed cooked dish, is kept. Each food in the New since your last check box also has On its page, opening the food's page at Everything to check on this food, where all its problems are listed with their fixes; the link to its place in the full list stays beneath it. In Compare's fill mode, each nutrient group's heading has Choose the highest for its missing values: for each nutrient in the group the food has no value for (a stored 0 counts as a value), it chooses the highest among the other foods, to review before Fill in the chosen values; the page's note no longer says copied values are marked as estimates. The fill-mode table also ends with a GI and DIAAS group, for the foods that have them: a pick is saved as the food's own GI or DIAAS figure, its source naming the food copied from; DIAAS is shown as NuMa uses it (own amino acids, else the saved figure, else the table), and can't be picked for a food whose DIAAS comes from its own amino acids. On Edit Recipe, an ingredient's up and down arrows now save the move in the background and swap the rows in place, instead of reloading the page (which jumped to the Ingredients section and back); nothing scrolls, and the clicked arrow keeps the focus. Each row of a meal's Items list, in every view, has Move to meal and Copy to meal (a row standing for several logged items moves or copies them all), opening a list of recent meals, latest first, six showing and the rest by scrolling; a move takes the item to that meal, a copy adds one there at the same amount and note while this meal keeps its own, and the page says which, linking the other meal. On a meal's page, when the day has other meals, the Contents sidebar now opens with the day's DCP (the Full Day page's figure, the day's foods pooled), linking that page. An amount entered as a clean fraction of a cup, tablespoon or teaspoon now shows in that unit: 1/4 c had come out as 3 T + 3 t, because a quarter cup worked out in milliliters fell a hair under where cups begin. An amount entered in grams no longer gets a note like (3.46 125g) when the food's only saved portion is just a weight from its label (such as an Open Food Facts serving size); the note now appears only when it adds a kitchen measure, such as (1.83 cup)."
)


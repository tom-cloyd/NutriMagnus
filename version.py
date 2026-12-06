VERSION = "2026-12-06:1430"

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
    "DETAILS: Alt+/ opens the command palette (as do Alt+Shift+K and Ctrl+K), and pressing it again closes it; like Ctrl+K it works with the Alt+Shift shortcuts turned off. The palette's list now comes in two parts under headings: On this page (the page's own shortcuts, which used to be marked \"This page:\") and Everywhere (menu pages, the manual's keyboard section, the Disclaimer and Quit). cmgr and wmgr have the same palette, keys and headings. Values copied into a food from another food (Fill in nutrients from another food, or picked in Compare) now count as your own edits, as if typed, scaled amino acids included; they used to be marked estimated, so a USDA refresh ticked its figures over them and a meal's Refresh from USDA replaced copied amino acids without asking. Now both keep them, the food's Refresh offering USDA's differing figures unticked. Copied calories or water had been described on the food's page as calculated from protein, carbs and fat, and the next save of the food would have recalculated them (copied raisin calories of 299 kcal would have become about 333). \"Estimated\" now means only what NuMa works out from a food's own protein, carbs and fat: calories, and a drink's water. A one-time step at startup takes the old marks off foods copied into before. The table that ranks which foods supply a nutrient is now called Top contributions by nutritional element, with its Rank by and Show menus on the line below the title; the manual and page text use the new name. The footer's Page ID has a Copy button."
)


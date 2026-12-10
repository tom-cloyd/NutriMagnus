VERSION = "2026-12-10:0940"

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

# The release's SUMMARY, exactly as it stands in the manual's What's new
# section (#updates-log) under "Version overview:": "SUMMARY:" then the
# numbered "* **N.** ..." bullets, newest on top, N being the change's
# number in the manual's "Every change in this release" list. Only the most
# important changes get a bullet. Change it here and in the manual together,
# so the two stay the same; re-check each bullet against the manual's full
# entry for that number: every claim must still be true and none may
# overstate it. No DETAILS part (dropped 2026-12-08): the last line points
# to the manual, where each change is described in full. Nothing displays
# this note; see docs/claude/changelog.md.
NEW_VERSION_NOTE = (
    "SUMMARY:\n"
    "* **17.** A recipe's printout can be saved as an HTML web page or a Markdown text file, with the sections you choose\n"
    "* **16.** A recipe's page and its Edit page show the DCP of one serving at the top of the Contents sidebar\n"
    "* **12.** A meal page's sidebar opens with the day's DCP when the day has other meals\n"
    "* **11.** Each item in a meal's Items list can be moved or copied to another meal, chosen from a list of recent meals\n"
    "* **10.** Moving an ingredient up or down on Edit Recipe no longer makes the page jump\n"
    "* **9.** Compare's fill mode shows each food's GI and DIAAS, so they can be copied across too\n"
    "* **8.** When filling in a food from Compare, each nutrient group can choose the highest value among the other foods for every nutrient the food is missing\n"
    "* **7.** The New since your last check box links each food's own page, where all its problems and their fixes are together\n"
    "* **6.** On Edit Recipe, a blank Total yield weight shows the ingredients' weights added up, and keeps following them if saved unchanged\n"
    "* **5.** The New since your last check box shows each food's recipe and meal count, with Delete for a food used nowhere\n"
    "* **4.** Values you copy into a food from another food, amino acids included, now count as your edits: a USDA refresh keeps them unless you choose USDA's; calories or water copied from another food are no longer called estimated, or recalculated on the next save\n"
    "* **3.** The Top Contributors table is now called Top contributions by nutritional element\n"
    "* **1.** Alt+/ opens the command palette too, as in cmgr and wmgr, and the palette now shows this page's commands and everything else under two headings\n"
    "Details: every change, numbered as above, is described in the User Manual's What's new section, under \"Every change in this release\"."
)


VERSION = "2026-11-23:2345"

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
RELEASE_VERSION = "0.1.0-rc.30"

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
    "* Share any mix of foods and recipes in one file, and bring one in item by item (Recipes → 4)\n"
    "* Each answer about an incoming version is remembered, for shared files and starter updates alike\n"
    "* What-if: Meals picks dates on a calendar, lists what you ate so no codes are needed, and keeps your setup while you look things up\n"
    "* Break a recipe logged whole into its ingredients, in one meal or many\n"
    "* Nutrient Averages show which foods make up each average\n"
    "DETAILS: New Recipes → 4, Share foods & recipes (also a button on the Food Cache and Recipes pages): tick foods and recipes from one list and download them as one CSV file, which also holds every food and recipe the ticked recipes are made from. Bring in a shared file shows what the file holds before anything is written: new items are ticked to be added; for a food you already have in a different version you can keep yours, update your copy with only the values you tick (new portions can be added; yours are never changed), add the incoming one under another name, or keep yours and never be asked about it again; a recipe can also be replaced in place, keeping its name and the meals that logged it. Starter foods and recipes are recognized even after a rename, USDA foods by their USDA number, anything else by name. A starter item you haven't changed defaults to the incoming version; anything else keeps yours unless you choose. NuMa remembers each answer, together with Keep and Update in Settings → 12's starter updates, so the same version is never asked about twice by either route, and a later version of a food shows only the values that changed since. Settings → 12 lists the items you chose never to be asked about, each with Ask me again. Every question NuMa asks before acting (deleting, replacing, removing, merging, leaving with unsaved changes, quitting) and every message it shows is now a box inside the page, with buttons that say what they do where that helps (Save and continue, Leave without saving); it used to use the browser's own pop-up boxes, and a browser that has been told to block those for a page answers Cancel without showing anything, so a button could silently do nothing (seen with Update Now). Update Now asks just below the button, with Yes, download and install and Cancel, and then shows that the download is under way. In the User Manual, Clear all bookmarks asks inside the Bookmarks menu. What-if: Meals has a calendar beside its Dates box that marks the days with meals logged: click days to pick or unpick them, Shift+click to pick a run, move between months with its arrows, click a weekday heading for that weekday all month, or tick weekdays and set two dates to pick, say, every Sunday between them (Add to picked days, or Pick only these); the box shows what's picked, with runs of days as ranges, and typing in it still works. What-if: Meals' step 2 needs no codes: for Remove, Change amount and Replace, clicking the food/recipe box lists what you ate on the days picked in step 1, most often first. Both What-if pages now remember what you've set up while NuMa is open, so you can leave to look something up and come back to it; Start over clears it. A recipe logged whole in a meal can be broken into its individual ingredients, at the same amount, so you can change or remove one of them for that meal: the Break into ingredients button on its row, or, for many meals at once, a Break a recipe into its ingredients change on What-if: Meals, applied for real. After that, What-if can apply a change to one of those foods in those meals. On What-if: Meals, a food or recipe code typed into a change's box (such as OFF2) now shows the item's name; if it wasn't eaten on the days picked in step 1, the box says so, instead of a bare \"nothing matches\" that looked as if the code wasn't understood. A code that names nothing says that too. Both What-if pages have a Start over button at the top of the form whenever something is set up, which clears it; when that's a saved scenario you opened, the bar names it, and Start over closes it (it stays saved). Before, a scenario you'd opened came back each time you returned to the page, with the only way out a small link far down the page. Top Contributors keeps your Rank by and Show choices (separately for meal pages, recipe pages and the Daily Summary): before, anything else done on a meal's page, such as adding a food, put the table back to protein. The Nutrient Averages page (last 7, 14 or 30 days, a date range, or chosen meals) has a Top Contributors table: pick a nutrient and see which foods supply its average, each with its average per day and its % of the average, recipes broken down into their foods."
)

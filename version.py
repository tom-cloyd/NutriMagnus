VERSION = "2026-12-02:1945"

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
RELEASE_VERSION = "0.1.0-rc.32"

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
    "* New starter foods and recipes can arrive without a program update: the home page offers them, and you choose what to add\n"
    "* A Claude AI reply that leaves out a food's ID is no longer skipped on import: you choose which food it fills in\n"
    "* Food Cache and My Pantry show each food's usable protein (DCP per 100 g), and DIAAS now comes from the food's own amino acids; estimates are flagged\n"
    "* Recipes are easier to put in My Pantry, and NuMa asks for a serving weight when one is missing\n"
    "* Unsaved profile changes in Settings are no longer lost when you save another setting: NuMa offers to save them first\n"
    "* Shared foods carry their 'not needed' marks, and bringing one in can leave meals you already logged as they were\n"
    "DETAILS: Food Cache, My Pantry and Archived have a new DCP per 100 g column (digestible complete protein: the grams your body can use), sortable most first. Their DIAAS column is now worked out from the food's own amino acid data, as a meal's is; before, it showed a value matched from a reference table by the food's name, which differed by more than 0.15 for about a third of foods. A food with no amino acid data gets an estimate, flagged with a star (your saved DIAAS estimate) or \"est.\" (NuMa's reference table), explained in a note under the table; meal and day totals never count it. My Pantry's Recipes on hand is always shown now, with an Add a recipe picker, each recipe's serving and DCP per serving; a recipe there with no serving weight is flagged there, on its page and in the Recipes list, with a link to set its total yield weight. On the Recipes list, the Pantry column, whose header scrolled out of sight, is now an Add to pantry / In pantry button at the start of each row's buttons. New starter foods and recipes can now be published on their own, between program updates, the way a newer User Manual can. When a newer set would add something you don't have, or improve a starter item you do, the home page shows NEW STARTER FOODS AVAILABLE and says what it adds (not while a program update is waiting, since that brings its own set). Get the new starter foods downloads it and checks that it comes from NuMa's author, arrived complete, and suits your version of NuMa; if anything is wrong nothing is installed. Getting it changes nothing in your foods or recipes: the NEW STARTER ITEMS message then lists what's new, and you choose what to add or update in Settings → 12, exactly as after a program update. Don't show this again for this set hides the message until a newer set is published. Settings → 12 says which starter set is in use, the one built into the program or a newer downloaded one, with its date; a later program update with an even newer set takes over by itself. Importing a Claude AI reply no longer skips a food whose ID Claude left out (the error \"missing/invalid 'fdc_id'\"). The review table's Code column shows a menu instead, listing your foods whose names match and \"a new custom food\", with the likeliest already chosen: a food of the same name, or one whose name words all appear in Claude's. Claude now also gets told to copy each food's ID exactly, since it tended to drop a custom food's negative ID. The manual has a new section on getting a whole nutrient profile from Claude for a food no database has. On a meal's page and its Full Day page, the title at the top of the Contents sidebar now shows the digestible complete protein so far, such as \"all day — 78.5 g DCP\", the same figure as the Protein Summary. Typing in your profile (Settings → 1) and then saving another setting on that page, such as a dietary preference, lost the typing without a word; NuMa now asks whether to save the profile first, then saves both, or lets you go on without it or go back to it. The same now happens on every page with a Data-entered safety note when another save button on the page is clicked. Fill in nutrients from another food now has a Write a prompt for Claude AI button below its search, for when no food has the values: it asks Claude for the nutrients the food is missing, or only its amino acids when you came for those. A search brings its results to the top of the window again on Analyze Portion and Convert, where they could stop part way down. A shared file now carries each food's data check choices (a nutrient group or one nutrient not needed, no portions needed, calories confirmed right), offered one by one on import beside the changed values. Updating a food from a shared file can keep its current values for meals logged before a date, as a USDA update of a food can. An older version of a food is no longer sent under its number, which on another computer belongs to an unrelated food. A misspelled search's \"Did you mean\" suggestions now include the USDA foods that come with NuMa. Your Profile's inches box takes a half inch at 11 (5 ft 11.5 in). The page framework NuMa is built with, Bootstrap, is updated to 5.3.9, a bug-fix release."
)

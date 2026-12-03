VERSION = "2026-12-02:2039"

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
    "* Shared files carry GI and DIAAS estimates, offered one by one\n"
    "* With sex \"other\", every daily target is now the midpoint of the male and female values\n"
    "DETAILS: With sex \"other\" in the profile, the thiamin, riboflavin, niacin and (from age 51) vitamin B6 targets are now halfway between the male and female values (1.15 mg, 1.2 mg, 15 mg, 1.6 mg), as every other target already was; they had taken the female value. Days that follow the current profile are scored with the new targets at once. A shared file now carries each food's glycemic index and DIAAS estimates, with their sources, and its GI-not-needed mark; bringing it in offers each on its own row. A GI from the 2021 international GI tables is never sent, since their license forbids it, and the review says so. When USDA rejects an API key, the message now points to Settings → 6. USDA API Key. Warnings from a food or recipe CSV import name the row as a spreadsheet numbers it."
)


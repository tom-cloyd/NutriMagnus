VERSION = "2026-12-03:1423"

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
    "DETAILS: Alt+/ opens the command palette (as do Alt+Shift+K and Ctrl+K), and pressing it again closes it; like Ctrl+K it works with the Alt+Shift shortcuts turned off. The palette's list now comes in two parts under headings: On this page (the page's own shortcuts, which used to be marked \"This page:\") and Everywhere (menu pages, the manual's keyboard section, the Disclaimer and Quit). cmgr and wmgr have the same palette, keys and headings."
)


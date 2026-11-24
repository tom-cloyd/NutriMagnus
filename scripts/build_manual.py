#!/usr/bin/env python3
"""
build_manual.py — Convert user-manual.md to user-manual.html.

Run from the project root (or any directory):
    python scripts/build_manual.py

Output: user-manual.html, placed next to user-manual.md.

Requires: pip install markdown  (already in requirements.txt)

Heading anchor convention
-------------------------
Headings that end with {: #foo} in the source markdown (e.g. "### Title {: #foo}")
get a short, stable HTML id via the attr_list extension's inline-attribute
syntax, instead of the long auto-slugged form the toc extension would
otherwise generate from the heading text. These are the same short IDs used
by the in-program ?help system and by manual_link() in the web app.

Headings without a {: #foo} tag get auto-slugged ids from the toc extension.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

try:
    import markdown
    from markdown.extensions.toc import TocExtension
except ImportError:
    sys.exit("Error: 'markdown' package required.  Run: pip install markdown")


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT_ROOT / "user-manual.md"
OUTPUT = PROJECT_ROOT / "user-manual.html"
PAGE_TITLE = "NutriMagnus User Manual"
WORDS_PER_MINUTE = 225

# Two footnote refs with nothing (or just a bare comma) between them render
# as run-together digits, e.g. [^4][^5] -> "45" -- indistinguishable from a
# single footnote "45" and misleading to click. The fix is a *superscript*
# comma placed outside both refs' <a> tags: [^4]<sup>,</sup>[^5]. This regex
# matches the two broken forms so a forgotten instance fails the build
# instead of silently shipping.
ADJACENT_FOOTNOTES_RE = re.compile(r"\[\^[^\]]+\],?\[\^[^\]]+\]")


def check_adjacent_footnotes(raw: str) -> list[tuple[int, str]]:
    """Return (line_number, matched_text) for every un-separated pair of
    adjacent footnote references in raw markdown source."""
    return [
        (raw.count("\n", 0, m.start()) + 1, m.group(0))
        for m in ADJACENT_FOOTNOTES_RE.finditer(raw)
    ]

# "Search terms" lines: extra words a reader might search for that a section
# doesn't itself use (see docs/claude/manual-search-terms.md). One per line,
# exactly "*Search terms: a, b, c.*". The build turns each into a hidden
# <span class="search-terms">: invisible on the page, still in the section's
# textContent, which is what the sidebar search indexes. A line that starts
# like one but isn't in that form fails the build, since it would otherwise
# render as visible text.
SEARCH_TERMS_RE = re.compile(r"^\*Search terms: ([^*\n]+)\*[ \t]*$", re.MULTILINE)
_SEARCH_TERMS_START_RE = re.compile(r"^[ \t]*\**[ \t]*Search terms\b", re.MULTILINE | re.IGNORECASE)


def check_search_terms(raw: str) -> list[tuple[int, str]]:
    """Return (line_number, line) for every line that begins like a Search
    terms line but isn't in the exact form SEARCH_TERMS_RE hides."""
    bad = []
    for m in _SEARCH_TERMS_START_RE.finditer(raw):
        line_start = raw.rfind("\n", 0, m.start()) + 1
        line_end = raw.find("\n", m.start())
        line = raw[line_start:line_end if line_end != -1 else len(raw)]
        if not SEARCH_TERMS_RE.fullmatch(line.rstrip()):
            bad.append((raw.count("\n", 0, line_start) + 1, line))
    return bad


def hide_search_terms(markdown_text: str) -> str:
    """Swap each Search terms line for its hidden-span form (build only —
    user-manual.md itself keeps the readable "*Search terms: ...*" line)."""
    return SEARCH_TERMS_RE.sub(
        lambda m: f'<span class="search-terms" hidden>Search terms: {m.group(1)}</span>',
        markdown_text)

# The manual's second line: "*Updated YYYY-MM-DD:HHMM* / Reading time: ..."
# The timestamp is bumped by hand per CLAUDE.md convention; only the reading
# time portion is regenerated here.
_HEADER_LINE_RE = re.compile(
    r'^(\*Updated \d{4}-\d{2}-\d{2}:\d{4}\*) / Reading time: .+$',
    re.MULTILINE,
)


def count_words(markdown_text: str) -> int:
    """Word count of the manual body, ignoring code and link targets."""
    text = _HEADER_LINE_RE.sub('', markdown_text, count=1)
    # Fenced code blocks only — the fence must be alone at the start of its
    # own line (per CommonMark), not just any three backticks anywhere. An
    # inline mention like "every ` ```json ` block" in prose is not a fence
    # and must not be treated as one, or everything between it and the next
    # real fence gets misread as one giant code block and dropped.
    text = re.sub(r'^```.*?\n^```[ \t]*$', '', text, flags=re.DOTALL | re.MULTILINE)
    # HTML comments (e.g. hidden "Scope:" developer detail) render invisibly
    # too, so they shouldn't count toward reading time either.
    text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
    # Search terms lines are hidden on the page (hide_search_terms()).
    text = SEARCH_TERMS_RE.sub('', text)
    text = re.sub(r'`[^`]*`', '', text)
    text = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', text)
    return len(text.split())


def reading_time_str(word_count: int, wpm: int = WORDS_PER_MINUTE) -> str:
    total_minutes = max(1, round(word_count / wpm))
    hours, minutes = divmod(total_minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    return ", ".join(parts)


# Each "## Part N — ..." heading gets its own reading time on the line below
# it, regenerated on every build alongside the header's total. The stamp is
# always written as heading, blank line, stamp, blank line, so stripping it
# restores the source exactly.
_PART_STAMP_RE = re.compile(
    r'^(## Part \d+\b[^\n]*\n)\n\*\(Reading time: [^)\n]*\)\*\n\n',
    re.MULTILINE,
)
_LEVEL2_HEADING_RE = re.compile(r'^## [^\n]*\n', re.MULTILINE)


def strip_part_reading_times(markdown_text: str) -> str:
    return _PART_STAMP_RE.sub(r'\1', markdown_text)


def stamp_part_reading_times(markdown_text: str) -> str:
    """Insert a per-Part reading time under each "## Part N" heading.
    Expects input already passed through strip_part_reading_times()."""
    headings = list(_LEVEL2_HEADING_RE.finditer(markdown_text))
    out, pos = [], 0
    for i, h in enumerate(headings):
        if not h.group(0).startswith("## Part "):
            continue
        section_end = headings[i + 1].start() if i + 1 < len(headings) else len(markdown_text)
        words = count_words(markdown_text[h.end():section_end])
        out.append(markdown_text[pos:h.end()])
        out.append(f"\n*(Reading time: {reading_time_str(words)})*\n\n")
        pos = h.end()
    out.append(markdown_text[pos:])
    return "".join(out)


# ── Styling ──────────────────────────────────────────────────────────────────

CSS = """\
:root {
    --bg:           #ffffff;
    --fg:           #1a1a2e;
    --muted:        #5a5a7a;
    --toc-fg:       #4a4a6a;
    --accent:       #2a52be;
    --accent-light: #eef0ff;
    --border:       #d0d0e0;
    --code-bg:      #f4f4f8;
    --heading:      #0d1b5e;
    --toc-w:        390px;
}
@media (prefers-color-scheme: dark) {
    :root {
        --bg:           #12121e;
        --fg:           #dde0f0;
        --muted:        #9090b0;
        --toc-fg:       #c8cee8;
        --accent:       #7090f0;
        --accent-light: #1a2040;
        --border:       #2a2a4a;
        --code-bg:      #1e1e30;
        --heading:      #a0c0ff;
    }
}

* { box-sizing: border-box; margin: 0; padding: 0; }

body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
                 "Helvetica Neue", Arial, sans-serif;
    font-size: 16px;
    line-height: 1.7;
    color: var(--fg);
    background: var(--bg);
    display: flex;
    min-height: 100vh;
}

/* ── Sidebar TOC ── */
#toc-sidebar {
    width: var(--toc-w);
    min-width: var(--toc-w);
    position: sticky;
    top: 0;
    height: 100vh;
    display: flex;
    flex-direction: column;
    padding: 1.25rem 0.75rem 1.5rem 0.5rem;
    border-right: 1px solid var(--border);
    background: var(--bg);
    font-size: 14.5px;
    line-height: 1.4;
}
/* Everything from "Contents" down scrolls in its own region — the page
   title and search box above it stay put no matter how far the current-
   section link below has scrolled. */
#toc-scroll {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
}
#toc-sidebar .toc-page-title {
    display: block;
    font-size: 15.5px;
    font-weight: 700;
    color: var(--heading);
    text-decoration: none;
    padding: 0.1rem 0.2rem 0.6rem;
    margin-bottom: 0.6rem;
    border-bottom: 1px solid var(--border);
}
#toc-sidebar .toc-page-title:hover { color: var(--accent); }
#toc-sidebar h2 {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5em;
    font-size: 11.5px;
    text-transform: uppercase;
    letter-spacing: 0.12em;
    color: var(--muted);
    margin-top: 0;
    margin-bottom: 0.75rem;
    padding-bottom: 0.4rem;
    border-bottom: 1px solid var(--border);
}
#toc-expand-all, #toc-collapse-all {
    background: none;
    border: 1px solid var(--border);
    border-radius: 3px;
    color: var(--toc-fg);
    cursor: pointer;
    font-size: 11px;
    text-transform: none;
    letter-spacing: normal;
    padding: 1px 5px;
    flex: none;
}
#toc-h2-tools { display: flex; align-items: center; gap: 0.75em; }
#toc-expand-all:hover, #toc-collapse-all:hover { background: var(--accent-light); color: var(--accent); }
#toc-sidebar .toc { list-style: none; }
#toc-sidebar .toc li { padding: 1px 0; }
#toc-sidebar .toc a {
    color: var(--toc-fg);
    text-decoration: none;
    display: block;
    padding: 2px 4px 2px 0.9em;
    text-indent: -0.9em;
    border-radius: 3px;
    white-space: normal;
    overflow-wrap: break-word;
    word-break: break-word;
}
#toc-sidebar .toc a:hover { color: var(--accent); background: var(--accent-light); }
#toc-sidebar .toc ul { list-style: none; padding-left: 0.85em; }
#toc-sidebar .toc ul a { font-size: 13.5px; }
#toc-sidebar .toc ul ul a { font-size: 13px; }

/* Per-heading collapse toggle + collapsed state */
#toc-sidebar .toc li.toc-has-children { position: relative; padding-left: 1.3em; }
#toc-sidebar .toc li.toc-has-children > a { padding-left: 0; text-indent: 0; }
#toc-sidebar .toc .toc-toggle {
    position: absolute;
    left: 0;
    top: 1px;
    background: none;
    border: none;
    cursor: pointer;
    color: var(--muted);
    font-size: 18px;
    width: 0.9em;
    padding: 0;
    line-height: 1;
}
#toc-sidebar .toc .toc-toggle:hover { color: var(--accent); }
#toc-sidebar .toc li.toc-collapsed > ul { display: none; }

/* "How to use this list" box under the TOC, and the link that re-shows it */
#toc-tips {
    margin: 1.25rem 0.25rem 0.5rem;
    padding: 0.6rem 0.75rem;
    border: 1px solid var(--border);
    border-radius: 4px;
    background: var(--accent-light);
    font-size: 13px;
    line-height: 1.45;
    color: var(--fg);
}
#toc-tips ul { margin: 0.35rem 0 0.5rem 1.1em; padding: 0; }
#toc-tips li { margin: 0.15rem 0; }
#toc-tips b { color: var(--accent); font-size: 17px; line-height: 1; }
#toc-tips a { font-size: 12.5px; margin-right: 0.75em; }
#toc-tips-dismiss {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 3px;
    color: var(--toc-fg);
    cursor: pointer;
    font-size: 12px;
    padding: 1px 6px;
}
#toc-tips-dismiss:hover { color: var(--accent); }
#toc-tips-show {
    font-size: 11.5px;
    text-transform: none;
    letter-spacing: normal;
    font-weight: normal;
}

/* Bookmarks: "Bookmark this section" (the section being read, as the
   scroll-spy tracks it) plus a dropdown list — one row of buttons, so it
   costs the sidebar almost no room. ★ in the Contents marks a bookmarked
   entry, ☆ an entry with a bookmark somewhere inside it. */
#bm-bar {
    display: flex;
    gap: 0.5em;
    align-items: center;
    margin: 0 0.25rem 0.75rem;
    position: relative;
}
#bm-bar button {
    background: none;
    border: 1px solid var(--border);
    border-radius: 3px;
    color: var(--toc-fg);
    cursor: pointer;
    font-size: 12px;
    padding: 2px 6px;
}
#bm-bar button:hover { background: var(--accent-light); color: var(--accent); }
#bm-toggle.bm-on { color: var(--accent); border-color: var(--accent); }
#bm-menu-wrap { margin-left: auto; }
#bm-menu {
    position: absolute;
    left: 0;
    right: 0;
    top: calc(100% + 4px);
    z-index: 20;
    max-height: 60vh;
    overflow-y: auto;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 4px;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.18);
    padding: 0.4rem 0.5rem;
    font-size: 13.5px;
}
#bm-menu[hidden] { display: none; }
#bm-list { list-style: none; margin: 0; padding: 0; }
#bm-list li {
    display: flex;
    align-items: flex-start;
    gap: 0.4em;
    padding: 3px 0;
    border-bottom: 1px solid var(--border);
}
#bm-list a { flex: 1; color: var(--toc-fg); text-decoration: none; }
#bm-list a:hover { color: var(--accent); }
#bm-list .bm-path { display: block; font-size: 11.5px; color: var(--muted); }
#bm-list .bm-gone { flex: 1; color: var(--muted); font-style: italic; }
#bm-list button.bm-remove { border: none; font-size: 15px; line-height: 1; padding: 0 4px; }
#bm-clear-ask { margin-top: 0.4rem; font-size: 12px; }
#bm-clear-ask[hidden] { display: none; }
#bm-empty { margin: 0.2rem 0; color: var(--muted); font-size: 12.5px; }
#bm-menu-foot {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-top: 0.4rem;
    font-size: 12px;
}
#toc-sidebar .toc a.toc-bookmark-inside::after { content: " \\2606"; color: var(--muted); }
#toc-sidebar .toc a.toc-bookmarked::after { content: " \\2605"; color: var(--accent); }

/* Currently-visible section, kept in sync with scroll position */
#toc-sidebar .toc a.toc-current {
    background: var(--accent-light);
    color: var(--accent);
    font-weight: 600;
    box-shadow: inset 2px 0 0 var(--accent);
}

/* ── Main content ── */
#content {
    flex: 1;
    max-width: 860px;
    padding: 2.5rem 3rem;
    min-width: 0;
}

/* Sticky "you are here" breadcrumb — mirrors VSCode's markdown-preview
   heading trail (Page Title > Part N > ... > current section), kept in
   sync with scroll position by the same logic that drives the TOC
   scroll-spy below. */
#breadcrumb-bar {
    position: sticky;
    top: 0;
    z-index: 5;
    margin: -2.5rem -3rem 1.5rem;
    padding: 0.6rem 3rem;
    background: var(--bg);
    border-bottom: 2px solid var(--border);
    font-size: 16px;
    line-height: 1.5;
    color: var(--muted);
    white-space: normal;
}
#breadcrumb-bar:empty { display: none; }
#breadcrumb-bar a { color: var(--muted); text-decoration: none; }
#breadcrumb-bar a:hover { color: var(--accent); text-decoration: underline; }
#breadcrumb-bar a:last-of-type { color: var(--fg); font-weight: 600; }
#breadcrumb-bar .crumb-sep { margin: 0 0.4em; opacity: 0.5; }

/* Jumping to a heading (TOC click, search result, or in-page anchor) must
   stop below the sticky breadcrumb bar, not underneath it. Each heading's
   own scroll-margin-top is set individually by precomputeScrollMargins()
   below, from that heading's own (possibly multi-line, wrapped) breadcrumb
   trail — this fallback only matters before that JS has run. Every other
   jump target (an h5, a glossary term, a list item, a footnote) gets one
   too: the margin of the section heading it sits under. */
#content [id] {
    scroll-margin-top: 4.5rem;
}

h1 { font-size: 1.9rem; color: var(--heading); margin: 2rem 0 1rem;
     border-bottom: 2px solid var(--border); padding-bottom: 0.5rem; }
h2 { font-size: 1.45rem; color: var(--heading); margin: 2.5rem 0 0.75rem;
     border-bottom: 1px solid var(--border); padding-bottom: 0.25rem; }
h3 { font-size: 1.15rem; color: var(--heading); margin: 2rem 0 0.5rem; }
h4 { font-size: 1rem; color: var(--heading); margin: 1.5rem 0 0.4rem; font-style: italic; }

/* Permalink anchors from toc extension — hide unless hovering */
.headerlink { opacity: 0; margin-left: 0.4em; font-size: 0.8em; }
h1:hover .headerlink,
h2:hover .headerlink,
h3:hover .headerlink,
h4:hover .headerlink { opacity: 0.4; }

p { margin: 0.75rem 0; }
a { color: var(--accent); }
a:hover { text-decoration: underline; }

ul, ol { margin: 0.75rem 0 0.75rem 1.75rem; }
li { margin: 0.3rem 0; }

code {
    font-family: "SFMono-Regular", "Consolas", "Liberation Mono", monospace;
    font-size: 0.875em;
    background: var(--code-bg);
    padding: 0.1em 0.35em;
    border-radius: 3px;
    border: 1px solid var(--border);
}
pre {
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 1rem 1.25rem;
    overflow-x: auto;
    margin: 1rem 0;
    font-size: 0.875em;
    line-height: 1.5;
}
pre code { background: none; border: none; padding: 0; font-size: inherit; }

table {
    border-collapse: collapse;
    width: 100%;
    margin: 1rem 0;
    font-size: 0.9em;
}
th {
    background: var(--accent-light);
    color: var(--heading);
    font-weight: 600;
    padding: 0.5rem 0.75rem;
    text-align: left;
    border: 1px solid var(--border);
}
td {
    padding: 0.4rem 0.75rem;
    border: 1px solid var(--border);
    vertical-align: top;
}
tr:nth-child(even) td { background: var(--code-bg); }

blockquote {
    border-left: 3px solid var(--accent);
    padding: 0.5rem 1rem;
    margin: 1rem 0;
    color: var(--muted);
    background: var(--accent-light);
    border-radius: 0 4px 4px 0;
}

hr { border: none; border-top: 1px solid var(--border); margin: 2rem 0; }

/* Footnotes */
.footnote { font-size: 0.85em; color: var(--muted); border-top: 1px solid var(--border);
            margin-top: 2rem; padding-top: 0.75rem; }


/* ── Search box ── */
#search-box {
    margin-bottom: 1rem;
    padding-bottom: 0.75rem;
    border-bottom: 1px solid var(--border);
}
#search-input-wrap { position: relative; }
#search-input {
    width: 100%;
    padding: 5px 22px 5px 8px;
    border: 1px solid var(--border);
    border-radius: 4px;
    background: var(--code-bg);
    color: var(--fg);
    font-size: 12.5px;
    outline: none;
    box-sizing: border-box;
}
#search-input:focus { border-color: var(--accent); }
/* Hide the native WebKit/Blink cancel button — #search-clear replaces it
   with one that works the same way in every browser, including Firefox. */
#search-input::-webkit-search-cancel-button { display: none; }
#search-clear {
    display: none;
    position: absolute;
    right: 4px;
    top: 50%;
    transform: translateY(-50%);
    background: none;
    border: none;
    color: var(--muted);
    cursor: pointer;
    font-size: 12px;
    font-weight: bold;
    line-height: 1;
    padding: 3px 5px;
    border-radius: 3px;
}
#search-clear:hover { background: var(--accent-light); color: var(--accent); }
#search-clear.visible { display: block; }
.search-toggle {
    display: flex;
    align-items: center;
    gap: 0.35em;
    font-size: 13px;
    color: var(--muted);
    margin-top: 2px;
    cursor: pointer;
}
#search-func-toggle { margin-top: 6px; }
.search-toggle input { margin: 0; cursor: pointer; }
#search-results {
    list-style: none;
    margin: 6px 0 0;
    max-height: 220px;
    overflow-y: auto;
}
#search-results li { margin: 0; padding: 0; }
#search-results a {
    display: block;
    padding: 3px 6px;
    border-radius: 3px;
    color: var(--toc-fg);
    text-decoration: none;
    font-size: 12.5px;
}
#search-results a:hover { background: var(--accent-light); color: var(--accent); }
/* Keyboard focus drawn INSIDE the link: the list scrolls (overflow), which
   clips a normal outside focus ring — on the first result it was cut off
   almost entirely, so tabbing seemed to skip it. */
#search-results a:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
    background: var(--accent-light);
    color: var(--accent);
}
#search-nav {
    display: flex;
    align-items: center;
    gap: 4px;
    margin-top: 5px;
}
#search-count {
    flex: 1;
    font-size: 11px;
    color: var(--muted);
}
/* No hits at all: say so loudly enough to notice (it used to read as nothing happening). */
#search-count.search-none {
    font-size: 14px;
    font-weight: 700;
    line-height: 1.35;
    color: #7c2d12;
    background: #fef3c7;
    border: 2px solid #d97706;
    border-radius: 4px;
    padding: 6px 8px;
}
.search-btn {
    background: none;
    border: 1px solid var(--border);
    border-radius: 3px;
    color: var(--toc-fg);
    cursor: pointer;
    font-size: 11px;
    padding: 1px 6px;
    line-height: 1.6;
}
.search-btn:hover { background: var(--accent-light); color: var(--accent); }
#search-howto-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5em;
    margin-top: 6px;
}
.search-howto-link {
    display: inline-block;
    font-size: 12.5px;
}

/* ── Search highlights ── */
mark.search-hit {
    background: #ffe066;
    color: #1a1a00;
    border-radius: 2px;
    padding: 0 1px;
}
mark.search-current {
    background: #ff8c00;
    color: #fff;
    border-radius: 2px;
    padding: 0 1px;
}

/* ── Print ── */
@media print {
    #toc-sidebar { display: none; }
    body { display: block; }
    #content { max-width: 100%; padding: 1cm; }
    h2 { page-break-before: always; }
    h2:first-of-type { page-break-before: avoid; }
    .headerlink { display: none; }
    mark.search-hit, mark.search-current { background: none; color: inherit; }
}

/* ── Responsive: hide sidebar on narrow screens ── */
@media (max-width: 1050px) {
    #toc-sidebar { display: none; }
    #content { padding: 1.5rem; }
}
"""

JS = """\
/* ── Section search: AND-of-words over whole sections, not raw substring
   highlighting over the whole document. See "Using this manual's search"
   (#search-howto) for the user-facing explanation of why. ── */
(function () {
  var VERBS = ['add', 'click', 'link', 'edit', 'set', 'type', 'change', 'pick',
               'check', 'create', 'enter', 'archive', 'save', 'choose', 'scale',
               'delete', 'copy', 'select', 'import', 'remove', 'restore',
               'override', 'toggle', 'fill', 'weigh', 'update', 'rename',
               'paste', 'export'];

  var sections = [], resultItems = [], currentWords = [];
  var openSection = null, sectionMatches = [], idx = 0;
  var input, funcCheckbox, caseCheckbox, wordCheckbox, resultsEl, clearBtn;

  function buildSectionIndex() {
    var headings = Array.prototype.slice.call(
      document.querySelectorAll('#content h1[id], #content h2[id], #content h3[id], #content h4[id]')
    );
    return headings.map(function (h, i) {
      var next = headings[i + 1] || null;
      var text = h.textContent;
      var el = h.nextElementSibling;
      while (el && el !== next) { text += ' ' + el.textContent; el = el.nextElementSibling; }
      return {
        id: h.id,
        title: h.textContent.replace(/\\u00b6/g, '').trim(),
        el: h,
        nextEl: next,
        text: text,
        lower: text.toLowerCase(),
        words: text.split(/\\s+/).length,
      };
    });
  }

  function elementsBetween(start, end) {
    var els = [];
    var el = start.nextElementSibling;
    while (el && el !== end) { els.push(el); el = el.nextElementSibling; }
    return els;
  }

  /* One global RegExp per query word, honoring the "Match case" and
     "Whole words only" checkboxes. Whole-word uses lookarounds rather than
     \\b so a term that starts or ends with punctuation still works. */
  function wordRegex(w) {
    var src = w.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&');
    if (wordCheckbox.checked) src = '(?<![A-Za-z0-9_])' + src + '(?![A-Za-z0-9_])';
    return new RegExp(src, caseCheckbox.checked ? 'g' : 'gi');
  }

  function countOccurrences(haystack, re) {
    re.lastIndex = 0;
    var m = haystack.match(re);
    return m ? m.length : 0;
  }

  /* BM25-style ranking. A raw occurrence count let long sections (the
     updates log above all) win every search on sheer size; instead each
     word's count saturates and is scaled down by section length, rarer
     words weigh more than common ones ("replace" over "food"), and a word
     in the heading counts heavily. idfs: one weight per regex, from
     idfWeights(). */
  function scoreOf(section, regexes, idfs) {
    var score = 0;
    var lenNorm = 0.25 + 0.75 * Math.max(section.words, 50) / 400;
    regexes.forEach(function (re, i) {
      var tf = countOccurrences(section.text, re);
      score += idfs[i] * tf / (tf + 1.2 * lenNorm);
      re.lastIndex = 0;
      if (re.test(section.title)) score += 3 * idfs[i];
    });
    return score;
  }

  function idfWeights(regexes) {
    return regexes.map(function (re) {
      var df = sections.filter(function (s) { re.lastIndex = 0; return re.test(s.text); }).length;
      return Math.log(1 + sections.length / Math.max(df, 1));
    });
  }

  // `none`: a search with no hits at all, shown so it can't be missed.
  function setCount(txt, none) {
    var el = document.getElementById('search-count');
    el.textContent = txt;
    el.classList.toggle('search-none', !!none);
  }

  function closeSectionHighlights() {
    document.querySelectorAll('mark.search-hit').forEach(function (m) {
      var t = document.createTextNode(m.textContent);
      m.parentNode.replaceChild(t, m);
      t.parentNode.normalize();
    });
    sectionMatches = []; idx = 0;
  }

  function highlightWordInRoot(root, re) {
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) {
        /* .search-terms: hidden Search terms lines — searched, never highlighted */
        return n.parentElement.closest('script,style,mark,.headerlink,.search-terms') ?
          NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
      }
    });
    var nodes = [];
    var n;
    while ((n = walker.nextNode())) nodes.push(n);
    nodes.forEach(function (node) {
      var text = node.textContent;
      var pos = 0, m, frags = [];
      re.lastIndex = 0;
      while ((m = re.exec(text)) !== null) {
        var start = m.index;
        if (start > pos) frags.push(document.createTextNode(text.slice(pos, start)));
        var mark = document.createElement('mark');
        mark.className = 'search-hit';
        mark.textContent = m[0];
        frags.push(mark);
        sectionMatches.push(mark);
        pos = start + m[0].length;
      }
      if (frags.length) {
        if (pos < text.length) frags.push(document.createTextNode(text.slice(pos)));
        var parent = node.parentNode;
        frags.forEach(function (f) { parent.insertBefore(f, node); });
        parent.removeChild(node);
      }
    });
  }

  function scrollToMark(i, keepHeading) {
    sectionMatches.forEach(function (m, j) {
      m.className = j === i ? 'search-hit search-current' : 'search-hit';
    });
    /* keepHeading: just opened a result. If the match fits on screen with
       the section heading at the top, leave the heading there, so the
       breadcrumb and sidebar name the section that was picked. (Centering
       the match pushed the heading mid-screen, and both named the section
       above it instead.) */
    var m = sectionMatches[i];
    if (m && keepHeading && openSection) {
      var gap = m.getBoundingClientRect().top - openSection.el.getBoundingClientRect().top;
      if (gap < window.innerHeight * 0.7) m = null;
    }
    /* Jumps, never smooth scrolls: a long smooth glide could still be under
       way, or be cut short, when the reader looks. */
    if (m) m.scrollIntoView({ behavior: 'auto', block: 'center' });
    setCount(sectionMatches.length ? (i + 1) + ' / ' + sectionMatches.length + ' in this section' : 'no matches in this section');
  }

  function openResult(item) {
    closeSectionHighlights();
    openSection = item.section;
    var roots = [openSection.el].concat(elementsBetween(openSection.el, openSection.nextEl));
    currentWords.map(wordRegex).forEach(function (re) {
      roots.forEach(function (r) { highlightWordInRoot(r, re); });
    });
    sectionMatches.sort(function (a, b) {
      var pos = a.compareDocumentPosition(b);
      return (pos & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1;
    });
    openSection.el.scrollIntoView({ behavior: 'auto', block: 'start' });
    idx = 0;
    if (sectionMatches.length) scrollToMark(0, true);
    else if (openSection.el.parentNode && roots.some(function (r) { return r.querySelector && r.querySelector('.search-terms'); }))
      setCount('this section is listed under that search');
    else setCount('no matches in this section');
  }

  var RESULT_CAP = 25;

  function renderResults(items, funcMode) {
    resultsEl.innerHTML = '';
    if (!currentWords.length) { setCount(''); return; }
    if (!items.length) {
      var what = '\u201c' + input.value.trim() + '\u201d';
      setCount('No matches for ' + what + ' anywhere in this manual' +
               (funcMode ? ' \u2014 try unchecking \u201cOnly show things you can do\u201d' : '') +
               (caseCheckbox.checked || wordCheckbox.checked ? ' \u2014 or untick Match case / Whole words only' : '') + '.',
               true);
      return;
    }
    var shown = items.slice(0, RESULT_CAP);
    var msg = items.length + (items.length === 1 ? ' section matches' : ' sections match');
    if (items.length > RESULT_CAP) msg += ' (showing top ' + RESULT_CAP + ')';
    msg += ' \\u2014 pick one, or press Enter';
    setCount(msg);
    shown.forEach(function (item) {
      var li = document.createElement('li');
      var a = document.createElement('a');
      a.href = '#' + item.section.id;
      a.textContent = item.section.title;
      a.addEventListener('click', function (e) {
        e.preventDefault();
        openResult(item);
        history.replaceState(null, '', '#' + item.section.id);
      });
      li.appendChild(a);
      resultsEl.appendChild(li);
    });
  }

  function parseQuery(query) {
    // "quoted" -> a single exact phrase/substring, spaces and all -- for
    // when the user wants literal text, not an AND-of-words search. Falls
    // back to AND-of-words if the quotes aren't a matched pair wrapping the
    // whole query.
    var m = /^"(.+)"$/.exec(query);
    if (m && m[1].trim()) return [m[1]];
    return query.split(/\\s+/).filter(Boolean);
  }

  function runSearch() {
    var query = input.value.trim();
    currentWords = query.length < 2 ? [] : parseQuery(query);
    closeSectionHighlights();
    openSection = null;
    var funcMode = funcCheckbox.checked;
    if (!currentWords.length) {
      resultItems = [];
      renderResults(resultItems, funcMode);
      return;
    }
    var regexes = currentWords.map(wordRegex);
    var idfs = idfWeights(regexes);
    resultItems = sections.filter(function (s) {
      var allPresent = regexes.every(function (re) { re.lastIndex = 0; return re.test(s.text); });
      if (!allPresent) return false;
      if (funcMode) return VERBS.some(function (v) { return s.lower.indexOf(v) !== -1; });
      return true;
    }).map(function (s) {
      return { section: s, score: scoreOf(s, regexes, idfs) };
    }).sort(function (a, b) { return b.score - a.score; });
    renderResults(resultItems, funcMode);
  }

  function step(dir) {
    if (!openSection) { if (resultItems.length) openResult(resultItems[0]); return; }
    if (!sectionMatches.length) return;
    idx = (idx + dir + sectionMatches.length) % sectionMatches.length;
    scrollToMark(idx);
  }

  function clearSearch() {
    input.value = '';
    currentWords = []; resultItems = []; openSection = null;
    closeSectionHighlights();
    resultsEl.innerHTML = '';
    setCount('');
    updateClearButton();
  }

  function updateClearButton() {
    clearBtn.classList.toggle('visible', input.value.length > 0);
  }

  document.addEventListener('DOMContentLoaded', function () {
    sections = buildSectionIndex();
    input = document.getElementById('search-input');
    funcCheckbox = document.getElementById('search-func-mode');
    caseCheckbox = document.getElementById('search-case-mode');
    wordCheckbox = document.getElementById('search-word-mode');
    resultsEl = document.getElementById('search-results');
    clearBtn = document.getElementById('search-clear');
    var timer;
    input.addEventListener('input', function () {
      updateClearButton();
      clearTimeout(timer);
      timer = setTimeout(runSearch, 180);
    });
    funcCheckbox.addEventListener('change', runSearch);
    caseCheckbox.addEventListener('change', runSearch);
    wordCheckbox.addEventListener('change', runSearch);
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); step(e.shiftKey ? -1 : 1); }
      if (e.key === 'Escape') { clearSearch(); }
    });
    clearBtn.addEventListener('click', function () {
      clearSearch();
      input.focus();
    });
    document.getElementById('btn-prev').addEventListener('click', function () { step(-1); });
    document.getElementById('btn-next').addEventListener('click', function () { step(1); });
    // Land with the cursor ready to search. Skipped below 1050px, where the
    // TOC sidebar (and this input with it) is hidden by CSS — focusing a
    // hidden field would pop the mobile keyboard for no visible reason.
    if (window.matchMedia('(min-width: 1051px)').matches) {
      input.focus();
    }
  });
})();

/* ── TOC collapse/expand ── */
(function () {
  document.addEventListener('DOMContentLoaded', function () {
    var root = document.querySelector('#toc-sidebar .toc > ul');
    if (!root) return;

    /* The doc title (h1) wraps everything in one outer <li>; the "main
       headings" (h2 — Preface, Part 1, Part 2, ...) are its grandchildren.
       Fall back to the root list itself if there's no such wrapper. */
    var mainList = root.querySelector(':scope > li > ul') || root;

    /* Every entry at every depth that has sub-entries gets its own toggle,
       and the whole list starts collapsed — so a huge Part opens one level
       at a time instead of dumping its entire outline at once. The scroll-
       spy below (expandAncestors) opens just the path to the current
       section. */
    var parentLis = Array.prototype.filter.call(
      mainList.querySelectorAll('li'),
      function (li) { return !!li.querySelector(':scope > ul'); }
    );

    function setCollapsed(li, collapsed) {
      li.classList.toggle('toc-collapsed', collapsed);
      var btn = li.querySelector(':scope > .toc-toggle');
      if (btn) btn.textContent = collapsed ? '▸' : '▾';
    }

    function setBranch(li, collapsed) {
      setCollapsed(li, collapsed);
      li.querySelectorAll('li.toc-has-children').forEach(function (d) {
        setCollapsed(d, collapsed);
      });
    }

    parentLis.forEach(function (li) {
      var a = li.querySelector(':scope > a');
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'toc-toggle';
      btn.title = 'Click this arrow: show the next level down.\\n' +
                  'Double-click this arrow: open everything below.';
      btn.setAttribute('aria-label', 'Collapse or expand this section');
      li.classList.add('toc-has-children');
      li.insertBefore(btn, a);
      setCollapsed(li, true);

      /* Single click opens ONE level (sub-entries shown, each still shut)
         or closes the entry. A double-click arrives as two clicks — which
         leave the entry back where it started — followed by dblclick, so
         dblclick acts on that starting state: shut -> open the whole
         branch, open -> shut the whole branch. */
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        if (li.classList.contains('toc-collapsed')) {
          setCollapsed(li, false);
          li.querySelectorAll('li.toc-has-children').forEach(function (d) {
            setCollapsed(d, true);
          });
        } else {
          setCollapsed(li, true);
        }
      });
      btn.addEventListener('dblclick', function (e) {
        e.preventDefault();
        setBranch(li, !li.classList.contains('toc-collapsed'));
      });
      /* Clicking the heading text itself also opens a collapsed entry one
         level (in addition to navigating to it) so it doesn't look "stuck"
         shut. */
      if (a) a.addEventListener('click', function () {
        if (li.classList.contains('toc-collapsed')) setCollapsed(li, false);
      });
    });

    if (!parentLis.length) return;

    /* Lives beside the "Contents" heading, not in the search row above —
       next to search's ▲/▼ buttons it read as their companion. */
    var contentsH2 = document.querySelector('#toc-scroll h2');
    var tools = document.createElement('span');
    tools.id = 'toc-h2-tools';
    contentsH2.appendChild(tools);
    /* Two buttons, not one toggle: the scroll-spy opens the path to the
       current section on its own, so a single toggle's label soon stopped
       matching the list — it said "Expand all" over a half-open list, and
       closing everything meant expanding everything first. */
    function addAllButton(id, label, collapsed) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.id = id;
      btn.textContent = label;
      btn.addEventListener('click', function () {
        parentLis.forEach(function (li) { setCollapsed(li, collapsed); });
      });
      tools.appendChild(btn);
      return btn;
    }
    var allBtn = addAllButton('toc-expand-all', 'Expand all', false);
    addAllButton('toc-collapse-all', 'Collapse all', true);

    /* "How to use this list" box under the last TOC entry — visible on a
       first visit, since the list starts collapsed and short. "Got it"
       hides it for good (localStorage); the "Tips" link beside the
       Contents heading brings it back. */
    var TIPS_KEY = 'numa_manual_toc_tips_hidden';
    var tocScroll = document.getElementById('toc-scroll');
    var tips = document.createElement('div');
    tips.id = 'toc-tips';
    tips.innerHTML =
      '<strong>How to use this list</strong>' +
      '<ul>' +
      '<li>Click the small <b>▸</b> arrow beside a title to show the next level down.</li>' +
      '<li>Double-click the <b>▸</b> arrow to open everything below it at once.</li>' +
      '<li>Click the <b>▾</b> arrow again to close it.</li>' +
      '<li>Click a title itself to jump to that part of the manual.</li>' +
      '</ul>' +
      '<a href="#toc-howto">More about this</a>' +
      '<button type="button" id="toc-tips-dismiss">Got it — hide this</button>';
    tocScroll.appendChild(tips);

    var tipsLink = document.createElement('a');
    tipsLink.href = '#toc-tips';
    tipsLink.id = 'toc-tips-show';
    tipsLink.textContent = 'How to use this list';
    tools.insertBefore(tipsLink, allBtn);

    function showTips(show) {
      tips.style.display = show ? '' : 'none';
      tipsLink.style.display = show ? 'none' : '';
    }
    var hidden = false;
    try { hidden = localStorage.getItem(TIPS_KEY) === '1'; } catch (e) {}
    showTips(!hidden);

    document.getElementById('toc-tips-dismiss').addEventListener('click', function () {
      try { localStorage.setItem(TIPS_KEY, '1'); } catch (e) {}
      showTips(false);
    });
    tipsLink.addEventListener('click', function (e) {
      e.preventDefault();
      try { localStorage.removeItem(TIPS_KEY); } catch (e2) {}
      showTips(true);
      tips.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    });
  });
})();

/* ── TOC scroll-spy: highlight the section currently on screen ── */
(function () {
  document.addEventListener('DOMContentLoaded', function () {
    var headings = Array.prototype.slice.call(
      document.querySelectorAll('#content h1[id], #content h2[id], #content h3[id], #content h4[id]')
    );
    if (!headings.length) return;

    var tocLinks = {};
    document.querySelectorAll('#toc-sidebar .toc a[href^="#"]').forEach(function (a) {
      var id = decodeURIComponent(a.getAttribute('href').slice(1));
      tocLinks[id] = a;
    });

    var current = null;
    var OFFSET = 100; /* px from top of viewport treated as the "reading line" */

    var breadcrumbEl = document.getElementById('breadcrumb-bar');

    function headingText(h) {
      var clone = h.cloneNode(true);
      var hl = clone.querySelector('.headerlink');
      if (hl) hl.remove();
      return clone.textContent.trim();
    }

    /* Walk headings up to and including index idx, keeping a stack of
       "innermost heading seen so far at each level" — the same
       ancestor-tracking a nested TOC needs, done here against the flat DOM
       list instead. The document's single h1 (the page title) leads the
       stack naturally, so no separate title crumb is needed. */
    function breadcrumbStackFor(idx) {
      var stack = [];
      for (var i = 0; i <= idx; i++) {
        var level = parseInt(headings[i].tagName.charAt(1), 10);
        while (stack.length && stack[stack.length - 1].level >= level) stack.pop();
        stack.push({ level: level, id: headings[i].id, text: headingText(headings[i]) });
      }
      return stack;
    }

    function renderBreadcrumbStack(stack) {
      breadcrumbEl.textContent = '';
      stack.forEach(function (item, i) {
        if (i > 0) {
          var sep = document.createElement('span');
          sep.className = 'crumb-sep';
          sep.textContent = '>';
          breadcrumbEl.appendChild(sep);
        }
        var a = document.createElement('a');
        a.href = '#' + item.id;
        a.textContent = item.text;
        breadcrumbEl.appendChild(a);
      });
    }

    function updateBreadcrumb(id) {
      if (!breadcrumbEl) return;
      var idx = -1;
      for (var i = 0; i < headings.length; i++) {
        if (headings[i].id === id) { idx = i; break; }
      }
      if (idx === -1) return;
      renderBreadcrumbStack(breadcrumbStackFor(idx));
    }

    /* scroll-margin-top must reflect the height THIS heading's own
       breadcrumb trail will render at (it may wrap to 2+ lines for a
       deeply-nested heading with a long title) — not whatever heading
       happens to be active right now. A single shared value synced only
       after the scroll-spy activates the destination heading is always one
       step too late: by the time it's known to be wrong, the jump (native
       #id navigation or scrollIntoView) has already landed short, hiding
       the heading under the bar. Rendering each heading's own trail into
       the real bar and measuring it, once up front, sidesteps that
       ordering problem entirely. Re-run on resize since wrapping also
       depends on viewport width. */
    function precomputeScrollMargins() {
      if (!breadcrumbEl) return;
      for (var i = 0; i < headings.length; i++) {
        renderBreadcrumbStack(breadcrumbStackFor(i));
        headings[i].style.scrollMarginTop = (breadcrumbEl.offsetHeight + 12) + 'px';
      }
      /* Anchors that aren't tracked headings (an h5, a bold glossary term,
         a list item, a footnote) land under the trail of the heading above
         them, so they take that heading's margin. querySelectorAll returns
         document order, so the last heading passed is the enclosing one. */
      var sectionMargin = '';
      document.querySelectorAll('#content [id]').forEach(function (el) {
        if (headings.indexOf(el) !== -1) { sectionMargin = el.style.scrollMarginTop; return; }
        if (sectionMargin && !breadcrumbEl.contains(el)) el.style.scrollMarginTop = sectionMargin;
      });
      if (current) updateBreadcrumb(current); else breadcrumbEl.textContent = '';
    }

    function expandAncestors(link) {
      var li = link.closest('li');
      while (li) {
        var parentLi = li.parentElement && li.parentElement.closest('li.toc-collapsed');
        if (!parentLi) break;
        parentLi.classList.remove('toc-collapsed');
        var btn = parentLi.querySelector(':scope > .toc-toggle');
        if (btn) btn.textContent = '▾';
        li = parentLi;
      }
    }

    // Remembers the last section read so the next time this page is opened
    // (freshly loaded into NuMa's /manual frame each visit) it can return
    // there instead of restarting at the top. localStorage, not
    // sessionStorage, so it also survives restarting NuMa.
    var LAST_SECTION_KEY = 'numa_manual_last_section';

    function activate(id) {
      if (id === current) return;
      updateBreadcrumb(id);
      // "Bookmark this section" bookmarks whichever section this says is
      // being read — the same one the breadcrumb bar names.
      document.dispatchEvent(new CustomEvent('manual-section', { detail: id }));
      if (!tocLinks[id]) { current = id; return; }
      if (current && tocLinks[current]) tocLinks[current].classList.remove('toc-current');
      current = id;
      try { localStorage.setItem(LAST_SECTION_KEY, id); } catch (e) {}
      var link = tocLinks[id];
      link.classList.add('toc-current');
      expandAncestors(link);
      link.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }

    function update() {
      var activeId = headings[0].id;
      for (var i = 0; i < headings.length; i++) {
        /* A jump parks a heading at its own scroll-margin-top, which is
           over OFFSET when its breadcrumb trail wraps — so the line is
           whichever is lower, or the heading jumped to wouldn't count. */
        var line = Math.max(OFFSET, (parseFloat(headings[i].style.scrollMarginTop) || 0) + 4);
        if (headings[i].getBoundingClientRect().top <= line) {
          activeId = headings[i].id;
        } else {
          break;
        }
      }
      /* Near the bottom of the page, force the last heading active even if
         its top never crosses OFFSET (happens with a short final section). */
      if (window.innerHeight + window.scrollY >= document.body.scrollHeight - 2) {
        activeId = headings[headings.length - 1].id;
      }
      activate(activeId);
    }

    var ticking = false;
    window.addEventListener('scroll', function () {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(function () { update(); ticking = false; });
    }, { passive: true });
    window.addEventListener('resize', update);
    // Viewport width alone (not just which heading is active) can change
    // whether a given heading's breadcrumb trail wraps to a second line, so
    // resize must recompute every heading's margin, debounced since resize
    // fires rapidly and each pass touches every heading in the document.
    var resizeTimer = null;
    window.addEventListener('resize', function () {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(precomputeScrollMargins, 150);
    });

    precomputeScrollMargins();
    // A page load that already carries a #hash (a bookmark, or a link from
    // elsewhere straight to a subsection) scrolls to it before this script
    // has set that heading's scroll-margin-top — same ordering problem
    // precomputeScrollMargins() exists to avoid, just on the very first
    // scroll instead of a later one. Its margin is correct by the time this
    // line runs, so re-issuing the jump corrects the landing spot.
    if (location.hash) {
      var initialTarget = document.getElementById(decodeURIComponent(location.hash.slice(1)));
      if (initialTarget) initialTarget.scrollIntoView({ block: 'start' });
    } else {
      // No explicit target (a plain "Manual" nav click, not a deep link) —
      // return to wherever this page was last read, same idea as the main
      // nav's per-section "last page you were on" memory.
      var lastSection = null;
      try { lastSection = localStorage.getItem(LAST_SECTION_KEY); } catch (e) {}
      if (lastSection) {
        var lastTarget = document.getElementById(lastSection);
        if (lastTarget) lastTarget.scrollIntoView({ block: 'start' });
      }
    }
    update();
  });
})();

/* ── Bookmarks ──
   Kept in localStorage as [{id, text}] — heading ids, not scroll
   positions, so a bookmark survives text changes above it in a newer
   manual. The stored text is only a fallback label for a section a newer
   manual no longer has. */
(function () {
  var KEY = 'numa_manual_bookmarks';
  var currentId = null;

  function load() {
    try {
      var v = JSON.parse(localStorage.getItem(KEY) || '[]');
      return Array.isArray(v) ? v : [];
    } catch (e) { return []; }
  }
  function save(list) {
    try { localStorage.setItem(KEY, JSON.stringify(list)); } catch (e) {}
  }

  var headings = Array.prototype.slice.call(
    document.querySelectorAll('#content h1[id], #content h2[id], #content h3[id], #content h4[id]')
  );
  var indexOf = {};
  headings.forEach(function (h, i) { indexOf[h.id] = i; });
  var tocLinks = {};
  document.querySelectorAll('#toc-sidebar .toc a[href^="#"]').forEach(function (a) {
    tocLinks[decodeURIComponent(a.getAttribute('href').slice(1))] = a;
  });

  function headingText(h) {
    var clone = h.cloneNode(true);
    var hl = clone.querySelector('.headerlink');
    if (hl) hl.remove();
    return clone.textContent.trim();
  }
  function level(h) { return parseInt(h.tagName.charAt(1), 10); }

  /* The headings enclosing heading i, outermost first (page title left out). */
  function ancestors(i) {
    var out = [];
    var lv = level(headings[i]);
    for (var j = i - 1; j >= 0 && lv > 2; j--) {
      var lj = level(headings[j]);
      if (lj < lv) { out.unshift(headings[j]); lv = lj; }
    }
    return out;
  }

  var toggle = document.getElementById('bm-toggle');
  var menuBtn = document.getElementById('bm-menu-btn');
  var menu = document.getElementById('bm-menu');
  var listEl = document.getElementById('bm-list');
  var countEl = document.getElementById('bm-count');
  var emptyEl = document.getElementById('bm-empty');
  var clearAll = document.getElementById('bm-clear-all');
  if (!toggle || !menu) return;

  function isMarked(id) {
    return load().some(function (b) { return b.id === id; });
  }

  function renderToggle() {
    var h = currentId != null && indexOf[currentId] != null ? headings[indexOf[currentId]] : null;
    toggle.disabled = !h;
    var on = !!h && isMarked(currentId);
    toggle.textContent = on ? 'Remove this bookmark' : 'Bookmark this section';
    toggle.classList.toggle('bm-on', on);
    toggle.title = h ? (on ? 'Remove the bookmark on "' : 'Bookmark "') + headingText(h) + '"' : '';
  }

  function renderToc(list) {
    Object.keys(tocLinks).forEach(function (id) {
      tocLinks[id].classList.remove('toc-bookmarked', 'toc-bookmark-inside');
    });
    list.forEach(function (b) {
      var i = indexOf[b.id];
      if (i == null) return;
      if (tocLinks[b.id]) tocLinks[b.id].classList.add('toc-bookmarked');
      ancestors(i).forEach(function (h) {
        if (tocLinks[h.id]) tocLinks[h.id].classList.add('toc-bookmark-inside');
      });
    });
  }

  function renderList(list) {
    countEl.textContent = list.length;
    emptyEl.style.display = list.length ? 'none' : '';
    clearAll.style.display = list.length ? '' : 'none';
    listEl.textContent = '';
    // Manual order, not the order they were added; vanished sections last.
    var sorted = list.slice().sort(function (a, b) {
      var ia = indexOf[a.id], ib = indexOf[b.id];
      return (ia == null ? 1e9 : ia) - (ib == null ? 1e9 : ib);
    });
    sorted.forEach(function (b) {
      var li = document.createElement('li');
      var i = indexOf[b.id];
      if (i == null) {
        var gone = document.createElement('span');
        gone.className = 'bm-gone';
        gone.textContent = b.text + ' (this section is no longer in the manual)';
        li.appendChild(gone);
      } else {
        var a = document.createElement('a');
        a.href = '#' + b.id;
        var path = ancestors(i).map(headingText).join(' > ');
        if (path) {
          var p = document.createElement('span');
          p.className = 'bm-path';
          p.textContent = path;
          a.appendChild(p);
        }
        a.appendChild(document.createTextNode(headingText(headings[i])));
        a.addEventListener('click', function () { openMenu(false); });
        li.appendChild(a);
      }
      var x = document.createElement('button');
      x.type = 'button';
      x.className = 'bm-remove';
      x.textContent = '×';
      x.title = 'Remove this bookmark';
      x.setAttribute('aria-label', 'Remove this bookmark');
      x.addEventListener('click', function (e) {
        e.stopPropagation();
        save(load().filter(function (o) { return o.id !== b.id; }));
        render();
      });
      li.appendChild(x);
      listEl.appendChild(li);
    });
  }

  function render() {
    var list = load();
    renderToggle();
    renderToc(list);
    renderList(list);
  }

  function openMenu(open) {
    menu.hidden = !open;
    menuBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  document.addEventListener('manual-section', function (e) {
    currentId = e.detail;
    renderToggle();
  });

  toggle.addEventListener('click', function () {
    if (currentId == null || indexOf[currentId] == null) return;
    var list = load();
    if (isMarked(currentId)) {
      list = list.filter(function (b) { return b.id !== currentId; });
    } else {
      list.push({ id: currentId, text: headingText(headings[indexOf[currentId]]) });
    }
    save(list);
    render();
  });
  menuBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    openMenu(menu.hidden);
  });
  // Asked in the menu, not with window.confirm(): a browser told to block
  // a page's pop-up boxes answers Cancel without showing one, so Clear all
  // would silently do nothing.
  var clearAsk = document.getElementById('bm-clear-ask');
  clearAll.addEventListener('click', function () {
    var n = load().length;
    document.getElementById('bm-clear-n').textContent = n + ' bookmark' + (n === 1 ? '' : 's');
    clearAsk.hidden = false;
    document.getElementById('bm-clear-no').focus();
  });
  document.getElementById('bm-clear-no').addEventListener('click', function () {
    clearAsk.hidden = true;
    clearAll.focus();
  });
  document.getElementById('bm-clear-yes').addEventListener('click', function () {
    clearAsk.hidden = true;
    save([]);
    render();
  });
  menu.addEventListener('click', function (e) { e.stopPropagation(); });
  document.addEventListener('click', function () { openMenu(false); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') openMenu(false);
  });
  // Another tab of the manual changed them: stay in step.
  window.addEventListener('storage', function (e) { if (e.key === KEY) render(); });

  render();
})();
"""

HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>
{css}
</style>
</head>
<body>
<nav id="toc-sidebar" aria-label="Table of contents">
  <a class="toc-page-title" href="#content">{title}</a>
  <div id="search-box">
    <div id="search-input-wrap">
      <input id="search-input" type="search" placeholder='Search manual… (all words must match, or "exact phrase")'
             autocomplete="off" spellcheck="false">
      <button id="search-clear" type="button" title="Clear search" aria-label="Clear search">X</button>
    </div>
    <label class="search-toggle" id="search-func-toggle">
      <input type="checkbox" id="search-func-mode">
      Only show things you can do
    </label>
    <label class="search-toggle" id="search-case-toggle">
      <input type="checkbox" id="search-case-mode">
      Match case
    </label>
    <label class="search-toggle" id="search-word-toggle">
      <input type="checkbox" id="search-word-mode">
      Whole words only
    </label>
    <!-- tabindex=-1: Firefox makes a scrolling box a Tab stop of its own, so
         Tab landed on the list (not its first result) and Enter did nothing. -->
    <ul id="search-results" tabindex="-1"></ul>
    <div id="search-nav">
      <span id="search-count"></span>
      <button class="search-btn" id="btn-prev" title="Previous match in open section (Shift+Enter)">&#x25B2;</button>
      <button class="search-btn" id="btn-next" title="Next match in open section (Enter)">&#x25BC;</button>
    </div>
    <div id="search-howto-row">
      <a class="search-howto-link" href="#search-howto">How does this search work?</a>
    </div>
  </div>
  <div id="bm-bar">
    <button type="button" id="bm-toggle">Bookmark this section</button>
    <div id="bm-menu-wrap">
      <button type="button" id="bm-menu-btn" aria-expanded="false" aria-controls="bm-menu"
              title="Show your bookmarks">Bookmarks (<span id="bm-count">0</span>) &#x25BE;</button>
      <div id="bm-menu" hidden>
        <ul id="bm-list"></ul>
        <p id="bm-empty">No bookmarks yet. Scroll to a section, then click <b>Bookmark this section</b>.</p>
        <div id="bm-menu-foot">
          <a href="#bookmarks-howto">How bookmarks work</a>
          <button type="button" id="bm-clear-all">Clear all bookmarks</button>
        </div>
        <div id="bm-clear-ask" hidden>
          Remove all <span id="bm-clear-n"></span>?
          <button type="button" id="bm-clear-yes">Remove all</button>
          <button type="button" id="bm-clear-no">Keep them</button>
        </div>
      </div>
    </div>
  </div>
  <div id="toc-scroll">
    <h2>Contents</h2>
    {toc}
  </div>
</nav>
<main id="content">
<nav id="breadcrumb-bar" aria-label="Current section"></nav>
{body}
</main>
<script>{js}</script>
</body>
</html>
"""


def main() -> None:
    if not SOURCE.exists():
        sys.exit(f"Error: source not found: {SOURCE}")

    raw = SOURCE.read_text(encoding="utf-8")

    bad_pairs = check_adjacent_footnotes(raw)
    if bad_pairs:
        lines = "\n".join(f"  line {n}: {text}" for n, text in bad_pairs)
        sys.exit(
            "Error: adjacent footnote references with no visible separator "
            "(renders as run-together digits, e.g. \"45\"):\n"
            f"{lines}\n"
            "Fix by inserting a superscript comma between them, e.g. "
            "[^4]<sup>,</sup>[^5]"
        )

    bad_terms = check_search_terms(raw)
    if bad_terms:
        lines = "\n".join(f"  line {n}: {text}" for n, text in bad_terms)
        sys.exit(
            "Error: Search terms line not in the exact form the build hides "
            "(it would show as visible text):\n"
            f"{lines}\n"
            "Use one line on its own: *Search terms: word, other word, a phrase.*"
        )

    unstamped = strip_part_reading_times(raw)
    word_count = count_words(unstamped)
    reading_time = reading_time_str(word_count)
    updated_raw = _HEADER_LINE_RE.sub(
        lambda m: f"{m.group(1)} / Reading time: {reading_time}", unstamped, count=1
    )
    updated_raw = stamp_part_reading_times(updated_raw)
    if updated_raw != raw:
        SOURCE.write_text(updated_raw, encoding="utf-8")
        raw = updated_raw

    md = markdown.Markdown(
        extensions=[
            TocExtension(
                permalink=True,
                permalink_class="headerlink",
                toc_depth="1-4",
            ),
            "tables",
            "fenced_code",
            "attr_list",
            "footnotes",
        ],
    )

    body = md.convert(hide_search_terms(raw))
    toc_html = md.toc  # populated after convert(); sidebar version

    html = HTML_TEMPLATE.format(css=CSS, toc=toc_html, body=body, js=JS, title=PAGE_TITLE)
    OUTPUT.write_text(html, encoding="utf-8")

    size_kb = OUTPUT.stat().st_size / 1024
    print(f"Built: {OUTPUT}")
    print(f"  Source : {SOURCE}")
    print(f"  Output : {size_kb:.1f} KB")
    print(f"  Words  : {word_count} ({reading_time} reading time @ {WORDS_PER_MINUTE} wpm)")


if __name__ == "__main__":
    main()

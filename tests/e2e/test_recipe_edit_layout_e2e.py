"""
tests/e2e/test_recipe_edit_layout_e2e.py — browser-level coverage for the
Edit Recipe page's top section: the Introduction, Instructions and Notes boxes
are fitted so they end level with Running totals, at any window width, which
leaves both columns the same distance above Add Ingredient. And the
ingredient table's Move up / down, which moves the row without a reload or
any scrolling.

The live server is a seeded fresh install (see conftest.py); its first starter
recipe has ingredients, so it shows a Running totals card.

Docs: README-numa-documentation.md, Test Suite.
"""
import re
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

_BOTTOMS = """() => [
  document.getElementById('notes').getBoundingClientRect().bottom,
  document.getElementById('recipe-running-totals').getBoundingClientRect().bottom,
]"""


@pytest.mark.parametrize("width", [1000, 1280, 1440, 1920])
def test_notes_box_ends_level_with_running_totals(live_server, page, width):
    html = urllib.request.urlopen(f"{live_server}/recipes", timeout=10).read().decode()
    rid = re.search(r'href="/recipe/(\d+)/edit"', html).group(1)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server}/recipe/{rid}/edit")
    notes, card = page.evaluate(_BOTTOMS)
    assert abs(notes - card) < 1.5

    # Refits when the window changes.
    page.set_viewport_size({"width": width + 150, "height": 900})
    page.wait_for_timeout(100)
    notes, card = page.evaluate(_BOTTOMS)
    assert abs(notes - card) < 1.5


def test_stacked_layout_keeps_full_size_boxes(live_server, page):
    html = urllib.request.urlopen(f"{live_server}/recipes", timeout=10).read().decode()
    rid = re.search(r'href="/recipe/(\d+)/edit"', html).group(1)
    page.set_viewport_size({"width": 800, "height": 900})
    page.goto(f"{live_server}/recipe/{rid}/edit")
    assert page.evaluate("document.getElementById('notes').style.height") == ""


def test_moving_an_ingredient_keeps_the_page_still(live_server, page):
    """Move up/down swaps the rows in place: no reload, no scroll, and the
    focus stays on the arrow (the other one once the row reaches the top)."""
    html = urllib.request.urlopen(f"{live_server}/recipes", timeout=10).read().decode()
    rid = re.search(r'href="/recipe/(\d+)/edit"', html).group(1)
    page.set_viewport_size({"width": 1280, "height": 700})
    page.goto(f"{live_server}/recipe/{rid}/edit")
    page.wait_for_load_state("load")
    rows = page.locator("#sec-ingredients tbody > tr")
    assert rows.count() >= 2
    names = lambda: [rows.nth(i).locator("td").nth(2).inner_text().split("\n")[0] for i in range(2)]
    before = names()
    rows.nth(1).scroll_into_view_if_needed()
    page.evaluate("window.scrollBy(0, 120); window.__stillHere = true")
    page.wait_for_timeout(200)
    y = page.evaluate("window.scrollY")

    rows.nth(1).locator("button[title='Move up']").click()
    page.wait_for_function(f"document.querySelector('#sec-ingredients tbody > tr td:nth-child(3)').innerText.indexOf({before[1]!r}) === 0")
    page.wait_for_timeout(300)
    assert page.evaluate("window.__stillHere === true")       # no reload
    assert page.evaluate("window.scrollY") == y               # no scroll
    assert names() == [before[1], before[0]]
    assert rows.nth(0).locator("button[title='Move up']").is_hidden()
    assert rows.nth(1).locator("button[title='Move up']").is_visible()
    assert page.evaluate("document.activeElement.title") == "Move down"
    assert rows.nth(0).locator("td").first.inner_text().strip() == "1"

    # And back down: the order is saved, and focus stays on the clicked arrow.
    rows.nth(0).locator("button[title='Move down']").click()
    page.wait_for_function(f"document.querySelector('#sec-ingredients tbody > tr td:nth-child(3)').innerText.indexOf({before[0]!r}) === 0")
    assert page.evaluate("document.activeElement.title") == "Move down"
    page.reload()
    assert names() == before

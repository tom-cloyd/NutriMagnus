"""
tests/e2e/test_whatif_meals_lookup_e2e.py — What-if: Meals' step 2 needs no
codes, and the setup survives a trip elsewhere: clicking the "Food or recipe"
box (Remove, Change amount, Replace) lists what was eaten on the days picked
in step 1; what's entered is remembered while the window is open, so going
to another page and back (by the menu or Back) restores it, and Start over
clears it. All JavaScript (_whatif_changes.html), so only a real browser
exercises it.

The live server is a seeded fresh install (see conftest.py); one meal is
logged here, on a date no other test uses.

Docs: user-manual.md, "What-if: Meals" (#whatif)
"""
import json
import re
import urllib.parse
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

DAY = "2020-02-02"


def _post(url, data):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST")
    return urllib.request.urlopen(req, timeout=10)


@pytest.fixture(scope="module")
def logged_food(live_server):
    """A starter food, logged in one meal on DAY; returns (code, name)."""
    data = json.loads(urllib.request.urlopen(
        f"{live_server}/analysis/whatif-recipes/ingredients?mode=all", timeout=10).read())
    item = next(r for r in data["results"] if re.fullmatch(r"U\d+", r["code"]))
    resp = _post(f"{live_server}/meals/create", {"name": "Lookup test", "meal_date": DAY})
    meal_id = re.search(r"/meal/(\d+)", resp.geturl()).group(1)
    _post(f"{live_server}/meal/{meal_id}/add",
          {"fdc_id": item["code"][1:], "food_name": item["name"], "portion_str": "100 g"})
    return item["code"], item["name"]


def test_clicking_the_box_lists_what_was_eaten(live_server, page, logged_food):
    code, name = logged_food
    page.goto(f"{live_server}/analysis/whatif?mode=range&ranges_raw={DAY}")
    row = page.locator(".whatif-row").first
    assert row.locator(".js-item-label").inner_text() == "Food or recipe you ate"
    row.locator('input[name=e_item]').click()
    results = row.locator(".js-pick-results").first
    results.locator("button").first.wait_for()
    assert "What you ate on the 1 day(s) chosen in step 1" in results.inner_text()
    assert name in results.inner_text()
    results.locator("button", has_text=name).first.click()
    assert row.locator('input[name=e_item]').input_value() == code

    # Replace lists it too; Add searches everything instead.
    row.locator(".js-op").select_option("replace")
    assert row.locator(".js-item-label").inner_text() == "Food or recipe you ate"
    row.locator(".js-op").select_option("add")
    assert row.locator(".js-item-label").inner_text() == "Food or recipe to add"
    assert row.locator('input[name=e_item]').get_attribute("placeholder") == "type part of a name (or a code)"


def test_setup_survives_leaving_and_start_over_clears_it(live_server, page, logged_food):
    code, _ = logged_food
    page.goto(f"{live_server}/analysis/whatif")
    page.locator("#ranges_raw").fill(DAY)
    page.locator('input[name=e_item]').first.fill(code)
    page.goto(f"{live_server}/recipes")
    page.goto(f"{live_server}/analysis/whatif")            # as from the menu
    page.wait_for_url(re.compile(r"/analysis/whatif\?"))
    assert page.locator("#ranges_raw").input_value() == DAY
    assert page.locator('input[name=e_item]').first.input_value() == code

    page.goto(f"{live_server}/recipes")
    page.go_back()                                         # Back works too
    assert page.locator("#ranges_raw").input_value() == DAY

    page.locator("a", has_text="Start over").last.click()      # the one by Add another change
    page.wait_for_url(f"{live_server}/analysis/whatif")
    assert page.locator("#ranges_raw").input_value() != DAY
    page.goto(f"{live_server}/recipes")
    page.goto(f"{live_server}/analysis/whatif")
    assert page.locator('input[name=e_item]').first.input_value() == ""


def test_a_typed_code_that_was_not_eaten_is_named(live_server, page, logged_food):
    code, _ = logged_food
    data = json.loads(urllib.request.urlopen(
        f"{live_server}/analysis/whatif-recipes/ingredients?mode=all", timeout=10).read())
    other = next(r for r in data["results"] if re.fullmatch(r"U\d+", r["code"]) and r["code"] != code)
    page.goto(f"{live_server}/analysis/whatif?mode=range&ranges_raw={DAY}")
    row = page.locator(".whatif-row").first
    box = row.locator('input[name=e_item]')
    box.fill(other["code"].lower())
    note = row.locator(".js-pick-results").first
    note.get_by_text("wasn't eaten").wait_for()
    assert f"{other['code']} is {other['name']}, but it wasn't eaten on the 1 day(s)" in note.inner_text()
    assert row.locator(".js-pick-name").first.inner_text() == other["name"]
    box.fill(code)                       # one that was eaten: named too
    row.locator(".js-pick-results button").first.wait_for()
    assert row.locator(".js-pick-name").first.inner_text() != ""
    box.fill("OFF99999")
    note.get_by_text("No food or recipe has the code").wait_for()


def test_an_opened_scenario_can_be_closed_and_stays_closed(live_server, page, logged_food):
    code, _ = logged_food
    query = urllib.parse.urlencode({"mode": "range", "ranges_raw": DAY, "e_op": "remove", "e_item": code,
                                    "e_with": "", "e_amt": "", "e_basis": "grams", "days": "all"})
    _post(f"{live_server}/analysis/whatif/save", {"page": "meals", "name": "Close me", "query": query})
    page.goto(f"{live_server}/analysis/whatif")
    page.locator("summary", has_text="Use a saved scenario").click()
    page.locator("a", has_text="Close me").first.click()
    page.wait_for_url(re.compile(r"/analysis/whatif\?"))
    page.goto(f"{live_server}/recipes")
    page.goto(f"{live_server}/analysis/whatif")                  # back by the menu: still there
    page.wait_for_url(re.compile(r"/analysis/whatif\?"))
    bar = page.locator("#whatif-setup-bar")
    assert "Using the saved scenario Close me" in bar.inner_text()
    bar.locator("#start-over-top").click()
    page.wait_for_url(f"{live_server}/analysis/whatif")
    assert page.locator("#whatif-setup-bar").count() == 0
    assert page.locator('input[name=e_item]').first.input_value() == ""
    page.goto(f"{live_server}/recipes")
    page.goto(f"{live_server}/analysis/whatif")                  # and it stays closed
    assert page.locator('input[name=e_item]').first.input_value() == ""
    assert page.locator("#whatif-setup-bar").count() == 0

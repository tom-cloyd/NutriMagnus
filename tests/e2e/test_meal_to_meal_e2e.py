"""
tests/e2e/test_meal_to_meal_e2e.py — browser-level coverage for a meal's
Items list's Move to meal / Copy to meal: the button opens a list of recent
meals under it, latest first, six showing with the rest reached by
scrolling; arrow keys and Escape work in it, and picking a meal moves (or
copies) the item there, keeping the page's place.

The live server is a seeded fresh install (see conftest.py); the test makes
its own meals and logs one of the demo foods.

Docs: README-numa-documentation.md, Test Suite.
"""
import re
import urllib.parse
import urllib.request

import pytest

pytestmark = pytest.mark.e2e


def _post(url, data) -> str:
    """POST a form; the URL it redirected to."""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode())
    return urllib.request.urlopen(req, timeout=10).geturl()


def test_move_and_copy_to_meal_lists_recent_meals(live_server, page):
    cache = urllib.request.urlopen(f"{live_server}/food/cache", timeout=10).read().decode()
    fdc_id = re.search(r'href="/food/(-?\d+)"', cache).group(1)
    meals = [int(re.search(r"/meal/(\d+)", _post(f"{live_server}/meals/create",
                                                  {"name": f"Other {d}", "meal_date": f"2026-10-{d:02d}"})).group(1))
             for d in range(1, 9)]                      # 8 other meals, latest is the 8th
    here = int(re.search(r"/meal/(\d+)", _post(f"{live_server}/meals/create",
                                               {"name": "Mover", "meal_date": "2026-09-01"})).group(1))
    _post(f"{live_server}/meal/{here}/add", {"fdc_id": fdc_id, "portion_str": "120 g"})

    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(f"{live_server}/meal/{here}")
    copy_btn = page.locator(".js-to-meal[data-mode=copy]").first
    copy_btn.scroll_into_view_if_needed()
    copy_btn.click()
    panel = page.locator("#to-meal-panel")
    assert panel.is_visible()
    assert panel.locator("#to-meal-heading").inner_text().startswith("Copy ")
    # Latest first; six fit, the rest scroll.
    first = panel.locator("[data-meal]").first
    assert first.get_attribute("data-meal") == str(meals[-1])
    assert page.evaluate("document.activeElement.dataset.meal") == str(meals[-1])
    shown = page.evaluate("""() => { const p = document.getElementById('to-meal-panel');
        const top = p.getBoundingClientRect().bottom;
        return [...p.querySelectorAll('[data-meal]')].filter(o => o.getBoundingClientRect().bottom <= top + 1).length; }""")
    assert shown == 6
    assert page.evaluate("(() => { const p = document.getElementById('to-meal-panel'); return p.scrollHeight > p.clientHeight; })()")
    # Its top just under the button.
    btn_box, panel_box = copy_btn.bounding_box(), panel.bounding_box()
    assert 0 <= panel_box["y"] - (btn_box["y"] + btn_box["height"]) < 6

    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.dataset.meal") == str(meals[-2])
    page.keyboard.press("Escape")
    assert panel.is_hidden()
    assert page.evaluate("document.activeElement.dataset.mode") == "copy"

    # Copy to the latest: this meal keeps the item, a note links the other.
    copy_btn.click()
    first.click()
    page.wait_for_selector("#just-to-meal")
    assert "Copied" in page.locator("#just-to-meal").inner_text()
    assert page.locator(".js-to-meal[data-mode=move]").count() == 1

    # Move to the second latest: the item leaves this meal.
    page.locator(".js-to-meal[data-mode=move]").first.click()
    panel.locator(f"[data-meal='{meals[-2]}']").click()
    page.wait_for_selector("#just-to-meal")
    assert "Moved" in page.locator("#just-to-meal").inner_text()
    assert page.locator(".js-to-meal").count() == 0
    other = urllib.request.urlopen(f"{live_server}/meal/{meals[-2]}", timeout=10).read().decode()
    assert 'data-items="' in other

"""
tests/e2e/test_whatif_calendar_e2e.py — What-if: Meals' date calendar
(_date_calendar.html): clicking days, Shift+click runs, a weekday heading,
and the quick pick (chosen weekdays between two dates) all rewrite the
Dates box, and typing in the box redraws the calendar. All JavaScript, so
only a real browser exercises it.

Docs: user-manual.md, "What-if: Meals" (#whatif)
"""
import pytest

pytestmark = pytest.mark.e2e


def _open(page, live_server, ranges=""):
    page.goto(f"{live_server}/analysis/whatif?mode=range&ranges_raw={ranges}")
    return page.locator("#ranges_raw")


def test_clicking_days_and_shift_click_fill_the_box(live_server, page):
    box = _open(page, live_server, "2026-03-02")
    assert page.locator(".js-cal-title").inner_text() == "March 2026"
    page.locator('.day[data-date="2026-03-05"]').click()
    page.locator('.day[data-date="2026-03-10"]').click()
    page.locator('.day[data-date="2026-03-12"]').click(modifiers=["Shift"])
    assert box.input_value() == "2026-03-02\n2026-03-05\n2026-03-10:2026-03-12"
    page.locator('.day[data-date="2026-03-05"]').click()   # unpick
    assert box.input_value() == "2026-03-02\n2026-03-10:2026-03-12"
    assert "4 days picked" in page.locator(".js-cal-count").inner_text()


def test_month_arrows_and_weekday_heading(live_server, page):
    box = _open(page, live_server, "2026-03-02")
    page.locator(".js-cal-next").click()
    assert page.locator(".js-cal-title").inner_text() == "April 2026"
    page.locator(".js-cal-clear").click()
    page.locator(".dow", has_text="Su").click()
    assert box.input_value() == "2026-04-05\n2026-04-12\n2026-04-19\n2026-04-26"


def test_chosen_weekdays_between_two_dates(live_server, page):
    box = _open(page, live_server, "2020-01-01")
    page.locator('label[for="ranges_raw-q-wd0"]').click()   # Su
    page.locator('label[for="ranges_raw-q-wd6"]').click()   # Sa
    page.locator(".js-cal-q-from").fill("2026-02-01")
    page.locator(".js-cal-q-to").fill("2026-02-14")
    assert page.locator(".js-cal-q-note").inner_text() == "That's 4 days"
    page.locator(".js-cal-q-add[data-replace]").click()
    assert box.input_value() == "2026-02-01\n2026-02-07:2026-02-08\n2026-02-14"
    assert page.locator(".js-cal-title").inner_text() == "February 2026"
    # Add keeps what's there; no weekday ticked means every day.
    page.locator('label[for="ranges_raw-q-wd0"]').click()
    page.locator('label[for="ranges_raw-q-wd6"]').click()
    page.locator(".js-cal-q-from").fill("2026-02-20")
    page.locator(".js-cal-q-to").fill("2026-02-22")
    page.locator(".js-cal-q-add:not([data-replace])").click()
    assert box.input_value() == "2026-02-01\n2026-02-07:2026-02-08\n2026-02-14\n2026-02-20:2026-02-22"


def test_typing_in_the_box_redraws_the_calendar(live_server, page):
    box = _open(page, live_server, "2026-01-10")
    box.fill("2026-01-01:2026-01-03\nnot a date")
    assert page.locator(".day.sel").count() == 3
    page.locator('.day[data-date="2026-01-20"]').click()
    # A line that isn't a date is kept, so picking never loses what was typed.
    assert box.input_value() == "2026-01-01:2026-01-03\n2026-01-20\nnot a date"

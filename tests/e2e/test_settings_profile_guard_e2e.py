"""
tests/e2e/test_settings_profile_guard_e2e.py — browser-level coverage for
Settings → 1 "Your Profile" under base.html's leave guard: profile typing left
unsaved while another section's save button is clicked (section 3's "Save
preference") is offered a save first, instead of being lost when that save
reloads the page (reported 2026-12-01).

Docs: README-numa-documentation.md, Test Suite.
"""
import pytest

pytestmark = pytest.mark.e2e


def _save_diet(page, choice):
    page.evaluate("document.getElementById('diet-preferences').open = true")
    page.locator(f"#diet-{choice}").check()
    page.locator("#diet-preferences button[type=submit]").click()


def test_unsaved_profile_is_offered_a_save_before_another_section_saves(live_server, page):
    page.on("dialog", lambda d: pytest.fail(f"browser dialog shown: {d.message}"))
    ask = page.locator("#numa-confirm")
    page.goto(f"{live_server}/settings")

    # Profile typed but not saved, then section 3 saved: NuMa asks first,
    # and OK saves both.
    page.fill("#age", "75")
    page.select_option("#sex", "female")
    page.fill("#profile-form input[name=weight]", "54")
    page.fill("#height-cm", "152")
    _save_diet(page, "vegetarian")
    ask.locator("#numa-confirm-ok").wait_for(state="visible")
    assert "unsaved changes in your profile (section 1)" in ask.inner_text()
    with page.expect_navigation():
        ask.locator("#numa-confirm-ok").click()
    assert "saved=diet" in page.url
    assert page.input_value("#age") == "75"
    assert page.locator("#diet-vegetarian").is_checked()

    # Declining, then "Go back and keep editing": nothing is submitted, the
    # typing stays.
    page.fill("#age", "80")
    _save_diet(page, "plant_only")
    ask.locator("#numa-confirm-ok").wait_for(state="visible")
    ask.locator("#numa-confirm-cancel").click()
    page.wait_for_function(
        "document.getElementById('numa-confirm-text').textContent.includes('They will be lost')")
    ask.locator("#numa-confirm-cancel").click()
    ask.wait_for(state="hidden")
    assert "saved=diet" in page.url and page.input_value("#age") == "80"

    # Declining, then "Save without them": the diet is saved, the profile
    # keeps its saved age.
    _save_diet(page, "plant_only")
    ask.locator("#numa-confirm-ok").wait_for(state="visible")
    ask.locator("#numa-confirm-cancel").click()
    page.wait_for_function(
        "document.getElementById('numa-confirm-text').textContent.includes('They will be lost')")
    with page.expect_navigation():
        ask.locator("#numa-confirm-ok").click()
    assert page.locator("#diet-plant_only").is_checked()
    assert page.input_value("#age") == "75"


def test_saving_the_profile_itself_asks_nothing(live_server, page):
    page.on("dialog", lambda d: pytest.fail(f"browser dialog shown: {d.message}"))
    page.goto(f"{live_server}/settings")
    page.fill("#age", "76")
    with page.expect_navigation():
        page.locator("#profile-form button[type=submit]").click()
    assert "saved=profile" in page.url and page.input_value("#age") == "76"

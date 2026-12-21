# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""The calendar Iki judges dates by (DA-S-5), in real browsers. An administrator in Tokyo
setting Iki up is offered her own time zone for new projects, named with its offset, and
keeps the one she chose when the form is sent back. An Org Admin later finds the zone under
Admin, searches for Tokyo and saves it. A batch's record says which date and zone its
expiry and other date checks use, beside its states. Each page passes axe in both themes.
"""

import re
from typing import Any, cast

import pytest
from browser import setup_link_token
from org_world import World
from playwright.sync_api import Browser, Page, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    PAGE_ERRORS,
    WATCH_CSP,
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    watch,
    world,
)

from iki_server.audit.models import AuditEvent
from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.org.calendar import project_date
from iki_server.setup.models import Installation

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

BATCH = "acme/protein.Batch"


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_setup_offers_the_browsers_time_zone_and_keeps_the_choice(
    browser: Browser, server: Server, color_scheme: str
) -> None:
    """The setup link's page tells Iki the browser's zone, so the next step suggests it."""
    Installation.objects.update_or_create(
        pk=1, defaults={"organization_name": "", "setup_completed_at": None}
    )
    token = setup_link_token()
    context = browser.new_context(
        base_url=server.url,
        color_scheme=color_scheme,  # type: ignore[arg-type]
        # Not Kolkata: Chromium still names that zone by its old IANA name, Asia/Calcutta.
        timezone_id="Asia/Tokyo",
    )
    try:
        context.add_init_script(WATCH_CSP)
        page = watch(context.new_page())
        # The page takes the code from the fragment and continues.
        page.goto(f"/setup/#{token}")
        page.wait_for_url(re.compile(r"/setup/organization/$"))
        zone = page.get_by_label("Deployment time zone")
        expect(zone).to_have_value("Asia/Tokyo")
        expect(zone.locator("option:checked")).to_have_text("Asia/Tokyo (UTC+9)")
        expect(page.get_by_text("New projects start in this time zone.")).to_be_visible()
        assert page.evaluate("""async () => {
            const fonts = await document.fonts.load('13px "Inter Variable"');
            return fonts.length > 0 && fonts.every(font => font.status === 'loaded');
        }""")
        # Firefox can cancel the setup link page's font when that page redirects.
        # The destination must still load the font and pass the console and axe checks.
        canceled_font = f"status=2152398850 source: {server.url}/static/iki/fonts/"
        PAGE_ERRORS[page][:] = [
            error
            for error in PAGE_ERRORS[page]
            if not ("downloadable font: download failed" in error and canceled_font in error)
        ]
        assert_clean(page)

        # Sent back for its name, it keeps the zone chosen.
        zone.select_option("Europe/Berlin")
        page.get_by_role("button", name="Continue").click()
        expect(page.get_by_label("Organization name")).to_have_attribute("aria-invalid", "true")
        expect(zone).to_have_value("Europe/Berlin")

        page.get_by_label("Organization name").fill("Example Bio")
        page.get_by_role("button", name="Continue").click()
        page.wait_for_url(re.compile(r"/setup/identity-provider/$"))
        assert Installation.get().time_zone == "Europe/Berlin"
    finally:
        context.close()


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_org_admin_sets_the_zone_new_projects_start_in(
    open_as: Any, world: World, color_scheme: str
) -> None:
    page: Page = open_as("org_admin", "/admin/time-zone/", color_scheme)
    expect(page.get_by_role("heading", level=1)).to_have_text("Deployment time zone")
    link = page.get_by_role("navigation", name="Admin").get_by_role("link", name="Time zone")
    expect(link).to_have_attribute("aria-current", "page")
    picker = page.get_by_role("combobox", name="Time zone for new projects")
    expect(picker).to_have_value(Installation.get().time_zone)
    assert_clean(page)

    picker.fill("tokyo")
    page.get_by_role("option", name="Asia/Tokyo (UTC+9)").click()
    expect(picker).to_have_value("Asia/Tokyo (UTC+9)")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("New projects start in Asia/Tokyo (UTC+9) now.")).to_be_visible()
    assert Installation.get().time_zone == "Asia/Tokyo"
    assert AuditEvent.objects.filter(action="deployment.time_zone_changed").exists()
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_records_states_say_which_date_its_checks_use(
    open_as: Any, world: World, color_scheme: str
) -> None:
    world.project.time_zone = "Asia/Tokyo"
    world.project.save(update_fields=["time_zone"])
    made = entities.create(
        world.users["editor"], BATCH, world.project, {"name": "Lot 12", "expires_on": "2027-06-30"}
    )
    batch = cast("Entity", made.entity)
    today = project_date("Asia/Tokyo").today
    page: Page = open_as("editor", f"/entities/{batch.hrid}/", color_scheme)
    states = page.get_by_role("region", name="States")
    expect(states).to_contain_text(
        f"Date checks use {today.day} {today:%b %Y}, today in Asia/Tokyo (UTC+9)."
    )
    assert_clean(page)

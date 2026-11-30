# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A record's times, in real browsers: an analyst in New York saves when a batch's run
starts and ends, and the record reads them back in her time zone, saying which, to the
second where she gave the second; after a reload too. A colleague in Tokyo reads the same
moments in his, on the record, its revision and the grid, where the column he chose stays
shown when he comes back. A record signed with times opens for its signers, and for whoever
reads it once it's signed. An edit in Los Angeles to a name or a note never moves a time it
didn't change, as its clocks go back or to the microsecond; a time the clocks showed twice
is asked about, and one they never showed refused. Each engine's Intl refuses a
format that names the time zone alongside `dateStyle`, which once threw on every page that
showed a time."""

import re
from typing import Any, cast

import pytest
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    _lab_roles,
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)
from test_signatures import ready, signed

from iki_server.entities import services as entities
from iki_server.entities.models import Entity

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

BATCH = "acme/protein.Batch"
#: 09:30:15 and 17:45 in New York on 1 March 2026, UTC-5 then.
STARTS_NY, ENDS_NY = "1 Mar 2026, 09:30:15 GMT-5", "1 Mar 2026, 17:45 GMT-5"
#: The same moments in Tokyo, UTC+9: the end is the next day there.
STARTS_TOKYO, ENDS_TOKYO = "1 Mar 2026, 23:30:15 GMT+9", "2 Mar 2026, 07:45 GMT+9"


def test_a_saved_time_reads_back_in_each_readers_time_zone(open_as: Any, world: World) -> None:
    made = entities.create(world.users["editor"], BATCH, world.project, {"name": "Lot 12"})
    batch = cast("Entity", made.entity)

    page: Page = open_as("editor", f"/entities/{batch.hrid}/", timezone_id="America/New_York")
    page.get_by_role("link", name="Edit", exact=True).click()
    starts = page.get_by_label(re.compile("^Starts at"))
    page.get_by_text("In your time zone (America/New_York).").first.wait_for()
    starts.fill("2026-03-01T09:30:15")
    page.get_by_label(re.compile("^Ends at")).fill("2026-03-01T17:45")
    page.get_by_role("textbox", name=re.compile("^Reason")).fill("Run times from the log")
    page.get_by_role("button", name="Save changes").click()
    page.get_by_text(f"Saved revision 2 of {batch.hrid}.").wait_for()
    saved = entities.current_values_of([Entity.objects.get(pk=batch.pk)])[batch.pk]
    assert (saved["starts_at"].isoformat(), saved["ends_at"].isoformat()) == (
        "2026-03-01T14:30:15+00:00",
        "2026-03-01T22:45:00+00:00",
    )

    def reads(page: Page, starts: str, ends: str) -> None:
        values = page.get_by_role("region", name="Values")
        expect(values.get_by_text(starts, exact=True)).to_be_visible()
        expect(values.get_by_text(ends, exact=True)).to_be_visible()
        assert values.locator("time").evaluate_all(
            "times => times.map(t => t.getAttribute('datetime'))"
        ) == ["2026-03-01T14:30:15Z", "2026-03-01T22:45:00Z"]

    reads(page, STARTS_NY, ENDS_NY)
    assert_clean(page)
    page.reload()
    reads(page, STARTS_NY, ENDS_NY)
    assert_clean(page)
    page.context.close()

    page = open_as("viewer", f"/entities/{batch.hrid}/", timezone_id="Asia/Tokyo")
    reads(page, STARTS_TOKYO, ENDS_TOKYO)
    assert_clean(page)
    page.goto(f"/entities/{batch.hrid}/revisions/2/")
    expect(page.get_by_role("main")).to_contain_text(STARTS_TOKYO)
    expect(page.get_by_role("main")).to_contain_text(ENDS_TOKYO)
    assert_clean(page)
    page.goto(f"/projects/{world.project.slug}/entities/?type={BATCH}")
    grid = page.get_by_role("table", name="1 batch")
    # Not among its key fields: shown on asking.
    page.get_by_role("button", name="Columns").click()
    page.get_by_role("checkbox", name="Starts at").check()
    page.keyboard.press("Escape")
    expect(grid.get_by_role("row", name=re.compile("Lot 12"))).to_contain_text(STARTS_TOKYO)
    assert_clean(page)
    # His choice of columns is kept in his browser: the list opens with it again.
    page.reload()
    grid = page.get_by_role("table", name="1 batch")
    expect(grid.get_by_role("columnheader", name=re.compile("^Starts at"))).to_be_visible()
    expect(grid.get_by_role("row", name=re.compile("Lot 12"))).to_contain_text(STARTS_TOKYO)
    assert_clean(page)
    page.context.close()


def test_a_record_signed_with_times_opens_for_its_signers(open_as: Any, world: World) -> None:
    """A batch's certification is signed twice: once its reviewer has signed, QA opens it
    to give the second signature; once both have, anyone who reads it sees it signed."""
    ready(world)
    _lab_roles(world, editor=("reviewer",), admin=("reviewer", "qa"))
    made = entities.create(
        world.users["editor"],
        BATCH,
        world.project,
        {
            "name": "Lot 14",
            "result": "pass",
            "starts_at": "2026-03-01T14:30:15Z",
            "ends_at": "2026-03-01T22:45:00Z",
        },
    )
    batch = cast("Entity", made.entity)
    signed(world, "editor", str(batch.pk), "certified")

    page: Page = open_as("admin", f"/entities/{batch.hrid}/", timezone_id="America/New_York")
    values = page.get_by_role("region", name="Values")
    expect(values.get_by_text(STARTS_NY, exact=True)).to_be_visible()
    expect(values.get_by_text(ENDS_NY, exact=True)).to_be_visible()
    wanted = page.get_by_role("list", name="Signatures for Certified")
    expect(wanted.get_by_role("button", name=re.compile("^Sign: "))).to_be_enabled()
    assert_clean(page)
    page.context.close()

    signed(world, "admin", str(batch.pk), "certified")
    page = open_as("viewer", f"/entities/{batch.hrid}/", timezone_id="Asia/Tokyo")
    values = page.get_by_role("region", name="Values")
    expect(values.get_by_text(STARTS_TOKYO, exact=True)).to_be_visible()
    expect(values.get_by_text(ENDS_TOKYO, exact=True)).to_be_visible()
    expect(page.get_by_role("list", name="Signatures given").get_by_role("listitem")).to_have_count(
        2
    )
    assert_clean(page)
    page.context.close()


def test_an_edit_never_moves_a_time_it_didnt_change(open_as: Any, world: World) -> None:
    # An instrument wrote these to the microsecond. 09:30 UTC on 1 November 2026 is the
    # second time Los Angeles' clocks showed 01:30, as they went back an hour.
    stored = {
        "name": "Lot 15",
        "starts_at": "2026-11-01T09:30:00.123456Z",
        "ends_at": "2026-11-01T10:15:00Z",
        "readings": [
            {"at": "2026-11-01T09:30:00Z", "note": "Clear"},
            {"at": "2026-10-15T12:34:56.789123Z", "note": "Turbid"},
        ],
    }
    made = entities.create(world.users["editor"], BATCH, world.project, stored)
    batch = cast("Entity", made.entity)

    def times() -> list[str]:
        saved = entities.current_values_of([Entity.objects.get(pk=batch.pk)])[batch.pk]
        return [
            saved["starts_at"].isoformat(),
            saved["ends_at"].isoformat(),
            *(r["at"].isoformat() for r in saved["readings"]),
        ]

    kept = [
        "2026-11-01T09:30:00.123456+00:00",
        "2026-11-01T10:15:00+00:00",
        "2026-11-01T09:30:00+00:00",
        "2026-10-15T12:34:56.789123+00:00",
    ]
    assert times() == kept

    def save(page: Page, revision: int) -> None:
        page.get_by_role("textbox", name=re.compile("^Reason")).fill("Corrected from the log")
        page.get_by_role("button", name="Save changes").click()
        page.get_by_text(f"Saved revision {revision} of {batch.hrid}.").wait_for()

    page: Page = open_as(
        "editor", f"/entities/{batch.hrid}/edit/", timezone_id="America/Los_Angeles"
    )
    starts = page.get_by_label(re.compile("^Starts at"))
    expect(starts).to_have_value("2026-11-01T01:30:00.123")
    first = page.get_by_role("group", name="Readings, row 1")
    expect(first.get_by_label(re.compile("^Read at"))).to_have_value("2026-11-01T01:30")
    # Which 01:30 it is shows with it.
    expect(first.get_by_role("radio", name=re.compile("UTC-08:00"))).to_be_checked()
    page.get_by_role("textbox", name=re.compile("^Name")).fill("Lot 15b")
    first.get_by_role("textbox", name=re.compile("^Note")).fill("Amber precipitate")
    save(page, 2)
    assert times() == kept
    saved = entities.current_values_of([Entity.objects.get(pk=batch.pk)])[batch.pk]
    assert [r["note"] for r in saved["readings"]] == ["Amber precipitate", "Turbid"]
    assert_clean(page)

    # A time typed where the clocks show it twice is asked about, and saved as chosen.
    page.goto(f"/entities/{batch.hrid}/edit/")
    ends = page.get_by_label(re.compile("^Ends at"))
    ends.fill("2026-11-01T01:45")
    which = page.get_by_role("group", name=re.compile("^01:45 happens twice on 1 Nov 2026"))
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text(re.compile("Choose which")).first).to_be_visible()
    which.get_by_role("radio", name=re.compile("^01:45 at UTC-08:00 \\(09:45 UTC\\)")).check()
    save(page, 3)
    assert times() == [kept[0], "2026-11-01T09:45:00+00:00", *kept[2:]]
    assert_clean(page)

    # One the clocks never showed is refused, as it's typed.
    page.goto(f"/entities/{batch.hrid}/edit/")
    ends = page.get_by_label(re.compile("^Ends at"))
    ends.fill("2026-03-08T02:30")
    expect(page.get_by_text(re.compile("02:30 doesn’t happen on 8 Mar 2026"))).to_be_visible()
    expect(ends).to_have_attribute("aria-invalid", "true")
    page.context.close()

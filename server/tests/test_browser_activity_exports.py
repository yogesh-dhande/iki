# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""An Auditor asks for the activity log as a CSV in the browser: a large file is prepared
while they read on, leave or come back, and the page says when it's ready, without moving
what they're reading or their focus. Each state passes axe in both themes and fits a phone's
width and 200% zoom."""

import csv
import io
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Page, expect
from real_server import Server, run_tasks
from test_browser import (  # noqa: F401 - fixtures
    FADES_DONE,
    PAGE_ERRORS,
    _orm_beside_playwright,
    assert_clean,
    assert_no_page_errors,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import clock
from iki_server.entities import record_exports
from iki_server.entities.models import EntityExport
from iki_server.org import holds

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

LOG = "/admin/audit/"
FILTERED = LOG + "?action=project.created"
#: More than are written while the request waits.
MANY = record_exports.INLINE + 20
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
#: Where screenshots go, when a run asks for them.
SHOTS = os.environ.get("IKI_ACTIVITY_EXPORT_SCREENSHOTS")


@pytest.fixture
def activity(world: World) -> None:
    AuditEvent.objects.bulk_create(
        AuditEvent(
            action="project.created",
            via="web",
            actor=world.users["admin"],
            actor_label="admin@example.com",
            project=world.project,
            target_label=f"Assay plate {number}",
        )
        for number in range(MANY)
    )


def made(world: World, **values: Any) -> EntityExport:
    now = clock.now()
    return EntityExport.objects.create(
        **{
            "requested_by": world.users["auditor"],
            "via": "web",
            "format": record_exports.ACTIVITY,
            "selection": "Organization audit log",
            "search": {"action": "project.created", "tz": "America/Los_Angeles"},
            "entities": [],
            "name": "Organization audit log.csv",
            "created_at": now - timedelta(minutes=2),
            "background": True,
            "done": 10_000,
            "size": 43_890_395,
            "sha256": "0" * 64,
            "finished_at": now,
            "expires_at": now + record_exports.KEPT,
            **values,
        }
    )


def shot(page: Page, name: str) -> None:
    # Not in WebKit: Playwright adds an inline style there to take one, which the CSP refuses.
    engine = page.context.browser.browser_type.name if page.context.browser else ""
    if SHOTS and engine != "webkit":
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        # The sidebar slides away as the screen narrows.
        page.wait_for_function(FADES_DONE)
        page.screenshot(path=str(Path(SHOTS) / f"{name}-{engine}.png"))


def state(page: Page, heading: str) -> Any:
    """The export's part of the page, once it says ``heading``. A large file's page asks
    again within 15 seconds."""
    region = page.get_by_role("region", name=heading, exact=True)
    expect(region).to_be_visible(timeout=30_000)
    return region


def downloaded(page: Page, link: Any, to: Path) -> list[dict[str, str]]:
    with page.expect_download() as downloading:
        link.press("Enter")
    assert downloading.value.suggested_filename.endswith(".csv")
    downloading.value.save_as(to)
    return list(csv.DictReader(io.StringIO(to.read_text())))


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
@pytest.mark.usefixtures("activity")
def test_a_large_file_is_prepared_while_the_auditor_reads_on(
    open_as: Any, server: Server, color_scheme: str, tmp_path: Path
) -> None:
    page: Page = open_as("auditor", FILTERED, color_scheme)
    ask = page.get_by_role("button", name="Export as CSV")
    ask.focus()
    page.keyboard.press("Enter")
    preparing = state(page, "Preparing your CSV")
    expect(preparing).to_contain_text("This page will say when it’s ready.")
    assert_clean(page)
    # Reading an event well below, with the keyboard, while it's prepared.
    event = page.get_by_role("list", name="Activity").get_by_role("listitem").nth(12)
    details = event.get_by_text("Details", exact=True)
    details.focus()
    details.evaluate("e => window.scrollBy(0, e.getBoundingClientRect().top - 200)")
    before = details.evaluate("e => e.getBoundingClientRect().top")
    page.evaluate(
        """() => {
          const live = document.querySelector('.export-state [role=status]');
          window.__live = live;
          window.__said = [];
          new MutationObserver(() => window.__said.push(live.innerText))
            .observe(live, { childList: true, subtree: true, characterData: true });
        }"""
    )
    # It's asked for again, and nothing is said or moved while it's the same.
    for _ in range(2):
        with page.expect_response(lambda r: r.url.endswith("?state")):
            pass
    assert page.evaluate("window.__said") == []
    with run_tasks(server.env):
        ready = state(page, "Your CSV is ready")
    assert details.evaluate("e => e === document.activeElement")
    after = details.evaluate("e => e.getBoundingClientRect().top")
    assert abs(after - before) <= 1, (before, after)
    # Said once, in the live region that was there from the start.
    said = page.evaluate("window.__said")
    assert len(said) == 1 and said[0].startswith("Your CSV is ready"), said
    assert page.evaluate("window.__live === document.querySelector('.export-state [role=status]')")
    expect(ready).to_contain_text(f"{MANY} rows, ")
    assert_clean(page)
    # Ready, it isn't asked for again.
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))
    page.wait_for_timeout(4000)
    assert asked == []
    rows = downloaded(page, ready.get_by_role("link", name="Download CSV"), tmp_path / "log.csv")
    assert len(rows) == MANY and {row["Action"] for row in rows} == {"project.created"}
    assert_no_page_errors(page)


@pytest.mark.usefixtures("activity")
def test_leaving_and_coming_back_finds_the_file(
    open_as: Any, server: Server, tmp_path: Path
) -> None:
    page: Page = open_as("auditor", FILTERED)
    page.get_by_role("button", name="Export as CSV").click()
    state(page, "Preparing your CSV")
    page.goto("/projects/")
    page.goto(LOG)
    files = page.get_by_role("region", name="Your CSV files")
    file = files.get_by_role("listitem")
    expect(file).to_contain_text("What: Created a project")
    expect(file).to_contain_text("Being prepared")
    assert_clean(page)
    file.get_by_role("link", name="Activity up to").click()
    state(page, "Preparing your CSV")
    with run_tasks(server.env):
        state(page, "Your CSV is ready")
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    crumbs.get_by_role("link", name="Audit log").click()
    expect(file).to_contain_text(f"{MANY} rows, ")
    expect(file).to_contain_text("will be deleted on")
    assert_clean(page)
    link = file.get_by_role("link", name="Download activity up to")
    assert len(downloaded(page, link, tmp_path / "log.csv")) == MANY


def test_a_file_that_fails_says_why_and_can_be_asked_for_again_by_keyboard(
    open_as: Any, world: World
) -> None:
    AuditEvent.objects.create(action="project.created", via="web", project=world.project)
    file = made(world, state="writing", done=0, size=None, expires_at=None, finished_at=None)
    page: Page = open_as("auditor", f"/admin/audit/exports/{file.pk}/")
    state(page, "Preparing your CSV")
    EntityExport.objects.filter(pk=file.pk).update(
        state="failed", error="The CSV exceeds 78 GiB. Choose a shorter date range."
    )
    failed = state(page, "Your CSV couldn’t be made")
    expect(failed.get_by_role("status")).to_contain_text("Choose a shorter date range.")
    assert_clean(page)
    # From the top of the page: the button comes after the page's navigation.
    page.get_by_role("link", name="Skip to content").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    again = failed.get_by_role("button", name="Export again")
    if page.context.browser and page.context.browser.browser_type.name != "webkit":
        assert again.evaluate("e => e === document.activeElement")
    again.focus()
    page.keyboard.press("Enter")
    ready = state(page, "Your CSV is ready")
    expect(ready).to_contain_text("1 row, ")
    assert str(file.pk) not in page.url


def test_a_page_that_cant_reach_iki_says_so_until_it_can(open_as: Any, world: World) -> None:
    file = made(world, state="queued")
    page: Page = open_as("auditor", f"/admin/audit/exports/{file.pk}/")
    region = state(page, "Preparing your CSV")
    trouble = region.get_by_text("Iki couldn’t check whether it’s ready.")
    expect(trouble).to_be_hidden()
    page.route("**/*?state", lambda route: route.abort())
    expect(trouble).to_be_visible(timeout=15_000)
    page.unroute("**/*?state")
    expect(trouble).to_be_hidden(timeout=15_000)
    EntityExport.objects.filter(pk=file.pk).update(state="ready")
    state(page, "Your CSV is ready")
    expect(trouble).to_have_count(0)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
@pytest.mark.usefixtures("activity")
def test_every_state_is_accessible_and_fits_any_screen(
    open_as: Any, world: World, color_scheme: str
) -> None:
    past = clock.now() - timedelta(days=1)
    states = {
        "preparing": made(world, state="queued"),
        "ready": made(world, state="ready"),
        "held": made(world, state="ready", expires_at=past, projects=[world.project.pk]),
        "failed": made(
            world,
            state="failed",
            error=(
                "Something went wrong while writing the file. Export again, "
                "and tell your administrator if it keeps failing."
            ),
        ),
        "deleted": made(world, state="expired", expires_at=past),
    }
    holds.place(world.users["org_admin"], world.project, "Keep these records.")
    page: Page = open_as("auditor", LOG, color_scheme, "America/Los_Angeles")

    def on_each_screen(name: str) -> None:
        # A desktop, 200% zoom on it, and a phone.
        for screen, width, height in (("desktop", 1280, 900), ("zoom", 640, 450)):
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate(NO_SIDEWAYS_SCROLL), (name, screen)
            shot(page, f"{name}-{color_scheme}-{screen}")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate(NO_SIDEWAYS_SCROLL), name
        assert_clean(page)
        shot(page, f"{name}-{color_scheme}-phone")
        page.set_viewport_size({"width": 1280, "height": 900})
        assert_clean(page)

    on_each_screen("log")
    for name, file in states.items():
        page.goto(f"/admin/audit/exports/{file.pk}/")
        on_each_screen(name)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_refusal_is_a_page_that_takes_the_focus(
    open_as: Any, world: World, color_scheme: str
) -> None:
    """Asking for a fourth, reading with filters that can't be, and downloading a file with
    comments that can no longer be read."""
    page: Page = open_as("auditor", LOG, color_scheme)
    AuditEvent.objects.bulk_create(
        AuditEvent(action="project.created", via="web", project=world.project) for _ in range(MANY)
    )
    for _ in range(3):
        made(world, state="queued")
    page.get_by_role("button", name="Export as CSV").click()
    refused = page.get_by_role("alert", name="Your CSV wasn’t started")
    expect(refused).to_be_focused()
    expect(refused).to_contain_text("Export again when one of them is ready.")
    expect(page.get_by_role("region", name="Your CSV files").get_by_role("listitem")).to_have_count(
        3
    )
    answered_with_an_error(page)
    shot(page, f"waiting-{color_scheme}-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    shot(page, f"waiting-{color_scheme}-phone")
    page.set_viewport_size({"width": 1280, "height": 900})

    page.goto(LOG + "?since=yesterday")
    wrong = page.get_by_role("alert", name="There’s a problem")
    expect(wrong).to_be_focused()
    expect(page.get_by_role("button", name="Export as CSV")).to_have_count(0)
    assert_clean(page)
    shot(page, f"filters-{color_scheme}-desktop")

    file = made(world, state="ready")
    EntityExport.objects.filter(pk=file.pk).update(references=[world.project.pk])
    page.goto(f"/admin/audit/exports/{file.pk}/download/")
    state(page, "You can’t download this CSV")
    answered_with_an_error(page)
    shot(page, f"comments-{color_scheme}-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    shot(page, f"comments-{color_scheme}-phone")


def answered_with_an_error(page: Page) -> None:
    """Clean but for the browser's own line saying the page's status was an error."""
    errors = PAGE_ERRORS[page]
    errors[:] = [error for error in errors if "Failed to load resource" not in error]
    assert_clean(page)

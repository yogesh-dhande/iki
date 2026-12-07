# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Actions in the ⌘K palette (ADR 0374), in real browsers: an action is found by typing,
opens its run form in the only project its person may run it in, and asks which project
first when two would do. Each step passes axe in both themes, its targets are at least
24 pixels, nothing shifts, and it fits a phone's width."""

import re
from collections import Counter
from typing import Any
from urllib.parse import urlsplit

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, Request, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    found,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.org.models import Project, ProjectMembership, ProjectRole

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

ALIGN = "acme/protein.align_pair"
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
SHIFTS = """() => performance.getEntriesByType('layout-shift')
    .filter((e) => !e.hadRecentInput).reduce((sum, e) => sum + e.value, 0)"""


def enzymes(world: World) -> Project:
    """A second project where the admin runs actions, and one where they only read."""
    admin = world.users["admin"]
    project = Project.objects.create(team=world.team, name="Enzymes")
    ProjectMembership.objects.create(project=project, user=admin, role=ProjectRole.EDITOR)
    reading = Project.objects.create(team=world.team, name="Stability Reads")
    ProjectMembership.objects.create(project=reading, user=admin, role=ProjectRole.VIEWER)
    return project


def at_least_24(*targets: Locator) -> None:
    """WCAG 2.5.8's minimum target size."""
    for target in targets:
        box = target.bounding_box()
        assert box is not None and box["width"] >= 24 and box["height"] >= 24, (target, box)


def no_shift(page: Page, browser_name: str) -> None:
    """Nothing on the page moved by itself: only Chromium reports layout shifts."""
    if browser_name == "chromium":
        assert page.evaluate(SHIFTS) == 0


def find_align(page: Page) -> tuple[Locator, Locator]:
    page.keyboard.press("ControlOrMeta+k")
    dialog = page.get_by_role("dialog", name="Search everything")
    box = dialog.get_by_role("combobox")
    expect(box).to_be_focused()
    box.fill("align two")
    actions = found(dialog.get_by_role("group", name="Actions"))
    expect(actions.get_by_role("option")).to_have_count(1)
    return dialog, actions.get_by_role("option")


def the_run_form(page: Page, project: str) -> None:
    page.wait_for_url(re.compile(rf"/projects/{project}/runs/new/\?action=acme%2Fprotein"))
    page.get_by_role("heading", name="Run an action").wait_for()
    expect(page.get_by_role("combobox", name="Action", exact=True)).to_have_value(ALIGN)
    expect(page.get_by_role("combobox", name="Query", exact=True)).to_be_visible()
    expect(page.get_by_role("combobox", name="Target", exact=True)).to_be_visible()


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_action_found_by_typing_runs_in_its_only_project(
    open_as: Any, world: World, browser_name: str, color_scheme: str
) -> None:
    page = open_as("admin", "/projects/", color_scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    dialog, align = find_align(page)
    expect(align).to_contain_text("Align two proteins")
    expect(align).to_contain_text("Action · Acme/protein")
    expect(align).to_contain_text("Kinase Atlas")
    expect(align).to_have_attribute("aria-selected", "true")
    expect(dialog.get_by_role("button", name="Actions 1")).to_be_visible()
    at_least_24(dialog.get_by_role("button", name="Actions 1"))
    no_shift(page, browser_name)
    assert_clean(page)
    page.keyboard.press("Enter")
    the_run_form(page, "kinase-atlas")
    expect(dialog).to_be_hidden()
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_action_runnable_in_two_projects_asks_which_first(
    open_as: Any, world: World, browser_name: str, color_scheme: str
) -> None:
    enzymes(world)
    page = open_as("admin", "/projects/", color_scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    dialog, align = find_align(page)
    expect(align).to_contain_text("2 projects")
    box = dialog.get_by_role("combobox")
    page.keyboard.press("Enter")
    # The same box now chooses among the projects where it may run, and no others.
    where = dialog.get_by_role("listbox", name="Projects to run Align two proteins in")
    options = where.get_by_role("option")
    expect(options).to_have_count(2)
    expect(options).to_contain_text(["Enzymes", "Kinase Atlas"])
    expect(box).to_be_focused()
    expect(box).to_have_value("")
    expect(box).to_have_accessible_name("Choose a project to run Align two proteins in")
    assert box.get_attribute("aria-activedescendant") == options.first.get_attribute("id")
    expect(dialog.get_by_role("status")).to_have_text(
        "Choose a project to run Align two proteins in: 2 projects. Esc goes back."
    )
    expect(dialog).to_contain_text("In the 2 projects where you may run it")
    expect(dialog).not_to_contain_text("Stability Reads")
    back = dialog.get_by_role("button", name="Back to the results", exact=True)
    at_least_24(back, options.first, options.nth(1))
    no_shift(page, browser_name)
    assert_clean(page)
    # Esc goes back to what was found, with the action active, and the palette stays.
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    expect(box).to_have_value("align two")
    expect(align).to_have_attribute("aria-selected", "true")
    expect(box).to_be_focused()
    # Typing narrows the projects; ↵ opens the run form in the one chosen.
    page.keyboard.press("Enter")
    expect(options).to_have_count(2)
    box.press_sequentially("kin")
    expect(options).to_have_count(1)
    expect(options).to_contain_text(["Kinase Atlas"])
    page.keyboard.press("Enter")
    the_run_form(page, "kinase-atlas")
    expect(dialog).to_be_hidden()
    assert_clean(page)


def test_choosing_where_an_action_runs_fits_a_phone(
    open_as: Any, world: World, browser_name: str
) -> None:
    enzymes(world)
    page = open_as("admin", "/work/")
    page.set_viewport_size({"width": 390, "height": 844})
    dialog, align = find_align(page)
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    align.click()
    options = dialog.get_by_role("listbox", name=re.compile("^Projects to run")).get_by_role(
        "option"
    )
    expect(options).to_have_count(2)
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    box = dialog.bounding_box()
    assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= 390
    back = dialog.get_by_role("button", name="Esc: back to the results")
    at_least_24(
        back, dialog.get_by_role("button", name="Back to the results", exact=True), options.first
    )
    no_shift(page, browser_name)
    assert_clean(page)
    back.click()
    expect(align).to_be_visible()
    align.click()
    dialog.get_by_role("option", name="Enzymes").click()
    enzyme = Project.objects.get(name="Enzymes")
    the_run_form(page, enzyme.slug)
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)


def test_the_palettes_requests_opening_finding_and_choosing(open_as: Any, world: World) -> None:
    """Opening the palette asks the server once; finding an action is the search's own
    request, and choosing its project asks nothing more."""
    enzymes(world)
    page = open_as("admin", "/projects/")
    page.get_by_role("heading", level=1).wait_for()
    asked: Counter[str] = Counter()

    def sent(request: Request) -> None:
        url = urlsplit(request.url)
        if url.path.startswith("/api/v1/") and url.path != "/api/v1/events":
            asked[f"{request.method} {url.path}?{url.query}"] += 1

    page.on("request", sent)
    page.keyboard.press("ControlOrMeta+k")
    dialog = page.get_by_role("dialog", name="Search everything")
    expect(dialog.get_by_role("combobox")).to_be_focused()
    dialog.get_by_text("Type to search everything you can read.").or_(
        dialog.get_by_role("group", name="Recently changed or run by you")
    ).first.wait_for()
    assert asked == Counter({"GET /api/v1/search?q=": 1}), asked
    asked.clear()
    dialog.get_by_role("combobox").fill("align two")
    found(dialog.get_by_role("group", name="Actions"))
    assert list(asked) == ["GET /api/v1/search?q=align%20two"], asked
    asked.clear()
    page.keyboard.press("Enter")
    expect(dialog.get_by_role("listbox", name=re.compile("^Projects to run"))).to_be_visible()
    page.keyboard.press("Escape")
    page.keyboard.press("Enter")
    expect(dialog.get_by_role("option", name="Enzymes")).to_be_visible()
    assert asked == Counter(), asked

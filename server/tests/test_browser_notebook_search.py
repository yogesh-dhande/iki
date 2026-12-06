# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Notebook search's passages (ADR 0363) in real browsers: a scientist searches a project's
notebook for a phrase from a transfection entry and sees the passage around it, marked,
with the section it's in; following it opens the entry at that revision on that block,
focused. The records grid says where each entry's words were, and the ⌘K palette shows the
passage and opens where it is. Each page passes axe, has targets of at least 24 pixels,
fits a phone's width and doesn't shift as it loads."""

from typing import Any
from uuid import UUID

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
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
from test_browser_notebook import (
    entry,
    fits_a_phone,
    notebook,
    protocol_entry,
    section,
    text,
)

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities import protocols

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

PHRASE = "HEK293 cells"
NO_SHIFT = """() => performance.getEntriesByType('layout-shift')
    .filter((e) => !e.hadRecentInput).reduce((sum, e) => sum + e.value, 0)"""


def transfection(world: World) -> NotebookEntry:
    notebook(world)
    return entry(
        world,
        "HEK293 transfection, pIKI-12",
        [
            text("Plasmid maxiprep of pIKI-12 from the glycerol stock; A260/280 1.86."),
            section("Day 1: transfection"),
            text(
                "Seeded 2e5 HEK293 cells per well of a 6-well plate in DMEM with 10% FBS, "
                "then transfected 2 µg pIKI-12 with PEI at 3:1 the next morning."
            ),
            section("Day 3: harvest"),
            text("GFP-positive cells by flow: 64% of live singlets."),
        ],
    )


def at_least_24(*targets: Locator) -> None:
    """WCAG 2.5.8's minimum target size."""
    for target in targets:
        box = target.bounding_box()
        assert box is not None and box["width"] >= 24 and box["height"] >= 24, (target, box)


def no_shift(page: Page, browser_name: str) -> None:
    if browser_name == "chromium":
        assert page.evaluate(NO_SHIFT) == 0


def landed(page: Page, made: NotebookEntry) -> Locator:
    """The entry's revision, opened on the block the passage is in: focused and marked."""
    expect(page.get_by_role("heading", level=1)).to_contain_text(made.hrid)
    block = page.locator(".nb-block-found")
    expect(block).to_have_count(1)
    expect(block).to_contain_text("Seeded 2e5 HEK293 cells per well")
    expect(block).to_be_focused()
    assert "#block-" in page.url
    return block


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_notebook_search_shows_the_passage_and_opens_its_block(
    open_as: Any, world: World, color_scheme: str, browser_name: str
) -> None:
    made = transfection(world)
    slug = world.project.slug
    page = open_as("viewer", f"/projects/{slug}/notebook/?q=hek293+cells", color_scheme)
    matches = page.get_by_role("list", name=f"Found in {made.hrid}")
    link = found(matches.get_by_role("link"))
    expect(link).to_have_count(1)
    expect(link).to_contain_text("Text in “Day 1: transfection”, revision 1")
    expect(link).to_contain_text("Seeded 2e5 HEK293 cells per well")
    expect(link.locator("mark")).to_have_text(PHRASE)
    at_least_24(link)
    no_shift(page, browser_name)
    assert_clean(page)
    fits_a_phone(page)
    at_least_24(link)

    link.click()
    landed(page, made)
    assert_clean(page)
    fits_a_phone(page)


def test_the_records_grid_says_where_an_entry_s_words_are(
    open_as: Any, world: World, browser_name: str
) -> None:
    made = transfection(world)
    page = open_as("viewer", "/entities/?q=GFP-positive")
    grid = page.get_by_role("table").first
    cell = found(grid.get_by_role("link", name="Text in “Day 3: harvest”, revision 1", exact=False))
    expect(cell.locator("mark")).to_have_text("GFP-positive")
    expect(grid.get_by_role("columnheader", name="Found in")).to_be_visible()
    at_least_24(cell)
    no_shift(page, browser_name)
    assert_clean(page)
    cell.click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(made.hrid)
    block = page.locator(".nb-block-found")
    expect(block).to_contain_text("GFP-positive cells by flow")
    expect(block).to_be_focused()


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_search_everything_shows_an_entry_s_passage_and_opens_where_it_is(
    open_as: Any, world: World, color_scheme: str
) -> None:
    made = transfection(world)
    page = open_as("viewer", "/projects/", color_scheme)
    page.keyboard.press("ControlOrMeta+k")
    palette = page.get_by_role("dialog", name="Search everything")
    palette.get_by_role("combobox").fill(PHRASE)
    option = found(palette.get_by_role("group", name="Entities").get_by_role("option"))
    expect(option).to_have_count(1)
    expect(option).to_contain_text(made.hrid)
    expect(option).to_contain_text("Text in “Day 1: transfection”, revision 1:")
    expect(option.locator("mark")).to_have_text(PHRASE)
    assert_clean(page)
    fits_a_phone(page)
    assert_clean(page)
    page.keyboard.press("Enter")
    landed(page, made)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_deviation_is_found_and_opens_on_its_step(
    open_as: Any, world: World, color_scheme: str, browser_name: str
) -> None:
    """QA searches the notebook for what a scientist did in place of a protocol step: the
    deviation is found, and opens on that step at the revision that recorded it, with its
    outcome shown (QC3-012)."""
    notebook(world)
    made = protocol_entry(world, recorded=False)
    editor = world.users["editor"]
    run = protocols.run_at(editor, made, made.revision)
    assert run is not None
    thaw, count = (UUID(row["block_id"]) for row in run.steps)
    number = protocols.record_step(editor, made, thaw, "done", "", revision=made.revision)
    number = protocols.record_step(
        editor,
        made,
        count,
        "done_with_deviation",
        "Hemocytometer FAC-1182 cracked",
        "Counted on the Countess 3 automated counter",
        revision=number,
    )
    slug = world.project.slug
    page = open_as("viewer", f"/projects/{slug}/notebook/?q=countess", color_scheme)
    matches = page.get_by_role("list", name=f"Found in {made.hrid}")
    link = found(matches.get_by_role("link"))
    expect(link).to_have_count(1)
    expect(link).to_contain_text(f"Deviation from a protocol step in “Passage”, revision {number}")
    expect(link.locator("mark")).to_have_text("Countess")
    at_least_24(link)
    no_shift(page, browser_name)
    assert_clean(page)
    fits_a_phone(page)
    at_least_24(link)

    link.click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(made.hrid)
    step = page.locator(".nb-block-found")
    expect(step).to_have_count(1)
    expect(step).to_contain_text("Count with trypan blue")
    expect(step).to_be_focused()
    assert f"/revisions/{number}/#block-" in page.url
    # The revision it opens shows what was done instead, on that step.
    expect(step).to_contain_text("Counted on the Countess 3 automated counter")
    assert_clean(page)
    fits_a_phone(page)

    # Why, too: the same step, found by the reason given.
    page.goto(f"/projects/{slug}/notebook/?q=FAC-1182")
    link = found(page.get_by_role("list", name=f"Found in {made.hrid}").get_by_role("link"))
    expect(link.locator("mark")).to_have_text("FAC-1182")
    link.click()
    expect(page.locator(".nb-block-found")).to_contain_text("Count with trypan blue")

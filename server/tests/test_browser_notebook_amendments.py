# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Amending a signed notebook entry (ADR 0361) in real browsers: an author amends a
released thermal shift entry with a reason, writes the corrected conclusion in the addendum
and signs it; then the original says, before anything it signed, that it's superseded and
which version is the current conclusion, the addendum says it's current and what it amends,
and the notebook's list labels both. Each page passes axe, in light and dark, and fits a
phone's width; a superseded entry's page reads each version it names once."""

import re
import sys
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Browser, Page, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    open_as,
    playwright,
    server,
    session_cookie,
    world,
)
from test_browser_notebook import document, entry, fits_a_phone, notebook, section, text
from test_browser_page_requests import measured
from test_signatures import signed

from iki_plugin_iki__core.models import NotebookEntry, NotebookEntry_amendment
from iki_server.entities import notebook_amendments
from iki_server.entities.models import Entity

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

REASON = "The Tm was read from well B4, the buffer blank, instead of B3."


def released(world: World) -> NotebookEntry:
    """A thermal shift entry its author has signed and released."""
    made = entry(
        world,
        "ABL1 thermal shift, plate 2",
        [section("Melt curves"), text("ABL1 melts at 52.4 °C with 10 µM imatinib.")],
    )
    signed(world, "editor", str(made.pk), "signed", field="review")
    made.refresh_from_db()
    return made


def status(page: Page) -> Any:
    """What the page says first: whether this version is the current conclusion."""
    note = (
        page.get_by_role("main")
        .get_by_role("note")
        .filter(has=page.get_by_role("heading", name=re.compile("conclusion|Superseded")))
    )
    note.wait_for()
    return note


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_author_amends_a_signed_entry_and_the_original_says_it_is_superseded(
    open_as: Any, world: World, color_scheme: str
) -> None:
    notebook(world)
    original = released(world)
    page = open_as("editor", f"/entities/{original.hrid}/", color_scheme)
    doc = document(page, original.title)
    # Signed off by its author: final, though no QA released it.
    doc.get_by_text("It’s signed, so it can’t change.", exact=False).wait_for()
    assert_clean(page)

    doc.get_by_role("button", name="Amend with a signed addendum").click()
    dialog = page.get_by_role("alertdialog", name=f"Amend {original.hrid} with a signed addendum")
    expect(dialog).to_contain_text(
        f"{original.hrid}, revision {original.revision}, stays exactly as it was signed"
    )
    dialog.get_by_role("textbox", name="Reason for the amendment").fill(REASON)
    assert_clean(page)
    dialog.get_by_role("button", name="Start the addendum").click()
    page.get_by_text(re.compile(r"^Started .+, an addendum to ")).wait_for()
    link = NotebookEntry_amendment.objects.get(record_id=original.pk)
    addendum = NotebookEntry.objects.get(pk=link.entity_id)
    assert link.record_revision == original.revision
    assert page.url.endswith(f"/entities/{addendum.hrid}/")

    # The addendum isn't the conclusion until it's signed and released.
    note = status(page)
    expect(note.get_by_role("heading")).to_have_text(
        "An addendum in review: not the current conclusion"
    )
    # Named in what it says and again in the chain's facts: each to the exact revision.
    amended = note.get_by_role(
        "link", name=f"{original.hrid} · {original.title}, revision {original.revision}"
    )
    expect(amended.first).to_be_visible()
    for href in amended.evaluate_all("links => links.map(link => link.getAttribute('href'))"):
        assert href == f"/entities/{original.hrid}/revisions/{original.revision}/"
    expect(note).to_contain_text(REASON)
    doc = document(page, addendum.title)
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Corrected: ABL1 melts at 48.2 °C with 10 µM imatinib, read from B3.")
    expect(doc.get_by_role("status")).to_have_text(re.compile(r"^Saved at "))
    assert_clean(page)
    signatures = page.get_by_role("region", name="Signatures")
    signatures.get_by_role("button", name="Checkpoint now").click()
    page.get_by_text(re.compile(r"^Checkpointed .+ Read the new revision, then sign\.$")).wait_for()
    # Signing itself leaves for the identity provider: it's given as if signed in again.
    signed(world, "editor", str(addendum.pk), "signed", field="review")
    addendum.refresh_from_db()

    page.reload()
    note = status(page)
    expect(note.get_by_role("heading")).to_have_text("The current conclusion")
    expect(note).to_contain_text(
        f"{addendum.hrid} is the current signed conclusion. It amends {original.hrid}, "
        f"revision {original.revision}, which it supersedes."
    )
    assert_clean(page)

    # The original, as signed, says first of all that it isn't the current conclusion.
    page.goto(f"/entities/{original.hrid}/")
    note = status(page)
    expect(note.get_by_role("heading")).to_have_text(f"Superseded by {addendum.hrid}")
    expect(note).to_contain_text("This version isn’t the current conclusion.")
    current = note.get_by_role(
        "link", name=f"{addendum.hrid} · {addendum.title}, revision {addendum.revision}"
    )
    expect(current.first).to_be_visible()
    for href in current.evaluate_all("links => links.map(link => link.getAttribute('href'))"):
        assert href == f"/entities/{addendum.hrid}/revisions/{addendum.revision}/"
    doc = document(page, original.title)
    expect(doc).to_contain_text("ABL1 melts at 52.4 °C")
    expect(doc.get_by_role("button", name="Amend with a signed addendum")).to_have_count(0)
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})
    note.get_by_role("link", name=f"Open the current conclusion, {addendum.hrid}").click()
    page.wait_for_url(f"**/entities/{addendum.hrid}/")
    expect(status(page).get_by_role("heading")).to_have_text("The current conclusion")

    # The notebook's list labels the superseded entry and links both exact revisions.
    page.goto(f"/projects/{world.project.slug}/notebook/")
    table = page.get_by_role("table", name=re.compile("Entries"))
    superseded = table.get_by_role("group", name="Superseded")
    expect(superseded).to_contain_text(
        f"This hit is revision {original.revision}. The current conclusion is "
        f"{addendum.hrid}, revision {addendum.revision}."
    )
    expect(table.get_by_role("group", name="Current conclusion")).to_contain_text(
        f"Amends {original.hrid}, revision {original.revision}."
    )
    # Each label wraps within its entry's cell rather than running under the next column.
    for group in (superseded, table.get_by_role("group", name="Current conclusion")):
        assert group.evaluate("hit => hit.scrollWidth <= hit.clientWidth")
    assert_clean(page)
    fits_a_phone(page)


def test_a_superseded_entry_reads_each_version_it_names_once(
    browser: Browser, server: Server, world: World
) -> None:
    notebook(world)
    original = released(world)
    saved = notebook_amendments.start(
        world.users["editor"],
        Entity.objects.get(pk=original.pk),
        original.revision,
        REASON,
        {"title": "Addendum: Tm read from B3", "body": [text("ABL1 melts at 48.2 °C.")]},
    )
    addendum = Entity.objects.get(pk=saved.entity.pk)
    signed(world, "editor", str(addendum.pk), "signed", field="review")
    cookie = session_cookie(world.users["editor"])
    with browser.new_context(base_url=server.url) as context:
        context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
        page = context.new_page()
        project_link = page.get_by_role("navigation", name="Main").get_by_role(
            "link", name=world.project.name, exact=True
        )
        heading = page.get_by_role("main").get_by_role(
            "heading", name=f"Superseded by {addendum.hrid}"
        )
        asked = measured(page, f"/entities/{original.hrid}/", heading, project_link)
        document(page, original.title)
        sys.stdout.write(f"\nsuperseded entry: {asked.total()} API requests\n")
        for request, count in sorted(asked.items()):
            sys.stdout.write(f"  {count} × {request}\n")
        # An entry's page, and one read to name the addendum that supersedes it.
        assert asked.total() <= 13, asked
        assert all(count == 1 for count in asked.values()), asked
        assert asked[f"GET /api/v1/entities/{addendum.pk}"] == 1, asked
        assert not any("/amendments" in request for request in asked), asked

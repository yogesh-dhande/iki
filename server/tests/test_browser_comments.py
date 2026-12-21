# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Discussion on a record (ADR 0362) in real browsers: a scientist asks a colleague about a
protein's molecular weight, mentioning them from the keyboard; the colleague answers from
their inbox and opens the thread from it; the asker resolves it, and the audit trail lists
what each did. On a notebook entry, a block's own button starts a thread pinned to the
entry's revision, and one pinned to an earlier revision says the block has changed since.
Search everything finds a comment and opens its thread. Each page passes axe, has targets
of at least 24 pixels and fits a phone's width."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    open_as,
    playwright,
    server,
    world,
)
from test_browser_notebook import entry, fits_a_phone, notebook, section, text

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities import comments
from iki_server.entities import services as entities
from iki_server.entities.models import CommentAnchor, CommentThread, Entity, Revision
from iki_server.notifications.models import Notification

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

QUESTION = "Is the molecular weight from the mature chain or the precursor?"


def discussion(page: Page) -> Locator:
    region = page.get_by_role("region", name=re.compile(r"^Discussion"))
    region.wait_for()
    return region


def at_least_24(*targets: Locator) -> None:
    """WCAG 2.5.8's minimum target size."""
    for target in targets:
        box = target.bounding_box()
        assert box is not None and box["width"] >= 24 and box["height"] >= 24, (target, box)


def dismiss_notices(page: Page, confirmation: str) -> None:
    """The page's confirmations at its foot stay over what scrolls under them until
    they're dismissed: dismissed, so axe measures the discussion's own targets."""
    # The page can show the result before its confirmation arrives beside earlier ones.
    area = page.locator(".notices")
    area.get_by_text(confirmation).wait_for()
    notices = area.get_by_role("button", name="Dismiss")
    while shown := notices.count():
        # They move as one before them goes: pressed where they are.
        notices.first.dispatch_event("click")
        expect(notices).to_have_count(shown - 1)


def lysozyme(world: World) -> Entity:
    made = entities.create(
        world.users["editor"],
        "acme/protein.Protein",
        world.project,
        {
            "sequence": "KVFGRCELAAAMKRHGLDNYRGYSLGNWVCAAKFESNFNTQATNRNTDGSTDYGILQINSRWWCNDGRTP",
            "name": "Lysozyme C",
        },
    ).entity
    return Entity.objects.get(pk=made.pk)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_question_is_asked_answered_from_the_inbox_and_resolved(
    open_as: Any, world: World, color_scheme: str
) -> None:
    record = lysozyme(world)
    viewer = world.users["viewer"].name
    page = open_as("editor", f"/entities/{record.hrid}/", color_scheme)
    region = discussion(page)
    expect(region).to_contain_text("they don’t change its values, its revisions or its")
    start = region.get_by_role("button", name="Start a discussion")
    start.click()
    box = region.get_by_role("textbox", name="Your comment")
    expect(box).to_be_focused()
    expect(region).to_contain_text("It’s on revision 1, as you read it.")
    page.keyboard.type("@vie")
    people = region.get_by_role("listbox", name="Mention someone")
    expect(people.get_by_role("option")).to_have_count(1)
    expect(people.get_by_role("option")).to_have_text(re.compile(viewer))
    assert_clean(page)
    page.keyboard.press("Enter")
    expect(people).to_have_count(0)
    page.keyboard.type(QUESTION)
    page.keyboard.press("ControlOrMeta+Enter")
    card = region.get_by_role("article", name="On the record")
    heading = card.get_by_role("heading", name="On the record")
    expect(heading).to_be_focused()
    expect(card).to_contain_text(f"@{viewer} {QUESTION}")
    expect(card.locator(".comment-mention")).to_have_text(f"@{viewer}")
    expect(card).to_contain_text("On revision 1, the current one.")
    resolve = card.get_by_role("button", name="Resolve the thread on the record")
    at_least_24(
        resolve,
        card.get_by_role("button", name="Edit your comment"),
        card.get_by_role("button", name="Delete your comment"),
        card.get_by_role("button", name="Reply"),
    )
    assert_clean(page)
    fits_a_phone(page)

    # The colleague is told, answers from their inbox, then opens the thread from it.
    told = Notification.objects.filter(recipient=world.users["viewer"])
    assert list(told.values_list("kind", flat=True)) == ["comment.mentioned"]
    inbox = open_as("viewer", "/notifications/", color_scheme)
    mentioned = f"You were mentioned on {record.hrid} · Lysozyme C"
    # It names the record and quotes the question, as it reads now.
    told_row = inbox.get_by_role("listitem").filter(has_text=mentioned)
    expect(told_row).to_contain_text(f"“@{viewer} {QUESTION}”")
    reply = inbox.get_by_role("button", name=f"Reply: {mentioned}")
    reply.click()
    answer = inbox.get_by_role("textbox", name=f"Reply to: {mentioned}")
    expect(answer).to_be_focused()
    inbox.keyboard.type("Mature chain: the 18-residue signal peptide is cleaved. <b>Not</b> HTML.")
    inbox.keyboard.press("ControlOrMeta+Enter")
    expect(reply).to_be_focused()
    assert_clean(inbox)
    fits_a_phone(inbox)
    inbox.set_viewport_size({"width": 1280, "height": 900})
    inbox.get_by_role("link", name=re.compile(re.escape(mentioned))).click()
    thread = discussion(inbox).get_by_role("article", name="On the record")
    expect(thread.get_by_role("heading", name="On the record")).to_be_focused()
    expect(thread).to_contain_text("<b>Not</b> HTML.")
    assert thread.locator("b").count() == 0
    # A reader can't resolve someone else's thread.
    expect(thread.get_by_role("button", name=re.compile("^Resolve"))).to_have_count(0)

    # The asker sees the answer live, and resolves the thread: focus moves to the toggle.
    expect(card).to_contain_text("signal peptide is cleaved")
    resolve.click()
    toggle = region.get_by_role("button", name="Show 1 resolved thread")
    expect(toggle).to_be_focused()
    page.keyboard.press("Enter")
    resolved = region.get_by_role("list", name="Resolved threads")
    expect(resolved).to_contain_text(f"Resolved by {world.users['editor'].name}")
    dismiss_notices(page, "Thread resolved.")
    assert_clean(page)

    # The audit trail lists the discussion, narrowed by person as the rest is.
    page.goto(f"/entities/{record.hrid}/audit/")
    trail = page.get_by_role("region", name="Discussion", exact=True)
    events = trail.get_by_role("listitem")
    expect(events).to_have_count(3)
    expect(events.nth(0)).to_contain_text("Resolved a thread on revision 1")
    expect(events.nth(1)).to_contain_text("Replied on revision 1")
    expect(events.nth(1)).to_contain_text(f"By {viewer}")
    expect(events.nth(2)).to_contain_text("Started a thread on revision 1")
    assert_clean(page)
    page.goto(f"/entities/{record.hrid}/audit/?person={world.users['viewer'].pk}")
    narrowed = page.get_by_role("region", name="Discussion", exact=True).get_by_role("listitem")
    expect(narrowed).to_have_count(1)
    expect(narrowed).to_contain_text("Replied on revision 1")
    fits_a_phone(page)

    # Back on the record, the section says what it holds until it's opened, then shows it.
    page.goto(f"/entities/{record.hrid}/")
    region = discussion(page)
    expect(region).to_contain_text("1 resolved thread.")
    expect(region.get_by_role("article")).to_have_count(0)
    region.get_by_role("button", name="Show the discussion").click()
    expect(region.get_by_role("heading", name="On the record")).to_be_focused()
    expect(region).to_contain_text("signal peptide is cleaved")
    assert_clean(page)


def test_a_block_s_button_starts_a_thread_pinned_to_the_entry_s_revision(
    open_as: Any, world: World
) -> None:
    notebook(world)
    made = entry(
        world,
        "HEK293 transfection, pIKI-12",
        [section("Transfection"), text("Seeded 2e5 HEK293 cells per well in DMEM.")],
    )
    first = Revision.objects.get(entity=made, number=1)
    seeded = NotebookEntry.objects.get(pk=made.pk)
    body = entities.current_values(seeded)["body"]
    block = body[1]["block_id"]
    earlier = comments.open_thread(
        first,
        world.users["admin"],
        anchor=CommentAnchor.SECTION,
        block_id=block,
        row_id=None,
        body="Which passage were the cells at?",
    )
    # The author rewrites the block in revision 2: the thread stays on revision 1.
    entities.update(
        world.users["editor"],
        seeded,
        {
            "body": [
                {**body[0], "date": "2026-11-30"},
                {**body[1], "prose": [{"text": "Seeded 3e5 cells (P12) per well."}]},
            ]
        },
        expected_revision=1,
    )
    page = open_as("editor", f"/entities/{made.hrid}/")
    button = page.get_by_role(
        "button", name="1 open thread on Text “Seeded 3e5 cells (P12) per well.”"
    )
    button.click()
    card = page.locator(f"#thread-{earlier.pk}").locator("xpath=ancestor::article")
    expect(page.locator(f"#thread-{earlier.pk}")).to_be_focused()
    expect(card).to_contain_text(
        "On revision 1. The record is at revision 2 now. "
        "It’s changed since: revision 2 reads differently."
    )
    expect(card).to_contain_text("Which passage were the cells at?")
    card.get_by_role("button", name=re.compile("^Show in the entry")).click()
    expect(page.locator(f"#block-{block}")).to_be_focused()
    assert_clean(page)

    # A new thread on the section heading, from its own button.
    page.get_by_role("button", name="Comment on Section “Transfection”").click()
    region = discussion(page)
    box = region.get_by_role("textbox", name="Your comment")
    expect(box).to_be_focused()
    expect(region.get_by_role("combobox", name="On")).to_have_value(body[0]["block_id"])
    page.keyboard.type("Date matches the incubator log.")
    region.get_by_role("button", name="Comment", exact=True).click()
    new = CommentThread.objects.exclude(pk=earlier.pk)
    page.get_by_role("heading", name="On Section “Transfection”").wait_for()
    (opened,) = new
    assert opened.pin.number == 2 and str(opened.block_id) == body[0]["block_id"]
    at_least_24(page.get_by_role("button", name=re.compile("open thread on Section")))
    assert_clean(page)
    fits_a_phone(page)


def test_search_everything_finds_a_comment_and_opens_its_thread(open_as: Any, world: World) -> None:
    record = lysozyme(world)
    thread = comments.open_thread(
        Revision.objects.get(entity=record, number=1),
        world.users["editor"],
        anchor=CommentAnchor.RECORD,
        block_id=None,
        row_id=None,
        body="Thermal shift: lysozyme melted at 72 °C in PBS, 2 °C above last lot.",
    )
    page = open_as("viewer", "/projects/")
    page.keyboard.press("ControlOrMeta+k")
    palette = page.get_by_role("dialog", name="Search everything")
    palette.get_by_role("combobox").fill("melted at 72")
    found = palette.get_by_role("group", name="Comments").get_by_role("option")
    expect(found).to_have_count(1)
    expect(found).to_contain_text(record.hrid)
    expect(found).to_contain_text("on Lysozyme C, revision 1")
    assert_clean(page)
    found.click()
    heading = discussion(page).locator(f"#thread-{thread.pk}")
    expect(heading).to_be_focused()
    assert f"comment_thread={thread.pk}" in page.url

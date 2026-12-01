# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Notebook entries (ADR 0335) in real browsers: an author writes an entry from the
keyboard, it autosaves and they checkpoint it; a new entry starts from another's method; a
child entry is started from its parent, and signing the parent waits for its writing to be
checkpointed, then pins the child at the revision it was signed with; an entry started from
an approved protocol shows its steps and their outcomes, and writing in it keeps them; an
entry review returned says why, and the author's corrections are saved with their reason.
Each page passes axe and fits a phone's width."""

import datetime as dt
import re
from typing import Any
from uuid import UUID

import pytest
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)
from test_signatures import ready, second_factor_provider, signed

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities import notebooks, protocols, states
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, NotebookEdit, Revision
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.reviews import choices

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

AUTHOR = "iki/core.notebook_author"
REVIEWER = "iki/core.notebook_reviewer"
QA = "iki/core.notebook_qa"
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"


def notebook(world: World, flow: str = "author_signed") -> None:
    """The project's notebook entries are signed by their authors (ADR 0335's research flow
    with an author's signature), or reviewed in the flow given. Granted here, not through the
    API: its test client can't run beside Playwright's loop."""
    ready(world, second_factor_provider() if flow == "regulated_qc" else None)
    for who, role in (("editor", AUTHOR), ("admin", REVIEWER), ("viewer", QA)):
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users[who]),
            role=role,
            granted_by=world.users["org_admin"],
        )
        permissions.forget(world.users[who])
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=notebooks.ENTRY,
        procedure="iki/core.notebook_review@1",
        flow=flow,
        binding={"author": AUTHOR, "reviewer": REVIEWER, "qa": QA},
    )


def entry(world: World, title: str, body: list[dict[str, Any]], **values: Any) -> NotebookEntry:
    saved = entities.create(
        world.users["editor"],
        notebooks.ENTRY,
        world.project,
        {"title": title, "body": body, **values},
    )
    return NotebookEntry.objects.get(pk=saved.entity.pk)


def values(entry: Entity) -> dict[str, Any]:
    return entities.current_values(NotebookEntry.objects.get(pk=entry.pk))


def section(heading: str) -> dict[str, Any]:
    return {"kind": "section", "date": "2026-11-30", "heading": heading}


def text(words: str, **fields: Any) -> dict[str, Any]:
    return {"kind": "prose", "prose": [{"text": words}], **fields}


def document(page: Page, title: str) -> Any:
    region = page.get_by_role("region", name=f"{title}: Entry")
    region.wait_for()
    return region


def fits_a_phone(page: Page) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_author_writes_from_the_keyboard_and_checkpoints(
    open_as: Any, world: World, color_scheme: str
) -> None:
    notebook(world)
    made = entry(world, "HEK293 transfection, pIKI-12", [section("Transfection")])
    page = open_as("editor", f"/entities/{made.hrid}/", color_scheme)
    doc = document(page, made.title)
    expect(doc.get_by_role("textbox", name="Section heading")).to_have_value("Transfection")
    expect(doc.get_by_role("status")).to_have_text("All saved.")

    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Seeded 2e5 cells per well in ")
    page.keyboard.press("ControlOrMeta+b")
    page.keyboard.type("DMEM")
    page.keyboard.press("ControlOrMeta+b")
    page.keyboard.type(" with 10% FBS.")
    page.keyboard.press("Enter")
    page.keyboard.type("/check")
    menu = doc.get_by_role("listbox", name="Add a block")
    expect(menu.get_by_role("option")).to_have_count(1)
    page.keyboard.press("Enter")
    expect(menu).to_have_count(0)
    step = doc.get_by_role("textbox", name="Step 1")
    expect(step).to_be_focused()
    page.keyboard.type("Add 2 µg pIKI-12 per well")
    page.keyboard.press("Enter")
    page.keyboard.type("Incubate 48 h at 37 °C")
    expect(doc.get_by_role("status")).to_have_text(re.compile(r"^Saved at "))
    doc.get_by_text("Checkpoint to make it revision 2").wait_for()
    assert doc.locator("strong", has_text="DMEM").count() == 1
    assert_clean(page)

    page.keyboard.press("ControlOrMeta+s")
    page.get_by_text("Saved revision 2.").wait_for()
    expect(doc.get_by_text("Revision 2", exact=True)).to_be_visible()
    made.refresh_from_db()
    assert made.revision == 2
    body = values(made)["body"]
    assert [block["kind"] for block in body] == ["section", "prose", "checklist"]
    assert body[1]["prose"] == [
        {"text": "Seeded 2e5 cells per well in "},
        {"text": "DMEM", "marks": ["bold"]},
        {"text": " with 10% FBS."},
    ]
    assert body[2]["steps"] == [
        {"text": "Add 2 µg pIKI-12 per well", "checked": False},
        {"text": "Incubate 48 h at 37 °C", "checked": False},
    ]

    # Its history says who saved which blocks, and what the checkpoint changed.
    page.get_by_role("link", name="History", exact=True).click()
    changes = page.get_by_role("list", name="Differences, block by block")
    changes.get_by_text("Seeded 2e5 cells per well in DMEM with 10% FBS.").wait_for()
    timeline = page.get_by_role("region", name="Saves and checkpoints")
    timeline.get_by_text(re.compile(r"autosaves? by .*, changing 2 blocks")).wait_for()
    assert_clean(page)
    fits_a_phone(page)


def test_a_new_entry_starts_from_another_entrys_method(open_as: Any, world: World) -> None:
    notebook(world)
    source = entry(
        world,
        "IL-6 ELISA, plate 3",
        [
            section("Coating"),
            text("Coat at 2 µg/mL in PBS overnight at 4 °C.", method=True),
            text("Plate 3 read 1.92 at 450 nm in the top standard."),
            {
                "kind": "checklist",
                "steps": [{"text": "Wash 3× with PBST", "checked": True}],
                "method": True,
            },
        ],
    )
    page = open_as("editor", f"/projects/{world.project.slug}/notebook/")
    page.get_by_role("table", name="All entries").get_by_text(source.title).wait_for()
    page.get_by_role("button", name="New entry").click()
    page.get_by_role("menuitem", name="Start from another entry…").click()
    dialog = page.get_by_role("alertdialog", name="Start a new entry from another")
    dialog.get_by_role("combobox", name="Start from").fill("plate 3")
    page.get_by_role("option", name=re.compile("IL-6 ELISA, plate 3")).click()
    expect(dialog.get_by_role("combobox", name="Revision")).to_have_value("1")
    dialog.get_by_role("textbox", name="Title of the new entry").fill("IL-6 ELISA, plate 4")
    dialog.get_by_label("Date for its sections").fill("2026-12-01")
    preview = dialog.locator(".nb-start-carried")
    preview.get_by_text("Coat at 2 µg/mL in PBS overnight at 4 °C.").wait_for()
    assert preview.get_by_text("Plate 3 read").count() == 0
    dialog.get_by_text("1 block not marked as method").wait_for()
    assert_clean(page)
    dialog.get_by_role("button", name="Create entry").click()

    page.wait_for_url(re.compile(r"/entities/NBK-\d+/$"))
    doc = document(page, "IL-6 ELISA, plate 4")
    expect(doc.get_by_label(re.compile("^Date of section Coating"))).to_have_value("2026-12-01")
    expect(doc.get_by_role("checkbox", name="Done: Wash 3× with PBST")).not_to_be_checked()
    place = page.get_by_role("region", name="In the notebook")
    origin = place.get_by_role("link", name=f"{source.hrid} · {source.title}, revision 1")
    expect(origin).to_be_visible()
    started = NotebookEntry.objects.get(title="IL-6 ELISA, plate 4")
    assert values(started)["started_from"] == [{"record_id": source.pk, "record_revision": 1}]


def test_signing_a_parent_waits_for_a_checkpoint_and_pins_its_children(
    open_as: Any, world: World
) -> None:
    notebook(world)
    parent = entry(world, "Knockdown of STAT3 in HeLa", [section("Plan"), text("Three siRNAs.")])
    page = open_as("editor", f"/entities/{parent.hrid}/")
    children = page.get_by_role("group", name="Child entries")
    children.get_by_role("button", name="New child entry").click()
    dialog = page.get_by_role("alertdialog", name=f"New child entry of {parent.hrid}")
    dialog.get_by_role("textbox", name="Title").fill("Western blot of STAT3")
    dialog.get_by_role("button", name="Create child entry").click()
    document(page, "Western blot of STAT3")
    child = NotebookEntry.objects.get(title="Western blot of STAT3")
    assert page.url.endswith(f"/entities/{child.hrid}/")
    place = page.get_by_role("region", name="In the notebook")
    expect(place.get_by_role("link", name=f"{parent.hrid} · {parent.title}")).to_be_visible()

    page.goto(f"/entities/{parent.hrid}/")
    children = page.get_by_role("group", name="Child entries")
    children.get_by_text("0 of 1 signed").wait_for()
    doc = document(page, parent.title)
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("siRNA 2 gave the best knockdown.")
    expect(doc.get_by_role("status")).to_have_text(re.compile(r"^Saved at "))

    signatures = page.get_by_role("region", name="Signatures")
    note = signatures.get_by_role("note")
    note.get_by_text("Your latest writing is autosaved but isn’t in a revision yet.").wait_for()
    assert_clean(page)
    note.get_by_role("button", name="Checkpoint now").click()
    page.get_by_text(f"Checkpointed {parent.hrid}. Read the new revision, then sign.").wait_for()
    expect(note).to_have_count(0)
    sign = signatures.get_by_role("button", name=re.compile("^Sign: "))
    expect(sign.first).to_be_enabled()

    # Signing itself leaves for the identity provider: it's given as if signed in again.
    parent.refresh_from_db()
    assert parent.revision == 2
    signed(world, "editor", str(parent.pk), "signed", field="review")
    page.reload()
    row = page.get_by_role("group", name="Child entries").get_by_role("listitem")
    expect(row).to_contain_text("Signed with the parent at revision 1, as it is now.")

    entities.update(
        world.users["editor"],
        child,
        {"title": "Western blot of STAT3, 48 h"},
        expected_revision=child.revision,
    )
    page.reload()
    row = page.get_by_role("group", name="Child entries").get_by_role("listitem")
    expect(row).to_contain_text("Signed with the parent at revision 1; it’s at revision 2 now.")
    assert row.get_by_role("link", name="What changed").get_attribute("href") == (
        f"/entities/{child.hrid}/history/?from=1&to=2"
    )
    assert_clean(page)
    fits_a_phone(page)


def protocol_entry(world: World) -> NotebookEntry:
    """An entry started from a protocol's approved, published version, as an author would:
    its steps copied, one done by them, one skipped by the admin with a reason, one not
    recorded yet."""
    for who, role in (
        ("editor", "iki/core.protocol_approver"),
        ("admin", "iki/core.protocol_approver"),
        ("admin", "iki/core.protocol_publisher"),
    ):
        LabRoleGrant.objects.get_or_create(
            membership=world.project.memberships.get(user=world.users[who]),
            role=role,
            defaults={"granted_by": world.users["org_admin"]},
        )
        permissions.forget(world.users[who])
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": AUTHOR, "approver": "iki/core.protocol_approver"},
    )
    editor, admin = world.users["editor"], world.users["admin"]
    family = entities.create(editor, protocols.PROTOCOL, world.project, {"title": "Passage HEK293"})
    today = dt.datetime.now(dt.UTC).date()
    made = entities.create(
        editor,
        protocols.VERSION,
        world.project,
        {
            "protocol": str(family.entity.pk),
            "version": "1",
            "effective_from": today.isoformat(),
            "body": [
                section("Passage"),
                {"kind": "step", "instruction": "Thaw one vial on ice", "required": True},
                {"kind": "step", "instruction": "Count with trypan blue", "required": True},
                {"kind": "step", "instruction": "Image at 48 h", "required": False},
            ],
        },
    )
    version = Entity.objects.get(pk=made.entity.pk)
    signed(world, "editor", str(version.pk), "submitted", field="review")
    signed(world, "admin", str(version.pk), "approved", field="review")
    version.refresh_from_db()
    states.set_state(
        admin, version, protocols.PUBLICATION, "published", expected_revision=version.revision
    )
    started = protocols.start_from(
        editor,
        version,
        world.project,
        title="Passage HEK293, P12",
        section_date=today,
        type_name=notebooks.ENTRY,
        folder=None,
        part_of=None,
    )
    entry = NotebookEntry.objects.get(pk=started.entity.pk)
    run = protocols.run_at(editor, entry, entry.revision)
    assert run is not None
    thaw, count, _image = (UUID(row["block_id"]) for row in run.steps)
    number = protocols.record_step(editor, entry, thaw, "done", "", revision=entry.revision)
    protocols.record_step(admin, entry, count, "skipped", "Counter out of service", revision=number)
    entry.refresh_from_db()
    return entry


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_entry_started_from_a_protocol_shows_its_steps_and_keeps_them(
    open_as: Any, world: World, color_scheme: str
) -> None:
    notebook(world)
    entry = protocol_entry(world)
    page = open_as("editor", f"/entities/{entry.hrid}/", color_scheme)
    doc = document(page, entry.title)
    steps = doc.get_by_role("group", name="Protocol step")
    expect(steps).to_have_count(3)
    expect(steps.nth(0)).to_contain_text("RequiredThaw one vial on ice")
    expect(steps.nth(0)).to_contain_text(re.compile(r"Done by you, "))
    expect(steps.nth(1)).to_contain_text(re.compile(r"Skipped by .+: Counter out of service"))
    expect(steps.nth(2)).to_contain_text("Image at 48 hNot recorded yet.")
    # They're the approved version's: nothing in them is written in, moved or removed.
    expect(steps.get_by_role("textbox")).to_have_count(0)
    expect(steps.get_by_role("button")).to_have_count(0)
    assert_clean(page)

    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Thawed vial 3 at 09:10; 92% viable.")
    expect(doc.get_by_role("status")).to_have_text(re.compile(r"^Saved at "))
    _revision, body, pending = notebooks.draft(entry)
    assert pending
    assert [(b["kind"], b.get("instruction")) for b in body] == [
        ("section", None),
        ("step", "Thaw one vial on ice"),
        ("step", "Count with trypan blue"),
        ("step", "Image at 48 h"),
        ("prose", None),
    ]
    fits_a_phone(page)


def test_an_author_corrects_an_entry_review_returned_giving_a_reason_once(
    open_as: Any, world: World
) -> None:
    notebook(world, "regulated_qc")
    # The lab's lead reviews and also writes: as an author, they can sign the reversal that
    # returns a submitted entry (ADR 0126).
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users["admin"]),
        role=AUTHOR,
        granted_by=world.users["org_admin"],
    )
    permissions.forget(world.users["admin"])
    made = entry(world, "IL-6 ELISA, plate 3", [section("Plate 3"), text("Read 1.92 at 450 nm.")])
    signed(world, "editor", str(made.pk), "submitted", field="review")
    # The lead returns it to Draft: a signed reversal, with their reason.
    signed(world, "admin", str(made.pk), "recorded", field="review", reason="No positive control")
    made.refresh_from_db()
    returned_at = made.revision
    reviewer = world.users["admin"].name or world.users["admin"].email

    page = open_as("editor", f"/entities/{made.hrid}/")
    doc = document(page, made.title)
    # Up front, before any change: who returned it, and why.
    panel = doc.get_by_role("region", name="Returned to Draft")
    expect(panel).to_contain_text(f"{reviewer} returned it from Submitted to Draft on ")
    expect(panel).to_contain_text("“No positive control”.")
    expect(doc.get_by_role("status")).to_have_text("All saved.")
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})

    # A change waits for the reason, kept in the browser meanwhile.
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Lane 3 positive control read 1.88.")
    status = doc.get_by_role("status")
    expect(status).to_have_text("Not saved: give a reason for your changes")
    why = "Added the positive control review asked for"
    panel.get_by_role("textbox", name="Your reason for these changes").fill(why)
    panel.get_by_role("button", name="Save with this reason").click()
    expect(status).to_have_text(re.compile(r"^Saved at "))
    given = doc.get_by_role("group", name="Correction")
    expect(given).to_contain_text(f"Your changes are saved with your reason: “{why}”.")
    expect(panel).to_have_count(0)
    assert_clean(page)

    # Each later save and the checkpoint carry it, without asking again.
    doc.get_by_role("textbox", name="Text").filter(has_text="positive control read").click()
    page.keyboard.press("End")
    page.keyboard.type(" Blank-corrected.")
    page.keyboard.press("ControlOrMeta+s")
    page.get_by_text(re.compile(r"^Saved revision \d+\.$")).wait_for()
    made.refresh_from_db()
    checkpointed = made.revision
    assert Revision.objects.get(entity=made, number=checkpointed).reason == why
    since = NotebookEdit.objects.filter(entity=made, base_revision__gte=returned_at)
    assert since.filter(kind="autosave").count() >= 2
    assert set(since.values_list("reason", flat=True)) == {why}
    assert values(made)["body"][-1]["prose"] == [
        {"text": "Lane 3 positive control read 1.88. Blank-corrected."}
    ]

    # Submitted again: the entry locks, and the round of corrections ends.
    signed(world, "editor", str(made.pk), "submitted", field="review")
    page.reload()
    doc = document(page, made.title)
    doc.get_by_text("It’s locked by its review state, so it can’t change.").wait_for()
    expect(doc.get_by_role("group", name="Correction")).to_have_count(0)

    # The history keeps the reason with the saves and the checkpoint.
    page.get_by_role("link", name="History", exact=True).click()
    timeline = page.get_by_role("region", name="Saves and checkpoints")
    expect(timeline.get_by_text(f"Reason: “{why}”", exact=True)).to_be_visible()
    expect(timeline).to_contain_text(re.compile(rf"autosaves by .*\. Reason: “{why}”"))
    assert_clean(page)

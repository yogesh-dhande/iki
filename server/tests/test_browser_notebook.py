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
from playwright.sync_api import Locator, Page, expect
from test_browser import (  # noqa: F401 - fixtures
    PAGE_ERRORS,
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)
from test_notebook_templates import choose_template
from test_signatures import ready, second_factor_provider, signed

from iki_plugin_iki__core.models import NotebookEntry, NotebookTemplate
from iki_server.entities import folders, notebook_templates, notebooks, protocols, states
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, FolderPlacement, NotebookEdit, Revision
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.reviews import choices, pins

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
        procedure="iki/core.notebook_review@4",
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


def nothing_waits_to_sign(note: Locator) -> None:
    """The Signatures card's note, once what's written is in the revision signed: it stays
    as big as it was, saying so, with nothing to checkpoint."""
    expect(
        note.get_by_text(
            re.compile(r"^You sign revision \d+, which has everything written here\.$")
        )
    ).to_be_visible()
    expect(
        note.get_by_role("button", name="Checkpoint now: nothing new to checkpoint")
    ).to_have_attribute("aria-disabled", "true")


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


def test_the_first_entry_is_a_note_or_an_experiment_and_opens_ready_to_write(
    open_as: Any, world: World
) -> None:
    """The empty notebook's shortcut asks which kind of entry it is, as the New entry menu
    does, and the new entry opens with its editor focused and in view, below the cards
    about its review."""
    notebook(world)
    page = open_as("editor", f"/projects/{world.project.slug}/notebook/")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="Write the first entry").click()
    dialog = page.get_by_role("alertdialog", name="New note")
    kinds = dialog.get_by_role("group", name="Kind of entry")
    expect(kinds.get_by_role("radio", name=re.compile("^Note"))).to_be_checked()
    kinds.get_by_role("radio", name=re.compile("^Experiment")).check()
    dialog = page.get_by_role("alertdialog", name="New experiment")
    dialog.get_by_role("textbox", name="Title").fill("HEK293 transfection, plasmid pIKI-12")
    assert_clean(page)
    dialog.get_by_role("button", name="Create and start writing").click()

    page.wait_for_url(re.compile(r"/entities/NBK-\d+/$"))
    doc = document(page, "HEK293 transfection, plasmid pIKI-12")
    line = doc.get_by_role("textbox", name="Text").first
    expect(line).to_be_focused()
    expect(doc.get_by_role("button", name="Insert")).to_be_in_viewport()
    page.keyboard.type("Transfected at 70% confluence, 2.5 µg per well.")
    expect(doc.get_by_role("status").first).to_have_text(re.compile(r"^Saved at "))
    made = NotebookEntry.objects.get(title="HEK293 transfection, plasmid pIKI-12")
    assert values(made)["entry_kind"] == "experiment"
    # Opened again, it opens as any page does: at its top.
    page.goto(f"/projects/{world.project.slug}/notebook/")
    page.get_by_role("link", name=re.compile("HEK293 transfection")).click()
    doc = document(page, made.title)
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    assert page.evaluate("() => scrollY") == 0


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
    page.get_by_role("table", name="Entries").get_by_text(source.title).wait_for()
    page.get_by_role("button", name="New entry").click()
    page.get_by_role("menuitem", name="Copy another entry…").click()
    dialog = page.get_by_role("alertdialog", name="Copy another entry")
    dialog.get_by_role("combobox", name="Copy").fill("plate 3")
    page.get_by_role("option", name=re.compile("IL-6 ELISA, plate 3")).click()
    expect(dialog.get_by_role("combobox", name="Revision")).to_have_value("1")
    dialog.get_by_role("textbox", name="Title of the new entry").fill("IL-6 ELISA, plate 4")
    dialog.get_by_label("Date for its sections").fill("2026-12-01")
    preview = dialog.locator(".nb-start-carried")
    preview.get_by_text("Coat at 2 µg/mL in PBS overnight at 4 °C.").wait_for()
    assert preview.get_by_text("Plate 3 read").count() == 0
    # What it leaves behind, as Iki says before it's made.
    expect(dialog.get_by_role("list", name="Left behind")).to_contain_text("Results")
    assert_clean(page)
    dialog.get_by_role("button", name="Create entry").click()

    page.wait_for_url(re.compile(r"/entities/NBK-\d+/$"))
    doc = document(page, "IL-6 ELISA, plate 4")
    expect(doc.get_by_label(re.compile("^Date of section Coating"))).to_have_value("2026-12-01")
    # It opens where the person writes: in its document.
    expect(doc.locator(":focus")).to_have_count(1)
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
    # As someone would, once the entry's document is there and nothing above moves.
    document(page, parent.title)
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
    nothing_waits_to_sign(note)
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


def protocol_entry(world: World, *, recorded: bool = True) -> NotebookEntry:
    """An entry started from a protocol's approved, published version, as an author would:
    its steps copied, one done by them, one skipped by the admin with a reason, one optional;
    or, not `recorded`, its required steps waiting for their outcomes."""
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
    today = dt.datetime.now(dt.UTC).date()
    _, made = protocols.create(
        editor,
        world.project,
        {"title": "Passage HEK293"},
        {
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
    started = protocols.start_run(
        editor,
        version,
        world.project,
        notebooks.Start("Passage HEK293, P12", today, notebooks.ENTRY, None),
    )
    entry = NotebookEntry.objects.get(pk=started.entity.pk)
    if not recorded:
        return entry
    run = protocols.run_at(editor, entry, entry.revision)
    assert run is not None
    thaw, count = (UUID(row["block_id"]) for row in run.steps)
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
    # An optional step reads as part of the method, with no outcome to record: only the
    # bench work done from it, as from any step (ADR 0335).
    optional = doc.get_by_role("group", name="Protocol step, optional")
    expect(optional).to_have_text("Protocol stepOptionalImage at 48 hBench work")
    # They're the approved version's: nothing in them is written in, moved or removed; a
    # recorded outcome can be changed.
    expect(steps.get_by_role("textbox")).to_have_count(0)
    # Its buttons, besides each step's comment button (ADR 0362), change an outcome or
    # open the step's bench work.
    outcomes = steps.get_by_role("button").and_(page.locator(":not(.nb-discuss)"))
    expect(outcomes).to_have_count(5)
    expect(outcomes.first).to_have_accessible_name("Change the outcome: Thaw one vial on ice")
    expect(steps.get_by_role("button", name=re.compile("^Bench work: "))).to_have_count(3)
    run = page.get_by_role("region", name="Protocol run")
    expect(run).to_contain_text("2 of 2 required steps have an outcome.")
    expect(run.get_by_role("region", name="Differences from the protocol")).to_contain_text(
        "Why: Counter out of service"
    )
    assert_clean(page)

    doc.get_by_role("textbox", name="Text").last.press("End")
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
    made = entry(
        world,
        "IL-6 ELISA, plate 3",
        [section("Plate 3"), text("Read 1.92 at 450 nm.")],
        protocol_id="SOP-7",
        protocol_revision="2",
    )
    signed(world, "editor", str(made.pk), "submitted", field="review")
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


def test_an_author_records_each_step_and_a_reader_sees_what_differs(
    open_as: Any, world: World
) -> None:
    notebook(world)
    entry = protocol_entry(world, recorded=False)
    page = open_as("editor", f"/entities/{entry.hrid}/")
    document(page, entry.title)
    run = page.get_by_role("region", name="Protocol run")
    expect(run).to_contain_text("0 of 2 required steps have an outcome.")
    assert_clean(page)

    # Done as written: one press.
    page.get_by_role("button", name="Done: Thaw one vial on ice").click()
    expect(run).to_contain_text("1 of 2 required steps have an outcome.")
    # Done another way: what instead, and why.
    page.get_by_role("button", name="Done with a deviation: Count with trypan blue").click()
    dialog = page.get_by_role("alertdialog", name="Done with a deviation")
    dialog.get_by_role("textbox", name="What you did instead").fill("Counted on the Countess 3")
    dialog.get_by_role("textbox", name="Why you deviated").fill("Hemocytometer cracked")
    assert_clean(page)
    dialog.get_by_role("button", name="Record outcome").click()
    expect(run).to_contain_text("2 of 2 required steps have an outcome.")
    differences = run.get_by_role("region", name="Differences from the protocol")
    expect(differences).to_contain_text("Instead: Counted on the Countess 3")
    expect(differences).to_contain_text("Why: Hemocytometer cracked")
    steps = document(page, entry.title).get_by_role("group", name="Protocol step")
    expect(steps.nth(1)).to_contain_text(re.compile(r"Done with a deviation by you, "))
    assert_clean(page)
    fits_a_phone(page)

    entry.refresh_from_db()
    outcomes = values(entry)["protocol_steps"]
    assert [(row["status"], row["performed"], row["reason"]) for row in outcomes] == [
        ("done", None, None),
        ("done_with_deviation", "Counted on the Countess 3", "Hemocytometer cracked"),
    ]

    # A reader, such as QA, sees the same differences in one place, and records nothing.
    other = open_as("viewer", f"/entities/{entry.hrid}/")
    run = other.get_by_role("region", name="Protocol run")
    expect(run.get_by_role("region", name="Differences from the protocol")).to_contain_text(
        "Instead: Counted on the Countess 3"
    )
    expect(run.get_by_role("button")).to_have_count(0)
    assert_clean(other)


def test_results_typed_in_a_table_are_checked_and_submitted_as_records(
    open_as: Any, world: World
) -> None:
    notebook(world)
    made = entry(world, "ABL1 kinase domain purification", [section("Purification")])
    page = open_as("editor", f"/entities/{made.hrid}/")
    doc = document(page, made.title)
    doc.get_by_role("button", name="Insert").click()
    page.get_by_role("menuitem", name=re.compile("^Result table")).click()
    dialog = page.get_by_role("alertdialog", name="Add a result table")
    dialog.get_by_role("combobox", name="Record type").fill("Sample")
    page.get_by_role("option", name=re.compile(r"^Sample acme.protein")).click()
    dialog.get_by_role("list", name="Columns, in order").get_by_text("Label").wait_for()
    dialog.get_by_role("button", name="Add Concentration").click()
    # Its button goes with it; focus moves to the one that took its place.
    expect(dialog.get_by_role("button", name="Add Tags")).to_be_focused()
    dialog.get_by_role("button", name="Add Purity").click()
    # Each unit as people write it, chosen by its UCUM code.
    unit = dialog.get_by_role("combobox", name="Unit")
    unit.select_option(label="μg/mL")
    expect(unit).to_have_value("ug/mL")
    assert_clean(page)
    dialog.get_by_role("button", name="Add table").click()

    table = doc.get_by_role("group", name="Result table · Sample")
    expect(table.get_by_role("columnheader", name="Concentration (μg/mL)")).to_be_visible()
    table.get_by_role("textbox", name="Label, row 1").fill("ABL1-A")
    table.get_by_role("textbox", name="Concentration, row 1").fill("1250")
    purity = table.get_by_role("textbox", name="Purity, row 1")
    purity.fill("120")
    # Checked as it's typed: the problem is on its cell.
    expect(purity).to_have_attribute("aria-invalid", "true")
    expect(table).to_contain_text("1 of 1 row needs correcting.")
    assert_clean(page)
    purity.fill("98.5")
    expect(purity).not_to_have_attribute("aria-invalid", "true")
    page.keyboard.press("Enter")
    expect(table.get_by_role("textbox", name="Purity, row 2")).to_be_focused()
    table.get_by_role("textbox", name="Label, row 2").fill("ABL1-B")
    table.get_by_role("textbox", name="Concentration, row 2").fill("3 mM")
    table.get_by_role("button", name="Submit results").click()

    # The row that passes makes a record, linked from its row; the other stays to correct.
    expect(table).to_contain_text("1 row submitted. 1 row needs correcting")
    link = table.get_by_role("link", name=re.compile(r"^[A-Z]+-\d+$"))
    expect(link).to_have_count(1)
    expect(table.get_by_role("textbox", name="Label, row 1")).to_have_count(0)
    failed = table.get_by_role("textbox", name="Concentration, row 2")
    expect(failed).to_have_attribute("aria-invalid", "true")
    assert_clean(page)
    failed.fill("2100")
    table.get_by_role("button", name="Submit the corrected rows").click()
    expect(table).to_contain_text("All 2 rows submitted.")
    expect(table.get_by_role("link", name=re.compile(r"^[A-Z]+-\d+$"))).to_have_count(2)
    assert_clean(page)
    fits_a_phone(page)

    samples = Entity.objects.filter(type="acme/protein.Sample").order_by("created_at")
    concentrations = [
        entities.current_values(entities.specific(s))["concentration"] for s in samples
    ]
    assert concentrations == [pytest.approx(1.25), pytest.approx(2.1)]
    link.first.click()
    page.wait_for_url(re.compile(rf"/entities/{samples[0].hrid}/$"))


def test_a_template_manager_adds_the_experiment_template_and_an_author_starts_from_it(
    open_as: Any, world: World
) -> None:
    notebook(world)
    choose_template(world)
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users["admin"]),
        role="iki/core.template_manager",
        granted_by=world.users["org_admin"],
    )
    permissions.forget(world.users["admin"])
    round_2 = folders.create(world.users["editor"], world.project, "Round 2", None, 0)

    page = open_as("admin", f"/projects/{world.project.slug}/notebook/templates/")
    page.get_by_text("No templates yet.").wait_for()
    assert_clean(page)
    page.get_by_role("button", name="Add the Experiment template").click()
    page.get_by_role("alertdialog", name="Add the Experiment template").get_by_role(
        "button", name="Add template"
    ).click()
    page.wait_for_url(re.compile(r"/notebook/templates/NBT-\d+/$"))
    card = page.get_by_role("region", name=re.compile("^Experiment"))
    expect(card).to_contain_text("Purpose")
    expect(card.get_by_role("button", name="Use template")).to_have_count(0)
    assert_clean(page)
    page.context.close()

    template = NotebookTemplate.objects.get(owner_project=world.project, title="Experiment")
    signed(world, "admin", str(template.pk), "signed", field="review")
    template.refresh_from_db()
    page = open_as("editor", f"/projects/{world.project.slug}/notebook/templates/")
    expect(page.get_by_role("button", name="New template")).to_have_count(0)
    page.get_by_role("button", name="Use Experiment").click()
    dialog = page.get_by_role("alertdialog", name="Start an entry from “Experiment”")
    dialog.get_by_role("textbox", name="Title of the new entry").fill(
        "SPR binding of ABL1 to imatinib"
    )
    dialog.get_by_role("combobox", name=re.compile("^Folder")).fill("Round")
    page.get_by_role("option", name=re.compile("^Round 2")).click()
    dialog.locator(".nb-start-carried").get_by_text("Purpose").wait_for()
    assert_clean(page)

    successor = notebook_templates.new_draft(
        world.users["admin"],
        template,
        template.revision,
        {"body": [{"kind": "prompt", "prompt_label": "Revised purpose"}]},
    )
    signed(world, "admin", str(successor.entity.pk), "signed", field="review")
    published = NotebookTemplate.objects.get(pk=successor.entity.pk)
    with page.expect_response(f"**/notebook-templates/{template.pk}/start-from") as refused:
        dialog.get_by_role("button", name="Create entry").click()
    assert refused.value.status == 409
    expect(dialog.get_by_text(re.compile("A newer edition is available"))).to_be_visible()
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 409 (Conflict)" not in e]
    expect(dialog.locator(".nb-start-carried").get_by_text("Revised purpose")).to_be_visible()
    assert not NotebookEntry.objects.filter(title="SPR binding of ABL1 to imatinib").exists()

    dialog.get_by_role("button", name="Create entry").click()
    page.wait_for_url(re.compile(r"/entities/NBK-\d+/$"))
    started = NotebookEntry.objects.get(title="SPR binding of ABL1 to imatinib")
    assert values(started)["entry_kind"] == "experiment"
    [pin] = values(started)["started_from_template"]
    assert str(pin["record_id"]) == str(published.pk)
    assert pin["record_revision"] == published.revision
    assert FolderPlacement.objects.filter(membership__entity_id=started.pk, folder=round_2).exists()

    # An experiment says which method it followed: here, none established yet.
    method = page.get_by_role("region", name="Method")
    method.get_by_role("button", name="Change the method").click()
    dialog = page.get_by_role("alertdialog", name="The method this entry followed")
    dialog.get_by_role("radio", name=re.compile("^No established method")).check()
    dialog.get_by_role("textbox", name="Why there’s no established method").fill(
        "First SPR run on the new chip; the SOP is written from this work"
    )
    dialog.get_by_role("button", name="Save method").click()
    expect(method).to_contain_text("No established method.")
    assert_clean(page)
    assert values(started)["no_established_method_reason"].startswith("First SPR run")

    # The notebook finds its experiments.
    page.goto(f"/projects/{world.project.slug}/notebook/")
    page.get_by_role("combobox", name="Show").select_option(label="Experiments")
    table = page.get_by_role("table", name="Experiments")
    expect(table).to_contain_text("SPR binding of ABL1 to imatinib")
    expect(table).to_contain_text("Experiment")
    assert_clean(page)
    fits_a_phone(page)


SHIFTS = """() => performance.getEntriesByType('layout-shift')
    .filter((e) => !e.hadRecentInput).reduce((sum, e) => sum + e.value, 0)"""


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_admin_chooses_protocol_approval_and_a_scientists_protocol_is_approved(
    open_as: Any, world: World, color_scheme: str, browser_name: str
) -> None:
    """The whole job, as QC found no project could do it: the protocols page says no one has
    chosen how they're approved and links its Admin to the starter; the Admin applies
    Regulated QC protocol approval; a scientist writes a protocol, submits it, and an
    independent approver approves it."""
    notebook(world, "regulated_qc")
    slug = world.project.slug
    page = open_as("admin", f"/projects/{slug}/notebook/protocols/", color_scheme)
    note = page.get_by_role("note")
    expect(note).to_contain_text(
        f"No one has chosen how {world.project.name}’s protocols are approved, so a protocol "
        "can’t be written here yet."
    )
    expect(page.get_by_role("button", name="New protocol")).to_have_attribute(
        "aria-disabled", "true"
    )
    if browser_name == "chromium":
        assert page.evaluate(SHIFTS) == 0
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})

    note.get_by_role("link", name="Choose how protocols are approved").click()
    page.wait_for_url(re.compile(rf"/projects/{slug}/settings/starters/$"))
    card = page.get_by_role("region", name="Notebook protocol approval")
    card.get_by_role("list", name="Review’s states", exact=True).wait_for()
    # Drawn in one pass: nothing on it moves under the pointer as its parts arrive.
    if browser_name == "chromium":
        assert page.evaluate(SHIFTS) == 0
    card.get_by_role("radio", name=re.compile("^Independent approval")).check()
    card.get_by_role("list", name="Review’s states", exact=True).wait_for()
    card.get_by_role("group", name="Author", exact=True).get_by_role(
        "checkbox", name=re.compile("^Editor")
    ).check()
    card.get_by_role("group", name="Approver", exact=True).get_by_role(
        "checkbox", name=re.compile("^Admin")
    ).check()
    card.get_by_role("button", name="Preview").click()
    plan = card.get_by_role("status", name="What applying will do")
    plan.get_by_text("Admin becomes Protocol approver.").wait_for()
    card.get_by_role("textbox", name="Reason for making it regulated").fill(
        "Every protocol needs independent approval."
    )
    assert_clean(page)
    card.get_by_role("button", name="Apply").click()
    page.get_by_text(
        "Applied Notebook protocol approval with the Independent approval (Regulated QC) flow."
    ).wait_for()
    world.project.refresh_from_db(fields=["regulated"])
    assert world.project.regulated
    chosen = pins.chosen(world.project, protocols.VERSION)
    assert chosen is not None
    assert (chosen.procedure_id, chosen.flow) == (protocols.REVIEW_PROCEDURE, "regulated_qc")
    assert chosen.starter == "iki/core.notebook_protocol_review@1.0.0"
    page.context.close()

    page = open_as("editor", f"/projects/{slug}/notebook/protocols/", color_scheme)
    page.get_by_text("No protocols yet.").wait_for()
    assert page.get_by_role("note").count() == 0
    page.get_by_role("button", name="New protocol").click()
    dialog = page.get_by_role("alertdialog", name="New protocol")
    dialog.get_by_role("textbox", name="Title").fill(
        "Ni-NTA purification of His6-PRKACA from E. coli BL21(DE3)"
    )
    assert_clean(page)
    dialog.get_by_role("button", name="Create and write the method").click()
    page.wait_for_url(re.compile(r"/entities/NPV-\d+/$"))
    method = page.get_by_role("region", name="Method")
    expect(method).to_contain_text("an approver who didn’t write it signs its approval")
    for instruction in (
        "Resuspend the pellet in 40 mL lysis buffer and sonicate on ice, 10 × 10 s",
        "Clarify at 20,000 × g for 30 min at 4 °C",
        "Elute from 2 mL Ni-NTA resin in 250 mM imidazole",
    ):
        method.get_by_role("button", name="Add a block").click()
        page.get_by_role("menuitem", name=re.compile("^Step")).click()
        method.get_by_role("textbox", name="Instruction").last.fill(instruction)
    method.get_by_role("button", name="Save method").click()
    page.get_by_text("Saved the method.").wait_for()
    assert_clean(page)
    version = Entity.objects.get(type=protocols.VERSION)
    assert Entity.objects.filter(type=protocols.PROTOCOL).count() == 1

    # Submitted by its author and approved by the admin, who didn't write it (each signature
    # leaves for the identity provider, with a second factor).
    signed(world, "editor", str(version.pk), "submitted", field="review")
    signed(world, "admin", str(version.pk), "approved", field="review")
    page.reload()
    method = page.get_by_role("region", name="Method")
    expect(method).to_contain_text("Approved. A Protocol publisher publishes it")
    expect(method.get_by_role("button", name="Save method")).to_have_count(0)
    assert_clean(page)
    fits_a_phone(page)


def test_an_author_writes_publishes_and_runs_a_research_protocol_alone(
    open_as: Any, world: World
) -> None:
    notebook(world)
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@2",
        flow="research",
        binding={"author": AUTHOR, "approver": "iki/core.protocol_approver"},
    )
    world.project.allow_sharing = True
    world.project.save(update_fields=["allow_sharing"])

    page = open_as("editor", f"/projects/{world.project.slug}/notebook/protocols/")
    page.get_by_text("No protocols yet.").wait_for()
    page.get_by_role("button", name="New protocol").click()
    dialog = page.get_by_role("alertdialog", name="New protocol")
    dialog.get_by_role("textbox", name="Title").fill("HEK293 passage")
    assert_clean(page)
    dialog.get_by_role("button", name="Create and write the method").click()
    page.wait_for_url(re.compile(r"/entities/NPV-\d+/$"))

    method = page.get_by_role("region", name="Method")
    expect(method).to_contain_text("sign it as its author, then publish it")
    for instruction, required in (
        ("Aspirate medium and rinse with 5 mL DPBS", True),
        ("Image the flask at 10×", False),
    ):
        method.get_by_role("button", name="Add a block").click()
        page.get_by_role("menuitem", name=re.compile("^Step")).click()
        method.get_by_role("textbox", name="Instruction").last.fill(instruction)
        if not required:
            method.get_by_role("checkbox", name=re.compile("^Required")).last.uncheck()
    assert_clean(page)
    method.get_by_role("button", name="Save method").click()
    page.get_by_text("Saved the method.").wait_for()
    version = Entity.objects.get(type=protocols.VERSION)
    body = entities.current_values(entities.specific(version))["body"]
    assert [(b["instruction"], b["required"]) for b in body] == [
        ("Aspirate medium and rinse with 5 mL DPBS", True),
        ("Image the flask at 10×", False),
    ]

    # Signed by its author (the signature leaves for the identity provider), then published
    # by them alone.
    signed(world, "editor", str(version.pk), "signed", field="review")
    page.reload()
    method = page.get_by_role("region", name="Method")
    expect(method).to_contain_text("Signed. Its signing author publishes it")
    expect(method.get_by_role("button", name="Save method")).to_have_count(0)
    page.get_by_role("button", name="Set Publication").click()
    dialog = page.get_by_role("alertdialog", name=re.compile("^Set Publication"))
    dialog.get_by_role("radio", name=re.compile("^Published")).check()
    dialog.get_by_role("button", name="Set Publication").click()
    expect(page.get_by_role("region", name="Method")).to_contain_text("Published and in effect")
    assert_clean(page)

    # Shared with every project, and run from the library.
    page.get_by_role("region", name="Method").get_by_role("link", name="HEK293 passage").click()
    page.wait_for_url(re.compile(r"/notebook/protocols/NPT-\d+/$"))
    page.get_by_role("button", name="Sharing").click()
    dialog = page.get_by_role("alertdialog", name="Share “HEK293 passage”")
    dialog.get_by_role("radio", name=re.compile("^Every project")).check()
    dialog.get_by_role("button", name="Save sharing").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Every project")
    family = Entity.objects.get(type=protocols.PROTOCOL)
    assert entities.current_values(entities.specific(family))["sharing"]["scope"] == "deployment"
    page.get_by_role("button", name="Run this protocol").click()
    dialog = page.get_by_role("alertdialog", name="Run “HEK293 passage”")
    dialog.get_by_role("textbox", name="Title of the new entry").fill("HEK293 passage, P14")
    dialog.locator(".nb-start-carried").get_by_text("Image the flask at 10×").wait_for()
    assert_clean(page)
    dialog.get_by_role("button", name="Create entry").click()
    page.wait_for_url(re.compile(r"/entities/NBK-\d+/$"))
    run = page.get_by_role("region", name="Protocol run")
    expect(run).to_contain_text("0 of 1 required step has an outcome.")
    assert_clean(page)
    fits_a_phone(page)

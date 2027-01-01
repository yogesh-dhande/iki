# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Reasons for regulated corrections and for edits that lapse a signature, in real browsers
(ADR 0392).

Under Regulated QC, an analyst fills in a purity check's empty Run on date without being
asked why. Changing its recorded purity asks for a reason, on the Reason field, which takes
focus when it's missing, and saves it on the revision. Archiving and restoring it each ask
too. Adding someone to its list of analysts doesn't ask why, and removing one does. On a lot
whose approval has one of its two signatures given, any edit says that saving lapses that
signature and asks why. A Regulated QC notebook entry saves what's added without asking.
Changing text in a checkpoint asks why, keeps the cursor and what's typed until a reason is
given, and saves each autosave and its checkpoint with it. In a regulated project, a sample,
whose type has no review flow, asks why its saved label changes, and its settings say who
made the project regulated. Each page and dialog passes axe."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
from test_browser import (  # noqa: F401 - fixtures
    FAILED_REQUESTS,
    PAGE_ERRORS,
    _orm_beside_playwright,
    assert_clean,
    browser,
    open_as,
    playwright,
    server,
    world,
)
from test_browser_notebook import document, entry, notebook, section, text, values
from test_browser_review_eligibility import grant
from test_signatures import ready, second_factor_provider, signed
from test_states import ANALYST, QA, REVIEWER

from iki_server.entities import services as entities
from iki_server.entities.models import Entity, NotebookEdit, Revision
from iki_server.reviews import choices
from iki_server.signatures import services as signatures

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

PURITY = "acme/protein.PurityCheck"
LOT = "acme/protein.Lot"
CORRECTION_HELP = (
    "Changing a saved value on a regulated record needs a reason. It’s kept in its history."
)


def regulated_purity(world: World) -> Entity:
    """A purity check by SEC, 98.2% main peak, made under core result review's Regulated QC."""
    second_factor_provider()
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=PURITY,
        procedure="iki/core.result_review@1",
        flow="regulated_qc",
        binding={"analyst": ANALYST, "reviewer": REVIEWER, "qa": QA},
    )
    made = entities.create(world.users["editor"], PURITY, world.project, {"purity": 98.2})
    return Entity.objects.get(pk=made.entity.pk)


def latest_reason(record: Entity) -> str:
    return Revision.objects.filter(entity=record).latest("number").reason


def missing(page: Page, reason: Locator, said: str) -> None:
    """The Reason field says what's missing, is marked invalid and has focus."""
    expect(reason).to_be_focused()
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_have_accessible_description(re.compile(f"^{re.escape(said)}"))
    assert_clean(page)


def test_a_regulated_correction_asks_why_and_a_first_fill_doesnt(
    open_as: Any, world: World
) -> None:
    record = regulated_purity(world)
    hrid = record.hrid

    # A first fill of an empty field isn't a correction.
    page = open_as("editor", f"/entities/{hrid}/edit/")
    page.get_by_role("heading", level=1, name=re.compile("^Edit ")).wait_for()
    page.get_by_label(re.compile("^Run on")).fill("2026-12-14")
    reason = page.get_by_role("textbox", name="Reason (optional)")
    expect(reason).not_to_have_attribute("required", "")
    assert_clean(page)
    page.get_by_role("button", name="Save changes").click()
    page.get_by_text(f"Saved revision 2 of {hrid}.").wait_for()
    assert latest_reason(record) == ""

    # Changing the recorded purity asks why, once it changes.
    page.get_by_role("link", name="Edit").click()
    page.get_by_role("heading", level=1, name=re.compile("^Edit ")).wait_for()
    page.get_by_role("textbox", name="Reason (optional)").wait_for()
    page.get_by_role("textbox", name=re.compile("^Purity")).fill("97.6")
    reason = page.get_by_role("textbox", name="Reason", exact=True)
    expect(reason).to_have_accessible_description(CORRECTION_HELP)
    assert_clean(page)
    page.get_by_role("button", name="Save changes").click()
    missing(page, reason, "Give a reason for changing a saved value.")
    assert Entity.objects.get(pk=record.pk).revision == 2

    reason.fill("Reintegrated: the aggregate shoulder was split from the main peak")
    page.get_by_role("button", name="Save changes").click()
    page.get_by_text(f"Saved revision 3 of {hrid}.").wait_for()
    assert entities.current_values_of([record])[record.pk]["purity"] == pytest.approx(97.6)
    assert latest_reason(record) == (
        "Reintegrated: the aggregate shoulder was split from the main peak"
    )

    # Archiving it, then restoring it, each ask why.
    for verb, doing, done, why in (
        ("Archive", "archiving", "Archived", "Superseded by the repeat injection"),
        ("Restore", "restoring", "Restored", "The repeat injection failed system suitability"),
    ):
        page.get_by_role("button", name=f"More actions for {hrid}").click()
        page.get_by_role("menuitem", name=f"{verb}…").click()
        # Archiving interrupts, as what's hard to undo does; restoring is a dialog.
        dialog = page.get_by_role(
            "alertdialog" if verb == "Archive" else "dialog", name=f"{verb} {hrid}?"
        )
        reason = dialog.get_by_role("textbox", name="Reason", exact=True)
        expect(reason).to_have_accessible_description(
            f"{doing.capitalize()} a regulated record needs a reason. It’s kept in its history."
        )
        assert_clean(page)
        dialog.get_by_role("button", name=verb).click()
        missing(page, reason, f"Give a reason for {doing} it.")
        reason.fill(why)
        dialog.get_by_role("button", name=verb).click()
        page.get_by_text(f"{done} {hrid}.").wait_for()
        expect(dialog).to_have_count(0)
        assert latest_reason(record) == why
    assert Entity.objects.get(pk=record.pk).archived_at is None
    assert_clean(page)


def test_adding_to_a_regulated_list_saves_without_a_reason_and_removing_asks(
    open_as: Any, world: World
) -> None:
    record = regulated_purity(world)
    editor, admin = (world.users[who] for who in ("editor", "admin"))
    entities.update(editor, record, {"analysts": [str(editor.pk)]}, expected_revision=1)
    hrid = record.hrid

    def analysts() -> list[str]:
        found = entities.current_values_of([record])[record.pk]["analysts"]
        return [str(person) for person in found]

    page = open_as("editor", f"/entities/{hrid}/edit/")
    page.get_by_role("heading", level=1, name=re.compile("^Edit ")).wait_for()
    page.get_by_role("button", name="Add Analysts", exact=True).click()
    added = page.get_by_role("combobox", name="Analysts, item 2", exact=True)
    expect(added).to_be_focused()
    page.keyboard.type((admin.name or admin.email)[:3])
    page.get_by_role("option", name=re.compile(re.escape(admin.name or admin.email))).click()
    optional = page.get_by_role("textbox", name="Reason (optional)")
    expect(optional).not_to_have_attribute("required", "")
    assert_clean(page)
    page.get_by_role("button", name="Save changes").click()
    page.get_by_text(f"Saved revision 3 of {hrid}.").wait_for()
    assert analysts() == [str(editor.pk), str(admin.pk)]
    assert latest_reason(record) == ""

    # Removing a saved one asks why.
    page.get_by_role("link", name="Edit").click()
    page.get_by_role("heading", level=1, name=re.compile("^Edit ")).wait_for()
    optional.wait_for()
    page.get_by_role("button", name="Remove Analysts, item 2", exact=True).click()
    # Focus moves to the one before, whose suggestions open over the page: Escape closes them.
    expect(page.get_by_role("combobox", name="Analysts, item 1", exact=True)).to_be_focused()
    page.get_by_role("listbox", name=re.compile("Analysts, item 1$")).wait_for()
    page.keyboard.press("Escape")
    reason = page.get_by_role("textbox", name="Reason", exact=True)
    expect(reason).to_have_accessible_description(CORRECTION_HELP)
    assert_clean(page)
    page.get_by_role("button", name="Save changes").click()
    missing(page, reason, "Give a reason for changing a saved value.")
    assert analysts() == [str(editor.pk), str(admin.pk)]

    reason.fill("Named by mistake: only the first analyst ran the column")
    page.get_by_role("button", name="Save changes").click()
    page.get_by_text(f"Saved revision 4 of {hrid}.").wait_for()
    assert analysts() == [str(editor.pk)]
    assert latest_reason(record) == "Named by mistake: only the first analyst ran the column"
    assert_clean(page)


def test_an_edit_that_lapses_a_pending_signature_says_so(open_as: Any, world: World) -> None:
    ready(world)
    grant(world, editor=(ANALYST,), admin=(REVIEWER,), viewer=(QA,))
    made = entities.create(world.users["editor"], LOT, world.project, {"label": "mAb-17 lot 24"})
    lot = Entity.objects.get(pk=made.entity.pk)
    signed(world, "editor", str(lot.pk), "in_review")
    # The reviewer signs the approval; QA's signature isn't given yet.
    signed(world, "admin", str(lot.pk), "approved")
    lot.refresh_from_db()
    assert lot.pk in signatures.pending_targets([lot])
    reviewer = world.users["admin"]
    signer = reviewer.name or reviewer.email

    page = open_as("editor", f"/entities/{lot.hrid}/edit/")
    page.get_by_role("heading", level=1, name=re.compile("^Edit ")).wait_for()
    # Nothing's said until something changes: then even a first fill lapses it.
    expect(page.get_by_text(re.compile("lapses"))).to_have_count(0)
    page.get_by_role("textbox", name=re.compile("^Yield")).fill("12.5")
    lapse = page.get_by_role("alert").filter(has_text="Saving lapses")
    expect(lapse).to_have_text(
        f"Saving lapses {signer}’s signature for Approved. It was given on this revision, so "
        "it must be given again. Say why you’re making this change."
    )
    reason = page.get_by_role("textbox", name="Reason", exact=True)
    assert_clean(page)
    before = lot.revision
    page.get_by_role("button", name="Save changes").click()
    missing(page, reason, "Give a reason for this change. A pending signature will lapse.")
    lot.refresh_from_db()
    assert lot.revision == before

    reason.fill("Reweighed after the second filtration")
    page.get_by_role("button", name="Save changes").click()
    page.get_by_text(re.compile(rf"^Saved revision \d+ of {lot.hrid}\.$")).wait_for()
    lot.refresh_from_db()
    assert latest_reason(lot) == "Reweighed after the second filtration"
    assert lot.pk not in signatures.pending_targets([lot])
    assert_clean(page)


def test_a_regulated_notebook_entry_asks_why_only_when_checkpointed_text_changes(
    open_as: Any, world: World
) -> None:
    notebook(world, "regulated_qc")
    made = entry(world, "IL-6 ELISA, plate 4", [section("Plate 4"), text("Read 1.92 at 450 nm.")])
    before = made.revision
    autosaves = NotebookEdit.objects.filter(entity=made, kind="autosave").order_by("sequence")

    page = open_as("editor", f"/entities/{made.hrid}/")
    doc = document(page, made.title)
    panel = doc.get_by_role("region", name="Changes need a reason")
    status = doc.get_by_role("status")
    expect(status).to_have_text("All saved.")
    expect(panel).to_have_count(0)

    # A paragraph added is saved, and written on, without a reason.
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Blank read 0.05.")
    expect(status).to_have_text(re.compile(r"^Saved at "))
    page.keyboard.type(" Repeated in duplicate.")
    expect(status).to_have_text("Saving…")
    expect(status).to_have_text(re.compile(r"^Saved at "))
    expect(panel).to_have_count(0)
    added = autosaves.count()
    assert added >= 2
    assert set(autosaves.values_list("reason", flat=True)) == {""}
    assert_clean(page)

    # Changing the checkpointed reading asks why. The cursor stays, and so does the typing.
    reading = doc.get_by_role("textbox", name="Text").filter(has_text="Read 1.92 at 450 nm.")
    reading.click()
    page.keyboard.press("End")
    page.keyboard.type(" Blank-corrected.")
    expect(panel).to_have_accessible_description(
        "You changed content that’s already in a checkpoint. Say why."
    )
    expect(status).to_have_text("Not saved: give a reason for your changes")
    expect(reading).to_be_focused()
    page.keyboard.type(" Plate reader 2.")
    expect(reading).to_have_text("Read 1.92 at 450 nm. Blank-corrected. Plate reader 2.")
    reason = panel.get_by_role("textbox", name="Your reason for these changes")
    expect(reason).to_have_accessible_description(
        "Your recent changes aren’t saved until you give a reason."
    )
    assert autosaves.count() == added
    # Iki refused one save, and none is sent again while it waits for the reason. Chromium and
    # WebKit log that 422 as an error: nothing else may be one.
    [refused] = FAILED_REQUESTS[page]
    assert re.search(r"^PUT .+/draft\b.*: 422$", refused)
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 422" not in e]
    assert_clean(page)

    # The block leads to the reason, and the reason to the block.
    expect(reading).to_have_accessible_description("This change needs a reason.")
    doc.get_by_role("button", name="Give a reason").click()
    expect(reason).to_be_focused()
    panel.get_by_role("button", name=re.compile("^Go to Text “Read 1.92")).click()
    expect(reading).to_be_focused()
    panel.get_by_role("button", name="Save with this reason").click()
    missing(page, reason, "Give a reason for these changes.")

    why = "Blank correction was left out of the first reading"
    reason.fill(why)
    panel.get_by_role("button", name="Save with this reason").click()
    expect(status).to_have_text(re.compile(r"^Saved at "))
    expect(panel).to_have_count(0)
    given = doc.get_by_role("group", name="Correction")
    expect(given).to_contain_text(
        f"Your changes are saved with your reason until the next checkpoint: “{why}”."
    )
    assert_clean(page)

    # The checkpoint carries it, without asking again. After it, the reason has gone.
    page.keyboard.press("ControlOrMeta+s")
    page.get_by_text(re.compile(r"^Saved revision \d+\.$")).wait_for()
    expect(given).to_have_count(0)
    made.refresh_from_db()
    assert made.revision > before
    assert latest_reason(made) == why
    assert set(list(autosaves.values_list("reason", flat=True))[added:]) == {why}
    assert [b["prose"] for b in values(made)["body"][1:]] == [
        [{"text": "Read 1.92 at 450 nm. Blank-corrected. Plate reader 2."}],
        [{"text": "Blank read 0.05. Repeated in duplicate."}],
    ]
    assert_clean(page)


def test_a_regulated_project_asks_why_for_a_record_with_no_review_flow(
    open_as: Any, world: World
) -> None:
    from iki_server.org import services as org
    from iki_server.reviews import pins

    admin = world.users["admin"]
    org.set_project_regulated(
        world.project, True, by=admin, reason="GLP tox study KA-2027-01 starts here"
    )
    made = entities.create(
        world.users["editor"], "acme/protein.Sample", world.project, {"label": "Lot 7"}
    )
    record = Entity.objects.get(pk=made.entity.pk)
    assert pins.chosen(world.project, record.type) is None
    hrid = record.hrid

    # Its settings say it's regulated, and who made it so.
    page = open_as("editor", "/projects/kinase-atlas/settings/")
    card = page.locator("section").filter(
        has=page.get_by_role("heading", name="Regulated corrections")
    )
    expect(card).to_contain_text(
        f"{world.project.name} is regulated. Every correction needs a reason."
    )
    expect(card).to_contain_text(f"Turned on by {admin.name or admin.email}")
    expect(card).to_contain_text("Only an Org Admin can turn it off.")
    assert_clean(page)

    page.goto(f"/entities/{hrid}/edit/")
    page.get_by_role("heading", level=1, name=re.compile("^Edit ")).wait_for()
    page.get_by_role("textbox", name=re.compile("^Label")).fill("Lot 7, aliquot B")
    reason = page.get_by_role("textbox", name="Reason", exact=True)
    expect(reason).to_have_accessible_description(CORRECTION_HELP)
    assert_clean(page)
    page.get_by_role("button", name="Save changes").click()
    missing(page, reason, "Give a reason for changing a saved value.")
    assert Entity.objects.get(pk=record.pk).revision == 1

    reason.fill("Relabelled: this tube is aliquot B of lot 7")
    page.get_by_role("button", name="Save changes").click()
    page.get_by_text(f"Saved revision 2 of {hrid}.").wait_for()
    assert latest_reason(record) == "Relabelled: this tube is aliquot B of lot 7"
    assert_clean(page)

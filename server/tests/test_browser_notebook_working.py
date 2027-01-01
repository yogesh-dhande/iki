# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Working tables and file blocks in notebook entries (ADR 0335, 62v) in real browsers.

An author puts a sample in a working table with @, types amounts from the keyboard, copies a
row and pastes it as a spreadsheet would, and Iki calculates the totals. Signing pins the
sample's revision; once the sample changes, signing is refused where the values differ, and
Recalculate takes Iki's. The entry that made the sample lists this one under "Used by later
entries". A file block is chosen from the project's files, replaced, and its earlier file put
back. The page doesn't move as a file block's details arrive. Each page passes axe and fits a
phone's width."""

import re
from typing import Any
from uuid import uuid4

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
from test_browser import (  # noqa: F401 - fixtures
    PAGE_ERRORS,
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
from test_browser_notebook import document, entry, fits_a_phone, notebook, text
from test_notebook_entries import fixture_file

from iki_server.entities import notebooks
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, NotebookCapture, NotebookCaptureRow

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

SAMPLE = "acme/protein.Sample"
SAVED = re.compile(r"^Saved at ")


def mix(rows: int = 2) -> dict[str, Any]:
    """A dilution's working table: each sample, the volume to take and what was taken, and
    the mass that gives across the reactions."""
    return {
        "kind": "working_table",
        "working_table": {
            "columns": [
                {"name": "sample", "label": "Sample"},
                {"name": "volume", "label": "Volume", "unit": "uL"},
                {"name": "taken", "label": "Taken", "unit": "uL", "planned": "volume"},
                {
                    "name": "total",
                    "label": "Total",
                    "unit": "mg",
                    "formula": "sample.concentration * volume * reactions",
                },
            ],
            "rows": [{"id": str(uuid4()), "cells": {}} for _ in range(rows)],
        },
    }


REACTIONS = {"kind": "working_values", "working_values": {"reactions": {"value": 12}}}


def cell(grid: Locator, row: int, column: int) -> Locator:
    """The grid's cell in row `row` (1 is the first after the headings), column `column`
    (0 is the first after the row numbers)."""
    return grid.get_by_role("row").nth(row).get_by_role("gridcell").nth(column)


def signing_checkpoint(page: Page) -> None:
    signatures = page.get_by_role("region", name="Signatures")
    signatures.get_by_role("note").get_by_role("button", name="Checkpoint now").click()


def made_by(world: World, title: str, record: Entity) -> Any:
    """An entry whose result table submitted `record`."""
    making = entry(world, title, [text("Lysed and cleared.")])
    capture = NotebookCapture.objects.create(
        entity_id=making.pk, block_id=uuid4(), key=uuid4(), completed_at=None
    )
    NotebookCaptureRow.objects.create(
        capture=capture, row_id=uuid4(), edit=1, entity_id=record.pk, revision=1
    )
    return making


def test_an_empty_referenced_field_is_shown_as_a_calculation_fault(
    open_as: Any, world: World
) -> None:
    """A chosen record without the value a formula reads can't be calculated: nothing in the
    table can fill it, so it isn't shown as waiting, as a row still to fill in is."""
    notebook(world)
    made = entities.create(
        world.users["admin"], SAMPLE, world.project, {"label": "Unmeasured lysate"}
    )
    table = mix(rows=2)
    table["working_table"]["rows"][0]["cells"] = {
        "sample": {"record_id": str(made.entity.pk)},
        "volume": 100,
    }
    written = entry(world, "Lysate without concentration", [REACTIONS, table])
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    doc.get_by_role("button", name="Recalculate from the records as they are now").click()

    expect(
        doc.get_by_role("status").filter(
            has_text="1 value can’t be calculated. 1 row needs values to calculate."
        )
    ).to_be_visible()
    grid = doc.get_by_role("grid", name="Working table")
    missing = "The referenced record has no value for concentration."
    expect(cell(grid, 1, 3)).to_have_attribute("aria-invalid", "true")
    expect(cell(grid, 1, 3)).to_have_accessible_description(missing)
    # The row still to fill in waits, and says for what.
    expect(cell(grid, 2, 3)).not_to_have_attribute("aria-invalid", "true")
    expect(cell(grid, 2, 3)).to_have_accessible_description("Choose a record for Sample.")
    cell(grid, 1, 3).click()
    expect(doc.get_by_role("combobox", name="Formula for Total")).to_have_accessible_description(
        f"{missing} Fill it in on the record, or choose a different record."
    )
    assert_clean(page)


def test_an_author_calculates_in_a_working_table_and_signing_pins_what_it_read(
    open_as: Any, world: World
) -> None:
    notebook(world)
    made = entities.create(
        world.users["admin"], SAMPLE, world.project, {"label": "ABL1 lysate", "concentration": 2}
    )
    lysate = Entity.objects.get(pk=made.entity.pk)
    making = made_by(world, "ABL1 lysate preparation", lysate)
    written = entry(world, "ABL1 dilution for the kinase assay", [REACTIONS, mix()])
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    grid = doc.get_by_role("grid", name="Working table")
    expect(grid).to_have_attribute("aria-rowcount", "3")

    # A record in a cell with @, chosen from the keyboard.
    cell(grid, 1, 0).click()
    page.keyboard.type(f"@{lysate.hrid}")
    choices = page.get_by_role("listbox", name="Choose a record")
    expect(found(choices.get_by_role("option", name=re.compile(lysate.hrid)))).to_have_attribute(
        "aria-selected", "true"
    )
    page.keyboard.press("Enter")
    # A sample goes by its ID.
    expect(cell(grid, 1, 0)).to_have_text(lysate.hrid)
    expect(cell(grid, 1, 0)).to_be_focused()
    # Typed as in a spreadsheet: Enter goes down, Tab across.
    page.keyboard.press("ArrowRight")
    page.keyboard.type("100")
    page.keyboard.press("Tab")
    expect(cell(grid, 1, 2)).to_be_focused()
    page.keyboard.type("105")
    page.keyboard.press("Enter")
    expect(cell(grid, 2, 2)).to_be_focused()
    # Iki calculates once typing pauses, in the column's unit, and the difference from plan.
    expect(cell(grid, 1, 3)).to_have_text("2.4 mg")
    expect(cell(grid, 1, 2)).to_contain_text("Δ +5 μL")
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    assert_clean(page)

    # The row copied and pasted below it, as to and from a spreadsheet.
    cell(grid, 1, 0).click()
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Shift+ArrowRight")
    expect(cell(grid, 1, 2)).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ControlOrMeta+c")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Home")
    expect(cell(grid, 2, 0)).to_be_focused()
    page.keyboard.press("ControlOrMeta+v")
    expect(cell(grid, 2, 0)).to_have_text(lysate.hrid)
    expect(cell(grid, 2, 1)).to_have_text("100 μL")
    expect(cell(grid, 2, 3)).to_have_text("2.4 mg")
    expect(doc.get_by_role("status").first).to_have_text(SAVED)

    # Signed, each record's revision shows where it was read.
    signing_checkpoint(page)
    page.get_by_text(f"Checkpointed {written.hrid}. Read the new revision, then sign.").wait_for()
    expect(cell(grid, 1, 0)).to_contain_text(f"{lysate.hrid} · revision 1")
    expect(
        doc.get_by_text("Iki recalculated these values at the signing checkpoint")
    ).to_be_visible()
    assert_clean(page)

    # A change to the table, calculated; then the sample changes before it's signed.
    cell(grid, 1, 2).click()
    page.keyboard.type("104")
    page.keyboard.press("Enter")
    expect(cell(grid, 1, 2)).to_contain_text("Δ +4 μL")
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    entities.update(
        world.users["admin"], lysate, {"concentration": 3}, expected_revision=lysate.revision
    )
    signing_checkpoint(page)
    refused = doc.get_by_role("alert").filter(has_text="Iki didn’t sign or submit the entry")
    expect(refused).to_contain_text("Total, row 1: The calculated value is 3.6.")
    expect(cell(grid, 1, 3)).to_have_attribute("aria-invalid", "true")
    expect(cell(grid, 1, 3)).to_have_accessible_description(re.compile("calculated value is 3.6"))
    # The API refuses the signature with a 422, which Chromium and WebKit log as a failed
    # load: that, and nothing else.
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 422" not in e]
    assert_clean(page)
    refused.get_by_role("button", name="Recalculate").click()
    expect(cell(grid, 1, 3)).to_have_text("3.6 mg")
    expect(cell(grid, 2, 3)).to_have_text("3.6 mg")
    expect(refused).to_have_count(0)
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    signing_checkpoint(page)
    page.get_by_text(f"Checkpointed {written.hrid}. Read the new revision, then sign.").wait_for()
    expect(cell(grid, 1, 0)).to_contain_text(f"{lysate.hrid} · revision 2")
    assert_clean(page)
    fits_a_phone(page)

    # The entry that made the sample lists this one, and what it used.
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"/entities/{making.hrid}/")
    rail = page.get_by_role("complementary", name="About this record")
    used = rail.get_by_role("region", name="Used by later entries")
    expect(used.get_by_role("link", name=f"{written.hrid} · {written.title}")).to_have_attribute(
        "href", f"/entities/{written.hrid}/"
    )
    expect(used).to_contain_text(f"Used {lysate.hrid}")
    assert_clean(page)


def test_an_author_adds_a_column_with_a_unit_and_a_formula(open_as: Any, world: World) -> None:
    notebook(world)
    written = entry(world, "Master mix for 12 reactions", [REACTIONS, mix(rows=1)])
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    grid = doc.get_by_role("grid", name="Working table")
    doc.get_by_role("button", name="Add column").click()
    dialog = page.get_by_role("dialog", name="Add a column")
    dialog.get_by_role("textbox", name="Label").fill("Per reaction")
    expect(dialog.get_by_role("textbox", name="Name in formulas")).to_have_value("per_reaction")
    dialog.get_by_role("radio", name=re.compile("^Calculated")).check()
    formula = dialog.get_by_role("combobox", name="Formula")
    formula.click()
    page.keyboard.type("vol")
    suggestions = page.get_by_role("listbox", name="Names and functions")
    expect(suggestions.get_by_role("option").first).to_contain_text("volume")
    page.keyboard.press("Tab")
    page.keyboard.type(" / reac")
    page.keyboard.press("Enter")
    expect(formula).to_have_value("volume / reactions")
    dialog.get_by_role("combobox", name=re.compile("^Unit")).select_option("uL")
    assert_clean(page)
    dialog.get_by_role("button", name="Add column").click()
    expect(grid.get_by_role("columnheader", name=re.compile("^Per reaction"))).to_contain_text("μL")
    cell(grid, 1, 1).click()
    page.keyboard.type("120")
    page.keyboard.press("Enter")
    expect(cell(grid, 1, 4)).to_have_text("10 μL")
    # The formula bar shows a calculated cell's formula, and says what's wrong as it's typed.
    cell(grid, 1, 4).click()
    bar = doc.get_by_role("combobox", name="Formula for Per reaction")
    expect(bar).to_have_value("volume / reactions")
    page.keyboard.press("Enter")
    expect(bar).to_be_focused()
    page.keyboard.press("End")
    page.keyboard.type(")")
    expect(bar).to_have_accessible_description(
        re.compile("There’s a closing bracket without an opening one")
    )
    page.keyboard.press("Escape")
    expect(cell(grid, 1, 4)).to_be_focused()
    expect(bar).to_have_value("volume / reactions")
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    assert_clean(page)
    fits_a_phone(page)


def test_an_amount_typed_with_its_unit_is_taken_in_the_columns_unit(
    open_as: Any, world: World
) -> None:
    """An amount typed as the bench writes it, with its unit, goes in a column with a unit
    of its kind, converted to that unit. A column with no unit says where its unit is set,
    and once it's set, what was typed there is taken."""
    notebook(world)
    table = {
        "kind": "working_table",
        "working_table": {
            "columns": [
                {"name": "item", "label": "Item", "type": "text"},
                {"name": "amount", "label": "Amount"},
                {"name": "volume", "label": "Volume", "unit": "uL"},
            ],
            "rows": [{"id": str(uuid4()), "cells": {"item": "Tris-HCl pH 8.0, 1 M"}}],
        },
    }
    written = entry(world, "Lysis buffer, 50 mL", [table])
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    grid = doc.get_by_role("grid", name="Working table")
    cell(grid, 1, 2).click()
    page.keyboard.type("2.5 mL")
    page.keyboard.press("Enter")
    expect(cell(grid, 1, 2)).to_have_text("2500 μL")
    cell(grid, 1, 1).click()
    page.keyboard.type("25 uL")
    page.keyboard.press("Enter")
    expect(cell(grid, 1, 1)).to_have_accessible_description(
        "Numbers only: set this column’s unit under Column actions → Edit column."
    )
    assert_clean(page)
    doc.get_by_role("button", name="Column Amount actions").click()
    page.get_by_role("menuitem", name="Edit column…").click()
    dialog = page.get_by_role("dialog", name="Edit Amount")
    dialog.get_by_role("combobox", name=re.compile("^Unit")).select_option("uL")
    dialog.get_by_role("button", name="Save column").click()
    expect(cell(grid, 1, 1)).to_have_text("25 μL")
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    saved = notebooks.draft(written)[1][0]["working_table"]["rows"][0]["cells"]
    assert (saved["amount"], saved["volume"]) == (25, 2500), saved


def test_shift_tab_from_the_formula_bar_leaves_the_table(open_as: Any, world: World) -> None:
    """Tab from the formula bar goes on to the next cell, and Shift+Tab back out of the
    table in the page's order, rather than round to the grid again."""
    notebook(world)
    written = entry(world, "Master mix for 12 reactions", [REACTIONS, mix(rows=1)])
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    grid = doc.get_by_role("grid", name="Working table")
    cell(grid, 1, 1).click()
    bar = doc.locator("input.nb-formula-text")
    expect(bar).to_have_accessible_name(re.compile(r"^Volume, row 1 ?: value$"))
    bar.click()
    page.keyboard.type("10")
    page.keyboard.press("Tab")
    expect(cell(grid, 1, 1)).to_have_text("10 μL")
    expect(cell(grid, 1, 2)).to_be_focused()
    expect(bar).to_have_accessible_name(re.compile(r"^Taken, row 1 ?: value$"))
    bar.click()
    page.keyboard.type("10.5")
    page.keyboard.press("Shift+Tab")
    expect(cell(grid, 1, 2)).to_have_text(re.compile("^10.5 μL"))
    focused = page.evaluate(
        "() => [document.activeElement?.closest('[role=grid]') !== null,"
        " document.activeElement?.classList.contains('nb-formula-text')]"
    )
    assert focused == [False, False], focused


def test_an_author_chooses_a_file_replaces_it_and_puts_the_earlier_one_back(
    open_as: Any, world: World
) -> None:
    notebook(world)
    first = fixture_file(world, "text/plain", "b")
    second = fixture_file(world, "text/plain", "c")
    written = entry(world, "Plate reads of the ABL1 assay", [text("Read at 450 nm.")])
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    doc.get_by_role("textbox", name="Text").last.click()
    doc.get_by_role("button", name="Insert").click()
    page.get_by_role("menuitem", name=re.compile("^File")).click()
    picker = page.get_by_role("dialog", name="Choose files for this entry")
    picker.get_by_role("checkbox", name=first.name).check()
    picker.get_by_role("button", name="Choose 1 file").click()
    block = doc.get_by_role("group", name="File")
    expect(block.get_by_role("link", name=first.name)).to_be_visible()
    expect(block).to_contain_text("12 bytes")
    expect(block).to_contain_text("SHA-256 bbbbbbbbbbbb…")
    expect(block).to_contain_text("No records imported, no runs.")
    block.get_by_role("textbox", name="File caption").fill("Plate 1, first read")
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    assert_clean(page)

    block.get_by_role("button", name="Actions for this file").click()
    page.get_by_role("menuitem", name="Replace file…").click()
    replacing = page.get_by_role("dialog", name="Choose a file for the file block")
    # Chosen as it's pressed: the picker closes.
    replacing.get_by_role("radio", name=second.name).click()
    expect(replacing).to_have_count(0)
    expect(block.get_by_role("link", name=second.name)).to_be_visible()
    expect(block.get_by_role("textbox", name="File caption")).to_have_value("Plate 1, first read")
    expect(doc.get_by_role("status").first).to_have_text(SAVED)

    block.get_by_role("button", name="Actions for this file").click()
    page.get_by_role("menuitem", name="Earlier files…").click()
    versions = page.get_by_role("dialog", name="The block’s files")
    files = versions.get_by_role("list", name="Files, newest first")
    expect(files.get_by_role("listitem").first).to_contain_text(f"{second.name} Current")
    assert_clean(page)
    files.get_by_role("button", name=f"Use again: {first.name}").click()
    expect(versions).to_have_count(0)
    expect(block.get_by_role("link", name=first.name)).to_be_visible()
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    assert_clean(page)
    fits_a_phone(page)


def test_an_entry_doesnt_move_as_its_file_blocks_details_arrive(open_as: Any, world: World) -> None:
    notebook(world)
    plate = fixture_file(world, "text/plain", "d")
    written = entry(
        world,
        "Plate read and its dilutions",
        [
            {"kind": "file", "file": str(plate.pk), "caption": "Plate 1"},
            REACTIONS,
            mix(rows=1),
        ],
    )
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    grid = doc.get_by_role("grid", name="Working table")
    grid.wait_for()
    before = grid.bounding_box()
    block = doc.get_by_role("group", name="File")
    expect(block).to_contain_text("No records imported, no runs.")
    expect(block.get_by_role("link", name=plate.name)).to_be_visible()
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done(null)))")
    assert grid.bounding_box() == before, f"The table was at {before}, then {grid.bounding_box()}."


def test_a_named_value_typed_name_first_saves_as_it_goes(open_as: Any, world: World) -> None:
    """An author names a value before typing it: the entry saves with the value blank, and
    again once it's typed, never stopping to say it couldn't (QC3-011)."""
    notebook(world)
    made = entry(world, "Kinase buffer, 50 mL", [text("HEPES 50 mM, pH 7.5.")])
    page = open_as("editor", f"/entities/{made.hrid}/")
    doc: Locator = document(page, made.title)
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    page.keyboard.type("/named")
    menu = doc.get_by_role("listbox", name="Add a block")
    expect(menu.get_by_role("option")).to_have_text([re.compile(r"^Named values")])
    page.keyboard.press("Enter")
    name = doc.get_by_role("textbox", name="Name, value 1")
    expect(name).to_be_focused()
    page.keyboard.type("mw")
    status = doc.get_by_role("status").first
    expect(status).to_have_text(SAVED)
    expect(doc.get_by_role("alert")).to_have_count(0)
    assert notebooks.draft(made)[1][-1]["working_values"]["mw"]["value"] is None
    assert_clean(page)

    doc.get_by_role("textbox", name="Value of mw").click()
    page.keyboard.type("41551")
    expect(status).to_have_text("Saving…")
    expect(status).to_have_text(SAVED)
    expect(doc.get_by_role("alert")).to_have_count(0)
    assert notebooks.draft(made)[1][-1]["working_values"]["mw"]["value"] == 41551
    assert_clean(page)
    fits_a_phone(page)


def volumes(amount: float) -> dict[str, Any]:
    """What goes into a kinase reaction: each reagent, and the volume of it, in μL."""
    return {
        "kind": "working_table",
        "working_table": {
            "columns": [
                {"name": "item", "label": "Item", "type": "text"},
                {"name": "amount", "label": "Amount", "unit": "uL"},
            ],
            "rows": [{"id": str(uuid4()), "cells": {"item": "ATP, 10 mM", "amount": amount}}],
        },
    }


def test_a_mistyped_amount_kept_through_a_reload_leaves_the_table_in_the_entry(
    open_as: Any, world: World
) -> None:
    """An author mistypes an amount in a table Iki has, and the page reloads before it's put
    right. The entry keeps the table as it was saved, the typing comes back to put right, and
    the correction saves. Meanwhile the Signatures card names the table, and the signing
    checkpoint waits."""
    notebook(world)
    made = entry(
        world, "ATP for the ABL1 kinase assay", [text("Kinase buffer, pH 7.5."), volumes(17)]
    )
    table = notebooks.draft(made)[1][1]["block_id"]
    page = open_as("editor", f"/entities/{made.hrid}/")
    doc: Locator = document(page, made.title)
    grid = doc.get_by_role("grid", name="Working table")
    status = doc.get_by_role("status").first
    held = re.compile(r"1 block isn’t ready to save yet\.$")
    note = page.get_by_role("region", name="Signatures").get_by_role("note")
    waiting = note.get_by_role("button", name="Checkpoint now: put right what isn’t saved first")

    cell(grid, 1, 1).click()
    page.keyboard.type("25 drops")
    page.keyboard.press("Enter")
    expect(status).to_have_text(held)
    expect(note).to_contain_text("Working table isn’t saved yet.")
    expect(waiting).to_have_attribute("aria-disabled", "true")
    expect(doc).to_contain_text(
        "Working table isn’t saved yet. Only what’s saved goes in a revision"
    )
    assert_clean(page)
    # This browser keeps the typing until it's saved.
    page.wait_for_function(
        """() => Object.keys(localStorage).some((key) =>
            key.startsWith("iki.notebook.") && localStorage.getItem(key).includes("25 drops"))"""
    )

    sent: list[Any] = []
    page.on(
        "request",
        lambda request: (
            sent.append(request.post_data_json)
            if request.method == "PUT" and "/draft" in request.url
            else None
        ),
    )
    page.reload()
    doc = document(page, made.title)
    expect(doc.get_by_text(re.compile(r"^Brought back what you wrote here"))).to_be_visible()
    expect(status).to_have_text(held)
    expect(cell(grid, 1, 1)).to_have_attribute("aria-invalid", "true")
    expect(waiting).to_have_attribute("aria-disabled", "true")
    # Opening it again removed nothing: the entry has the table as it was saved.
    assert all(table in [b.get("block_id") for b in each["body"]] for each in sent)
    body = notebooks.draft(made)[1]
    assert [b["block_id"] for b in body][1] == table
    assert body[1]["working_table"]["rows"][0]["cells"]["amount"] == 17
    assert_clean(page)

    cell(grid, 1, 1).click()
    page.keyboard.type("25")
    page.keyboard.press("Enter")
    expect(status).to_have_text(SAVED)
    expect(note.get_by_role("button", name="Checkpoint now", exact=True)).not_to_have_attribute(
        "aria-disabled", "true"
    )
    body = notebooks.draft(made)[1]
    assert [b["block_id"] for b in body][1] == table
    assert body[1]["working_table"]["rows"][0]["cells"]["amount"] == 25
    assert_clean(page)


def test_a_file_chosen_down_an_entry_leaves_the_page_where_it_was(
    open_as: Any, world: World
) -> None:
    """Scrolled down a long entry, an author inserts a file chosen from the project's. The
    page stays where they were, the confirmation says what was added, and focus is back on
    Insert, in view."""
    notebook(world)
    chosen = fixture_file(world, "text/plain", "b")
    written = entry(
        world,
        "Plate reads of the ABL1 assay",
        [text(f"Plate {n + 1} read at 450 nm after 30 min.") for n in range(40)],
    )
    page = open_as("editor", f"/entities/{written.hrid}/")
    page.set_viewport_size({"width": 1366, "height": 820})
    doc = document(page, written.title)
    prose = doc.get_by_role("textbox", name="Text")
    expect(prose.nth(20)).to_have_text("Plate 21 read at 450 nm after 30 min.")
    prose.nth(3).click()
    insert = doc.get_by_role("button", name="Insert")
    # Down the page, with Insert still in view: the file goes in below what's on screen.
    page.evaluate("() => window.scrollTo(0, 400)")
    expect(insert).to_be_in_viewport()
    before = page.evaluate("() => scrollY")
    assert before >= 399, before
    insert.click()
    page.get_by_role("menuitem", name=re.compile("^File")).click()
    picker = page.get_by_role("dialog", name="Choose files for this entry")
    picker.get_by_role("checkbox", name=chosen.name).check()
    picker.get_by_role("button", name="Choose 1 file").click()
    expect(page.get_by_role("status").filter(has_text=f"Added {chosen.name}.")).to_be_visible()
    expect(doc.get_by_role("group", name="File")).to_have_count(1)
    expect(insert).to_be_focused()
    expect(insert).to_be_in_viewport()
    after = page.evaluate("() => scrollY")
    assert after >= before, (before, after)
    assert_clean(page)


#: Hen egg-white lysozyme's ε280 by Pace et al.'s coefficients (Protein Sci. 4, 2411-2423,
#: 1995: 6 Trp, 3 Tyr, 4 cystines) and its mass with its disulfides formed, as
#: test_notebook_working cites them.
A280_VALUES = {
    "kind": "working_values",
    "working_values": {
        "epsilon": {"value": 37970, "unit": "L/(mol.cm)"},
        "mw": {"value": 14304.94, "unit": "g/mol"},
        "path": {"value": 1, "unit": "cm"},
    },
}


def fractions() -> dict[str, Any]:
    """A size-exclusion run's fractions: each named, its A280, and its concentration."""
    return {
        "kind": "working_table",
        "working_table": {
            "columns": [
                {"name": "fraction", "label": "Fraction", "type": "text"},
                {"name": "a280", "label": "A280"},
                {
                    "name": "conc",
                    "label": "Concentration",
                    "unit": "mg/mL",
                    "formula": "a280 / (epsilon * path) * mw",
                },
            ],
            "rows": [{"id": str(uuid4()), "cells": {}} for _ in range(2)],
        },
    }


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_author_names_fractions_and_works_out_their_a280_concentrations(
    open_as: Any, world: World, color_scheme: str
) -> None:
    """QC3-008 and QC3-009: a fraction's name goes in a text column, an extinction
    coefficient carries its unit, and a formula can't calculate with a label."""
    notebook(world)
    written = entry(world, "Lysozyme, Superdex 75 fractions", [A280_VALUES, fractions()])
    page = open_as("editor", f"/entities/{written.hrid}/", color_scheme)
    doc = document(page, written.title)
    # The coefficient's unit is one the list offers, by what it measures.
    unit = doc.get_by_role("combobox", name="Unit of epsilon")
    expect(unit).to_have_value("L/(mol.cm)")
    expect(
        unit.locator("optgroup[label='Molar extinction coefficient'] option:checked")
    ).to_have_text("L/(mol·cm)")
    grid = doc.get_by_role("grid", name="Working table")
    expect(grid.get_by_role("columnheader", name=re.compile("^Fraction"))).to_contain_text("Text")

    def typed(row: int, column: int, label: str, text: str) -> None:
        """Typed into a cell, as F2 opens it for editing, and kept with Enter."""
        cell(grid, row, column).click()
        page.keyboard.press("F2")
        editing = grid.get_by_role("textbox", name=f"{label}, row {row}")
        editing.fill(text)
        editing.press("Enter")
        expect(editing).to_have_count(0)

    typed(1, 0, "Fraction", "B7 (peak)")
    typed(1, 1, "A280", "0.53")
    expect(cell(grid, 1, 0)).to_have_text("B7 (peak)")
    expect(cell(grid, 1, 2)).to_have_text("0.199674 mg/mL")
    # A comma that reads two ways isn't taken as either.
    typed(2, 1, "A280", "1,214")
    expect(cell(grid, 2, 1)).to_have_accessible_description(
        "“1,214” reads as 1214 or 1.214: type it without the comma, or with a decimal point."
    )
    typed(2, 1, "A280", "1.214")
    expect(cell(grid, 2, 1)).not_to_have_attribute("aria-invalid", "true")

    def saved() -> tuple[list[Any], Any]:
        rows = notebooks.draft(written)[1][1]["working_table"]["rows"]
        return [r["cells"].get("fraction") for r in rows[:2]], rows[1]["cells"].get("a280")

    # Saved once typing pauses: the draft has both, as typed.
    for _ in range(100):
        if saved() == (["B7 (peak)", None], 1.214):
            break
        page.wait_for_timeout(100)
    assert saved() == (["B7 (peak)", None], 1.214)
    expect(doc.get_by_role("status").first).to_have_text(SAVED)
    assert_clean(page)

    # A formula naming the label is refused as it's written, saying why.
    doc.get_by_role("button", name="Add column").click()
    dialog = page.get_by_role("dialog", name="Add a column")
    dialog.get_by_role("textbox", name="Label").fill("Twice")
    dialog.get_by_role("radio", name=re.compile("^Calculated")).check()
    dialog.get_by_role("combobox", name="Formula").fill("fraction * 2")
    expect(dialog).to_contain_text("Fraction holds text, which a formula can’t calculate with.")
    # A text column has no unit to choose.
    dialog.get_by_role("radio", name=re.compile("^Text")).check()
    expect(dialog.get_by_role("combobox", name=re.compile("^Unit"))).to_have_count(0)
    assert_clean(page)
    dialog.get_by_role("button", name="Add column").click()
    expect(grid.get_by_role("columnheader", name=re.compile("^Twice"))).to_contain_text("Text")
    assert_clean(page)
    fits_a_phone(page)


def test_a_result_table_asks_which_decimal_mark_its_numbers_have(
    open_as: Any, world: World
) -> None:
    """QC3-010: 0.811 reads one way; 1.214 reads two until the table says, in place."""
    from test_browser_comments import dismiss_notices

    notebook(world)
    table = {
        "kind": "table",
        "table": {
            "type": SAMPLE,
            "columns": [
                {"field": "label"},
                {"field": "concentration", "unit": "ug/mL"},
                {"field": "purity"},
            ],
            "rows": [{"id": str(uuid4()), "cells": [None, None, None]}],
        },
    }
    written = entry(world, "ABL1 kinase domain, nickel eluate", [table])
    page = open_as("editor", f"/entities/{written.hrid}/")
    doc = document(page, written.title)
    results = doc.get_by_role("group", name="Result table · Sample")
    results.get_by_role("textbox", name="Label, row 1").fill("ABL1-E2")
    purity = results.get_by_role("textbox", name="Purity, row 1")
    purity.fill("0.811")
    concentration = results.get_by_role("textbox", name="Concentration, row 1")
    concentration.fill("1.214")
    ask = results.get_by_role(
        "group", name="Some numbers read two ways. Which decimal mark do this table’s numbers use?"
    )
    expect(ask).to_be_visible()
    expect(concentration).to_have_attribute("aria-invalid", "true")
    expect(purity).not_to_have_attribute("aria-invalid", "true")
    assert_clean(page)
    ask.get_by_role("button", name="A decimal point: 1,234.5").click()
    expect(concentration).not_to_have_attribute("aria-invalid", "true")
    expect(ask).to_have_count(0)
    expect(results).to_contain_text("Numbers are read with a decimal point: 1,234.5.")
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    results.get_by_role("button", name="Submit results").click()
    expect(results).to_contain_text("All 1 row submitted.")
    expect(results.get_by_role("button", name="Use a decimal comma")).to_have_count(0)
    [sample] = Entity.objects.filter(type=SAMPLE)
    values = entities.current_values(entities.specific(sample))
    assert values["purity"] == pytest.approx(0.811)
    assert values["concentration"] == pytest.approx(0.001214)
    assert notebooks.draft(written)[1][0]["table"]["decimal"] == "point"
    # The confirmations at the window's foot stay over the entry's toolbar beneath them:
    # dismissed, so axe measures the toolbar's own targets.
    dismiss_notices(page, "All 1 row submitted.")
    assert_clean(page)

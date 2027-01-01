# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Records in notebook entries (ADR 0335) in real browsers: an author mentions a sample by
typing @ and choosing it from the keyboard, shows it as a record block, and signs the entry,
which pins the block to the sample's revision; once the sample changes, the block says a
newer version exists and links to both. The sample's page lists the entry under "Mentioned
in". Each page passes axe and fits a phone's width."""

import json
import re
from typing import Any

import pytest
from notebook_order import assert_notebook_order
from org_world import World
from playwright.sync_api import Locator, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    found,
    open_as,
    playwright,
    runs_out_of_time_once,
    server,
    world,
)
from test_browser_notebook import (
    document,
    entry,
    fits_a_phone,
    notebook,
    nothing_waits_to_sign,
    section,
    text,
)
from test_signatures import signed

from iki_server.entities import notebooks
from iki_server.entities import services as entities
from iki_server.entities.models import Entity

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

SAMPLE = "acme/protein.Sample"


def test_an_author_mentions_a_sample_shows_it_as_a_block_and_signing_pins_it(
    open_as: Any, world: World
) -> None:
    notebook(world)
    made_sample = entities.create(
        world.users["admin"],
        SAMPLE,
        world.project,
        {"label": "ABL1-A lysate", "concentration": 1.25},
    )
    lysate = Entity.objects.get(pk=made_sample.entity.pk)
    made = entry(
        world,
        "Western blot of ABL1",
        [section("Blot"), text("Loaded 20 µg per lane.")],
    )
    page = open_as("editor", f"/entities/{made.hrid}/")
    doc: Locator = document(page, made.title)
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Lysate from @SMP-")
    # Written in, it's no longer the empty line at the end: found by what it says.
    line = doc.get_by_role("textbox", name="Text").filter(has_text="Lysate from")
    # The list follows the combobox pattern: the text box points to the chosen option.
    choices = doc.get_by_role("listbox", name="Mention a record, run or file")
    option = found(choices.get_by_role("option", name=re.compile(rf"^{lysate.hrid}")))
    expect(option).to_have_attribute("aria-selected", "true")
    expect(line).to_have_attribute("aria-activedescendant", option.get_attribute("id") or "")
    expect(doc.get_by_role("status").filter(has_text="Up and down to choose")).to_have_count(1)
    assert_clean(page)
    page.keyboard.press("Enter")
    expect(choices).to_have_count(0)
    page.keyboard.type("was loaded in lane 2.")
    expect(line).to_contain_text(f"Lysate from {lysate.hrid} was loaded in lane 2.")
    expect(doc.get_by_role("status").first).to_have_text(re.compile(r"^Saved at "))

    # Pressed, the mention offers to show the sample as a block after the text.
    line.locator("[data-mention]").click()
    page.get_by_role("button", name="Show as a block").click()
    block = doc.get_by_role("group", name="Record, run or file")
    expect(block).to_contain_text("Shown as it is now. The signing checkpoint pins this revision.")
    expect(block.get_by_role("link", name=lysate.hrid)).to_be_visible()
    expect(block).to_contain_text("ABL1-A lysate")
    expect(block).to_contain_text("Concentration")
    expect(block).to_contain_text("1.25 mg/mL")
    expect(doc.get_by_role("status").first).to_have_text(re.compile(r"^Saved at "))
    assert_clean(page)

    # Signed, the block is pinned at the revision the signature covered.
    signatures = page.get_by_role("region", name="Signatures")
    signatures.get_by_role("note").get_by_role("button", name="Checkpoint now").click()
    page.get_by_text(f"Checkpointed {made.hrid}. Read the new revision, then sign.").wait_for()
    # Pinned for signing while it's still a draft: no signature claimed yet.
    page.reload()
    doc = document(page, made.title)
    block = doc.get_by_role("group", name=re.compile(lysate.hrid))
    expect(block).to_contain_text("Pinned at revision 1 for signing.")
    signed(world, "editor", str(made.pk), "signed", field="review")
    page.reload()
    doc = document(page, made.title)
    block = doc.get_by_role("group", name=re.compile(lysate.hrid))
    expect(block).to_contain_text("Pinned at revision 1 for signing.")
    expect(block).not_to_contain_text("A newer version exists.")

    # The sample changes: the entry keeps what it pinned, and says so.
    entities.update(
        world.users["admin"], lysate, {"concentration": 1.5}, expected_revision=lysate.revision
    )
    page.reload()
    doc = document(page, made.title)
    newer = doc.get_by_role("note").filter(has_text="A newer version exists.")
    expect(newer.get_by_role("link", name="See revision 1, as pinned")).to_have_attribute(
        "href", f"/entities/{lysate.hrid}/revisions/1/"
    )
    expect(newer.get_by_role("link", name=f"see {lysate.hrid} now")).to_have_attribute(
        "href", f"/entities/{lysate.hrid}/"
    )
    expect(doc.get_by_role("group", name=re.compile(lysate.hrid))).to_contain_text("1.25 mg/mL")
    # A reader's mention: its name and ID, a card on focus that Escape puts away.
    mention = doc.get_by_role("link", name=lysate.hrid).first
    mention.focus()
    card = page.get_by_role("tooltip")
    expect(card).to_contain_text(lysate.hrid)
    page.keyboard.press("Escape")
    expect(card).to_be_hidden()
    # Shown by the pointer alone, with focus elsewhere, Escape puts it away too, and it
    # stays away while the pointer rests there.
    mention.evaluate("link => link.blur()")
    mention.hover()
    expect(card).to_be_visible()
    page.keyboard.press("Escape")
    expect(card).to_be_hidden()
    box = mention.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2 + 1, box["y"] + box["height"] / 2)
    expect(card).to_be_hidden()
    page.mouse.move(0, 0)
    assert_clean(page)
    fits_a_phone(page)

    # The sample's page lists the entry, where its related records are.
    page.set_viewport_size({"width": 1440, "height": 900})
    newer.get_by_role("link", name=f"see {lysate.hrid} now").click()
    page.get_by_role("heading", level=1, name=re.compile(lysate.hrid)).wait_for()
    rail = page.get_by_role("complementary", name="About this record")
    mentioned = rail.get_by_role("region", name="Mentioned in")
    expect(mentioned.get_by_role("link", name=f"{made.hrid} · {made.title}")).to_have_attribute(
        "href", f"/entities/{made.hrid}/"
    )
    assert_clean(page)
    fits_a_phone(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_author_types_a_whole_id_and_presses_enter_at_once(
    open_as: Any, world: World, color_scheme: str
) -> None:
    """The record whose ID is typed is the one Enter mentions, even pressed before its search
    answers, and even when an entry the author changed lately mentions that ID too. The
    entry being written never offers itself (QC3-003)."""
    notebook(world)
    made_sample = entities.create(
        world.users["admin"], SAMPLE, world.project, {"label": "His6-PRK Ni-NTA pool"}
    )
    pool = Entity.objects.get(pk=made_sample.entity.pk)
    # Changed lately by the author, and mentioning the pool's ID: listed first by recency.
    lately = entry(
        world,
        "His6-PRK purification, run 2",
        [section("Ni-NTA"), text(f"Eluted {pool.hrid} with 250 mM imidazole.")],
    )
    made = entry(world, "His6-PRK SEC polish", [section("SEC")])
    page = open_as("editor", f"/entities/{made.hrid}/", color_scheme)
    doc: Locator = document(page, made.title)
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Loaded @")
    choices = doc.get_by_role("listbox", name="Mention a record, run or file")
    expect(choices.get_by_role("option", name=re.compile(rf"^{lately.title}"))).to_be_visible()
    # What it was used for lately leaves out the entry itself.
    expect(choices.get_by_role("option", name=re.compile(rf"^{made.title}"))).to_have_count(0)
    page.keyboard.type(pool.hrid)
    page.keyboard.press("Enter")
    expect(choices).to_have_count(0)
    line = doc.get_by_role("textbox", name="Text").filter(has_text="Loaded")
    mentioned = line.locator("[data-mention]")
    expect(mentioned).to_have_count(1)
    expect(mentioned).to_contain_text(pool.hrid)
    expect(line).not_to_contain_text(lately.hrid)
    page.keyboard.type("onto the Superdex 200.")
    expect(line).to_contain_text(f"Loaded {pool.hrid} onto the Superdex 200.")
    expect(doc.get_by_role("status").first).to_have_text(re.compile(r"^Saved at "))
    assert_clean(page)

    # Its own ID finds nothing to mention: an entry links to itself only by being itself.
    page.keyboard.press("Enter")
    own_id = re.compile(rf"/api/v1/search\?[^#]*\bq={re.escape(made.hrid)}(?:&|$)")
    with page.expect_response(own_id) as search:
        page.keyboard.type(f"See @{made.hrid}")
    assert search.value.ok, search.value.status
    expect(doc).to_contain_text(f"No record, run or file you can open matches “{made.hrid}”.")
    expect(choices.get_by_role("option")).to_have_count(0)
    assert_clean(page)
    fits_a_phone(page)


def test_a_mention_whose_search_ran_out_of_time_says_so_and_searches_again(
    open_as: Any, world: World
) -> None:
    """A search that runs out of time (ADR 0176) under load never tells the author that
    the sample they mean doesn't exist: it says the search took too long, and Enter or
    its button searches again, with the caret left where it was."""
    notebook(world)
    made_sample = entities.create(
        world.users["admin"], SAMPLE, world.project, {"label": "ABL1-C lysate"}
    )
    lysate = Entity.objects.get(pk=made_sample.entity.pk)
    made = entry(world, "Pull-down of ABL1-C", [section("Pull-down")])
    page = open_as("editor", f"/entities/{made.hrid}/")
    ran_out = runs_out_of_time_once(page, re.compile(r"[?&]q=SMP-(&|$)"))
    doc: Locator = document(page, made.title)
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("Bait from @SMP-")
    expect(doc).to_contain_text("The search took too long.")
    expect(doc.get_by_role("button", name="Try again")).to_be_visible()
    expect(doc).not_to_contain_text("No record, run or file you can open matches")
    assert_clean(page)
    page.keyboard.press("Enter")
    choices = doc.get_by_role("listbox", name="Mention a record, run or file")
    option = choices.get_by_role("option", name=re.compile(rf"^{lysate.hrid}"))
    expect(option).to_have_attribute("aria-selected", "true")
    assert len(ran_out) == 1
    page.keyboard.press("Enter")
    page.keyboard.type("was the bait.")
    line = doc.get_by_role("textbox", name="Text").filter(has_text="Bait from")
    expect(line).to_contain_text(f"Bait from {lysate.hrid} was the bait.")


def test_an_author_adds_a_record_block_from_the_slash_menu(open_as: Any, world: World) -> None:
    notebook(world)
    made_sample = entities.create(
        world.users["admin"], SAMPLE, world.project, {"label": "ABL1-B lysate"}
    )
    lysate = Entity.objects.get(pk=made_sample.entity.pk)
    made = entry(world, "Kinase assay of ABL1-B", [section("Assay")])
    page = open_as("editor", f"/entities/{made.hrid}/")
    doc: Locator = document(page, made.title)
    doc.get_by_role("textbox", name="Text").last.click()
    page.keyboard.type("/record")
    menu = doc.get_by_role("listbox", name="Add a block")
    expect(menu.get_by_role("option")).to_have_text([re.compile(r"^Record, run or file")])
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Show a record, run or file")
    dialog.get_by_role("combobox", name=re.compile("^Record, run or file")).fill(lysate.hrid)
    found(page.get_by_role("option", name=re.compile(rf"^{lysate.hrid}"))).click()
    assert_clean(page)
    dialog.get_by_role("button", name="Add it").click()
    block = doc.get_by_role("group", name="Record, run or file")
    expect(block.get_by_role("link", name=lysate.hrid)).to_be_visible()
    expect(doc.get_by_role("status").first).to_have_text(re.compile(r"^Saved at "))
    assert_clean(page)


def test_an_author_corrects_a_returned_entry_with_a_pinned_record_and_signs_it_again(
    open_as: Any, world: World
) -> None:
    """Review returns an entry whose record block its submission pinned. Each correction
    saves, the first leaving the block unpinned and the next sent without the old pin, and
    a new checkpoint pins it again for the signature (QC3-002)."""
    notebook(world, "regulated_qc")
    made_sample = entities.create(
        world.users["admin"],
        SAMPLE,
        world.project,
        {"label": "PKA-P3-B kinase", "concentration": 0.5},
    )
    kinase = Entity.objects.get(pk=made_sample.entity.pk)
    made = entry(
        world,
        "PKA activity, plate 3",
        [
            section("Plate 3"),
            text("Read at 30 min with the ADP-Glo reagent."),
            {"kind": "record", "record_id": str(kinase.pk)},
        ],
        protocol_id="SOP-KIN-004",
        protocol_revision="3",
    )
    edit, _, _ = notebooks.draft(made)
    notebooks.checkpoint(
        world.users["editor"], made, "submit", revision=made.revision, edit=edit, reason=""
    )
    signed(world, "editor", str(made.pk), "submitted", field="review")
    signed(
        world,
        "admin",
        str(made.pk),
        "recorded",
        field="review",
        reason="State the ATP concentration used in the assay.",
    )
    assert notebooks.draft(made)[1][2]["record_revision"] == kinase.revision

    page = open_as("editor", f"/entities/{made.hrid}/")
    doc: Locator = document(page, made.title)
    panel = doc.get_by_role("region", name="Returned to Draft")
    expect(panel).to_contain_text("“State the ATP concentration used in the assay.”.")
    reading = doc.get_by_role("textbox", name="Text").filter(has_text="ADP-Glo")
    reading.click()
    page.keyboard.press("End")
    page.keyboard.type(" ATP 100 µM.")
    status = doc.get_by_role("status").first
    expect(status).to_have_text("Not saved: give a reason for your changes")
    panel.get_by_role("textbox", name="Your reason for these changes").fill(
        "Added the ATP concentration review asked for"
    )
    panel.get_by_role("button", name="Save with this reason").click()
    expect(status).to_have_text(re.compile(r"^Saved at "))
    # The next save is the one that sent the old pin, and was refused.
    reading.click()
    page.keyboard.press("End")
    page.keyboard.type(" Fresh ATP stock.")
    expect(status).to_have_text(re.compile(r"^Saved at "))
    expect(doc.get_by_role("alert")).to_have_count(0)
    saved = notebooks.draft(made)[1]
    assert saved[1]["prose"][0]["text"].endswith("ATP 100 µM. Fresh ATP stock.")
    assert saved[2]["record_revision"] is None
    assert_clean(page)

    # Signing needs the block pinned again: the Signatures card's checkpoint does it.
    signatures = page.get_by_role("region", name="Signatures")
    note = signatures.get_by_role("note")
    note.get_by_text("Your latest writing is autosaved but isn’t in a revision yet.").wait_for()
    note.get_by_role("button", name="Checkpoint now").click()
    page.get_by_text(f"Checkpointed {made.hrid}. Read the new revision, then sign.").wait_for()
    nothing_waits_to_sign(note)
    expect(signatures.get_by_role("button", name=re.compile("^Sign: ")).first).to_be_enabled()
    again = signed(world, "editor", str(made.pk), "submitted", field="review").signature
    assert again is not None
    body = json.loads(again.content)["values"]["body"]
    assert body[2]["record_revision"] == kinase.revision
    assert_clean(page)
    fits_a_phone(page)


def test_after_the_editors_checkpoint_the_signatures_card_pins_records_for_signing(
    open_as: Any, world: World
) -> None:
    """The editor's own checkpoint makes a revision without pinning record blocks. The
    Signatures card says signing still needs them pinned, even after a reload with nothing
    new written, and its checkpoint opens Sign with no other change (QC3-005)."""
    notebook(world)
    made_sample = entities.create(
        world.users["admin"],
        SAMPLE,
        world.project,
        {"label": "ABL1-A lysate", "concentration": 1.25},
    )
    lysate = Entity.objects.get(pk=made_sample.entity.pk)
    made = entry(
        world,
        "Western blot of ABL1",
        [
            section("Blot"),
            text("Loaded 20 µg per lane."),
            {"kind": "record", "record_id": str(lysate.pk)},
        ],
    )
    page = open_as("editor", f"/entities/{made.hrid}/")
    doc: Locator = document(page, made.title)
    doc.get_by_role("textbox", name="Text").filter(has_text="20 µg").click()
    page.keyboard.press("End")
    page.keyboard.type(" Transferred at 100 V for 60 min.")
    expect(doc.get_by_role("status").first).to_have_text(re.compile(r"^Saved at "))
    doc.get_by_role("button", name="Checkpoint now", exact=True).click()
    page.get_by_text(re.compile(r"^Saved revision \d+\.$")).wait_for()
    assert_notebook_order()
    expect(
        doc.get_by_role("button", name="Checkpoint now: nothing new to checkpoint")
    ).to_be_visible()

    page.reload()
    document(page, made.title)
    signatures = page.get_by_role("region", name="Signatures")
    note = signatures.get_by_role("note")
    expect(
        note.get_by_text(
            "A signature covers the exact revisions of the records, tables and files this entry "
            "shows. Checkpoint now to pin them, then read the revision you sign."
        )
    ).to_be_visible()
    assert_clean(page)
    note.get_by_role("button", name="Checkpoint now").click()
    page.get_by_text(f"Checkpointed {made.hrid}. Read the new revision, then sign.").wait_for()
    nothing_waits_to_sign(note)
    expect(signatures.get_by_role("button", name=re.compile("^Sign: ")).first).to_be_enabled()
    pinned = signed(world, "editor", str(made.pk), "signed", field="review").signature
    assert pinned is not None
    assert json.loads(pinned.content)["values"]["body"][2]["record_revision"] == lysate.revision
    assert_clean(page)
    fits_a_phone(page)

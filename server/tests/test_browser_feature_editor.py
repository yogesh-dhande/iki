# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""The feature editor in real browsers, on pUC19c (GenBank L09137.2): its polylinker,
EcoRI's site at 396 to HindIII's ending at 452, annotated from the bases selected in its
sequence viewer; renamed and turned onto the forward strand from its record's Features
table, by keyboard, after pressing it on the map; then removed from the viewer, saying why.
Each change is a revision with who made it and why, and the feature already there keeps
its qualifiers through all of them. A change made from an old revision, after someone else
saved, overwrites nothing: the dialog says so, the page shows their change, and saving
again keeps both. Each page and dialog passes axe in both themes and fits a phone."""

from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    NO_SIDEWAYS_SCROLL,
    PAGE_ERRORS,
    PUC19,
    _orm_beside_playwright,
    _place,
    assert_clean,
    browser,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.entities import services as entities
from iki_server.entities.models import Entity

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: AatII's site, GACGTC at 2,617–2,622 (Biopython's nt_search finds it there), as an
#: imported record's feature: with a qualifier the editor doesn't edit, which every change
#: keeps.
AATII = {
    "type": "misc_feature",
    "name": "AatII site",
    "start": 2617,
    "end": 2622,
    "strand": "none",
    "qualifiers": {"note": "GACGTC, cut by AatII"},
}


def plasmid(world: World) -> Entity:
    """pUC19c, as an import of its GenBank record with one feature annotated."""
    assert (PUC19[395:401], PUC19[446:452], PUC19[2616:2622]) == ("GAATTC", "AAGCTT", "GACGTC")
    saved = entities.create(
        world.users["admin"],
        "acme/dna.Plasmid",
        world.project,
        {"name": "pUC19c", "bases": PUC19, "topology": "circular", "features": [AATII]},
    )
    return Entity.objects.get(pk=saved.entity.pk)


def features_of(record: Entity) -> list[dict[str, Any]]:
    record.refresh_from_db()
    features: list[dict[str, Any]] = entities.current_values_of([record])[record.pk]["features"]
    return features


#: Scrolls the page so the button labelled so ends just inside the window's foot.
AT_THE_FOOT = """(label) => {
  const box = document.querySelector(`button[aria-label="${label}"]`).getBoundingClientRect();
  window.scrollBy(0, box.bottom - window.innerHeight + 4);
}"""

#: What has focus is wholly above the notices at the window's foot.
CLEAR_OF_THE_NOTICE = """() => {
  const notice = document.querySelector(".notices-list .notice");
  return notice !== null
    && document.activeElement.getBoundingClientRect().bottom
      <= notice.getBoundingClientRect().top;
}"""


def said(page: Page, text: str) -> None:
    page.locator(".notices").get_by_text(text).wait_for()


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_feature_annotated_from_the_bases_edited_from_the_map_and_removed(
    open_as: Any, world: World, color_scheme: str
) -> None:
    record = plasmid(world)
    hrid = record.hrid
    page = open_as("editor", f"/entities/{hrid}/viewers/sequence/", color_scheme)
    # Tall enough for both rows the polylinker is on to be drawn below what stays over them.
    page.set_viewport_size({"width": 1280, "height": 1400})
    page.get_by_role("application", name="Bases of pUC19c").wait_for()
    page.locator(".sequence-row[data-index='7']").scroll_into_view_if_needed()

    # From after base 395 to after base 452, by pointer: EcoRI's site to HindIII's.
    page.mouse.click(*_place(page, 6, 35))
    page.keyboard.down("Shift")
    page.mouse.click(*_place(page, 7, 32))
    page.keyboard.up("Shift")
    page.get_by_text("Bases 396–452 selected: 57 bp").wait_for()
    page.locator(".sequence-tools").get_by_role("button", name="Add feature").click()
    dialog = page.get_by_role("dialog", name="Add a feature to pUC19c")
    expect(dialog.get_by_role("textbox", name="Start")).to_have_value("396")
    expect(dialog.get_by_role("textbox", name="End")).to_have_value("452")
    expect(dialog.get_by_role("combobox", name="Type")).to_be_focused()
    page.keyboard.type("misc_feature")
    dialog.get_by_role("textbox", name="Name (optional)").fill("MCS")
    dialog.get_by_role("textbox", name="Reason (optional)").fill("Polylinker, EcoRI to HindIII")
    assert_clean(page)
    dialog.get_by_role("button", name="Add feature").click()
    said(page, f"Added MCS. Saved revision 2 of {hrid}.")
    # Drawn in place, under what's still selected.
    page.locator(".sequence-track [title^='MCS (misc_feature, 396..452)']").first.wait_for()
    page.get_by_text("Bases 396–452 selected: 57 bp").wait_for()
    mcs = {"type": "misc_feature", "name": "MCS", "start": 396, "end": 452, "strand": "none"}
    assert features_of(record) == [mcs, AATII]
    assert_clean(page)

    # On its record's page, pressed on the map: its row in the Features table is marked and
    # its name takes focus, and its editing is there, by keyboard.
    page.goto(f"/entities/{hrid}/")
    card = page.get_by_role("region", name="Features")
    map_image = page.get_by_role("img", name="Circular map of pUC19c, 2,686 bp: MCS, AatII site")
    map_image.locator("[data-feature='0']").click()
    expect(card.get_by_role("cell", name="MCS", exact=True)).to_be_focused()
    edit = card.get_by_role("button", name="Edit MCS")
    edit.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Edit MCS")
    name = dialog.get_by_role("textbox", name="Name (optional)")
    name.fill("MCS (EcoRI–HindIII)")
    dialog.get_by_role("radio", name="Forward").focus()
    page.keyboard.press("Space")
    expect(dialog.get_by_role("radio", name="Forward")).to_be_checked()
    dialog.get_by_role("textbox", name="Reason (optional)").fill("Reads EcoRI to HindIII, 5′ to 3′")
    assert_clean(page)
    name.press("Enter")
    said(page, f"Saved MCS (EcoRI–HindIII). Saved revision 3 of {hrid}.")
    # Focus is back on its Edit, in its row.
    expect(dialog).not_to_be_visible()
    expect(card.get_by_role("button", name="Edit MCS (EcoRI–HindIII)")).to_be_focused()
    renamed = {**mcs, "name": "MCS (EcoRI–HindIII)", "strand": "forward"}
    assert features_of(record) == [renamed, AATII]
    assert_clean(page)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    page.set_viewport_size({"width": 1280, "height": 1400})

    # Back in the viewer, pressing its bar shows it, said in words with its editing.
    page.goto(f"/entities/{hrid}/viewers/sequence/")
    page.locator(".sequence-row[data-index='6']").scroll_into_view_if_needed()
    page.locator(".sequence-row[data-index='6'] .sequence-track [data-feature='0']").click()
    shown = page.get_by_role("group", name="Shown feature: MCS (EcoRI–HindIII)")
    shown.get_by_text("misc_feature, 396..452, forward strand, 57 bp").wait_for()
    shown.get_by_role("button", name="Remove").click()
    dialog = page.get_by_role("alertdialog", name="Remove MCS (EcoRI–HindIII)?")
    dialog.get_by_text(
        f"MCS (EcoRI–HindIII) (misc_feature, 396..452) is removed from {hrid}’s features."
    ).wait_for()
    dialog.get_by_role("textbox", name="Reason (optional)").fill("Annotated on the vector")
    assert_clean(page)
    dialog.get_by_role("button", name="Remove").click()
    said(page, f"Removed MCS (EcoRI–HindIII). Saved revision 4 of {hrid}.")
    expect(page.get_by_role("group", name="Shown feature: MCS (EcoRI–HindIII)")).to_have_count(0)
    # Focus goes to the row in its place.
    expect(page.get_by_role("button", name="Edit AatII site")).to_be_focused()
    assert features_of(record) == [AATII]
    assert_clean(page)

    # Each change is a revision, by the person who made it, with their reason.
    editor = world.users["editor"]
    revisions = list(record.revisions.filter(number__gt=1).order_by("number"))
    assert [(r.number, r.user_id, r.reason) for r in revisions] == [
        (2, editor.pk, "Polylinker, EcoRI to HindIII"),
        (3, editor.pk, "Reads EcoRI to HindIII, 5′ to 3′"),
        (4, editor.pk, "Annotated on the vector"),
    ]
    page.goto(f"/entities/{hrid}/audit/")
    trail = page.locator(".trail")
    for number, reason in ((2, "Polylinker"), (3, "Reads EcoRI"), (4, "Annotated on")):
        trail.locator(".trail-rev").filter(has_text=f"Revision {number}:").filter(
            has_text=reason
        ).wait_for()
    assert_clean(page)


def test_a_feature_saved_after_someone_elses_change_never_overwrites_it(
    open_as: Any, world: World
) -> None:
    record = plasmid(world)
    hrid = record.hrid
    page = open_as("editor", f"/entities/{hrid}/viewers/sequence/")
    page.get_by_role("button", name="Edit AatII site").click()
    dialog = page.get_by_role("dialog", name="Edit AatII site")
    dialog.get_by_role("textbox", name="Name (optional)").fill("AatII")

    # Meanwhile someone else annotates HindIII's site, from the page they had open.
    hindiii = {"type": "misc_feature", "name": "HindIII site", "start": 447, "end": 452}
    entities.update(
        world.users["admin"],
        record,
        {"features": [hindiii, AATII]},
        expected_revision=1,
        reason="HindIII site",
    )
    dialog.get_by_role("button", name="Save").click()
    dialog.get_by_text(
        "Someone else saved it while this was open, so nothing was saved yet."
    ).wait_for()
    # Theirs is on the page now; what was typed is still in the dialog.
    page.locator(".sequence-features").get_by_text("HindIII site").wait_for()
    expect(dialog.get_by_role("textbox", name="Name (optional)")).to_have_value("AatII")
    assert features_of(record) == [hindiii, AATII]
    # The 412 Chromium and WebKit log is the refusal the dialog shows.
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 412" not in e]
    assert_clean(page)

    # AatII's row at the window's foot, where the notice that it's saved comes.
    page.evaluate(AT_THE_FOOT, "Edit AatII site")
    dialog.get_by_role("button", name="Save").click()
    said(page, f"Saved AatII. Saved revision 3 of {hrid}.")
    assert features_of(record) == [hindiii, {**AATII, "name": "AatII"}]
    # On AatII's Edit, though the row it was opened from is HindIII's now, and moved up from
    # under the notice: never hidden by it (WCAG 2.4.11).
    expect(page.get_by_role("button", name="Edit AatII", exact=True)).to_be_focused()
    page.wait_for_function(CLEAR_OF_THE_NOTICE, timeout=5000)
    assert_clean(page)

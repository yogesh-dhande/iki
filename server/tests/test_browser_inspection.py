# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Inspection exports (ADR 0343) in real browsers: a QA reader asks for a readable copy of
a lot from its ⋯ menu, watches it being written, downloads the PDF and checks the download
against what Iki wrote; a project Admin packs the lot with everything linked to it, such as
the notebook entry that mentions it, from the project's Inspection tab. Each page passes
axe in light and dark, keeps its targets 24 pixels or more and fits a phone's width."""

import hashlib
import re
from typing import Any, cast

import pytest
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    found,
    open_as,
    playwright,
    server,
    tasks,
    world,
)
from test_browser_notebook import entry, fits_a_phone, notebook

from iki_server.bundles.models import BundleExport
from iki_server.entities import services as entities
from iki_server.entities.models import Entity

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

LOT = "acme/protein.Lot"


def big_enough(page: Page, *names: str) -> None:
    """WCAG 2.5.8: each control is a 24 pixel target at least."""
    for name in names:
        control = page.get_by_role("button", name=name, exact=True).or_(
            page.get_by_role("link", name=name, exact=True)
        )
        box = control.first.bounding_box()
        assert box is not None and box["width"] >= 24 and box["height"] >= 24, (name, box)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_reader_exports_a_readable_copy_and_checks_the_download(
    open_as: Any, world: World, tasks: Any, color_scheme: str
) -> None:
    lot = cast(
        Entity,
        entities.create(
            world.users["admin"], LOT, world.project, {"label": "ABL1 lot 7, released"}
        ).entity,
    )
    page: Page = open_as("viewer", f"/entities/{lot.hrid}/", color_scheme)
    page.get_by_role("button", name=f"More actions for {lot.hrid}").click()
    page.get_by_role("menuitem", name="Export for inspection…").click()
    dialog = page.get_by_role("dialog", name=f"Export {lot.hrid} for inspection")
    expect(dialog.get_by_role("radio", name=re.compile("^Readable copy"))).to_be_checked()
    expect(dialog.get_by_role("radio", name=re.compile("^Inspection pack"))).to_be_disabled()
    expect(dialog).to_contain_text("Only the project’s Admins can export inspection packs.")
    expect(dialog.get_by_label("Revision", exact=True)).to_have_value("1")
    assert_clean(page)
    dialog.get_by_role("textbox", name=re.compile("^Why")).fill("FDA inspection, request 4")
    dialog.get_by_role("button", name="Export").click()

    heading = page.get_by_role("heading", name=re.compile(rf"^Readable copy: {lot.hrid}"))
    heading.wait_for()
    made = BundleExport.objects.get(inspection__isnull=False)
    assert page.url.endswith(f"/projects/{world.project.slug}/inspection/{made.pk}/")
    # The task runner writes it; the page follows it to Ready.
    expect(heading.get_by_text("Ready")).to_be_visible(timeout=60_000)
    completeness = page.get_by_role("region", name="Completeness")
    expect(completeness).to_contain_text("Nothing was withheld or left out.")
    expect(completeness).to_contain_text("It holds 1 readable copy of 1 record.")
    contents = page.get_by_role("region", name="What it holds")
    expect(contents.get_by_role("link", name=f"{lot.hrid}, revision 1")).to_have_attribute(
        "href", f"/entities/{lot.hrid}/revisions/1/"
    )
    assert_clean(page)
    big_enough(page, "Download PDF", "Copy SHA-256")

    with page.expect_download() as downloading:
        page.get_by_role("link", name="Download PDF").click()
    pdf = downloading.value.path().read_bytes()
    made.refresh_from_db()
    assert hashlib.sha256(pdf).hexdigest() == made.sha256
    assert pdf.startswith(b"%PDF")
    verify = page.get_by_role("region", name="Verify a download")
    verify.get_by_label("Downloaded file").set_input_files(
        {"name": "copy.pdf", "mimeType": "application/pdf", "buffer": pdf}
    )
    expect(verify.get_by_role("status")).to_contain_text(
        "copy.pdf is the file Iki wrote, unchanged."
    )
    verify.get_by_label("Downloaded file").set_input_files(
        {"name": "edited.pdf", "mimeType": "application/pdf", "buffer": pdf + b"\n"}
    )
    expect(verify.get_by_role("status")).to_contain_text("edited.pdf isn’t the file Iki wrote")
    assert_clean(page)
    fits_a_phone(page)

    # The project's Inspection tab lists it, as theirs.
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("link", name="Inspection", exact=True).first.click()
    listed = page.get_by_role("table", name="Your inspection exports, newest first")
    expect(
        listed.get_by_role("link", name=f"Readable copy: {lot.hrid}, revision 1")
    ).to_be_visible()
    expect(page.get_by_role("heading", name="Pack records for an inspection")).to_have_count(0)
    assert_clean(page)
    fits_a_phone(page)


def test_an_admin_packs_a_lot_with_the_entries_that_mention_it(
    open_as: Any, world: World, tasks: Any
) -> None:
    lot = cast(
        Entity,
        entities.create(world.users["admin"], LOT, world.project, {"label": "ABL1 lot 7"}).entity,
    )
    notebook(world)
    thaw = entry(
        world,
        "Thaw of ABL1 lot 7",
        [
            {
                "kind": "prose",
                "prose": [
                    {"text": "Thawed "},
                    {"text": "@", "mention": str(lot.pk)},
                    {"text": " on ice for 30 min."},
                ],
            }
        ],
    )
    page: Page = open_as("admin", f"/projects/{world.project.slug}/inspection/")
    form = page.get_by_role("region", name="Pack records for an inspection")
    form.wait_for()
    expect(page.get_by_text("You haven’t asked for any here yet.")).to_be_visible()
    picker = form.get_by_role("combobox", name=re.compile("^Record"))
    picker.fill(lot.hrid)
    found(page.get_by_role("option", name=re.compile(lot.hrid))).first.click()
    form.get_by_role("button", name="Add to the pack").click()
    expect(form.get_by_role("list", name="Records to pack")).to_contain_text(lot.hrid)
    expect(
        form.get_by_role("checkbox", name=re.compile("^Include everything linked"))
    ).to_be_checked()
    assert_clean(page)
    big_enough(page, f"Remove {lot.hrid}", "Add to the pack", "Export pack")
    fits_a_phone(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    form.get_by_role("textbox", name=re.compile("^Why")).fill("Lot release evidence for QA")
    form.get_by_role("button", name="Export pack").click()

    heading = page.get_by_role(
        "heading", name=re.compile(rf"^Inspection pack, with linked records: {lot.hrid}")
    )
    heading.wait_for()
    expect(heading.get_by_text("Ready")).to_be_visible(timeout=60_000)
    contents = page.get_by_role("region", name="What it holds")
    expect(contents.get_by_role("link", name=f"{thaw.hrid}, revision 1")).to_be_visible()
    expect(contents.get_by_role("link", name=f"{lot.hrid}, revision 1")).to_be_visible()
    verify = page.get_by_role("region", name="Verify a download")
    expect(verify).to_contain_text("iki bundle verify")
    expect(page.get_by_role("link", name="Download pack")).to_be_visible()
    assert_clean(page)
    fits_a_phone(page)

# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""What's in each thing, on Storage's box page in real browsers (ADR 0180, ADR 0139): each
tube's contents and how much is left, in its unit as people write it, in its row and on its
map; and after a draw from the tube, the box page shows what's left without a reload.

The server's tube is of its lot, as the inventory plugin's tube is of its contents: its
amount names the lot as its `material`. The fixture plugins' tube doesn't, so this module
has a server of its own whose plugins say so; nothing about it touches the database."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from iki_test_plugins import ensure_built
from org_world import World
from playwright.sync_api import Page, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    serving,
    world,
)
from test_browser_storage import fits, make, put
from test_storage import BOX, TUBE

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

LOT = "acme/protein.Lot"


def tubes_of_their_lot(plugins: Path) -> None:
    """The fixture plugins with the protein plugin's tube of its lot: its amount's
    `material`, which names an immutable reference."""
    tube = plugins / "protein" / "types" / "tube.yaml"
    text = tube.read_text(encoding="utf-8")
    for was, now in (
        (
            "amount: { unit: uL, label: Volume, follows: [sample, lot] }",
            "amount: { unit: uL, label: Volume, follows: [sample, lot], material: lot }",
        ),
        ("lot: { type: ref, to: Lot }", "lot: { type: ref, to: Lot, immutable: true }"),
    ):
        assert was in text, was
        text = text.replace(was, now)
    tube.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, its tubes each of their lot."""
    with django_db_blocker.unblock():
        plugins = ensure_built("tube-material", tubes_of_their_lot)
        with serving(tmp_path_factory, _s3_endpoint, _s3_bucket, plugins) as running:
            yield running


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_box_shows_what_its_tube_holds_and_whats_left_after_a_draw(
    open_as: Any, world: World, color_scheme: str
) -> None:
    lot = make(world, LOT, {"label": "ADH1-P3"})
    box = make(world, BOX, {"name": "Protein stocks", "rows": 9, "columns": 9})
    tube = make(
        world,
        TUBE,
        {"barcode": "ADH1-0001", "lot": lot["id"]},
        amount={"value": "500", "unit": "uL"},
    )
    put(world, (tube, box, "A1"))

    page: Page = open_as("admin", f"/storage/{box['hrid']}/", color_scheme)
    contents = page.get_by_role("table", name=f"What’s in {box['hrid']}")
    row = contents.get_by_role("row").filter(has_text=tube["hrid"])
    expect(row.get_by_role("link", name=lot["hrid"], exact=True)).to_be_visible()
    expect(row).to_contain_text("500 μL")
    grid = page.get_by_role("grid", name="Protein stocks’s positions")
    holds = re.compile(rf"^A1, {tube['hrid']}.*, holds {lot['hrid']}.*, 500 μL left$")
    expect(grid.get_by_role("gridcell", name=holds)).to_have_count(1)
    assert_clean(page)
    fits(page)
    page.set_viewport_size({"width": 1280, "height": 900})

    # To the tube, by its row, and a draw from it.
    row.get_by_role("link", name=tube["hrid"], exact=True).click()
    card = page.get_by_role("region", name="Volume", exact=True)
    expect(card.locator(".amount-value")).to_have_text("500 μL")
    card.get_by_role("button", name="Draw", exact=True).click()
    dialog = page.get_by_role("alertdialog", name=f"Draw from {tube['hrid']}")
    dialog.get_by_role("textbox", name="How much").fill("100")
    dialog.get_by_role("textbox", name="Scan its label").fill("ADH1-0001")
    dialog.get_by_role("textbox", name=re.compile(r"^Reason")).fill("ADH activity assay")
    dialog.get_by_role("button", name="Draw", exact=True).click()
    expect(page.get_by_text(f"{tube['hrid']} has 400 μL now.")).to_be_visible()
    expect(card.locator(".amount-value")).to_have_text("400 μL")

    # Back to the box: it reads the tube's amount again, without a reload.
    page.go_back()
    expect(row).to_contain_text("400 μL")
    left = re.compile(rf"^A1, {tube['hrid']}.*, 400 μL left$")
    expect(grid.get_by_role("gridcell", name=left)).to_have_count(1)
    assert_clean(page)
    page.context.close()

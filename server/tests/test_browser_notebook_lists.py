# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A project's notebook lists in real browsers (ADR 0335): its entries, its protocols and a
protocol's versions, its templates and a template's editions. A long title wraps in its own
column, never over the columns beside it, on a laptop's screen; on a phone each row is a
card, its title first and each other column on a line of its own, named. Each list passes
axe, in light and dark, and doesn't move once it's shown."""

import datetime as dt
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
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
from test_browser_notebook import AUTHOR, entry, fits_a_phone, notebook, section, text
from test_notebook_templates import MANAGER, choose_template
from test_signatures import signed

from iki_plugin_iki__core.models import NotebookTemplate
from iki_server.entities import notebook_templates, protocols
from iki_server.entities import services as entities
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.reviews import choices

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

ASSAY = (
    "PKA C-alpha kinase assay, ATP titration 0–500 µM in 12 points with 10 nM enzyme, "
    "ADP-Glo readout, plate 3 of 4"
)
PURIFICATION = "Ni-NTA purification of His6-PRKACA from 1 L BL21(DE3), fractions 2–4 pooled"
METHOD = "Ni-NTA purification of His6-tagged kinases from E. coli BL21(DE3), gravity flow"
TEMPLATE = "Kinase activity assay (ADP-Glo), 384-well, ATP titration with Km determination"

SHIFTS = """() => performance.getEntriesByType('layout-shift')
    .filter((e) => !e.hadRecentInput).reduce((sum, e) => sum + e.value, 0)"""

# What's drawn in each of a table's cells and isn't inside it: a title running over the
# columns beside it, as QC found the entry list doing at a phone's and a laptop's width.
SPILLED = """(table) => {
  const out = [];
  for (const cell of table.querySelectorAll("tbody td")) {
    const box = cell.getBoundingClientRect();
    for (const el of cell.querySelectorAll("a, .badge, .cell-meta, .nb-row-title, .grid-id")) {
      const r = el.getBoundingClientRect();
      if (r.width && (r.left < box.left - 1 || r.right > box.right + 1)) {
        out.push(el.textContent.trim().slice(0, 40));
      }
    }
  }
  return out;
}"""

# Each named cell's name, as a phone shows it before its value.
NAMES = """(table) => [...table.querySelectorAll("tbody tr:first-child td[data-label]")]
  .map((td) => getComputedStyle(td, "::before").content)"""


def library(world: World) -> None:
    """The project keeps an approved protocol and a template, each with a long title."""
    for who, role in (
        ("editor", "iki/core.protocol_approver"),
        ("admin", "iki/core.protocol_approver"),
        ("admin", MANAGER),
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
    protocols.create(
        world.users["editor"],
        world.project,
        {"title": METHOD},
        {
            "version": "1",
            "effective_from": dt.datetime.now(dt.UTC).date().isoformat(),
            "body": [
                section("Lysis"),
                {
                    "kind": "step",
                    "instruction": "Resuspend the pellet in 40 mL Buffer A",
                    "required": True,
                },
            ],
        },
    )
    choose_template(world)
    made = entities.create(
        world.users["admin"],
        notebook_templates.TYPE,
        world.project,
        {
            "title": TEMPLATE,
            "entry_kind": "experiment",
            "body": [section("Plate layout"), {"kind": "prompt", "prompt_label": "ATP lot"}],
        },
    )
    signed(world, "admin", str(made.entity.pk), "signed", field="review")


def contained(page: Page, table: Locator, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    expect(table).to_be_visible()
    assert table.evaluate(SPILLED) == []


def as_cards(page: Page, table: Locator, *names: str) -> None:
    """At a phone's width: no row runs off the page or its box, each named."""
    fits_a_phone(page)
    assert table.evaluate(SPILLED) == []
    box = table.locator("xpath=ancestor::div[contains(@class, 'list-table-box')]")
    assert box.evaluate("(b) => b.scrollWidth <= b.clientWidth + 1")
    shown = table.evaluate(NAMES)
    assert [name for name in names if not any(name in s for s in shown)] == []


def unmoved(page: Page, engine: str) -> None:
    """Nothing moved once it was shown: Chromium alone reports layout shifts."""
    if engine == "chromium":
        assert page.evaluate(SHIFTS) == 0


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_entry_list_with_long_titles_reads_on_a_laptop_and_a_phone(
    open_as: Any, world: World, color_scheme: str, browser_name: str
) -> None:
    notebook(world)
    entry(world, "HEK293 transfection, pIKI-12", [section("Transfection")])
    entry(world, PURIFICATION, [section("Purification"), text("Eluted in 1 mL fractions.")])
    entry(world, ASSAY, [section("Kinase assay"), text("Km(ATP) 14 µM.")])

    page = open_as("editor", f"/projects/{world.project.slug}/notebook/", color_scheme)
    page.set_viewport_size({"width": 1024, "height": 800})
    table = page.get_by_role("table", name="Entries")
    expect(table.get_by_role("link", name=ASSAY)).to_be_visible()
    unmoved(page, browser_name)
    contained(page, table, 1024)
    contained(page, table, 1440)
    assert_clean(page)

    as_cards(page, table, "Review", "Started by", "Last saved", "Revision")
    expect(table.get_by_role("link", name=ASSAY)).to_be_in_viewport()
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_protocol_and_template_lists_with_long_titles_read_on_a_laptop_and_a_phone(
    open_as: Any, world: World, color_scheme: str, browser_name: str
) -> None:
    notebook(world)
    library(world)
    slug = world.project.slug
    template = NotebookTemplate.objects.get(owner_project=world.project, title=TEMPLATE)

    page = open_as("editor", f"/projects/{slug}/notebook/protocols/", color_scheme)
    page.set_viewport_size({"width": 1024, "height": 800})
    kept = page.locator("table.nb-table").first
    expect(kept.get_by_role("link", name=METHOD)).to_be_visible()
    unmoved(page, browser_name)
    contained(page, kept, 1024)
    assert_clean(page)
    as_cards(page, kept, "Kept by")
    assert_clean(page)

    page.set_viewport_size({"width": 1024, "height": 800})
    kept.get_by_role("link", name=METHOD).click()
    versions = page.get_by_role("table", name=f"Versions of {METHOD}")
    contained(page, versions, 1024)
    assert_clean(page)
    as_cards(page, versions, "Takes effect", "Review", "Status")

    page.goto(f"/projects/{slug}/notebook/templates/")
    page.set_viewport_size({"width": 1024, "height": 800})
    listed = page.get_by_role("table", name="Templates")
    expect(listed.get_by_role("link", name=TEMPLATE)).to_be_visible()
    unmoved(page, browser_name)
    contained(page, listed, 1024)
    assert_clean(page)
    as_cards(page, listed, "Starts", "Kept by")
    assert_clean(page)

    page.goto(f"/projects/{slug}/notebook/templates/{template.hrid}/")
    page.set_viewport_size({"width": 1024, "height": 800})
    editions = page.get_by_role("table", name="Editions")
    contained(page, editions, 1024)
    as_cards(page, editions, "Published", "Status")
    assert_clean(page)

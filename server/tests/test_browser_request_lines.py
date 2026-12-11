# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Each sample a request sent, on a line of its own (ADR 0335), in real browsers: a lot sent
alone and a box of two tubes, each on its line; the core marks the lot received by hand and
then failed, with its reason; and the project that asked finds a boxed tube's request on
the tube's own page, at its position. Each page passes axe, in both themes, and fits a
phone's width."""

import re
from typing import Any, cast

import pytest
from org_world import World
from playwright.sync_api import Page, expect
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
from test_browser_notebook import fits_a_phone

from iki_server.accounts.models import User
from iki_server.entities import requests
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, LineState, RequestLine
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.storage import services as storage

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

ASK = "acme/protein.AssayRequest"


def sent_with_a_box(world: World) -> tuple[Entity, Entity, list[Entity]]:
    """The project's assay request for a lot and a box of two tubes, sent to a core whose
    technician is an Editor there."""
    core = Project.objects.create(team=world.team, name="Protein Core", description="Assays")
    tech = User.objects.create_user("tech@example.com", "Tech")
    world.users["tech"] = tech
    ProjectMembership.objects.create(project=core, user=tech, role=ProjectRole.EDITOR)
    requests.set_intake(
        core, types=[ASK], from_registry=True, sources=[], by=world.users["org_admin"]
    )
    editor = world.users["editor"]
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=editor),
        role="acme/protein.analyst",
        granted_by=world.users["admin"],
    )
    permissions.forget(editor)

    def make(type_name: str, values: dict[str, Any]) -> Entity:
        return cast("Entity", entities.create(editor, type_name, world.project, values).entity)

    lot = make("acme/protein.Sample", {"label": "ABL1 lot 7"})
    tubes = [make("acme/protein.Tube", {"barcode": f"KA-24-117-{n}"}) for n in (1, 2)]
    box = make("acme/protein.Box", {"name": "Shipment 12", "rows": 9, "columns": 9})
    storage.move(
        editor,
        [storage.Wanted(t, box, at) for t, at in zip(tubes, ("A1", "A2"), strict=True)],
        reason="Packed for the protein core",
    )
    made = make(
        ASK,
        {"title": "Purity of the ABL1 lots", "samples": [str(lot.pk)], "tubes": [str(box.pk)]},
    )
    requests.submit(editor, made, core, expected_revision=made.revision)
    return made, lot, tubes


def choose(card: Any, hrid: str) -> None:
    """Checks a sample's box with its row in the middle of the window, as a person would
    press it: a box at the window's edge is scrolled into view by the press itself, and
    the press lands on the row below."""
    box = card.get_by_role("checkbox", name=f"Choose {hrid}")
    box.evaluate("box => box.scrollIntoView({ block: 'center' })")
    box.check()


#: Scrolls the page so the sample's box reaches just into the top of the confirmations held
#: at the window's foot, clear of the notice itself: where a person can still press it.
AT_THE_NOTICES = """(label) => {
  const box = document.querySelector(`input[aria-label="${label}"]`).getBoundingClientRect();
  const notices = document.querySelector(".notices-list").getBoundingClientRect();
  window.scrollBy(0, box.bottom - notices.top - 4);
}"""


def top_of(locator: Any) -> float:
    box = locator.bounding_box()
    assert box is not None
    return cast("float", box["y"])


def samples(page: Page) -> Any:
    region = page.get_by_role("region", name="Samples")
    region.wait_for()
    return region


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_the_core_sets_where_each_sample_is(open_as: Any, world: World, color_scheme: str) -> None:
    made, lot, tubes = sent_with_a_box(world)
    page: Page = open_as("tech", f"/entities/{made.hrid}/", color_scheme)
    card = samples(page)
    expect(card).to_contain_text("3 samples: 3 expected.")
    rows = card.get_by_role("row")
    expect(rows).to_have_count(4)
    expect(rows.nth(1)).to_contain_text(f"{lot.hrid}On its ownExpected")
    expect(rows.nth(2)).to_contain_text(re.compile(r"BOX-\d+, A1Expected"))
    assert_clean(page)

    # The lot came by hand: the core marks it received, then records that its work failed.
    choose(card, lot.hrid)
    card.get_by_role("button", name="Mark received").click()
    expect(rows.nth(1)).to_contain_text("Received")
    choose(card, lot.hrid)
    card.get_by_role("button", name="Mark failed…").click()
    dialog = page.get_by_role("alertdialog", name="Mark 1 sample failed")
    dialog.get_by_role("textbox", name="Why").fill("Aggregated on the column; no main peak")
    assert_clean(page)
    first = card.get_by_role("checkbox", name=f"Choose {lot.hrid}")
    before = top_of(first)
    dialog.get_by_role("button", name="Mark failed").click()
    expect(rows.nth(1)).to_contain_text("FailedAggregated on the column; no main peak")
    expect(card).to_contain_text("3 samples: 2 expected, 1 failed.")
    expect(page.locator(".notices")).to_contain_text("Failed: 1 sample.")
    expect(dialog).to_be_hidden()
    # Nothing that came after the change (its refresh, the tally, the confirmation, the
    # dialog going) moved the table under the person.
    assert abs(top_of(first) - before) <= 1
    line = RequestLine.objects.get(sample=lot)
    assert (line.state, line.line_revision) == (LineState.FAILED, 3)
    # The boxed tubes come with a receipt: they aren't marked received by hand. A tube's box
    # at the window's foot, reaching under the confirmation, is pressed where it is: what the
    # press focuses isn't moved out from under it (the click-stability check sees the press
    # and its release land on it).
    tube = card.get_by_role("checkbox", name=f"Choose {tubes[0].hrid}")
    page.evaluate(AT_THE_NOTICES, f"Choose {tubes[0].hrid}")
    at = tube.bounding_box()
    assert at is not None
    # Pressed where it is, at its middle, as a person would: not scrolled first.
    page.mouse.click(at["x"] + at["width"] / 2, at["y"] + at["height"] / 2)
    expect(tube).to_be_checked()
    assert abs(top_of(tube) - at["y"]) <= 1
    expect(card.get_by_role("button", name="Mark received")).to_have_attribute(
        "aria-disabled", "true"
    )
    # Checked from the top, as the page opens: not with controls under its sticky header.
    page.evaluate("window.scrollTo(0, 0)")
    assert_clean(page)
    fits_a_phone(page)


def test_the_project_that_asked_follows_a_boxed_tube_from_its_page(
    open_as: Any, world: World
) -> None:
    made, _, tubes = sent_with_a_box(world)
    page: Page = open_as("editor", f"/entities/{made.hrid}/")
    card = samples(page)
    # Its own to follow, not to set.
    expect(card.get_by_role("checkbox")).to_have_count(0)
    assert_clean(page)

    page.goto(f"/entities/{tubes[1].hrid}/")
    sent = page.get_by_role("region", name="Sent to services")
    expect(sent).to_contain_text(f"{made.hrid} · Purity of the ABL1 lots")
    expect(sent).to_contain_text("To Protein Core, at A2: Expected")
    sent.get_by_role("link", name=re.compile(made.hrid)).click()
    page.wait_for_url(re.compile(rf"/entities/{made.hrid}/$"))
    assert_clean(page)
    fits_a_phone(page)

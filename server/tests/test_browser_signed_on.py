# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A signed state's evidence (ADR 0333), in real browsers: QA releases a lot on its
retained samples. The signing dialog names each at its revision and opens it in a new tab;
the signature, once given, names each it was given on. The page passes axe in both themes
and fits a phone's width."""

import re
from typing import Any

import pytest
from org_world import World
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
from test_signatures import LOT, SAMPLE, ready, signed
from test_states import ANALYST, QA, REVIEWER

from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"


def approved(world: World) -> tuple[Entity, Entity]:
    """A lot approved for release, signed for as its type says, and its retained sample."""
    ready(world)
    # Granted here, not through the API: its test client can't run beside Playwright's loop.
    for who, role in (("editor", ANALYST), ("admin", REVIEWER), ("viewer", QA)):
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users[who]),
            role=role,
            granted_by=world.users["org_admin"],
        )
        permissions.forget(world.users[who])
    editor = world.users["editor"]
    lot = Entity.objects.get(
        pk=entities.create(editor, LOT, world.project, {"label": "LOT A"}).entity.pk
    )
    signed(world, "editor", str(lot.pk), "in_review")
    signed(world, "admin", str(lot.pk), "approved")
    signed(world, "viewer", str(lot.pk), "approved")
    sample = Entity.objects.get(
        pk=entities.create(
            editor, SAMPLE, world.project, {"label": "LOT A retained 1", "lot": str(lot.pk)}
        ).entity.pk
    )
    return lot, sample


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_qa_opens_what_a_lot_is_released_on_from_its_signing(
    open_as: Any, world: World, color_scheme: str
) -> None:
    lot, sample = approved(world)
    page = open_as("viewer", f"/entities/{lot.hrid}/", color_scheme)
    heading = page.get_by_role("heading", name="Signatures", exact=True)
    heading.wait_for()
    section = page.locator("section", has=heading)
    section.get_by_text("on this revision and on the records below, as they are now.").wait_for()
    section.get_by_role("button", name="Sign: Responsibility").click()
    dialog = page.get_by_role("alertdialog", name=f"Sign {lot.hrid}: Responsibility")
    dialog.get_by_text(
        "for setting its status to Released, on these records as they are now:"
    ).wait_for()
    dialog.get_by_text("Retained samples", exact=True).wait_for()
    dialog.get_by_text("Sample, revision 1", exact=True).wait_for()
    assert_clean(page)
    link = dialog.get_by_role("link", name=f"{sample.hrid} (opens in a new tab)")
    assert link.get_attribute("target") == "_blank"
    with page.context.expect_page() as opened:
        link.click()
    shown = opened.value
    shown.wait_for_url(re.compile(rf"/entities/{sample.hrid}/$"))
    shown.get_by_role("heading", name=sample.hrid).first.wait_for()
    shown.close()
    # Back on the signing page, still open, they cancel: signing in again isn't shown here.
    dialog.get_by_role("button", name="Cancel").click()
    dialog.wait_for(state="detached")

    signed(world, "viewer", str(lot.pk), "released", reason="Batch record complete")
    page.reload()
    given = page.get_by_role("list", name="Signatures given")
    on = given.get_by_text("On its retained samples:")
    on.wait_for()
    assert (on.text_content() or "").strip() == f"On its retained samples: {sample.hrid} revision 1"
    # It opens the sample at the revision QA signed on.
    assert on.get_by_role("link", name=f"{sample.hrid} revision 1").get_attribute("href") == (
        f"/entities/{sample.hrid}/revisions/1/"
    )
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)

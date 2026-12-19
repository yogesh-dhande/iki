# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""How each signature was authenticated (ADR 0124), in real browsers: a QA reviewer reads it
in one line on the record and in its audit trail, and in full on the signature's own page.
The pages pass axe in both themes and fit a phone's width."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import expect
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
from test_signatures import LOT, provider, ready, signed
from test_states import ANALYST, QA

from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
SUMMARY = "Signed with a second factor, verified by the identity provider (acr: mfa)."


def signed_with_acr(world: World) -> Entity:
    """A lot the editor signed for review, through a provider whose `acr` Iki requires."""
    found = provider()
    found.signing_assurance = "oidc_acr"
    found.signing_contexts = ["mfa"]
    found.save(update_fields=["signing_assurance", "signing_contexts"])
    ready(world, found)
    # Granted here, not through the API: its test client can't run beside Playwright's loop.
    for who, role in (("editor", ANALYST), ("viewer", QA)):
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users[who]),
            role=role,
            granted_by=world.users["org_admin"],
        )
        permissions.forget(world.users[who])
    lot = Entity.objects.get(
        pk=entities.create(world.users["editor"], LOT, world.project, {"label": "LOT A"}).entity.pk
    )
    signed(world, "editor", str(lot.pk), "in_review", evidence={"context": "mfa", "methods": ()})
    return lot


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_qa_reads_how_a_signature_was_authenticated_on_its_own_page(
    open_as: Any, world: World, color_scheme: str
) -> None:
    lot = signed_with_acr(world)
    page = open_as("viewer", f"/entities/{lot.hrid}/", color_scheme)
    given = page.get_by_role("list", name="Signatures given")
    given.get_by_text(SUMMARY, exact=True).wait_for()
    given.get_by_role("link", name=re.compile(r"^Authored by Editor on ")).click()
    page.wait_for_url(re.compile(rf"/entities/{lot.hrid}/signatures/[0-9a-f-]+/$"))
    page.get_by_role("heading", level=1, name=f"Authorship signature on {lot.hrid}").wait_for()
    how = page.get_by_role("region", name="How it was authenticated")
    how.get_by_text(SUMMARY, exact=True).wait_for()
    facts = how.locator("dl")
    assert facts.locator("dt").all_text_contents() == [
        "Check Iki made",
        "Signed in again",
        "Identity provider",
        "Account at the provider",
        "Authentication context (acr)",
        "Authentication methods (amr)",
    ]
    assert facts.locator("dd").all_text_contents()[0] == (
        "Second factor required (OpenID Connect acr)"
    )
    assert facts.locator("dd").all_text_contents()[3:] == ["uid-editor", "mfa", "None reported"]
    assert_clean(page)
    # Checked again, from the database, now.
    check = page.get_by_role("region", name="Check it")
    check.get_by_role("button", name="Check this signature").click()
    check.get_by_text("Its key, what it signed and the record’s history all check out.").wait_for()
    # The record as it is now, checked apart from the revision the signature is on.
    expect(check.get_by_role("status").filter(has_text="current values")).to_contain_text(
        "This record’s current values match revision "
    )
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)
    page.set_viewport_size({"width": 1440, "height": 900})

    # The audit trail says it in one line too, beside the signature it set the state with.
    page.goto(f"/entities/{lot.hrid}/audit/")
    trail = page.get_by_role("list", name="Signatures of revision 2")
    trail.get_by_text(SUMMARY, exact=True).wait_for()
    assert_clean(page)

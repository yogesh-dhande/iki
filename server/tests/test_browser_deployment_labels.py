# ruff: noqa: F811 - imported fixtures are also parameters below.
"""The longest name another deployment can have (ADR 0380) reads whole on every page that says
where work came from, and widens none of them, on a phone or a desktop. A record's own pages
are checked with the import journey in test_browser.py."""

import uuid
from typing import Any

import pytest
from org_world import LONGEST_HOST, World
from playwright.sync_api import Locator, Page, expect
from test_browser import (  # noqa: F401 - fixtures
    NO_SIDEWAYS_SCROLL,
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)
from test_bundle_imports import ran

from iki_server.accounts.models import User
from iki_server.bundles.models import Move
from iki_server.entities import services
from iki_server.org.models import ProjectMembership, ProjectRole

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

LABEL = f"Institute of Structural Biology and Molecular Medicine ({LONGEST_HOST})"
#: Whether an element's text is all on the screen: not cut by a box it's in, and not beside it.
SHOWN_WHOLE = """(found) => {
  const range = document.createRange();
  range.selectNodeContents(found);
  const boxes = [...range.getClientRects()].filter((r) => r.width > 0);
  for (let at = found; at; at = at.parentElement) {
    const style = getComputedStyle(at);
    if (style.textOverflow === "ellipsis" && at.scrollWidth > at.clientWidth) return false;
    if (style.overflowX === "visible") continue;
    const box = at.getBoundingClientRect();
    if (boxes.some((r) => r.left < box.left - 1 || r.right > box.right + 1)) return false;
  }
  return boxes.length > 0 && boxes.every((r) => r.left >= -1 && r.right <= innerWidth + 1);
}"""


def reads_whole(page: Page, *places: Locator) -> None:
    """Each place says the whole label, with all of it on the screen, at each width."""
    for width, height in ((390, 844), (1440, 900)):
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate(NO_SIDEWAYS_SCROLL), (page.url, width)
        for place in places:
            expect(place).to_contain_text(LABEL)
            assert place.evaluate(SHOWN_WHOLE), (page.url, width, place)
        assert_clean(page)


def test_a_move_names_the_deployment_its_from(world: World, open_as: Any) -> None:
    move = Move.objects.create(
        id=uuid.uuid4(),
        source={
            "deployment": "production",
            "deployment_id": str(uuid.uuid4()),
            "label": LABEL,
            "url": f"https://{LONGEST_HOST}",
            "iki": "0.1.0",
            "key": "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4",
            "started_by": {"name": "Priya Sharma", "email": "priya@example.org"},
            "created_at": "2026-12-01T09:00:00+00:00",
            "reason": "The lab moves to the institute's Iki",
        },
        source_deployment=str(uuid.uuid4()),
        trusted_as="production",
        manifest=b"{}",
        signature=b"-",
        team=world.team,
        requested_by=world.users["org_admin"],
        via="web",
    )
    page: Page = open_as("org_admin", "/admin/moves/")
    link = page.get_by_role("link", name=f"From {LABEL}")
    link.wait_for()
    reads_whole(page, link)
    page.goto(f"/admin/moves/{move.pk}/")
    title = page.get_by_role("heading", level=1)
    expect(title).to_contain_text("Move from")
    about = page.get_by_role("region", name="Where it's from").locator("dd").first
    reads_whole(page, title, about)


def test_a_run_names_the_deployment_it_ran_on(world: World, open_as: Any) -> None:
    admin = world.users["admin"]
    read, made = (
        services.create(admin, "acme/protein.Protein", world.project, {"sequence": sequence}).entity
        for sequence in ("MKREADIN", "MKMADEBY")
    )
    run = ran(world, made, read)
    run.imported = {
        "from": LABEL,
        "hrid": "RUN-000007",
        "import": str(uuid.uuid4()),
        "linked": {},
        "approval": None,
        "inputs": [{"name": "protein", "position": 1, "entity": str(uuid.uuid4()), "revision": 2}],
        "workers": {"1": "bench-workstation"},
    }
    run.save(update_fields=["imported"])
    page: Page = open_as("admin", f"/runs/{run.hrid}/")
    where = page.get_by_role("definition").filter(has_text="where it’s RUN-000007")
    where.wait_for()
    elsewhere = page.get_by_role("definition").filter(has_text="An entity on")
    reads_whole(page, where, elsewhere)
    worker = page.get_by_text(f"bench-workstation on {LABEL}")
    reads_whole(page, worker.first)


def test_someone_known_only_from_an_import_names_where_theyre_from(
    world: World, open_as: Any
) -> None:
    mira = User.objects.create_user(
        "mira@home.example.net", "Mira Okafor", is_active=False, imported_from=LABEL
    )
    ProjectMembership.objects.create(project=world.project, user=mira, role=ProjectRole.VIEWER)

    page: Page = open_as("admin", f"/projects/{world.project.slug}/members/")
    member = page.get_by_role("listitem").filter(has_text="Mira Okafor")
    member.wait_for()
    reads_whole(page, member.get_by_text("imported from"))
    adding = page.locator("section", has=page.get_by_role("heading", name="Add a person"))
    adding.get_by_label("Email address").fill(mira.email)
    adding.get_by_role("button", name="Add person").click()
    refused = adding.get_by_text("They’re only known here from records")
    refused.wait_for()
    reads_whole(page, refused)
    page.context.close()

    page = open_as("org_admin", f"/teams/{world.team.slug}/")
    adding = page.get_by_role("region", name="Add a member")
    adding.get_by_role("textbox", name="Email address").fill(mira.email)
    adding.get_by_role("button", name="Add member").click()
    refused = page.get_by_text("Mira Okafor is only known here from records")
    refused.wait_for()
    reads_whole(page, refused)

    page.goto(f"/admin/people/{mira.pk}/")
    reads_whole(page, page.get_by_text("made records on"))

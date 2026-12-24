# ruff: noqa: F811 - imported fixtures are also parameters below.
"""Moves (ADR 0380), as an Org Admin sees them in the web app: a move out names itself in
the read-only banner and Admin → Moves, and a move here says what its plans say to check
before it's applied."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from django.db import connections
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    IMPORT_SHOTS,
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
from test_moves import move_with_warning

from iki_server.bundles import moves
from iki_server.org.models import OrgRole, OrgRoleAssignment

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]


def test_a_move_out_names_itself_in_the_banner_and_admin_moves(world: World, open_as: Any) -> None:
    OrgRoleAssignment.objects.create(user=world.users["admin"], role=OrgRole.ORG_ADMIN)
    move = moves.start(world.users["admin"], reason="Joining the Ramirez lab at the institute")

    page = open_as("admin", "/", "light")
    banner = page.get_by_role("status").filter(has_text="Read-only mode")
    expect(banner).to_contain_text(f"move {move.pk}")
    expect(banner).to_contain_text("Joining the Ramirez lab at the institute")

    page.goto("/admin/moves/")
    moving_out = page.get_by_role("region", name="Moving out")
    expect(moving_out).to_contain_text("Writing its bundles")
    expect(moving_out).to_contain_text("Joining the Ramirez lab at the institute")
    expect(page.get_by_role("region", name="Moving here")).to_contain_text(
        "No other deployment's work has moved here"
    )


def on_each_screen(page: Page, name: str, browser_name: str) -> None:
    """Clean, and no wider than the screen, on a phone and then on a desktop; shot for review
    when a run asks (IKI_IMPORT_SCREENSHOTS), except in WebKit."""
    for width, height in ((390, 844), (1440, 900)):
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate(NO_SIDEWAYS_SCROLL), (name, width)
        assert_clean(page)
        # WebKit's full-page shot adds an inline style the CSP refuses, as in test_browser.py.
        if IMPORT_SHOTS and browser_name != "webkit":
            Path(IMPORT_SHOTS).mkdir(parents=True, exist_ok=True)
            shot = Path(IMPORT_SHOTS) / f"{name}-{width}-{browser_name}.png"
            page.screenshot(path=str(shot), full_page=True)


def test_a_move_here_says_what_its_plans_say_to_check_first(
    world: World, open_as: Any, browser_name: str, tmp_path: Path, settings: Any, s3: Any
) -> None:
    OrgRoleAssignment.objects.create(user=world.users["admin"], role=OrgRole.ORG_ADMIN)

    # Django's test client must run outside Playwright's event loop.
    def receive() -> dict[str, Any]:
        try:
            return move_with_warning(world, tmp_path, settings)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as thread:
        move = thread.submit(receive).result()

    row = next(p for p in move["projects"] if p["source_project"] == str(world.project.pk))
    [warning] = row["bundle_import"]["plan"]["warnings"]

    page = open_as("admin", f"/admin/moves/{move['id']}/")
    note = page.get_by_role("note", name="Worth checking first")
    expect(note).to_contain_text("These don't keep the move from being applied:")
    expect(note.get_by_role("listitem")).to_have_text([f"Kinase Atlas: {warning}"])
    review = (
        page.get_by_role("row")
        .filter(has_text="Kinase Atlas")
        .get_by_role("link", name="Review its plan")
    )
    expect(review).to_be_visible()
    on_each_screen(page, "move-to-check", browser_name)

    # Its import's page says the same, beside the plan, and it can still be imported.
    review.click()
    note = page.get_by_role("note", name="Worth checking first")
    expect(note).to_contain_text("These don’t keep it from being imported:")
    expect(note.get_by_role("listitem")).to_have_text([warning])
    expect(page.get_by_text("Nothing in it conflicts with what’s here")).to_be_visible()
    on_each_screen(page, "import-to-check", browser_name)

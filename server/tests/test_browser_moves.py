# ruff: noqa: F811 - imported fixtures are also parameters below.
"""A move out of this deployment (ADR 0380), as its Org Admin sees it in the web app: the
read-only banner names the move, and Admin → Moves lists it."""

from typing import Any

import pytest
from org_world import World
from playwright.sync_api import expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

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

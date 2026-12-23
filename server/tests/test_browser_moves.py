# ruff: noqa: F811 - imported fixtures are also parameters below.
"""Moves (ADR 0380), as an Org Admin sees them in the web app: a move out names itself in
the read-only banner and Admin → Moves, and a move here says what its plans say to check
before it's applied."""

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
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

from iki_server.bundles import moves
from iki_server.bundles.models import BundleImport, ImportState, Move, MoveProject
from iki_server.files.models import Upload, UploadKind, UploadState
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


#: What a plan says of a bundle made before deployments had IDs (bundles/imports.py).
OLD_BUNDLE = (
    "It was made before deployments had IDs, so Iki tells where it's from by its name alone, "
    "personal, which other deployments may have too (every personal install is personal). "
    "Earlier imports from any deployment of that name count as from the same one. Export it "
    "again with this release to tell them apart."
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
    world: World, open_as: Any, browser_name: str
) -> None:
    # An Org Admin who administers the project, so its import's page opens too.
    admin = world.users["admin"]
    OrgRoleAssignment.objects.create(user=admin, role=OrgRole.ORG_ADMIN)
    there = str(uuid.uuid4())
    move = Move.objects.create(
        id=uuid.uuid4(),
        source={
            "deployment": "personal",
            "deployment_id": there,
            "label": "Alex Rivera's personal Iki (localhost:8000)",
            "url": "http://localhost:8000",
            "iki": "0.1.0",
            "started_by": {"name": "Alex Rivera", "email": "alex@example.org"},
            "created_at": "2026-12-11T17:00:00+00:00",
            "reason": "Joining the Ramirez lab at the institute",
        },
        source_deployment=there,
        trusted_as="personal",
        manifest=b"{}",
        signature=b"-",
        team=world.team,
        requested_by=admin,
        via="web",
    )
    upload = Upload.objects.create(
        project=world.project,
        created_by=admin,
        name="kinase-atlas.iki-bundle.tar.gz",
        media_type="application/gzip",
        sha256="c" * 64,
        size=48_213,
        part_size=48_213,
        expires_at=timezone.now() + timedelta(days=1),
        kind=UploadKind.BUNDLE,
        state=UploadState.READY,
    )
    counts = dict.fromkeys(
        ("entities", "new", "update", "skip", "conflict", "renumbered", "revisions"), 0
    ) | {"people": 0, "placeholders": 0, "mapped": 0, "suggested": 0, "files": 0}
    made = BundleImport.objects.create(
        project=world.project,
        requested_by=admin,
        via="web",
        upload=upload,
        state=ImportState.PLANNED,
        sha256=upload.sha256,
        size=upload.size,
        planned_at=timezone.now(),
        plan={
            "counts": counts,
            "types": [],
            "files": {"files": 0, "here": 0, "carried": 0, "registered": 0},
            "outside": {"count": 0, "here": 0, "first": []},
            "signing_keys": [],
            "warnings": [OLD_BUNDLE],
            "problems": [],
            "applicable": True,
        },
    )
    MoveProject.objects.create(
        move=move,
        source_project=uuid.uuid4(),
        name="Kinase Atlas",
        slug="kinase-atlas",
        position=0,
        group=0,
        sha256=upload.sha256,
        size=upload.size,
        project=world.project,
        bundle_import=made,
    )

    page = open_as("admin", f"/admin/moves/{move.pk}/")
    note = page.get_by_role("note", name="Worth checking first")
    expect(note).to_contain_text("These don't keep the move from being applied:")
    expect(note.get_by_role("listitem")).to_have_text([f"Kinase Atlas: {OLD_BUNDLE}"])
    expect(page.get_by_role("link", name="Review its plan")).to_be_visible()
    on_each_screen(page, "move-to-check", browser_name)

    # Its import's page says the same, beside the plan, and it can still be imported.
    page.get_by_role("link", name="Review its plan").click()
    note = page.get_by_role("note", name="Worth checking first")
    expect(note).to_contain_text("These don’t keep it from being imported:")
    expect(note.get_by_role("listitem")).to_have_text([OLD_BUNDLE])
    expect(page.get_by_text("Nothing in it conflicts with what’s here")).to_be_visible()
    on_each_screen(page, "import-to-check", browser_name)

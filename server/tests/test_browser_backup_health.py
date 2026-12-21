# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Backup Health checks the local recovery point and independent file and restore signals."""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import Mock

import pytest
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

from iki_server.audit.models import AuditEvent
from iki_server.core import backup_health
from iki_server.core.models import BackupAlert

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: The source deployment's local recovery and file replication settings.
CONFIG = {
    "provider": "aws",
    "database": "iki-production",
    "region": "eu-west-1",
    "replicaRegion": "eu-central-1",
    "destination": "iki-production-files-dr",
    "rule": "everything-to-eu-central-1",
    "bucket": "iki-production-files",
    "recoveryWindowDays": 0,
    "recoveryCopy": None,
    "targets": {"databaseMinutes": 5, "fileReplicationMinutes": 15, "restoreDrillDays": 90},
}
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
BEHIND = "The latest database recovery point is over 5 minutes old."


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, configured as a production deployment on AWS."""
    with (
        django_db_blocker.unblock(),
        serving(
            tmp_path_factory, _s3_endpoint, _s3_bucket, IKI_BACKUP_HEALTH=json.dumps(CONFIG)
        ) as running,
    ):
        yield running


@pytest.fixture
def observed(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale database recovery point and a recent verified restore drill."""
    from django.utils import timezone

    settings.IKI_BACKUP_HEALTH = CONFIG
    now = timezone.now()
    reading = (
        ("enabled", now - timedelta(minutes=34)),
        0,
        40,
    )
    monkeypatch.setattr(backup_health, "_aws", Mock(return_value=reading))
    backup_health.collect()
    AuditEvent.objects.create(
        action="recovery.drill_passed",
        data={"verified_at": (now - timedelta(days=34)).isoformat()},
    )
    BackupAlert.objects.create(
        code="database_lag",
        severity="critical",
        raised_at=now - timedelta(hours=3),
        told_at=now - timedelta(hours=3),
    )


def cells(page: Page, name: str) -> list[str]:
    row = page.get_by_role("table", name="Checks").get_by_role("row", name=name)
    return [text.strip() for text in row.locator("th:visible, td:visible").all_inner_texts()]


def boxes(page: Page) -> list[list[float]]:
    """Where the summary, the table and each row are drawn."""
    drawn: list[list[float]] = page.evaluate(
        """() => [...document.querySelectorAll('main .alert, main table, main tbody tr')]
            .map((e) => e.getBoundingClientRect())
            .map((r) => [r.x, r.y, r.width, r.height])"""
    )
    return drawn


@pytest.mark.usefixtures("observed")
@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_org_admin_sees_the_database_recovery_point_behind_its_target(
    open_as: Any, browser_name: str, color_scheme: str
) -> None:
    page = open_as("org_admin", "/admin/backup-health/", color_scheme)
    expect(page.get_by_role("heading", level=1)).to_have_text("Backup health")
    link = page.get_by_role("navigation", name="Admin").get_by_role("link", name="Backup health")
    expect(link).to_have_attribute("aria-current", "page")
    summary = page.get_by_role("status", name="Summary")
    expect(summary).to_contain_text("Backups need attention now")
    expect(summary).to_contain_text("1 failing.")
    expect(summary).to_contain_text("Iki read AWS")

    database = cells(page, "Database recovery point")
    assert database[0].startswith("Database recovery point"), database
    assert BEHIND in database[0] and "First seen 3 hours ago" in database[0], database
    assert database[1:2] == ["Failing"], database
    assert database[2].startswith("34 minutes behind"), database
    assert database[3] == "Within 5 minutes", database
    assert cells(page, "Failed backups")[1:4] == ["Good", "0 failed", "None"]
    assert cells(page, "File replication lag")[1:4] == [
        "Good",
        "40 seconds behind",
        "Within 15 minutes",
    ]
    drill = cells(page, "Last verified restore drill")
    assert drill[1] == "Good" and drill[2].startswith("34 days ago") and drill[3] == "Every 90 days"
    badge = page.get_by_role("table", name="Checks").locator("td .badge", has_text="Failing")
    expect(badge).to_have_class("badge badge-bad")
    assert_clean(page)

    # A phone's width, without scrolling sideways; its menu button a 24 pixel target.
    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done(true)))")
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    # Two columns: the state under the check's name, the target under its reading.
    narrow = cells(page, "Database recovery point")
    assert len(narrow) == 2 and "Failing" in narrow[0], narrow
    assert "Target: Within 5 minutes" in narrow[1], narrow
    table = page.get_by_role("table", name="Checks").bounding_box()
    assert table is not None and table["x"] + table["width"] <= 390, table
    menu = page.get_by_role("button", name="Menu", exact=True).bounding_box()
    assert menu is not None and menu["width"] >= 24 and menu["height"] >= 24, menu
    assert_clean(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    sidebar = link.bounding_box()
    assert sidebar is not None and sidebar["height"] >= 24, sidebar

    # Reading the report again, as the page does each minute, moves nothing.
    before = boxes(page)
    with page.expect_response("**/api/v1/backup-health"):
        page.clock.install()
        page.reload()
    expect(summary).to_contain_text("Backups need attention now")
    settled = boxes(page)
    with page.expect_response("**/api/v1/backup-health"):
        page.clock.run_for(61_000)
    assert boxes(page) == settled
    assert [b[2:] for b in settled] == [b[2:] for b in before]
    if browser_name == "chromium":
        shifts = page.evaluate(
            """() => performance.getEntriesByType('layout-shift')
                .filter((e) => !e.hadRecentInput).reduce((sum, e) => sum + e.value, 0)"""
        )
        assert shifts == 0, shifts


@pytest.mark.usefixtures("observed")
def test_nobody_else_sees_backup_health(open_as: Any, world: World) -> None:
    for principal in ("viewer", "compute_admin", "auditor"):
        page = open_as(principal, "/admin/backup-health/")
        expect(page.get_by_role("heading", level=1).filter(has_text="Not allowed")).to_be_visible()
        expect(page.get_by_role("link", name="Backup health", exact=True)).to_have_count(0)
        expect(page.get_by_text("Database copy in the other region")).to_have_count(0)
        status = page.evaluate("() => fetch('/api/v1/backup-health').then((r) => r.status)")
        assert status == 403, principal
        page.context.close()

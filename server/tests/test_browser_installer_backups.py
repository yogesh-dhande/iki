# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Admin → Backup health for a server installed with the single-machine installer (ADR 0360):
a kinase-screening lab backs Iki up to its NAS every hour, and its latest weekly restore
test failed while restoring the files. An Org Admin sees that check failing, since when,
beside the recovery point, its files and keys and where backups go, and a Backups card with
the schedule, what's kept and the recovery kit. In both themes it passes axe, fits a
phone's width without scrolling sideways, and doesn't move when it reads again.
"""

import json
import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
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

from iki_server.audit.models import AuditEvent, Via
from iki_server.core import installer_backups, recovery
from iki_server.core.models import BackupAlert

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

KEYS = {
    "iki-secret-key": "sha256:" + "1" * 64,
    "iki-encryption-keys": "sha256:" + "2" * 64,
    "iki-bundle-key": "sha256:" + "3" * 64,
}
NAS = "nfs://nas.kinase-lab.example.org/backups/iki-production-server"
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
#: Where screenshots go, when a run asks for them.
SHOTS = os.environ.get("IKI_BACKUP_HEALTH_SCREENSHOTS")
FAILED = (
    "The latest restore test failed while restoring the files: Restic couldn't read pack "
    "5f2c from the NAS."
)


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, as the installer configures it."""
    with (
        django_db_blocker.unblock(),
        serving(
            tmp_path_factory,
            _s3_endpoint,
            _s3_bucket,
            IKI_BACKUP_HEALTH=json.dumps({"provider": "installer"}),
            IKI_RECOVERY_KEY_VERSIONS=json.dumps(KEYS),
        ) as running,
    ):
        yield running


@pytest.fixture
def reported() -> None:
    """The installer's latest run four minutes ago, and its restore test two hours ago,
    which failed; the failure was told to Org Admins then."""
    from django.utils import timezone

    now = timezone.now()
    # Half a minute's margin, so the page still reads "4 minutes" however long it takes.
    taken = now - timedelta(minutes=4, seconds=31)
    report = {
        "schema_version": 1,
        "result": "ok",
        "at": now.isoformat(),
        "operator": "iki-installer",
        "point": {
            "id": taken.strftime("%Y%m%dT%H%M%SZ") + "-k7q2",
            "taken_at": taken.isoformat(),
            "restorable_at": (taken + timedelta(seconds=1)).isoformat(),
            "marker": "0193a2b4-7c1d-7e2f-9a3b-4c5d6e7f8091",
            "database": {"bytes": 184_320_000},
            "files": {
                "versions": 412,
                "new_versions": 3,
                "bytes": 1_240_000_000,
                "new_bytes": 18_400_000,
            },
            "keys": {"names": sorted(KEYS), "versions": KEYS},
        },
        "configuration": {
            "target": {"kind": "share", "location": NAS, "on_this_machine": False},
            "every_minutes": 60,
            "retention": {"hourly": 48, "daily": 35, "weekly": 26, "monthly": 24},
            "restore_test": {"every_days": 7},
            "kit_issued_at": "2026-12-01T17:05:00+00:00",
        },
        "repository": {"points": 61, "oldest_point_at": "2026-12-01T17:06:00+00:00"},
    }
    installer_backups.record_backup(installer_backups.BackupReport.model_validate(report))
    tested = now - timedelta(hours=2)
    AuditEvent.objects.create(
        action=recovery.DRILL_FAILED,
        actor_label="iki-installer",
        via=Via.CLI,
        data={
            "point": {"id": "20261206T120000Z-p3m1"},
            "duration_seconds": 95,
            "stage": "files",
            "message": "Restic couldn't read pack 5f2c from the NAS.",
            "operator": "iki-installer",
        },
        occurred_at=tested,
    )
    BackupAlert.objects.create(
        code="restore_test_failed", severity="critical", raised_at=tested, told_at=tested
    )


def shot(page: Page, name: str) -> None:
    # Not in WebKit: Playwright adds an inline style there to take one, which the page's CSP
    # refuses and the test would count against the page.
    if SHOTS and not name.startswith("backup-health-webkit"):
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        # The navigation drawer slides away when the window narrows.
        page.wait_for_timeout(600)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), caret="initial")


def cells(page: Page, name: str) -> list[str]:
    row = page.get_by_role("table", name="Checks").get_by_role("row", name=name)
    return [text.strip() for text in row.locator("th:visible, td:visible").all_inner_texts()]


def boxes(page: Page) -> list[list[float]]:
    drawn: list[list[float]] = page.evaluate(
        """() => [...document.querySelectorAll('main .alert, main table, main tbody tr, main dl')]
            .map((e) => e.getBoundingClientRect())
            .map((r) => [r.x, r.y, r.width, r.height])"""
    )
    return drawn


@pytest.mark.usefixtures("reported")
@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_org_admin_sees_the_installers_backups_and_a_failed_restore_test(
    open_as: Any, browser_name: str, color_scheme: str
) -> None:
    page = open_as("org_admin", "/admin/backup-health/", color_scheme)
    expect(page.get_by_role("heading", level=1)).to_have_text("Backup health")
    summary = page.get_by_role("status", name="Summary")
    expect(summary).to_contain_text("Backups need attention now")
    expect(summary).to_contain_text("1 failing.")
    expect(page.get_by_role("region", name="Checks")).to_contain_text(
        f"Backed up by the single-machine installer to {NAS}"
    )

    database = cells(page, "Database recovery point")
    assert database[1] == "Good" and database[2].startswith("4 minutes behind"), database
    assert database[3] == "Within 90 minutes", database
    files = cells(page, "Files in the latest recovery point")
    assert "412 file versions (1.2 GiB), 3 new." in files[0], files
    assert files[1:2] == ["Good"] and files[2].startswith("412 versions"), files
    assert files[3] == "No target", files
    assert cells(page, "Keys to read it back")[1:4] == ["Good", "In the latest point", "No target"]
    assert cells(page, "Copy off this machine")[1:4] == ["Good", "Off this machine", "No target"]
    drill = cells(page, "Last verified restore drill")
    assert FAILED in drill[0] and "First seen 2 hours ago" in drill[0], drill
    assert drill[1] == "Failing" and drill[2].startswith("2 hours ago"), drill
    assert "Failed" in drill[2], drill
    assert drill[3] == "Every 8 days", drill

    card = page.get_by_role("region", name="Backups")
    terms = card.get_by_role("term").all_inner_texts()
    assert terms == ["Where", "Schedule", "Keeps", "Latest point", "Restore test", "Recovery kit"]
    expect(card).to_contain_text(f"{NAS}, off this machine")
    expect(card).to_contain_text("A recovery point every hour")
    expect(card).to_contain_text("48 hourly, 35 daily, 26 weekly and 24 monthly points: 61 now")
    expect(card).to_contain_text("412 file versions (1.2 GiB)")
    expect(card).to_contain_text("failed while restoring the files")
    expect(card).to_contain_text("Keep it off this machine")
    assert_clean(page)
    shot(page, f"backup-health-{browser_name}-{color_scheme}")

    # A phone's width, without scrolling sideways, the NAS's long location wrapping.
    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done(true)))")
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    drawn = card.bounding_box()
    assert drawn is not None and drawn["x"] + drawn["width"] <= 390, drawn
    narrow = cells(page, "Last verified restore drill")
    assert len(narrow) == 2 and "Failing" in narrow[0], narrow
    shot(page, f"backup-health-{browser_name}-{color_scheme}-390")
    menu = page.get_by_role("button", name="Menu", exact=True).bounding_box()
    assert menu is not None and menu["width"] >= 24 and menu["height"] >= 24, menu
    assert_clean(page)
    page.set_viewport_size({"width": 1440, "height": 900})

    # Reading the report again, as the page does each minute, moves nothing.
    before = boxes(page)
    with page.expect_response("**/api/v1/backup-health"):
        page.clock.install()
        page.reload()
    expect(card).to_contain_text("A recovery point every hour")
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

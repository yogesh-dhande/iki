# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Admin → Backup health in real browsers with AWS's read replica on (ADR 0368): the
replica is the database's copy in the other region, measured against 5 minutes, and the
replicated backups beside it, which recovery falls back to, a check of their own against
30 that warns. In both themes it passes axe and fits a phone's width.
"""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from playwright.sync_api import expect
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
from test_browser_backup_health import CONFIG as WITHOUT_REPLICA
from test_browser_backup_health import NO_SIDEWAYS_SCROLL, cells

from iki_server.audit.models import AuditEvent
from iki_server.core import backup_health

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: As deploy/aws/production's helm_values gives it with database_replica on.
CONFIG = {**WITHOUT_REPLICA, "replicaInstance": "iki-production-dr"}


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, configured as a production deployment on AWS with its
    read replica."""
    with (
        django_db_blocker.unblock(),
        serving(
            tmp_path_factory, _s3_endpoint, _s3_bucket, IKI_BACKUP_HEALTH=json.dumps(CONFIG)
        ) as running,
    ):
        yield running


@pytest.fixture
def with_read_replica(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """With AWS's read replica on (ADR 0368): the replica 2 minutes behind its 5-minute
    target, and the replicated backups beside it 33 minutes behind their 30: readings in
    whole minutes, so a slower engine reading them a few seconds later sees the same."""
    from django.utils import timezone

    settings.IKI_BACKUP_HEALTH = CONFIG
    now = timezone.now()
    reading = (
        ("enabled", now - timedelta(minutes=2)),
        0,
        40,
        ("measured", now - timedelta(minutes=2)),
        ("measured", now - timedelta(minutes=33)),
    )
    monkeypatch.setattr(backup_health, "_aws", Mock(return_value=reading))
    backup_health.collect()
    AuditEvent.objects.create(
        action="recovery.drill_passed",
        data={"verified_at": (now - timedelta(days=34)).isoformat()},
    )


@pytest.mark.usefixtures("with_read_replica")
@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_org_admin_sees_the_read_replica_and_the_backups_it_falls_back_to(
    open_as: Any, color_scheme: str
) -> None:
    page = open_as("org_admin", "/admin/backup-health/", color_scheme)
    summary = page.get_by_role("status", name="Summary")
    expect(summary).to_contain_text("1 warning")
    replica = cells(page, "Database copy in the other region")
    assert replica[1] == "Good" and replica[2].startswith("2 minutes behind"), replica
    assert replica[3] == "Within 5 minutes", replica
    backups = cells(page, "Database backups in the other region")
    assert "over 30 minutes behind" in backups[0], backups
    assert backups[1] == "Warning" and backups[2].startswith("33 minutes behind"), backups
    assert backups[3] == "Within 30 minutes", backups
    assert_clean(page)
    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done(true)))")
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    narrow = cells(page, "Database backups in the other region")
    assert len(narrow) == 2 and "Warning" in narrow[0], narrow
    assert "Target: Within 30 minutes" in narrow[1], narrow
    assert_clean(page)

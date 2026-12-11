# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Admin → Backup health in real browsers with the recovery standby (ADR 0377): the
database copy the recovery administrators own in the other region, in a card of its own.
Current, it's measured from its last applied point against AWS's 30-minute target, with its
locked backups apart from it; degraded, unknown or out of space, each reason says what it
means and what to do; and a deployment recovery has replaced is read-only, with a banner, on
this page and the rest. In both themes it passes axe and fits a phone's width.
"""

import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import Mock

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
from test_browser_backup_health import CONFIG as WITHOUT_STANDBY
from test_browser_backup_health import NO_SIDEWAYS_SCROLL, cells

from iki_server.audit.models import AuditEvent
from iki_server.core import backup_health, read_only, recovery_authority

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: The source's generation in the recovery authority, as its Helm values give it.
AUTHORITY = {"provider": "aws", "generation": "source"}
#: As deploy/aws/production's helm_values gives it with the standby: no read replica, and the
#: recovery authority this deployment reads.
CONFIG = {
    **WITHOUT_STANDBY,
    "replica": "",
    "replicaInstance": "",
    "authority": {"generation": "source"},
}
STANDBY = "Recovery standby"
SPACE = "Space held for the standby"


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, configured as a production deployment on AWS whose
    recovery standby reports through the recovery authority."""
    with (
        django_db_blocker.unblock(),
        serving(
            tmp_path_factory, _s3_endpoint, _s3_bucket, IKI_BACKUP_HEALTH=json.dumps(CONFIG)
        ) as running,
    ):
        yield running


Authority = Callable[[datetime], recovery_authority.Authority | None]


@pytest.fixture
def observe(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Callable[[Authority], None]:
    """The collector's reading of this database a minute ago: restorable to two minutes ago,
    no failed backups, files 40 seconds behind; a drill verified 34 days ago; then the
    recovery poller's read of the authority the test gives, None for one it can't read.
    Readings in whole minutes, so a slower engine reading them a few seconds later sees the
    same."""
    from django.utils import timezone

    def observed(authority: Authority) -> None:
        settings.IKI_BACKUP_HEALTH = CONFIG
        now = timezone.now()
        reading = (
            ("enabled", now - timedelta(minutes=2)),
            0,
            40,
            backup_health.UNKNOWN_REPLICA,
            backup_health.UNKNOWN_REPLICA,
        )
        monkeypatch.setattr(backup_health, "_aws", Mock(return_value=reading))
        backup_health.collect()
        AuditEvent.objects.create(
            action="recovery.drill_passed",
            data={"verified_at": (now - timedelta(days=34)).isoformat()},
        )
        record = authority(now)

        def read(_config: object) -> recovery_authority.Authority:
            if record is None:
                raise TimeoutError
            return record

        monkeypatch.setattr(recovery_authority, "_read", read)
        recovery_authority.poll(AUTHORITY)

    return observed


def standby(
    now: datetime, *, applied: timedelta, retained: int = 10, **fields: Any
) -> recovery_authority.StandbyReading:
    """The recovery observer's report: streaming, its locked copy 25 minutes old and 35 days
    reached of 35, and ``retained`` of its 100-unit reserve held on the source."""
    reading: dict[str, Any] = {
        "observed_at": now,
        "applied_at": now - applied,
        "retained_bytes": retained,
        "reserve_bytes": 100,
        "slot": "streaming",
        "locked_at": now - timedelta(minutes=25),
        "locked_window_days": 35,
        "lock_target_days": 35,
    }
    return recovery_authority.StandbyReading(**(reading | fields))


def at_phone_width(page: Page) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done(true)))")
    assert page.evaluate(NO_SIDEWAYS_SCROLL)


def standby_cells(page: Page, name: str) -> list[str]:
    row = page.get_by_role("table", name=STANDBY).get_by_role("row", name=name)
    return [text.strip() for text in row.locator("th:visible, td:visible").all_inner_texts()]


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_org_admin_sees_the_standby_against_its_target_with_its_locked_backups_apart(
    open_as: Any, observe: Callable[[Authority], None], color_scheme: str
) -> None:
    observe(
        lambda now: recovery_authority.Authority(
            generation="source",
            deposed=set(),
            reading=standby(now, applied=timedelta(minutes=2)),
        )
    )
    page = open_as("org_admin", "/admin/backup-health/", color_scheme)
    summary = page.get_by_role("status", name="Summary")
    expect(summary).to_contain_text("Backups are within their targets")
    checks = page.get_by_role("region", name="Checks")
    expect(checks).to_contain_text("The recovery account reports on the standby below.")
    expect(checks).not_to_contain_text("other region")
    # This database's own point-in-time recovery stays with its own checks.
    database = cells(page, "Database recovery point")
    assert database[1] == "Good" and database[2].startswith("2 minutes behind"), database

    card = page.get_by_role("region", name=STANDBY)
    expect(card).to_contain_text("separate recovery account")
    expect(card).to_contain_text("locked backups, every hour,")
    applied = standby_cells(page, STANDBY)
    assert applied[0] == "Recovery standby\nCurrent.", applied
    assert applied[1] == "Good", applied
    assert applied[2].startswith("2 minutes behind\nLast applied"), applied
    assert applied[3] == "Within 30 minutes", applied
    locked = standby_cells(page, "Newest locked database copy")
    assert locked[1] == "Good" and locked[2].startswith("25 minutes old\nTaken"), locked
    assert locked[3] == "Within 60 minutes", locked
    window = standby_cells(page, "Locked recovery window")
    assert window[1:4] == ["Good", "35 days", "At least 35 days"], window
    authority = standby_cells(page, "Recovery authority")
    assert authority[1] == "Good", authority
    assert authority[2].startswith("This deployment is in charge\nChecked"), authority
    assert authority[3] == "No target", authority
    expect(card.get_by_text("What to do:")).to_have_count(0)
    expect(page.get_by_role("status").filter(has_text="Read-only mode")).to_have_count(0)
    assert_clean(page)

    # The standby's machinery is explained only when asked for.
    how = card.get_by_text("How the standby works")
    expect(card.get_by_text("logical-replication subscriber")).to_be_hidden()
    how.click()
    expect(card.get_by_text("logical-replication subscriber", exact=False)).to_be_visible()
    assert_clean(page)

    at_phone_width(page)
    narrow = standby_cells(page, STANDBY)
    assert len(narrow) == 2 and "Good" in narrow[0], narrow
    assert "Target: Within 30 minutes" in narrow[1], narrow
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_degraded_standby_running_out_of_space_says_what_to_do(
    open_as: Any, observe: Callable[[Authority], None], color_scheme: str
) -> None:
    observe(
        lambda now: recovery_authority.Authority(
            generation="source",
            deposed=set(),
            state="degraded",
            reading=standby(now, applied=timedelta(minutes=50), retained=80, slot="lost"),
        )
    )
    page = open_as("org_admin", "/admin/backup-health/", color_scheme)
    expect(page.get_by_role("status", name="Summary")).to_contain_text("2 failing")
    degraded = standby_cells(page, STANDBY)
    assert degraded[0].startswith(
        "Recovery standby\nThis database stopped keeping changes the standby hadn’t received."
    ), degraded
    assert (
        "What to do: Ask your recovery administrators to rebuild it from a fresh copy of this "
        "database (a reseed)." in degraded[0]
    ), degraded
    assert degraded[1] == "Failing", degraded
    assert degraded[2].startswith("50 minutes behind\nLast applied"), degraded
    space = standby_cells(page, SPACE)
    assert "over three quarters of the space it sets aside" in space[0], space
    assert "What to do: Ask your recovery administrators to reconnect the standby now." in space[0]
    assert space[1:4] == ["Failing", "80% of reserve used", "No target"], space
    # The server's words, which name its machinery, are behind Details.
    card = page.get_by_role("region", name=STANDBY)
    expect(card.get_by_text("The standby's source replication slot is lost.")).to_be_hidden()
    card.get_by_text("Details").first.click()
    expect(card.get_by_text("The standby's source replication slot is lost.")).to_be_visible()
    assert_clean(page)
    at_phone_width(page)
    narrow = standby_cells(page, SPACE)
    assert len(narrow) == 2 and "Failing" in narrow[0], narrow
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_unreadable_authority_leaves_the_standby_unknown_and_this_deployment_serving(
    open_as: Any, observe: Callable[[Authority], None], color_scheme: str
) -> None:
    observe(lambda _now: None)
    page = open_as("org_admin", "/admin/backup-health/", color_scheme)
    expect(page.get_by_role("status", name="Summary")).to_contain_text("4 can’t be read")
    unknown = standby_cells(page, STANDBY)
    assert "The recovery account hasn’t reported on the standby recently" in unknown[0], unknown
    assert unknown[1:3] == ["Can’t be read", "No reading"], unknown
    authority = standby_cells(page, "Recovery authority")
    assert "Iki can’t read the record in the recovery account" in authority[0], authority
    assert "This deployment keeps working." in authority[0], authority
    assert authority[1] == "Can’t be read", authority
    expect(page.get_by_role("status").filter(has_text="Read-only mode")).to_have_count(0)
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_replaced_deployment_is_read_only_with_recoverys_reason(
    open_as: Any, observe: Callable[[Authority], None], color_scheme: str
) -> None:
    observe(
        lambda now: recovery_authority.Authority(
            generation="recovery",
            deposed={"source"},
            reading=standby(now, applied=timedelta(minutes=1)),
        )
    )
    page = open_as("org_admin", "/admin/backup-health/", color_scheme)
    banner = page.get_by_role("status").filter(has_text="Read-only mode")
    expect(banner).to_contain_text(read_only.DEPOSED_REASON)
    authority = standby_cells(page, "Recovery authority")
    moved = "Recovery administrators have moved this deployment’s work to its standby."
    assert moved in authority[0], authority
    assert "What to do: Use the recovered deployment instead." in authority[0], authority
    assert authority[1] == "Failing", authority
    assert authority[2].startswith("Replaced by recovery\nChecked"), authority
    assert_clean(page)
    at_phone_width(page)
    expect(banner).to_be_visible()
    assert_clean(page)

    # Everywhere else in Iki too, as the server's own pages say it.
    page.goto(page.url.replace("/admin/backup-health/", "/"))
    expect(page.get_by_role("status").filter(has_text="Read-only mode")).to_contain_text(
        read_only.DEPOSED_REASON
    )
    page.goto(page.url.rstrip("/") + "/admin/")
    expect(page.get_by_role("status").filter(has_text="Read-only mode")).to_contain_text(
        read_only.DEPOSED_REASON
    )
    assert_clean(page)

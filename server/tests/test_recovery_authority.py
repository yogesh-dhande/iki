"""A recovery journal outage preserves the source's locally observed authority."""

from datetime import timedelta
from typing import Any, Literal, NoReturn
from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from iki_server.core import read_only, recovery_authority, recovery_mode, standby_metrics
from iki_server.core.backup_health import Check, status
from iki_server.core.management.commands.observe_recovery_standby import _failure
from iki_server.core.recovery_standby import MIB, WalReserve

pytestmark = pytest.mark.django_db

AUTHORITY = {"generation": "source"}
CONFIG = {"provider": "aws", "authority": AUTHORITY}


def test_apply_error_allows_reconnect_but_a_repeated_error_without_progress_reseeds() -> None:
    now = timezone.now()
    first = recovery_authority.StandbyReading(
        observed_at=now, applied_at=now, slot="streaming", subscription_enabled=True
    )
    authority = recovery_authority.Authority(generation="source", deposed=set(), reading=first)
    delayed = first.model_copy(
        update={
            "observed_at": now + timedelta(seconds=30),
            "slot": "disconnected",
            "apply_errors": 1,
        },
    )
    assert _failure(authority, delayed) is None
    assert delayed.apply_retry_pending
    authority.reading = delayed

    recovered = first.model_copy(
        update={
            "observed_at": now + timedelta(seconds=60),
            "applied_at": now + timedelta(seconds=59),
            "apply_errors": 1,
        },
    )
    assert _failure(authority, recovered) is None
    assert not recovered.apply_retry_pending

    repeat = first.model_copy(
        update={"observed_at": now + timedelta(seconds=60), "apply_errors": 2}
    )
    assert _failure(authority, repeat) == "standby_apply_stalled"


def test_sender_timeout_preserves_wal_reserve_and_reports_same_slot_recovery(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.IKI_BACKUP_HEALTH = {**CONFIG, "provider": "gcp"}
    plan = WalReserve.plan(
        busiest_72h_bytes=0,
        planned_bytes_per_second=9395,
        forecast_seed_and_retry=timedelta(hours=3),
        burst_bytes=16 * MIB,
        checkpoint_bytes=16 * MIB,
        provider_min_mib=102_400,
        provider_max_mib=10_485_760,
    )
    assert (plan.horizon, plan.slot_keep_mib, plan.source_headroom_bytes) == (
        timedelta(hours=72),
        102_400,
        (102_400 + 16) * MIB,
    )
    reserve = plan.slot_keep_mib * MIB
    publisher, subscriber = MagicMock(), MagicMock()
    monkeypatch.setattr(
        standby_metrics, "connections", {"publisher": publisher, "recovery": subscriber}
    )
    primary = publisher.cursor.return_value.__enter__.return_value
    secondary = subscriber.cursor.return_value.__enter__.return_value
    primary.fetchall.return_value = [("public", "receipt")]
    secondary.fetchall.return_value = primary.fetchall.return_value
    authority = recovery_authority.Authority(generation="source", deposed=set())
    monkeypatch.setattr(recovery_authority, "_read", lambda _: authority)
    start = timezone.now()

    def observe(
        second: int, applied_second: int, *, active: bool, retained: int, errors: int
    ) -> tuple[recovery_authority.StandbyReading, dict[str, Check]]:
        at = start + timedelta(seconds=second)
        applied = start + timedelta(seconds=applied_second)
        monkeypatch.setattr(timezone, "now", lambda: at)
        monkeypatch.setattr(
            standby_metrics, "_marker", lambda alias: at if alias == "publisher" else applied
        )
        primary.fetchone.return_value = (reserve, active, "reserved", retained, None)
        secondary.fetchone.return_value = (7, True, ["receipt_publication"], errors)
        reading = standby_metrics.sample("publisher", "recovery", "receipt_slot")
        assert _failure(authority, reading) is None
        assert reading.reserve_bytes == reserve
        assert reading.retained_bytes == retained
        authority.reading = reading
        recovery_authority.poll(AUTHORITY)
        return reading, {check.key: check for check in status().checks}

    observe(0, 0, active=True, retained=reserve * 49 // 100, errors=0)
    timed_out, checks = observe(90, 0, active=False, retained=reserve * 51 // 100, errors=1)
    assert timed_out.slot == "disconnected"
    assert timed_out.apply_retry_pending
    assert checks["recovery_standby"].measured == 90
    assert checks["recovery_standby"].alert == "standby_disconnected"
    assert checks["standby_wal"].measured == 51
    assert checks["standby_wal"].alert == "standby_wal_warning"

    resumed, checks = observe(102, 101, active=True, retained=16 * MIB, errors=1)
    assert resumed.slot == "streaming"
    assert not resumed.apply_retry_pending
    assert checks["recovery_standby"].measured == 1
    assert checks["recovery_standby"].state == "good"
    assert checks["standby_wal"].alert is None
    for call in primary.execute.call_args_list[::2]:
        assert "pg_replication_slots" in call.args[0]
        assert call.args[1] == ["receipt_slot"]


def _offline(_config: object) -> NoReturn:
    raise TimeoutError


def test_authority_outage_keeps_the_current_source_serving(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.IKI_BACKUP_HEALTH = CONFIG
    monkeypatch.setattr(recovery_authority, "_read", _offline)

    recovery_authority.poll(AUTHORITY)

    assert read_only.reason() == ""
    with recovery_mode.background_writes() as (_, reason):
        assert reason == ""
    health = status()
    assert next(c for c in health.checks if c.key == "recovery_authority").state == "unknown"
    assert "recovery_authority_unknown" in {signal.code for signal in health.alerts}


def test_known_deposed_generation_stays_read_only_during_an_outage(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.IKI_BACKUP_HEALTH = CONFIG
    monkeypatch.setattr(
        recovery_authority,
        "_read",
        lambda _config: recovery_authority.Authority(generation="recovery", deposed={"source"}),
    )
    recovery_authority.poll(AUTHORITY)
    assert read_only.reason() == read_only.DEPOSED_REASON

    monkeypatch.setattr(recovery_authority, "_read", _offline)
    recovery_authority.poll(AUTHORITY)
    with recovery_mode.background_writes() as (_, reason):
        assert reason == read_only.DEPOSED_REASON
    assert recovery_authority.reading("source", timezone.now() + timedelta(minutes=5))[:2] == (
        False,
        True,
    )

    settings.IKI_BACKUP_HEALTH = {"provider": "aws", "authority": {"generation": "recovery"}}
    assert read_only.reason() == ""


def test_source_reports_current_verification_and_locked_protection(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.IKI_BACKUP_HEALTH = CONFIG
    now = timezone.now()
    monkeypatch.setattr(
        recovery_authority,
        "_read",
        lambda _config: recovery_authority.Authority(
            generation="source",
            deposed=set(),
            state="verifying",
            reading=recovery_authority.StandbyReading(
                observed_at=now,
                applied_at=now,
                retained_bytes=75,
                reserve_bytes=100,
                slot="streaming",
                falling_behind=True,
                locked_at=now,
                locked_window_days=35,
                lock_target_days=35,
            ),
        ),
    )
    recovery_authority.poll(AUTHORITY)
    health = status()
    checks = {check.key: check for check in health.checks}
    assert checks["recovery_standby"].state == "good"
    assert checks["recovery_standby"].note == "Current, verifying."
    assert checks["recovery_standby"].at == now
    assert checks["recovery_standby"].measured is not None
    assert checks["recovery_standby"].target == 1800
    assert checks["standby_locked_backup"].state == "good"
    assert checks["standby_recovery_window"].state == "good"
    assert checks["standby_wal"].measured == 75
    assert checks["standby_wal"].unit == "percent"
    assert checks["standby_wal"].label == "Space held for the standby"
    assert checks["standby_apply"].label == "Standby keeping up"
    assert {"standby_falling_behind", "standby_wal_critical"} <= {
        signal.code for signal in health.alerts
    }


@pytest.mark.parametrize(
    ("fields", "alert", "state"),
    [
        ({"age": 120}, "standby_observer_stale", "unknown"),
        ({"source_heartbeat_missing": True}, "standby_heartbeat_missing", "unknown"),
        ({"apply_stalled": True}, "standby_apply_stalled", "failing"),
        ({"apply_errors": 1, "subscription_enabled": False}, "standby_apply_stalled", "failing"),
        ({"relation_missing": True}, "standby_relation_missing", "failing"),
        ({"publisher_auth_ok": True}, None, "good"),
        ({"publisher_auth_ok": False}, None, "good"),
        ({"slot": "lost"}, "standby_slot_lost", "failing"),
        ({"slot": "disconnected"}, "standby_disconnected", "warning"),
        ({"slot": "disconnected", "lag": 1801}, "standby_disconnected", "failing"),
        ({"apply_errors": 5, "subscription_enabled": True}, None, "good"),
    ],
)
def test_standby_reports_the_specific_live_condition(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, Any],
    alert: str | None,
    state: str,
) -> None:
    settings.IKI_BACKUP_HEALTH = CONFIG
    now = timezone.now()
    fields = fields.copy()
    report = recovery_authority.StandbyReading.model_validate(
        {
            "observed_at": now - timedelta(seconds=fields.pop("age", 0)),
            "applied_at": now - timedelta(seconds=fields.pop("lag", 0)),
            "slot": "streaming",
            **fields,
        }
    )
    monkeypatch.setattr(
        recovery_authority,
        "_read",
        lambda _: recovery_authority.Authority(generation="source", deposed=set(), reading=report),
    )

    recovery_authority.poll(AUTHORITY)

    health = status()
    checks = {check.key: check for check in health.checks}
    assert checks["recovery_standby"].state == state
    assert checks["recovery_standby"].alert == alert
    assert checks["standby_locked_backup"].state == "unknown"
    assert checks["standby_recovery_window"].state == "unknown"
    assert "locked_backup" not in checks
    assert "recovery_window" not in checks
    if fields.get("publisher_auth_ok") is True:
        assert checks["standby_publisher_auth"].state == "good"
    if fields.get("publisher_auth_ok") is False:
        assert checks["standby_publisher_auth"].state == "failing"
        assert "standby_publisher_auth" in {signal.code for signal in health.alerts}
    if alert == "standby_disconnected":
        signal = next(signal for signal in health.alerts if signal.code == alert)
        assert signal.severity == ("warning" if state == "warning" else "critical")


@pytest.mark.parametrize(
    ("state", "reason", "limit"),
    [
        ("migrating", "release", recovery_authority.RELEASE_FENCE_LIMIT),
        ("promoting", "promotion", recovery_authority.PROMOTION_FENCE_LIMIT),
    ],
)
def test_planned_fence_exposes_verified_cutoff_and_reports_overdue(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    state: Literal["migrating", "promoting"],
    reason: str,
    limit: timedelta,
) -> None:
    settings.IKI_BACKUP_HEALTH = CONFIG
    now = timezone.now()
    cutoff = now - timedelta(minutes=20)
    authority = recovery_authority.Authority(
        generation="source",
        deposed={"source"} if state == "promoting" else set(),
        state=state,
        fence_started_at=now,
        selected=recovery_authority.RecoveryPoint(
            generation="source", marker="verified", cutoff_at=cutoff, build="release", backup="old"
        ),
        reading=recovery_authority.StandbyReading(
            observed_at=now, applied_at=now, slot="disconnected"
        ),
    )
    monkeypatch.setattr(recovery_authority, "_read", lambda _: authority)
    recovery_authority.poll(AUTHORITY)
    check = next(check for check in status().checks if check.key == "recovery_standby")
    assert (check.state, check.at, check.reason, check.alert) == ("warning", cutoff, reason, None)
    assert check.measured is None
    if state == "migrating":
        assert check.note == (
            "Paused while a release is applied. Recovery can use the point verified before it."
        )

    authority.fence_started_at = now - limit
    recovery_authority.poll(AUTHORITY)
    check = next(check for check in status().checks if check.key == "recovery_standby")
    assert (check.state, check.at, check.reason, check.alert) == (
        "failing",
        cutoff,
        reason,
        "standby_fence_overdue",
    )


def test_verification_records_a_schema_mismatch_for_backup_health(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.IKI_BACKUP_HEALTH = CONFIG
    now = timezone.now()
    point = recovery_authority.RecoveryPoint(
        generation="source", marker="candidate", cutoff_at=now, build="release"
    )
    authority = recovery_authority.Authority(
        generation="source",
        deposed=set(),
        state="verifying",
        pending=point,
    )
    monkeypatch.setattr(recovery_authority, "read_version", lambda _: (authority, "version"))

    def store(_: object, record: recovery_authority.Authority, *, expected: str) -> None:
        assert expected == "version"
        monkeypatch.setattr(recovery_authority, "_read", lambda _: record)

    monkeypatch.setattr(recovery_authority, "store", store)
    recovery_authority.finish_verification(
        AUTHORITY,
        generation="source",
        point=point,
        differences=("plugin_table",),
        failure="standby_schema_mismatch",
    )
    recovery_authority.poll(AUTHORITY)
    check = next(check for check in status().checks if check.key == "recovery_standby")
    assert (check.state, check.alert) == ("failing", "standby_schema_mismatch")

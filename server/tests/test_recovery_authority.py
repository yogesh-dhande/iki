"""A recovery journal outage preserves the source's locally observed authority."""

from datetime import timedelta
from typing import Any, NoReturn

import pytest
from django.utils import timezone

from iki_server.core import read_only, recovery_authority, recovery_mode
from iki_server.core.backup_health import status

pytestmark = pytest.mark.django_db

AUTHORITY = {"generation": "source"}
CONFIG = {"provider": "aws", "authority": AUTHORITY}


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
    assert checks["locked_backup"].state == "good"
    assert checks["recovery_window"].state == "good"
    assert {"standby_falling_behind", "standby_wal_critical"} <= {
        signal.code for signal in health.alerts
    }

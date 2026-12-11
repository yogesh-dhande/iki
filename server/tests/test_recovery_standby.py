"""The WAL reserve and the quiet-window seed boundary used on both clouds."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from psycopg import Cursor

from iki_server.core.recovery_standby import MIB, SeedBoundary, SeedCommit, WalReserve
from iki_server.core.standby_subscription import _suppress_conninfo_logging, create_seed


def test_wal_reserve_uses_the_measured_rate_and_the_longer_seed_horizon() -> None:
    reserve = WalReserve.plan(
        busiest_72h_bytes=72 * 3600 * 2 * MIB,
        planned_bytes_per_second=MIB,
        forecast_seed_and_retry=timedelta(hours=80),
        burst_bytes=100 * MIB,
        checkpoint_bytes=50 * MIB,
        provider_min_mib=102_400,
        provider_max_mib=10_485_760,
    )
    assert reserve.horizon == timedelta(hours=80)
    assert reserve.slot_keep_mib == 576_150
    assert reserve.source_headroom_bytes == 576_200 * MIB
    assert reserve.alert(288_075 * MIB - 1) is None
    assert reserve.alert(288_075 * MIB) == "warning"
    assert reserve.alert(reserve.slot_keep_mib * MIB * 3 // 4) == "critical"


def test_wal_reserve_fails_when_the_provider_cannot_hold_a_long_weekend() -> None:
    with pytest.raises(ValueError, match="cannot cover"):
        WalReserve.plan(
            busiest_72h_bytes=0,
            planned_bytes_per_second=3 * MIB,
            forecast_seed_and_retry=timedelta(),
            burst_bytes=0,
            checkpoint_bytes=0,
            provider_min_mib=102_400,
            provider_max_mib=200_000,
        )


def _commit(name: str, second: int, lsn: int) -> SeedCommit:
    return SeedCommit(name, datetime(2026, 12, 10, second=second, tzinfo=UTC), lsn, lsn + 32)


def test_seed_boundary_uses_the_commit_end_and_checks_both_markers() -> None:
    before, after = _commit("before", 5, 32), _commit("after", 15, 128)
    boundary = SeedBoundary.choose(
        before, after, slot_consistent_lsn=16, max_clock_error=timedelta(milliseconds=400)
    )
    assert boundary.restore_at.second == 7
    assert boundary.origin_lsn == 64
    boundary.verify(restored_markers={"before"}, first_applied=after)

    with pytest.raises(ValueError, match="restored database"):
        boundary.verify(restored_markers={"before", "after"}, first_applied=after)
    with pytest.raises(ValueError, match="first applied"):
        boundary.verify(restored_markers={"before"}, first_applied=before)


def test_seed_boundary_refuses_a_short_window_or_a_slot_created_too_late() -> None:
    before, after = _commit("before", 5, 32), _commit("after", 7, 128)
    with pytest.raises(ValueError, match="too short"):
        SeedBoundary.choose(before, after, slot_consistent_lsn=32, max_clock_error=timedelta())
    with pytest.raises(ValueError, match="ordered boundary"):
        SeedBoundary.choose(before, after, slot_consistent_lsn=100, max_clock_error=timedelta())


def test_subscription_bootstrap_uses_preconfigured_rds_logging_defaults() -> None:
    cursor = Mock(spec=Cursor)
    cursor.fetchone.side_effect = [("0",), ("0",), ("none",)]

    _suppress_conninfo_logging(cursor)

    assert [call.args[0] for call in cursor.execute.call_args_list] == [
        "SELECT current_setting(%s)",
        "SELECT current_setting(%s)",
        "SELECT current_setting('pgaudit.log', true)",
    ]


def test_cloud_sql_bootstrap_keeps_configured_auditing_with_literals_masked() -> None:
    cursor = Mock(spec=Cursor)
    cursor.fetchone.side_effect = [("0",), ("0",), ("ddl,role",), ("on", "off")]

    _suppress_conninfo_logging(cursor)

    assert len(cursor.execute.call_args_list) == 4
    assert all(
        call.args[0].startswith("SELECT current_setting") for call in cursor.execute.call_args_list
    )


@pytest.mark.parametrize(
    "conninfo",
    [
        "host=publisher password=dummy sslmode=verify-full",
        "host=publisher password=dummy sslmode=require channel_binding=require sslrootcert=/ca.pem",
        "host=publisher password=dummy sslmode=verify-full "
        "channel_binding=require sslrootcert=system",
        "host=publisher password=dummy sslmode=verify-full channel_binding=require",
        "host=publisher sslmode=verify-full channel_binding=require sslrootcert=/ca.pem",
    ],
)
def test_subscription_refuses_unbound_or_unencrypted_credentials(conninfo: str) -> None:
    with pytest.raises(ValueError, match="hostname verification, a CA file on the standby"):
        create_seed("standby", slot="seed", publication="data", conninfo=conninfo)

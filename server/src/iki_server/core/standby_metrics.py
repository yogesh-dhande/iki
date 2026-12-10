"""Observe publisher retention and subscriber apply under recovery credentials."""

from collections import deque
from datetime import datetime, timedelta
from uuid import UUID

from django.db import connections
from django.utils import timezone

from iki_server.core.recovery_authority import StandbyReading
from iki_server.core.recovery_standby import pg_lsn

WINDOW = timedelta(minutes=2)


def sample(publisher: str, standby: str, slot: str) -> StandbyReading:
    now = timezone.now()
    with connections[publisher].cursor() as cursor:
        cursor.execute(
            "SELECT pg_size_bytes(current_setting('max_slot_wal_keep_size')), "
            "  active, wal_status, pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint "
            "FROM pg_replication_slots WHERE slot_name = %s "
            "AND database = current_database() AND plugin = 'pgoutput'",
            [slot],
        )
        row = cursor.fetchone()
    with connections[standby].cursor() as cursor:
        cursor.execute(
            "SELECT greatest("
            " (SELECT recorded_at FROM iki_recovery_heartbeat WHERE id = 1),"
            " (SELECT max(recorded_at) FROM iki_recovery_seed_marker)"
            ")"
        )
        heartbeat = cursor.fetchone()
        cursor.execute(
            "SELECT coalesce(sum(t.apply_error_count + t.sync_error_count), 0)::bigint "
            "FROM pg_stat_subscription_stats t JOIN pg_subscription s ON s.oid = t.subid "
            "WHERE s.subslotname = %s AND s.subdbid = ("
            "SELECT oid FROM pg_database WHERE datname = current_database())",
            [slot],
        )
        errors = cursor.fetchone()[0]
    report = StandbyReading(
        observed_at=now, applied_at=heartbeat[0] if heartbeat else None, apply_errors=errors
    )
    if row is None or row[2] in {"lost", "unreserved"}:
        report.slot = "lost" if row is None or row[2] == "lost" else "disconnected"
    elif row[2] is not None:
        report.slot = "streaming" if row[1] else "disconnected"
    if row is not None:
        report.reserve_bytes = row[0] if row[0] > 0 else None
        report.retained_bytes = max(0, row[3]) if row[3] is not None else None
    return report


def observe_growth(window: deque[StandbyReading], newest: StandbyReading) -> bool:
    """Require both marker age and retained WAL to grow over valid consecutive samples."""
    if newest.applied_at is None or newest.retained_bytes is None or newest.slot != "streaming":
        window.clear()
        return False
    if window and newest.observed_at - window[-1].observed_at > timedelta(seconds=45):
        window.clear()
    window.append(newest)
    while len(window) > 1 and newest.observed_at - window[1].observed_at >= WINDOW:
        window.popleft()
    first = window[0]
    if first.applied_at is None or first.retained_bytes is None:
        return False
    return (
        newest.observed_at - first.observed_at >= WINDOW
        and newest.observed_at - newest.applied_at > first.observed_at - first.applied_at
        and newest.retained_bytes > first.retained_bytes
    )


def applied_marker(using: str, subscription: str, marker: UUID) -> datetime | None:
    """Read an applied cutoff after flushing the named subscription's origin."""
    with connections[using].cursor() as cursor:
        cursor.execute(
            "SELECT pg_replication_origin_progress('pg_' || oid, true)::text "
            "FROM pg_subscription WHERE subname = %s "
            "AND subenabled AND subsynccommit = 'on' "
            "AND subdbid = (SELECT oid FROM pg_database WHERE datname = current_database())",
            [subscription],
        )
        row = cursor.fetchone()
        if row is None or row[0] is None or pg_lsn(row[0]) == 0:
            return None
        cursor.execute("SELECT recorded_at FROM iki_recovery_seed_marker WHERE id = %s", [marker])
        result = cursor.fetchone()
        return result[0] if result else None

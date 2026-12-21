"""Observe publisher retention and subscriber apply under recovery credentials."""

from collections import deque
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from django.db import DatabaseError, connections
from django.utils import timezone

from iki_server.core.recovery_authority import STALE_AFTER, StandbyReading
from iki_server.core.recovery_standby import pg_lsn

WINDOW = timedelta(minutes=2)


def _marker(using: str) -> datetime | None:
    with connections[using].cursor() as cursor:
        cursor.execute(
            "SELECT greatest("
            " (SELECT recorded_at FROM iki_recovery_heartbeat WHERE id = 1),"
            " (SELECT max(recorded_at) FROM iki_recovery_seed_marker)"
            ")"
        )
        return cast("datetime | None", cursor.fetchone()[0])


def sample(publisher: str, standby: str, slot: str) -> StandbyReading:
    now = timezone.now()
    report = StandbyReading(observed_at=now)
    with connections[publisher].cursor() as cursor:
        cursor.execute(
            "SELECT pg_size_bytes(current_setting('max_slot_wal_keep_size')), "
            "  active, wal_status, pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint, "
            "  invalidation_reason "
            "FROM pg_replication_slots WHERE slot_name = %s "
            "AND database = current_database() AND plugin = 'pgoutput'",
            [slot],
        )
        row = cursor.fetchone()
    if row is None:
        report.slot = "lost"
    else:
        reserve, active, wal_status, retained, invalidated = row
        if wal_status == "lost" or invalidated is not None:
            report.slot = "lost"
        elif wal_status is not None:
            report.slot = "streaming" if active and wal_status != "unreserved" else "disconnected"
        report.reserve_bytes = reserve if reserve > 0 else None
        report.retained_bytes = max(0, retained) if retained is not None else None

    try:
        with connections[standby].cursor() as cursor:
            cursor.execute(
                "SELECT s.oid, s.subenabled, s.subpublications, "
                "  coalesce(t.apply_error_count + t.sync_error_count, 0)::bigint "
                "FROM pg_subscription s LEFT JOIN pg_stat_subscription_stats t ON s.oid = t.subid "
                "WHERE s.subslotname = %s AND s.subdbid = ("
                "SELECT oid FROM pg_database WHERE datname = current_database())",
                [slot],
            )
            subscription = cursor.fetchone()
            if subscription is not None:
                oid, report.subscription_enabled, publications, report.apply_errors = subscription
                cursor.execute(
                    "SELECT n.nspname, c.relname FROM pg_subscription_rel r "
                    "JOIN pg_class c ON c.oid = r.srrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE r.srsubid = %s",
                    [oid],
                )
                subscribed = set(cursor.fetchall())
            else:
                report.subscription_enabled = False
    except DatabaseError:
        report.subscriber_unreadable = True
        return report

    if subscription is not None:
        with connections[publisher].cursor() as cursor:
            cursor.execute(
                "SELECT schemaname, tablename FROM pg_publication_tables "
                "WHERE pubname::text = ANY(%s)",
                [publications],
            )
            report.relation_missing = any(table not in subscribed for table in cursor.fetchall())
    try:
        report.applied_at = _marker(standby)
    except DatabaseError:
        report.subscriber_unreadable = not report.relation_missing
    published_at = _marker(publisher)
    report.source_heartbeat_missing = published_at is None or now - published_at > STALE_AFTER
    return report


def apply_stalled(window: deque[StandbyReading], newest: StandbyReading) -> bool:
    """The publisher is producing markers and none advanced over the observation window."""
    return bool(
        window
        and not newest.source_heartbeat_missing
        and newest.observed_at - window[0].observed_at >= STALE_AFTER
        and newest.applied_at == window[0].applied_at
        and newest.applied_at is not None
        and newest.observed_at - newest.applied_at > STALE_AFTER
    )


def observe_growth(window: deque[StandbyReading], newest: StandbyReading) -> bool:
    """Require both marker age and retained WAL to grow over valid consecutive samples."""
    if (
        newest.applied_at is None
        or newest.retained_bytes is None
        or newest.slot != "streaming"
        or newest.subscriber_unreadable
    ):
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

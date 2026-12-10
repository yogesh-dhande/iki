"""Capture a quiet-window PITR boundary from a PostgreSQL publisher."""

import time
from datetime import timedelta
from uuid import UUID, uuid4

from django.db import connection, transaction

from iki_server.core import fence, read_only, recovery_mode
from iki_server.core.recovery_standby import SeedBoundary, decode_commit, pg_lsn


def write_marker(marker: UUID) -> int:
    if not connection.get_autocommit():
        raise ValueError("Commit the recovery marker outside any enclosing transaction.")
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL synchronous_commit = on")
        cursor.execute(
            "INSERT INTO iki_recovery_seed_marker (id, recorded_at, source_lsn, source_xid)"
            " SELECT %s, clock_timestamp(), pg_current_wal_lsn()::text, pg_current_xact_id()::text"
            " RETURNING source_xid",
            [marker],
        )
        return int(cursor.fetchone()[0]) & 0xFFFFFFFF


def capture(slot: str, publication: str, *, max_clock_error: timedelta) -> SeedBoundary:
    """Return the timestamp and WAL position proved by two adjacent published commits."""
    if not timedelta() <= max_clock_error <= timedelta(seconds=10):
        raise ValueError("Provide the measured clock-error bound, up to ten seconds.")
    if not connection.get_autocommit():
        raise ValueError("Capture a standby seed boundary outside a transaction.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT confirmed_flush_lsn::text FROM pg_replication_slots"
            " WHERE slot_name = %s AND NOT active AND plugin = 'pgoutput'"
            " AND database = current_database()",
            [slot],
        )
        position = cursor.fetchone()
        if position is None or position[0] is None:
            raise ValueError("Create an idle logical seed slot before capturing the quiet window.")
        cursor.execute(
            "SELECT EXISTS (SELECT FROM pg_publication_tables "
            " WHERE pubname = %s AND schemaname = 'public' "
            " AND tablename = 'iki_recovery_seed_marker')",
            [publication],
        )
        if not cursor.fetchone()[0]:
            raise ValueError("Publish the recovery seed marker table before taking a seed.")
    first, last = uuid4(), uuid4()
    with fence.background(recovery_mode.LOCK, read_only.LOCK, exclusive=True):
        before_xid = write_marker(first)
        time.sleep(2 * max_clock_error.total_seconds() + 4)
        after_xid = write_marker(last)
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_current_wal_flush_lsn()::text")
            scan_to = cursor.fetchone()[0]

    # Peek after releasing the source fence. Decoding may have to walk the earlier WAL.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT xid::text, data FROM pg_logical_slot_peek_binary_changes("
            " %s, %s::pg_lsn, NULL, 'proto_version', '1', 'publication_names', %s)"
            " WHERE get_byte(data, 0) = ascii('C') ORDER BY lsn",
            [slot, scan_to, publication],
        )
        commits = [(int(xid), bytes(data)) for xid, data in cursor.fetchall()]
    for index, (xid, message) in enumerate(commits[:-1]):
        if xid != before_xid:
            continue
        after, following = commits[index + 1]
        if after != after_xid:
            raise ValueError("A published transaction committed inside the seed's quiet window.")
        return SeedBoundary.choose(
            decode_commit(str(first), message),
            decode_commit(str(last), following),
            slot_consistent_lsn=pg_lsn(position[0]),
            max_clock_error=max_clock_error,
        )
    raise ValueError("The source logical stream did not contain both seed markers.")

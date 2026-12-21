"""Drive a bounded slow-apply workload without starving native replication feedback."""

import json
from collections import deque
from collections.abc import Callable
from pathlib import Path
from time import monotonic, sleep
from typing import Any, cast
from uuid import UUID

from django.db import connections
from psycopg import Connection

from iki_server.core.recovery_authority import StandbyReading
from iki_server.core.standby_metrics import apply_stalled, observe_growth, sample

_SOURCE = """
    SELECT json_build_object(
        'pid', s.active_pid, 'wal_status', s.wal_status, 'restart_lsn', s.restart_lsn,
        'confirmed_flush_lsn', s.confirmed_flush_lsn, 'current_lsn', pg_current_wal_lsn(),
        'sent_lsn', r.sent_lsn, 'reply_time', r.reply_time,
        'wal_sender_timeout', current_setting('wal_sender_timeout')
    )
    FROM pg_replication_slots s LEFT JOIN pg_stat_replication r ON s.active_pid = r.pid
    WHERE s.slot_name = %s
"""
_SUBSCRIBER = """
    SELECT json_build_object(
        'pid', w.pid, 'enabled', s.subenabled, 'received_lsn', w.received_lsn,
        'last_msg_receipt_time', w.last_msg_receipt_time, 'latest_end_lsn', w.latest_end_lsn,
        'apply_errors', coalesce(t.apply_error_count, 0),
        'wal_receiver_status_interval', current_setting('wal_receiver_status_interval'),
        'wal_receiver_timeout', current_setting('wal_receiver_timeout')
    )
    FROM pg_subscription s
    LEFT JOIN pg_stat_subscription w ON s.oid = w.subid AND w.worker_type = 'apply'
    LEFT JOIN pg_stat_subscription_stats t ON s.oid = t.subid
    WHERE s.subslotname = %s AND s.subdbid = (
        SELECT oid FROM pg_database WHERE datname = current_database()
    )
"""


def _read(alias: str, query: str, slot: str) -> dict[str, Any]:
    with connections[alias].cursor() as cursor:
        cursor.execute(query, [slot])
        row = cursor.fetchone()
    return cast(dict[str, Any], row[0]) if row else {}


def _record(
    path: Path, slot: str, phase: str
) -> tuple[StandbyReading, dict[str, Any], dict[str, Any]]:
    reading = sample("default", "recovery", slot)
    source = _read("default", _SOURCE, slot)
    standby = _read("recovery", _SUBSCRIBER, slot)
    with path.open("a") as log:
        log.write(
            json.dumps(
                {
                    "phase": phase,
                    "reading": reading.model_dump(mode="json"),
                    "publisher": source,
                    "subscriber": standby,
                },
                sort_keys=True,
            )
            + "\n"
        )
    return reading, source, standby


def _require_streaming(
    reading: StandbyReading,
    source: dict[str, Any],
    standby: dict[str, Any],
    pid: int | None,
    errors: int,
) -> None:
    if (
        reading.slot != "streaming"
        or not source.get("pid")
        or source["pid"] != pid
        or not standby.get("pid")
        or not reading.subscription_enabled
        or reading.apply_errors != errors
    ):
        raise AssertionError("The slow-apply proof lost its original connected subscription.")


def prove(
    subscriber: Connection[tuple[Any, ...]],
    *,
    slot: str,
    mark: Callable[[], UUID],
    confirm: Callable[[UUID], object],
    budget: Callable[[], float],
    evidence: Path,
) -> StandbyReading:
    """Verify that lag and retained WAL grow while the original worker keeps replying."""
    batch = 0

    def enqueue() -> None:
        nonlocal batch
        budget()
        batch += 1
        with connections["default"].cursor() as cursor:
            # At 64 KiB per changed row, even a multi-MiB socket queue represents
            # seconds of apply work. With narrow rows the same queue can hide a
            # keepalive behind a minute of trigger calls.
            cursor.execute(
                "UPDATE iki_full_receipt SET body = repeat(md5((id + %s)::text), 2048)"
                " WHERE id <= 240",
                [batch * 1000],
            )

    watermark = mark()
    _record(evidence, slot, "before-start-marker")
    confirm(watermark)
    baseline, source, standby = _record(evidence, slot, "before-load")
    pid, errors = source.get("pid"), baseline.apply_errors
    _require_streaming(baseline, source, standby, pid, errors)

    subscriber.execute(
        "CREATE FUNCTION iki_full_slow_apply() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN PERFORM pg_sleep(0.025); RETURN NEW; END; $$"
    )
    try:
        subscriber.execute(
            "CREATE TRIGGER iki_full_slow_apply AFTER UPDATE ON iki_full_receipt "
            "FOR EACH ROW EXECUTE FUNCTION iki_full_slow_apply()"
        )
        subscriber.execute("ALTER TABLE iki_full_receipt ENABLE ALWAYS TRIGGER iki_full_slow_apply")
        # Build roughly three minutes of queued row work in short transactions.
        # Replenish at about the apply rate while the two-minute window is sampled.
        for _ in range(32):
            enqueue()
            sleep(min(0.2, budget()))
        watermark = mark()

        window: deque[StandbyReading] = deque()
        deadline = monotonic() + 200
        reading, source, standby = _record(evidence, slot, "under-load")
        first_reply = source.get("reply_time")
        while True:
            _require_streaming(reading, source, standby, pid, errors)
            growing = observe_growth(window, reading)
            if (
                growing
                and apply_stalled(window, reading)
                and source.get("reply_time") != first_reply
                and source.get("reply_time") is not None
            ):
                break
            if monotonic() >= deadline:
                raise AssertionError(
                    "No sustained marker stall with growing WAL and live feedback."
                )
            enqueue()
            watermark = mark()
            sleep(min(4, budget()))
            reading, source, standby = _record(evidence, slot, "under-load")
    finally:
        subscriber.execute("DROP TRIGGER IF EXISTS iki_full_slow_apply ON iki_full_receipt")
        subscriber.execute("DROP FUNCTION iki_full_slow_apply()")

    _record(evidence, slot, "before-catchup")
    confirm(watermark)
    caught_up, source, standby = _record(evidence, slot, "caught-up")
    _require_streaming(caught_up, source, standby, pid, errors)
    return reading

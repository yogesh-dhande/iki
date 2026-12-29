"""The lease clock for worker jobs during a write pause (ADR 0436)."""

from collections.abc import Callable, Iterator
from datetime import datetime

import structlog
from django.db import connection
from psycopg import sql

from iki_server.core.models import DeploymentMode, RecoverySession
from iki_server.core.standby_drain import ControlCursor


def _attempts() -> Iterator[tuple[sql.Identifier, list[str]]]:
    from iki_server.runs.models import HELD, Job, SetupBuild, SetupState

    yield sql.Identifier("public", Job._meta.db_table), [state.value for state in HELD]
    yield sql.Identifier("public", SetupBuild._meta.db_table), [SetupState.RUNNING.value]


def warn(
    cursor: ControlCursor, since: datetime, write: Callable[[str], None] | None = None
) -> None:
    count = 0
    for table, states in _attempts():
        cursor.execute(
            sql.SQL(
                "SELECT count(*) FROM {} WHERE state = ANY(%s) "
                "AND lease_token IS NOT NULL AND lease_expires_at > %s"
            ).format(table),
            [states, since],
        )
        count += cursor.fetchall()[0][0]
    if count:
        message = (
            f"Warning: {count} running job{'s' if count != 1 else ''}. Workers can retry "
            "final reports for up to five minutes. Longer pauses can cause jobs to run again."
        )
        if write:
            write(message)
        else:
            structlog.get_logger("iki").warning("workers.paused", jobs=count, detail=message)


def extend(cursor: ControlCursor, since: datetime) -> None:
    """Only attempts with time left at entry get that time back, on their original token."""
    for table, states in _attempts():
        cursor.execute(
            sql.SQL(
                "UPDATE {} SET lease_expires_at = lease_expires_at "
                "+ GREATEST(statement_timestamp() - %s, interval '0') "
                "WHERE state = ANY(%s) AND lease_token IS NOT NULL AND lease_expires_at > %s"
            ).format(table),
            [since, states, since],
        )


def synchronize(write: Callable[[str], None] | None = None) -> None:
    """Under the standby control lock, start once and resume at the last switch off."""
    mode, _ = DeploymentMode.objects.select_for_update().get_or_create(pk=1)
    paused = bool(mode.reason) or RecoverySession.objects.filter(ended_at__isnull=True).exists()
    if paused == (mode.worker_paused_at is not None):
        return
    with connection.cursor() as cursor:
        if mode.worker_paused_at is None:
            cursor.execute("SELECT clock_timestamp()")
            (since,) = cursor.fetchone()
            mode.worker_paused_at = since
            warn(cursor, since, write)
        else:
            extend(cursor, mode.worker_paused_at)
            mode.worker_paused_at = None
    mode.save(update_fields=["worker_paused_at"])

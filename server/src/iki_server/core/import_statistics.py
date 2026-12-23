"""Refresh the planner's estimates after bulk writes, outside their transaction (ADR 0056)."""

from __future__ import annotations

import time
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING

import structlog
from django.db import DatabaseError, connection, transaction

from iki_server.audit import log as audit
from iki_server.audit.models import Via
from iki_server.core import recovery_mode, standby_drain

if TYPE_CHECKING:
    from iki_server.bundles.models import BundleImport
    from iki_server.runs.models import ActionRun

logger = structlog.get_logger("iki.import_statistics")


def _counts() -> dict[int, tuple[int, float]] | None:
    """This backend's net inserts and the planner's last estimate by table."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                SELECT s.relid, s.n_tup_ins - s.n_tup_del, greatest(c.reltuples, 0)
                FROM pg_stat_xact_user_tables s JOIN pg_class c ON c.oid = s.relid
                WHERE s.schemaname = 'public' AND c.relkind = 'r' AND c.relpersistence = 'p'
                  AND (s.n_tup_ins > 0 OR s.n_tup_del > 0)
                  AND has_table_privilege(s.relid, 'INSERT')
                ORDER BY s.relid
            """)
            return {oid: (net, estimate) for oid, net, estimate in cursor.fetchall()}
    except DatabaseError:
        logger.exception("import_statistics_selection_failed")
        return None


def before_write() -> dict[int, int] | None:
    """Take the baseline in the same transaction as the write. The backend
    may still have unflushed counters from a previous transaction."""
    counts = _counts()
    return None if counts is None else {oid: net for oid, (net, _) in counts.items()}


def after_commit(
    targets: Sequence[ActionRun | BundleImport], before: dict[int, int] | None
) -> None:
    """Only the final commit can trigger analysis, including on inherited tables."""
    if before is None or not (counts := _counts()):
        return
    tables = [
        oid
        for oid, (net, estimate) in counts.items()
        if net - before.get(oid, 0) > 50 + 0.1 * estimate
    ]
    if tables:
        transaction.on_commit(partial(_refresh, tables, targets), robust=True)


def _admitted() -> bool:
    """Inside a background write window and a transaction. ANALYZE fires no write trigger."""
    with connection.cursor() as cursor:
        # A drain holds this lock until it ends. Skip optional work instead of
        # waiting for the drain while the task itself holds the mode fences.
        cursor.execute("SELECT pg_try_advisory_xact_lock_shared(%s)", [standby_drain.LOCK])
        if not cursor.fetchone()[0] or standby_drain.current():
            return False
        cursor.execute("""
            SELECT pg_is_in_recovery() OR current_setting('transaction_read_only')::boolean
                OR EXISTS (SELECT FROM pg_subscription WHERE subdbid =
                    (SELECT oid FROM pg_database WHERE datname = current_database()))
        """)
        return not cursor.fetchone()[0]


def _refresh(tables: list[int], targets: Sequence[ActionRun | BundleImport]) -> None:
    started = time.monotonic()
    failed = 0
    # Release each table and the drain lock before taking the next.
    with recovery_mode.background_writes() as (paused, read_only):
        if paused or read_only:
            return
        for oid in tables:
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    if not _admitted():
                        return
                    standby_drain.limit_lock_wait(cursor)
                    cursor.execute("SELECT public.iki_analyze_import(%s::regclass)", [oid])
            except DatabaseError:
                failed += 1
                logger.exception("import_statistics_failed", table_oid=oid)
        with transaction.atomic(), audit.using(audit.Context(via=Via.SYSTEM)):
            if not _admitted():
                return
            data = {
                "analyzed": len(tables) - failed,
                "failed": failed,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            }
            for target in targets:
                audit.record("import.statistics", target=target, project=target.project, data=data)

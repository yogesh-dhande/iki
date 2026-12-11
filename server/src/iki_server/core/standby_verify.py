"""Compare the source and recovery copy at one published commit."""

import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from uuid import UUID, uuid4

from django.db import DEFAULT_DB_ALIAS, connections
from pydantic import BaseModel
from pydantic.config import ConfigDict

from iki_server.core import cutover_data, fence, read_only, recovery_mode, standby_seed
from iki_server.core.recovery_authority import StandbyFailure


class Verification(BaseModel):
    model_config = ConfigDict(frozen=True)

    marker: UUID
    tables_checked: int
    differences: tuple[str, ...]
    failure: StandbyFailure | None = None


def wait_for_marker(marker: UUID, *, using: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    with connections[using].cursor() as cursor:
        while True:
            cursor.execute("SELECT 1 FROM iki_recovery_seed_marker WHERE id = %s", [marker])
            if cursor.fetchone() is not None:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("The standby has not applied the recovery marker.")
            time.sleep(min(0.25, remaining))


@contextmanager
def matching_snapshots(standby: str, *, apply_timeout: float, scan_timeout: int) -> Iterator[UUID]:
    """Keep both MVCC snapshots open after releasing the write and dispatch fence."""
    if standby == DEFAULT_DB_ALIAS:
        raise ValueError("Use separate source and standby connections.")
    if any(not connections[alias].get_autocommit() for alias in (DEFAULT_DB_ALIAS, standby)):
        raise ValueError("Verification needs independent transactions on both databases.")
    marker = uuid4()
    with ExitStack() as snapshots:
        with fence.background(recovery_mode.LOCK, read_only.LOCK, exclusive=True):
            standby_seed.write_marker(marker)
            wait_for_marker(marker, using=standby, timeout=apply_timeout)
            snapshots.enter_context(cutover_data.read_snapshot(scan_timeout, using=standby))
            snapshots.enter_context(cutover_data.read_snapshot(scan_timeout))
        yield marker


def _relations(using: str, publication: str | None) -> tuple[dict[str, int], bool]:
    with connections[using].cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname, c.oid
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relpersistence = 'p'
            AND (%s::text IS NULL OR EXISTS (
                SELECT FROM pg_publication_tables p WHERE p.pubname = %s
                  AND p.schemaname = n.nspname AND p.tablename = c.relname
            ))
            """,
            [publication, publication],
        )
        tables = dict(cursor.fetchall())
        cursor.execute(
            "SELECT EXISTS (SELECT FROM pg_cast "
            "WHERE castsource = 'pg_catalog.varchar'::regtype "
            "AND casttarget = 'pg_catalog.text'::regtype AND castmethod = 'b' AND castfunc = 0)"
        )
        cast = cursor.fetchone()[0]
    return tables, cast


def compare(marker: UUID, standby: str, publication: str) -> Verification:
    """Check the published rows using ADR 0354's logical-state evidence."""
    source, source_cast = _relations(DEFAULT_DB_ALIAS, publication)
    target, target_cast = _relations(standby, None)
    if not source:
        raise ValueError("The source publication is missing or empty.")
    differences = []
    missing = source.keys() - target.keys()
    schema_differs = False
    for name, oid in sorted(source.items()):
        if name in missing:
            differences.append(name)
            continue
        left = cutover_data.table_evidence(name, oid, binary_text_cast=source_cast)
        right = cutover_data.table_evidence(
            name, target[name], binary_text_cast=target_cast, using=standby
        )
        if left != right:
            differences.append(name)
            schema_differs |= left.definition != right.definition
    failure: StandbyFailure | None = None
    if missing:
        failure = "standby_relation_missing"
    elif schema_differs:
        failure = "standby_schema_mismatch"
    return Verification(
        marker=marker, tables_checked=len(source), differences=tuple(differences), failure=failure
    )

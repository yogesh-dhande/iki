"""Preserve sequence allocations that do not travel with native logical replication."""

import re
from dataclasses import dataclass

from django.db import connection
from django.utils import timezone
from psycopg import sql

from iki_server.core import read_only, standby_drain
from iki_server.core.models import RecoveryHeartbeat
from iki_server.core.standby_publisher import LOCAL_TABLES
from iki_server.entities import hrids, registry
from iki_server.runs import models as runs


@dataclass(frozen=True)
class Sequence:
    name: str
    table: str
    column: str
    increment: int
    ceiling: int
    start: int
    prefix: str | None = None


def _hrid_sequences() -> dict[str, tuple[str, str]]:
    sequences = {
        runs.HRID_SEQUENCE: ("iki_action_run", runs.HRID_PREFIX),
        runs.BATCH_HRID_SEQUENCE: ("iki_run_batch", runs.BATCH_HRID_PREFIX),
        runs.WORKFLOW_HRID_SEQUENCE: ("iki_workflow_run", runs.WORKFLOW_HRID_PREFIX),
        runs.SETUP_HRID_SEQUENCE: ("iki_setup_build", runs.SETUP_HRID_PREFIX),
    }
    for kind in registry.types().values():
        if prefix := kind.numbering_prefix:
            sequences[hrids.sequence_name(prefix)] = ("iki_entity", prefix)
    return sequences


def inventory() -> list[Sequence]:
    # Use the catalog binding of an identity or OWNED BY sequence. Reject sequences
    # with other recorded default users, including a separate column on the same table.
    known_hrids = _hrid_sequences()
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT c.relname, t.relname, a.attname, s.seqincrement, s.seqmax, s.seqstart,
                   s.seqcycle,
                   EXISTS(
                      SELECT FROM pg_depend u JOIN pg_attrdef f ON f.oid = u.objid
                      WHERE u.classid = 'pg_attrdef'::regclass
                        AND u.refclassid = 'pg_class'::regclass AND u.refobjid = c.oid
                        AND (f.adrelid, f.adnum) IS DISTINCT FROM (t.oid, a.attnum)
                   )
            FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_depend d ON d.objid = c.oid
                AND d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
                AND d.deptype IN ('a', 'i')
            LEFT JOIN pg_class t ON t.oid = d.refobjid
            LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
            WHERE n.nspname = 'public'
            ORDER BY c.relname
        """)
        sequences = []
        for name, table, column, increment, ceiling, start, cycles, shared in cursor.fetchall():
            if table in LOCAL_TABLES:
                continue
            prefix = None
            if table is None and name in known_hrids:
                table, prefix = known_hrids[name]
                column = "hrid"
            if not table or not column or increment <= 0 or cycles or shared:
                raise ValueError(
                    f"Sequence public.{name} has no supported unique allocation owner."
                )
            sequences.append(Sequence(name, table, column, increment, ceiling, start, prefix))
    return sequences


def heartbeat() -> None:
    """Publish source time and the globally allocated sequence cache high-water marks."""
    with read_only.write_window() as reason:
        standby_drain.lock_control(shared=True)
        if not reason and standby_drain.current() is None:
            publish_watermark()


def publish_watermark() -> None:
    with connection.cursor() as cursor:
        # pg_sequence_last_value is NULL for a sequence that has never been used.
        values = {}
        for sequence in inventory():
            cursor.execute(
                "SELECT pg_sequence_last_value(%s::regclass)", [_qualified(sequence.name)]
            )
            used = cursor.fetchone()[0]
            if used is not None:
                values[sequence.name] = used
        RecoveryHeartbeat.objects.update_or_create(
            pk=1, defaults={"recorded_at": timezone.now(), "sequences": values}
        )


def _qualified(name: str) -> str:
    return sql.Identifier("public", name).as_string()


def restore_watermark() -> None:
    """Prepare a detached database to issue IDs without reusing recorded allocations."""
    report = RecoveryHeartbeat.objects.get(pk=1)
    with connection.cursor() as cursor:
        for seq in inventory():
            if seq.prefix is None:
                cursor.execute(
                    sql.SQL("SELECT max({}) FROM {}").format(
                        sql.Identifier(seq.column), sql.Identifier("public", seq.table)
                    )
                )
            else:
                cursor.execute(
                    sql.SQL("SELECT max(substring(hrid from %s)::bigint) FROM {}").format(
                        sql.Identifier("public", seq.table)
                    ),
                    [rf"^{re.escape(seq.prefix)}-([0-9]{{1,18}})$"],
                )
            surviving = cursor.fetchone()[0]
            cursor.execute(
                sql.SQL("SELECT last_value, is_called FROM {}").format(
                    sql.Identifier("public", seq.name)
                )
            )
            current, called = cursor.fetchone()
            next_value = current + seq.increment if called else current
            reserved = report.sequences.get(seq.name)
            required = max(
                (value + seq.increment for value in (surviving, reserved) if value is not None),
                default=seq.start,
            )
            if max(next_value, required) > seq.ceiling:
                raise ValueError(f"Sequence public.{seq.name} cannot allocate beyond its cutoff.")
            if required > next_value:
                cursor.execute(
                    "SELECT setval(%s::regclass, %s, false)", [_qualified(seq.name), required]
                )

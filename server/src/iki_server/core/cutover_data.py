"""PostgreSQL state that must survive a database-scoped copy."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Annotated, Any, cast

from django.db import DEFAULT_DB_ALIAS, connection, connections
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field

from iki_server.core import cutover_schema, read_only, recovery_mode, standby_drain
from iki_server.core.models import UsageJournal, UsagePage
from iki_server.core.snapshots import snapshot
from iki_server.usage import journal

if TYPE_CHECKING:
    from django.db.backends.postgresql.base import DatabaseWrapper


class CutoverError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TableEvidence(EvidenceModel):
    rows: int
    sha256: Digest
    definition: Digest


class SequenceEvidence(EvidenceModel):
    last_value: int
    is_called: bool
    definition: Digest


class JournalEvidence(EvidenceModel):
    deployment_id: str
    final_cursor: str
    pages: int
    first_page: Digest
    final_page: Digest


class DatabaseState(EvidenceModel):
    tables: dict[str, TableEvidence]
    sequences: dict[str, SequenceEvidence]
    functions: Digest
    views: Digest
    usage: JournalEvidence


def digest(value: Any) -> str:  # noqa: ANN401 - JSON evidence and database catalog tuples
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@contextmanager
def read_snapshot(timeout: int, *, using: str = DEFAULT_DB_ALIAS) -> Iterator[None]:
    with snapshot(using), connections[using].cursor() as cursor:
        cursor.execute(
            "SELECT set_config('statement_timeout', %s, true), "
            "set_config('lock_timeout', '5s', true)",
            [f"{timeout}s"],
        )
        cursor.execute(
            "SELECT set_config('transaction_timeout', %s, true) "
            "WHERE current_setting('server_version_num')::integer >= 170000",
            [f"{timeout}s"],
        )
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")
        cursor.execute("SET LOCAL DateStyle = 'ISO, YMD'")
        cursor.execute("SET LOCAL IntervalStyle = 'iso_8601'")
        cursor.execute("SET LOCAL bytea_output = 'hex'")
        cursor.execute("SET LOCAL extra_float_digits = 3")
        cursor.execute("SET LOCAL standard_conforming_strings = on")
        cursor.execute("SET LOCAL search_path = pg_catalog, public")
        cursor.execute("SET LOCAL row_security = off")
        yield


def require_fence(*, isolated: bool = True) -> None:
    """Check the durable database fence and, during copying, the scoped writer drain."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_is_in_recovery(), current_setting('default_transaction_read_only'), "
            "EXISTS (SELECT 1 FROM pg_db_role_setting s "
            "JOIN pg_database d ON d.oid = s.setdatabase "
            "WHERE d.datname = current_database() AND s.setrole = 0 "
            "AND 'default_transaction_read_only=on' = ANY(s.setconfig))"
        )
        replica, session_read_only, database_read_only = cursor.fetchone()
        if replica:
            raise CutoverError("not_primary", "Connect directly to the primary for this database.")
        if session_read_only != "on" or not database_read_only:
            raise CutoverError(
                "database_not_fenced",
                "Set the database's default_transaction_read_only to on and reconnect.",
            )
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_prepared_xacts WHERE database = current_database())"
        )
        if cursor.fetchone()[0]:
            raise CutoverError(
                "prepared_transactions", "Resolve this database's prepared transactions first."
            )
        if isolated:
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            # PostgreSQL 17/18 hide backend_type from the owner for other roles.
            # A connected client still has a visible login OID. Only a hidden
            # worker without a session user can pass on that basis (ADR 0353).
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity a "
                "WHERE a.datname = current_database() AND a.pid <> pg_backend_pid() "
                "AND a.backend_type IS DISTINCT FROM 'autovacuum worker' "
                "AND NOT (a.backend_type IS NULL AND a.usesysid IS NULL) "
                "AND (a.backend_type IS DISTINCT FROM 'walsender' OR NOT EXISTS ("
                "SELECT 1 FROM pg_stat_replication r WHERE r.pid = a.pid "
                "AND r.state IN ('catchup', 'streaming')))"
            )
            if count := cursor.fetchone()[0]:
                raise CutoverError(
                    "sessions_active",
                    f"Drain the {count} other session(s) on this database and retry.",
                )
    if not (read_only.reason() and recovery_mode.active()):
        raise CutoverError(
            "deployment_not_paused", "Enable audited read-only mode and recovery mode first."
        )


def _definition(oid: int, *, binary_text_cast: bool, using: str = DEFAULT_DB_ALIAS) -> str:
    with connections[using].cursor() as cursor:
        cursor.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, "
            "a.attidentity, a.attgenerated, pg_get_expr(d.adbin, a.attrelid), "
            "cn.nspname, c.collname FROM pg_attribute a "
            "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
            "LEFT JOIN pg_collation c ON c.oid = a.attcollation "
            "LEFT JOIN pg_namespace cn ON cn.oid = c.collnamespace "
            "WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum",
            [oid],
        )
        columns = cursor.fetchall()
        cursor.execute(
            "SELECT conname, contype, convalidated, pg_get_constraintdef(oid) FROM pg_constraint "
            'WHERE conrelid = %s ORDER BY conname COLLATE "C"',
            [oid],
        )
        constraints = [
            (
                name,
                kind,
                validated,
                cutover_schema.predicate(definition)
                if kind == "c" and binary_text_cast
                else definition,
            )
            for name, kind, validated, definition in cursor.fetchall()
        ]
        cursor.execute(
            'SELECT pg_get_indexdef(indexrelid) COLLATE "C" AS definition, indisvalid, '
            "pg_get_expr(indpred, indrelid) FROM pg_index WHERE indrelid = %s "
            "ORDER BY definition",
            [oid],
        )
        indexes = []
        for definition, valid, predicate in cursor.fetchall():
            if (
                binary_text_cast
                and predicate is not None
                and definition.endswith(f" WHERE {predicate}")
            ):
                definition = definition.removesuffix(predicate) + cutover_schema.predicate(
                    predicate
                )
            indexes.append((definition, valid))
        # The standby guard is an operational fence. A snapshot taken while it is
        # armed must still compare all of the tables' durable application triggers.
        cursor.execute(
            "SELECT pg_get_triggerdef(t.oid), t.tgenabled, t.tgqual IS NOT NULL "
            "FROM pg_trigger t JOIN pg_proc f ON f.oid = t.tgfoid "
            "JOIN pg_namespace n ON n.oid = f.pronamespace "
            "WHERE t.tgrelid = %s AND NOT t.tgisinternal "
            "AND NOT (n.nspname = 'public' AND f.proname = %s AND f.pronargs = 0 "
            "AND t.tgname = ANY(%s)) "
            'ORDER BY t.tgname COLLATE "C"',
            [oid, standby_drain.FUNCTION_NAME, list(standby_drain.TRIGGERS)],
        )
        triggers = [
            (
                cutover_schema.predicate(definition)
                if has_predicate and binary_text_cast
                else definition,
                enabled,
            )
            for definition, enabled, has_predicate in cursor.fetchall()
        ]
        cursor.execute(
            "SELECT relkind, relrowsecurity, relforcerowsecurity, pg_get_expr(relpartbound, oid), "
            "pg_get_partkeydef(oid) FROM pg_class WHERE oid = %s",
            [oid],
        )
        relation = cursor.fetchone()
    return digest([binary_text_cast, columns, constraints, indexes, triggers, relation])


def table_evidence(
    name: str, oid: int, *, binary_text_cast: bool, using: str = DEFAULT_DB_ALIAS
) -> TableEvidence:
    # Sorting composite output pairs each SQL NULL with its field and keeps row order,
    # collation and tuple identifiers out of the comparison.
    hasher = hashlib.sha256()
    rows = 0
    postgres = cast("DatabaseWrapper", connections[using])
    with postgres.chunked_cursor() as cursor:
        cursor.execute(
            sql.SQL('SELECT ROW(item.*)::text COLLATE "C" FROM ONLY {} AS item ORDER BY 1')
            .format(sql.Identifier("public", name))
            .as_string()
        )
        while batch := cursor.fetchmany(1024):
            for (row,) in batch:
                encoded = row.encode("utf-8")
                hasher.update(len(encoded).to_bytes(8, "big"))
                hasher.update(encoded)
            rows += len(batch)
    return TableEvidence(
        rows=rows,
        sha256=hasher.hexdigest(),
        definition=_definition(oid, binary_text_cast=binary_text_cast, using=using),
    )


def _sequence(name: str, oid: int) -> SequenceEvidence:
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("SELECT last_value, is_called FROM {}")
            .format(
                sql.Identifier("public", name),
            )
            .as_string(),
        )
        last_value, is_called = cursor.fetchone()
        cursor.execute(
            "SELECT format_type(seqtypid, NULL), seqstart, seqincrement, seqmax, "
            "seqmin, seqcache, seqcycle FROM pg_sequence WHERE seqrelid = %s",
            [oid],
        )
        parameters = cursor.fetchone()
        cursor.execute(
            "SELECT n.nspname, t.relname, a.attname FROM pg_depend d "
            "JOIN pg_class t ON t.oid = d.refobjid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid "
            "WHERE d.classid = 'pg_class'::regclass AND d.objid = %s "
            "AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')",
            [oid],
        )
        definition = digest([parameters, cursor.fetchone()])
    return SequenceEvidence(last_value=last_value, is_called=is_called, definition=definition)


def usage() -> JournalEvidence:
    try:
        stream = UsageJournal.objects.get(pk=1)
        successors = dict(UsagePage.objects.values_list("previous", "cursor"))
        cursor = ""
        for _ in successors:
            if cursor not in successors:
                raise journal.CursorUnavailable()
            cursor = successors[cursor]
        if cursor != stream.tail or cursor in successors:
            raise journal.CursorUnavailable()
        first = journal.read()
        terminal = journal.read(stream.tail)
        if stream.tail:
            last = UsagePage.objects.get(pk=stream.tail)
            final = journal.read(last.previous)
            if final["next_cursor"] != stream.tail or not final["records"]:
                raise journal.CursorUnavailable()
        else:
            final = first
        if terminal["records"] or terminal["next_cursor"] != stream.tail:
            raise journal.CursorUnavailable()
    except (UsageJournal.DoesNotExist, UsagePage.DoesNotExist, journal.CursorUnavailable) as error:
        raise CutoverError(
            "usage_cursor_unavailable",
            "The saved usage journal cannot replay its final cursor.",
        ) from error
    return JournalEvidence(
        deployment_id=str(stream.deployment_id),
        final_cursor=stream.tail,
        pages=len(successors),
        first_page=digest(first),
        final_page=digest(final),
    )


def capture() -> DatabaseState:
    """Compare only this database. Always call within a repeatable-read snapshot."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname, c.oid, c.relkind, c.relpersistence FROM pg_class c "
            "JOIN pg_namespace n ON c.relnamespace = n.oid WHERE n.nspname = 'public' "
            "AND c.relkind IN ('r', 'p', 'S', 'f', 'm') ORDER BY c.relname COLLATE \"C\""
        )
        relations = cursor.fetchall()
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_cast "
            "WHERE castsource = 'pg_catalog.varchar'::regtype "
            "AND casttarget = 'pg_catalog.text'::regtype AND castmethod = 'b' AND castfunc = 0)"
        )
        (binary_text_cast,) = cursor.fetchone()
        cursor.execute(
            'SELECT pg_get_functiondef(p.oid) COLLATE "C" AS definition FROM pg_proc p '
            "JOIN pg_namespace n ON p.pronamespace = n.oid WHERE n.nspname = 'public' "
            "AND p.prokind IN ('f', 'p', 'w') ORDER BY definition"
        )
        functions = digest(cursor.fetchall())
        cursor.execute(
            "SELECT n.nspname, c.relname, pg_get_viewdef(c.oid), c.reloptions "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname IN ('public', 'iki_views') AND c.relkind = 'v' "
            'ORDER BY n.nspname COLLATE "C", c.relname COLLATE "C"'
        )
        views = digest(cursor.fetchall())
    tables, sequences = {}, {}
    for name, oid, kind, persistence in relations:
        if persistence == "u" and (name, kind) in {
            ("iki_rate_limit", "r"),
            ("iki_rate_limit_id_seq", "S"),
        }:
            continue  # transient rate limit counters are deliberately reset by a copy
        if kind in {"f", "m"} or persistence != "p":
            raise CutoverError(
                "unsupported_relation",
                f"Cutover cannot verify the data of public.{name}.",
            )
        if kind == "S":
            sequences[name] = _sequence(name, oid)
        else:
            tables[name] = table_evidence(name, oid, binary_text_cast=binary_text_cast)
    return DatabaseState(
        tables=tables, sequences=sequences, functions=functions, views=views, usage=usage()
    )


def require_read_only_role() -> None:
    """The preview web process uses a credential without durable write privileges."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH roles AS (
                SELECT oid, rolsuper, rolcreaterole, rolreplication FROM pg_roles
                WHERE pg_has_role(current_user, oid, 'MEMBER')
            ), namespaces AS (
                SELECT oid FROM pg_namespace WHERE nspname IN ('public', 'iki_views')
            )
            SELECT EXISTS (
                SELECT 1 FROM roles r
                WHERE r.rolsuper OR r.rolcreaterole OR r.rolreplication
                OR has_database_privilege(r.oid, current_database(), 'CREATE')
                OR EXISTS (
                    SELECT 1 FROM namespaces n WHERE has_schema_privilege(r.oid, n.oid, 'CREATE')
                )
                OR EXISTS (
                    SELECT 1 FROM pg_class c JOIN namespaces n ON n.oid = c.relnamespace
                    WHERE c.relowner = r.oid OR (
                        c.relkind = 'S' AND has_sequence_privilege(r.oid, c.oid, 'USAGE, UPDATE')
                    ) OR (
                        c.relkind IN ('r', 'p', 'v', 'm', 'f') AND (
                            has_table_privilege(r.oid, c.oid, 'DELETE, TRUNCATE, TRIGGER')
                            OR has_any_column_privilege(r.oid, c.oid, 'INSERT, UPDATE, REFERENCES')
                        )
                    )
                )
                OR EXISTS (
                    SELECT 1 FROM pg_proc p JOIN namespaces n ON n.oid = p.pronamespace
                    WHERE p.prosecdef AND has_function_privilege(r.oid, p.oid, 'EXECUTE')
                )
            )
            """
        )
        if cursor.fetchone()[0]:
            raise CutoverError(
                "web_role_can_write",
                "Reconnect the web pods with a separate SELECT-only role for this database.",
            )

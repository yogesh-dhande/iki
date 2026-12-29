"""PostgreSQL's owner-installed write guard for a published standby source."""

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, cast

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.utils import CursorWrapper
from psycopg import Connection, Cursor, Error, connect, sql
from psycopg.conninfo import make_conninfo

LOCK = 0x494B49535444524E
READ_ONLY = "IK001"
RECOVERY = "IK002"
FUNCTION_NAME = "iki_standby_write_guard"
FUNCTION = f"public.{FUNCTION_NAME}()"
_WRITE_TRIGGER = FUNCTION_NAME
_TRUNCATE_TRIGGER = "iki_standby_truncate_guard"
TRIGGERS = (_WRITE_TRIGGER, _TRUNCATE_TRIGGER)

type Relation = tuple[str, str]
type ControlCursor = CursorWrapper | Cursor[tuple[Any, ...]]


@dataclass(frozen=True)
class Refusal:
    reason: str
    recovery: bool = False


def refusal(error: BaseException) -> Refusal | None:
    cause: BaseException | None = error
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, Error) and cause.sqlstate in (READ_ONLY, RECOVERY):
            return Refusal(
                cause.diag.message_primary or "The deployment is draining writes.",
                recovery=cause.sqlstate == RECOVERY,
            )
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return None


def _installed(cursor: ControlCursor) -> Refusal | None:
    cursor.execute("SELECT obj_description(to_regprocedure(%s), 'pg_proc')", [FUNCTION])
    (comment,) = cursor.fetchall()[0]
    if comment is None:
        return None
    state = json.loads(comment)
    return Refusal(state["reason"], recovery=state["recovery"])


def current(*, using: str = DEFAULT_DB_ALIAS) -> Refusal | None:
    with connections[using].cursor() as cursor:
        return _installed(cursor)


def limit_lock_wait(cursor: ControlCursor) -> None:
    """Bound each lock wait to five seconds without loosening a shorter policy."""
    # pg_settings reports lock_timeout in milliseconds. Zero means unlimited.
    cursor.execute("""
        SELECT set_config('lock_timeout', least(nullif(setting::int, 0), 5000)::text, true)
        FROM pg_settings WHERE name = 'lock_timeout'
    """)


def lock_control(*, using: str = DEFAULT_DB_ALIAS, shared: bool = False) -> None:
    """Serialize controller transactions. The app's writes are governed by triggers."""
    name = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    with connections[using].cursor() as cursor:
        cursor.execute(sql.SQL("SELECT {}(%s)").format(sql.Identifier(name)), [LOCK])


def _tables(cursor: ControlCursor) -> dict[Relation, int]:
    cursor.execute("""
        WITH published AS (
            SELECT DISTINCT c.oid, n.nspname, c.relname
            FROM pg_publication_tables p
            JOIN pg_namespace n ON n.nspname = p.schemaname
            JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = p.tablename
        )
        SELECT p.nspname, p.relname, p.oid FROM published p
        WHERE NOT EXISTS (
            SELECT FROM pg_partition_ancestors(p.oid) AS ancestor(oid)
            JOIN published parent ON parent.oid = ancestor.oid
            WHERE parent.oid <> p.oid
        )
        ORDER BY p.nspname, p.relname
    """)
    return {(schema, name): oid for schema, name, oid in cursor.fetchall()}


def _guarded(cursor: ControlCursor) -> dict[Relation, set[str]]:
    cursor.execute(
        """
        SELECT n.nspname, c.relname, t.tgname
        FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE t.tgfoid = to_regprocedure(%s) AND t.tgparentid = 0
        ORDER BY n.nspname, c.relname, t.tgname
    """,
        [FUNCTION],
    )
    found: dict[Relation, set[str]] = {}
    for schema, table, name in cursor.fetchall():
        found.setdefault((schema, table), set()).add(name)
    return found


def _check_application(cursor: ControlCursor, table_oids: list[int]) -> str:
    url = os.environ.get("IKI_APP_DATABASE_URL")
    if not url:
        raise ValueError("Supply the deployment's app database connection in IKI_APP_DATABASE_URL.")
    cursor.execute(
        """
        SELECT session_user, current_database(), pg_postmaster_start_time(), ARRAY(
            SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c
            WHERE c.oid = ANY(%s::oid[]) OR c.oid IN (
                SELECT tree.relid FROM unnest(%s::oid[]) root(oid)
                CROSS JOIN LATERAL pg_partition_tree(root.oid) tree
            )
        )
        """,
        [table_oids, table_oids],
    )
    owner, name, started, table_owners = cursor.fetchall()[0]
    # Use the same transport policy as the owner connection, including the pinned CA.
    transport = cursor.connection.info.get_parameters()
    options = {
        key: value
        for key, value in transport.items()
        if key in {"sslmode", "sslrootcert", "channel_binding", "connect_timeout"}
    }
    options.setdefault("connect_timeout", "5")
    try:
        with connect(make_conninfo(url, **options), autocommit=True) as application:
            row = application.execute(
                """
                SELECT current_database(), pg_postmaster_start_time(), pg_is_in_recovery(),
                       EXISTS (SELECT FROM unnest(%s::name[]) AS owners(role)
                               WHERE pg_has_role(session_user, role, 'MEMBER'))
                """,
                [[owner, *table_owners]],
            ).fetchone()
    except Error:
        raise ValueError("Could not verify the app database login for the standby drain.") from None
    if row is None or row[:3] != (name, started, False):
        raise ValueError("The app and owner database connections must reach the same primary.")
    if row[3]:
        raise ValueError(
            "The app database login must be separate from the owner and cannot be a member "
            "of the owner or a published table's owner. Configure a least-privileged app login."
        )
    return str(owner)


def _install(cursor: ControlCursor, state: Refusal) -> bool:
    tables = _tables(cursor)
    guarded = _guarded(cursor)
    if not tables and not guarded:
        return False

    limit_lock_wait(cursor)
    table_oids = list(tables.values())
    owner = _check_application(cursor, table_oids)
    armed_at = _armed_at(cursor)
    body = sql.SQL("""
        BEGIN
            IF session_user <> {}::name THEN
                RAISE EXCEPTION USING ERRCODE = {}, MESSAGE = {};
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
    """).format(
        sql.Literal(owner),
        sql.Literal(RECOVERY if state.recovery else READ_ONLY),
        sql.Literal(state.reason),
    )
    # The login is tested even inside an owner-executing routine. A connection
    # admitted before the drain cannot escape it through an older MVCC snapshot.
    raw_body = body.as_string(cursor.connection)
    cursor.execute(
        sql.SQL(
            "CREATE OR REPLACE FUNCTION public.iki_standby_write_guard() RETURNS trigger"
            " LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS {}"
        ).format(sql.Literal(raw_body))
    )
    cursor.execute("REVOKE ALL ON FUNCTION public.iki_standby_write_guard() FROM PUBLIC")
    cursor.execute("SELECT clock_timestamp(), pg_postmaster_start_time()")
    now, postmaster_started_at = cursor.fetchall()[0]
    state_comment = {
        **asdict(state),
        "armed_at": (armed_at or now).isoformat(),
        "postmaster_started_at": postmaster_started_at.isoformat(),
    }
    cursor.execute(
        sql.SQL("COMMENT ON FUNCTION public.iki_standby_write_guard() IS {}").format(
            sql.Literal(json.dumps(state_comment))
        )
    )
    missing = [table for table in tables if _WRITE_TRIGGER not in guarded.get(table, ())]
    if missing:
        cursor.execute(
            sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(
                sql.SQL(", ").join(sql.Identifier(*table) for table in missing)
            )
        )
    for table in missing:
        cursor.execute(
            sql.SQL(
                "CREATE TRIGGER iki_standby_write_guard BEFORE INSERT OR UPDATE OR DELETE ON {}"
                " FOR EACH ROW EXECUTE FUNCTION public.iki_standby_write_guard()"
            ).format(sql.Identifier(*table))
        )

    # Row guards follow partitions automatically. TRUNCATE fires statement
    # triggers only, including when an individual partition is named directly.
    cursor.execute(
        """
        SELECT DISTINCT n.nspname, c.relname
        FROM unnest(%s::oid[]) root(oid)
        CROSS JOIN LATERAL pg_partition_tree(root.oid) tree
        JOIN pg_class c ON c.oid = tree.relid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        """,
        [table_oids],
    )
    partitions = {(schema, name) for schema, name in cursor.fetchall()}
    for table in sorted(set(tables) | partitions):
        if _TRUNCATE_TRIGGER not in guarded.get(table, ()):
            cursor.execute(
                sql.SQL(
                    "CREATE TRIGGER iki_standby_truncate_guard BEFORE TRUNCATE ON {}"
                    " FOR EACH STATEMENT EXECUTE FUNCTION public.iki_standby_write_guard()"
                ).format(sql.Identifier(*table))
            )
    return True


# A physical seed can carry the trigger for weeks. Only a guard on this
# postmaster can pause a lease on the source.
_ARMED_AT = """
    SELECT CASE WHEN (state->>'postmaster_started_at')::timestamptz = pg_postmaster_start_time()
                THEN (state->>'armed_at')::timestamptz END
    FROM (SELECT obj_description(to_regprocedure(%s), 'pg_proc')::jsonb AS state) installed
"""


def _armed_at(cursor: ControlCursor) -> datetime | None:
    cursor.execute(_ARMED_AT, [FUNCTION])
    (armed_at,) = cursor.fetchall()[0]
    return cast(datetime | None, armed_at)


def watch_time() -> datetime:
    """Sample before reading jobs. A watch crossing reopening can then see only
    the frozen clock or the extended leases. Reports always check the actual expiry."""
    with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "SELECT COALESCE((SELECT worker_paused_at FROM public.iki_deployment_mode "
                "WHERE id = 1), ({}), statement_timestamp())"
            ).format(sql.SQL(_ARMED_AT)),
            [FUNCTION],
        )
        return cast(datetime, cursor.fetchone()[0])


def _remove(cursor: ControlCursor, *, temporary: bool = False) -> None:
    limit_lock_wait(cursor)
    if (armed_at := _armed_at(cursor)) is not None:
        if temporary:
            # Persistent modes already compensate jobs on their last switch off.
            from iki_server.core import worker_leases

            worker_leases.extend(cursor, armed_at)
        cursor.execute("SELECT to_regclass('public.iki_task') IS NOT NULL")
        if cursor.fetchall()[0][0]:
            # Lease renewals were fenced. Give attempts that entered with a live
            # lease their remaining time back before any recovery sweep can run.
            cursor.execute(
                "UPDATE public.iki_task SET lease_expires_at = lease_expires_at "
                "+ (clock_timestamp() - %s) WHERE status = 'RUNNING' AND lease_expires_at >= %s",
                [armed_at, armed_at],
            )
    for table, names in _guarded(cursor).items():
        for name in sorted(names):
            cursor.execute(
                sql.SQL("DROP TRIGGER {} ON {}").format(
                    sql.Identifier(name), sql.Identifier(*table)
                )
            )
    cursor.execute("DROP FUNCTION IF EXISTS public.iki_standby_write_guard()")


def synchronize(state: Refusal | None, *, using: str = DEFAULT_DB_ALIAS) -> None:
    """Update the guard in the same transaction as a persistent mode change."""
    database = connections[using]
    if database.get_autocommit():
        raise ValueError("Change the deployment mode and its write guard together.")
    lock_control(using=using)
    with database.cursor() as cursor:
        previous = _installed(cursor)
        if state is not None and state != previous:
            _install(cursor, state)
        elif state is None and previous is not None:
            _remove(cursor)


def synchronize_modes() -> None:
    """Reflect the durable source or restored-copy mode without weakening another pause."""
    from iki_server.core import read_only, recovery_mode

    if why := read_only.reason():
        state = Refusal(why)
    elif session := recovery_mode.active():
        state = Refusal(session.reason, recovery=True)
    else:
        state = None
    synchronize(state)


def refresh(*, using: str = DEFAULT_DB_ALIAS) -> None:
    """Cover newly published tables before the publication change commits."""
    with connections[using].cursor() as cursor:
        if state := _installed(cursor):
            _install(cursor, state)


@contextmanager
def _controller(using: str) -> Iterator[Connection[tuple[Any, ...]]]:
    # Verification leaves the source snapshot open after reopening writes.
    # Its read-only transaction cannot change the guard.
    options = connections[using].get_connection_params()
    with connect(**options, autocommit=True) as database:
        with database.cursor() as cursor:
            cursor.execute("SET lock_timeout = '5s'")
            cursor.execute("SELECT pg_advisory_lock(%s)", [LOCK])
        yield database


@contextmanager
def window(reason: str, *, using: str = DEFAULT_DB_ALIAS) -> Iterator[None]:
    """Hold an owner-controlled brief drain, preserving a pre-existing mode fence."""
    with _controller(using) as database:
        with database.transaction(), database.cursor() as cursor:
            previous = _installed(cursor)
            if not _install(cursor, previous or Refusal(reason)):
                raise ValueError("Configure a source publication before draining writes.")
            # A move can already have paused the job clock without a publication guard.
            cursor.execute(
                "SELECT EXISTS (SELECT FROM public.iki_deployment_mode "
                "WHERE id = 1 AND worker_paused_at IS NOT NULL)"
            )
            paused = cursor.fetchall()[0][0]
            if previous is None and not paused and (since := _armed_at(cursor)) is not None:
                from iki_server.core import worker_leases

                worker_leases.warn(cursor, since)
        try:
            yield
        finally:
            if previous is None:
                with database.transaction(), database.cursor() as cursor:
                    _remove(cursor, temporary=not paused)

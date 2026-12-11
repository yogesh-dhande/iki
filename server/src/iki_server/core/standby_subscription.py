"""Seed or detach the native subscription under recovery database credentials."""

import secrets
import time
from collections.abc import Callable
from pathlib import PurePosixPath
from uuid import UUID

from django.db import DEFAULT_DB_ALIAS, connections, transaction
from psycopg import Cursor, Error, sql
from psycopg.conninfo import make_conninfo

from iki_server.core import standby_transport
from iki_server.core.recovery_standby import pg_lsn

# The private cross-Region probes proved the managed CA cannot verify the publisher.
_MANAGED_WITHOUT_CA = {"aws", "gcp"}
_CA_UNAVAILABLE = "IK001"


def create_seed(
    subscription: str,
    *,
    slot: str,
    publication: str,
    conninfo: str,
    ca_sha256: str,
    provider: str | None = None,
    worker_ca: str | None = None,
    worker_addr: str | None = None,
    worker_port: str | None = None,
    using: str = DEFAULT_DB_ALIAS,
) -> str:
    """Create the disabled subscription after proving publisher authentication."""
    return _select_transport(
        conninfo,
        ca_sha256,
        provider,
        worker_ca,
        worker_addr,
        worker_port,
        using,
        lambda selected: _install(subscription, slot, publication, selected, using),
    )


def rotate_publisher(
    subscription: str,
    *,
    slot: str,
    publication: str,
    conninfo: str,
    ca_sha256: str,
    provider: str | None = None,
    worker_ca: str | None = None,
    worker_addr: str | None = None,
    worker_port: str | None = None,
    using: str = DEFAULT_DB_ALIAS,
) -> str:
    """Prove the replacement login before changing the existing subscriber's connection."""
    probe = f"iki_publisher_probe_{secrets.token_hex(8)}"

    def update(selected: str) -> None:
        with transaction.atomic(using=using):
            _install(probe, slot, publication, selected, using)
            with connections[using].cursor() as cursor:
                cursor.execute(
                    sql.SQL("ALTER SUBSCRIPTION {} SET (slot_name = NONE)").format(
                        sql.Identifier(probe)
                    )
                )
                cursor.execute(sql.SQL("DROP SUBSCRIPTION {}").format(sql.Identifier(probe)))
            with Cursor(connections[using].connection) as cursor:
                _suppress_conninfo_logging(cursor)
                cursor.execute(
                    "SELECT set_config('iki.recovery_seed_name', %s, true)", [subscription]
                )
                cursor.execute(
                    "SELECT set_config('iki.recovery_seed_conninfo', %s, true)", [selected]
                )
                cursor.execute("""
                    DO $rotate$
                    BEGIN
                        EXECUTE format('ALTER SUBSCRIPTION %I CONNECTION %L',
                            current_setting('iki.recovery_seed_name'),
                            current_setting('iki.recovery_seed_conninfo'));
                    EXCEPTION WHEN OTHERS THEN
                        RAISE EXCEPTION 'Could not rotate the standby connection.'
                            USING ERRCODE = SQLSTATE;
                    END $rotate$
                    """)

    return _select_transport(
        conninfo, ca_sha256, provider, worker_ca, worker_addr, worker_port, using, update
    )


def _select_transport(
    conninfo: str,
    ca_sha256: str,
    provider: str | None,
    worker_ca: str | None,
    worker_addr: str | None,
    worker_port: str | None,
    using: str,
    install: Callable[[str], None],
) -> str:
    """Prefer verified native TLS and fall back only for a confirmed managed CA failure."""
    standby_transport.check_publisher(conninfo, ca_sha256=ca_sha256, provider=provider)
    options = standby_transport.publisher_options(conninfo)
    may_use_managed_tls = worker_ca is None and provider in _MANAGED_WITHOUT_CA
    if worker_ca is None:
        with connections[using].cursor() as cursor:
            cursor.execute("SHOW ssl_ca_file")
            worker_ca = cursor.fetchone()[0]
    if worker_addr is not None:
        options["hostaddr"] = worker_addr
    if worker_port is not None:
        options["port"] = worker_port
    if provider:
        standby_transport.private_publisher(
            str(options.get("host") or ""), str(options.get("hostaddr") or "")
        )
    options.update(connect_timeout=5, gssencmode="disable")
    if worker_ca and PurePosixPath(worker_ca).is_absolute():
        options["sslrootcert"] = worker_ca
        try:
            install(make_conninfo("", **options))
        except Error as error:
            if error.sqlstate != _CA_UNAVAILABLE or not may_use_managed_tls:
                raise
        else:
            return "verify-full"
    elif not may_use_managed_tls:
        raise ValueError("The standby worker needs an absolute publisher CA path.")
    options.pop("sslrootcert")
    options["sslmode"] = "require"
    install(make_conninfo("", **options))
    return "require"


def _install(subscription: str, slot: str, publication: str, conninfo: str, using: str) -> None:
    database = connections[using]
    with transaction.atomic(using=using):
        database.ensure_connection()
        # Use the recovery-owned defaults when set. Managed administrators may be
        # unable to SET these parameters even when the group already has the safe values.
        with Cursor(database.connection) as cursor:
            _suppress_conninfo_logging(cursor)
            cursor.execute("SELECT set_config('iki.recovery_seed_conninfo', %s, true)", [conninfo])
            cursor.execute("SELECT set_config('iki.recovery_seed_name', %s, true)", [subscription])
            cursor.execute("SELECT set_config('iki.recovery_seed_pub', %s, true)", [publication])
            cursor.execute("SELECT set_config('iki.recovery_seed_slot', %s, true)", [slot])
            cursor.execute("""
                DO $seed$
                BEGIN
                    EXECUTE format(
                        'CREATE SUBSCRIPTION %I CONNECTION %L PUBLICATION %I '
                        'WITH (enabled=false, create_slot=false, copy_data=false, slot_name=%L, '
                        'synchronous_commit=on, disable_on_error=false, run_as_owner=false)',
                        current_setting('iki.recovery_seed_name'),
                        current_setting('iki.recovery_seed_conninfo'),
                        current_setting('iki.recovery_seed_pub'),
                        current_setting('iki.recovery_seed_slot')
                    );
                EXCEPTION WHEN OTHERS THEN
                    IF SQLSTATE = '08006' AND (
                        SQLERRM ILIKE '%certificate_verify_failed%'
                        OR SQLERRM ILIKE '%certificate verify failed%'
                        OR SQLERRM ILIKE '%root certificate file%'
                    ) THEN
                        RAISE EXCEPTION 'The standby worker cannot verify the publisher CA.'
                            USING ERRCODE = 'IK001';
                    END IF;
                    RAISE EXCEPTION 'The recovery subscription could not be created.'
                        USING ERRCODE = SQLSTATE;
                END $seed$
            """)


def _suppress_conninfo_logging(cursor: Cursor[tuple[object, ...]]) -> None:
    for name in ("log_parameter_max_length", "log_parameter_max_length_on_error"):
        cursor.execute("SELECT current_setting(%s)", [name])
        setting = cursor.fetchone()
        if setting is None or setting[0] != "0":
            cursor.execute(sql.SQL("SET LOCAL {} = 0").format(sql.Identifier(name)))
    cursor.execute("SELECT current_setting('pgaudit.log', true)")
    audit = cursor.fetchone()
    if audit is not None and audit[0] not in (None, "none"):
        cursor.execute(
            "SELECT current_setting('cloudsql.pgaudit_mask_literals', true), "
            "current_setting('pgaudit.log_parameter', true)"
        )
        if cursor.fetchone() != ("on", "off"):
            cursor.execute("SET LOCAL pgaudit.log = 'none'")


def start_seed(
    subscription: str,
    *,
    before: UUID,
    after: UUID,
    slot: str,
    origin_lsn: str,
    using: str = DEFAULT_DB_ALIAS,
) -> None:
    """Attach a restore at the recorded quiet point and let native replication resume."""
    if before == after or pg_lsn(origin_lsn) <= 0:
        raise ValueError("The seed requires distinct markers and a positive source WAL position.")
    with transaction.atomic(using=using), connections[using].cursor() as cursor:
        cursor.execute(
            "SELECT oid, subenabled, subslotname FROM pg_subscription WHERE subname = %s"
            " AND subdbid = (SELECT oid FROM pg_database WHERE datname = current_database())",
            [subscription],
        )
        subscriber = cursor.fetchone()
        if subscriber is None or subscriber[2] != slot:
            raise ValueError("Create the disabled standby subscription against the original slot.")
        oid, enabled, _ = subscriber
        origin = f"pg_{oid}"
        cursor.execute("SELECT pg_replication_origin_progress(%s, true)::text", [origin])
        existing = cursor.fetchone()[0]
        if enabled:
            if existing is not None and pg_lsn(existing) >= pg_lsn(origin_lsn):
                return
            raise ValueError("The existing active subscription does not match this seed.")
        if existing is not None and pg_lsn(existing) not in (0, pg_lsn(origin_lsn)):
            raise ValueError("The standby subscription has already applied a different seed.")
        cursor.execute(
            "SELECT id FROM iki_recovery_seed_marker WHERE id = ANY(%s::uuid[])",
            [[before, after]],
        )
        found = {row[0] for row in cursor.fetchall()}
        if found != {before}:
            raise ValueError("The restored database does not contain the quiet-window boundary.")
        cursor.execute(
            "SELECT count(*), count(*) FILTER (WHERE srsubstate = 'r')"
            " FROM pg_subscription_rel WHERE srsubid = %s",
            [oid],
        )
        total, ready = cursor.fetchone()
        if not total or ready != total:
            raise ValueError("Configure the seed subscription with copy_data=false.")
        # A promoted writer may still carry its former standby's execution receipts.
        # A new seed's ledger must start from the migration rows at its restored cutoff.
        cursor.execute("DROP TABLE IF EXISTS public.iki_standby_migration")
        cursor.execute("SELECT pg_replication_origin_advance(%s, %s::pg_lsn)", [origin, origin_lsn])
        cursor.execute(sql.SQL("ALTER SUBSCRIPTION {} ENABLE").format(sql.Identifier(subscription)))


def pause(subscription: str, *, using: str = DEFAULT_DB_ALIAS, timeout_seconds: float = 30) -> bool:
    """Disable apply and wait until the named subscription has no live worker."""
    database = connections[using]
    if not database.get_autocommit():
        raise ValueError("Pause a standby subscription outside a transaction.")
    with database.cursor() as cursor:
        cursor.execute(
            "SELECT oid FROM pg_subscription WHERE subname = %s"
            " AND subdbid = (SELECT oid FROM pg_database WHERE datname = current_database())",
            [subscription],
        )
        present = cursor.fetchone()
        if present is None:
            return False
        identifier = sql.Identifier(subscription)
        cursor.execute(sql.SQL("ALTER SUBSCRIPTION {} DISABLE").format(identifier))
        deadline = time.monotonic() + timeout_seconds
        while True:
            cursor.execute(
                "SELECT EXISTS (SELECT FROM pg_stat_subscription"
                " WHERE subid = %s AND pid IS NOT NULL)",
                [present[0]],
            )
            if not cursor.fetchone()[0]:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("The standby apply workers have not stopped.")
            time.sleep(min(0.25, remaining))


def resume(subscription: str, *, using: str = DEFAULT_DB_ALIAS, refresh: bool = False) -> None:
    identifier = sql.Identifier(subscription)
    with connections[using].cursor() as cursor:
        cursor.execute(sql.SQL("ALTER SUBSCRIPTION {} ENABLE").format(identifier))
        if refresh:
            cursor.execute(
                sql.SQL("ALTER SUBSCRIPTION {} REFRESH PUBLICATION WITH (copy_data=false)").format(
                    identifier
                )
            )


def detach(
    subscription: str, *, using: str = DEFAULT_DB_ALIAS, timeout_seconds: float = 30
) -> None:
    """Remove a standby's ability to ingest data even when its publisher is gone."""
    if pause(subscription, using=using, timeout_seconds=timeout_seconds):
        identifier = sql.Identifier(subscription)
        with connections[using].cursor() as cursor:
            cursor.execute(
                sql.SQL("ALTER SUBSCRIPTION {} SET (slot_name = NONE)").format(identifier)
            )
            cursor.execute(sql.SQL("DROP SUBSCRIPTION {}").format(identifier))

"""Install the explicit Iki publication for a recovery-owned native subscriber."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from django.apps import apps
from django.apps.registry import Apps
from django.db import DatabaseError, connection, transaction
from django.db.backends.utils import CursorWrapper
from psycopg import sql
from psycopg.errors import LockNotAvailable

from iki_server.core import standby_drain

# These tables are recomputed or carry local operational observations and authority.
LOCAL_TABLES = frozenset(
    {
        "iki_backup_alert",
        "iki_backup_health",
        "iki_deployment_mode",
        "iki_rate_limit",
        "iki_standby_migration",
    }
)


def _expected_tables(registry: Apps) -> set[str]:
    return {
        model._meta.db_table
        for model in registry.get_models(include_auto_created=True)
        if model._meta.managed and not model._meta.proxy
    } | {"django_migrations"}


def _inventory(rows: Iterable[tuple[str, str, str, bool]], registry: Apps) -> list[str]:
    expected = _expected_tables(registry) - LOCAL_TABLES
    names = set()
    for name, kind, persistence, identifies in rows:
        if name in LOCAL_TABLES:
            continue
        if kind == "m":
            continue  # materialized views are derived
        if kind not in ("r", "p") or persistence != "p" or name not in expected:
            raise ValueError(f"Classify public.{name} before publishing recovery data.")
        if not identifies:
            raise ValueError(f"Set a replica identity for public.{name} before publishing it.")
        names.add(name)
    if missing := expected - names:
        raise ValueError(f"Expected recovery relations are missing: {', '.join(sorted(missing))}.")
    return sorted(names)


@contextmanager
def _publication_transaction() -> Iterator[CursorWrapper]:
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            standby_drain.limit_lock_wait(cursor)
            standby_drain.lock_control()
            yield cursor
    except DatabaseError as error:
        if not isinstance(error.__cause__, LockNotAvailable):
            raise
        raise ValueError(
            "Timed out waiting for a PostgreSQL lock. The publication and reader grants "
            "are unchanged. It is safe to retry publication setup once the lock is released."
        ) from error


def configure_publication(publication: str, reader: str, *, registry: Apps = apps) -> list[str]:
    """Grant initial-copy reads and publish the checked durable relations in one transaction."""
    with _publication_transaction() as cursor:
        cursor.execute("SELECT EXISTS (SELECT FROM pg_largeobject_metadata)")
        if cursor.fetchone()[0]:
            raise ValueError(
                "Move PostgreSQL large objects to Iki file storage before replication."
            )
        cursor.execute("""
            SELECT c.relname, c.relkind, c.relpersistence,
                   c.relreplident = 'f' OR EXISTS (
                       SELECT FROM pg_index i WHERE i.indrelid = c.oid
                         AND CASE c.relreplident
                             WHEN 'i' THEN i.indisreplident WHEN 'd' THEN i.indisprimary
                             ELSE false END
                   )
            FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'f', 'm')
              AND NOT c.relispartition
        """)
        names = _inventory(cursor.fetchall(), registry)
        tables = sql.SQL(", ").join(sql.Identifier("public", name) for name in names)
        # Take the publication locks in inventory order before GRANT writes pg_class.
        # Otherwise ANALYZE can hold the table lock while waiting on our catalog row.
        cursor.execute(sql.SQL("LOCK TABLE {} IN SHARE UPDATE EXCLUSIVE MODE").format(tables))
        cursor.execute(
            sql.SQL("GRANT SELECT ON TABLE {} TO {}").format(tables, sql.Identifier(reader))
        )
        cursor.execute(
            "SELECT EXISTS (SELECT FROM pg_publication WHERE pubname = %s)", [publication]
        )
        identifier = sql.Identifier(publication)
        statement = (
            sql.SQL("ALTER PUBLICATION {} SET TABLE {}")
            if cursor.fetchone()[0]
            else sql.SQL(
                "CREATE PUBLICATION {} FOR TABLE {} WITH (publish_via_partition_root=true)"
            )
        )
        cursor.execute(statement.format(identifier, tables))
        standby_drain.refresh()
    return names

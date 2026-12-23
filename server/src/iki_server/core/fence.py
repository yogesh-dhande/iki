"""Shared admission to deployment operations that may span transactions."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection
from psycopg import sql


@contextmanager
def background(lock: int, *also: int, exclusive: bool = False) -> Iterator[None]:
    """Hold the session locks in the caller's order until the admitted operation ends."""
    locks = [lock, *also]
    acquire = "pg_advisory_lock" if exclusive else "pg_advisory_lock_shared"
    release = "pg_advisory_unlock" if exclusive else "pg_advisory_unlock_shared"
    with connection.cursor() as cursor:
        physical = connection.connection
        reusable = False
        try:
            cursor.execute(
                sql.SQL(
                    "SELECT {}(key) FROM unnest(%s::bigint[])"
                    " WITH ORDINALITY AS locks(key, position) ORDER BY position"
                ).format(sql.Identifier(acquire)),
                [locks],
            )
            try:
                yield
            finally:
                cursor.execute(
                    sql.SQL(
                        "SELECT {}(key) FROM unnest(%s::bigint[])"
                        " WITH ORDINALITY AS locks(key, position) ORDER BY position DESC"
                    ).format(sql.Identifier(release)),
                    [locks],
                )
                reusable = True
        finally:
            if not reusable:
                # A connection with uncertain lock ownership must not return to the pool.
                if physical is not None:
                    physical.close()
                connection.close()


@contextmanager
def try_background(lock: str) -> Iterator[bool]:
    """Try once for a named session lock across transactions (ADR 0393)."""
    with connection.cursor() as cursor:
        physical = connection.connection
        reusable = False
        try:
            cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", [lock])
            locked = cursor.fetchone()
            if not locked or not locked[0]:
                reusable = True
                yield False
                return
            try:
                yield True
            finally:
                cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [lock])
                reusable = True
        finally:
            if not reusable:
                # A failed operation can leave ownership unknown. Disconnect the physical
                # session so a lock cannot follow a connection back into Django's pool.
                if physical is not None:
                    physical.close()
                connection.close()

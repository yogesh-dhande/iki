"""Shared admission to deployment operations that may span transactions."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection


@contextmanager
def background(lock: int) -> Iterator[None]:
    """Hold a PostgreSQL session lock until the admitted operation has ended."""
    with connection.cursor() as cursor:
        physical = connection.connection
        reusable = False
        try:
            cursor.execute("SELECT pg_advisory_lock_shared(%s)", [lock])
            try:
                yield
            finally:
                cursor.execute("SELECT pg_advisory_unlock_shared(%s)", [lock])
                reusable = True
        finally:
            if not reusable:
                # A connection with uncertain lock ownership must not return to the pool.
                if physical is not None:
                    physical.close()
                connection.close()

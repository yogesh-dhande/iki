"""Shared admission to deployment operations that may span transactions."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection


@contextmanager
def background(lock: int, *also: int) -> Iterator[None]:
    """Hold the session locks in the caller's order until the admitted operation ends."""
    locks = [lock, *also]
    with connection.cursor() as cursor:
        physical = connection.connection
        reusable = False
        try:
            cursor.execute(
                "SELECT pg_advisory_lock_shared(key) FROM unnest(%s::bigint[])"
                " WITH ORDINALITY AS locks(key, position) ORDER BY position",
                [locks],
            )
            try:
                yield
            finally:
                cursor.execute(
                    "SELECT pg_advisory_unlock_shared(key) FROM unnest(%s::bigint[])"
                    " WITH ORDINALITY AS locks(key, position) ORDER BY position DESC",
                    [locks],
                )
                reusable = True
        finally:
            if not reusable:
                # A connection with uncertain lock ownership must not return to the pool.
                if physical is not None:
                    physical.close()
                connection.close()

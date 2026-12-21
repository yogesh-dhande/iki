"""Bound the lifetime of Django's server-side cursors to the code reading them."""

from __future__ import annotations

from collections.abc import Generator, Iterable, Iterator
from contextlib import closing, contextmanager
from typing import cast

from django.db.models import Model, QuerySet


def rows[T](query: QuerySet[Model, T], chunk_size: int | None = None) -> closing[Generator[T]]:
    """Stream without caching, closing the cursor even on a partial read or an exception.

    A traceback can keep a suspended iterator alive until cyclic collection runs
    inside another query. Its finalizer would then try to take the same connection
    lock as the query. Django returns a generator, typed only as an iterator.
    """
    return closing(cast(Generator[T], query.iterator(chunk_size=chunk_size)))


@contextmanager
def consuming[T](source: Iterable[T]) -> Iterator[Iterator[T]]:
    """Pass close through a writer that accepts both materialized and streamed rows."""
    stream = iter(source)
    try:
        yield stream
    finally:
        if isinstance(stream, Generator):
            stream.close()

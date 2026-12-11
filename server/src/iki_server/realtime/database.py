"""Database work for live streams, which hold no connection while idle."""

import asyncio
import contextvars
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import close_old_connections, connection
from django.utils import timezone


@cache
def _stream_checks() -> ThreadPoolExecutor:
    """Keep part of the database pool available for incoming requests."""
    pool = settings.DATABASES["default"]["OPTIONS"].get("pool")
    workers = max(1, pool["max_size"] // 2) if isinstance(pool, dict) else 5
    return ThreadPoolExecutor(max_workers=workers, thread_name_prefix="live-updates")


async def db[T](fn: Callable[..., T], *args: Any, streaming: bool = False) -> T:  # noqa: ANN401
    """Runs database code in a worker thread, then returns its connection to the pool."""

    def run() -> T:
        try:
            return fn(*args)
        finally:
            close_old_connections()

    executor = _stream_checks() if streaming else None
    return await sync_to_async(run, thread_sensitive=not streaming, executor=executor)()


@dataclass(frozen=True)
class SessionCheck:
    key: str | None
    person: UUID
    expires_at: float


def _active_sessions(sessions: Iterable[SessionCheck]) -> set[SessionCheck]:
    now = time.time()
    eligible = [session for session in sessions if session.key and session.expires_at >= now]
    if not eligible:
        return set()
    # Check the signed-in person's ID alongside the key. Older sessions may lack the
    # optional foreign key to their user on the stored session row.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT checks.key, checks.person
            FROM unnest(%s::text[], %s::uuid[]) AS checks(key, person)
            JOIN iki_session ON iki_session.session_key = checks.key
            JOIN iki_user ON iki_user.id = checks.person
            WHERE iki_session.expire_date > %s AND iki_user.is_active
            """,
            (
                [session.key for session in eligible],
                [session.person for session in eligible],
                timezone.now(),
            ),
        )
        active = set(cursor.fetchall())
    return {session for session in eligible if (session.key, session.person) in active}


class SessionChecks:
    """The browser-session checks waiting on this process, read together without caching."""

    def __init__(self) -> None:
        self._pending: list[tuple[SessionCheck, asyncio.Future[bool]]] = []
        self._reader: asyncio.Task[None] | None = None

    async def active(self, session: SessionCheck) -> bool:
        result: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending.append((session, result))
        if self._reader is None:
            self._reader = asyncio.create_task(self._read_pending(), context=contextvars.Context())
        return await result

    async def _read_pending(self) -> None:
        try:
            while self._pending:
                batch, self._pending = self._pending, []
                try:
                    active = await db(
                        _active_sessions, [session for session, _ in batch], streaming=True
                    )
                except Exception as error:
                    for _, result in batch:
                        if not result.done():
                            result.set_exception(error)
                else:
                    for session, result in batch:
                        if not result.done():
                            result.set_result(session in active)
        finally:
            self._reader = None

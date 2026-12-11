"""Check waiting live-update browser sessions together without caching credentials."""

import asyncio
import contextvars
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from uuid import UUID

from django.db import connection
from django.utils import timezone


@dataclass(frozen=True)
class SessionCheck:
    key: str | None
    person: UUID
    expires_at: float


def active_sessions(sessions: Iterable[SessionCheck]) -> set[SessionCheck]:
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


ReadSessions = Callable[[list[SessionCheck]], Awaitable[set[SessionCheck]]]


class SessionChecks:
    """The browser-session checks waiting on this process, read together without caching."""

    def __init__(self) -> None:
        self._pending: list[tuple[SessionCheck, asyncio.Future[bool]]] = []
        self._reader: asyncio.Task[None] | None = None

    async def active(self, session: SessionCheck, read: ReadSessions) -> bool:
        result: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending.append((session, result))
        if self._reader is None:
            self._reader = asyncio.create_task(
                self._read_pending(read), context=contextvars.Context()
            )
        return await result

    async def _read_pending(self, read: ReadSessions) -> None:
        try:
            while self._pending:
                batch, self._pending = self._pending, []
                try:
                    active = await read([session for session, _ in batch])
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

"""Wakes workers waiting in ``POST /worker/v1/lease`` when a job is queued on their tier,
and in ``POST /worker/v1/jobs/{id}/watch`` (or ``/worker/v1/watch``, for several) when their
job's run is cancelled.

The first wait starts one LISTEN connection for the web process. Each poll
samples its channels before checking the database. Establishing LISTEN
wakes every waiter, including on reconnection. A timeout also prompts a
fresh check.
"""

import asyncio
import contextlib
import weakref
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from typing import Any

import psycopg
import structlog
from django.db import connection

from iki_server.core.wakeup import Wakeup
from iki_server.runs.queue import CHANNEL

logger = structlog.get_logger("iki.runs")


@dataclass
class _Channel:
    wakeup: Wakeup[asyncio.Event] = field(default_factory=lambda: Wakeup(asyncio.Event))
    users: int = 0


@dataclass(eq=False)
class Waker:
    #: Active tiers and job watches on this event loop.
    events: dict[str, _Channel] = field(default_factory=dict)
    listening: asyncio.Event = field(default_factory=asyncio.Event)
    closing: asyncio.Event = field(default_factory=asyncio.Event)
    _listener: asyncio.Task[None] | None = None

    @contextlib.contextmanager
    def observe(self, keys: Collection[str]) -> Iterator[dict[str, int]]:
        """Hold each channel from before the database check until its wait ends."""
        seen = {}
        for key in set(keys):
            if key not in self.events:
                self.events[key] = _Channel()
            channel = self.events[key]
            channel.users += 1
            seen[key] = channel.wakeup.sample()
        try:
            yield seen
        finally:
            for key in seen:
                channel = self.events[key]
                channel.users -= 1
                if not channel.users:
                    del self.events[key]

    def listen(self) -> None:
        if self._listener is None or self._listener.done():
            self._listener = asyncio.get_running_loop().create_task(self._listen())

    async def wait(self, seen: dict[str, int], timeout: float) -> bool:
        """Return as soon as any observed channel changes, or on shutdown or timeout."""
        if self.closing.is_set():
            return False
        self.listen()
        events = []
        for key, generation in seen.items():
            event = self.events[key].wakeup.event(generation)
            if event is None:
                return True
            events.append(event)
        waits = [asyncio.create_task(event.wait()) for event in (*events, self.closing)]
        try:
            await asyncio.wait(waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            return any(event.is_set() for event in events)
        finally:
            for task in waits:
                task.cancel()

    def wake(self, key: str | None) -> None:
        """Signal one tier or job, or every active channel on connection."""
        if key is None:
            for channel in self.events.values():
                channel.wakeup.wake()
        elif key in self.events:
            self.events[key].wakeup.wake()

    async def _listen(self) -> None:
        delay = 1.0
        while not self.closing.is_set():
            try:
                params = _listen_params()
                async with await psycopg.AsyncConnection.connect(**params, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    self.listening.set()
                    delay = 1.0
                    # Include changes committed before the first LISTEN took effect.
                    self.wake(None)
                    async for notify in conn.notifies():
                        self.wake(notify.payload)
            except (psycopg.Error, OSError) as error:
                logger.warning("runs_listen_error", error=str(error), retry_in=delay)
            finally:
                self.listening.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.closing.wait(), delay)
            delay = min(delay * 2, 30.0)

    async def close(self) -> None:
        self.closing.set()
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener


def _listen_params() -> dict[str, Any]:
    params = connection.get_connection_params()
    for key in ("cursor_factory", "context", "pool"):
        params.pop(key, None)
    params["application_name"] = "iki-server-jobs"
    return params


_wakers: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Waker]" = weakref.WeakKeyDictionary()


def waker() -> Waker:
    loop = asyncio.get_running_loop()
    found = _wakers.get(loop)
    if found is None:
        found = _wakers[loop] = Waker()
    return found


def shutting_down() -> None:
    """Ends every wait in this process, so the server can stop. Call from the loop."""
    for each in list(_wakers.values()):
        each.closing.set()

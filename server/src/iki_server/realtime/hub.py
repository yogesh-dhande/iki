"""One LISTEN connection per web process, fanning events out to its open streams.

The hub starts with the first stream and holds a single dedicated Postgres
connection however many streams are open. If the connection drops, it
reconnects with backoff and tells every stream to ``resync``: events may
have been missed, so pages refetch what they show.
"""

import asyncio
import contextlib
import json
import weakref
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
import structlog
from django.db import connection
from opentelemetry import metrics

from iki_server.realtime.events import CHANNEL
from iki_server.realtime.session_checks import SessionChecks

IDLE_SECONDS = 30.0
REPLY_SECONDS = 5.0


async def _command(conn: psycopg.AsyncConnection[Any], query: str) -> None:
    """Close the dedicated socket on timeout. Cancelling a query first can
    wait on the same unresponsive database for a cancellation reply."""
    reply = asyncio.create_task(conn.execute(query))
    try:
        done, _ = await asyncio.wait({reply}, timeout=REPLY_SECONDS)
        if not done:
            raise TimeoutError("The live updates listener did not answer in time.")
        reply.result()
    finally:
        if not reply.done():
            await conn.close()
            reply.cancel()
            await asyncio.gather(reply, return_exceptions=True)


logger = structlog.get_logger("iki.realtime")
meter = metrics.get_meter("iki.realtime")
active_streams = meter.create_up_down_counter(
    "iki.realtime.streams.open",
    unit="{stream}",
    description="Live-update streams currently held by the web process.",
)
refusals = meter.create_counter(
    "iki.realtime.streams.refused",
    unit="{stream}",
    description="Live-update streams refused because of capacity or shutdown.",
)

#: Events a stream holds before it gives up on them and asks for a resync.
QUEUE_SIZE = 100


@dataclass(eq=False)
class Stream:
    user_id: str
    #: What it follows: its person's own events (their ID), or a thing's, such as ``run:<id>``.
    topic: str = ""
    pending: OrderedDict[object, dict[str, Any]] = field(default_factory=OrderedDict)
    _available: asyncio.Event = field(default_factory=asyncio.Event)

    def put(self, event: dict[str, Any]) -> None:
        """Keep the latest log size per attempt in delivery order. A stream follows
        one run and its page reads the bytes separately, from its own offset."""
        key: object = object()
        data = event.get("data")
        if event["event"] == "log" and isinstance(data, dict):
            attempt = data.get("attempt")
            if isinstance(attempt, int):
                key = attempt
                self.pending.pop(key, None)
        if len(self.pending) == QUEUE_SIZE:
            # A stuck client: drop what's queued and have it refetch instead.
            self.pending.clear()
            self.pending[object()] = {"event": "resync", "data": {}}
        else:
            self.pending[key] = event
        self._available.set()

    async def get(self) -> dict[str, Any]:
        while not self.pending:
            await self._available.wait()
        _, event = self.pending.popitem(last=False)
        if not self.pending:
            self._available.clear()
        return event


@dataclass(eq=False)
class Hub:
    streams: dict[str, set[Stream]] = field(default_factory=lambda: defaultdict(set))
    sessions: SessionChecks = field(default_factory=SessionChecks)
    #: Set when the server is shutting down: streams end so it can stop.
    closing: asyncio.Event = field(default_factory=asyncio.Event)
    #: Set while LISTEN is active (tests wait for it).
    listening: asyncio.Event = field(default_factory=asyncio.Event)
    _listener: asyncio.Task[None] | None = None
    #: Set when a stream stopped waiting for LISTEN: it may have missed events.
    _gave_up: bool = False

    #: Open streams per person, whatever they follow.
    people: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    _count: int = 0

    def subscribe(self, user_id: UUID, topic: str | None = None) -> Stream:
        """A stream of `user_id`'s own events, or of `topic`'s, for them."""
        stream = Stream(str(user_id), topic or str(user_id))
        self.streams[stream.topic].add(stream)
        self.people[stream.user_id] += 1
        self._count += 1
        active_streams.add(1)
        if self._listener is None or self._listener.done():
            self._listener = asyncio.get_running_loop().create_task(self._listen())
        return stream

    async def caught_up(self, within: float = 5.0) -> bool:
        """Wait until LISTEN is active, so nothing sent from now on is missed. A stream's
        first answer (its ``ready``, and what the page reads after it) must come after this:
        a NOTIFY reaches only connections already listening. Gives up after `within`
        seconds, as when the database is away; the ``resync`` sent once it listens again
        tells pages to read afresh."""
        if self.listening.is_set():
            return True
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.listening.wait(), within)
        if not self.listening.is_set():
            self._gave_up = True
        return self.listening.is_set()

    def unsubscribe(self, stream: Stream) -> None:
        following = self.streams.get(stream.topic)
        if following is not None and stream in following:
            following.discard(stream)
            if not following:
                del self.streams[stream.topic]
            self.people[stream.user_id] -= 1
            if not self.people[stream.user_id]:
                del self.people[stream.user_id]
            self._count -= 1
            active_streams.add(-1)

    def count(self, user_id: UUID | None = None) -> int:
        """Open streams: one person's, or all of them."""
        if user_id is not None:
            return self.people.get(str(user_id), 0)
        return self._count

    def deliver(self, payload: str) -> None:
        try:
            message = json.loads(payload)
            topic, event, data = message["to"], message["event"], message.get("data", {})
        except (ValueError, KeyError, TypeError):
            logger.warning("realtime_bad_payload")
            return
        for stream in list(self.streams.get(topic, ())):
            stream.put({"event": event, "data": data})

    def broadcast(self, event: str) -> None:
        for streams in list(self.streams.values()):
            for stream in list(streams):
                stream.put({"event": event, "data": {}})

    async def _listen(self) -> None:
        delay, connected_before = 1.0, False
        while not self.closing.is_set():
            try:
                params = _listen_params()
                async with await psycopg.AsyncConnection.connect(**params, autocommit=True) as conn:
                    await _command(conn, f"LISTEN {CHANNEL}")
                    self.listening.set()
                    delay = 1.0
                    # Streams may have missed events while it wasn't listening (after a
                    # lost connection, or a stream that gave up waiting): they read afresh.
                    if connected_before or self._gave_up:
                        self.broadcast("resync")
                    self._gave_up = False
                    connected_before = True
                    logger.info("realtime_listening")
                    while not self.closing.is_set():
                        idle = True
                        async for notify in conn.notifies(timeout=IDLE_SECONDS, stop_after=1):
                            idle = False
                            self.deliver(notify.payload)
                        if idle:
                            await _command(conn, "SELECT 1")
            except (psycopg.Error, OSError) as error:
                logger.warning("realtime_listen_error", error=str(error), retry_in=delay)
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
    params["application_name"] = "iki-server-realtime"
    return params


#: One hub per event loop (a server has one; tests may make several).
_hubs: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Hub]" = weakref.WeakKeyDictionary()


def hub() -> Hub:
    loop = asyncio.get_running_loop()
    found = _hubs.get(loop)
    if found is None:
        found = _hubs[loop] = Hub()
    return found


def shutting_down() -> None:
    """Ends every stream in this process, so the server can stop. Call from the loop."""
    for each in list(_hubs.values()):
        each.closing.set()

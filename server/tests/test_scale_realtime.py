"""Qualify live updates for 5,000 signed-in users, including one web process stopping."""

import asyncio
import os
import resource
import secrets
import signal
import time
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, ExitStack, suppress
from dataclasses import dataclass
from datetime import timedelta
from itertools import batched
from pathlib import Path
from typing import Any
from uuid import UUID

import h11
import pytest
import requests
from asgiref.sync import sync_to_async
from capped_server import capped_server
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.utils import timezone
from real_server import Server, answer, app_role, serve, server_env

from iki_server.accounts.models import User, UserSession
from iki_server.accounts.session_policy import AUTHENTICATED_AT, LAST_SEEN
from iki_server.accounts.sessions import SessionStore
from iki_server.realtime import events
from iki_server.realtime.views import HEARTBEAT, MAX_STREAMS

pytestmark = [pytest.mark.scale, pytest.mark.timing, pytest.mark.django_db(transaction=True)]

USERS = int(os.environ.get("IKI_SCALE_REALTIME_USERS", "5000"))
SERVERS = 4
OPEN_SECONDS = 150
UPDATES_PER_SECOND = 100
RESYNCS_PER_SECOND = 10
UPDATE_REPORT_SECONDS = 5
RECONNECT_SECONDS = 30
OPENING_PER_PROCESS = 32
WEB_LIMIT_MIB = 1024


@pytest.fixture(autouse=True)
def file_descriptors() -> Iterator[None]:
    original, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    needed = max(original, max(USERS, MAX_STREAMS) * 2 + 256)
    resource.setrlimit(resource.RLIMIT_NOFILE, (needed, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (original, hard))


def sessions(count: int) -> list[tuple[UUID, str]]:
    """Build actual signed Django browser sessions in bulk, with distinct user quotas."""
    users = User.objects.bulk_create(
        (User(email=f"live-{index}@example.org", password="!") for index in range(count)),
        batch_size=500,
    )
    store = SessionStore()
    now = timezone.now()
    keys = [(user.pk, secrets.token_hex(16)) for user in users]
    UserSession.objects.bulk_create(
        (
            UserSession(
                user=user,
                session_key=key,
                expire_date=now + timedelta(hours=1),
                session_data=store.encode(
                    {
                        SESSION_KEY: str(user_id),
                        BACKEND_SESSION_KEY: settings.AUTHENTICATION_BACKENDS[0],
                        HASH_SESSION_KEY: user.get_session_auth_hash(),
                        AUTHENTICATED_AT: now.timestamp(),
                        LAST_SEEN: now.timestamp(),
                    }
                ),
            )
            for user, (user_id, key) in zip(users, keys, strict=True)
        ),
        batch_size=500,
    )
    return keys


@dataclass
class Stream:
    person: UUID
    key: str
    process: int
    lines: AsyncIterator[str]

    async def see(self, wanted: str) -> None:
        async for line in self.lines:
            if line == wanted:
                return
            assert line != "event: signed_out", f"Session ended while waiting for {wanted}"
        pytest.fail(f"Stream closed while waiting for {wanted}")

    async def closed(self) -> None:
        async for _ in self.lines:
            pass


def memory_mib(server: Server) -> float:
    status = Path(f"/proc/{server.process.pid}/status").read_text()
    peak = next(line for line in status.splitlines() if line.startswith("VmHWM:"))
    return int(peak.split()[1]) / 1024


async def frame(connection: h11.Connection, reader: asyncio.StreamReader) -> h11.Event:
    message = connection.next_event()
    while message is h11.NEED_DATA:
        connection.receive_data(await reader.read(65536))
        message = connection.next_event()
    assert isinstance(message, h11.Event), message
    return message


async def event_lines(
    connection: h11.Connection, reader: asyncio.StreamReader
) -> AsyncIterator[str]:
    pending = b""
    while isinstance(message := await frame(connection, reader), h11.Data):
        *lines, pending = (pending + message.data).split(b"\n")
        for line in lines:
            yield line.decode().rstrip("\r")
    assert isinstance(message, h11.EndOfMessage), message


async def close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with suppress(ConnectionError):
        await writer.wait_closed()


async def connected(
    stack: AsyncExitStack, port: int, person: UUID, key: str, process: int = 0
) -> Stream:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    stack.push_async_callback(close, writer)
    protocol = h11.Connection(h11.CLIENT)
    request = h11.Request(
        method="GET",
        target="/api/v1/events",
        headers=[
            ("host", "127.0.0.1"),
            ("cookie", f"iki_session={key}"),  # real_server serves over loopback HTTP
            ("accept", "text/event-stream"),
        ],
    )
    writer.write((protocol.send(request) or b"") + (protocol.send(h11.EndOfMessage()) or b""))
    await writer.drain()
    reply = await frame(protocol, reader)
    assert isinstance(reply, h11.Response), reply
    assert reply.status_code == 200, reply.status_code
    assert dict(reply.headers)[b"content-type"].startswith(b"text/event-stream")
    stream = Stream(person, key, process, event_lines(protocol, reader))
    await stream.see("event: ready")
    return stream


async def qualify(servers: list[Server], keys: list[tuple[UUID, str]]) -> None:
    ports = [int(server.env["IKI_PORT"]) for server in servers]
    async with AsyncExitStack() as stack:
        available = [asyncio.Semaphore(OPENING_PER_PROCESS) for _ in servers]

        async def open_stream(person: UUID, key: str, process: int) -> Stream:
            async with available[process]:
                try:
                    return await connected(stack, ports[process], person, key, process)
                except Exception as exc:
                    exc.add_note(servers[process].text[-3000:])
                    raise

        async def updates(phase: str, streams: list[Stream]) -> None:
            began = time.monotonic()

            async def send(second: int, group: tuple[Stream, ...]) -> list[float]:
                await asyncio.sleep(max(began + second - time.monotonic(), 0))
                sent = time.monotonic()
                batch = [
                    (stream, "resync" if i < RESYNCS_PER_SECOND else "work")
                    for i, stream in enumerate(group)
                ]

                async def receive(stream: Stream, event: str) -> float:
                    await stream.see(f"event: {event}")
                    return time.monotonic() - sent

                tasks = []
                try:
                    async with asyncio.timeout(HEARTBEAT):
                        await sync_to_async(events.publish_each)(
                            [(str(stream.person), event, None) for stream, event in batch]
                        )
                        async with asyncio.TaskGroup() as readers:
                            tasks = [
                                readers.create_task(receive(stream, event))
                                for stream, event in batch
                            ]
                except TimeoutError:
                    missed = Counter(
                        stream.process
                        for index, stream in enumerate(group)
                        if index >= len(tasks) or tasks[index].cancelled()
                    )
                    pytest.fail(
                        f"{phase}: {missed.total()}/{len(group)} updates in second {second} "
                        f"missed the {HEARTBEAT}s heartbeat interval by process {dict(missed)}"
                    )
                return [task.result() for task in tasks]

            async with asyncio.TaskGroup() as batches:
                receipts = [
                    batches.create_task(send(second, group))
                    for second, group in enumerate(batched(streams, UPDATES_PER_SECOND))
                ]
            latencies = [latency for receipt in receipts for latency in receipt.result()]
            late = sum(latency > UPDATE_REPORT_SECONDS for latency in latencies)
            print(  # noqa: T201
                f"{phase}: {len(streams)} real Postgres updates delivered at "
                f"{UPDATES_PER_SECOND}/s in {time.monotonic() - began:.2f}s. "
                f"Longest {max(latencies):.2f}s, {late} slower than {UPDATE_REPORT_SECONDS}s",
                flush=True,
            )

        async def heartbeats(phase: str, streams: list[Stream]) -> None:
            async def two(stream: Stream) -> None:
                await stream.see(": keep-alive")
                await stream.see(": keep-alive")

            began = time.monotonic()
            async with asyncio.timeout(2 * HEARTBEAT + 10):
                await asyncio.gather(*(two(stream) for stream in streams))
            print(  # noqa: T201
                f"{phase}: {len(streams)} clients received two heartbeats in "
                f"{time.monotonic() - began:.2f}s",
                flush=True,
            )

        began = time.monotonic()
        async with asyncio.timeout(OPEN_SECONDS):
            all_streams = await asyncio.gather(
                *(open_stream(person, key, i % SERVERS) for i, (person, key) in enumerate(keys))
            )
        print(  # noqa: T201
            f"Opened {len(all_streams)} sessions in {time.monotonic() - began:.2f}s "
            f"across {dict(sorted(Counter(s.process for s in all_streams).items()))}",
            flush=True,
        )
        await updates("steady", all_streams)
        await heartbeats("steady", all_streams)
        first_peak = [memory_mib(server) for server in servers]

        stopped = servers[0].process
        stopped.send_signal(signal.SIGTERM)
        began = time.monotonic()
        displaced = [stream for stream in all_streams if stream.process == 0]
        async with asyncio.timeout(RECONNECT_SECONDS):
            await asyncio.gather(*(stream.closed() for stream in displaced))
            returned = await asyncio.gather(
                *(
                    open_stream(stream.person, stream.key, (i % (SERVERS - 1)) + 1)
                    for i, stream in enumerate(displaced)
                )
            )
        assert await asyncio.to_thread(stopped.wait, 10) in (0, -signal.SIGTERM)
        all_streams = [s for s in all_streams if s.process != 0] + returned
        assert len(all_streams) == len(keys)
        distribution = dict(sorted(Counter(s.process for s in all_streams).items()))
        print(  # noqa: T201
            f"Reconnected {len(returned)} clients in {time.monotonic() - began:.2f}s "
            f"after stopping one process. Survivors: {distribution}",
            flush=True,
        )
        await updates("failover", all_streams)
        await heartbeats("failover", all_streams)
        peak = max(*first_peak, *(memory_mib(server) for server in servers[1:]))
        print(f"Peak resident memory per web process: {peak:.1f} MiB", flush=True)  # noqa: T201
        assert peak < WEB_LIMIT_MIB


def test_signed_in_users_keep_live_updates_through_one_web_process_loss(
    tmp_path: Path, django_db_blocker: Any
) -> None:
    assert 1 < USERS <= (SERVERS - 1) * MAX_STREAMS
    assert Path("/proc/self/status").exists(), "Run the scale test on Linux."
    keys = sessions(USERS)
    with django_db_blocker.unblock(), app_role() as role, ExitStack() as stack:
        servers = [
            stack.enter_context(
                serve(
                    server_env(
                        role,
                        tmp_path,
                        IKI_SECRET_KEY=settings.SECRET_KEY,
                        OTEL_SDK_DISABLED="false",
                    )
                )
            )
            for _ in range(SERVERS)
        ]
        try:
            asyncio.run(qualify(servers, keys))
        finally:
            for index, server in enumerate(servers):
                errors = [
                    line
                    for line in server.output
                    if '"level": "error"' in line
                    or "PoolTimeout" in line
                    or "RuntimeError:" in line
                    or "realtime_listen_error" in line
                ]
                if errors:
                    print(f"Web process {index}: {''.join(errors[-6:])}", flush=True)  # noqa: T201


@pytest.mark.parametrize(("limit", "capacity"), [(768, 1060), (1024, 1913)])
def test_memory_limit_keeps_http_available_at_capacity(
    limit: int, capacity: int, tmp_path: Path
) -> None:
    keys = sessions(capacity + 1)
    with app_role() as role:
        env = server_env(
            role, tmp_path, IKI_SECRET_KEY=settings.SECRET_KEY, OTEL_SDK_DISABLED="false"
        )
        port = int(env["IKI_PORT"])
        url = f"http://127.0.0.1:{port}"
        with capped_server(env, ["serve"], limit=limit * 1024**2) as runner:
            try:
                assert answer(url + "/healthz/live")[0] == 200
                asyncio.run(at_capacity(url, port, keys))
            except Exception:
                runner.reload()
                print(runner.get_wrapped_container().attrs["State"], flush=True)  # noqa: T201
                print(runner.get_logs()[1][-2000:], flush=True)  # noqa: T201
                raise


async def at_capacity(url: str, port: int, keys: list[tuple[UUID, str]]) -> None:
    def refused() -> int:
        with requests.get(
            url + "/api/v1/events", cookies={"iki_session": keys[-1][1]}, stream=True, timeout=10
        ) as reply:
            assert reply.status_code == 503
            assert reply.headers["Retry-After"] == "5"
            return int(reply.headers["Retry-After"])

    def read(person: UUID, key: str) -> None:
        reply = requests.get(url + "/api/v1/me", cookies={"iki_session": key}, timeout=10)
        assert reply.status_code == 200 and reply.json()["id"] == str(person)

    returning = keys[:OPENING_PER_PROCESS]
    async with AsyncExitStack() as steady:
        staying: list[Stream] = []
        async with asyncio.timeout(OPEN_SECONDS):
            for batch in batched(keys[len(returning) : -1], len(returning)):
                staying.extend(
                    await asyncio.gather(*(connected(steady, port, *key) for key in batch))
                )
        for attempt in range(2):
            async with asyncio.timeout(RECONNECT_SECONDS + HEARTBEAT), AsyncExitStack() as group:
                streams = await asyncio.gather(*(connected(group, port, *k) for k in returning))
                retry_after = await asyncio.to_thread(refused)
                await asyncio.gather(*(asyncio.to_thread(read, *k) for k in returning))
                await asyncio.gather(*(s.see(": keep-alive") for s in staying + streams))
            if attempt == 0:
                await asyncio.sleep(retry_after)
        print(  # noqa: T201
            f"At {len(keys) - 1} streams: HTTP 503, signed-in reads and reconnects passed",
            flush=True,
        )

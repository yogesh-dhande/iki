"""The database pool under the real server: whatever people do, connections go back, so
the pool never runs dry while the database has room."""

import http.client
import socket
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from django.test.utils import CaptureQueriesContext
from org_world import build_world
from real_server import app_role, serve, server_env

from iki_server.core.postgresql.base import REPLAN_AFTER, DatabaseWrapper

pytestmark = pytest.mark.django_db(transaction=True)

#: A search the API refuses (a condition with no value).
REFUSED = (
    '{"type": "acme/protein.Protein", "exact_type": false, "limit": 5, '
    '"where": {"field": "name", "op": "eq", "value": null}}'
)


def test_connections_go_back_whatever_clients_do(django_db_blocker: Any, tmp_path: Any) -> None:
    world = build_world()
    client = Client()
    client.force_login(world.users["viewer"])
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    headers = {"Cookie": f"iki_session={cookie}"}
    pool = {"IKI_DB_POOL_MIN_SIZE": "1", "IKI_DB_POOL_MAX_SIZE": "2"}
    with django_db_blocker.unblock(), app_role() as role:
        env = server_env(
            role,
            tmp_path,
            IKI_SECRET_KEY=settings.SECRET_KEY,
            IKI_DB_POOL_TIMEOUT_SECONDS="3",
            **pool,
        )
        with serve(env) as server:
            host, port = server.url.removeprefix("http://").split(":")

            def ask(method: str, path: str, body: str | None = None) -> int:
                conn = http.client.HTTPConnection(host, int(port), timeout=10)
                extra = {"Content-Type": "application/json"} if body else {}
                conn.request(method, path, body=body, headers={**headers, **extra})
                status = conn.getresponse().status
                conn.close()
                return status

            def abandon(path: str) -> None:
                raw = socket.create_connection((host, int(port)))
                raw.sendall(
                    f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: iki_session={cookie}"
                    "\r\n\r\n".encode()
                )
                raw.close()

            def pipelined(paths: list[str]) -> None:
                """Each request sent before the one before it is answered, on one connection,
                as uvicorn sees a browser's next request when it comes before its last
                answer is quite done."""
                raw = socket.create_connection((host, int(port)), timeout=10)
                raw.sendall(
                    "".join(
                        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: iki_session={cookie}"
                        "\r\n\r\n"
                        for path in paths
                    ).encode()
                )
                got = b""
                deadline = time.monotonic() + 10
                while got.count(b"HTTP/1.1 200") < len(paths) and time.monotonic() < deadline:
                    got += raw.recv(65536)
                raw.close()
                assert got.count(b"HTTP/1.1 200") == len(paths), got[:500]

            def healthy(label: str) -> None:
                started = time.monotonic()
                status = ask("GET", "/api/v1/me")
                assert status == 200, f"after {label}: {status}\n{server.text[-3000:]}"
                assert time.monotonic() - started < 2, f"after {label}: slow\n{server.text[-3000:]}"

            for _ in range(10):
                assert ask("GET", "/api/v1/me") == 200
            healthy("plain requests")
            for _ in range(10):
                abandon("/api/v1/entity-types")
            time.sleep(1)
            healthy("abandoned requests")
            for _ in range(5):
                abandon("/api/v1/events")
            time.sleep(1)
            healthy("abandoned streams")
            for _ in range(5):
                ask("POST", "/api/v1/entities/search", REFUSED)
            healthy("refused searches")
            for _ in range(5):
                ask("GET", f"/projects/{world.project.slug}/")
                ask("GET", "/projects/")
            healthy("pages")
            for _ in range(10):
                pipelined(["/api/v1/me", "/api/v1/components", "/api/v1/entity-types"])
            healthy("requests sent before the last was answered")
            # The pool takes back a connection a thread drops, and says so: none may be.
            assert "db.connection_dropped" not in server.text, server.text[-3000:]


@pytest.fixture
def one_slot() -> Iterator[Callable[[], DatabaseWrapper]]:
    """Each request gets a new wrapper for the same pooled PostgreSQL session."""
    from django.db import connection

    pool = {"min_size": 1, "max_size": 1, "timeout": 2}
    settings_dict = {
        **connection.settings_dict,
        "OPTIONS": {**connection.settings_dict["OPTIONS"], "pool": pool},
    }
    # The test suite's own connection has no pool, so this one has the alias to itself.
    alias = "default"
    pools: dict[str, Any] = DatabaseWrapper._connection_pools  # type: ignore[attr-defined]
    assert alias not in pools
    try:
        yield lambda: DatabaseWrapper(settings_dict, alias)
    finally:
        made = pools.pop(alias, None)
        if made is not None:
            made.close()


def test_a_connection_dropped_while_out_of_the_pool_goes_back(
    one_slot: Callable[[], DatabaseWrapper],
) -> None:
    """asgiref ends each request's thread when it's done, and the thread's connection
    wrapper with it. One dropped while it holds a pooled connection mustn't take its
    place in the pool with it."""
    import gc

    # The pool keeps the wrapper that made it (Django configures connections with
    # it), so it's made first, as a server's first request does.
    first = one_slot()
    first.ensure_connection()
    first.close()

    dropped = one_slot()
    dropped.ensure_connection()
    del dropped
    gc.collect()

    with closing(one_slot()) as again, again.cursor() as cursor:
        cursor.execute("SELECT 1")
        assert cursor.fetchone() == (1,)


def test_insert_count_follows_the_session_across_requests(
    one_slot: Callable[[], DatabaseWrapper],
) -> None:
    with (
        closing(one_slot()) as first,
        CaptureQueriesContext(first) as logs,
        first.cursor() as cursor,
    ):
        cursor.execute("CREATE TEMP TABLE growing (id integer PRIMARY KEY)")
        cursor.executemany("INSERT INTO growing VALUES (%s)", [(1,), (2,)])
        cursor.execute("SELECT generate_series(1, %s)", [REPLAN_AFTER])
        assert first.connection.iki_inserts == 2

    with (
        closing(one_slot()) as again,
        CaptureQueriesContext(again) as logs,
        again.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO growing SELECT generate_series(3, %s) RETURNING id", [REPLAN_AFTER]
        )
        assert cursor.rowcount == REPLAN_AFTER - 2
        assert sorted(row[0] for row in cursor) == list(range(3, REPLAN_AFTER + 1))
        # The refresh ran and started a new count, without adding to the queries the
        # request made.
        assert again.connection.iki_inserts == 0
        assert len(logs) == 1
        cursor.execute(
            "INSERT INTO growing SELECT generate_series(1, %s) ON CONFLICT DO NOTHING",
            [REPLAN_AFTER],
        )
        cursor.execute("INSERT INTO growing VALUES (0)")
        assert again.connection.iki_inserts == 1
        assert len(logs) == 3


def _request(path: str, cookie: str) -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver"), (b"cookie", f"iki_session={cookie}".encode())],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 443),
    }


def test_a_request_behind_another_on_its_connection_closes_its_own_connection() -> None:
    """uvicorn starts a request that came on a connection while the one before it was
    still answering (as a browser's next request does, once it has the whole of the last
    answer) from inside that one's final send, so the new request's task begins with the
    earlier request's context. Django's ThreadSensitiveContext is the outermost one's, so
    the later request ran its database work in the earlier request's thread, and closed
    its connections, once that request had ended, in a thread of its own: its connection
    stayed out of the pool with the earlier request's thread."""
    import asyncio
    import threading

    from django.db.backends.signals import connection_created

    from iki_server.asgi import application

    world = build_world()
    client = Client()
    client.force_login(world.users["viewer"])
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    opened: list[Any] = []

    def record(sender: object, connection: Any, **kwargs: object) -> None:
        if threading.current_thread() is not threading.main_thread():
            opened.append(connection)

    async def connection_of_two() -> None:
        first_done = asyncio.Event()
        second: list[asyncio.Task[None]] = []

        def receiver() -> Any:
            calls = 0

            async def receive() -> dict[str, Any]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    return {"type": "http.request", "body": b"", "more_body": False}
                await asyncio.Event().wait()  # the client stays
                raise AssertionError

            return receive

        async def second_send(message: dict[str, Any]) -> None:
            # The second answers once the first has ended, as a slower one would.
            if message["type"] == "http.response.start":
                await first_done.wait()

        async def first_send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.body" and not message.get("more_body"):
                # As uvicorn's on_response_complete does: the next request on the
                # connection starts from here, in this task's context.
                second.append(
                    asyncio.get_running_loop().create_task(
                        application(_request("/api/v1/components", cookie), receiver(), second_send)
                    )
                )

        await application(_request("/api/v1/me", cookie), receiver(), first_send)
        first_done.set()
        await asyncio.wait_for(second[0], 30)

    connection_created.connect(record, weak=False)
    try:
        asyncio.run(connection_of_two())
    finally:
        connection_created.disconnect(record)
    assert opened, "the requests read the database"
    kept = [wrapper for wrapper in opened if wrapper.connection is not None]
    assert not kept, "a request's connection wasn't given back when it ended"

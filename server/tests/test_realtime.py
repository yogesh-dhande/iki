"""Live updates: the Server-Sent Events stream at /api/v1/events, fed by LISTEN/NOTIFY."""

import asyncio
import contextlib
import http.client
import json
import os
import signal
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import psycopg
import pytest
from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import AsyncClient, Client
from django.utils import timezone
from org_world import World, build_world
from real_server import Server, app_role, serve, server_env
from test_oauth import signed_in_token

from iki_server.accounts.models import User, UserSession
from iki_server.accounts.session_policy import LAST_SEEN
from iki_server.notifications import kinds, services
from iki_server.oauth import services as oauth
from iki_server.oauth.models import Consent
from iki_server.org.models import OrgRoleAssignment, Project, ProjectMembership, ProjectRole
from iki_server.realtime import hub as hub_module
from iki_server.realtime import views
from iki_server.realtime.hub import Stream, hub
from iki_server.realtime.session_checks import SessionCheck
from iki_server.runs import live

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
async def world() -> World:
    return await sync_to_async(build_world)()


async def signed_in(user: User) -> AsyncClient:
    client = AsyncClient()
    await client.aforce_login(user)
    return client


class Events:
    """Reads one stream event by event, as a browser would.

    A reader task pulls chunks; closing cancels it, which is what Django's
    ASGI handler does when the client goes away.
    """

    def __init__(self, response: Any) -> None:
        self.response = response
        self.chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.buffer = b""
        self.reader = asyncio.ensure_future(self._read())

    async def _read(self) -> None:
        async for chunk in self.response.streaming_content:
            await self.chunks.put(chunk)
        await self.chunks.put(None)

    async def next(self, timeout: float = 5.0) -> tuple[str, dict[str, Any]] | None:
        """The next event (name, data), skipping keep-alives; None when the stream ends."""
        while True:
            while b"\n\n" in self.buffer:
                block, self.buffer = self.buffer.split(b"\n\n", 1)
                fields = dict(
                    line.split(": ", 1) for line in block.decode().splitlines() if ": " in line
                )
                if "event" in fields:
                    return fields["event"], json.loads(fields.get("data", "{}"))
            chunk = await asyncio.wait_for(self.chunks.get(), timeout)
            if chunk is None:
                return None
            self.buffer += chunk

    async def close(self) -> None:
        self.reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.reader


async def open_stream(client: AsyncClient, **headers: str) -> Events:
    response = await client.get("/api/v1/events", headers=headers, secure=True)
    assert response.status_code == 200, response.content
    assert response["Content-Type"] == "text/event-stream; charset=utf-8"
    assert response["Cache-Control"] == "no-store"
    assert response["X-Accel-Buffering"] == "no"
    events = Events(response)
    assert await events.next() is not None  # ready
    await asyncio.wait_for(hub().listening.wait(), 5)
    return events


async def notify(user: User, title: str, project: Project | None = None) -> str:
    sent = await sync_to_async(services.notify)(
        [user], kinds.PROJECT_ADDED, title=title, path="/", project=project
    )
    return str(sent[0].pk)


async def test_anonymous_callers_are_asked_to_sign_in() -> None:
    response = await AsyncClient().get("/api/v1/events", secure=True)
    assert response.status_code == 401
    assert response["Content-Type"] == "application/problem+json"
    assert "WWW-Authenticate" in response


async def test_a_sessions_stream_opens_only_from_this_site(world: World) -> None:
    client = await signed_in(world.users["viewer"])
    refused = await client.get(
        "/api/v1/events", headers={"Sec-Fetch-Site": "cross-site"}, secure=True
    )
    assert refused.status_code == 403
    assert refused.json()["code"] == "cross_site"
    events = await open_stream(client, **{"Sec-Fetch-Site": "same-origin"})
    await events.close()


async def test_session_checks_batch_keys_and_read_revocations_afresh(world: World) -> None:
    viewer = world.users["viewer"]
    client = await signed_in(viewer)
    key = client.cookies[settings.SESSION_COOKIE_NAME].value
    # Sessions created before the ownership column still have a valid signed-in person.
    await UserSession.objects.filter(session_key=key).aupdate(user=None)
    now = time.time()
    current = SessionCheck(key, viewer.pk, now + 60)
    expired = SessionCheck(key, viewer.pk, now - 1)
    missing = SessionCheck(None, viewer.pk, now + 60)
    checks = hub().sessions
    assert await asyncio.gather(
        *(checks.active(s, views._read_browser_sessions) for s in (current, expired, missing))
    ) == [
        True,
        False,
        False,
    ]
    await UserSession.objects.filter(session_key=key).adelete()
    assert not await checks.active(current, views._read_browser_sessions)


async def test_the_stream_starts_with_the_unread_count_then_says_what_arrives(
    world: World,
) -> None:
    viewer = world.users["viewer"]
    await notify(viewer, "Before")
    client = await signed_in(viewer)
    response = await client.get("/api/v1/events", secure=True)
    events = Events(response)
    assert await events.next() == ("ready", {"unread": 1})
    await asyncio.wait_for(hub().listening.wait(), 5)
    try:
        sent = await notify(viewer, "Hello")
        assert await events.next() == ("notification", {"id": sent, "unread": 2})
        await sync_to_async(services.mark_all_read)(viewer)
        assert await events.next() == ("notifications_read", {"unread": 0})
    finally:
        await events.close()
    assert hub().count() == 0


async def test_a_stream_is_ready_only_once_nothing_more_can_be_missed(world: World) -> None:
    """A NOTIFY reaches only connections already listening: the count, and the page's read
    after it, come once the hub listens, so a notification sent then isn't lost."""
    assert not hub().listening.is_set()  # each test's loop has a hub of its own
    viewer = world.users["viewer"]
    client = await signed_in(viewer)

    response = await client.get("/api/v1/events", secure=True)
    events = Events(response)
    try:
        assert await events.next() == ("ready", {"unread": 0})
        assert hub().listening.is_set()
        sent = await notify(viewer, "Straight after")
        assert await events.next() == ("notification", {"id": sent, "unread": 1})
    finally:
        await events.close()


async def test_a_stream_that_gave_up_waiting_is_told_to_resync(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the database is slow to listen, the stream starts anyway and reads afresh once
    it does: a notification sent meanwhile is in the count it's given then."""
    assert not hub().listening.is_set()
    real = hub_module.Hub.caught_up

    async def impatient(self: hub_module.Hub, within: float = 5.0) -> bool:
        return await real(self, 0)

    monkeypatch.setattr(hub_module.Hub, "caught_up", impatient)
    viewer = world.users["viewer"]
    client = await signed_in(viewer)

    response = await client.get("/api/v1/events", secure=True)
    events = Events(response)
    try:
        assert await events.next() == ("ready", {"unread": 0})
        assert await events.next(timeout=10) == ("resync", {"unread": 0})
    finally:
        await events.close()


async def test_streams_only_hear_about_their_own_person(world: World) -> None:
    viewer, editor = world.users["viewer"], world.users["editor"]
    events = await open_stream(await signed_in(viewer))
    try:
        await notify(editor, "Not yours")
        mine = await notify(viewer, "Yours")
        assert await events.next() == ("notification", {"id": mine, "unread": 1})
    finally:
        await events.close()


async def test_token_streams_hear_only_what_their_token_may_see(world: World) -> None:
    editor = world.users["editor"]
    other = await sync_to_async(Project.objects.create)(team=world.team, name="Second Screen")
    await sync_to_async(ProjectMembership.objects.create)(
        project=other, user=editor, role=ProjectRole.EDITOR
    )
    _, tokens = await sync_to_async(signed_in_token)(world, scope="read", projects=[world.project])
    events = await open_stream(AsyncClient(), Authorization=f"Bearer {tokens['access_token']}")
    try:
        await notify(editor, "Other project", project=other)
        allowed = await notify(editor, "This project", project=world.project)
        assert await events.next() == ("notification", {"id": allowed, "unread": 1})
    finally:
        await events.close()


async def token_stream(token: str) -> Events:
    return await open_stream(AsyncClient(), Authorization=f"Bearer {token}")


async def test_a_narrowed_consent_applies_to_an_open_stream(world: World) -> None:
    """As it does to every request (ADR 0152): what the stream sends next is held to the
    projects the person allows now."""
    editor = world.users["editor"]
    other = await sync_to_async(Project.objects.create)(team=world.team, name="Second Screen")
    await sync_to_async(ProjectMembership.objects.create)(
        project=other, user=editor, role=ProjectRole.EDITOR
    )
    client, tokens = await sync_to_async(signed_in_token)(world, scope="read")
    events = await token_stream(tokens["access_token"])
    try:
        choice = oauth.Grant(["read"], all_projects=False, projects=[other])
        await sync_to_async(oauth.grant)(editor, client, choice)
        await notify(editor, "Not any more", project=world.project)
        allowed = await notify(editor, "Still", project=other)
        assert await events.next() == ("notification", {"id": allowed, "unread": 1})
    finally:
        await events.close()


async def test_a_stream_ends_when_its_consent_no_longer_lets_it_read(world: World) -> None:
    editor = world.users["editor"]
    client, tokens = await sync_to_async(signed_in_token)(world, scope="read write")
    events = await token_stream(tokens["access_token"])
    choice = oauth.Grant(["write"], all_projects=True, projects=[])
    await sync_to_async(oauth.grant)(editor, client, choice)
    await notify(editor, "Hello")
    assert await events.next() == ("signed_out", {})
    assert await events.next() is None


async def test_a_stream_ends_when_its_delegation_does(world: World) -> None:
    from test_delegation import Bot, delegate

    bot = await sync_to_async(Bot)(world)
    delegation = await sync_to_async(delegate)(world, bot, scopes=("read",))
    token = await sync_to_async(bot.token)(delegation.grant)
    events = await token_stream(token)
    ended = timezone.now() - timedelta(seconds=1)
    await sync_to_async(Consent.objects.filter(pk=delegation.pk).update)(expires_at=ended)
    await notify(world.users["editor"], "After it ended")
    assert await events.next() == ("signed_out", {})


async def test_a_stream_ends_at_its_next_check_when_consent_is_revoked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(views, "HEARTBEAT", 0.2)
    _, tokens = await sync_to_async(signed_in_token)(world, scope="read")
    events = await token_stream(tokens["access_token"])
    consent = await sync_to_async(Consent.objects.select_related("user", "client").get)()
    await sync_to_async(oauth.revoke_consent)(consent, by=world.users["editor"])
    assert await events.next() == ("signed_out", {})


async def test_someone_no_longer_a_compute_admin_hears_no_more_of_setup_builds(
    world: World,
) -> None:
    """Roles are read again for each event, as for each request: not kept from when the
    stream opened."""
    from test_api_access import _setup

    admin = world.users["compute_admin"]
    build = await sync_to_async(_setup)(world)
    client = await signed_in(admin)
    response = await client.get(f"/api/v1/compute/setups/{build.hrid}/events", secure=True)
    assert response.status_code == 200, response.content
    events = Events(response)
    assert await events.next() == ("ready", {"id": str(build.pk)})
    await asyncio.wait_for(hub().listening.wait(), 5)
    try:
        await sync_to_async(live.setup_changed)(build.pk)
        assert await events.next() == ("setup", {"id": str(build.pk)})
        await sync_to_async(OrgRoleAssignment.objects.filter(user=admin).delete)()
        await sync_to_async(live.setup_changed)(build.pk)
        with pytest.raises(TimeoutError):
            await events.next(timeout=1)
    finally:
        await events.close()


async def test_a_token_given_some_projects_cant_follow_setup_builds(world: World) -> None:
    """Setup builds are the organization's compute (ADR 0152)."""
    from test_api_access import _setup

    admin = world.users["compute_admin"]
    await sync_to_async(ProjectMembership.objects.create)(
        project=world.project, user=admin, role=ProjectRole.VIEWER
    )
    build = await sync_to_async(_setup)(world)
    _, tokens = await sync_to_async(signed_in_token)(
        world, "compute_admin", scope="read admin", projects=[world.project]
    )
    response = await AsyncClient().get(
        f"/api/v1/compute/setups/{build.hrid}/events",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        secure=True,
    )
    assert response.status_code == 403
    assert json.loads(response.content)["code"] == "token_limited_to_projects"


async def test_tokens_need_the_read_scope(world: World) -> None:
    _, tokens = await sync_to_async(signed_in_token)(world, scope="write")
    response = await AsyncClient().get(
        "/api/v1/events",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        secure=True,
    )
    assert response.status_code == 403
    assert json.loads(response.content)["code"] == "insufficient_scope"
    bad = await AsyncClient().get(
        "/api/v1/events", headers={"Authorization": "Bearer nope"}, secure=True
    )
    assert bad.status_code == 401


async def test_the_stream_ends_when_the_session_does(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(views, "HEARTBEAT", 0.2)
    viewer = world.users["viewer"]
    events = await open_stream(await signed_in(viewer))
    await sync_to_async(UserSession.objects.filter(user=viewer).delete)()
    assert await events.next() == ("signed_out", {})
    assert await events.next() is None


async def test_the_stream_ends_when_the_person_is_deactivated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(views, "HEARTBEAT", 0.2)
    viewer = world.users["viewer"]
    events = await open_stream(await signed_in(viewer))
    await sync_to_async(User.objects.filter(pk=viewer.pk).update)(is_active=False)
    assert await events.next() == ("signed_out", {})


async def test_streams_end_after_a_while_so_browsers_reconnect(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(views, "MAX_LIFETIME", 0.3)
    events = await open_stream(await signed_in(world.users["viewer"]))
    assert await events.next() is None


async def test_streams_dont_keep_the_session_alive(world: World) -> None:
    viewer = world.users["viewer"]
    client = await signed_in(viewer)
    session = await sync_to_async(UserSession.objects.get)(user=viewer)
    data = await sync_to_async(session.get_decoded)()
    before = data.get(LAST_SEEN)
    events = await open_stream(client)
    await events.close()
    session = await sync_to_async(UserSession.objects.get)(user=viewer)
    assert (await sync_to_async(session.get_decoded)()).get(LAST_SEEN) == before


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/runs/RUN-999999/events",
        "/api/v1/batches/BATCH-999999/events",
        "/api/v1/workflow-runs/WF-999999/events",
        "/api/v1/compute/setups/SETUP-999999/events",
    ],
)
async def test_no_stream_keeps_the_session_alive(world: World, path: str) -> None:
    """Pages reconnect each of them by themselves (ADR 0153)."""
    viewer = world.users["viewer"]
    client = await signed_in(viewer)

    def last_seen(value: float | None = None) -> Any:
        session = UserSession.objects.get(user=viewer)
        data = session.get_decoded()
        if value is not None:
            data[LAST_SEEN] = value
            session.session_data = UserSession.get_session_store_class()().encode(data)
            session.save()
        return data.get(LAST_SEEN)

    await sync_to_async(last_seen)(0)
    response = await client.get(path, secure=True)
    assert response.status_code in (403, 404), response.content
    assert await sync_to_async(last_seen)() == 0


def test_workers_inherit_the_count_passed_to_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IKI_WEB_WORKERS", "4")
    with patch("iki_server.core.management.commands.serve.uvicorn.run") as run:
        call_command("serve", "--workers", "2", skip_checks=True)
        assert run.call_args.kwargs["workers"] == int(os.environ["IKI_WEB_WORKERS"]) == 2
        call_command("serve", "--reload", "--workers", "2", skip_checks=True)
        assert run.call_args.kwargs["workers"] == int(os.environ["IKI_WEB_WORKERS"]) == 1


def test_streams_share_memory_after_each_process_reserves_room_for_http(tmp_path: Path) -> None:
    limit = tmp_path / "memory.max"
    assert views.stream_limit(limit, 1) == 2000
    limit.write_text("max\n")
    assert views.stream_limit(limit, 1) == 2000
    limit.write_text(str(1536 * 1024**2))
    assert views.stream_limit(limit, 1) == 2000
    assert views.stream_limit(limit, 2) == 1060
    assert views.stream_limit(limit, 4) == 0
    limit.write_text(str(1024**3))
    assert views.stream_limit(limit, 1) == 1913
    assert views.stream_limit(limit, 2) == 206


@pytest.mark.parametrize(
    ("limit", "status", "retry_after"),
    [("MAX_STREAMS_PER_USER", 429, "30"), ("process_limit", 503, "5")],
)
async def test_the_stream_limit_refuses_new_clients_until_one_leaves(
    world: World, monkeypatch: pytest.MonkeyPatch, limit: str, status: int, retry_after: str
) -> None:
    monkeypatch.setattr(views, limit, (lambda: 1) if limit == "process_limit" else 1)
    client = await signed_in(world.users["viewer"])
    events = await open_stream(client)
    try:
        response = await client.get("/api/v1/events", secure=True)
        assert response.status_code == status
        assert response["Retry-After"] == retry_after
    finally:
        await events.close()
    again = await open_stream(client)
    await again.close()


async def test_an_idle_listener_checks_for_a_reply_and_resyncs_after_silence(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    listener = hub_module.Hub()
    monkeypatch.setattr(hub_module, "IDLE_SECONDS", 0.05)
    monkeypatch.setattr(hub_module, "REPLY_SECONDS", 0.5)
    original = psycopg.AsyncConnection.execute
    checked = asyncio.Event()
    silent = asyncio.Event()

    async def execute(conn: Any, query: str, *args: Any, **kwargs: Any) -> Any:
        if query == "SELECT 1":
            if checked.is_set() and not silent.is_set():
                silent.set()
                await asyncio.Event().wait()
            checked.set()
        return await original(conn, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.AsyncConnection, "execute", execute)
    stream = listener.subscribe(world.users["viewer"].pk)
    try:
        assert await listener.caught_up()
        await asyncio.wait_for(silent.wait(), 3)
        assert checked.is_set() and not stream.pending
        assert await asyncio.wait_for(stream.get(), 5) == {"event": "resync", "data": {}}
        assert listener.listening.is_set()
    finally:
        listener.unsubscribe(stream)
        await listener.close()


async def test_streams_resync_after_the_hub_loses_its_connection(world: World) -> None:
    events = await open_stream(await signed_in(world.users["viewer"]))
    try:

        def drop_listener() -> None:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() "
                    "AND application_name = 'iki-server-realtime'"
                )

        await sync_to_async(drop_listener)()
        # Events may have been missed while it was away: the page refetches.
        assert await events.next(timeout=10) == ("resync", {"unread": 0})
    finally:
        await events.close()


async def test_a_stuck_stream_is_told_to_resync_instead_of_growing() -> None:
    stream = Stream("someone")
    for n in range(hub_module.QUEUE_SIZE + 5):
        stream.put({"event": "notification", "data": {"id": n}})
    assert 0 < len(stream.pending) <= hub_module.QUEUE_SIZE
    assert await stream.get() == {"event": "resync", "data": {}}


async def test_a_new_log_size_keeps_its_place_after_intervening_events_even_at_capacity() -> None:
    stream = Stream("someone", "run:one")
    stream.put({"event": "log", "data": {"attempt": 1, "size": 1}})
    status = {"event": "run", "data": {"id": "one"}}
    for _ in range(hub_module.QUEUE_SIZE - 1):
        stream.put(status)
    for size in range(2, 102):
        stream.put({"event": "log", "data": {"attempt": 1, "size": size}})
    assert len(stream.pending) == hub_module.QUEUE_SIZE
    for _ in range(hub_module.QUEUE_SIZE - 1):
        assert await stream.get() == status
    assert await stream.get() == {"event": "log", "data": {"attempt": 1, "size": 101}}
    assert not stream.pending


def test_events_carry_identifiers_not_content() -> None:
    from iki_server.realtime import events

    with pytest.raises(ValueError, match="identifiers, not content"):
        events.publish(
            User(pk="00000000-0000-0000-0000-000000000000").pk, "x", {"blob": "x" * 8000}
        )


@contextlib.contextmanager
def _get(server: Server, path: str, cookie: str) -> Iterator[http.client.HTTPResponse]:
    host = server.url.removeprefix("http://")
    with contextlib.closing(http.client.HTTPConnection(host, timeout=10)) as conn:
        conn.request("GET", path, headers={"Cookie": f"iki_session={cookie}"})
        with conn.getresponse() as response:
            assert response.status == 200, (
                f"GET {path} returned {response.status}: {response.read()!r}\n{server.text[-4000:]}"
            )
            yield response


def test_shutting_down_ends_streams_at_once(django_db_blocker: Any, tmp_path: Any) -> None:
    """uvicorn waits for open responses; streams end, so the pod stops in seconds."""
    world = build_world()
    client = Client()
    client.force_login(world.users["viewer"])
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    with django_db_blocker.unblock(), app_role() as role:
        env = server_env(role, tmp_path, IKI_SECRET_KEY=settings.SECRET_KEY)
        with serve(env) as server:
            # A tab that closes frees its stream.
            with _get(server, "/api/v1/events", cookie) as response:
                assert b"event: ready" in response.read1()
            deadline = time.monotonic() + 10
            while '"reason": "disconnected"' not in server.text:
                assert time.monotonic() < deadline, server.text
                time.sleep(0.1)

            with _get(server, "/api/v1/events", cookie) as response:
                assert b"event: ready" in response.read1()
                stopped = time.monotonic()
                server.process.send_signal(signal.SIGTERM)
                # uvicorn re-raises SIGTERM after shutting down, so the status reflects it.
                assert server.process.wait(timeout=20) in (0, -signal.SIGTERM)
                assert time.monotonic() - stopped < 10
                assert '"reason": "shutdown"' in server.text


def test_open_streams_dont_hold_database_connections(django_db_blocker: Any, tmp_path: Any) -> None:
    """Each stream gives its connection back as it starts, so a few tabs following runs
    don't leave the rest of the app waiting for the pool."""
    from test_workers import queued

    world = build_world()
    run = queued(world)
    client = Client()
    client.force_login(world.users["viewer"])
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value

    def stale() -> None:
        # A page last seen a while ago: opening the stream refreshes the session, so
        # saving it is the last thing the request's thread does before streaming.
        session = UserSession.objects.get(session_key=cookie)
        data = session.get_decoded()
        data[LAST_SEEN] = 0
        session.session_data = UserSession.get_session_store_class()().encode(data)
        session.save()

    pool = {"IKI_DB_POOL_MIN_SIZE": "1", "IKI_DB_POOL_MAX_SIZE": "2"}
    with django_db_blocker.unblock(), app_role() as role:
        env = server_env(
            role,
            tmp_path,
            IKI_SECRET_KEY=settings.SECRET_KEY,
            IKI_DB_POOL_TIMEOUT_SECONDS="3",
            **pool,
        )
        with serve(env) as server, contextlib.ExitStack() as streams:
            for _ in range(3):
                stale()
                response = streams.enter_context(
                    _get(server, f"/api/v1/runs/{run['hrid']}/events", cookie)
                )
                assert b"event: ready" in response.read1()
            with _get(server, "/api/v1/me", cookie) as response:
                response.read()


async def test_comment_stream_requires_token_access_to_the_record(world: World) -> None:
    from test_api_access import _entity

    record = await sync_to_async(_entity)(world)
    other = await Project.objects.acreate(team=world.team, name="Other records")
    await ProjectMembership.objects.acreate(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    _, tokens = await sync_to_async(signed_in_token)(world, scope="read", projects=[other])
    denied = await AsyncClient().get(
        f"/api/v1/entities/{record.pk}/comment-events",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        secure=True,
    )
    assert denied.status_code == 404


async def test_comment_stream_checks_target_access_before_each_invalidation(world: World) -> None:
    from test_api_access import _entity

    from iki_server.entities import comments
    from iki_server.entities.models import CommentAnchor

    record = await sync_to_async(_entity)(world)
    path = f"/api/v1/entities/{record.pk}/comment-events"
    outsider = await signed_in(world.users["outsider"])
    assert (await outsider.get(path, secure=True)).status_code == 404
    viewer = await signed_in(world.users["viewer"])
    events = Events(await viewer.get(path, secure=True))
    try:
        assert await events.next() == ("ready", {})
        pin = await record.revisions.aget(number=record.revision)
        await sync_to_async(comments.open_thread)(
            pin,
            world.users["editor"],
            anchor=CommentAnchor.ENTITY,
            block_id=None,
            row_id=None,
            body="Private body",
        )
        assert await events.next() == ("comments", {})
        await ProjectMembership.objects.filter(
            project=world.project, user=world.users["viewer"]
        ).adelete()
        await sync_to_async(comments.open_thread)(
            pin,
            world.users["editor"],
            anchor=CommentAnchor.ENTITY,
            block_id=None,
            row_id=None,
            body="Another private body",
        )
        with pytest.raises(TimeoutError):
            await events.next(timeout=0.2)
    finally:
        await events.close()

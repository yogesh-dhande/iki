"""``GET /api/v1/events``: the live-update stream (Server-Sent Events).

Pages open one stream per tab with the browser session; the SDK and CLI can
open one with a bearer token (``read`` scope). Events say *that* something
changed, with identifiers and counts, and each one is checked against the
caller's permissions before it's sent. A stream:

- starts with ``ready`` (the unread notification count), then sends
  ``notification``, ``notifications_read`` and ``resync`` as they happen;
- sends a comment every ``HEARTBEAT`` seconds, so proxies keep it open;
- before each event, and at each comment, checks the session or token again
  as a request would be, ending with ``signed_out`` when it's no longer valid.
  What the caller may see is decided afresh then: from their roles now, and
  for a token from its person's consent now (ADR 0152);
- ends after ``MAX_LIFETIME`` (and when the server shuts down). Browsers'
  EventSource reconnects by itself, to whichever pod is up.

It holds no database connection while waiting: each check borrows one from
the pool and returns it.
"""

import asyncio
import json
import os
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from functools import cache, partial
from pathlib import Path
from typing import Any
from uuid import UUID

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import close_old_connections
from django.http import HttpRequest, HttpResponseBase, StreamingHttpResponse

from iki_server.accounts.models import User
from iki_server.accounts.session_policy import AUTHENTICATED_AT, passive
from iki_server.api.problems import Problem, response
from iki_server.api.security import (
    ANONYMOUS_LIMIT,
    BearerAuth,
    _limit,
    from_this_site,
    limit_session,
    token_access,
)
from iki_server.entities import access, comments, resolve
from iki_server.notifications import services as notifications
from iki_server.org import permissions
from iki_server.realtime.hub import Hub, Stream, hub, refusals
from iki_server.realtime.session_checks import ReadSessions, SessionCheck, active_sessions
from iki_server.runs import live
from iki_server.runs import services as runs
from iki_server.web.ratelimit import RateLimiter, client_key

HEARTBEAT = 20.0
MAX_LIFETIME = 30 * 60.0
#: Open tabs one person may have, per web process.
MAX_STREAMS_PER_USER = 20
#: Streams one web process holds. Beyond it, clients are sent to try again.
MAX_STREAMS = 2000
#: Milliseconds browsers wait before reconnecting.
RETRY_MS = 5000

#: Checks the caller's credentials again, and decides afresh what they may see: False
#: when the session or token is no longer valid.
Check = Callable[[], Awaitable[bool]]

logger = structlog.get_logger("iki.realtime")


def stream_limit(memory_max: Path, workers: int) -> int:
    """Divide the cgroup v2 memory limit among web processes (ADR 0030)."""
    try:
        limit = int(memory_max.read_text())
    except (OSError, ValueError):  # Unavailable or unlimited ("max").
        return MAX_STREAMS
    # Reserve 450 MiB per process for startup and ordinary HTTP, then allow
    # 0.3 MiB per stream. Round down even for fractional MiB limits.
    mib = 1024**2
    available = max(0, limit // workers - 450 * mib)
    return min(MAX_STREAMS, available * 10 // (3 * mib))


@cache
def process_limit() -> int:
    workers = int(os.environ.get("IKI_WEB_WORKERS", "1"))
    return stream_limit(Path("/sys/fs/cgroup/memory.max"), max(1, workers))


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


_read_browser_sessions: ReadSessions = partial(db, active_sessions, streaming=True)


def _nothing() -> None:
    """For ``db``: no work, just the connection's return to the pool."""


def sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


def _token_valid(request: HttpRequest, user: User) -> bool:
    # As every API request does: the token, its person's consent now (narrowed,
    # revoked or expired), and the person and any delegated service account active.
    try:
        _, found = token_access(request)
    except Problem:
        return False
    if found.user.pk != user.pk or "read" not in found.limits.scopes:
        return False
    permissions.forget(user)
    permissions.limit_to(user, found.limits)
    return True


def _bearer(request: HttpRequest, token: str) -> tuple[User, Check]:
    user = BearerAuth().authenticate(request, token)
    limits = permissions.token_limits(user)
    if limits is not None and "read" not in limits.scopes:
        raise Problem(
            403,
            "This needs the read scope, which your token doesn’t have.",
            code="insufficient_scope",
            headers={"WWW-Authenticate": 'Bearer error="insufficient_scope", scope="read"'},
        )

    return user, partial(db, _token_valid, request, user, streaming=True)


def _session(request: HttpRequest, user: Any) -> tuple[User, Check]:  # noqa: ANN401
    if not (user.is_authenticated and user.is_active):
        _limit(request, RateLimiter("api_anonymous", ANONYMOUS_LIMIT), client_key(request))
        raise Problem(401)
    from_this_site(request)
    limit_session(request, user.pk)
    started = request.session.get(AUTHENTICATED_AT, 0)
    session = SessionCheck(
        request.session.session_key, user.pk, started + settings.IKI_SESSION_MAX_AGE_SECONDS
    )

    async def still_valid() -> bool:
        valid = await hub().sessions.active(session, _read_browser_sessions)
        # Roles are read again, as each request reads them: someone who lost a role stops
        # hearing of what it let them see.
        permissions.forget(user)
        return valid

    return user, still_valid


def _authenticate(request: HttpRequest, signed_in: Any) -> tuple[User, Check]:  # noqa: ANN401
    header = request.headers.get("Authorization", "")
    if header[:7].lower() == "bearer ":
        return _bearer(request, header[7:].strip())
    return _session(request, signed_in)


def _unread(user: User) -> int:
    return notifications.unread_count(user)


def _visible(user: User, notification_id: str) -> bool:
    return notifications.inbox(user).filter(pk=notification_id).exists()


Prepare = Callable[[User, dict[str, Any]], bytes | None]


async def _authenticate_stream(request: HttpRequest) -> tuple[User, Check, Hub]:
    """Who's asking for a stream and which hub it will follow."""
    if request.method not in ("GET", "HEAD"):
        raise Problem(405, headers={"Allow": "GET"})
    # The user itself, not request.user's lazy stand-in: what's cached on it about their
    # roles is forgotten at each check.
    signed_in = await request.auser()
    user, still_valid = await db(_authenticate, request, signed_in)
    return user, still_valid, hub()


def _subscribe(streams: Hub, user: User, topic: str | None = None) -> Stream:
    """Check capacity and reserve the stream in the same turn of the event loop."""
    if streams.closing.is_set() or streams.count() >= process_limit():
        refusals.add(1, {"reason": "shutdown" if streams.closing.is_set() else "process_limit"})
        raise Problem(
            503, "Live updates are busy. Try again shortly.", headers={"Retry-After": "5"}
        )
    if streams.count(user.pk) >= MAX_STREAMS_PER_USER:
        refusals.add(1, {"reason": "person_limit"})
        raise Problem(
            429,
            "Too many tabs are getting live updates. Close some, or reload this one later.",
            headers={"Retry-After": "30"},
        )
    return streams.subscribe(user.pk, topic)


def _streaming(body: AsyncIterator[bytes]) -> StreamingHttpResponse:
    reply = StreamingHttpResponse(body, content_type="text/event-stream; charset=utf-8")
    reply["Cache-Control"] = "no-store"
    # nginx and similar proxies would otherwise buffer the stream.
    reply["X-Accel-Buffering"] = "no"
    return reply


@passive
async def events(request: HttpRequest) -> HttpResponseBase:
    try:
        user, still_valid, streams = await _authenticate_stream(request)
        stream = _subscribe(streams, user)
    except Problem as problem:
        return response(problem)
    # Following first, then the count, once nothing more can be missed: a notification
    # sent between the two is then in the count, or comes as an event, or both.
    try:
        await streams.caught_up()
        unread = await db(_unread, user)
    except BaseException:
        streams.unsubscribe(stream)
        raise
    ready = sse("ready", {"unread": unread})
    return _streaming(_run(streams, stream, user, still_valid, ready, _prepare))


def _readable_run(user: User, ref: str) -> str:
    """The run's ID, if `user` can read it."""
    found = runs.visible_runs(user)
    try:
        run = found.filter(pk=UUID(ref)).values_list("pk", flat=True).first()
    except ValueError:
        run = found.filter(hrid=ref.upper()).values_list("pk", flat=True).first()
    if run is None:
        raise Problem(404, "No such run, or you can't read its project.")
    return str(run)


def _can_read_run(user: User, run_id: str) -> bool:
    return runs.visible_runs(user).filter(pk=run_id).exists()


@passive
async def run_events(request: HttpRequest, ref: str) -> HttpResponseBase:
    """``GET /api/v1/runs/{ref}/events``: live updates about one run, for its page.

    Starts with ``ready``, then sends ``run`` when its status, an attempt or progress
    changes, and ``log`` (an attempt's ID and its log's size) when an attempt's log grows,
    and ``resync``. Each is checked against the caller's access to the run.
    """
    try:
        user, still_valid, streams = await _authenticate_stream(request)
        run_id = await db(_readable_run, user, ref)
        stream = _subscribe(streams, user, live.topic(UUID(run_id)))
    except Problem as problem:
        return response(problem)
    try:
        await streams.caught_up()
    except BaseException:
        streams.unsubscribe(stream)
        raise
    ready = sse("ready", {"id": run_id})
    return _streaming(
        _run(streams, stream, user, still_valid, ready, partial(_prepare_run, run_id))
    )


def _comment_record(user: User, ref: str) -> UUID:
    return resolve.find(user, ref).pk


def _can_read_comment_record(user: User, record_id: UUID) -> bool:
    return access.visible(user).filter(pk=record_id).exists()


def _prepare_comments(record_id: UUID, user: User, item: dict[str, Any]) -> bytes | None:
    event = item["event"]
    if event in ("comments", "resync") and _can_read_comment_record(user, record_id):
        return sse(event, {})
    return None


@passive
async def comment_events(request: HttpRequest, ref: str) -> HttpResponseBase:
    """Stream invalidations for discussion on one readable record."""
    try:
        user, still_valid, streams = await _authenticate_stream(request)
        record_id = await db(_comment_record, user, ref)
        stream = _subscribe(streams, user, comments.topic(record_id))
    except Problem as problem:
        return response(problem)
    try:
        await streams.caught_up()
    except BaseException:
        streams.unsubscribe(stream)
        raise
    return _streaming(
        _run(
            streams,
            stream,
            user,
            still_valid,
            sse("ready", {}),
            partial(_prepare_comments, record_id),
        )
    )


def _readable_batch(user: User, ref: str) -> str:
    """The batch's ID, if `user` can read it."""
    found = runs.visible_batches(user)
    try:
        batch = found.filter(pk=UUID(ref)).values_list("pk", flat=True).first()
    except ValueError:
        batch = found.filter(hrid=ref.upper()).values_list("pk", flat=True).first()
    if batch is None:
        raise Problem(404, "No such batch, or you can't read its project.")
    return str(batch)


def _can_read_batch(user: User, batch_id: str) -> bool:
    return runs.visible_batches(user).filter(pk=batch_id).exists()


@passive
async def batch_events(request: HttpRequest, ref: str) -> HttpResponseBase:
    """``GET /api/v1/batches/{ref}/events``: live updates about a batch, for its page.

    Starts with ``ready``, then sends ``run`` (with the run's ID) when one of its runs
    starts or ends, and ``resync``. Each is checked against the caller's access to it.
    """
    try:
        user, still_valid, streams = await _authenticate_stream(request)
        batch_id = await db(_readable_batch, user, ref)
        stream = _subscribe(streams, user, live.batch_topic(UUID(batch_id)))
    except Problem as problem:
        return response(problem)
    ready = sse("ready", {"id": batch_id})
    return _streaming(
        _run(streams, stream, user, still_valid, ready, partial(_prepare_batch, batch_id))
    )


def _readable_workflow(user: User, ref: str) -> str:
    """The workflow run's ID, if `user` can read it."""
    from iki_server.runs import workflows

    found = workflows.visible(user)
    try:
        run = found.filter(pk=UUID(ref)).values_list("pk", flat=True).first()
    except ValueError:
        run = found.filter(hrid=ref.upper()).values_list("pk", flat=True).first()
    if run is None:
        raise Problem(404, "No such workflow run, or you can't read its project.")
    return str(run)


def _can_read_workflow(user: User, workflow_id: str) -> bool:
    from iki_server.runs import workflows

    return workflows.visible(user).filter(pk=workflow_id).exists()


@passive
async def workflow_events(request: HttpRequest, ref: str) -> HttpResponseBase:
    """``GET /api/v1/workflow-runs/{ref}/events``: live updates about a workflow run, for
    its page (ADR 0079).

    Starts with ``ready``, then sends ``workflow`` when it or one of its steps changes, and
    ``resync``. Each is checked against the caller's access to it.
    """
    try:
        user, still_valid, streams = await _authenticate_stream(request)
        workflow_id = await db(_readable_workflow, user, ref)
        stream = _subscribe(streams, user, live.workflow_topic(UUID(workflow_id)))
    except Problem as problem:
        return response(problem)
    ready = sse("ready", {"id": workflow_id})
    return _streaming(
        _run(streams, stream, user, still_valid, ready, partial(_prepare_workflow, workflow_id))
    )


def _prepare_workflow(workflow_id: str, user: User, item: dict[str, Any]) -> bytes | None:
    event, data = item["event"], item.get("data", {})
    if event == "resync":
        return sse(event, {})
    if event == "workflow" and _can_read_workflow(user, workflow_id):
        return sse(event, data)
    return None


def _readable_setup(user: User, ref: str) -> str:
    """The setup build's ID, if `user` manages compute (ADR 0075). Refused as reading it
    is (GET /compute/setups/{ref}): setups aren't secret, only Compute admins' to follow."""
    from iki_server.api.common import require
    from iki_server.runs.models import SetupBuild

    require(user, permissions.Action.COMPUTE_MANAGE)
    try:
        found = SetupBuild.objects.filter(pk=UUID(ref)).values_list("pk", flat=True).first()
    except ValueError:
        found = SetupBuild.objects.filter(hrid=ref.upper()).values_list("pk", flat=True).first()
    if found is None:
        raise Problem(404, "No such setup build.")
    return str(found)


def _can_manage_compute(user: User) -> bool:
    return permissions.can(user, permissions.Action.COMPUTE_MANAGE)


@passive
async def setup_events(request: HttpRequest, ref: str) -> HttpResponseBase:
    """``GET /api/v1/compute/setups/{ref}/events``: live updates about an environment setup
    build, for its page: ``ready``, then ``setup`` when its state, progress or log changes,
    and ``resync``. Only for Compute admins, checked again before each is sent."""
    try:
        user, still_valid, streams = await _authenticate_stream(request)
        setup_id = await db(_readable_setup, user, ref)
        stream = _subscribe(streams, user, live.setup_topic(UUID(setup_id)))
    except Problem as problem:
        return response(problem)
    ready = sse("ready", {"id": setup_id})
    return _streaming(_run(streams, stream, user, still_valid, ready, _prepare_setup))


def _prepare_setup(user: User, item: dict[str, Any]) -> bytes | None:
    event, data = item["event"], item.get("data", {})
    if event == "resync":
        return sse(event, {})
    if event == "setup" and _can_manage_compute(user):
        return sse(event, data)
    return None


def _prepare_batch(batch_id: str, user: User, item: dict[str, Any]) -> bytes | None:
    event, data = item["event"], item.get("data", {})
    if event == "resync":
        return sse(event, {})
    if event == "run" and _can_read_batch(user, batch_id):
        return sse(event, data)
    return None


def _prepare_run(run_id: str, user: User, item: dict[str, Any]) -> bytes | None:
    event, data = item["event"], item.get("data", {})
    if event == "resync":
        return sse(event, {})
    if event in ("run", "log") and _can_read_run(user, run_id):
        return sse(event, data)
    return None


async def _run(
    streams: Hub, stream: Stream, user: User, still_valid: Check, ready: bytes, prepare: Prepare
) -> AsyncIterator[bytes]:
    loop = asyncio.get_running_loop()
    # Spread reconnects out, so pods restarted together aren't hit at once.
    deadline = loop.time() + MAX_LIFETIME * random.uniform(0.9, 1.0)  # noqa: S311
    opened, reason = loop.time(), "disconnected"
    logger.info("realtime_stream_opened", user=str(user.pk), streams=streams.count())
    try:
        # Middleware ran in this request's thread after the view returned (saving a refreshed
        # session, say), so give its connection back to the pool before streaming for minutes.
        await db(_nothing)
        # Pages read what they show again on ``ready``: from then on, nothing is missed.
        await streams.caught_up()
        yield f"retry: {RETRY_MS}\n\n".encode() + ready
        next_check = loop.time() + HEARTBEAT
        while True:
            wait = max(min(next_check, deadline) - loop.time(), 0)
            getting = asyncio.ensure_future(stream.queue.get())
            closing = asyncio.ensure_future(streams.closing.wait())
            try:
                done, _ = await asyncio.wait(
                    {getting, closing}, timeout=wait, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                getting.cancel()
                closing.cancel()
            if streams.closing.is_set():
                reason = "shutdown"
                return
            if getting in done:
                if not await still_valid():
                    reason = "signed_out"
                    yield sse("signed_out", {})
                    return
                message = await db(prepare, user, getting.result(), streaming=True)
                if message is not None:
                    yield message
                continue
            if loop.time() >= deadline:
                reason = "lifetime"
                return
            if not await still_valid():
                reason = "signed_out"
                yield sse("signed_out", {})
                return
            yield b": keep-alive\n\n"
            next_check = loop.time() + HEARTBEAT
    finally:
        streams.unsubscribe(stream)
        logger.info(
            "realtime_stream_ended",
            user=str(user.pk),
            reason=reason,
            seconds=round(loop.time() - opened, 1),
        )


def _amendment_visible(user: User, source: str, amendment: str) -> bool:
    from iki_server.entities import access

    return access.visible(user).filter(pk__in=[source, amendment]).count() == 2


def _prepare(user: User, item: dict[str, Any]) -> bytes | None:
    """The event as sent, or None if this caller mayn't see it."""
    event, data = item["event"], item.get("data", {})
    if event == "notification":
        notification_id = str(data.get("id", ""))
        if not _visible(user, notification_id):
            return None
        return sse(event, {"id": notification_id, "unread": _unread(user)})
    if event == "notebook_amendment":
        source, amendment = data.get("source"), data.get("id")
        if source and amendment and _amendment_visible(user, source, amendment):
            return sse(event, {"source": source, "id": amendment})
        return None
    if event == "work":
        # Whose My work changed (ADR 0122): nothing in it, so the page reads its own again.
        return sse(event, {})
    if event in ("notifications_read", "resync"):
        # A resync may follow events that were missed: the count is read afresh too.
        return sse(event, {"unread": _unread(user)})
    return None

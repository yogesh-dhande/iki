"""Refuse mutating HTTP requests, with explicit exceptions for reads served by POST."""

import re
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import cast

from asgiref.sync import async_to_sync, iscoroutinefunction, sync_to_async
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import render
from django.utils.decorators import sync_and_async_middleware

from iki_server.api.problems import Problem, response
from iki_server.core import read_only, recovery_mode, standby_drain

# These operations read data or create an export of it. Other POST operations
# need admission, including upload part signing and callbacks from outside APIs.
_READ_POST = re.compile(
    r"/api/v1/(?:entities/search|components/.+/entities|helm/read|apps/check|"
    r"actions/[^/]+/[^/]+/runs/check|"
    r"entity-exports|projects/[^/]+/(?:bundles|inspection-exports|sheet-edits/check)|"
    r"notebook-entries/[^/]+/(?:result-tables/check|working-tables/preview)|"
    r"storage/scan/resolve|storage/labels|deployment/preflight|"
    r"starters/.+/preview|review-compositions/.+/check|plugins/.+/preflight|"
    r"teams/[^/]+/members/[^/]+/preview|"
    r"receipts/[^/]+/put-away/(?:preview|placeable))"
    r"|/admin/audit/export\.csv"
    r"|/worker/v1/(?:watch|jobs/[^/]+/(?:watch|files/[^/]+|checkpoints/[^/]+/download))"
)
# Sign-in and token refresh make it possible to carry on reading. The MCP
# transport dispatches each tool back through this middleware as an API request.
_TRANSPORT_POST = re.compile(
    r"/(?:mcp|csp-report/|logout/|worker/v1/token|oauth/(?:token|revoke)/|"
    r"accounts/(?:passkey/(?:login|authenticate)/|oidc/[^/]+/login/|saml/sso/(?:login|acs)/))"
)
# A lease is checked each time a long poll actually tries to claim work.
_WORKER_LEASE = "/worker/v1/lease"
# Ending or abandoning a move is how its read-only mode ends (ADR 0380): it takes the
# fence exclusively itself.
_MOVE_FINISH = re.compile(r"/api/v1/moves/[0-9a-f-]{36}/(?:end|abandon)")
# Starting a signature or OAuth consent can write before returning a form.
_WRITE_GET = re.compile(
    r"/(?:accounts/signing/[^/]+|oauth/authorize)/"
    r"|/worker/v1/collection/rules(?:/[^/]+/sources)?"
)


def _requires_write(request: HttpRequest) -> bool:
    path = request.path_info
    method = request.method
    if method in ("GET", "HEAD", "OPTIONS"):
        return bool(_WRITE_GET.fullmatch(path))
    return not (
        method == "POST"
        and (
            path == _WORKER_LEASE
            or _READ_POST.fullmatch(path)
            or _TRANSPORT_POST.fullmatch(path)
            or _MOVE_FINISH.fullmatch(path)
        )
    )


def problem(why: str) -> Problem:
    if why is read_only.CHANGING:
        return Problem(503, why, headers={"Retry-After": "5"})
    return Problem(
        409,
        f"Iki is in read-only mode. {why}",
        code="deployment_read_only",
    )


def recovery_problem(why: str) -> Problem:
    return Problem(409, f"Iki is in recovery mode. {why}", code="deployment_recovery_mode")


def refused(request: HttpRequest, why: str) -> HttpResponse:
    if (
        request.path_info.startswith(("/api/", "/worker/", "/scim/"))
        or standby_drain.current() is not None
    ):
        return response(problem(why))
    refusal = problem(why)
    result = render(request, "web/read_only.html", {"read_only_reason": why}, status=refusal.status)
    for header, value in refusal.headers.items():
        result[header] = value
    return result


def _handle(
    get_response: Callable[[HttpRequest], HttpResponseBase], request: HttpRequest
) -> HttpResponseBase:
    if request.method == "POST" and request.path_info == "/api/v1/moves":
        # Check for a receipt under an existing freeze. Release shared admission before
        # dispatch so move starts take the fence exclusively, even when two race.
        with read_only.background_window() as why:
            if why:
                if (
                    why is read_only.CHANGING
                    or not request.headers.get("Idempotency-Key")
                    or standby_drain.current() is not None
                ):
                    return refused(request, why)
                request.iki_replay_only = problem(why)  # type: ignore[attr-defined]
        return get_response(request)
    # Worker mutations and outside callbacks may change work being reconciled.
    window = (
        recovery_mode.window()
        if request.path_info.startswith(("/worker/", "/api/v1/outside-apis/callbacks/"))
        or (request.path_info == "/admin/email/" and request.POST.get("action") == "test")
        else nullcontext("")
    )
    with window as paused, read_only.background_window() as why:
        if why:
            return refused(request, why)
        if paused:
            if request.path_info == "/admin/email/" and standby_drain.current() is None:
                return render(
                    request, "web/recovery_mode.html", {"recovery_reason": paused}, status=409
                )
            return response(recovery_problem(paused))
        return get_response(request)


SyncView = Callable[[HttpRequest], HttpResponseBase]
AsyncView = Callable[[HttpRequest], Awaitable[HttpResponseBase]]


@sync_and_async_middleware
def read_only_middleware(get_response: SyncView | AsyncView) -> SyncView | AsyncView:
    if iscoroutinefunction(get_response):
        asynchronous_response = cast(AsyncView, get_response)
        fenced = sync_to_async(_handle, thread_sensitive=True)
        sync_response = async_to_sync(asynchronous_response)

        async def asynchronous(request: HttpRequest) -> HttpResponseBase:
            if _requires_write(request):
                return await fenced(sync_response, request)
            return await asynchronous_response(request)

        return asynchronous

    synchronous_response = cast(SyncView, get_response)

    def synchronous(request: HttpRequest) -> HttpResponseBase:
        if _requires_write(request):
            return _handle(synchronous_response, request)
        return synchronous_response(request)

    return synchronous

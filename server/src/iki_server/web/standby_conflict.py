"""Turn a PostgreSQL drain refusal anywhere in an HTTP request into one conflict."""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, cast

from asgiref.sync import iscoroutinefunction
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.db.backends.base.base import BaseDatabaseWrapper
from django.http import HttpRequest, HttpResponseBase
from django.utils.decorators import sync_and_async_middleware

from iki_server.api.problems import response
from iki_server.core import standby_drain
from iki_server.web.read_only import AsyncView, SyncView, problem, recovery_problem


@dataclass
class _Request:
    refusal: standby_drain.Refusal | None = None


# ASGI and Django's sync database workers share this per-request object. Keep
# the refusal if a view or middleware handles the exception internally.
_request: ContextVar[_Request | None] = ContextVar("standby_conflict", default=None)


def _execute(
    execute: Callable[..., Any],
    sql: str,
    params: Any,  # noqa: ANN401 - Django cursor wrapper protocol
    many: bool,
    context: dict[str, Any],
) -> Any:  # noqa: ANN401 - Django cursor wrapper protocol
    try:
        return execute(sql, params, many, context)
    except DatabaseError as error:
        request = _request.get()
        if request is not None and (refusal := standby_drain.refusal(error)):
            request.refusal = refusal
            # Let Django unwind and roll back. The outer middleware returns the
            # same conflict for a view, a session save or any other request work.
            raise PermissionDenied from error
        raise


def install(sender: object, connection: BaseDatabaseWrapper, **_: object) -> None:
    if _execute not in connection.execute_wrappers:
        connection.execute_wrappers.append(_execute)


def _answer(result: HttpResponseBase, request: _Request) -> HttpResponseBase:
    if request.refusal is None:
        return result
    factory = recovery_problem if request.refusal.recovery else problem
    return response(factory(request.refusal.reason))


@sync_and_async_middleware
def middleware(get_response: SyncView | AsyncView) -> SyncView | AsyncView:
    if iscoroutinefunction(get_response):
        downstream = cast(AsyncView, get_response)

        async def asynchronous(request: HttpRequest) -> HttpResponseBase:
            state = _Request()
            token = _request.set(state)
            try:
                return _answer(await downstream(request), state)
            finally:
                _request.reset(token)

        return asynchronous

    synchronous_downstream = cast(SyncView, get_response)

    def synchronous(request: HttpRequest) -> HttpResponseBase:
        state = _Request()
        token = _request.set(state)
        try:
            return _answer(synchronous_downstream(request), state)
        finally:
            _request.reset(token)

    return synchronous

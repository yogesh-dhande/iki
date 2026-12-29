"""Makes every response under ``/api/`` and ``/worker/`` an API response.

- Errors that never reached an endpoint (unknown paths, unsupported
  methods, crashes) become problem details too.
- Responses carry the caller's rate-limit headers.
- Deprecated operations publish each date as its anchor records it
  (``Deprecation`` and ``Sunset``, ADR 0411).
- 401s say how to authenticate (RFC 9110 requires ``WWW-Authenticate``):
  with a bearer token, and where to find the authorization server (RFC 9728).
"""

import sys

import psycopg
import structlog
from django.db import OperationalError
from django.http import HttpRequest, HttpResponse
from django.utils.deprecation import MiddlewareMixin
from django.views import defaults

from iki_server.api import deprecation, problems
from iki_server.api.security import bearer_challenge, rate_limit_headers

PREFIX = "/api/"
#: The workers' API (ADR 0043): problem details too, but its tokens aren't OAuth's.
WORKER_PREFIX = "/worker/"
#: Headers worth keeping when an error response is replaced.
_KEEP = ("Allow", "Retry-After", "WWW-Authenticate")


# A connection lost or refused (class 08), a server shutting down or starting up,
# or one with no connection to spare. A lost connection can also lack a SQLSTATE.
_UNREACHABLE = ("08", "57P01", "57P02", "57P03", "53300")


def server_error(request: HttpRequest) -> HttpResponse:
    """Django's error view covers admission, the operation and releasing the write lock.

    A disconnect at any of these points can leave the caller unsure whether the
    transaction committed. Its Idempotency-Key stays safe to resend (ADR 0432).
    """
    exc = sys.exception()
    if not request.path.startswith((PREFIX, WORKER_PREFIX)) or not isinstance(
        exc, OperationalError
    ):
        return defaults.server_error(request)
    cause = exc.__cause__
    if not isinstance(cause, psycopg.OperationalError):
        return defaults.server_error(request)
    if cause.sqlstate == "53100":
        detail = "Iki’s database is out of disk space. Ask your administrator to free space."
    elif cause.sqlstate is None or cause.sqlstate.startswith(_UNREACHABLE):
        detail = "Iki can’t reach its database right now. Try again shortly."
    else:
        return defaults.server_error(request)
    structlog.get_logger("iki.api").error("database_unavailable", sqlstate=cause.sqlstate)
    return problems.response(
        problems.Problem(503, detail, code="unavailable", headers={"Retry-After": "10"})
    )


class ApiResponseMiddleware(MiddlewareMixin):
    def process_response(self, request: HttpRequest, response: HttpResponse) -> HttpResponse:
        worker = request.path.startswith(WORKER_PREFIX)
        if not (worker or request.path.startswith(PREFIX)):
            return response
        if response.status_code >= 400 and not response.get("Content-Type", "").startswith(
            problems.CONTENT_TYPE
        ):
            replacement = problems.response(problems.Problem(response.status_code))
            for header in _KEEP:
                if header in response:
                    replacement[header] = response[header]
            # Keep cookies set further in (a refreshed session, the CSRF cookie).
            replacement.cookies = response.cookies
            response = replacement
        if getattr(request, "iki_replayed", False) and response.status_code < 300:
            response["Idempotent-Replayed"] = "true"
        deprecation.add_headers(request, response)
        decision = getattr(request, "iki_rate_limit", None)
        if decision is not None:
            for header, value in rate_limit_headers(decision).items():
                response[header] = value
        if response.status_code == 401 and "WWW-Authenticate" not in response:
            response["WWW-Authenticate"] = (
                'Bearer realm="iki-worker"' if worker else bearer_challenge(request)
            )
        return response

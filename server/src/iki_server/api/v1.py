"""The ``/api/v1`` NinjaAPI: routers, error handling and the OpenAPI document.

The OpenAPI document is at ``/api/v1/openapi.json``. There is no bundled
Swagger UI: it loads scripts and styles that Iki's strict CSP doesn't allow,
and any OpenAPI viewer can read the document instead.
"""

from typing import Any

import psycopg
import structlog
from botocore.exceptions import BotoCoreError, ClientError
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import OperationalError
from django.http import Http404, HttpRequest, HttpResponse
from ninja import NinjaAPI
from ninja.errors import AuthenticationError, HttpError, ValidationError
from ninja.openapi.schema import OpenAPISchema
from ninja.operation import Operation

from iki_server import __version__
from iki_server.api import (
    amounts,
    apps,
    audience,
    bundles,
    calculations,
    collections,
    comments,
    components,
    compute,
    costs,
    deployment,
    deprecation,
    entities,
    everything,
    files,
    folders,
    graph,
    helm,
    idempotency,
    inspection,
    instrument_collection,
    lists,
    me,
    moves,
    notebook_steps,
    notebook_templates,
    notebooks,
    notifications,
    outside_apis,
    plugins,
    preauthorisations,
    preconditions,
    project_pages,
    projects,
    protocols,
    qa,
    record_exports,
    record_pages,
    recovery,
    reference,
    registries,
    replays,
    request_lines,
    requests,
    review_compositions,
    reviews,
    runs,
    searches,
    service_accounts,
    setups,
    sheets,
    signatures,
    spreadsheets,
    starters,
    stock,
    storage,
    storage_scan,
    teams,
    trails,
    triggers,
    usage,
    users,
    webhooks,
    work,
    workflows,
)
from iki_server.api.inputs import strict_queries
from iki_server.api.problems import Problem, documented, from_validation, response
from iki_server.api.security import BearerAuth, SessionAuth
from iki_server.core import read_only
from iki_server.files.storage import StorageError
from iki_server.org.services import Refused
from iki_server.storage.scan_identity import ScanAmbiguous, ScanRefused

logger = structlog.get_logger("iki.api")


class _Api(NinjaAPI):
    """The API, whose OpenAPI document says how each operation answers an error."""

    def get_openapi_operation_id(self, operation: Operation) -> str:
        return operation.view_func.__name__

    def get_openapi_schema(
        self, *, path_prefix: str | None = None, path_params: dict[str, Any] | None = None
    ) -> OpenAPISchema:
        schema = super().get_openapi_schema(path_prefix=path_prefix, path_params=path_params)
        audience.document(schema)
        preconditions.document(schema)
        deprecation.document_parameters(schema)
        idempotency.document(schema, replays.CREATIONS)
        reference.streams(schema, path_prefix)
        documented(schema)
        webhooks.document(schema)
        reference.document(schema)
        return schema


api = _Api(
    title="Iki API",
    version=__version__,
    description=(
        "Iki's REST API. Operations marked x-iki-internal assemble web pages and may change. "
        "Lists use cursors. Errors are RFC 9457 problem details. "
        "Send only the query parameters and request members the operation declares. "
        "An unknown name gives 422 validation_failed with the parameter or JSON Pointer. "
        "Every response to a signed-in request, or one counted against its address, has "
        "RateLimit and RateLimit-Policy headers: what's left of the caller's allowance. "
        "Live updates (Server-Sent Events) come from GET /api/v1/events."
    ),
    urls_namespace="api-v1",
    auth=[BearerAuth(), SessionAuth()],
    docs_url=None,
    openapi_url="/openapi.json",
)

for module in (
    me,
    users,
    service_accounts,
    plugins,
    starters,
    teams,
    project_pages,
    projects,
    folders,
    qa,
    record_exports,
    record_pages,
    recovery,
    deployment,
    usage,
    # Before entities: its `/entities/assign` would otherwise be read as `/entities/{ref}`.
    work,
    entities,
    comments,
    notebook_templates,
    notebooks,
    notebook_steps,
    protocols,
    requests,
    request_lines,
    amounts,
    stock,
    storage,
    storage_scan,
    graph,
    trails,
    signatures,
    spreadsheets,
    sheets,
    registries,
    lists,
    collections,
    apps,
    helm,
    searches,
    everything,
    preauthorisations,
    runs,
    workflows,
    triggers,
    calculations,
    components,
    compute,
    reviews,
    review_compositions,
    setups,
    costs,
    outside_apis,
    files,
    bundles,
    moves,
    inspection,
    instrument_collection,
    notifications,
    webhooks,
):
    strict_queries(module.router)
    idempotency.install(module.router, replays.CREATIONS)
    api.add_router("", module.router)


@api.exception_handler(read_only.SwitchTimeoutError)
def _switch_timeout(request: HttpRequest, exc: read_only.SwitchTimeoutError) -> HttpResponse:
    return response(Problem(503, str(exc), headers={"Retry-After": "5"}))


@api.exception_handler(Problem)
def _problem(request: HttpRequest, exc: Problem) -> HttpResponse:
    return response(exc)


@api.exception_handler(ValidationError)
def _invalid(request: HttpRequest, exc: ValidationError) -> HttpResponse:
    return response(from_validation(list(exc.errors)))


@api.exception_handler(AuthenticationError)
def _unauthenticated(request: HttpRequest, exc: AuthenticationError) -> HttpResponse:
    return response(Problem(401))


@api.exception_handler(HttpError)
def _http_error(request: HttpRequest, exc: HttpError) -> HttpResponse:
    if exc.status_code == 400:
        # django-ninja's only 400: a body it couldn't parse.
        return response(Problem(400, "The request body isn’t valid JSON.", code="invalid_json"))
    return response(Problem(exc.status_code, str(exc) or None))


@api.exception_handler(Refused)
def _refused(request: HttpRequest, exc: Refused) -> HttpResponse:
    errors = [{"pointer": f"#/{exc.field}", "detail": str(exc)}] if exc.field else None
    # Some refusals say more, for clients to act on: an outside API to approve, or what
    # a launch sends to consent to (ADR 0130).
    code = getattr(exc, "code", "refused")
    extensions = getattr(exc, "extensions", None)
    return response(Problem(409, str(exc), code=code, errors=errors, extensions=extensions))


@api.exception_handler(ScanRefused)
def _scan_unavailable(request: HttpRequest, exc: ScanRefused) -> HttpResponse:
    return response(Problem(409, str(exc), code="scan_unavailable"))


@api.exception_handler(ScanAmbiguous)
def _scan_ambiguous(request: HttpRequest, exc: ScanAmbiguous) -> HttpResponse:
    extensions: dict[str, Any] = {"candidates": exc.candidates}
    if exc.index is not None:
        extensions["index"] = exc.index
    return response(Problem(409, str(exc), code="scan_ambiguous", extensions=extensions))


@api.exception_handler(Http404)
@api.exception_handler(ObjectDoesNotExist)
def _not_found(request: HttpRequest, exc: Exception) -> HttpResponse:
    return response(Problem(404))


@api.exception_handler(PermissionDenied)
def _forbidden(request: HttpRequest, exc: PermissionDenied) -> HttpResponse:
    # A refusal that says why, in people's words (a service account changing how records
    # are reviewed); any other says only that it's refused.
    return response(Problem(403, getattr(exc, "detail", None)))


@api.exception_handler(BotoCoreError)
@api.exception_handler(ClientError)
# Cloud Storage's, and its credentials' (ADR 0109).
@api.exception_handler(StorageError)
def _storage_unavailable(request: HttpRequest, exc: Exception) -> HttpResponse:
    logger.error("storage_error", error=str(exc), exc_info=exc)
    return response(
        Problem(
            503,
            "Iki can’t reach its file storage right now. Try again shortly.",
            code="storage_unavailable",
            headers={"Retry-After": "30"},
        )
    )


#: The SQLSTATEs of a database Iki can't reach: a connection lost or refused (class 08),
#: a server shutting down or starting up, or one with no connection to spare.
_UNREACHABLE = ("08", "57P01", "57P02", "57P03", "53300")


@api.exception_handler(OperationalError)
def _database_unavailable(request: HttpRequest, exc: OperationalError) -> HttpResponse:
    # psycopg's error says what failed. One with no SQLSTATE never reached the server, or
    # lost it: a refused or dropped connection, or none free in the pool in time.
    cause = exc.__cause__
    if not isinstance(cause, psycopg.OperationalError) or not (
        cause.sqlstate is None or cause.sqlstate.startswith(_UNREACHABLE)
    ):
        raise exc
    # The request's transaction rolled back, or committed with its Idempotency-Key's
    # receipt: sending it again with the key makes it once either way (ADR 0432).
    logger.error("database_unavailable", error=str(exc), exc_info=exc)
    return response(
        Problem(
            503,
            "Iki can’t reach its database right now. Try again shortly.",
            code="unavailable",
            headers={"Retry-After": "10"},
        )
    )


@api.exception_handler(Exception)
def _unexpected(request: HttpRequest, exc: Exception) -> Any:  # noqa: ANN401
    # Let Django log it and answer 500; ProblemMiddleware turns that into a problem.
    raise exc


urlpatterns = api.urls

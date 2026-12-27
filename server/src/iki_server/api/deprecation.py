"""One notice for an operation or a field (ADR 0411).

@router.get("/things")
@deprecated(since="0.3", use="GET /items")
def things(request): ...

label: Annotated[str, deprecated(since="0.3", use="name")]
"""

from __future__ import annotations

import calendar
import functools
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, TypeVar

from django.http import HttpRequest, HttpResponse
from django.utils.http import http_date
from ninja.decorators import decorate_view
from ninja.operation import Operation
from ninja.utils import contribute_operation_callback
from pydantic import GetJsonSchemaHandler
from pydantic_core import CoreSchema

from iki_spec import migration_api, releases

__all__ = ["Deprecation", "add_headers", "deprecated", "document_parameters", "headers"]

View = TypeVar("View", bound=Callable[..., Any])


@dataclass(frozen=True)
class Deprecation:
    since: str
    use: str
    link: str | None = None

    def __post_init__(self) -> None:
        if not any(a.version == self.since for a in migration_api.anchors()):
            raise ValueError(f"Name the release anchor that deprecates it, got {self.since!r}.")
        if not self.use.strip():
            raise ValueError("Name the replacement for a deprecated form.")

    @property
    def sunset(self) -> date | None:
        anchors = migration_api.anchors()
        lines = releases.deprecation_lines(self.since, migration_api.lts_lines(anchors))
        if not lines:
            return None
        start = next(a.released_on for a in anchors if a.release == lines[0])
        if start is None:
            return None
        # The retaining line receives fixes for 24 months, including a leap-day start.
        year = start.year + 2
        return start.replace(
            year=year, day=min(start.day, calendar.monthrange(year, start.month)[1])
        )

    def _notice(self) -> dict[str, Any]:
        return {"deprecated": True, "x-iki-deprecated-since": self.since, "x-iki-use": self.use}

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        return {**handler(schema), **self._notice()}

    def _document(self, operation: Operation) -> None:
        operation.deprecated = True
        operation.openapi_extra = {**(operation.openapi_extra or {}), **self._notice()}

    def _mark(self, run: View) -> View:
        @functools.wraps(run)
        def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            request.iki_deprecation = self  # type: ignore[attr-defined]
            return run(request, *args, **kwargs)

        return wrapper  # type: ignore[return-value]

    def __call__(self, view: View) -> View:
        contribute_operation_callback(view, self._document)
        # Mark the request before Ninja checks credentials and inputs, including refusals.
        return decorate_view(self._mark)(view)


def deprecated(*, since: str, use: str, link: str | None = None) -> Deprecation:
    return Deprecation(since=since, use=use, link=link)


def document_parameters(schema: dict[str, Any]) -> None:
    # Ninja copies deprecated to each parameter. Keep its release and replacement
    # alongside it, as on a request or response property.
    for path in schema["paths"].values():
        for operation in path.values():
            for parameter in operation.get("parameters", []):
                if parameter.get("deprecated"):
                    for key in ("x-iki-deprecated-since", "x-iki-use"):
                        parameter[key] = parameter["schema"][key]


def headers(info: Deprecation) -> dict[str, str]:
    """Send each date as soon as its release anchor records it."""
    out: dict[str, str] = {}
    anchor = migration_api.anchor_of(info.since)
    if anchor and anchor.released_on:
        # RFC 9745: a structured-field date, seconds since the epoch.
        out["Deprecation"] = f"@{calendar.timegm(anchor.released_on.timetuple())}"
    if sunset := info.sunset:
        out["Sunset"] = http_date(calendar.timegm(sunset.timetuple()))
    if info.link:
        out["Link"] = f'<{info.link}>; rel="deprecation"; type="text/html"'
    return out


def add_headers(request: HttpRequest, response: HttpResponse) -> None:
    info = getattr(request, "iki_deprecation", None)
    if isinstance(info, Deprecation):
        for name, value in headers(info).items():
            if name == "Link" and "Link" in response:
                response["Link"] = f"{response['Link']}, {value}"
            else:
                response[name] = value

"""Release dates and replacements are shared by OpenAPI and HTTP (ADR 0411)."""

from datetime import date
from typing import Annotated

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory
from ninja import Router, Schema
from ninja.errors import ValidationError

from iki_server.api.deprecation import deprecated, headers
from iki_server.api.middleware import ApiResponseMiddleware
from iki_server.api.v1 import _Api, _invalid
from iki_spec import migration_api
from iki_spec.migration_api import Anchor


@pytest.fixture
def anchors(monkeypatch: pytest.MonkeyPatch) -> list[Anchor]:
    rows = [
        Anchor((0, 1), "a", {}, lts=True, released_on=date(2026, 3, 1)),
        Anchor((0, 3), "b", {}, released_on=date(2027, 3, 1)),
    ]
    monkeypatch.setattr(migration_api, "anchors", lambda: tuple(rows))
    return rows


def test_only_published_dates_are_sent(anchors: list[Anchor]) -> None:
    info = deprecated(since="0.3", use="name")
    assert headers(info) == {"Deprecation": "@1803859200"}
    anchors.append(Anchor((0, 4), "c", {}, lts=True))
    assert headers(info) == {"Deprecation": "@1803859200"}
    assert headers(deprecated(since="0.4", use="name")) == {}
    anchors[-1] = Anchor((0, 4), "c", {}, lts=True, released_on=date(2028, 2, 29))
    assert info.sunset == date(2030, 2, 28)
    assert deprecated(since="0.4", use="name").sunset == info.sunset


def test_a_notice_names_an_anchor_and_a_replacement(anchors: list[Anchor]) -> None:
    with pytest.raises(ValueError, match="release anchor"):
        deprecated(since="0.2", use="name")
    with pytest.raises(ValueError, match="replacement"):
        deprecated(since="0.3", use=" ")


def test_operation_parameter_and_field_publish_their_own_notice(anchors: list[Anchor]) -> None:
    anchors.append(Anchor((0, 4), "c", {}, lts=True, released_on=date(2027, 6, 1)))
    router = Router()

    class Thing(Schema):
        label: Annotated[str, deprecated(since="0.3", use="name")]
        name: str

    @router.get("/things", response=Thing)
    @deprecated(since="0.3", use="GET /items", link="https://ikisci.org/docs/items")
    def things(
        request: HttpRequest, text: Annotated[str, deprecated(since="0.3", use="q")]
    ) -> dict[str, str]:
        return {"label": text, "name": text}

    api = _Api(urls_namespace="deprecated")
    api.exception_handler(ValidationError)(_invalid)
    api.add_router("", router)
    schema = api.get_openapi_schema(path_prefix="/")
    operation = schema["paths"]["/things"]["get"]
    assert not operation.get("security")
    fields = schema["components"]["schemas"]["Thing"]["properties"]
    assert "deprecated" not in fields["name"]
    for part, replacement in (
        (operation, "GET /items"),
        (operation["parameters"][0], "q"),
        (fields["label"], "name"),
    ):
        assert part["deprecated"] is True
        assert part["x-iki-deprecated-since"] == "0.3"
        assert part["x-iki-use"] == replacement

    view = api._get_bound_routers()[-1].path_operations["/things"].operations[0]
    for query, status in [({"text": "things"}, 200), ({}, 422)]:
        request = RequestFactory().get("/api/v1/things", query)
        response = view.run(request)
        assert isinstance(response, HttpResponse)
        assert response.status_code == status
        if status == 200:
            response["Link"] = '</more>; rel="next"'
        response = ApiResponseMiddleware(lambda r: HttpResponse()).process_response(
            request, response
        )
        assert response["Deprecation"] == "@1803859200"
        assert response["Sunset"] == "Fri, 01 Jun 2029 00:00:00 GMT"
        prefix = '</more>; rel="next", ' if status == 200 else ""
        assert response["Link"] == prefix + (
            '<https://ikisci.org/docs/items>; rel="deprecation"; type="text/html"'
        )


def test_other_operations_send_no_deprecation_headers() -> None:
    request = RequestFactory().get("/api/v1/things")
    response = ApiResponseMiddleware(lambda r: HttpResponse()).process_response(
        request, HttpResponse("{}", content_type="application/json")
    )
    assert "Deprecation" not in response
    assert "Sunset" not in response

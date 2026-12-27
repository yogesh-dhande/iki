"""A release preserves every form whose notice has yet to run its course."""

import gzip
import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from openapi_compat import SDK, SNAPSHOTS, Comparison, Document, baselines, freeze

from iki_server import __version__
from iki_server.api.v1 import api
from iki_spec import migration_api
from iki_spec.migration_api import Anchor


def test_the_api_keeps_the_anchored_contract() -> None:
    current = json.loads(json.dumps(api.get_openapi_schema()))
    assert current["info"]["version"] == __version__
    for path in baselines(__version__, SNAPSHOTS):
        if path == SDK:
            old = json.loads(path.read_text())
        else:
            old = json.loads(gzip.decompress(path.read_bytes()))
            assert old["info"]["version"] == f"{path.name.removesuffix('.json.gz')}.0"
            if __version__ == old["info"]["version"]:
                assert old == current, "The release must match its frozen OpenAPI document."
        problems = Comparison(old, current).problems()
        assert not problems, f"API changes since {path.name}:\n" + "\n".join(problems)


@pytest.fixture
def anchors(monkeypatch: pytest.MonkeyPatch) -> list[Anchor]:
    rows = [Anchor((1, 0), "a", {}, lts=True)]
    monkeypatch.setattr(migration_api, "anchors", lambda: tuple(rows))
    return rows


def test_publication_freezes_the_baseline(tmp_path: Path, anchors: list[Anchor]) -> None:
    sdk = tmp_path / "sdk.json"
    directory = tmp_path / "openapi"
    sdk.write_text('{"info":{"version":"1.0.0.dev0"}}')
    freeze(sdk, directory)
    assert baselines("1.0.0.dev0", directory) == [SDK]
    with pytest.raises(AssertionError, match="released_on"):
        baselines("1.0.0", directory)
    anchors[0] = Anchor((1, 0), "a", {}, lts=True, released_on=date(2027, 1, 1))
    sdk.write_text('{"info":{"version":"1.0.0"}}')
    freeze(sdk, directory)
    first = directory / "1.0.json.gz"
    assert baselines("1.0.0", directory) == [first]
    sdk.write_text('{"info":{"version":"1.0.0"},"paths":{}}')
    freeze(sdk, directory)
    assert gzip.decompress(first.read_bytes()) == b'{"info":{"version":"1.0.0"}}'
    anchors.append(Anchor((1, 1), "b", {}, released_on=date(2027, 2, 1)))
    sdk.write_text('{"info":{"version":"1.1.0"}}')
    freeze(sdk, directory)
    second = directory / "1.1.json.gz"
    assert baselines("1.1.0", directory) == [first, second]
    assert baselines("1.1.1", directory) == [second]
    second.unlink()
    with pytest.raises(AssertionError, match="one OpenAPI document"):
        baselines("1.1.1", directory)


def _document() -> Document:
    item = {"$ref": "#/components/schemas/Item"}
    body = {"content": {"application/json": {"schema": item}}}
    return {
        "info": {"version": "1.1.0"},
        "paths": {
            "/items": {
                "post": {
                    "operationId": "add_item",
                    "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}],
                    "requestBody": body,
                    "responses": {"201": deepcopy(body)},
                }
            }
        },
        "components": {
            "schemas": {
                "Item": {
                    "type": "object",
                    "properties": {
                        "next": {"anyOf": [item, {"type": "null"}]},
                        "labels": {"type": "array", "items": {"type": "string"}},
                        "grade": {"type": "number", "minimum": 0},
                        "state": {"type": "string", "enum": ["a", "b"]},
                    },
                }
            }
        },
    }


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        ("paths /items", None, "removed"),
        ("paths /items post operationId", "create_item", "renamed"),
        ("paths /items post parameters 0 name", "text", "q parameter removed"),
        ("paths /items post parameters 0 schema type", "integer", "type changed"),
        ("paths /items post parameters 0 required", True, "q parameter now required"),
        ("paths /items post requestBody required", True, "body now required"),
        ("paths /items post responses 201", None, "status 201 removed"),
        ("components schemas Item required", ["id"], "now required"),
        ("components schemas Item properties state enum", ["a"], "values narrowed"),
        ("components schemas Item properties grade type", "integer", "type changed"),
        ("components schemas Item properties grade minimum", 1, "minimum increased"),
        ("components schemas Item properties next anyOf 1", None, "alternative null"),
        ("components schemas Item properties labels items maxLength", 3, "maxLength"),
    ],
)
def test_a_breaking_change_names_the_operation_and_member(
    path: str, value: object, reason: str
) -> None:
    current = _document()
    *parts, key = path.split()
    node: Any = current
    for part in parts:
        node = node[int(part)] if isinstance(node, list) else node[part]
    if value is None:
        if isinstance(node, list):
            node.pop(int(key))
        else:
            del node[key]
    else:
        node[key] = value
    (problem,) = Comparison(_document(), current).problems()
    assert "POST /items" in problem and reason in problem


def test_an_output_key_stays_present_on_every_response() -> None:
    old = _document()
    del old["paths"]["/items"]["post"]["requestBody"]
    old["components"]["schemas"]["Item"]["required"] = ["labels"]
    new = deepcopy(old)
    item = new["components"]["schemas"]["Item"]
    item["required"] = []
    (problem,) = Comparison(old, new).problems()
    assert "response 201: labels no longer guaranteed" in problem
    fields = item["properties"]
    fields["names"] = fields.pop("labels")
    (problem,) = Comparison(old, new).problems()
    assert "response 201: labels removed" in problem


def test_widening_and_optional_additions_are_compatible() -> None:
    new = _document()
    fields = new["components"]["schemas"]["Item"]["properties"]
    fields["state"]["enum"].append("c")
    fields["name"] = {"type": "string"}
    fields["next"]["anyOf"].reverse()
    new["paths"]["/items"]["post"]["parameters"].append(
        {"name": "project", "in": "query", "schema": {"type": "string"}}
    )
    assert not Comparison(_document(), new).problems()


@pytest.mark.parametrize("element", ["operation", "parameter", "field"])
def test_only_a_published_notice_can_allow_removal_on_the_following_line(
    anchors: list[Anchor], element: str
) -> None:
    anchors.extend(
        [
            Anchor((1, 1), "b", {}, released_on=date(2027, 2, 1)),
            Anchor((1, 2), "c", {}, lts=True, released_on=date(2028, 1, 1)),
        ]
    )
    old = _document()
    new = deepcopy(old)
    operation = old["paths"]["/items"]["post"]
    if element == "operation":
        notice = operation
        new["paths"].clear()
    elif element == "parameter":
        notice = operation["parameters"][0]
        new["paths"]["/items"]["post"]["parameters"].clear()
    else:
        notice = old["components"]["schemas"]["Item"]["properties"]["grade"]
        new["components"]["schemas"]["Item"]["properties"].pop("grade")
    notice.update({"deprecated": True, "x-iki-deprecated-since": "1.1", "x-iki-use": "score"})
    for version in ("1.2.0", "1.2.3", "1.3.0", "2.0.0"):
        new["info"]["version"] = version
        assert Comparison(old, new).problems()
    anchors.append(Anchor((2, 0), "d", {}, lts=True))
    assert not Comparison(old, new).problems()
    del notice["x-iki-use"]
    assert Comparison(old, new).problems()


def test_a_later_notice_cannot_claim_an_earlier_line(anchors: list[Anchor]) -> None:
    anchors.append(Anchor((1, 1), "b", {}))
    current = _document()
    current["paths"]["/items"]["post"].update(
        {"deprecated": True, "x-iki-deprecated-since": "1.0", "x-iki-use": "POST /records"}
    )
    assert Comparison(_document(), current).problems()


def test_only_pages_published_as_internal_can_change_freely() -> None:
    old = _document()
    internal = deepcopy(old)
    internal["paths"]["/items"]["post"]["x-iki-internal"] = True
    assert Comparison(old, internal).problems() == ["POST /items: public operation made internal"]
    assert not Comparison(internal, {**old, "paths": {}}).problems()

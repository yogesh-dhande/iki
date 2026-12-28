"""The published reference and its executable examples (ADR 0429)."""

import json
from collections import defaultdict
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from iki_server.api import descriptions, examples, reference
from iki_server.api.v1 import api

type Document = dict[str, Any]


@pytest.fixture(scope="module")
def document() -> Document:
    return dict(json.loads(json.dumps(api.get_openapi_schema())))


def test_descriptions(document: Document) -> None:
    """Show the writer each missing description once, with every place that uses it."""
    missing: dict[str, set[str]] = defaultdict(set)
    inputs = set()
    operations = set()

    def check(label: str, value: str, owner: str) -> None:
        if not value or not value.strip() or "TODO" in value:
            missing[label].add(owner)

    for section in ("paths", "webhooks"):
        for path, methods in document[section].items():
            for method, op in methods.items():
                if op.get("x-iki-internal"):
                    continue
                name = op.get("operationId", path)
                owner = f"{method.upper()} {path}"
                operations.add(name)
                check(name, op.get("description", ""), owner)
                if section == "paths":
                    check(f"{name} summary", op.get("summary", ""), owner)
                for param in op.get("parameters", []):
                    key = reference.parameter_key(path, name, param)
                    inputs.add(key)
                    check(key, param.get("description", ""), name)
                for status, response in op["responses"].items():
                    if "text/event-stream" in response.get("content", {}):
                        check("STREAM_RESPONSE", response.get("description", ""), name)
                    for header, field in response.get("headers", {}).items():
                        if "$ref" in field:
                            field = document["components"]["headers"][field["$ref"].split("/")[-1]]
                        check(f"{status} {header}", field.get("description", ""), name)
    assert not descriptions.OPERATIONS.keys() - operations
    assert not descriptions.INPUTS.keys() - inputs
    if missing:
        pytest.fail(
            "\n".join(
                f"{key}: {', '.join(sorted(names))}" for key, names in sorted(missing.items())
            ),
            pytrace=False,
        )


def test_summaries_are_sentence_case(document: Document) -> None:
    """A summary reads as a sentence, not as the title Ninja makes from the view's name."""
    titled = []
    for path, methods in document["paths"].items():
        for method, op in methods.items():
            if op.get("x-iki-internal"):
                continue
            name, summary = op["operationId"], op.get("summary", "")
            rest = summary.split()[1:]
            if summary == reference.generated(name) or (
                len(rest) > 1 and all(word[0].isupper() for word in rest)
            ):
                titled.append(f"{name}: {summary!r} ({method.upper()} {path})")
            if name in descriptions.SUMMARIES:
                # A view that names its own summary leaves this one unused.
                assert summary == descriptions.SUMMARIES[name], name
    assert not titled, "\n".join(titled)


def test_examples_match_their_schemas(document: Document) -> None:
    families: set[str] = set()
    shown: set[str] = set()
    attached: set[str] = set()
    for methods in document["paths"].values():
        for op in methods.values():
            if op.get("x-iki-internal"):
                continue
            families.update(op["tags"])
            for part in (op.get("requestBody", {}), *op["responses"].values()):
                for media, content in part.get("content", {}).items():
                    if "example" not in content:
                        continue
                    schema = {"components": document["components"], **content["schema"]}
                    validator = Draft202012Validator(
                        schema, format_checker=Draft202012Validator.FORMAT_CHECKER
                    )
                    validator.validate(content["example"])
                    if media == "application/json":
                        shown.update(op["tags"])
                        attached.add(op["operationId"])
    assert shown == families
    assert not (examples.REQUESTS.keys() | examples.RESPONSES.keys()) - attached


def test_response_headers_belong_to_their_operation(document: Document) -> None:
    created = set()
    for methods in document["paths"].values():
        for op in methods.values():
            if "Location" in op["responses"].get("201", {}).get("headers", {}):
                created.add(op["operationId"])
            inputs = {parameter["name"] for parameter in op.get("parameters", [])}
            for status, response in op["responses"].items():
                headers = response.get("headers", {})
                if "Idempotent-Replayed" in headers:
                    assert status.startswith("2") and "Idempotency-Key" in inputs, op["operationId"]
                if "Location" in headers:
                    assert status in {"200", "201", "302"}, op["operationId"]
    assert created == reference._CREATED

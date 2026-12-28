"""The published names and representations for filters and fields (ADR 0291)."""

import json
from collections.abc import Iterator
from typing import Any

from iki_server.api.v1 import api

type Schema = dict[str, Any]

# A role grant exposes the account as user. The person filters on histories name actors.
_ACCOUNT_FILTER = "/api/v1/registries/{registry_id}/roles"
# These are complete searches and document content, not free-text filters.
_CONTENT = {
    "IntakeIn.types",  # A replacement set of accepted types, not a filter.
    "CollectionIn.search",
    "ComponentEntitiesIn.search",
    "RecordExportIn.search",
    "SavedSearchIn.query",
    "SavedSearchPatch.query",
    "ChecklistItem.text",
    "ProseSpan.text",
}
# These mark an instant when something began. A lapse lists changes since a transition.
_INSTANTS = {"BackupAlertOut", "FiringOut", "RelabelledOut", "RunScanWaitOut", "TriggerFiredOut"}
# The amount of material includes a unit, or describes what units the type admits.
_QUANTITIES = {"AmountIn", "AmountOut", "TypeAmountOut"}
_SORT_FIELDS = {"created_at", "updated_at", "acquired_at", "name", "position", "due"}
_ALIASES = {
    "search",
    "text",
    "query",
    "types",
    "project_id",
    "project_slug",
    "page_size",
    "page",
    "since",
    "until",
    "acquired_from",
    "acquired_to",
    "from_",
    "descending",
    "then",
    "direction",
    "order",
    "order_by",
    "sort_by",
}


def variants(schema: Schema) -> Iterator[Schema]:
    for variant in schema.get("anyOf", [schema]):
        if variant.get("type") != "null":
            yield variant


def body_models(schema: object, models: dict[str, Schema], seen: set[str]) -> None:
    """Follow lists, maps, unions and recursive request types once each."""
    if isinstance(schema, list):
        for item in schema:
            body_models(item, models, seen)
    if isinstance(schema, dict):
        if ref := schema.get("$ref"):
            name = ref.split("/")[-1]
            if name not in seen:
                seen.add(name)
                body_models(models[name], models, seen)
        for value in schema.values():
            body_models(value, models, seen)


def check_sort(schema: Schema, where: str) -> None:
    if schema.get("type") == "array":
        assert schema["items"]["type"] == "string", where
        assert schema["items"]["pattern"] == r"^-?[a-zA-Z_][a-zA-Z_0-9]*$", where
    else:
        assert schema["type"] == "string" and schema.get("enum"), where
        assert all(key.removeprefix("-") in _SORT_FIELDS for key in schema["enum"]), where


def check_filter(name: str, schema: Schema, where: str) -> None:
    assert name not in _ALIASES, where
    for value in variants(schema):
        item = value.get("items", value)
        if name == "project":
            assert item.get("format") == "uuid", where
        if name in {"type", "q", "cursor", "slug"}:
            assert item.get("type") == "string", where
        if name == "limit":
            assert (value["minimum"], value["maximum"], value["default"]) == (1, 100, 50), where
        if name == "sort":
            check_sort(value, where)


def test_the_openapi_glossary() -> None:
    document = json.loads(json.dumps(api.get_openapi_schema()))
    schemas = document["components"]["schemas"]
    state = schemas["StateOut"]
    assert "blocks_amount" in state["required"]
    assert state["properties"]["blocks_amount"]["type"] == "boolean"
    assert "holds_amount" not in state["properties"]
    rule = schemas["RuleOut"]["properties"]
    assert "review_required" in rule and "hold" not in rule

    bodies: set[str] = set()
    for path, operations in document["paths"].items():
        for operation in operations.values():
            body_models(operation.get("requestBody"), schemas, bodies)
            query = {}
            for parameter in operation.get("parameters", []):
                name = parameter["name"]
                if parameter["in"] != "query":
                    assert "slug" not in name, path
                    continue
                query[name] = parameter["schema"]
                where = f"{path}?{name}"
                if "slug" in name:
                    assert name == "slug" and path in {"/api/v1/projects", "/api/v1/teams"}, where
                if name == "user":
                    assert path == _ACCOUNT_FILTER, where
                check_filter(name, query[name], where)
                if name in {"from", "to"}:
                    assert all(v.get("format") == "date" for v in variants(query[name])), where
            assert ("from" in query) == ("to" in query), path
            assert not {"status", "state"} <= query.keys(), path

    for model, schema in schemas.items():
        for name, field in schema.get("properties", {}).items():
            where = f"{model}.{name}"
            if model in bodies and where not in _CONTENT:
                assert "slug" not in name, where
                check_filter(name, field, where)
            for value in variants(field):
                check_field(model, name, value, where)


def check_field(model: str, name: str, value: Schema, where: str) -> None:
    if name == "sort":
        check_sort(value, where)
    assert name not in {"then", "descending", "until", "acquired_from", "acquired_to"}, where
    if name == "since":
        if model == "LapseOut":
            assert value["type"] == "array"
        else:
            assert model in _INSTANTS and value["format"] == "date-time", where
    if name == "amount" and "$ref" in value:
        assert value["$ref"].split("/")[-1] in _QUANTITIES, where
    elif name == "cost" and model == "RunOut":
        # A run reports a breakdown, including its currency and machine time.
        assert value["$ref"].endswith("/RunCostOut")
    elif (
        name
        in {
            "amount",
            "spent",
            "remaining",
            "reserved",
            "cost",
            "price_per_hour",
            "timeout_cost",
            "typical",
            "per_call",
            "per_cpu_hour",
            "per_gpu_hour",
            "per_memory_gib_hour",
        }
        or where == "RunCostOut.apis"
    ):
        assert value.get("type") == "string", where
    elif where == "ApiPriceOut.usage":
        assert value["additionalProperties"]["type"] == "string"

"""The published names and representations for filters and fields (ADR 0291)."""

import ast
import inspect
import json
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from deploy.dev import sso

from iki import Client
from iki_cli.main import build_parser
from iki_server.api.storage import MovesIn
from iki_server.api.v1 import api
from iki_server.mcp import catalogue, tools

type Schema = dict[str, Any]

# A role grant exposes the account as user. The person filters on histories name actors.
_ACCOUNT_FILTER = "/api/v1/registries/{registry_id}/roles"
# These are complete searches and document content, not free-text filters.
_CONTENT = {
    "IntakeIn.types",  # A replacement set of accepted types, not a filter.
    "CollectionIn.search",
    "ComponentEntitiesIn.search",
    "EntityExportIn.search",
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


def _routes(expr: ast.expr, variables: dict[str, ast.expr]) -> Iterator[str]:
    """Follow a tool's path template through a local name or conditional."""
    match expr:
        case ast.Constant(value=str(value)):
            yield value
        case ast.Call(func=ast.Name(id="path"), args=[template, *_]):
            yield from _routes(template, variables)
        case ast.IfExp(body=left, orelse=right):
            yield from _routes(left, variables)
            yield from _routes(right, variables)
        case ast.Name(id=name):
            yield from _routes(variables[name], variables)
        case ast.JoinedStr(
            values=[ast.FormattedValue(value=base), ast.Constant(value=str(suffix))]
        ):
            for prefix in _routes(base, variables):
                yield prefix + suffix
        case _:
            raise AssertionError(f"Unknown MCP route expression {ast.unparse(expr)}")


def _route(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)


def _operations(source: str, document: Schema) -> Iterator[tuple[str, list[str]]]:
    """Check every possible REST call, including branches a fixture might miss."""
    operations = {
        (method.upper(), _route(path.removeprefix("/api/v1"))): spec["operationId"]
        for path, methods in document["paths"].items()
        for method, spec in methods.items()
    }
    for tool in ast.walk(ast.parse(source)):
        if not isinstance(tool, ast.AsyncFunctionDef) or not tool.decorator_list:
            continue
        variables = {
            name.id: node.value
            for node in ast.walk(tool)
            if isinstance(node, ast.Assign)
            for name in node.targets
            if isinstance(name, ast.Name)
        }
        called: set[str] = set()
        routes: Iterator[str]
        for node in ast.walk(tool):
            if not isinstance(node, ast.Await):
                continue
            match node.value:
                case ast.Call(
                    func=ast.Name(id="call"), args=[ast.Constant(value=str(method)), url, *_]
                ):
                    routes = _routes(url, variables)
                case ast.Call(func=ast.Name(id="_every" | "_walk"), args=[url, *_]):
                    method, routes = "GET", _routes(url, variables)
                case ast.Call(func=ast.Attribute(attr="every_tool")):
                    continue
                case _:
                    raise AssertionError(f"Check operations for {tool.name}")
            for path in routes:
                called.add(operations[method, _route(path)])
        yield tool.name, sorted(called)


_ROOT = Path(__file__).resolve().parents[2]
_SDK = _ROOT / "web/packages/sdk/src"
# Cost and usage journals, external source identifiers and verbs (ADR 0291).
_OTHER_RECORDS = {
    "/api/v1/compute/costs/records.csv",
    "org_cost_records",
    "UsagePageOut.records",
    "FetchedAgainOut.record",
    "Costs.records",
    "Notebooks.record_protocol_step",
    "record_notebook_protocol_step",
}


def _name(name: str, owner: str = "") -> None:
    where = f"{owner}.{name}" if owner else name
    if where not in _OTHER_RECORDS:
        assert not re.search(r"(?<![a-zA-Z])records?(?![a-zA-Z])|Records?(?![a-z])", name), where


def _fields(schema: Schema, owner: str) -> None:
    for field, value in schema.get("properties", {}).items():
        _name(field, owner)
        for variant in variants(value):
            for literal in variant.get("enum", [variant.get("const")]):
                if isinstance(literal, str):
                    _name(literal, f"{owner}.{field}")
    for model, nested in schema.get("$defs", {}).items():
        _name(model)
        _fields(nested, model)


async def test_names_across_clients() -> None:
    """Read the name pairs in ADR 0291 and check the clients and every tool's calls."""
    document = json.loads(json.dumps(api.get_openapi_schema()))
    for path, methods in document["paths"].items():
        _name(path)
        for operation in methods.values():
            _name(operation["operationId"])
            for param in operation.get("parameters", []):
                _name(param["name"], path)
    for model, schema in document["components"]["schemas"].items():
        _name(model)
        _fields(schema, model)

    calls = dict(_operations(inspect.getsource(tools.build), document))
    listed = await tools.build().every_tool()
    assert calls.keys() == {tool.name for tool in listed}
    for tool in listed:
        _name(tool.name)
        _fields(tool.input_schema, tool.name)
        entry = catalogue.entries()[tool.name]
        _name(entry.area)
        assert list(entry.operations) == calls[tool.name], tool.name

    arguments = {tool.name: tool.input_schema["properties"] for tool in listed}
    shared = {
        "get_file": ("files.get", "entities_cursor"),
        "export_inspection": ("inspections.start", "entities"),
        "list_notebook_mentions": ("notebooks.mentioned_in", "entity_id"),
        "list_notebook_entries": ("notebooks.list", "q"),
        "list_upstream": ("entities.upstream", "type"),
        "list_downstream": ("entities.downstream", "type"),
    }
    assert "archived" in arguments["set_entity_archived"]
    # The TypeScript client takes its methods from the generated paths interface.
    schema_ts = (_SDK / "schema.ts").read_text()
    index = (_SDK / "index.ts").read_text()
    for name in re.findall(r"^export (?:type|class|function|const|interface) (\w+)", index, re.M):
        _name(name)
    paths = dict(re.findall(r'^    "(/api/v1/[^"]+)": \{(.*?)^    \};', schema_ts, re.M | re.S))

    with Client("https://example.test", token="test") as client:
        for tool_name, (method_name, parameter) in shared.items():
            resource, member = method_name.split(".")
            assert parameter in arguments[tool_name]
            assert (
                parameter
                in inspect.signature(getattr(getattr(client, resource), member)).parameters
            )
        for part, aliases in (
            (client.entities, {"history", "split", "lineage", "impact"}),
            (client.entries, {"history", "add_to"}),
            (client.inspections, {"download_link"}),
            (client.review_assignments, {"inbox"}),
        ):
            assert aliases.isdisjoint(dir(part))
        for resource, part in vars(client).items():
            if resource.startswith("_"):
                continue
            _name(resource)
            for name, method in inspect.getmembers(type(part), inspect.isfunction):
                if name.startswith("_"):
                    continue
                _name(name, type(part).__name__)
                for key in inspect.signature(method).parameters:
                    _name(key, name)
        glossary = next((_ROOT / "docs/adr").glob("0291-*.md")).read_text()
        rows = re.findall(r"^\| +`(GET|PATCH|POST) (/[^`]+)` +\|(.+)$", glossary, re.M)
        assert rows
        for method, suffix, names in rows:
            path = "/api/v1" + suffix
            operation_id, tool_name, python = (cell.strip(" `") for cell in names.split("|")[:3])
            verb = method.lower()
            assert document["paths"][path][verb]["operationId"] == operation_id
            assert f'{verb}: operations["{operation_id}"]' in paths[path]
            if tool_name != "—":
                assert operation_id in calls[tool_name]
            if python != "—":
                for method_name in python.split(","):
                    resource, member = method_name.strip(" `").split(".")
                    assert callable(getattr(getattr(client, resource), member))


def test_cli_uses_entity_for_a_bundle_selection() -> None:
    command = ["bundle", "export", "project", "--reason", "Archive"]
    args = build_parser().parse_args([*command, "--entity", "SMP-000001"])
    assert args.entity == ["SMP-000001"]


def test_dev_scenarios_send_entity_moves() -> None:
    body = sso.moves_body([({"id": "TUBE-000001"}, {"id": "BOX-000001"}, "A1")], "Store")
    assert MovesIn.model_validate(body).moves[0].entity == "TUBE-000001"


# An instruction to call a tool is a client too. Include inline examples, skills and the
# docs site's samples, as well as fenced code blocks. Ordinary prose still uses the noun record.
_SDK_CALL = re.compile(r"\b(?:iki|client)\.(\w+)\.(\w+)\(")
_RETIRED = re.compile(
    r"\b(?:get_entity_history|get_lineage|get_impact|list_notebook_file_records"
    r"|get_(?:file|entity_export|inspection_export)_download_link"
    r"|list_record_(?:folders|organization_events)|(?:check|save)_record_sheet"
    r"|records_cursor|entry_records|searched_records)\b"
    r"|/mcp\?areas=(?:\w+,)*records\b|--record\b|/records-page\b"
    r"|/(?:files|file-blocks|entries)/[^/\s]+/records\b"
    r"|\b(?:entries|entities)\.(?:history|add_to|lineage|impact)\("
    r"|(?<![.\w])entities\.split\("
    r"|\binspections\.download_link\(|\breview_assignments\.inbox\("
)


def test_examples_and_caller_names() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    with Client("https://example.test", token="test") as client:
        for name in filter(None, tracked.split("\0")):
            path = _ROOT / name
            docs = path.suffix in {".md", ".mdx", ".astro"}
            if not docs:
                if path.suffix not in {".py", ".sh", ".ts", ".tsx", ".js", ".yaml", ".yml", ".tpl"}:
                    continue
                if name.startswith(("server/tests/", "spec/")):
                    continue
            source = path.read_text()
            if found := _RETIRED.search(source):
                raise AssertionError(f"{name} uses {found.group()}")
            if docs:
                for resource, method in _SDK_CALL.findall(source):
                    assert callable(getattr(getattr(client, resource), method)), name


async def test_mcp_callers_use_declared_arguments() -> None:
    """Check literal calls, including those in the query budget harness (ADR 0429)."""
    arguments = {
        tool.name: tool.input_schema["properties"] for tool in await tools.build().every_tool()
    }
    for folder in (_ROOT / "server/tests", _ROOT / "deploy/dev"):
        for path in folder.rglob("*.py"):
            source = path.read_text()
            if not any(token in source for token in ("tool(", "_mcp(", "assistant.call(")):
                continue
            for call in ast.walk(ast.parse(source)):
                if not isinstance(call, ast.Call) or not call.args:
                    continue
                match call.func:
                    case ast.Name(id="tool" | "_mcp") if len(call.args) >= 2:
                        name = call.args[1]
                        keys = {k.arg for k in call.keywords if k.arg}
                    case (
                        ast.Attribute(attr="call_tool")
                        | ast.Attribute(value=ast.Name(id="assistant"), attr="call")
                    ):
                        name = call.args[0]
                        keys = set()
                    case _:
                        continue
                if not isinstance(name, ast.Constant) or not isinstance(name.value, str):
                    continue
                for arg in [*call.args[1:], *(kw.value for kw in call.keywords if not kw.arg)]:
                    if isinstance(arg, ast.Dict):
                        keys.update(
                            k.value
                            for k in arg.keys
                            if isinstance(k, ast.Constant) and isinstance(k.value, str)
                        )
                at = (path.name, call.lineno, name.value)
                assert name.value in arguments, at
                unknown = keys - arguments[name.value].keys()
                if unknown:
                    # The strict-input test exercises refusal of both unknown names.
                    assert (path.name, name.value, unknown) == (
                        "test_mcp.py",
                        "search_entities",
                        {"projects", "limt"},
                    ), at

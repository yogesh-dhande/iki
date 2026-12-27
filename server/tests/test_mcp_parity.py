"""An agent can export exactly its search and read every run result."""

from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp_types import CallToolResult

from iki_server.api.v1 import api
from iki_server.mcp import tools


async def test_search_and_export_publish_the_rest_inputs() -> None:
    listed = {
        tool.name: tool.input_schema["properties"] for tool in await tools.build().every_tool()
    }
    document = api.get_openapi_schema()
    schemas = document["components"]["schemas"]

    def body(path: str) -> dict[str, Any]:
        operation = document["paths"][f"/api/v1/{path}"]["post"]
        ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        return dict(schemas[ref.split("/")[-1]]["properties"])

    search = body("entities/search")
    export = body("entity-exports")
    criteria = schemas["ExportSearchIn"]["properties"]
    assert set(search) == set(criteria) | {"cursor", "limit"}
    assert set(listed["search_entities"]) == set(search)
    # The export tool accepts the same flat arguments. REST nests them in search.
    assert set(listed["export_entities"]) == (set(export) - {"search"}) | set(criteria) | {
        "idempotency_key"
    }
    for key in ("pattern", "minLength", "maxLength"):
        assert listed["export_entities"]["format"][key] == export["format"][key]
    for tool in ("search_entities", "export_entities"):
        assert listed[tool]["archived"]["default"] is False
        assert listed[tool]["exact_type"]["default"] == criteria["exact_type"]["default"]
    for tool, children in (("get_run", ["api_calls", "artifacts"]), ("get_batch", ["runs"])):
        for child in children:
            assert f"{child}_cursor" in listed[tool]
            url = "/runs" if child == "runs" else "/runs/{ref}/" + child.replace("_", "-")
            params = document["paths"]["/api/v1" + url]["get"]["parameters"]
            limit = next(p["schema"] for p in params if p["name"] == "limit")
            for key in ("minimum", "maximum", "default"):
                assert listed[tool]["limit"][key] == limit[key]


async def test_a_writer_gets_the_same_selection_and_order(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = tools.build()
    call = AsyncMock(return_value={})
    monkeypatch.setattr(tools, "call", call)
    selection = {
        "type": "acme/lab.Sample",
        "exact_type": True,
        "project": str(uuid4()),
        "archived": False,
        "where": {"field": "name", "op": "eq", "value": "lot"},
        "q": "sample",
        "run": "RUN-000123",
        "collection": "COL-000001",
        "sort": ["name", "-priority"],
    }
    await agent.call_tool("search_entities", {**selection, "limit": 12, "cursor": "next"})
    call.assert_awaited_once_with(
        "POST", "/entities/search", body={**selection, "limit": 12, "cursor": "next"}
    )
    call.reset_mock()
    writer = "acme/liquid_handling.tecan_worklist"
    await agent.call_tool("export_entities", {**selection, "format": writer})
    call.assert_awaited_once_with(
        "POST",
        "/entity-exports",
        body={"format": writer, "search": selection},
        idempotency_key=None,
    )


async def test_run_cursors_continue_only_the_requested_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = tools.build()
    requests: list[str] = []

    async def rest(
        method: str, path: str, *, query: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        assert method == "GET"
        requests.append(path)
        if path == "/runs/RUN-000001":
            return {"apis": ["fold"]}
        if path.endswith("/attempts"):
            return {"items": [1], "next_cursor": None}
        child = path.split("/")[-1]
        assert query and query["limit"] == 100
        if query["cursor"] is None:
            return {"items": list(range(100)), "next_cursor": child + "-opaque"}
        assert query["cursor"] == child + "-opaque"
        return {"items": [100], "next_cursor": None}

    monkeypatch.setattr(tools, "call", rest)
    args = {"ref": "RUN-000001", "limit": 100}
    first = await agent.call_tool("get_run", args)
    assert isinstance(first, CallToolResult) and first.structured_content
    assert len(requests) == 4
    for child in ("api_calls", "artifacts"):
        page = first.structured_content[child]
        assert f"{child}_cursor" in first.model_dump_json()
        requests.clear()
        second = await agent.call_tool("get_run", {**args, f"{child}_cursor": page["next_cursor"]})
        assert requests == ["/runs/RUN-000001/" + child.replace("_", "-")]
        assert isinstance(second, CallToolResult) and second.structured_content
        last = second.structured_content[child]
        assert last["next_cursor"] is None
        assert page["items"] + last["items"] == list(range(101))


async def test_list_tools_accept_the_query_parameters_of_their_rest_operation() -> None:
    listed = {
        tool.name: tool.input_schema["properties"] for tool in await tools.build().every_tool()
    }
    # The project catalogue is the one an agent uses for calculations.
    mirrors = {"project_calculations": "list_calculations", "list_types": "list_entity_types"}
    names = {("list_folder_contents", "type"): "types", ("list_notebook_entries", "q"): "query"}
    for url, methods in api.get_openapi_schema()["paths"].items():
        get = methods.get("get")
        if not get or get["operationId"] == "list_calculations":
            continue
        operation = get["operationId"]
        tool = mirrors.get(operation, operation)
        if not tool.startswith(("list_", "search_")) or tool not in listed:
            continue
        for param in get.get("parameters", []):
            if param["in"] == "query":
                key = param["name"]
                assert names.get((tool, key), key) in listed[tool], (tool, url, key)

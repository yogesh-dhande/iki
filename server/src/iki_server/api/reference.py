"""OpenAPI metadata for the HTTP operations (ADR 0429)."""

from typing import Any

from django.urls import resolve, reverse

from iki_server.api import descriptions, examples

type Document = dict[str, Any]

# Resolve the URL names to the actual async views. Each stream starts with a ready event.
_STREAMS = {
    "events": (
        "notifications",
        ("notification", "notifications_read", "work", "notebook_amendment"),
    ),
    "comment-events": ("comments", ("comments",)),
    "run-events": ("runs", ("run", "log")),
    "batch-events": ("runs", ("run",)),
    "workflow-run-events": ("workflows", ("workflow",)),
    "setup-events": ("compute", ("setup",)),
}


def streams(schema: Document, prefix: str | None) -> None:
    for name, (tag, changes) in _STREAMS.items():
        params = {} if name == "events" else {"ref": "REF"}
        url = reverse(name, kwargs=params)
        operation = resolve(url).func.__name__
        path = url.replace("REF", "{ref}")
        if prefix is not None:
            path = prefix.rstrip("/") + path.removeprefix("/api/v1")
        ready = {
            "events": '{"unread":2}',
            "comment-events": "{}",
        }.get(name, '{"id":"018fcb15-74a7-7197-b8aa-901c239d3f27"}')
        scopes = ["read", "admin"] if name == "setup-events" else ["read"]
        schema["paths"][path] = {
            "get": {
                "operationId": operation,
                "tags": [tag],
                "summary": descriptions.STREAM_SUMMARIES[operation],
                "security": [{"OAuth2": scopes}, {"SessionAuth": []}],
                "parameters": [
                    {"in": "path", "name": key, "required": True, "schema": {"type": "string"}}
                    for key in params
                ],
                "responses": {
                    "200": {
                        "description": descriptions.STREAM_RESPONSE,
                        "content": {
                            "text/event-stream": {
                                "schema": {"type": "string"},
                                "example": f"event: ready\ndata: {ready}\n\n",
                                "x-iki-events": ["ready", *changes, "resync"],
                            }
                        },
                    }
                },
            }
        }


# A fresh create can return a link which an idempotent replay need not repeat.
_CREATED = {
    "add_entry_entity",
    "create_entity",
    "create_collection",
    "create_registration",
    "create_quota",
    "create_budget",
    "create_notebook_template",
    "create_notebook_template_edition",
    "create_notebook_protocol",
    "create_notebook_protocol_version",
    "start_notebook_from",
    "start_notebook_from_template",
    "start_notebook_from_protocol",
    "start_notebook_amendment",
    "launch_run",
    "reproduce_run",
    "create_setup",
    "start_workflow",
    "rerun_workflow_run",
}


def _location(name: str, responses: Document) -> None:
    for status, response in responses.items():
        redirect = status == "302"
        if (
            redirect
            or (status == "201" and name in _CREATED)
            or (status == "200" and name in {"create_entity", "add_entry_entity"})
        ):
            response.setdefault("headers", {})["Location"] = {
                "description": descriptions.REDIRECT if redirect else descriptions.RESOURCE,
                "required": redirect,
                "schema": {"type": "string", "format": "uri-reference"},
            }


def parameter_key(path: str, operation: str, param: Document) -> str:
    """Share path references by resource, filters by meaning and headers by name."""
    where, name = param["in"], param["name"]
    if where == "path":
        resource = path.partition("{" + name + "}")[0].rstrip("/").split("/")[-1]
        return f"{resource}.{name}"
    if where == "query" and name in {"kind", "status", "type", "state", "revision", "line_id"}:
        return f"{operation}.{name}"
    return f"{where}.{name}"


def document(schema: Document) -> None:
    for path, methods in schema["paths"].items():
        for operation in methods.values():
            name = operation["operationId"]
            if name in descriptions.OPERATIONS:
                operation.setdefault("description", descriptions.OPERATIONS[name])
            for param in operation.get("parameters", []):
                key = parameter_key(path, name, param)
                if key in descriptions.INPUTS:
                    param.setdefault("description", descriptions.INPUTS[key])
            _location(name, operation["responses"])
            if name in examples.REQUESTS:
                operation["requestBody"]["content"]["application/json"]["example"] = (
                    examples.REQUESTS[name]
                )
            if name in examples.RESPONSES:
                operation["responses"]["200"]["content"]["application/json"]["example"] = (
                    examples.RESPONSES[name]
                )

"""The members and query parameters a REST operation accepts."""

from collections.abc import Collection
from difflib import get_close_matches
from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI, Router, Schema
from ninja.params.models import QueryModel
from pydantic import ConfigDict

from iki_server.api.problems import Problem


class RequestBody(Schema):
    model_config = ConfigDict(extra="forbid")


def _unknown(name: str, declared: Collection[str]) -> str:
    suggestion = "q" if name in {"search", "text", "query"} else name.removesuffix("_id")
    if suggestion not in declared:
        matches = get_close_matches(name, declared, n=1, cutoff=0.8)
        if not matches:
            return "Unknown query parameter."
        suggestion = matches[0]
    return f"Unknown query parameter. Did you mean {suggestion}?"


class _StrictQuery(QueryModel):
    @classmethod
    def get_request_data(
        cls, request: HttpRequest, api: NinjaAPI, path_params: dict[str, Any]
    ) -> dict[str, Any] | None:
        # Ninja's map has the wire names, including aliases and fields from nested
        # query schemas. Check them before Ninja selects those fields from the query.
        declared = getattr(cls, "__ninja_flatten_map__", {})
        errors = [
            {"parameter": key, "detail": _unknown(key, declared)}
            for key in request.GET
            if key not in declared
        ]
        if errors:
            raise Problem(422, "Some fields are invalid.", errors=errors)
        return super().get_request_data(request, api, path_params)


def strict_queries(router: Router) -> None:
    """Run the check as part of Ninja's validation, after authentication and before
    the handler, including when the operation takes no query parameters."""
    for view in router.path_operations.values():
        for operation in view.operations:
            # Extend the generated model to keep its fields, defaults and repeated
            # values. Ninja omits the model entirely for a parameterless query.
            for index, model in enumerate(operation.models):
                if issubclass(model, QueryModel):
                    operation.models[index] = type(model.__name__, (model, _StrictQuery), {})
                    break
            else:
                operation.models.append(_StrictQuery)

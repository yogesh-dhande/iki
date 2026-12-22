"""The query a person can save, supplied directly or in a project bundle."""

from typing import Any, Literal

from ninja import Field, Schema
from pydantic import ConfigDict

from iki_server.entities import search

OPERATOR = Literal[
    "is_set",
    "eq",
    "ne",
    "in",
    "lt",
    "lte",
    "gt",
    "gte",
    "contains",
    "starts_with",
    "matches",
    "has",
    "of",
    "motif",
]


class Condition(Schema):
    """A condition on a field, or a group of them: exactly one of ``field`` (with ``op`` and
    ``value``), ``all``, ``any`` or ``not``."""

    model_config = ConfigDict(extra="forbid")

    field: str | None = Field(None, description="A field of the type, or of every entity.")
    op: OPERATOR | None = None
    value: Any = Field(None, description="What to compare with, as the field takes it.")
    all: list["Condition"] | None = Field(None, description="Every one of these.")
    any: list["Condition"] | None = Field(None, description="At least one of these.")
    not_: "Condition | None" = Field(None, alias="not", description="Not this.")


class SortIn(Schema):
    field: str = Field(
        description="A field to sort by: text, numbers, dates or yes/no; or a request's "
        "`asked_by` or `sent_to`, by the project's name (ADR 0232)."
    )
    descending: bool = False


class QueryIn(Schema):
    """A search, as ``POST /entities/search`` takes it, without its project or paging."""

    type: str | None = None
    exact_type: bool = False
    archived: bool | None = None
    q: str | None = Field(None, max_length=search.MAX_TEXT)
    where: Condition | None = None
    sort: SortIn | None = None
    then: list[SortIn] = Field(
        default_factory=list,
        max_length=3,
        description="Further sorts, in order, for what `sort` ties (ADR 0232).",
    )


def for_storage(query: QueryIn) -> dict[str, Any]:
    out = query.model_dump(by_alias=True, exclude_unset=True, exclude={"sort", "where", "then"})
    if query.where is not None:
        out["where"] = query.where.model_dump(by_alias=True, exclude_unset=True)
    if query.sort is not None:
        out["sort"] = query.sort.field
        if query.sort.descending:
            out["descending"] = True
    if query.then:
        out["then"] = [{"field": t.field, "descending": t.descending} for t in query.then]
    return out


def for_input(stored: dict[str, Any]) -> dict[str, Any]:
    """The API nests the sort direction. Saved searches and their bundles keep it separately."""
    query = dict(stored)
    if isinstance(query.get("sort"), str) or "descending" in query:
        query["sort"] = {"field": query.get("sort"), "descending": query.pop("descending", False)}
    return query

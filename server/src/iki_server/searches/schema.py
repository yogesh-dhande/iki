"""The query a person can save, supplied directly or in a project bundle."""

from typing import Annotated, Any, Literal, TypedDict

from ninja import Field

from iki_server.api.inputs import RequestBody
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


class Condition(RequestBody):
    """A condition on a field, or a group of them: exactly one of ``field`` (with ``op`` and
    ``value``), ``all``, ``any`` or ``not``."""

    field: str | None = Field(None, description="A field of the type, or of every entity.")
    op: OPERATOR | None = None
    value: Any = Field(None, description="What to compare with, as the field takes it.")
    all: list["Condition"] | None = Field(None, description="Every one of these.")
    any: list["Condition"] | None = Field(None, description="At least one of these.")
    not_: "Condition | None" = Field(None, alias="not", description="Not this.")


SortKey = Annotated[str, Field(pattern=r"^-?[a-zA-Z_][a-zA-Z_0-9]*$", max_length=101)]
Sort = Annotated[
    list[SortKey],
    Field(
        max_length=search.MAX_SORTS,
        description="Fields in order, with - for descending. Later fields break ties.",
    ),
]


class Order(TypedDict):
    sort: str | None
    descending: bool
    then: tuple[tuple[str, bool], ...]


def order(sort: list[str]) -> Order:
    """The search engine's order, from signed field names."""
    keys = [(key.removeprefix("-"), key.startswith("-")) for key in sort]
    field, descending = keys[0] if keys else (None, False)
    return Order(sort=field, descending=descending, then=tuple(keys[1:]))


def key(field: str, descending: bool) -> str:
    return ("-" if descending else "") + field


class _Filters(RequestBody):
    """A search, as ``POST /entities/search`` takes it, without its project or paging."""

    type: str | None = None
    exact_type: bool = False
    archived: bool | None = None
    q: str | None = Field(None, max_length=search.MAX_TEXT)
    where: Condition | None = None


class QueryIn(_Filters):
    sort: Sort = Field(default_factory=list)


class _Tie(RequestBody):
    field: str
    descending: bool = False


class StoredQuery(_Filters):
    """Saved searches in project bundles keep the search engine's order."""

    sort: str | None = None
    descending: bool = False
    then: list[_Tie] = Field(default_factory=list, max_length=search.MAX_SORTS - 1)


def for_storage(query: QueryIn) -> dict[str, Any]:
    out = query.model_dump(by_alias=True, exclude_unset=True, exclude={"sort", "where"})
    if query.where is not None:
        out["where"] = query.where.model_dump(by_alias=True, exclude_unset=True)
    if query.sort:
        keys = order(query.sort)
        out["sort"] = keys["sort"]
        if keys["descending"]:
            out["descending"] = True
        if keys["then"]:
            out["then"] = search.then_json(keys["then"])
    return out


def for_input(stored: dict[str, Any]) -> dict[str, Any]:
    """Turn the stored order into the field list a caller can send to search."""
    query = dict(stored)
    first = query.pop("sort", None)
    descending = query.pop("descending", False)
    ties = query.pop("then", None)
    if first:
        query["sort"] = [key(first, descending), *(key(f, d) for f, d in search.then_of(ties))]
    return query

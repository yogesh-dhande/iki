"""Cursor pagination for every list.

A page holds ``items`` and ``next_cursor``; pass the cursor back to get the
next page, until it is null. Items come oldest first (IDs are UUIDv7, so
ordering by ID is ordering by creation), which keeps pages stable while
items are added. Inboxes (notifications) come newest first instead, and stay
stable the same way: newer items never push older ones onto the next page. A
list people browse may also sort otherwise, such as projects by team and name
(:func:`page_by`): its cursor holds the last item's sort values. A list held in memory,
such as what the installed plugins declare, is paged the same way by its sort key
(:func:`page_sorted`). Every collection is a page, short ones too (ADR 0291). Cursors are
signed, so they are opaque and can't be forged to skip filters.
"""

from collections.abc import Callable, Iterable
from typing import Any
from uuid import UUID

from django.core import signing
from django.db.models import Model, Q, QuerySet
from ninja import Field, Schema

from iki_server.api.problems import Problem
from iki_server.entities.page_order import RecordOrder

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
_SALT = "iki.api.cursor"
#: The cursors of lists sorted by HRID, since HRIDs sort by bytes (ADR 0103). One signed
#: before then names a place in the old order, so the list starts again from its first page.
_HRID_SALT = "iki.api.cursor.hrid-bytes"


class PageParams(Schema):
    cursor: str | None = Field(None, description="From the previous page's next_cursor.")
    limit: int = Field(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description="Items per page.")


def _encode(pk: Any) -> str:  # noqa: ANN401 - a primary key
    return signing.Signer(salt=_SALT).sign_object(str(pk), compress=False)


def cursor_key(cursor: str) -> str:
    try:
        value = signing.Signer(salt=_SALT).unsign_object(cursor)
    except (signing.BadSignature, ValueError) as error:
        value = error
    if not isinstance(value, str):  # forged, or from a list sorted another way
        raise Problem(
            422,
            "Some fields are invalid.",
            errors=[{"parameter": "cursor", "detail": "Not a cursor from this API."}],
        )
    return value


def cursor_after(pk: Any) -> str:  # noqa: ANN401 - a primary key
    """A cursor for the page after the item with this key, as ``next_cursor`` would be."""
    return _encode(pk)


def page[M: Model](
    queryset: QuerySet[M], params: PageParams, *, key: str = "pk", newest_first: bool = False
) -> dict[str, Any]:
    """One page of the queryset, ordered by ``key`` (unique and increasing)."""
    queryset = queryset.order_by(f"-{key}" if newest_first else key)
    if params.cursor:
        after = "lt" if newest_first else "gt"
        queryset = queryset.filter(**{f"{key}__{after}": cursor_key(params.cursor)})
    rows = list(queryset[: params.limit + 1])
    more = len(rows) > params.limit
    rows = rows[: params.limit]
    last = rows[-1] if rows else None
    next_cursor = _encode(_value(last, key)) if more and last is not None else None
    return {"items": rows, "next_cursor": next_cursor}


def page_by[M: Model](
    queryset: QuerySet[M], params: PageParams, *, by: tuple[str, ...]
) -> dict[str, Any]:
    """One page of the queryset in the order of ``by``'s fields, each ascending, or
    descending when it starts with ``-``, the last unique and none null: a list sorted by
    name, say. Its cursor holds the last item's values, so a page starts where the one before
    ended, however many items there are."""
    if by == ("hrid", "pk"):
        order = RecordOrder()
        queryset = queryset.order_by(*order.columns())
        if params.cursor:
            hrid, pk = _values_of(params.cursor, by)
            queryset = queryset.filter(order.past(hrid, UUID(pk)))
    else:
        queryset = queryset.order_by(*by)
        if params.cursor:
            queryset = queryset.filter(_after(params.cursor, by))
    rows = list(queryset[: params.limit + 1])
    more = len(rows) > params.limit
    rows = rows[: params.limit]
    next_cursor = None
    if more and rows:
        next_cursor = _sign_values(by, [_plain(_value(rows[-1], _name(f))) for f in by])
    return {"items": rows, "next_cursor": next_cursor}


def named_first[M: Model](
    queryset: QuerySet[M],
    params: PageParams,
    named: Q | None,
    paged: Callable[[QuerySet[M], PageParams], dict[str, Any]],
) -> dict[str, Any]:
    """``paged``'s page of ``queryset``, with the rows ``named`` picks out leading the first
    page, ahead of the list's own order, and left out of every page after it: the record
    whose whole ID was typed comes first, as search everything has it. With nothing named,
    ``paged``'s page as it is."""
    if named is None or params.limit < 2:
        return paged(queryset, params)
    rest = queryset.exclude(named)
    if params.cursor:
        return paged(rest, params)
    first = list(queryset.filter(named).order_by("pk")[: params.limit - 1])
    if not first:
        return paged(queryset, params)
    result = paged(rest, params.model_copy(update={"limit": params.limit - len(first)}))
    result["items"] = [*first, *result["items"]]
    return result


def page_union(
    querysets: Iterable[QuerySet[Any]], params: PageParams, *, by: tuple[str, ...]
) -> dict[str, Any]:
    """Page across tables with like-named sort columns. The projection returns only the
    sort keys and the caller's unique row key, so the database limits the combined list.
    """
    after = _after(params.cursor, by) if params.cursor else Q()
    names = tuple(_name(field) for field in by)
    parts = [queryset.filter(after).order_by().values(*names) for queryset in querysets]
    combined = parts[0].union(*parts[1:], all=True) if len(parts) > 1 else parts[0]
    rows = list(combined.order_by(*by)[: params.limit + 1])
    rows, more = rows[: params.limit], len(rows) > params.limit
    next_cursor = _sign_values(by, [_plain(rows[-1][name]) for name in names]) if more else None
    return {"items": rows, "next_cursor": next_cursor}


def _after(cursor: str, by: tuple[str, ...]) -> Q:
    values = _values_of(cursor, by)
    after = Q()
    for i, field in enumerate(by):
        before = {_name(f): v for f, v in zip(by[:i], values[:i], strict=True)}
        beyond = "lt" if field.startswith("-") else "gt"
        after |= Q(**before, **{f"{_name(field)}__{beyond}": values[i]})
    return after


def page_sorted[T](
    items: Iterable[T],
    params: PageParams,
    *,
    by: tuple[str, ...],
    key: Callable[[T], tuple[str | int, ...]],
) -> dict[str, Any]:
    """One page of a list held in memory, such as what the installed plugins declare: in
    the order of ``key``, which gives each item's values for ``by``'s names, unique and
    ascending. Its cursor holds the last item's values, as :func:`page_by`'s does, so the
    next page starts after it even if the list changed in between."""
    ordered = sorted(items, key=key)
    if params.cursor:
        after = tuple(_values_of(params.cursor, by))
        ordered = [item for item in ordered if key(item) > after]
    rows = ordered[: params.limit + 1]
    more = len(rows) > params.limit
    rows = rows[: params.limit]
    next_cursor = _sign_values(by, list(key(rows[-1]))) if more and rows else None
    return {"items": rows, "next_cursor": next_cursor}


def _name(field: str) -> str:
    return field.removeprefix("-")


def _signer(by: tuple[str, ...]) -> signing.Signer:
    hrid = any(_name(f) == "hrid" or _name(f).endswith("__hrid") for f in by)
    return signing.Signer(salt=_HRID_SALT if hrid else _SALT)


def _sign_values(by: tuple[str, ...], values: list[Any]) -> str:
    return _signer(by).sign_object([list(by), *values], compress=True)


def _values_of(cursor: str, by: tuple[str, ...]) -> list[Any]:
    try:
        found = _signer(by).unsign_object(cursor)
    except (signing.BadSignature, ValueError):
        found = None
    order, values = (found[0], found[1:]) if isinstance(found, list) and found else (None, [])
    if order != list(by) or len(values) != len(by):
        raise Problem(
            422,
            "Some fields are invalid.",
            errors=[{"parameter": "cursor", "detail": "Not a cursor from this list, sorted so."}],
        )
    return values


def _plain(value: Any) -> Any:  # noqa: ANN401 - a field's value
    return value if isinstance(value, bool | int | float | str) or value is None else str(value)


def _value(obj: Model, key: str) -> Any:  # noqa: ANN401
    for part in key.split("__"):
        obj = getattr(obj, part)
    return obj

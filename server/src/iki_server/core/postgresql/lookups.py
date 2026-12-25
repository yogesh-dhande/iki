"""``__in`` with a list of values binds the list as one array parameter.

Iki binds every value on the server (ADR 0395), and PostgreSQL takes at most 65,535
parameters in a statement: ``id IN ($1, …, $n)`` would refuse a whole project's records.
``id = ANY($1::uuid[])`` takes any number, in one statement text whatever the list's
length, and adapting one array is cheaper than adapting each value (ADR 0103).

Lists of UUIDs, integers and strings go as an array. Integers go as ``bigint[]`` and
strings as ``text[]``, which compare with every integer and string column through its
index. A single value, any other type, a subquery, or a list holding expressions keeps
Django's own ``IN``.
"""

from __future__ import annotations

import re
from typing import Any

from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models import Field, ForeignObject
from django.db.models.expressions import ColPairs
from django.db.models.fields.related_lookups import RelatedIn
from django.db.models.lookups import In
from django.db.models.sql.compiler import SQLCompiler

_ARRAYS = (
    (re.compile(r"uuid"), "uuid[]"),
    (re.compile(r"smallint|integer|bigint"), "bigint[]"),
    (re.compile(r"text|varchar(\(\d+\))?|character varying(\(\d+\))?"), "text[]"),
)


def _array_type(field: Any, connection: BaseDatabaseWrapper) -> str | None:  # noqa: ANN401 - a field
    db_type = field.db_type(connection) if field is not None else None
    if not isinstance(db_type, str):
        return None
    return next((array for pattern, array in _ARRAYS if pattern.fullmatch(db_type)), None)


class _AsArray:
    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> Any:  # noqa: ANN401 - Django's
        lookup: Any = self
        array = None
        if lookup.rhs_is_direct_value() and not isinstance(lookup.lhs, ColPairs):
            array = _array_type(getattr(lookup.lhs, "output_field", None), connection)
        if array is None:
            return super().as_sql(compiler, connection)  # type: ignore[misc]
        lhs_sql, lhs_params = lookup.process_lhs(compiler, connection)
        rhs_sql, rhs_params = lookup.process_rhs(compiler, connection)
        # One value stays ``IN ($1)``, which PostgreSQL plans as ``= $1``: an index on
        # the column and the next ones gives its rows in order.
        if len(rhs_params) == 1 or rhs_sql != "(" + ", ".join(["%s"] * len(rhs_params)) + ")":
            return super().as_sql(compiler, connection)  # type: ignore[misc]
        return f"{lhs_sql} = ANY(%s::{array})", (*lhs_params, list(rhs_params))


class ArrayIn(_AsArray, In):
    pass


class ArrayRelatedIn(_AsArray, RelatedIn):
    pass


def register() -> None:
    Field.register_lookup(ArrayIn)
    ForeignObject.register_lookup(ArrayRelatedIn)

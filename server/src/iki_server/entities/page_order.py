"""The grid's two non-null sort values and their UUID tie-break (ADR 0103)."""

from dataclasses import dataclass
from datetime import datetime
from typing import LiteralString
from uuid import UUID

from django.db.models import BinaryField, F, Field, Func, Q, Value
from django.db.models.expressions import OrderBy
from django.db.models.lookups import GreaterThan, LessThan
from psycopg import sql

# Same byte order as the public UUID, but a lookup by id cannot use this
# trailing expression as an index condition during the first publication.
_BYTES = "uuid_send"


def tie(key: str = "id") -> Func:
    return Func(F(key), function=_BYTES, output_field=BinaryField())


@dataclass(frozen=True)
class RecordOrder:
    """One type or all types, then the value and the UUID in the same direction.

    PostgreSQL drops an equal column from ORDER BY. A closed range on one
    type keeps it first, so the matching index can seek within that type
    even when ANALYZE estimated zero rows during an import (ADR 0103).
    """

    field: LiteralString = "hrid"
    descending: bool = False
    one_type: str | None = None

    def scope(self) -> Q:
        return Q(type__range=(self.one_type, self.one_type)) if self.one_type else Q()

    def types_sql(self, types: list[str]) -> sql.Composed:
        if self.one_type:
            return sql.SQL("e.type BETWEEN {0} AND {0}").format(sql.Literal(self.one_type))
        return sql.SQL("e.type = ANY({}::varchar[])").format(sql.Literal(types))

    def columns(self) -> tuple[OrderBy, ...]:
        leading = (OrderBy(F("type"), descending=self.descending),) if self.one_type else ()
        return (
            *leading,
            OrderBy(F(self.field), descending=self.descending),
            OrderBy(tie(), descending=self.descending),
        )

    def pair(self) -> Func:
        leading = (F("type"),) if self.one_type else ()
        return Func(*leading, F(self.field), tie(), function="ROW", output_field=Field())

    def past(self, value: str | datetime, pk: UUID) -> Q:
        """Seek inside a tie. The cursor still carries the original value and UUID."""
        leading = (Value(self.one_type),) if self.one_type else ()
        edge = Func(*leading, Value(value), Value(pk.bytes), function="ROW", output_field=Field())
        compare = LessThan if self.descending else GreaterThan
        start = Q(compare(self.pair(), edge))
        if not self.one_type:
            return start
        # Only the opposite type bound remains. A second start at the
        # type itself walks the preceding part of a tie on a backward scan.
        stop = Q(type__gte=self.one_type) if self.descending else Q(type__lte=self.one_type)
        return start & stop

    # The window's CTEs use fixed aliases. Only values are parameters.
    def sql(self, prefix: LiteralString = "", key: LiteralString = "id") -> LiteralString:
        way = "DESC" if self.descending else "ASC"
        leading = f"{prefix}type {way}, " if self.one_type else ""
        return f"{leading}{prefix}{self.field} {way}, {_BYTES}({prefix}{key}) {way}"

    def past_sql(self, key: LiteralString = "id") -> str:
        op = "<" if self.descending else ">"
        return f"({self.field}, {_BYTES}({key})) {op} (%s, {_BYTES}(%s::uuid))"

    def beyond_edge(self) -> str:
        op = "<" if self.descending else ">"
        return (
            f"(v.{self.field}, {_BYTES}(v.id)) {op} (SELECT {self.field}, {_BYTES}(id) FROM edge)"  # noqa: S608
        )

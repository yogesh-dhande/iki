"""Compile the two job locks once, bind fresh keys on every execution (ADR 0108).

Keep Django's SQL and its mapping from columns to models, including select_related
and annotations. Each use gets its own compiler on the calling thread's connection.
No results, connections, job IDs or lease tokens are shared between requests.
"""

from __future__ import annotations

from enum import Enum, auto
from typing import Any, NamedTuple

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models import QuerySet
from django.db.models.expressions import RawSQL
from django.db.models.sql.compiler import SQLCompiler
from django.db.models.sql.query import Query

from iki_server.runs.models import Job


class Key(Enum):
    IDS = auto()
    JOB = auto()
    TOKEN = auto()

    def parameter(self) -> RawSQL:
        if self is Key.IDS:
            return RawSQL("%s::uuid[]", (self,))
        return RawSQL("%s::uuid", (self,))


class JobRead(NamedTuple):
    sql: str
    params: tuple[Any, ...]
    select: Any
    klass_info: Any
    annotations: Any

    @classmethod
    def compile(cls, jobs: QuerySet[Job]) -> JobRead:
        # Exactly the ordered, single-row FOR UPDATE query the ORM would run.
        compiler = jobs[:1].query.get_compiler(using=DEFAULT_DB_ALIAS)
        sql, params = compiler.as_sql()
        return cls(sql, params, compiler.select, compiler.klass_info, compiler.annotation_col_map)

    def first(self, keys: dict[Key, Any]) -> Job | None:
        params = tuple(keys[p] if isinstance(p, Key) else p for p in self.params)
        query = _Bound(self, params)
        return next(iter(QuerySet(model=Job, query=query, using=DEFAULT_DB_ALIAS)), None)


class _Bound(Query):
    def __init__(self, read: JobRead, params: tuple[Any, ...]) -> None:
        super().__init__(Job)
        self.read = read
        self.params = params

    def get_compiler(
        self, using: str | None = None, connection: object = None, elide_empty: bool = True
    ) -> SQLCompiler:
        return _Compiler(self, connections[DEFAULT_DB_ALIAS], DEFAULT_DB_ALIAS)


class _Compiler(SQLCompiler):
    query: _Bound

    def as_sql(
        self, with_limits: bool = True, with_col_aliases: bool = False
    ) -> tuple[str, tuple[Any, ...]]:
        read = self.query.read
        self.select = read.select
        self.col_count = len(read.select)
        self.klass_info = read.klass_info
        self.annotation_col_map = read.annotations
        self.has_extra_select = False
        return read.sql, self.query.params

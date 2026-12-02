"""Search notebook snapshots for literal document text and original attachment names."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.db.models import BooleanField, Func, OuterRef, QuerySet, Subquery, Value

from iki_server.entities import access
from iki_server.entities.models import NotebookEdit

if TYPE_CHECKING:
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.models.sql.compiler import SQLCompiler

    from iki_server.accounts.models import User


class _ContainsText(Func):
    output_field = BooleanField()

    # The body is a stored snapshot and the search text is a SQL parameter.
    def as_sql(
        self,
        compiler: SQLCompiler,
        connection: BaseDatabaseWrapper,
        function: str | None = None,
        template: str | None = None,
        arg_joiner: str | None = None,
        **extra_context: Any,  # noqa: ANN401
    ) -> tuple[str, tuple[str | int, ...]]:
        body, term, readable = self.get_source_expressions()
        body_sql, body_params = compiler.compile(body)
        term_sql, term_params = compiler.compile(term)
        readable_sql, readable_params = compiler.compile(readable)
        sql = f"""
            EXISTS (
                SELECT 1 FROM jsonb_array_elements(({body_sql})::jsonb) AS block
                LEFT JOIN iki_file AS file
                    ON file.id = (COALESCE(block->>'file', block->>'image'))::uuid
                    AND file.id IN {readable_sql}
                WHERE strpos(lower(concat_ws(' ',
                    block->>'heading', block->>'caption', block->>'instruction',
                    block->>'prompt_label', block->>'prompt_hint', block->>'prompt_answer',
                    file.name,
                    (SELECT string_agg(span->>'text', '' ORDER BY n)
                     FROM jsonb_array_elements(
                         coalesce(nullif(block->'prose', 'null'::jsonb), '[]'::jsonb)
                     ) WITH ORDINALITY AS spans(span, n)),
                    (SELECT string_agg(step->>'text', ' ' ORDER BY n)
                     FROM jsonb_array_elements(
                         coalesce(nullif(block->'steps', 'null'::jsonb), '[]'::jsonb)
                     ) WITH ORDINALITY AS steps(step, n))
                )), lower({term_sql})) > 0
            )
        """  # noqa: S608 - compiler-quoted expressions with bound parameters
        return sql, (*body_params, *readable_params, *term_params)


def matching(user: User, query: str, *, draft: bool = False) -> QuerySet[NotebookEdit]:
    latest = NotebookEdit.objects.filter(entity_id=OuterRef("entity_id"))
    candidates = NotebookEdit.objects.all()
    if not draft:
        latest = latest.filter(revision__isnull=False)
        candidates = candidates.filter(revision__isnull=False)
    return candidates.filter(
        pk=Subquery(latest.order_by("-sequence").values("pk")[:1]),
    ).filter(
        _ContainsText("body", Value(query), Subquery(access.readable_files(user).values("pk")))
    )

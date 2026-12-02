"""Search notebook snapshots for literal document text and original attachment names."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.db.models import BooleanField, Func, OuterRef, QuerySet, Subquery, Value

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities import access
from iki_server.entities.models import NotebookEdit

if TYPE_CHECKING:
    from uuid import UUID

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
        body, term, filenames = self.get_source_expressions()
        body_sql, body_params = compiler.compile(body)
        term_sql, term_params = compiler.compile(term)
        files_sql, files_params = compiler.compile(filenames)
        sql = f"""
            EXISTS (
                SELECT 1 FROM jsonb_array_elements(({body_sql})::jsonb) AS block
                WHERE strpos(lower(concat_ws(' ',
                    block->>'heading', block->>'caption', block->>'instruction',
                    block->>'prompt_label', block->>'prompt_hint', block->>'prompt_answer',
                    (SELECT string_agg(span->>'text', '' ORDER BY n)
                     FROM jsonb_array_elements(
                         coalesce(nullif(block->'prose', 'null'::jsonb), '[]'::jsonb)
                     ) WITH ORDINALITY AS spans(span, n)),
                    (SELECT string_agg(step->>'text', ' ' ORDER BY n)
                     FROM jsonb_array_elements(
                         coalesce(nullif(block->'steps', 'null'::jsonb), '[]'::jsonb)
                     ) WITH ORDINALITY AS steps(step, n))
                )), lower({term_sql})) > 0
                OR (COALESCE(block->>'file', block->>'image'))::uuid IN {files_sql}
            )
        """  # noqa: S608 - compiler-quoted expressions with bound parameters
        return sql, (*body_params, *term_params, *files_params)


def matching(
    user: User, query: str, *, project: UUID | None = None, draft: bool = False
) -> QuerySet[NotebookEdit]:
    """Match the latest readable snapshot of each entry in the search's project scope."""
    entries = access.visible_of(user, NotebookEntry)
    if project is not None:
        entries = entries.filter(links__project_id=project)
    if draft:
        # An entry can be shared; reading its draft requires access in its owner project.
        entries = entries.filter(owner_project_id__in=access.readable_projects(user).values("pk"))

    latest = NotebookEdit.objects.filter(entity_id=OuterRef("entity_id"))
    if not draft:
        latest = latest.filter(revision__isnull=False)
    # The name index narrows the readable file IDs before they're compared with the document.
    filenames = access.readable_files(user).filter(name__icontains=query).values("pk")
    return NotebookEdit.objects.filter(
        _ContainsText("body", Value(query), Subquery(filenames)),
        entity_id__in=entries.values("pk"),
        sequence=Subquery(latest.order_by("-sequence").values("sequence")[:1]),
    )

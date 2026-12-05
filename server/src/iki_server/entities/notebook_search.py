"""Find and preview authorized passages in numbered notebook documents (ADR 0363)."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from django.core.exceptions import EmptyResultSet
from django.db import connection
from django.db.models import Exists, OuterRef, QuerySet, UUIDField
from django.db.models.expressions import RawSQL

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities import access
from iki_server.entities.models import (
    Entity,
    NotebookEdit,
    NotebookSearchDocument,
    NotebookSearchPassage,
    ProjectLink,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from uuid import UUID

    from iki_server.accounts.models import User

MAX_MATCHES = 5
EXCERPT_CONTEXT = 60


def index(edit: NotebookEdit) -> None:
    """Replace the projection under the entry's write lock, in the checkpoint transaction."""
    if edit.revision is None:
        raise ValueError("Notebook search indexes numbered edits.")
    document, _ = NotebookSearchDocument.objects.update_or_create(
        entity_id=edit.entity_id,
        defaults={"sequence": edit.sequence, "revision": edit.revision},
    )
    NotebookSearchPassage.objects.filter(document=document).delete()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iki_notebook_search_passage
                (document_id, block_order, part, block_id, passage, file_id)
            SELECT entity_id, p.block_order, p.part, p.block_id, p.passage, p.file_id
            FROM iki_notebook_edit
            CROSS JOIN LATERAL iki_notebook_search_passages(body) AS p
            WHERE entity_id = %s AND sequence = %s
            """,
            [edit.entity_id, edit.sequence],
        )


def _entries(user: User, project: UUID | None, ids: set[UUID] | None) -> QuerySet[NotebookEntry]:
    found = access.visible_of(user, NotebookEntry)
    if project is not None:
        found = found.filter(
            Exists(access.readable_projects(user).filter(pk=project)),
            Exists(ProjectLink.objects.filter(entity_id=OuterRef("pk"), project_id=project)),
        )
    if ids is not None:
        found = found.filter(pk__in=ids)
    return found


def _matches(
    user: User, phrase: str, project: UUID | None, ids: set[UUID] | None = None
) -> tuple[str, tuple[Any, ...]]:
    """The same scoped relation supplies membership, counts and returned excerpts."""
    entries_sql, entry_params = (
        _entries(user, project, ids).order_by().values("pk").query.sql_with_params()
    )
    files = (
        access.readable_files(user).filter(name__containing=phrase).order_by().values("pk", "name")
    )
    try:
        files_sql, file_params = files.query.sql_with_params()
    except EmptyResultSet:
        files_sql, file_params = "SELECT NULL::uuid, NULL::text WHERE false", ()
    pattern = f"%{connection.ops.prep_for_like_query(phrase)}%"
    # Plan access separately from the passage joins. In particular, the many joins in
    # file access should not be pulled into either branch of the indexed search.
    sql = f"""
        WITH readable_entries(entity_id) AS MATERIALIZED ({entries_sql}),
             filenames(file_id, name) AS MATERIALIZED ({files_sql}),
             matches AS (
            SELECT d.entity_id, d.revision, p.block_id, p.block_order, p.part, p.passage AS text
            FROM iki_notebook_search_passage p
            JOIN iki_notebook_search_document d ON d.entity_id = p.document_id
            JOIN readable_entries e ON e.entity_id = d.entity_id
            WHERE p.file_id IS NULL AND p.passage ILIKE %s
              AND NOT EXISTS (
                  SELECT 1 FROM iki_notebook_edit n
                  WHERE n.entity_id = d.entity_id AND n.revision IS NOT NULL
                    AND n.sequence > d.sequence
              )
            UNION ALL
            SELECT d.entity_id, d.revision, p.block_id, p.block_order, p.part, f.name
            FROM filenames f
            JOIN iki_notebook_search_passage p ON p.file_id = f.file_id
            JOIN iki_notebook_search_document d ON d.entity_id = p.document_id
            JOIN readable_entries e ON e.entity_id = d.entity_id
            WHERE NOT EXISTS (
                SELECT 1 FROM iki_notebook_edit n
                WHERE n.entity_id = d.entity_id AND n.revision IS NOT NULL
                  AND n.sequence > d.sequence
            )
            UNION ALL
            SELECT e.entity_id, n.revision, p.block_id, p.block_order, p.part,
                   COALESCE(f.name, p.passage)
            FROM readable_entries e
            LEFT JOIN iki_notebook_search_document d ON d.entity_id = e.entity_id
            JOIN LATERAL (
                SELECT revision, body FROM iki_notebook_edit
                WHERE entity_id = e.entity_id AND revision IS NOT NULL
                  AND sequence > COALESCE(d.sequence, 0)
                ORDER BY sequence DESC LIMIT 1
            ) n ON true
            CROSS JOIN LATERAL iki_notebook_search_passages(n.body) p
            LEFT JOIN filenames f ON f.file_id = p.file_id
            WHERE (p.file_id IS NULL AND p.passage ILIKE %s) OR f.file_id IS NOT NULL
        )
    """  # noqa: S608 - compiled permission queries and bound phrase parameters
    return sql, (*entry_params, *file_params, pattern, pattern)


def matching(user: User, query: str, *, project: UUID | None = None) -> QuerySet[Entity]:
    """Entry IDs with an authorized passage in their latest numbered document."""
    phrase = " ".join(query.split())
    entries = Entity.objects.all()
    if not phrase:
        return entries.none()
    try:
        sql, params = _matches(user, phrase, project)
    except EmptyResultSet:
        return entries.none()
    ids = RawSQL(sql + "SELECT entity_id FROM matches", params, output_field=UUIDField())  # noqa: S608, S611
    return entries.filter(pk__in=ids)


def _excerpt(text: str, phrase: re.Pattern[str]) -> dict[str, str] | None:
    match = phrase.search(text)
    if match is None:
        return None
    start, end = match.span()
    left = max(0, start - EXCERPT_CONTEXT)
    right = min(len(text), end + EXCERPT_CONTEXT)
    return {
        "before": ("…" if left else "") + text[left:start],
        "match": text[start:end],
        "after": text[end:right] + ("…" if right < len(text) else ""),
    }


def previews(
    user: User, query: str, entities: Iterable[Entity], *, project: UUID | None = None
) -> dict[UUID, list[dict[str, Any]]]:
    """A bounded batch of matching passages, authorized again for the returned page."""
    from iki_server.entities import notebooks

    phrase = " ".join(query.split())
    ids = {entity.pk for entity in entities if notebooks.is_entry(entity.type)}
    if not phrase or not ids:
        return {}
    try:
        sql, params = _matches(user, phrase, project, ids)
    except EmptyResultSet:
        return {}
    pattern = re.compile(re.escape(phrase), flags=re.IGNORECASE)
    with connection.cursor() as cursor:
        cursor.execute(
            sql  # noqa: S608 - compiled permission queries and bound parameters
            + """
            SELECT entity_id, revision, block_id, text
            FROM (
                SELECT *, row_number() OVER (PARTITION BY entity_id ORDER BY block_order, part) AS n
                FROM matches
            ) ranked
            WHERE n <= %s ORDER BY entity_id, n
            """,
            (*params, MAX_MATCHES),
        )
        found: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
        for entry_id, revision, block, text in cursor:
            found[entry_id].append(
                {"revision": revision, "block_id": block, "excerpt": _excerpt(text, pattern)}
            )
    return dict(found)

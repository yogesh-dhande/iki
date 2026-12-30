"""A notebook file block references an ordinary project file and its import results."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Exists, OuterRef, Q, QuerySet

from iki_server.entities import access, notebook_references, notebooks
from iki_server.entities.models import Entity, NotebookEdit, NotebookFileBlock
from iki_server.entities.values import RowProblems, media_type_allowed
from iki_server.files.scan_state import status_for
from iki_server.org.services import Refused
from iki_server.runs import catalog, services
from iki_server.runs.models import EffectKind, ExternalOrigin, RunEffect, RunFile, RunFileRole

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.files.models import File
    from iki_server.org.models import Project
    from iki_spec.model import Field

MAX_PINS = 10_000


def _produced() -> QuerySet[RunEffect]:
    """Only creations. An explicit origin takes precedence over the run's file inputs."""
    return RunEffect.objects.filter(kind=EffectKind.CREATED)


def _single_file_runs() -> QuerySet[RunFile]:
    other = RunFile.objects.filter(run=OuterRef("run"), role=RunFileRole.PARAM).exclude(
        file=OuterRef("file")
    )
    return RunFile.objects.filter(role=RunFileRole.PARAM).filter(~Exists(other))


def records(user: User, project: Project, file_id: UUID) -> QuerySet[Entity]:
    return records_from(user, project, {file_id})


def records_from(user: User, project: Project, file_ids: Collection[UUID]) -> QuerySet[Entity]:
    """The records imported from any of the files, as :func:`records` finds them."""
    origins = ExternalOrigin.objects.filter(entity=OuterRef("pk"), file_id__in=file_ids, revision=1)
    using = _single_file_runs().filter(file_id__in=file_ids).values("run_id")
    explicit = ExternalOrigin.objects.filter(
        run=OuterRef("run"), entity=OuterRef("entity")
    ).exclude(file=None)
    made = _produced().filter(entity=OuterRef("pk"), run_id__in=using).filter(~Exists(explicit))
    return access.readable(user).filter(Exists(origins) | Exists(made), owner_project=project)


def source_files(record: Entity) -> QuerySet[RunFile]:
    explicit = ExternalOrigin.objects.filter(entity=record, revision=1).exclude(file=None)
    implicit = _produced().filter(entity=record).exclude(run_id__in=explicit.values("run_id"))
    return _single_file_runs().filter(run_id__in=implicit.values("run_id"))


def backlinks(user: User, record: Entity) -> list[dict[str, Any]]:
    """The file blocks that held a file the record was imported from, even after it was
    replaced: each with the latest numbered revision that held it, or for the entry's
    project's readers, the latest draft edit, when no revision did."""
    ids = set(
        ExternalOrigin.objects.filter(entity=record, revision=1)
        .exclude(file=None)
        .values_list("file_id", flat=True)
    )
    ids.update(source_files(record).values_list("file_id", flat=True))
    if not ids:
        return []
    file_ids = list(access.readable_files(user).filter(pk__in=ids).values_list("pk", flat=True))
    if not file_ids:
        return []
    blocks = (
        NotebookFileBlock.objects.filter(
            file_id__in=file_ids, entity_id__in=access.readable(user).values("pk")
        )
        .filter(
            Q(revision__isnull=False)
            | Q(entity__owner_project_id__in=access.readable_projects(user).values("pk"))
        )
        .values_list(
            "entity_id", "entity__hrid", "block_id", "file_id", "revision", "edit", "draft"
        )
    )
    return [
        {
            "entry_id": entry_id,
            "entry_hrid": hrid,
            "block_id": str(block_id),
            "file_id": str(file_id),
            "revision": revision,
            "edit": draft if edit is None else edit,
        }
        for entry_id, hrid, block_id, file_id, revision, edit, draft in blocks
    ]


def record(edits: Iterable[NotebookEdit]) -> None:
    """Record where new edits' file blocks hold their files, in the edits' transaction:
    the latest numbered revision and the latest autosave of each block's each file."""
    held: dict[tuple[UUID, str, str], tuple[int | None, int | None, int | None]] = {}
    for edit in edits:
        for block in edit.body if isinstance(edit.body, list) else ():
            if not isinstance(block, dict) or block.get("kind") != "file":
                continue
            if not block.get("file") or not block.get("block_id"):
                continue
            key = (edit.entity_id, str(block["block_id"]), str(block["file"]))
            revision, numbered, draft = held.get(key, (None, None, None))
            if edit.revision is None:
                draft = max(draft or 0, edit.sequence)
            elif numbered is None or edit.sequence > numbered:
                revision, numbered = edit.revision, edit.sequence
            held[key] = (revision, numbered, draft)
    if not held:
        return
    keys, values = list(held), list(held.values())
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO iki_notebook_file_block AS t "
            "(entity_id, block_id, file_id, revision, edit, draft) "
            "SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %s::int[], %s::int[], "
            "%s::int[]) "
            "ON CONFLICT (entity_id, block_id, file_id) DO UPDATE SET "
            "revision = CASE WHEN EXCLUDED.edit > coalesce(t.edit, 0) "
            "THEN EXCLUDED.revision ELSE t.revision END, "
            "edit = greatest(t.edit, EXCLUDED.edit), draft = greatest(t.draft, EXCLUDED.draft)",
            [
                [key[0] for key in keys],
                [key[1] for key in keys],
                [key[2] for key in keys],
                [value[0] for value in values],
                [value[1] for value in values],
                [value[2] for value in values],
            ],
        )


def versions(user: User, entry: Entity, block_id: UUID) -> list[dict[str, Any]]:
    """The files a block has held, newest first: each from the draft edit that first saved
    it there, with the first numbered revision that kept it. Replacing a file keeps the
    block, so its earlier files stay in the entry's history. A file the caller can no
    longer read is listed without its details."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT e.sequence, e.revision, e.created_at, b->>'file' "
            "FROM iki_notebook_edit e CROSS JOIN LATERAL jsonb_array_elements(e.body) b "
            "WHERE e.entity_id = %s AND b->>'block_id' = %s AND b->>'kind' = 'file' "
            "ORDER BY e.sequence",
            [entry.pk, str(block_id)],
        )
        rows = cursor.fetchall()
    held: list[dict[str, Any]] = []
    for sequence, revision, at, file_id in rows:
        if not held or held[-1]["file_id"] != file_id:
            held.append(
                {"file_id": file_id, "edit": sequence, "saved_at": at, "revision": revision}
            )
        elif held[-1]["revision"] is None:
            held[-1]["revision"] = revision
    readable = (
        access.readable_files(user)
        .filter(pk__in={UUID(version["file_id"]) for version in held})
        .select_related("blob")
        .in_bulk()
    )
    out = []
    for version in reversed(held):
        file = readable.get(UUID(version["file_id"]))
        out.append(
            {
                **version,
                "file": None
                if file is None
                else {
                    "id": file.pk,
                    "name": file.name,
                    "media_type": file.media_type,
                    "size": file.blob.size,
                    "sha256": file.blob.sha256,
                },
            }
        )
    return out


def prepare(
    user: User,
    project: Project,
    type_name: str,
    body: Sequence[dict[str, Any]],
    *,
    pin: bool = False,
) -> None:
    if not notebooks.is_entry(type_name):
        return
    saved: dict[UUID, list[dict[str, Any]]] = {}
    pinned = 0
    for i, block in enumerate(body):
        if block["kind"] != "file":
            continue
        block["file_records"] = None
        if not pin:
            continue
        file_id = UUID(str(block["file"]))
        if file_id not in saved:
            made = list(
                records(user, project, file_id)
                .select_related("entry")
                .order_by("pk")[: MAX_PINS + 1]
            )
            if len(made) > MAX_PINS:
                raise RowProblems({f"{i}/file": ["Too many imported records to pin in one block."]})
            saved[file_id] = [notebook_references.record_pin(record) for record in made]
        pinned += len(saved[file_id])
        if pinned > MAX_PINS:
            raise RowProblems({f"{i}/file": ["Too many imported records to pin in this entry."]})
        block["file_records"] = saved[file_id]


def _accepts(field: Field, file: File) -> bool:
    slot = field.items if field.type == "list" else field
    return (
        slot is not None
        and slot.type == "file"
        and (not slot.media_types or media_type_allowed(file.media_type, slot.media_types))
        and (slot.max_size is None or slot.max_size >= file.blob.size)
    )


def actions(user: User, project: Project, file: File) -> list[dict[str, Any]]:
    """The caller can open the ordinary run form with the matching parameter prefilled."""
    if not status_for(file.blob).usable:
        return []
    found = []
    for action in sorted(catalog.actions().values(), key=lambda action: action.qualified_name):
        params = [name for name, field in action.params.items() if _accepts(field, file)]
        if not params:
            continue
        try:
            services.may_launch(user, action, project)
        except (PermissionDenied, Refused):
            continue
        found.append(
            {"name": action.qualified_name, "label": action.label or action.name, "params": params}
        )
    return found

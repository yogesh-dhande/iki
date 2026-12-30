"""Notebook documents, edit history and provenance (ADR 0335)."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import OuterRef, QuerySet, Subquery
from django.db.models.lookups import Exact
from django.http import Http404

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.audit import log
from iki_server.entities import access, corrections, notebook_corrections, registry
from iki_server.entities.models import Entity, NotebookEdit, Revision, RevisionKind
from iki_server.entities.values import (
    Invalid,
    RowProblems,
    from_history,
    problems_of,
    shape,
    to_json,
)
from iki_server.files import drafts
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities import pipeline, services
    from iki_server.org.models import Project
    from iki_spec.model import Field

ENTRY = "iki/core.NotebookEntry"
BODY = "body"
ORIGIN = "started_from"
AMENDMENT = "amendment"
TEMPLATE_ORIGIN = "started_from_template"
ENTRY_KIND = "entry_kind"
EntryKind = Literal["note", "experiment"]
MAX_BODY_BYTES = 2 * 1024 * 1024
BLOCK_FIELDS = {
    "section": ({"date", "heading"}, set()),
    "prose": ({"prose"}, {"method"}),
    "checklist": ({"steps"}, {"method"}),
    "image": ({"image", "caption"}, set()),
    "file": ({"file", "caption"}, {"file_records"}),
    "step": ({"instruction", "required"}, {"source_block_id"}),
    "prompt": ({"prompt_label"}, {"prompt_hint", "prompt_answer"}),
    "table": ({"table"}, set()),
    "working_table": ({"working_table"}, set()),
    "working_values": ({"working_values"}, set()),
    "mention": ({"record_id"}, set()),
    "record": ({"record_id"}, {"record_revision", "entry_revision", "run_snapshot"}),
}
CHECKPOINT_NEEDED = "Save a notebook checkpoint and review its revision before signing or locking."


def is_entry(type_name: str) -> bool:
    return registry.is_a(type_name, ENTRY)


def body_field() -> Field:
    return shape(ENTRY).fields()[BODY]


def validate_body(rows: list[dict[str, Any]]) -> None:
    """Enforce each block's layout and accept only text spans with known marks.

    The field's JSON Schema rejects markup nodes, attributes and URLs. Text in spans,
    headings, captions and checklist items is literal UTF-8. It never becomes HTML.
    """
    problems: dict[str, list[str]] = {}
    for index, block in enumerate(rows):
        required, optional = BLOCK_FIELDS[block["kind"]]
        payload = {k for k, value in block.items() if value is not None} - {"block_id", "kind"}
        for key in sorted(required - payload):
            problems[f"{index}/{key}"] = ["is required for this kind of block."]
        for key in sorted(payload - required - optional):
            problems[f"{index}/{key}"] = ["isn't a field of this kind of block."]
        for key in ("heading", "caption", "instruction", "prompt_label"):
            text = block.get(key)
            if text is not None and not text.strip():
                problems[f"{index}/{key}"] = ["needs text."]
        for at, span in enumerate(block.get("prose") or ()):
            # A mention's text stands in for its target, which each reader is shown as they
            # can open it: it never carries the target's name.
            if span.get("mention") and (span["text"] != "@" or span.get("marks")):
                problems[f"{index}/prose/{at}"] = ["A mention's text is @, with no marks."]
    if problems:
        raise RowProblems(problems)
    try:
        serialized = json.dumps(to_json(body_field(), rows), ensure_ascii=False).encode()
    except UnicodeEncodeError:
        raise RowProblems({"": ["contains invalid Unicode."]}) from None
    for block in rows:
        texts = [
            block.get(key) or ""
            for key in (
                "heading",
                "caption",
                "instruction",
                "prompt_label",
                "prompt_hint",
                "prompt_answer",
            )
        ]
        texts.extend(item["text"] for item in (block.get("steps") or []))
        texts.extend(span["text"] for span in (block.get("prose") or []))
        if any("\x00" in text for text in texts):
            raise RowProblems({"": ["contains a null character."]})
    if len(serialized) > MAX_BODY_BYTES:
        raise RowProblems({"": ["can have at most 2 MiB of document data."]})


def validate_plan(plan: pipeline.Plan) -> None:
    """Check the project boundaries and tree topology under a project transaction lock."""
    if not is_entry(plan.type_name):
        return
    parent = plan.values.get("part_of")
    if parent is None:
        return
    project = plan.project
    assert project is not None  # noqa: S101 - notebooks belong to projects
    # Concurrent A → B and B → A take the same lock before reading the tree.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"iki-notebook-tree:{project.pk}"],
        )
    targets = shape(ENTRY).model._default_manager.filter(
        owner_project=project, purged_at__isnull=True
    )
    if not targets.filter(pk=parent, archived_at__isnull=True).exists():
        raise Invalid({"part_of": ["Choose an active record in this project."]})
    seen = {plan.entity.pk}
    while parent is not None:
        if parent in seen:
            raise Invalid({"part_of": ["That would create a cycle."]})
        seen.add(parent)
        # The runtime model is the generated NotebookEntry, with its part_of field.
        parent = targets.filter(pk=parent).values_list("part_of_id", flat=True).first()  # type: ignore[misc]


def latest(entity: Entity) -> NotebookEdit | None:
    return NotebookEdit.objects.filter(entity=entity).order_by("-sequence").first()


def pending_ids(entities: Iterable[Entity]) -> set[UUID]:
    ids = {e.pk for e in entities if is_entry(e.type)}
    if not ids:
        return set()
    return {
        pk
        for pk, revision in (
            NotebookEdit.objects.filter(entity_id__in=ids)
            .order_by("entity_id", "-sequence")
            .distinct("entity_id")
            .values_list("entity_id", "revision")
        )
        if revision is None
    }


def _sequence(edit: NotebookEdit | None) -> int:
    return edit.sequence if edit is not None else 0


class StaleDraft(Refused):
    code = "stale_notebook_draft"

    def __init__(self, sequence: int) -> None:
        super().__init__("The notebook draft changed. Read it again before saving.")
        self.extensions = {"edit": sequence}


def _locked(user: User, entity: Entity, revision: int) -> Entity:
    from iki_server.entities import services, states

    entity = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
    if not access.can_edit(user, entity):
        raise PermissionDenied
    if entity.revision != revision:
        raise services.Stale(entity.revision)
    if entity.archived_at or entity.purged_at:
        raise Refused("Restore this notebook entry before editing its draft.")
    if why := states.locked_why(entity):
        raise Refused(why)
    return entity


def _current(entity: Entity) -> list[dict[str, Any]]:
    from iki_server.entities import services

    values = services.current_values(services.specific(entity))
    return cast("list[dict[str, Any]]", to_json(body_field(), values[BODY]))


def draft(entity: Entity) -> tuple[int, list[dict[str, Any]], bool]:
    edit = latest(entity)
    if edit is not None and edit.revision is None:
        return edit.sequence, edit.body, True
    return _sequence(edit), _current(entity), False


def correction(entity: Entity, user: User) -> dict[str, Any] | None:
    """For an entry whose lock was lifted, whose saves each need a reason (ADR 0120): the
    state change that lifted it, and the reason this person gave for their own saves since,
    which their editor sends again with each until the entry locks again. Each actor gives
    its own: a person's agent doesn't take theirs, nor they their agent's."""
    if not entity.has_been_locked or entity.locked:
        return None
    lifted = (
        Revision.objects.filter(entity=entity, kind=RevisionKind.STATE_CHANGED)
        .select_related("user")
        .order_by("-number")
        .first()
    )
    if lifted is None:
        # No revision says what lifted it, so no round to have given a reason in.
        return {"lifted": None, "reason": ""}
    edits = NotebookEdit.objects.filter(entity=entity, base_revision__gte=lifted.number)
    return {"lifted": lifted, "reason": notebook_corrections.own_reason(edits, user.pk)}


def _match(edit: NotebookEdit | None, expected: int) -> None:
    if (sequence := _sequence(edit)) != expected:
        raise StaleDraft(sequence)


@transaction.atomic
def autosave(
    user: User, entity: Entity, body: list[dict[str, Any]], *, revision: int, edit: int, reason: str
) -> None:
    from iki_server.entities import (
        notebook_capture,
        notebook_files,
        notebook_references,
        notebook_working,
        protocols,
        services,
    )

    locked = _locked(user, entity, revision)
    previous = latest(locked)
    _match(previous, edit)
    before = (
        previous.body if previous is not None and previous.revision is None else _current(locked)
    )
    project = services.owner_of(locked)
    field = body_field()
    notebook_references.resolve_body(user, project.pk, body)
    try:
        rows = shape(locked.type).field_value(field, body, access.refs_for(user, project))
        validate_body(rows)
        previous_rows = from_history(field, before)
        values = services.current_values(services.specific(locked))
        protected = protocols.protected_steps(locked, values.get(protocols.SOURCE))
        rows = services._row_ids(field, rows, protocols.restore_ids(previous_rows, protected))
        protocols.protect_body(rows, protected)
        notebook_references.prepare(user, locked.type, rows, previous_rows, entry=locked)
        notebook_working.prepare(user, project, locked.type, rows, previous_rows)
        notebook_files.prepare(user, project, locked.type, rows)
        after = to_json(field, rows)
        notebook_capture.validate_document(locked.type, after, before)
    except ValueError as error:
        raise Invalid(problems_of(BODY, error)) from None
    notebook_capture.protect_submitted(locked, before, after)
    # Draft attachments are already in the project or readable via one of its records.
    file_ids = {row[k] for row in rows for k in ("image", "file") if row[k] is not None}
    previous_files = {
        UUID(block[key]) for block in before for key in ("image", "file") if block.get(key)
    }
    new_files = file_ids - previous_files
    # A file block whose file was replaced keeps the block: its earlier file stays as one
    # of the block's versions, never discarded as an attachment taken out would be.
    kept_blocks = {str(row["block_id"]): row for row in rows if row.get("block_id")}
    replaced = {
        UUID(block[key])
        for block in before
        for key in ("image", "file")
        if block.get(key)
        and (now := kept_blocks.get(str(block.get("block_id"))))
        and now.get("kind") == block.get("kind")
        and str(now.get(key)) != block[key]
    }
    if new_files - set(
        access.project_files(project).filter(pk__in=new_files).values_list("pk", flat=True)
    ):
        raise Invalid({BODY: ["Choose a file in this entry's project."]})
    changed = not same_document(before, after)
    if not reason.strip() and (changed or locked.has_been_locked):
        notebook_corrections.check(
            locked,
            corrections.rules([locked], writing=True)[locked.pk],
            to_json(field, values.get(BODY) or []),
            before,
            after,
            author=user.pk,
        )
    if changed:
        try:
            with drafts.editing_notebook(user, new_files, previous_files - file_ids - replaced):
                saved = _edit(
                    locked,
                    user,
                    _sequence(previous),
                    after,
                    before,
                    "autosave",
                    revision,
                    reason=reason.strip(),
                )
                append([saved])
        except drafts.PrunedDraftError as error:
            raise Invalid({BODY: [str(error)]}) from error
        log.record(
            "notebook.autosaved",
            actor=user,
            target=locked,
            project=project,
            # The edit keeps its reason. The numbered revision publishes it once.
            data={"edit": saved.sequence, "blocks": saved.changes},
        )


@transaction.atomic
def checkpoint(
    user: User, entity: Entity, kind: str, *, revision: int, edit: int, reason: str
) -> None:
    from iki_server.entities import notebook_references, services

    locked = _locked(user, entity, revision)
    previous = latest(locked)
    _match(previous, edit)
    pending = previous is not None and previous.revision is None
    body = previous.body if pending and previous is not None else _current(locked)
    if pending or (
        kind in notebook_references.SIGNING_CHECKPOINTS and notebook_references.has_blocks(body)
    ):
        given = notebook_corrections.checkpoint_reason(locked, reason) if pending else reason
        if not reason.strip():
            rule = corrections.rules([locked], writing=True)[locked.pk]
            recorded = _current(locked) if pending else body
            notebook_corrections.check(
                locked, rule, recorded, recorded, body, explained=bool(given)
            )
        services.update(
            user,
            locked,
            {BODY: body},
            expected_revision=revision,
            reason=given,
            _notebook_checkpoint=kind,
            _checkpoint_reason=reason.strip(),
            _notebook_draft=previous if pending else None,
        )


def capture(plan: pipeline.Plan, revision: Revision, was: Mapping[str, Any]) -> dict[UUID, int]:
    """Record ordinary body writes too, alongside their entity revision."""
    field = body_field()
    if BODY in plan.values:
        before = to_json(field, was.get(BODY) or [])
        after = to_json(field, plan.values[BODY])
    else:
        before = after = _current(plan.entity)
    return write_checkpoints(
        [
            Checkpoint(
                plan.entity,
                revision,
                after,
                before,
                plan.notebook_checkpoint or "checkpoint",
                supplied_reason=plan.checkpoint_reason,
            )
        ]
    )


@dataclass(frozen=True)
class Checkpoint:
    entity: Entity
    revision: Revision
    body: list[dict[str, Any]]
    before: Sequence[dict[str, Any]] = ()
    kind: str = "checkpoint"
    supplied_reason: str = ""


def write_checkpoints(entries: Sequence[Checkpoint]) -> dict[UUID, int]:
    """Publish one numbered edit per entry, under its revision's authority and lock."""
    existing = [item.entity.pk for item in entries if item.revision.number > 1]
    previous = dict(
        NotebookEdit.objects.filter(entity_id__in=existing)
        .order_by("entity_id", "-sequence")
        .distinct("entity_id")
        .values_list("entity_id", "sequence")
    )
    edits = [
        _edit(
            item.entity,
            item.revision.user,
            previous.get(item.entity.pk, 0),
            item.body,
            item.before,
            item.kind,
            max(1, item.revision.number - 1),
            revision=item.revision,
            reason=item.revision.reason,
            supplied_reason=item.supplied_reason,
        )
        for item in entries
    ]
    append(edits)
    from iki_server.entities import notebook_search

    return notebook_search.index(edits) or {}


def append(edits: Sequence[NotebookEdit]) -> None:
    """Write new edits, each under its entry's lock, with where their file blocks hold
    their files (ADR 0443)."""
    from iki_server.entities import notebook_files

    NotebookEdit.objects.bulk_create(edits)
    notebook_files.record(edits)


def require_checkpoints(expected: Mapping[UUID, int], published: Mapping[UUID, int] | None) -> None:
    """Every required checkpoint must have published its numbered edit in this batch."""
    for entity_id, revision in expected.items():
        if published is None or published.get(entity_id) != revision:
            missing = "numbered edit" if published is None else "search document"
            raise RuntimeError(f"Notebook {entity_id} revision {revision} has no {missing}.")


def _edit(
    entity: Entity,
    user: User | None,
    previous: int,
    body: list[dict[str, Any]],
    before: Sequence[dict[str, Any]],
    kind: str,
    base_revision: int,
    *,
    revision: Revision | None = None,
    reason: str = "",
    supplied_reason: str = "",
) -> NotebookEdit:
    return NotebookEdit(
        entity=entity,
        sequence=previous + 1,
        base_revision=base_revision,
        revision=revision.number if revision is not None else None,
        kind=kind,
        user=user,
        via=revision.via if revision is not None else log.current_via(),
        client=revision.client if revision is not None else log.current_oauth_client(),
        agent=revision.agent if revision is not None else log.current_agent(),
        body=body,
        changes=block_changes(before, body),
        supplied_reason=supplied_reason,
        reason=reason,
    )


def _block_snapshot(block: Mapping[str, Any]) -> str:
    # Absent optional fields read as null after a schema change. JSON also distinguishes
    # a result cell's Boolean from an equal Python number, such as false and zero.
    return json.dumps(
        {key: value for key, value in block.items() if value is not None}, sort_keys=True
    )


def same_document(before: Sequence[dict[str, Any]], after: Sequence[dict[str, Any]]) -> bool:
    return list(map(_block_snapshot, before)) == list(map(_block_snapshot, after))


def block_changes(
    before: Sequence[dict[str, Any]], after: Sequence[dict[str, Any]]
) -> list[dict[str, str]]:
    """Attribute insertions, removals, content edits and reorderings by stable block ID."""
    # Older snapshots do not have cells added to the document schema later.
    old = {row["block_id"]: _block_snapshot(row) for row in before}
    new = {row["block_id"]: _block_snapshot(row) for row in after}
    stayed = old.keys() & new.keys()
    old_at = {key: i for i, key in enumerate(k for k in old if k in stayed)}
    new_at = {key: i for i, key in enumerate(k for k in new if k in stayed)}
    changes = []
    for key in dict.fromkeys([*new, *old]):
        if key not in old:
            changes.append({"block_id": key, "kind": "inserted"})
        elif key not in new:
            changes.append({"block_id": key, "kind": "removed"})
        else:
            if old[key] != new[key]:
                changes.append({"block_id": key, "kind": "edited"})
            if old_at[key] != new_at[key]:
                changes.append({"block_id": key, "kind": "moved"})
    return changes


def authors_at(
    entities: Iterable[Entity],
) -> dict[tuple[UUID, int], list[dict[str, Any]]]:
    """Autosave authors in the checkpoint that incorporated their work."""
    ids = {e.pk for e in entities if is_entry(e.type)}
    out = {}
    authors: dict[UUID, dict[UUID, None]] = defaultdict(dict)
    for pk, revision, user_id in (
        NotebookEdit.objects.filter(entity_id__in=ids)
        .order_by("entity_id", "sequence")
        .values_list("entity_id", "revision", "user_id")
    ):
        if revision is None and user_id is not None:
            authors[pk][user_id] = None
        elif pk in authors:
            out[pk, revision] = [
                {"by": str(author), "fields": [BODY]} for author in authors.pop(pk)
            ]
    return out


def children(parent_ids: Iterable[UUID]) -> QuerySet[NotebookEntry]:
    """Current children in their parent's project, including archived children."""
    # Compare both owners by key after the part_of_id seek. Even one bare
    # owner column can drive a scan of the whole owner index during an import.
    parent = Entity.objects.filter(pk=OuterRef("part_of_id"))
    child = Entity.objects.filter(pk=OuterRef("pk"), purged_at__isnull=True)
    return NotebookEntry.objects.filter(
        Exact(
            Subquery(child.values("owner_project_id")[:1]),
            Subquery(parent.values("owner_project_id")[:1]),
        ),
        part_of_id__in=parent_ids,
    ).order_by("created_at", "pk")


@dataclass(frozen=True)
class Origin:
    record: UUID
    revision: int
    field: str = ORIGIN


@dataclass(frozen=True)
class Start:
    title: str
    section_date: date
    type_name: str
    part_of: str | None
    entry_kind: EntryKind | None = None

    def values(self, body: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "title": self.title,
            "part_of": self.part_of,
            **({ENTRY_KIND: self.entry_kind} if self.entry_kind is not None else {}),
            BODY: body,
        }

    def check_type(self) -> None:
        if not is_entry(self.type_name):
            raise Invalid({"type": ["Choose a notebook entry type."]})


@dataclass
class Copy:
    body: list[dict[str, Any]]
    entry_kind: EntryKind
    original_version: UUID | None
    version: Entity | None


def reusable_blocks(
    body: Sequence[dict[str, Any]], section_date: date, *, template: bool = False
) -> list[dict[str, Any]]:
    blocks = []
    for row in body:
        kind = row["kind"]
        if kind == "section":
            blocks.append(
                {"kind": kind, "date": section_date.isoformat(), "heading": row["heading"]}
            )
        elif (template or row.get("method") is True) and kind == "prose":
            blocks.append({"kind": kind, "prose": row["prose"], "method": row.get("method")})
        elif (template or row.get("method") is True) and kind == "checklist":
            steps = [{"text": item["text"], "checked": False} for item in row["steps"]]
            blocks.append({"kind": kind, "steps": steps, "method": row.get("method")})
        elif kind == "prompt":
            blocks.append(
                {
                    "kind": kind,
                    "prompt_label": row["prompt_label"],
                    "prompt_hint": row.get("prompt_hint"),
                }
            )
        elif kind == "working_values":
            blocks.append(
                {
                    "kind": kind,
                    "working_values": {
                        name: {**amount, "value": amount["value"] if template else None}
                        for name, amount in row["working_values"].items()
                    },
                }
            )
        elif kind == "working_table":
            blocks.append(
                {
                    "kind": kind,
                    "working_table": {"columns": row["working_table"]["columns"], "rows": []},
                }
            )
        elif kind == "table":
            table = row["table"]
            blocks.append(
                {
                    "kind": kind,
                    "table": {"type": table["type"], "columns": table["columns"], "rows": []},
                }
            )
    return blocks


def preview_copy(
    user: User, source: Entity, number: int, target: Project, section_date: date
) -> Copy:
    from iki_server.entities import notebook_references, protocols, services

    if not (is_entry(source.type) and access.can_read(user, source)):
        raise Http404
    permissions.require(user, Action.PROJECT_EDIT, target)
    if not access.shareable_into(user, target).filter(pk=source.pk).exists():
        raise Refused(services.unshareable(user, source, target))
    if not Revision.objects.filter(entity=source, number=number).exists():
        raise Http404
    values = services.values_at(source, number)
    body = values.get(BODY) or []
    original = None
    version = None
    if pin := values.get(protocols.SOURCE):
        original, family, method_ids = protocols.copy_source(source, pin[0])
        version = protocols.current_for(target, family)
        # Keep the caller's reusable additions. The selected publication supplies its method.
        body = [row for row in body if row["block_id"] not in method_ids]
    blocks = notebook_references.without_unreadable_mentions(
        user, reusable_blocks(body, section_date)
    )
    return Copy(blocks, values.get(ENTRY_KIND) or "note", original, version)


@transaction.atomic
def start_from(
    user: User, source: Entity, number: int, target: Project, start: Start
) -> services.Saved:
    from iki_server.entities import protocols, services

    start.check_type()
    copy = preview_copy(user, source, number, target, start.section_date)
    start = replace(start, entry_kind=start.entry_kind or copy.entry_kind)
    origin = Origin(source.pk, number)
    if copy.version is not None:
        return protocols.start_run(
            user, copy.version, target, start, extra=copy.body, origin=origin
        )
    return services.create(
        user, start.type_name, target, start.values(copy.body), _notebook_origin=origin
    )

"""Record mentions and evidence pins in notebook documents."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from hashlib import sha256
from typing import TYPE_CHECKING, Any, TypeGuard
from uuid import UUID

from django.contrib.postgres.expressions import ArraySubquery
from django.db import connection
from django.db.models import OuterRef, Q
from django.db.models.functions import JSONObject

from iki_server.entities import access, notebooks, resolve, services
from iki_server.entities.models import NotebookEdit, NotebookRunSnapshot
from iki_server.entities.values import RowProblems
from iki_server.files.models import UploadState
from iki_server.runs.models import RunArtifact
from iki_server.runs.services import visible_runs
from iki_spec.bundles.proof import canonical_bytes

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities.models import Entity

KINDS = frozenset({"mention", "record"})
PIN_FIELDS = ("record_revision", "entry_revision", "run_snapshot")
SIGNING_CHECKPOINTS = frozenset({"submit", "sign"})
MENTION_TEXT = "@"


def resolve_body(user: User, project_id: UUID | None, body: object) -> None:
    """Resolve record slots before the document schema checks the submitted blocks.

    A cell can hold a record or literal text. Leave all other values, including
    malformed blocks, for the schema to check at their original positions.
    """
    slots: list[tuple[dict[str, Any], str, str]] = []

    def take(value: object, field: str = "record_id") -> None:
        if isinstance(value, dict):
            ref = value.get(field)
            if isinstance(ref, str) and resolve.is_hrid(ref):
                slots.append((value, field, ref))

    if not isinstance(body, list):
        return
    for block in body:
        if not isinstance(block, dict):
            continue
        take(block)
        if isinstance(prose := block.get("prose"), list):
            for span in prose:
                take(span, "mention")
        if isinstance(pins := block.get("file_records"), list):
            for pin in pins:
                take(pin)
        table = block.get("working_table")
        if isinstance(table, dict) and isinstance(rows := table.get("rows"), list):
            for row in rows:
                if isinstance(row, dict):
                    for name in ("cells", "pins"):
                        if isinstance(cells := row.get(name), dict):
                            for cell in cells.values():
                                take(cell)
    if slots:
        ids = resolve.record_ids(user, (ref for _, _, ref in slots), project_id)
        for slot, field, ref in slots:
            slot[field] = str(ids[ref])


def mentioned(row: Mapping[str, Any]) -> list[UUID]:
    """The targets a text block mentions in its spans, once each, in reading order."""
    if row.get("kind") != "prose":
        return []
    found = dict.fromkeys(
        UUID(span["mention"]) for span in row.get("prose") or () if span.get("mention")
    )
    return list(found)


def in_cells(row: Mapping[str, Any]) -> list[UUID]:
    """The records a working table's cells name, once each, row by row and column by
    column."""
    if row.get("kind") != "working_table":
        return []
    table = row.get("working_table") or {}
    columns = [column["name"] for column in table.get("columns") or ()]
    found = dict.fromkeys(
        UUID(str(value["record_id"]))
        for each in table.get("rows") or ()
        for name in columns
        if isinstance(value := (each.get("cells") or {}).get(name), dict)
    )
    return list(found)


def is_document(body: object) -> TypeGuard[list[dict[str, Any]]]:
    """Whether a saved ``body`` value is a notebook document's blocks."""
    return (
        isinstance(body, list)
        and bool(body)
        and all(
            isinstance(block, dict) and "block_id" in block and "kind" in block for block in body
        )
    )


def references(body: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each reference in reading order: a mention or record block, and each target a text
    block mentions or a working table's cells name. These carry their block's ID."""
    found: list[dict[str, Any]] = []
    for block in body:
        if block["kind"] in KINDS:
            found.append(dict(block))
        else:
            found.extend(
                {"block_id": block["block_id"], "kind": "mention", "record_id": str(target)}
                for target in mentioned(block) or in_cells(block)
            )
    return found


def pins(body: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The revisions a signing checkpoint pinned, in reading order: each record block's,
    each record a working table names and each record imported from a file block's file."""
    found: list[Mapping[str, Any]] = []
    for block in body:
        if block.get("kind") in KINDS and block.get("record_revision"):
            found.append(block)
        elif block.get("kind") == "working_table":
            for row in (block.get("working_table") or {}).get("rows") or ():
                found.extend((row.get("pins") or {}).values())
        elif block.get("kind") == "file":
            found.extend(block.get("file_records") or ())
    return [
        {
            "record_id": str(pin["record_id"]),
            "record_revision": pin["record_revision"],
            "entry_revision": pin.get("entry_revision"),
        }
        for pin in found
    ]


def named(body: Sequence[Mapping[str, Any]]) -> set[UUID]:
    """Every record, file or run a document names by its ID: its references and the records
    its checkpoints pinned. A bundle follows them as it does ``ref`` values (ADR 0378)."""
    found = {UUID(str(r["record_id"])) for r in references(body) if r.get("record_id")}
    return found | {UUID(p["record_id"]) for p in pins(body)}


def mentioning(ids: Collection[UUID], limit: int | None = None) -> list[tuple[UUID, UUID]]:
    """Each entry whose latest revision mentions one of ``ids`` in its text, shows it as a
    mention or record block or names it in a working table's cell, with the target, whoever
    can read them: the caller checks access to both. With a ``limit``, the rows read from
    each of the two indexes stop one past it, for the caller to refuse."""
    from iki_plugin_iki__core.models import NotebookEntry_body

    if not ids or limit == 0:
        return []
    text = [str(pk) for pk in ids]
    wanted = set(text)
    found: dict[tuple[UUID, UUID], None] = {}
    # A text block's mentions are found through the prose index (migration 0015).
    mentions = Q(record_id__in=text)
    for each in text:
        mentions |= Q(kind="prose", prose__contains=[{"mention": each}])
    rows = NotebookEntry_body.objects.filter(mentions).order_by("entity_id", "position")
    rows = rows if limit is None else rows[: limit + 1]
    for writer, shown, prose in rows.values_list("entity_id", "record_id", "prose"):
        if shown in wanted:
            found[writer, UUID(shown)] = None
        for span in prose or ():
            if (named := span.get("mention")) in wanted:
                found[writer, UUID(named)] = None
    # A working table's are found through the index of the records its cells name
    # (migration 0020), then read from the tables that name them.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT b.entity_id, c.value->>'record_id' "
            "FROM iki__core_notebookentry__body b "
            "CROSS JOIN LATERAL jsonb_array_elements(b.working_table->'rows') r "
            "CROSS JOIN LATERAL jsonb_each(r->'cells') c "
            "WHERE b.kind = 'working_table' "
            "AND jsonb_path_query_array(b.working_table, '$.rows[*].cells.*.record_id') ?| %s "
            "AND jsonb_typeof(c.value) = 'object' "
            "AND c.value->>'record_id' = ANY(%s) ORDER BY b.entity_id LIMIT %s",
            [text, text, None if limit is None else limit + 1],
        )
        for table, cell in cursor.fetchall():
            found[table, UUID(cell)] = None
    return list(found)


def targets(user: User, ids: set[UUID]) -> dict[UUID, Entity]:
    return access.readable(user).filter(pk__in=ids).select_related("entry").in_bulk(ids)


def readable_targets(user: User, ids: set[UUID]) -> set[UUID]:
    """The records, files and runs among `ids` the user can open."""
    if not ids:
        return set()
    found = set(access.readable(user).filter(pk__in=ids).values_list("pk", flat=True))
    found |= set(
        access.readable_files(user).filter(pk__in=ids - found).values_list("pk", flat=True)
    )
    found |= set(visible_runs(user).filter(pk__in=ids - found).values_list("pk", flat=True))
    return found


def without_unreadable_mentions(user: User, body: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A copy's text, keeping only the mentions its new writer can open: a link they
    couldn't follow tells them nothing, and Iki wouldn't let them write it."""
    ids = {target for row in body for target in mentioned(row)}
    keep = readable_targets(user, ids)
    if keep == ids:
        return body
    return [
        {
            **row,
            "prose": [
                span
                for span in row["prose"]
                if not span.get("mention") or UUID(span["mention"]) in keep
            ],
        }
        if mentioned(row)
        else row
        for row in body
    ]


def run_documents(user: User, ids: set[UUID]) -> dict[UUID, dict[str, Any]]:
    """Read safe run facts and their verified artifact metadata in one database snapshot."""
    if not ids:
        return {}
    files = (
        RunArtifact.objects.filter(run_id=OuterRef("pk"), upload__state=UploadState.READY)
        .order_by("pk")
        .values(
            document=JSONObject(
                id="id",
                name="path",
                media_type="upload__media_type",
                size="upload__size",
                sha256="upload__sha256",
            )
        )
    )
    runs = (
        visible_runs(user)
        .filter(pk__in=ids)
        .annotate(artifact_metadata=ArraySubquery(files))
        .values("pk", "hrid", "action", "status", "started_at", "finished_at", "artifact_metadata")
    )
    return {
        run["pk"]: {
            **run,
            "pk": str(run["pk"]),
            "started_at": run["started_at"].isoformat() if run["started_at"] else None,
            "finished_at": run["finished_at"].isoformat() if run["finished_at"] else None,
        }
        for run in runs
    }


def run_digest(document: dict[str, Any]) -> str:
    return sha256(canonical_bytes(document)).hexdigest()


def entry_revision(record: Entity) -> int | None:
    return record.entry.revision if record.entry is not None else None


def record_pin(record: Entity) -> dict[str, Any]:
    return {
        "record_id": str(record.pk),
        "record_revision": record.revision,
        "entry_revision": entry_revision(record),
    }


def prepare(
    user: User,
    type_name: str,
    body: list[dict[str, Any]],
    before: Sequence[dict[str, Any]] = (),
    *,
    pin: bool = False,
    entry: Entity | None = None,
) -> None:
    """Allow kept links to survive lost access, and set pins exclusively on the server: a
    pin a client sends is ignored, as a copy of what Iki set at some checkpoint that may
    since have been cleared (an editor's copy kept across a return for correction, say). An
    ordinary save leaves each record block unpinned; a signing checkpoint (``pin``) pins it
    to the revision Iki reads now."""
    refs = [(i, row) for i, row in enumerate(body) if row["kind"] in KINDS]
    texts = [(i, found) for i, row in enumerate(body) if (found := mentioned(row))]
    if not refs and not texts:
        return
    old = {row["block_id"]: row for row in before}
    errors: dict[str, list[str]] = {}
    required: dict[int, UUID] = {}
    # A mention typed in text needs a target its writer can read. One the document already
    # had stays, wherever its text moves, as a block's link does, when its writer can no
    # longer read it.
    kept = {target for row in before for target in mentioned(row)}
    written: dict[int, set[UUID]] = {}
    for i, named in texts:
        if not notebooks.is_entry(type_name):
            errors[str(i)] = ["Record references belong to notebook entries."]
            continue
        new = set(named) - kept
        if new:
            written[i] = new
    for i, row in refs:
        row.update(dict.fromkeys(PIN_FIELDS))
        prior = old.get(row["block_id"], {})
        same_target = (
            prior.get("kind") == row["kind"] and prior.get("record_id") == row["record_id"]
        )
        if not notebooks.is_entry(type_name):
            errors[str(i)] = ["Record references belong to notebook entries."]
        elif not same_target or (pin and row["kind"] == "record"):
            required[i] = UUID(row["record_id"])
    if errors:
        raise RowProblems(errors)

    ids = set(required.values()) | {target for new in written.values() for target in new}
    records = targets(user, ids) if ids else {}
    files = (
        set(
            access.readable_files(user)
            .filter(pk__in=ids - records.keys())
            .values_list("pk", flat=True)
        )
        if ids - records.keys()
        else set()
    )
    runs = run_documents(user, ids - records.keys() - files)
    problems = {}
    for i, new in written.items():
        if any(t not in records and t not in files and t not in runs for t in new):
            problems[f"{i}/prose"] = ["Mention a record, run or file you can read."]
    for i, row in refs:
        target = required.get(i)
        if (
            target is not None
            and target not in records
            and target not in files
            and target not in runs
        ):
            problems[f"{i}/record_id"] = ["Choose a record, run or file you can read."]
        elif row["kind"] == "record":
            if entry is not None and UUID(row["record_id"]) == entry.pk:
                problems[f"{i}/record_id"] = ["Use a mention to link to this entry from itself."]
                continue
            if pin and target is not None:
                if target in runs:
                    document = runs[target]
                    digest = run_digest(document)
                    NotebookRunSnapshot.objects.get_or_create(
                        sha256=digest, defaults={"content": document}
                    )
                    row["run_snapshot"] = digest
                    continue
                record = records.get(target)
                # File rows are immutable. Their one version is identified by the file ID.
                if record is None:
                    row["record_revision"] = 1
                else:
                    row.update(record_pin(record))
    if problems:
        raise RowProblems(problems)


def needs_checkpoint(body: Sequence[Mapping[str, Any]]) -> bool:
    return any(
        row["kind"] == "record"
        and row.get("record_revision") is None
        and row.get("run_snapshot") is None
        for row in body
    )


def awaiting_signing_checkpoint(
    entries: Sequence[tuple[Entity, Sequence[Mapping[str, Any]]]],
) -> set[UUID]:
    """Which of ``entries``, each with its document as checkpointed, can't be signed or
    locked before a signing checkpoint: an open one whose record blocks, working tables or
    files its current revision didn't pin, or any with a record block still unpinned."""
    open_with_blocks = [entry for entry, body in entries if not entry.locked and has_blocks(body)]
    current = current_checkpoints(open_with_blocks)
    return {entry.pk for entry in open_with_blocks if entry.pk not in current} | {
        entry.pk for entry, body in entries if needs_checkpoint(body)
    }


def current_checkpoints(entities: Sequence[Entity]) -> set[UUID]:
    """Open entries whose current numbered revision was checkpointed for signing."""
    current = {entity.pk: entity.revision for entity in entities}
    if not current:
        return set()
    saved = NotebookEdit.objects.filter(
        entity_id__in=current, revision__in=set(current.values()), kind__in=SIGNING_CHECKPOINTS
    ).values_list("entity_id", "revision")
    return {pk for pk, revision in saved if current[pk] == revision}


def has_blocks(body: Sequence[Mapping[str, Any]]) -> bool:
    return any(row["kind"] in {"record", "file", "working_table"} for row in body)


def body_at(entry: Entity, revision: int) -> list[dict[str, Any]]:
    return (
        services.revision_values(entry, revision, {notebooks.BODY: notebooks.body_field()}).get(
            notebooks.BODY
        )
        or []
    )

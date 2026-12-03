"""Record mentions and evidence pins in notebook documents."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import OuterRef
from django.db.models.functions import JSONObject

from iki_server.entities import access, notebooks, services
from iki_server.entities.models import NotebookEdit, NotebookRunSnapshot
from iki_server.entities.values import RowProblems
from iki_server.files.models import UploadState
from iki_server.runs.models import RunArtifact
from iki_server.runs.services import visible_runs
from iki_server.signatures.proof import canonical_bytes

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities.models import Entity

KINDS = frozenset({"mention", "record"})
PIN_FIELDS = ("record_revision", "entry_revision", "run_snapshot")
SIGNING_CHECKPOINTS = frozenset({"submit", "sign"})


def targets(user: User, ids: set[UUID]) -> dict[UUID, Entity]:
    return access.readable(user).filter(pk__in=ids).select_related("entry").in_bulk(ids)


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
    """Allow kept links to survive lost access, and set pins exclusively on the server."""
    refs = [(i, row) for i, row in enumerate(body) if row["kind"] in KINDS]
    if not refs:
        return
    old = {row["block_id"]: row for row in before}
    errors: dict[str, list[str]] = {}
    required: dict[int, UUID] = {}
    for i, row in refs:
        prior = old.get(row["block_id"], {})
        same_target = (
            prior.get("kind") == row["kind"] and prior.get("record_id") == row["record_id"]
        )
        if not notebooks.is_entry(type_name):
            errors[str(i)] = ["Record references belong to notebook entries."]
        elif any(
            row.get(name) is not None and (not same_target or row[name] != prior.get(name))
            for name in PIN_FIELDS
        ):
            errors[str(i)] = ["Iki sets the revision at the signing checkpoint."]
        elif not same_target or (pin and row["kind"] == "record"):
            required[i] = UUID(row["record_id"])
    if errors:
        raise RowProblems(errors)

    ids = set(required.values())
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
            row.update(dict.fromkeys(PIN_FIELDS))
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


def needs_checkpoint(body: Sequence[dict[str, Any]]) -> bool:
    return any(
        row["kind"] == "record"
        and row.get("record_revision") is None
        and row.get("run_snapshot") is None
        for row in body
    )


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

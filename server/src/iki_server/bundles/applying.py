"""Applying an import's plan: everything at once, or nothing (ADR 0096).

An Org Admin who is the project's Admin confirms the plan with a reason. A task then reads
the bundle again, moves each HRID sequence past the bundle's numbers and waits for whoever
drew from it before then (``hrids.settle``), so an HRID it keeps is one nobody here will be
given. Then, in one transaction, holding its types' identity locks, it plans it again
against what's here now. If anything changed so that it can't be applied, it stops
and shows the new plan. Otherwise it writes:

- a placeholder for each person nobody here is, who can't sign in (ADR 0382);
- each agent its revisions name, matched by its key;
- each file it names, with its bytes stored once by SHA-256 (or registered where it is);
- each registry entry its records are of that the project's registry doesn't have
  (ADR 0115), with its ID and HRID when they're free here: with its history, every
  revision with its author, time, means and reason, when the bundle has it (ADR 0378),
  or else registered by the import's applier. An entry the registry has gets the values
  it lacks, as registering it again would, and keeps its own history;
- each new entity, with its ID, its HRID (or a new one, when its own is taken here), every
  revision with its author, time, means and reason, and each table's history; and, for an
  entity here from an earlier import, the revisions it doesn't have yet.

Its records are then checked against this deployment's plugins' rules (ADR 0127). They
stay as they were made: one that breaks a rule is reported on it, or for a rule that holds,
held for review by the applier. The database's own rules (``unique``, ``no_overlap``)
refuse the whole import instead, as unique fields do.

Revisions keep who made them and when: the import itself is the record of who brought them
here, why and when, and each imported entity's page links to it.
"""

from __future__ import annotations

import datetime as dt
import tempfile
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import ExitStack, closing
from dataclasses import asdict, dataclass, field
from itertools import batched
from pathlib import Path
from typing import Any

import psycopg
import structlog
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone
from jsonschema import Draft202012Validator

from iki_server.accounts.models import PLACEHOLDER_DOMAIN, SERVICE_ACCOUNT_DOMAIN, Kind, User
from iki_server.api.problems import Problem
from iki_server.audit import log as audit
from iki_server.audit.models import Agent
from iki_server.bundles import members, waiting
from iki_server.bundles.imports import _current, _Planner, _typed, archive_hold, check_archive
from iki_server.bundles.models import (
    BundleImport,
    EntityPlan,
    ImportEntity,
    ImportPerson,
    ImportState,
)
from iki_server.bundles.review import ReviewedPlan, Settled
from iki_server.core import import_statistics, standby_drain
from iki_server.entities import (
    breaches,
    computing,
    hrids,
    identity,
    lists,
    notebook_references,
    notebook_search,
    notebooks,
    registry,
    requests,
    standing,
    states,
    unique,
)
from iki_server.entities import services as entity_services
from iki_server.entities.dashboards import APP
from iki_server.entities.models import Entity, ProjectLink, Revision, RevisionKind
from iki_server.entities.pipeline import quietly, set_value, use_files, write_list
from iki_server.entities.services import identity_lock
from iki_server.entities.values import Shape, clear_rows, shape
from iki_server.files import drafts, storage
from iki_server.files import metadata as stated
from iki_server.files import services as file_services
from iki_server.files.models import Blob, File
from iki_server.files.scan_state import statuses_for_blobs
from iki_server.files.scanner import ScannerError
from iki_server.org.calendar import deployment_zone, project_date
from iki_server.org.models import registry_of
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused
from iki_server.runs import endings, makings
from iki_server.runs import services as run_services
from iki_server.runs.models import (
    ActionRun,
    ApiCall,
    EntityMaking,
    ExternalOrigin,
    Job,
    JobLog,
    Lineage,
    MadeBy,
    Making,
    RunEffect,
    RunFile,
    RunInclusion,
    RunInput,
    RunOutput,
)
from iki_server.tasks import ownership, task
from iki_server.tasks.backend import Retry
from iki_spec import schemas
from iki_spec.bundles import proof, reading
from iki_spec.model import LIST_CODE, Field, stored_in_list_table

logger = structlog.get_logger("iki.bundles")

#: A registry entry's revisions made by its registrars, or the system, through no project
#: (ADR 0115).
_REGISTRARS = frozenset({RevisionKind.CURATED, RevisionKind.SUPERSEDED, RevisionKind.MIGRATED})

UNEXPECTED = (
    "Something went wrong on Iki's side, so nothing was imported. Try again; if it happens "
    "again, your administrator can find what went wrong in Iki's logs."
)
CHANGED = (
    "Something here changed since it was planned, so nothing was imported: read the new "
    "plan, then apply it again."
)


class StalePlan(Refused):
    """The request names an earlier version of this import's plan."""


def apply(by: User, made: BundleImport, reason: str, *, planned_at: dt.datetime) -> BundleImport:
    """Confirms the plan: a task applies it, whole."""
    if not can(by, Action.PROJECT_IMPORT, made.project):
        raise Refused(
            f"Importing into {made.project.name} needs an Org Admin who is also its Admin."
        )
    reason = reason.strip()
    if not reason:
        raise Refused("Say why you're importing it: the import keeps it.", field="reason")
    with transaction.atomic():
        locked = BundleImport.objects.select_for_update().get(pk=made.pk)
        if locked.state not in (ImportState.PLANNED, ImportState.FAILED):
            raise Refused(f"It's {locked.get_state_display().lower()}: there's no plan to apply.")
        if locked.planned_at != planned_at:
            raise StalePlan("The plan changed. Review the current plan before applying it.")
        if not locked.plan.get("applicable"):
            raise Refused("Resolve what keeps it from being applied first, then import it again.")
        if archive_hold(locked):
            raise Refused("The bundle is still being checked or held for review.")
        locked.state = ImportState.APPLYING
        locked.confirmation = audit.record(
            "bundle.import_confirmed",
            actor=by,
            target=locked,
            project=locked.project,
            data={"planned_at": planned_at.isoformat(), "reason": reason},
        )
        locked.applied_by = by
        locked.reason = reason
        locked.error = ""
        locked.save(update_fields=["state", "confirmation", "applied_by", "reason", "error"])
        locked.task_id = uuid.UUID(apply_import.enqueue(str(locked.pk), planned_at.isoformat()).id)
        locked.save(update_fields=["task_id"])
    return locked


@task(long=True, max_attempts=3)
def apply_import(import_id: str, planned_at: str | None = None) -> str:
    made = BundleImport.objects.select_related("project__team", "applied_by", "upload").get(
        pk=import_id
    )
    if made.state != ImportState.APPLYING or (
        planned_at is not None and dt.datetime.fromisoformat(planned_at) != made.planned_at
    ):
        return made.state
    with audit.confirmed(made.confirmation, made.applied_by_id):
        if hold := archive_hold(made):
            return hold
        if ownership.owns(made.task_id):
            apply_together([made])
    return BundleImport.objects.values_list("state", flat=True).get(pk=made.pk)


#: What a move's earlier projects brought, for an import of its next (ADR 0380): given the
#: import, what its reviewed plan's differences from its replan may be explained by.
Settling = Callable[[BundleImport], Settled | None]


class _Changed(Exception):  # noqa: N818 - not an error: what a group's replan found
    """A replan after an earlier import of its group was written found a difference: the
    group's transaction is rolled back."""

    def __init__(self, made: BundleImport, difference: str) -> None:
        super().__init__(difference)
        self.made = made
        self.difference = difference


def apply_together(group: list[BundleImport], *, settling: Settling | None = None) -> str | None:
    """Applies each import of ``group``, which are confirmed (``applying``), in one
    transaction: all of them, in order, or none (ADR 0096, ADR 0380). One import is a group
    of one. Returns None once they're applied, or why not: each import's state says what
    happened to it, failed or planned again.

    Each is planned again against what's here, under its locks, before anything is written:
    if one changed, nothing is, and it's planned again for review. Then each is written, and
    the next planned again after it, since what it brought is here now: differences only
    ``settling`` explains (what earlier imports of the same move brought) don't stop it."""
    with ExitStack() as stack:
        try:
            _fits(group)
            ready = []
            for made in group:
                tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="iki-import-")))
                bundle = _read_archive(made, tmp / "bundle.tar.gz")
                writer = _Writer(made, bundle, tmp)
                ready.append((made, bundle, writer, _prepared(made, writer)))
            numbers: dict[str, int] = {}
            for _, bundle, _, _ in ready:
                for sequence, number in _numbers(bundle).items():
                    numbers[sequence] = max(numbers.get(sequence, 0), number)
            try:
                for sequence, number in sorted(numbers.items()):
                    hrids.settle(sequence, number)
            except hrids.StillDrawingError as error:
                raise _Failed(
                    group[0],
                    "Iki was still numbering records or runs being made here, so nothing was "
                    "imported. Apply it again.",
                ) from error
            return _apply(ready, numbers, settling)
        except _Changed as changed:
            return _replan(group, changed)
        except (ScannerError, Retry):
            return _failed_all(
                group, None, "A file is awaiting its scan. Try applying the import again."
            )
        except _Failed as failure:
            if standby_drain.refusal(failure):
                raise
            return _failed_all(group, failure.made, failure.message)
        except Exception as error:
            if standby_drain.refusal(error):
                raise
            if ownership.retrying():
                raise
            logger.exception("bundle_import_crashed", imports=[str(m.pk) for m in group])
            _failed_all(group, None, UNEXPECTED)
            raise


class _Failed(Exception):  # noqa: N818 - carries why an import of a group failed
    def __init__(self, made: BundleImport, message: str) -> None:
        super().__init__(message)
        self.made = made
        self.message = message


def _fits(group: list[BundleImport]) -> None:
    """A group's archives are all on the task runner's scratch volume while it's applied,
    beside one of their files at a time: together they may come to what one bundle may
    (ADR 0431), as one import's archive does when it's uploaded. Refused before any is
    downloaded."""
    together = sum(made.size for made in group)
    if len(group) == 1 or together <= settings.IKI_BUNDLE_MAX_BYTES:
        return
    largest = max(group, key=lambda made: made.size)
    others = ", ".join(made.project.name for made in group if made.pk != largest.pk)
    raise _Failed(
        largest,
        f"It's applied together with {others}, which refer to each other, and their bundles "
        f"come to {together:,} bytes: more than the {settings.IKI_BUNDLE_MAX_BYTES:,} Iki "
        "imports at once here (IKI_BUNDLE_MAX_BYTES). Ask your administrator to raise the "
        "limit.",
    )


def _prepared(made: BundleImport, writer: _Writer) -> set[uuid.UUID]:
    try:
        return writer.prepare_files()
    except Problem as error:
        raise _Failed(made, error.detail) from error
    except (reading.BundleError, DatabaseError, psycopg.Error) as error:
        logger.warning("bundle_import_failed", import_id=str(made.pk), error=_said(error))
        raise _Failed(made, _said(error)) from error


def _read_archive(made: BundleImport, path: Path) -> reading.Bundle:
    try:
        if archive_hold(made):
            raise _Failed(made, "The bundle is still being checked or held for review.")
        storage.download_file(storage.imported_key(made.upload_id), path)
        bundle = reading.read(
            path, settings.IKI_BUNDLE_TRUSTED_KEYS, limit=settings.IKI_BUNDLE_MAX_BYTES
        )
        check_archive(made, bundle)
        if bundle.trusted_as is None:
            raise reading.BundleError(
                f"This deployment no longer trusts {bundle.label}'s key, so nothing was imported."
            )
        _verify_registered_files(made, bundle)
    except Problem as error:
        raise _Failed(made, error.detail) from error
    except (reading.BundleError, DatabaseError, psycopg.Error) as error:
        logger.warning("bundle_import_failed", import_id=str(made.pk), error=_said(error))
        raise _Failed(made, _said(error)) from error
    return bundle


@transaction.atomic
def _failed_all(group: list[BundleImport], culprit: BundleImport | None, message: str) -> str:
    """Each import of the group failed: the one that did with ``message``, the others because
    it did, since nothing of a group is applied without the rest."""
    if not ownership.owns(group[0].task_id, lock=True):
        return message
    for made in group:
        if culprit is None or made.pk == culprit.pk or len(group) == 1:
            _failed(made, message)
        else:
            _failed(
                made,
                f"Nothing was imported: it's applied together with {culprit.project.name}, whose "
                f"import failed. {message}",
            )
    return message


def _replan(group: list[BundleImport], changed: _Changed) -> str:
    """After a group's transaction was rolled back: each of its imports is planned again,
    saying why, for the admin to review."""
    why = f"{CHANGED} {changed.difference}".strip()
    with transaction.atomic():
        if not ownership.owns(group[0].task_id, lock=True):
            return why
        for made in group:
            mine = made.pk == changed.made.pk
            updated = BundleImport.objects.filter(
                pk=made.pk,
                task_id=made.task_id,
                state=ImportState.APPLYING,
                planned_at=made.planned_at,
                confirmation_id=made.confirmation_id,
            ).update(
                state=ImportState.PLANNING,
                error=why
                if mine
                else f"Nothing was imported: it's applied together with "
                f"{changed.made.project.name}, which changed. {why}",
            )
            if updated:
                from iki_server.bundles.imports import queue_plan

                queue_plan(made)
    return why


def _mapped(made: BundleImport) -> dict[str, Any]:
    mapping = made.people_mapping or {}
    if not mapping.get("entries"):
        return {}
    return {
        "people_mapping": {
            "name": mapping.get("name", ""),
            "by": mapping.get("by"),
            "at": mapping.get("at"),
            "entries": [{"source": e["source"], "target": e["target"]} for e in mapping["entries"]],
            "mapped": [
                {
                    "source_id": str(p.source_id),
                    "email": p.email,
                    "user": str(p.user_id) if p.user_id else None,
                    "claimable_by": p.claimable_by,
                }
                for p in ImportPerson.objects.filter(bundle_import=made, matched_by="mapping")
            ],
        }
    }


def _verify_registered_files(made: BundleImport, bundle: reading.Bundle) -> None:
    """Read each external version once, before taking the project's write locks.

    Check both the source the bundle declares and any external blob the reviewed plan
    will actually use. The locked replan requires confirmation if that choice changes.
    """
    decisions = made.plan.get("members", {}).get("files", {})
    reused = {
        str(blob.pk): blob
        for blob in Blob.objects.filter(
            pk__in={d["blob"] for d in decisions.values() if "blob" in d},
            registered_external=True,
        )
    }
    checked: dict[tuple[str, str], tuple[str, int]] = {}

    def verify(uri: str, version: str, sha: str, size: int, label: str) -> None:
        if version.strip() in ("", "null"):
            raise reading.BundleError(f"{label} requires an immutable object version.")
        source = (uri, version)
        if source not in checked:
            try:
                found = file_services.registration_object(uri, version, made.project)
                if found["size"] != size:
                    raise reading.BundleError(
                        f"{label}: the registered version has a different size."
                    )
                bucket, key = storage.split_uri(uri)
                checked[source] = storage.digest_object(bucket, key, version)
            except (Refused, BotoCoreError, ClientError, storage.StorageError, OSError) as error:
                # A local copy may belong to a different project. Keep its location and
                # the storage provider's response out of the caller's import record.
                raise reading.BundleError(
                    f"{label}: Iki could not read the pinned version at an approved location. "
                    "Check the object's version, availability and registration settings."
                ) from error
        if checked[source] != (sha, size):
            raise reading.BundleError(
                f"{label}: the registered bytes differ from the recorded SHA-256 or size."
            )

    for item in bundle.lines("files.ndjson"):
        if registered := item["registered"]:
            verify(
                registered["uri"], registered["version"], item["sha256"], item["size"], item["name"]
            )
        target = reused.get(decisions.get(item["id"], {}).get("blob", ""))
        if target is not None:
            if (target.sha256, target.size) != (item["sha256"], item["size"]):
                raise reading.BundleError(
                    f"{item['name']}: the local file has a different SHA-256 or size."
                )
            verify(
                target.storage_uri, target.object_version, target.sha256, target.size, item["name"]
            )


def _said(error: Exception) -> str:
    if isinstance(error, reading.BundleError):
        return str(error)
    return "The database refused it, so nothing was imported."


def interrupted(made: BundleImport) -> None:
    _failed(
        made, "Applying the bundle stopped before it finished. Review the plan and apply it again."
    )


def _failed(made: BundleImport, message: str) -> str:
    with transaction.atomic():
        changed = BundleImport.objects.filter(
            pk=made.pk,
            task_id=made.task_id,
            state=ImportState.APPLYING,
            planned_at=made.planned_at,
            confirmation_id=made.confirmation_id,
        ).update(state=ImportState.FAILED, error=message)
        if not changed:
            return BundleImport.objects.get(pk=made.pk).state
        audit.record(
            "bundle.import_failed",
            actor=made.applied_by,
            target=made,
            project=made.project,
            data={"import": str(made.pk), "sha256": made.sha256, "why": message},
        )
    return ImportState.FAILED


def _apply(
    ready: list[tuple[BundleImport, reading.Bundle, _Writer, set[uuid.UUID]]],
    numbers: dict[str, int],
    settling: Settling | None,
) -> str | None:
    try:
        with transaction.atomic(), quietly():
            # Before the replan decides which HRIDs it keeps: another import keeping numbers
            # of the same sequences waits until this one's records are written.
            hrids.keeping(numbers)
            # Each import's replan, under its locks, before anything is written.
            confirmed: dict[uuid.UUID, ReviewedPlan] = {}
            locked: dict[uuid.UUID, BundleImport] = {}
            stale = False
            for made, bundle, _, prepared in ready:
                found = _lock(made, bundle)
                if found is None:
                    transaction.set_rollback(True)
                    return CHANGED
                locked[made.pk] = found
                confirmed[made.pk] = ReviewedPlan.read(found)
                found.plan = _Planner(found, bundle, prepared_blobs=prepared).plan()
                difference = confirmed[made.pk].difference(
                    ReviewedPlan.read(found), settled=settling(found) if settling else None
                )
                if difference or not found.plan["applicable"]:
                    _planned_again(found, made, difference)
                    stale = True
            if stale:
                if not ownership.owns(ready[0][0].task_id, lock=True):
                    transaction.set_rollback(True)
                # Nothing is written: each that changed is planned again, as said.
                return CHANGED
            before = import_statistics.before_write()
            for index, (made, bundle, writer, prepared) in enumerate(ready):
                found = locked[made.pk]
                if index:
                    # What the imports before it wrote is here now.
                    found.plan = _Planner(found, bundle, prepared_blobs=prepared).plan()
                    difference = confirmed[made.pk].difference(
                        ReviewedPlan.read(found), settled=settling(found) if settling else None
                    )
                    if difference or not found.plan["applicable"]:
                        raise _Changed(found, difference or "It can't be applied as planned.")
                if settling is not None:
                    from iki_server.bundles.moves import preserve_regulation

                    try:
                        preserve_regulation(found)
                    except Refused as error:
                        raise _Failed(found, str(error)) from error
                writer.made = found
                _written(found, writer.write())
            # Preparation can take a long time. Check current decisions for the whole
            # group again while every project write can still roll back.
            owners = {
                b.pk: made for made, _, writer, _ in ready for b in writer.file_blobs.values()
            }
            for pk, status in statuses_for_blobs(owners).items():
                try:
                    status.require_usable()
                except Problem as error:
                    raise _Failed(owners[pk], error.detail) from error
            if not ownership.owns(ready[0][0].task_id, lock=True):
                transaction.set_rollback(True)
                return CHANGED
            import_statistics.after_commit(list(locked.values()), before)
    except (reading.BundleError, DatabaseError, psycopg.Error) as error:
        culprit = _culprit(ready)
        logger.warning("bundle_import_failed", import_id=str(culprit.pk), error=_said(error))
        raise _Failed(culprit, _said(error)) from error
    except Problem as error:
        raise _Failed(_culprit(ready), error.detail) from error
    return None


def _culprit(
    ready: list[tuple[BundleImport, reading.Bundle, _Writer, set[uuid.UUID]]],
) -> BundleImport:
    """The import of a group that was being written when it failed: the last that started."""
    started = [made for made, _, writer, _ in ready if writer.writing]
    return started[-1] if started else ready[0][0]


def _lock(made: BundleImport, bundle: reading.Bundle) -> BundleImport | None:
    """The import, locked with its project, and its types' identity locks: None if it's no
    longer the one confirmed."""
    # Project registry changes take the project row lock. Use its current registry through
    # the entire replan and write, even if it moved during the download.
    found = (
        BundleImport.objects.select_related("project__team", "applied_by")
        .select_for_update(of=("self", "project"))
        .get(pk=made.pk)
    )
    if (
        found.state != ImportState.APPLYING
        or found.task_id != made.task_id
        or not ownership.owns(found.task_id)
        or found.planned_at != made.planned_at
        or found.confirmation_id != made.confirmation_id
    ):
        return None
    for type_name in sorted({t for p in bundle.manifest["plugins"] for t in p["types"]}):
        entity_type = registry.types().get(type_name)
        if entity_type is not None and not entity_type.abstract:
            identity_lock(entity_type, registry_of(found.project), shared=False)
    return found


def _planned_again(found: BundleImport, made: BundleImport, difference: str) -> None:
    found.state = ImportState.PLANNED
    now = timezone.now()
    if found.planned_at is not None:
        now = max(now, found.planned_at + dt.timedelta(microseconds=1))
    found.planned_at = now
    found.error = f"{CHANGED} {difference}".strip()
    found.save()
    audit.record(
        "bundle.import_planned",
        actor=found.applied_by,
        target=found,
        project=found.project,
        data={
            "import": str(found.pk),
            "bundle": str(found.bundle_id),
            "sha256": found.sha256,
            "why": found.error,
            "reviewed_at": made.planned_at.isoformat() if made.planned_at else None,
            "planned_at": now.isoformat(),
            **found.plan["counts"],
        },
    )


def _written(locked: BundleImport, written: dict[str, Any]) -> None:
    locked.state = ImportState.APPLIED
    locked.applied_at = timezone.now()
    locked.save()
    data = {
        "import": str(locked.pk),
        "bundle": str(locked.bundle_id),
        "sha256": locked.sha256,
        "source": locked.trusted_as,
        "source_deployment": locked.source_deployment,
    }
    audit.record(
        "bundle.imported",
        actor=locked.applied_by,
        target=locked,
        project=locked.project,
        data={
            **data,
            "reason": locked.reason,
            **written,
            "planned_at": locked.planned_at.isoformat() if locked.planned_at else None,
            # Who the reviewed mapping said the bundle's people are here (ADR 0382).
            **_mapped(locked),
        },
    )
    from iki_server.webhooks import events
    from iki_server.webhooks.services import emit

    emit(
        "bundle.imported",
        {
            **data,
            **{key: value for key, value in written.items() if isinstance(value, int)},
            "waiting": written["waiting"],
            "members": {
                key: value
                for key, value in written.items()
                if key != "waiting" and isinstance(value, dict)
            },
            "project": events.project_data(locked.project),
            "actor": events.actor_data(locked.applied_by),
            "agent": audit.agent_data(audit.current_agent()),
        },
        project=locked.project,
    )


@dataclass
class _Writer:
    made: BundleImport
    bundle: reading.Bundle
    tmp: Path
    file_blobs: dict[str, Blob] = field(default_factory=dict)
    people: dict[str, User] = field(default_factory=dict)
    agents: dict[str, Agent] = field(default_factory=dict)
    counts: Counter[str] = field(default_factory=Counter)
    #: Each registry entry's ID here, by its ID in the bundle, where they differ.
    renamed: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    #: Whether it has started writing: what failed, of a group's imports.
    writing: bool = False
    #: The rows its members leave waiting for another project (ADR 0378).
    waits: list[members.Wait] = field(default_factory=list)

    notebook_ids: set[uuid.UUID] = field(default_factory=set)
    checkpoints: dict[uuid.UUID, int] = field(default_factory=dict)

    def write(self) -> dict[str, Any]:
        self.writing = True
        self._people()
        self._agents()
        before = self._members(first=True)
        self._files()
        planned = {
            str(r.entity_id): r
            for r in ImportEntity.objects.filter(
                bundle_import=self.made, action__in=[EntityPlan.NEW, EntityPlan.UPDATE]
            )
        }
        # What the records it updates referred to, for the standing guards of the records
        # they refer to (ADR 0320).
        was = standing.before(r.entity_id for r in planned.values() if r.action != EntityPlan.NEW)
        self._entries(planned)
        for line in self.bundle.records("entities.ndjson"):
            row = planned.get(line["id"])
            if row is None:
                continue
            if row.action == EntityPlan.NEW:
                self._create(line, row)
            else:
                self._append(line, row)
        self._signatures(planned)
        for run in self.bundle.lines("runs.ndjson"):
            self._run(run)
        brought = {**before, **self._members(first=False)}
        # A later bundle can change a step or add a signed return without another edit.
        # Include those revisions alongside edits and captures, once per notebook.
        self.notebook_ids.update(
            r.entity_id for r in planned.values() if notebooks.is_entry(r.type)
        )
        for batch in batched(sorted(self.notebook_ids), notebook_search.BATCH):
            rebuilt = notebook_search.rebuild_many(batch, force=True)
            notebooks.require_checkpoints(
                {pk: self.checkpoints[pk] for pk in batch if pk in self.checkpoints},
                rebuilt.published,
            )
        # The rows its members left waiting for another project are kept, and every waiting
        # row whose ends are here now, an earlier import's or its own, is written (ADR 0378).
        waiting.keep(self.made, self.waits, self.people, self.agents)
        joined = waiting.complete(self.made)
        self._rename_in_apps()
        # Their computed values by this deployment's expressions (ADR 0297), after their
        # history from there, before they're checked against its rules.
        computing.rework_brought(
            [r.entity_id for r in planned.values()],
            f"imported from {self.made.source_label}, whose plugins may work it out otherwise.",
        )
        checked = breaches.check_brought(
            [r.entity_id for r in planned.values()],
            user=self.made.applied_by,
            reason=f"Imported from {self.made.source_label}, as it was there: {self.made.reason}",
        )
        # The standing guards of the records they refer to, and their own (ADR 0320).
        standing.changed([r.entity_id for r in planned.values()], was)
        self.counts["breaking"] = sum(checked.broken.values())
        self.counts["held"] = sum(checked.held.values())
        return {
            "created": self.counts["created"],
            "registered": self.counts["registered"],
            "updated": self.counts["updated"],
            "revisions": self.counts["revisions"],
            "entry_revisions": self.counts["entry_revisions"],
            "files": self.counts["files"],
            "placeholders": self.counts["placeholders"],
            "runs": self.counts["runs"],
            "apps_renamed": self.counts["apps_renamed"],
            "signatures": self.counts["signatures"],
            "breaking": self.counts["breaking"],
            "held": self.counts["held"],
            **brought,
            "waiting": joined,
        }

    # Optional members (ADR 0378) ----------------------------------------------------------

    def _members(self, *, first: bool) -> dict[str, dict[str, int]]:
        """Each optional member's rows, after the entities and runs they belong to, before
        what is worked out again from them; or, ``first``, those the entities' own rows
        need, before them: what each wrote, by member."""
        plan = self.made.plan
        written = {}
        for m in members.registered():
            if m.first != first:
                continue
            context = members.Applying(
                made=self.made,
                bundle=self.bundle,
                member=m,
                section=plan.get("sections", {}).get(m.name, {}),
                decisions=plan.get("members", {}).get(m.name, {}),
                user=self._user,
                agent=self._agent,
                renamed=self.renamed,
                notebooks=self.notebook_ids,
                checkpoints=self.checkpoints,
                planned=plan.get("members", {}),
            )
            written[m.name] = m.apply(context)
            self.waits.extend(context.waits)
        return written

    # Who --------------------------------------------------------------------------------

    def _people(self) -> None:
        source = self.made.source_label
        for person in ImportPerson.objects.filter(bundle_import=self.made).select_related("user"):
            user = person.user
            if user is None:
                user = _placeholder(person, source, self.made.source_deployment)
                person.user = user
                person.save(update_fields=["user"])
                self.counts["placeholders"] += 1
            elif user.is_placeholder and person.claimable_by != str(
                user.imported_identity.get("claimable_by") or ""
            ):
                _claimable(user, person, self.made)
            self.people[str(person.source_id)] = user

    def _agents(self) -> None:
        for line in self.bundle.lines("agents.ndjson"):
            info = audit.AgentInfo(
                client_id=line["client_id"],
                client_name=line["client_name"],
                grant=uuid.UUID(line["grant"]) if line["grant"] else None,
                session=line["session"],
                software=line["software"],
                model=line["model"],
            )
            key = info.key()
            if key != line["key"]:
                raise reading.BundleError("An agent's key does not match its identity.")
            identity = asdict(info)
            agent, _ = Agent.objects.get_or_create(
                key=key, defaults={**identity, "first_seen_at": line["first_seen_at"]}
            )
            if any(getattr(agent, field) != value for field, value in identity.items()):
                raise reading.BundleError("An agent's identity conflicts with the local record.")
            if self.agents.setdefault(line["id"], agent) != agent:
                raise reading.BundleError("The bundle gives one agent ID two identities.")

    def _user(self, source_id: str | None) -> User | None:
        return self.people.get(source_id) if source_id else None

    def _agent(self, source_id: str | None) -> Agent | None:
        return self.agents.get(source_id) if source_id else None

    # Files ------------------------------------------------------------------------------

    def prepare_files(self) -> set[uuid.UUID]:
        """Verify and scan reviewed sources before locking the project and writing its records.

        Keep quarantine evidence even if the import cannot proceed. During the final
        replan, blobs created here are part of the import's own work.
        """
        decisions = self.made.plan.get("members", {}).get("files", {})
        if not decisions:
            return set()  # empty or legacy plan; the replan checks it before applying
        lines = list(self.bundle.lines("files.ndjson"))
        self._store([f for f in lines if decisions[f["id"]]["storage"] == "store"])
        existing = Blob.objects.in_bulk(
            {uuid.UUID(d["blob"]) for d in decisions.values() if "blob" in d}
        )
        created: set[uuid.UUID] = set()
        checked: set[uuid.UUID] = set()
        for f in lines:
            decision = decisions[f["id"]]
            if "blob" in decision:
                blob = existing[uuid.UUID(decision["blob"])]
            elif decision["storage"] == "share_blob":
                blob = self.file_blobs[decision["source_file"]]
            else:
                blob, added = self._prepare_blob(f)
                if added:
                    created.add(blob.pk)
            if (blob.sha256, blob.size) != (f["sha256"], f["size"]):
                raise reading.BundleError("A file's recorded SHA-256 or size differs here.")
            if blob.pk not in checked:
                file_services.scan_source(blob).require_usable()
                checked.add(blob.pk)
            self.file_blobs[f["id"]] = blob
        return created

    def _files(self) -> None:
        decisions = self.made.plan.get("members", {}).get("files", {})
        try:
            drafts.check_available(
                uuid.UUID(pk) for pk, item in decisions.items() if item["action"] != "new"
            )
        except drafts.PrunedDraftError as error:
            raise reading.BundleError(str(error)) from error
        for f in self.bundle.lines("files.ndjson"):
            if decisions[f["id"]]["action"] != "new":
                continue
            blob_id = self.file_blobs[f["id"]].pk
            # When its data was acquired, and how that was known, as the deployment it came
            # from had it (ADR 0177).
            when = f.get("acquired") or {}
            # What it states (ADR 0224), checked as a reader's would be: a bundle is
            # another deployment's word, and its file's bytes aren't read again here.
            try:
                facts = stated.clean_stored(f.get("facts"))
                groups = stated.clean_read_groups(f.get("read_groups"))
            except ValueError as error:
                raise reading.BundleError(f"A file's stated facts aren't valid: {error}") from None
            File.objects.create(
                id=f["id"],
                blob_id=blob_id,
                name=f["name"],
                media_type=f["media_type"],
                project=self.made.project,
                created_by=self._user(f["created_by"]),
                agent=self._agent(f["agent"]),
                created_at=f["created_at"],
                acquired_on=when.get("on"),
                acquired_at=when.get("at", ""),
                acquired_from=when.get("source", ""),
                facts=facts,
                read_groups=groups,
                stated_text=stated.search_text(facts, groups),
            )
            self.counts["files"] += 1

    def _store(self, files: list[dict[str, Any]]) -> None:
        """Store the reviewed new blobs in one archive pass, checking each SHA-256."""
        sizes = {f["sha256"]: f["size"] for f in files}
        for member in self.bundle.contents():
            path = member["path"]
            if (
                path.startswith("blobs/")
                and sizes.get(path.rsplit("/", 1)[1], member["size"]) != member["size"]
            ):
                raise reading.BundleError("A carried file differs from its declared size.")
        wanted = {sha for sha in sizes if not storage.exists(storage.blob_key(sha))}
        for sha256, chunks in self.bundle.blobs(wanted):
            local = self.tmp / sha256
            try:
                with local.open("wb") as out:
                    for chunk in chunks:
                        out.write(chunk)
                storage.upload_file(local, storage.blob_key(sha256), "application/octet-stream")
            finally:
                local.unlink(missing_ok=True)

    @staticmethod
    def _prepare_blob(f: dict[str, Any]) -> tuple[Blob, bool]:
        registered = f["registered"]
        if registered:
            uri, version = registered["uri"], registered["version"]
            return Blob.objects.get_or_create(
                storage_uri=uri,
                object_version=version,
                registered_external=True,
                defaults={"sha256": f["sha256"], "size": f["size"]},
            )
        key = storage.blob_key(f["sha256"])
        return Blob.objects.get_or_create(
            sha256=f["sha256"],
            registered_external=False,
            defaults={"size": f["size"], "storage_uri": storage.uri(key)},
        )

    # Registry entries -------------------------------------------------------------------

    def _entries(self, planned: dict[str, ImportEntity]) -> None:
        """Registers the entries the plan registers, before the records of them; gives those
        registered already the values they lack, as registering them again would."""
        lines = {e["id"]: e for e in self.bundle.records("entries.ndjson")}
        rows = [
            (r, lines[line_entry])
            for line in self.bundle.lines("entities.ndjson")
            if (r := planned.get(line["id"])) is not None
            and r.entry_id is not None
            and (line_entry := line.get("entry")) in lines
        ]
        for row, line in rows:
            if uuid.UUID(line["id"]) != row.entry_id:
                self.renamed[uuid.UUID(line["id"])] = row.entry_id  # type: ignore[assignment]
        self._options(lines.values())
        by = self.made.applied_by
        assert by is not None  # noqa: S101 - it's being applied
        project = self.made.project
        reason = f"Imported from {self.made.source_label}: {self.made.reason}"
        for row, line in rows:
            form = shape(line["type"])
            values = self._remap(form, _typed(form, line["values"]))
            if row.registers and line.get("revisions"):
                self._register(form, line, row, values)
            elif row.registers:
                entry, _ = entity_services._new_entry(
                    by, form, project, values, reason, False, pk=row.entry_id, hrid=row.hrid_here
                )
                if not row.hrid_here:
                    row.hrid_here = entry.hrid
                    row.save(update_fields=["hrid_here"])
                self.counts["registered"] += 1
            elif row.action == EntityPlan.NEW:
                entry = Entity.objects.get(pk=row.entry_id or uuid.UUID(int=0))
                fields = form.entry_fields()
                entity_services.fill_entry(
                    by,
                    form,
                    entry,
                    {n: v for n, v in values.items() if n in fields and not fields[n].removed},
                    project=project,
                    reason=reason,
                )

    def _register(
        self, form: Shape, line: dict[str, Any], row: ImportEntity, values: dict[str, Any]
    ) -> None:
        """Registers a bundle's entry with its history (ADR 0378), as :meth:`_create` makes an
        entity: its values as they are now, with every revision by its author, at its time,
        and each of its tables' history. As registering it would, it's refused when a
        registry fact it holds is another entry's here, and it gets its identity hash; the
        database's triggers keep its unique values. Like every record an import makes, it
        fires no trigger (``quietly``), ``entity.registered`` among them."""
        project = self.made.project
        registry_id = registry_of(project)
        fields = form.entry_fields()
        clashes = unique.taken(
            registry_id, form, {n: v for n, v in values.items() if n in fields}, holder=project
        )
        if clashes:
            # Planned as a conflict, unless another entry took the fact since.
            name, (said, *_) = next(iter(clashes.items()))
            raise reading.BundleError(
                f"{line['hrid']} can't be registered here ({name}: {said}) Plan the import again."
            )
        revisions = sorted(line["revisions"], key=lambda r: int(r["number"]))
        instance = entity_services._entry_instance(form, values)
        # Its root table's ID: each table below takes it from there.
        instance.id = row.entry_id  # type: ignore[attr-defined]
        instance.hrid = row.hrid_here  # type: ignore[attr-defined]
        instance.registry_id = registry_id  # type: ignore[attr-defined]
        instance.created_by = self._user(line["created_by"])  # type: ignore[attr-defined]
        instance.created_at = line["created_at"]  # type: ignore[attr-defined]
        instance.revision = len(revisions)  # type: ignore[attr-defined]
        instance.updated_at = revisions[-1]["created_at"]  # type: ignore[attr-defined]
        instance.identity_hash = identity.hash_for(  # type: ignore[attr-defined]
            instance, form.entity_type, entity_services._lists(form, values)
        )
        instance.save()
        self._extensions_and_lists(form, instance.pk, values, fresh=True, entry=True)
        self._history(form, instance.pk, line, revisions, after=0, entry=True)
        if not row.hrid_here:
            row.hrid_here = instance.hrid  # type: ignore[attr-defined]
            row.save(update_fields=["hrid_here"])
        self.counts["registered"] += 1

    def _options(self, lines: Iterable[dict[str, Any]]) -> None:
        """The lab lists' options (ADR 0270) the bundle's records name, by the option of the
        same code here: the plan made a record naming one this registry hasn't got a
        conflict, so the rest are here."""
        registry_id = self.made.project.registry_id
        for line in lines:
            if not registry.is_lab_list(line["type"]):
                continue
            found = lists.find(registry_id, line["type"], str(line["values"].get(LIST_CODE)))
            if found is not None and found.entry.pk != uuid.UUID(line["id"]):
                self.renamed[uuid.UUID(line["id"])] = found.entry.pk

    def _remap(
        self, form: Shape, values: dict[str, Any], ids: _Ids | None = None
    ) -> dict[str, Any]:
        """Values whose references name a bundle's registry entry by its ID there, naming
        it by its ID here; and the people they name, as they are here (ADR 0122): the same
        person by their email address, or their placeholder. ``ids``, if given, is told
        each ID named anew, by field and row cell."""
        fields = {n: f for p in form.parts for n, f in p.fields.items()}
        out = dict(values)
        for name, value in values.items():
            f = fields.get(name)
            if f is None or value is None:
                continue
            if f.is_rows and f.items is not None:
                out[name] = [self._row(f.items, r, name, ids) for r in value]
                if name == notebooks.BODY:
                    out[name] = self._document(name, out[name], ids)
            elif f.type == "person":
                out[name] = _noted(ids, name, None, value, self._person(value))
            elif f.type == "list" and f.items is not None and f.items.type == "person":
                found = [_noted(ids, name, None, v, self._person(v)) for v in value]
                out[name] = [p for p in found if p is not None]
            elif not self.renamed:
                continue
            elif f.type == "ref":
                out[name] = _noted(ids, name, None, value, self._renamed(value))
            elif f.type == "list" and f.items is not None and f.items.type == "ref":
                out[name] = [_noted(ids, name, None, v, self._renamed(v)) for v in value]
        return out

    def _row(
        self, row: Field, values: dict[str, Any], field: str = "", ids: _Ids | None = None
    ) -> dict[str, Any]:
        """A list's row (ADR 0137), its people and references as :meth:`_remap` has them."""
        out = dict(values)
        for name, cell in row.fields.items():
            if values.get(name) is None:
                continue
            if cell.type == "person":
                out[name] = _noted(ids, field, name, values[name], self._person(values[name]))
            elif cell.type == "ref" and self.renamed:
                out[name] = _noted(ids, field, name, values[name], self._renamed(values[name]))
        return out

    def _document(self, name: str, body: Any, ids: _Ids | None = None) -> Any:  # noqa: ANN401 - JSON
        """A notebook document naming the registry entries it names by their IDs here
        (ADR 0378), as :meth:`_remap` names them in references: its mentions, record blocks,
        working tables and pins are text, not ``ref`` values."""
        if not self.renamed or not notebook_references.is_document(body):
            return body
        anew = {
            str(old): str(new)
            for old in notebook_references.named(body)
            if (new := self.renamed.get(old)) is not None
        }
        if not anew:
            return body
        if ids is not None:
            ids.documents.setdefault(name, {}).update(anew)
        return proof.renamed_in_document(body, anew)

    def _person(self, value: Any) -> Any:  # noqa: ANN401 - a UUID, or its text
        """Someone a value names, as they are here: by their ID, as the value had it."""
        found = self._user(str(value))
        if found is None:
            return None
        return found.pk if isinstance(value, uuid.UUID) else str(found.pk)

    def _renamed(self, value: Any) -> Any:  # noqa: ANN401 - a UUID, or its text
        if value is None:
            return None
        found = self.renamed.get(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)))
        if found is None:
            return value
        return found if isinstance(value, uuid.UUID) else str(found)

    # Entities ---------------------------------------------------------------------------

    def _create(self, line: dict[str, Any], row: ImportEntity) -> None:
        form = shape(line["type"])
        values = self._remap(form, _typed(form, _current(line)))
        revisions = sorted(line["revisions"], key=lambda r: int(r["number"]))
        instance = form.model(
            owner_project=self.made.project, created_by=self._user(line["created_by"])
        )
        # Its root table's ID: each table below takes it from there.
        instance.id = uuid.UUID(line["id"])
        if row.entry_id is not None:
            # A record has its entry's HRID: the entry's here.
            entry = Entity.objects.only("hrid").get(pk=row.entry_id)
            instance.entry_id = entry.pk
            row.hrid_here = entry.hrid
            row.save(update_fields=["hrid_here"])
        instance.hrid = row.hrid_here
        instance.created_at = line["created_at"]
        instance.archived_at = line["archived_at"]
        instance.revision = len(revisions)
        instance.updated_at = revisions[-1]["created_at"]
        self._set_values(form, instance, values)
        instance.save()
        # A record of an entry has its entry's HRID, kept as that was.
        if row.entry_id is None and not row.hrid_here:
            row.hrid_here = instance.hrid
            row.save(update_fields=["hrid_here"])
        self._extensions_and_lists(form, instance.pk, values, fresh=True)
        self._history(form, instance.pk, line, revisions, after=0)
        self._lock(instance.pk, line, values)
        ProjectLink.objects.create(
            entity_id=instance.pk, project=self.made.project, linked_by=self.made.applied_by
        )
        self.counts["created"] += 1

    def _append(self, line: dict[str, Any], row: ImportEntity) -> None:
        form = shape(line["type"])
        values = self._remap(form, _typed(form, _current(line)))
        revisions = sorted(line["revisions"], key=lambda r: int(r["number"]))
        instance = form.model._default_manager.select_for_update(no_key=True).get(pk=line["id"])
        had = instance.revision
        if instance.released_review_revision is not None:
            raise reading.BundleError(f"{instance.hrid} has been released and cannot be changed.")
        # The source's revisions come with its state changes (ADR 0125): its state fields
        # are values like any, and whether they lock it is set again once they're written.
        if instance.locked_by:
            states.transition_lock(instance.pk, instance.locked_by, [])
        self._set_values(form, instance, values)
        instance.save()
        self._extensions_and_lists(form, instance.pk, values, fresh=False)
        self._history(form, instance.pk, line, revisions, after=had)
        Entity.objects.filter(pk=instance.pk).update(
            revision=len(revisions),
            updated_at=revisions[-1]["created_at"],
            archived_at=line["archived_at"],
        )
        self._lock(instance.pk, line, values)
        self.counts["updated"] += 1

    @staticmethod
    def _lock(entity_id: uuid.UUID, line: dict[str, Any], values: dict[str, Any]) -> None:
        """Whether the record's state fields, as the bundle has them, lock it (ADR 0125)."""
        # A reviewed record locks as its pinned procedure says (ADR 0301).
        fields = states.state_fields_of(Entity.objects.get(pk=entity_id))
        found = states.locking(fields, values)
        if found or line.get("has_been_locked"):
            states.transition_lock(entity_id, [], found, remember=True)

    @staticmethod
    def _set_values(form: Shape, instance: Any, values: dict[str, Any]) -> None:  # noqa: ANN401
        for part in form.parts:
            if part.extension or part.entry:
                continue
            for name, f in part.fields.items():
                if name in values and not stored_in_list_table(f) and not f.removed:
                    set_value(instance, f, values[name])

    @staticmethod
    def _extensions_and_lists(
        form: Shape,
        entity_id: uuid.UUID,
        values: dict[str, Any],
        *,
        fresh: bool,
        entry: bool = False,
    ) -> None:
        """The extensions' rows and the lists of a record's tables, or with ``entry``, of a
        registry entry's."""
        for part in form.parts:
            if part.entry != entry:
                continue  # The other's: a record's entry is registered, or filled, with it.
            if part.extension and any(values.get(n) is not None for n in part.fields):
                ext = part.model._default_manager.filter(entity_id=entity_id).first()
                ext = ext or part.model(entity_id=entity_id)
                for name, f in part.fields.items():
                    if name in values and not stored_in_list_table(f) and not f.removed:
                        set_value(ext, f, values[name])
                ext.save()
            for name, f in part.fields.items():
                if not stored_in_list_table(f) or f.removed:
                    continue
                if not fresh:
                    clear_rows(part, f, [entity_id])
                if values.get(name):
                    write_list(part, f, entity_id, values[name])

    def _history(
        self,
        form: Shape,
        entity_id: uuid.UUID,
        line: dict[str, Any],
        revisions: list[dict[str, Any]],
        *,
        after: int,
        entry: bool = False,
    ) -> None:
        """Its revisions after ``after``, and each table's history then. A registry entry's
        (``entry``) made through the bundle's project were made through this one; a
        registrar's through none (ADR 0115). An entry registered with another ID than its
        own, which is something else's here, takes new revision IDs too, as its own are
        likely that thing's revisions'."""
        renamed = entry and str(entity_id) != line["id"]
        moved = self._moved_from(revisions)
        Revision.objects.bulk_create(
            Revision(
                id=uuid.uuid5(self.made.pk, f"revision:{r['id']}") if renamed else r["id"],
                entity_id=entity_id,
                bundle_import=self.made,
                number=r["number"],
                kind=r["kind"],
                # Named as the type names them now (ADR 0148): its schema is the source's, so
                # what the source has renamed since it was written is renamed here too.
                changed_fields=[(r.get("renamed") or {}).get(n, n) for n in r["changed_fields"]],
                user=self._user(r["user"]),
                user_name=r.get("user_name", ""),
                user_email=r.get("user_email", ""),
                project_name=r.get("project_name", ""),
                via=r["via"],
                client=r["client"],
                agent=self._agent(r["agent"]),
                reason=r["reason"],
                date_rules=r.get("date_rules", []),
                created_at=r["created_at"],
                signatures=r.get("signatures") or [],
                project=self.made.project if entry and r["kind"] not in _REGISTRARS else None,
                submitted=self._remap(form, r["submitted"]) if r.get("submitted") else None,
                moved_from_id=moved.get(r.get("moved_from")),
                **(
                    {
                        "state_field": (r.get("renamed") or {}).get(
                            r["state"]["field"], r["state"]["field"]
                        ),
                        "state_from": r["state"]["from"],
                        "state_to": r["state"]["to"],
                    }
                    if r.get("state")
                    else {}
                ),
            )
            for r in revisions
            if int(r["number"]) > after
        )
        self.counts["entry_revisions" if entry else "revisions"] += sum(
            1 for r in revisions if int(r["number"]) > after
        )
        parts = {p.name: p for p in form.parts}
        fields = form.fields()
        for h in line["history"]:
            number = int(h["revision"])
            if number <= after:
                continue
            part = parts[h["table"]]
            kept = self._remap(form, h["values"])
            part.history._default_manager.create(entity_id=entity_id, revision=number, **kept)
            use_files(
                fields,
                entity_id,
                {k: v for k, v in kept.items() if k in fields},
                number,
            )

    def _moved_from(self, revisions: list[dict[str, Any]]) -> dict[str | None, uuid.UUID]:
        """The entries the revisions say their record held before it moved (ADR 0115), by
        their ID in the bundle, as they are here: those registered here, by the ID the
        import gave them. A record moved from one that isn't here keeps its move's
        revision, and its entry's values at the time are those its history holds."""
        named = {uuid.UUID(m) for r in revisions if (m := r.get("moved_from"))}
        if not named:
            return {}
        here = {self.renamed.get(m, m): m for m in named}
        return {
            str(here[pk]): pk
            for pk in Entity.objects.filter(pk__in=here).values_list("pk", flat=True)
        }

    # Signatures -------------------------------------------------------------------------

    def _signatures(self, planned: dict[str, Any]) -> None:
        """The bundle's electronic signatures on the records it brings (ADR 0126), as they
        were signed, by the keys its source trusts: each checked before it's kept, so an
        import never brings one that doesn't verify."""
        from iki_server.signatures import services as signature_services
        from iki_server.signatures import signing_keys
        from iki_server.signatures.models import ForeignSigningKey, Signature, Withdrawal

        # What migrations here do to its record's history from now on, it's read through,
        # signed by this deployment's own key (ADR 0148): made now, if it has none yet.
        seen = signature_services.history_seen()
        if any(line["record"] in planned for line in self.bundle.lines("signatures.ndjson")):
            signing_keys.current()
        listed = signing_keys.listed(
            self.bundle.manifest.get("signing_keys", []),
            source=self.bundle.source,
            source_id=self.bundle.deployment_id,
        )
        if listed.problems:
            raise reading.BundleError(listed.problems[0])
        trusted = listed.trusted
        entities = {line["id"]: line["type"] for line in self.bundle.lines("entities.ndjson")}
        reviews: dict[str, tuple[str, int, str, str]] = {}
        for line in self.bundle.lines("signatures.ndjson"):
            if line["record"] not in planned:
                continue
            document = proof_document(line["document"])
            key, deployment = line["key"], line["deployment"]
            if (document.get("key"), document.get("deployment")) != (
                key,
                deployment,
            ) or trusted.get(key) != deployment:
                raise reading.BundleError(
                    "A signature's signing key or deployment conflicts with its signed identity."
                )
            if "reviewed" in document:
                reviews[line["id"]] = (
                    line["record"],
                    line["revision"] + 1,
                    line["field"],
                    line["state"],
                )
            if Signature.objects.filter(pk=line["id"]).exists():
                continue
            raw = proof.unb64(line["signature"])
            checks = [
                *proof.check_document(line["document"], raw, trusted),
                proof.check_content(document, line["content"]),
            ]
            if failed := [c for c in checks if not c.ok]:
                raise reading.BundleError(
                    f"Signature {line['id']} in it doesn't verify: {failed[0].detail}"
                )
            try:
                before = proof.vouched(line.get("since"), line, trusted)
                if since := line.get("since"):
                    authority = proof_document(since["document"])
                    since_label = trusted[since["key"]]
                    if since_label != authority.get("deployment") or not signing_keys.trust(
                        since["key"],
                        since_label,
                        self.made,
                        deployment_id=listed.ids.get(since["key"], ""),
                    ):
                        raise reading.BundleError(
                            "The history attestation's deployment conflicts with its signing key."
                        )
                content = proof.migrated(proof_document(line["content"]), before)
            except proof.Unexplained as unexplained:
                raise reading.BundleError(
                    f"Signature {line['id']} in it doesn't verify: {unexplained}"
                ) from None
            signer = self._user(line["signer"])
            if signer is None:
                raise reading.BundleError(f"Signature {line['id']} names nobody in it.")
            if not signing_keys.trust(
                key, deployment, self.made, deployment_id=listed.ids.get(key, "")
            ):
                raise reading.BundleError(
                    "The signing key already belongs to a different deployment."
                )
            # How this import names, here, the people and registry entries it names: what
            # its record's history here is read through, after what was done where it came
            # from (ADR 0096, ADR 0148).
            ids = _Ids(here=signature_services.deployment())
            self._remap(shape(entities[line["record"]]), content.get("values") or {}, ids)
            made = Signature.objects.create(
                id=line["id"],
                entity_id=line["record"],
                revision=line["revision"],
                entry_revision=line["entry_revision"],
                field=line["field"],
                state=line["state"],
                index=line["index"],
                meaning=line["meaning"],
                signer=signer,
                signer_ref=str((document.get("signer") or {}).get("id", line["signer"])),
                signed_at=line["signed_at"],
                document=line["document"],
                signature=raw,
                key=line["key"],
                content=line["content"],
                deployment=line["deployment"],
                bundle_import=self.made,
                history_seen=seen,
                read_through=signature_services.read_through(line, [*before, *ids.changes()]),
            )
            if line["withdrawn"] is not None:
                w = line["withdrawn"]
                Withdrawal.objects.create(
                    signature=made,
                    by=self._user(w["by"]) or signer,
                    reason=w["reason"],
                    withdrawn_at=w["at"],
                )
            self.counts["signatures"] += 1
        # Each key this import trusts now, for its own deployment or one it vouches for.
        for bound in ForeignSigningKey.objects.filter(bundle_import=self.made).order_by("public"):
            audit.record(
                "bundle.signing_key_trusted",
                actor=self.made.applied_by,
                target=self.made,
                project=self.made.project,
                data={
                    "import": str(self.made.pk),
                    "key": bound.public,
                    "deployment": bound.deployment,
                    "deployment_id": bound.deployment_id,
                    "source": self.made.trusted_as,
                    "for_source": (
                        bound.deployment_id == self.bundle.deployment_id
                        if bound.deployment_id and self.bundle.deployment_id
                        else bound.deployment == self.bundle.source
                    ),
                },
            )
        self._released_reviews(planned, reviews, trusted)

    def _released_reviews(
        self,
        planned: dict[str, Any],
        reviews: dict[str, tuple[str, int, str, str]],
        trusted: dict[str, str],
    ) -> None:
        """A carried QA release retains its reviewed revision here without sharing the
        imported record. Verify the evidence against the bundle's history before commit."""
        from iki_server.signatures import services as signature_services
        from iki_server.signatures.models import Signature
        from iki_spec.bundles import offline

        if reviews:
            with closing(offline.verify(self.bundle, trusted)) as checked:
                for verified in checked:
                    if verified.id in reviews and not verified.valid:
                        why = next(c.detail for c in verified.checks if not c.ok)
                        raise reading.BundleError(f"Signature {verified.id} doesn't verify: {why}")
            # A prefix of the record's history may already have been here. Verify the
            # complete chain as imported, with this deployment's field and ID mappings.
            for signed in Signature.objects.filter(pk__in=reviews):
                for check in signature_services.verify(signed):
                    if not check.ok:
                        raise reading.BundleError(
                            f"Signature {signed.pk} doesn't verify: {check.detail}"
                        )
        for row in planned.values():
            spec = requests.result_spec(row.type)
            if spec is None:
                continue
            # A reviewed record's states are its pinned flow's (ADR 0301).
            field = states.state_fields_of(Entity.objects.get(pk=row.entity_id))[
                spec.released_field
            ]
            targets = [s for s in spec.released_states if spec.requires_review(field, s)]
            if not targets:
                continue
            delivered = (
                Revision.objects.filter(
                    entity_id=row.entity_id, state_field=field.name, state_to__in=targets
                )
                .order_by("number")
                .first()
            )
            if delivered is None:
                continue
            expected = (str(row.entity_id), delivered.number, field.name, delivered.state_to)
            if not delivered.signatures or any(
                reviews.get(str(s)) != expected for s in delivered.signatures
            ):
                raise reading.BundleError(f"{row.hrid}'s release is missing its signed review.")
            if not Entity.objects.filter(pk=row.entity_id, revision=delivered.number).update(
                released_review_revision=delivered.number - 2
            ):
                raise reading.BundleError(f"{row.hrid} has further revisions after release.")

    # HRIDs named in values --------------------------------------------------------------

    def _rename_in_apps(self) -> None:
        """An app's viewer that names an entity by its HRID there names it by its HRID here,
        in a revision of the import's own: the app's own revisions stay as they were."""
        renamed = dict(
            ImportEntity.objects.filter(bundle_import=self.made, action=EntityPlan.NEW)
            .exclude(hrid=F("hrid_here"))
            .values_list("hrid", "hrid_here")
        )
        by = self.made.applied_by
        if not renamed or by is None:
            return
        apps = list(
            Entity.objects.filter(
                pk__in=ImportEntity.objects.filter(
                    bundle_import=self.made,
                    type=APP,
                    action__in=[EntityPlan.NEW, EntityPlan.UPDATE],
                ).values("entity_id")
            )
        )
        values = entity_services.current_values_of(apps)
        for app in apps:
            spec = values.get(app.pk, {}).get("spec")
            if not isinstance(spec, dict):
                continue
            changed: list[str] = []
            panels = []
            for panel in spec.get("panels", []):
                props = panel.get("props") or {}
                named = props.get("entity")
                if panel.get("component") == "iki.viewer" and named in renamed:
                    changed.append(f"{named} as {renamed[named]}")
                    panel = {**panel, "props": {**props, "entity": renamed[named]}}
                panels.append(panel)
            if not changed:
                continue
            entity_services.update(
                by,
                app,
                {"spec": {**spec, "panels": panels}},
                expected_revision=app.revision,
                reason=f"Imported from {self.made.source_label}: its viewers name "
                f"{', '.join(changed)}, its HRID{'s' if len(changed) > 1 else ''} here.",
            )
            self.counts["apps_renamed"] += 1

    # Runs -------------------------------------------------------------------------------

    def _run(self, line: dict[str, Any]) -> None:
        """A run, as the record of what made or changed the entities: its attempts, logs and
        output, what it read and made, and what it was tied to there that didn't come."""
        action = self.made.plan["members"]["runs"][line["id"]]["action"]
        if action == "skip":
            return
        hrid = line["hrid"]
        if action == "renumber":
            hrid = run_services._next_hrid()
        # A run the source had imported itself ran where it came from first (ADR 0096): what
        # it read there, and what tied it there, come as that deployment's facts, with what
        # it read at the source.
        origin = line["origin"] or {}
        source = self.made.source or {}
        given = [*line["inputs"], *origin.get("inputs", [])]
        inclusions = [*(line.get("included") or []), *origin.get("included", [])]
        lineage = [*line["lineage"], *origin.get("lineage", [])]
        ids = (
            [i["entity"] for i in given]
            + [c["entity"] for c in inclusions]
            + [r["parent"] for r in lineage]
        )
        here = {str(i) for i in Entity.objects.filter(pk__in=ids).values_list("pk", flat=True)}
        pins = self._entry_pins([*given, *inclusions])
        unpinned = [
            p for p in [*given, *inclusions] if p.get("entry") and id(p) not in pins
        ] + origin.get("unpinned", [])
        approval = line["approval"]
        if approval is not None:
            approval = {
                **approval,
                "requested_by": self._name(approval["requested_by"]),
                "decided_by": self._name(approval["decided_by"]),
                "agent": _json_id(self._agent(approval["agent"])),
            }
        elif origin.get("approval") is not None:
            approval = {
                **origin["approval"],
                "agent": _json_id(self._agent(origin["approval"]["agent"])),
            }
        consent = line.get("consent")
        if consent:
            consent = {
                **consent,
                "given_by": self._name(consent["given_by"]),
                "agent": _json_id(self._agent(consent["agent"])),
            }
        elif origin.get("consent"):
            consent = {
                **origin["consent"],
                "agent": _json_id(self._agent(origin["consent"]["agent"])),
            }
        resumed = {
            str(a["attempt"]): {"resumed_from": a["resumed_from"], "resumes": a["resumes"]}
            for a in line["attempts"]
            if a["resumed_from"] is not None or a["resumes"] is not None
        }
        run = ActionRun.objects.create(
            id=line["id"],
            hrid=hrid,
            action=line["action"],
            plugin_version=line["plugin_version"],
            plugin_sha=line["plugin_sha"],
            spec=line["spec"],
            format_version=line["format_version"],
            reference_mask=line.get("reference_mask", []),
            project=self.made.project,
            requested_by=self._requester(line),
            via=line["via"],
            client=line["client"],
            agent=self._agent(line["agent"]),
            reason=line["reason"],
            tier=line["tier"],
            environment=line["environment"],
            environment_image=line["environment_image"],
            volumes=_attempt_volumes(line["attempts"]),
            params=line["params"],
            plugin_settings=line["plugin_settings"],
            calendar=line.get("calendar"),
            seed=line["seed"],
            status=line["status"],
            created_at=line["created_at"],
            started_at=line["started_at"],
            finished_at=line["finished_at"],
            error=line["error"],
            timeout=line["timeout"],
            max_attempts=line["max_attempts"],
            retry_on=line["retry_on"],
            reproduction=line["reproduction"],
            imported={
                # Where it ran, and its HRID there; each deployment it came through since,
                # with its HRID there.
                "from": origin.get("deployment", self.made.source_label),
                "deployment_id": origin.get("deployment_id", source.get("deployment_id", "")),
                "hrid": origin.get("hrid", line["hrid"]),
                "through": (
                    [
                        *origin["through"],
                        {
                            "deployment": self.made.source_label,
                            "deployment_id": source.get("deployment_id", ""),
                            "hrid": line["hrid"],
                        },
                    ]
                    if origin
                    else []
                ),
                "import": str(self.made.pk),
                "linked": origin.get("linked", line["linked"]),
                "approval": approval,
                # Who agreed to send its data to outside APIs there (ADR 0130), by name.
                **({"consent": consent} if consent else {}),
                # What it read that isn't here: kept as it was there.
                "inputs": [i for i in given if i["entity"] not in here],
                **(
                    {"included": gone}
                    if (gone := [c for c in inclusions if c["entity"] not in here])
                    else {}
                ),
                "lineage": [r for r in lineage if r["parent"] not in here],
                # The entry revisions it read that no history here holds: it can't be
                # reproduced exactly here.
                **({"unpinned": unpinned} if unpinned else {}),
                "workers": origin.get("workers")
                or {str(a["attempt"]): a["worker"] for a in line["attempts"]},
                # Which earlier attempt each carried on from there, by attempt number: the
                # checkpoints and parked jobs it resumed stayed where it ran.
                **({"resumed": resumed} if resumed else {}),
            },
        )
        last = None
        for a in line["attempts"]:
            job = Job.objects.create(
                id=a["id"],
                run=run,
                attempt=a["attempt"],
                state=a["state"],
                project=self.made.project,
                tier=a["tier"],
                environment=a["environment"],
                environment_build=a["environment_build"],
                resources=a["resources"],
                queued_at=a["queued_at"],
                started_at=a["started_at"],
                finished_at=a["finished_at"],
                error=a["error"],
                volumes=a["volumes"],
                secrets=a["secrets"],
                worker_labels=a["worker_labels"],
                log_size=a["log_size"],
            )
            if last is None or job.attempt > last.attempt:
                last = job
            if a["log"]:
                JobLog.objects.create(
                    job=job, offset=0, text=a["log"], created_at=a["finished_at"] or a["queued_at"]
                )
            if (output := a["output"]) is not None:
                RunOutput.objects.create(
                    job=job,
                    run=run,
                    document=output["document"],
                    received_at=output["received_at"],
                )
        if run.finished:
            endings.disposition(run, last)
        # The source's recorded call price travels as provenance with the call.
        # Only the source keeps its accounting ledger entry.
        ApiCall.objects.bulk_create(
            ApiCall(
                run=run,
                job_id=c["job"],
                api=c["api"],
                host=c["host"],
                kind=c["kind"],
                method=c["method"],
                path=c["path"],
                status=c["status"],
                error=c["error"],
                started_at=c["started_at"],
                duration_ms=c["duration_ms"],
                request_bytes=c["request_bytes"],
                response_bytes=c["response_bytes"],
                request_sha256=c["request_sha256"],
                response_sha256=c["response_sha256"],
                model=c["model"],
                version=c["version"],
                parameters=c["parameters"],
                usage=c["usage"],
                cost=c.get("cost", {}).get("amount"),
                currency=c.get("cost", {}).get("currency", ""),
            )
            for c in line.get("api_calls", ())
        )
        RunInput.objects.bulk_create(
            RunInput(
                run=run,
                name=i["name"],
                position=i["position"],
                entity_id=i["entity"],
                revision=i["revision"],
                entry_revision=pins.get(id(i)),
            )
            for i in given
            if i["entity"] in here
        )
        RunInclusion.objects.bulk_create(
            RunInclusion(
                run=run,
                input=c["input"],
                covered_materials=c.get("covered_materials"),
                position=c["position"],
                field=c["field"],
                index=c["index"],
                entity_id=c["entity"],
                revision=c["revision"],
                entry_revision=pins.get(id(c)),
            )
            for c in inclusions
            if c["entity"] in here
        )
        numbered = self._numbered(
            (e["entry"]["id"], r["revision_id"])
            for e in line["effects"]
            if e.get("entry")
            for r in e["entry"]["revisions"]
        )
        RunEffect.objects.bulk_create(self._effect(run, e, numbered) for e in line["effects"])
        # What it read and made (ADR 0177), so each of those files lists it here too.
        carried = self.made.plan["members"]["files"]
        if any(f["file"] not in carried for f in line["files"]):
            raise reading.BundleError(f"{line['hrid']} names a file the bundle doesn't carry.")
        RunFile.objects.bulk_create(
            RunFile(run=run, file_id=f["file"], role=f["role"]) for f in line["files"]
        )
        Lineage.objects.bulk_create(
            Lineage(
                run=run,
                entity_id=r["entity"],
                parent_id=r["parent"],
                parent_revision=r["parent_revision"],
                input=r["input"],
            )
            for r in lineage
            if r["parent"] in here
        )
        kept = ExternalOrigin.objects.bulk_create(
            ExternalOrigin(
                run=run,
                entity_id=o["entity"],
                revision=o["revision"],
                source=o["source"],
                identifier=o["identifier"],
                version=o["version"],
                url=o["url"],
                retrieved_at=o["retrieved_at"],
                sha256=o["sha256"],
                file_id=o["file"],
                made=o.get("made"),
                created_at=o["created_at"],
            )
            for o in line["origins"]
        )
        # How each was made (ADR 0106): Iki's records as the source deployment kept them,
        # and each origin's statement, from the origin.
        EntityMaking.objects.bulk_create(
            [
                *(
                    EntityMaking(
                        run=run,
                        entity_id=m["entity"],
                        by=MadeBy.IKI,
                        kind=Making.COMPUTATIONAL,
                        software=m["software"],
                        version=m["version"],
                        created_at=m["created_at"],
                    )
                    for m in line.get("made_with", ())
                ),
                *(row for origin in kept for row in makings.stated(origin)),
            ]
        )
        self.counts["runs"] += 1

    def _entry_pins(self, read: list[dict[str, Any]]) -> dict[int, int]:
        """The entry revision each of a run's inputs and inclusions read (ADR 0115), by the
        ``id()`` of its line, as that revision is numbered here (:meth:`_numbered`). One no
        history here holds has none."""
        pinned = [p for p in read if p.get("entry")]
        numbered = self._numbered((p["entry"]["id"], p["entry"]["revision_id"]) for p in pinned)
        return {
            id(p): numbered[key]
            for p in pinned
            if (key := (p["entry"]["id"], p["entry"]["revision_id"])) in numbered
        }

    def _numbered(self, revisions: Iterable[tuple[str, str]]) -> dict[tuple[str, str], int]:
        """Registry entries' revisions, each given by its entry's ID and its own in the
        bundle, as they're numbered here: the revision with that ID (or the one an import
        gave it), of the entry as it's registered here, which an import gave the ID it
        registered the entry with. One no history here holds isn't in it."""
        wanted: dict[uuid.UUID, list[tuple[uuid.UUID, tuple[str, str]]]] = {}
        for entry, revision in revisions:
            here = self.renamed.get(uuid.UUID(entry), uuid.UUID(entry))
            pk = uuid.UUID(revision)
            for candidate in (pk, uuid.uuid5(self.made.pk, f"revision:{pk}")):
                wanted.setdefault(candidate, []).append((here, (entry, revision)))
        out: dict[tuple[str, str], int] = {}
        if not wanted:
            return out
        for pk, entity_id, number in Revision.objects.filter(pk__in=wanted).values_list(
            "pk", "entity_id", "number"
        ):
            for here, key in wanted[pk]:
                if entity_id == here:
                    out[key] = number
        return out

    def _effect(
        self, run: ActionRun, line: dict[str, Any], numbered: dict[tuple[str, str], int]
    ) -> RunEffect:
        """What a run did to one of its records, with the registry entry it held then, as
        it's registered here, and the revisions of it the run made that its history here
        holds (ADR 0115)."""
        entry: dict[str, Any] = line.get("entry") or {}
        here = self.renamed.get(uuid.UUID(entry["id"]), uuid.UUID(entry["id"])) if entry else None
        made = [
            numbered[key]
            for r in entry.get("revisions", ())
            if (key := (entry["id"], r["revision_id"])) in numbered
        ]
        if here is not None and not made and not Entity.objects.filter(pk=here).exists():
            here = None
        return RunEffect(
            run=run,
            entity_id=line["entity"],
            kind=line["kind"],
            revision=line["revision"],
            entry_id=here,
            entry_revisions=made,
        )

    def _requester(self, line: dict[str, Any]) -> User:
        user = self._user(line["requested_by"])
        if user is None:
            raise reading.BundleError(
                f"{line['hrid']} names nobody in the bundle who asked for it."
            )
        return user

    def _name(self, source_id: str | None) -> str | None:
        user = self._user(source_id)
        return user.get_full_name() if user is not None else None


def _json_id(row: Any) -> str | None:  # noqa: ANN401 - a model, or None
    return str(row.pk) if row is not None else None


def _attempt_volumes(attempts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The volume pin for reproducing the final attempt, whose output is compared.
    Bundles keep the attempt's original JSON even if this deployment can't use it."""
    if not attempts:
        return None
    volumes: dict[str, Any] = max(attempts, key=lambda a: a["attempt"])["volumes"]
    if volumes:
        schema = schemas.load("run-input")["properties"]["volumes"]
        validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
        if not validator.is_valid(volumes) or len({v["build"] for v in volumes.values()}) != 1:
            return None
    return volumes


@dataclass
class _Ids:
    """The IDs an import names anew, here, in a signed record's values (ADR 0096): a
    person's, by their email or as their placeholder, and a registry entry's that's
    registered here already. ``here``: this deployment, as its signatures name it."""

    here: str
    fields: dict[str, dict[str, str]] = field(default_factory=dict)
    cells: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)
    #: The records a notebook document names anew, by its field (ADR 0378).
    documents: dict[str, dict[str, str]] = field(default_factory=dict)

    def changes(self) -> list[dict[str, Any]]:
        """As ``proof.migrated`` reads them: one change, if any ID is named anew."""
        if not self.fields and not self.cells and not self.documents:
            return []
        return [
            {
                "kind": "ids",
                "here": self.here,
                "at": project_date(deployment_zone()).today.isoformat(),
                "fields": self.fields,
                "cells": self.cells,
                **({"documents": self.documents} if self.documents else {}),
            }
        ]


def _noted(ids: _Ids | None, name: str, cell: str | None, old: Any, new: Any) -> Any:  # noqa: ANN401 - an ID
    """``new``, the ID ``old`` is named by here, told to ``ids`` if it differs."""
    if ids is not None and new is not None and str(new) != str(old):
        into = (
            ids.fields.setdefault(name, {})
            if cell is None
            else (ids.cells.setdefault(name, {}).setdefault(cell, {}))
        )
        into[str(old)] = str(new)
    return new


def proof_document(text: str) -> dict[str, Any]:
    """A signature's document, as JSON; empty if it isn't."""
    import json

    try:
        found = json.loads(text)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _placeholder(person: ImportPerson, source: str, deployment: str) -> User:
    """Someone the bundle names whom nobody here is: their name, and who they were there,
    signing in as nobody until the person they stand for does (ADR 0096, ADR 0382).

    Its address is the one whose verified owner takes it over: their own, if their provider
    verified it there, or the one the reviewed mapping names. Otherwise, or when someone here
    has it, it's a made-up one that can't be anyone's: an address nobody vouched for must
    neither claim their records nor keep its owner from signing in here."""
    service = person.kind == "service"
    name = person.name
    if service:
        # Service accounts' names are unique: say where this one is from, if there's room for
        # all of it. ``imported_from`` says so in any case.
        longest = User._meta.get_field("name").max_length or 0
        full = f"{person.name} ({source})"
        full = full if len(full) <= longest else person.name
        name, number = full, 1
        while User.objects.filter(kind=Kind.SERVICE, name__iexact=name).exists():
            number += 1
            name = f"{full[: longest - len(str(number)) - 1]} {number}"
        email = (
            person.email
            if person.email.endswith(SERVICE_ACCOUNT_DOMAIN)
            and not User.objects.filter(email=person.email).exists()
            else f"{uuid.uuid4().hex}@{SERVICE_ACCOUNT_DOMAIN}"
        )
    else:
        email = _placeholder_address(person.claimable_by)
    user = User(
        email=email,
        name=name,
        kind=Kind.SERVICE if service else Kind.PERSON,
        is_active=False,
        imported_from=source,
        imported_identity=_imported_identity(person, source, deployment),
    )
    user.set_unusable_password()
    user.save()
    return user


def _placeholder_address(claimable_by: str) -> str:
    if claimable_by and not User.objects.filter(email=claimable_by).exists():
        return claimable_by
    return f"{uuid.uuid4().hex}@{PLACEHOLDER_DOMAIN}"


def _imported_identity(person: ImportPerson, source: str, deployment: str) -> dict[str, Any]:
    """Who the bundle's source knew them as, kept with their placeholder (ADR 0382): where
    they're from by its label, and by its ID (ADR 0380), which no other deployment has."""
    return {
        "deployment": source,
        "deployment_id": deployment,
        "source_id": str(person.source_id),
        "email": person.email,
        **person.identity,
        **({"claimable_by": person.claimable_by} if person.claimable_by else {}),
    }


def _claimable(user: User, person: ImportPerson, made: BundleImport) -> None:
    """The reviewed mapping names the address that takes over a placeholder an earlier import
    made (ADR 0382). Its records stay as they are: only who may take it over changes."""
    before = str(user.imported_identity.get("claimable_by") or "")
    user.imported_identity = {**user.imported_identity, "claimable_by": person.claimable_by}
    fields = ["imported_identity"]
    if user.email.lower() == before.lower() or user.email.endswith("@" + PLACEHOLDER_DOMAIN):
        user.email = _placeholder_address(person.claimable_by)
        fields.append("email")
    user.save(update_fields=fields)
    audit.record(
        "user.placeholder_claimable",
        actor=made.applied_by,
        target=user,
        project=made.project,
        data={"import": str(made.pk), "from": before, "to": person.claimable_by},
    )


#: The highest number a sequence holds.
_LAST = 2**63 - 1


def _numbers(bundle: reading.Bundle) -> dict[str, int]:
    """The highest number of each HRID sequence here among the HRIDs the bundle's entries,
    entities and runs had where they were made: every HRID the import may keep, whatever
    type it's of here, as another type here may hand out HRIDs like it."""
    highest: dict[str, int] = {}
    for name in ("entries.ndjson", "entities.ndjson", "runs.ndjson"):
        for line in bundle.lines(name):
            head, _, digits = str(line.get("hrid") or "").rpartition("-")
            if head and digits.isdigit() and int(digits) <= _LAST:
                sequence = hrids.sequence_name(head)
                highest[sequence] = max(highest.get(sequence, 0), int(digits))
    here = hrids.existing(highest)
    return {sequence: n for sequence, n in highest.items() if sequence in here}

"""Exports: a project's Admin asks for a bundle, a task writes it, and they download it.

What's picked is checked when it's asked for. A background task writes the archive
(:mod:`.export`) and keeps it in the file store for :data:`KEPT`, then ``maintain``
deletes it, unless the project is under a legal hold. Asking, the archive and each
download are in the audit log.
"""

from __future__ import annotations

import tempfile
import uuid
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

import structlog
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.bundles import export, inspection_batches
from iki_server.bundles.models import BundleExport, ExportState
from iki_server.core import standby_drain
from iki_server.entities import access, collections, registry
from iki_server.entities.models import Entity
from iki_server.files import storage
from iki_server.files.cleanup import Cleanup, expire_exports
from iki_server.files.scan_state import statuses_for_blobs
from iki_server.org import holds
from iki_server.org.models import Project
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused
from iki_server.tasks import maintenance, ownership, task

logger = structlog.get_logger("iki.bundles")

#: How long an export's archive is kept to download.
KEPT = timedelta(days=7)
MEDIA_TYPE = "application/gzip"
#: The most entities one export may pick (what they refer to comes as well). A whole
#: project isn't picked: the bundle's byte limits apply (ADR 0378).
MAX_PICKED = 10_000
#: What a bundle of the whole project says was picked.
WHOLE_PROJECT = "The whole project: every record it owns that isn't purged, and what they refer to"


def start(
    by: User,
    project: Project,
    *,
    reason: str,
    collection: str | None = None,
    entities: Sequence[str] = (),
    whole_project: bool = False,
) -> BundleExport:
    """Asks for a bundle of a collection (with what it holds), of entities by ID or HRID, or
    of the whole project (ADR 0378), whose records are found as the bundle is written."""
    if not can(by, Action.PROJECT_EXPORT, project):
        raise Refused(f"Exporting from {project.name} needs its Admin role.")
    reason = reason.strip()
    if not reason:
        raise Refused(
            "Say why you're exporting these: the bundle and the audit log keep it.", field="reason"
        )
    if sum([collection is not None, bool(entities), whole_project]) != 1:
        raise Refused(
            "Pick a collection, entities or the whole project to export.", field="collection"
        )
    picked: list[Entity] = []
    if whole_project:
        from iki_server import samples

        if samples.is_sample(project):
            raise Refused(
                f"{project.name} holds sample data, which stays here when work moves, so it "
                "can't be exported whole. Export the records you want to keep, or a "
                "collection of them.",
                field="whole_project",
            )
        selection = WHOLE_PROJECT
    elif collection is not None:
        picked, selection = _collection(by, project, collection)
    else:
        if len(entities) > MAX_PICKED:
            raise Refused(f"Pick at most {MAX_PICKED:,} entities at a time.", field="entities")
        picked = [_find(by, project, ref, "entities") for ref in dict.fromkeys(entities)]
        selection = _listed(picked)
    with transaction.atomic():
        made = BundleExport.objects.create(
            project=project,
            requested_by=by,
            agent=audit.current_agent(),
            via=audit.current_via(),
            reason=reason,
            selection=selection,
            picked=[e.pk for e in picked],
            whole_project=whole_project,
        )
        audit.record(
            "bundle.export_requested",
            actor=by,
            target=made,
            project=project,
            data={"export": str(made.pk), "selection": selection, "reason": reason},
        )
        # The task is a row in the same transaction: it runs only if this commits.
        made.task_id = uuid.UUID(write_export.enqueue(str(made.pk)).id)
        made.save(update_fields=["task_id"])
    return made


def _find(by: User, project: Project, ref: str, field: str) -> Entity:
    readable = access.visible(by)
    try:
        found = readable.filter(pk=uuid.UUID(ref)).first()
    except ValueError:
        found = readable.filter(hrid=ref.strip().upper()).first()
    if found is None:
        raise Refused(f"There's no entity {ref} you can read.", field=field)
    if found.owner_project_id != project.pk:
        raise Refused(
            f"{found.hrid} belongs to another project, so it can't go from this one.", field=field
        )
    return found


def _collection(by: User, project: Project, ref: str) -> tuple[list[Entity], str]:
    entity = _find(by, project, ref, "collection")
    if not collections.is_collection(entity.type):
        raise Refused(f"{entity.hrid} isn't a collection.", field="collection")
    row = registry.model(entity.type)._default_manager.get(pk=entity.pk)
    name = row.name  # type: ignore[attr-defined]
    if row.search is None:  # type: ignore[attr-defined]
        # Its members are references: they go with it, those in this project.
        return [entity], f"{entity.hrid} ({name}), with its members"
    try:
        found = collections.found_now(by, row.search)  # type: ignore[attr-defined]
    except collections.TooMany:
        raise Refused(
            f"{entity.hrid}'s search finds more than {collections.max_members():,} entities, "
            "the most one export takes: narrow its search first.",
            field="collection",
        ) from None
    mine = list(Entity.objects.filter(pk__in=found, owner_project=project))
    elsewhere = len(found) - len(mine)
    note = f"; {elsewhere:,} it finds in other projects stay out" if elsewhere else ""
    return [entity, *mine], f"{entity.hrid} ({name}), with the {len(mine):,} it finds now{note}"


def _listed(picked: list[Entity]) -> str:
    shown = ", ".join(e.hrid for e in picked[:5])
    more = f" and {len(picked) - 5:,} more" if len(picked) > 5 else ""
    return f"{shown}{more}"


_PENDING = (ExportState.QUEUED, ExportState.WRITING)


def recover() -> int:
    def end(made: BundleExport) -> bool:
        _end(made, "The export stopped before it finished. Request another export.")
        return True

    return maintenance.reconcile(
        BundleExport.objects.filter(inspection__isnull=True, state__in=_PENDING), end
    )


@task(long=True, max_attempts=3)
def write_export(export_id: str) -> str:
    """Publish only the archive written by the attempt that still owns the request."""
    with transaction.atomic():
        made = (
            BundleExport.objects.select_for_update(of=("self",))
            .select_related("project", "requested_by", "agent")
            .get(pk=export_id)
        )
        if made.state not in _PENDING or not ownership.owns(made.task_id):
            return made.state
        # Even a late upload from a disconnected worker has a different object key.
        if made.archive_id is not None:
            with storage.cleanup_window():
                storage.delete_for_good(storage.bundle_key(made.archive_id))
            made.archive_id = uuid.uuid4()
        else:
            made.archive_id = made.pk
        made.state = ExportState.WRITING
        made.save(update_fields=["state", "archive_id"])
    # The whole project's records are found as it's written, at the moment it reads.
    picked = None if made.whole_project else list(Entity.objects.filter(pk__in=made.picked))
    try:
        with tempfile.TemporaryDirectory(prefix="iki-export-") as tmp:
            out = Path(tmp) / "bundle.tar.gz"
            written = export.write(
                made.project,
                picked,
                out,
                by=made.requested_by,
                reason=made.reason,
                selection=made.selection,
                record_audit=False,
            )
            storage.upload_file(out, storage.bundle_key(made.archive_id), MEDIA_TYPE)
    except export.ExportError as error:
        return _failed(made, str(error))
    except Exception as error:
        if standby_drain.refusal(error) or ownership.retrying():
            raise
        logger.exception("bundle_export_failed", export=str(made.pk))
        _failed(made, "Something went wrong writing it. Try again, or tell your administrator.")
        raise
    now = timezone.now()
    made.state = ExportState.READY
    made.sha256 = written.sha256
    made.size = written.size
    made.counts = written.counts
    made.references = sorted(written.references)
    made.scanned_blobs = sorted(written.scanned_blobs)
    made.finished_at = now
    made.expires_at = now + KEPT
    with transaction.atomic():
        current = BundleExport.objects.select_for_update().get(pk=made.pk)
        if (
            current.state != ExportState.WRITING
            or current.archive_id != made.archive_id
            or not ownership.owns(current.task_id, lock=True)
        ):
            if current.archive_id != made.archive_id:
                storage.delete_for_good(storage.bundle_key(made.archive_id))
            return current.state
        made.save(
            update_fields=[
                "state",
                "sha256",
                "size",
                "counts",
                "references",
                "scanned_blobs",
                "finished_at",
                "expires_at",
            ]
        )
        export.audit_written(
            written,
            made.project,
            by=made.requested_by,
            agent=made.agent,
            export_id=made.pk,
            reason=made.reason,
            selection=made.selection,
        )
        _told(made)
    return made.state


@transaction.atomic
def _failed(made: BundleExport, message: str) -> str:
    if made.inspection is None and made.state in _PENDING:
        current = BundleExport.objects.select_for_update().get(pk=made.pk)
        if (
            current.state not in _PENDING
            or current.archive_id != made.archive_id
            or not ownership.owns(current.task_id, lock=True)
        ):
            return current.state
    return _end(made, message)


def _end(made: BundleExport, message: str) -> str:
    made.state = ExportState.FAILED
    made.error = message
    made.finished_at = timezone.now()
    made.save(update_fields=["state", "error", "finished_at"])
    if made.inspection is not None:
        inspection_batches.release(made)
    _told(made)
    return made.state


def _told(made: BundleExport) -> None:
    """A move's bundle tells its move it's written, or that it failed (ADR 0380)."""
    from iki_server.bundles import moves

    moves.export_finished(made.pk)


def file_name(made: BundleExport) -> str:
    return f"{made.project.slug}-{made.created_at:%Y%m%d-%H%M%S}.iki-bundle.tar.gz"


def download_url(by: User, made: BundleExport) -> str:
    """A short-lived URL for the archive. Each one is in the audit log."""
    if made.state != ExportState.READY:
        raise Refused(
            "It expired: its archive was deleted. Export again."
            if made.state == ExportState.EXPIRED
            else "It isn't ready yet."
        )
    if made.references is None:
        raise Refused("Make a fresh export to check read access to its complete history.")
    if not access.all_references_readable(by, made.references):
        raise Refused("This bundle refers to a record you can't read.")
    if made.scanned_blobs is None:
        raise Refused("Make a fresh export to check the files in this archive for malware.")
    for scan in statuses_for_blobs(made.scanned_blobs).values():
        scan.require_usable()
    audit.record(
        "bundle.downloaded",
        actor=by,
        target=made,
        project=made.project,
        data={"export": str(made.pk), "sha256": made.sha256},
    )
    return storage.download_url(
        storage.uri(storage.bundle_key(made.archive_id or made.pk)), "", file_name(made), MEDIA_TYPE
    )


def expire(*, cleanup: Cleanup | None = None) -> int:
    """Delete expired exports outside legal holds."""
    due = BundleExport.objects.filter(state=ExportState.READY, expires_at__lte=timezone.now()).only(
        "project", "archive_id"
    )
    count = expire_exports(
        cleanup or Cleanup(),
        due,
        Q(project__in=holds.held_projects()),
        lambda made: [made.project_id],
        lambda made: storage.bundle_key(made.archive_id or made.pk),
        ExportState.EXPIRED,
    )
    _clean_inspections()
    return count


def _clean_inspections() -> None:
    """Release ended requests, including writers that exhausted their leases."""
    from iki_server.bundles.models import InspectionBatch
    from iki_server.tasks.maintenance import active_task

    pending = [ExportState.QUEUED, ExportState.WRITING]
    abandoned = BundleExport.objects.filter(inspection__has_key="task", state__in=pending).filter(
        ~active_task("inspection")
    )
    with transaction.atomic():
        for made in abandoned.select_for_update():
            _failed(made, "The inspection task ended. Request another export.")
    InspectionBatch.objects.exclude(export__state__in=pending).delete()

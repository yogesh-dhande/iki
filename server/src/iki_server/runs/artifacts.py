"""Runs' artifacts (ADR 0068): files a run's command writes besides its results, such as
an alignment, MSAs or a debugging log, kept for people to download.

The worker uploads each file in the output directory that one of the action's
``artifacts.keep`` patterns matches, whether the command succeeded or not. Each
is an upload of its own kind, made for the person who launched the run, in its
project. Its bytes are kept under a key of their own, not by their content, so
deleting them deletes nothing else.

Each is kept for its action's ``retention``, or the deployment's default, and
never less than its minimum. Then ``iki-server maintain`` deletes its bytes,
every version, and records that it did. The artifact's record stays: its
path, size and SHA-256, and when it was deleted.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet
from django.db.models.functions import Now

from iki_server.audit import log as audit
from iki_server.core.postgresql import clock
from iki_server.files import services as files
from iki_server.files import storage
from iki_server.files.cleanup import Cleanup, project_batches
from iki_server.files.models import Upload, UploadKind
from iki_server.org import holds, permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.runs.models import ActionRun, RunArtifact, RunUpload
from iki_server.runs.queue import held
from iki_server.runs.uploads import MAX_UPLOADS
from iki_spec.globs import matches, valid_path

if TYPE_CHECKING:
    from iki_server.runs.models import Worker

__all__ = ["MAX_ARTIFACTS", "deadline", "delete_expired", "retention", "start"]

#: Artifacts one attempt may keep.
MAX_ARTIFACTS = 1_000
#: Limit how long a placement waits behind one project's cleanup.
_BATCH = 20


def retention(run: ActionRun) -> timedelta:
    """Initial retention at upload, including any minimum already in force."""
    declared = run.spec.get("artifact_retention") or settings.IKI_FILES_ARTIFACT_RETENTION
    return timedelta(seconds=max(declared, settings.IKI_FILES_ARTIFACT_MIN_RETENTION))


def deadline(artifact: RunArtifact) -> datetime:
    """Only artifacts still present are subject to the current minimum."""
    if artifact.deleted_at is not None:
        return artifact.expires_at
    minimum = timedelta(seconds=settings.IKI_FILES_ARTIFACT_MIN_RETENTION)
    return max(artifact.expires_at, artifact.created_at + minimum)


def start(
    worker: Worker,
    job_id: uuid.UUID,
    token: uuid.UUID,
    *,
    path: str,
    media_type: str,
    size: int,
    sha256: str,
) -> Upload:
    with transaction.atomic():
        job = held(worker, job_id, token)
        run = ActionRun.objects.select_related("project__team", "requested_by").get(pk=job.run_id)
        if not permissions.can(run.requested_by, Action.PROJECT_EDIT, run.project):
            raise Refused(f"{run.requested_by.name} can no longer add files to the project.")
        keep: list[str] = run.spec.get("artifacts") or []
        if not keep:
            raise Refused(f"{run.action} keeps no artifacts.", field="path")
        if not valid_path(path):
            raise Refused(
                "An artifact's path is relative to the output directory, with no empty, "
                "`.` or `..` parts, and at most 500 characters.",
                field="path",
            )
        if not any(matches(pattern, path) for pattern in keep):
            raise Refused(
                f"{run.action} doesn't keep {path}: it keeps {', '.join(keep)}.", field="path"
            )
        if RunArtifact.objects.filter(job=job, path=path).exists():
            raise Refused(f"This attempt already kept {path}.", field="path")
        if RunArtifact.objects.filter(job=job).count() >= MAX_ARTIFACTS:
            raise Refused(f"A run's attempt can keep at most {MAX_ARTIFACTS:,} artifacts.")
        if RunUpload.objects.filter(run=run).count() >= MAX_UPLOADS:
            raise Refused(f"A run can upload at most {MAX_UPLOADS:,} files.")
        upload = files.start(
            run.requested_by,
            run.project,
            name=path.rsplit("/", 1)[-1],
            media_type=media_type,
            size=size,
            sha256=sha256,
            kind=UploadKind.ARTIFACT,
        )
        # Finished through the run's uploads, like its result files.
        RunUpload.objects.create(upload=upload, run=run, job=job)
        RunArtifact.objects.create(
            run=run,
            job=job,
            upload=upload,
            path=path,
            # The same statement timestamp as created_at's database default.
            expires_at=Now() + retention(run),
        )
    upload.refresh_from_db()
    return upload


def _due(minimum: int) -> QuerySet[RunArtifact]:
    # Both deadlines must have passed. Keep the indexed expiry bare so the sweep
    # can start at the oldest rows and stop at the limit.
    return RunArtifact.objects.filter(
        deleted_at__isnull=True,
        expires_at__lte=Now(),
        created_at__lte=Now() - timedelta(seconds=minimum),
    )


def delete_expired(limit: int = 5_000, *, cleanup: Cleanup | None = None) -> int:
    """Delete expired artifacts in short, independently committed batches per project."""
    candidates = (
        _due(settings.IKI_FILES_ARTIFACT_MIN_RETENTION)
        .exclude(run__project__in=holds.held_projects())
        # Ties can wait for the next sweep. Match the index order up to the limit.
        .order_by("expires_at")
        .values_list("run__project_id", "pk")[:limit]
    )
    return (cleanup or Cleanup()).run(
        "artifact", project_batches(candidates, _BATCH), _delete_batch
    )


@transaction.atomic
def _delete_batch(project: uuid.UUID, batch: tuple[uuid.UUID, ...]) -> int:
    holds.lock_projects([project], shared=True)
    if holds.on().filter(project_id=project).exists():
        return 0
    minimum = settings.IKI_FILES_ARTIFACT_MIN_RETENTION
    due = list(
        _due(minimum)
        .select_for_update(skip_locked=True, of=("self",))
        .select_related("upload", "run__project")
        .filter(pk__in=batch, run__project_id=project)
        .order_by("expires_at", "pk")
    )
    if not due:
        return 0
    now = clock.now()
    per_run: dict[uuid.UUID, list[RunArtifact]] = defaultdict(list)
    for artifact in due:
        artifact.deleted_at = now
        per_run[artifact.run_id].append(artifact)
    RunArtifact.objects.bulk_update(due, ["deleted_at"])
    with storage.cleanup_window():
        for artifact in due:
            if artifact.upload.state in ("pending", "checking", "scanning"):
                files.cancel(artifact.upload)
            storage.delete_for_good(storage.artifact_key(artifact.upload_id))
    for artifacts in per_run.values():
        run = artifacts[0].run
        audit.record(
            "run.artifacts_deleted",
            target=run,
            project=run.project,
            data=_deleted(artifacts, minimum),
        )
    return len(due)


def _deleted(artifacts: list[RunArtifact], minimum: int) -> dict[str, Any]:
    return {
        "count": len(artifacts),
        "bytes": sum(a.upload.size for a in artifacts),
        "minimum_retention_seconds": minimum,
        "stored_expiries": {str(a.pk): a.expires_at.isoformat() for a in artifacts},
        "paths": [a.path for a in artifacts],
    }

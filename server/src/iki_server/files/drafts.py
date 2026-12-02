"""The file catalog's lifecycle for attachments deliberately discarded from a draft."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.entities.models import NotebookEdit
from iki_server.files.models import File, FileUse, Upload, UploadState
from iki_server.org import holds
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs.models import RunFile

#: Limit the work of one maintenance pass, and release locks after each file.
BATCH = 200


class PrunedDraftError(ValueError):
    """The draft file was removed while a new reference was being prepared."""

    def __init__(self) -> None:
        super().__init__("A discarded draft file has expired. Upload it again to use it.")


def grace() -> timedelta:
    return timedelta(seconds=settings.IKI_FILES_DRAFT_GRACE)


def available(files: QuerySet[File]) -> QuerySet[File]:
    """Catalog entries still available to read or refer to."""
    return files.exclude(upload__pruned_at__isnull=False)


def _draft_uploads() -> QuerySet[Upload]:
    return Upload.objects.filter(
        draft=True, state=UploadState.READY, file__blob__registered_external=False
    )


def _without_durable_use(uploads: QuerySet[Upload]) -> QuerySet[Upload]:
    return uploads.filter(
        ~Exists(FileUse.objects.filter(file_id=OuterRef("file_id"))),
        ~Exists(RunFile.objects.filter(file_id=OuterRef("file_id"))),
    )


def pending() -> QuerySet[Upload]:
    """Discarded files with no use in any record revision or run."""
    return _without_durable_use(
        _draft_uploads().filter(discarded_at__isnull=False, pruned_at__isnull=True)
    )


def deadlines(files: Iterable[UUID]) -> dict[UUID, datetime]:
    now_pending = pending().filter(file_id__in=files).values_list("file_id", "discarded_at")
    delay = grace()
    return {file_id: since + delay for file_id, since in now_pending if since is not None}


def _in_notebook_draft(upload: Upload) -> bool:
    """An autosave holds the file only until the next save of the same notebook."""
    newer = NotebookEdit.objects.filter(
        entity_id=OuterRef("entity_id"), sequence__gt=OuterRef("sequence")
    )
    file_id = str(upload.file_id)
    return (
        NotebookEdit.objects.filter(
            entity__owner_project_id=upload.project_id, revision__isnull=True
        )
        .filter(Q(body__contains=[{"file": file_id}]) | Q(body__contains=[{"image": file_id}]))
        .filter(~Exists(newer))
        .exists()
    )


def _locked(files: Iterable[UUID]) -> QuerySet[Upload]:
    # The file and its blob are immutable. Lock the upload in file-ID order so a save and
    # cleanup agree about which happened first, including a save restoring an attachment.
    return (
        _draft_uploads()
        .filter(file_id__in=files)
        .order_by("file_id")
        .select_for_update(of=("self",), no_key=True)
    )


def check_available(files: Iterable[UUID]) -> None:
    """Keep these uploads locked until their new revision or run references commit."""
    file_ids = list(files)
    if not file_ids:
        return
    # Revisions and runs can take shared locks together. The discard and maintenance
    # writes take conflicting locks on the same uploads.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pruned_at FROM iki_upload WHERE draft AND file_id = ANY(%s::uuid[]) "
            "ORDER BY file_id FOR SHARE",
            [file_ids],
        )
        if any(pruned_at is not None for (pruned_at,) in cursor.fetchall()):
            raise PrunedDraftError


def _mark(upload: Upload, discarded: bool, actor: User) -> None:
    if upload.pruned_at is not None or discarded == (upload.discarded_at is not None):
        return
    if discarded and (
        not _without_durable_use(Upload.objects.filter(pk=upload.pk)).exists()
        or _in_notebook_draft(upload)
    ):
        return
    upload.discarded_at = timezone.now() if discarded else None
    upload.save(update_fields=["discarded_at"])
    log.record(
        "file.draft_discarded" if discarded else "file.draft_kept",
        actor=actor,
        target=upload.file,
        project=upload.project,
    )


@transaction.atomic
def set_discarded(file: File, discarded: bool, actor: User) -> None:
    upload = _locked([file.pk]).first()
    if upload is None:
        raise Refused("Only an upload made for a draft can be discarded here.")
    if upload.pruned_at is not None:
        raise PrunedDraftError
    _mark(upload, discarded, actor)


@contextmanager
def editing_notebook(actor: User, added: set[UUID], removed: set[UUID]) -> Iterator[None]:
    """Protect the attachments being saved, then consider the ones that were taken out."""
    uploads = list(_locked(added | removed))
    for upload in uploads:
        if upload.file_id in added:
            if upload.pruned_at is not None:
                raise PrunedDraftError
            _mark(upload, False, actor)
    yield
    for upload in uploads:
        if upload.file_id in removed:
            _mark(upload, True, actor)


def prune() -> int:
    """Retire unused draft files from the catalog and audit each retirement atomically."""
    cutoff = timezone.now() - grace()
    due = pending().filter(discarded_at__lte=cutoff).exclude(project__in=holds.held_projects())
    candidates = list(due.order_by("discarded_at", "pk").values_list("pk", "project_id")[:BATCH])
    count = 0
    for pk, project_id in candidates:
        with transaction.atomic():
            # A concurrent legal hold must take a foreign-key lock on this project.
            if (
                not Project.objects.select_for_update(skip_locked=True)
                .filter(pk=project_id)
                .exists()
            ):
                continue
            # Recheck uses in a fresh statement after acquiring the upload lock. A record
            # or run could have committed its first use since the initial candidate query.
            upload = (
                Upload.objects.select_for_update(skip_locked=True, no_key=True)
                .filter(pk=pk)
                .first()
            )
            if upload is None or not due.filter(pk=pk).exists() or _in_notebook_draft(upload):
                continue
            upload.pruned_at = timezone.now()
            upload.save(update_fields=["pruned_at"])
            file = upload.file
            assert file is not None and upload.discarded_at is not None  # noqa: S101 - due
            log.record(
                "file.draft_pruned",
                target=file,
                project=upload.project,
                data={
                    "upload": str(upload.pk),
                    "discarded_at": upload.discarded_at.isoformat(),
                    "sha256": file.sha256,
                    "size": file.size,
                },
            )
            count += 1
    return count

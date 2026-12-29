"""Adding files: uploads in parts, checked against their SHA-256, stored once per content.

1. :func:`start` records the upload and opens a multipart upload to a
   staging object. The caller sends each part to a signed URL.
2. :func:`complete` assembles the parts once they've all arrived, then a
   task (:func:`check`) reads the bytes back. If their SHA-256 and size are
   what the caller declared, they move to the content's own key (unless the
   same content is there already). The task scans the retained object before it
   parses metadata and records the :class:`File`. A held file has metadata only.
   An integrity mismatch fails the upload, and nothing of it is kept.

Every upload sends its bytes, even when Iki already has the same content.
Otherwise anyone could learn whether someone else holds a file, by asking
about its hash.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from typing import Any, NamedTuple
from uuid import UUID, uuid4

import structlog
from botocore.exceptions import ClientError
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.core import fence
from iki_server.core.sizes import human_size
from iki_server.entities import access, registry
from iki_server.files import acquired, scan_state, scanner, storage
from iki_server.files import metadata as stated
from iki_server.files.cleanup import Cleanup
from iki_server.files.models import (
    ACQUIRED,
    MEDIA_TYPE,
    Blob,
    File,
    Registration,
    RegistrationState,
    Upload,
    UploadKind,
    UploadState,
)
from iki_server.org.calendar import project_date
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.realtime import events as realtime

logger = structlog.get_logger("iki.files")

#: Unfinished uploads are cancelled this long after they start.
UPLOAD_LIFETIME = timedelta(hours=24)
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
_MEDIA_TYPE = re.compile(MEDIA_TYPE)
#: A media type's top-level kind, such as image: ``image/*`` is any of its types.
MEDIA_KIND = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}")
_ACQUIRED = re.compile(ACQUIRED)
_OCTET_STREAM = "application/octet-stream"
#: How a file's acquisition is known when whoever added it said, rather than its format.
GIVEN = "given"


def clean_name(name: str) -> str:
    """The file's own name: no folders, no control characters, at most 255 characters."""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C").strip()
    if name in ("", ".", ".."):
        raise Refused("Give the file a name.", field="name")
    if len(name) > 255:
        stem, dot, extension = name.rpartition(".")
        keep = extension if dot and len(extension) <= 16 else ""
        name = (stem if keep else name)[: 255 - len(keep) - (1 if keep else 0)] + (
            f".{keep}" if keep else ""
        )
    return name


def clean_media_type(media_type: str) -> str:
    """``Type/Subtype; charset=…`` → ``type/subtype``."""
    base = media_type.split(";", 1)[0].strip().lower()
    if not _MEDIA_TYPE.fullmatch(base):
        raise Refused(
            "That isn't a media type: use one such as chemical/x-pdb or application/json.",
            field="media_type",
        )
    return base


def clean_acquired(text: str, project: Project) -> str:
    """When a file's data was acquired, as someone gives it: ``2026-03-14``, or with a time
    (``2026-03-14T09:21``, seconds and an offset if they know them), in ISO 8601. A real
    day, not after today. "" for none."""
    text = text.strip().replace(" ", "T", 1)
    if not text:
        return ""
    problem = Refused(
        "Give when it was acquired as a date, such as 2026-03-14, or a date and time, such "
        "as 2026-03-14T09:21.",
        field="acquired_at",
    )
    if not _ACQUIRED.fullmatch(text):
        raise problem
    try:
        moment = dt.datetime.fromisoformat(text)
    except ValueError:
        raise problem from None
    if moment.year < 1900 or moment.date() > project_date(project.time_zone).today + timedelta(
        days=1
    ):
        raise Refused(
            "That's not a day its data could have been acquired: check the date.",
            field="acquired_at",
        )
    return text


class _Stored:
    """A stored object for bounded signature and metadata reads, pinned for registrations."""

    def __init__(self, uri: str, version: str, size: int) -> None:
        self.uri, self.version, self._size = uri, version, size

    @property
    def size(self) -> int:
        return self._size

    def read(self, offset: int, length: int) -> bytes:
        if offset >= self._size or length <= 0:
            return b""
        return storage.read_range(self.uri, self.version, offset, min(length, self._size - offset))


def _recognize(name: str, media_type: str, source: acquired.Readable) -> str:
    """Verify the declaration against at most the registry's bounded signature prefix."""
    formats = registry.file_formats()
    length = min(formats.signature_bytes, source.size)
    prefix = source.read(0, length) if length else b""
    if len(prefix) != length:
        raise OSError("The store did not return the complete file prefix.")
    try:
        match = formats.recognize(name, prefix, media_type)
    except ValueError as error:
        raise Refused(str(error), field="media_type") from None
    return match.canonical if match is not None else _OCTET_STREAM


def _stated(metadata: acquired.FileMetadata) -> dict[str, Any]:
    """What the file says about where its data came from (ADR 0224), as a file keeps it."""
    facts = stated.stored(metadata.facts)
    groups = [dict(group) for group in metadata.read_groups]
    return {
        "facts": facts,
        "read_groups": groups,
        "stated_text": stated.search_text(facts, groups),
    }


def _upload_media_type(upload: Upload) -> str:
    if upload.kind not in (UploadKind.FILE, UploadKind.ARTIFACT):
        return upload.media_type
    source = _Stored(storage.uri(upload.staging_key), "", upload.size)
    return _recognize(upload.name, upload.media_type, source)


def _registration_media_type(registration: Registration) -> str:
    source = _Stored(registration.storage_uri, registration.object_version, registration.size)
    return _recognize(registration.name, registration.media_type, source)


# --- Uploading -----------------------------------------------------------------------------------


def _upload_limit(kind: UploadKind) -> int:
    if kind == UploadKind.BUNDLE:
        return int(settings.IKI_BUNDLE_MAX_BYTES)
    return int(settings.IKI_FILES_MAX_UPLOAD_BYTES)


def _scan_admission_limit() -> int | None:
    if settings.IKI_FILES_SCAN_OVERSIZE_POLICY == "refuse":
        return int(settings.IKI_FILES_SCAN_MAX_BYTES)
    return None


def upload_max_bytes() -> int:
    limit = _upload_limit(UploadKind.FILE)
    scan_limit = _scan_admission_limit()
    return min(limit, scan_limit) if scan_limit is not None else limit


def _require_scan_size(size: int, *, field: str) -> None:
    limit = _scan_admission_limit()
    if limit is not None and size > limit:
        raise Refused(
            f"This deployment scans files up to {human_size(limit)}. Ask your administrator "
            "about adding larger files.",
            field=field,
        )


def start(
    user: User,
    project: Project,
    *,
    name: str,
    media_type: str,
    size: int,
    sha256: str,
    kind: UploadKind = UploadKind.FILE,
    acquired_at: str = "",
    draft: bool = False,
    worker_upload: bool = False,
) -> Upload:
    """A new upload. Callers check the user may add files to the project."""
    name, media_type, sha256 = clean_name(name), clean_media_type(media_type), sha256.lower()
    acquired_at = clean_acquired(acquired_at, project)
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise Refused("The SHA-256 must be 64 hexadecimal digits.", field="sha256")
    limit = _upload_limit(kind)
    if size > limit:
        what = "Bundles" if kind == UploadKind.BUNDLE else "Files"
        raise Refused(f"{what} can be at most {human_size(limit)} here.", field="size")
    if kind != UploadKind.BUNDLE:
        _require_scan_size(size, field="size")
    upload = Upload(
        project=project,
        created_by=user,
        agent=log.current_agent(),
        name=name,
        media_type=media_type,
        acquired_at=acquired_at,
        size=size,
        sha256=sha256,
        kind=kind,
        draft=draft,
        worker_upload=worker_upload,
        part_size=storage.part_size_for(size),
        expires_at=timezone.now() + UPLOAD_LIFETIME,
    )
    upload.staging_key = storage.staging_key(upload.pk)
    if size == 0:
        # Nothing to send. Its hash must be the empty content's, as for any other upload.
        if sha256 != EMPTY_SHA256:
            raise Refused("An empty file's SHA-256 is e3b0c442…b855.", field="sha256")
        from iki_server.files.tasks import check_upload

        upload.media_type = _upload_media_type(upload)
        permanent = kind == UploadKind.FILE
        key = storage.blob_key(sha256) if permanent else storage.kept_key(kind, upload.pk)
        if not storage.exists(key):
            storage.put_empty(key)
        with transaction.atomic():
            if permanent:
                _blob(sha256, 0, storage.uri(key))
            upload.state = UploadState.SCANNING
            upload.save()
            check_upload.enqueue(str(upload.pk))
        return upload
    upload.multipart_id = storage.start_multipart(upload.staging_key)
    upload.save()
    return upload


def parts(
    upload: Upload, numbers: list[int] | None = None, *, workers: bool = False
) -> list[dict[str, Any]]:
    """Signed URLs for the parts still to send (or the ones asked for), with their sizes:
    for a worker, signed for the address workers reach the store at."""
    if upload.state != UploadState.PENDING:
        raise Refused("The upload isn't waiting for parts any more.")
    count = storage.part_count(upload.size, upload.part_size)
    wanted = numbers if numbers is not None else list(range(1, count + 1))
    bad = [n for n in wanted if not 1 <= n <= count]
    if bad:
        raise Refused(f"This upload has parts 1 to {count}.", field="numbers")
    chosen = sorted(set(wanted))
    urls = storage.part_urls(upload.staging_key, upload.multipart_id, chosen, workers=workers)
    return [{"number": n, "size": _part_size(upload, n, count), "url": urls[n]} for n in chosen]


def _part_size(upload: Upload, number: int, count: int) -> int:
    return upload.part_size if number < count else upload.size - upload.part_size * (count - 1)


def _require_staged(upload: Upload, error: ClientError | storage.StorageError) -> None:
    """A lost completion reply consumes the multipart ID. The unique staging
    key and size let us proceed to the ordinary hash check and scan."""
    code = (
        error.response.get("Error", {}).get("Code")
        if isinstance(error, ClientError)
        else error.code
    )
    if code != "NoSuchUpload":
        raise error
    staged = storage.head(storage.bucket(), upload.staging_key)
    if staged is None or staged["size"] != upload.size:
        raise Refused(
            "The store has no complete file of the expected size. Start a new upload."
        ) from error


def arrived_parts(upload: Upload) -> dict[int, list[tuple[int, str]]] | None:
    """Return None when the completed object is already staged."""
    try:
        return storage.uploaded_parts(upload.staging_key, upload.multipart_id)
    except (ClientError, storage.StorageError) as error:
        _require_staged(upload, error)
        return None


def _assemble(upload: Upload) -> None:
    count = storage.part_count(upload.size, upload.part_size)
    arrived = arrived_parts(upload)
    if arrived is None:
        return
    missing = [n for n in range(1, count + 1) if n not in arrived]
    if missing:
        raise Refused(f"Some parts haven't arrived yet: {_numbers(missing)}.")
    etags: dict[int, str] = {}
    for n in range(1, count + 1):
        needed = _part_size(upload, n, count)
        etag = next((e for size, e in arrived[n] if size == needed), None)
        if etag is not None:
            etags[n] = etag
    wrong = [n for n in range(1, count + 1) if n not in etags]
    if wrong:
        raise Refused(
            f"Some parts aren't the size this upload needs: {_numbers(wrong)}. Send them again."
        )
    try:
        storage.complete_multipart(upload.staging_key, upload.multipart_id, etags)
    except (ClientError, storage.StorageError) as error:
        _require_staged(upload, error)


def complete(upload: Upload) -> Upload:
    """Assembles the parts once all have arrived, and has a task check the bytes."""
    with transaction.atomic():
        locked = Upload.objects.select_for_update().get(pk=upload.pk)
        if locked.state != UploadState.PENDING:
            return locked
        _assemble(locked)
        locked.state = UploadState.CHECKING
        locked.save(update_fields=["state"])
        from iki_server.files.tasks import check_upload

        # Queued in the same transaction: the check exists exactly when the state does.
        check_upload.enqueue(str(locked.pk))
    return locked


def cancel(upload: Upload) -> Upload:
    with transaction.atomic():
        locked = Upload.objects.select_for_update().get(pk=upload.pk)
        if locked.state not in (UploadState.PENDING, UploadState.CHECKING, UploadState.SCANNING):
            return locked
        if locked.state == UploadState.PENDING:
            storage.abort_multipart(locked.staging_key, locked.multipart_id)
            # Completion may have reached storage before its reply was lost.
            if storage.exists(locked.staging_key):
                storage.delete(locked.staging_key)
        else:
            storage.delete(locked.staging_key)
            if locked.kind != UploadKind.FILE:
                storage.delete_for_good(storage.kept_key(locked.kind, locked.pk))
        _end(locked, UploadState.CANCELLED)
    return locked


@contextmanager
def _scan_lock(source: Blob | Upload) -> Iterator[None]:
    """At most one scan streams a source at a time, without a database transaction."""
    lock = f"iki.scan:{source._meta.db_table}:{source.pk}"
    with fence.try_background(lock) as acquired:
        if not acquired:
            from iki_server.tasks.backend import Retry

            raise Retry("Another task is scanning this object.")
        yield


def _pinned_source(blob: Blob) -> bool:
    """Whether the configured store can read this recorded, immutable object location."""
    # Cloud Storage also reads its records from the S3-compatible API (ADR 0109).
    google = storage.scheme() == "gs"
    schemes = ("gs://", "s3://") if google else ("s3://",)
    version = blob.object_version
    bucket, key = storage.split_uri(blob.storage_uri)
    # Approving the prefix applies to registration; earlier pinned records remain
    # available after the reader's administrator removes it from the allowlist.
    return (
        version.strip() not in ("", "null")
        and (not google or (version.isascii() and version.isdecimal()))
        and blob.storage_uri.startswith(schemes)
        and bool(bucket and key)
        and not key.endswith("/")
        and ".." not in key.split("/")
    )


def scan_source(source: Blob | Upload) -> scan_state.ScanStatus:
    """Scan a verified immutable object or re-evaluate its earlier size decision."""
    status = scan_state.status_for(source)
    if not scan_state.needs_scan(status):
        return status
    with _scan_lock(source):
        status = scan_state.status_for(source)
        if not scan_state.needs_scan(status):
            return status
        if isinstance(source, Blob):
            uri, version = source.storage_uri, source.object_version
            if source.registered_external and not _pinned_source(source):
                return scan_state.record_result(
                    source,
                    state="not_scanned",
                    scanner=settings.IKI_FILES_SCANNER,
                    reason="unsupported_source",
                    supersedes_id=status.decision_id,
                )
        else:
            uri, version = storage.uri(storage.kept_key(source.kind, source.pk)), ""
        result = scanner.scan_object(
            storage_uri=uri, version=version, sha256=source.sha256, size=source.size
        )
        with transaction.atomic():
            decision = scan_state.record_result(
                source,
                state=result.status,
                scanner=result.scanner,
                signature_version=result.signature_version,
                reason=result.reason,
                allow_unscanned=result.allow_unscanned,
                supersedes_id=status.decision_id,
            )
            if isinstance(source, Upload) and source.state == UploadState.READY and decision.usable:
                scan_released(source)
        return decision


def check(upload_id: str) -> str:
    """Verify staged bytes, then send a bundle to its reader or scan an ordinary upload."""
    upload = Upload.objects.filter(pk=upload_id).first()
    if upload is None or upload.state not in (UploadState.CHECKING, UploadState.SCANNING):
        return "nothing to check"
    if upload.state == UploadState.CHECKING:
        # Concurrent deliveries may have read the same state. Only one verifies and
        # promotes the bytes; a late delivery must never resurrect an expired artifact.
        with _scan_lock(upload):
            if Upload.objects.filter(pk=upload.pk, state=UploadState.CHECKING).exists():
                _verify(upload)
        upload.refresh_from_db()
        if upload.state == UploadState.FAILED:
            return "mismatch"
    if upload.state != UploadState.SCANNING:
        return str(upload.state)
    source = (
        Blob.objects.get(sha256=upload.sha256, registered_external=False)
        if upload.kind == UploadKind.FILE
        else upload
    )
    # A bundle is private input to the signed reader. Its files go through scan_source
    # individually in prepare_files, including archives brought in as ordinary files.
    facts = None
    if upload.kind != UploadKind.BUNDLE:
        status = scan_source(source)
        # Only a permitted object's format may be parsed. A held file keeps just the
        # acquisition information supplied by its uploader.
        if isinstance(source, Blob):
            facts = _file_facts(upload, source, status)
    with transaction.atomic():
        locked = Upload.objects.select_for_update().get(pk=upload.pk)
        if locked.state != UploadState.SCANNING:
            return str(locked.state)
        if isinstance(source, Blob) and facts is not None:
            _add_file(locked, source, facts)
        _end(locked, UploadState.READY)
        if locked.kind == UploadKind.BUNDLE:
            from iki_server.bundles import imports

            imports.uploaded(locked)
    return "ready"


def _verify(upload: Upload) -> None:
    sha256, size = storage.digest(upload.staging_key)
    if (sha256, size) != (upload.sha256, upload.size):
        what = "size" if size != upload.size else "SHA-256"
        logger.warning("upload_mismatch", upload=str(upload.pk), expected=upload.sha256, got=sha256)
        _fail_upload(
            upload,
            f"The bytes that arrived don't match the {what} you sent, so they weren't kept. "
            "Upload the file again.",
        )
        return
    _finish(upload, sha256, size)


def _fail_upload(upload: Upload, reason: str) -> None:
    with transaction.atomic():
        locked = Upload.objects.select_for_update().get(pk=upload.pk)
        if locked.state == UploadState.CHECKING:
            locked.error = reason
            _end(locked, UploadState.FAILED)


def _finish(upload: Upload, sha256: str, size: int) -> None:
    """Keep the verified input and move it to scanning. A stale finisher copies nothing."""
    if not Upload.objects.filter(pk=upload.pk, state=UploadState.CHECKING).exists():
        return
    try:
        media_type = _upload_media_type(upload)
    except Refused as error:
        _fail_upload(upload, str(error))
        return
    permanent = upload.kind == UploadKind.FILE
    key = storage.blob_key(sha256) if permanent else storage.kept_key(upload.kind, upload.pk)
    # A retry can reuse the verified copy. The staged input stays until _end's cleanup
    # task sees a committed finish, even if an enclosing transaction rolls back.
    if not storage.exists(key):
        storage.copy(upload.staging_key, key)
    with transaction.atomic():
        locked = Upload.objects.select_for_update().get(pk=upload.pk)
        if locked.state == UploadState.CHECKING:
            if permanent:
                _blob(sha256, size, storage.uri(key))
            locked.media_type = media_type
            locked.state = UploadState.SCANNING
            locked.save(update_fields=["media_type", "state"])
        elif not permanent and locked.state in (UploadState.CANCELLED, UploadState.EXPIRED):
            # Its cancellation may have deleted the object while our copy was in flight.
            storage.delete_for_good(key)


class _FileFacts(NamedTuple):
    """When a file's data was acquired, and what it states about itself (ADR 0224)."""

    acquired_on: dt.date | None
    acquired_at: str
    acquired_from: str
    stated: dict[str, Any]


def _file_facts(
    added: Registration | Upload, blob: Blob, status: scan_state.ScanStatus
) -> _FileFacts:
    """The format's own date wins, followed by the date given when the file was added. Only
    a permitted object's bytes are parsed: a held file keeps just what its uploader gave."""
    metadata = acquired.FileMetadata()
    if status.usable and blob.size:
        fmt = registry.file_formats().by_media_type(added.media_type)
        if fmt is not None and fmt.reader is not None:
            source = _Stored(blob.storage_uri, blob.object_version, blob.size)
            metadata = acquired.read_metadata(fmt.reader, source)
    if metadata.acquired is not None:
        found = metadata.acquired
        return _FileFacts(found.on, found.at, found.source, _stated(metadata))
    given = added.acquired_at
    on = dt.date.fromisoformat(given[:10]) if given else None
    return _FileFacts(on, given, GIVEN if given else "", _stated(metadata))


def _add_file(upload: Upload, blob: Blob, read: _FileFacts) -> None:
    file = File.objects.create(
        blob=blob,
        name=upload.name,
        media_type=upload.media_type,
        project_id=upload.project_id,
        created_by_id=upload.created_by_id,
        agent_id=upload.agent_id,
        acquired_on=read.acquired_on,
        acquired_at=read.acquired_at,
        acquired_from=read.acquired_from,
        **read.stated,
    )
    upload.file = file
    # A run's worker uploaded it: the run made it (ADR 0177).
    from iki_server.runs import triggers
    from iki_server.runs.models import RunFile, RunFileRole, RunUpload

    made = RunUpload.objects.filter(upload=upload).values_list("run_id", flat=True).first()
    if made is not None:
        RunFile.objects.create(run_id=made, file=file, role=RunFileRole.MADE)
    if upload.worker_upload:
        from iki_server.files import instrument_collection

        instrument_collection.finish(file, upload)
    if made is None:
        triggers.file_added(file)
    with log.via("run") if made is not None else nullcontext():
        log.record(
            "file.added",
            actor=upload.created_by,
            agent=upload.agent,
            target=file,
            project=upload.project,
            data={"sha256": blob.sha256, "size": blob.size, "media_type": file.media_type},
        )


def scan_released(source: Upload) -> None:
    """Resume a held archive that was waiting to be opened. Called in the release transaction."""
    if source.kind == UploadKind.BUNDLE:
        from iki_server.bundles import imports

        locked = Upload.objects.select_for_update().get(pk=source.pk)
        if locked.state == UploadState.READY:
            imports.uploaded(locked)


def add_written(
    path: Any,  # noqa: ANN401 - a Path
    *,
    name: str,
    media_type: str,
    project: Project,
    user: User,
    sha256: str,
    agent: Any = None,  # noqa: ANN401 - an Agent
) -> File:
    """A file Iki wrote itself, for ``user`` (a spreadsheet's rows as it read them, for the
    run that imports them, ADR 0178): stored once per content as an upload's bytes are, and
    audited as adding one is. ``sha256`` is what Iki worked out as it wrote it. Call outside
    a transaction: storing it may take a while."""
    size = path.stat().st_size
    key = storage.blob_key(sha256)
    if not storage.exists(key):
        storage.upload_file(path, key, "application/octet-stream")
    blob = _blob(sha256, size, storage.uri(key))
    scan_source(blob)
    with transaction.atomic():
        file = File.objects.create(
            blob=blob,
            name=clean_name(name),
            media_type=clean_media_type(media_type),
            project=project,
            created_by=user,
            agent=agent,
        )
        log.record(
            "file.added",
            actor=user,
            agent=agent,
            target=file,
            project=project,
            data={"sha256": sha256, "size": size, "media_type": file.media_type, "by": "iki"},
        )
    return file


def _blob(sha256: str, size: int, uri: str) -> Blob:
    try:
        with transaction.atomic():
            blob, _ = Blob.objects.get_or_create(
                sha256=sha256,
                registered_external=False,
                defaults={"size": size, "storage_uri": uri},
            )
    except IntegrityError:  # someone else stored the same content just now
        blob = Blob.objects.get(sha256=sha256, registered_external=False)
    return blob


def _end(upload: Upload, state: UploadState) -> None:
    upload.state = state
    upload.finished_at = timezone.now()
    upload.save(update_fields=["state", "finished_at", "error", "file", "media_type"])
    if state in (UploadState.READY, UploadState.FAILED):
        from iki_server.files.tasks import discard_staging

        # The runner sees this deletion only after the enclosing transaction commits.
        # A rolled-back finish can read its input again, even if the final copy exists.
        discard_staging.enqueue(str(upload.pk))
    if upload.kind != UploadKind.FILE:
        return  # a worker's, for a run: the run's page says how it went
    # Postgres delivers it when the transaction commits.
    realtime.publish(
        upload.created_by_id,
        "upload.finished",
        {"upload": str(upload.pk), "state": str(state), "project": str(upload.project_id)},
    )


def expire(*, cleanup: Cleanup | None = None) -> int:
    """Cancels uploads left unfinished past their time. Returns how many."""
    stale = Upload.objects.filter(
        state__in=[UploadState.PENDING, UploadState.CHECKING], expires_at__lt=timezone.now()
    )

    @transaction.atomic
    def expire_one(pk: UUID) -> bool:
        locked = stale.select_for_update(skip_locked=True).filter(pk=pk).first()
        if locked is None:
            return False
        delete_kept = locked.state == UploadState.CHECKING and locked.kind != UploadKind.FILE
        locked.error = "It wasn't finished in time."
        _end(locked, UploadState.EXPIRED)
        if locked.multipart_id:
            storage.abort_multipart(locked.staging_key, locked.multipart_id)
        if storage.exists(locked.staging_key):
            storage.delete(locked.staging_key)
        if delete_kept:
            storage.delete_for_good(storage.kept_key(locked.kind, locked.pk))
        return True

    candidates = stale.order_by("pk").values_list("project_id", "pk")
    return (cleanup or Cleanup()).singles("upload", candidates, expire_one)


# --- Registering in place ------------------------------------------------------------------------
# Files already in an approved bucket (a lab's instrument output, say) are
# registered where they are, pinned to one version of their object, rather
# than copied. Iki still reads the bytes once, to learn their SHA-256.

#: Registrations still being read after this long fail, so nobody waits forever.
REGISTRATION_LIFETIME = timedelta(hours=24)


class Location(NamedTuple):
    """An approved place to register files from, and whom it serves (ADR 0401): the
    projects it lists, and every project of the teams it lists, except that a team some
    of whose projects it lists gets only those."""

    uri: str
    teams: tuple[str, ...]
    projects: tuple[str, ...]

    def served(self, projects: QuerySet[Project]) -> QuerySet[Project]:
        """Those of `projects` that may register files from here."""
        narrowed = Project.objects.filter(slug__in=self.projects).values("team_id")
        return projects.filter(
            Q(slug__in=self.projects) | (Q(team__slug__in=self.teams) & ~Q(team_id__in=narrowed))
        )

    def serves(self, project: Project) -> bool:
        return self.served(Project.objects.filter(pk=project.pk)).exists()


def locations() -> list[Location]:
    """Where files may be registered, and for whom (see settings)."""
    return [
        Location(entry["uri"], tuple(entry.get("teams", ())), tuple(entry.get("projects", ())))
        for entry in settings.IKI_FILES_REGISTER_LOCATIONS
    ]


def _own_bucket(uri: str) -> bool:
    """Whether `uri` is in Iki's own files bucket, by its name or an alias of it."""
    named = uri.partition("://")[2].partition("/")[0]
    aliases = settings.IKI_FILES_BUCKET_ALIASES
    return bool(
        {named, storage.split_uri(uri)[0]}
        & {settings.IKI_FILES_BUCKET, *aliases, *aliases.values()}
    )


def registration_location(uri: str, project: Project) -> tuple[str, str]:
    """The bucket and key of an object `project` may register. Whether or not the object
    exists, a location that doesn't serve the project gets the same answer."""
    bucket_name, key = storage.split_uri(uri)
    scheme = storage.scheme()
    if not uri.startswith(f"{scheme}://") or not bucket_name or not key or key.endswith("/"):
        raise Refused(f"Name an object, such as {scheme}://lab-data/runs/plate-7.csv.", field="uri")
    places = [place.uri for place in locations() if place.serves(project)]
    if (
        ".." in key.split("/")
        or _own_bucket(uri)
        or not any(uri.startswith(place) for place in places)
    ):
        raise Refused(
            f"Files can be registered in {project.name} only from the locations your "
            f"administrators approved for it ({', '.join(places) or 'none are set up'}). "
            "Upload this file instead, or ask them to add its location.",
            field="uri",
        )
    return bucket_name, key


def registration_object(
    uri: str, version: str, project: Project, *, for_copy: bool = False
) -> dict[str, Any]:
    """Resolve an object `project` may register to an immutable version and its storage
    metadata."""
    bucket_name, key = registration_location(uri, project)
    versioned = storage.versioned(bucket_name)
    if not versioned and not for_copy:
        raise Refused(
            f"Bucket {bucket_name} doesn't keep versions, so this file could change after "
            "it's registered. Turn on versioning for the bucket, or upload the file instead.",
            field="uri",
        )
    found = storage.head(bucket_name, key, version)
    if found is None:
        what = f"version {version} of {uri}" if version else uri
        raise Refused(f"There's no object at {what}.", field="version" if version else "uri")
    pinned = found["version"]
    if pinned in ("", "null") and not for_copy:
        raise Refused(
            "This object was stored before the bucket kept versions, so it could still be "
            "overwritten. Copy it onto itself to give it a version, then register it.",
            field="uri",
        )
    if version and pinned != version:
        raise Refused(
            "The object store returned a different version from the one requested.", field="version"
        )
    if for_copy and pinned in ("", "null") and not found.get("etag"):
        raise Refused(
            "The object store didn't return a version or ETag for this copy.", field="uri"
        )
    return found


def _registration_recovery(uri: str, version: str, *, for_copy: bool) -> tuple[str, str]:
    if for_copy:
        return "copied", ""
    days = settings.IKI_RECOVERY_WINDOW_DAYS
    if days == 0:
        return "", ""
    bucket_name, key = storage.split_uri(uri)
    until = storage.locked_until(bucket_name, key, version)
    if until is not None and until >= timezone.now() + timedelta(days=days):
        return "locked", ""
    warning = f"The object version has no verified lock covering the next {days} days."
    if settings.IKI_FILES_REGISTRATION_POLICY == "refuse":
        raise Refused(warning + " Upload a copy into Iki instead.", field="uri")
    return "warned", warning


def register(
    user: User,
    project: Project,
    *,
    uri: str,
    version: str = "",
    name: str = "",
    media_type: str = "",
    acquired_at: str = "",
    expected_sha256: str = "",
    expected_size: int | None = None,
) -> Registration:
    """Registers one version of an object. Callers check the user may add files to the project.

    Without a ``version``, the object's current version is pinned.
    """
    uri = uri.strip()
    acquired_at = clean_acquired(acquired_at, project)
    for_copy = settings.IKI_FILES_REGISTRATION_POLICY == "copy"
    found = registration_object(uri, version.strip(), project, for_copy=for_copy)
    _require_scan_size(found["size"], field="uri")
    pinned = found["version"]
    recovery, warning = _registration_recovery(uri, pinned, for_copy=for_copy)
    if expected_size is not None and expected_size != found["size"]:
        raise Refused("The pinned object has a different size from the instrument file.")
    _, key = storage.split_uri(uri)
    name = clean_name(name or key.rsplit("/", 1)[-1])
    if media_type:
        media_type = clean_media_type(media_type)
    else:
        try:
            media_type = clean_media_type(found["media_type"])
        except Refused:
            media_type = "application/octet-stream"
    with transaction.atomic():
        registration = Registration.objects.create(
            project=project,
            created_by=user,
            agent=log.current_agent(),
            name=name,
            media_type=media_type,
            acquired_at=acquired_at,
            storage_uri=uri,
            object_version=pinned,
            source_etag=found.get("etag", "") if for_copy else "",
            recovery=recovery,
            recovery_warning=warning,
            expected_sha256=expected_sha256,
            size=found["size"],
            expires_at=timezone.now() + REGISTRATION_LIFETIME,
        )
        blob = (
            None
            if for_copy
            else Blob.objects.filter(
                registered_external=True, storage_uri=uri, object_version=pinned
            ).first()
        )
        if blob is not None:
            if expected_sha256 and blob.sha256 != expected_sha256:
                raise Refused("The pinned object has a different SHA-256 from the instrument file.")
            # A known version saves a hash/scan, but each alias has its own declaration.
            registration.media_type = _registration_media_type(registration)
            status = scan_state.status_for(blob)
            if not scan_state.needs_scan(status):
                _registered(registration, blob, _file_facts(registration, blob, status))
                return registration
            registration.state = RegistrationState.SCANNING
            registration.save(update_fields=["state", "media_type"])
        from iki_server.files.tasks import check_registration

        check_registration.enqueue(str(registration.pk))
    return registration


def check_registration(registration_id: str) -> str:
    """Verify the pinned version, then scan it before parsing acquisition information."""
    registration = Registration.objects.filter(pk=registration_id).first()
    if registration is None or registration.state not in (
        RegistrationState.CHECKING,
        RegistrationState.SCANNING,
    ):
        return "nothing to check"
    identity = {
        "storage_uri": registration.storage_uri,
        "object_version": registration.object_version,
    }
    if registration.state == RegistrationState.CHECKING:
        try:
            blob = _verify_registration(registration, identity)
        except Refused as error:
            with transaction.atomic():
                locked = Registration.objects.select_for_update().get(pk=registration.pk)
                if locked.state == RegistrationState.CHECKING:
                    locked.error = str(error)
                    _end_registration(locked, RegistrationState.FAILED)
            return "mismatch"
        with transaction.atomic():
            locked = Registration.objects.select_for_update().get(pk=registration.pk)
            if locked.state != RegistrationState.CHECKING:
                return str(locked.state)
            locked.checked_blob = blob
            locked.media_type = registration.media_type
            locked.state = RegistrationState.SCANNING
            locked.save(update_fields=["state", "media_type", "checked_blob"])
    else:
        blob = registration.checked_blob or Blob.objects.get(registered_external=True, **identity)
    status = scan_source(blob)
    facts = _file_facts(registration, blob, status)
    with transaction.atomic():
        locked = Registration.objects.select_for_update().get(pk=registration.pk)
        if locked.state != RegistrationState.SCANNING:
            return str(locked.state)
        _registered(locked, blob, facts)
    return "ready"


def _verify_registration(registration: Registration, identity: dict[str, str]) -> Blob:
    """Use the same staged, content-addressed storage and scanner as ordinary uploads."""
    if registration.recovery != "copied":
        bucket_name, key = storage.split_uri(registration.storage_uri)
        sha256, size = storage.digest_object(bucket_name, key, registration.object_version)
        _check_registration_digest(registration, sha256, size)
        registration.media_type = _registration_media_type(registration)
        blob, _ = Blob.objects.get_or_create(
            registered_external=True, **identity, defaults={"sha256": sha256, "size": size}
        )
        return blob

    staged = storage.staging_key(uuid4())
    try:
        storage.stage_registration(
            registration.storage_uri, registration.object_version, registration.source_etag, staged
        )
    except (ClientError, storage.StorageError) as error:
        code = (
            error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if isinstance(error, ClientError)
            else error.status
        )
        if code in (404, 412):
            raise Refused(
                "The original object changed or disappeared before Iki could copy it."
            ) from error
        raise
    try:
        sha256, size = storage.digest(staged)
        _check_registration_digest(registration, sha256, size)
        registration.media_type = _recognize(
            registration.name, registration.media_type, _Stored(storage.uri(staged), "", size)
        )
        key = storage.blob_key(sha256)
        if not storage.exists(key):
            storage.copy(staged, key)
        return _blob(sha256, size, storage.uri(key))
    finally:
        storage.delete(staged)


def _check_registration_digest(registration: Registration, sha256: str, size: int) -> None:
    if registration.expected_sha256 and sha256 != registration.expected_sha256:
        raise Refused("The pinned object has a different SHA-256 from the instrument file.")
    if size != registration.size:
        raise Refused("The object's size changed while Iki read it, so it wasn't registered.")


def _registered(registration: Registration, blob: Blob, read: _FileFacts) -> None:
    from iki_server.runs import triggers

    file = File.objects.create(
        blob=blob,
        name=registration.name,
        media_type=registration.media_type,
        project_id=registration.project_id,
        created_by_id=registration.created_by_id,
        agent_id=registration.agent_id,
        acquired_on=read.acquired_on,
        acquired_at=read.acquired_at,
        acquired_from=read.acquired_from,
        **read.stated,
    )
    registration.file = file
    if registration.expected_sha256:
        from iki_server.files import instrument_collection

        instrument_collection.finish(file, registration)
    _end_registration(registration, RegistrationState.READY)
    triggers.file_added(file)
    log.record(
        "file.registered",
        actor=registration.created_by,
        agent=registration.agent,
        target=file,
        project=registration.project,
        data={
            "uri": registration.storage_uri,
            "version": registration.object_version,
            "sha256": blob.sha256,
            "size": blob.size,
            "media_type": file.media_type,
            "recovery": registration.recovery,
            "recovery_warning": registration.recovery_warning,
        },
    )


def _end_registration(registration: Registration, state: RegistrationState) -> None:
    registration.state = state
    registration.finished_at = timezone.now()
    registration.save(update_fields=["state", "finished_at", "error", "file", "media_type"])
    realtime.publish(
        registration.created_by_id,
        "registration.finished",
        {
            "registration": str(registration.pk),
            "state": str(state),
            "project": str(registration.project_id),
        },
    )


def expire_registrations() -> int:
    """Fails registrations still being read past their time. Returns how many."""
    stale = Registration.objects.filter(
        state=RegistrationState.CHECKING, expires_at__lt=timezone.now()
    )
    count = 0
    for registration in stale:
        with transaction.atomic():
            locked = (
                Registration.objects.select_for_update(skip_locked=True)
                .filter(pk=registration.pk, state=RegistrationState.CHECKING)
                .first()
            )
            if locked is None:
                continue
            locked.error = "Iki couldn't read the object in time. Register it again."
            _end_registration(locked, RegistrationState.FAILED)
            count += 1
    return count


# --- Reading -------------------------------------------------------------------------------------


def readable(user: Any) -> QuerySet[File]:  # noqa: ANN401 - User or AnonymousUser
    """Files the user can read (see :func:`iki_server.entities.access.readable_files`)."""
    return access.readable_files(user)


def _numbers(numbers: list[int]) -> str:
    shown = ", ".join(str(n) for n in numbers[:10])
    return shown + (f" and {len(numbers) - 10} more" if len(numbers) > 10 else "")

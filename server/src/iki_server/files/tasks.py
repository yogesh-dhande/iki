"""Reading files in the background: hashing a large file takes a while."""

from django.db.models import QuerySet

from iki_server.files import services, storage
from iki_server.files.models import Blob, Registration, Upload, UploadState
from iki_server.tasks import task

#: Checking or scanning a file from this size on is a long task: about 40 seconds of work
#: on four fast cores (the installer's least), so about a minute on slower ones. Measured
#: 2026-12-21 on an EPYC 9B14: clamd scans 28 MiB/s (random bytes) to 45 (CSV), hashing
#: reads 1,250 from a store beside it, and the store's own copy runs at 630.
LARGE_FILE = 1024 * 1024 * 1024


def _large(files: QuerySet[Upload] | QuerySet[Registration] | QuerySet[Blob], pk: str) -> bool:
    return files.filter(pk=pk, size__gte=LARGE_FILE).exists()


def large_upload(upload_id: str) -> bool:
    """An upload's size is what its client said, but it's checked against the store's own
    before anything is enqueued (:func:`.services.complete`)."""
    return _large(Upload.objects.all(), upload_id)


def large_registration(registration_id: str) -> bool:
    """A registration's size is what the store said of the object."""
    return _large(Registration.objects.all(), registration_id)


def large_blob(blob_id: str) -> bool:
    return _large(Blob.objects.all(), blob_id)


@task(max_attempts=5, long=large_upload)
def check_upload(upload_id: str) -> str:
    """Safe to run twice: an upload that's no longer being checked is left alone."""
    return services.check(upload_id)


@task(max_attempts=5)
def discard_staging(upload_id: str) -> None:
    """Release the staged input of a committed check, retrying transient storage failures."""
    key = (
        Upload.objects.filter(pk=upload_id, state__in=(UploadState.READY, UploadState.FAILED))
        .values_list("staging_key", flat=True)
        .first()
    )
    if key is not None:
        storage.delete(key)


@task(max_attempts=5, long=large_registration)
def check_registration(registration_id: str) -> str:
    """Safe to run twice: a registration that's no longer being checked is left alone."""
    return services.check_registration(registration_id)

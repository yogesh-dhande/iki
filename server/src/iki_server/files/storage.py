"""Object storage: the bucket Iki keeps files in, and signed URLs for reaching it.

The store is S3 (or an S3-compatible store), through boto3, or Google Cloud Storage
through its own APIs (:mod:`iki_server.files.gcs`, ADR 0109), as ``IKI_FILES_BACKEND``
says. The functions marked :func:`_backend` here are what each store does its own way;
on Cloud Storage they call the function of the same name there.

Iki talks to the store with its own credentials. People and workers never
get credentials: they get URLs signed for one object and one operation, that
expire. The keys under ``blobs/`` hold checked content. Only the server
writes them, after it has checked the bytes, so a signed URL never names
one for writing.
"""

from __future__ import annotations

import functools
import hashlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from enum import StrEnum
from functools import cache
from time import monotonic
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlsplit
from uuid import UUID

import boto3
from botocore import exceptions as s3_errors
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client
    from types_boto3_s3.type_defs import CopySourceTypeDef

#: How long a signed URL works. Uploads ask for more as they go.
UPLOAD_URL_SECONDS = 3600
DOWNLOAD_URL_SECONDS = 300
#: S3's limits: parts of at least 5 MiB (but the last), and at most 10,000 of them.
MIN_PART_SIZE = 5 * 1024**2
MAX_PARTS = 10_000
DEFAULT_PART_SIZE = 64 * 1024**2
READ_CHUNK = 8 * 1024**2


class StorageError(Exception):
    """Cloud Storage, or IAM, refused or failed a request (S3's are botocore's own)."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"Cloud Storage said {status} {code}: {message}"[:1000])
        self.status = status
        self.code = code


class NotConfigured(Exception):  # noqa: N818 - reads as "storage is not configured"
    def __init__(self) -> None:
        super().__init__("File storage isn’t set up: your administrator sets IKI_FILES_BUCKET.")


def _gcs() -> bool:
    return bool(settings.IKI_FILES_BACKEND == "gcs")


def _backend[**P, R](s3: Callable[P, R]) -> Callable[P, R]:
    """What a store does its own way: S3's here, Cloud Storage's in :mod:`gcs`, by name."""

    @functools.wraps(s3)
    def either(*args: P.args, **kwargs: P.kwargs) -> R:
        if _gcs():
            from iki_server.files import gcs

            try:
                return cast("R", gcs.FUNCTIONS[s3.__name__](*args, **kwargs))
            except gcs.ERRORS as error:
                raise gcs.error_from(error) from error
        return s3(*args, **kwargs)

    return either


def configured() -> bool:
    return bool(settings.IKI_FILES_BUCKET)


def bucket() -> str:
    if not configured():
        raise NotConfigured
    return str(settings.IKI_FILES_BUCKET)


class Root(StrEnum):
    """The prefixes Iki owns inside its part of a possibly shared bucket."""

    UPLOADS = "uploads"
    BLOBS = "blobs"
    ARTIFACTS = "artifacts"
    CHECKPOINTS = "checkpoints"
    IMPORTS = "imports"
    SPREADSHEETS = "spreadsheets"
    BUNDLES = "bundles"
    RECORD_EXPORTS = "record-exports"
    RECOVERY_RECEIPTS = "recovery-receipts"


def _key(root: Root, *parts: str) -> str:
    prefix = settings.IKI_FILES_PREFIX
    return "/".join([prefix, root, *parts] if prefix else [root, *parts])


def multipart_prefixes() -> list[str]:
    """Every root except staging, which already has its own shorter deadline."""
    return [_key(root, "") for root in Root if root != Root.UPLOADS]


def recovery_receipt_prefix() -> str:
    return _key(Root.RECOVERY_RECEIPTS) + "/"


def recovery_receipt_key(
    kind: str, object_id: UUID, result: str, job_id: UUID | None = None
) -> str:
    job = (str(job_id),) if job_id is not None else ()
    return _key(Root.RECOVERY_RECEIPTS, kind, *job, str(object_id), result)


@_backend
def put_recovery_receipt(key: str, document: bytes) -> None:
    s3 = _bucket_client(single_attempt=True)
    try:
        s3.put_object(
            Bucket=bucket(),
            Key=key,
            Body=document,
            ContentType="application/json",
            IfNoneMatch="*",
        )
    except s3.exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") != "PreconditionFailed":
            raise


@_backend
def recovery_receipts() -> Iterator[tuple[str, datetime]]:
    pages = (
        client()
        .get_paginator("list_objects_v2")
        .paginate(Bucket=bucket(), Prefix=recovery_receipt_prefix())
    )
    for page in pages:
        for item in page.get("Contents", []):
            yield item["Key"], item["LastModified"]


def staging_key(upload_id: Any) -> str:  # noqa: ANN401 - a UUID
    return _key(Root.UPLOADS, str(upload_id))


def blob_key(sha256: str) -> str:
    return _key(Root.BLOBS, "sha256", sha256[:2], sha256)


def artifact_key(upload_id: Any) -> str:  # noqa: ANN401 - a UUID
    """Where a run's artifact is kept (ADR 0068): its own key, never shared, so deleting it
    when its retention ends deletes nothing else."""
    return _key(Root.ARTIFACTS, str(upload_id))


def checkpoint_key(upload_id: Any) -> str:  # noqa: ANN401 - a UUID
    """Where a run's checkpoint is kept (ADR 0069): its own key, deleted when the run ends."""
    return _key(Root.CHECKPOINTS, str(upload_id))


def imported_key(upload_id: Any) -> str:  # noqa: ANN401 - a UUID
    """Where a bundle uploaded to import is kept (ADR 0096), until it's applied or discarded."""
    return _key(Root.IMPORTS, f"{upload_id}.tar.gz")


def kept_key(kind: str, upload_id: Any) -> str:  # noqa: ANN401 - a UUID
    """Where an upload that isn't a file keeps its bytes, by its kind."""
    if kind == "checkpoint":
        return checkpoint_key(upload_id)
    if kind == "bundle":
        return imported_key(upload_id)
    return artifact_key(upload_id)


def spreadsheet_key(import_id: Any, round_: int) -> str:  # noqa: ANN401 - a UUID
    """A draft's header index (round zero), then each preview's rows (ADR 0434)."""
    if round_ == 0:
        return _key(Root.SPREADSHEETS, f"{import_id}.headers")
    return _key(Root.SPREADSHEETS, f"{import_id}.{round_}.ndjson")


def bundle_key(export_id: Any) -> str:  # noqa: ANN401 - a UUID
    """Where an export's archive is kept until it expires (ADR 0096)."""
    return _key(Root.BUNDLES, f"{export_id}.tar.gz")


def record_export_key(export_id: Any) -> str:  # noqa: ANN401 - a UUID
    """Where many records' file is kept until it expires (ADR 0229)."""
    return _key(Root.RECORD_EXPORTS, str(export_id))


def scheme() -> str:
    """What the URIs of stored files start with: ``s3`` or, on Cloud Storage, ``gs``."""
    return "gs" if _gcs() else "s3"


def uri(key: str) -> str:
    return f"{scheme()}://{bucket()}/{key}"


CLEANUP_ERRORS = (StorageError, NotConfigured, BotoCoreError, ClientError, OSError)


def timed_out(error: Exception) -> bool:
    """The store did not answer while connecting or transferring a part."""
    return isinstance(
        error, (TimeoutError, s3_errors.ReadTimeoutError, s3_errors.ConnectTimeoutError)
    ) or (isinstance(error, StorageError) and error.code == "unreachable")


def store_unavailable(error: Exception) -> bool:
    """Only count connection failures, timeouts, throttling and server errors."""
    if isinstance(error, ClientError):
        if error.response.get("Error", {}).get("Code") == "RequestTimeout":
            return True
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    elif isinstance(error, StorageError):
        # GCS has no HTTP status when the connection itself failed.
        if error.status == 0:
            return error.code in {
                "unreachable",
                "ConnectionError",
                "Timeout",
                "ReadTimeout",
                "ConnectTimeout",
                "TransportError",
            }
        status = error.status
    else:
        return isinstance(
            error,
            (
                ConnectionError,
                TimeoutError,
                s3_errors.ConnectionError,
                s3_errors.ConnectionClosedError,
                s3_errors.ReadTimeoutError,
            ),
        )
    return status in (408, 429) or (status is not None and 500 <= status < 600)


# A hold can be waiting for the current cleanup transaction. All its deletes
# share one budget, including staging objects, versions and multipart aborts.
_CLEANUP_SECONDS = 3.0
#: Receipts and cleanup can hold database locks while the store answers.
SHORT_TIMEOUT = 1.0
_cleanup_deadline: ContextVar[float | None] = ContextVar("cleanup_deadline", default=None)


@contextmanager
def cleanup_window() -> Iterator[None]:
    token = _cleanup_deadline.set(monotonic() + _CLEANUP_SECONDS)
    try:
        yield
    finally:
        _cleanup_deadline.reset(token)


def cleanup_timeout() -> float | None:
    """Limit individual store requests and stop starting them when the batch is out of time."""
    deadline = _cleanup_deadline.get()
    if deadline is None:
        return None
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Storage cleanup took too long.")
    return min(remaining, SHORT_TIMEOUT)


def _client(endpoint: str, region: str = "", *, single_attempt: bool = False) -> S3Client:
    config = Config(
        signature_version="s3v4",
        # S3-compatible stores are reached by path; AWS by the bucket's own host name.
        s3={"addressing_style": "path" if endpoint else "virtual"},
        retries={"mode": "standard", "max_attempts": 5},
    )
    if single_attempt:
        config = config.merge(
            Config(
                connect_timeout=SHORT_TIMEOUT,
                read_timeout=SHORT_TIMEOUT,
                retries={"total_max_attempts": 1},
            )
        )
    return boto3.client(
        "s3",
        region_name=region or settings.IKI_FILES_REGION,
        endpoint_url=endpoint or None,
        # A store with an internal CA's certificate names that CA; otherwise the public ones.
        verify=settings.IKI_FILES_CA_BUNDLE or None,
        config=config,
    )


@cache
def _bucket_client(*, single_attempt: bool) -> S3Client:
    return _client(settings.IKI_FILES_ENDPOINT_URL, single_attempt=single_attempt)


def client() -> S3Client:
    """For the server's own requests to the store."""
    return _bucket_client(single_attempt=cleanup_timeout() is not None)


def _endpoint_for(*, workers: bool) -> str:
    """The address URLs are signed for: where people's browsers reach the store, or
    where workers do, if that's elsewhere (such as the store's address in the cluster)."""
    public = str(settings.IKI_FILES_PUBLIC_ENDPOINT_URL)
    return str(settings.IKI_FILES_WORKER_ENDPOINT_URL or public) if workers else public


@cache
def _signer(endpoint: str) -> S3Client:
    return _client(endpoint)


def signer(*, workers: bool = False) -> S3Client:
    """For URLs that browsers, or workers, use: signed for the address they reach."""
    return _signer(_endpoint_for(workers=workers))


@cache
def region_of(bucket_name: str) -> str:
    """The bucket's region, which requests to it must be signed for.

    S3-compatible stores have one region (the configured one). On AWS,
    registered buckets can be anywhere.
    """
    if settings.IKI_FILES_ENDPOINT_URL or bucket_name == settings.IKI_FILES_BUCKET:
        return str(settings.IKI_FILES_REGION)
    found = client().get_bucket_location(Bucket=bucket_name).get("LocationConstraint")
    # Buckets made before regions had names answer None (us-east-1) or "EU" (eu-west-1).
    return {None: "us-east-1", "": "us-east-1", "EU": "eu-west-1"}.get(found, str(found))


@cache
def _regional(endpoint: str, region: str) -> S3Client:
    return _client(endpoint, region)


def client_for(bucket_name: str) -> S3Client:
    """For the server's own requests to any bucket: its own, or a registered one."""
    region = region_of(bucket_name)
    if region == settings.IKI_FILES_REGION:
        return client()
    return _regional(settings.IKI_FILES_ENDPOINT_URL, region)


def signer_for(bucket_name: str, *, workers: bool = False) -> S3Client:
    region = region_of(bucket_name)
    if region == settings.IKI_FILES_REGION:
        return signer(workers=workers)
    return _regional(_endpoint_for(workers=workers), region)


def reset() -> None:
    """Forgets the clients, after settings or credentials change (tests)."""
    for cached in (_bucket_client, _signer, region_of, _regional, _s3_upload_origin):
        cached.cache_clear()
    from iki_server.files import gcs

    gcs.reset()
    # boto3's default session keeps the credentials it found first.
    boto3.DEFAULT_SESSION = None


# --- Uploads -------------------------------------------------------------------------------------


def part_size_for(size: int) -> int:
    """Parts of 64 MiB, or larger so that no upload needs more than 10,000."""
    needed = -(-size // MAX_PARTS)
    mib = 1024**2
    return max(DEFAULT_PART_SIZE, -(-needed // mib) * mib)


def part_count(size: int, part_size: int) -> int:
    return max(1, -(-size // part_size))


@_backend
def start_multipart(key: str, *, media_type: str = "") -> str:
    return client().create_multipart_upload(
        Bucket=bucket(), Key=key, ContentType=media_type or "application/octet-stream"
    )["UploadId"]


@_backend
def upload_part(key: str, multipart_id: str, number: int, body: bytes) -> str:
    return client().upload_part(
        Bucket=bucket(), Key=key, UploadId=multipart_id, PartNumber=number, Body=body
    )["ETag"]


class TooManyPartsError(Exception):
    """The stream needs more parts than the store accepts."""


def upload_stream(
    key: str,
    chunks: Iterable[bytes],
    *,
    started: Callable[[str], None] | None = None,
    media_type: str = "",
) -> tuple[str, int]:
    """Publish only a complete stream. Keep one part and the store's receipts in memory."""
    digest = hashlib.sha256()
    size = 0
    receipts: dict[int, str] = {}
    upload = start_multipart(key, media_type=media_type)

    def send(part: bytearray) -> None:
        if len(receipts) >= MAX_PARTS:
            raise TooManyPartsError
        number = len(receipts) + 1
        receipts[number] = upload_part(key, upload, number, bytes(part))
        part.clear()

    recorded = False
    try:
        if started is not None:
            started(upload)
            recorded = True
        part = bytearray()
        for chunk in chunks:
            digest.update(chunk)
            size += len(chunk)
            remaining = memoryview(chunk)
            while remaining:
                take = min(READ_CHUNK - len(part), len(remaining))
                part.extend(remaining[:take])
                remaining = remaining[take:]
                if len(part) == READ_CHUNK:
                    send(part)
        if part or not receipts:
            send(part)
        complete_multipart(key, upload, receipts)
    except BaseException:
        # A durable receipt transfers cleanup to the caller. It must record the
        # write failure before trying the store again, even when abort fails.
        if not recorded:
            abort_multipart(key, upload)
        raise
    return digest.hexdigest(), size


def upload_origin() -> str | None:
    """Where browsers send upload parts (the origin part URLs are signed for), for the CSP.

    None until storage is configured."""
    if _gcs():
        from iki_server.files import gcs

        return gcs.upload_origin()
    return _s3_upload_origin()


@cache
def _s3_upload_origin() -> str | None:
    if not configured():
        return None
    url = signer().generate_presigned_url(
        "upload_part",
        Params={"Bucket": bucket(), "Key": "origin", "UploadId": "origin", "PartNumber": 1},
        ExpiresIn=60,
    )
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


@_backend
def part_url(key: str, multipart_id: str, number: int, *, workers: bool = False) -> str:
    return signer(workers=workers).generate_presigned_url(
        "upload_part",
        Params={"Bucket": bucket(), "Key": key, "UploadId": multipart_id, "PartNumber": number},
        ExpiresIn=UPLOAD_URL_SECONDS,
    )


@_backend
def part_urls(
    key: str, multipart_id: str, numbers: list[int], *, workers: bool = False
) -> dict[int, str]:
    """Each part's upload URL, by its number."""
    return {n: part_url(key, multipart_id, n, workers=workers) for n in numbers}


@_backend
def uploaded_parts(key: str, multipart_id: str) -> dict[int, list[tuple[int, str]]]:
    """The parts that arrived: number → [(size, ETag)], newest first.

    A part sent again replaces the earlier one. S3 lists only the latest, but
    some compatible stores list every copy, in no reliable order."""
    found: dict[int, list[tuple[Any, int, str]]] = {}
    marker = 0
    while True:
        page = client().list_parts(
            Bucket=bucket(), Key=key, UploadId=multipart_id, PartNumberMarker=marker
        )
        for part in page.get("Parts", []):
            found.setdefault(part["PartNumber"], []).append(
                (part.get("LastModified"), part["Size"], part["ETag"])
            )
        if not page.get("IsTruncated"):
            break
        marker = page["NextPartNumberMarker"]
    return {
        number: [(size, etag) for _, size, etag in sorted(copies, key=lambda c: c[0], reverse=True)]
        for number, copies in found.items()
    }


@_backend
def complete_multipart(key: str, multipart_id: str, etags: dict[int, str]) -> None:
    client().complete_multipart_upload(
        Bucket=bucket(),
        Key=key,
        UploadId=multipart_id,
        MultipartUpload={"Parts": [{"PartNumber": n, "ETag": etags[n]} for n in sorted(etags)]},
    )


@_backend
def abort_multipart(key: str, multipart_id: str) -> None:
    try:
        client().abort_multipart_upload(Bucket=bucket(), Key=key, UploadId=multipart_id)
    except client().exceptions.NoSuchUpload:
        pass


@_backend
def put_empty(key: str) -> None:
    client().put_object(Bucket=bucket(), Key=key, Body=b"")


# --- Reading and moving --------------------------------------------------------------------------


def digest(key: str) -> tuple[str, int]:
    """The object's SHA-256 and size, from its bytes."""
    return digest_object(bucket(), key)


@_backend
def digest_object(bucket_name: str, key: str, version: str = "") -> tuple[str, int]:
    """The SHA-256 and size of any object (at ``version``, if given), from its bytes."""
    params: dict[str, Any] = {"Bucket": bucket_name, "Key": key}
    if version:
        params["VersionId"] = version
    body = client_for(bucket_name).get_object(**params)["Body"]
    sha = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: body.read(READ_CHUNK), b""):
        sha.update(chunk)
        size += len(chunk)
    return sha.hexdigest(), size


@_backend
def open_object(storage_uri: str, version: str = "", offset: int = 0) -> Any:  # noqa: ANN401 - botocore's StreamingBody
    """A stored object's bytes, to read as a stream: ``s3://bucket/key``, at ``version``,
    from ``offset`` on."""
    bucket_name, key = split_uri(storage_uri)
    params: dict[str, Any] = {"Bucket": bucket_name, "Key": key}
    if version:
        params["VersionId"] = version
    if offset:
        params["Range"] = f"bytes={offset}-"
    return client_for(bucket_name).get_object(**params)["Body"]


@_backend
def read_range(storage_uri: str, version: str, offset: int, length: int) -> bytes:
    """Up to ``length`` of a stored object's bytes from ``offset`` (fewer at its end): one
    ranged read, for what a format records where it starts or in its directory."""
    if length <= 0:
        return b""
    bucket_name, key = split_uri(storage_uri)
    params: dict[str, Any] = {
        "Bucket": bucket_name,
        "Key": key,
        "Range": f"bytes={offset}-{offset + length - 1}",
    }
    if version:
        params["VersionId"] = version
    body = client_for(bucket_name).get_object(**params)["Body"]
    try:
        return bytes(body.read())
    finally:
        body.close()


@_backend
def exists(key: str) -> bool:
    try:
        client().head_object(Bucket=bucket(), Key=key)
    except client().exceptions.ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return False
        raise
    return True


def split_uri(storage_uri: str) -> tuple[str, str]:
    """``s3://bucket/some/key`` → ``("bucket", "some/key")``, in the bucket the object is in
    now: after a restore elsewhere, an aliased bucket's replica (IKI_FILES_BUCKET_ALIASES).

    On Cloud Storage, ``gs://`` URIs, and ``s3://`` ones recorded while the same bucket
    was reached through its S3-compatible API."""
    _, _, rest = storage_uri.partition("://")
    bucket_name, _, key = rest.partition("/")
    return settings.IKI_FILES_BUCKET_ALIASES.get(bucket_name, bucket_name), key


@_backend
def versioned(bucket_name: str) -> bool:
    """Whether the bucket keeps every version of its objects."""
    status = client_for(bucket_name).get_bucket_versioning(Bucket=bucket_name).get("Status")
    return status == "Enabled"


@_backend
def head(bucket_name: str, key: str, version: str = "") -> dict[str, Any] | None:
    """The object's size, version and content type, or None if there's no such object."""
    params: dict[str, Any] = {"Bucket": bucket_name, "Key": key}
    if version:
        params["VersionId"] = version
    try:
        found = client_for(bucket_name).head_object(**params)
    except client().exceptions.ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        if code in ("404", "NoSuchKey", "NotFound", "NoSuchVersion", "400"):
            return None
        raise
    return {
        "size": found["ContentLength"],
        "version": found.get("VersionId") or "",
        "media_type": found.get("ContentType", ""),
        "etag": found.get("ETag", ""),
    }


@_backend
def locked_until(bucket_name: str, key: str, version: str) -> datetime | None:
    """When the exact version stops being protected against deletion by its owner."""
    try:
        retention = (
            client_for(bucket_name)
            .get_object_retention(Bucket=bucket_name, Key=key, VersionId=version)
            .get("Retention", {})
        )
    except ClientError as error:
        if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") in (400, 403, 404, 501):
            return None
        raise
    return retention.get("RetainUntilDate") if retention.get("Mode") == "COMPLIANCE" else None


@_backend
def stage_registration(storage_uri: str, version: str, etag: str, target: str) -> None:
    """Copy the named input into Iki's upload staging area, including large objects."""
    source_bucket, key = split_uri(storage_uri)
    source: CopySourceTypeDef = {"Bucket": source_bucket, "Key": key}
    if version:
        source["VersionId"] = version
    client().copy(
        source,
        bucket(),
        target,
        ExtraArgs={"CopySourceIfMatch": etag} if etag else None,
        SourceClient=client_for(source_bucket),
    )


@_backend
def copy(source: str, target: str) -> None:
    """Copies within the bucket; large objects are copied in parts, by the store."""
    client().copy({"Bucket": bucket(), "Key": source}, bucket(), target)


@_backend
def restore_version(bucket_name: str, key: str, version: str) -> str:
    """Makes an earlier version of the object its current one again, by copying it over the
    key: the version it replaces stays, as an earlier one (ADR 0344). Returns the new current
    version."""
    client_for(bucket_name).copy(
        {"Bucket": bucket_name, "Key": key, "VersionId": version}, bucket_name, key
    )
    found = head(bucket_name, key)
    return found["version"] if found else ""


@_backend
def download_file(key: str, path: Any) -> None:  # noqa: ANN401 - a Path
    """Copies a stored object to a local file, in parts if it's large."""
    client().download_file(bucket(), key, str(path))


@_backend
def upload_file(path: Any, key: str, media_type: str) -> None:  # noqa: ANN401 - a Path
    """Stores a local file, in parts if it's large."""
    client().upload_file(str(path), bucket(), key, ExtraArgs={"ContentType": media_type})


@_backend
def delete(key: str) -> None:
    client().delete_object(Bucket=bucket(), Key=key)


@_backend
def delete_for_good(key: str) -> int:
    """Deletes every version of the object, so a versioned bucket keeps none of it. Returns
    how many it deleted."""
    found = client().list_object_versions(Bucket=bucket(), Prefix=key)
    doomed = [
        {"Key": v["Key"], "VersionId": v["VersionId"]}
        for v in [*found.get("Versions", []), *found.get("DeleteMarkers", [])]
        if v["Key"] == key
    ]
    for item in doomed:
        client().delete_object(Bucket=bucket(), Key=item["Key"], VersionId=item["VersionId"])
    if not doomed:
        client().delete_object(Bucket=bucket(), Key=key)
    return len(doomed)


@_backend
def download_url(
    storage_uri: str, version: str, name: str, media_type: str, *, workers: bool = False
) -> str:
    """A short-lived URL that downloads the object, saved under ``name``: for a worker,
    signed for the address workers reach the store at."""
    bucket_name, key = split_uri(storage_uri)
    params: dict[str, Any] = {
        "Bucket": bucket_name,
        "Key": key,
        "ResponseContentType": media_type,
        # Always a download, never shown in the page: the bytes are whatever was uploaded.
        "ResponseContentDisposition": content_disposition(name),
    }
    if version:
        params["VersionId"] = version
    return signer_for(bucket_name, workers=workers).generate_presigned_url(
        "get_object", Params=params, ExpiresIn=DOWNLOAD_URL_SECONDS
    )


def content_disposition(name: str) -> str:
    """``attachment`` with the name as plain ASCII and as UTF-8 (RFC 6266)."""
    ascii_name = "".join(
        c if c.isascii() and c.isprintable() and c not in '"\\' else "_" for c in name
    )
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"

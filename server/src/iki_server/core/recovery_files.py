"""Replicate immutable recovery versions and materialize a chosen database cutover time.

Runs with independent cloud credentials, without Django settings or an Iki database.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING

import boto3
from google.api_core.exceptions import PreconditionFailed
from google.cloud import storage

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client

VERSIONS = "source-versions/"
WATERMARKS = "complete-through/"
RECEIPTS = "recovery-receipts/"


def files_prefix(value: str) -> str:
    stripped = value.strip("/")
    return stripped + "/" if stripped else ""


def _durable(key: str, prefix: str) -> bool:
    return not key.startswith(prefix + "uploads/")


def _version_name(key: str, generation: int) -> str:
    return f"{VERSIONS}{sha256(key.encode()).hexdigest()}/{generation}"


def _rewrite(into: storage.Blob, source: storage.Blob) -> None:
    token = None
    while True:
        token, _, _ = into.rewrite(
            source, token=token, if_generation_match=0, if_source_generation_match=source.generation
        )
        if token is None:
            return


def replicate_gcs(client: storage.Client, source: str, destination: str, prefix: str) -> int:
    """Copy each available generation exactly once. Retries and overlapping runs are safe."""
    prefix = files_prefix(prefix)
    started = datetime.now(UTC)
    saved = {blob.name for blob in client.list_blobs(destination, prefix=VERSIONS)}
    target = client.bucket(destination)
    count = 0
    for original in client.list_blobs(source, prefix=prefix, versions=True):
        if not _durable(original.name, prefix):
            continue
        if original.generation is None or original.time_created is None:
            raise ValueError(f"Missing source generation or creation time for {original.name}")
        key = _version_name(original.name, original.generation)
        if key in saved:
            continue
        into = target.blob(key)
        into.content_type = original.content_type
        into.metadata = {
            "iki-source-key": original.name,
            "iki-source-generation": str(original.generation),
            "iki-source-time": original.time_created.isoformat(),
        }
        try:
            _rewrite(into, original)
        except PreconditionFailed:
            # Only the destination precondition is a successful retry. A lost source
            # or a refused rewrite without an existing copy leaves the watermark stale.
            if not into.exists():
                raise
        else:
            count += 1
    target.blob(f"{WATERMARKS}{started.isoformat(timespec='microseconds')}").upload_from_string(
        b"", if_generation_match=0
    )
    return count


@dataclass(frozen=True)
class Version:
    key: str
    modified: datetime
    version: str
    archive_key: str


def select_versions(
    versions: Iterable[Version], cutoff: datetime, receipt_prefix: str
) -> dict[str, Version]:
    """Pair files with the database cutoff and include later receipts for reconciliation."""
    selected: dict[str, Version] = {}
    for candidate in versions:
        if candidate.modified > cutoff and not candidate.key.startswith(receipt_prefix):
            continue
        previous = selected.get(candidate.key)
        # Provider lists are newest first when two writes share a timestamp.
        if previous is None or candidate.modified > previous.modified:
            selected[candidate.key] = candidate
    return selected


def _gcs_versions(client: storage.Client, source: str, prefix: str) -> Iterable[Version]:
    for blob in client.list_blobs(source, prefix=VERSIONS):
        identity = blob.metadata or {}
        key = identity["iki-source-key"]
        if not key.startswith(prefix):
            continue
        if blob.generation is None or blob.name != _version_name(
            key, int(identity["iki-source-generation"])
        ):
            raise ValueError(f"Invalid recovery version identity for {blob.name}")
        yield Version(
            key,
            datetime.fromisoformat(identity["iki-source-time"]),
            str(blob.generation),
            blob.name,
        )


def restore_gcs(
    client: storage.Client, source: str, destination: str, cutoff: datetime, prefix: str
) -> int:
    prefix = files_prefix(prefix)
    versions = select_versions(_gcs_versions(client, source, prefix), cutoff, prefix + RECEIPTS)
    if not versions:
        raise ValueError("No recovery versions matched the requested cutoff and prefix.")
    archive = client.bucket(source)
    target = client.bucket(destination)
    for key, version in versions.items():
        _rewrite(
            target.blob(key), archive.blob(version.archive_key, generation=int(version.version))
        )
    return len(versions)


def _s3_versions(client: S3Client, source: str, prefix: str) -> Iterable[Version]:
    for page in client.get_paginator("list_object_versions").paginate(Bucket=source, Prefix=prefix):
        for version in page.get("Versions", []):
            key = version["Key"]
            if _durable(key, prefix):
                yield Version(key, version["LastModified"], version["VersionId"], key)


def restore_s3(
    client: S3Client,
    source: str,
    destination: str,
    cutoff: datetime,
    prefix: str,
) -> int:
    prefix = files_prefix(prefix)
    versions = select_versions(_s3_versions(client, source, prefix), cutoff, prefix + RECEIPTS)
    if not versions:
        raise ValueError("No recovery versions matched the requested cutoff and prefix.")
    found = client.list_objects_v2(Bucket=destination, MaxKeys=1)
    if found.get("KeyCount"):
        raise ValueError("Use an empty, isolated target bucket to materialize the recovery point.")
    for key, version in versions.items():
        client.copy({"Bucket": source, "Key": key, "VersionId": version.version}, destination, key)
    return len(versions)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="action", required=True)
    for verb in ("gcs-replicate", "gcs-restore", "s3-restore"):
        command = action.add_parser(verb)
        command.add_argument("source")
        command.add_argument("destination")
        command.add_argument("--prefix", default="")
        if verb.endswith("-restore"):
            command.add_argument("--cutoff", required=True, type=datetime.fromisoformat)
    args = parser.parse_args()
    if args.source == args.destination:
        parser.error("Source and destination must be different buckets.")
    if args.action == "gcs-replicate":
        count = replicate_gcs(storage.Client(), args.source, args.destination, args.prefix)
    else:
        if args.cutoff.utcoffset() is None:
            parser.error("The cutoff must include a UTC offset.")
        if args.action == "gcs-restore":
            count = restore_gcs(
                storage.Client(), args.source, args.destination, args.cutoff, args.prefix
            )
        else:
            count = restore_s3(
                boto3.client("s3"), args.source, args.destination, args.cutoff, args.prefix
            )
    print(f"Copied {count} object versions.")  # noqa: T201 - operator CLI


if __name__ == "__main__":
    main()

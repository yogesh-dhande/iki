"""The installer's backups, inside an Iki server pod (ADR 0360): list the files bucket's
versions, stream chosen versions as a tar, and put a recovery point's files into an isolated
bucket. It reads Iki's own storage settings, so it reaches the bucket exactly as Iki does.

    python -c "$(cat backup_pod.py)" list
    python -c "$(cat backup_pod.py)" tar DELTA
    python -c "$(cat backup_pod.py)" select OBJECTS CUTOFF SELECTED
    python -c "$(cat backup_pod.py)" restore SELECTED < files.tar

Only its result goes to stdout: everything else Iki prints, such as its logs, goes to stderr,
so a tar stream is never mixed with a log line. DELTA, OBJECTS and SELECTED are JSON lines:
{"k": key, "v": version, "m": modified, "s": size, "f": files snapshot}.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tarfile
from collections.abc import Iterator
from datetime import datetime
from typing import IO, Any

#: The tar member's PAX headers that carry the object's identity.
KEY, VERSION, MODIFIED, TYPE = "IKI.key", "IKI.version", "IKI.modified", "IKI.type"
METADATA = "IKI.metadata"
CHUNK = 1 << 20


def member_name(key: str, version: str) -> str:
    """One member per version, named so a key's characters never reach a path."""
    return f"{hashlib.sha256(key.encode()).hexdigest()}/{version}"


def lines(path: str) -> Iterator[dict[str, Any]]:
    with open(path, encoding="utf-8") as stream:  # noqa: PTH123 - runs in the server image
        for line in stream:
            if line.strip():
                yield json.loads(line)


class Counted:
    """The object's body as tarfile reads it, checked against the length it announced."""

    def __init__(self, body: Any, size: int) -> None:  # noqa: ANN401 - botocore's StreamingBody
        self.body, self.size, self.read_bytes = body, size, 0

    def read(self, amount: int = -1) -> bytes:
        chunk: bytes = self.body.read(amount if amount >= 0 else None)
        self.read_bytes += len(chunk)
        return chunk


class Forward:
    """A tar member's contents, read once from the start: the uploader must not seek in a
    stream it can't rewind."""

    def __init__(self, body: IO[bytes]) -> None:
        self.body = body

    def read(self, amount: int = -1) -> bytes:
        return self.body.read(amount)

    def seekable(self) -> bool:
        return False


def list_versions(out: IO[bytes]) -> int:
    from django.conf import settings

    from iki_server.core.recovery_files import files_prefix
    from iki_server.files import storage

    prefix = files_prefix(settings.IKI_FILES_PREFIX)
    pages = storage.client().get_paginator("list_object_versions")
    count = 0
    for page in pages.paginate(Bucket=storage.bucket(), Prefix=prefix):
        for version in page.get("Versions", []):
            key = version["Key"]
            # Uploads in progress are staging, as the recovery copies treat them.
            if key.startswith(prefix + "uploads/"):
                continue
            row = {
                "k": key,
                "v": version["VersionId"],
                "m": version["LastModified"].isoformat(),
                "s": version["Size"],
            }
            out.write(json.dumps(row, sort_keys=True).encode() + b"\n")
            count += 1
    return count


def write_tar(delta: str, out: IO[bytes]) -> int:
    from iki_server.files import storage

    client, bucket = storage.client(), storage.bucket()
    count = 0
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as archive:
        for row in lines(delta):
            found = client.get_object(Bucket=bucket, Key=row["k"], VersionId=row["v"])
            size = int(found["ContentLength"])
            info = tarfile.TarInfo(member_name(row["k"], row["v"]))
            info.size = size
            info.mode = 0o600
            info.mtime = int(datetime.fromisoformat(row["m"]).timestamp())
            info.pax_headers = {
                KEY: row["k"],
                VERSION: row["v"],
                MODIFIED: row["m"],
                TYPE: found.get("ContentType") or "application/octet-stream",
                METADATA: json.dumps(found.get("Metadata") or {}, sort_keys=True),
            }
            body = Counted(found["Body"], size)
            archive.addfile(info, body)
            if body.read_bytes != size:
                raise SystemExit(f"{row['k']} changed size while it was read.")
            count += 1
    return count


def select(objects: str, cutoff: str, selected: str, out: IO[bytes]) -> int:
    """The versions a restore puts back: Iki's recovery rule, the newest version of each key at
    or before the point, with the receipts written after it for reconciliation."""
    from django.conf import settings

    from iki_server.core.recovery_files import RECEIPTS, Version, files_prefix, select_versions

    prefix = files_prefix(settings.IKI_FILES_PREFIX)
    versions = (
        Version(row["k"], datetime.fromisoformat(row["m"]), row["v"], row["f"])
        for row in lines(objects)
    )
    chosen = select_versions(versions, datetime.fromisoformat(cutoff), prefix + RECEIPTS)
    snapshots: dict[str, int] = {}
    with open(selected, "w", encoding="utf-8") as stream:  # noqa: PTH123 - in the server image
        for version in chosen.values():
            row = {"k": version.key, "v": version.version, "f": version.archive_key}
            stream.write(json.dumps(row, sort_keys=True) + "\n")
            snapshots[version.archive_key] = snapshots.get(version.archive_key, 0) + 1
    out.write(json.dumps({"selected": len(chosen), "snapshots": snapshots}).encode() + b"\n")
    return len(chosen)


def restore(selected: str, source: IO[bytes], out: IO[bytes]) -> int:
    from iki_server.files import storage

    wanted = {(row["k"], row["v"]) for row in lines(selected)}
    client, bucket = storage.client(), storage.bucket()
    restored = 0
    with tarfile.open(fileobj=source, mode="r|") as archive:
        for member in archive:
            identity = (member.pax_headers.get(KEY, ""), member.pax_headers.get(VERSION, ""))
            if not member.isfile() or identity not in wanted:
                continue
            if member.name != member_name(*identity):
                raise SystemExit("The backup's file archive names a version inconsistently.")
            body = archive.extractfile(member)
            if body is None:
                raise SystemExit(f"{identity[0]} has no contents in the backup.")
            client.upload_fileobj(
                Forward(body),  # type: ignore[arg-type]  # read() is all it uses
                bucket,
                identity[0],
                ExtraArgs={
                    "ContentType": member.pax_headers.get(TYPE, "application/octet-stream"),
                    "Metadata": json.loads(member.pax_headers.get(METADATA, "{}")),
                },
            )
            restored += 1
    out.write(json.dumps({"restored": restored}).encode() + b"\n")
    return restored


def main() -> None:
    # The result goes to the original stdout; anything else printed goes to stderr.
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "iki_server.settings")
    import django

    django.setup()
    command, *args = sys.argv[1:]
    if command == "list":
        list_versions(out)
    elif command == "tar":
        write_tar(args[0], out)
    elif command == "select":
        select(args[0], args[1], args[2], out)
    elif command == "restore":
        restore(args[0], sys.stdin.buffer, out)
    else:
        raise SystemExit(__doc__)
    out.flush()


if __name__ == "__main__":
    main()

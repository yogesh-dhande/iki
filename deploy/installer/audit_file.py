"""Follow the k3s publishers into root's independent archive, including across rotation."""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

UNIT = """[Unit]
Description=Iki audit archive
After=k3s.service

[Service]
ExecStart=/usr/bin/python3 -IB /var/lib/iki-installer/audit/collector.py
Restart=always
RestartSec=2
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/iki-installer/audit
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
"""


def collect(root: Path) -> int:
    """Commit bytes before offsets. Replay an interrupted poll from the last durable end."""
    directory = root / "var/lib/iki-installer/audit"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    state = directory / "cursor.json"
    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = json.loads(state.read_bytes()) if state.exists() else {}
        offsets: dict[str, int] = {}
        compressed: dict[str, str] = {}
        end = previous.get("end", 0)
        sealed = previous.get("sealed", 0)
        pods = root / "var/log/pods"
        paths = [
            path
            for name in ("tasks", "migrate")
            for path in pods.glob(f"iki_*/{name}/*.log*")
            if not path.is_symlink()
        ]
        path = directory / "audit.jsonl"
        if not previous and path.exists() and path.stat().st_size:
            raise OSError("The local audit cursor is missing. Check the archive before resuming.")
        with path.open("ab") as archive:
            os.fchmod(archive.fileno(), 0o600)
            if archive.tell() < end:
                raise OSError("The local audit file is shorter than the saved position.")
            if archive.tell() > end:
                archive.truncate(end)
                archive.seek(end)
            for path in sorted(paths, key=lambda p: (p.suffix == ".log", p.name)):
                # Compression creates a new inode. The first CRI line (including its
                # timestamp) identifies the same log before and after rotation.
                if path.suffix == ".gz":
                    # Skip re-inflating every completed rotation at each poll.
                    info = path.stat()
                    file_id = f"{info.st_ino}/{info.st_mtime_ns}/{info.st_size}"
                    known = previous.get("compressed", {}).get(file_id)
                    if known:
                        compressed[file_id] = known
                        offsets[known] = previous["offsets"][known]
                        continue
                with gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb") as source:
                    first = source.readline()
                    if not first.endswith(b"\n"):
                        continue
                    key = hashlib.sha256(first).hexdigest()
                    offset = previous.get("offsets", {}).get(key, 0)
                    source.seek(offset)
                    for line in source:
                        if not line.endswith(b"\n"):
                            break
                        offset += len(line)
                        fields = line.split(b" ", 3)
                        if fields[1:3] != [b"stdout", b"F"] or b"iki.audit" not in fields[-1]:
                            continue
                        body = fields[-1]
                        if not body.startswith(b"{"):
                            continue
                        message = json.loads(body)
                        if message.get("logger") != "iki.audit":
                            continue
                        archive.write(body)
                        if message.get("event") == "stream.checkpoint":
                            sealed = archive.tell()
                    offsets[key] = offset
                    if path.suffix == ".gz":
                        compressed[file_id] = key
            cursor = {
                "end": archive.tell(),
                "sealed": sealed,
                "offsets": offsets,
                "compressed": compressed,
            }
            if cursor != previous:
                archive.flush()
                os.fsync(archive.fileno())
                temporary = state.with_suffix(".new")
                with temporary.open("w") as stream:
                    json.dump(cursor, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(state)
                fd = os.open(directory, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        return int(sealed)


def snapshot(root: Path, target: Path, marker: str, timeout: int = 120) -> dict[str, Any]:
    """Copy a stable prefix ending with a checkpoint, including this backup's marker."""
    source = root / "var/lib/iki-installer/audit/audit.jsonl"
    deadline = time.monotonic() + timeout
    digest = hashlib.sha256()
    position = 0
    window = None
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with target.open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        while True:
            end = collect(root)
            complete = False
            with source.open("rb") as stream:
                stream.seek(position)
                while position < end:
                    line = stream.readline()
                    if not line:
                        raise OSError("The audit file ended before its checkpoint.")
                    if marker.encode() in line or (window and b"stream.checkpoint" in line):
                        item = json.loads(line)
                        key = (item["deployment"], item["window_id"])
                        if marker in (item.get("audit_id"), item.get("message_id")):
                            window = key
                        if item["event"] == "stream.checkpoint" and window == key:
                            complete = True
                    output.write(line)
                    digest.update(line)
                    position += len(line)
            if complete:
                return {"bytes": position, "sha256": digest.hexdigest()}
            if time.monotonic() >= deadline:
                raise OSError("The audit archive has no completed window for the backup marker.")
            time.sleep(1)


if __name__ == "__main__":
    while True:
        collect(Path("/"))
        time.sleep(1)

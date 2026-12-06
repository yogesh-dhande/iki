"""What a version of an environment's volume holds, as a short, comparable record (ADR 0372).

A setup build's worker reads each volume it filled once its script has succeeded, and
reports a manifest of it; a restore check reads a version back the same way
(``iki-worker manifest``) and compares the two. Both sides must compute it identically, so
the format is defined here once, and ``worker/crates/iki-worker/src/manifest.rs`` follows
it (the two are tested against the same example):

- Walk the volume's tree. Skip ``lost+found`` at its top: a disk's file system makes it,
  not the setup script. Directories are not entries: a bucket (ADR 0078) can't hold an
  empty one, so a version's contents are its files and links.
- Each regular file is ``{"path": …, "sha256": …, "size": …, "type": "file"}``, and each
  symbolic link ``{"path": …, "target": …, "type": "symlink"}``, never followed. Paths
  are relative to the volume, separated by ``/``. A device, FIFO or socket, or a name that
  isn't UTF-8, is refused: the volume can't be recorded.
- Entries are sorted by their path's UTF-8 bytes. Each is written as compact JSON with
  its keys sorted, UTF-8 rather than ``\\u`` escapes for characters JSON allows, and a
  newline: Python's ``json.dumps(entry, sort_keys=True, separators=(",", ":"),
  ensure_ascii=False)``, as Rust's ``serde_json::to_string`` of a sorted map writes it.
- The manifest is ``files`` (files and links), ``bytes`` (the files' sizes added up) and
  ``sha256``, the SHA-256 of the listing. No times, owners or modes: two builds that
  fetched the same release record the same manifest.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

#: A disk's own directory, at its top, that no setup script writes.
SKIPPED_AT_TOP = "lost+found"


class Manifest(BaseModel):
    """What a version of a volume holds: its files and links, their bytes, and the SHA-256
    of its canonical listing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    files: int = Field(ge=0, description="Regular files and symbolic links in it.")
    bytes: int = Field(ge=0, description="The regular files' sizes, added up.")
    sha256: str = Field(
        pattern=r"^[a-f0-9]{64}$",
        description="Of its canonical listing: each file's path, size and SHA-256, and each "
        "link's target, sorted by path (ADR 0372).",
    )

    def describe(self) -> str:
        return f"{self.files} files, {self.bytes} bytes, listing {self.sha256[:12]}"


def entry_line(entry: dict[str, Any]) -> bytes:
    return (
        json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    ).encode()


def compute(root: Path) -> Manifest:
    """The manifest of everything under `root`, as the worker computes it."""
    entries: list[tuple[bytes, dict[str, Any]]] = []

    def walk(directory: Path, under: str) -> None:
        with os.scandir(directory) as found:
            for item in found:
                if not under and item.name == SKIPPED_AT_TOP:
                    continue
                try:
                    item.name.encode()
                except UnicodeEncodeError:
                    raise ValueError(f"{under}{item.name!r}: its name isn't UTF-8") from None
                path = f"{under}{item.name}"
                mode = item.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    walk(Path(item.path), f"{path}/")
                elif stat.S_ISLNK(mode):
                    target = str(Path(item.path).readlink())
                    try:
                        target.encode()
                    except UnicodeEncodeError:
                        raise ValueError(f"{path}: its link's target isn't UTF-8") from None
                    entries.append(
                        (path.encode(), {"path": path, "target": target, "type": "symlink"})
                    )
                elif stat.S_ISREG(mode):
                    digest = hashlib.sha256()
                    size = 0
                    with Path(item.path).open("rb") as stream:
                        while chunk := stream.read(8 * 1024 * 1024):
                            digest.update(chunk)
                            size += len(chunk)
                    entries.append(
                        (
                            path.encode(),
                            {
                                "path": path,
                                "sha256": digest.hexdigest(),
                                "size": size,
                                "type": "file",
                            },
                        )
                    )
                else:
                    raise ValueError(f"{path}: not a regular file, directory or symbolic link")

    walk(root, "")
    listing = hashlib.sha256()
    total = 0
    for _, entry in sorted(entries, key=lambda e: e[0]):
        listing.update(entry_line(entry))
        total += entry.get("size", 0)
    return Manifest(files=len(entries), bytes=total, sha256=listing.hexdigest())

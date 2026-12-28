"""Reads a bundle, trusting nothing in it until its bytes and signature check out (ADR 0096).

An archive could come from anywhere, so nothing is extracted to disk, and it's read
forward, holding a fixed amount however large it is (ADR 0397): a member's extended header
(a long name, or pax records) is refused over :data:`HEADER_LIMIT` before it's read.
``bundle.json`` must be its first member, and ``bundle.json.sig``, a valid signature of
``bundle.json`` by the key it names, its second; that key must be one this deployment
trusts for the deployment it names. Then come the NDJSON members ``bundle.json`` lists, in
its order, each with its SHA-256 and size, ``contents.ndjson`` last; then the members
``contents.ndjson`` lists, in its order, each with its SHA-256 and size: each file's
bytes, whose name is its own SHA-256, and an inspection pack's copies. Nothing else may be
in the archive.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import tarfile
import zlib
from collections.abc import Callable, Collection, Generator, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, cast

from iki_spec import schemas
from iki_spec.bundles import keys

#: The bundle format this reader reads, and its writer writes (ADR 0397).
FORMAT = "bundle/v2"
#: The most ``bundle.json`` may be.
MANIFEST_LIMIT = 16 * 1024 * 1024
#: The most one NDJSON line may be.
LINE_LIMIT = 64 * 1024 * 1024
CHUNK = 1024 * 1024
#: The most a member's extended header may be: its GNU long name, or its pax records. A
#: bundle's names are short, so this is plenty.
HEADER_LIMIT = 64 * 1024
#: The member that lists every member after it, in order: ``bundle.json`` lists it last.
CONTENTS = "contents.ndjson"
#: The members of records whose revisions are lines of another (ADR 0397), and that one.
HISTORY = {"entities.ndjson": "entity-history.ndjson", "entries.ndjson": "entry-history.ndjson"}
_CONTROL = ("bundle.json", "bundle.json.sig")
_NDJSON = re.compile(r"[a-z]+(?:-[a-z]+)*\.ndjson")
_LISTED = re.compile(r"blobs/sha256/[0-9a-f]{64}|copies/[0-9a-f-]{36}-[1-9][0-9]*-[0-9]+\.pdf")
_LINES = {
    "types.ndjson": "typeDescription",
    "people.ndjson": "person",
    "agents.ndjson": "agent",
    "files.ndjson": "file",
    "entries.ndjson": "entry",
    "entry-history.ndjson": "revisionLine",
    "entities.ndjson": "entity",
    "entity-history.ndjson": "revisionLine",
    "outside.ndjson": "outside",
    "runs.ndjson": "run",
    "signatures.ndjson": "signature",
    "inspection.ndjson": "inspectionCopy",
    CONTENTS: "content",
}


#: The importing server supplies its optional members' line schemas on startup.
#: Offline verification needs only the standard members above.
optional_line: Callable[[str], str | None] | None = None

#: The optional members an offline reader reads too, with their lines' ``$def``: those
#: ``iki bundle reconcile`` needs (ADR 0423), as the server's members declare them.
OFFLINE = {
    "audit.ndjson": "auditEvent",
    "folders.ndjson": "folder",
    "reconciliations.ndjson": "reconciliation",
}


class BundleError(Exception):
    """Why a bundle can't be read, or isn't to be trusted."""


@dataclass(frozen=True)
class Bundle:
    path: Path
    #: The archive's own SHA-256, as the audit log names it.
    sha256: str
    size: int
    manifest: dict[str, Any]
    #: The deployment this one trusts it as, or None if it doesn't trust the key.
    trusted_as: str | None
    #: ``bundle.json`` and ``bundle.json.sig`` as they are in the archive: an import keeps
    #: them, so what it brought can be checked against the source's signature later.
    manifest_bytes: bytes = b""
    signature: bytes = b""

    @property
    def source(self) -> str:
        """The source's environment name, as older bundles named it (``IKI_ENVIRONMENT``)."""
        return str(self.manifest["source"]["deployment"])

    @property
    def deployment_id(self) -> str:
        """The source deployment's ID (ADR 0380), or "" for a bundle made before deployments
        had IDs."""
        return str(self.manifest["source"].get("deployment_id", ""))

    @property
    def origin(self) -> str:
        """What tells the source deployment apart from every other (ADR 0380): its ID, or,
        for a bundle made before deployments had IDs, its name, which others may share."""
        return self.deployment_id or self.source

    @property
    def label(self) -> str:
        """The source deployment as people know it: its label, or its name."""
        return str(self.manifest["source"].get("label") or self.source)

    def lines(self, member: str) -> Generator[dict[str, Any]]:
        """Each line of an NDJSON member, checked against its schema: one of the members every
        bundle has, or an optional one (ADR 0378). A bundle without it has none."""
        for _, row in self.texts(member):
            yield row

    def texts(self, member: str) -> Iterator[tuple[bytes, dict[str, Any]]]:
        """:meth:`lines`, each with its bytes as they are in the archive, line end included."""
        optional = (
            (optional_line(member) if optional_line else None) or OFFLINE.get(member)
            if member not in _LINES
            else None
        )
        part = _LINES.get(member) or optional
        if part is None:
            raise KeyError(member)
        if not any(m["path"] == member for m in self.manifest["members"]):
            return
        if optional and self.manifest.get("counts", {}).get(member.removesuffix(".ndjson")) == 0:
            return  # signed as having none: no pass over the archive to find so
        with _archive(self.path) as tar:
            stream = _open(tar, member)
            for number, line in enumerate(_split(stream, member), start=1):
                try:
                    row = json.loads(line)
                except ValueError:
                    raise BundleError(f"Line {number} of {member} isn't JSON.") from None
                issues = schemas.check("bundle", row, part=part)
                if issues:
                    raise BundleError(f"Line {number} of {member}: {issues[0].message}")
                yield line, row

    def records(self, member: str) -> Iterator[dict[str, Any]]:
        """Each line of ``entities.ndjson`` or ``entries.ndjson`` with its history: its
        ``revisions``, 1 first, and ``history``, each table's values at each revision that
        changed it, from the lines of the member :data:`HISTORY` names, read beside it.

        One record's history is held at a time. An entity has at least one revision; an
        entry has its history if, and only if, its line says when it was registered."""
        history = HISTORY[member]
        later = self.lines(history)
        with contextlib.closing(later):
            pending = next(later, None)
            for line in self.lines(member):
                revisions: list[dict[str, Any]] = []
                tables: list[dict[str, Any]] = []
                while pending is not None and pending["record"] == line["id"]:
                    revision = pending["revision"]
                    if revision["number"] != len(revisions) + 1:
                        raise BundleError(
                            f"{line['hrid']}'s revisions in {history} aren't numbered from 1 "
                            f"without a gap: {revision['number']} follows {len(revisions)}."
                        )
                    revisions.append(revision)
                    tables.extend(
                        {"table": t["table"], "revision": revision["number"], "values": t["values"]}
                        for t in pending["tables"]
                    )
                    pending = next(later, None)
                has_history = member == "entities.ndjson" or "created_at" in line
                if has_history and not revisions:
                    raise BundleError(f"{line['hrid']} has no revisions in {history}.")
                if revisions and not has_history:
                    raise BundleError(
                        f"{line['hrid']} has revisions in {history}, but its line in {member} "
                        "says its history doesn't go."
                    )
                yield {**line, "revisions": revisions, "history": tables} if revisions else line
            if pending is not None:
                raise BundleError(
                    f"{history} has a revision of {pending['record']} where {member} has no "
                    "record of it."
                )

    def children(self, member: str, parents: str, key: str) -> Iterator[dict[str, Any]]:
        """Each line of ``member``, whose lines are children of ``parents``' lines, a child a
        line (ADR 0397): each names its parent's ``id`` by ``key``, and its place among the
        parent's children by ``ordinal``. A parent's children are consecutive lines,
        numbered from 1 without a gap, and the parents come in the order ``parents`` lists
        them. Each line is checked as it's read; what's held is the parents' IDs."""
        order = {line["id"]: rank for rank, line in enumerate(self.lines(parents))}
        current, at, expected = None, -1, 1
        for line in self.lines(member):
            parent = line[key]
            if parent != current:
                rank = order.get(parent)
                if rank is None:
                    raise BundleError(f"{member} has a line of {parent}, which {parents} hasn't.")
                if rank <= at:
                    raise BundleError(
                        f"{member}'s lines of {parent} aren't together, in the order {parents} "
                        "lists them."
                    )
                current, at, expected = parent, rank, 1
            if line["ordinal"] != expected:
                raise BundleError(
                    f"{member}'s lines of {parent} aren't numbered from 1 without a gap: "
                    f"{line['ordinal']} follows {expected - 1}."
                )
            expected += 1
            yield line

    def types(self) -> dict[str, dict[str, Any]]:
        """What its values mean (ADR 0415): each type its records and registry entries are
        of, as ``types.ndjson`` describes it, by its qualified name. A line per type, so
        it's held whole; ``declarations.shown`` reads a record's values by one."""
        return {line["type"]: line for line in self.lines("types.ndjson")}

    def contents(self) -> Iterator[dict[str, Any]]:
        """Each member after ``contents.ndjson``, as it lists them: path, SHA-256 and size."""
        return self.lines(CONTENTS)

    def blobs(self, wanted: Collection[str]) -> Iterator[tuple[str, Iterator[bytes]]]:
        """The bytes of the files with the SHA-256s ``wanted``, each in chunks, in one pass
        over the archive, in the order it holds them.

        Each file's chunks are checked against its SHA-256 and size as they're read: if
        they don't match, its last chunk is followed by a ``BundleError`` rather than the
        end, so what reads them stores nothing. Read each file's chunks before the next.
        """
        left = {f"blobs/sha256/{sha256}" for sha256 in wanted}
        if not left:
            return
        try:
            with _archive(self.path) as tar:
                for info in tar:
                    if info.name not in left:
                        continue
                    left.discard(info.name)
                    stream = tar.extractfile(info)
                    if stream is None:
                        raise BundleError(f"{info.name} can't be read.")
                    sha256 = info.name.rsplit("/", 1)[1]
                    yield sha256, _checked(stream, info.name, sha256, info.size)
                    if not left:
                        break
        except (tarfile.TarError, EOFError, OSError, zlib.error) as error:
            raise BundleError(f"It isn't a bundle Iki can read: {error}.") from None
        if left:
            raise BundleError(f"It has no {min(left)}.")


def read(path: Path, trusted: Mapping[str, tuple[str, ...]], *, limit: int) -> Bundle:
    """The bundle at ``path``, once its members, their hashes and its signature check out.

    ``limit`` is the most its members may come to, uncompressed. The archive is read
    forward once, and ``contents.ndjson`` beside it, so what this holds doesn't grow with
    the bundle: ``bundle.json``, and one member's or line's worth at a time.
    """
    try:
        with contextlib.ExitStack() as stack:
            tar = stack.enter_context(_archive(path))
            admitted = _Admitted(limit)
            found = (admitted.check(info) for info in tar)
            manifest_bytes = _control(tar, next(found, None), "bundle.json", MANIFEST_LIMIT)
            signature = _control(tar, next(found, None), "bundle.json.sig", 65)
            manifest = _manifest(manifest_bytes, signature)
            fixed = _fixed(manifest)
            for name, (sha256, size) in fixed.items():
                info = next(found, None)
                if info is None:
                    raise BundleError(f"It's missing {name}, which its bundle.json lists.")
                if info.name != name:
                    raise BundleError(
                        f"It holds {info.name} where its bundle.json lists {name}: its members "
                        "aren't the ones bundle.json lists, in its order."
                    )
                if _hash(_extract(tar, info)) != (sha256, size):
                    raise BundleError(f"{name} isn't what its bundle.json says: it was changed.")
            listed = stack.enter_context(contextlib.closing(_listed(path, manifest)))
            for info in found:
                entry = next(listed, None)
                if entry is None:
                    raise BundleError(f"It holds {info.name}, which its {CONTENTS} doesn't list.")
                if info.name != entry["path"]:
                    raise BundleError(
                        f"It holds {info.name} where its {CONTENTS} lists {entry['path']}: its "
                        f"members aren't the ones {CONTENTS} lists, in its order."
                    )
                if _hash(_extract(tar, info)) != (entry["sha256"], entry["size"]):
                    raise BundleError(f"{info.name} isn't what {CONTENTS} says: it was changed.")
            if (entry := next(listed, None)) is not None:
                raise BundleError(f"It's missing {entry['path']}, which its {CONTENTS} lists.")
    except (tarfile.TarError, EOFError, OSError, zlib.error) as error:
        raise BundleError(f"It isn't a bundle Iki can read: {error}.") from None
    sha, size = _file_hash(path)
    return Bundle(
        path=path,
        sha256=sha,
        size=size,
        manifest=manifest,
        trusted_as=trusted_as(manifest["source"], trusted),
        manifest_bytes=manifest_bytes,
        signature=signature,
    )


def trusted_as(source: Mapping[str, Any], trusted: Mapping[str, tuple[str, ...]]) -> str | None:
    """The name this deployment trusts ``source``'s key under (``IKI_BUNDLE_TRUSTED_KEYS``),
    or None. A key is trusted by the source's deployment ID (ADR 0380), which no other
    deployment has, or by its environment's name, which others may share."""
    key = source["key"]
    for name in (source.get("deployment_id"), source["deployment"]):
        if name and key in trusted.get(name, ()):
            return str(name)
    return None


class _Header(tarfile.TarInfo):
    """A member's header, whose extended header is refused over :data:`HEADER_LIMIT`
    before it's read, as are those a bundle never has: global or sparse ones."""

    def _proc_gnulong(self, archive: tarfile.TarFile) -> tarfile.TarInfo:
        self._limit()
        return cast(tarfile.TarInfo, super()._proc_gnulong(archive))  # type: ignore[misc]

    def _proc_pax(self, archive: tarfile.TarFile) -> tarfile.TarInfo:
        if self.type == tarfile.XGLTYPE:
            raise BundleError("It has a global pax header, which no bundle has.")
        self._limit()
        return cast(tarfile.TarInfo, super()._proc_pax(archive))  # type: ignore[misc]

    def _proc_sparse(self, archive: tarfile.TarFile) -> tarfile.TarInfo:
        raise BundleError("It has a sparse member, which no bundle has.")

    def _proc_gnusparse_00(self, *_: object) -> None:
        raise BundleError("It has a sparse member, which no bundle has.")

    _proc_gnusparse_01 = _proc_gnusparse_10 = _proc_gnusparse_00

    def _limit(self) -> None:
        if self.size > HEADER_LIMIT:
            raise BundleError(
                f"A member's header is over {HEADER_LIMIT // 1024} KiB, more than any "
                "bundle's: it isn't a bundle Iki reads."
            )


def _archive(path: Path) -> tarfile.TarFile:
    """The archive at ``path``, to read forward, each member's header as :class:`_Header`
    reads it."""
    return tarfile.open(path, "r|gz", tarinfo=_Header)


class _Admitted:
    """Each member as it comes: a regular file with a name a bundle has, and the members so
    far within ``limit`` bytes, uncompressed."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.total = 0

    def check(self, info: tarfile.TarInfo) -> tarfile.TarInfo:
        name = info.name
        if not info.isreg() or not (
            name in _CONTROL or _NDJSON.fullmatch(name) or _LISTED.fullmatch(name)
        ):
            raise BundleError(f"{name!r} isn't something a bundle holds.")
        self.total += info.size
        if self.total > self.limit:
            raise BundleError(
                f"It comes to more than {self.limit:,} bytes uncompressed, more than this "
                "deployment takes (IKI_BUNDLE_MAX_BYTES)."
            )
        return info


def _control(tar: tarfile.TarFile, info: tarfile.TarInfo | None, name: str, most: int) -> bytes:
    """``bundle.json`` or its signature, which must come first, in that order."""
    if info is None or info.name != name:
        if name == "bundle.json":
            raise BundleError("Its first member isn't bundle.json, so it isn't a bundle.")
        raise BundleError("It isn't signed (bundle.json.sig doesn't follow its bundle.json).")
    if info.size > most:
        raise BundleError(f"Its {name} is too large.")
    return _extract(tar, info).read()


def _manifest(manifest_bytes: bytes, signature: bytes) -> dict[str, Any]:
    """``bundle.json``, once it's of the format this reads and its signature checks out."""
    try:
        manifest = json.loads(manifest_bytes)
    except ValueError:
        raise BundleError("Its bundle.json isn't JSON.") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BundleError(
            f"Its bundle.json isn't of the bundle format this Iki reads ({FORMAT}): "
            "another Iki release made it. Export it again from an Iki that writes this one."
        )
    issues = schemas.check("bundle", manifest)
    if issues:
        raise BundleError(f"Its bundle.json isn't valid: {issues[0].message}")
    if not keys.verify(manifest["source"]["key"], signature, manifest_bytes):
        raise BundleError(
            "Its signature doesn't match its bundle.json: it was changed after it was signed."
        )
    return manifest


def _fixed(manifest: Mapping[str, Any]) -> dict[str, tuple[str, int]]:
    """The NDJSON members ``bundle.json`` lists, in its order: each one's SHA-256 and size."""
    fixed: dict[str, tuple[str, int]] = {}
    for m in manifest["members"]:
        if m["path"] in fixed:
            raise BundleError(f"Its bundle.json lists {m['path']} twice.")
        fixed[m["path"]] = (m["sha256"], int(m["size"]))
    if not fixed or list(fixed)[-1] != CONTENTS:
        raise BundleError(f"Its bundle.json doesn't list {CONTENTS} last.")
    if "inspection" not in manifest and "inspection.ndjson" in fixed:
        raise BundleError("The bundle contains inspection members without inspection metadata.")
    return fixed


def _listed(path: Path, manifest: Mapping[str, Any]) -> Generator[dict[str, Any]]:
    """The lines of ``contents.ndjson``, read from a second pass over the archive as the
    first reaches the members they list, once the first has checked its bytes: each later
    than the one before, so none is listed twice."""
    inspection = "inspection" in manifest
    before = ""
    with _archive(path) as tar:
        stream = _open(tar, CONTENTS)
        for number, line in enumerate(_split(stream, CONTENTS), start=1):
            try:
                row = json.loads(line)
            except ValueError:
                raise BundleError(f"Line {number} of {CONTENTS} isn't JSON.") from None
            if issues := schemas.check("bundle", row, part="content"):
                raise BundleError(f"Line {number} of {CONTENTS}: {issues[0].message}")
            name = row["path"]
            if name <= before:
                raise BundleError(f"{CONTENTS} lists {name} out of order, after {before}.")
            if name.startswith("blobs/") and name.rsplit("/", 1)[1] != row["sha256"]:
                raise BundleError(f"{name} holds bytes of another SHA-256.")
            if name.startswith("copies/") and not inspection:
                raise BundleError(
                    "The bundle contains inspection members without inspection metadata."
                )
            before = name
            yield row


def _extract(tar: tarfile.TarFile, info: tarfile.TarInfo) -> IO[bytes]:
    stream = tar.extractfile(info)
    if stream is None:
        raise BundleError(f"{info.name} can't be read.")
    return stream


def _hash(stream: IO[bytes]) -> tuple[str, int]:
    sha = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(CHUNK), b""):
        sha.update(chunk)
        size += len(chunk)
    return sha.hexdigest(), size


def _checked(stream: IO[bytes], name: str, sha256: str, size: int) -> Iterator[bytes]:
    sha = hashlib.sha256()
    read = 0
    try:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            sha.update(chunk)
            read += len(chunk)
            yield chunk
    except (tarfile.TarError, EOFError, OSError, zlib.error) as error:
        raise BundleError(f"It isn't a bundle Iki can read: {error}.") from None
    if (sha.hexdigest(), read) != (sha256, size):
        raise BundleError(f"{name} isn't what its bundle.json says: it was changed.")


def _file_hash(path: Path) -> tuple[str, int]:
    with path.open("rb") as stream:
        return _hash(stream)


def _open(tar: tarfile.TarFile, name: str) -> IO[bytes]:
    """The member ``name``, read on from where ``tar`` is: an archive is read forward only,
    as a lookup by name would read it to its end, then again from its start."""
    for info in tar:
        if info.name == name:
            return _extract(tar, info)
    raise BundleError(f"It has no {name}.")


def _split(stream: IO[bytes], member: str) -> Iterator[bytes]:
    while line := stream.readline(LINE_LIMIT + 1):
        if len(line) > LINE_LIMIT:
            raise BundleError(f"A line of {member} is longer than {LINE_LIMIT:,} bytes.")
        if line.strip():
            yield line

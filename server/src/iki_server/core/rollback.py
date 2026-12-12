"""Recovering the version an upgrade started from, after a problem is found (ADR 0344).

An upgrade's migrations begin only from a verified recovery point, and the migrator records
which in the deploy record, ``deployment.migration_started``: the point's signed evidence,
the source's build and its key versions. That record reaches the external audit stream as
well as the database, so it survives a database the upgrade damaged or lost.

Rolling back follows it, in order:

1. :func:`point_from_stream` (or :func:`point_from_database`) reads the deploy record into a
   rollback point: the backup and time to restore a new database at, the source image by
   digest, its plugin lockfile and key versions, and the archived file manifest.
2. The operator restores that database and runs the source image against it, fenced.
3. :func:`restore_versions` puts the manifest's file versions back where an upgrade wrote
   over them.
4. :func:`verify` checks the restored database against the record, with the source build:
   the restore point, the build, the keys, and that its records name exactly the manifest's
   file versions, at their bytes. ``check_restore --external --hashes`` follows it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from pydantic import BaseModel, ConfigDict, ValidationError

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent, Via
from iki_server.core import recovery, restore
from iki_server.files import storage
from iki_server.plugins.physical import PhysicalStep

SCHEMA: Literal["iki.rollback-point/v1"] = "iki.rollback-point/v1"
#: Recorded in the restored database once it passes :func:`verify`.
VERIFIED = "deployment.rollback_verified"
#: Recorded when :func:`restore_versions` made a manifest's version current again.
FILES_RESTORED = "recovery.file_versions_restored"
#: The logger the audit stream is written under (:mod:`iki_server.audit.log`).
STREAM = "iki.audit"


class RollbackError(Exception):
    """The deploy record or manifest can't be used: the operator corrects what it names."""


class Point(BaseModel):
    """What to recover: the recovery point a deployment attempt started from."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["iki.rollback-point/v1"] = SCHEMA
    #: The deploy record's audit ID.
    attempt: UUID
    attempted_at: datetime | None
    #: Whether the attempt's migrations finished (a problem found afterwards), or not (they
    #: failed part way).
    finished: bool
    recovery: recovery.Evidence
    source: dict[str, Any]
    source_key_versions: dict[str, Any]
    candidate: dict[str, Any]

    def describe(self) -> list[str]:
        """What the operator restores, for people."""
        point = self.recovery
        lockfile = self.source.get("plugin_lockfile_sha256") or "none"
        deployment = self.source_key_versions.get("deployment") or {}
        plan = self.candidate.get("word_index_plan") or []
        return [
            f"Deployment attempt {self.attempt}"
            + (f" at {self.attempted_at.isoformat()}" if self.attempted_at else "")
            + (
                ", whose migrations finished."
                if self.finished
                else ", whose migrations didn't finish."
            ),
            f"Restore a new database from {point.backup} at {point.restorable_at.isoformat()}.",
            f"Run the source server image {self.source['image_digest']}.",
            f"Its plugin lockfile has SHA-256 {lockfile}.",
            "Its encryption keys have the fingerprints "
            + ", ".join(self.source_key_versions.get("encryption") or ["(none)"])
            + ".",
            *(f"Use {name} at {version}." for name, version in sorted(deployment.items())),
            *(
                f"Candidate planned to {PhysicalStep.model_validate(step).describe()}."
                for step in plan
            ),
            f"Recover file versions from the manifest {point.manifest} "
            f"(SHA-256 {point.manifest_sha256}, {point.files_checked} versions).",
        ]


def _point(started: dict[str, Any], attempt: str, at: datetime | None, finished: bool) -> Point:
    try:
        candidate = dict(started["candidate"])
        if "word_index_plan" in started:
            candidate["word_index_plan"] = started["word_index_plan"]
        return Point(
            attempt=UUID(attempt),
            attempted_at=at,
            finished=finished,
            recovery=started["recovery"],
            source=started["source"],
            source_key_versions=started["source_key_versions"],
            candidate=candidate,
        )
    except (KeyError, TypeError, ValueError, ValidationError) as error:
        raise RollbackError(
            f"The deploy record {attempt} doesn't name a whole recovery point."
        ) from error


def _chosen(found: dict[str, Any], attempt: UUID | None, where: str) -> str:
    if attempt is not None:
        if str(attempt) not in found:
            raise RollbackError(f"{where} has no deploy record {attempt}.")
        return str(attempt)
    if not found:
        raise RollbackError(
            f"{where} has no deploy record ({recovery.STARTED}). An attempt made with an "
            "emergency override has no recovery point to return to."
        )
    earliest = datetime.min.replace(tzinfo=UTC)
    return max(found, key=lambda key: found[key][1] or earliest)


def stream_events(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """The audit events among a log stream's lines. Other loggers' lines, and lines that
    aren't JSON (a command's own output), are skipped: a log archive holds both."""
    for line in lines:
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("logger") == STREAM and event.get("audit_id"):
            yield event


def point_from_stream(lines: Iterable[str], attempt: UUID | None = None) -> Point:
    """The rollback point from the external audit stream, as a log archive keeps it: one
    JSON object per line. A line shipped twice is one event; two different events with one
    audit ID mean the archive can't be trusted for this."""
    started: dict[str, tuple[dict[str, Any], datetime | None]] = {}
    finished: set[str] = set()
    seen: dict[str, str] = {}
    for event in stream_events(lines):
        identity = str(event["audit_id"])
        canonical = json.dumps(
            {k: event.get(k) for k in ("event", "data", "actor", "via")}, sort_keys=True
        )
        if seen.setdefault(identity, canonical) != canonical:
            raise RollbackError(f"The audit stream holds two different events with ID {identity}.")
        data = event.get("data") or {}
        if event.get("event") == recovery.STARTED:
            stamp = event.get("timestamp")
            at = datetime.fromisoformat(stamp) if isinstance(stamp, str) else None
            started[identity] = (data, at)
        elif event.get("event") == recovery.FINISHED and data.get("started"):
            finished.add(str(data["started"]))
    chosen = _chosen(started, attempt, "The audit stream")
    data, at = started[chosen]
    return _point(data, chosen, at, chosen in finished)


def point_from_database(attempt: UUID | None = None) -> Point:
    """The rollback point from this database's audit history: the failed deployment's, if
    it can still be read."""
    found = {
        str(event.pk): (event.data, event.occurred_at)
        for event in AuditEvent.objects.filter(action=recovery.STARTED)
    }
    chosen = _chosen(found, attempt, "This database")
    data, at = found[chosen]
    done = AuditEvent.objects.filter(action=recovery.FINISHED, data__started=chosen).exists()
    return _point(data, chosen, at, done)


def read_point(text: str) -> Point:
    try:
        return Point.model_validate_json(text)
    except ValidationError as error:
        raise RollbackError(
            "The rollback point can't be read. Supply the JSON rollback_point wrote."
        ) from error


# --- The manifest ------------------------------------------------------------------------------


def read_manifest(text: str, point: Point) -> list[dict[str, Any]]:
    """The manifest's lines, once its SHA-256 is the one the deploy record's signed evidence
    names: a manifest from another point, or changed since, is refused."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    if not hmac.compare_digest(digest, point.recovery.manifest_sha256):
        raise RollbackError(
            f"The manifest's SHA-256 is {digest}, not {point.recovery.manifest_sha256} as the "
            "deploy record's recovery point says: use the manifest archived with that point."
        )
    lines = []
    for number, line in enumerate(text.splitlines(), start=1):
        try:
            entry = json.loads(line)
            if set(entry) != {"uri", "version", "pinned", "bytes", "sha256"}:
                raise ValueError(line)
        except ValueError as error:
            raise RollbackError(f"Line {number} of the manifest isn't a file version.") from error
        lines.append(entry)
    if len(lines) != point.recovery.files_checked:
        raise RollbackError(
            f"The manifest has {len(lines)} versions, not the {point.recovery.files_checked} "
            "the recovery point verified."
        )
    return lines


def _not_the_failed_database(point: Point) -> None:
    if AuditEvent.objects.filter(pk=point.attempt).exists():
        raise RollbackError(
            "This database holds the deployment attempt itself: connect to the database "
            "restored at the recovery point, not the one the attempt changed."
        )


def restore_versions(
    point: Point, manifest: list[dict[str, Any]], *, operator: str, reason: str, dry_run: bool
) -> restore.Check:
    """Make each unpinned object's manifest version current again where it isn't: an object
    the records read without a version (a run's kept file, an export) that something wrote
    over after the point. Pinned versions resolve by ID, so they're only checked; a missing
    one is named, for the operator to recover from the store's own versions or soft delete,
    or the recovery copies. Nothing is deleted: the later version stays, as an earlier one."""
    _not_the_failed_database(point)
    operator = recovery._operator(operator)
    if not dry_run and not 1 <= len(reason.strip()) <= 1000:
        raise RollbackError("Say why, in up to 1000 characters.")
    found = restore.Check("File versions")
    restored: list[str] = []
    for entry in manifest:
        found.checked += 1
        bucket_name, key = storage.split_uri(entry["uri"])
        try:
            wanted = storage.head(bucket_name, key, entry["version"])
            if wanted is None or wanted["size"] != entry["bytes"]:
                found.problem(
                    f"{entry['uri']}: version {entry['version']} is gone from {bucket_name}. "
                    "Recover it from the store's earlier versions or the recovery copies."
                )
                continue
            if entry["pinned"]:
                continue
            current = storage.head(bucket_name, key)
            if current is not None and current["version"] == entry["version"]:
                continue
            if current is not None and _bytes_match(bucket_name, key, current["version"], entry):
                continue
            if dry_run:
                restored.append(entry["uri"])
                continue
            now = storage.restore_version(bucket_name, key, entry["version"])
            if not _bytes_match(bucket_name, key, now, entry):
                found.problem(f"{entry['uri']}: restored, but its bytes aren't the manifest's.")
                continue
            restored.append(entry["uri"])
        except Exception as error:
            found.problem(f"{entry['uri']}: couldn't be read or restored ({type(error).__name__})")
    verb = "would be made current" if dry_run else "made current again"
    found.note = f"{len(restored)} earlier versions {verb}."
    if restored and not dry_run:
        with transaction.atomic(), audit.using(audit.Context(via=Via.CLI, actor_label=operator)):
            audit.record(
                FILES_RESTORED,
                data={
                    "operator": operator,
                    "reason": reason.strip(),
                    "attempt": str(point.attempt),
                    "manifest_sha256": point.recovery.manifest_sha256,
                    "restored": len(restored),
                    "checked": found.checked,
                },
            )
    return found


def _bytes_match(bucket_name: str, key: str, version: str, entry: dict[str, Any]) -> bool:
    sha256, size = storage.digest_object(bucket_name, key, version)
    return bool(size == entry["bytes"] and hmac.compare_digest(sha256, entry["sha256"]))


# --- Verifying the restored database ----------------------------------------------------------


def _signed(point: Point) -> bool:
    """Whether the deploy record's evidence carries the source key's signature: the record
    came from this deployment and wasn't changed in the archive."""
    fingerprints = point.source_key_versions.get("encryption") or []
    for key in settings.IKI_ENCRYPTION_KEYS:
        if fingerprints and hashlib.sha256(key.encode()).hexdigest() == fingerprints[0]:
            expected = point.recovery.signature_for(key)
            return hmac.compare_digest(point.recovery.signature, expected)
    return False


def _record(point: Point) -> restore.Check:
    found = restore.Check("Deploy record")
    found.checked = 1
    if not _signed(point):
        found.problem(
            "Its recovery point isn't signed by the source's encryption key: the record was "
            "changed, or IKI_ENCRYPTION_KEYS aren't the source's."
        )
    marker = AuditEvent.objects.filter(pk=point.recovery.marker, action=recovery.MARKER).first()
    if marker is None:
        found.problem(
            f"The recovery marker {point.recovery.marker} isn't in this database: it was "
            "restored to a time before the point, or from another deployment."
        )
        return found
    if marker.occurred_at > point.recovery.restorable_at:
        found.problem("The marker is after the point the record names.")
    if marker.data.get("source") != point.source:
        found.problem("The record's source build isn't the one the marker recorded.")
    if marker.data.get("key_versions") != point.source_key_versions:
        found.problem("The record's key versions aren't the ones the marker recorded.")
    return found


def _restore_point(point: Point) -> restore.Check:
    found = restore.Check("Restore point")
    found.checked = 1
    if AuditEvent.objects.filter(pk=point.attempt).exists():
        found.problem(
            "This database holds the deployment attempt: it's the one the attempt changed, or "
            "was restored to a time after the attempt began."
        )
    marker = AuditEvent.objects.filter(pk=point.recovery.marker, action=recovery.MARKER).first()
    if marker is None:
        return found
    if AuditEvent.objects.filter(
        action__in=(recovery.STARTED, recovery.BYPASSED), occurred_at__gte=marker.occurred_at
    ).exists():
        found.problem("A deployment attempt began after the marker in this database.")
    if recovery.migration_revision() != marker.data.get("migration_revision"):
        found.problem(
            "Its applied migrations aren't the ones the marker recorded: it isn't at the "
            "source's schema."
        )
    return found


def _build(point: Point, image: str) -> restore.Check:
    """The source build: the image this runs, its plugins, and the plugins the database was
    last synchronized with (ADR 0181)."""
    from iki_server.plugins import baseline

    found = restore.Check("Source build")
    found.checked = 1
    try:
        running = recovery.build_identity(image)
    except recovery.RecoveryError as error:
        found.problem(str(error))
        return found
    names = {
        "image_digest": "server image",
        "plugin_lockfile_sha256": "plugin lockfile",
        "version": "Iki version",
        "build_revision": "build revision",
    }
    for key, name in names.items():
        if running.get(key) != point.source.get(key):
            found.problem(
                f"Its {name} is {running.get(key) or 'none'}, not the source's "
                f"{point.source.get(key) or 'none'}."
            )
    same_digest = running.get("plugin_lockfile_sha256") == point.source.get(
        "plugin_lockfile_sha256"
    )
    if same_digest and running.get("plugin_lockfile") != point.source.get("plugin_lockfile"):
        found.problem("Its plugins aren't the ones the source's lockfile pins.")
    synced = baseline.current()
    expected = point.source.get("plugin_lockfile_sha256")
    if expected and (synced is None or synced[0] != expected):
        found.problem(
            "The database's plugins were last synchronized with lockfile "
            f"{synced[0] if synced else 'none'}, not the source's {expected}."
        )
    if not found.ok:
        found.note = "Run the source image by digest, as the deploy record names it."
    return found


def _keys(point: Point) -> restore.Check:
    found = restore.Check("Key versions")
    found.checked = 1
    keys = recovery.key_versions()
    if keys["encryption"] != point.source_key_versions.get("encryption"):
        found.problem("IKI_ENCRYPTION_KEYS aren't the source's, in the source's order.")
    if keys["deployment"] != point.source_key_versions.get("deployment"):
        found.problem(
            "The deployment's secret versions aren't the ones the record names: "
            "set migrate.recovery.keyVersions and the secrets to those versions."
        )
    return found


def _files(manifest: list[dict[str, Any]]) -> restore.Check:
    """The restored records name exactly the manifest's file versions, and each reads back
    at its bytes. An unpinned object may be a newer version with the same bytes: restoring
    an earlier version makes a new one."""
    named: list[tuple[restore.Stored, str]] = []
    found = restore.files(
        sample=None,
        hashes=True,
        external=True,
        keep_version=lambda stored, version: named.append((stored, version)),
    )
    found.name = "File versions"

    def identity(uri: str, pinned: bool, size: int, sha256: str) -> tuple[str, bool, int, str]:
        return (uri, pinned, size, sha256)

    expected = Counter(identity(e["uri"], e["pinned"], e["bytes"], e["sha256"]) for e in manifest)
    versions = {(e["uri"], e["sha256"]): e["version"] for e in manifest if e["pinned"]}
    actual = Counter(
        identity(stored.storage_uri, bool(stored.version), stored.size, stored.sha256)
        for stored, _ in named
    )
    for uri, _, _, _ in sorted((expected - actual).elements()):
        found.problem(f"{uri}: the recovery point named it, and these records don't.")
    for uri, _, _, _ in sorted((actual - expected).elements()):
        found.problem(f"{uri}: these records name it, and the recovery point didn't.")
    for stored, version in named:
        pinned = versions.get((stored.storage_uri, stored.sha256))
        if stored.version and pinned is not None and pinned != version:
            found.problem(f"{stored.storage_uri}: pinned to {version}, not {pinned}.")
    if not found.ok:
        found.note = (
            "Restore the database the record names, then the manifest's versions "
            "(restore_file_versions)."
        )
    return found


def verify(
    point: Point,
    image: str,
    manifest: list[dict[str, Any]],
    *,
    operator: str = "",
) -> restore.Report:
    """Check the restored database against the deploy record, read-only, with the source
    build. With an operator, a pass is recorded in it (``deployment.rollback_verified``)."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        marker = AuditEvent.objects.filter(pk=point.recovery.marker, action=recovery.MARKER).first()
        indexes = recovery.check_word_indexes(marker.data if marker else {})
        report = restore.Report(
            checks=[
                _record(point),
                _restore_point(point),
                _build(point, image),
                _keys(point),
                indexes,
                _files(manifest),
            ],
            data_until=restore.data_until(point.recovery.restorable_at),
            counts=restore.counts(point.recovery.restorable_at),
        )
    if report.ok and operator:
        operator = recovery._operator(operator)
        with transaction.atomic(), audit.using(audit.Context(via=Via.CLI, actor_label=operator)):
            audit.record(
                VERIFIED,
                data={
                    "operator": operator,
                    "attempt": str(point.attempt),
                    "marker": str(point.recovery.marker),
                    "restorable_at": point.recovery.restorable_at.isoformat(),
                    "backup": point.recovery.backup,
                    "manifest_sha256": point.recovery.manifest_sha256,
                    "word_indexes_checked": indexes.checked,
                    "word_index_plan": point.candidate.get("word_index_plan"),
                    "source": {
                        k: point.source.get(k)
                        for k in ("image_digest", "plugin_lockfile_sha256", "version")
                    },
                },
            )
    return report


def as_text(point: Point, *, one_line: bool = False) -> str:
    """The rollback point's JSON: on one line for a script reading it among log lines."""
    return point.model_dump_json(indent=None if one_line else 2) + "\n"

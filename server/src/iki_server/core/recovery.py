"""Evidence from a restored copy, and the gate that runs before a deployment writes."""

import hashlib
import hmac
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from iki_server import __version__
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent, Via
from iki_server.core import restore
from iki_server.entities import evaluators, registry
from iki_server.plugins import physical

# Session lock covers even core migrations that must run outside a transaction.
DEPLOY_LOCK = 724903700299644210
MAX_AGE = timedelta(hours=24)
DIGEST = r"^sha256:[a-f0-9]{64}$"
SHA256 = r"^[a-f0-9]{64}$"
MARKER = "recovery.point_prepared"
DRILL = "recovery.drill_passed"
DRILL_FAILED = "recovery.drill_failed"
STARTED = "deployment.migration_started"
BYPASSED = "deployment.recovery_overridden"
FINISHED = "deployment.migration_finished"
SCHEMA_MIGRATED = "deployment.schema_migrated"
UNCHANGED = "deployment.unchanged"


class RecoveryError(Exception):
    """An operator can correct the evidence or explicitly override the gate."""


@dataclass(frozen=True)
class Unchanged:
    """A run that deploys the build this database last finished deploying, with nothing to
    migrate: proved from the database and the running build, never declared (ADR 0344's
    2026-12-07 amendment). Only ``upgrade_preflight.unchanged`` makes one."""

    deployed: AuditEvent
    compared: dict[str, Any]


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marker: UUID
    restorable_at: datetime
    verified_at: datetime
    backup: str = Field(min_length=1, max_length=500)
    manifest: str = Field(min_length=1, max_length=500)
    manifest_sha256: str = Field(pattern=SHA256)
    files_checked: int = Field(ge=0)
    signature: str = Field(pattern=SHA256)

    def signature_for(self, key: str) -> str:
        payload = self.model_dump_json(exclude={"signature"})
        return hmac.digest(
            key.encode(), f"iki/recovery-point/v1\0{payload}".encode(), "sha256"
        ).hex()


class Measured(BaseModel):
    """What a drill measured against the recovery targets (ADR 0375): data lost, from the
    declared incident back to the newest record and file the restore holds, and time
    taken, from the incident to the first plugin job passing on the restored deployment."""

    model_config = ConfigDict(extra="forbid")

    incident_at: datetime
    restored_to: datetime
    newest_record_at: datetime
    newest_file_at: datetime | None = None
    recovered_at: datetime
    data_lost_seconds: float = Field(ge=0)
    time_taken_seconds: float = Field(ge=0)
    rpo_seconds: int = Field(gt=0)
    rto_seconds: int = Field(gt=0)

    @model_validator(mode="after")
    def _consistent(self) -> "Measured":
        held = [t for t in (self.newest_record_at, self.newest_file_at) if t is not None]
        # The kind restored least recently bounds what was lost.
        newest = min(held)
        if not max(held) <= self.restored_to <= self.incident_at <= self.recovered_at:
            raise ValueError(
                "Times must run newest record and file, restore point, incident, recovery."
            )
        if abs((self.incident_at - newest).total_seconds() - self.data_lost_seconds) > 1:
            raise ValueError("data_lost_seconds isn't the incident less the newest record or file.")
        taken = (self.recovered_at - self.incident_at).total_seconds()
        if abs(taken - self.time_taken_seconds) > 1:
            raise ValueError("time_taken_seconds isn't the recovery less the incident.")
        return self

    @property
    def within_targets(self) -> bool:
        return self.data_lost_seconds <= self.rpo_seconds and (
            self.time_taken_seconds <= self.rto_seconds
        )


def read_measured(filename: str) -> Measured:
    try:
        with Path(filename).open("rb") as stream:
            return Measured.model_validate_json(stream.read(16384))
    except (OSError, ValidationError) as error:
        raise RecoveryError(f"The drill's measurements cannot be read: {error}") from error


@contextmanager
def deploy_lock() -> Iterator[None]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [DEPLOY_LOCK])
        if not cursor.fetchone()[0]:
            raise RecoveryError("Another migration or recovery preparation is in progress.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [DEPLOY_LOCK])


def migration_revision(applied: set[tuple[str, str]] | None = None) -> str:
    if applied is None:
        applied = set(MigrationRecorder(connection).applied_migrations())
    return hashlib.sha256(json.dumps(sorted(applied)).encode()).hexdigest()


def database_identity() -> list[str]:
    # A restored clone has a different database name or endpoint. Record server addresses as
    # well so an operator cannot accidentally check the source through a different DNS name.
    with connection.cursor() as cursor:
        cursor.execute("SELECT COALESCE(host(inet_server_addr()), ''), current_database()")
        address, name = cursor.fetchone()
    return [str(connection.settings_dict["HOST"]), address, name]


def image_digest(image: str) -> str:
    digest = image.rsplit("@", 1)[-1]
    if not re.fullmatch(DIGEST, digest):
        raise RecoveryError("Supply a server image pinned to its sha256 digest.")
    return digest


def build_identity(image: str) -> dict[str, Any]:
    lock = registry.installed()
    build = {
        "image_digest": image_digest(image),
        "plugin_lockfile": lock["lock"] if lock else None,
        "plugin_lockfile_sha256": lock["lockfile_sha256"] if lock else None,
    }
    if settings.IKI_BUILD_REVISION:
        build.update(version=__version__, build_revision=settings.IKI_BUILD_REVISION)
    return build


def key_versions() -> dict[str, Any]:
    # Fingerprint only the high-entropy Fernet keys, in order, so rotation is visible.
    # Other deployment keys are identified by operator-supplied, immutable secret versions.
    return {
        "encryption": [
            hashlib.sha256(key.encode()).hexdigest() for key in settings.IKI_ENCRYPTION_KEYS
        ],
        "deployment": settings.IKI_RECOVERY_KEY_VERSIONS,
    }


def _marker(marker: UUID) -> AuditEvent:
    found = AuditEvent.objects.filter(pk=marker, action=MARKER).first()
    if found is None:
        raise RecoveryError("The recovery marker is missing from this database.")
    return found


def _operator(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= 254:
        raise RecoveryError("Supply the responsible operator or automation identity.")
    return value


def prepare(image: str, operator: str) -> AuditEvent:
    build = build_identity(image)
    keys = key_versions()
    if settings.IKI_ENVIRONMENT not in {"dev", "test", "build"} and not keys["deployment"]:
        raise RecoveryError("Set the immutable deployment key versions before preparing a point.")
    operator = _operator(operator)
    with deploy_lock(), audit.using(audit.Context(via=Via.CLI, actor_label=operator)):
        last = AuditEvent.objects.filter(action=FINISHED).first()
        last_digest = last.data["candidate"]["image_digest"] if last else None
        if last_digest and last_digest != build["image_digest"]:
            raise RecoveryError("Prepare the point using the currently deployed server image.")
        return audit.record(
            MARKER,
            data={
                "operator": operator,
                "source": build,
                "database": database_identity(),
                "migration_revision": migration_revision(),
                "word_indexes": physical.snapshot(),
                "key_versions": keys,
            },
        )


def _time(value: str) -> datetime:
    try:
        parsed = parse_datetime(value)
    except ValueError:
        parsed = None
    if parsed is None or timezone.is_naive(parsed):
        raise RecoveryError("Supply the restore time as an RFC 3339 timestamp with an offset.")
    return parsed


def verify(
    marker: UUID,
    image: str,
    restorable_at: str,
    backup: str,
    manifest: str,
    output: TextIO,
) -> Evidence:
    """Check the restored database with the source build, and pin every checked object."""
    point = _time(restorable_at)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        found = _marker(marker)
        endpoint, address, name = database_identity()
        source_endpoint, source_address, source_name = found.data["database"]
        if name == source_name and (endpoint == source_endpoint or address == source_address):
            raise RecoveryError("Connect to the isolated restored copy to verify the point.")
        if not found.occurred_at <= point <= timezone.now():
            raise RecoveryError("The restore time must be after the marker and at or before now.")
        if build_identity(image) != found.data["source"]:
            raise RecoveryError("Use the source deployment's image when checking the copy.")
        if migration_revision() != found.data["migration_revision"]:
            raise RecoveryError("The restored copy is at a different migration revision.")
        if key_versions() != found.data["key_versions"]:
            raise RecoveryError("Use the source deployment's key versions when checking the copy.")
        for check in (
            restore.schema(),
            restore.encryption(),
            check_word_indexes(found.data),
        ):
            if not check.ok:
                raise RecoveryError(f"{check.name}: {'; '.join(check.problems)}")

        digest = hashlib.sha256()

        def version(stored: restore.Stored, version: str) -> None:
            line = (
                json.dumps(
                    {
                        "uri": stored.storage_uri,
                        "version": version,
                        "pinned": bool(stored.version),
                        "bytes": stored.size,
                        "sha256": stored.sha256,
                    },
                    sort_keys=True,
                )
                + "\n"
            )
            digest.update(line.encode())
            output.write(line)

        files = restore.files(sample=None, hashes=True, external=True, keep_version=version)
        if not files.ok:
            raise RecoveryError(
                f"{files.name}: {files.problem_count} failed. {'; '.join(files.problems)}"
            )
    evidence = Evidence(
        marker=marker,
        restorable_at=point,
        verified_at=timezone.now(),
        backup=backup,
        manifest=manifest,
        manifest_sha256=digest.hexdigest(),
        files_checked=files.checked,
        signature="0" * 64,
    )
    return evidence.model_copy(
        update={"signature": evidence.signature_for(settings.IKI_ENCRYPTION_KEYS[0])}
    )


def check_word_indexes(marker: dict[str, Any]) -> restore.Check:
    found = restore.Check("Release word indexes")
    expected = marker.get("word_indexes")
    if expected is None:
        found.note = "The source recovery marker predates word-index evidence."
        return found
    was = {index["name"]: index for index in expected}
    now = {index["name"]: index for index in physical.snapshot()}
    names = sorted(was.keys() | now.keys())
    found.checked = len(names)
    for name in names:
        if was.get(name) != now.get(name):
            found.problem(f"Word index {name} differs from the source recovery marker.")
    return found


def read_evidence(filename: str) -> Evidence:
    if not filename:
        raise RecoveryError("No verified recovery point was supplied.")
    try:
        with Path(filename).open("rb") as stream:
            return Evidence.model_validate_json(stream.read(16384))
    except (OSError, ValidationError) as error:
        raise RecoveryError(
            "The recovery evidence cannot be read. Supply the JSON from verify_recovery_point."
        ) from error


def check_evidence(evidence: Evidence) -> AuditEvent:
    found = _marker(evidence.marker)
    source_endpoint, _, source_name = found.data["database"]
    endpoint, _, name = database_identity()
    if (endpoint, name) != (source_endpoint, source_name):
        raise RecoveryError("The recovery evidence belongs to a different database.")
    primary = found.data["key_versions"]["encryption"][0]
    key = next(
        (
            key
            for key in settings.IKI_ENCRYPTION_KEYS
            if hashlib.sha256(key.encode()).hexdigest() == primary
        ),
        None,
    )
    if key is None or not hmac.compare_digest(evidence.signature, evidence.signature_for(key)):
        raise RecoveryError("The recovery evidence signature does not match the source key.")
    now = timezone.now()
    if (
        timezone.is_naive(evidence.restorable_at)
        or timezone.is_naive(evidence.verified_at)
        or not found.occurred_at <= evidence.restorable_at <= evidence.verified_at <= now
    ):
        raise RecoveryError("The evidence's restore or verification time is invalid.")
    if now - evidence.restorable_at > MAX_AGE:
        raise RecoveryError("The verified recovery point is over 24 hours old.")
    if migration_revision() != found.data["migration_revision"]:
        raise RecoveryError("The deployment's migration revision changed after the recovery point.")
    if not check_word_indexes(found.data).ok:
        raise RecoveryError("The deployment's word indexes changed after the recovery point.")
    if AuditEvent.objects.filter(
        action__in=(STARTED, BYPASSED), occurred_at__gte=found.occurred_at
    ).exists():
        raise RecoveryError("A migration began after this recovery marker. Prepare a new point.")
    return found


def record_drill(
    evidence: Evidence, operator: str, extra: dict[str, Any] | None = None
) -> AuditEvent | None:
    """Records a verified drill once per marker. ``extra``, such as the installer's restore
    test's timings, is kept with it, and each such test is recorded: a later pass of the
    same point ends an earlier failure."""
    operator = _operator(operator)
    with deploy_lock(), audit.using(audit.Context(via=Via.CLI, actor_label=operator)):
        check_evidence(evidence)
        recorded = AuditEvent.objects.filter(action=DRILL, data__marker=str(evidence.marker))
        if extra is None and recorded.exists():
            return None
        return audit.record(
            DRILL, data={**evidence.model_dump(mode="json"), "operator": operator, **(extra or {})}
        )


def _references() -> dict[str, str]:
    """The Helm release revision and the UID of this execution of its Job."""
    return {
        key: value
        for key in ("release", "execution")
        if (value := os.environ.get("IKI_MIGRATION_" + key.upper()))
    }


def authorize(
    *,
    filename: str,
    image: str,
    override_reason: str,
    operator: str,
    unchanged: Unchanged | None = None,
    word_index_plan: list[physical.PhysicalStep] | None = None,
) -> AuditEvent | None:
    """Call under the deploy lock, in autocommit, before even core migrations.

    A run with neither evidence nor an override that ``unchanged`` proved changes nothing
    needs no recovery point: there's nothing a point would recover. It records that instead.
    """
    if not MigrationRecorder(connection).applied_migrations():
        return None
    candidate = build_identity(image) if image else {"image_digest": None}
    plan = [step.model_dump(mode="json") for step in word_index_plan or ()]
    if connection.in_atomic_block or not connection.get_autocommit():
        raise RecoveryError("Run deployment migrations outside a transaction.")
    with audit.cli():
        if unchanged is not None and not (filename or override_reason or operator):
            if unchanged.compared["image_digest"] != candidate["image_digest"]:
                raise RecoveryError("The unchanged deployment's proof names another build.")
            return audit.record(
                UNCHANGED,
                data={
                    **_references(),
                    "candidate": candidate,
                    "deployed": str(unchanged.deployed.pk),
                    "compared": unchanged.compared,
                    "key_versions": key_versions(),
                },
            )
        if override_reason or operator:
            if filename or not 1 <= len(override_reason.strip()) <= 1000:
                raise RecoveryError(
                    "An emergency override needs a reason (up to 1000 characters), an operator "
                    "and no recovery evidence file."
                )
            operator = _operator(operator)
            with audit.using(audit.Context(via=Via.CLI, actor_label=operator)):
                return audit.record(
                    BYPASSED,
                    data={
                        **_references(),
                        "operator": operator,
                        "reason": override_reason.strip(),
                        "candidate": candidate,
                        "word_index_plan": plan,
                        "key_versions": key_versions(),
                    },
                )
        try:
            if not image:
                raise RecoveryError("The candidate server image has no pinned digest.")
            evidence = read_evidence(filename)
            marker = check_evidence(evidence)
        except RecoveryError as error:
            raise RecoveryError(
                f"{error} Migrations stopped. See the disaster recovery runbook to prepare "
                "a verified point or record an emergency override."
            ) from error
        return audit.record(
            STARTED,
            data={
                **_references(),
                "candidate": candidate,
                "word_index_plan": plan,
                "candidate_key_versions": key_versions(),
                "recovery": evidence.model_dump(mode="json"),
                "source": marker.data["source"],
                "source_key_versions": marker.data["key_versions"],
            },
        )


def finish(
    start: AuditEvent | None, image: str, *, word_indexes: list[physical.AppliedStep] | None = None
) -> None:
    if (
        start is not None
        and start.action == UNCHANGED
        and migration_revision() != start.data["compared"]["migration_revision"]
    ):
        raise RecoveryError(
            "A deployment proved unchanged changed the applied migrations. Check the database "
            "against its recovery point before serving from it."
        )
    with audit.cli():
        audit.record(
            # Only a deployment with a candidate is a source for upgrade preflight.
            FINISHED if start is not None or image else SCHEMA_MIGRATED,
            data={
                **_references(),
                "started": str(start.pk) if start else None,
                "migration_revision": migration_revision(),
                "word_indexes": [item.model_dump(mode="json") for item in word_indexes or ()],
                "candidate": start.data["candidate"]
                if start
                else build_identity(image)
                if image
                else {"image_digest": None},
                # What works out computed values and checks rules from here (ADR 0419).
                "evaluator": evaluators.described(),
            },
        )

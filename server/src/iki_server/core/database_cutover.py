"""Seal, verify and reconnect one fenced PostgreSQL database."""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone
from pydantic import AwareDatetime, Field, ValidationError

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent, Via
from iki_server.core import cutover_data, recovery, recovery_mode, restore
from iki_server.core.cutover_data import CutoverError, Digest, EvidenceModel
from iki_server.plugins.models import PluginBaseline
from iki_server.plugins.upgrade_preflight import UpgradeBuild

SEALED = "deployment.database_cutover_sealed"
MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
LSN = Annotated[str, Field(pattern=r"^[0-9A-Fa-f]{1,8}/[0-9A-Fa-f]{1,8}$")]
Label = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Operation = Literal["seal", "verify", "confirm", "rollback"]


class Database(EvidenceModel):
    endpoint: str
    address: str
    port: int
    name: str
    oid: int
    started_at: AwareDatetime

    @classmethod
    def current(cls) -> Database:
        endpoint, address, name = recovery.database_identity()
        if not address:
            raise CutoverError("endpoint_unavailable", "Use a direct TCP connection to PostgreSQL.")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('port')::integer, oid, pg_postmaster_start_time() "
                "FROM pg_database WHERE datname = current_database()"
            )
            port, oid, started_at = cursor.fetchone()
        return cls(
            endpoint=endpoint,
            address=address,
            port=port,
            name=name,
            oid=oid,
            started_at=started_at,
        )

    def same_server_database(self, other: Database) -> bool:
        return (self.address, self.port, self.name) == (other.address, other.port, other.name) or (
            self.started_at,
            self.oid,
        ) == (other.started_at, other.oid)


class Build(EvidenceModel):
    identity: UpgradeBuild
    deployment: UUID
    migration_revision: Digest
    encryption_keys: list[Digest]
    deployment_keys: dict[str, str]


class FileEvidence(EvidenceModel):
    checked: int
    sha256: Digest


class Seal(EvidenceModel):
    schema_version: Literal["iki.database-cutover-seal/v1"] = "iki.database-cutover-seal/v1"
    source: Database
    build: Build
    recovery: recovery.Evidence
    pause: UUID
    marker: UUID
    sealed_at: AwareDatetime
    source_lsn: LSN
    postgres_major: int
    state: cutover_data.DatabaseState
    files: FileEvidence
    signature: Digest = "0" * 64


class CopyPosition(EvidenceModel):
    reference: Label
    reached_source_lsn: LSN


class Reason(EvidenceModel):
    code: str
    message: str


class Difference(EvidenceModel):
    kind: Literal["table", "sequence", "functions", "views", "usage", "files"]
    name: str
    fields: list[str]


class AuditWrite(EvidenceModel):
    id: UUID
    at: AwareDatetime
    action: str


class Report(EvidenceModel):
    schema_version: Literal["iki.database-cutover-report/v1"] = "iki.database-cutover-report/v1"
    operation: Operation
    verdict: Literal["passed", "failed"] = "failed"
    checked_at: AwareDatetime = Field(default_factory=timezone.now)
    source: Database | None = None
    destination: Database | None = None
    marker: UUID | None = None
    source_lsn: LSN | None = None
    seal_signature: Digest | None = None
    sealed_at: AwareDatetime | None = None
    recovery_at: AwareDatetime | None = None
    files: FileEvidence | None = None
    usage: cutover_data.JournalEvidence | None = None
    build: Build | None = None
    pause: UUID | None = None
    copy_position: CopyPosition | None = None
    reasons: list[Reason] = Field(default_factory=list)
    differences: list[Difference] = Field(default_factory=list)
    later_audit_writes: list[AuditWrite] = Field(default_factory=list)
    more_audit_writes: bool = False
    approval: Digest | None = None

    def fail(self, error: CutoverError) -> Report:
        self.verdict = "failed"
        self.reasons.append(Reason(code=error.code, message=str(error)))
        self.approval = None
        return self


def _signature(model: Seal | Report, field: str) -> str:
    # Match the preflight's drift binding using canonical JSON and a scoped signing key.
    payload = cutover_data.digest(model.model_dump(mode="json", exclude={field}))
    return hmac.digest(
        settings.IKI_ENCRYPTION_KEYS[0].encode(),
        f"{model.schema_version}\0{payload}".encode(),
        "sha256",
    ).hex()


def _read[T: EvidenceModel](path: Path, model: type[T]) -> T:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_EVIDENCE_BYTES + 1)
        if len(data) > MAX_EVIDENCE_BYTES:
            raise ValueError("evidence is too large")
        return model.model_validate_json(data)
    except (OSError, ValueError) as error:
        raise CutoverError("invalid_evidence", f"Cannot read {model.__name__} evidence.") from error


def read_seal(path: Path) -> Seal:
    seal = _read(path, Seal)
    if not hmac.compare_digest(seal.signature, _signature(seal, "signature")):
        raise CutoverError("seal_signature", "The source seal signature does not match.")
    _fresh(seal.sealed_at)
    _fresh(seal.recovery.restorable_at)
    return seal


def _fresh(value: datetime) -> None:
    age = timezone.now() - value
    if age.total_seconds() < 0 or age > recovery.MAX_AGE:
        raise CutoverError("stale_evidence", "Cutover requires evidence from the last 24 hours.")


def _build() -> Build:
    try:
        running = recovery.build_identity(settings.IKI_DEPLOYMENT_IMAGE)
        lock = running.pop("plugin_lockfile")
        identity = UpgradeBuild.model_validate(running)
    except (recovery.RecoveryError, ValidationError) as error:
        raise CutoverError(
            "build_unavailable", "Use the running digest-pinned image with its built plugin lock."
        ) from error
    baseline = PluginBaseline.objects.filter(pk=1).values_list("revision", flat=True).first()
    deploy = AuditEvent.objects.filter(action=recovery.FINISHED).first()
    revision = recovery.migration_revision()
    if deploy is None or baseline != identity.plugin_lockfile_sha256:
        raise CutoverError(
            "build_drift", "The running image needs a successful deployment and saved plugin lock."
        )
    recorded = deploy.data.get("candidate", {})
    if (
        any(recorded.get(k, v) != v for k, v in identity.model_dump().items())
        or recorded.get("image_digest") != identity.image_digest
        or recorded.get("plugin_lockfile") != lock
        or recorded.get("plugin_lockfile_sha256") != baseline
        or deploy.data.get("migration_revision") != revision
        or AuditEvent.objects.filter(
            action__in=(recovery.STARTED, recovery.BYPASSED), occurred_at__gt=deploy.occurred_at
        ).exists()
    ):
        raise CutoverError(
            "build_drift", "The running build, deployed lock or applied migration revision drifted."
        )
    keys = recovery.key_versions()
    return Build(
        identity=identity,
        deployment=deploy.pk,
        migration_revision=revision,
        encryption_keys=keys["encryption"],
        deployment_keys=keys["deployment"],
    )


def _pause() -> UUID:
    pause = recovery_mode.active()
    if pause is None or pause.restored:
        raise CutoverError(
            "deployment_not_paused",
            "Cutover requires an active recovery pause for a database move.",
        )
    return pause.pk


def _postgres_major() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('server_version_num')::int / 10000")
        return int(cursor.fetchone()[0])


def _file_evidence() -> FileEvidence:
    versions: list[tuple[str, str, str, str, int]] = []

    def keep(stored: restore.Stored, version: str) -> None:
        if stored.version and stored.version != version:
            raise CutoverError(
                "file_version_mismatch", "Storage returned a different version from the record."
            )
        versions.append((stored.what, stored.storage_uri, version, stored.sha256, stored.size))

    checks = (
        ("schema_failed", restore.schema),
        ("decryption_failed", restore.encryption),
    )
    for code, run in checks:
        check = run()
        if not check.ok:
            raise CutoverError(code, f"{check.name} failed for {check.problem_count} item(s).")
    files = restore.files(sample=None, hashes=True, external=True, keep_version=keep)
    if not files.ok:
        raise CutoverError(
            "files_failed", f"Version and hash checks failed for {files.problem_count} object(s)."
        )
    return FileEvidence(checked=files.checked, sha256=cutover_data.digest(sorted(versions)))


def _wal_position() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_current_wal_flush_lsn()::text")
        return str(cursor.fetchone()[0])


def _copy_reached(copy: CopyPosition, source: Seal) -> bool:
    def number(lsn: str) -> int:
        upper, lower = lsn.split("/")
        return (int(upper, 16) << 32) + int(lower, 16)

    return number(copy.reached_source_lsn) >= number(source.source_lsn)


def _marker_data(
    database: Database, build: Build, point: recovery.Evidence, pause: UUID
) -> dict[str, str]:
    return {
        "source": cutover_data.digest(database.model_dump(mode="json")),
        "build": cutover_data.digest(build.model_dump(mode="json")),
        "recovery": str(point.marker),
        "recovery_evidence": cutover_data.digest(point.model_dump(mode="json")),
        "pause": str(pause),
    }


def seal(report: Report, point: recovery.Evidence, operator: str, timeout: int) -> Seal:
    with recovery.deploy_lock(), audit.using(audit.Context(via=Via.CLI, actor_label=operator)):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ WRITE")
            cursor.execute("SET LOCAL synchronous_commit = on")
            with cutover_data.read_snapshot(timeout):
                report.source = database = Database.current()
                cutover_data.require_fence()
                saved = recovery.check_evidence(point)
                build = _build()
                if (
                    saved.data["source"] != recovery.build_identity(settings.IKI_DEPLOYMENT_IMAGE)
                    or saved.data["key_versions"] != recovery.key_versions()
                ):
                    raise CutoverError(
                        "recovery_drift", "The verified recovery point names another build or keys."
                    )
                pause = _pause()
                files = _file_evidence()
                marker = audit.record(
                    SEALED,
                    data={**_marker_data(database, build, point, pause), "operator": operator},
                )
                state = cutover_data.capture()
                pg_major = _postgres_major()
                cutover_data.require_fence()
        position = _wal_position()
        with cutover_data.read_snapshot(timeout):
            cutover_data.require_fence()
    evidence = Seal(
        source=database,
        build=build,
        recovery=point,
        pause=pause,
        marker=marker.pk,
        sealed_at=marker.occurred_at,
        source_lsn=position,
        postgres_major=pg_major,
        state=state,
        files=files,
    )
    evidence.signature = _signature(evidence, "signature")
    _fill(report, evidence)
    return evidence


def _fill(report: Report, source: Seal) -> None:
    report.source = source.source
    report.marker = source.marker
    report.source_lsn = source.source_lsn
    report.seal_signature = source.signature
    report.sealed_at = source.sealed_at
    report.recovery_at = source.recovery.restorable_at
    report.files = source.files
    report.usage = source.state.usage
    report.build = source.build
    report.pause = source.pause


def _binding(source: Seal) -> None:
    if _build() != source.build:
        raise CutoverError("build_drift", "The build, keys or deployed migration revision differ.")
    if _pause() != source.pause:
        raise CutoverError(
            "pause_drift", "The active recovery pause differs from the sealed pause."
        )
    marker = AuditEvent.objects.filter(pk=source.marker, action=SEALED).first()
    if marker is None:
        raise CutoverError("marker_missing", "The committed cutover marker is missing.")
    recovered = AuditEvent.objects.filter(pk=source.recovery.marker, action=recovery.MARKER)
    expected = _marker_data(source.source, source.build, source.recovery, source.pause)
    if (
        marker.occurred_at != source.sealed_at
        or any(marker.data.get(key) != value for key, value in expected.items())
        or not recovered.exists()
    ):
        raise CutoverError("marker_drift", "The copied cutover or recovery marker differs.")


def _later_writes(report: Report, source: Seal) -> None:
    rows = list(
        AuditEvent.objects.filter(occurred_at__gt=source.sealed_at)
        .order_by("occurred_at", "id")
        .values("id", "action", at=F("occurred_at"))[:101]
    )
    report.later_audit_writes = [AuditWrite.model_validate(row) for row in rows[:100]]
    report.more_audit_writes = len(rows) > 100


@dataclass(frozen=True)
class Comparison:
    state: cutover_data.DatabaseState
    files: FileEvidence


def _diff(report: Report, source: Seal, found: Comparison) -> None:

    relations: tuple[
        tuple[
            Literal["table", "sequence"],
            Mapping[str, EvidenceModel],
            Mapping[str, EvidenceModel],
        ],
        ...,
    ] = (
        ("table", source.state.tables, found.state.tables),
        ("sequence", source.state.sequences, found.state.sequences),
    )
    for kind, expected, actual in relations:
        for name in sorted(expected.keys() | actual.keys()):
            before, after = expected.get(name), actual.get(name)
            if before is None:
                fields = ["unexpected"]
            elif after is None:
                fields = ["missing"]
            else:
                values = after.model_dump()
                fields = [key for key, val in before.model_dump().items() if val != values[key]]
            if fields:
                report.differences.append(Difference(kind=kind, name=name, fields=fields))
    summary_fields: tuple[Literal["functions", "views", "usage"], ...] = (
        "functions",
        "views",
        "usage",
    )
    for field in summary_fields:
        if getattr(source.state, field) != getattr(found.state, field):
            report.differences.append(Difference(kind=field, name="public", fields=["sha256"]))
    if source.files != found.files:
        report.differences.append(Difference(kind="files", name="storage", fields=["manifest"]))
    if report.differences or report.later_audit_writes:
        raise CutoverError(
            "state_mismatch", "The database or storage differs at the sealed position."
        )


def check(report: Report, source: Seal, timeout: int, *, isolated: bool) -> None:
    _fill(report, source)
    with cutover_data.read_snapshot(timeout):
        actual = Database.current()
        expected = report.destination
        if report.operation != "rollback":
            report.destination = actual
        cutover_data.require_fence(isolated=isolated)
        if report.operation == "confirm":
            cutover_data.require_read_only_role()
        if report.operation == "rollback":
            if actual != source.source:
                raise CutoverError("endpoint_mismatch", "Run rollback against the sealed source.")
        else:
            if actual.same_server_database(source.source):
                raise CutoverError("source_is_destination", "Connect to an independent database.")
            if expected is not None and actual != expected:
                raise CutoverError("endpoint_mismatch", "Connect to the verified destination.")
            if report.copy_position is None or not _copy_reached(report.copy_position, source):
                raise CutoverError(
                    "target_behind", "The copy has not reached the sealed source LSN."
                )
        if _postgres_major() != source.postgres_major:
            raise CutoverError("postgres_version", "Use the same PostgreSQL major for comparison.")
        _later_writes(report, source)
        _binding(source)
        found = Comparison(state=cutover_data.capture(), files=_file_evidence())
        _diff(report, source, found)
        cutover_data.require_fence(isolated=isolated)
    report.verdict = "passed"
    if report.operation == "verify":
        report.approval = _signature(report, "approval")


def _approved(path: Path) -> Report:
    report = _read(path, Report)
    if (
        report.operation != "verify"
        or report.verdict != "passed"
        or not report.approval
        or not hmac.compare_digest(report.approval, _signature(report, "approval"))
        or not all(
            (
                report.destination,
                report.source,
                report.marker,
                report.source_lsn,
                report.copy_position,
                report.build,
                report.pause,
                report.seal_signature,
            )
        )
    ):
        raise CutoverError("invalid_approval", "Supply a signed passing destination verification.")
    if report.sealed_at is None or report.recovery_at is None:
        raise CutoverError("invalid_approval", "The report is missing the source evidence times.")
    _fresh(report.checked_at)
    _fresh(report.sealed_at)
    _fresh(report.recovery_at)
    return report


def confirm(report: Report, source: Seal, approval_path: Path, timeout: int) -> None:
    approved = _approved(approval_path)
    if approved.seal_signature != source.signature:
        raise CutoverError("seal_mismatch", "The destination report names a different seal.")
    report.destination, report.copy_position = approved.destination, approved.copy_position
    check(report, source, timeout, isolated=False)


def ready(approval_path: Path) -> None:
    report = _approved(approval_path)
    with cutover_data.read_snapshot(5):
        cutover_data.require_fence(isolated=False)
        cutover_data.require_read_only_role()
        if Database.current() != report.destination:
            raise CutoverError("endpoint_mismatch", "The web pod is using a different database.")
        if _build() != report.build or _pause() != report.pause:
            raise CutoverError("build_drift", "The running web pod differs from verified evidence.")
        if (
            report.marker is None
            or not AuditEvent.objects.filter(pk=report.marker, action=SEALED).exists()
        ):
            raise CutoverError("marker_missing", "The committed cutover marker is missing.")

"""Check one deployment hop using the candidate's code and the live source database."""

from __future__ import annotations

import hmac
import json
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Annotated, Final, Literal

from django.conf import settings
from django.db import DatabaseError, connection
from django.db.migrations import Migration
from django.db.migrations.exceptions import (
    BadMigrationError,
    InconsistentMigrationHistory,
    NodeNotFoundError,
)
from django.db.migrations.recorder import MigrationRecorder
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from iki_server import __version__
from iki_server.api.inputs import RequestBody
from iki_server.audit.models import AuditEvent
from iki_server.core import recovery
from iki_server.core.postgresql import version as postgres_version
from iki_server.core.snapshots import snapshot
from iki_server.entities import registry
from iki_server.plugins import deploy, physical, preflight, sync
from iki_server.plugins.models import PluginBaseline
from iki_server.plugins.preflight_types import Report as PluginReport
from iki_spec import migration_api
from iki_spec.model import plugin_to_dict

SCHEMA: Final = "iki.deployment-preflight/v1"
CHECK_SECONDS = 60
MAX_REPORT_BYTES = 16 * 1024 * 1024
REVISION = r"^[a-f0-9]{40}$"
Digest = Annotated[str, Field(pattern=recovery.DIGEST)]
Hash = Annotated[str, Field(pattern=recovery.SHA256)]
Bytes = Annotated[int, Field(ge=0, le=2**63 - 1, strict=True)]
Verdict = Literal["approved", "intermediates_required", "refused", "incomplete"]
PathStatus = Literal["direct", "intermediates_required", "unsupported", "indeterminate"]
Phase = Literal["core", "purge", "plugin_reverse", "plugin_forward", "plugin_sync"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpgradeBuild(RequestBody):
    image_digest: Digest
    version: Annotated[str, Field(min_length=1, max_length=80)]
    build_revision: Annotated[str, Field(pattern=REVISION)]
    plugin_lockfile_sha256: Hash


class CapacityMeasurement(RequestBody):
    available_bytes: Bytes
    evidence: Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
    extra_required_bytes: Bytes | None = None


class DeploymentPreflightRequest(RequestBody):
    source: UpgradeBuild
    candidate_image_digest: Digest
    candidate_plugin_lockfile_sha256: Hash
    capacity: CapacityMeasurement | None = None


class UpgradeVersionPath(Contract):
    status: PathStatus = "indeterminate"
    intermediates: list[str] = Field(default_factory=list)
    lts_lines: list[str] = Field(
        default_factory=list,
        description=(
            "The minor releases that start an LTS line, such as 1.0, as the candidate build "
            "lists them. Its signed release manifest lists the same ones."
        ),
    )


class UpgradeReason(Contract):
    code: str
    message: str


class UpgradeStep(Contract):
    phase: Phase
    app: str
    migration: str | None = None
    atomic: bool = True
    operator_actions: list[str] = Field(default_factory=list)
    can_block: bool = True


class CapacityAssessment(Contract):
    status: Literal["sufficient", "insufficient", "unavailable", "not_checked"] = "not_checked"
    database_bytes: int | None = None
    required_bytes: int | None = None
    available_bytes: int | None = None
    extra_required_bytes: int | None = None
    evidence: str | None = None


class UpgradePluginConfiguration(Contract):
    plugin: str
    state: Literal["active", "detached", "purged"]
    version: str | None
    revision: str | None


class UpgradePluginOutcome(Contract):
    status: Literal["compatible", "incompatible", "incomplete"]
    report: PluginReport


class DeploymentPreflightReport(Contract):
    schema_version: Literal["iki.deployment-preflight/v1"] = SCHEMA
    request: DeploymentPreflightRequest
    verdict: Verdict = "incomplete"
    reasons: list[UpgradeReason] = Field(default_factory=list)
    warnings: list[UpgradeReason] = Field(default_factory=list)
    source: UpgradeBuild | None = None
    recorded_source_image_digest: Digest | None = None
    loaded_source_plugin_lockfile_sha256: Hash | None = None
    source_deployment_revision: str | None = None
    source_migration_revision: Hash | None = None
    source_anchor: str | None = None
    postgres_major: int | None = None
    candidate: UpgradeBuild | None = None
    candidate_anchor: str | None = None
    version_path: UpgradeVersionPath = Field(default_factory=UpgradeVersionPath)
    candidate_plugins: list[UpgradePluginConfiguration] = Field(default_factory=list)
    plugins: list[UpgradePluginOutcome] = Field(default_factory=list)
    migration_plan: list[UpgradeStep] = Field(default_factory=list)
    physical_plan: list[physical.PhysicalStep] = Field(default_factory=list)
    capacity: CapacityAssessment = Field(default_factory=CapacityAssessment)
    approval: Hash | None = None

    def stopped(self, verdict: Verdict, code: str, message: str) -> DeploymentPreflightReport:
        # Continue secondary checks after some refusals. A completed refusal takes
        # precedence over an incomplete check.
        if self.verdict != "refused":
            self.verdict = verdict
        self.reasons.append(UpgradeReason(code=code, message=message))
        return self


def version_path(
    source: str | None, candidate: str | None, anchors: tuple[migration_api.Anchor, ...]
) -> UpgradeVersionPath:
    """The releases to install between ``source`` and ``candidate`` (ADRs 0350 and 0394).

    A release hops to the next anchor's, and a release of an LTS line also to the next
    line's. Whether a release starts a line comes only from ``anchors``: the candidate's
    own table, which its signed release manifest records.
    """
    lines = migration_api.lts_lines(anchors)
    if source is None or candidate is None:
        return UpgradeVersionPath(lts_lines=lines)
    try:
        before, after = Version(source), Version(candidate)
    except InvalidVersion:
        return UpgradeVersionPath(lts_lines=lines)
    bands = [anchor.release for anchor in anchors]
    start, end = (before.major, before.minor), (after.major, after.minor)
    if before > after or start not in bands or end not in bands:
        return UpgradeVersionPath(status="unsupported", lts_lines=lines)
    if start == end:
        return UpgradeVersionPath(status="direct", lts_lines=lines)
    at, target = bands.index(start), bands.index(end)
    # A development image can establish its own band, but cannot stand in
    # for a released checkpoint when advancing out of it.
    between = [at] if before.is_prerelease else []
    while True:
        reach = at + 1
        if anchors[at].lts:
            later = next((i for i in range(at + 1, target + 1) if anchors[i].lts), None)
            reach = later if later is not None else reach
        if reach >= target:
            break
        at = reach
        between.append(at)
    if between:
        return UpgradeVersionPath(
            status="intermediates_required",
            intermediates=[f"{anchors[i].version}.0" for i in between],
            lts_lines=lines,
        )
    return UpgradeVersionPath(status="direct", lts_lines=lines)


def _candidate(report: DeploymentPreflightReport, image: str) -> bool:
    installed = registry.installed() or {}
    lock = installed.get("lockfile_sha256")
    revision = settings.IKI_BUILD_REVISION
    try:
        digest = recovery.image_digest(image)
        if not isinstance(lock, str):
            raise recovery.RecoveryError("The build has no plugin lockfile digest.")
        report.candidate = UpgradeBuild(
            image_digest=digest,
            version=__version__,
            build_revision=revision,
            plugin_lockfile_sha256=lock,
        )
        report.candidate_plugins = sorted(
            (
                UpgradePluginConfiguration(
                    plugin=entry["name"],
                    state=entry.get("state", "active"),
                    version=entry.get("version"),
                    revision=entry.get("sha"),
                )
                for entry in installed.get("plugins", ())
            ),
            key=lambda entry: entry.plugin,
        )
    except (recovery.RecoveryError, ValidationError):
        report.stopped(
            "incomplete",
            "candidate_identity_unavailable",
            "Use the digest-pinned candidate with its built plugin lockfile and build revision.",
        )
        return False
    if (digest, lock) != (
        report.request.candidate_image_digest,
        report.request.candidate_plugin_lockfile_sha256,
    ):
        report.stopped(
            "refused",
            "candidate_mismatch",
            "The pinned image or its loaded plugin lockfile differs from the requested candidate.",
        )
        return False
    return True


def _last_deployment() -> AuditEvent | None:
    return AuditEvent.objects.filter(action=recovery.FINISHED).first()


def _source(
    report: DeploymentPreflightReport, applied: set[deploy.Key], last: AuditEvent | None
) -> bool:
    report.source_migration_revision = recovery.migration_revision(applied)
    anchors = sorted(key[1] for key in applied if key[0] == migration_api.ANCHORS_APP)
    report.source_anchor = anchors[-1] if anchors else None
    lock = (
        PluginBaseline.objects.filter(pk=1).values_list("revision", flat=True).first()
        if ("iki_plugins", "0007_preflight_baseline") in applied
        else None
    )
    recorded = last.data.get("candidate", {}) if last is not None else {}
    report.recorded_source_image_digest = recorded.get("image_digest")
    report.loaded_source_plugin_lockfile_sha256 = lock
    if not (recorded.get("image_digest") and recorded.get("plugin_lockfile_sha256") and lock):
        report.stopped(
            "incomplete",
            "source_identity_unavailable",
            "Iki needs a successful digest-pinned deployment record and its saved plugin baseline.",
        )
        return False
    assert last is not None  # noqa: S101 - recorded comes from this event
    report.source_deployment_revision = str(last.pk)
    reported = report.request.source
    if (
        reported.image_digest != recorded["image_digest"]
        or reported.plugin_lockfile_sha256 != recorded["plugin_lockfile_sha256"]
        or reported.plugin_lockfile_sha256 != lock
        or recorded.get("version", reported.version) != reported.version
        or recorded.get("build_revision", reported.build_revision) != reported.build_revision
    ):
        report.stopped(
            "refused",
            "source_mismatch",
            "The observed source build differs from the successful deployment or plugin baseline.",
        )
        return False
    report.source = reported
    recorded_revision = last.data.get("migration_revision")
    if recorded_revision and report.source_migration_revision != recorded_revision:
        report.stopped(
            "refused",
            "source_migration_drift",
            "The recorded deployment and applied migrations disagree. Reconcile the source schema.",
        )
        return False
    if AuditEvent.objects.filter(
        action__in=(recovery.STARTED, recovery.BYPASSED),
        occurred_at__gt=last.occurred_at,
    ).exists():
        report.stopped(
            "incomplete",
            "unfinished_deployment",
            "An unfinished migration followed the source deployment. Reconcile or restore it.",
        )
        return False
    return True


def _path(report: DeploymentPreflightReport) -> bool:
    assert report.source is not None and report.candidate is not None  # noqa: S101
    anchors = migration_api.anchors()
    report.version_path = path = version_path(
        report.source.version, report.candidate.version, anchors
    )
    if path.status == "unsupported":
        report.stopped(
            "refused",
            "unsupported_version_path",
            "Use a forward hop between known anchors. Restore the database for a downgrade.",
        )
        return False
    if path.status == "indeterminate" or report.source_anchor is None:
        report.version_path = UpgradeVersionPath()
        report.stopped(
            "incomplete",
            "source_anchor_unavailable",
            "Verify the image versions and applied source anchor to establish the path.",
        )
        return False
    source_anchor = migration_api.anchor_named(report.source_anchor)
    candidate_anchor = migration_api.anchor_of(report.candidate.version)
    assert candidate_anchor is not None  # noqa: S101 - a known path has a candidate anchor
    report.candidate_anchor = candidate_anchor.migration
    source_version = Version(report.source.version)
    if source_anchor is None or source_anchor.release != (
        source_version.major,
        source_version.minor,
    ):
        report.version_path = UpgradeVersionPath(status="unsupported")
        report.stopped(
            "refused",
            "source_anchor_mismatch",
            "The applied anchor differs from the observed source release. Verify the source build.",
        )
        return False
    if path.status == "intermediates_required":
        first = Version(path.intermediates[0])
        report.stopped(
            "intermediates_required",
            "intermediate_release_required",
            f"Preflight and apply {first} or a later {first.major}.{first.minor} release "
            "before checking later hops.",
        )
        return False
    return True


def _step(migration: Migration, phase: Phase) -> UpgradeStep:
    actions = []
    if migration.operations:
        actions.append(
            "Include storage growth and WAL from this migration in the capacity measurement."
        )
    if not migration.atomic:
        actions.append("Review lock duration and allow the non-transactional migration to finish.")
    return UpgradeStep(
        phase=phase,
        app=migration.app_label,
        migration=migration.name,
        atomic=migration.atomic,
        operator_actions=actions,
    )


def _plan_and_plugins(report: DeploymentPreflightReport) -> None:
    executor, applied, plugins, archive, purges, reversals = deploy.deployment_plan()
    _, core = deploy.core_plan(executor, plugins)
    report.migration_plan.extend(_step(migration, "core") for migration, _ in core)
    if purges:
        for label in purges:
            report.migration_plan.append(
                UpgradeStep(
                    phase="purge",
                    app=label,
                    operator_actions=[
                        "Detach and schedule the purge, then wait for tombstones before apply."
                    ],
                )
            )
        deploy.check_purges(purges, archive, applied)
    if reversals:
        _, _, backwards, retained = deploy.reversal_plan(reversals, archive, applied)
        report.migration_plan.extend(
            _step(migration, "plugin_reverse") for migration, _ in backwards
        )
        report.migration_plan.extend(
            UpgradeStep(phase="plugin_reverse", app=app, migration=name)
            for app, name in sorted(retained)
        )
    full = executor.migration_plan(executor.loader.graph.leaf_nodes())
    forwards = [migration for migration, _ in full if migration.app_label in plugins]
    report.migration_plan.extend(_step(migration, "plugin_forward") for migration in forwards)
    report.migration_plan.append(UpgradeStep(phase="plugin_sync", app="iki_plugins"))
    report.physical_plan = sync.word_index_plan()
    if builds := [step for step in report.physical_plan if step.action in ("create", "replace")]:
        seconds = max(step.statement_timeout_ms for step in builds) / 1000
        report.warnings.append(
            UpgradeReason(
                code="word_index_build_timeout",
                message=(
                    f"Large word indexes can take longer than the {seconds:g}-second statement "
                    "limit. A lower database limit also applies. If a build times out, the "
                    "upgrade stops and any existing word index stays active."
                ),
            )
        )
    for step in report.physical_plan:
        if step.action == "conflict":
            report.stopped(
                "refused",
                "physical_index_conflict",
                f"Word index {step.name} for {step.table}.{step.column} conflicts with "
                "an object Iki does not own. Resolve the name conflict before applying.",
            )
    for migration in forwards:
        if problems := deploy.rename_problems(migration, executor.loader):
            raise deploy.DeployError("\n".join(problems))
    if conflicts := executor.loader.detect_conflicts():
        raise deploy.DeployError(f"Conflicting migration tips: {conflicts}. Build a merged graph.")
    try:
        deploy.check_iki()
    except deploy.DeployError as error:
        report.stopped("refused", "plugin_iki_version_incompatible", str(error))
    for plugin in deploy.plugin_reports(applied, executor):
        if any(finding.blocking for row in plugin.types for finding in row.findings):
            report.plugins.append(UpgradePluginOutcome(status="incompatible", report=plugin))
        elif any(row.sampled for row in plugin.types):
            report.plugins.append(UpgradePluginOutcome(status="incomplete", report=plugin))
        else:
            report.plugins.append(UpgradePluginOutcome(status="compatible", report=plugin))
    if any(plugin.status == "incompatible" for plugin in report.plugins):
        report.stopped(
            "refused",
            "plugin_incompatible",
            "Correct the affected records or change the proposed plugin configuration.",
        )
    if any(row.sampled for plugin in report.plugins for row in plugin.report.types):
        report.stopped(
            "incomplete",
            "plugin_check_sampled",
            "A plugin check sampled records. Resolve the finding and rerun for complete coverage.",
        )


def _database_size() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_database_size(current_database())")
        return int(cursor.fetchone()[0])


def _space(report: DeploymentPreflightReport) -> None:
    database_bytes = _database_size()
    measured = report.request.capacity
    extra = measured.extra_required_bytes if measured else None
    available = measured.available_bytes if measured else None
    needs_review = any(step.operator_actions for step in report.migration_plan)
    required = None if needs_review and extra is None else 2 * database_bytes + (extra or 0)
    report.capacity = CapacityAssessment(
        database_bytes=database_bytes,
        required_bytes=required,
        available_bytes=available,
        extra_required_bytes=extra,
        evidence=measured.evidence if measured else None,
    )
    if available is None or required is None:
        report.capacity.status = "unavailable"
        report.stopped(
            "incomplete",
            "capacity_unavailable",
            "Supply usable database headroom and space for migration-specific growth and WAL.",
        )
    elif available < required:
        report.capacity.status = "insufficient"
        report.stopped(
            "refused",
            "insufficient_capacity",
            f"Free at least {required - available} more bytes of usable headroom and remeasure.",
        )
    else:
        report.capacity.status = "sufficient"


def _signature(report: DeploymentPreflightReport, key: str, database: list[str]) -> str:
    # Apply recalculates the requirement from the current size before accepting the hop.
    signed = report.model_dump(
        mode="json",
        exclude={"approval": True, "capacity": {"database_bytes", "required_bytes"}},
    )
    payload = json.dumps(
        [database, signed],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hmac.digest(
        key.encode(), f"iki/deployment-preflight/v1\0{payload}".encode(), "sha256"
    ).hex()


def _database_identity() -> list[str]:
    # Different app and migration connection strings can target the same primary.
    return recovery.database_identity()[1:]


def assess(
    request: DeploymentPreflightRequest,
    image: str,
    *,
    check_access: Callable[[], None] | None = None,
) -> DeploymentPreflightReport:
    """Assess once in a read-only, repeatable snapshot. Never prepare a recovery point."""
    start = monotonic()
    report = DeploymentPreflightReport(request=request)
    try:
        with snapshot(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            if check_access is not None:
                check_access()
            report.postgres_major = postgres_version.read_major(cursor)
            if report.postgres_major not in postgres_version.SUPPORTED_POSTGRES_MAJORS:
                raise postgres_version.UnsupportedPostgreSQLVersionError(report.postgres_major)
            cursor.execute("SET LOCAL transaction_timeout = '60s'")
            cursor.execute("SELECT pg_is_in_recovery()")
            if cursor.fetchone()[0]:
                return report.stopped(
                    "incomplete",
                    "source_not_primary",
                    "Connect to the source primary and retry.",
                )
            cursor.execute("SELECT pg_try_advisory_xact_lock_shared(%s)", [recovery.DEPLOY_LOCK])
            if not cursor.fetchone()[0]:
                return report.stopped(
                    "incomplete",
                    "deployment_busy",
                    "Wait for the active deployment operation, then retry.",
                )
            applied = set(MigrationRecorder(connection).applied_migrations())
            source_found = _source(report, applied, _last_deployment())
            candidate_found = _candidate(report, image)
            if not (source_found and candidate_found and _path(report)):
                return report
            try:
                _plan_and_plugins(report)
            except deploy.DependencyCompatibilityError as error:
                report.stopped("refused", "plugin_dependency_incompatible", str(error))
            except (
                deploy.DeployError,
                BadMigrationError,
                InconsistentMigrationHistory,
                NodeNotFoundError,
            ) as error:
                report.stopped("refused", "migration_or_plugin_blocked", str(error))
            except preflight.PreflightError as error:
                report.stopped("incomplete", "plugin_check_incomplete", str(error))
            _space(report)
            if monotonic() - start >= CHECK_SECONDS:
                return report.stopped("incomplete", "check_timed_out", "Retry the preflight.")
            if not report.reasons:
                report.verdict = "approved"
                report.approval = _signature(
                    report, settings.IKI_ENCRYPTION_KEYS[0], _database_identity()
                )
    except postgres_version.UnsupportedPostgreSQLVersionError as error:
        report.postgres_major = error.major
        return report.stopped("refused", "unsupported_postgres_major", str(error))
    except DatabaseError as error:
        report.verdict = "incomplete"
        report.approval = None
        timed_out = getattr(error.__cause__, "sqlstate", "") in {"57014", "25P04", "55P03"}
        report.stopped(
            "incomplete",
            "check_timed_out" if timed_out else "database_check_failed",
            "Retry preflight. If the problem recurs, check database access and connectivity.",
        )
    return report


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def unchanged(image: str) -> recovery.Unchanged | None:
    """The proof that this run deploys the build the database last finished deploying and has
    nothing to migrate, or None (ADR 0344's 2026-12-07 amendment).

    Decided only from facts: the database's applied migrations, its last finished deploy
    record and plugin baseline, and the running build's migrations and plugin lockfile. The
    digest is the one the Job runs, pinned by Kubernetes. Call under the deploy lock, before
    anything runs. Every fact must match; anything else, or anything odd, is a change.
    """
    applied = set(MigrationRecorder(connection).applied_migrations()) if image else set()
    last = _last_deployment() if applied else None
    lock = (registry.installed() or {}).get("lockfile_sha256")
    if last is None or not lock:
        return None
    deployed = last.data.get("candidate", {})
    digest = recovery.image_digest(image)
    revision = recovery.migration_revision(applied)
    stored = (
        PluginBaseline.objects.filter(pk=1).values_list("revision", "manifests").first()
        if ("iki_plugins", "0007_preflight_baseline") in applied
        else None
    )
    manifests = {name: plugin_to_dict(p) for name, p in registry.plugins().items()}
    if (
        deployed.get("image_digest") != digest
        or deployed.get("plugin_lockfile_sha256") != lock
        or last.data.get("migration_revision") != revision
        or stored is None
        or stored[0] != lock
        or _canonical(stored[1]) != _canonical(manifests)
    ):
        return None
    try:
        executor, _, _, _, purges, reversals = deploy.deployment_plan()
    except deploy.DeployError:
        return None  # The deploy refuses it with its reason, after the recovery gate.
    unknown = applied - set(executor.loader.disk_migrations)
    pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if unknown or pending or purges or reversals or sync.word_index_plan():
        return None
    return recovery.Unchanged(
        deployed=last,
        compared={
            "image_digest": digest,
            "plugin_lockfile_sha256": lock,
            "plugin_baseline": stored[0],
            "migration_revision": revision,
            "applied_migrations": len(applied),
            "pending_migrations": 0,
            "unknown_migrations": 0,
            "purges": 0,
            "reversals": 0,
            "physical_changes": 0,
        },
    )


def guard_apply(
    filename: str, image: str, *, required: bool, unchanged: bool
) -> list[physical.PhysicalStep] | None:
    """Recheck an approved next hop under the session deploy lock, before recovery.

    ``unchanged``: :func:`unchanged` proved this run changes nothing, so it's no hop.
    """
    if not MigrationRecorder(connection).applied_migrations():
        return None
    if not filename:
        if unchanged:
            return []  # The separate recovery gate records it as unchanged.
        if not required and (not image or _last_deployment() is None):
            return None
        raise deploy.DeployError(
            "This deployment upgrade needs an approved deployment preflight report."
        )
    try:
        with Path(filename).open("rb") as stream:
            previous = DeploymentPreflightReport.model_validate_json(
                stream.read(MAX_REPORT_BYTES + 1)
            )
    except (OSError, ValidationError) as error:
        raise deploy.DeployError("Supply the JSON report from deployment preflight.") from error
    database = _database_identity()
    if (
        previous.verdict != "approved"
        or not previous.approval
        or not any(
            hmac.compare_digest(previous.approval, _signature(previous, key, database))
            for key in settings.IKI_ENCRYPTION_KEYS
        )
    ):
        raise deploy.DeployError("Invalid deployment preflight approval. Run preflight again.")
    current = assess(previous.request, image)
    for key in (
        "postgres_major",
        "source",
        "source_deployment_revision",
        "source_migration_revision",
        "source_anchor",
        "candidate",
        "candidate_plugins",
        "candidate_anchor",
        "version_path",
        "migration_plan",
        "physical_plan",
    ):
        if getattr(current, key) != getattr(previous, key):
            raise deploy.DeployError(
                f"Deployment preflight drift ({key}). Run preflight again for this exact hop."
            )
    if current.verdict != "approved":
        raise deploy.DeployError(
            "Deployment preflight no longer approves this hop. "
            + " ".join(reason.message for reason in current.reasons)
        )
    return current.physical_plan

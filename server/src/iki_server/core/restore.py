"""Whether a restored deployment is whole (ADR 0099): its database is at the code's schema,
its encrypted values read with the keys it has, the files its records name are in
storage, at their size (and, if asked, their SHA-256), and each ready version of an
environment's volume records what it holds (and, if asked, still holds it: ADR 0373). Run
after every restore, and by the automated restore test."""

from __future__ import annotations

import random
from collections.abc import Callable, Generator, Iterable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Max, QuerySet
from django.utils import timezone

from iki_server.core import crypto
from iki_server.core.postgresql import cursors
from iki_server.files import storage

#: At most this many problems are named in a report; the count says how many there were.
SHOWN = 20


@dataclass
class Check:
    name: str
    checked: int = 0
    problems: list[str] = field(default_factory=list)
    problem_count: int = 0
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.problem_count == 0

    def problem(self, what: str) -> None:
        self.problem_count += 1
        if len(self.problems) < SHOWN:
            self.problems.append(what)


@dataclass
class Report:
    checks: list[Check]
    #: The newest change recorded: every change is audited, so the data reaches this far.
    data_until: datetime | None
    counts: dict[str, int]

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def as_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "data_until": self.data_until.isoformat() if self.data_until else None,
            "counts": self.counts,
            "checks": [
                {
                    "name": c.name,
                    "ok": c.ok,
                    "checked": c.checked,
                    "problems": c.problem_count,
                    "shown": c.problems,
                    "note": c.note,
                }
                for c in self.checks
            ],
        }


#: The checks, by the name ``--only`` takes, in the order they run.
CHECKS = ("schema", "encryption", "files", "volumes")


def check(
    *,
    sample: int | None = None,
    hashes: bool = False,
    external: bool = False,
    restored_at: datetime | None = None,
    read_volumes: bool = False,
    volume_timeout: float | None = None,
    only: Iterable[str] = (),
) -> Report:
    """Every check. `sample` checks that many files of each kind, chosen at random, rather
    than all; `hashes` reads each one to compare its SHA-256; `external` checks files
    registered where they already were, in buckets that aren't Iki's, too. `read_volumes`
    reads each ready version of an environment's volume back and compares it with what its
    build recorded, which needs the provisioner's Kubernetes identity. `only` names the
    checks to run (of :data:`CHECKS`), all of them unless given."""
    wanted = set(only) or set(CHECKS)
    if unknown := wanted - set(CHECKS):
        raise ValueError(f"There's no check {', '.join(sorted(unknown))}.")
    run: dict[str, Callable[[], Check]] = {
        "schema": schema,
        "encryption": encryption,
        "files": lambda: files(sample=sample, hashes=hashes, external=external),
        "volumes": lambda: volumes(read=read_volumes, within=volume_timeout),
    }
    return Report(
        checks=[run[name]() for name in CHECKS if name in wanted],
        data_until=data_until(restored_at),
        counts=counts(restored_at),
    )


def schema() -> Check:
    found = Check("Database schema")
    executor = MigrationExecutor(connection)
    targets = executor.loader.graph.leaf_nodes()
    found.checked = len(targets)
    for migration, _ in executor.migration_plan(targets):
        found.problem(f"{migration.app_label}.{migration.name} isn't applied")
    if not found.ok:
        found.note = "Run iki-server migrate, or restore with the code the backup was taken with."
    return found


def encryption() -> Check:
    found = Check("Encrypted values")
    for model, name in crypto.encrypted_fields():
        rows = model._default_manager.exclude(**{name: ""}).values_list("pk", name)
        with cursors.rows(rows) as scan:
            for pk, token in scan:
                found.checked += 1
                try:
                    crypto.decrypt(token)
                except crypto.DecryptionError:
                    found.problem(f"{model._meta.label}.{name} of {pk}")
    if not found.ok:
        found.note = (
            "IKI_ENCRYPTION_KEYS doesn't hold the key these were encrypted with: restore the "
            "keys from the same time as the database."
        )
    return found


@dataclass(frozen=True)
class Stored:
    what: str
    storage_uri: str
    version: str
    size: int
    sha256: str


def files(
    *,
    sample: int | None,
    hashes: bool,
    external: bool,
    keep_version: Callable[[Stored, str], None] | None = None,
) -> Check:
    """A file the records name and the check didn't read is a failure, not a pass: a
    restore whose storage isn't configured, or isn't reached, holds no file anyone can
    read, however whole its database is."""
    found = Check("Files in storage")
    expected = _expected(external=external, retained=keep_version is not None)
    if not storage.configured():
        if expected:
            found.problem(
                f"{expected} stored files are recorded, and file storage isn't configured"
            )
            found.note = "Set IKI_FILES_BUCKET to the bucket the files were restored to."
        else:
            found.note = "File storage isn't configured, and no file is recorded."
        return found
    kinds: list[Generator[Stored]] = [_own_blobs(), _artifacts()]
    if external:
        kinds.append(_external_blobs())
    if keep_version:
        kinds.append(_retained())
    for kind in kinds:
        with closing(kind):
            for stored in _sampled(kind, sample):
                found.checked += 1
                _check_one(found, stored, hashes=hashes, keep_version=keep_version)
    if expected and not found.checked:
        found.problem(f"{expected} stored files are recorded, and none was checked")
    if not external:
        found.note = "Files registered from other buckets weren't checked (--external)."
    return found


def volumes(
    *,
    read: bool = False,
    within: float | None = None,
    cluster: Any = None,  # noqa: ANN401 - a Cluster
    machines: Any = None,  # noqa: ANN401 - a GceFleet
) -> Check:
    """Each ready version of an environment's volume (ADR 0373). Its build must have
    succeeded and recorded what it held. With `read`, a Job reads each back where runs' pods
    mount it, or a small Compute Engine machine reads a VM-tier version's image (as
    `machines`, the deployment's), and its contents must match the record. A version whose
    snapshot, image or directory is gone passes only once a later build of the same setup
    recorded the same contents: volumes are derived data, built again after their account
    is lost."""
    from iki_server.runs import gce_volume_reads, volume_checks
    from iki_server.runs.volume_manifests import Manifest

    found = Check("Volume versions")
    versions = volume_checks.ready()
    for version in versions:
        found.checked += 1
        for problem in volume_checks.recorded_problems(version):
            found.problem(problem)
    if not versions:
        found.note = "No version of an environment's volume is ready."
        return found
    if not read:
        found.note = (
            "What each version holds wasn't read. Run check_restore --volumes with the "
            "provisioner's identity to read them back."
        )
        return found
    if cluster is None:
        cluster = _cluster()
    if cluster is None:
        found.problem(
            "Volume versions can't be read from here: there's no Kubernetes service account. "
            "Run check_restore --volumes as a Job with the provisioner's identity, as the "
            "disaster recovery runbook shows."
        )
        return found
    from iki_server.runs.provisioner import run_pods

    readable = [v for v in versions if not volume_checks.recorded_problems(v)]
    on_kubernetes = [v for v in readable if volume_checks.on_kubernetes(v.build)]
    on_compute_engine = [v for v in readable if volume_checks.on_compute_engine(v.build)]
    for version in readable:
        if version in on_kubernetes or version in on_compute_engine:
            continue
        if volume_checks.template_of(version.build) is None:
            found.problem(
                f"{version.label}: couldn't be read: its compute template "
                f"{version.build.template} is gone"
            )
        else:
            found.problem(
                f"{version.label}: on AWS's VM tier, whose versions this check can't read yet"
            )
    timeout = volume_checks.WITHIN if within is None else within
    reads = volume_checks.read_all(cluster, on_kubernetes, run_pods(), within=timeout)
    if on_compute_engine:
        if machines is None:
            machines = _compute_engine()
        if machines is None:
            for version in on_compute_engine:
                found.problem(
                    f"{version.label}: couldn't be read: this deployment's Compute Engine "
                    "settings aren't here. Run the check from the provisioner's template."
                )
            on_compute_engine = []
        else:
            reads |= gce_volume_reads.read_all(machines, on_compute_engine, within=timeout)
    rebuilt: list[str] = []
    for version in on_kubernetes + on_compute_engine:
        recorded = version.recorded
        assert recorded is not None  # noqa: S101 - readable ones have a record
        got = reads[version.volume]
        if got.manifest is not None:
            if got.manifest != recorded:
                found.problem(
                    f"{version.label}: holds {got.manifest.describe()}, not "
                    f"{recorded.describe()} as recorded"
                )
        elif got.error:
            found.problem(f"{version.label}: couldn't be read: {got.error}")
        else:
            again = volume_checks.rebuild_of(version)
            built = again.manifests.get(version.volume.name) if again is not None else None
            if again is None:
                found.problem(
                    f"{version.label}: lost, and not built again. A Compute admin can build "
                    f"{version.build.environment} again under Compute → Volumes."
                )
            elif built != recorded.model_dump():
                held = Manifest.model_validate(built).describe() if built else "nothing recorded"
                found.problem(
                    f"{version.label}: lost, and {again.hrid} built it again with other "
                    f"contents ({held}, not {recorded.describe()}): its reference data differs"
                )
            else:
                rebuilt.append(f"{version.build.hrid} by {again.hrid}")
    if rebuilt:
        found.note = "Lost and built again with the same contents: " + ", ".join(rebuilt) + "."
    return found


def _compute_engine() -> Any:  # noqa: ANN401 - a GceFleet
    """The VM tier's Compute Engine, as the provisioner reaches it, if this deployment has
    one: the provisioner's settings, and its Google credentials (Workload Identity)."""
    from django.conf import settings

    if not (
        settings.IKI_RUNS_VM_OWNER
        and settings.IKI_RUNS_VM_CLOUD == "gcp"
        and settings.IKI_RUNS_VM_GCP_PROJECT
        and settings.IKI_RUNS_WORKER_IMAGE
    ):
        return None
    from iki_server.runs.gce import GoogleGce
    from iki_server.runs.gce_fleet import GceFleet

    return GceFleet(GoogleGce())


def _cluster() -> Any:  # noqa: ANN401 - a Cluster
    """The Kubernetes API with this pod's service account, if it has one."""
    import os

    from iki_server.runs.kubernetes import ACCOUNT, InCluster

    host = os.environ.get("KUBERNETES_SERVICE_HOST", "")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "")
    if not host or not port or not (ACCOUNT / "token").is_file():
        return None
    return InCluster(host, port)


def _expected(*, external: bool, retained: bool) -> int:
    """How many stored files the records name, of the kinds this check reads."""
    from iki_server.files.models import Blob, UploadState
    from iki_server.runs.models import RunArtifact

    blobs = Blob.objects.all() if external else Blob.objects.filter(registered_external=False)
    artifacts = RunArtifact.objects.filter(deleted_at__isnull=True, upload__state=UploadState.READY)
    kept = sum(rows.count() for _, _, rows in _retained_rows()) if retained else 0
    return blobs.count() + artifacts.count() + kept


def _check_one(
    found: Check,
    stored: Stored,
    *,
    hashes: bool,
    keep_version: Callable[[Stored, str], None] | None,
) -> None:
    bucket_name, key = storage.split_uri(stored.storage_uri)
    try:
        head = storage.head(bucket_name, key, stored.version)
    except Exception as error:
        found.problem(f"{stored.what}: couldn't be read ({type(error).__name__})")
        return
    if head is None:
        found.problem(f"{stored.what}: missing from {bucket_name}")
        return
    if head["size"] != stored.size:
        found.problem(f"{stored.what}: {head['size']} bytes, not {stored.size}")
        return
    version = head["version"] if keep_version else stored.version
    if keep_version and (not version or version == "null"):
        found.problem(f"{stored.what}: no recoverable object version")
        return
    if hashes:
        try:
            sha256, _ = storage.digest_object(bucket_name, key, version)
        except Exception as error:
            found.problem(f"{stored.what}: bytes couldn’t be read ({type(error).__name__})")
            return
        if sha256 != stored.sha256:
            found.problem(f"{stored.what}: its SHA-256 isn't the one recorded")
            return
    if keep_version:
        keep_version(stored, version)


def _own_blobs() -> Generator[Stored]:
    from iki_server.files.models import Blob

    rows = Blob.objects.filter(registered_external=False).order_by("pk")
    with cursors.rows(
        rows.values_list("pk", "storage_uri", "object_version", "size", "sha256")
    ) as scan:
        for pk, uri, version, size, sha256 in scan:
            yield Stored(f"File contents {sha256[:12]} ({pk})", uri, version, size, sha256)


def _external_blobs() -> Generator[Stored]:
    from iki_server.files.models import Blob

    rows = Blob.objects.filter(registered_external=True).order_by("pk")
    with cursors.rows(
        rows.values_list("pk", "storage_uri", "object_version", "size", "sha256")
    ) as scan:
        for pk, uri, version, size, sha256 in scan:
            yield Stored(f"Registered file {uri} ({pk})", uri, version, size, sha256)


def _artifacts() -> Generator[Stored]:
    """Runs' kept files whose retention hasn't ended: Iki deletes the others."""
    from iki_server.files.models import UploadState
    from iki_server.runs.models import RunArtifact

    rows = (
        RunArtifact.objects.filter(deleted_at__isnull=True, upload__state=UploadState.READY)
        .order_by("pk")
        .values_list("pk", "upload_id", "upload__size", "upload__sha256")
    )
    with cursors.rows(rows) as scan:
        for pk, upload_id, size, sha256 in scan:
            uri = storage.uri(storage.artifact_key(upload_id))
            yield Stored(f"Run artifact {pk}", uri, "", size, sha256)


def _retained_rows() -> list[tuple[str, Callable[[Any], str], QuerySet[Any]]]:
    """Downloadable exports and active checkpoints, until the matching record expires."""
    from django.db.models.functions import Coalesce

    from iki_server.bundles.models import BundleExport, ExportState
    from iki_server.entities.models import EntityExport, EntityExportState
    from iki_server.files.models import UploadState
    from iki_server.runs.models import RunCheckpoint

    return [
        (
            "Run checkpoint",
            storage.checkpoint_key,
            RunCheckpoint.objects.filter(deleted_at__isnull=True, upload__state=UploadState.READY)
            .order_by("pk")
            .values_list("upload_id", "upload__size", "upload__sha256"),
        ),
        (
            "Bundle export",
            storage.bundle_key,
            BundleExport.objects.filter(state=ExportState.READY)
            .order_by("pk")
            .values_list(Coalesce("archive_id", "pk"), "size", "sha256"),
        ),
        (
            "Record export",
            storage.record_export_key,
            EntityExport.objects.filter(state=EntityExportState.READY)
            .order_by("pk")
            .values_list("pk", "size", "sha256"),
        ),
    ]


def _retained() -> Generator[Stored]:
    for name, key, rows in _retained_rows():
        with cursors.rows(rows) as scan:
            for pk, size, sha256 in scan:
                yield Stored(f"{name} {pk}", storage.uri(key(pk)), "", size, sha256)


def _sampled(stored: Iterable[Stored], sample: int | None) -> Iterable[Stored]:
    """All of them, or `sample` of them chosen at random (reservoir sampling, so a large
    table isn't read into memory)."""
    if sample is None:
        return stored
    chosen: list[Stored] = []
    pick = random.SystemRandom()
    for seen, item in enumerate(stored):
        if seen < sample:
            chosen.append(item)
        else:
            slot = pick.randrange(seen + 1)
            if slot < sample:
                chosen[slot] = item
    return chosen


def data_until(restored_at: datetime | None = None) -> datetime | None:
    from iki_server.audit.models import AuditEvent

    events = AuditEvent.objects.all()
    if restored_at is not None:
        events = events.filter(occurred_at__lte=restored_at)
    newest: datetime | None = events.aggregate(newest=Max("occurred_at"))["newest"]
    return newest


def counts(restored_at: datetime | None = None) -> dict[str, int]:
    """What the database holds, to compare with the deployment it was backed up from."""
    from iki_server.accounts.models import User
    from iki_server.audit.models import AuditEvent
    from iki_server.entities.models import Entity, Revision
    from iki_server.files.models import Blob, File
    from iki_server.org.models import Project, Team
    from iki_server.runs.models import ActionRun

    events = AuditEvent.objects.all()
    if restored_at is not None:
        events = events.filter(occurred_at__lte=restored_at)
    tables: dict[str, Callable[[], int]] = {
        "people": User.objects.count,
        "teams": Team.objects.count,
        "projects": Project.objects.count,
        "entities": Entity.objects.count,
        "revisions": Revision.objects.count,
        "files": File.objects.count,
        "file_contents": Blob.objects.count,
        "runs": ActionRun.objects.count,
        "audit_events": events.count,
    }
    return {name: count() for name, count in tables.items()}


def behind(until: datetime | None) -> str:
    """How long before now the data ends, for people."""
    if until is None:
        return "no change recorded"
    seconds = int((timezone.now() - until).total_seconds())
    if seconds < 120:
        return f"{seconds} seconds ago"
    if seconds < 7200:
        return f"{seconds // 60} minutes ago"
    return f"{seconds // 3600} hours ago"


def describe(report: Report) -> list[str]:
    """The report, for people: how far its data reaches, what it holds, and each check."""
    until = report.data_until.isoformat() if report.data_until else "-"
    lines = [
        f"Data until {until} ({behind(report.data_until)}).",
        "Holds "
        + ", ".join(f"{n} {name.replace('_', ' ')}" for name, n in report.counts.items())
        + ".",
    ]
    for check in report.checks:
        mark = "ok" if check.ok else "FAILED"
        lines.append(f"{mark:>6}  {check.name}: {check.checked} checked")
        lines += [f"        - {problem}" for problem in check.problems]
        if check.problem_count > len(check.problems):
            lines.append(f"        and {check.problem_count - len(check.problems)} more")
        if check.note:
            lines.append(f"        {check.note}")
    return lines

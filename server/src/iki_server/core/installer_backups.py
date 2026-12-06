"""What the single-machine installer reports of its backups and restore tests (ADR 0360).

The installer backs Iki up from the host, to a disk, a share or a bucket, and restores
the latest recovery point in an isolated namespace to test it. After each it tells Iki,
through ``iki-server record_backup`` and ``iki-server record_restore_test``, so Admin →
Backup health shows where backups go, how current the latest point is, and whether the
latest restore test passed. Nothing secret is in either report.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from django.db import transaction
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from iki_server.audit import log as audit
from iki_server.audit.models import Via
from iki_server.core import recovery
from iki_server.core.models import InstallerBackup

#: How long a run is kept, to count the last 24 hours' failures.
RUNS_KEPT = timedelta(days=7)
CONFIGURED = "backup.configured"

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Name = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]{0,252}$")]
Fingerprint = Annotated[str, StringConstraints(pattern=r"^sha256:[a-f0-9]{64}$")]
PointId = Annotated[str, StringConstraints(pattern=r"^[0-9]{8}T[0-9]{6}Z-[a-z0-9]{1,16}$")]
Location = Annotated[str, StringConstraints(min_length=1, max_length=500, pattern=r"^[^\s@?#]+$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Target(_Strict):
    kind: Literal["disk", "share", "bucket"]
    #: A path, ``nfs://``, ``smb://`` or ``s3://`` location, without credentials.
    location: Location
    on_this_machine: bool


class Retention(_Strict):
    hourly: int = Field(ge=0, le=10_000)
    daily: int = Field(ge=0, le=10_000)
    weekly: int = Field(ge=0, le=10_000)
    monthly: int = Field(ge=0, le=10_000)


class RestoreSchedule(_Strict):
    #: Days between scheduled restore tests; null when only run on demand.
    every_days: int | None = Field(ge=1, le=366)


class Configuration(_Strict):
    target: Target
    every_minutes: int = Field(ge=5, le=7 * 24 * 60)
    retention: Retention
    restore_test: RestoreSchedule
    kit_issued_at: AwareDatetime


class DatabasePart(_Strict):
    bytes: int = Field(ge=0)


class FilesPart(_Strict):
    versions: int = Field(ge=0)
    new_versions: int = Field(ge=0)
    bytes: int = Field(ge=0)
    new_bytes: int = Field(ge=0)


class KeysPart(_Strict):
    names: list[Name] = Field(min_length=1, max_length=20)
    versions: dict[Name, Fingerprint]


class Point(_Strict):
    id: PointId
    taken_at: AwareDatetime
    restorable_at: AwareDatetime
    marker: str = Field(pattern=r"^[0-9a-f-]{36}$")
    database: DatabasePart
    files: FilesPart
    keys: KeysPart


class Repository(_Strict):
    points: int = Field(ge=0)
    oldest_point_at: AwareDatetime | None


Stage = Literal["target", "database", "files", "keys", "retention", "record"]


class BackupReport(_Strict):
    schema_version: Literal[1]
    result: Literal["ok", "failed"]
    at: AwareDatetime
    operator: Text
    stage: Stage | None = None
    message: Text | None = None
    point: Point | None = None
    configuration: Configuration
    repository: Repository

    @model_validator(mode="after")
    def _outcome(self) -> BackupReport:
        if self.result == "ok" and (self.point is None or self.stage or self.message):
            raise ValueError("a run that worked names its point, and no stage or message")
        if self.result == "failed" and (self.point or not self.stage or not self.message):
            raise ValueError("a failed run names its stage and message, and no point")
        return self


class TestedPoint(_Strict):
    id: PointId
    taken_at: AwareDatetime
    restorable_at: AwareDatetime


TestStage = Literal["choose", "room", "database", "files", "keys", "verify", "record", "cleanup"]


class RestoreTestReport(_Strict):
    schema_version: Literal[1]
    result: Literal["passed", "failed"]
    operator: Text
    point: TestedPoint | None
    started_at: AwareDatetime
    finished_at: AwareDatetime
    duration_seconds: int = Field(ge=0)
    data_until: AwareDatetime | None = None
    files_checked: int | None = Field(default=None, ge=0)
    stage: TestStage | None = None
    message: Text | None = None
    evidence: recovery.Evidence | None = None

    @model_validator(mode="after")
    def _outcome(self) -> RestoreTestReport:
        if self.result == "passed" and (
            self.evidence is None or self.point is None or self.stage or self.message
        ):
            raise ValueError("a passed test names its point and evidence, and no stage or message")
        if self.result == "failed" and (self.evidence or not self.stage or not self.message):
            raise ValueError("a failed test names its stage and message, and no evidence")
        if self.finished_at < self.started_at:
            raise ValueError("the test finished before it started")
        return self


def _json(model: BaseModel | None) -> Any:  # noqa: ANN401 - JSON
    return None if model is None else model.model_dump(mode="json")


def record_backup(report: BackupReport) -> InstallerBackup:
    """Keeps the run and, for one that worked, its point. A changed configuration (where
    backups go, how often, how long they're kept) is audited."""
    configuration = _json(report.configuration)
    cutoff = report.at - RUNS_KEPT
    with (
        transaction.atomic(),
        audit.using(audit.Context(via=Via.CLI, actor_label=report.operator)),
    ):
        row = InstallerBackup.objects.select_for_update().filter(pk=1).first()
        if row is None or row.configuration != configuration:
            audit.record(CONFIGURED, data=configuration)
        runs = [
            run for run in (row.runs if row else []) if datetime.fromisoformat(run["at"]) >= cutoff
        ]
        runs.append({"at": report.at.isoformat(), "result": report.result, "stage": report.stage})
        latest = _json(report.point) if report.point else (row.latest_point if row else None)
        saved, _ = InstallerBackup.objects.update_or_create(
            pk=1,
            defaults={
                "configuration": configuration,
                "latest_point": latest,
                "last_run_at": report.at,
                "last_result": report.result,
                "last_stage": report.stage or "",
                "last_message": report.message or "",
                "runs": runs,
                "points": report.repository.points,
                "oldest_point_at": report.repository.oldest_point_at,
            },
        )
    return saved


def record_restore_test(report: RestoreTestReport) -> None:
    """A passed test is a verified drill (``recovery.drill_passed``) with its timings; a
    failed one is audited as ``recovery.drill_failed``, which Backup Health raises as an
    alert until a later test passes."""
    test = {
        "point": _json(report.point),
        "started_at": report.started_at.isoformat(),
        "finished_at": report.finished_at.isoformat(),
        "duration_seconds": report.duration_seconds,
        "data_until": report.data_until.isoformat() if report.data_until else None,
        "files_checked": report.files_checked,
    }
    if report.result == "passed":
        assert report.evidence is not None  # noqa: S101 - checked by the report's validator
        recovery.record_drill(report.evidence, report.operator, {"restore_test": test})
        return
    with audit.using(audit.Context(via=Via.CLI, actor_label=report.operator)):
        audit.record(
            recovery.DRILL_FAILED,
            data={
                **test,
                "stage": report.stage,
                "message": report.message,
                "operator": report.operator,
            },
        )


def failures_since(row: InstallerBackup, since: datetime) -> int:
    return sum(
        1
        for run in row.runs
        if run["result"] == "failed" and datetime.fromisoformat(run["at"]) >= since
    )

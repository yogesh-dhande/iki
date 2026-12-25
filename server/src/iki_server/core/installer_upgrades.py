"""What the single-machine installer reports of an upgrade (ADR 0360, slice 4).

``install.py upgrade`` takes a recovery point, proves it restores, and moves Iki to the next
release through the chart's migration Job, which audits the migration itself
(``deployment.migration_started`` and ``deployment.migration_finished``). The installer then
tells Iki, through ``iki-server record_upgrade``, what the upgrade was as a whole: who ran
it, from which release to which, from which verified point, what else on the machine it
upgraded, and how long each step took.

An upgrade that fails after its migration Job started is rolled back: the database is
restored from the point, which also removes what the failed attempt wrote to the audit log.
The installer read those events before restoring, and the rollback's record carries them,
so the attempt stays on record. One that stops before it changed Iki, such as when the
restore test fails, is recorded as stopped.

Each record is checked against the database it describes: an upgrade against the migration
that started from its point and the deployment that finished it, a rollback against the
point's marker and the source build's deployment, with no migration after the marker.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent, Via
from iki_server.core import recovery
from iki_server.core.installer_backups import PointId, Text

UPGRADED = "deployment.upgraded"
ROLLED_BACK = "deployment.upgrade_rolled_back"
STOPPED = "deployment.upgrade_stopped"
#: How many of a failed attempt's audit events a rollback's record carries.
ATTEMPT_EVENTS = 100

Tag = Annotated[str, StringConstraints(pattern=r"^v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?$")]
Image = Annotated[str, StringConstraints(max_length=300, pattern=r"^[^\s@]+@sha256:[a-f0-9]{64}$")]
#: A component's version as the installer shows it, on one line: "v1.36.7+k3s1" or, for
#: the database's settings, "9.50 GiB, shared_buffers 2432 MiB, all 11 settings".
Version = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^\S+(?: \S+)*$")]
Stage = Literal[
    "check", "preflight", "pause", "point", "restore_test", "components", "iki", "health"
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Release(_Strict):
    tag: Tag
    server_image: Image

    @property
    def digest(self) -> str:
        return self.server_image.rsplit("@", 1)[1]


class Point(_Strict):
    id: PointId
    taken_at: AwareDatetime
    restorable_at: AwareDatetime
    marker: str = Field(pattern=r"^[0-9a-f-]{36}$")


class Change(_Strict):
    #: k3s, Helm, cert-manager, CloudNativePG, PostgreSQL, SeaweedFS or restic, or the
    #: database's resources and parameters, "PostgreSQL settings" (ADR 0360).
    component: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    before: Version
    after: Version


class Step(_Strict):
    name: Text
    seconds: int = Field(ge=0)


class AttemptEvent(_Strict):
    """An audit event the failed attempt wrote, as the installer read it before restoring."""

    id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    occurred_at: AwareDatetime
    action: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    actor_label: Annotated[str, StringConstraints(max_length=254)] = ""
    data: dict[str, Any] = Field(default_factory=dict)


class UpgradeReport(_Strict):
    schema_version: Literal[1]
    result: Literal["upgraded", "rolled_back", "stopped"]
    #: The person who ran the installer, as the machine knows them, and the installer.
    operator: Text
    started_at: AwareDatetime
    finished_at: AwareDatetime
    source: Release
    candidate: Release
    #: The verified point the upgrade started from: none if it stopped before one was taken.
    point: Point | None = None
    changes: list[Change] = Field(default_factory=list, max_length=20)
    steps: list[Step] = Field(default_factory=list, max_length=40)
    #: Where a rolled-back upgrade failed, and why, in the installer's words.
    stage: Stage | None = None
    message: Text | None = None
    #: Whether the rollback restored the database: not when the migration never began.
    database_restored: bool | None = None
    attempt_events: list[AttemptEvent] = Field(default_factory=list, max_length=ATTEMPT_EVENTS)

    @model_validator(mode="after")
    def _outcome(self) -> UpgradeReport:
        if self.finished_at < self.started_at:
            raise ValueError("the upgrade finished before it started")
        if self.source.server_image == self.candidate.server_image:
            raise ValueError("an upgrade moves to another build")
        if self.result == "upgraded" and (
            self.stage or self.message or self.database_restored is not None or self.attempt_events
        ):
            raise ValueError("an upgrade that worked names no failure")
        if self.result != "stopped" and self.point is None:
            raise ValueError("an upgrade that changed Iki names its recovery point")
        if self.result == "rolled_back" and (
            not self.stage or not self.message or self.database_restored is None
        ):
            raise ValueError("a rolled-back upgrade names its stage, message and restore")
        if self.result == "stopped" and (
            not self.stage or not self.message or self.database_restored is not None
        ):
            raise ValueError("a stopped upgrade names its stage and message, and no restore")
        return self


class UpgradeError(Exception):
    """The report doesn't match the database it is recorded in."""


def _finished() -> AuditEvent | None:
    return AuditEvent.objects.filter(action=recovery.FINISHED).first()


def _marker(report: UpgradeReport) -> AuditEvent | None:
    if report.point is None:
        return None
    marker = AuditEvent.objects.filter(pk=report.point.marker, action=recovery.MARKER).first()
    if marker is None:
        raise UpgradeError("The recovery point's marker isn't in this database.")
    if marker.data["source"]["image_digest"] != report.source.digest:
        raise UpgradeError("The recovery point was taken from another build.")
    return marker


def record_upgrade(report: UpgradeReport) -> AuditEvent:
    """Audits the upgrade, its rollback or its stop, once the database shows it happened."""
    marker = _marker(report)
    finished = _finished()
    digest = finished.data["candidate"]["image_digest"] if finished else None
    if report.result != "upgraded" and digest != report.source.digest:
        raise UpgradeError("Iki's latest deployment isn't the release the upgrade started from.")
    migrated = (
        marker is not None
        and AuditEvent.objects.filter(
            action__in=(recovery.STARTED, recovery.BYPASSED), occurred_at__gte=marker.occurred_at
        ).exists()
    )
    if report.result != "upgraded" and migrated:
        raise UpgradeError("A migration began after the recovery point: it wasn't restored.")
    if report.result == "upgraded":
        assert marker is not None and report.point is not None  # noqa: S101 - validated
        started = (
            AuditEvent.objects.filter(pk=finished.data.get("started"), action=recovery.STARTED)
            .filter(occurred_at__gte=marker.occurred_at)
            .first()
            if finished
            else None
        )
        if digest != report.candidate.digest or started is None:
            raise UpgradeError("Iki's latest deployment isn't the upgrade's release.")
        if started.data["recovery"]["marker"] != report.point.marker:
            raise UpgradeError("The upgrade's migration started from another recovery point.")
        action = UPGRADED
    else:
        action = ROLLED_BACK if report.result == "rolled_back" else STOPPED
    with audit.using(audit.Context(via=Via.CLI, actor_label=report.operator)):
        return audit.record(action, data=report.model_dump(mode="json"))

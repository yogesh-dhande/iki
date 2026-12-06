"""Organization administrators' backup health."""

from datetime import datetime
from typing import Any

from django.http import HttpRequest
from ninja import Field, Router, Schema

from iki_server.api.common import caller, require, require_scope
from iki_server.core import backup_health
from iki_server.org.permissions import Action

router = Router(tags=["recovery"])


class BackupAlertOut(Schema):
    code: str
    severity: backup_health.Severity
    message: str
    since: datetime | None = Field(
        description="When a task runner first saw the condition; null until one has."
    )


class BackupCheckOut(Schema):
    key: str = Field(
        description="database, database_replica, database_backup_copy, failed_backups, "
        "file_replication, restore_drill, recovery_window, locked_backup or locked_files."
    )
    label: str
    state: backup_health.State = Field(description="unknown: it can't be read.")
    note: str = Field(description="Why it's in this state, in a sentence.")
    at: datetime | None = Field(description="The time the reading is of.")
    measured: int | None = Field(description="The reading, in unit: an age, a lag or a count.")
    target: int | None = Field(description="Its target, in unit.")
    unit: backup_health.Unit
    alert: str | None = Field(description="The alert it raises, if any.")


class BackupHealthOut(Schema):
    source: str = Field(
        description="aws, gcp, disabled (known to have no point-in-time recovery), installer "
        "(the single-machine installer, whose backups aren't configured yet) or unknown."
    )
    observed_at: datetime | None
    observation: backup_health.Freshness = Field(
        description="Whether the provider's readings are current: not_collected for a "
        "source Iki doesn't read."
    )
    stale_after_seconds: int
    pitr: backup_health.Pitr
    latest_restorable_at: datetime | None
    failed_backups: int | None = Field(
        description="Provider-reported backup failures in the last 24 hours."
    )
    file_replication: backup_health.Replication
    file_replication_lag_seconds: int | None
    database_replica: backup_health.Replica = Field(
        description="The database's copy in its other region: unavailable when none is set "
        "up to be read, broken when it's a replica no longer replicating."
    )
    database_replica_restorable_at: datetime | None
    database_replica_lag_seconds: int | None
    database_backup_copy: backup_health.Replica = Field(
        description="On AWS with a read replica as the copy, the automated backups also "
        "replicated to the other region, which recovery falls back to: unavailable otherwise."
    )
    database_backup_copy_restorable_at: datetime | None
    database_backup_copy_lag_seconds: int | None
    last_restore_drill_at: datetime | None
    restore_drill_age_seconds: int | None
    recovery_window_days: int | None = Field(
        description="Shortest observed protection window across the locked files and database."
    )
    expected_recovery_window_days: int | None
    locked_backup_at: datetime | None
    locked_backup_age_seconds: int | None
    locked_backup_interval_seconds: int | None
    locked_files_lag_seconds: int | None
    checks: list[BackupCheckOut] = Field(
        description="What Admin → Backup health shows, in its order, against the targets."
    )
    alerts: list[BackupAlertOut]


@router.get("/backup-health", response=BackupHealthOut, summary="Read deployment backup health")
def backup_health_status(request: HttpRequest) -> dict[str, Any]:
    """Requires an Org Admin. Tokens need read and admin scopes and access to all projects."""
    me = caller(request)
    require(me, Action.ORG_MANAGE)
    require_scope(me, "read")
    return backup_health.as_dict()

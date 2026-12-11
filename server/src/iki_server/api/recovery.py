"""Organization administrators' backup health."""

from datetime import datetime
from typing import Any, Literal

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
        "file_replication, restore_drill, recovery_window, locked_backup or locked_files; "
        "with the single-machine installer's backups, backup_files, backup_keys and "
        "backup_copy too. A recovery standby adds recovery_standby, recovery_authority, "
        "standby_wal, standby_apply, standby_publisher_auth, standby_locked_backup "
        "and standby_recovery_window."
    )
    label: str
    state: backup_health.State = Field(description="unknown: it can't be read.")
    note: str = Field(description="Why it's in this state, in a sentence.")
    at: datetime | None = Field(
        description="The reading's time, or the verified standby cutoff during a fence."
    )
    measured: int | None = Field(
        description="The reading in its unit, such as lag or the share of reserved WAL held."
    )
    target: int | None = Field(description="Its target, in unit.")
    unit: backup_health.Unit
    alert: str | None = Field(description="The alert it raises, if any.")
    reason: backup_health.CheckReason | None = Field(
        default=None, description="Whether a release or promotion has paused the standby."
    )


class InstallerTargetOut(Schema):
    kind: Literal["disk", "share", "bucket"]
    location: str = Field(description="A path or an nfs://, smb:// or s3:// location.")
    on_this_machine: bool = Field(description="Whether losing this machine loses them.")


class InstallerRetentionOut(Schema):
    hourly: int
    daily: int
    weekly: int
    monthly: int


class InstallerPointOut(Schema):
    id: str
    taken_at: datetime
    restorable_at: datetime
    database_bytes: int
    files_versions: int
    files_new_versions: int
    files_bytes: int


class InstallerRunOut(Schema):
    at: datetime
    result: Literal["ok", "failed"]
    stage: str | None
    message: str | None


class InstallerRestoreTestOut(Schema):
    at: datetime
    result: Literal["passed", "failed"]
    duration_seconds: int | None
    data_until: datetime | None = Field(description="How far the restored data reached.")
    point_taken_at: datetime | None
    files_checked: int | None
    stage: str | None = Field(description="For a failed test, what it was doing.")
    message: str | None


class InstallerBackupsOut(Schema):
    target: InstallerTargetOut
    every_minutes: int = Field(description="How often a recovery point is taken.")
    retention: InstallerRetentionOut = Field(description="How many points of each age are kept.")
    restore_test_every_days: int | None = Field(
        description="Days between scheduled restore tests; null when run only on demand."
    )
    kit_issued_at: datetime = Field(
        description="When the recovery kit, which holds the backups' key, was issued."
    )
    latest_point: InstallerPointOut | None
    last_run: InstallerRunOut
    points: int = Field(description="Recovery points kept.")
    oldest_point_at: datetime | None
    last_restore_test: InstallerRestoreTestOut | None


class BackupHealthOut(Schema):
    source: str = Field(
        description="aws, gcp, disabled (known to have no point-in-time recovery), installer "
        "(the single-machine installer's own backups) or unknown."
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
    installer_backups: InstallerBackupsOut | None = Field(
        description="How the single-machine installer backs the deployment up; null for "
        "other deployments and until its backups are configured."
    )


@router.get("/backup-health", response=BackupHealthOut, summary="Read deployment backup health")
def backup_health_status(request: HttpRequest) -> dict[str, Any]:
    """Requires an Org Admin. Tokens need read and admin scopes and access to all projects."""
    me = caller(request)
    require(me, Action.ORG_MANAGE)
    require_scope(me, "read")
    return backup_health.as_dict()

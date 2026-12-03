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


class BackupHealthOut(Schema):
    source: str
    observed_at: datetime | None
    pitr: backup_health.Pitr
    latest_restorable_at: datetime | None
    failed_backups: int | None = Field(
        description="Provider-reported backup failures in the last 24 hours."
    )
    file_replication: backup_health.Replication
    file_replication_lag_seconds: int | None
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
    alerts: list[BackupAlertOut]


@router.get("/backup-health", response=BackupHealthOut, summary="Read deployment backup health")
def backup_health_status(request: HttpRequest) -> dict[str, Any]:
    """Requires an Org Admin. Tokens need read and admin scopes and access to all projects."""
    me = caller(request)
    require(me, Action.ORG_MANAGE)
    require_scope(me, "read")
    return backup_health.as_dict()

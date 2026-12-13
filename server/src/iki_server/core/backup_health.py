"""Collect provider observations separately and expose their freshness and coverage.

Org Admins read the result on Admin → Backup health, from ``GET /api/v1/backup-health`` and
from the ``get_backup_health`` MCP tool: each check is good, a warning, failing or unknown
(it can't be read), measured against the deployment's targets (``backupHealth.targets``).
A condition that lasts is told to Org Admins, audited and sent to the organization's
webhooks: once when it begins, and once when it ends (ADR 0366).
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any, Literal, cast

import boto3
import google.auth
import structlog
from botocore.config import Config
from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.utils import timezone
from google.auth.transport.requests import AuthorizedSession
from opentelemetry import metrics
from opentelemetry.metrics import CallbackOptions, Observation

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.core import read_only, recovery, recovery_authority
from iki_server.core.installer_backups import failures_since
from iki_server.core.models import BackupAlert, BackupHealth, DeploymentMode, InstallerBackup
from iki_server.core.recovery_files import WATERMARKS
from iki_server.google_http import credential_request, restrict_google_session

logger = structlog.get_logger("iki.backup")
BACKUP_WINDOW = timedelta(days=1)
STALE_AFTER = timedelta(minutes=10)
#: How far back the providers' replication metrics are read.
METRIC_WINDOW = timedelta(minutes=15)
#: The targets a deployment's ``backupHealth.targets`` leaves as they are: the documented
#: recovery points for the database and its copy in the other region, the files'
#: replication and a quarterly restore drill. ``backupCopyMinutes`` is for AWS's replicated
#: automated backups when a read replica is the copy (ADR 0368): what recovery falls back to.
DEFAULT_TARGETS = {
    "databaseMinutes": 5,
    "replicaMinutes": 5,
    "backupCopyMinutes": 30,
    "fileReplicationMinutes": 15,
    "restoreDrillDays": 90,
}
#: Where a provider's documented target differs. AWS copies the database to its other Region
#: as replicated automated backups, whose restorable time advances every 6 to 12 minutes, so
#: losing a Region loses up to 30 minutes (ADR 0097). Google Cloud's copy is a replica,
#: seconds behind, so it keeps 5 (ADR 0107), as AWS does with a read replica
#: (``backupHealth.replicaInstance``, ADR 0368).
PROVIDER_TARGETS: dict[str, dict[str, int]] = {"aws": {"replicaMinutes": 30}}
#: AWS's read replica in the other Region: RDS's states in which it isn't replicating.
REPLICA_BROKEN = frozenset(
    {
        "deleting",
        "failed",
        "inaccessible-encryption-credentials",
        "inaccessible-encryption-credentials-recoverable",
        "incompatible-network",
        "incompatible-option-group",
        "incompatible-parameters",
        "incompatible-restore",
        "restore-error",
        "storage-full",
        "stopped",
    }
)
#: How long a condition lasts before Org Admins are told of it, as Prometheus waits.
TELL_AFTER = {"critical": timedelta(minutes=5), "warning": timedelta(minutes=10)}

ALERTS: dict[str, tuple[Literal["warning", "critical"], str]] = {
    "standby_publisher_auth": (
        "critical",
        "The recovery observer could not verify publisher SCRAM authentication.",
    ),
    "standby_observer_stale": ("warning", "The standby observer has not reported recently."),
    "standby_heartbeat_missing": ("warning", "The recovery standby has no recent heartbeat."),
    "standby_apply_stalled": ("critical", "The recovery standby has stopped applying changes."),
    "standby_relation_missing": ("critical", "A published table is missing from the standby."),
    "standby_slot_lost": ("critical", "The standby's source replication slot is lost."),
    "standby_schema_mismatch": ("critical", "The source and standby database schemas differ."),
    "standby_disconnected": ("critical", "The standby subscription is disconnected."),
    "standby_fence_overdue": ("critical", "The recovery standby has been paused too long."),
    "standby_degraded": ("critical", "The recovery standby needs to be reseeded."),
    "standby_falling_behind": ("warning", "The recovery standby cannot keep up with the source."),
    "standby_wal_warning": ("warning", "The replication slot has consumed 50% of its WAL reserve."),
    "standby_wal_critical": ("critical", "The slot has consumed 75% of its WAL reserve."),
    "standby_rpo": ("critical", "The recovery standby is over {replica} behind."),
    "recovery_authority_unknown": ("critical", "Can't read recovery authority."),
    "backups_not_configured": (
        "critical",
        "No backups are configured for this deployment yet.",
    ),
    "pitr_disabled": ("critical", "Point-in-time recovery is disabled."),
    "pitr_unknown": ("critical", "The database recovery window is unreadable."),
    "database_lag": ("critical", "The latest database recovery point is over {database} old."),
    "database_replica_missing": ("critical", "The database has no copy in its other region."),
    "database_replica_broken": (
        "critical",
        "The database's replica in its other region has stopped replicating.",
    ),
    "database_replica_unknown": (
        "warning",
        "The database's copy in its other region could not be read.",
    ),
    "database_replica_lag": (
        "critical",
        "The database's copy in its other region is over {replica} behind.",
    ),
    "database_backup_copy_missing": (
        "warning",
        "The database's backups aren't copied to its other region.",
    ),
    "database_backup_copy_unknown": (
        "warning",
        "The database's backups in its other region could not be read.",
    ),
    "database_backup_copy_lag": (
        "warning",
        "The database's backups in its other region are over {backup_copy} behind.",
    ),
    "backups_unknown": ("warning", "Backup failures could not be read."),
    "backup_failed": ("warning", "A database backup failed in the last 24 hours."),
    "file_replication_unknown": ("warning", "File replication lag is unavailable."),
    "file_replication_lag": ("warning", "File replication lag exceeds {files}."),
    "restore_drill_due": ("warning", "A verified restore drill is due."),
    "recovery_window_short": ("critical", "The locked recovery window is shorter than configured."),
    "recovery_window_unknown": ("critical", "The locked recovery window could not be verified."),
    "locked_backup_unknown": ("critical", "No completed locked database copy could be verified."),
    "locked_backup_lag": (
        "critical",
        "The newest locked database copy is older than its interval.",
    ),
    "locked_files_unknown": ("warning", "Locked file replication could not be verified."),
    "locked_files_lag": ("critical", "Locked file replication exceeds {files}."),
    "backup_point_missing": ("critical", "No recovery point has been taken yet."),
    "backup_keys_mismatch": (
        "critical",
        "The latest recovery point doesn't hold the keys this deployment uses.",
    ),
    "backup_on_machine": (
        "warning",
        "Backups are on this machine's own disks: they won't survive losing it. "
        "Add a share or bucket.",
    ),
    "restore_test_failed": ("critical", "The latest restore test failed."),
}

Pitr = Literal["enabled", "disabled", "unknown"]
Replication = Literal["measured", "unavailable", "unknown"]
#: The database's copy in its other region: read, absent, a replica no longer replicating,
#: not configured, or unreadable.
Replica = Literal["measured", "missing", "broken", "unavailable", "unknown"]
Severity = Literal["warning", "critical"]
#: A check's state: "unknown" is one that can't be read.
State = Literal["good", "warning", "failing", "unknown"]
Unit = Literal["seconds", "days", "count", "percent"]
CheckReason = Literal["release", "promotion"]
#: Whether the provider's readings are current: none are collected for a deployment whose
#: provider isn't read (unknown, disabled or the single-machine installer).
Freshness = Literal["current", "stale", "never", "not_collected"]
type Window = tuple[Pitr, datetime | None]
type ReplicaReading = tuple[Literal["measured", "missing", "broken", "unknown"], datetime | None]
#: The database's window, failed backups, file replication lag, its copy in the other region,
#: and its backups there when a read replica is that copy (AWS, ADR 0368).
type Reading = tuple[Window, int | None, int | None, ReplicaReading, ReplicaReading]
UNKNOWN_WINDOW: Window = ("unknown", None)
UNKNOWN_REPLICA: ReplicaReading = ("unknown", None)
UNKNOWN: Reading = (UNKNOWN_WINDOW, None, None, UNKNOWN_REPLICA, UNKNOWN_REPLICA)
#: Providers Iki reads, by the collector CronJob.
READ = ("aws", "gcp")


@dataclass(frozen=True)
class Signal:
    code: str
    severity: Severity
    message: str
    #: When the condition was first seen by a task runner's sweep; None until then.
    since: datetime | None = None


@dataclass(frozen=True)
class Check:
    """One thing Admin → Backup health shows: what it measured, against what target."""

    key: str
    label: str
    state: State
    #: Why it's in this state, in a sentence.
    note: str
    #: The time the reading is of, such as the latest restorable time.
    at: datetime | None = None
    measured: int | None = None
    target: int | None = None
    unit: Unit = "seconds"
    #: The alert it raises, if any.
    alert: str | None = None
    reason: CheckReason | None = None


@dataclass(frozen=True)
class Targets:
    database: timedelta
    replica: timedelta
    backup_copy: timedelta
    files: timedelta
    drill: timedelta


@dataclass(frozen=True)
class InstallerTarget:
    kind: str
    location: str
    on_this_machine: bool


@dataclass(frozen=True)
class InstallerRetention:
    hourly: int
    daily: int
    weekly: int
    monthly: int


@dataclass(frozen=True)
class InstallerPoint:
    id: str
    taken_at: datetime
    restorable_at: datetime
    database_bytes: int
    files_versions: int
    files_new_versions: int
    files_bytes: int


@dataclass(frozen=True)
class InstallerRun:
    at: datetime
    result: str
    stage: str | None
    message: str | None


@dataclass(frozen=True)
class InstallerRestoreTest:
    at: datetime
    result: Literal["passed", "failed"]
    duration_seconds: int | None
    data_until: datetime | None
    point_taken_at: datetime | None
    files_checked: int | None
    stage: str | None
    message: str | None


@dataclass(frozen=True)
class InstallerBackups:
    """How the single-machine installer backs this deployment up, as it last reported."""

    target: InstallerTarget
    every_minutes: int
    retention: InstallerRetention
    restore_test_every_days: int | None
    kit_issued_at: datetime
    latest_point: InstallerPoint | None
    last_run: InstallerRun
    points: int
    oldest_point_at: datetime | None
    last_restore_test: InstallerRestoreTest | None


@dataclass(frozen=True)
class Health:
    source: str
    observed_at: datetime | None
    observation: Freshness
    stale_after_seconds: int
    pitr: Pitr
    latest_restorable_at: datetime | None
    failed_backups: int | None
    file_replication: Replication
    file_replication_lag_seconds: int | None
    database_replica: Replica
    database_replica_restorable_at: datetime | None
    database_replica_lag_seconds: int | None
    #: AWS's replicated automated backups, read beside a read replica (ADR 0368):
    #: "unavailable" when the copy is the backups themselves, or there's none.
    database_backup_copy: Replica
    database_backup_copy_restorable_at: datetime | None
    database_backup_copy_lag_seconds: int | None
    last_restore_drill_at: datetime | None
    restore_drill_age_seconds: int | None
    recovery_window_days: int | None
    expected_recovery_window_days: int | None
    locked_backup_at: datetime | None
    locked_backup_age_seconds: int | None
    locked_backup_interval_seconds: int | None
    locked_files_lag_seconds: int | None
    checks: list[Check]
    alerts: list[Signal]
    #: How the single-machine installer backs it up; null for other deployments, and until
    #: the installer's backups are configured.
    installer_backups: InstallerBackups | None = None


@dataclass(frozen=True)
class LockedReading:
    days: int | None = None
    point: datetime | None = None
    file_lag: int | None = None


def _read[T](name: str, reader: Callable[[], T], fallback: T) -> T:
    try:
        return reader()
    except Exception:
        logger.warning("backup_observation_failed", observation=name, exc_info=True)
        return fallback


def _aware(value: str | datetime) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if timezone.is_naive(value):
        raise ValueError("Provider timestamp has no UTC offset")
    return value


def read_replica(config: dict[str, Any]) -> bool:
    """Whether the database's copy in its other region is an AWS read replica, rather than
    the automated backups replicated there (``backupHealth.replicaInstance``, ADR 0368)."""
    return config.get("provider") == "aws" and bool(config.get("replicaInstance"))


def targets(config: dict[str, Any] | None = None) -> Targets:
    """The deployment's targets: ``backupHealth.targets``, each positive whole number of its
    unit, or its provider's default. One that isn't is logged and left at its default."""
    config = settings.IKI_BACKUP_HEALTH if config is None else config
    given = config.get("targets") or {}
    defaults = DEFAULT_TARGETS | PROVIDER_TARGETS.get(config.get("provider", "unknown"), {})
    if read_replica(config) and not config.get("authority"):
        defaults["replicaMinutes"] = DEFAULT_TARGETS["replicaMinutes"]

    def read(key: str) -> int:
        value = given.get(key)
        if value is None:
            return defaults[key]
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        logger.warning("backup_target_invalid", target=key, value=value)
        return defaults[key]

    return Targets(
        database=timedelta(minutes=read("databaseMinutes")),
        replica=timedelta(minutes=read("replicaMinutes")),
        backup_copy=timedelta(minutes=read("backupCopyMinutes")),
        files=timedelta(minutes=read("fileReplicationMinutes")),
        drill=timedelta(days=read("restoreDrillDays")),
    )


def spoken(span: timedelta) -> str:
    """ "5 minutes", "1 hour", "90 days": a target, as a sentence says it."""
    seconds = int(span.total_seconds())
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size and seconds % size == 0:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def _replica_lag(
    client: Any,  # noqa: ANN401 - CloudWatch client
    source: str,
    target: str,
    rule: str,
    now: datetime,
) -> int | None:
    values = client.get_metric_statistics(
        Namespace="AWS/S3",
        MetricName="ReplicationLatency",
        Dimensions=[
            {"Name": "SourceBucket", "Value": source},
            {"Name": "DestinationBucket", "Value": target},
            {"Name": "RuleId", "Value": rule},
        ],
        StartTime=now - METRIC_WINDOW,
        EndTime=now,
        Period=60,
        Statistics=["Maximum"],
    )["Datapoints"]
    return int(max(values, key=lambda point: point["Timestamp"])["Maximum"]) if values else None


def _aws(config: dict[str, Any], now: datetime) -> Reading:
    client_config = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2})
    rds = boto3.client("rds", region_name=config["region"], config=client_config)
    database = config["database"]

    def describe() -> dict[str, Any]:
        [instance] = rds.describe_db_instances(DBInstanceIdentifier=database)["DBInstances"]
        return cast("dict[str, Any]", instance)

    instance = _read("database", describe, None)

    def window() -> Window:
        if instance is None:
            return UNKNOWN_WINDOW
        if not instance["BackupRetentionPeriod"]:
            return "disabled", None
        latest = instance.get("LatestRestorableTime")
        return "enabled", _aware(latest) if latest else None

    def backups() -> ReplicaReading:
        # RDS copies the automated backups and transaction logs to the other region as
        # they're made; their restore window there ends at the copy's latest point.
        region = config["replica"]
        if instance is None:
            return UNKNOWN_REPLICA
        copies = [
            copy["DBInstanceAutomatedBackupsArn"]
            for copy in instance.get("DBInstanceAutomatedBackupsReplications", [])
            if copy["DBInstanceAutomatedBackupsArn"].split(":")[3] == region
        ]
        if not copies:
            return "missing", None
        there = boto3.client("rds", region_name=region, config=client_config)
        [backup] = there.describe_db_instance_automated_backups(
            DBInstanceAutomatedBackupsArn=copies[0]
        )["DBInstanceAutomatedBackups"]
        latest = backup.get("RestoreWindow", {}).get("LatestTime")
        return ("measured", _aware(latest)) if latest else UNKNOWN_REPLICA

    def replica() -> ReplicaReading:
        # The read replica in the other region (ADR 0368): there, still this database's
        # replica and replicating, and how far behind CloudWatch last measured it.
        region, name = config["replica"], config["replicaInstance"]
        there = boto3.client("rds", region_name=region, config=client_config)
        try:
            [found] = there.describe_db_instances(DBInstanceIdentifier=name)["DBInstances"]
        except there.exceptions.DBInstanceNotFoundFault:
            return "missing", None
        source = found.get("ReadReplicaSourceDBInstanceIdentifier")
        if instance is None:
            return UNKNOWN_REPLICA
        replicating = [
            info
            for info in found.get("StatusInfos", [])
            if info.get("StatusType") == "read replication"
        ]
        if (
            source != instance["DBInstanceArn"]
            or found.get("DBInstanceStatus") in REPLICA_BROKEN
            or any(
                not info.get("Normal", True)
                or info.get("Status") in ("error", "stopped", "terminated")
                for info in replicating
            )
        ):
            return "broken", None
        cw = boto3.client("cloudwatch", region_name=region, config=client_config)
        points = cw.get_metric_statistics(
            Namespace="AWS/RDS",
            MetricName="ReplicaLag",
            Dimensions=[{"Name": "DBInstanceIdentifier", "Value": name}],
            StartTime=now - METRIC_WINDOW,
            EndTime=now,
            Period=60,
            Statistics=["Maximum"],
        )["Datapoints"]
        if not points:
            return UNKNOWN_REPLICA
        newest = max(points, key=lambda point: point["Timestamp"])
        # -1: RDS couldn't tell. A point covers the minute from its timestamp, so the copy
        # held at least what was written a lag before the minute began.
        if newest["Maximum"] < 0:
            return UNKNOWN_REPLICA
        return "measured", _aware(newest["Timestamp"]) - timedelta(seconds=newest["Maximum"])

    def failures() -> int:
        events = rds.get_paginator("describe_events").paginate(
            SourceType="db-instance", SourceIdentifier=database, StartTime=now - BACKUP_WINDOW
        )
        return sum(
            "backup" in event["Message"].lower()
            and (
                "failure" in event["EventCategories"]
                or any(
                    word in event["Message"].lower() for word in ("failed", "skipped", "cancelled")
                )
            )
            for page in events
            for event in page["Events"]
        )

    def lag() -> int | None:
        # S3 publishes replication latency where the replica is.
        cw = boto3.client("cloudwatch", region_name=config["replicaRegion"], config=client_config)
        return _replica_lag(cw, config["bucket"], config["destination"], config["rule"], now)

    copy, copied_backups = UNKNOWN_REPLICA, UNKNOWN_REPLICA
    if config.get("replica"):
        if read_replica(config):
            copy = _read("database_replica", replica, UNKNOWN_REPLICA)
            copied_backups = _read("database_backup_copy", backups, UNKNOWN_REPLICA)
        else:
            copy = _read("database_replica", backups, UNKNOWN_REPLICA)
    return (
        _read("database", window, UNKNOWN_WINDOW),
        _read("failed_backups", failures, None),
        _read("file_replication", lag, None) if config.get("rule") else None,
        copy,
        copied_backups,
    )


def _google(config: dict[str, Any], now: datetime) -> Reading:
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"], request=credential_request()
    )
    project = config["project"]
    instances = f"https://sqladmin.googleapis.com/v1/projects/{project}/instances"
    base = f"{instances}/{config['database']}"
    series_url = f"https://monitoring.googleapis.com/v3/projects/{project}/timeSeries"

    with AuthorizedSession(  # type: ignore[no-untyped-call]
        credentials, auth_request=credential_request(), refresh_timeout=5
    ) as session:
        restrict_google_session(session)

        def fetch(url: str, params: dict[str, str] | None = None) -> Any:  # noqa: ANN401
            return session.get(url, params=params, timeout=(3, 5), allow_redirects=False)

        def get(url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
            response = fetch(url, params)
            response.raise_for_status()
            body: dict[str, Any] = response.json()
            return body

        def window() -> Window:
            copy = config.get("recoveryCopy")
            if copy:
                enabled = (
                    int(
                        get(f"https://backupdr.googleapis.com/v1/{copy['plan']}").get(
                            "logRetentionDays", 0
                        )
                    )
                    > 0
                )
            else:
                enabled = (
                    get(base)["settings"]
                    .get("backupConfiguration", {})
                    .get("pointInTimeRecoveryEnabled")
                )
            if not enabled:
                return "disabled", None
            latest = get(f"{base}/getLatestRecoveryTime").get("latestRecoveryTime")
            return "enabled", _aware(latest) if latest else None

        def failures() -> int:
            count = 0
            params = {"maxResults": "100"}
            while True:
                result = get(f"{base}/backupRuns", params)
                for item in result.get("items", []):
                    if _aware(item["enqueuedTime"]) < now - BACKUP_WINDOW:
                        return count
                    if item["status"] == "FAILED":
                        count += 1
                if not (token := result.get("nextPageToken")):
                    return count
                params["pageToken"] = token

        def lag() -> int | None:
            points = get(
                series_url,
                {
                    "filter": 'metric.type="storage.googleapis.com/replication/turbo_max_delay" '
                    'AND resource.type="gcs_bucket" '
                    f"AND resource.labels.bucket_name={json.dumps(config['bucket'])}",
                    "interval.startTime": (now - METRIC_WINDOW).isoformat(),
                    "interval.endTime": now.isoformat(),
                },
            ).get("timeSeries", [])
            if not points:
                return None
            return max(int(series["points"][0]["value"]["int64Value"]) for series in points)

        def replica() -> ReplicaReading:
            # The cross-region replica: gone is missing; its lag is how far it's behind.
            name = config["replica"]
            found = fetch(f"{instances}/{name}")
            if found.status_code == 404:
                return "missing", None
            found.raise_for_status()
            series = get(
                series_url,
                {
                    "filter": 'metric.type="cloudsql.googleapis.com/database/replication/'
                    'replica_lag" AND resource.type="cloudsql_database" '
                    f"AND resource.labels.database_id={json.dumps(f'{project}:{name}')}",
                    "interval.startTime": (now - METRIC_WINDOW).isoformat(),
                    "interval.endTime": now.isoformat(),
                },
            ).get("timeSeries", [])
            points = [point for each in series for point in each.get("points", [])]
            if not points:
                return UNKNOWN_REPLICA
            newest = max(points, key=lambda point: _aware(point["interval"]["endTime"]))
            value = newest["value"]
            behind = float(value["doubleValue"] if "doubleValue" in value else value["int64Value"])
            return "measured", _aware(newest["interval"]["endTime"]) - timedelta(seconds=behind)

        return (
            _read("database", window, UNKNOWN_WINDOW),
            _read("failed_backups", failures, None),
            _read("file_replication", lag, None) if config.get("rule") else None,
            _read("database_replica", replica, UNKNOWN_REPLICA)
            if config.get("replica")
            else UNKNOWN_REPLICA,
            UNKNOWN_REPLICA,
        )


def _aws_locked(config: dict[str, Any], now: datetime) -> LockedReading:
    copy = config["recoveryCopy"]
    region = config.get("replicaRegion") or config["region"]
    client_config = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2})
    if observer := copy.get("observer"):
        sts = boto3.client("sts", region_name=config["region"], config=client_config)
        temporary = sts.assume_role(
            RoleArn=observer, RoleSessionName="iki-backup-health", DurationSeconds=900
        )["Credentials"]
        isolated = boto3.Session(
            aws_access_key_id=temporary["AccessKeyId"],
            aws_secret_access_key=temporary["SecretAccessKey"],
            aws_session_token=temporary["SessionToken"],
            region_name=region,
        )
    else:
        isolated = boto3.Session(region_name=region)
    backup = isolated.client("backup", config=client_config)
    vault_name = copy["vault"].rsplit(":", 1)[-1]
    vault = backup.describe_backup_vault(BackupVaultName=vault_name)
    locked = vault.get("Locked") and (
        vault.get("LockDate") is not None and _aware(vault["LockDate"]) <= now
    )

    def window() -> int | None:
        if not locked:
            return None
        rds = boto3.client("rds", region_name=config["region"], config=client_config)
        [instance] = rds.describe_db_instances(DBInstanceIdentifier=config["database"])[
            "DBInstances"
        ]
        days = min(int(instance["BackupRetentionPeriod"]), int(vault["MinRetentionDays"]))
        if not copy.get("bucket"):
            return days
        files = isolated.client("s3", config=client_config).get_object_lock_configuration(
            Bucket=copy["bucket"]
        )["ObjectLockConfiguration"]
        retention = files.get("Rule", {}).get("DefaultRetention", {})
        if files.get("ObjectLockEnabled") != "Enabled" or retention.get("Mode") != "COMPLIANCE":
            return None
        days = retention.get("Days") or 365 * retention.get("Years", 0)
        return min(
            int(days), int(instance["BackupRetentionPeriod"]), int(vault["MinRetentionDays"])
        )

    def latest() -> datetime | None:
        if not locked:
            return None
        pages = backup.get_paginator("list_recovery_points_by_backup_vault").paginate(
            BackupVaultName=vault_name, ByResourceArn=copy["databaseArn"]
        )
        completed = {
            rp["RecoveryPointArn"]
            for page in pages
            for rp in page["RecoveryPoints"]
            if rp["Status"] == "COMPLETED"
        }
        if not completed:
            return None
        rds = isolated.client("rds", config=client_config)
        snapshots = rds.get_paginator("describe_db_snapshots").paginate(SnapshotType="awsbackup")
        # The vault shows copy jobs, which can complete out of order. Compare the
        # original snapshot times of RDS snapshots that are present in this vault.
        return max(
            (
                _aware(snapshot["OriginalSnapshotCreateTime"])
                for page in snapshots
                for snapshot in page["DBSnapshots"]
                if snapshot["DBSnapshotArn"] in completed
                and snapshot.get("OriginalSnapshotCreateTime") is not None
            ),
            default=None,
        )

    def lag() -> int | None:
        cw = boto3.client("cloudwatch", region_name=region, config=client_config)
        return _replica_lag(cw, config["bucket"], copy["bucket"], "locked-recovery", now)

    return LockedReading(
        _read("locked_window", window, None),
        _read("locked_snapshot", latest, None),
        _read("locked_replication", lag, None) if copy.get("bucket") else None,
    )


GOOGLE_BACKUP_DR_API = "https://backupdr.googleapis.com/v1/"


def _google_locked_snapshot(
    vault: str,
    database: str,
    now: datetime,
    pages: Callable[[str, str], Iterable[dict[str, Any]]],
) -> datetime | None:
    snapshots: list[datetime] = []
    # Backup and DR rejects filters on the Cloud SQL data source identity.
    for source in pages(f"{GOOGLE_BACKUP_DR_API}{vault}/dataSources", "dataSources"):
        resource = source.get("dataSourceGcpResource", {})
        cloud_sql = resource.get("cloudSqlInstanceDatasourceProperties", {})
        if database not in (cloud_sql.get("name"), resource.get("gcpResourcename")):
            continue
        snapshots.extend(
            _aware(backup["consistencyTime"])
            for backup in pages(f"{GOOGLE_BACKUP_DR_API}{source['name']}/backups", "backups")
            if backup["state"] == "ACTIVE" and _aware(backup["enforcedRetentionEndTime"]) > now
        )
    return max(snapshots, default=None)


def _google_locked(config: dict[str, Any], now: datetime) -> LockedReading:
    copy = config["recoveryCopy"]
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"], request=credential_request()
    )
    with AuthorizedSession(  # type: ignore[no-untyped-call]
        credentials, auth_request=credential_request(), refresh_timeout=5
    ) as session:
        restrict_google_session(session)

        def get(url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
            response = session.get(url, params=params, timeout=(3, 5), allow_redirects=False)
            response.raise_for_status()
            result: dict[str, Any] = response.json()
            return result

        def pages(url: str, field: str, **params: str) -> Iterable[dict[str, Any]]:
            while True:
                result = get(url, params)
                yield from result.get(field, [])
                if not (token := result.get("nextPageToken")):
                    return
                params["pageToken"] = token

        vault = get(GOOGLE_BACKUP_DR_API + copy["vault"])
        effective = vault.get("effectiveTime")
        locked = effective is not None and _aware(effective) <= now
        bucket = copy.get("bucket")
        bucket_url = f"https://storage.googleapis.com/storage/v1/b/{bucket}"

        def window() -> int | None:
            if not locked:
                return None
            plan = get(GOOGLE_BACKUP_DR_API + copy["plan"])
            database_days = min(
                int(plan["logRetentionDays"]),
                int(vault["backupMinimumEnforcedRetentionDuration"].removesuffix("s")) // 86400,
            )
            if not bucket:
                return database_days
            files = get(bucket_url)
            retention = files.get("retentionPolicy", {})
            if not retention.get("isLocked") or not files["versioning"]["enabled"]:
                return None
            return min(database_days, int(retention["retentionPeriod"]) // 86400)

        def latest() -> datetime | None:
            if not locked:
                return None
            database = f"projects/{config['project']}/instances/{config['database']}"
            return _google_locked_snapshot(copy["vault"], database, now, pages)

        def lag() -> int | None:
            recent = (now - timedelta(days=1)).isoformat()
            markers = pages(
                f"{bucket_url}/o", "items", prefix=WATERMARKS, startOffset=WATERMARKS + recent
            )
            last = max(
                (_aware(marker["name"].removeprefix(WATERMARKS)) for marker in markers),
                default=None,
            )
            return _age(now, last)

        return LockedReading(
            _read("locked_window", window, None),
            _read("locked_snapshot", latest, None),
            _read("locked_replication", lag, None) if bucket else None,
        )


def recovery_standby_backups(config: dict[str, Any], now: datetime) -> LockedReading:
    """Read recovery-owned protection using the recovery observer's credentials."""
    read = _aws_locked if config["provider"] == "aws" else _google_locked
    return _read(
        "standby_locked_backup", lambda: read(config, now), LockedReading(None, None, None)
    )


def _revision(config: dict[str, Any]) -> str:
    return sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def collect() -> BackupHealth:
    config = settings.IKI_BACKUP_HEALTH
    now = timezone.now()
    provider = config.get("provider", "unknown")
    reader = {"aws": _aws, "gcp": _google}.get(provider)
    reading = UNKNOWN
    if reader is not None:
        reading = _read("provider", lambda: reader(config, now), UNKNOWN)
    elif provider in ("disabled", "installer"):
        reading = (("disabled", None), None, None, UNKNOWN_REPLICA, UNKNOWN_REPLICA)
    (pitr, latest), failed, lag, (replica, replica_at), (copied, copied_at) = reading
    locked = LockedReading()
    if config.get("recoveryCopy"):
        locked_reader = {"aws": _aws_locked, "gcp": _google_locked}.get(provider)
        if locked_reader is not None:
            locked = _read("locked_recovery", lambda: locked_reader(config, now), locked)
    row, _ = BackupHealth.objects.update_or_create(
        pk=1,
        defaults={
            "source": provider,
            "configuration": _revision(config),
            "observed_at": now,
            "pitr": pitr,
            "latest_restorable_at": latest,
            "failed_backups": failed,
            "file_replication_lag_seconds": lag,
            "replica": replica,
            "replica_restorable_at": replica_at,
            "backup_copy": copied,
            "backup_copy_restorable_at": copied_at,
            "recovery_window_days": locked.days,
            "locked_backup_at": locked.point,
            "locked_files_lag_seconds": locked.file_lag,
        },
    )
    return row


def _age(now: datetime, when: datetime | None) -> int | None:
    return max(0, int((now - when).total_seconds())) if when else None


def _message(code: str, goals: Targets) -> str:
    _, text = ALERTS[code]
    return text.format(
        database=spoken(goals.database),
        replica=spoken(goals.replica),
        backup_copy=spoken(goals.backup_copy),
        files=spoken(goals.files),
    )


@dataclass(frozen=True)
class _Readings:
    """What :func:`status` measures each check from: the collector's, if current."""

    goals: Targets
    pitr: Pitr
    latest_age: int | None
    latest: datetime | None
    replica: Replica
    replica_at: datetime | None
    replica_age: int | None
    backup_copy: Replica
    backup_copy_at: datetime | None
    backup_copy_age: int | None
    failed: int | None
    replication: Replication
    lag: int | None


def _check(
    key: str,
    label: str,
    state: State,
    note: str,
    alert: str | None = None,
    **reading: Any,  # noqa: ANN401 - Check's readings
) -> Check:
    return Check(key, label, state, note, alert=alert, **reading)


def _database(provider: str, r: _Readings) -> Check:
    label = "Database recovery point"
    target = int(r.goals.database.total_seconds())
    if provider == "installer":
        note = (
            "No backups are configured: run the installer's backup configure command on the server."
        )
        return _check("database", label, "failing", note, "backups_not_configured", target=target)
    reading: dict[str, Any] = {"at": r.latest, "measured": r.latest_age, "target": target}
    if r.pitr == "disabled":
        note = "Point-in-time recovery is off: the database can't be restored to a moment."
        return _check("database", label, "failing", note, "pitr_disabled", **reading)
    if r.latest_age is None:
        note = "The latest time the database can be restored to can't be read."
        return _check("database", label, "unknown", note, "pitr_unknown", **reading)
    if r.latest_age > target:
        note = _message("database_lag", r.goals)
        return _check("database", label, "failing", note, "database_lag", **reading)
    return _check(
        "database", label, "good", f"Within its target of {spoken(r.goals.database)}.", **reading
    )


def _replica(r: _Readings) -> Check:
    label = "Database copy in the other region"
    target = int(r.goals.replica.total_seconds())
    if r.replica in ("missing", "broken"):
        code = f"database_replica_{r.replica}"
        return _check(
            "database_replica", label, "failing", _message(code, r.goals), code, target=target
        )
    if r.replica == "unavailable" or r.replica_age is None:
        note = (
            "No copy of the database in another region is set up to be read (backupHealth.replica)."
            if r.replica == "unavailable"
            else _message("database_replica_unknown", r.goals)
        )
        return _check(
            "database_replica", label, "unknown", note, "database_replica_unknown", target=target
        )
    reading: dict[str, Any] = {"at": r.replica_at, "measured": r.replica_age, "target": target}
    if r.replica_age > target:
        code = "database_replica_lag"
        return _check(
            "database_replica", label, "failing", _message(code, r.goals), code, **reading
        )
    note = f"Within its target of {spoken(r.goals.replica)}."
    return _check("database_replica", label, "good", note, **reading)


def _backup_copy(r: _Readings) -> Check:
    """AWS's replicated automated backups, beside a read replica (ADR 0368): what recovery
    restores from when the replica can't be used. A warning, since the replica still holds
    the recovery point."""
    label = "Database backups in the other region"
    target = int(r.goals.backup_copy.total_seconds())
    if r.backup_copy == "missing":
        code = "database_backup_copy_missing"
        return _check(
            "database_backup_copy", label, "warning", _message(code, r.goals), code, target=target
        )
    if r.backup_copy_age is None:
        code = "database_backup_copy_unknown"
        return _check(
            "database_backup_copy", label, "unknown", _message(code, r.goals), code, target=target
        )
    reading: dict[str, Any] = {
        "at": r.backup_copy_at,
        "measured": r.backup_copy_age,
        "target": target,
    }
    if r.backup_copy_age > target:
        code = "database_backup_copy_lag"
        return _check(
            "database_backup_copy", label, "warning", _message(code, r.goals), code, **reading
        )
    note = f"Within its target of {spoken(r.goals.backup_copy)}."
    return _check("database_backup_copy", label, "good", note, **reading)


def _failures(r: _Readings) -> Check:
    label = "Failed backups in the last 24 hours"
    if r.failed is None:
        code = "backups_unknown"
        return _check(
            "failed_backups",
            label,
            "unknown",
            _message(code, r.goals),
            code,
            target=0,
            unit="count",
        )
    reading: dict[str, Any] = {"measured": r.failed, "target": 0, "unit": "count"}
    if r.failed:
        code = "backup_failed"
        return _check("failed_backups", label, "warning", _message(code, r.goals), code, **reading)
    return _check("failed_backups", label, "good", "None failed.", **reading)


def _files(r: _Readings) -> Check:
    label = "File replication lag"
    target = int(r.goals.files.total_seconds())
    if r.replication != "measured" or r.lag is None:
        note = (
            "No replication rule is set up to be read (backupHealth.rule)."
            if r.replication == "unavailable"
            else "The provider reported no lag to read."
        )
        code = "file_replication_unknown"
        return _check("file_replication", label, "unknown", note, code, target=target)
    reading: dict[str, Any] = {"measured": r.lag, "target": target}
    if r.lag > target:
        code = "file_replication_lag"
        return _check(
            "file_replication", label, "warning", _message(code, r.goals), code, **reading
        )
    note = f"Within its target of {spoken(r.goals.files)}."
    return _check("file_replication", label, "good", note, **reading)


def _drill(goals: Targets, at: datetime | None, age: int | None) -> Check:
    label = "Last verified restore drill"
    target = int(goals.drill.total_seconds())
    if age is None:
        note = "No verified restore drill is recorded (iki-server record_restore_drill)."
        return _check("restore_drill", label, "warning", note, "restore_drill_due", target=target)
    reading: dict[str, Any] = {"at": at, "measured": age, "target": target}
    if age > target:
        note = f"Due: drills are every {spoken(goals.drill)}."
        return _check("restore_drill", label, "warning", note, "restore_drill_due", **reading)
    return _check("restore_drill", label, "good", f"Within {spoken(goals.drill)}.", **reading)


def _locked(
    goals: Targets,
    window: tuple[int | None, int | None],
    copy: tuple[datetime | None, int | None, int | None],
    file_lag: int | None,
    *,
    standby: bool = False,
) -> list[Check]:
    """The independent, locked copies' checks (ADR 0349)."""
    days, expected = window
    at, age, interval = copy
    found: list[Check] = []
    key = "standby_recovery_window" if standby else "recovery_window"
    label = "Locked recovery window"
    reading: dict[str, Any] = {"measured": days, "target": expected, "unit": "days"}
    if days is None:
        code = "recovery_window_unknown"
        found.append(_check(key, label, "unknown", _message(code, goals), code, **reading))
    elif expected and days < expected:
        code = "recovery_window_short"
        found.append(_check(key, label, "failing", _message(code, goals), code, **reading))
    else:
        found.append(_check(key, label, "good", "As long as configured.", **reading))

    key = "standby_locked_backup" if standby else "locked_backup"
    label = "Newest locked database copy"
    reading = {"at": at, "measured": age, "target": interval}
    if age is None:
        code = "locked_backup_unknown"
        found.append(_check(key, label, "unknown", _message(code, goals), code, **reading))
    elif interval and age > interval:
        code = "locked_backup_lag"
        found.append(_check(key, label, "failing", _message(code, goals), code, **reading))
    else:
        found.append(_check(key, label, "good", "Within its interval.", **reading))

    if standby:
        return found
    label = "Locked file replication lag"
    target = int(goals.files.total_seconds())
    reading = {"measured": file_lag, "target": target}
    if file_lag is None:
        code = "locked_files_unknown"
        found.append(
            _check("locked_files", label, "unknown", _message(code, goals), code, **reading)
        )
    elif file_lag > target:
        code = "locked_files_lag"
        found.append(
            _check("locked_files", label, "failing", _message(code, goals), code, **reading)
        )
    else:
        note = f"Within its target of {spoken(goals.files)}."
        found.append(_check("locked_files", label, "good", note, **reading))
    return found


def _size(count: int) -> str:
    """ "1.2 GiB", "340 MiB": bytes, in the units the web app shows file sizes in."""
    if count < 1024:
        return "1 byte" if count == 1 else f"{count} bytes"
    size, unit = float(count), "bytes"
    for unit in ("KiB", "MiB", "GiB", "TiB"):  # noqa: B007 - the last unit reached is kept
        size /= 1024
        if size < 1024:
            break
    return f"{size:.1f} {unit}" if size < 10 else f"{size:.0f} {unit}"


def _span(seconds: int) -> str:
    """ "40 seconds", "3 minutes", "2 hours": how long something took, as a sentence says it."""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= 2 * size or (unit == "minute" and seconds >= size):
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def _installer() -> InstallerBackup | None:
    return InstallerBackup.objects.filter(pk=1).first()


def _installer_goals(goals: Targets, row: InstallerBackup | None) -> Targets:
    """The installer's targets: a recovery point is late after its interval and half again
    (at least 15 minutes more); a restore test, a day after its schedule."""
    if row is None:
        return goals
    every = int(row.configuration["every_minutes"])
    database = max(goals.database, timedelta(minutes=every + max(15, every // 2)))
    days = row.configuration["restore_test"].get("every_days")
    drill = timedelta(days=days + 1) if days else goals.drill
    return replace(goals, database=database, drill=drill)


def goals_now(config: dict[str, Any] | None = None) -> Targets:
    """The targets checks are measured against now, the installer's reports included."""
    config = settings.IKI_BACKUP_HEALTH if config is None else config
    goals = targets(config)
    if config.get("provider") == "installer":
        return _installer_goals(goals, _installer())
    return goals


def _point(row: InstallerBackup) -> InstallerPoint | None:
    point = row.latest_point
    if not point:
        return None
    return InstallerPoint(
        id=point["id"],
        taken_at=_aware(point["taken_at"]),
        restorable_at=_aware(point["restorable_at"]),
        database_bytes=point["database"]["bytes"],
        files_versions=point["files"]["versions"],
        files_new_versions=point["files"]["new_versions"],
        files_bytes=point["files"]["bytes"],
    )


def _restore_test(
    passed: AuditEvent | None, failed: AuditEvent | None
) -> InstallerRestoreTest | None:
    """The installer's latest restore test: a failure newer than every verified drill, or
    else the newest verified drill that an installer restore test recorded."""
    result: Literal["passed", "failed"]
    if failed is not None and (passed is None or failed.occurred_at > passed.occurred_at):
        newest, result = failed, "failed"
    elif passed is not None and "restore_test" in passed.data:
        newest, result = passed, "passed"
    else:
        return None
    test = newest.data.get("restore_test", newest.data)
    point = test.get("point") or {}
    return InstallerRestoreTest(
        at=newest.occurred_at,
        result=result,
        duration_seconds=test.get("duration_seconds"),
        data_until=_aware(test["data_until"]) if test.get("data_until") else None,
        point_taken_at=_aware(point["taken_at"]) if point.get("taken_at") else None,
        files_checked=test.get("files_checked"),
        stage=newest.data.get("stage"),
        message=newest.data.get("message"),
    )


#: What each failed restore test's stage was doing, for the check's note.
TEST_STAGES = {
    "choose": "choosing the recovery point",
    "room": "checking for room to restore it",
    "database": "restoring the database",
    "files": "restoring the files",
    "keys": "restoring the keys",
    "verify": "verifying the restored copy",
    "record": "recording the result",
    "cleanup": "cleaning up",
}


def _installer_block(row: InstallerBackup, test: InstallerRestoreTest | None) -> InstallerBackups:
    config = row.configuration
    return InstallerBackups(
        target=InstallerTarget(**config["target"]),
        every_minutes=config["every_minutes"],
        retention=InstallerRetention(**config["retention"]),
        restore_test_every_days=config["restore_test"].get("every_days"),
        kit_issued_at=_aware(config["kit_issued_at"]),
        latest_point=_point(row),
        last_run=InstallerRun(
            at=row.last_run_at,
            result=row.last_result,
            stage=row.last_stage or None,
            message=row.last_message or None,
        ),
        points=row.points,
        oldest_point_at=row.oldest_point_at,
        last_restore_test=test,
    )


def _installer_checks(
    goals: Targets,
    row: InstallerBackup,
    now: datetime,
    drill: tuple[datetime | None, int | None],
    test: InstallerRestoreTest | None,
) -> list[Check]:
    """The installer's backups, as it reported them (ADR 0360)."""
    point = _point(row)
    config = row.configuration
    target = int(goals.database.total_seconds())
    every = spoken(timedelta(minutes=int(config["every_minutes"])))
    checks: list[Check] = []

    label = "Database recovery point"
    if point is None:
        code = "backup_point_missing"
        note = "No recovery point has been taken yet: see the failed backups below."
        checks.append(_check("database", label, "failing", note, code, target=target))
        late = True
    else:
        age = _age(now, point.restorable_at) or 0
        late = age > target
        reading: dict[str, Any] = {"at": point.restorable_at, "measured": age, "target": target}
        if late:
            note = f"{_message('database_lag', goals)} One is due every {every}."
            checks.append(_check("database", label, "failing", note, "database_lag", **reading))
        else:
            note = f"A recovery point is taken every {every}; this one is within its target."
            checks.append(_check("database", label, "good", note, **reading))

    label = "Files in the latest recovery point"
    if point is None:
        checks.append(_check("backup_files", label, "failing", "No recovery point holds them yet."))
    else:
        files = f"{point.files_versions:,} file version{'' if point.files_versions == 1 else 's'}"
        note = f"{files} ({_size(point.files_bytes)}), {point.files_new_versions:,} new."
        if late:
            note += " The point is late, so files added since aren't in a backup."
        reading = {"at": point.taken_at, "measured": point.files_versions, "unit": "count"}
        checks.append(_check("backup_files", label, "failing" if late else "good", note, **reading))

    label = "Keys to read it back"
    kit = _aware(config["kit_issued_at"]).date().isoformat()
    if point is None:
        note = "No recovery point holds the deployment's keys yet."
        checks.append(_check("backup_keys", label, "failing", note))
    elif (row.latest_point or {})["keys"]["versions"] != settings.IKI_RECOVERY_KEY_VERSIONS:
        code = "backup_keys_mismatch"
        note = (
            f"{_message(code, goals)} Restored, its encrypted values couldn't be read: "
            "check that the keys weren't changed outside the installer, then take a backup."
        )
        checks.append(_check("backup_keys", label, "failing", note, code))
    else:
        note = (
            "The latest recovery point holds the keys this deployment uses. Keep the recovery "
            f"kit issued on {kit} off this machine: without it the backups can't be read."
        )
        checks.append(_check("backup_keys", label, "good", note))

    since = now - BACKUP_WINDOW
    failed = failures_since(row, since)
    label = "Failed backups in the last 24 hours"
    reading = {"measured": failed, "target": 0, "unit": "count"}
    if failed:
        note = _message("backup_failed", goals)
        if row.last_result == "failed" and row.last_message:
            note += f" The latest: {row.last_message}"
        checks.append(_check("failed_backups", label, "warning", note, "backup_failed", **reading))
    else:
        checks.append(_check("failed_backups", label, "good", "None failed.", **reading))

    label = "Copy off this machine"
    location = config["target"]["location"]
    if config["target"]["on_this_machine"]:
        code = "backup_on_machine"
        note = f"Backups go to {location}. {_message(code, goals)}"
        checks.append(_check("backup_copy", label, "warning", note, code))
    else:
        checks.append(_check("backup_copy", label, "good", f"Backups go to {location}."))

    drill_at, drill_age = drill
    found = _drill(goals, drill_at, drill_age)
    if test is not None and test.result == "failed":
        doing = TEST_STAGES.get(test.stage or "", "running")
        note = f"The latest restore test failed while {doing}: {test.message}"
        found = replace(
            found,
            state="failing",
            note=note,
            alert="restore_test_failed",
            at=test.at,
            measured=_age(now, test.at),
        )
    elif test is not None and found.state == "good":
        parts = [f"The latest restore test took {_span(test.duration_seconds or 0)}"]
        if test.files_checked is not None:
            plural = "" if test.files_checked == 1 else "s"
            parts.append(f"checked {test.files_checked:,} file{plural}")
        note = " and ".join(parts) + "."
        if test.data_until and test.point_taken_at:
            behind = int((test.point_taken_at - test.data_until).total_seconds())
            note += (
                f" The restored data reached {_span(max(0, behind))} before its point was taken."
            )
        found = replace(found, note=note)
    checks.append(found)
    return checks


def _standby_status(
    stored: dict[str, Any],
    report: recovery_authority.StandbyReading | None,
    now: datetime,
    goals: Targets,
) -> Check:
    key, label = "recovery_standby", "Recovery standby"
    state = stored.get("state")
    at = report.applied_at if report else None
    lag = _age(now, at)
    target = int(goals.replica.total_seconds())
    reading = {"at": at, "measured": lag, "target": target}

    if state in ("migrating", "promoting"):
        reason: CheckReason = "release" if state == "migrating" else "promotion"
        note = (
            "Paused while a release is applied. Recovery can use the point verified before it."
            if reason == "release"
            else "Promotion is in progress at the selected recovery point."
        )
        limit = (
            recovery_authority.RELEASE_FENCE_LIMIT
            if reason == "release"
            else recovery_authority.PROMOTION_FENCE_LIMIT
        )
        started = stored.get("fence_started_at")
        cutoff = stored.get("cutoff_at")
        code = "standby_fence_overdue" if started and now - _aware(started) > limit else None
        if reason == "release" and report and report.slot == "lost":
            code = "standby_slot_lost"
        return _check(
            key,
            label,
            "failing" if code else "warning",
            note,
            code,
            at=_aware(cutoff) if cutoff else None,
            target=target,
            reason=reason,
        )

    code = stored.get("failure") if state == "degraded" else None
    if report and report.slot == "lost":
        code = "standby_slot_lost"
    if state == "degraded" or code:
        code = code or "standby_degraded"
        return _check(key, label, "failing", _message(code, goals), code, **reading)

    if (
        report is None
        or now - report.observed_at > recovery_authority.STALE_AFTER
        or report.subscriber_unreadable
        or report.slot == "unknown"
    ):
        code = "standby_observer_stale"
        return _check(key, label, "unknown", _message(code, goals), code, target=target)
    if report.relation_missing:
        code = "standby_relation_missing"
        return _check(key, label, "failing", _message(code, goals), code, **reading)
    if report.apply_stalled or (report.apply_errors and report.subscription_enabled is not True):
        code = "standby_apply_stalled"
        return _check(key, label, "failing", _message(code, goals), code, **reading)
    if report.slot == "disconnected" or report.subscription_enabled is False:
        code = "standby_disconnected"
        return _check(
            key,
            label,
            "failing" if lag is not None and lag > target else "warning",
            _message(code, goals),
            code,
            **reading,
        )
    if lag is None or report.source_heartbeat_missing:
        code = "standby_heartbeat_missing"
        return _check(key, label, "unknown", _message(code, goals), code, **reading)
    if lag > target:
        code = "standby_rpo"
        return _check(key, label, "failing", _message(code, goals), code, **reading)
    note = "Current, verifying." if state == "verifying" else "Current."
    return _check(key, label, "good", note, None, **reading)


def _standby_checks(generation: str, now: datetime, goals: Targets, provider: str) -> list[Check]:
    stored = (
        DeploymentMode.objects.filter(pk=1, authority_generation=generation)
        .values_list("authority_standby", flat=True)
        .first()
        or {}
    )
    reading = stored.get("reading")
    observed = recovery_authority.StandbyReading.model_validate(reading) if reading else None
    checks = [_standby_status(stored, observed, now, goals)]

    # Standby-owned history is present even before the first successful vault read.
    fresh = observed is not None and now - observed.observed_at <= recovery_authority.STALE_AFTER
    report = observed if fresh else None
    lock_target = observed.lock_target_days if observed else None
    at = report.locked_at if report and lock_target is not None else None
    days = report.locked_window_days if report and lock_target is not None else None
    interval = 3600 if provider == "aws" else 21600
    if report and report.reserve_bytes is not None and report.retained_bytes is not None:
        code = report.reserve_alert()
        severity: State = "warning" if code else "good"
        if code == "standby_wal_critical":
            severity = "failing"
        checks.append(
            _check(
                "standby_wal",
                "Space held for the standby",
                severity,
                _message(code, goals) if code else "Below half of the reserve.",
                code,
                unit="percent",
                measured=report.retained_bytes * 100 // report.reserve_bytes,
            )
        )
    if report and report.publisher_auth_ok is not None:
        code = "standby_publisher_auth" if not report.publisher_auth_ok else None
        checks.append(
            _check(
                "standby_publisher_auth",
                "Publisher authentication",
                "failing" if code else "good",
                _message(code, goals) if code else "Verified a private, channel-bound SCRAM login.",
                code,
            )
        )
    if report and report.falling_behind:
        code = "standby_falling_behind"
        checks.append(
            _check("standby_apply", "Standby keeping up", "warning", ALERTS[code][1], code)
        )
    checks.extend(
        _locked(goals, (days, lock_target), (at, _age(now, at), interval), None, standby=True)
    )
    return checks


def status() -> Health:
    now = timezone.now()
    config = settings.IKI_BACKUP_HEALTH
    provider = config.get("provider", "unknown")
    installer = _installer() if provider == "installer" else None
    goals = _installer_goals(targets(config), installer)
    row = BackupHealth.objects.filter(pk=1, configuration=_revision(config)).first()
    fresh = row is not None and now - row.observed_at <= STALE_AFTER
    freshness: Freshness = "not_collected"
    if provider in READ:
        freshness = "current" if fresh else "stale" if row else "never"
    pitr: Pitr = "disabled" if provider in ("disabled", "installer") else "unknown"
    replication: Replication = "unknown" if config.get("rule") else "unavailable"
    replica: Replica = "unknown" if config.get("replica") else "unavailable"
    copies_backups = read_replica(config) and bool(config.get("replica"))
    copied: Replica = "unknown" if copies_backups else "unavailable"
    latest, failed, lag, replica_at, copied_at = None, None, None, None, None
    locked_at, locked_file_lag, effective_window = None, None, None
    if fresh and row:
        if row.pitr in ("enabled", "disabled"):
            pitr = cast("Pitr", row.pitr)
        latest, failed, lag = (
            row.latest_restorable_at,
            row.failed_backups,
            row.file_replication_lag_seconds,
        )
        if lag is not None:
            replication = "measured"
        if config.get("replica") and row.replica in ("measured", "missing", "broken"):
            replica = cast("Replica", row.replica)
            replica_at = row.replica_restorable_at
        if copies_backups and row.backup_copy in ("measured", "missing"):
            copied = cast("Replica", row.backup_copy)
            copied_at = row.backup_copy_restorable_at
        locked_at = row.locked_backup_at
        locked_file_lag = row.locked_files_lag_seconds
        effective_window = row.recovery_window_days

    drill = AuditEvent.objects.filter(action=recovery.DRILL).first()
    drill_at = _aware(drill.data["verified_at"]) if drill else None
    drill_age = _age(now, drill_at)
    readings = _Readings(
        goals,
        pitr,
        _age(now, latest),
        latest,
        replica,
        replica_at,
        _age(now, replica_at),
        copied,
        copied_at,
        _age(now, copied_at),
        failed,
        replication,
        lag,
    )
    block = None
    if installer is not None:
        test = _restore_test(drill, AuditEvent.objects.filter(action=recovery.DRILL_FAILED).first())
        checks = _installer_checks(goals, installer, now, (drill_at, drill_age), test)
        block = _installer_block(installer, test)
    else:
        # A deployment whose provider isn't read has only what can be said without one.
        checks = [_database(provider, readings)]
        if provider in (*READ, "unknown"):
            if not config.get("authority"):
                checks.append(_replica(readings))
            if copies_backups:
                checks.append(_backup_copy(readings))
            checks.append(_failures(readings))
        if provider != "installer":
            checks.append(_files(readings))
        checks.append(_drill(goals, drill_at, drill_age))
    copy = config.get("recoveryCopy")
    expected_window = config.get("recoveryWindowDays") or None
    locked_age = _age(now, locked_at)
    interval = int(copy["intervalSeconds"]) if copy else None
    if copy:
        locked = _locked(
            goals,
            (effective_window, expected_window),
            (locked_at, locked_age, interval),
            locked_file_lag,
        )
        checks.extend(c for c in locked if not config.get("authority") or c.key == "locked_files")

    if generation := read_only.authority_generation():
        label = "Recovery authority"
        checks.extend(_standby_checks(generation, now, goals, provider))
        readable, deposed, checked_at = recovery_authority.reading(generation, now)
        if not readable:
            checks.append(
                _check(
                    "recovery_authority",
                    label,
                    "unknown",
                    "Can't read recovery authority.",
                    "recovery_authority_unknown",
                    at=checked_at,
                )
            )
        elif deposed:
            checks.append(
                _check(
                    "recovery_authority",
                    label,
                    "failing",
                    read_only.DEPOSED_REASON,
                    at=checked_at,
                )
            )
        else:
            checks.append(
                _check(
                    "recovery_authority",
                    label,
                    "good",
                    "This deployment is the current writer.",
                    at=checked_at,
                )
            )

    since = dict(BackupAlert.objects.values_list("code", "raised_at"))
    alerts = [
        Signal(
            c.alert,
            "warning"
            if c.alert == "standby_disconnected" and c.state == "warning"
            else ALERTS[c.alert][0],
            _message(c.alert, goals),
            since.get(c.alert),
        )
        for c in checks
        if c.alert
    ]
    return Health(
        source=provider,
        observed_at=row.observed_at if row else None,
        observation=freshness,
        stale_after_seconds=int(STALE_AFTER.total_seconds()),
        pitr=pitr,
        latest_restorable_at=latest,
        failed_backups=failed,
        file_replication=replication,
        file_replication_lag_seconds=lag,
        database_replica=replica,
        database_replica_restorable_at=replica_at,
        database_replica_lag_seconds=readings.replica_age,
        database_backup_copy=copied,
        database_backup_copy_restorable_at=copied_at,
        database_backup_copy_lag_seconds=readings.backup_copy_age,
        last_restore_drill_at=drill_at,
        restore_drill_age_seconds=drill_age,
        recovery_window_days=effective_window,
        expected_recovery_window_days=expected_window,
        locked_backup_at=locked_at,
        locked_backup_age_seconds=locked_age,
        locked_backup_interval_seconds=interval,
        locked_files_lag_seconds=locked_file_lag,
        checks=checks,
        alerts=alerts,
        installer_backups=block,
    )


def _listed(signals: Iterable[Signal]) -> list[dict[str, str]]:
    return [{"code": s.code, "severity": s.severity, "message": s.message} for s in signals]


def send_alerts(now: datetime | None = None) -> int:
    """Tells Org Admins of each backup health condition that has lasted (``TELL_AFTER``),
    once, and once more when the ones they were told of end; each is audited, so the
    organization's webhooks receive it too. Any task runner may call it: they take turns.
    Returns how many notices it sent."""
    from iki_server.notifications import kinds
    from iki_server.notifications.services import notify, org_admins

    now = now or timezone.now()
    goals = goals_now()
    health = status()
    active = {signal.code: signal for signal in health.alerts}
    sent = 0
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended('iki.backup_alerts', 0))")
        known = {row.code: row for row in BackupAlert.objects.all()}
        BackupAlert.objects.bulk_create(
            BackupAlert(code=code, severity=signal.severity, raised_at=now)
            for code, signal in active.items()
            if code not in known
        )
        ended = [row for code, row in known.items() if code not in active]
        BackupAlert.objects.filter(code__in=[row.code for row in ended]).delete()
        due = [
            active[row.code]
            for row in known.values()
            if row.code in active
            and row.told_at is None
            and now - row.raised_at >= TELL_AFTER[active[row.code].severity]
        ]
        if due:
            BackupAlert.objects.filter(code__in=[s.code for s in due]).update(told_at=now)
            audit.record(
                "backup_health.alerted",
                data={"conditions": _listed(due), "active": _listed(active.values())},
            )
            critical = any(s.severity == "critical" for s in due)
            title = (
                due[0].message
                if len(due) == 1
                else f"{len(due)} backup health conditions need attention"
            )
            notify(
                org_admins(),
                kinds.BACKUP_HEALTH,
                title=title,
                body=" ".join(
                    [
                        *(s.message for s in due if len(due) > 1),
                        "Recovery after data loss may not reach as far as its targets."
                        if critical
                        else "Check it before it puts recovery at risk.",
                        "Admin → Backup health shows each reading against its target.",
                    ]
                ),
                path="/admin/backup-health/",
            )
            sent += 1
        cleared = [row for row in ended if row.told_at is not None]
        if cleared:
            ended_signals = [
                Signal(row.code, cast("Severity", row.severity), _message(row.code, goals))
                for row in cleared
            ]
            audit.record(
                "backup_health.cleared",
                data={"conditions": _listed(ended_signals), "active": _listed(active.values())},
            )
            notify(
                org_admins(),
                kinds.BACKUP_HEALTH,
                title="Backup health is back within its targets"
                if not active
                else f"{len(cleared)} backup health condition{'s' if len(cleared) > 1 else ''} "
                "ended",
                body=" ".join(f"Ended: {s.message}" for s in ended_signals)
                + (
                    f" {len(active)} other condition{'s' if len(active) > 1 else ''} "
                    "still show on Admin → Backup health."
                    if active
                    else ""
                ),
                path="/admin/backup-health/",
            )
            sent += 1
    return sent


def _observations(_options: CallbackOptions) -> Iterable[Observation]:
    close_old_connections()
    try:
        active = {signal.code for signal in status().alerts}
        for code, (severity, _) in ALERTS.items():
            yield Observation(int(code in active), {"condition": code, "severity": severity})
    finally:
        close_old_connections()


def observe() -> None:
    metrics.get_meter("iki.backup").create_observable_gauge(
        "iki.backup_health_alert", callbacks=[_observations]
    )


def as_dict() -> dict[str, Any]:
    return asdict(status())

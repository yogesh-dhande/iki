"""Collect provider observations separately and expose their freshness and coverage."""

import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any, Literal, cast

import boto3
import google.auth
import structlog
from botocore.config import Config
from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone
from google.auth.transport.requests import AuthorizedSession
from opentelemetry import metrics
from opentelemetry.metrics import CallbackOptions, Observation

from iki_server.audit.models import AuditEvent
from iki_server.core import recovery
from iki_server.core.models import BackupHealth
from iki_server.core.recovery_files import WATERMARKS
from iki_server.google_http import credential_request, restrict_google_session

logger = structlog.get_logger("iki.backup")
BACKUP_WINDOW = timedelta(days=1)
STALE_AFTER = timedelta(minutes=10)
DATABASE_TARGET = timedelta(minutes=5)
FILES_TARGET = timedelta(minutes=15)
DRILL_TARGET = timedelta(days=90)

ALERTS: dict[str, tuple[Literal["warning", "critical"], str]] = {
    "pitr_disabled": ("critical", "Point-in-time recovery is disabled."),
    "pitr_unknown": ("critical", "The database recovery window is unreadable."),
    "database_lag": ("critical", "The latest database recovery point is over five minutes old."),
    "backups_unknown": ("warning", "Backup failures could not be read."),
    "backup_failed": ("warning", "A database backup failed in the last 24 hours."),
    "file_replication_unknown": ("warning", "File replication lag is unavailable."),
    "file_replication_lag": ("warning", "File replication lag exceeds 15 minutes."),
    "restore_drill_due": ("warning", "A verified restore drill is due."),
    "recovery_window_short": ("critical", "The locked recovery window is shorter than configured."),
    "recovery_window_unknown": ("critical", "The locked recovery window could not be verified."),
    "locked_backup_unknown": ("critical", "No completed locked database copy could be verified."),
    "locked_backup_lag": (
        "critical",
        "The newest locked database copy is older than its interval.",
    ),
    "locked_files_unknown": ("warning", "Locked file replication could not be verified."),
    "locked_files_lag": ("critical", "Locked file replication exceeds 15 minutes."),
}

Pitr = Literal["enabled", "disabled", "unknown"]
Replication = Literal["measured", "unavailable", "unknown"]
Severity = Literal["warning", "critical"]
type Window = tuple[Pitr, datetime | None]
type Reading = tuple[Window, int | None, int | None]
UNKNOWN_WINDOW: Window = ("unknown", None)
UNKNOWN: Reading = (UNKNOWN_WINDOW, None, None)


@dataclass(frozen=True)
class Signal:
    code: str
    severity: Severity
    message: str


@dataclass(frozen=True)
class Health:
    source: str
    observed_at: datetime | None
    pitr: Pitr
    latest_restorable_at: datetime | None
    failed_backups: int | None
    file_replication: Replication
    file_replication_lag_seconds: int | None
    last_restore_drill_at: datetime | None
    restore_drill_age_seconds: int | None
    recovery_window_days: int | None
    expected_recovery_window_days: int | None
    locked_backup_at: datetime | None
    locked_backup_age_seconds: int | None
    locked_backup_interval_seconds: int | None
    locked_files_lag_seconds: int | None
    alerts: list[Signal]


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
        StartTime=now - FILES_TARGET,
        EndTime=now,
        Period=60,
        Statistics=["Maximum"],
    )["Datapoints"]
    return int(max(values, key=lambda point: point["Timestamp"])["Maximum"]) if values else None


def _aws(config: dict[str, Any], now: datetime) -> Reading:
    client_config = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2})
    rds = boto3.client("rds", region_name=config["region"], config=client_config)
    database = config["database"]

    def window() -> Window:
        [instance] = rds.describe_db_instances(DBInstanceIdentifier=database)["DBInstances"]
        if not instance["BackupRetentionPeriod"]:
            return "disabled", None
        latest = instance.get("LatestRestorableTime")
        return "enabled", _aware(latest) if latest else None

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

    return (
        _read("database", window, UNKNOWN_WINDOW),
        _read("failed_backups", failures, None),
        _read("file_replication", lag, None) if config.get("rule") else None,
    )


def _google(config: dict[str, Any], now: datetime) -> Reading:
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"], request=credential_request()
    )
    project = config["project"]
    base = f"https://sqladmin.googleapis.com/v1/projects/{project}/instances/{config['database']}"

    with AuthorizedSession(  # type: ignore[no-untyped-call]
        credentials, auth_request=credential_request(), refresh_timeout=5
    ) as session:
        restrict_google_session(session)

        def get(url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
            response = session.get(url, params=params, timeout=(3, 5), allow_redirects=False)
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
                f"https://monitoring.googleapis.com/v3/projects/{project}/timeSeries",
                {
                    "filter": 'metric.type="storage.googleapis.com/replication/turbo_max_delay" '
                    'AND resource.type="gcs_bucket" '
                    f"AND resource.labels.bucket_name={json.dumps(config['bucket'])}",
                    "interval.startTime": (now - FILES_TARGET).isoformat(),
                    "interval.endTime": now.isoformat(),
                },
            ).get("timeSeries", [])
            if not points:
                return None
            return max(int(series["points"][0]["value"]["int64Value"]) for series in points)

        return (
            _read("database", window, UNKNOWN_WINDOW),
            _read("failed_backups", failures, None),
            _read("file_replication", lag, None) if config.get("rule") else None,
        )


def _aws_locked(config: dict[str, Any], now: datetime) -> LockedReading:
    copy = config["recoveryCopy"]
    region = config["replicaRegion"]
    client_config = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2})
    sts = boto3.client("sts", region_name=config["region"], config=client_config)
    temporary = sts.assume_role(
        RoleArn=copy["observer"], RoleSessionName="iki-backup-health", DurationSeconds=900
    )["Credentials"]
    isolated = boto3.Session(
        aws_access_key_id=temporary["AccessKeyId"],
        aws_secret_access_key=temporary["SecretAccessKey"],
        aws_session_token=temporary["SessionToken"],
        region_name=region,
    )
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
        _read("locked_replication", lag, None),
    )


def _google_locked(config: dict[str, Any], now: datetime) -> LockedReading:
    copy = config["recoveryCopy"]
    service = "https://backupdr.googleapis.com/v1/"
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

        vault = get(service + copy["vault"])
        effective = vault.get("effectiveTime")
        locked = effective is not None and _aware(effective) <= now
        bucket_url = f"https://storage.googleapis.com/storage/v1/b/{copy['bucket']}"

        def window() -> int | None:
            files = get(bucket_url)
            retention = files.get("retentionPolicy", {})
            if not locked or not retention.get("isLocked") or not files["versioning"]["enabled"]:
                return None
            plan = get(service + copy["plan"])
            return min(
                int(plan["logRetentionDays"]),
                int(vault["backupMinimumEnforcedRetentionDuration"].removesuffix("s")) // 86400,
                int(retention["retentionPeriod"]) // 86400,
            )

        def latest() -> datetime | None:
            if not locked:
                return None
            database = f"projects/{config['project']}/instances/{config['database']}"
            sources = pages(
                f"{service}{copy['vault']}/dataSources",
                "dataSources",
                filter=f"dataSourceGcpResource.cloudSqlInstanceDatasourceProperties.name={database}",
            )
            return max(
                (
                    _aware(backup["consistencyTime"])
                    for source in sources
                    for backup in pages(f"{service}{source['name']}/backups", "backups")
                    if backup["state"] == "ACTIVE"
                    and _aware(backup["enforcedRetentionEndTime"]) > now
                ),
                default=None,
            )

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
            _read("locked_replication", lag, None),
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
    elif provider == "disabled":
        reading = (("disabled", None), None, None)
    (pitr, latest), failed, lag = reading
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
            "recovery_window_days": locked.days,
            "locked_backup_at": locked.point,
            "locked_files_lag_seconds": locked.file_lag,
        },
    )
    return row


def _age(now: datetime, when: datetime | None) -> int | None:
    return max(0, int((now - when).total_seconds())) if when else None


def status() -> Health:
    now = timezone.now()
    config = settings.IKI_BACKUP_HEALTH
    provider = config.get("provider", "unknown")
    row = BackupHealth.objects.filter(pk=1, configuration=_revision(config)).first()
    fresh = row is not None and now - row.observed_at <= STALE_AFTER
    pitr: Pitr = "disabled" if provider == "disabled" else "unknown"
    replication: Replication = "unknown" if config.get("rule") else "unavailable"
    latest, failed, lag = None, None, None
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
        locked_at = row.locked_backup_at
        locked_file_lag = row.locked_files_lag_seconds
        effective_window = row.recovery_window_days

    drill = AuditEvent.objects.filter(action=recovery.DRILL).first()
    drill_at = _aware(drill.data["verified_at"]) if drill else None
    drill_age = _age(now, drill_at)
    active: list[str] = []
    if pitr == "disabled":
        active.append("pitr_disabled")
    elif latest is None:
        active.append("pitr_unknown")
    elif now - latest > DATABASE_TARGET:
        active.append("database_lag")
    if failed is None and provider != "disabled":
        active.append("backups_unknown")
    elif failed:
        active.append("backup_failed")
    if replication != "measured":
        active.append("file_replication_unknown")
    elif lag is not None and lag > FILES_TARGET.total_seconds():
        active.append("file_replication_lag")
    if drill_age is None or drill_age > DRILL_TARGET.total_seconds():
        active.append("restore_drill_due")
    copy = config.get("recoveryCopy")
    expected_window = config.get("recoveryWindowDays") or None
    locked_age = _age(now, locked_at)
    interval = int(copy["intervalSeconds"]) if copy else None
    if copy:
        if effective_window is None:
            active.append("recovery_window_unknown")
        elif expected_window and effective_window < expected_window:
            active.append("recovery_window_short")
        if locked_age is None:
            active.append("locked_backup_unknown")
        elif interval and locked_age > interval:
            active.append("locked_backup_lag")
        if locked_file_lag is None:
            active.append("locked_files_unknown")
        elif locked_file_lag > FILES_TARGET.total_seconds():
            active.append("locked_files_lag")
    alerts = [Signal(code, *ALERTS[code]) for code in active]
    return Health(
        provider,
        row.observed_at if row else None,
        pitr,
        latest,
        failed,
        replication,
        lag,
        drill_at,
        drill_age,
        effective_window,
        expected_window,
        locked_at,
        locked_age,
        interval,
        locked_file_lag,
        alerts,
    )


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

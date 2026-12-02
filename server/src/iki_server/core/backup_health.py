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
    alerts: list[Signal]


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


def _aws(config: dict[str, str], now: datetime) -> Reading:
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
        values = cw.get_metric_statistics(
            Namespace="AWS/S3",
            MetricName="ReplicationLatency",
            Dimensions=[
                {"Name": "SourceBucket", "Value": config["bucket"]},
                {"Name": "DestinationBucket", "Value": config["destination"]},
                {"Name": "RuleId", "Value": config["rule"]},
            ],
            StartTime=now - FILES_TARGET,
            EndTime=now,
            Period=60,
            Statistics=["Maximum"],
        )["Datapoints"]
        if not values:
            return None
        return int(max(values, key=lambda point: point["Timestamp"])["Maximum"])

    return (
        _read("database", window, UNKNOWN_WINDOW),
        _read("failed_backups", failures, None),
        _read("file_replication", lag, None) if config.get("rule") else None,
    )


def _google(config: dict[str, str], now: datetime) -> Reading:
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
            backup = get(base)["settings"].get("backupConfiguration", {})
            if not backup.get("pointInTimeRecoveryEnabled"):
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


def _revision(config: dict[str, str]) -> str:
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
    replication: Replication = (
        "measured" if lag is not None else "unknown" if config.get("rule") else "unavailable"
    )
    row, _ = BackupHealth.objects.update_or_create(
        pk=1,
        defaults={
            "source": provider,
            "configuration": _revision(config),
            "observed_at": now,
            "pitr": pitr,
            "latest_restorable_at": latest,
            "failed_backups": failed,
            "file_replication": replication,
            "file_replication_lag_seconds": lag,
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

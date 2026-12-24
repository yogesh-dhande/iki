from datetime import timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from requests import HTTPError

from iki_server.audit.models import AuditEvent
from iki_server.core import backup_health
from iki_server.core.models import BackupHealth


@pytest.mark.django_db
def test_collection_freshness_and_independent_alerts(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {"provider": "aws", "database": "production", "rule": "rule"}
    collect = Mock(return_value=(("enabled", now - timedelta(minutes=7)), 2, 902))
    monkeypatch.setattr(backup_health, "_aws", collect)
    call_command("collect_backup_health")
    status = backup_health.status()
    assert status.pitr == "enabled"
    assert status.latest_restorable_at == now - timedelta(minutes=7)
    assert status.failed_backups == 2
    assert status.file_replication_lag_seconds == 902
    assert {signal.code for signal in status.alerts} == {
        "database_lag",
        "backup_failed",
        "file_replication_lag",
        "restore_drill_due",
    }
    assert status.observation == "current"

    BackupHealth.objects.update(observed_at=now - timedelta(minutes=11))
    status = backup_health.status()
    assert status.pitr == "unknown"
    assert status.latest_restorable_at is None
    assert status.failed_backups is None
    assert status.file_replication == "unknown"
    assert status.file_replication_lag_seconds is None
    assert {signal.code for signal in status.alerts} == {
        "pitr_unknown",
        "backups_unknown",
        "file_replication_unknown",
        "restore_drill_due",
    }
    assert status.observation == "stale"
    assert _checks(status) == {
        "audit_drain": ("pending", None),
        "audit_backlog": ("good", None),
        "record_verification": ("pending", None),
        "database": ("unknown", "pitr_unknown"),
        "failed_backups": ("unknown", "backups_unknown"),
        "file_replication": ("unknown", "file_replication_unknown"),
        "restore_drill": ("warning", "restore_drill_due"),
    }
    settings.IKI_BACKUP_HEALTH = {"provider": "aws", "database": "other", "rule": "rule"}
    assert backup_health.status().observed_at is None


@pytest.mark.django_db
def test_locked_file_lag_and_short_retention_alert_independently_of_pitr(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {
        "provider": "aws",
        "recoveryWindowDays": 35,
        "recoveryCopy": {"bucket": "recovery"},
    }
    monkeypatch.setattr(backup_health, "_aws", Mock(return_value=(("enabled", now), 0, None)))
    locked = Mock(return_value=backup_health.LockedReading(days=30, file_lag=4))
    monkeypatch.setattr(backup_health, "_aws_locked", locked)
    backup_health.collect()
    status = backup_health.status()
    assert status.pitr == "enabled"
    assert status.recovery_window_days == 30 and status.expected_recovery_window_days == 35
    assert status.locked_files_lag_seconds == 4
    assert "recovery_window_short" in {s.code for s in status.alerts}

    locked.return_value = backup_health.LockedReading(days=35, file_lag=901)
    backup_health.collect()
    status = backup_health.status()
    assert "locked_files_lag" in {s.code for s in status.alerts}
    assert "recovery_window_short" not in {s.code for s in status.alerts}


def test_aws_telemetry_is_scoped_and_a_failed_read_stays_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    rds = Mock()
    cloudwatch = Mock()
    rds.describe_db_instances.side_effect = OSError("unreachable")
    rds.get_paginator.return_value.paginate.return_value = [
        {
            "Events": [
                {"EventCategories": ["backup"], "Message": "Finished DB instance backup."},
                {"EventCategories": ["backup"], "Message": "Backup failed."},
            ]
        }
    ]
    cloudwatch.get_metric_statistics.return_value = {
        "Datapoints": [
            {"Timestamp": now, "Maximum": 0},
            {"Timestamp": now - timedelta(minutes=1), "Maximum": 925},
        ]
    }
    client = Mock(side_effect=[rds, cloudwatch])
    monkeypatch.setattr("boto3.client", client)
    found = backup_health._aws(
        {
            "region": "eu-west-1",
            "replicaRegion": "eu-central-1",
            "database": "iki",
            "bucket": "files",
            "destination": "dr",
            "rule": "replicate",
        },
        now,
    )
    assert found == (("unknown", None), 1, 0)
    assert [c.kwargs["region_name"] for c in client.call_args_list] == ["eu-west-1", "eu-central-1"]
    rds.describe_db_instances.assert_called_once_with(DBInstanceIdentifier="iki")
    assert rds.get_paginator.return_value.paginate.call_args.kwargs["SourceIdentifier"] == "iki"
    assert cloudwatch.get_metric_statistics.call_args.kwargs["Dimensions"] == [
        {"Name": "SourceBucket", "Value": "files"},
        {"Name": "DestinationBucket", "Value": "dr"},
        {"Name": "RuleId", "Value": "replicate"},
    ]


def test_aws_locked_age_uses_the_latest_source_time_inside_the_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    newest = now - timedelta(minutes=40)
    backup, snapshots, sts, rds = (Mock() for _ in range(4))
    sts.assume_role.return_value = {
        "Credentials": {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c"}
    }
    backup.describe_backup_vault.return_value = {
        "Locked": True,
        "LockDate": now - timedelta(days=1),
        "MinRetentionDays": 35,
    }
    backup.get_paginator.return_value.paginate.return_value = [
        {
            "RecoveryPoints": [
                {"RecoveryPointArn": "older-source", "Status": "COMPLETED", "CreationDate": now},
                {
                    "RecoveryPointArn": "newest-source",
                    "Status": "COMPLETED",
                    "CreationDate": newest,
                },
                {"RecoveryPointArn": "incomplete", "Status": "CREATING", "CreationDate": now},
            ]
        }
    ]
    snapshots.get_paginator.return_value.paginate.return_value = [
        {
            "DBSnapshots": [
                {
                    "DBSnapshotArn": "older-source",
                    "OriginalSnapshotCreateTime": now - timedelta(hours=2),
                },
                {"DBSnapshotArn": "newest-source", "OriginalSnapshotCreateTime": newest},
                {"DBSnapshotArn": "outside-vault", "OriginalSnapshotCreateTime": now},
                {"DBSnapshotArn": "incomplete", "OriginalSnapshotCreateTime": now},
            ]
        }
    ]
    rds.describe_db_instances.return_value = {"DBInstances": [{"BackupRetentionPeriod": 35}]}
    monkeypatch.setattr("boto3.client", Mock(side_effect=[sts, rds]))
    monkeypatch.setattr(
        "boto3.Session",
        Mock(return_value=Mock(client=Mock(side_effect=[backup, snapshots]))),
    )
    found = backup_health._aws_locked(
        {
            "region": "eu-west-1",
            "replicaRegion": "eu-west-2",
            "bucket": "source",
            "database": "iki",
            "recoveryCopy": {
                "observer": "role",
                "vault": "arn:vault",
                "bucket": "copy",
                "databaseArn": "arn:db",
            },
        },
        now,
    )
    assert found == backup_health.LockedReading(35, newest)
    snapshots.get_paginator.return_value.paginate.assert_called_once_with(SnapshotType="awsbackup")


def test_google_reads_the_pitr_window_backup_pages_and_bucket_lag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    get = Mock(
        side_effect=[
            {"settings": {"backupConfiguration": {"pointInTimeRecoveryEnabled": True}}},
            {"latestRecoveryTime": now.isoformat()},
            {
                "items": [{"status": "SUCCESSFUL", "enqueuedTime": now.isoformat()}],
                "nextPageToken": "next",
            },
            {"items": [{"status": "FAILED", "enqueuedTime": now.isoformat()}]},
            {"timeSeries": [{"points": [{"value": {"int64Value": "8"}}]}]},
        ]
    )
    session = Mock()
    session.get.side_effect = lambda *args, **kwargs: Mock(json=lambda: get(*args, **kwargs))
    transport = Mock()
    transport.__enter__ = Mock(return_value=session)
    transport.__exit__ = Mock(return_value=None)
    monkeypatch.setattr("google.auth.default", lambda **_: (Mock(), "proj"))
    monkeypatch.setattr(backup_health, "AuthorizedSession", lambda *args, **kwargs: transport)
    monkeypatch.setattr(backup_health, "restrict_google_session", lambda _: None)
    found = backup_health._google(
        {"project": "proj", "database": "iki", "bucket": "files", "rule": "turbo"},
        now,
    )
    assert found == (("enabled", now), 1, 8)
    assert "/projects/proj/instances/iki/getLatestRecoveryTime" in get.call_args_list[1].args[0]
    assert get.call_args_list[3].kwargs["params"]["pageToken"] == "next"
    assert 'bucket_name="files"' in get.call_args_list[4].kwargs["params"]["filter"]


@pytest.mark.parametrize("project", ["recovery", "111111111111"])
def test_google_locked_snapshot_matches_the_database_in_paginated_sources(
    monkeypatch: pytest.MonkeyPatch, project: str
) -> None:
    now = timezone.now()
    cutoff = now - timedelta(minutes=5)
    vault = "projects/recovery/locations/us-east1/backupVaults/standby"
    plan = "projects/recovery/locations/us-east1/backupPlans/standby"
    source = f"{vault}/dataSources/standby"
    service = backup_health.GOOGLE_BACKUP_DR_API
    seen: list[str] = []

    def data_source(name: str, project_id: str, project_number: str) -> dict[str, Any]:
        return {
            "name": f"{vault}/dataSources/{name}",
            "dataSourceGcpResource": {
                "gcpResourcename": f"projects/{project_number}/instances/standby",
                "cloudSqlInstanceDatasourceProperties": {
                    "name": f"projects/{project_id}/instances/standby",
                },
            },
        }

    replies = {
        (vault, None): {
            "effectiveTime": (now - timedelta(days=8)).isoformat(),
            "backupMinimumEnforcedRetentionDuration": "3024000s",
        },
        (plan, None): {"logRetentionDays": 35},
        (f"{vault}/dataSources", None): {
            "nextPageToken": "next",
            "dataSources": [data_source("other", "unrelated", "222222222222")],
        },
        (f"{vault}/dataSources", "next"): {
            "dataSources": [data_source("standby", "recovery", "111111111111")],
        },
        (f"{source}/backups", None): {
            "backups": [
                {
                    "state": "ACTIVE",
                    "consistencyTime": cutoff.isoformat(),
                    "enforcedRetentionEndTime": (now + timedelta(days=1)).isoformat(),
                },
                {
                    "state": "ACTIVE",
                    "consistencyTime": now.isoformat(),
                    "enforcedRetentionEndTime": now.isoformat(),
                },
            ],
        },
    }

    def get(url: str, params: dict[str, str] | None, **_: Any) -> Mock:
        assert url.startswith(service)
        path = url.removeprefix(service)
        seen.append(path)
        query = params or {}
        if "filter" in query:
            return Mock(
                status_code=400,
                raise_for_status=Mock(
                    side_effect=HTTPError("The request was invalid: invalid list filter")
                ),
            )
        body = replies[path, query.get("pageToken")]
        return Mock(json=lambda: body)

    transport = Mock()
    transport.__enter__ = Mock(return_value=Mock(get=get))
    transport.__exit__ = Mock(return_value=None)
    monkeypatch.setattr("google.auth.default", lambda **_: (Mock(), project))
    monkeypatch.setattr(backup_health, "AuthorizedSession", lambda *args, **kwargs: transport)
    monkeypatch.setattr(backup_health, "restrict_google_session", lambda _: None)
    config = {
        "project": project,
        "database": "standby",
        "recoveryCopy": {"vault": vault, "plan": plan},
    }

    observed = backup_health._google_locked(config, now)
    assert observed == backup_health.LockedReading(35, cutoff, None)
    assert seen == [
        vault,
        plan,
        f"{vault}/dataSources",
        f"{vault}/dataSources",
        f"{source}/backups",
    ]


def _checks(status: backup_health.Health) -> dict[str, tuple[str, str | None]]:
    return {check.key: (check.state, check.alert) for check in status.checks}


@pytest.mark.django_db
def test_a_deployment_whose_protection_isnt_reported_says_each_part_cant_be_read(
    settings: Any,
) -> None:
    settings.IKI_BACKUP_HEALTH = {}
    status = backup_health.status()
    assert status.source == "unknown"
    assert status.observation == "not_collected"
    assert _checks(status) == {
        "audit_drain": ("pending", None),
        "audit_backlog": ("good", None),
        "record_verification": ("pending", None),
        "database": ("unknown", "pitr_unknown"),
        "failed_backups": ("unknown", "backups_unknown"),
        "file_replication": ("unknown", "file_replication_unknown"),
        "restore_drill": ("warning", "restore_drill_due"),
    }
    assert "pitr_unknown" in {s.code for s in status.alerts if s.severity == "critical"}


@pytest.mark.django_db
def test_a_deployment_without_pitr_fails_rather_than_passing_quietly(settings: Any) -> None:
    settings.IKI_BACKUP_HEALTH = {"provider": "disabled"}
    status = backup_health.status()
    assert status.pitr == "disabled"
    assert _checks(status) == {
        "audit_drain": ("pending", None),
        "audit_backlog": ("good", None),
        "record_verification": ("pending", None),
        "database": ("failing", "pitr_disabled"),
        "file_replication": ("unknown", "file_replication_unknown"),
        "restore_drill": ("warning", "restore_drill_due"),
    }
    (database, *_) = status.checks
    assert database.note.startswith("Point-in-time recovery is off")


@pytest.mark.django_db
def test_the_single_machine_installer_says_it_has_no_backups_yet(settings: Any) -> None:
    settings.IKI_BACKUP_HEALTH = {"provider": "installer"}
    backup_health.collect()
    status = backup_health.status()
    assert status.source == "installer"
    assert status.observation == "not_collected"
    assert _checks(status) == {
        "audit_drain": ("pending", None),
        "audit_backlog": ("good", None),
        "record_verification": ("pending", None),
        "database": ("failing", "backups_not_configured"),
        "restore_drill": ("warning", "restore_drill_due"),
    }
    assert {s.code: s.severity for s in status.alerts} == {
        "backups_not_configured": "critical",
        "restore_drill_due": "warning",
    }


@pytest.mark.django_db
def test_readings_the_provider_cant_give_are_unknown_not_good(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.IKI_BACKUP_HEALTH = {"provider": "gcp", "rule": "turbo"}
    assert backup_health.status().observation == "never"
    monkeypatch.setattr(backup_health, "_google", Mock(side_effect=OSError("denied")))
    backup_health.collect()
    status = backup_health.status()
    assert status.observation == "current"
    assert _checks(status) == {
        "audit_drain": ("pending", None),
        "audit_backlog": ("good", None),
        "record_verification": ("pending", None),
        "database": ("unknown", "pitr_unknown"),
        "failed_backups": ("unknown", "backups_unknown"),
        "file_replication": ("unknown", "file_replication_unknown"),
        "restore_drill": ("warning", "restore_drill_due"),
    }


def test_targets_that_arent_positive_whole_numbers_keep_the_defaults() -> None:
    goals = backup_health.targets(
        {"targets": {"databaseMinutes": 0, "standbyMinutes": "25", "fileReplicationMinutes": True}}
    )
    assert goals == backup_health.Targets(
        timedelta(minutes=5),
        timedelta(minutes=5),
        timedelta(minutes=15),
        timedelta(days=90),
    )
    # On AWS, the standby's default is the provider's: 30 minutes.
    goals = backup_health.targets({"provider": "aws", "targets": {"standbyMinutes": 0}})
    assert goals.standby == timedelta(minutes=30) and goals.database == timedelta(minutes=5)
    assert backup_health.targets({"provider": "gcp"}).standby == timedelta(minutes=5)
    assert backup_health.spoken(timedelta(days=90)) == "90 days"
    assert backup_health.spoken(timedelta(minutes=1)) == "1 minute"
    assert backup_health.spoken(timedelta(minutes=90)) == "90 minutes"


@pytest.mark.django_db
def test_conditions_that_last_are_told_once_and_their_end_is_told(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from org_world import build_world

    from iki_server.notifications.models import Notification
    from iki_server.webhooks.events import EVENTS

    world = build_world()
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {
        "provider": "aws",
        "database": "iki",
        "rule": "rule",
    }
    healthy = (("enabled", now + timedelta(minutes=10)), 0, 30)
    behind = (("enabled", now - timedelta(minutes=34)), 0, 30)
    reader = Mock(return_value=behind)
    monkeypatch.setattr(backup_health, "_aws", reader)
    # A verified drill, so only the local database recovery point's age is a condition.
    AuditEvent.objects.create(action="recovery.drill_passed", data={"verified_at": now.isoformat()})
    told = Notification.objects.filter(kind="backup.health_changed")

    backup_health.collect()
    assert backup_health.send_alerts(now) == 0
    (alert,) = backup_health.status().alerts
    assert (alert.code, alert.since) == ("database_lag", now)
    # Not yet: a critical condition is told once it has lasted five minutes.
    assert backup_health.send_alerts(now + timedelta(minutes=4)) == 0
    assert backup_health.send_alerts(now + timedelta(minutes=5)) == 1
    assert backup_health.send_alerts(now + timedelta(minutes=6)) == 0
    (notice,) = told.filter(recipient=world.users["org_admin"])
    assert notice.title == "The latest database recovery point is over 5 minutes old."
    assert notice.path == "/admin/backup-health/"
    assert not told.filter(recipient=world.users["editor"]).exists()
    (alerted,) = AuditEvent.objects.filter(action="backup_health.alerted")
    assert alerted.data["conditions"] == [
        {
            "code": "database_lag",
            "severity": "critical",
            "message": "The latest database recovery point is over 5 minutes old.",
        }
    ]
    assert EVENTS["backup_health.alerted"].org and not EVENTS["backup_health.alerted"].project

    reader.return_value = healthy
    backup_health.collect()
    assert backup_health.send_alerts(now + timedelta(minutes=7)) == 1
    ended = told.filter(recipient=world.users["org_admin"]).order_by("-created_at").first()
    assert ended is not None and ended.title == "Backup health is back within its targets"
    (cleared,) = AuditEvent.objects.filter(action="backup_health.cleared")
    assert cleared.data["active"] == []
    assert backup_health.status().alerts == []

    # A condition that ends before it's told is never told, nor its end.
    reader.return_value = behind
    backup_health.collect()
    backup_health.send_alerts(now + timedelta(minutes=8))
    reader.return_value = healthy
    backup_health.collect()
    assert backup_health.send_alerts(now + timedelta(minutes=10)) == 0
    assert told.filter(recipient=world.users["org_admin"]).count() == 2


@pytest.mark.django_db
def test_record_check_is_observed_even_when_backups_are_disabled(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry.metrics import CallbackOptions

    from iki_server.audit.models import RecordCheck

    settings.IKI_BACKUP_HEALTH = {"provider": "disabled"}
    monkeypatch.setattr(backup_health, "close_old_connections", lambda: None)
    now = timezone.now()
    RecordCheck.objects.create(
        started_at=now - timedelta(seconds=20),
        advanced_at=now,
        running=False,
        finished_at=now,
        last_checked=2100,
        last_mismatched=2,
        last_seconds=20,
    )
    check = next(c for c in backup_health.status().checks if c.key == "record_verification")
    assert "2,100 checked" in check.note and check.state == "failing"
    observations = list(backup_health._observations(CallbackOptions()))
    assert any(
        o.attributes == {"condition": "records_mismatch", "severity": "critical"} and o.value == 1
        for o in observations
    )


@pytest.mark.django_db
def test_publisher_awaits_its_first_window() -> None:
    publisher, backlog = backup_health._audit_checks(timezone.now())
    assert publisher.state == "pending" and publisher.alert is None
    assert publisher.note == (
        "Nothing has been recorded yet, so nothing has gone to the independent audit log. "
        "The first event goes as soon as anything is recorded."
    )
    assert backlog.state == "good"


@pytest.mark.django_db
@pytest.mark.parametrize(("days", "interval"), [(1, "24 hours"), (3, "3 days")])
def test_first_readings_are_pending_until_due(settings: Any, days: int, interval: str) -> None:
    settings.IKI_RECORD_CHECK_DAYS = days
    installed = (
        MigrationRecorder(connection)
        .migration_qs.get(app="iki_audit", name="0012_record_check")
        .applied
    )
    deadline = installed + timedelta(days=days)
    check = backup_health._record_check(deadline)
    assert check.state == "pending" and check.alert is None
    assert interval + " after Iki was installed." in check.note
    late = backup_health._record_check(deadline + timedelta(microseconds=1))
    assert (late.state, late.alert) == ("warning", "records_overdue")
    assert "overdue" in late.note and "hasn't run yet" not in late.note

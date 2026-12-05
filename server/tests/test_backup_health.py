from datetime import timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.utils import timezone

from iki_server.core import backup_health
from iki_server.core.models import BackupHealth

UNREAD = backup_health.UNKNOWN_REPLICA


@pytest.mark.django_db
def test_collection_freshness_and_independent_alerts(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {"provider": "aws", "database": "production", "rule": "rule"}
    collect = Mock(return_value=(("enabled", now - timedelta(minutes=7)), 2, 902, UNREAD))
    monkeypatch.setattr(backup_health, "_aws", collect)
    call_command("collect_backup_health")
    status = backup_health.status()
    assert status.pitr == "enabled"
    assert status.latest_restorable_at == now - timedelta(minutes=7)
    assert status.failed_backups == 2
    assert status.file_replication_lag_seconds == 902
    assert {signal.code for signal in status.alerts} == {
        "database_lag",
        "database_replica_unknown",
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
        "database_replica_unknown",
        "backups_unknown",
        "file_replication_unknown",
        "restore_drill_due",
    }
    assert status.observation == "stale"
    assert {check.state for check in status.checks} == {"unknown", "warning"}
    settings.IKI_BACKUP_HEALTH = {"provider": "aws", "database": "other", "rule": "rule"}
    assert backup_health.status().observed_at is None


@pytest.mark.django_db
def test_locked_copy_lag_and_short_retention_alert_independently_of_pitr(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {
        "provider": "aws",
        "recoveryWindowDays": 35,
        "recoveryCopy": {"intervalSeconds": 3600},
    }
    monkeypatch.setattr(
        backup_health, "_aws", Mock(return_value=(("enabled", now), 0, None, UNREAD))
    )
    locked = Mock(return_value=backup_health.LockedReading(30, now - timedelta(hours=2), 4))
    monkeypatch.setattr(backup_health, "_aws_locked", locked)
    backup_health.collect()
    status = backup_health.status()
    assert status.pitr == "enabled"
    assert status.recovery_window_days == 30 and status.expected_recovery_window_days == 35
    assert status.locked_backup_at == now - timedelta(hours=2)
    assert (status.locked_backup_age_seconds or 0) >= 7200
    assert status.locked_backup_interval_seconds == 3600
    assert status.locked_files_lag_seconds == 4
    assert {"locked_backup_lag", "recovery_window_short"} <= {s.code for s in status.alerts}

    locked.return_value = backup_health.LockedReading(35, now - timedelta(minutes=20), 901)
    backup_health.collect()
    status = backup_health.status()
    assert "locked_files_lag" in {s.code for s in status.alerts}
    assert {"locked_backup_lag", "recovery_window_short"}.isdisjoint(s.code for s in status.alerts)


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
    assert found == (("unknown", None), 1, 0, UNREAD)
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
    backup, snapshots, objects, sts, rds, cloudwatch = (Mock() for _ in range(6))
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
    objects.get_object_lock_configuration.return_value = {
        "ObjectLockConfiguration": {
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 34}},
        }
    }
    rds.describe_db_instances.return_value = {"DBInstances": [{"BackupRetentionPeriod": 35}]}
    cloudwatch.get_metric_statistics.return_value = {"Datapoints": []}
    monkeypatch.setattr("boto3.client", Mock(side_effect=[sts, rds, cloudwatch]))
    monkeypatch.setattr(
        "boto3.Session",
        Mock(return_value=Mock(client=Mock(side_effect=[backup, objects, snapshots]))),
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
    assert found == backup_health.LockedReading(34, newest)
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
    assert found == (("enabled", now), 1, 8, UNREAD)
    assert "/projects/proj/instances/iki/getLatestRecoveryTime" in get.call_args_list[1].args[0]
    assert get.call_args_list[3].kwargs["params"]["pageToken"] == "next"
    assert 'bucket_name="files"' in get.call_args_list[4].kwargs["params"]["filter"]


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
        "database": ("unknown", "pitr_unknown"),
        "database_replica": ("unknown", "database_replica_unknown"),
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
    settings.IKI_BACKUP_HEALTH = {"provider": "gcp", "rule": "turbo", "replica": "iki-dr"}
    assert backup_health.status().observation == "never"
    monkeypatch.setattr(backup_health, "_google", Mock(side_effect=OSError("denied")))
    backup_health.collect()
    status = backup_health.status()
    assert status.observation == "current"
    assert _checks(status) == {
        "database": ("unknown", "pitr_unknown"),
        "database_replica": ("unknown", "database_replica_unknown"),
        "failed_backups": ("unknown", "backups_unknown"),
        "file_replication": ("unknown", "file_replication_unknown"),
        "restore_drill": ("warning", "restore_drill_due"),
    }


@pytest.mark.django_db
def test_the_replicas_measured_lag_is_shown_against_the_configured_target(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An AWS copy in the DR region 13 minutes behind, as a live drill measured its steady
    state, is within the 30-minute AWS default; 31 minutes behind misses it and says so. A
    deployment that sets its own target is measured against that one."""
    now = timezone.now()
    config = {"provider": "aws", "database": "iki", "rule": "rule", "replica": "eu-central-1"}
    settings.IKI_BACKUP_HEALTH = config

    def behind(minutes: int) -> backup_health.Check:
        reading = (
            ("enabled", now - timedelta(minutes=2)),
            0,
            30,
            ("measured", now - timedelta(minutes=minutes)),
        )
        monkeypatch.setattr(backup_health, "_aws", Mock(return_value=reading))
        backup_health.collect()
        return next(c for c in backup_health.status().checks if c.key == "database_replica")

    replica = behind(13)
    assert (replica.state, replica.alert, replica.target) == ("good", None, 1800)
    assert replica.measured is not None and 780 <= replica.measured < 800
    assert replica.note == "Within its target of 30 minutes."
    status = backup_health.status()
    assert status.database_replica == "measured"
    assert status.database_replica_lag_seconds == replica.measured
    assert _checks(status)["database"] == ("good", None)

    replica = behind(31)
    assert (replica.state, replica.alert, replica.target) == (
        "failing",
        "database_replica_lag",
        1800,
    )
    assert replica.note == "The database's copy in its other region is over 30 minutes behind."

    settings.IKI_BACKUP_HEALTH = {**config, "targets": {"replicaMinutes": 10}}
    replica = behind(13)
    assert (replica.state, replica.alert, replica.target) == (
        "failing",
        "database_replica_lag",
        600,
    )
    assert replica.note == "The database's copy in its other region is over 10 minutes behind."

    monkeypatch.setattr(
        backup_health,
        "_aws",
        Mock(return_value=(("enabled", now - timedelta(minutes=2)), 0, 30, ("missing", None))),
    )
    backup_health.collect()
    assert _checks(backup_health.status())["database_replica"] == (
        "failing",
        "database_replica_missing",
    )


@pytest.mark.django_db
def test_a_google_cloud_replica_keeps_the_five_minute_target(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google Cloud's copy is a replica, seconds behind: 5 minutes is its target, so one 13
    minutes behind fails (ADR 0107)."""
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {
        "provider": "gcp",
        "project": "iki-test",
        "database": "iki",
        "rule": "turbo",
        "replica": "iki-dr",
    }
    reading = (
        ("enabled", now - timedelta(minutes=2)),
        0,
        30,
        ("measured", now - timedelta(minutes=13)),
    )
    monkeypatch.setattr(backup_health, "_google", Mock(return_value=reading))
    backup_health.collect()
    replica = next(c for c in backup_health.status().checks if c.key == "database_replica")
    assert (replica.state, replica.alert, replica.target) == (
        "failing",
        "database_replica_lag",
        300,
    )
    assert replica.note == "The database's copy in its other region is over 5 minutes behind."


def test_targets_that_arent_positive_whole_numbers_keep_the_defaults() -> None:
    goals = backup_health.targets(
        {"targets": {"databaseMinutes": 0, "replicaMinutes": "25", "fileReplicationMinutes": True}}
    )
    assert goals == backup_health.Targets(
        timedelta(minutes=5), timedelta(minutes=5), timedelta(minutes=15), timedelta(days=90)
    )
    # On AWS, the replica's default is the provider's: 30 minutes.
    goals = backup_health.targets({"provider": "aws", "targets": {"replicaMinutes": 0}})
    assert goals.replica == timedelta(minutes=30) and goals.database == timedelta(minutes=5)
    assert backup_health.targets({"provider": "gcp"}).replica == timedelta(minutes=5)
    assert backup_health.spoken(timedelta(days=90)) == "90 days"
    assert backup_health.spoken(timedelta(minutes=1)) == "1 minute"
    assert backup_health.spoken(timedelta(minutes=90)) == "90 minutes"


def test_aws_reads_the_database_copy_where_its_backups_are_replicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    arn = "arn:aws:rds:eu-central-1:123456789012:auto-backup:ab-xyz"
    rds, there = Mock(), Mock()
    rds.describe_db_instances.return_value = {
        "DBInstances": [
            {
                "BackupRetentionPeriod": 35,
                "LatestRestorableTime": now,
                "DBInstanceAutomatedBackupsReplications": [
                    {"DBInstanceAutomatedBackupsArn": arn.replace("eu-central-1", "us-east-1")},
                    {"DBInstanceAutomatedBackupsArn": arn},
                ],
            }
        ]
    }
    rds.get_paginator.return_value.paginate.return_value = [{"Events": []}]
    there.describe_db_instance_automated_backups.return_value = {
        "DBInstanceAutomatedBackups": [
            {"RestoreWindow": {"LatestTime": now - timedelta(minutes=13)}}
        ]
    }
    client = Mock(side_effect=[rds, there])
    monkeypatch.setattr("boto3.client", client)
    config = {"region": "eu-west-1", "database": "iki", "replica": "eu-central-1"}
    found = backup_health._aws(config, now)
    assert found == (("enabled", now), 0, None, ("measured", now - timedelta(minutes=13)))
    assert [c.kwargs["region_name"] for c in client.call_args_list] == [
        "eu-west-1",
        "eu-central-1",
    ]
    there.describe_db_instance_automated_backups.assert_called_once_with(
        DBInstanceAutomatedBackupsArn=arn
    )

    rds.describe_db_instances.return_value["DBInstances"][0][
        "DBInstanceAutomatedBackupsReplications"
    ] = []
    monkeypatch.setattr("boto3.client", Mock(side_effect=[rds]))
    assert backup_health._aws(config, now)[3] == ("missing", None)


def test_google_reads_the_replicas_lag_and_says_when_its_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    end = now - timedelta(seconds=30)
    responses: list[Any] = []

    def respond(url: str, **kwargs: Any) -> Mock:
        body, status_code = responses.pop(0)
        response = Mock(status_code=status_code, json=lambda: body)
        response.url, response.params = url, kwargs.get("params")
        seen.append(response)
        return response

    seen: list[Mock] = []
    session = Mock()
    session.get.side_effect = respond
    transport = Mock()
    transport.__enter__ = Mock(return_value=session)
    transport.__exit__ = Mock(return_value=None)
    monkeypatch.setattr("google.auth.default", lambda **_: (Mock(), "proj"))
    monkeypatch.setattr(backup_health, "AuthorizedSession", lambda *args, **kwargs: transport)
    monkeypatch.setattr(backup_health, "restrict_google_session", lambda _: None)
    window = [
        ({"settings": {"backupConfiguration": {"pointInTimeRecoveryEnabled": True}}}, 200),
        ({"latestRecoveryTime": now.isoformat()}, 200),
        ({"items": []}, 200),
    ]
    lag = {"interval": {"endTime": end.isoformat()}, "value": {"doubleValue": 2.5}}
    older = {
        "interval": {"endTime": (end - timedelta(minutes=1)).isoformat()},
        "value": {"doubleValue": 900.0},
    }
    responses.extend(
        [*window, ({"name": "iki-dr"}, 200), ({"timeSeries": [{"points": [lag, older]}]}, 200)]
    )
    config = {"project": "proj", "database": "iki", "replica": "iki-dr"}
    found = backup_health._google(config, now)
    assert found[3] == ("measured", end - timedelta(seconds=2.5))
    assert seen[3].url.endswith("/projects/proj/instances/iki-dr")
    assert 'resource.labels.database_id="proj:iki-dr"' in seen[4].params["filter"]

    responses.extend([*window, ({"error": "not found"}, 404)])
    assert backup_health._google(config, now)[3] == ("missing", None)


@pytest.mark.django_db
def test_conditions_that_last_are_told_once_and_their_end_is_told(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from org_world import build_world

    from iki_server.audit.models import AuditEvent
    from iki_server.notifications.models import Notification
    from iki_server.webhooks.events import EVENTS

    world = build_world()
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {
        "provider": "aws",
        "database": "iki",
        "rule": "rule",
        "replica": "r",
    }
    healthy = (("enabled", now), 0, 30, ("measured", now))
    behind = (("enabled", now), 0, 30, ("measured", now - timedelta(minutes=34)))
    reader = Mock(return_value=behind)
    monkeypatch.setattr(backup_health, "_aws", reader)
    # A verified drill, so only the replica's lag is a condition.
    AuditEvent.objects.create(action="recovery.drill_passed", data={"verified_at": now.isoformat()})
    told = Notification.objects.filter(kind="backup.health_changed")

    backup_health.collect()
    assert backup_health.send_alerts(now) == 0
    (alert,) = backup_health.status().alerts
    assert (alert.code, alert.since) == ("database_replica_lag", now)
    # Not yet: a critical condition is told once it has lasted five minutes.
    assert backup_health.send_alerts(now + timedelta(minutes=4)) == 0
    assert backup_health.send_alerts(now + timedelta(minutes=5)) == 1
    assert backup_health.send_alerts(now + timedelta(minutes=6)) == 0
    (notice,) = told.filter(recipient=world.users["org_admin"])
    assert notice.title == "The database's copy in its other region is over 30 minutes behind."
    assert notice.path == "/admin/backup-health/"
    assert not told.filter(recipient=world.users["editor"]).exists()
    (alerted,) = AuditEvent.objects.filter(action="backup_health.alerted")
    assert alerted.data["conditions"] == [
        {
            "code": "database_replica_lag",
            "severity": "critical",
            "message": "The database's copy in its other region is over 30 minutes behind.",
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

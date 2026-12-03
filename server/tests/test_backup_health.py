from datetime import timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.utils import timezone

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
    monkeypatch.setattr(backup_health, "_aws", Mock(return_value=(("enabled", now), 0, None)))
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
    assert found == (("enabled", now), 1, 8)
    assert "/projects/proj/instances/iki/getLatestRecoveryTime" in get.call_args_list[1].args[0]
    assert get.call_args_list[3].kwargs["params"]["pageToken"] == "next"
    assert 'bucket_name="files"' in get.call_args_list[4].kwargs["params"]["filter"]

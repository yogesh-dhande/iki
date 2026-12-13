from datetime import datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.utils import timezone
from requests import HTTPError

from iki_server.audit.models import AuditEvent
from iki_server.core import backup_health
from iki_server.core.models import BackupHealth

UNREAD = backup_health.UNKNOWN_REPLICA


@pytest.mark.django_db
def test_collection_freshness_and_independent_alerts(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {"provider": "aws", "database": "production", "rule": "rule"}
    collect = Mock(return_value=(("enabled", now - timedelta(minutes=7)), 2, 902, UNREAD, UNREAD))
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
        backup_health, "_aws", Mock(return_value=(("enabled", now), 0, None, UNREAD, UNREAD))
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
    assert found == (("unknown", None), 1, 0, UNREAD, UNREAD)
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
    assert found == (("enabled", now), 1, 8, UNREAD, UNREAD)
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
            UNREAD,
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
        Mock(
            return_value=(("enabled", now - timedelta(minutes=2)), 0, 30, ("missing", None), UNREAD)
        ),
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
        UNREAD,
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
        timedelta(minutes=5),
        timedelta(minutes=5),
        timedelta(minutes=30),
        timedelta(minutes=15),
        timedelta(days=90),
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
    assert found == (("enabled", now), 0, None, ("measured", now - timedelta(minutes=13)), UNREAD)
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
    healthy = (("enabled", now), 0, 30, ("measured", now), UNREAD)
    behind = (("enabled", now), 0, 30, ("measured", now - timedelta(minutes=34)), UNREAD)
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


#: As deploy/aws/production gives it with database_replica on (ADR 0368).
WITH_READ_REPLICA = {
    "provider": "aws",
    "database": "iki-production",
    "region": "eu-west-1",
    "replicaRegion": "eu-central-1",
    "bucket": "iki-production-files",
    "destination": "iki-production-files-dr",
    "rule": "everything-to-eu-central-1",
    "replica": "eu-central-1",
    "replicaInstance": "iki-production-dr",
}
SOURCE = "arn:aws:rds:eu-west-1:123456789012:db:iki-production"


class NotFoundError(Exception):
    """RDS's DBInstanceNotFoundFault, as the client models it."""


def _rds_in_both_regions(
    monkeypatch: pytest.MonkeyPatch,
    replica: dict[str, Any] | None,
    lag: list[dict[str, Any]],
    now: datetime,
) -> dict[tuple[str, str], Mock]:
    """The collector's AWS clients, by service and region: the database in eu-west-1, and its
    read replica, the replica's ReplicaLag, its replicated backups and the files' replication
    latency in eu-central-1."""
    backups = "arn:aws:rds:eu-central-1:123456789012:auto-backup:ab-xyz"
    here, there, metrics = Mock(), Mock(), Mock()
    here.describe_db_instances.return_value = {
        "DBInstances": [
            {
                "DBInstanceArn": SOURCE,
                "BackupRetentionPeriod": 35,
                "LatestRestorableTime": now,
                "DBInstanceAutomatedBackupsReplications": [
                    {"DBInstanceAutomatedBackupsArn": backups}
                ],
            }
        ]
    }
    here.get_paginator.return_value.paginate.return_value = [{"Events": []}]
    there.exceptions.DBInstanceNotFoundFault = NotFoundError
    if replica is None:
        there.describe_db_instances.side_effect = NotFoundError("DBInstanceNotFound")
    else:
        there.describe_db_instances.return_value = {"DBInstances": [replica]}
    there.describe_db_instance_automated_backups.return_value = {
        "DBInstanceAutomatedBackups": [
            {"RestoreWindow": {"LatestTime": now - timedelta(minutes=13)}}
        ]
    }
    files = [{"Timestamp": now - timedelta(minutes=1), "Maximum": 40.0}]
    metrics.get_metric_statistics.side_effect = lambda **asked: {
        "Datapoints": lag if asked["MetricName"] == "ReplicaLag" else files
    }
    clients = {
        ("rds", "eu-west-1"): here,
        ("rds", "eu-central-1"): there,
        ("cloudwatch", "eu-central-1"): metrics,
    }
    monkeypatch.setattr(
        "boto3.client", lambda service, region_name, config: clients[(service, region_name)]
    )
    return clients


def _replicating(**changes: Any) -> dict[str, Any]:
    return {
        "DBInstanceIdentifier": "iki-production-dr",
        "DBInstanceStatus": "available",
        "ReadReplicaSourceDBInstanceIdentifier": SOURCE,
        "StatusInfos": [
            {"StatusType": "read replication", "Normal": True, "Status": "replicating"}
        ],
        **changes,
    }


def test_aws_reads_its_read_replicas_lag_and_its_replicated_backups_beside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a read replica in the DR region, the copy is the replica: still this database's,
    replicating, and as far behind as CloudWatch's newest ReplicaLag says, counted from the
    start of its minute. The replicated backups are read too, for the fallback."""
    now = timezone.now()
    minute = now - timedelta(minutes=2)
    lag = [
        {"Timestamp": minute - timedelta(minutes=1), "Maximum": 240.0},
        {"Timestamp": minute, "Maximum": 3.0},
    ]
    clients = _rds_in_both_regions(monkeypatch, _replicating(), lag, now)
    found = backup_health._aws(WITH_READ_REPLICA, now)
    assert found[2] == 40
    assert found[3] == ("measured", minute - timedelta(seconds=3))
    assert found[4] == ("measured", now - timedelta(minutes=13))
    there, metrics = clients[("rds", "eu-central-1")], clients[("cloudwatch", "eu-central-1")]
    there.describe_db_instances.assert_called_once_with(DBInstanceIdentifier="iki-production-dr")
    (asked,) = [
        call.kwargs
        for call in metrics.get_metric_statistics.call_args_list
        if call.kwargs["Namespace"] == "AWS/RDS"
    ]
    assert asked["MetricName"] == "ReplicaLag"
    assert asked["Dimensions"] == [{"Name": "DBInstanceIdentifier", "Value": "iki-production-dr"}]


@pytest.mark.parametrize(
    ("replica", "lag", "reading"),
    [
        # Gone: deleted, or never made.
        (None, [], ("missing", None)),
        # Promoted, by mistake or a recovery: it no longer copies anything.
        (_replicating(ReadReplicaSourceDBInstanceIdentifier=None), [], ("broken", None)),
        # Another database's replica, under this one's name.
        (
            _replicating(
                ReadReplicaSourceDBInstanceIdentifier=SOURCE.replace("production", "staging")
            ),
            [],
            ("broken", None),
        ),
        # RDS says replication has failed.
        (
            _replicating(
                StatusInfos=[
                    {
                        "StatusType": "read replication",
                        "Normal": False,
                        "Status": "error",
                        "Message": "Replication has stopped.",
                    }
                ]
            ),
            [],
            ("broken", None),
        ),
        (_replicating(DBInstanceStatus="storage-full"), [], ("broken", None)),
        # Replicating, but no lag published yet, or one RDS couldn't determine: unreadable.
        (_replicating(), [], UNREAD),
        (_replicating(), [{"Timestamp": timezone.now(), "Maximum": -1.0}], UNREAD),
    ],
)
def test_a_read_replica_missing_broken_or_unmeasured_says_so(
    monkeypatch: pytest.MonkeyPatch,
    replica: dict[str, Any] | None,
    lag: list[dict[str, Any]],
    reading: backup_health.ReplicaReading,
) -> None:
    now = timezone.now()
    _rds_in_both_regions(monkeypatch, replica, lag, now)
    assert backup_health._aws(WITH_READ_REPLICA, now)[3] == reading


def test_a_read_replica_that_cant_be_described_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    clients = _rds_in_both_regions(monkeypatch, _replicating(), [], now)
    clients[("rds", "eu-central-1")].describe_db_instances.side_effect = OSError("AccessDenied")
    found = backup_health._aws(WITH_READ_REPLICA, now)
    assert found[3] == UNREAD
    # The replicated backups beside it are read regardless.
    assert found[4][0] == "measured"


@pytest.mark.django_db
def test_with_a_read_replica_the_copy_is_measured_against_five_minutes(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read replica keeps the database's copy seconds behind, so its target is 5 minutes
    (ADR 0368); the replicated backups beside it keep AWS's 30 and only warn, since the
    replica still holds the recovery point. A replica missing or no longer replicating
    fails, one that can't be read is shown as such."""
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = WITH_READ_REPLICA
    # A verified drill, so only the copies' conditions show.
    AuditEvent.objects.create(action="recovery.drill_passed", data={"verified_at": now.isoformat()})

    def read(
        replica: backup_health.ReplicaReading, backups: backup_health.ReplicaReading
    ) -> backup_health.Health:
        reading = (("enabled", now - timedelta(minutes=2)), 0, 30, replica, backups)
        monkeypatch.setattr(backup_health, "_aws", Mock(return_value=reading))
        backup_health.collect()
        return backup_health.status()

    status = read(
        ("measured", now - timedelta(minutes=2)), ("measured", now - timedelta(minutes=13))
    )
    checks = {check.key: check for check in status.checks}
    assert [check.key for check in status.checks][:3] == [
        "database",
        "database_replica",
        "database_backup_copy",
    ]
    replica, backups = checks["database_replica"], checks["database_backup_copy"]
    assert (replica.state, replica.target, replica.note) == (
        "good",
        300,
        "Within its target of 5 minutes.",
    )
    assert (backups.label, backups.state, backups.target) == (
        "Database backups in the other region",
        "good",
        1800,
    )
    assert backups.measured is not None and 780 <= backups.measured < 800
    assert (status.database_replica, status.database_backup_copy) == ("measured", "measured")
    assert status.database_backup_copy_lag_seconds == backups.measured
    assert status.alerts == []

    status = read(("measured", now - timedelta(minutes=6)), ("measured", now))
    assert _checks(status)["database_replica"] == ("failing", "database_replica_lag")
    (alert,) = status.alerts
    assert alert.message == "The database's copy in its other region is over 5 minutes behind."
    assert alert.severity == "critical"

    status = read(("broken", None), ("measured", now))
    assert _checks(status)["database_replica"] == ("failing", "database_replica_broken")
    assert {(a.code, a.severity, a.message) for a in status.alerts} == {
        (
            "database_replica_broken",
            "critical",
            "The database's replica in its other region has stopped replicating.",
        )
    }
    assert status.database_replica == "broken"

    status = read(("missing", None), ("measured", now))
    assert _checks(status)["database_replica"] == ("failing", "database_replica_missing")
    assert status.alerts[0].message == "The database has no copy in its other region."

    status = read(UNREAD, ("measured", now))
    assert _checks(status)["database_replica"] == ("unknown", "database_replica_unknown")
    assert status.alerts[0].severity == "warning"

    status = read(("measured", now), ("missing", None))
    assert _checks(status)["database_backup_copy"] == ("warning", "database_backup_copy_missing")
    assert {(a.code, a.severity) for a in status.alerts} == {
        ("database_backup_copy_missing", "warning")
    }

    status = read(("measured", now), ("measured", now - timedelta(minutes=31)))
    copy = next(c for c in status.checks if c.key == "database_backup_copy")
    assert (copy.state, copy.alert) == ("warning", "database_backup_copy_lag")
    assert copy.note == "The database's backups in its other region are over 30 minutes behind."

    status = read(("measured", now), UNREAD)
    assert _checks(status)["database_backup_copy"] == ("unknown", "database_backup_copy_unknown")


@pytest.mark.django_db
def test_without_a_read_replica_the_backups_are_the_copy_and_nothing_more(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    settings.IKI_BACKUP_HEALTH = {**WITH_READ_REPLICA, "replicaInstance": ""}
    reading = (("enabled", now), 0, 30, ("measured", now - timedelta(minutes=13)), UNREAD)
    monkeypatch.setattr(backup_health, "_aws", Mock(return_value=reading))
    backup_health.collect()
    status = backup_health.status()
    assert "database_backup_copy" not in _checks(status)
    assert status.database_backup_copy == "unavailable"
    replica = next(c for c in status.checks if c.key == "database_replica")
    assert (replica.state, replica.target) == ("good", 1800)


def test_a_read_replicas_targets_are_its_own_unless_set() -> None:
    goals = backup_health.targets(WITH_READ_REPLICA)
    assert (goals.replica, goals.backup_copy) == (timedelta(minutes=5), timedelta(minutes=30))
    goals = backup_health.targets(
        {**WITH_READ_REPLICA, "targets": {"replicaMinutes": 2, "backupCopyMinutes": 45}}
    )
    assert (goals.replica, goals.backup_copy) == (timedelta(minutes=2), timedelta(minutes=45))
    # replicaInstance is AWS's: Google Cloud's replica is backupHealth.replica.
    assert not backup_health.read_replica({"provider": "gcp", "replicaInstance": "iki-dr"})
    assert backup_health.targets({"provider": "aws", "replicaInstance": ""}).replica == timedelta(
        minutes=30
    )

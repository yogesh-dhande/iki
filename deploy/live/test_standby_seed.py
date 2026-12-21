"""Rehearse the same cloud commands used to make a production quiet-window seed."""

import json
from datetime import UTC, datetime, timedelta
from subprocess import CompletedProcess

import pytest
from standby_seed import AwsSeed, GcpSeed, QuietPoint


class Cli:
    def __init__(self, expected: list[tuple[tuple[str, ...], object]]) -> None:
        self.expected = expected.copy()

    def run(self, *args: str, timeout: float) -> CompletedProcess[str]:
        assert timeout > 0
        prefix, answer = self.expected.pop(0)
        assert args[: len(prefix)] == prefix
        if isinstance(answer, Exception):
            raise answer
        return CompletedProcess(args, 0, json.dumps(answer), "")


def test_aws_seed_runs_both_accounts_and_can_resume_after_copy_is_denied() -> None:
    restore = ("aws", "rds", "restore-db-instance-to-point-in-time")
    instance_wait = ("aws", "rds", "wait", "db-instance-available")
    take = ("aws", "rds", "create-db-snapshot")
    wait = ("aws", "rds", "wait", "db-snapshot-available")
    share = ("aws", "rds", "modify-db-snapshot-attribute")
    copy = ("aws", "rds", "copy-db-snapshot")
    source = Cli(
        [
            (restore, {}),
            (instance_wait, {}),
            (take, {"DBSnapshot": {"DBSnapshotArn": "source-snapshot"}}),
            (wait, {}),
            (share, {}),
        ]
    )
    recovery = Cli(
        [
            (
                copy,
                RuntimeError(
                    "An error occurred (KMSKeyNotAccessibleFault) when calling the "
                    "CopyDBSnapshot operation: The target KMS key does not exist, "
                    "is not enabled or you do not have permissions to access it."
                ),
            ),
            (copy, {"DBSnapshot": {"DBSnapshotArn": "recovery-snapshot"}}),
            (wait, {}),
        ]
    )
    point = QuietPoint("ikic-standby-probe", "publisher", datetime(2030, 1, 1, tzinfo=UTC))
    seed = AwsSeed(
        source,
        recovery,
        "us-east-1",
        "us-west-2",
        "recovery-account",
        "recovery-key",
        "isolated-subnet",
        "isolated-group",
        "db.r7g.large",
    )
    seed.clone(point)
    snapshot = seed.snapshot(point)
    with pytest.raises(RuntimeError, match="KMSKeyNotAccessibleFault"):
        seed.encrypt_copy(point, snapshot)
    assert seed.encrypt_copy(point, snapshot) == "recovery-snapshot"
    assert not source.expected and not recovery.expected


def test_gcp_seed_uses_the_pitr_clone_and_owns_its_backup_selection() -> None:
    point = QuietPoint("ikic-standby-probe", "publisher", datetime(2030, 1, 1, tzinfo=UTC))
    runner = Cli(
        [
            (
                (
                    "gcloud",
                    "sql",
                    "instances",
                    "clone",
                    "publisher",
                    "ikic-standby-probe",
                    "--point-in-time=2030-01-01T00:00:00Z",
                    "--async",
                    "--project=source-project",
                    "--quiet",
                    "--format=json",
                ),
                {"name": "clone-operation", "status": "RUNNING"},
            ),
            (
                (
                    "gcloud",
                    "sql",
                    "operations",
                    "wait",
                    "clone-operation",
                    "--project=source-project",
                    "--timeout=1200",
                ),
                {},
            ),
            (
                (
                    "gcloud",
                    "sql",
                    "backups",
                    "create",
                    "--instance=ikic-standby-probe",
                    "--description=ikic-standby-probe",
                    "--async",
                ),
                {"name": "backup-operation", "status": "RUNNING"},
            ),
            (
                (
                    "gcloud",
                    "sql",
                    "operations",
                    "wait",
                    "backup-operation",
                    "--project=source-project",
                    "--timeout=1200",
                ),
                {},
            ),
            (
                ("gcloud", "sql", "backups", "list", "--instance=ikic-standby-probe"),
                [
                    {"id": "17", "status": "SUCCESSFUL", "description": "earlier"},
                    {"id": "20", "status": "SUCCESSFUL", "description": "ikic-standby-probe"},
                ],
            ),
        ]
    )
    seed = GcpSeed(runner, "source-project")
    seed.clone(point)
    assert seed.snapshot(point) == 20
    assert not runner.expected


def test_timed_out_cloud_sql_wait_does_not_submit_another_clone() -> None:
    point = QuietPoint("ikic-standby-probe", "publisher", datetime(2030, 1, 1, tzinfo=UTC))
    runner = Cli(
        [
            (
                ("gcloud", "sql", "instances", "clone"),
                {"name": "clone-operation", "status": "RUNNING"},
            ),
            (
                ("gcloud", "sql", "operations", "wait", "clone-operation"),
                RuntimeError("Operation is taking longer than expected."),
            ),
        ]
    )
    with pytest.raises(RuntimeError, match="Operation is taking longer than expected"):
        GcpSeed(runner, "source-project").clone(point)
    assert not runner.expected


@pytest.mark.parametrize("failed", [False, True])
def test_cloud_sql_source_backup_grant_has_a_deadline_and_is_removed(failed: bool) -> None:
    point = QuietPoint("ikic-standby-probe", "publisher", datetime(2030, 1, 1, tzinfo=UTC))
    expiry = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2)
    expiry_text = expiry.isoformat().replace("+00:00", "Z")
    backup = "projects/source-project/instances/ikic-standby-probe/backupRuns"
    principal = "restorer@recovery-project.iam.gserviceaccount.com"
    condition = (
        f'^~^expression=request.time < timestamp("{expiry_text}")'
        ' && resource.service == "sqladmin.googleapis.com"'
        ' && resource.type == "sqladmin.googleapis.com/BackupRun"'
        f' && (resource.name == "{backup}" || resource.name.startsWith("{backup}/"))'
        "~title=ikic-standby-probe-seed-reader"
    )
    args = (
        "source-project",
        "--member=serviceAccount:" + principal,
        "--role=roles/cloudsql.viewer",
        "--condition=" + condition,
        "--quiet",
    )
    source = Cli(
        [
            (("gcloud", "projects", "add-iam-policy-binding", *args), {}),
            (("gcloud", "projects", "remove-iam-policy-binding", *args), {}),
        ]
    )
    seed = GcpSeed(source, "source-project")
    events: list[tuple[str, dict[str, str]]] = []

    def audit(action: str, fields: dict[str, str]) -> None:
        events.append((action, fields))

    def restore() -> None:
        with seed.allow_restore(
            point,
            recovery_project="recovery-project",
            recovery_service_account=principal,
            expires_at=expiry,
            audit=audit,
        ):
            assert len(source.expected) == 1
            if failed:
                raise RuntimeError("The recovery restore failed.")

    if failed:
        with pytest.raises(RuntimeError, match=r"The recovery restore failed\."):
            restore()
    else:
        restore()
    assert not source.expected
    assert [action for action, _ in events] == [
        "seed_backup_read_granted",
        "seed_backup_read_removed",
    ]
    assert all(
        fields
        == {
            "source_backups": backup,
            "recovery_principal": principal,
            "expiry": expiry_text,
        }
        for _, fields in events
    )

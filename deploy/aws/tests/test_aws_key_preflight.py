"""Exercise the operator's saved-plan check without AWS or credentials."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

CHECKER = Path(__file__).resolve().parents[1] / "modules/key-reference/check_plan.py"
REGION = "eu-west-2"
KEY = f"arn:aws:kms:{REGION}:222222222222:key/22222222-2222-4222-8222-222222222222"
OLD = f"arn:aws:kms:{REGION}:333333333333:key/33333333-3333-4333-8333-333333333333"
BACKUP = f"arn:aws:rds:{REGION}:111111111111:auto-backup:ab-test"


@pytest.fixture
def preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fake the AWS and OpenTofu boundaries, including the saved-plan CLI."""
    fake = tmp_path / "tofu"
    fake.write_text('#!/bin/sh\n[ "$1 $2" = "show -json" ] && cat "$3"\n')
    fake.chmod(0o700)
    fake = tmp_path / "aws"
    fake.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

calls = Path(os.environ["PREFLIGHT_DIR"]) / "calls.jsonl"
with calls.open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
reply = json.loads(os.environ["PREFLIGHT_REPLIES"])[" ".join(sys.argv[1:3])]
if isinstance(reply, str):
    print("An error occurred (" + reply + ") when calling AWS", file=sys.stderr)
    sys.exit(1)
print(json.dumps(reply))
"""
    )
    fake.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.setenv("PREFLIGHT_DIR", str(tmp_path))
    return tmp_path


def change(
    resource: str, actions: list[str], before: Any, after: Any, **unknown: Any
) -> dict[str, Any]:
    return {
        "mode": "managed",
        "type": resource,
        "address": f"{resource}.this",
        "change": {
            "actions": actions,
            "before": before,
            "after": after,
            "after_unknown": unknown,
        },
    }


def plan(
    *changes: dict[str, Any],
    keys: dict[str, str] | None = None,
    previous: bool = False,
) -> dict[str, Any]:
    key_outputs = {"external_deployment_keys": {"value": keys or {}}}
    prior = {"outputs": key_outputs} if previous else {}
    return {
        "resource_changes": list(changes),
        "prior_state": {"values": prior},
        "planned_values": {"outputs": {} if previous else key_outputs},
    }


def run(
    where: Path, content: dict[str, Any], *args: str, replies: dict[str, Any] | None = None
) -> subprocess.CompletedProcess[str]:
    saved = where / "reviewed.tfplan"
    saved.write_text(json.dumps(content))
    return subprocess.run(  # noqa: S603 - invoke a local test fixture
        [sys.executable, str(CHECKER), str(saved), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
        env={**os.environ, "PREFLIGHT_REPLIES": json.dumps(replies or {})},
    )


def sse(key: str) -> dict[str, Any]:
    return {
        "rule": [
            {
                "apply_server_side_encryption_by_default": [
                    {"kms_master_key_id": key, "sse_algorithm": "aws:kms"}
                ]
            }
        ]
    }


@pytest.mark.parametrize(
    ("resource_change", "failure"),
    [
        (change("aws_db_instance", ["delete", "create"], {"id": "existing"}, {}), "existing data"),
        (change("aws_s3_bucket", ["delete", "create"], {"id": "existing"}, {}), "existing data"),
        (
            change("aws_db_instance", ["update"], {"kms_key_id": OLD}, {"kms_key_id": KEY}),
            "database's encryption keys",
        ),
        (
            change(
                "aws_s3_bucket_server_side_encryption_configuration", ["update"], sse(OLD), sse(KEY)
            ),
            "files bucket's key",
        ),
        (
            change(
                "aws_s3_bucket_server_side_encryption_configuration",
                ["update"],
                sse(KEY),
                sse(KEY),
                rule=[{"apply_server_side_encryption_by_default": [{"kms_master_key_id": True}]}],
            ),
            "files bucket's key",
        ),
    ],
)
def test_changes_cannot_replace_initialized_data(
    preflight: Path, resource_change: dict[str, Any], failure: str
) -> None:
    result = run(preflight, plan(resource_change, keys={"files": KEY}))
    assert result.returncode == 1
    assert failure in result.stderr
    assert not (preflight / "calls.jsonl").exists()


def test_legacy_updates_with_unchanged_keys_are_allowed(preflight: Path) -> None:
    result = run(
        preflight,
        plan(change("aws_db_instance", ["update"], {"kms_key_id": KEY}, {"kms_key_id": KEY})),
    )
    assert result.returncode == 0, result.stderr


def test_destroy_may_delete_data_and_module_created_keys(preflight: Path) -> None:
    result = run(
        preflight,
        plan(
            change("aws_db_instance", ["delete"], {"kms_key_id": KEY}, None),
            change("aws_kms_alias", ["delete"], {"target_key_arn": OLD}, None),
            change("aws_kms_key", ["delete"], {"arn": OLD}, None),
            keys={"database": KEY},
            previous=True,
        ),
        "--destroy",
    )
    assert result.returncode == 0, result.stderr
    assert not (preflight / "calls.jsonl").exists()


@pytest.mark.parametrize(
    ("resource", "attributes"),
    [
        ("aws_kms_key", {"arn": KEY}),
        ("aws_kms_alias", {"target_key_id": KEY.rsplit("/", 1)[1]}),
        ("aws_kms_key_policy", {"key_id": KEY}),
    ],
)
def test_destroy_cannot_touch_a_supplied_key_or_its_alias(
    preflight: Path, resource: str, attributes: dict[str, Any]
) -> None:
    result = run(
        preflight,
        plan(change(resource, ["delete"], attributes, None), keys={"files": KEY}, previous=True),
        "--destroy",
    )
    assert result.returncode == 1
    assert "would manage an externally administered key or alias" in result.stderr


def test_operator_needs_permission_to_describe_a_supplied_key(preflight: Path) -> None:
    result = run(
        preflight, plan(keys={"files": KEY}), replies={"kms describe-key": "AccessDeniedException"}
    )
    assert result.returncode == 1
    assert "operator needs access to describe" in result.stderr
    assert "AccessDeniedException" in result.stderr
    assert json.loads((preflight / "calls.jsonl").read_text()) == [
        "kms",
        "describe-key",
        "--key-id",
        KEY,
        "--region",
        REGION,
        "--output",
        "json",
    ]


def metadata(arn: str) -> dict[str, Any]:
    return {
        "KeyMetadata": {
            "Arn": arn,
            "KeyState": "Enabled",
            "KeyManager": "CUSTOMER",
            "KeySpec": "SYMMETRIC_DEFAULT",
            "KeyUsage": "ENCRYPT_DECRYPT",
        }
    }


@pytest.mark.parametrize("backup_key", [KEY, OLD])
def test_recovery_checks_the_selected_regional_backup_key(preflight: Path, backup_key: str) -> None:
    recovery = plan(keys={"database": KEY})
    recovery["variables"] = {
        "region": {"value": REGION},
        "recovery": {"value": {"database_backups_arn": BACKUP}},
    }
    result = run(
        preflight,
        recovery,
        replies={
            "kms describe-key": metadata(KEY),
            "rds describe-db-instance-automated-backups": {
                "DBInstanceAutomatedBackups": [
                    {"DBInstanceAutomatedBackupsArn": BACKUP, "KmsKeyId": backup_key}
                ]
            },
        },
    )
    assert (result.returncode == 0) == (backup_key == KEY), result.stderr
    calls = [json.loads(line) for line in (preflight / "calls.jsonl").read_text().splitlines()]
    assert calls[1] == [
        "rds",
        "describe-db-instance-automated-backups",
        "--db-instance-automated-backups-arn",
        BACKUP,
        "--region",
        REGION,
        "--output",
        "json",
    ]


@pytest.mark.parametrize("reply", [{}, "AccessDenied"])
def test_version_head_alone_does_not_prove_key_access(
    preflight: Path, reply: dict[str, Any] | str
) -> None:
    recovery = plan(keys={f"file_history:{OLD}": OLD})
    recovery["variables"] = {"region": {"value": REGION}}
    result = run(
        preflight,
        recovery,
        "--file-version",
        "adopted-files",
        "files/key",
        "the-old-version",
        replies={
            "kms describe-key": metadata(OLD),
            "s3api head-object": {
                "VersionId": "the-old-version",
                "SSEKMSKeyId": OLD,
                "ContentLength": 500,
            },
            "s3api get-object": reply,
        },
    )
    assert (result.returncode == 0) == (reply == {}), result.stderr
    calls = [json.loads(line) for line in (preflight / "calls.jsonl").read_text().splitlines()]
    assert calls[2][:7] == [
        "s3api",
        "get-object",
        "--bucket=adopted-files",
        "--key=files/key",
        "--version-id=the-old-version",
        "--range",
        "bytes=0-0",
    ]
    assert not Path(calls[2][7]).parent.exists()


def test_recovery_reads_versions_from_the_adopted_bucket(preflight: Path) -> None:
    recovery = plan(keys={"files": KEY})
    recovery["variables"] = {"region": {"value": REGION}, "recovery": {"value": {"name": "old"}}}
    recovery["planned_values"]["outputs"]["files_bucket"] = {"value": "adopted-files"}
    result = run(
        preflight,
        recovery,
        "--file-version",
        "another-bucket",
        "files/key",
        "the-old-version",
        replies={
            "kms describe-key": metadata(KEY),
            "s3api get-bucket-encryption": {
                "ServerSideEncryptionConfiguration": {
                    "Rules": [{"ApplyServerSideEncryptionByDefault": {"KMSMasterKeyID": KEY}}]
                }
            },
        },
    )
    assert result.returncode == 1
    assert "bucket selected for recovery" in result.stderr


REPLICA = "module.database_replica[0].aws_db_instance.this"
SOURCE = f"arn:aws:rds:{REGION}:111111111111:db:iki-production"


def test_turning_the_read_replica_off_deletes_only_a_copy(preflight: Path) -> None:
    replica = change("aws_db_instance", ["delete"], {"replicate_source_db": SOURCE}, None)
    replica["address"] = REPLICA
    result = run(preflight, plan(replica))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("actions", "before"),
    [
        # Promoted, it names no source: it may be the only copy left.
        (["delete"], {"replicate_source_db": ""}),
        # Replacing a replica is a delete too, but not the one turning it off.
        (["delete", "create"], {"replicate_source_db": SOURCE}),
    ],
)
def test_a_promoted_or_replaced_replica_is_existing_data(
    preflight: Path, actions: list[str], before: dict[str, Any]
) -> None:
    replica = change("aws_db_instance", actions, before, None if actions == ["delete"] else {})
    replica["address"] = REPLICA
    result = run(preflight, plan(replica))
    assert result.returncode == 1
    assert "existing data" in result.stderr


def protection_off(address: str, **also: Any) -> dict[str, Any]:
    database = change(
        "aws_db_instance",
        ["update"],
        {"deletion_protection": True, "identifier": "iki-production", "multi_az": False},
        {"deletion_protection": False, "identifier": "iki-production", "multi_az": False, **also},
    )
    database["address"] = address
    return database


def test_decommissioning_turns_off_the_database_and_replicas_protection(preflight: Path) -> None:
    result = run(
        preflight,
        plan(protection_off("module.database.aws_db_instance.this"), protection_off(REPLICA)),
        "--decommission",
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "resource_change",
    [
        protection_off(REPLICA, multi_az=True),
        protection_off("module.other.aws_db_instance.this"),
    ],
)
def test_decommissioning_changes_nothing_else(
    preflight: Path, resource_change: dict[str, Any]
) -> None:
    result = run(preflight, plan(resource_change), "--decommission")
    assert result.returncode == 1
    assert "only turn off database deletion protection" in result.stderr


GROUP = "module.database.aws_db_parameter_group.this"
REPLICA_GROUP = "module.database_replica[0].aws_db_parameter_group.this"


def using(database: dict[str, Any], group: str) -> dict[str, Any]:
    """The database as state has it, with the parameter group it uses."""
    for side in ("before", "after"):
        database["change"][side]["parameter_group_name"] = group
    return database


def parameters(
    address: str, name: str, actions: list[str] | None = None, renamed: str = ""
) -> dict[str, Any]:
    """A parameter group's change as RDS's read-back drives it: TLS's apply method."""
    group = change(
        "aws_db_parameter_group",
        actions or ["update"],
        {"name": name, "parameter": [{"name": "rds.force_ssl", "apply_method": "pending-reboot"}]},
        {"name": renamed or name, "parameter": [{"name": "rds.force_ssl", "apply_method": "x"}]},
    )
    group["address"] = address
    return group


def decommissioning(*also: dict[str, Any]) -> dict[str, Any]:
    return plan(
        using(protection_off("module.database.aws_db_instance.this"), "iki-production-postgres18"),
        using(protection_off(REPLICA), "iki-production-dr-postgres18"),
        *also,
    )


def test_decommissioning_may_update_the_databases_own_parameter_groups_in_place(
    preflight: Path,
) -> None:
    content = decommissioning(
        parameters(GROUP, "iki-production-postgres18"),
        parameters(REPLICA_GROUP, "iki-production-dr-postgres18"),
    )
    result = run(preflight, content, "--decommission")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "group",
    [
        # Replaced, made, deleted or renamed, not updated where it is.
        parameters(GROUP, "iki-production-postgres18", ["delete", "create"]),
        parameters(GROUP, "iki-production-postgres18", ["create", "delete"]),
        parameters(GROUP, "iki-production-postgres18", ["delete"]),
        parameters(GROUP, "iki-production-postgres18", renamed="iki-production-pg"),
        # A parameter group neither database uses, at its address or another.
        parameters(GROUP, "someone-elses-postgres18"),
        parameters("module.other.aws_db_parameter_group.this", "someone-elses-postgres18"),
        # Any other resource the plan brought along.
        change("aws_db_subnet_group", ["update"], {"name": "x"}, {"name": "x"}),
    ],
)
def test_decommissioning_refuses_any_other_change_beside_the_databases(
    preflight: Path, group: dict[str, Any]
) -> None:
    result = run(preflight, decommissioning(group), "--decommission")
    assert result.returncode == 1
    assert "only turn off database deletion protection" in result.stderr


def test_without_a_database_using_it_a_parameter_group_is_not_excused(preflight: Path) -> None:
    result = run(preflight, plan(parameters(GROUP, "iki-production-postgres18")), "--decommission")
    assert result.returncode == 1


def test_a_teardowns_destroy_plan_refuses_a_parameter_group_update(preflight: Path) -> None:
    # The exemption is decommissioning's alone: a destroy plan only deletes.
    content = plan(parameters(GROUP, "iki-production-postgres18"))
    result = run(preflight, content, "--destroy")
    assert result.returncode == 1
    assert "unchanged or deleted" in result.stderr


def promoted(**instance: Any) -> dict[str, Any]:
    return {
        "DBInstances": [
            {
                "DBInstanceIdentifier": "old-dr",
                "KmsKeyId": KEY,
                "LatestRestorableTime": "2026-12-05T17:40:00+00:00",
                **instance,
            }
        ]
    }


@pytest.mark.parametrize(
    ("reply", "failure"),
    [
        (promoted(), None),
        (promoted(ReadReplicaSourceDBInstanceIdentifier=SOURCE), "Promote old-dr"),
        (promoted(KmsKeyId=OLD), "does not use the supplied database key"),
        (promoted(LatestRestorableTime=None), "no restorable time yet"),
        ("DBInstanceNotFound", "DBInstanceNotFound"),
    ],
)
def test_recovery_from_the_read_replica_checks_it_was_promoted_with_the_key(
    preflight: Path, reply: dict[str, Any] | str, failure: str | None
) -> None:
    recovery = plan(keys={"database": KEY})
    recovery["variables"] = {
        "region": {"value": REGION},
        "recovery": {"value": {"name": "old", "promoted_replica": True}},
    }
    result = run(
        preflight,
        recovery,
        replies={"kms describe-key": metadata(KEY), "rds describe-db-instances": reply},
    )
    if failure is None:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 1
        assert failure in result.stderr
    calls = [json.loads(line) for line in (preflight / "calls.jsonl").read_text().splitlines()]
    assert calls[1][:4] == ["rds", "describe-db-instances", "--db-instance-identifier", "old-dr"]

"""Check a saved AWS deployment plan before applying it with the same identity."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

KEY_ARN = re.compile(r"arn:[^:]+:kms:([^:]+):[0-9]{12}:key/(?:[a-f0-9-]{36}|mrk-[a-f0-9]{32})")
KEY_RESOURCES = {
    "aws_kms_key",
    "aws_kms_replica_key",
    "aws_kms_external_key",
    "aws_kms_replica_external_key",
    "aws_kms_key_policy",
    "aws_kms_alias",
}
PROTECTED_DATA = {
    "aws_backup_vault",
    "aws_db_instance",
    "aws_s3_bucket",
    "aws_s3_bucket_server_side_encryption_configuration",
}
DATABASE_KEYS = ("kms_key_id", "master_user_secret_kms_key_id", "performance_insights_kms_key_id")
#: The databases whose deletion protection a teardown turns off: the database, and its read
#: replica in the DR region (database_replica).
DATABASES = (
    "module.database.aws_db_instance.this",
    "module.database_replica[0].aws_db_instance.this",
)
SSE_KEYS = ("sse_algorithm", "kms_master_key_id")


class ReadinessError(ValueError):
    """This plan cannot safely be applied."""


def _json_command(program: str, *args: str) -> dict[str, Any]:
    result = subprocess.run(  # noqa: S603 - fixed programs and separate arguments
        [program, *args], capture_output=True, text=True, timeout=60, check=False
    )
    if result.returncode:
        error = re.search(r"An error occurred \(([A-Za-z0-9_]+)\)", result.stderr)
        suffix = f" ({error[1]})" if error else ""
        raise ReadinessError(f"{program} {' '.join(args[:2])} failed{suffix}.")
    body: dict[str, Any] = json.loads(result.stdout)
    return body


def _aws(region: str, service: str, operation: str, *args: str) -> dict[str, Any]:
    return _json_command("aws", service, operation, *args, "--region", region, "--output", "json")


def _outputs(values: dict[str, Any], name: str) -> Any:  # noqa: ANN401 - OpenTofu plan data
    return values.get("outputs", {}).get(name, {}).get("value")


def _external_keys(plan: dict[str, Any]) -> tuple[dict[str, str], set[str]]:
    planned = plan.get("planned_values") or {}
    previous = (plan.get("prior_state") or {}).get("values", {})
    previous_keys = _outputs(previous, "external_deployment_keys") or {}
    new: dict[str, str] = _outputs(planned, "external_deployment_keys") or {}
    return new, set(previous_keys.values()) | set(new.values())


def _key_id(value: str) -> str:
    return value.split(":key/", 1)[-1]


def _affects_key(attributes: dict[str, Any], protected: set[str]) -> bool:
    return any(
        isinstance((value := attributes.get(field)), str) and _key_id(value) in protected
        for field in ("arn", "id", "key_id", "target_key_arn", "target_key_id")
    )


def _sse_keys(attributes: dict[str, Any]) -> tuple[tuple[str | None, ...], ...]:
    return tuple(
        tuple(encryption.get(field) for field in SSE_KEYS)
        for rule in attributes.get("rule", [])
        for encryption in rule.get("apply_server_side_encryption_by_default", [])
    )


def _sse_key_unknown(attributes: dict[str, Any]) -> bool:
    rules = attributes.get("rule", [])
    if rules is True:
        return True
    for rule in rules:
        encryption = rule.get("apply_server_side_encryption_by_default", [])
        if encryption is True or any(item.get(field) for item in encryption for field in SSE_KEYS):
            return True
    return False


def changes_allowed(plan: dict[str, Any], *, destroy: bool) -> None:
    """Refuse replacements and changes to active encryption before an apply."""
    _, external = _external_keys(plan)
    protected = {_key_id(arn) for arn in external}
    for resource in plan.get("resource_changes", []):
        if resource.get("mode") != "managed":
            continue
        change = resource["change"]
        address, resource_type = resource["address"], resource["type"]
        actions = change["actions"]
        if actions == ["no-op"]:
            continue
        before, after = change["before"] or {}, change["after"] or {}
        unknown = change.get("after_unknown") or {}
        if resource_type in KEY_RESOURCES and (
            _affects_key(before, protected) or _affects_key(after, protected)
        ):
            raise ReadinessError(f"{address} would manage an externally administered key or alias.")
        if destroy:
            if actions != ["delete"]:
                raise ReadinessError(f"{address} must be unchanged or deleted in a teardown plan.")
            continue
        if resource_type in KEY_RESOURCES and "delete" in actions and external:
            raise ReadinessError(
                f"{address} would remove a key or alias. Arrange the key handoff first."
            )
        if not before or resource_type not in PROTECTED_DATA:
            continue
        if "delete" in actions:
            # A read replica still replicating holds only a copy of the database, and goes
            # when database_replica is turned off. Once promoted, it may be the only copy.
            if (
                resource_type == "aws_db_instance"
                and actions == ["delete"]
                and before.get("replicate_source_db")
            ):
                continue
            raise ReadinessError(
                f"{address} would remove or replace existing data. Use a verified cutover."
            )
        if resource_type == "aws_db_instance" and any(
            before.get(field) != after.get(field) or unknown.get(field) for field in DATABASE_KEYS
        ):
            raise ReadinessError(f"{address} would change an existing database's encryption keys.")
        if resource_type == "aws_s3_bucket_server_side_encryption_configuration" and (
            _sse_keys(before) != _sse_keys(after) or _sse_key_unknown(unknown)
        ):
            raise ReadinessError(f"{address} would change the existing files bucket's key.")


def _describe_key(arn: str) -> None:
    found = KEY_ARN.fullmatch(arn)
    if found is None:
        raise ReadinessError(f"{arn} must be an AWS KMS key ARN.")
    try:
        key = _aws(found[1], "kms", "describe-key", "--key-id", arn)["KeyMetadata"]
    except ReadinessError as error:
        raise ReadinessError(f"The operator needs access to describe {arn}. {error}") from error
    if (
        key["Arn"] != arn
        or key["KeyState"] != "Enabled"
        or key["KeyManager"] != "CUSTOMER"
        or key["KeySpec"] != "SYMMETRIC_DEFAULT"
        or key["KeyUsage"] != "ENCRYPT_DECRYPT"
    ):
        raise ReadinessError(
            f"{arn} must identify an enabled customer-managed symmetric encryption key."
        )


def _verify_recovery(plan: dict[str, Any], keys: dict[str, str], region: str) -> None:
    recovery = plan.get("variables", {}).get("recovery", {}).get("value")
    if not recovery:
        return
    if (expected := keys.get("database")) and recovery.get("promoted_replica"):
        # The lost deployment's read replica here, promoted: no longer a replica, and
        # encrypted with the key the restored database is given.
        identifier = f"{recovery['name']}-dr"
        [instance] = _aws(
            region, "rds", "describe-db-instances", "--db-instance-identifier", identifier
        )["DBInstances"]
        if instance.get("ReadReplicaSourceDBInstanceIdentifier"):
            raise ReadinessError(f"Promote {identifier} before restoring from it.")
        if instance.get("KmsKeyId") != expected:
            raise ReadinessError(f"{identifier} does not use the supplied database key.")
        if not instance.get("LatestRestorableTime"):
            raise ReadinessError(f"{identifier} has no restorable time yet: wait for its backup.")
    elif expected:
        arn = recovery["database_backups_arn"]
        if arn.split(":")[3] != region:
            raise ReadinessError("Restore from backups in the Region receiving the database.")
        result = _aws(
            region,
            "rds",
            "describe-db-instance-automated-backups",
            "--db-instance-automated-backups-arn",
            arn,
        )
        matches = [
            item
            for item in result.get("DBInstanceAutomatedBackups", [])
            if item["DBInstanceAutomatedBackupsArn"] == arn
        ]
        if len(matches) != 1 or matches[0].get("KmsKeyId") != expected:
            raise ReadinessError(
                "The selected automated backups do not use the supplied database key."
            )
    if expected := keys.get("files"):
        bucket = _outputs(plan["planned_values"], "files_bucket")
        result = _aws(region, "s3api", "get-bucket-encryption", "--bucket", bucket)
        defaults = result["ServerSideEncryptionConfiguration"]["Rules"]
        if (
            len(defaults) != 1
            or defaults[0]["ApplyServerSideEncryptionByDefault"].get("KMSMasterKeyID") != expected
        ):
            raise ReadinessError("The adopted files bucket does not use the supplied default key.")


def _verify_version(region: str, keys: dict[str, str], bucket: str, key: str, version: str) -> None:
    if not version or version == "null":
        raise ReadinessError("Supply an exact S3 version ID for the recovery read check.")
    arguments = (f"--bucket={bucket}", f"--key={key}", f"--version-id={version}")
    observed = _aws(region, "s3api", "head-object", *arguments)
    if observed.get("VersionId") != version:
        raise ReadinessError(f"S3 did not return the exact version of {key}.")
    readable_keys = {
        arn
        for purpose, arn in keys.items()
        if purpose == "files" or purpose.startswith("file_history:")
    }
    if readable_keys and observed.get("SSEKMSKeyId") not in readable_keys:
        raise ReadinessError(
            f"The key for {key} version {version} is missing from the recovery key references."
        )
    byte_range = ("--range", "bytes=0-0") if observed["ContentLength"] else ()
    with TemporaryDirectory(prefix="iki-key-read-") as tmp:
        # A version HEAD can succeed when the operator does not have kms:Decrypt.
        # Read only what is necessary to prove S3 can decrypt this version.
        _aws(region, "s3api", "get-object", *arguments, *byte_range, str(Path(tmp) / "read"))


def _databases_parameter_groups(plan: dict[str, Any]) -> set[str]:
    """The addresses of the parameter groups the decommissioned databases use, by the name
    each database has in state: a teardown's plan targets a database, which brings its
    parameter group along, and RDS can read a group back differently from how it was set.
    The databases go straight after, and a parameter group holds no data."""
    changes = plan.get("resource_changes", [])
    names = {
        (resource["change"].get("before") or {}).get("parameter_group_name")
        for resource in changes
        if resource["address"] in DATABASES
    } - {None, ""}
    return {
        resource["address"]
        for resource in changes
        if resource.get("mode") == "managed"
        and resource["type"] == "aws_db_parameter_group"
        and (resource["change"].get("before") or {}).get("name") in names
    }


def _updates_in_place(change: dict[str, Any]) -> bool:
    """Changed where it is: never made, replaced, deleted or renamed."""
    before, after = change.get("before") or {}, change.get("after") or {}
    return change["actions"] == ["update"] and before.get("name") == after.get("name")


def check(
    plan: dict[str, Any], *, destroy: bool, versions: list[list[str]], decommission: bool = False
) -> None:
    changes_allowed(plan, destroy=destroy)
    if decommission:
        groups = _databases_parameter_groups(plan)
        for resource in plan.get("resource_changes", []):
            change = resource["change"]
            if resource.get("mode") != "managed" or change["actions"] == ["no-op"]:
                continue
            if resource["address"] in groups and _updates_in_place(change):
                continue
            if (
                resource["address"] not in DATABASES
                or change["actions"] != ["update"]
                or change["after"].get("deletion_protection") is not False
                or any(
                    value != change["before"].get(field)
                    for field, value in change["after"].items()
                    if field != "deletion_protection"
                )
            ):
                raise ReadinessError(
                    "Decommissioning may only turn off database deletion protection "
                    "(and update the databases' own parameter groups in place)."
                )
    if destroy or decommission:
        return
    keys, _ = _external_keys(plan)
    for arn in sorted(set(keys.values())):
        _describe_key(arn)
    region = plan.get("variables", {}).get("region", {}).get("value")
    if region:
        _verify_recovery(plan, keys, region)
    if versions and not region:
        raise ReadinessError("The plan must specify the Region for version reads.")
    if plan.get("variables", {}).get("recovery", {}).get("value"):
        adopted_bucket = _outputs(plan["planned_values"], "files_bucket")
        if any(bucket != adopted_bucket for bucket, _, _ in versions):
            raise ReadinessError("Read the exact versions from the bucket selected for recovery.")
    for bucket, key, version in versions:
        _verify_version(region, keys, bucket, key, version)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="Binary output from tofu plan -out")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--destroy", action="store_true", help="Check an explicit destroy plan")
    mode.add_argument(
        "--decommission", action="store_true", help="Check only a change to deletion protection"
    )
    parser.add_argument(
        "--file-version",
        action="append",
        nargs=3,
        default=[],
        metavar=("BUCKET", "KEY", "VERSION"),
        help="Verify that the recovery operator can decrypt the exact object version with S3.",
    )
    args = parser.parse_args()
    if (args.destroy or args.decommission) and args.file_version:
        parser.error("Object-version probes belong to recovery plans.")
    try:
        plan = _json_command("tofu", "show", "-json", str(args.plan))
        check(
            plan, destroy=args.destroy, versions=args.file_version, decommission=args.decommission
        )
    except (
        ReadinessError,
        OSError,
        subprocess.TimeoutExpired,
        KeyError,
        json.JSONDecodeError,
    ) as error:
        parser.exit(1, f"Key readiness: {error}\n")
    print("Key readiness passed for the saved plan.")  # noqa: T201 - operator CLI


if __name__ == "__main__":
    main()

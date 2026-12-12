"""Run the provider-specific physical part of the quiet-window recovery seed."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from subprocess import CompletedProcess


class Tools(Protocol):
    def run(self, *args: str, timeout: float) -> CompletedProcess[str]: ...


@dataclass(frozen=True)
class QuietPoint:
    name: str
    source: str
    at: datetime

    def __post_init__(self) -> None:
        if not self.name.startswith("ikic-") or self.source == self.name:
            raise ValueError("Use a unique ikic- name for the disposable PITR copy.")
        if self.at.utcoffset() is None or self.at.microsecond:
            raise ValueError("Use the exact whole-second quiet-window timestamp.")

    @property
    def timestamp(self) -> str:
        return self.at.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class AwsSeed:
    source: Tools
    recovery: Tools
    source_region: str
    recovery_region: str
    recovery_account: str
    key_arn: str
    isolated_subnet_group: str
    isolated_security_group: str
    instance_class: str

    def clone(self, point: QuietPoint) -> None:
        self.source.run(
            "aws",
            "rds",
            "restore-db-instance-to-point-in-time",
            "--source-db-instance-identifier",
            point.source,
            "--target-db-instance-identifier",
            point.name,
            "--restore-time",
            point.timestamp,
            "--no-publicly-accessible",
            "--no-multi-az",
            "--db-subnet-group-name",
            self.isolated_subnet_group,
            "--vpc-security-group-ids",
            self.isolated_security_group,
            "--db-instance-class",
            self.instance_class,
            "--tags",
            "Key=iki-test,Value=true",
            "--region",
            self.source_region,
            timeout=45,
        )
        self.source.run(
            "aws",
            "rds",
            "wait",
            "db-instance-available",
            "--db-instance-identifier",
            point.name,
            "--region",
            self.source_region,
            timeout=1200,
        )

    def snapshot(self, point: QuietPoint) -> str:
        created = self.source.run(
            "aws",
            "rds",
            "create-db-snapshot",
            "--db-instance-identifier",
            point.name,
            "--db-snapshot-identifier",
            point.name,
            "--tags",
            "Key=iki-test,Value=true",
            "--region",
            self.source_region,
            "--output",
            "json",
            timeout=45,
        )
        arn = str(json.loads(created.stdout)["DBSnapshot"]["DBSnapshotArn"])
        self.source.run(
            "aws",
            "rds",
            "wait",
            "db-snapshot-available",
            "--db-snapshot-identifier",
            point.name,
            "--region",
            self.source_region,
            timeout=1200,
        )
        self.source.run(
            "aws",
            "rds",
            "modify-db-snapshot-attribute",
            "--db-snapshot-identifier",
            point.name,
            "--attribute-name",
            "restore",
            "--values-to-add",
            self.recovery_account,
            "--region",
            self.source_region,
            timeout=45,
        )
        return arn

    def encrypt_copy(self, point: QuietPoint, snapshot: str) -> str:
        created = self.recovery.run(
            "aws",
            "rds",
            "copy-db-snapshot",
            "--source-db-snapshot-identifier",
            snapshot,
            "--target-db-snapshot-identifier",
            point.name,
            "--kms-key-id",
            self.key_arn,
            "--source-region",
            self.source_region,
            "--region",
            self.recovery_region,
            "--tags",
            "Key=iki-test,Value=true",
            "--output",
            "json",
            timeout=120,
        )
        arn = str(json.loads(created.stdout)["DBSnapshot"]["DBSnapshotArn"])
        self.recovery.run(
            "aws",
            "rds",
            "wait",
            "db-snapshot-available",
            "--db-snapshot-identifier",
            point.name,
            "--region",
            self.recovery_region,
            timeout=1800,
        )
        return arn


@dataclass(frozen=True)
class GcpSeed:
    source: Tools
    source_project: str

    def _run_operation(self, *command: str) -> None:
        # The default CLI waiter can expire while Cloud SQL is still working.
        created = self.source.run(
            "gcloud",
            "sql",
            *command,
            "--async",
            f"--project={self.source_project}",
            "--quiet",
            "--format=json",
            timeout=60,
        )
        operation = json.loads(created.stdout)["name"]
        self.source.run(
            "gcloud",
            "sql",
            "operations",
            "wait",
            operation,
            f"--project={self.source_project}",
            "--timeout=1200",
            "--quiet",
            timeout=1230,
        )

    def clone(self, point: QuietPoint) -> None:
        self._run_operation(
            "instances",
            "clone",
            point.source,
            point.name,
            f"--point-in-time={point.timestamp}",
        )

    def snapshot(self, point: QuietPoint) -> int:
        self._run_operation(
            "backups",
            "create",
            f"--instance={point.name}",
            f"--description={point.name}",
        )
        listing = self.source.run(
            "gcloud",
            "sql",
            "backups",
            "list",
            f"--instance={point.name}",
            f"--project={self.source_project}",
            "--format=json",
            timeout=60,
        )
        matches = [
            int(backup["id"])
            for backup in json.loads(listing.stdout)
            if backup.get("description") == point.name and backup.get("status") == "SUCCESSFUL"
        ]
        if len(matches) != 1:
            raise ValueError("Wait for the unique on-demand backup of the quiet-window clone.")
        return matches[0]

    @contextmanager
    def allow_restore(
        self,
        point: QuietPoint,
        *,
        recovery_project: str,
        recovery_service_account: str,
        expires_at: datetime,
        audit: Callable[[str, dict[str, str]], None],
    ) -> Iterator[None]:
        """Give the recovery restorer temporary read access to the source clone's backups."""
        if not re.fullmatch(r"[a-z][a-z0-9-]+", self.source_project):
            raise ValueError("Supply a valid Cloud SQL source project ID.")
        if not re.fullmatch(r"[a-z](?:[a-z0-9-]{0,96}[a-z0-9])?", point.name):
            raise ValueError("Supply the name of the isolated Cloud SQL seed clone.")
        if recovery_project == self.source_project or not re.fullmatch(
            rf"[a-z][a-z0-9-]+@{re.escape(recovery_project)}\.iam\.gserviceaccount\.com",
            recovery_service_account,
        ):
            raise ValueError("Use a service account owned by the distinct recovery project.")
        if expires_at.utcoffset() is None or expires_at <= datetime.now(UTC):
            raise ValueError("Supply a future expiry for the source backup grant.")

        expiry = expires_at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        backups = f"projects/{self.source_project}/instances/{point.name}/backupRuns"
        expression = (
            f'request.time < timestamp("{expiry}") && resource.service == "sqladmin.googleapis.com"'
            ' && resource.type == "sqladmin.googleapis.com/BackupRun"'
            f' && (resource.name == "{backups}" || resource.name.startsWith("{backups}/"))'
        )
        condition = f"^~^expression={expression}~title={point.name[:82]}-seed-reader"
        args = (
            self.source_project,
            f"--member=serviceAccount:{recovery_service_account}",
            "--role=roles/cloudsql.viewer",
            f"--condition={condition}",
            "--quiet",
        )
        fields = {
            "source_backups": backups,
            "recovery_principal": recovery_service_account,
            "expiry": expiry,
        }
        self.source.run("gcloud", "projects", "add-iam-policy-binding", *args, timeout=90)
        try:
            audit("seed_backup_read_granted", fields)
            yield
        finally:
            self.source.run("gcloud", "projects", "remove-iam-policy-binding", *args, timeout=90)
            audit("seed_backup_read_removed", fields)

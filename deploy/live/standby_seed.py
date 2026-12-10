"""Run the provider-specific physical part of the quiet-window recovery seed."""

from __future__ import annotations

import json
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

    def clone(self, point: QuietPoint) -> None:
        self.source.run(
            "gcloud",
            "sql",
            "instances",
            "clone",
            point.source,
            point.name,
            f"--point-in-time={point.timestamp}",
            f"--project={self.source_project}",
            "--quiet",
            "--format=json",
            timeout=1200,
        )

    def snapshot(self, point: QuietPoint) -> int:
        command = [
            "gcloud",
            "sql",
            "backups",
            "create",
            f"--instance={point.name}",
            f"--description={point.name}",
            f"--project={self.source_project}",
            "--quiet",
        ]
        self.source.run(*command, timeout=1200)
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

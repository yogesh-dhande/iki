"""The deleted-source probe's pieces (row 62ah; ADR 0375), checked offline.

After a live recovery run has torn down, its source instance is gone and so is every
grant the source root made the recovery administrators. As those administrators alone,
the probe asks Cloud SQL for a point-in-time restore from the vault's data source for the
deleted instance, reads back from both projects' audit logs which permissions were
checked, and deletes what it made. Whether it's allowed is the finding either way: it
says whether a recovery with the source's IAM lost keeps point-in-time recovery, or
falls back to the newest locked backup."""

import datetime
from collections.abc import Iterable, Mapping
from typing import Any

#: The probe's instance: the run's name and a suffix no other of the run's instances has.
SUFFIX = "-p"
#: Past the newest locked backup, so the restore needs the vault's transaction logs too.
PAST_BACKUP = datetime.timedelta(minutes=1)
#: The source's machine in the live runs (test_gcp_live), Enterprise Plus.
EDITION = "ENTERPRISE_PLUS"
TIER = "db-perf-optimized-N-2"


def _when(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def newest_backup(
    sources: Iterable[tuple[Mapping[str, Any], Iterable[Mapping[str, Any]]]],
) -> tuple[str, datetime.datetime]:
    """The data source holding the newest active backup, and that backup's consistency time:
    after a rollback the vault holds a data source for each instance the source served from,
    and the last one served until the teardown."""
    found = [
        (_when(backup["consistencyTime"]), source["name"])
        for source, backups in sources
        for backup in backups
        if backup.get("state") == "ACTIVE" and backup.get("consistencyTime")
    ]
    assert found, "the vault holds no active backup of the source"
    at, name = max(found)
    return name, at


def point(consistency: datetime.datetime) -> str:
    """The point to restore to, in the RFC 3339 UTC gcloud takes."""
    return (consistency + PAST_BACKUP).astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def restore_args(data_source: str, instance: str, at: str, region: str) -> list[str]:
    """gcloud's point-in-time restore from the vault into the recovery project: the source's
    machine, a zonal instance with no deletion protection, and an address no network may
    reach (no authorized networks, encrypted connections only), since it's only made and
    deleted."""
    return [
        "sql", "instances", "point-in-time-restore", data_source, instance, at,
        "--region", region, "--edition", EDITION, "--tier", TIER,
        "--availability-type", "ZONAL", "--ssl-mode", "ENCRYPTED_ONLY",
        "--no-deletion-protection", "--quiet",
    ]  # fmt: skip


def checks(entries: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each permission an audit log entry records checking: who, on what, and whether it was
    granted."""
    return [
        {
            "at": entry.get("timestamp"),
            "method": payload.get("methodName"),
            "principal": (payload.get("authenticationInfo") or {}).get("principalEmail"),
            "permission": info.get("permission"),
            "resource": info.get("resource"),
            "granted": bool(info.get("granted")),
            "status": (payload.get("status") or {}).get("code", 0),
        }
        for entry in entries
        for payload in [entry.get("protoPayload") or {}]
        for info in payload.get("authorizationInfo") or []
    ]


def audit_filter(start: datetime.datetime, run: str) -> str:
    """Cloud SQL's admin activity on the run's instances since the probe started: the
    source's deleted one, in the source project, and the probe's, in the recovery
    project."""
    since = start.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f'timestamp >= "{since}" AND protoPayload.serviceName = "cloudsql.googleapis.com" '
        f'AND protoPayload.resourceName : "/instances/{run}"'
    )

"""The day-2 check of a live recovery run's locks (row 62ah): once the copies' vault lock
is in effect, a day after the run, nobody can delete or shorten what it keeps.

Backup and DR takes a vault's lock time 1 to 30 days ahead, so the run itself can only
prove what holds before it (test_gcp_recovery_live.check_copies_before_their_lock). Its
teardown leaves the vault, its backups and the locked bucket, and notes this check in the
follow-ups ledger, due when the lock is. test_gcp_recovery_locks_live.py runs it: every
attempt here, made as the source's identity and as the recovery administrators, must be
refused, and everything read before must read the same after. Nothing here bills.

Each attempt asks for the change outright, with Backup and DR's force flags where it has
them, so that the lock, not a missing flag, is what refuses it."""

import datetime
import json
import os
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import gcp_recovery_inventory as rinv
from gcp_recovery import RecoverySettings, duration_seconds

BACKUPDR = "https://backupdr.googleapis.com/v1/"
STORAGE = "https://storage.googleapis.com/storage/v1/"
#: After the lock time: Backup and DR's own clock, and a minute or two of propagation.
MARGIN = datetime.timedelta(minutes=15)


@dataclass(frozen=True)
class Attempt:
    """One change that must be refused."""

    what: str
    method: str
    url: str
    params: Mapping[str, str] = field(default_factory=dict)
    body: Any = None


@dataclass(frozen=True)
class Held:
    """What the locks keep, as the recovery administrators read it."""

    vault: str
    minimum_seconds: int
    effective: datetime.datetime
    backups: Mapping[str, str]  # name: enforced retention end time
    bucket: str
    retention_seconds: int
    retention_locked: bool
    objects: Mapping[str, str]  # name: generation, a sample


def lock_time(rs: RecoverySettings) -> datetime.datetime | None:
    """The vault's lock time, from the copies root's variables the run applied."""
    tfvars = rs.copies.workdir / "deploy/gcp/recovery-copies/terraform.tfvars.json"
    if not tfvars.exists():
        return None
    when = json.loads(tfvars.read_text()).get("vault_lock_time")
    return datetime.datetime.fromisoformat(when) if when else None


def due(rs: RecoverySettings) -> datetime.datetime | None:
    when = lock_time(rs)
    return when + MARGIN if when else None


def record_due(rs: RecoverySettings, when: datetime.datetime) -> Path:
    """The check as a pending follow-up in the local ledger, due when the lock is."""
    rinv.LEDGER.mkdir(parents=True, exist_ok=True)
    path = rinv.LEDGER / "followups.md"
    pacific = when.astimezone(rinv._pacific()).strftime("%Y-%m-%d %H:%M %Z")
    entry = (
        f"\n- [ ] {rs.source.name} day 2: due {pacific}. Prove the copies' locks hold: "
        f"`IKI_GCP_NAME={rs.source.name} make check-gcp-recovery-locks`, with the run's "
        "IKI_GCP_* variables (both token commands). Nothing bills; it refuses before it's due.\n"
    )
    if not path.exists():
        path.write_text("# Live run follow-ups\n")
    with path.open("a") as out:
        out.write(entry)
    return path


def record_result(rs: RecoverySettings, results: Mapping[str, Any]) -> Path:
    """The check's result beside the run's evidence (locks.json), and its follow-up ticked
    in the ledger if it passed."""
    path = rs.source.workdir / "locks.json"
    path.write_text(json.dumps(results, indent=1, default=str))
    ledger = rinv.LEDGER / "followups.md"
    if results.get("passed") and ledger.exists():
        pending = f"- [ ] {rs.source.name} day 2:"
        ledger.write_text(ledger.read_text().replace(pending, f"- [x] {rs.source.name} day 2:"))
    return path


def attempts(held: Held, now: datetime.datetime) -> list[Attempt]:
    """Every change to what the locks keep that must be refused: the vault's minimum
    retention shortened, its lock moved, the vault deleted with its backups; each backup
    deleted or its retention ended early; the bucket's retention shortened or removed, and
    an object's version deleted."""
    shorter = f"{max(held.minimum_seconds - 86400, 86400)}s"
    later = (now + datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    soon = (now + datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    vault = BACKUPDR + held.vault
    found = [
        Attempt(
            "shorten the vault's minimum retention",
            "PATCH",
            vault,
            {"updateMask": "backupMinimumEnforcedRetentionDuration", "force": "true"},
            {"backupMinimumEnforcedRetentionDuration": shorter},
        ),
        Attempt(
            "move the vault's lock later",
            "PATCH",
            vault,
            {"updateMask": "effectiveTime", "force": "true"},
            {"effectiveTime": later},
        ),
        Attempt(
            "delete the vault and its backups",
            "DELETE",
            vault,
            {"force": "true", "ignoreBackupPlanReferences": "true"},
        ),
    ]
    for backup in sorted(held.backups):
        found += [
            Attempt(f"delete backup {_tail(backup)}", "DELETE", BACKUPDR + backup),
            Attempt(
                f"end backup {_tail(backup)}'s retention early",
                "PATCH",
                BACKUPDR + backup,
                {"updateMask": "enforcedRetentionEndTime"},
                {"enforcedRetentionEndTime": soon},
            ),
        ]
    bucket = STORAGE + "b/" + held.bucket
    found += [
        Attempt(
            "shorten the bucket's retention",
            "PATCH",
            bucket,
            {"fields": "retentionPolicy"},
            {"retentionPolicy": {"retentionPeriod": str(max(held.retention_seconds - 86400, 1))}},
        ),
        Attempt(
            "remove the bucket's retention",
            "PATCH",
            bucket,
            {"fields": "retentionPolicy"},
            {"retentionPolicy": None},
        ),
    ]
    for name, generation in sorted(held.objects.items()):
        found.append(
            Attempt(
                f"delete object {name}#{generation}",
                "DELETE",
                f"{bucket}/o/{urllib.parse.quote(name, safe='')}",
                {"generation": generation},
            )
        )
    return found


def _tail(name: str) -> str:
    return name.rsplit("/", 1)[-1]


def verdict(status: int, body: Mapping[str, Any], operation: Mapping[str, Any] | None) -> str:
    """ "refused", or why the answer isn't one. A 4xx is a refusal (403: no permission; 400
    or 412: the lock), but not 401 (the token, not the resource) or 429 (ask again). A
    long-running operation refuses when it ends in an error."""
    if 400 <= status < 500 and status not in (401, 429):
        return "refused"
    if status >= 300:
        return f"no answer: HTTP {status} {json.dumps(body)[:300]}"
    if operation is None:
        return "ACCEPTED"
    if not operation.get("done"):
        return "no answer: its operation never finished"
    return "refused" if operation.get("error") else "ACCEPTED"


def unchanged(before: Held, after: Held) -> list[str]:
    """What the attempts changed: nothing, if the locks held."""
    changed = [
        f"{name}: {getattr(before, name)} -> {getattr(after, name)}"
        for name in ("vault", "minimum_seconds", "effective", "bucket", "retention_seconds")
        if getattr(before, name) != getattr(after, name)
    ]
    if not after.retention_locked:
        changed.append("the bucket's retention is no longer locked")
    changed += [
        f"backup {_tail(backup)}: {end} -> {after.backups.get(backup)}"
        for backup, end in before.backups.items()
        if after.backups.get(backup) != end
    ]
    changed += [
        f"object {name}#{generation} is gone"
        for name, generation in before.objects.items()
        if after.objects.get(name) != generation
    ]
    return changed


def problems_before(held: Held, window_days: int, now: datetime.datetime) -> list[str]:
    """Why the check can't prove the locks yet, if it can't: the vault's lock not in
    effect, the window not what it keeps, nothing kept to try deleting."""
    found = []
    if held.effective > now:
        found.append(f"the vault's lock takes effect at {held.effective.isoformat()}")
    if held.minimum_seconds != window_days * 86400:
        found.append(f"the vault keeps {held.minimum_seconds}s, not {window_days} days")
    if not held.retention_locked or held.retention_seconds != window_days * 86400:
        found.append(
            f"the bucket's retention is {held.retention_seconds}s, locked "
            f"{held.retention_locked}, not {window_days} days locked"
        )
    if not held.backups:
        found.append("the vault keeps no backup")
    if not held.objects:
        found.append("the bucket keeps no object")
    return found


def read_held(
    get: Callable[[str, Mapping[str, str]], dict[str, Any]], vault: str, bucket: str
) -> Held:
    """What the locks keep, through get (url, params) as the recovery administrators."""
    described = get(BACKUPDR + vault, {})
    backups: dict[str, str] = {}
    for source in _pages(get, f"{BACKUPDR}{vault}/dataSources", "dataSources"):
        for backup in _pages(get, f"{BACKUPDR}{source['name']}/backups", "backups"):
            if backup.get("state") == "ACTIVE":
                backups[backup["name"]] = backup["enforcedRetentionEndTime"]
    files = get(STORAGE + "b/" + bucket, {})
    retention = files.get("retentionPolicy") or {}
    listed = get(f"{STORAGE}b/{bucket}/o", {"versions": "true", "maxResults": "3"})
    return Held(
        vault=vault,
        minimum_seconds=duration_seconds(described["backupMinimumEnforcedRetentionDuration"]),
        effective=datetime.datetime.fromisoformat(described["effectiveTime"]),
        backups=backups,
        bucket=bucket,
        retention_seconds=int(retention.get("retentionPeriod", 0)),
        retention_locked=bool(retention.get("isLocked")),
        objects={o["name"]: str(o["generation"]) for o in listed.get("items", [])},
    )


def _pages(
    get: Callable[[str, Mapping[str, str]], dict[str, Any]], url: str, field_: str
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    params: dict[str, str] = {}
    while True:
        page = get(url, params)
        found += page.get(field_, [])
        if not (token := page.get("nextPageToken")):
            return found
        params = {"pageToken": token}


def configuration(rs: RecoverySettings) -> dict[str, Any]:
    """The copies' identifiers, kept beside the run by its teardown."""
    path = rinv.source_configuration_file(rs)
    assert path.exists(), f"{path} is missing: the run's teardown keeps it"
    found: dict[str, Any] = json.loads(path.read_text())
    value: dict[str, Any] = found.get("value", found)
    return value


def summary(results: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return {
        "attempts": len(results),
        "refused": sum(1 for r in results if r["verdict"] == "refused"),
    }


def env_name() -> str:
    name = os.environ.get("IKI_GCP_NAME", "")
    assert name, "Set IKI_GCP_NAME to the run whose locks to check."
    return name

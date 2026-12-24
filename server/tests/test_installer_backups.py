"""The single-machine installer's backups on Admin → Backup health (ADR 0360, ADR 0366).

A kinase-screening lab's server backs Iki up every hour to its NAS and tests a restore each
week. The installer reports each run with ``record_backup`` and each restore test with
``record_restore_test``; Backup Health shows where backups go, how current the latest point
is, whether it holds the deployment's keys and whether the latest restore test passed.
"""

import io
import json
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone
from org_world import build_world

from iki_server.audit.models import AuditEvent
from iki_server.core import backup_health, recovery
from iki_server.core.models import InstallerBackup

SOURCE = "ghcr.io/yogesh-dhande/iki-server@sha256:" + "a" * 64
KEYS = {
    "iki-secret-key": "sha256:" + "1" * 64,
    "iki-encryption-keys": "sha256:" + "2" * 64,
    "iki-bundle-key": "sha256:" + "3" * 64,
}
NAS = "nfs://nas.kinase-lab.example.org/backups/iki"


@pytest.fixture(autouse=True)
def installer(settings: Any) -> None:
    settings.IKI_BACKUP_HEALTH = {"provider": "installer"}
    settings.IKI_RECOVERY_KEY_VERSIONS = KEYS


def iso(moment: datetime) -> str:
    return moment.isoformat()


def report(
    at: datetime,
    *,
    result: str = "ok",
    point_age: timedelta = timedelta(minutes=2),
    every: int = 60,
    target: dict[str, Any] | None = None,
    keys: dict[str, str] | None = None,
    stage: str = "database",
    message: str = "pg_dump stopped: the database pod restarted.",
) -> dict[str, Any]:
    """The installer's report of a run that finished at ``at``."""
    found: dict[str, Any] = {
        "schema_version": 1,
        "result": result,
        "at": iso(at),
        "operator": "iki-installer",
        "configuration": {
            "target": target or {"kind": "share", "location": NAS, "on_this_machine": False},
            "every_minutes": every,
            "retention": {"hourly": 48, "daily": 35, "weekly": 26, "monthly": 24},
            "restore_test": {"every_days": 7},
            "kit_issued_at": "2026-12-01T17:05:00+00:00",
        },
        "repository": {"points": 61, "oldest_point_at": "2026-12-01T17:06:00+00:00"},
    }
    if result == "ok":
        taken = at - point_age
        found["point"] = {
            "id": taken.strftime("%Y%m%dT%H%M%SZ") + "-k7q2",
            "taken_at": iso(taken),
            "restorable_at": iso(taken + timedelta(seconds=1)),
            "marker": "0193a2b4-7c1d-7e2f-9a3b-4c5d6e7f8091",
            "database": {"bytes": 184_320_000},
            "files": {
                "versions": 412,
                "new_versions": 3,
                "bytes": 1_240_000_000,
                "new_bytes": 18_400_000,
            },
            "keys": {"names": sorted(KEYS), "versions": dict(keys or KEYS)},
        }
    else:
        found["stage"] = stage
        found["message"] = message
    return found


def record(tmp_path: Path, data: dict[str, Any], command: str = "record_backup") -> str:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data))
    out = StringIO()
    call_command(command, "--report", str(path), stdout=out)
    return out.getvalue()


def checks(health: backup_health.Health) -> dict[str, tuple[str, str | None]]:
    return {check.key: (check.state, check.alert) for check in health.checks}


def check(health: backup_health.Health, key: str) -> backup_health.Check:
    return next(c for c in health.checks if c.key == key)


@pytest.mark.django_db
def test_a_backup_to_the_nas_is_shown_and_its_configuration_audited_when_it_changes(
    tmp_path: Path,
) -> None:
    now = timezone.now()
    assert "(ok)" in record(tmp_path, report(now - timedelta(hours=1)))
    record(tmp_path, report(now))
    health = backup_health.status()
    assert checks(health) == {
        "audit_drain": ("good", None),
        "audit_backlog": ("good", None),
        "record_verification": ("pending", None),
        "database": ("good", None),
        "backup_files": ("good", None),
        "backup_keys": ("good", None),
        "failed_backups": ("good", None),
        "backup_copy": ("good", None),
        "restore_drill": ("warning", "restore_drill_due"),
    }
    database = check(health, "database")
    assert database.target == 90 * 60 and 0 <= (database.measured or 0) < 300
    assert database.note == "A recovery point is taken every 1 hour; this one is within its target."
    files = check(health, "backup_files")
    assert files.note == "412 file versions (1.2 GiB), 3 new."
    assert (files.measured, files.unit) == (412, "count")
    assert "issued on 2026-12-01 off this machine" in check(health, "backup_keys").note
    assert check(health, "backup_copy").note == f"Backups go to {NAS}."
    # A weekly restore test is due a day after its schedule.
    assert check(health, "restore_drill").target == 8 * 86400
    block = health.installer_backups
    assert block is not None
    assert block.target.location == NAS and block.every_minutes == 60
    assert block.retention.monthly == 24 and block.restore_test_every_days == 7
    assert block.latest_point is not None and block.latest_point.files_bytes == 1_240_000_000
    assert block.last_run.result == "ok" and block.points == 61
    assert block.last_restore_test is None

    (configured,) = AuditEvent.objects.filter(action="backup.configured")
    assert configured.actor_label == "iki-installer"
    assert configured.data["target"]["location"] == NAS
    record(tmp_path, report(now, every=15))
    assert AuditEvent.objects.filter(action="backup.configured").count() == 2
    # Every 15 minutes, a point is late after 30.
    assert check(backup_health.status(), "database").target == 30 * 60


@pytest.mark.django_db
def test_the_report_arrives_on_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.dumps(report(timezone.now())).encode()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload)))
    call_command("record_backup", "--report", "-", stdout=StringIO())
    assert InstallerBackup.objects.get().last_result == "ok"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("change", "named"),
    [
        (lambda r: r.pop("point"), "report"),
        (lambda r: r.update(schema_version=2), "schema_version"),
        (lambda r: r.update(unexpected="value"), "unexpected"),
        (
            lambda r: r["configuration"]["target"].update(
                location="s3://AKIAEXAMPLE:wJalrXUtnFEMI@s3.lab.example.org/backups"
            ),
            "configuration.target.location",
        ),
        (lambda r: r["point"]["keys"]["versions"].update(bad="plain-text-key"), "point.keys"),
        (lambda r: r.update(at="2026-12-06T14:00:00"), "at"),
    ],
)
def test_reports_iki_cant_accept_are_refused_without_echoing_them(
    tmp_path: Path, change: Any, named: str
) -> None:
    data = report(timezone.now())
    change(data)
    with pytest.raises(CommandError) as refused:
        record(tmp_path, data)
    message = str(refused.value)
    assert message.startswith("The report isn't one Iki accepts.") and named in message
    assert "wJalrXUtnFEMI" not in message and "plain-text-key" not in message
    assert not InstallerBackup.objects.exists()


@pytest.mark.django_db
def test_a_late_point_fails_and_the_last_days_failures_are_counted(tmp_path: Path) -> None:
    now = timezone.now()
    for hours in (200, 30):  # pruned after seven days; counted only within 24 hours
        record(tmp_path, report(now - timedelta(hours=hours), result="failed"))
    record(tmp_path, report(now - timedelta(hours=3), point_age=timedelta(minutes=1)))
    record(tmp_path, report(now - timedelta(hours=2), result="failed"))
    record(
        tmp_path,
        report(
            now - timedelta(minutes=1),
            result="failed",
            stage="target",
            message="The NAS share isn't mounted at /mnt/ikibackup.",
        ),
    )
    row = InstallerBackup.objects.get()
    assert len(row.runs) == 4
    health = backup_health.status()
    assert checks(health)["database"] == ("failing", "database_lag")
    assert check(health, "database").note == (
        "The latest database recovery point is over 90 minutes old. One is due every 1 hour."
    )
    files = check(health, "backup_files")
    assert files.state == "failing" and "files added since aren't in a backup" in files.note
    failures = check(health, "failed_backups")
    assert (failures.state, failures.alert, failures.measured) == ("warning", "backup_failed", 2)
    assert failures.note.endswith("The latest: The NAS share isn't mounted at /mnt/ikibackup.")
    assert health.installer_backups is not None
    last = health.installer_backups.last_run
    assert (last.result, last.stage) == ("failed", "target")
    # The latest point is the one that worked, kept through the failures after it.
    assert health.installer_backups.latest_point is not None
    codes = {signal.code: signal.message for signal in health.alerts}
    assert codes["database_lag"] == "The latest database recovery point is over 90 minutes old."


@pytest.mark.django_db
def test_before_any_point_every_part_fails(tmp_path: Path) -> None:
    record(tmp_path, report(timezone.now(), result="failed", stage="files"))
    health = backup_health.status()
    assert checks(health) == {
        "audit_drain": ("good", None),
        "audit_backlog": ("good", None),
        "record_verification": ("pending", None),
        "database": ("failing", "backup_point_missing"),
        "backup_files": ("failing", None),
        "backup_keys": ("failing", None),
        "failed_backups": ("warning", "backup_failed"),
        "backup_copy": ("good", None),
        "restore_drill": ("warning", "restore_drill_due"),
    }
    assert health.installer_backups is not None
    assert health.installer_backups.latest_point is None


@pytest.mark.django_db
def test_a_point_without_the_deployments_keys_fails(tmp_path: Path) -> None:
    rotated = {**KEYS, "iki-encryption-keys": "sha256:" + "9" * 64}
    record(tmp_path, report(timezone.now(), keys=rotated))
    health = backup_health.status()
    assert checks(health)["backup_keys"] == ("failing", "backup_keys_mismatch")
    assert next(s.severity for s in health.alerts if s.code == "backup_keys_mismatch") == "critical"


@pytest.mark.django_db
def test_backups_on_the_machines_own_disk_are_a_warning(tmp_path: Path) -> None:
    disk = {"kind": "disk", "location": "/srv/iki-backup", "on_this_machine": True}
    record(tmp_path, report(timezone.now(), target=disk))
    copy = check(backup_health.status(), "backup_copy")
    assert (copy.state, copy.alert) == ("warning", "backup_on_machine")
    assert copy.note == (
        "Backups go to /srv/iki-backup. Backups are on this machine's own disks: they won't "
        "survive losing it. Add a share or bucket."
    )


@pytest.mark.django_db
def test_without_a_report_the_installer_says_backups_arent_configured() -> None:
    health = backup_health.status()
    assert checks(health)["database"] == ("failing", "backups_not_configured")
    assert "backup configure" in check(health, "database").note
    assert health.installer_backups is None


def restore_test(point: dict[str, Any] | None, result: str, **extra: Any) -> dict[str, Any]:
    finished = timezone.now()
    return {
        "schema_version": 1,
        "result": result,
        "operator": "iki-installer",
        "point": point,
        "started_at": iso(finished - timedelta(seconds=192)),
        "finished_at": iso(finished),
        "duration_seconds": 192,
        **extra,
    }


@pytest.mark.django_db(transaction=True)
def test_a_failed_restore_test_is_an_alert_until_one_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    world = build_world()
    settings.IKI_ENVIRONMENT = "production"
    record(tmp_path, report(timezone.now()))
    marker = recovery.prepare(SOURCE, "iki-installer")
    taken = timezone.now()
    point = {"id": "20261206T140000Z-k7q2", "taken_at": iso(taken), "restorable_at": iso(taken)}

    failed = restore_test(
        point, "failed", stage="files", message="Restic couldn't read pack 5f2c from the NAS."
    )
    assert "(failed)" in record(tmp_path, failed, "record_restore_test")
    health = backup_health.status()
    drill = check(health, "restore_drill")
    assert (drill.state, drill.alert) == ("failing", "restore_test_failed")
    assert drill.note == (
        "The latest restore test failed while restoring the files: Restic couldn't read pack "
        "5f2c from the NAS."
    )
    (event,) = AuditEvent.objects.filter(action=recovery.DRILL_FAILED)
    assert event.actor_label == "iki-installer" and event.data["stage"] == "files"
    assert health.installer_backups is not None
    last = health.installer_backups.last_restore_test
    assert last is not None and (last.result, last.stage) == ("failed", "files")

    # Told to Org Admins once it has lasted five minutes, as a critical condition.
    from iki_server.notifications.models import Notification

    start = timezone.now()
    backup_health.send_alerts(start)
    assert backup_health.send_alerts(start + timedelta(minutes=4)) == 0
    assert backup_health.send_alerts(start + timedelta(minutes=5)) == 1
    (notice,) = Notification.objects.filter(
        kind="backup.health_changed", recipient=world.users["org_admin"]
    )
    assert notice.title == "The latest restore test failed."

    # A later pass of the same point ends it, with what the test measured.
    with monkeypatch.context() as patched:
        patched.setattr(
            recovery, "database_identity", lambda: ["iki-restore-db-rw.iki-restore-test", "", "iki"]
        )
        evidence = recovery.verify(
            marker.pk,
            SOURCE,
            iso(timezone.now()),
            "restic:20261206T140000Z-k7q2",
            "restic:20261206T140000Z-k7q2/versions.jsonl",
            StringIO(),
        )
    passed = restore_test(
        point,
        "passed",
        evidence=evidence.model_dump(mode="json"),
        data_until=iso(taken - timedelta(seconds=75)),
        files_checked=412,
    )
    record(tmp_path, passed, "record_restore_test")
    health = backup_health.status()
    drill = check(health, "restore_drill")
    assert (drill.state, drill.alert) == ("good", None)
    assert drill.note == (
        "The latest restore test took 3 minutes and checked 412 files. The restored data "
        "reached 1 minute before its point was taken."
    )
    (passed_event,) = AuditEvent.objects.filter(action=recovery.DRILL)
    assert passed_event.data["restore_test"]["files_checked"] == 412
    assert "restore_test_failed" not in {s.code for s in health.alerts}
    assert health.installer_backups is not None
    last = health.installer_backups.last_restore_test
    assert last is not None and last.result == "passed" and last.duration_seconds == 192

    response = world.browser("org_admin").get("/api/v1/backup-health")
    assert response.status_code == 200
    body = response.json()
    assert body["installer_backups"]["last_restore_test"]["files_checked"] == 412
    assert body["installer_backups"]["target"] == {
        "kind": "share",
        "location": NAS,
        "on_this_machine": False,
    }


@pytest.mark.django_db(transaction=True)
def test_a_restore_test_that_says_it_passed_needs_its_evidence(tmp_path: Path) -> None:
    taken = timezone.now()
    point = {"id": "20261206T140000Z-k7q2", "taken_at": iso(taken), "restorable_at": iso(taken)}
    with pytest.raises(CommandError, match="Check report"):
        record(tmp_path, restore_test(point, "passed"), "record_restore_test")
    forged = {
        "marker": "0193a2b4-7c1d-7e2f-9a3b-4c5d6e7f8091",
        "restorable_at": iso(taken),
        "verified_at": iso(taken),
        "backup": "restic:x",
        "manifest": "restic:x/versions.jsonl",
        "manifest_sha256": "0" * 64,
        "files_checked": 0,
        "signature": "0" * 64,
    }
    with pytest.raises(CommandError, match="recovery marker is missing"):
        record(tmp_path, restore_test(point, "passed", evidence=forged), "record_restore_test")
    assert not AuditEvent.objects.filter(action__startswith="recovery.drill").exists()

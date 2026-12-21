import json
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone
from org_world import build_world

from iki_server.audit.models import AuditEvent
from iki_server.core import recovery, restore
from iki_server.plugins.deploy import DeployError, Report

pytestmark = pytest.mark.django_db(transaction=True)

SOURCE = "iki.example/server@sha256:" + "a" * 64
TARGET = "iki.example/server@sha256:" + "b" * 64
COMMAND = "iki_server.plugins.management.commands.migrate_deployment"


@pytest.fixture
def migrate(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Mock:
    settings.IKI_ENVIRONMENT = "production"
    settings.IKI_RECOVERY_KEY_VERSIONS = {"secret-key": "secrets/version/3"}
    stub = Mock(return_value=Report())
    monkeypatch.setattr(f"{COMMAND}.migrate_deployment", stub)
    monkeypatch.setattr(f"{COMMAND}.upgrade_preflight.guard_apply", lambda *a, **kw: None)
    return stub


def evidence_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, recovery.Evidence]:
    marker = recovery.prepare(SOURCE, "Alice on call")
    output = StringIO()
    with monkeypatch.context() as patched:
        patched.setattr(
            recovery, "database_identity", lambda: ["restore", "192.0.2.4", "iki_isolated"]
        )
        evidence = recovery.verify(
            marker.pk, SOURCE, timezone.now().isoformat(), "backup-id", "archive/versions", output
        )
    filename = tmp_path / "evidence.json"
    filename.write_text(evidence.model_dump_json())
    return filename, evidence


def deploy(*args: str) -> None:
    call_command(
        "migrate_deployment", "--operator", "Ada", "--no-grant", "--deployment-image", TARGET, *args
    )


def test_missing_evidence_stops_before_migrations(migrate: Mock) -> None:
    with pytest.raises(CommandError, match="No verified recovery point"):
        deploy()
    migrate.assert_not_called()
    assert not AuditEvent.objects.filter(action=recovery.STARTED).exists()


def test_verified_point_is_recorded_before_migrations_and_cannot_be_reused(
    migrate: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    filename, evidence = evidence_file(tmp_path, monkeypatch)

    def begin(*args: object, **kwargs: object) -> Report:
        attempt = AuditEvent.objects.get(action=recovery.STARTED)
        assert attempt.data["recovery"]["backup"] == "backup-id"
        assert (
            attempt.data["recovery"]["restorable_at"]
            == evidence.model_dump(mode="json")["restorable_at"]
        )
        assert attempt.data["source"]["image_digest"] == SOURCE.split("@")[1]
        assert attempt.data["candidate"]["image_digest"] == TARGET.split("@")[1]
        assert attempt.data["source_key_versions"]["deployment"] == {
            "secret-key": "secrets/version/3"
        }
        return Report()

    migrate.side_effect = begin
    deploy("--recovery-evidence", str(filename))
    assert AuditEvent.objects.filter(action=recovery.FINISHED).count() == 1
    with pytest.raises(CommandError, match="A migration began after"):
        deploy("--recovery-evidence", str(filename))
    migrate.assert_called_once()


def test_an_override_is_audited_even_when_a_migration_fails(migrate: Mock) -> None:
    with pytest.raises(CommandError, match="operator"):
        deploy("--recovery-override-reason", "An incident")
    migrate.assert_not_called()
    migrate.side_effect = DeployError("migration failed")
    with pytest.raises(CommandError, match="migration failed"):
        deploy(
            "--recovery-override-reason",
            "Restore service during incident 42",
            "--recovery-override-operator",
            "on-call@example.com",
        )
    attempt = AuditEvent.objects.get(action=recovery.BYPASSED)
    assert attempt.data["reason"] == "Restore service during incident 42"
    assert attempt.data["operator"] == "on-call@example.com"
    assert attempt.actor_label == "on-call@example.com"
    assert not AuditEvent.objects.filter(action=recovery.FINISHED).exists()


def test_modified_or_old_evidence_is_refused(
    migrate: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    filename, evidence = evidence_file(tmp_path, monkeypatch)
    filename.write_text(evidence.model_copy(update={"backup": "other-backup"}).model_dump_json())
    with pytest.raises(CommandError, match="signature does not match"):
        deploy("--recovery-evidence", str(filename))
    filename.write_text(evidence.model_dump_json())
    later = timezone.now() + timedelta(days=2)
    monkeypatch.setattr(timezone, "now", lambda: later)
    with pytest.raises(CommandError, match="over 24 hours old"):
        deploy("--recovery-evidence", str(filename))
    migrate.assert_not_called()


def test_verifying_the_live_database_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    marker = recovery.prepare(SOURCE, "Alice")
    with pytest.raises(recovery.RecoveryError, match="isolated restored copy"):
        recovery.verify(
            marker.pk, SOURCE, timezone.now().isoformat(), "backup", "archive", StringIO()
        )


def test_mismatched_file_bytes_cannot_make_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    marker = recovery.prepare(SOURCE, "Alice")
    monkeypatch.setattr(
        recovery, "database_identity", lambda: ["restore", "192.0.2.4", "iki_isolated"]
    )
    files = restore.Check("Files in storage")
    files.problem("missing pinned version")
    monkeypatch.setattr(restore, "files", lambda **_: files)
    with pytest.raises(recovery.RecoveryError, match="missing pinned version"):
        recovery.verify(
            marker.pk, SOURCE, timezone.now().isoformat(), "backup", "archive", StringIO()
        )


def test_a_verified_drill_appears_for_org_admin_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    settings.IKI_BACKUP_HEALTH = {"provider": "disabled"}
    world = build_world()
    filename, evidence = evidence_file(tmp_path, monkeypatch)
    for _ in range(2):
        call_command("record_restore_drill", "--evidence", str(filename), "--operator", "Alice")
    assert AuditEvent.objects.filter(action=recovery.DRILL).count() == 1
    path = "/api/v1/backup-health"
    assert world.browser("anonymous").get(path).status_code == 401
    assert world.browser("compute_admin").get(path).status_code == 403
    assert world.browser("admin").get(path).status_code == 403
    response = world.browser("org_admin").get(path)
    assert response.status_code == 200
    found = response.json()
    assert found["pitr"] == "disabled"
    assert found["failed_backups"] is None
    observed = datetime.fromisoformat(found["last_restore_drill_at"])
    assert abs(observed - evidence.verified_at) < timedelta(milliseconds=1)
    assert found["restore_drill_age_seconds"] >= 0
    assert {alert["code"] for alert in found["alerts"]} == {
        "pitr_disabled",
        "file_replication_unknown",
    }


def measured(incident: datetime, **change: Any) -> dict[str, Any]:
    """A recovery drill's measurements: a record 40 s and a file 70 s before the incident,
    restored to it, and the plugin job passing 2 h later, against 5 min and 4 h."""
    found = {
        "incident_at": incident,
        "restored_to": incident,
        "newest_record_at": incident - timedelta(seconds=40),
        "newest_file_at": incident - timedelta(seconds=70),
        "recovered_at": incident + timedelta(hours=2),
        "data_lost_seconds": 70,
        "time_taken_seconds": 7200,
        "rpo_seconds": 300,
        "rto_seconds": 14400,
    }
    found.update(change)
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in found.items()}


def test_a_drill_records_data_lost_and_time_taken_against_the_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    filename, evidence = evidence_file(tmp_path, monkeypatch)
    incident = evidence.verified_at
    measurements = tmp_path / "measured.json"
    measurements.write_text(json.dumps(measured(incident)))
    call_command(
        "record_restore_drill",
        "--evidence",
        str(filename),
        "--operator",
        "Alice",
        "--measured",
        str(measurements),
    )
    drill = AuditEvent.objects.get(action=recovery.DRILL)
    assert drill.data["measured"]["data_lost_seconds"] == 70
    assert drill.data["measured"]["time_taken_seconds"] == 7200
    assert drill.data["within_targets"] is True


@pytest.mark.parametrize(
    ("change", "why"),
    [
        # The newest file, not the newest record, bounds what was lost.
        ({"data_lost_seconds": 40}, "data_lost_seconds"),
        ({"time_taken_seconds": 60}, "time_taken_seconds"),
        # A record after the point restored to can't be in the restore.
        ({"newest_record_at": "later"}, "Times must run"),
    ],
)
def test_a_drill_refuses_measurements_that_dont_add_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], why: str
) -> None:
    filename, evidence = evidence_file(tmp_path, monkeypatch)
    incident = evidence.verified_at
    if change.get("newest_record_at") == "later":
        change = {"newest_record_at": incident + timedelta(seconds=10)}
    measurements = tmp_path / "measured.json"
    measurements.write_text(json.dumps(measured(incident, **change)))
    with pytest.raises(CommandError, match=why):
        call_command(
            "record_restore_drill",
            "--evidence",
            str(filename),
            "--operator",
            "Alice",
            "--measured",
            str(measurements),
        )
    assert not AuditEvent.objects.filter(action=recovery.DRILL).exists()


def test_a_drill_over_its_targets_is_recorded_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    filename, evidence = evidence_file(tmp_path, monkeypatch)
    incident = evidence.verified_at
    measurements = tmp_path / "measured.json"
    late = incident + timedelta(hours=5)
    measurements.write_text(
        json.dumps(measured(incident, recovered_at=late, time_taken_seconds=18000))
    )
    call_command(
        "record_restore_drill",
        "--evidence",
        str(filename),
        "--operator",
        "Alice",
        "--measured",
        str(measurements),
    )
    assert AuditEvent.objects.get(action=recovery.DRILL).data["within_targets"] is False

"""The single-machine installer's upgrades on the audit log (ADR 0360, slice 4).

A protein-characterization lab's server moves from Iki 0.4.2 to 0.5.0 with
``install.py upgrade``. The chart's migration Job audits the migration from the verified
point; the installer then records the upgrade as a whole with ``record_upgrade``. An attempt
that fails is rolled back to the point, and the rollback's record carries what the failed
attempt had written, since restoring the database removed it.
"""

import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from iki_server.audit.models import AuditEvent
from iki_server.core import installer_upgrades, recovery
from iki_server.entities import registry

pytestmark = pytest.mark.django_db(transaction=True)

SOURCE = "ghcr.io/yogesh-dhande/iki-server@sha256:" + "a" * 64
CANDIDATE = "ghcr.io/yogesh-dhande/iki-server@sha256:" + "c" * 64
OPERATOR = "priya (sudo) with the Iki installer"


@pytest.fixture(autouse=True)
def deployed(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Iki 0.4.2 is the deployment's last successful migration."""
    settings.IKI_BUILD_REVISION = "1" * 40
    lock = {"lock": {"plugins": []}, "lockfile_sha256": "2" * 64}
    monkeypatch.setattr(registry, "installed", lambda: lock)
    recovery.finish(None, SOURCE)


def point(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[AuditEvent, Path]:
    """A recovery point's marker, and the evidence its restore test signed."""
    marker = recovery.prepare(SOURCE, "iki-installer upgrade by priya")
    with monkeypatch.context() as copy:
        copy.setattr(
            recovery, "database_identity", lambda: ["iki-restore-db-rw.iki-restore-test", "", "iki"]
        )
        evidence = recovery.verify(
            marker.pk,
            SOURCE,
            timezone.now().isoformat(),
            "restic:5d0a6c0:9f1c2b7e",
            "restic:5d0a6c0:iki-part=evidence:/run/iki-backup/evidence/versions.jsonl",
            StringIO(),
        )
    path = tmp_path / "evidence.json"
    path.write_text(evidence.model_dump_json())
    return marker, path


def migrate(image: str, evidence: Path) -> AuditEvent:
    """What the chart's migration Job records around the migration."""
    started = recovery.authorize(
        filename=str(evidence), image=image, override_reason="", operator=""
    )
    assert started is not None
    recovery.finish(started, image)
    return started


def report(marker: AuditEvent, result: str = "upgraded", **extra: Any) -> dict[str, Any]:
    started = timezone.now() - timedelta(minutes=14)
    found: dict[str, Any] = {
        "schema_version": 1,
        "result": result,
        "operator": OPERATOR,
        "started_at": started.isoformat(),
        "finished_at": timezone.now().isoformat(),
        "source": {"tag": "v0.4.2", "server_image": SOURCE},
        "candidate": {"tag": "v0.5.0", "server_image": CANDIDATE},
        "point": {
            "id": "20261206T221500Z-4be1",
            "taken_at": marker.occurred_at.isoformat(),
            "restorable_at": marker.occurred_at.isoformat(),
            "marker": str(marker.pk),
        },
        "changes": [{"component": "k3s", "before": "v1.36.6+k3s1", "after": "v1.36.7+k3s1"}],
        "steps": [
            {"name": "Take a recovery point", "seconds": 141},
            {"name": "Prove the recovery point restores", "seconds": 312},
            {"name": "Upgrade Iki to v0.5.0", "seconds": 388},
        ],
    }
    if result == "rolled_back":
        found |= {
            "stage": "health",
            "message": "Iki v0.5.0 didn't answer at https://iki.protein-lab.example.org in time.",
            "database_restored": True,
        }
    return found | extra


def record(tmp_path: Path, data: dict[str, Any]) -> str:
    path = tmp_path / "upgrade.json"
    path.write_text(json.dumps(data))
    out = StringIO()
    call_command("record_upgrade", "--report", str(path), stdout=out)
    return out.getvalue()


def test_an_upgrade_is_audited_with_the_point_its_migration_started_from(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker, evidence = point(monkeypatch, tmp_path)
    started = migrate(CANDIDATE, evidence)
    assert "Recorded the upgrade (upgraded)" in record(tmp_path, report(marker))
    (event,) = AuditEvent.objects.filter(action=installer_upgrades.UPGRADED)
    assert event.actor_label == OPERATOR
    assert event.data["source"]["tag"] == "v0.4.2" and event.data["candidate"]["tag"] == "v0.5.0"
    assert event.data["point"]["marker"] == str(marker.pk)
    assert started.data["recovery"]["marker"] == str(marker.pk)
    assert event.data["changes"][0]["after"] == "v1.36.7+k3s1"
    assert event.data["steps"][1] == {"name": "Prove the recovery point restores", "seconds": 312}


def test_the_installers_own_descriptions_of_a_change_are_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker, evidence = point(monkeypatch, tmp_path)
    migrate(CANDIDATE, evidence)
    changes = [
        {"component": "PostgreSQL settings",
         "before": "2.00 GiB, shared_buffers 128 MiB, 0 of 11 settings",
         "after": "249.50 GiB, shared_buffers 8192 MiB, all 11 settings"},
        {"component": "CloudNativePG", "before": "1.30.1", "after": "1.30.2"},
    ]  # fmt: skip
    record(tmp_path, report(marker, changes=changes))
    (event,) = AuditEvent.objects.filter(action=installer_upgrades.UPGRADED)
    assert event.data["changes"] == changes
    with pytest.raises(CommandError, match=r"changes\.0\.after"):
        multiline = [{**changes[0], "after": "9.50 GiB,\nshared_buffers 2432 MiB, all 11 settings"}]
        record(tmp_path, report(marker, changes=multiline))


def test_an_upgrade_is_refused_unless_iki_runs_the_release_from_that_point(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker, evidence = point(monkeypatch, tmp_path)
    # The migration hasn't run: Iki still runs the source build.
    with pytest.raises(CommandError, match="isn't the upgrade's release"):
        record(tmp_path, report(marker))
    migrate(CANDIDATE, evidence)
    other = recovery.prepare(CANDIDATE, "iki-installer backup")
    with pytest.raises(CommandError, match="taken from another build"):
        record(tmp_path, report(other))
    forged = report(marker)
    forged["point"]["marker"] = "0193a2b4-7c1d-7e2f-9a3b-4c5d6e7f8091"
    with pytest.raises(CommandError, match="marker isn't in this database"):
        record(tmp_path, forged)
    assert not AuditEvent.objects.filter(action=installer_upgrades.UPGRADED).exists()


def test_a_rollback_carries_the_failed_attempts_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker, _ = point(monkeypatch, tmp_path)
    # The database was restored to the point: the attempt's migration isn't in it any more.
    attempt = [
        {
            "id": "0193a2c0-1111-7e2f-9a3b-4c5d6e7f8091",
            "occurred_at": timezone.now().isoformat(),
            "action": "deployment.migration_started",
            "actor_label": "",
            "data": {"candidate": {"image_digest": "sha256:" + "c" * 64}},
        },
        {
            "id": "0193a2c0-2222-7e2f-9a3b-4c5d6e7f8091",
            "occurred_at": timezone.now().isoformat(),
            "action": "deployment.migration_finished",
            "data": {"candidate": {"image_digest": "sha256:" + "c" * 64}},
        },
    ]
    rolled_back = report(marker, "rolled_back", attempt_events=attempt)
    assert "(rolled_back)" in record(tmp_path, rolled_back)
    (event,) = AuditEvent.objects.filter(action=installer_upgrades.ROLLED_BACK)
    assert event.data["stage"] == "health" and event.data["database_restored"] is True
    assert [e["action"] for e in event.data["attempt_events"]] == [
        "deployment.migration_started",
        "deployment.migration_finished",
    ]


def test_a_rollback_is_refused_while_the_attempts_migration_is_still_in_the_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker, evidence = point(monkeypatch, tmp_path)
    migrate(CANDIDATE, evidence)
    with pytest.raises(CommandError, match="isn't the release the upgrade started from"):
        record(tmp_path, report(marker, "rolled_back"))
    # Even back on the source build, a migration after the marker means no restore happened.
    recovery.finish(None, SOURCE)
    with pytest.raises(CommandError, match="it wasn't restored"):
        record(tmp_path, report(marker, "rolled_back"))
    assert not AuditEvent.objects.filter(action=installer_upgrades.ROLLED_BACK).exists()


def test_an_upgrade_that_stopped_before_changing_iki_is_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker, _ = point(monkeypatch, tmp_path)
    stopped = report(marker, "stopped", stage="restore_test", message="The restore test failed.")
    del stopped["changes"]
    record(tmp_path, stopped)
    no_point = {**stopped, "stage": "point", "message": "restic couldn't reach the NAS."}
    del no_point["point"]
    record(tmp_path, no_point)
    events = AuditEvent.objects.filter(action=installer_upgrades.STOPPED).order_by("occurred_at")
    assert [e.data["stage"] for e in events] == ["restore_test", "point"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"stage": "health", "message": "x"}, "report"),
        ({"result": "rolled_back"}, "report"),
        ({"result": "stopped", "stage": "point", "message": "x", "database_restored": False},
         "report"),
        ({"candidate": {"tag": "v0.5.0", "server_image": SOURCE}}, "report"),
        ({"candidate": {"tag": "0.5.0", "server_image": CANDIDATE}}, "candidate.tag"),
        ({"source": {"tag": "v0.4.2", "server_image": "registry.example.org/lab/iki-server:0.4.2"}},
         "source.server_image"),
        ({"stage": "elsewhere"}, "stage"),
    ],
)  # fmt: skip
def test_reports_iki_cant_accept_are_refused_without_echoing_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: dict[str, Any], field: str
) -> None:
    marker, _ = point(monkeypatch, tmp_path)
    with pytest.raises(CommandError) as refused:
        record(tmp_path, report(marker) | change)
    assert field in str(refused.value) and "0.4.2" not in str(refused.value)
    upgraded = report(marker)
    upgraded["point"] = None
    with pytest.raises(CommandError, match="Check report"):
        record(tmp_path, upgraded)

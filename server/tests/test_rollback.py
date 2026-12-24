"""Recovering the version an upgrade started from (ADR 0344): the deploy record read from the
audit stream or a database, the restored database checked against it with the source build,
and the manifest's file versions put back where an upgrade wrote over them."""

import hashlib
import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone
from org_world import World, build_world

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.core import recovery, rollback
from iki_server.files import storage
from iki_server.files.models import Blob, File
from iki_server.plugins import physical, sync
from iki_spec import conditions

pytestmark = pytest.mark.django_db(transaction=True)

SOURCE = "iki.example/server@sha256:" + "a" * 64
CANDIDATE = "iki.example/server@sha256:" + "b" * 64
#: A certificate of analysis, as a supplier sends one with a compound.
COA = b"compound,lot,purity_pct,method\nimatinib mesylate,IM-2291,99.6,HPLC-UV 254 nm\n"
SPECTRUM = b"nm,absorbance\n254,0.412\n280,0.198\n"


@pytest.fixture
def world(versioned_s3: Any) -> World:
    return build_world()


def stored(world: World, data: bytes, name: str, *, pin: bool) -> File:
    sha = hashlib.sha256(data).hexdigest()
    key = storage.blob_key(sha)
    written = storage.client().put_object(Bucket=storage.bucket(), Key=key, Body=data)
    blob = Blob.objects.create(
        sha256=sha,
        size=len(data),
        storage_uri=storage.uri(key),
        object_version=written["VersionId"] if pin else "",
    )
    return File.objects.create(blob=blob, name=name, media_type="text/csv", project=world.project)


def verified_point(monkeypatch: pytest.MonkeyPatch) -> tuple[recovery.Evidence, str, AuditEvent]:
    """A marker on the source, then the point verified on an isolated restored copy."""
    marker = recovery.prepare(SOURCE, "Alice on call")
    output = StringIO()
    with monkeypatch.context() as patched:
        patched.setattr(
            recovery, "database_identity", lambda: ["restore", "192.0.2.4", "iki_isolated"]
        )
        evidence = recovery.verify(
            marker.pk,
            SOURCE,
            timezone.now().isoformat(),
            "dev-pg-dump:/backups/iki-2026-12-06.dump",
            "s3://iki-archive/points/versions.jsonl",
            output,
        )
    return evidence, output.getvalue(), marker


def started(evidence: recovery.Evidence, marker: AuditEvent) -> dict[str, Any]:
    """What the migrator records as an attempt begins (recovery.authorize)."""
    return {
        "candidate": {**marker.data["source"], "image_digest": CANDIDATE.split("@")[1]},
        "candidate_key_versions": marker.data["key_versions"],
        "recovery": evidence.model_dump(mode="json"),
        "source": marker.data["source"],
        "source_key_versions": marker.data["key_versions"],
    }


def line(event: str, data: dict[str, Any], audit_id: str, at: str = "") -> str:
    return json.dumps(
        {
            "event": event,
            "logger": "iki.audit",
            "level": "info",
            "occurred_at": at or timezone.now().isoformat(),
            "audit_id": audit_id,
            "data": data,
            "via": "cli",
        }
    )


@pytest.fixture
def scenario(world: World, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A recovery point over two files, one pinned, and the deploy record that began from it,
    as the audit stream holds it. The database here is the one restored at the point: it
    never held the attempt."""
    pinned = stored(world, COA, "IM-2291 certificate.csv", pin=True)
    unpinned = stored(world, SPECTRUM, "IM-2291 spectrum.csv", pin=False)
    evidence, manifest, marker = verified_point(monkeypatch)
    attempt = str(uuid4())
    stream = [
        "Operations to perform:",
        line("project.updated", {"name": "Kinase Atlas"}, str(uuid4())),
        line(recovery.STARTED, started(evidence, marker), attempt),
        '{"event": "request", "logger": "iki.http", "status": 200}',
        line(recovery.FINISHED, {"started": attempt}, str(uuid4())),
    ]
    point = rollback.point_from_stream(stream)
    return {
        "point": point,
        "manifest": manifest,
        "stream": stream,
        "pinned": pinned,
        "unpinned": unpinned,
        "marker": marker,
    }


def test_the_stream_names_the_point_the_attempt_began_from(scenario: dict[str, Any]) -> None:
    point = scenario["point"]
    assert point.finished
    assert point.recovery.backup == "dev-pg-dump:/backups/iki-2026-12-06.dump"
    assert point.source["image_digest"] == SOURCE.split("@")[1]
    assert point.candidate["image_digest"] == CANDIDATE.split("@")[1]
    described = "\n".join(point.describe())
    assert "Restore a new database from dev-pg-dump:/backups/iki-2026-12-06.dump" in described
    assert f"Run the source server image sha256:{'a' * 64}." in described
    assert "whose migrations finished" in described


def test_a_line_shipped_twice_is_one_event_and_two_different_ones_are_refused(
    scenario: dict[str, Any],
) -> None:
    stream = scenario["stream"]
    assert rollback.point_from_stream([*stream, stream[2]]) == scenario["point"]
    changed = json.loads(stream[2])
    changed["data"]["recovery"]["backup"] = "another-backup"
    with pytest.raises(rollback.RollbackError, match="two different events"):
        rollback.point_from_stream([*stream, json.dumps(changed)])


def test_the_newest_attempt_is_chosen_unless_one_is_named(scenario: dict[str, Any]) -> None:
    stream = scenario["stream"]
    first = json.loads(stream[2])
    later = {**first, "audit_id": str(uuid4())}
    later["timestamp"] = "1999-01-01T00:00:00Z"
    later["occurred_at"] = (timezone.now() + timedelta(minutes=5)).isoformat()
    legacy = {k: v for k, v in later.items() if k != "occurred_at"}
    with pytest.raises(rollback.RollbackError, match="--attempt"):
        rollback.point_from_stream([*stream, json.dumps(legacy)])
    unfinished = rollback.point_from_stream([*stream, json.dumps(later)])
    assert str(unfinished.attempt) == later["audit_id"]
    assert not unfinished.finished
    named = rollback.point_from_stream([*stream, json.dumps(later)], scenario["point"].attempt)
    assert named.finished
    with pytest.raises(rollback.RollbackError, match="no deploy record"):
        rollback.point_from_stream(stream, uuid4())
    with pytest.raises(rollback.RollbackError, match="emergency override"):
        rollback.point_from_stream(stream[:2])


def test_the_command_reads_the_stream_or_the_database(
    scenario: dict[str, Any], tmp_path: Path
) -> None:
    archive = tmp_path / "audit.jsonl"
    archive.write_text("\n".join(scenario["stream"]) + "\n")
    out = StringIO()
    call_command(
        "rollback_point",
        "--audit-stream",
        str(archive),
        "--output",
        str(tmp_path / "point.json"),
        stdout=out,
    )
    assert rollback.read_point((tmp_path / "point.json").read_text()) == scenario["point"]
    assert "Restore a new database" in out.getvalue()
    with pytest.raises(CommandError, match="exists"):
        call_command(
            "rollback_point",
            "--audit-stream",
            str(archive),
            "--output",
            str(tmp_path / "point.json"),
        )
    # The failed deployment's own database holds the record too, while it can be read.
    point = scenario["point"]
    with audit.cli():
        event = audit.record(
            recovery.STARTED,
            data=started(point.recovery, scenario["marker"]),
        )
    found = rollback.point_from_database()
    assert found.attempt == event.pk
    assert found.recovery == point.recovery
    assert not found.finished


def test_a_whole_rollback_passes_and_is_recorded(scenario: dict[str, Any]) -> None:
    point = scenario["point"]
    manifest = rollback.read_manifest(scenario["manifest"], point)
    report = rollback.verify(point, SOURCE, manifest, operator="Alice on call")
    assert report.ok, [c.problems for c in report.checks]
    assert {c.name for c in report.checks} == {
        "Deploy record",
        "Restore point",
        "Source build",
        "Key versions",
        "Release word indexes",
        "File versions",
    }
    files = next(c for c in report.checks if c.name == "File versions")
    assert files.checked == 2
    recorded = AuditEvent.objects.get(action=rollback.VERIFIED)
    assert recorded.data["attempt"] == str(point.attempt)
    assert recorded.actor_label == "Alice on call"

    from iki_server.audit.models import StreamCursor
    from iki_server.core import recovery_mode

    recovery_mode.enable(
        operator="Alice on call",
        explanation="Checking evidence",
        restored_at=point.recovery.restorable_at,
    )
    assert StreamCursor.objects.get().recovery_point == scenario["marker"].pk


def test_rollback_preserves_the_plan_and_checks_the_restored_indexes(
    scenario: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = scenario["marker"]
    expected = marker.data["word_indexes"]
    assert expected
    monkeypatch.setattr(conditions, "WORDS_SEARCHED", 99_999)
    steps = sync.word_index_plan()
    assert steps and all(step.action == "replace" for step in steps)
    point = scenario["point"]
    attempt = started(point.recovery, marker)
    attempt["word_index_plan"] = [step.model_dump(mode="json") for step in steps]
    point = rollback.point_from_stream([line(recovery.STARTED, attempt, str(point.attempt))])
    assert point.candidate["word_index_plan"] == attempt["word_index_plan"]
    assert any(f"replace word index {steps[0].name}" in line for line in point.describe())

    manifest = rollback.read_manifest(scenario["manifest"], point)
    report = rollback.verify(point, SOURCE, manifest)
    assert report.ok
    checked = next(check for check in report.checks if check.name == "Release word indexes")
    assert checked.checked == len(expected)
    monkeypatch.setattr(physical, "snapshot", lambda: expected[1:])
    report = rollback.verify(point, SOURCE, manifest)
    assert not report.ok
    checked = next(check for check in report.checks if check.name == "Release word indexes")
    assert checked.problems == [
        f"Word index {expected[0]['name']} differs from the source recovery marker."
    ]


def test_another_manifest_is_refused(scenario: dict[str, Any]) -> None:
    point = scenario["point"]
    with pytest.raises(rollback.RollbackError, match="use the manifest archived"):
        rollback.read_manifest(scenario["manifest"] + scenario["manifest"], point)


def test_the_database_the_attempt_changed_is_refused(scenario: dict[str, Any]) -> None:
    point = scenario["point"]
    manifest = rollback.read_manifest(scenario["manifest"], point)
    with audit.cli():
        AuditEvent.objects.create(
            id=point.attempt, action=recovery.STARTED, data={}, via="cli", actor_label="migrator"
        )
    report = rollback.verify(point, SOURCE, manifest)
    problems = {c.name: c.problems for c in report.checks if not c.ok}
    assert "This database holds the deployment attempt" in problems["Restore point"][0]
    with pytest.raises(rollback.RollbackError, match="not the one the attempt changed"):
        rollback.restore_versions(point, manifest, operator="Alice", reason="x", dry_run=True)


def test_the_candidate_image_or_other_keys_fail_it(scenario: dict[str, Any], settings: Any) -> None:
    point = scenario["point"]
    manifest = rollback.read_manifest(scenario["manifest"], point)
    report = rollback.verify(point, CANDIDATE, manifest)
    build = next(c for c in report.checks if c.name == "Source build")
    assert not build.ok
    assert f"server image is sha256:{'b' * 64}, not the source's" in build.problems[0]
    settings.IKI_RECOVERY_KEY_VERSIONS = {"secret-key": "secrets/version/4"}
    report = rollback.verify(point, SOURCE, manifest)
    keys = next(c for c in report.checks if c.name == "Key versions")
    assert "secret versions aren't the ones the record names" in keys.problems[0]
    assert not AuditEvent.objects.filter(action=rollback.VERIFIED).exists()


def test_a_changed_deploy_record_fails_it(scenario: dict[str, Any]) -> None:
    point = scenario["point"]
    later = point.recovery.restorable_at + timedelta(minutes=30)
    changed = point.model_copy(
        update={"recovery": point.recovery.model_copy(update={"restorable_at": later})}
    )
    manifest = rollback.read_manifest(scenario["manifest"], point)
    report = rollback.verify(changed, SOURCE, manifest)
    record = next(c for c in report.checks if c.name == "Deploy record")
    assert "isn't signed by the source's encryption key" in record.problems[0]


def test_records_that_name_other_files_than_the_point_fail_it(
    scenario: dict[str, Any], world: World
) -> None:
    point = scenario["point"]
    manifest = rollback.read_manifest(scenario["manifest"], point)
    stored(world, b"nm,absorbance\n254,0.377\n", "IM-2292 spectrum.csv", pin=False)
    report = rollback.verify(point, SOURCE, manifest)
    files = next(c for c in report.checks if c.name == "File versions")
    assert any("these records name it, and the recovery point didn't" in p for p in files.problems)
    gone = {**manifest[0], "uri": manifest[0]["uri"] + "-elsewhere"}
    files = rollback._files([*manifest, gone])
    assert any("the recovery point named it, and these records don't" in p for p in files.problems)


def test_a_version_written_over_is_made_current_again(scenario: dict[str, Any]) -> None:
    point = scenario["point"]
    manifest = rollback.read_manifest(scenario["manifest"], point)
    key = storage.blob_key(scenario["unpinned"].blob.sha256)
    storage.client().put_object(Bucket=storage.bucket(), Key=key, Body=b"nm,absorbance\n")
    report = rollback.verify(point, SOURCE, manifest)
    assert not report.ok
    dry = rollback.restore_versions(
        point, manifest, operator="Alice on call", reason="", dry_run=True
    )
    assert dry.ok and dry.note == "1 earlier versions would be made current."
    assert storage.digest(key)[0] != scenario["unpinned"].blob.sha256
    done = rollback.restore_versions(
        point,
        manifest,
        operator="Alice on call",
        reason="Roll compound stocks back to 1.0.0 after the molarity defect",
        dry_run=False,
    )
    assert done.ok, done.problems
    assert done.note == "1 earlier versions made current again."
    assert storage.digest(key)[0] == scenario["unpinned"].blob.sha256
    event = AuditEvent.objects.get(action=rollback.FILES_RESTORED)
    assert event.data["restored"] == 1 and event.data["checked"] == 2
    assert rollback.verify(point, SOURCE, manifest).ok
    # Again, there's nothing to do, and nothing more is recorded.
    again = rollback.restore_versions(point, manifest, operator="Alice", reason="x", dry_run=False)
    assert again.note == "0 earlier versions made current again."
    assert AuditEvent.objects.filter(action=rollback.FILES_RESTORED).count() == 1


def test_a_missing_pinned_version_is_named_not_invented(scenario: dict[str, Any]) -> None:
    point = scenario["point"]
    manifest = rollback.read_manifest(scenario["manifest"], point)
    blob = scenario["pinned"].blob
    _, key = storage.split_uri(blob.storage_uri)
    storage.client().delete_object(Bucket=storage.bucket(), Key=key, VersionId=blob.object_version)
    found = rollback.restore_versions(point, manifest, operator="Alice", reason="x", dry_run=False)
    assert not found.ok
    assert f"version {blob.object_version} is gone" in found.problems[0]


def test_the_commands_check_and_restore_from_files(
    scenario: dict[str, Any], tmp_path: Path
) -> None:
    point_file = tmp_path / "point.json"
    point_file.write_text(scenario["point"].model_dump_json())
    manifest = tmp_path / "versions.jsonl"
    manifest.write_text(scenario["manifest"])
    common = ["--rollback-point", str(point_file), "--manifest", str(manifest)]
    out = StringIO()
    call_command("restore_file_versions", *common, "--operator", "Alice", "--dry-run", stdout=out)
    assert "2 file versions checked. 0 earlier versions would be made current." in out.getvalue()
    out = StringIO()
    call_command("verify_rollback", *common, "--image", SOURCE, stdout=out)
    assert "ok  File versions: 2 checked" in out.getvalue()
    with pytest.raises(CommandError, match="isn't the version the upgrade started from"):
        call_command("verify_rollback", *common, "--image", CANDIDATE, stdout=StringIO())

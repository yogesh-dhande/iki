"""The installer's backups inside an Iki pod (deploy/installer/backup_pod.py), against the
test object store: list the bucket's versions, archive them, choose a point's versions by
Iki's recovery rule, and put them into an empty bucket. And the installer's reports, as
deploy/installer/backup.py builds them, are ones Iki accepts."""

from __future__ import annotations

import io
import json
import re
import tarfile
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from deploy.installer import backup, backup_pod, install, preflight

from iki_server.core import installer_backups, recovery
from iki_server.core.recovery_files import files_prefix
from iki_server.files import storage


def rows(payload: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in payload.decode().splitlines() if line]


def bucket(s3: Any, versioned: bool) -> str:
    name = f"iki-backup-{uuid.uuid4().hex[:12]}"
    s3.create_bucket(Bucket=name)
    if versioned:
        s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
    return name


def test_a_points_file_versions_survive_the_trip_through_an_archive(
    s3: Any,
    settings: Any,
    tmp_path: Path,
) -> None:
    settings.IKI_FILES_BUCKET = bucket(s3, versioned=True)
    storage.reset()
    client = storage.client()
    prefix = files_prefix(settings.IKI_FILES_PREFIX)
    gel, plate = f"{prefix}blobs/3f/gel-2026-12-05.tif", f"{prefix}blobs/9a/plate-0412.csv"
    receipt = f"{prefix}recovery-receipts/run-118/ok"
    image = bytes(range(256)) * 4096
    client.put_object(Bucket=settings.IKI_FILES_BUCKET, Key=gel, Body=image,
                      ContentType="image/tiff", Metadata={"sha256": "3f" * 32})  # fmt: skip
    client.put_object(Bucket=settings.IKI_FILES_BUCKET, Key=plate, Body=b"well,od600\nA1,0.42\n",
                      ContentType="text/csv")  # fmt: skip
    client.put_object(Bucket=settings.IKI_FILES_BUCKET, Key=f"{prefix}uploads/part-1", Body=b"x")
    time.sleep(1.2)
    cutoff = datetime.now(UTC)
    time.sleep(1.2)
    client.put_object(Bucket=settings.IKI_FILES_BUCKET, Key=plate, Body=b"well,od600\nA1,0.51\n",
                      ContentType="text/csv")  # fmt: skip
    client.put_object(Bucket=settings.IKI_FILES_BUCKET, Key=receipt, Body=b"{}")

    listed = io.BytesIO()
    assert backup_pod.list_versions(listed) == 4
    found = rows(listed.getvalue())
    assert {r["k"] for r in found} == {gel, plate, receipt}
    assert [r["s"] for r in found if r["k"] == gel] == [len(image)]

    delta = tmp_path / "delta.jsonl"
    delta.write_text("".join(json.dumps(r) + "\n" for r in found))
    archive = io.BytesIO()
    assert backup_pod.write_tar(str(delta), archive) == 4
    with tarfile.open(fileobj=io.BytesIO(archive.getvalue()), mode="r|") as tar:
        members = [(m.name, m.pax_headers[backup_pod.KEY], m.size) for m in tar]
    # Members are named by hashes: a key's characters never become a path.
    assert all(re.fullmatch(r"[0-9a-f]{64}/[^/]+", name) for name, _, _ in members)
    assert (backup_pod.member_name(gel, found[[r["k"] for r in found].index(gel)]["v"]), gel,
            len(image)) in members  # fmt: skip

    objects = tmp_path / "objects.jsonl"
    objects.write_text("".join(json.dumps({**r, "f": "files2"}) + "\n" for r in found))
    selected = tmp_path / "selected.jsonl"
    chosen = io.BytesIO()
    assert backup_pod.select(str(objects), cutoff.isoformat(), str(selected), chosen) == 3
    assert json.loads(chosen.getvalue()) == {"selected": 3, "snapshots": {"files2": 3}}

    settings.IKI_FILES_BUCKET = bucket(s3, versioned=False)
    storage.reset()
    restored = io.BytesIO()
    assert backup_pod.restore(str(selected), io.BytesIO(archive.getvalue()), restored) == 3
    assert json.loads(restored.getvalue()) == {"restored": 3}
    copy = storage.client()
    back = copy.get_object(Bucket=settings.IKI_FILES_BUCKET, Key=plate)
    # The version the database knew at the point, not the one written after it.
    assert back["Body"].read() == b"well,od600\nA1,0.42\n" and back["ContentType"] == "text/csv"
    tif = copy.get_object(Bucket=settings.IKI_FILES_BUCKET, Key=gel)
    assert tif["Body"].read() == image and tif["Metadata"] == {"sha256": "3f" * 32}
    assert copy.get_object(Bucket=settings.IKI_FILES_BUCKET, Key=receipt)["Body"].read() == b"{}"
    listed_copy = copy.list_objects_v2(Bucket=settings.IKI_FILES_BUCKET)
    assert f"{prefix}uploads/part-1" not in {o["Key"] for o in listed_copy.get("Contents", [])}


def test_an_archive_naming_a_version_inconsistently_is_refused(
    s3: Any,
    tmp_path: Path,
) -> None:
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("../../etc/passwd")
        info.size = 2
        info.pax_headers = {backup_pod.KEY: "lab/blobs/a", backup_pod.VERSION: "v1"}
        tar.addfile(info, io.BytesIO(b"no"))
    selected = tmp_path / "selected.jsonl"
    selected.write_text(json.dumps({"k": "lab/blobs/a", "v": "v1", "f": "files1"}) + "\n")
    with pytest.raises(SystemExit, match="inconsistently"):
        backup_pod.restore(str(selected), io.BytesIO(payload.getvalue()), io.BytesIO())


class Reporter(backup.Backups):
    """The installer's reporting, without a machine: what it would send Iki is kept."""

    def __init__(self, tmp_path: Path) -> None:
        self.paths = install.Paths(tmp_path)
        self.out = io.StringIO()
        self.state = install.State(
            "2f9e6c1a-iki", "2026-12-01T09:00:00Z", "f", {}, {},
            backup={"repository_id": "5d0a6c", "kit_issued_at": "2026-12-01T09:40:00Z"},
        )  # fmt: skip
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def exec_web(self, *args: str, stdin: bytes | None = None, timeout: float = 600) -> bytes:
        self.sent.append((args[0], json.loads(stdin or b"")))
        return b""


def configuration(location: str) -> backup.Configuration:
    target = asdict(preflight.parse_backup_target(location))
    return backup.Configuration(target, "1h", dict(backup.RETENTION), "weekly")


def test_the_installers_backup_reports_are_ones_iki_accepts(tmp_path: Path) -> None:
    reporter = Reporter(tmp_path)
    chosen = configuration("nfs://nas.kinase-lab.example.org/volume1/iki")
    point = {
        "id": "20261206T090000Z-3fa1", "taken_at": "2026-12-06T09:02:10Z",
        "restorable_at": "2026-12-06T09:00:01Z", "marker": "7d1f0c56-3b8e-4f7a-9a51-2f4c8e6b9d10",
        "database": {"snapshot": "db1", "bytes": 73400320, "size": 73400320},
        "files": {"versions": 412, "new_versions": 12, "bytes": 3 << 30, "new_bytes": 48 << 20,
                  "snapshots": ["files2"]},
        "keys": {"names": list(backup.KEYS),
                 "versions": dict.fromkeys(backup.KEYS, "sha256:" + "a" * 64)},
    }  # fmt: skip
    repository = {"points": 49, "oldest_point_at": "2026-12-04T09:00:00Z"}
    reporter.record_run(chosen, {"result": "ok", "point": point, "repository": repository})
    reporter.record_run(chosen, {"result": "failed", "stage": "files", "message": "timed out"})
    for command, report in reporter.sent:
        assert command == "record_backup"
        installer_backups.BackupReport.model_validate(report)
    assert reporter.sent[0][1]["configuration"]["target"]["on_this_machine"] is False


def test_the_installers_restore_test_reports_are_ones_iki_accepts(tmp_path: Path) -> None:
    reporter = Reporter(tmp_path)
    reporter.state.backup = {
        **(reporter.state.backup or {}),
        "configuration": asdict(configuration("/srv/iki-backup")),
    }
    point = {"id": "20261206T090000Z-3fa1", "taken_at": "2026-12-06T09:02:10Z",
             "restorable_at": "2026-12-06T09:00:01Z"}  # fmt: skip
    evidence = recovery.Evidence(
        marker=uuid.UUID("7d1f0c56-3b8e-4f7a-9a51-2f4c8e6b9d10"),
        restorable_at=datetime(2026, 12, 6, 9, 0, 1, tzinfo=UTC),
        verified_at=datetime(2026, 12, 6, 9, 41, 7, 512000, tzinfo=UTC),
        backup="restic:5d0a6c:p3",
        manifest="restic:5d0a6c:iki-part=evidence",
        manifest_sha256="d" * 64,
        files_checked=412,
        signature="e" * 64,
    ).model_dump(mode="json")
    reporter.snapshots = lambda configuration, part: [{"id": "p3"}]  # type: ignore[method-assign]
    reporter.dump = lambda configuration, snapshot, path: json.dumps(point).encode()  # type: ignore[method-assign]
    reporter.remove_restore = lambda: None  # type: ignore[method-assign]
    reporter.check_room = lambda point: None  # type: ignore[method-assign]
    reporter.archive_evidence = lambda configuration, report, versions: None  # type: ignore[method-assign]
    reporter.restore_and_verify = lambda configuration, snapshot, point: (  # type: ignore[method-assign]
        evidence,
        {"data_until": "2026-12-06T08:58:40+00:00", "files_checked": 412, "versions": b""},
    )
    assert reporter.restore_test()["result"] == "passed"

    def broken(*args: Any) -> Any:
        with backup.stage("verify"):
            raise install.InstallError("files: 1 failed. lab/blobs/3f/gel.tif: SHA-256 differs")

    reporter.restore_and_verify = broken  # type: ignore[method-assign,assignment]
    assert reporter.restore_test()["result"] == "failed"
    reporter.snapshots = lambda configuration, part: []  # type: ignore[method-assign]
    assert reporter.restore_test()["stage"] == "choose"
    for command, report in reporter.sent:
        assert command == "record_restore_test"
        parsed = installer_backups.RestoreTestReport.model_validate(report)
        if parsed.result == "passed":
            assert parsed.evidence is not None
            # The evidence arrives as signed: a re-encoded copy would no longer match it.
            assert (
                parsed.evidence.model_dump_json() == recovery.Evidence(**evidence).model_dump_json()
            )
    assert [r["result"] for _, r in reporter.sent] == ["passed", "failed", "failed"]

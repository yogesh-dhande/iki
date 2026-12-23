"""A signed import is private transport. Each file has its own local scan decision."""

import gzip
import hashlib
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.test import override_settings
from org_world import World
from test_bundle_imports import applied, bundle_of, upload, world
from test_bundle_plan_files import structure
from test_bundles import stored

from iki_server.audit.models import AuditEvent
from iki_server.entities.models import Entity
from iki_server.files import scan_recovery, scan_state, scanner, storage
from iki_server.files.models import Blob, BlobScan, File

pytestmark = pytest.mark.django_db
__all__ = ["world"]

NESTED = gzip.compress(b"Instrument output", mtime=0)


def archive(world: World, tmp_path: Path, *contents: bytes) -> Path:
    path = bundle_of(
        world,
        tmp_path,
        lambda: [
            structure(world, stored(world.project, data, f"reading-{i}.pdb.gz"))
            for i, data in enumerate(contents)
        ],
    )
    # The source and destination share a test bucket. Exercise the destination's copy.
    for data in set(contents):
        storage.delete_for_good(storage.blob_key(hashlib.sha256(data).hexdigest()))
    return path


def has_structures(world: World) -> bool:
    return Entity.objects.filter(
        owner_project=world.project, type="acme/protein.ProteinStructure"
    ).exists()


def test_only_distinct_files_go_to_the_scanner_at_apply(
    world: World, tmp_path: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = b"another reading"
    path = archive(world, tmp_path, NESTED, data, NESTED)
    settings.IKI_FILES_SCAN_MAX_BYTES = len(NESTED)
    assert path.stat().st_size > len(NESTED)
    seen: list[bytes] = []

    def scan(*, stream: scanner.ScanStream, size: int, sha256: str) -> scanner.ScanResult:
        seen.append(stream.read(size))
        return scanner.ScanResult("clean", "fixture", "1")

    monkeypatch.setattr("scan_fixtures.scan", scan)
    settings.IKI_FILES_SCANNER = "scan_fixtures.scan"
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["state"] == "planned", made
    assert made["plan"]["applicable"] and not made["plan"]["warnings"]
    assert not seen and not File.objects.exists()
    assert scan_recovery.recover() == 0
    assert scan_recovery.scan_kept_upload.func(made["upload"]) == "expired"
    assert not BlobScan.objects.exists()
    done = applied(api, made)
    assert done["state"] == "applied", done
    assert sorted(seen) == sorted([NESTED, data])
    assert has_structures(world)
    assert File.objects.count() == 3
    assert BlobScan.objects.filter(blob__isnull=False).count() == 2
    assert not BlobScan.objects.filter(upload_id=made["upload"]).exists()


@pytest.mark.parametrize("policy", ["refuse", "allow"])
def test_a_nested_archive_over_the_scan_limit_is_named_before_apply(
    world: World, tmp_path: Path, settings: Any, policy: str
) -> None:
    path = archive(world, tmp_path, NESTED, NESTED)
    settings.IKI_FILES_SCAN_MAX_BYTES = 12
    settings.IKI_FILES_SCAN_OVERSIZE_POLICY = policy
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["state"] == "planned", made
    plan = made["plan"]
    assert plan["applicable"] == (policy == "allow")
    [notice] = plan["problems"] + plan["warnings"]
    assert "reading-0.pdb.gz" in notice and "reading-1.pdb.gz" in notice
    assert "12 bytes" in notice and f"{len(NESTED)} bytes" in notice
    assert not BlobScan.objects.exists()
    if policy == "refuse":
        assert plan["problems"] == [notice]
        response = api.post(
            f"/imports/{made['id']}/apply", {"reason": "Move", "planned_at": made["planned_at"]}
        )
        assert response.status_code == 409, response.content
        assert not File.objects.exists() and not has_structures(world)
        return

    assert plan["warnings"] == [notice] and "without a scan" in notice
    assert applied(api, made)["state"] == "applied"
    decision = BlobScan.objects.get()
    assert decision.blob_id and decision.state == "not_scanned"
    assert decision.reason == "too_large" and decision.allow_unscanned
    assert AuditEvent.objects.filter(action="file.not_scanned").exists()
    file = File.objects.first()
    assert file is not None and file.blob_id == decision.blob_id
    assert scan_state.status_for(file.blob).usable
    with override_settings(IKI_FILES_SCAN_OVERSIZE_POLICY="refuse"):
        assert api.get(f"/files/{file.pk}/content").status_code == 409


@pytest.mark.parametrize("policy", ["refuse", "allow"])
def test_an_incomplete_nested_archive_inspection_holds_the_group(
    world: World, tmp_path: Path, settings: Any, policy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = archive(world, tmp_path, b"first reading", NESTED)
    settings.IKI_FILES_SCAN_OVERSIZE_POLICY = policy
    settings.IKI_FILES_SCAN_MAX_BYTES = len(NESTED)

    def inspect(*, stream: scanner.ScanStream, size: int, sha256: str) -> scanner.ScanResult:
        if stream.read(size) == NESTED:
            return scanner.ScanResult("not_scanned", "fixture", "1", "Heuristics.Limits.Exceeded")
        return scanner.ScanResult("clean", "fixture", "1")

    monkeypatch.setattr("scan_fixtures.scan", inspect)
    settings.IKI_FILES_SCANNER = "scan_fixtures.scan"
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["state"] == "planned"
    done = applied(api, made)
    assert done["state"] == "failed", done
    assert not File.objects.exists() and not has_structures(world)
    status = scan_state.status_for(Blob.objects.get(sha256=hashlib.sha256(NESTED).hexdigest()))
    assert status.reason == "Heuristics.Limits.Exceeded" and not status.usable
    assert not status.allow_unscanned


def test_the_archive_has_its_own_upload_limit(world: World, tmp_path: Path, settings: Any) -> None:
    path = archive(world, tmp_path, NESTED)
    data = path.read_bytes()
    settings.IKI_BUNDLE_MAX_BYTES = len(data) - 1
    response = Api(world.browser("admin")).post(
        f"/projects/{world.project.pk}/imports",
        {"name": path.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()},
    )
    assert response.status_code == 422, response.content
    assert "Bundles can be at most" in response.json()["errors"][0]["detail"]


def test_a_clean_local_blob_can_be_reused_above_the_current_limit(
    world: World, tmp_path: Path, settings: Any
) -> None:
    path = archive(world, tmp_path, NESTED)
    local = stored(world.project, NESTED, "local.pdb.gz")
    settings.IKI_FILES_SCAN_MAX_BYTES = 12
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"]
    [notice] = made["plan"]["warnings"]
    assert "reading-0.pdb.gz" in notice and "existing scan decision" in notice
    assert "local.pdb.gz" not in notice
    assert applied(api, made)["state"] == "applied"
    assert File.objects.get(name="reading-0.pdb.gz").blob_id == local.blob_id
    assert BlobScan.objects.get().state == "clean"


def test_permitting_an_oversize_exception_after_preview_requires_review(
    world: World, tmp_path: Path, settings: Any
) -> None:
    path = archive(world, tmp_path, NESTED)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert not made["plan"]["warnings"]
    settings.IKI_FILES_SCAN_MAX_BYTES = 12
    settings.IKI_FILES_SCAN_OVERSIZE_POLICY = "allow"
    revised = applied(api, made)
    assert revised["state"] == "planned" and revised["planned_at"] != made["planned_at"]
    assert "reading-0.pdb.gz" in revised["plan"]["warnings"][0]
    assert not File.objects.exists() and not has_structures(world)


def test_a_group_rolls_back_if_a_file_loses_its_exception_during_apply(
    world: World, tmp_path: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.bundles import applying

    path = archive(world, tmp_path, NESTED)
    settings.IKI_FILES_SCAN_MAX_BYTES = 12
    settings.IKI_FILES_SCAN_OVERSIZE_POLICY = "allow"
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    write = applying._Writer.write

    def change_policy(writer: applying._Writer) -> dict[str, Any]:
        result = write(writer)
        assert File.objects.exists() and has_structures(world)
        settings.IKI_FILES_SCAN_OVERSIZE_POLICY = "refuse"
        return result

    monkeypatch.setattr(applying._Writer, "write", change_policy)
    failed = applied(api, made)
    assert failed["state"] == "failed" and "too large" in failed["error"]
    assert not File.objects.exists() and not has_structures(world)
    assert not AuditEvent.objects.filter(action="bundle.imported").exists()

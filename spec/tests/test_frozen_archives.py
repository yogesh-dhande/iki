"""Published evidence remains readable with the lab package alone (ADR 0428)."""

import hashlib
import json
import re
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from iki_spec import schemas
from iki_spec.bundles import offline, proof, reading, reconcile

EXAMPLES = Path(__file__).parent / "data/archives"
FIRST = EXAMPLES / "first"

# Add a generation for a new writer. Never update an existing digest.
DIGESTS = {
    "audit-log.ndjson": "aec3fd1dfd2ed85a058c6ceec7739368c1bb47df81584248925603d333c5e05c",
    "inspection.tar.gz": "873a3ab918d786cd1ea8a5b26482aacf953b816bfb17bb0ca4204ca060bea41a",
    "project.tar.gz": "0773473e47313d181c8af1868ccb22f89fc59a157afb38fb5b68d4e891c790ae",
    "report.json": "b9191c1e0ece190be4fcb967647182680a7ebc94e4fa96061396ddd893e02b50",
    "trust.json": "a39569c436b7a1ddc8e0e8c79662f5f7c061e7ec46f62f80860c923abeb0e118",
}


def test_frozen_bytes() -> None:
    assert {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in FIRST.iterdir()} == DIGESTS


@pytest.mark.parametrize("name", ["project.tar.gz", "inspection.tar.gz"])
def test_offline_archive(name: str) -> None:
    pins = json.loads((FIRST / "trust.json").read_bytes())
    bundle = reading.read(FIRST / name, {"test": (pins["bundle"],)}, limit=1024**2)
    assert bundle.trusted_as == "test"
    assert schemas.check("bundle", bundle.manifest) == []
    keys = bundle.manifest["signing_keys"]
    assert len(keys) == 2 and all(k["made_at"] for k in keys)
    assert sum(k["retired_at"] is not None for k in keys) == 1
    with closing(offline.verify(bundle)) as signatures:
        assert len(signatures) == 2
        for signature in signatures:
            assert signature.valid, signature.checks

    records = list(bundle.records("entities.ndjson"))
    assert all(r["revisions"] for r in records)
    if name == "inspection.tar.gz":
        copies = list(bundle.lines("inspection.ndjson"))
        assert len(copies) == len(records) == 2
        assert any(c["amendment_chain"]["amended_by"] for c in copies)
        return

    [entry] = bundle.records("entries.ndjson")
    assert entry["hrid"] == "CPD-000042" and len(entry["revisions"]) == 2
    assert bundle.manifest["audit"]["scope"] == "project"
    report, elsewhere = reconcile.with_bundle(
        bundle, reconcile.read_copy(FIRST / "audit-log.ndjson")
    )
    with closing(report):
        assert report.reconciled and not elsewhere
        assert report.matched == len(list(bundle.lines("audit.ndjson"))) > 0


def test_offline_issued_report() -> None:
    trusted = json.loads((FIRST / "trust.json").read_bytes())["report"]
    packet = json.loads((FIRST / "report.json").read_bytes())
    assert packet["format"] == "iki/signed-report/v1"
    assert packet["record"]["issued_revision"] == 4
    assert packet["report_field"] == "findings"
    assert packet["report"] == {"title": "Potency", "ec50_nm": 12.5}
    for revision, item in enumerate(packet["signatures"], start=1):
        assert item["carried_by"] == revision + 1
        assert item["report_field"] == "report"
        document = json.loads(item["document"])
        for check in proof.check_document(
            item["document"], proof.unb64(item["signature"]), trusted
        ):
            assert check.ok, check
        assert proof.check_content(document, item["content"]).ok
        content = json.loads(item["content"])
        assert content["revision"] == revision
        ref = {"id": document["id"], "record": packet["record"]["id"], "revision": revision}
        changes = proof.vouched(item["since"], ref, trusted)
        assert proof.migrated(content, changes)["values"]["findings"] == packet["report"]
    assert len(packet["signatures"]) == 3


def test_without_site_packages_or_iki(tmp_path: Path) -> None:
    # Isolated mode also keeps the checkout and PYTHONPATH off the import path.
    local = tmp_path / "archives"
    shutil.copytree(EXAMPLES, local)
    command = [sys.executable, "-I", "-S", str(local / "check.py")]
    subprocess.run(command, cwd=tmp_path, check=True)  # noqa: S603 - checked-in reader

    path = local / "first/report.json"
    report = json.loads(path.read_bytes())
    since = report["signatures"][0]["since"]
    since["signature"] = report["signatures"][0]["signature"]
    path.write_text(json.dumps(report))
    failed = subprocess.run(command, cwd=tmp_path, capture_output=True)  # noqa: S603
    assert failed.returncode and b"Ed25519 signature" in failed.stderr


def test_readme_lists_the_members_in_signed_order() -> None:
    readme = (EXAMPLES.parents[2] / "README.md").read_text()
    blocks = re.findall(r"```text\n(.*?)```", readme, re.DOTALL)
    project, inspection, optional = [
        re.findall(r"^([a-z-]+\.ndjson)\b", block, re.MULTILINE)
        for block in blocks
        if block.startswith(("bundle.json ", "types.ndjson\n", "audit.ndjson "))
    ]
    assert project[-1] == "contents.ndjson"
    expected = {"project": [*project[:-1], *optional, project[-1]], "inspection": inspection}
    for name, paths in expected.items():
        bundle = reading.read(FIRST / f"{name}.tar.gz", {}, limit=1024**2)
        assert [entry["path"] for entry in bundle.manifest["members"]] == paths

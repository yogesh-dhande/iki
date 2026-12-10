# ruff: noqa: F811 - imported fixtures are test parameters.

"""Check the redistributable QC files and seed a real Iki server and its signed storage."""

import hashlib
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from org_world import World
from real_server import Server
from scripts.instrument_corpus import ROOT, samples, verify
from test_oauth import signed_in_token
from test_worker_e2e import server, world  # noqa: F401 - pytest fixtures

from iki import Client

# Two small files with different paths through the format registry and byte store.
SMOKE = ("mars-384-qc.csv", "SRR8690267_1.fastq")


def test_all_instrument_files_match_their_manifest() -> None:
    entries = samples()
    verify(entries)
    directory = ROOT / "testdata/instruments/files"
    data = {ROOT / sample.path for sample in entries if (ROOT / sample.path).parent == directory}
    sidecars = {ROOT / (sample.path + ".license") for sample in entries if sample.sidecar_sha256}
    assert set(directory.iterdir()) == data | sidecars
    with pytest.raises(ValueError, match="unapproved redistribution licence"):
        verify([replace(entries[0], license="public")])
    with pytest.raises(ValueError, match="SHA-256"):
        verify([replace(entries[0], sha256="0" * 64)])
    with pytest.raises(ValueError, match="SHA-256"):
        verify([replace(entries[0], license_sha256="0" * 64)])
    with pytest.raises(ValueError, match=r"\.license: SHA-256"):
        verify([replace(next(s for s in entries if s.sidecar_sha256), sidecar_sha256="0" * 64)])


@pytest.mark.django_db(transaction=True)
def test_instrument_corpus_seeds_a_project_and_can_be_rerun(
    world: World,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _, token = signed_in_token(world, principal="editor", scope="read write")
    monkeypatch.setenv("IKI_TOKEN", token["access_token"])
    monkeypatch.setenv("IKI_CONFIG_DIR", str(tmp_path / "iki"))
    project = world.project.slug
    argv = [
        sys.executable,
        str(ROOT / "scripts/instrument_corpus.py"),
        "seed",
        "--url",
        server.url,
        "--project",
        project,
    ]
    for name in SMOKE:
        argv.extend(("--file", name))

    def call() -> dict[str, tuple[str, str]]:
        result = subprocess.run(argv, text=True, capture_output=True, check=True, timeout=90)  # noqa: S603 - fixed local script
        lines = (line.split("\t") for line in result.stdout.splitlines())
        return {name: (stage, file_id) for stage, name, file_id in lines}

    first = call()
    assert first.keys() == set(SMOKE)
    assert {state for state, _ in first.values()} == {"uploaded"}
    assert call() == {name: ("reused", file_id) for name, (_, file_id) in first.items()}
    with Client(server.url) as client:
        entries = {entry.name: entry for entry in samples()}
        assert {row["id"] for row in client.files.list(project=project)} == {
            file_id for _, file_id in first.values()
        }
        for name, (_, file_id) in first.items():
            downloaded = tmp_path / name
            client.files.download(file_id, downloaded)
            assert hashlib.sha256(downloaded.read_bytes()).hexdigest() == entries[name].sha256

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
from scripts.build_format_reference import shipped_formats
from scripts.instrument_corpus import ROOT, Sample, repo_file, samples, verify
from test_oauth import signed_in_token
from test_worker_e2e import server, world  # noqa: F401 - pytest fixtures

from iki import Client
from iki_server.entities import registry
from iki_server.files.acquired import BytesSource
from iki_server.files.services import _recognize
from iki_spec.formats import FormatRegistry

# Two small files with different paths through the format registry and byte store.
SMOKE = ("mars-384-qc.csv", "SRR8690267_1.fastq")
EXPECTED_MEDIA = {
    "MARS CSV": "text/csv",
    "SoftMax Pro text": "text/plain",
    "Magellan XLSX": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "Gen5 text": "text/plain",
    "EDS": "application/octet-stream",
    "Design & Analysis XLSX": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "CFX Maestro CSV": "text/csv",
    "Design & Analysis tab-separated text": "text/plain",
    "ABIF 2": "application/x-abi",
    "ABIF 1": "application/x-abi",
    "FASTQ": "text/x-fastq",
    "BAM": "application/x-bam",
    "CRAM 3.0": "application/octet-stream",
    "BCL Convert CSV": "text/csv",
    "mzML 1.1": "application/x-mzml",
    "Xcalibur RAW": "application/x-thermo-raw",
    "Tab-separated MaxQuant protein groups": "text/plain",
    "FCS 3.0": "application/vnd.isac.fcs",
    "FCS 3.1 header": "application/vnd.isac.fcs",
    "FCS 3.1": "application/vnd.isac.fcs",
    "OME-TIFF": "image/tiff",
    "CZI": "application/x-czi",
    "ND2": "application/x-nd2",
    "CSV": "text/csv",
}


@pytest.fixture(scope="module")
def corpus_formats() -> FormatRegistry:
    return shipped_formats()


@pytest.mark.parametrize("sample", samples(), ids=lambda sample: sample.name)
def test_recognize_each_instrument_file(
    sample: Sample, corpus_formats: FormatRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "file_formats", lambda: corpus_formats)
    with repo_file(sample.path).open("rb") as stream:
        prefix = BytesSource(stream.read(corpus_formats.signature_bytes))
    expected = EXPECTED_MEDIA[sample.format]
    assert _recognize(sample.name, "application/octet-stream", prefix) == expected
    assert _recognize(sample.name, "image/x-panasonic-rw", prefix) == expected
    if sample.format in {"Xcalibur RAW", "CZI", "ND2"}:
        assert _recognize("download", "image/x-panasonic-rw", prefix) == expected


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

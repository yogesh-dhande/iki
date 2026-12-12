"""Generate a type-checker module from a checked action's effective input projection."""

from __future__ import annotations

import runpy
from pathlib import Path
from typing import get_args, get_origin, get_type_hints

import pytest

from iki_cli.main import main

PLUGIN = """\
apiVersion: iki/v1
kind: Plugin
name: acme/test
version: 1.0.0
iki: ">=0.1"
dependencies:
  acme/measurements:
    types: { Source: ">=1" }
settings:
  unit_name: { type: string, default: mg }
  instrument: { type: string, required: false }
  comment: { type: text, required: false }
"""
DEPENDENCY = """\
apiVersion: iki/v1
kind: Plugin
name: acme/measurements
version: 1.0.0
iki: ">=0.1"
"""
SOURCE = """\
apiVersion: iki/v1
kind: EntityType
name: Source
abstract: true
schema_version: 1
fields:
  inherited: { type: string, required: true }
  hidden: { type: string }
"""
SAMPLE = """\
apiVersion: iki/v1
kind: EntityType
name: Sample
extends: acme/measurements.Source
schema_version: 1
hrid: { prefix: SAMP }
fields:
  source: { type: ref, to: Sample }
  readings:
    type: list
    items:
      type: row
      fields:
        observed: { type: date }
        mass: { type: quantity, unit: mg }
"""
ACTION = """\
apiVersion: iki/v1
kind: Action
name: read_sample
inputs:
  sample: { type: Sample, reads: [inherited, readings], include: [source] }
params:
  method: { type: enum, values: [direct, estimated], required: true }
  multiplier: { type: float, default: 1.0 }
  report: { type: file }
requires_settings: [instrument]
artifacts: { keep: [reading.csv] }
runs_on: { tier: backend, environment: tools }
command: [python, ./read.py]
"""
ENVIRONMENT = """\
apiVersion: iki/v1
kind: Environment
name: tools
tiers: [backend]
python: { version: "3.12", requirements: requirements.txt }
"""


@pytest.fixture
def sources(tmp_path: Path) -> tuple[Path, Path]:
    plugin, provider = tmp_path / "plugin", tmp_path / "provider"
    files = {
        plugin / "plugin.yaml": PLUGIN,
        plugin / "types/sample.yaml": SAMPLE,
        plugin / "actions/read.yaml": ACTION,
        plugin / "environments/tools.yaml": ENVIRONMENT,
        plugin / "read.py": "",
        plugin / "requirements.txt": "",
        provider / "plugin.yaml": DEPENDENCY,
        provider / "types/source.yaml": SOURCE,
    }
    for path, contents in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    return plugin, provider


def test_stubs_use_the_checked_projection_and_distinguish_missing_keys(
    sources: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plugin, provider = sources
    command = ["plugin", "stubs", "read_sample", str(plugin), "--with", str(provider)]
    stub = tmp_path / "read_sample_types.pyi"
    assert main([*command, "--output", str(stub)]) == 0, capsys.readouterr().err
    assert main(command) == 0, capsys.readouterr().err
    assert capsys.readouterr().out == stub.read_text()

    shapes = runpy.run_path(str(stub))
    sample = shapes["Input_sample_Values"]
    row = shapes["Input_sample_Values_readings_Row"]
    projected = get_type_hints(sample)
    assert projected.keys() == {"inherited", "readings", "source"}
    assert projected["inherited"] == projected["source"] == str | None
    readings, absent = get_args(projected["readings"])
    assert get_origin(readings) is list and get_args(readings) == (row,)
    assert absent is type(None)
    assert sample.__optional_keys__ == {"inherited", "readings", "source"}
    assert get_type_hints(row) == {"mass": float | None, "observed": str | None}
    assert row.__required_keys__ == {"mass", "observed"}
    assert shapes["Params"].__required_keys__ == {"method", "multiplier"}
    assert shapes["Params"].__optional_keys__ == {"report"}
    assert get_type_hints(shapes["Params"])["report"] is str
    assert shapes["Settings"].__required_keys__ == {"instrument", "unit_name"}
    assert shapes["Settings"].__optional_keys__ == {"comment"}


def test_an_unknown_action_leaves_an_existing_stub_intact(
    sources: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plugin, provider = sources
    stub = tmp_path / "existing.pyi"
    stub.write_text("existing\n")
    assert (
        main(["plugin", "stubs", "missing", str(plugin), "--with", str(provider), "-o", str(stub)])
        == 1
    )
    assert "has no action 'missing'" in capsys.readouterr().err
    assert stub.read_text() == "existing\n"

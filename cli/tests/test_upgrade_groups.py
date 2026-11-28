"""An upgrade's schema versions for field groups (ADR 0313): a group's change is each
including type's, so both go up."""

import textwrap
from pathlib import Path

from iki_cli.upgrade_test import _unversioned
from iki_spec.model import Plugin
from iki_spec.validate import load_plugin

PLUGIN = """\
apiVersion: iki/v1
kind: Plugin
name: acme/qc
version: 0.1.0
iki: ">=0.1"
"""


def plugin(root: Path, *, group: int, unit: str, measurement: int = 1) -> Plugin:
    (root / "groups").mkdir(parents=True)
    (root / "types").mkdir()
    (root / "plugin.yaml").write_text(PLUGIN)
    (root / "groups" / "assay.yaml").write_text(
        textwrap.dedent(f"""\
        apiVersion: iki/v1
        kind: FieldGroup
        name: Assay
        schema_version: {group}
        fields:
          test: {{ type: string, required: true, max_length: 120 }}
          unit: {{ type: string, max_length: {unit} }}
        """)
    )
    (root / "types" / "measurement.yaml").write_text(
        textwrap.dedent(f"""\
        apiVersion: iki/v1
        kind: EntityType
        name: Measurement
        schema_version: {measurement}
        hrid: {{ prefix: MSR }}
        includes: [Assay]
        fields:
          value: {{ type: float }}
        """)
    )
    result = load_plugin(root)
    assert result.plugin is not None, [p.message for p in result.problems]
    return result.plugin


def test_a_groups_change_needs_its_version_and_each_includers(tmp_path: Path) -> None:
    before = plugin(tmp_path / "before", group=1, unit="40")
    unchanged = plugin(tmp_path / "same", group=1, unit="40")
    assert _unversioned(before, unchanged) == []
    longer = plugin(tmp_path / "longer", group=1, unit="80")
    found = _unversioned(before, longer)
    assert any(
        p.startswith("acme/qc.Measurement changed (changed unit's max_length)") for p in found
    )
    assert any(p.startswith("The field group acme/qc.Assay changed") for p in found)
    versioned = plugin(tmp_path / "versioned", group=2, unit="80", measurement=2)
    assert _unversioned(before, versioned) == []

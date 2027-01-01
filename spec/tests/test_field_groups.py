"""Field groups (ADR 0313): a type or a row includes a group's fields as its own."""

import shutil
import textwrap
from pathlib import Path

from iki_spec.effective import effective_from_dict, effective_to_dict, resolve_one
from iki_spec.model import BUILTIN_TYPES, plugin_from_dict, plugin_to_dict
from iki_spec.validate import Result, load_plugin

PLUGIN = """\
apiVersion: iki/v1
kind: Plugin
name: acme/qc
version: 0.1.0
iki: ">=0.1"
"""

ASSAY = """\
apiVersion: iki/v1
kind: FieldGroup
name: Assay
schema_version: 2
fields:
  test: { type: string, required: true, max_length: 120 }
  kind: { type: enum, values: [numeric, conforms], default: numeric, required: true }
  unit: { type: string, max_length: 40 }
"""

READING = """\
apiVersion: iki/v1
kind: FieldGroup
name: Reading
label: Reading
schema_version: 1
includes: [Assay]
fields:
  value: { type: float }
  result: { type: enum, values: [conforms, does_not_conform] }
rules:
  typed:
    check: 'record.kind == "conforms" ? record.value == null : record.result == null'
    message: A numeric test has a value; a conforming one says whether it conforms.
"""

MEASUREMENT = """\
apiVersion: iki/v1
kind: EntityType
name: Measurement
schema_version: 1
hrid: { prefix: MSR }
includes:
  - group: Reading
    immutable: [test, kind, unit]
    refines:
      test: { label: Attribute, indexed: true }
      result: { values: [conforms] }
fields:
  pulled_on: { type: date, required: true }
rules:
  dated:
    check: record.pulled_on != null
    message: Say when it was pulled.
"""

PROTOCOL = """\
apiVersion: iki/v1
kind: EntityType
name: Protocol
schema_version: 1
hrid: { prefix: PRO }
fields:
  tests:
    type: list
    items: { type: row, includes: [Assay], fields: { replicates: { type: int, min: 1 } } }
"""


def make(
    tmp_path: Path, files: dict[str, str], *, plugin: str = PLUGIN, with_: tuple[Path, ...] = ()
) -> Result:
    root = tmp_path / "acme"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    (root / "plugin.yaml").write_text(plugin)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(textwrap.dedent(text))
    return load_plugin(root, dependencies=with_)


def codes(result: Result) -> list[str]:
    return [p.code for p in result.problems]


def lab(tmp_path: Path, **overrides: str) -> Result:
    files = {
        "groups/assay.yaml": ASSAY,
        "groups/reading.yaml": READING,
        "types/measurement.yaml": MEASUREMENT,
        "types/protocol.yaml": PROTOCOL,
    }
    files.update(overrides)
    return make(tmp_path, files)


def test_a_type_has_its_groups_fields_first_as_its_own(tmp_path: Path) -> None:
    result = lab(tmp_path)
    assert result.ok, [(p.code, p.message) for p in result.problems]
    assert result.plugin is not None
    t = result.plugin.types["acme/qc.Measurement"]
    # The innermost group's first, then the group's own, then the type's.
    assert list(t.fields) == ["test", "kind", "unit", "value", "result", "pulled_on"]
    assert t.fields["test"].group == "acme/qc.Assay"
    assert t.fields["value"].group == "acme/qc.Reading"
    assert t.fields["pulled_on"].group is None
    assert t.includes == {"acme/qc.Assay": 2, "acme/qc.Reading": 1}
    # Its rules are the group's and its own.
    assert list(t.rules) == ["typed", "dated"]
    assert t.rules["typed"].reads  # checked against the type's fields


def test_an_include_narrows_what_the_type_takes(tmp_path: Path) -> None:
    result = lab(tmp_path)
    assert result.plugin is not None
    f = result.plugin.types["acme/qc.Measurement"].fields
    assert f["test"].immutable and f["kind"].immutable and not f["value"].immutable
    assert f["test"].label == "Attribute" and f["test"].indexed
    assert f["result"].values == ("conforms",)
    computed = MEASUREMENT.replace("immutable: [test, kind, unit]", "set_by_runs: true")
    result = lab(tmp_path, **{"types/measurement.yaml": computed})
    assert result.ok, codes(result)
    assert result.plugin is not None
    f = result.plugin.types["acme/qc.Measurement"].fields
    # Set by the type's actions, so no person gives them at create.
    assert all(f[n].computed and not f[n].required for n in ("test", "kind", "value"))

    for value in ("true", "[value]"):
        invalid = computed.replace("set_by_runs: true", f"computed: {value}")
        result = lab(tmp_path, **{"types/measurement.yaml": invalid})
        (error,) = [p for p in result.errors if p.code == "legacy-source-spelling"]
        assert error.path[-1] == "computed"
        assert error.hint and "set_by_runs:" in error.hint


def test_a_row_has_its_groups_fields_before_its_own(tmp_path: Path) -> None:
    result = lab(tmp_path)
    assert result.plugin is not None
    t = result.plugin.types["acme/qc.Protocol"]
    rows = t.fields["tests"].items
    assert rows is not None
    assert list(rows.fields) == ["test", "kind", "unit", "replicates"]
    assert rows.fields["unit"].group == "acme/qc.Assay"
    # A row's groups aren't the type's: a protocol isn't an assay.
    assert t.includes == {}


def test_a_subtype_has_its_ancestors_groups(tmp_path: Path) -> None:
    stability = """\
    apiVersion: iki/v1
    kind: EntityType
    name: StabilityMeasurement
    schema_version: 1
    extends: Measurement
    hrid: { prefix: STM }
    fields:
      time_point: { type: string, max_length: 24 }
    """
    measurement = MEASUREMENT.replace("hrid: { prefix: MSR }", "abstract: true")
    result = lab(
        tmp_path,
        **{"types/measurement.yaml": measurement, "types/stability.yaml": stability},
    )
    assert result.ok, codes(result)
    assert result.plugin is not None
    types = {**BUILTIN_TYPES, **result.plugin.types}
    declared = resolve_one(types, "acme/qc.StabilityMeasurement")
    assert declared.includes == {"acme/qc.Assay": 2, "acme/qc.Reading": 1}
    assert declared.sources["includes.acme/qc.Reading"] == "acme/qc.Measurement"
    assert declared.fields["value"].group == "acme/qc.Reading"
    assert declared.declared_by("value") == "acme/qc.Measurement"
    assert effective_from_dict(declared.name, effective_to_dict(declared)) == declared


def test_it_survives_the_manifest(tmp_path: Path) -> None:
    result = lab(tmp_path)
    assert result.plugin is not None
    data = plugin_to_dict(result.plugin)
    assert set(data["groups"]) == {"acme/qc.Assay", "acme/qc.Reading"}
    assert plugin_from_dict(data) == result.plugin


def test_names_collide_once(tmp_path: Path) -> None:
    taken = MEASUREMENT.replace(
        "pulled_on: { type: date, required: true }",
        "pulled_on: { type: date, required: true }\n  value: { type: float }",
    )
    assert "include-collision" in codes(lab(tmp_path, **{"types/measurement.yaml": taken}))
    twice = READING.replace(
        "value: { type: float }", "value: { type: float }\n  unit: { type: string }"
    )
    assert "include-collision" in codes(lab(tmp_path, **{"groups/reading.yaml": twice}))
    rule = MEASUREMENT.replace("  dated:", "  typed:")
    assert "include-collision" in codes(lab(tmp_path, **{"types/measurement.yaml": rule}))
    named = ASSAY.replace("name: Assay", "name: Protocol")
    named_reading = READING.replace("includes: [Assay]", "includes: [Protocol]")
    protocol_row = PROTOCOL.replace("includes: [Assay]", "includes: [Protocol]")
    result = lab(
        tmp_path,
        **{
            "groups/assay.yaml": named,
            "groups/reading.yaml": named_reading,
            "types/protocol.yaml": protocol_row,
        },
    )
    assert "group-name-taken" in codes(result)


def test_what_an_include_cant_say(tmp_path: Path) -> None:
    unknown = MEASUREMENT.replace("group: Reading", "group: Readings")
    assert "unknown-group" in codes(lab(tmp_path, **{"types/measurement.yaml": unknown}))
    field = MEASUREMENT.replace("immutable: [test, kind, unit]", "immutable: [test, kind, units]")
    assert "include-unknown-field" in codes(lab(tmp_path, **{"types/measurement.yaml": field}))
    wider = MEASUREMENT.replace("values: [conforms]", "values: [conforms, maybe]")
    assert "refines-wider" in codes(lab(tmp_path, **{"types/measurement.yaml": wider}))
    required = MEASUREMENT.replace("immutable: [test, kind, unit]", "set_by_runs: [value]").replace(
        "result: { values: [conforms] }", "value: { required: true }"
    )
    assert "refines-computed" in codes(lab(tmp_path, **{"types/measurement.yaml": required}))
    looped = ASSAY.replace("fields:", "includes: [Reading]\nfields:")
    assert "include-cycle" in codes(lab(tmp_path, **{"groups/assay.yaml": looped}))


def test_a_row_includes_only_what_a_row_can_have(tmp_path: Path) -> None:
    ruled = PROTOCOL.replace("includes: [Assay]", "includes: [Reading]")
    assert "group-rules-in-row" in codes(lab(tmp_path, **{"types/protocol.yaml": ruled}))
    stated = ASSAY.replace(
        "unit: { type: string, max_length: 40 }",
        "unit: { type: string, max_length: 40 }\n"
        "  notes: { type: list, items: { type: string, max_length: 80 } }",
    )
    assert "group-not-a-row" in codes(lab(tmp_path, **{"groups/assay.yaml": stated}))
    flagged = PROTOCOL.replace("includes: [Assay]", "includes: [{ group: Assay, immutable: true }]")
    assert "include-row-flag" in codes(lab(tmp_path, **{"types/protocol.yaml": flagged}))


def test_a_groups_rules_are_checked_where_its_declared(tmp_path: Path) -> None:
    """A mistake in a group's rule is found in its own plugin, which may include it
    nowhere."""
    typo = READING.replace("record.value == null :", "record.valeu == null :")
    result = make(tmp_path, {"groups/assay.yaml": ASSAY, "groups/reading.yaml": typo})
    problem = next(p for p in result.errors if p.file == "groups/reading.yaml")
    assert "valeu" in problem.message


def test_a_dependencys_group_is_pinned_to_its_tables_version(tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "groups").mkdir()
    (library / "plugin.yaml").write_text(PLUGIN.replace("acme/qc", "acme/testing"))
    (library / "groups" / "assay.yaml").write_text(ASSAY)
    (library / "groups" / "reading.yaml").write_text(READING)
    measurement = MEASUREMENT.replace("group: Reading", "group: acme/testing.Reading")

    def uses(dependency: str) -> list[str]:
        plugin = PLUGIN + f"dependencies:\n  acme/testing: {dependency}\n"
        result = make(
            tmp_path,
            {"types/measurement.yaml": measurement},
            plugin=plugin,
            with_=(library,),
        )
        return codes(result)

    assert uses("{ groups: { Reading: 1 } }") == []
    assert "group-unpinned" in uses("{}")
    # Another version's fields aren't its tables' columns.
    assert "group-version" in uses("{ groups: { Reading: 2 } }")
    assert "unknown-group" in uses("{ groups: { Reading: 1, Readings: 1 } }")
    result = make(tmp_path, {"types/measurement.yaml": measurement}, with_=(library,))
    assert "undeclared-dependency" in codes(result)

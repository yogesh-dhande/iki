"""The shipped rules check citations and the evidence an action supplies at save time."""

from pathlib import Path

import pytest

from iki_spec import builtin, rules, validate
from iki_spec.first_party_dependencies import dependency_closures
from iki_spec.model import EntityType, Plugin

pytestmark = pytest.mark.wasm


def accepts(entity: EntityType, name: str, field: str, **values: str | None) -> bool:
    rule = entity.rules[name]
    assert rule.fields == (field,)
    assert rule.check is not None
    variables = rules.rule_variables(rules.record_schema(entity.label, entity.fields, None))
    ((outcome,),) = rules.evaluate(variables, [(rule.check, rules.CONDITION)], [{"record": values}])
    assert outcome.error is None
    assert isinstance(outcome.value, bool)
    return outcome.value


@pytest.mark.parametrize(
    ("name", "missing", "given"),
    [
        ("outside_protocol_revision", "protocol_revision", "protocol_id"),
        ("outside_protocol_identifier", "protocol_id", "protocol_revision"),
        ("outside_entry_revision", "eln_revision", "eln_id"),
        ("outside_entry_revision", "eln_revision", "eln_url"),
        ("outside_entry_identifier", "eln_id", "eln_revision"),
    ],
)
def test_outside_citations_are_optional_pairs(name: str, missing: str, given: str) -> None:
    entry = builtin.shipped_core().types["iki/core.NotebookEntry"]
    values: dict[str, str | None] = dict.fromkeys(entry.rules[name].reads)
    assert accepts(entry, name, missing, **values)
    values[given] = "given"
    assert not accepts(entry, name, missing, **values)
    values[missing] = "also given"
    assert accepts(entry, name, missing, **values)


@pytest.fixture(scope="module")
def plates() -> Plugin:
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    path = plugins / "plate_assays"
    result = validate.load_plugin(path, dependencies=dependency_closures(plugins, path)[path])
    assert result.plugin is not None, result.errors
    return result.plugin


@pytest.mark.parametrize(
    ("kind", "name", "key", "value"),
    [
        ("WellMeasurement", "committed_readout", "readout", "absorbance"),
        ("PlateRead", "committed_read", "import_key", "export-1"),
        ("AssayResult", "fit_method", "fit_version", "4PL-OLS/1"),
    ],
)
def test_plate_outputs_need_the_actions_key(
    plates: Plugin, kind: str, name: str, key: str, value: str
) -> None:
    entity = plates.types[f"iki/plate_assays.{kind}"]
    assert entity.fields[key].set_by_runs
    assert not accepts(entity, name, key, **{key: None})
    assert accepts(entity, name, key, **{key: value})


def test_new_notebook_flows_leave_citations_to_the_entry() -> None:
    core = builtin.shipped_core()
    pinned = core.procedures["iki/core.notebook_review@4"]
    current = core.procedures["iki/core.notebook_review@5"]
    assert current.flows.keys() == pinned.flows.keys()
    for name, flow in pinned.flows.items():
        assert flow.guards[0].guard.name == "exact_citations"
        assert current.flows[name].guards == flow.guards[1:]

"""A specification's criteria, a release test and a stability measurement are a number
or a result that conforms to a requirement (ICH Q6A §3.2.1), and each says which."""

from typing import Any

import pytest
from first_party_dependencies import FIRST_PARTY, PLUGINS

from iki_spec import rules
from iki_spec.model import EntityType
from iki_spec.validate import load_plugin

QC = PLUGINS / "qc_release"
SPECIFICATIONS = PLUGINS / "qc"
STABILITY = PLUGINS / "stability"
#: A criterion row as it's saved: every field, empty ones null.
ROW: dict[str, Any] = dict.fromkeys(
    [
        "test",
        "method",
        "kind",
        "unit",
        "lower",
        "upper",
        "rounding",
        "acceptance",
        "procedure",
        "procedure_revision",
        "source",
    ]
)
NUMBER = ROW | {"test": "Assay", "method": "Titration", "kind": "numeric", "unit": "%"}
NUMBER |= {"lower": "99.0", "rounding": "limit_places"}
IDENTITY = ROW | {
    "test": "Identification A",
    "method": "USP <191>",
    "kind": "conforms",
    "acceptance": "Meets the requirements",
}


def spec(directory: Any, name: str) -> EntityType:
    plugin = load_plugin(directory, dependencies=list(FIRST_PARTY[directory])).plugin
    assert plugin is not None
    return plugin.types[name]


def outcomes(
    entity_type: EntityType, check: str, records: list[dict[str, Any]]
) -> list[bool | None]:
    variables = rules.rule_variables(
        rules.record_schema(entity_type.label, entity_type.fields, None)
    )
    rows = rules.evaluate(variables, [(check, rules.CONDITION)], [{"record": r} for r in records])
    return [row[0].value for row in rows]


def test_a_criterion_is_a_number_with_limits_or_a_requirement() -> None:
    version = spec(SPECIFICATIONS, "iki/qc.SpecificationVersion")
    check = version.rules["typed_criteria"].check
    assert check is not None
    cases = [
        ([NUMBER, IDENTITY], True),
        ([NUMBER | {"unit": None}], False),
        ([IDENTITY | {"upper": "1"}], False),
        ([IDENTITY | {"unit": "%"}], False),
        ([NUMBER | {"acceptance": "Clear"}], False),
    ]
    assert outcomes(version, check, [{"criteria": c} for c, _ in cases]) == [ok for _, ok in cases]


def test_approval_needs_each_criterions_limit_or_requirement() -> None:
    version = spec(SPECIFICATIONS, "iki/qc.SpecificationVersion")
    approval = version.fields["approval"]
    guard = approval.states["approved"].guards["documented"]
    states = {n: f for n, f in version.fields.items() if f.type == "state"}
    variables = rules.guard_variables(
        rules.record_schema(version.label, version.fields, None), states, [], approval
    )
    cases = [
        ([NUMBER, IDENTITY], True),
        ([IDENTITY | {"acceptance": None}], False),
        ([NUMBER | {"lower": None}], False),
    ]
    contexts = [
        {"record": {"criteria": c}, "state": {"from": "draft", "to": "approved"}} for c, _ in cases
    ]
    rows = rules.evaluate(variables, [(guard.check, rules.CONDITION)], contexts)
    assert [row[0].value for row in rows] == [ok for _, ok in cases]


@pytest.mark.parametrize(
    ("values", "ok"),
    [
        (
            {
                "kind": "numeric",
                "unit": "%",
                "value": 99.46,
                "reported": "99.5",
                "rounding": "limit_places",
                "lower": "99.0",
            },
            True,
        ),
        ({"kind": "numeric", "unit": "%", "lower": "99.0"}, False),
        # The reportable value its limits were compared with is kept beside the measured one.
        ({"kind": "numeric", "unit": "%", "value": 99.46, "lower": "99.0"}, False),
        ({"kind": "conforms", "result": "conforms", "acceptance": "Meets the requirements"}, True),
        ({"kind": "conforms", "acceptance": "Meets the requirements"}, False),
        ({"kind": "conforms", "result": "conforms", "acceptance": "Meets", "value": 1}, False),
    ],
)
def test_a_release_test_keeps_its_kind_of_result(values: dict[str, Any], ok: bool) -> None:
    test = spec(QC, "iki/qc_release.ReleaseTest")
    origin = dict.fromkeys(test.fields) | {
        "case": "c",
        "lot": "l",
        "sequence": 1,
        "test": "A",
        "method": "M",
        "outcome": "pass",
        "observed_by": "p",
    }
    # Its own rule, and the rule of iki/qc's TestResult, which it includes.
    assert all_hold(test, ["recorded_observation", "typed_result"], origin | values) == ok


def all_hold(entity_type: EntityType, names: list[str], record: dict[str, Any]) -> bool:
    checks = [entity_type.rules[name].check for name in names]
    assert all(checks)
    return all(outcomes(entity_type, check or "", [record]) == [True] for check in checks)


@pytest.mark.parametrize(
    ("values", "ok"),
    [
        ({"kind": "numeric", "unit": "mg/mL", "value": 4.9}, True),
        ({"kind": "numeric", "unit": "mg/mL"}, False),
        ({"kind": "numeric", "value": 4.9}, False),
        ({"kind": "numeric", "unit": "mg/mL", "value": 4.9, "result": "conforms"}, False),
        ({"kind": "conforms", "result": "does_not_conform"}, True),
        ({"kind": "conforms"}, False),
        ({"kind": "conforms", "result": "conforms", "value": 1.0}, False),
    ],
)
def test_a_stability_measurement_has_its_tests_kind_of_result(
    values: dict[str, Any], ok: bool
) -> None:
    measurement = spec(STABILITY, "iki/stability.Measurement")
    record = dict.fromkeys(measurement.fields) | {"test": "Assay", "method": "M"} | values
    assert all_hold(measurement, ["recorded_result", "typed_result"], record) == ok


@pytest.mark.parametrize(
    ("lower", "upper", "rounding", "ordered", "same_place"),
    [
        ("98.0", "102.0", "limit_places", True, True),
        ("99.0", "100.5", "limit_places", True, True),
        ("-0.5", "0.5", "limit_places", True, True),
        ("-12.25", "-0.75", "limit_places", True, True),
        ("0.020", "0.10", "limit_places", True, False),
        ("98", "102.0", "limit_places", True, False),
        ("-0.5", "1", "limit_places", True, False),
        # Compared unrounded, nothing is rounded to either limit's place.
        ("98", "102.0", "unrounded", True, True),
        # As numbers, not as text: "100.5" sorts before "99.0".
        ("99.0", "100.5", "limit_places", True, True),
        ("100.5", "99.0", "limit_places", False, True),
        ("5", None, "limit_places", True, True),
    ],
)
def test_a_ranges_limits_are_ordered_and_stated_to_one_place(
    lower: str, upper: str | None, rounding: str, ordered: bool, same_place: bool
) -> None:
    version = spec(SPECIFICATIONS, "iki/qc.SpecificationVersion")
    row = NUMBER | {"lower": lower, "upper": upper, "rounding": rounding}
    found = [
        outcomes(version, version.rules[name].check or "", [{"criteria": [row]}])[0]
        for name in ("ordered_limits", "stated_places")
    ]
    assert found == [ordered, same_place]


#: A mAb drug substance's shelf-life criteria (ICH Q6B), as SPEC-DS-0107 rev 2 states them.
PURITY = {"kind": "numeric", "unit": "%", "lower": "95.0", "rounding": "limit_places"}
POTENCY = {"kind": "numeric", "unit": "%", "lower": "70", "upper": "130"}
APPEARANCE = {"kind": "conforms", "acceptance": "Clear to slightly opalescent"}


@pytest.mark.parametrize(
    ("values", "ok"),
    [
        # 94.96% is reported as 95.0, at its limit: a pass, and only a pass.
        (PURITY | {"value": 94.96, "reported": "95.0", "outcome": "pass"}, True),
        (PURITY | {"value": 94.96, "reported": "95.0", "outcome": "oos"}, False),
        # 94.62% is reported as 94.6, below it: out of specification, and only that.
        (PURITY | {"value": 94.62, "reported": "94.6", "outcome": "oos"}, True),
        (PURITY | {"value": 94.62, "reported": "94.6", "outcome": "pass"}, False),
        (POTENCY | {"value": 134.6, "reported": "135", "outcome": "oos"}, True),
        (POTENCY | {"value": 129.6, "reported": "130", "outcome": "pass"}, True),
        (POTENCY | {"value": 134.6, "reported": "135", "outcome": "pass"}, False),
        # An outcome needs the reportable value it was decided on, and limits to decide it.
        (PURITY | {"value": 98.62, "outcome": "pass"}, False),
        (
            {"kind": "numeric", "unit": "%", "value": 98.6, "reported": "98.6", "outcome": "pass"},
            False,
        ),
        (APPEARANCE | {"result": "does_not_conform", "outcome": "oos"}, True),
        (APPEARANCE | {"result": "does_not_conform", "outcome": "pass"}, False),
        (APPEARANCE | {"result": "conforms", "outcome": "oos"}, False),
        # A result without an outcome, such as a research study's, says nothing.
        ({"kind": "numeric", "unit": "%", "value": 98.62}, True),
    ],
)
@pytest.mark.parametrize(
    ("directory", "name"),
    [(QC, "iki/qc_release.ReleaseTest"), (STABILITY, "iki/stability.Measurement")],
)
def test_a_results_outcome_agrees_with_its_limits(
    directory: Any, name: str, values: dict[str, Any], ok: bool
) -> None:
    """iki/qc's TestResult rule, on each type that includes it (ADR 0319)."""
    entity_type = spec(directory, name)
    record = dict.fromkeys(entity_type.fields) | {"test": "Purity (SEC)", "method": "M"} | values
    assert all_hold(entity_type, ["outcome_agrees"], record) == ok

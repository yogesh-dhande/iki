"""The three procedures for a bank check and the results each test accepts."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from first_party_dependencies import FIRST_PARTY, PLUGINS

from iki_spec import procedures, rules
from iki_spec.builtin import shipped_core
from iki_spec.model import EntityType, Field, Plugin, ReviewProcedure
from iki_spec.validate import load_plugin

PLUGIN = PLUGINS / "cell_lines"
NAME = "iki/cell_lines"
PROCEDURE = f"{NAME}.cell_check_review@1"
BINDING = {
    role: f"{NAME}.{role}" for role in ("recorder", "research_signer", "analyst", "reviewer", "qa")
}


@pytest.fixture(scope="module")
def cell_lines() -> Plugin:
    loaded = load_plugin(PLUGIN, dependencies=FIRST_PARTY[PLUGIN])
    assert loaded.problems == []
    assert loaded.plugin is not None
    return loaded.plugin


@pytest.fixture(scope="module")
def check_type(cell_lines: Plugin) -> EntityType:
    return cell_lines.types[f"{NAME}.CellCheck"]


@pytest.fixture(scope="module")
def cell_procedure(cell_lines: Plugin) -> ReviewProcedure:
    return cell_lines.procedures[PROCEDURE]


def test_the_cell_check_starter_binds_the_plugin_roles_and_offers_its_flows(
    cell_lines: Plugin, check_type: EntityType, cell_procedure: ReviewProcedure
) -> None:
    starter = cell_lines.starters[f"{NAME}.cell_check"]
    assert starter.procedure == PROCEDURE and starter.governs == check_type.qualified_name
    assert starter.flows == ("accepted", "research", "regulated_qc")
    assert {name: slot.role for name, slot in starter.slots.items()} == BINDING
    assert check_type.review is not None
    assert not procedures.misfits(
        check_type.review, check_type.label, cell_procedure, starter.flows
    )
    core = shipped_core().procedures["iki/core.result_review@1"]
    assert procedures.misfits(check_type.review, check_type.label, core, starter.flows)


@pytest.fixture(scope="module")
def old_review() -> Field:
    path = Path(__file__).parent / "data" / "cellcheck-review-v4.yaml"
    return Field.from_manifest("review", yaml.safe_load(path.read_text())["review"], plugin=NAME)


@pytest.fixture(scope="module")
def reviews(check_type: EntityType, cell_procedure: ReviewProcedure) -> dict[str, Field]:
    assert check_type.review is not None
    return {
        flow: procedures.review_field(
            check_type.review, cell_procedure, flow, binding=BINDING, people=lambda _: None
        )
        for flow in cell_procedure.flows
    }


@dataclass(frozen=True)
class Attempt:
    flow: str
    history: tuple[str, ...]
    target: str
    actor: str
    role: str
    signatures: tuple[str, ...] | None = None
    formerly: tuple[str, ...] | None = None
    has_report: bool = True
    reason: str = ""


def permits(check_type: EntityType, review: Field, attempt: Attempt) -> tuple[str, ...] | None:
    state = review.states.get(attempt.target)
    if state is None or BINDING[attempt.role] not in state.set_by:
        return None
    if state.reason == "required" and not attempt.reason:
        return None
    people = {
        "recorded": "creator",
        "submitted": "analyst",
        "reviewed": "reviewer",
        "released": "qa",
        "signed_off": "signer",
        "accepted": "recorder",
    }
    changes = [
        {"from": previous, "to": value, "by": people[value]}
        for previous, value in zip(("", *attempt.history[:-1]), attempt.history, strict=True)
    ]
    last: dict[str, Any] = dict.fromkeys(review.states)
    last.update({change["to"]: change for change in changes})
    context = {
        "state": {"field": "review", "from": attempt.history[-1], "to": attempt.target},
        "actor": {"person": attempt.actor},
        "history": {"review": changes},
        "last": {"review": last},
        "edits": {
            "review": {
                "recorded": [
                    {"by": "editor", "fields": ["result"]},
                    {"by": "analyst", "fields": ["method"]},
                ]
            }
        },
        "record": {"report": "a-report" if attempt.has_report else None},
    }
    fields = {**check_type.fields, "review": review}
    schema = rules.record_schema(check_type.label, fields, None)
    variables = rules.guard_variables(schema, {"review": review}, BINDING.values(), review)
    guards = state.guards.values()
    (outcomes,) = rules.evaluate(variables, [(g.check, rules.CONDITION) for g in guards], [context])
    assert all(o.error is None or o.empty for o in outcomes), outcomes
    if not all(o.value for o in outcomes):
        return None
    return tuple(s.meaning for s in state.signatures)


RECORDED = ("recorded",)
SUBMITTED = (*RECORDED, "submitted")
REVIEWED = (*SUBMITTED, "reviewed")
CORRECTED = (*SUBMITTED, "recorded")
RELEASED = (*REVIEWED, "released")
SIGNED_OFF = (*RECORDED, "signed_off")
ACCEPTED = (*RECORDED, "accepted")


QC = "regulated_qc"
ACCEPT = "accepted"
RESEARCH = "research"
AUTHORSHIP = ("authorship",)
APPROVAL = ("approval",)
REVIEW = ("review",)


@pytest.mark.parametrize(
    "attempt",
    [
        Attempt(ACCEPT, RECORDED, "accepted", "recorder", "recorder", ()),
        Attempt(ACCEPT, RECORDED, "accepted", "recorder", "recorder", has_report=False),
        Attempt(ACCEPT, RECORDED, "accepted", "analyst", "analyst"),
        Attempt(QC, CORRECTED, "accepted", "recorder", "recorder"),
        Attempt(ACCEPT, ACCEPTED, "recorded", "analyst", "analyst", reason="Correct it"),
        Attempt(RESEARCH, RECORDED, "signed_off", "creator", "research_signer", APPROVAL),
        Attempt(RESEARCH, RECORDED, "signed_off", "editor", "research_signer", APPROVAL),
        Attempt(RESEARCH, RECORDED, "signed_off", "signer", "research_signer", formerly=APPROVAL),
        Attempt(RESEARCH, RECORDED, "signed_off", "creator", "analyst"),
        Attempt(QC, SUBMITTED, "reviewed", "signer", "reviewer", REVIEW),
        Attempt(QC, RECORDED, "submitted", "analyst", "analyst", AUTHORSHIP),
        Attempt(QC, RECORDED, "submitted", "other", "analyst", formerly=AUTHORSHIP),
        Attempt(QC, RECORDED, "submitted", "creator", "reviewer"),
        Attempt(QC, REVIEWED, "submitted", "analyst", "analyst"),
        Attempt(QC, CORRECTED, "submitted", "analyst", "analyst", AUTHORSHIP),
        Attempt(QC, RECORDED, "reviewed", "reviewer", "reviewer"),
        Attempt(QC, SUBMITTED, "reviewed", "creator", "reviewer"),
        Attempt(QC, SUBMITTED, "reviewed", "analyst", "reviewer"),
        Attempt(QC, SUBMITTED, "reviewed", "editor", "reviewer"),
        Attempt(QC, SUBMITTED, "reviewed", "reviewer", "recorder"),
        Attempt(QC, SUBMITTED, "reviewed", "reviewer", "reviewer", REVIEW),
        Attempt(QC, SUBMITTED, "released", "qa", "qa"),
        Attempt(QC, REVIEWED, "released", "creator", "qa"),
        Attempt(QC, REVIEWED, "released", "analyst", "qa"),
        Attempt(QC, REVIEWED, "released", "editor", "qa"),
        Attempt(QC, REVIEWED, "released", "reviewer", "qa"),
        Attempt(QC, REVIEWED, "released", "qa", "reviewer"),
        Attempt(QC, REVIEWED, "released", "qa", "qa", APPROVAL),
        Attempt(QC, SUBMITTED, "recorded", "analyst", "analyst", (), reason="Correct it"),
        Attempt(QC, REVIEWED, "recorded", "reviewer", "reviewer", (), reason="Correct it"),
        Attempt(QC, REVIEWED, "recorded", "qa", "qa", (), reason="Correct it"),
        Attempt(QC, REVIEWED, "recorded", "qa", "qa"),
        Attempt(QC, REVIEWED, "recorded", "recorder", "recorder", reason="Correct it"),
        Attempt(QC, RELEASED, "recorded", "qa", "qa", reason="Correct it"),
        Attempt(QC, CORRECTED, "signed_off", "signer", "research_signer"),
        Attempt(RESEARCH, SIGNED_OFF, "recorded", "qa", "qa", reason="Correct it"),
    ],
)
def test_cell_check_review_parity(
    check_type: EntityType,
    old_review: Field,
    reviews: dict[str, Field],
    attempt: Attempt,
) -> None:
    before = attempt.formerly if attempt.formerly is not None else attempt.signatures
    assert permits(check_type, old_review, attempt) == before
    assert permits(check_type, reviews[attempt.flow], attempt) == attempt.signatures


@pytest.fixture(scope="module")
def lab_test_type(cell_lines: Plugin) -> EntityType:
    return cell_lines.types[f"{NAME}.CellCheckTest"]


def _check_variables(check_type: EntityType, lab_test_type: EntityType) -> dict[str, Any]:
    # A rule sees one level of fields on what a check refers to: its lab test's facts.
    def refs(name: str) -> tuple[str, Any] | None:
        if name == "iki/cell_lines.CellCheckTest":
            return lab_test_type.label, lab_test_type.fields
        return None

    return rules.rule_variables(rules.record_schema(check_type.label, check_type.fields, refs))


IDENTITY = {"match", "mismatch", "inconclusive"}
CONTAMINATION = {"positive", "negative", "inconclusive"}
CONFORMANCE = {"conforms", "does_not_conform", "inconclusive"}


@pytest.mark.parametrize(
    ("kind", "family", "valid"),
    [
        ("str_authentication", None, IDENTITY),
        ("species_identity", None, IDENTITY),
        ("mycoplasma", None, CONTAMINATION),
        ("sterility", None, CONTAMINATION),
        ("viral_testing", None, CONTAMINATION),
        ("karyotype", None, CONFORMANCE),
        # The lab's own tests have the results their list option says, as the six do.
        ("other", "identity", IDENTITY),
        ("other", "contamination", CONTAMINATION),
        ("other", "conformance", CONFORMANCE),
    ],
)
def test_test_kinds_have_distinct_result_vocabularies(
    check_type: EntityType,
    lab_test_type: EntityType,
    kind: str,
    family: str | None,
    valid: set[str],
) -> None:
    rule = check_type.rules["result_for_test"]
    assert rule.check is not None
    variables = _check_variables(check_type, lab_test_type)
    choices = check_type.fields["result"].values
    lab_test = {"id": "option", "result_family": family} if family else None
    records = [
        {"record": {"kind": kind, "result": choice, "lab_test": lab_test}} for choice in choices
    ]
    results = rules.evaluate(variables, [(rule.check, rules.CONDITION)], records)
    assert all(row[0].error is None for row in results)
    assert {choice for choice, row in zip(choices, results, strict=True) if row[0].value} == valid


def test_the_lab_names_its_own_tests_from_its_list(lab_test_type: EntityType) -> None:
    """No free-text test name: a lab's test is an option of its list (ADR 0270), whose
    kind of result is fixed once it's added, as the checks recorded with it rely on it."""
    assert lab_test_type.list_spec is not None
    family = lab_test_type.fields["result_family"]
    assert family.type == "enum"
    assert family.required and family.immutable
    assert set(family.values) == {"identity", "contamination", "conformance"}
    starting = {o["code"]: o["result_family"] for o in lab_test_type.list_spec.options}
    assert starting == {
        "endotoxin": "conformance",
        "post_thaw_viability": "conformance",
        "tumorigenicity": "conformance",
    }


def test_check_has_no_free_text_test_name(check_type: EntityType) -> None:
    assert "test" not in check_type.fields
    lab_test = check_type.fields["lab_test"]
    assert lab_test.type == "ref"
    assert lab_test.to == ("iki/cell_lines.CellCheckTest",)


def test_check_date_is_between_banking_and_the_next_due_date(check_type: EntityType) -> None:
    fields = check_type.fields
    # A rule sees one level of fields on the bank it refers to.
    schema = rules.record_schema(
        check_type.label, fields, lambda _: ("Cell bank", {"banked_on": fields["checked_on"]})
    )
    checks = []
    for name in ("existing_bank", "next_check_after_test"):
        condition = check_type.rules[name].check
        assert condition is not None
        checks.append((condition, rules.CONDITION))
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    contexts = [
        {
            "record": {
                "checked_on": f"{checked}T00:00:00Z",
                "bank": {"banked_on": "2026-01-02T00:00:00Z"},
                "due_on": "2026-01-02T00:00:00Z",
            }
        }
        for checked in dates
    ]
    outcomes = rules.evaluate(rules.rule_variables(schema), checks, contexts)
    assert all(o.error is None for row in outcomes for o in row)
    assert [[o.value for o in row] for row in outcomes] == [
        [False, True],
        [True, True],
        [True, False],
    ]
    # A check without a repeat date skips the second rule.
    assert check_type.rules["next_check_after_test"].when == "record.due_on != null"


def test_another_test_is_the_labs(check_type: EntityType, lab_test_type: EntityType) -> None:
    rule = check_type.rules["lab_test_for_other"]
    assert rule.check is not None
    variables = _check_variables(check_type, lab_test_type)
    endotoxin = {"id": "option", "result_family": "conformance"}
    contexts = [
        {"record": {"kind": kind, "lab_test": lab_test}}
        for kind, lab_test in [
            ("other", endotoxin),
            ("other", None),
            ("sterility", None),
            ("sterility", endotoxin),
        ]
    ]
    outcomes = rules.evaluate(variables, [(rule.check, rules.CONDITION)], contexts)
    assert [row[0].value for row in outcomes] == [True, False, True, False]

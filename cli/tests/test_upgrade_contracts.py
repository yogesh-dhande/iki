"""Version checks follow record semantics and ignore presentation changes."""

from dataclasses import replace
from typing import Any

import pytest

from iki_cli.upgrade_test import _unversioned
from iki_spec.model import (
    Amount,
    EntityType,
    Field,
    HoldsSpec,
    Plugin,
    Refinement,
    ReviewNeeds,
    ReviewSpec,
    Rule,
    Storage,
)

TYPE = EntityType("acme/lab", "Sample", schema_version=2)


def plugin(declared: EntityType) -> Plugin:
    return Plugin(declared.plugin, "1.0.0", types={declared.qualified_name: declared})


@pytest.mark.parametrize(
    ("attribute", "before", "after"),
    [
        ("refines", {"well": Refinement(min=1)}, {"well": Refinement(min=4)}),
        (
            "rules",
            {},
            {"duplicate": Rule("duplicate", "Duplicate", "acme/lab", unique=("p", "q"))},
        ),
        (
            "review",
            ReviewSpec(),
            ReviewSpec(needs=ReviewNeeds(signed_final=True)),
        ),
        ("holds", HoldsSpec(blocks=("edit",)), HoldsSpec(blocks=("edit", "draw"))),
        ("storage", Storage(barcode="code"), Storage(barcode="code", confirm=("draw",))),
        ("amount", Amount(unit="mL"), Amount(unit="mL", concentration="strength")),
    ],
)
def test_contract_changes_require_a_version(attribute: str, before: Any, after: Any) -> None:
    deployed = plugin(replace(TYPE, **{attribute: before}))
    candidate = replace(TYPE, **{attribute: after})
    problems = _unversioned(deployed, plugin(candidate))
    assert len(problems) == 1
    assert f"{TYPE.qualified_name} changed (changed its {attribute})" in problems[0]
    assert "Increase it to 3" in problems[0]
    assert _unversioned(deployed, plugin(replace(candidate, schema_version=3))) == []


def test_presentation_does_not_require_a_version() -> None:
    rule = Rule("positive", "Positive", "acme/lab", check="record.well > 0")
    deployed = replace(
        TYPE,
        rules={rule.name: rule},
        review=ReviewSpec(),
        storage=Storage(barcode="code"),
        amount=Amount(unit="mL"),
    )
    candidate = replace(
        deployed,
        refines={"well": Refinement(label="Plate well")},
        rules={rule.name: replace(rule, label="Nonzero", message="Pick a positive well.")},
        review=ReviewSpec(label="Lab review"),
        storage=Storage(barcode="code", label="Shelf"),
        amount=Amount(unit="mL", display_unit="uL", description="Volume"),
    )
    assert _unversioned(plugin(deployed), plugin(candidate)) == []


def test_list_cells_use_the_same_field_contract_as_parameters() -> None:
    def with_cell(cell: Field) -> Plugin:
        row = Field("readings", "row", fields={cell.name: cell})
        readings = Field("readings", "list", items=row)
        return plugin(replace(TYPE, fields={readings.name: readings}))

    cell = Field("unit", "enum", values=("g", "kg"))
    shown = replace(cell, label="Unit", value_labels={"kg": "Kilogram"})
    assert _unversioned(with_cell(cell), with_cell(shown)) == []
    (problem,) = _unversioned(with_cell(cell), with_cell(replace(shown, required=True)))
    assert "changed readings's items" in problem

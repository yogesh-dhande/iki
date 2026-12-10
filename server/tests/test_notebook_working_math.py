"""The same bounded evaluator is used for preview and signing."""

import json
from itertools import product
from pathlib import Path

import pytest

from iki_server.entities.working_math import (
    CalculationError,
    Formula,
    Quantity,
    WorkingProblemKind,
    check_grammar,
    unit,
)

CORPUS = json.loads(
    (Path(__file__).resolve().parents[2] / "spec/tests/data/working-formulas.json").read_text()
)


def test_formula_grammar_matches_the_shared_contract() -> None:
    names, formulas = CORPUS["names"], CORPUS["formulas"]
    checked = check_grammar(
        [case["name"] for case in names], [case["formula"] for case in formulas]
    )
    for case, problem in zip(names, checked["names"], strict=True):
        assert (problem is None) == case["valid"], case
    for case, reading in zip(formulas, checked["formulas"], strict=True):
        assert ("formula" in reading) == case["valid"], case
        if not case["valid"]:
            with pytest.raises(CalculationError) as invalid:
                Formula.from_reading(reading)
            assert invalid.value.kind == WorkingProblemKind.BAD_FORMULA
        elif "fault" in case:
            with pytest.raises(CalculationError, match=case["fault"]):
                evaluate(case["formula"], a=(2, None), b=(3, None))
        else:
            assert (
                evaluate(case["formula"], None, a=(2, None), b=(3, None), **{"a.b": (7, None)})
                == (case["value"])
            ), case


def evaluate(text: str, target: str | None = None, **values: tuple[float, str | None]) -> float:
    def resolve(name: str, field: str | None) -> Quantity:
        amount, using = values[name if field is None else f"{name}.{field}"]
        return Quantity.of(amount, unit(using))

    return Formula.parse(text).calculate(resolve).in_unit(unit(target))


def test_units_and_named_quantities() -> None:
    assert (
        evaluate(
            "round((water + stock) * reactions, 3)",
            "mL",
            water=(0.25, "mL"),
            stock=(25, "µL"),
            reactions=(12, None),
        )
        == 3.3
    )
    assert (
        evaluate("mass / sample.weight", "mol", mass=(2, "g"), **{"sample.weight": (200, "g/mol")})
        == 0.01
    )
    with pytest.raises(CalculationError, match="different things"):
        evaluate("mass + stock", "mg", mass=(2, "mg"), stock=(25, "uL"))


def test_statistics_and_rounding() -> None:
    assert evaluate("sum(1, -2, 3)") == 2
    assert evaluate("mean(1, 2, 3)") == 2
    assert evaluate("sd(1, 2, 3)") == 1
    assert evaluate("round(2.5) + round(3.5) + round(10.125, 2)") == 16.12
    assert evaluate("round(a + b, 1)", "uL", a=(1.02, "mL"), b=(20, "uL")) == 1000


@pytest.mark.parametrize(
    "source",
    [
        "a[0]",
        "__import__('os')",
        "(lambda: 1)()",
        "[a for a in b]",
        "a.b.c",
        "1 ** 2",
        "1 // 2",
        "1 % 2",
        "0x10",
        "1_000",
        "sum(a=1)",
        "sd(1)",
        "1e999",
        "1 # hidden",
        "True",
        "1\x00",
    ],
)
def test_only_the_bounded_grammar_is_accepted(source: str) -> None:
    with pytest.raises(CalculationError):
        Formula.parse(source)


def test_checked_numeric_errors() -> None:
    with pytest.raises(CalculationError, match="divide by zero"):
        evaluate("1 / 0")
    with pytest.raises(CalculationError, match="numeric range"):
        evaluate("1e300 * 1e300")
    with pytest.raises(CalculationError, match="whole number"):
        evaluate("round(1, 1.2)")
    with pytest.raises(CalculationError, match="linear"):
        unit("Cel")


def test_volume_addition_is_deterministic_in_either_order() -> None:
    amounts = [-1_000_000, -21_376, -100, -1, 0, 1, 100, 17_998, 999_999, 1_000_000]
    for a, b in product(amounts, repeat=2):
        args = {"a": (a, "mL"), "b": (b, "uL")}
        expected = a * 1000 + b
        assert evaluate("sum(a, b)", "uL", **args) == expected
        assert evaluate("sum(b, a)", "uL", **args) == expected
        assert evaluate("sum(a, b) - a - b", "mL", **args) == 0

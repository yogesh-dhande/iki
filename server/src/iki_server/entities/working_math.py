"""Bounded arithmetic over quantities for working tables in notebook entries."""

from __future__ import annotations

import math
import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Context, Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Literal, NotRequired, Self, TypedDict, cast

from iki_spec import units, wasm

OPERATORS = {"+": operator.add, "-": operator.sub}
ONE = units.parse("1")


class WorkingProblemKind(StrEnum):
    """Stable preview problem kinds for the notebook editor."""

    NEEDS_INPUT = "needs_input"
    MISSING_RECORD_VALUE = "missing_record_value"
    BAD_FORMULA = "bad_formula"
    CALCULATION_FAULT = "calculation_fault"


class CalculationError(ValueError):
    """An invalid expression or quantity."""

    def __init__(
        self, detail: str, kind: WorkingProblemKind = WorkingProblemKind.CALCULATION_FAULT
    ) -> None:
        self.kind = kind
        super().__init__(detail)


def unit(code: str | None) -> units.Unit:
    parsed = units.parse(code.replace("µ", "u").replace("μ", "u")) if code else ONE
    if parsed.is_special:
        raise CalculationError("Use a linear UCUM unit in a working table.")
    return parsed


def bounded(value: Fraction) -> Fraction:
    if max(value.numerator.bit_length(), value.denominator.bit_length()) > 4096:
        raise CalculationError("The calculation exceeds its numeric range.")
    return value


@dataclass(frozen=True)
class Quantity:
    """A magnitude in base units and the scale for rounding in its displayed unit."""

    base: Fraction
    scale: Fraction
    dimension: tuple[int, ...]
    arbitrary: tuple[tuple[str, int], ...]

    @classmethod
    def of(cls, amount: int | float | Decimal | Fraction, using: units.Unit) -> Self:
        try:
            value = Fraction(str(amount)) if isinstance(amount, float) else Fraction(amount)
        except (ValueError, OverflowError):
            raise CalculationError("Use a finite number.") from None
        return cls(bounded(value * using.factor), using.factor, using.dimension, using.arbitrary)

    def with_base(self, value: Fraction) -> Quantity:
        return Quantity(bounded(value), self.scale, self.dimension, self.arbitrary)

    def require_compatible(self, other: Quantity) -> None:
        if (self.dimension, self.arbitrary) != (other.dimension, other.arbitrary):
            raise CalculationError("These units measure different things.")

    def combine(self, other: Quantity, *, divide: bool) -> Quantity:
        if divide and not other.base:
            raise CalculationError("Cannot divide by zero.")
        sign = -1 if divide else 1
        dimensions = tuple(
            a + sign * b for a, b in zip(self.dimension, other.dimension, strict=True)
        )
        powers = dict(self.arbitrary)
        for name, power in other.arbitrary:
            powers[name] = powers.get(name, 0) + sign * power
        return Quantity(
            bounded(self.base / other.base if divide else self.base * other.base),
            bounded(self.scale / other.scale if divide else self.scale * other.scale),
            dimensions,
            tuple(sorted((name, power) for name, power in powers.items() if power)),
        )

    def expressed(self, using: units.Unit) -> Quantity:
        self.require_compatible(Quantity.of(0, using))
        return Quantity(self.base, using.factor, self.dimension, self.arbitrary)

    def in_unit(self, using: units.Unit) -> float:
        self.require_compatible(Quantity.of(0, using))
        try:
            number = float(self.base / using.factor)
        except OverflowError:
            raise CalculationError("The result exceeds its numeric range.") from None
        if not math.isfinite(number) or (not number and self.base):
            raise CalculationError("The result exceeds its numeric range.")
        return number


class _Number(TypedDict):
    kind: Literal["number"]
    value: str


class _Name(TypedDict):
    kind: Literal["name"]
    name: str


class _Field(TypedDict):
    kind: Literal["field"]
    name: str
    field: str


class _Unary(TypedDict):
    kind: Literal["unary"]
    op: Literal["+", "-"]
    of: _Node


class _Binary(TypedDict):
    kind: Literal["binary"]
    op: Literal["+", "-", "*", "/"]
    left: _Node
    right: _Node


class _Call(TypedDict):
    kind: Literal["call"]
    name: str
    args: list[_Node]


type _Node = _Number | _Name | _Field | _Unary | _Binary | _Call


class _ParseProblem(TypedDict):
    message: str
    at: int


class _Reading(TypedDict):
    formula: NotRequired[_Node]
    problem: NotRequired[_ParseProblem]


class _Grammar(TypedDict):
    names: list[str | None]
    formulas: list[_Reading]


def check_grammar(names: Sequence[str], formulas: Sequence[str]) -> _Grammar:
    """Batch formula and name checks through the Wasm editor grammar."""
    if not (names or formulas):
        return {"names": [], "formulas": []}
    fuel = wasm.FUEL * (1 + (sum(map(len, names)) + sum(map(len, formulas))) // 1000)
    return cast("_Grammar", wasm.call("iki_working", {"names": names, "formulas": formulas}, fuel))


@dataclass(frozen=True)
class Formula:
    root: _Node

    @classmethod
    def parse(cls, text: str) -> Self:
        return cls.from_reading(check_grammar([], [text])["formulas"][0])

    @classmethod
    def from_reading(cls, reading: _Reading) -> Self:
        if "problem" in reading:
            raise CalculationError(reading["problem"]["message"], WorkingProblemKind.BAD_FORMULA)
        return cls(reading["formula"])

    def names(self) -> set[str]:
        """The names the formula uses as amounts."""

        def visit(node: _Node) -> set[str]:
            if node["kind"] == "name":
                return {node["name"]}
            if node["kind"] == "unary":
                return visit(node["of"])
            if node["kind"] == "binary":
                return visit(node["left"]) | visit(node["right"])
            if node["kind"] == "call":
                return set().union(*(visit(arg) for arg in node["args"]))
            return set()

        return visit(self.root)

    def calculate(
        self, resolve: Callable[[str, str | None], Quantity], node: _Node | None = None
    ) -> Quantity:
        node = self.root if node is None else node
        if node["kind"] == "number":
            mantissa, sep, exponent = node["value"].lower().partition("e")
            amount = Fraction(mantissa) * Fraction(10) ** (int(exponent) if sep else 0)
            return Quantity.of(amount, ONE)
        if node["kind"] == "name":
            return resolve(node["name"], None)
        if node["kind"] == "field":
            return resolve(node["name"], node["field"])
        if node["kind"] == "unary":
            value = self.calculate(resolve, node["of"])
            return value.with_base(-value.base) if node["op"] == "-" else value
        if node["kind"] == "binary":
            a, b = self.calculate(resolve, node["left"]), self.calculate(resolve, node["right"])
            op = node["op"]
            if op in ("*", "/"):
                return a.combine(b, divide=op == "/")
            a.require_compatible(b)
            return a.with_base(OPERATORS[op](a.base, b.base))
        return aggregate(node["name"], [self.calculate(resolve, arg) for arg in node["args"]])


def aggregate(name: str, values: list[Quantity]) -> Quantity:
    first, *rest = values
    if name == "round":
        places = 0
        if rest:
            digits = rest[0]
            digits.require_compatible(Quantity.of(0, ONE))
            if digits.base.denominator != 1 or abs(digits.base) > 15:
                raise CalculationError("Round takes a whole number of places between -15 and 15.")
            places = int(digits.base)
        return first.with_base(round(first.base / first.scale, places) * first.scale)
    total = first.base
    for value in rest:
        first.require_compatible(value)
        total = bounded(total + value.base)
    if name == "sum":
        return first.with_base(total)
    mean = total / len(values)
    if name == "mean":
        return first.with_base(mean)
    squared = Fraction(0)
    for value in values:
        squared = bounded(squared + bounded((value.base - mean) ** 2))
    variance = squared / (len(values) - 1)
    decimal = Context(prec=80)
    root = decimal.sqrt(decimal.divide(Decimal(variance.numerator), Decimal(variance.denominator)))
    return first.with_base(Fraction(root))

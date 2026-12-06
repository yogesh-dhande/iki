"""Bounded arithmetic over quantities for working tables in notebook entries."""

from __future__ import annotations

import ast
import math
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Context, Decimal
from fractions import Fraction
from typing import Self

from iki_spec import units

NAME = r"^[A-Za-z_][A-Za-z_0-9]{0,63}$"
NUMBER = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub}
FUNCTIONS = frozenset({"sum", "mean", "sd", "round"})
ONE = units.parse("1")


class CalculationError(ValueError):
    """An invalid expression or quantity."""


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


@dataclass(frozen=True)
class Formula:
    text: str
    root: ast.expr

    @classmethod
    def parse(cls, text: str) -> Self:
        text = text.strip()
        if len(text) > 240 or not text.isascii() or "\n" in text or "#" in text or "\\" in text:
            raise CalculationError("Use a single arithmetic expression of at most 240 characters.")
        try:
            root = ast.parse(text, mode="eval").body
        except SyntaxError:
            raise CalculationError("Enter a valid arithmetic expression.") from None
        formula = cls(text, root)
        formula.validate(root)
        return formula

    def names(self) -> set[str]:
        """The row and entry names the formula uses as amounts, not as records' fields."""
        fields = {id(node.value) for node in ast.walk(self.root) if isinstance(node, ast.Attribute)}
        calls = {id(node.func) for node in ast.walk(self.root) if isinstance(node, ast.Call)}
        return {
            node.id
            for node in ast.walk(self.root)
            if isinstance(node, ast.Name) and id(node) not in fields | calls
        }

    def validate(self, node: ast.expr) -> None:
        match node:
            case ast.Constant():
                self.literal(node)
            case ast.Name(id=name) if re.fullmatch(NAME, name):
                pass
            case ast.Attribute(value=ast.Name(id=name), attr=field) if re.fullmatch(
                NAME, name
            ) and re.fullmatch(NAME, field):
                pass
            case ast.UnaryOp(op=ast.UAdd() | ast.USub(), operand=operand):
                self.validate(operand)
            case ast.BinOp(
                left=left, op=ast.Add() | ast.Sub() | ast.Mult() | ast.Div(), right=right
            ):
                self.validate(left)
                self.validate(right)
            case ast.Call(func=ast.Name(id=name), args=args, keywords=[]) if name in FUNCTIONS:
                if (
                    not args
                    or (name == "round" and len(args) > 2)
                    or (name == "sd" and len(args) < 2)
                ):
                    raise CalculationError(f"Check the number of arguments to {name}.")
                for arg in args:
                    self.validate(arg)
            case _:
                raise CalculationError("Use numbers, names, record fields or supported arithmetic.")

    def literal(self, node: ast.Constant) -> Quantity:
        raw = ast.get_source_segment(self.text, node)
        if raw is None or not NUMBER.fullmatch(raw):
            raise CalculationError("Use a decimal number.")
        mantissa, sep, exponent = raw.lower().partition("e")
        if sep and abs(int(exponent)) > 308:
            raise CalculationError("The number exceeds its numeric range.")
        value = Fraction(mantissa) * Fraction(10) ** (int(exponent) if sep else 0)
        return Quantity.of(value, ONE)

    def calculate(
        self, resolve: Callable[[str, str | None], Quantity], node: ast.expr | None = None
    ) -> Quantity:
        match self.root if node is None else node:
            case ast.Constant() as literal:
                return self.literal(literal)
            case ast.Name(id=name):
                return resolve(name, None)
            case ast.Attribute(value=ast.Name(id=name), attr=field):
                return resolve(name, field)
            case ast.UnaryOp(op=op, operand=operand):
                value = self.calculate(resolve, operand)
                return value.with_base(-value.base) if isinstance(op, ast.USub) else value
            case ast.BinOp(left=left, op=op, right=right):
                a, b = self.calculate(resolve, left), self.calculate(resolve, right)
                if isinstance(op, (ast.Mult, ast.Div)):
                    return a.combine(b, divide=isinstance(op, ast.Div))
                a.require_compatible(b)
                return a.with_base(OPERATORS[type(op)](a.base, b.base))
            case ast.Call(func=ast.Name(id=name), args=args):
                return aggregate(name, [self.calculate(resolve, arg) for arg in args])
            case _:
                raise CalculationError("Unsupported expression.")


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

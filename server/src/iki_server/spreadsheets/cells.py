"""A sheet's cells as a type's values (ADR 0178): each column mapped to a field, how its
cells read, and what's wrong with a cell that can't be read so.

A cell becomes the JSON a create gives (``entities.prepare`` then checks it, as it
checks any create): text, a number, a truth value, a date in ISO 8601, a quantity with
its unit (``{"value": 12.5, "unit": "ug/mL"}``, which Iki converts to the field's unit),
a list, or a reference, found by the HRID or the name it gives. A problem is a
``ValueError`` saying what's wrong with the cell, for the person who'll fix it in the
workbook.

Text that reads differently by where the sheet was written is read only as the person
says it was written, never guessed (:class:`Locale`): ``1,234`` is a thousand and more
with a decimal point, and one and a bit with a decimal comma; ``03/04/2026`` is the 3rd
of April read day first, the 4th of March read month first. Until they've said, a cell
that could be either is :class:`Ambiguous`, and one that can only be one is read so
(``1,5`` has a decimal comma; ``31/12/2026`` is day first). Cells the workbook holds as
numbers or dates are never ambiguous: Excel stored them as such. A plain number in a date
column is an Excel serial date (``46023`` is 1 January 2026) only when they say so.
"""

from __future__ import annotations

import csv
import dataclasses
import datetime as dt
import io
import math
import re
import uuid
import zoneinfo
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from iki_server.spreadsheets.workbooks import Cell, text_of
from iki_spec import titles, units
from iki_spec.model import Field

__all__ = [
    "MAPPABLE",
    "Ambiguous",
    "Column",
    "Locale",
    "Reference",
    "convert",
    "header_unit_label",
    "items",
    "not_mappable",
    "quantity",
    "ucum",
    "unit_in",
    "unit_problem",
]

#: The field types a column can be mapped to.
MAPPABLE = frozenset(
    {
        "string",
        "text",
        "int",
        "float",
        "quantity",
        "bool",
        "date",
        "datetime",
        "enum",
        "ref",
        "person",
        "list",
    }
)

#: How a list's items are told apart in a cell, unless the column says otherwise.
SEPARATOR = ";"

_TRUE = frozenset({"true", "yes", "y", "1", "x", "✓"})
_FALSE = frozenset({"false", "no", "n", "0"})
_NUMBER = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")
# A number's thousands, grouped by a comma or a point: its first group has no leading zero,
# as no one writes 0,811 for 811, so 0.811 is never read as eight hundred and eleven.
_GROUPED = re.compile(r"[-+]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?")
_COMMA_GROUPED = re.compile(r"[-+]?[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?")
_QUANTITY = re.compile(r"\s*(?P<number>[-+]?[\d.,]+(?:[eE][-+]?\d+)?)\s*(?P<unit>\S.*?)?\s*")
_NUMERIC_DATE = re.compile(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})")
_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for m in names
}
_DAY_MONTH_YEAR = re.compile(r"(\d{1,2})[\s/.-]+([A-Za-z]{3,9})\.?[\s/.,-]+(\d{4})")
_MONTH_DAY_YEAR = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})")

#: How labs write units that UCUM writes otherwise, in headers and cells.
_SPELLINGS = {
    "°C": "Cel",
    "℃": "Cel",
    "degC": "Cel",
    "°F": "[degF]",
    "degF": "[degF]",
    "M": "mol/L",
    "mM": "mmol/L",
    "uM": "umol/L",
    "nM": "nmol/L",
    "pM": "pmol/L",
    "Da": "u",
    "kDa": "ku",
    "bp": "{bp}",
    "kb": "k{bp}",
    "rpm": "{rpm}",
    # A centrifuge's relative centrifugal force: 13,000 × g.
    "× g": "[g]",
    "×g": "[g]",
    "x g": "[g]",
    "xg": "[g]",
    # A molar extinction coefficient, as papers write it.
    "M-1 cm-1": "L/(mol.cm)",
    "M-1cm-1": "L/(mol.cm)",
    "M⁻¹ cm⁻¹": "L/(mol.cm)",
    "M⁻¹cm⁻¹": "L/(mol.cm)",
    "M⁻¹·cm⁻¹": "L/(mol.cm)",
    "mM-1 cm-1": "L/(mmol.cm)",
    "mM⁻¹ cm⁻¹": "L/(mmol.cm)",
}


class Ambiguous(ValueError):  # noqa: N818 - reads as "the cell is ambiguous"
    """A cell that reads two ways, by where the sheet was written: the person says which."""


#: Day 0 of Excel's serial dates (as Excel reckons them, from 1 March 1900).
EXCEL_EPOCH = dt.date(1899, 12, 30)
DECIMALS = ("point", "comma")
DATE_ORDERS = ("day_first", "month_first")


@dataclass(frozen=True)
class Locale:
    """How the sheet's text writes numbers and dates, as the person says it does: None
    until they've said, when cells that read two ways are :class:`Ambiguous`."""

    #: A number's decimal mark: ``point`` (1,234.5) or ``comma`` (1.234,5).
    decimal: str | None = None
    #: Dates written as numbers: ``day_first`` (31/12/2026) or ``month_first``.
    dates: str | None = None
    #: Plain numbers in date columns are Excel serial dates.
    serial_dates: bool = False

    @classmethod
    def of(cls, data: Mapping[str, Any] | None) -> Locale:
        data = data or {}
        return cls(data.get("decimal"), data.get("dates"), bool(data.get("serial_dates")))

    def as_json(self) -> dict[str, Any]:
        return {"decimal": self.decimal, "dates": self.dates, "serial_dates": self.serial_dates}


@dataclass(frozen=True)
class Column:
    """One of the sheet's columns, as it's mapped: which field its cells set (none, to
    ignore it), and how they read."""

    #: Its place in the sheet, from 0 for column A.
    index: int
    field: str | None = None
    #: A quantity's cells' unit, in UCUM, when they give none themselves: the field's,
    #: unless the column says otherwise.
    unit: str | None = None
    #: A list's items are separated so in a cell.
    separator: str = SEPARATOR
    #: How a date such as 03/04/2026 reads, ``day_first`` or ``month_first``, when it
    #: isn't as the sheet's :class:`Locale` says: None for the sheet's.
    dates: str | None = None
    #: A date and time's time zone, when its cells give none: an IANA name.
    time_zone: str | None = None
    #: A number's decimal mark, ``point`` (12.5) or ``comma`` (12,5), when it isn't as
    #: the sheet's: None for the sheet's.
    decimal: str | None = None
    #: Plain numbers are Excel serial dates, when it isn't as the sheet's says.
    serial_dates: bool | None = None
    #: What a cell says, for each choice it means: an enumeration's values (or a truth
    #: value's, as ``true`` and ``false``) the sheet spells its own way.
    values: Mapping[str, str] = dataclasses.field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"index": self.index, "field": self.field}
        for name, default in (
            ("unit", None),
            ("separator", SEPARATOR),
            ("dates", None),
            ("time_zone", None),
            ("decimal", None),
            ("serial_dates", None),
        ):
            value = getattr(self, name)
            if value != default:
                out[name] = value
        if self.values:
            out["values"] = dict(self.values)
        return out

    def under(self, locale: Locale) -> Column:
        """The column, reading as the sheet's locale says where it doesn't say otherwise."""
        return dataclasses.replace(
            self,
            decimal=self.decimal or locale.decimal,
            dates=self.dates or locale.dates,
            serial_dates=locale.serial_dates if self.serial_dates is None else self.serial_dates,
        )


@dataclass(frozen=True)
class Reference:
    """A cell that names a record, found once a chunk's are known: by its ID, its HRID or
    its name."""

    text: str


def not_mappable(f: Field, service: bool = False) -> str | None:
    """Why a column can't be mapped to ``f``, or None if it can."""
    if f.removed:
        return "It's been removed from the type."
    if f.computed:
        return "It's computed: only its plugin's actions set it."
    if f.type == "state":
        return "It's a state: records start in their first, and move on as people work."
    if service:
        return "It's the service's: set once a request is submitted."
    if f.type == "file":
        return "It holds a file: add files to records once they're imported."
    if f.type == "json" or f.is_rows:
        return "It holds structured data that a cell can't."
    if f.type == "list":
        assert f.items is not None  # noqa: S101 - lists always have items
        if f.items.type not in MAPPABLE or f.items.type == "list":
            return "It's a list of what a cell can't hold."
        return None
    if f.type not in MAPPABLE:
        return "A cell can't hold it."
    return None


def header_unit_label(text: str) -> str | None:
    """The bracketed input unit on a quantity column, including an unfamiliar spelling."""
    found = re.search(r"[(\[]\s*([^()\[\]]+?)\s*[)\]]\s*$", text)
    return ucum(found.group(1)) if found else None


def unit_in(text: str) -> str | None:
    """The UCUM unit a header names, in brackets, as ``Concentration (ug/mL)`` or
    ``Tm [°C]`` do, if it names one."""
    code = header_unit_label(text)
    if code is None:
        return None
    try:
        units.parse(code)
    except units.UnitError:
        return None
    return code


def unit_problem(f: Field, unit: str) -> str | None:
    """Why a quantity's cells in ``unit`` can't be ``f``'s, or None if they convert."""
    assert f.unit is not None  # noqa: S101 - quantities have units
    try:
        units.convert(1.0, ucum(unit), f.unit)
    except units.UnitError as error:
        hint = f" {error.hint}" if error.hint else ""
        return f"{error.message}{hint}"
    return None


def items(value: str, separator: str = SEPARATOR) -> list[str]:
    """A cell's list items, apart by ``separator``. An item that holds the separator, or
    starts with a double quote, is in double quotes, a quote in it doubled, as Iki's CSV
    download writes it (ADR 0175): ``"Tris; pH 8"; EDTA`` is two items. A quote elsewhere
    is part of its item, as in ``5" tube``."""
    if '"' not in value or separator == '"':
        return [part.strip() for part in value.split(separator)]
    try:
        rows = list(
            csv.reader(io.StringIO(value, newline=""), delimiter=separator, skipinitialspace=True)
        )
    except csv.Error:
        return [part.strip() for part in value.split(separator)]
    return [part.strip() for row in rows for part in row]


def convert(f: Field, column: Column, value: Cell | list[Cell]) -> Any:  # noqa: ANN401 - JSON
    """The cell's value as a create gives it to ``f``, or None for an empty cell. A
    reference is a :class:`Reference` (a list's, a list of them), found later. Raises
    ``ValueError`` with what's wrong with it."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if f.type == "list":
        assert f.items is not None  # noqa: S101 - lists always have items
        parts: Sequence[Cell]
        if isinstance(value, list):
            parts = value
        elif isinstance(value, str):
            parts = items(value, column.separator or SEPARATOR)
        else:
            parts = [text_of(value)]
        out = []
        for number, part in enumerate((p for p in parts if p is not None and p != ""), start=1):
            try:
                out.append(_one(f.items, column, part))
            except ValueError as error:
                raise ValueError(f"Its item {number}, “{part}”, {error}") from None
        return out
    if isinstance(value, list):
        raise ValueError("needs a single value.")
    return _one(f, column, value)


def _one(f: Field, column: Column, value: Cell) -> Any:  # noqa: ANN401 - JSON, by type
    kind = f.type
    if kind in ("string", "text"):
        return text_of(value).strip() if kind == "string" else text_of(value)
    if kind == "enum":
        return _choice(f, column, text_of(value).strip())
    if kind == "bool":
        return _truth(column, value)
    if kind == "int":
        number = _number(column, value)
        integer = int(number)
        if integer != number:
            raise ValueError("isn't a whole number.")
        if not -(1 << 63) <= integer < (1 << 63):
            raise ValueError("is outside the range of a whole number.")
        return integer
    if kind == "float":
        return float(_number(column, value))
    if kind == "quantity":
        return _quantity(f, column, value)
    if kind == "date":
        return _date(column, value).isoformat()
    if kind == "datetime":
        return _datetime(column, value).isoformat()
    if kind == "ref":
        text = text_of(value).strip()
        return Reference(text)
    if kind == "person":
        return text_of(value).strip()
    raise ValueError("can't be read from a cell.")


def _choice(f: Field, column: Column, text: str) -> str:
    mapped = _lookup(column.values, text)
    if mapped is not None:
        return mapped
    # As stored, or as Iki shows it (Out of specification for `oos`), in any case.
    for choice in f.values:
        if any(
            said.casefold() == text.casefold() or _plain(said) == _plain(text)
            for said in (choice, titles.value_label(f, choice))
        ):
            return choice
    labels = [titles.value_label(f, v) for v in f.values]
    shown = ", ".join(labels[:12]) + (", …" if len(labels) > 12 else "")
    raise ValueError(
        f"isn't one of its choices ({shown}): say which it means in the column's choices."
    )


def _truth(column: Column, value: Cell) -> bool:
    if isinstance(value, bool):
        return value
    text = text_of(value).strip()
    mapped = _lookup(column.values, text)
    if mapped in ("true", "false"):
        return mapped == "true"
    lowered = text.casefold()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ValueError("isn't yes or no (true, false, yes, no, y, n, 1 or 0).")


def _number(column: Column, value: Cell, *, exact: bool = False) -> float | int | Decimal:
    if isinstance(value, bool):
        raise ValueError("is a truth value, not a number.")
    if isinstance(value, int | float):
        return _finite(value, exact)
    if not isinstance(value, str):
        raise ValueError("isn't a number.")
    return _parse_number(column, value.strip(), exact=exact)


def _parse_number(column: Column, text: str, *, exact: bool = False) -> float | int | Decimal:
    cleaned = text.replace("\u2212", "-").replace(" ", "").replace("\u202f", "").replace("\xa0", "")
    point = _plain_number(_as_point(cleaned), exact=exact)
    comma = _plain_number(_as_comma(cleaned), exact=exact)
    if column.decimal is None:
        readings = {r for r in (point, comma) if r is not None}
        if len(readings) > 1:
            for reading in readings:
                _finite(reading, exact)
            raise Ambiguous(
                f"reads as {shown(point)} with a decimal point, and {shown(comma)} with a "
                "decimal comma: say which decimal mark the numbers have."
            )
        if readings:
            return _finite(readings.pop(), exact)
        raise ValueError("isn't a number.")
    number, other = (comma, point) if column.decimal == "comma" else (point, comma)
    if number is None:
        hint = (
            f" With a decimal {'point' if column.decimal == 'comma' else 'comma'} it would be "
            f"{shown(_finite(other, exact))}: check which decimal mark the numbers have."
            if other is not None
            else ""
        )
        raise ValueError(f"isn't a number with a decimal {column.decimal}.{hint}")
    return _finite(number, exact)


def _finite(number: float | int | Decimal, exact: bool) -> float | int | Decimal:
    if exact:
        return number
    try:
        if math.isfinite(number):
            return number
    except OverflowError:
        pass
    raise ValueError("is too large for a finite number.")


def _as_point(text: str) -> str:
    """``text`` as a number with a decimal point (and commas between thousands)."""
    if _GROUPED.fullmatch(text):
        text = text.replace(",", "")
    return text


def _as_comma(text: str) -> str | None:
    """``text`` as a number with a decimal comma (and points between thousands)."""
    if _COMMA_GROUPED.fullmatch(text):
        text = text.replace(".", "")
    elif "." in text and "," in text:
        return None
    return text.replace(",", ".")


def _plain_number(text: str | None, *, exact: bool) -> float | int | Decimal | None:
    if text is None or not _NUMBER.fullmatch(text):
        return None
    if exact:
        try:
            return Decimal(text)
        except InvalidOperation:
            return None
    return int(text) if re.fullmatch(r"[-+]?\d+", text) else float(text)


#: Between a number's thousands, as SI writes them (ISO 80000-1): a space, no-break, which
#: reads one way whichever mark a reader's decimals have. A comma or a point there would be
#: the very ambiguity these readings show.
THOUSANDS = "\xa0"


def shown(number: float | int | Decimal | None) -> str:
    """A number as the import says it: a decimal point, thousands apart by a space."""
    if number is None:
        return "nothing"
    if isinstance(number, Decimal):
        number = float(number)
    if isinstance(number, int) or number.is_integer():
        text = f"{int(number):,}"
    else:
        text = f"{number:,.10g}" if abs(number) >= 1000 else f"{number:.10g}"
    return text.replace(",", THOUSANDS)


def quantity(column: Column, value: Cell, unit: str, *, exact: bool = False) -> dict[str, Any]:
    """A cell's quantity, ``{"value": 2.1, "unit": "mg/mL"}``: in the unit it gives, as
    ``2.1 mg/mL`` does, or else in ``unit``; its number read as the column's locale says.
    Whether the unit converts to what it's kept in is for its reader to say. A ledger
    amount asks for its number as a string, keeping every digit of a typed decimal."""
    unit = ucum(column.unit) if column.unit else unit
    if isinstance(value, str):
        found = _QUANTITY.fullmatch(value)
        if found is not None and found.group("unit"):
            unit = ucum(found.group("unit"))
            number = _parse_number(column, found.group("number"), exact=exact)
        else:
            number = _number(column, value, exact=exact)
    else:
        number = _number(column, value, exact=exact)
    return {"value": str(number) if exact else number, "unit": unit}


def _quantity(f: Field, column: Column, value: Cell) -> dict[str, Any]:
    assert f.unit is not None  # noqa: S101 - quantities have units
    read = quantity(column, value, f.unit)
    number, unit = read["value"], read["unit"]
    problem = unit_problem(f, unit)
    if problem is not None:
        raise ValueError(f"is in a unit Iki can't convert to {f.unit}: {problem}")
    return {"value": number, "unit": unit}


def _date(column: Column, value: Cell) -> dt.date:
    if isinstance(value, dt.datetime):
        if value.time() != dt.time():
            raise ValueError("is a date and time, and the field holds a date.")
        return value.date()
    if isinstance(value, dt.date):
        return value
    serial = _serial(column, value)
    if serial is not None:
        if serial != int(serial):
            raise ValueError("is a date and time, and the field holds a date.")
        return EXCEL_EPOCH + dt.timedelta(days=int(serial))
    if not isinstance(value, str):
        raise ValueError("isn't a date.")
    text = value.strip()
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        pass
    named = _named_date(text)
    if named is not None:
        return named
    numeric = _NUMERIC_DATE.fullmatch(text)
    if numeric is not None:
        a, b, year = (int(g) for g in numeric.groups())
        order = column.dates
        if order is None:
            if a == b or (a > 12) != (b > 12):
                order = "day_first" if a > 12 or a == b else "month_first"
            else:
                raise Ambiguous(
                    f"reads as {_day(a, b, year)} day first, and {_day(b, a, year)} month first:"
                    " say which the sheet's dates are."
                )
        day, month = (a, b) if order == "day_first" else (b, a)
        try:
            return dt.date(year, month, day)
        except ValueError:
            said = "day first" if order == "day_first" else "month first"
            raise ValueError(f"isn't a date, read {said}.") from None
    raise ValueError("isn't a date: write it as 2026-03-01, 1 Mar 2026 or 01/03/2026.")


def _day(day: int, month: int, year: int) -> str:
    try:
        return dt.date(year, month, day).strftime("%-d %B %Y")
    except ValueError:
        return "no date"


def _serial(column: Column, value: Cell) -> float | None:
    """A plain number in a date column, as an Excel serial date if the person said its
    dates are (and None if it isn't a number). Raises ``ValueError`` if they didn't."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"\d{1,6}(?:\.\d+)?", text):
            return None
        number = float(text)
    elif isinstance(value, int | float):
        number = float(value)
    else:
        return None
    if not column.serial_dates:
        example = (EXCEL_EPOCH + dt.timedelta(days=int(number))).strftime("%-d %B %Y")
        raise ValueError(
            f"is a number: if the sheet's dates are Excel serial dates ({int(number)} is "
            f"{example}), say so."
            if 1 <= number <= 2_958_465
            else "is a number, not a date."
        )
    if not 1 <= number <= 2_958_465:  # 1 January 1900 to 31 December 9999
        raise ValueError("isn't an Excel serial date: they're from 1 to 2958465.")
    return number


def _named_date(text: str) -> dt.date | None:
    for pattern, order in ((_DAY_MONTH_YEAR, "dmy"), (_MONTH_DAY_YEAR, "mdy")):
        found = pattern.fullmatch(text)
        if found is None:
            continue
        first, second, year = found.groups()
        day, name = (first, second) if order == "dmy" else (second, first)
        month = _MONTHS.get(name.casefold())
        if month is None:
            return None
        try:
            return dt.date(int(year), month, int(day))
        except ValueError:
            return None
    return None


def _datetime(column: Column, value: Cell) -> dt.datetime:
    serial = _serial(column, value) if not isinstance(value, dt.date) else None
    if isinstance(value, dt.datetime):
        moment = value
    elif isinstance(value, dt.date):
        moment = dt.datetime.combine(value, dt.time())
    elif serial is not None:
        moment = dt.datetime.combine(EXCEL_EPOCH, dt.time()) + dt.timedelta(days=serial)
        moment = moment.replace(microsecond=0)
    elif isinstance(value, str):
        try:
            moment = dt.datetime.fromisoformat(value.strip())
        except ValueError:
            raise ValueError("isn't a date and time: write it as 2026-03-01T09:30.") from None
    else:
        raise ValueError("isn't a date and time.")
    if moment.tzinfo is None:
        if not column.time_zone:
            raise ValueError(
                "has no time zone: give the column's, or write it in the cell (+01:00)."
            )
        moment = _zoned(moment, column.time_zone)
    return moment


def _zoned(moment: dt.datetime, name: str) -> dt.datetime:
    """A time the clocks showed in time zone ``name``, as the instant it was. Where the clocks
    went back it names two, and where they went forward none: neither is guessed (ADR 0035).
    The cell says which with its offset, or is refused. It isn't :class:`Ambiguous`: how the
    sheet is written can't say which."""
    zone = zoneinfo.ZoneInfo(name)
    first, second = moment.replace(tzinfo=zone, fold=0), moment.replace(tzinfo=zone, fold=1)
    if first.utcoffset() == second.utcoffset():
        return first
    day = f"{moment.day} {moment:%B %Y}"
    if first.astimezone(dt.UTC).astimezone(zone).replace(tzinfo=None, fold=0) != moment:
        raise ValueError(
            f"doesn't happen in {name} on {day}: the clocks went forward. Write the time the "
            "clocks showed."
        )
    shown = moment.isoformat(timespec="minutes" if not moment.second else "auto")
    raise ValueError(
        f"happens twice in {name} on {day}, as the clocks went back. Write which with its "
        f"offset: {shown}{_offset(first)} for the first, or {shown}{_offset(second)} for the "
        "second."
    )


def _offset(moment: dt.datetime) -> str:
    """``moment``'s offset from UTC as ISO 8601 writes it: ``-07:00``."""
    offset = moment.utcoffset()
    assert offset is not None  # noqa: S101 - a zoned time
    minutes = int(offset.total_seconds()) // 60
    sign = "-" if minutes < 0 else "+"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def is_time_zone(name: str) -> bool:
    try:
        zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return False
    return True


def is_id(text: str) -> bool:
    try:
        uuid.UUID(text)
    except ValueError:
        return False
    return True


def ucum(text: str) -> str:
    cleaned = text.strip().replace("µ", "u").replace("μ", "u")
    return _SPELLINGS.get(cleaned, cleaned)


def _lookup(values: Mapping[str, str], text: str) -> str | None:
    for given, meaning in values.items():
        if given.strip().casefold() == text.casefold():
            return meaning
    return None


def _plain(text: str) -> str:
    return re.sub(r"[\s_-]+", "", text.casefold())

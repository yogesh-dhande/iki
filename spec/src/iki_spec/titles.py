"""Display titles: what an entity is called on pages, in pickers and in links.

A type's ``display.title_template`` uses ``[[ … ]]`` parts. The compiler stores
them in ``display.title`` as ``{{ … }}`` parts. Each part names
fields, ``hrid``, or quoted text, joined by ``or``. The part shows the first
of them that has a value, so ``{{ name or hrid }}`` shows the name, or the
HRID for an entity without one. A part where nothing has a value shows
nothing. Types without a title of their own use their nearest parent's, and
an entity whose title comes out blank is called by its HRID.

Values read as people write them: quantities with their unit's symbol
(``52.3 %``), yes-or-no fields as ``Yes`` and ``No``, an enum's values by their labels
(:func:`value_label`), dates as ISO 8601.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from iki_spec import units
from iki_spec.model import Field, entered_unit_field

__all__ = ["TOKEN", "fields_in", "render", "value_label", "value_labels"]

#: One token of a ``{{ … }}`` part: quoted text, a word, or anything else (an error).
TOKEN = re.compile(
    r"\s*(?:(?P<string>\"[^\"]*\"|'[^']*')|(?P<word>[A-Za-z_][A-Za-z0-9_]*)|(?P<other>\S))"
)
_PART = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
#: A value written as a name: lower case, words joined by underscores (``does_not_conform``).
_NAME = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


def value_label(f: Field, value: str) -> str:
    """How people read one of an enum's values, wherever Iki shows it: the label its type
    gives it (``value_labels``); a UCUM unit as people write it (``uL`` reads µL); a name
    with its underscores as spaces and a capital first (``does_not_conform`` reads Does not
    conform); anything else, such as ``IC50`` or ``siRNA``, as it's written."""
    if value in f.value_labels:
        return f.value_labels[value]
    if f.format == "ucum":
        return units.symbol(value)
    if _NAME.fullmatch(value):
        return value.replace("_", " ").capitalize()
    return value


def value_labels(f: Field) -> dict[str, str]:
    """An enum's values (a list of them's, for a list), each as people read it, in order."""
    enum = f.items if f.type == "list" and f.items is not None else f
    return {v: value_label(enum, v) for v in enum.values} if enum.type == "enum" else {}


def fields_in(template: str | None) -> set[str]:
    """The fields a title can render, including its fallbacks."""
    return {
        word
        for part in _PART.finditer(template or "")
        for token in TOKEN.finditer(part[1])
        if (word := token.group("word")) is not None and word not in {"or", "hrid"}
    }


def render(
    template: str | None, values: Mapping[str, Any], hrid: str, fields: Mapping[str, Field]
) -> str:
    """The title of an entity with these JSON ``values``. ``template`` was checked when the
    plugin was built, so anything it can't read shows nothing rather than failing."""
    if template is None:
        return hrid
    title = _PART.sub(lambda m: _part(m.group(1), values, hrid, fields), template)
    title = " ".join(title.split())
    return title or hrid


def _part(
    expression: str, values: Mapping[str, Any], hrid: str, fields: Mapping[str, Field]
) -> str:
    for token in TOKEN.finditer(expression):
        string, word = token.group("string"), token.group("word")
        if string is not None:
            if string[1:-1]:
                return string[1:-1]
        elif word == "hrid":
            return hrid
        elif word is not None and word != "or" and word in fields:
            shown = _value(fields[word], values.get(word), values)
            if shown:
                return shown
    return ""


def _value(f: Field, value: Any, values: Mapping[str, Any] | None = None) -> str:  # noqa: ANN401 - a JSON value
    if value is None or isinstance(value, list | dict):
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    # A quantity in the unit it was entered in, which ``values`` say (ADR 0316).
    entered = (values or {}).get(entered_unit_field(f) or "")
    if (
        f.unit
        and isinstance(value, int | float)
        and isinstance(entered, str)
        and entered in f.units
    ):
        shown = float(f"{units.convert(float(value), f.unit, entered):.12g}")
        return f"{repr(shown).removesuffix('.0')} {units.symbol(entered)}"
    if f.type == "enum" and isinstance(value, str):
        return value_label(f, value)
    text = repr(value).removesuffix(".0") if isinstance(value, float) else str(value).strip()
    if f.type == "quantity" and f.unit and text:
        return f"{text} {units.symbol(f.unit)}".strip()
    return text

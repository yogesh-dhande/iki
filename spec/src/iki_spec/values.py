"""Field value and pattern checks shared by manifest validation and the server."""

from __future__ import annotations

import re
from typing import Any

from iki_spec import helm, units
from iki_spec.model import Field, matches_format


def literal(value: Any) -> Any:  # noqa: ANN401 - manifest data is JSON-shaped
    """A workflow step or trigger parameter as written, with a leading `$$` read as `$`."""
    if isinstance(value, str) and value.startswith("$$"):
        return value[1:]
    return value


_UNPORTABLE = (
    (re.compile(r"\(\?[=!]"), "lookahead (`(?=` or `(?!`)"),
    (re.compile(r"\(\?<[=!]"), "lookbehind (`(?<=` or `(?<!`)"),
    (re.compile(r"\(\?P?<[A-Za-z_]"), "named groups"),
    (re.compile(r"\(\?P[=>]"), "named group references"),
    (re.compile(r"\\[1-9]"), "backreferences"),
    (re.compile(r"\(\?[aiLmsux-]+[:)]"), "inline flags"),
    (re.compile(r"\\[AZzG]"), "`\\A`, `\\Z`, `\\z` or `\\G` anchors"),
    (re.compile(r"[*+?}]\+"), "possessive quantifiers"),
    (re.compile(r"\(\?>"), "atomic groups"),
)


def pattern_problems(pattern: str) -> list[str]:
    try:
        re.compile(pattern)
    except re.error as error:
        return [f"`pattern` isn't a valid regular expression: {error}."]
    return [
        f"`pattern` uses {what}, which PostgreSQL can't check."
        for regex, what in _UNPORTABLE
        if regex.search(pattern)
    ]


def value_problems(f: Field, value: Any) -> list[str]:  # noqa: ANN401 - manifest data is JSON-shaped
    """Why `value` doesn't fit `f`, as sentences that follow "The value " or "The default "."""
    kind = f.type
    if kind in ("string", "text"):
        if not isinstance(value, str):
            return ["must be text."]
        problems = []
        if value == "" and f.min_length != 0:
            return ["can't be empty; leave it out instead."]
        if f.type == "string" and ("\n" in value or "\r" in value):
            problems.append("must be one line; use a `text` field for longer text.")
        if f.min_length is not None and len(value) < f.min_length:
            problems.append(f"must be at least {f.min_length} characters long.")
        if f.max_length is not None and len(value) > f.max_length:
            problems.append(f"must be at most {f.max_length} characters long.")
        if f.format == "helm":
            if (wrong := helm.problem(value)) is not None:
                problems.append(wrong)
        elif f.format == "ucum":
            try:
                units.parse(value)
            except units.UnitError as error:
                problems.append(f"isn't a UCUM unit: {error.message}")
        elif f.format and not matches_format(value, f.format):
            problems.append(f"isn't a valid {f.format.replace('_', ' ')}.")
        if f.pattern and not pattern_problems(f.pattern) and re.fullmatch(f.pattern, value) is None:
            problems.append(
                f"must use {f.pattern_help}."
                if f.pattern_help
                else f"doesn't match the pattern `{f.pattern}`."
            )
        return problems
    if kind in ("int", "float", "quantity"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return ["must be a number."]
        if kind == "int" and not isinstance(value, int):
            return ["must be a whole number."]
        problems = []
        if f.min is not None and value < f.min:
            problems.append(f"must be at least {f.min}.")
        if f.max is not None and value > f.max:
            problems.append(f"must be at most {f.max}.")
        return problems
    if kind == "bool":
        return [] if isinstance(value, bool) else ["must be `true` or `false`."]
    if kind == "enum":
        if value not in f.values:
            return [f"must be one of: {', '.join(f'`{v}`' for v in f.values)}."]
        return []
    if kind == "state":
        if value not in f.live_states:
            return [f"must be one of its states: {', '.join(f'`{v}`' for v in f.live_states)}."]
        return []
    if kind == "date":
        return (
            [] if isinstance(value, str) and _is_date(value) else ["must be a date (YYYY-MM-DD)."]
        )
    if kind == "row":
        if not isinstance(value, dict):
            return ["must be an object of the row's fields."]
        problems = [f"has no field `{k}`." for k in value if k not in f.fields]
        for name, cell in f.fields.items():
            if value.get(name) is None:
                if cell.required and not cell.has_default:
                    problems.append(f"needs `{name}`.")
                continue
            problems.extend(f"`{name}` {m}" for m in value_problems(cell, value[name]))
        return problems
    if kind == "list":
        if not isinstance(value, list):
            return ["must be a list."]
        problems = []
        if f.min_items is not None and len(value) < f.min_items:
            problems.append(f"needs at least {f.min_items} item(s).")
        if f.max_items is not None and len(value) > f.max_items:
            problems.append(f"can have at most {f.max_items} items.")
        if f.items is not None:
            for index, item in enumerate(value):
                problems.extend(f"item {index + 1} {m}" for m in value_problems(f.items, item))
        return problems
    return []  # pragma: no cover (other types take no default or value here)


def field_kind_with_article(kind: str) -> str:
    """A field kind with its article: "an enum", "a string"."""
    return f"an {kind}" if kind[0] in "aeiou" else f"a {kind}"


def takes_default(f: Field) -> bool:
    """Whether a field of ``f``'s kind can have a default: not a reference, file, person,
    datetime, json or state, nor a list of those or of rows, which have tables of their own."""
    if f.type == "list":
        return f.items is not None and f.items.type not in ("ref", "file", "person", "row")
    return f.type in ("string", "text", "int", "float", "bool", "enum", "date", "quantity")


def _is_date(value: str) -> bool:
    import datetime as dt

    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is not None

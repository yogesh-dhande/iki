"""What evaluating an expression means is numbered (``rules.SEMANTICS``, ADR 0419): these
are the answers iki-wasm gives under the current number, for the kinds of value computed
fields, rules and guards work with.

A build of the module that gives any other answer changes what stored values mean. Give
``rules.SEMANTICS`` the next number, so each deploy of it works out computed values and
checks rules again, then give this test the new number and its answers."""

from typing import Any

import pytest

from iki_spec import rules

pytestmark = pytest.mark.wasm

_DOUBLE = {"type": "double"}
_INT = {"type": "int"}
_STRING = {"type": "string"}
_TIMESTAMP = {"type": "timestamp"}
_BAND = {"type": "string", "label": "Band", "values": ["low", "high"]}

VARIABLES = {
    "record": {
        "type": "object",
        "label": "Lot",
        "fields": {
            "id": _STRING,
            "hrid": _STRING,
            "name": _STRING,
            "mw": _DOUBLE,
            "mn": _DOUBLE,
            "count": _INT,
            "made_on": _TIMESTAMP,
            "band": _BAND,
            "sterile": {"type": "bool"},
        },
    },
    "now": _TIMESTAMP,
    "today": _TIMESTAMP,
}
RECORD = {
    "name": "L-7",
    "mw": 52340.0,
    "mn": 31275.5,
    "count": 10,
    "made_on": "2026-11-27T00:00:00Z",
    "band": "high",
    "sterile": True,
}

#: Semantics 1's answers: each expression, what it's asked to work out to, and its answer.
ANSWERS: list[tuple[str, dict[str, Any] | None, Any]] = [
    ("double(int(record.mw / record.mn * 1000.0 + 0.5)) / 1000.0", _DOUBLE, 1.674),
    ("record.mw / record.mn", _DOUBLE, 52340.0 / 31275.5),
    ("int(record.mw / 1000.0)", _INT, 52),
    ("int(-record.mw / 1000.0)", _INT, -52),
    ("record.count / 3", _INT, 3),
    ("record.count % 3", _INT, 1),
    ("-record.count / 3", _INT, -3),
    ("record.made_on + duration('720h')", _TIMESTAMP, "2026-12-27T00:00:00Z"),
    (
        "record.made_on + duration(string(record.count * 24) + 'h')",
        _TIMESTAMP,
        "2026-12-07T00:00:00Z",
    ),
    ("record.name + ' until ' + string(record.made_on)", _STRING, "L-7 until 2026-11-27T00:00:00Z"),
    ("string(record.count)", _STRING, "10"),
    ("string(record.mw)", _STRING, "52340"),
    ("record.name.size()", _INT, 3),
    ("record.mw > 50000.0 ? 'high' : 'low'", _BAND, "high"),
    ("record.made_on.getFullYear()", _INT, 2026),
    ("record.made_on.getDayOfWeek()", _INT, 5),
    ("record.band == 'high' && record.sterile", None, True),
    ("record.name.startsWith('L-') && record.name.endsWith('7')", None, True),
    ("record.count in [1, 10, 100]", None, True),
]


def test_these_are_the_answers_of_semantics_1() -> None:
    assert rules.SEMANTICS == 1, "Give this test the new number's answers."
    asked: list[rules.Asked] = [
        (source, rules.VALUE, result) if result is not None else (source, rules.CONDITION)
        for source, result, _ in ANSWERS
    ]
    (found,) = rules.evaluate(VARIABLES, asked, [{"record": RECORD}])
    differ = []
    for (source, result, answer), outcome in zip(ANSWERS, found, strict=True):
        got = outcome.result if result is not None else outcome.value
        same = (
            got == pytest.approx(answer, rel=1e-12) if isinstance(answer, float) else got == answer
        )
        if outcome.error is not None or not same:
            differ.append((source, answer, got, outcome.error))
    assert differ == []


def test_what_cant_be_worked_out_is_still_empty_or_an_error() -> None:
    asked: list[rules.Asked] = [
        ("record.mw / record.mn", rules.VALUE, _DOUBLE),
        ("record.count / 0", rules.VALUE, _INT),
        ("record.count > 1", rules.CONDITION),
    ]
    (found,) = rules.evaluate(VARIABLES, asked, [{"record": {"count": 10}}])
    # Reading an empty value: empty, as a rule that reads one passes (ADR 0127).
    assert found[0].empty and found[0].result is None
    # Dividing by zero: an error, which leaves a computed field empty (ADR 0297).
    assert found[1].error is not None and not found[1].empty
    assert found[2].error is None and found[2].value is True

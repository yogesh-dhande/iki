"""A test marked ``timing`` that fails says what the machine was (ADR 0379), and only then."""

from types import SimpleNamespace
from typing import Any

import pytest
from conftest import CPU_AT_CALL, remember_cpu, report_machine


def _item(*markers: str) -> Any:
    return SimpleNamespace(
        stash=pytest.Stash(),
        get_closest_marker=lambda name: object() if name in markers else None,
    )


def _report(when: str, outcome: str) -> pytest.TestReport:
    return pytest.TestReport("t.py::test", ("t.py", 0, "test"), {}, outcome, None, when)  # type: ignore[arg-type]


def test_a_failed_timing_test_reports_its_machine() -> None:
    item = _item("timing")
    remember_cpu(item)
    assert CPU_AT_CALL in item.stash
    report = _report("call", "failed")
    report_machine(item, report)
    ((title, text),) = report.sections
    assert title == "Machine"
    assert text.startswith("Machine: ")
    assert "\nSteal time: " in text


@pytest.mark.parametrize(
    ("markers", "when", "outcome"),
    [
        (("timing",), "call", "passed"),
        (("timing",), "setup", "failed"),
        ((), "call", "failed"),
    ],
)
def test_other_reports_say_nothing_of_the_machine(
    markers: tuple[str, ...], when: str, outcome: str
) -> None:
    item = _item(*markers)
    remember_cpu(item)
    report = _report(when, outcome)
    report_machine(item, report)
    assert report.sections == []

"""A timing check that fails says what the machine was, so a slow runner can be told
from a regression (ADR 0379)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import check_science_performance
import pytest
from machine_diagnostics import CPUTimes, cpu_model, cpu_times, describe, stolen

if TYPE_CHECKING:
    from pathlib import Path

# A four-CPU guest's first lines, as Linux writes them: steal is the eighth number.
STAT = "cpu  4705 356 584 3699 23 23 0 120 0 0\ncpu0 1393 88 174 925 6 20 0 30 0 0\n"


def test_cpu_time_is_read_from_the_kernels_first_line(tmp_path: Path) -> None:
    stat = tmp_path / "stat"
    stat.write_text(STAT)
    assert cpu_times(stat) == CPUTimes(total=4705 + 356 + 584 + 3699 + 23 + 23 + 0 + 120, steal=120)


def test_a_system_without_proc_reports_no_cpu_time(tmp_path: Path) -> None:
    assert cpu_times(tmp_path / "absent") is None
    assert stolen(None, None) == "Steal time: not reported on this system"


def test_steal_is_the_share_of_cpu_time_since_the_check_started() -> None:
    since = CPUTimes(total=10_000, steal=100)
    assert stolen(since, CPUTimes(total=12_000, steal=400)) == (
        "Steal time: 15.0% of the machine's CPU time while the check ran"
    )


@pytest.mark.parametrize(
    ("cpuinfo", "model"),
    [
        ("processor\t: 0\nmodel name\t: AMD EPYC 7763 64-Core Processor\n", "AMD EPYC 7763"),
        ("processor\t: 0\nBogoMIPS\t: 50.00\nModel\t: Raspberry Pi 5 Model B\n", "Raspberry Pi 5"),
    ],
)
def test_the_processor_is_named_as_the_kernel_names_it(
    tmp_path: Path, cpuinfo: str, model: str
) -> None:
    path = tmp_path / "cpuinfo"
    path.write_text(cpuinfo)
    assert cpu_model(path).startswith(model)


def test_the_description_names_the_machine_its_load_steal_and_calibration() -> None:
    lines = describe(cpu_times(), calibration="native 39.6 ms").splitlines()
    assert [line.split(":")[0] for line in lines] == [
        "Machine",
        "Load average",
        "Steal time",
        "Calibration",
    ]
    assert "logical CPUs" in lines[0]
    assert lines[3] == "Calibration: native 39.6 ms"


def _case(label: str, ms: int, sleep: float) -> check_science_performance.Case:
    return check_science_performance.Case(label, ms, lambda: time.sleep(sleep), lambda _: True)


def test_a_science_budget_that_fails_reports_the_machine(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        check_science_performance,
        "_cases",
        lambda _work: [_case("Quick", 1_000, 0), _case("Slowed", 1, 0.01)],
    )
    assert check_science_performance.main() == 1
    out = capsys.readouterr().out
    assert "Slowed: budget ≤ 1 ms; measured median 1" in out
    assert "\nMachine: " in out
    assert "\nSteal time: " in out


def test_science_within_budget_prints_only_the_measurements(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        check_science_performance, "_cases", lambda _work: [_case("Quick", 1_000, 0)]
    )
    assert check_science_performance.main() == 0
    assert "Machine: " not in capsys.readouterr().out

"""How Chromium calibrates page loads and notebook edits (ADR 0381), on made-up machines."""

from collections.abc import Callable

import pytest
from browser_performance import (
    CALIBRATION_TRIES,
    NATIVE_CPU_MS,
    NOTEBOOK_CPU_TARGET_MS,
    CPUCalibration,
    calibrate_cpu,
    load_budget_ms,
    over_budget,
)


def machine(native_ms: float, share: float, limit: float = 100) -> Callable[[float], float]:
    """A CPU that slows by only ``share`` of what Chromium is asked for, up to ``limit``×."""
    return lambda rate: native_ms * min(limit, 1 + share * (rate - 1))


@pytest.mark.parametrize("share", [1.0, 0.7, 0.4])
@pytest.mark.parametrize("native_ms", [13.0, 26.0, 39.6, 90.0])
def test_the_rate_is_corrected_until_the_cpu_matches(native_ms: float, share: float) -> None:
    found = calibrate_cpu(machine(native_ms, share))
    assert found.slow_enough and not found.too_slow, found
    assert found.effective_ms == pytest.approx(NOTEBOOK_CPU_TARGET_MS, rel=0.1)
    assert found.baseline_ms == native_ms


def test_a_reading_that_falls_as_the_rate_rises_is_corrected() -> None:
    # A hosted runner's readings: 79.6 ms at 3.08×, where the check used to stop.
    readings = iter([39.6, 88.8, 79.6, 101.0])
    found = calibrate_cpu(lambda _rate: next(readings))
    assert found.slow_enough and not found.too_slow, found
    assert found.effective_ms == 101.0


def test_a_cpu_that_cant_be_slowed_that_far_is_never_called_calibrated() -> None:
    rates: list[float] = []
    stuck = machine(39.6, 1.0, limit=2)

    def measure(rate: float) -> float:
        rates.append(rate)
        return stuck(rate)

    found = calibrate_cpu(measure)
    assert not found.slow_enough, found
    assert len(rates) == 1 + CALIBRATION_TRIES


def test_a_slower_machine_runs_at_its_own_speed() -> None:
    found = calibrate_cpu(machine(150.0, 1.0))
    assert found == CPUCalibration(150.0, 1.0, 150.0)
    assert found.slow_enough and found.too_slow


@pytest.mark.parametrize(
    ("cpu_ms", "budget", "samples"),
    [
        # Warm loads on the test VM and two hosted runners.
        (25.0, 660, [452, 468, 502]),
        (23.4, 660, [535, 522, 546]),
        (32.1, 847.44, [672, 687, 701]),
    ],
)
def test_warm_record_list_budget(cpu_ms: float, budget: float, samples: list[float]) -> None:
    measured = load_budget_ms("Record list (33,000 records)", cpu_ms)
    assert measured == pytest.approx(budget)
    assert not over_budget("time to usable", measured, {"records": samples})
    assert over_budget("time to usable", measured, {"records": [0, budget + 1, budget + 2]})


def test_the_vm_sets_the_minimum_page_budget() -> None:
    assert load_budget_ms("Page", NATIVE_CPU_MS * 0.8) == 1000
    assert load_budget_ms("Page", NATIVE_CPU_MS * 1.5) == 1500


def test_cpu_speed_leaves_the_emulated_link_allowance_fixed() -> None:
    assert load_budget_ms("First visit", NATIVE_CPU_MS, slow_link=True) == 2000
    assert load_budget_ms("First visit", NATIVE_CPU_MS * 2, slow_link=True) == 3000

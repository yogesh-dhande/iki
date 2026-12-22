"""How the slow-CPU notebook check finds its slowdown (ADR 0381), on made-up machines."""

from collections.abc import Callable

import pytest
from browser_performance import (
    CALIBRATION_TRIES,
    NOTEBOOK_CPU_TARGET_MS,
    CPUCalibration,
    calibrate_cpu,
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

"""The machine a timing check ran on, for its failure: a slow or busy runner reads
differently from a regression in the code. A check takes ``cpu_times()`` when it
starts and prints ``describe(since)`` when it fails."""

from __future__ import annotations

import os
import platform
from dataclasses import dataclass
from pathlib import Path

PROC_STAT = Path("/proc/stat")
CPUINFO = Path("/proc/cpuinfo")


@dataclass(frozen=True)
class CPUTimes:
    """The whole machine's CPU time so far, in clock ticks, from the kernel's first
    ``cpu`` line: the total, and the time the hypervisor gave to other guests."""

    total: int
    steal: int


def cpu_times(stat: Path = PROC_STAT) -> CPUTimes | None:
    """The CPU time so far, or None where the kernel doesn't report it (not Linux)."""
    try:
        line = stat.read_text().splitlines()[0]
    except (OSError, IndexError):
        return None
    name, *fields = line.split()
    if name != "cpu" or len(fields) < 8:
        return None
    # user, nice, system, idle, iowait, irq, softirq, steal: guest time is in user's.
    ticks = [int(field) for field in fields[:8]]
    return CPUTimes(total=sum(ticks), steal=ticks[7])


def cpu_model(cpuinfo: Path = CPUINFO) -> str:
    """The processor's name, as the kernel gives it, or what Python knows of it."""
    try:
        text = cpuinfo.read_text()
    except OSError:
        text = ""
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key.strip() in ("model name", "Model", "Hardware") and value.strip():
            return value.strip()
    return platform.processor() or platform.machine() or "unknown"


def _usable_cpus() -> int | None:
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:  # not Linux
        return None


def _load() -> str:
    try:
        one, five, fifteen = os.getloadavg()
    except OSError:
        return "Load average: not reported on this system"
    return f"Load average: {one:.2f}, {five:.2f}, {fifteen:.2f} over 1, 5 and 15 minutes"


def stolen(since: CPUTimes | None, now: CPUTimes | None) -> str:
    """The share of CPU time the hypervisor gave to other guests since ``since``."""
    if since is None or now is None:
        return "Steal time: not reported on this system"
    total = now.total - since.total
    if total <= 0:
        return "Steal time: no CPU time has passed since the check started"
    share = (now.steal - since.steal) / total
    return f"Steal time: {share:.1%} of the machine's CPU time while the check ran"


def describe(since: CPUTimes | None, calibration: str | None = None) -> str:
    """The machine, its load and the CPU time stolen since ``since``, one fact a line,
    with the calibration the check used, if it uses one."""
    cpus = os.cpu_count() or 0
    usable = _usable_cpus()
    cores = f"{cpus} logical CPUs" + (
        f", {usable} usable by this process" if usable is not None and usable != cpus else ""
    )
    lines = [
        f"Machine: {cpu_model()}, {cores}, {platform.system()} {platform.release()}",
        _load(),
        stolen(since, cpu_times()),
    ]
    if calibration:
        lines.append(f"Calibration: {calibration}")
    return "\n".join(lines)

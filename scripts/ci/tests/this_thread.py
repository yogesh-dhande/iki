"""Replace time.sleep for the code under test only.

A test process also runs other threads, such as database pools and container watchers,
and they keep calling time.sleep. The test's own thread calls it too, inside subprocess,
which polls with time.sleep for a child that has closed its output but not yet exited.
A replacement that acts on those calls can release a lock or count a delay meant for the
code under test, depending on how busy the host is. Those calls still sleep for real.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable

import pytest


def replace_sleep(monkeypatch: pytest.MonkeyPatch, replacement: Callable[[float], object]) -> None:
    real = time.sleep
    owner = threading.current_thread()

    def sleep(seconds: float) -> None:
        polling = sys._getframe(1).f_globals.get("__name__") == subprocess.__name__
        if threading.current_thread() is owner and not polling:
            replacement(seconds)
        else:
            real(seconds)

    monkeypatch.setattr(time, "sleep", sleep)

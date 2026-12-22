"""Replace time.sleep for the calling test's thread only.

A test process also runs other threads, such as database pools and container watchers,
and they keep calling time.sleep. A replacement that acts on every caller lets one of them
release a lock or count a delay meant for the code under test.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest


def replace_sleep(monkeypatch: pytest.MonkeyPatch, replacement: Callable[[float], object]) -> None:
    real = time.sleep
    owner = threading.current_thread()

    def sleep(seconds: float) -> None:
        if threading.current_thread() is owner:
            replacement(seconds)
        else:
            real(seconds)

    monkeypatch.setattr(time, "sleep", sleep)

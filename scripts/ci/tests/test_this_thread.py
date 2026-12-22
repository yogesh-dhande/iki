from __future__ import annotations

import re
import subprocess
import threading
import time
from pathlib import Path

import pytest
from this_thread import replace_sleep


def test_other_threads_keep_sleeping(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[float] = []
    replace_sleep(monkeypatch, calls.append)
    slept: list[float] = []

    def other() -> None:
        started = time.monotonic()
        time.sleep(0.05)
        slept.append(time.monotonic() - started)

    thread = threading.Thread(target=other)
    thread.start()
    thread.join(timeout=5)
    time.sleep(7)
    assert calls == [7]
    assert slept and slept[0] >= 0.05


def test_subprocess_waits_for_its_child_for_real(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[float] = []
    replace_sleep(monkeypatch, calls.append)
    # The child closes its output first, so subprocess polls for its exit with time.sleep.
    subprocess.run(["/bin/sh", "-c", "exec >&-; sleep 0.05"], check=True, timeout=5)
    assert calls == []


def test_no_test_here_replaces_sleep_for_every_thread() -> None:
    direct = re.compile(r"""setattr\(\s*(time\s*,\s*["']sleep["']|["']time\.sleep["'])""")
    sites = [
        f"{source.name}:{number}"
        for source in sorted(Path(__file__).parent.glob("*.py"))
        if source.name != "this_thread.py"
        for number, line in enumerate(source.read_text().splitlines(), 1)
        if direct.search(line)
    ]
    assert sites == [], "use this_thread.replace_sleep"

"""Tasks the task-queue tests enqueue. Module-level, as Django requires."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from django.tasks import TaskContext

from iki_server.core import standby_seed
from iki_server.tasks import task
from iki_server.tasks.backend import GiveUp, Retry

#: What the in-process tasks were called with, in order.
CALLS: list[Any] = []

#: Set to let the tasks that wait for it finish.
RELEASE = threading.Event()


@task()
def add(a: int, b: int) -> int:
    CALLS.append(("add", a, b))
    return a + b


@task(max_attempts=3)
def flaky(fail_times: int, context_marker: str = "") -> str:
    CALLS.append(("flaky", fail_times))
    if len([c for c in CALLS if c[0] == "flaky"]) <= fail_times:
        raise ConnectionError("the far end hung up")
    return "done"


@task(max_attempts=5)
def retry_in_an_hour() -> None:
    raise Retry("rate limited", after=timedelta(hours=1))


@task(max_attempts=5)
def give_up() -> None:
    raise GiveUp("that address is invalid")


@task(takes_context=True, max_attempts=2)
def attempt_number(context: TaskContext[Any, Any]) -> int:
    return context.attempt


@task(priority=10)
def urgent(label: str) -> None:
    CALLS.append(("urgent", label))


@task()
def ordinary(label: str) -> None:
    CALLS.append(("ordinary", label))


@task(long=True, max_attempts=2)
def long_wait(label: str) -> None:
    """Long work: it goes on until the test lets it finish."""
    CALLS.append(("long_wait", label))
    if not RELEASE.wait(30):
        raise TimeoutError("the test never let it finish")


def _past_ten(size: int) -> bool:
    return size >= 10


@task(long=_past_ten)
def long_past_ten(size: int) -> None:
    CALLS.append(("long_past_ten", size))


@task(long=True, max_attempts=2)
def long_flaky() -> None:
    CALLS.append(("long_flaky",))
    if CALLS.count(("long_flaky",)) == 1:
        raise ConnectionError("the far end hung up")


@task()
def never_ending() -> None:
    """Short work that brings more of it, until the test lets it stop."""
    if not RELEASE.is_set():
        never_ending.enqueue()


@task()
def touch(path: str) -> None:
    """For runner processes: leaves a file behind as proof it ran."""
    Path(path).write_text("ran")


@task(max_attempts=1)
def write_cutoff_row(marker: str) -> None:
    standby_seed.write_marker(UUID(marker))


#: Not a task: the runner must refuse to call it by path.
def not_a_task() -> None:
    CALLS.append(("not_a_task",))

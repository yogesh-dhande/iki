"""Background tasks: Django's Tasks framework on Postgres (see :mod:`.backend`).

Declare tasks with :func:`task`, Django's ``@task`` plus ``max_attempts`` and ``long``::

    from iki_server.tasks import task


    @task(max_attempts=5)
    def send_email(notification_id: str) -> str: ...


    send_email.enqueue(str(notification.pk))  # in the change's transaction

Declare a task that can run for more than about a minute ``long=True``: a runner keeps
threads that never take those, so shorter work isn't held up behind them. When it depends
on the input, ``long`` is a function of the task's arguments that says so for each one
enqueued, from a size the server knows (never one a client only claims)::

    @task(max_attempts=5, long=large_upload)
    def check_upload(upload_id: str) -> str: ...
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Concatenate, Literal, overload

from django.tasks import Task, TaskContext
from django.tasks import task as django_task


@overload
def task[**P, R](
    *,
    max_attempts: int = 1,
    long: bool = False,
    priority: int = 0,
    queue_name: str = "default",
    takes_context: Literal[False] = False,
) -> Callable[[Callable[P, R]], Task[P, R]]: ...


@overload
def task[**P, R](
    *,
    max_attempts: int = 1,
    long: bool = False,
    priority: int = 0,
    queue_name: str = "default",
    takes_context: Literal[True],
) -> Callable[[Callable[Concatenate[TaskContext[Any, Any], P], R]], Task[P, R]]: ...


@overload
def task[**P, R](
    *,
    max_attempts: int = 1,
    long: Callable[P, bool],
    priority: int = 0,
    queue_name: str = "default",
    takes_context: Literal[False] = False,
) -> Callable[[Callable[P, R]], Task[P, R]]: ...


@overload
def task[**P, R](
    *,
    max_attempts: int = 1,
    long: Callable[P, bool],
    priority: int = 0,
    queue_name: str = "default",
    takes_context: Literal[True],
) -> Callable[[Callable[Concatenate[TaskContext[Any, Any], P], R]], Task[P, R]]: ...


def task(
    *,
    max_attempts: int = 1,
    long: bool | Callable[..., bool] = False,
    priority: int = 0,
    queue_name: str = "default",
    takes_context: bool = False,
) -> Callable[[Callable[..., Any]], Task[Any, Any]]:
    """Declares a task. ``max_attempts`` above 1 retries failures with backoff. ``long``
    says it can run for more than about a minute, or tells from its arguments."""

    def declare(function: Callable[..., Any]) -> Task[Any, Any]:
        options: dict[str, Any] = {
            "priority": priority,
            "queue_name": queue_name,
            "takes_context": takes_context,
            "max_attempts": max_attempts,
            "long": long,
        }
        return django_task(function, **options)

    return declare

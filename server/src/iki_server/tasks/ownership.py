"""A task owns its request across retries. Only its current lease may publish."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from django.tasks import TaskResultStatus

from iki_server.tasks.models import TaskRecord

_current: ContextVar[TaskRecord | None] = ContextVar("task_attempt", default=None)


@contextmanager
def attempt(record: TaskRecord) -> Iterator[None]:
    token = _current.set(record)
    try:
        yield
    finally:
        _current.reset(token)


def owns(task_id: UUID | None, *, lock: bool = False) -> bool:
    """Check under the request lock. Lock the lease only at publication, so it can renew."""
    record = _current.get()
    if record is None:
        return task_id is None
    if record.pk != task_id:
        return False
    lease = TaskRecord.objects.filter(
        pk=task_id, lease_token=record.lease_token, status=TaskResultStatus.RUNNING
    )
    if lock:
        lease = lease.select_for_update()
    return lease.exists()


def retrying() -> bool:
    record = _current.get()
    return record is not None and record.attempts < record.max_attempts

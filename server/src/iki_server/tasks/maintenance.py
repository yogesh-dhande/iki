"""Housekeeping for the task queue, run by ``iki-server maintain``."""

from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

from django.db.models import Exists, Model, OuterRef, Q, QuerySet, UUIDField
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast
from django.tasks import TaskResultStatus
from django.utils import timezone

from iki_server.core import sweeps
from iki_server.tasks.models import TaskRecord

#: Finished tasks are kept this long, for troubleshooting. Failures stay longer.
KEEP_SUCCEEDED = timedelta(days=7)
KEEP_FAILED = timedelta(days=30)


def active_task(document: str | None = None) -> Exists:
    """Pending retries own the request, whether its task ID is a column or JSON."""
    return Exists(
        TaskRecord.objects.filter(
            pk=Cast(KeyTextTransform("task", OuterRef(document)), UUIDField())
            if document
            else OuterRef("task_id"),
            status__in=[TaskResultStatus.READY, TaskResultStatus.RUNNING],
        )
    )


def reconcile[T: Model](requests: QuerySet[T], finish: Callable[[T], bool]) -> int:
    """Recheck both state and task after acquiring each request lock."""
    abandoned = requests.filter(~active_task())
    ids = list(abandoned.order_by("pk").values_list("pk", flat=True))

    def end(pk: UUID) -> bool:
        row = requests.select_for_update(of=("self",), skip_locked=True).filter(pk=pk).first()
        if row is None or not abandoned.filter(pk=pk).exists():
            return False
        return finish(row)

    return sweeps.each(ids, end, failed="request_recovery_failed", key="request")


def prune() -> int:
    """Deletes finished tasks past their keep time. Returns how many."""
    now = timezone.now()
    deleted, _ = TaskRecord.objects.filter(
        Q(status=TaskResultStatus.SUCCESSFUL, finished_at__lt=now - KEEP_SUCCEEDED)
        | Q(status=TaskResultStatus.FAILED, finished_at__lt=now - KEEP_FAILED)
    ).delete()
    return deleted

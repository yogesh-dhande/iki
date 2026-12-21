"""Storage cleanup during maintenance. Each batch commits or remains due for a retry."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import batched
from uuid import UUID

import structlog
from django.db import transaction
from django.db.models import Model, Q, QuerySet

from iki_server.core.postgresql import cursors
from iki_server.files import storage
from iki_server.org import holds

logger = structlog.get_logger("iki.cleanup")

# After repeated outages, leave the rest of this kind for the next pass.
# Object-specific refusals show the store is answering and break the streak.
_STOP_AFTER = 3


@dataclass
class Cleanup:
    """Count unsuccessful deletions so maintenance can report them after all steps."""

    failures: int = 0
    skipped: int = 0

    def run[P](
        self,
        kind: str,
        batches: Iterable[tuple[P, tuple[UUID, ...]]],
        delete: Callable[[P, tuple[UUID, ...]], int],
    ) -> int:
        """Each delete owns its transaction. Only storage errors are recoverable."""
        consecutive = 0

        def attempt(project: P, batch: tuple[UUID, ...]) -> int:
            nonlocal consecutive
            if consecutive >= _STOP_AFTER:
                self.skipped += len(batch)
                return 0
            try:
                deleted = delete(project, batch)
            except storage.CLEANUP_ERRORS as exc:
                if len(batch) > 1:
                    # Recheck holds and the deadline in a fresh transaction per item.
                    return sum(attempt(project, (pk,)) for pk in batch)
                consecutive = consecutive + 1 if storage.store_unavailable(exc) else 0
                self.failures += 1
                # Storage exceptions may contain file names and URLs.
                logger.error(
                    "storage_cleanup_failed",
                    kind=kind,
                    project=str(project),
                    count=1,
                    error=type(exc).__name__,
                )
                return 0
            if deleted:
                consecutive = 0
            return deleted

        return sum(attempt(project, batch) for project, batch in batches)

    def singles[P](
        self,
        kind: str,
        candidates: Iterable[tuple[P, UUID]],
        delete: Callable[[UUID], bool],
    ) -> int:
        return self.run(
            kind,
            ((project, (pk,)) for project, pk in candidates),
            lambda _, batch: int(delete(batch[0])),
        )


def project_batches(
    candidates: Iterable[tuple[UUID, UUID]], size: int
) -> Iterator[tuple[UUID, tuple[UUID, ...]]]:
    """Take candidates once so a failed batch cannot be picked again in this pass."""
    projects: dict[UUID, list[UUID]] = defaultdict(list)
    for project, pk in candidates:
        projects[project].append(pk)
    for project, ids in projects.items():
        for batch in batched(ids, size):
            yield project, batch


def expire_exports[T: Model](
    cleanup: Cleanup,
    due: QuerySet[T],
    held: Q,
    projects: Callable[[T], list[UUID]],
    key: Callable[[UUID], str],
    expired: str,
) -> int:
    """Keep each export until it is due and all its projects are free of holds."""

    @transaction.atomic
    def expire(pk: UUID) -> bool:
        made = due.select_for_update(skip_locked=True).filter(pk=pk).first()
        if made is None:
            return False
        ids = projects(made)
        holds.lock_projects(ids, shared=True)
        if holds.on().filter(project_id__in=ids).exists():
            return False
        if not due.filter(pk=pk).update(state=expired):
            return False
        with storage.cleanup_window():
            storage.delete_for_good(key(pk))
        return True

    # A long-standing hold can cover many exports. Skip them in one query.
    with cursors.rows(due.exclude(held).order_by("pk")) as selected:
        candidates = ((projects(made), made.pk) for made in selected)
        return cleanup.singles(due.model._meta.label_lower, candidates, expire)

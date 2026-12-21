"""Storage cleanup during maintenance. Each batch commits or remains due for a retry."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import batched
from uuid import UUID

import structlog

from iki_server.files import storage

logger = structlog.get_logger("iki.cleanup")


@dataclass
class Cleanup:
    """Count failed batches so maintenance can report them after all steps have run."""

    failures: int = 0

    @contextmanager
    def batch(self, kind: str, project: UUID, count: int = 1) -> Iterator[None]:
        # Catch outside the transaction. Database refusals must reach the command.
        try:
            yield
        except storage.CLEANUP_ERRORS as exc:
            self.failures += 1
            # Storage exceptions may contain file names and URLs.
            logger.error(
                "storage_cleanup_failed",
                kind=kind,
                project=str(project),
                count=count,
                error=type(exc).__name__,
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

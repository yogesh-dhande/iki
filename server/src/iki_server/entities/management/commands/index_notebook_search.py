"""Backfill or rebuild notebook search from numbered snapshots and capture pins (ADR 0363).

Each entry's projection is derived data: the command reads its latest numbered snapshot
and the result revisions its captured rows pinned, and publishes the projection under the
entry's write lock once the snapshot is checked again. It walks entries in ID order, a
batch at a time, and is safe to stop, rerun, and run beside people's edits.

Without ``--all``, it builds only the projections that are missing, behind their
snapshot, or built by an older layout, so a rerun picks up where an interrupted run
stopped. With ``--all``, it rebuilds every one, as after a restore or an import that
bypassed the ordinary writer, recording how far it got so that a rerun resumes there.

Progress and failures name entries by ID and give counts only: no document text.
"""

from __future__ import annotations

import time
from collections import Counter
from typing import Any
from uuid import UUID

from django.core.management.base import CommandError, CommandParser
from django.utils import timezone

from iki_server.audit.commands import ServiceCommand
from iki_server.core import recovery_mode
from iki_server.entities import notebook_search, notebooks
from iki_server.entities.models import Entity, NotebookSearchState
from iki_server.entities.values import subtypes

BATCH = 200


class Command(ServiceCommand):
    service = "iki-index-notebook-search"
    help = "Backfill notebook search, or rebuild it with --all. Safe to stop and rerun."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--all",
            action="store_true",
            help="Rebuild every entry's projection, resuming an unfinished rebuild.",
        )
        parser.add_argument(
            "--restart",
            action="store_true",
            help="With --all, start again from the first entry.",
        )
        parser.add_argument(
            "--verify",
            action="store_true",
            help="Check each projection against its snapshot and pins, changing nothing.",
        )
        parser.add_argument("--batch-size", type=int, default=BATCH, help="Entries per batch.")

    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        size = options["batch_size"]
        if not 1 <= size <= 10_000:
            raise CommandError("Use a batch size from 1 to 10000.")
        if options["restart"] and not options["all"]:
            raise CommandError("--restart applies to --all.")
        if options["verify"] and options["all"]:
            raise CommandError("Use --verify on its own.")
        state, _ = NotebookSearchState.objects.get_or_create(pk=1)
        rebuilding = bool(options["all"])
        after = state.rebuild_after if rebuilding and not options["restart"] else None
        if after is not None:
            self.stdout.write(f"Resuming the rebuild after entry {after}.")
        counts: Counter[str] = Counter()
        failed: list[UUID] = []
        began = time.monotonic()
        for batch, ids in enumerate(_batches(after, size), start=1):
            # Recovery waits for a batch in progress; no batch starts during recovery.
            with recovery_mode.window() as paused:
                if paused:
                    raise CommandError("Notebook search waits while Iki is in recovery mode.")
                if options["verify"]:
                    self._verify(ids, counts, failed)
                else:
                    self._build(ids, counts, failed, rebuilding=rebuilding)
            rate = sum(counts.values()) / max(time.monotonic() - began, 1e-9)
            self.stdout.write(
                f"Batch {batch} through entry {ids[-1]}: {_counted(counts)} "
                f"({rate:.0f} entries a second)."
            )
        if options["verify"]:
            self.stdout.write(
                f"Verified {counts['matching'] + counts['differing']} entries: "
                f"{counts['differing']} differ."
            )
            if failed:
                raise CommandError(f"{len(failed)} entries differ. Rebuild them with --all.")
            return
        if failed:
            raise CommandError(f"{len(failed)} entries failed. Rerun the command to retry them.")
        updates: dict[str, Any] = {"rebuild_after": None} if rebuilding else {}
        if state.backfilled_at is None:
            updates["backfilled_at"] = timezone.now()
        if updates:
            NotebookSearchState.objects.filter(pk=1).update(**updates)
        self.stdout.write(f"Notebook search is built: {_counted(counts) or 'no entries'}.")

    def _verify(self, ids: list[UUID], counts: Counter[str], failed: list[UUID]) -> None:
        for entity_id in ids:
            if notebook_search.verify(entity_id):
                counts["matching"] += 1
            else:
                counts["differing"] += 1
                failed.append(entity_id)
                self.stdout.write(f"Entry {entity_id} differs from its snapshot.")

    def _build(
        self, ids: list[UUID], counts: Counter[str], failed: list[UUID], *, rebuilding: bool
    ) -> None:
        wanted = ids if rebuilding else notebook_search.awaiting(ids)
        counts["current"] += len(ids) - len(wanted)
        try:
            outcomes = notebook_search.rebuild_many(wanted, force=rebuilding)
        except Exception:
            # One entry can fail a batch's reads: go through the batch an entry at a time.
            outcomes = {}
            for entity_id in wanted:
                try:
                    outcomes[entity_id] = notebook_search.rebuild(entity_id, force=rebuilding)
                except Exception as error:
                    # Reported by its ID and class alone: a message could quote the document.
                    counts["failed"] += 1
                    failed.append(entity_id)
                    self.stderr.write(
                        f"Entry {entity_id} failed: {type(error).__name__}. "
                        "Rerun the command to retry it."
                    )
        for outcome in outcomes.values():
            counts[outcome.value] += 1
        if rebuilding:
            NotebookSearchState.objects.filter(pk=1).update(rebuild_after=ids[-1])


def _counted(counts: Counter[str]) -> str:
    return ", ".join(f"{n} {name}" for name, n in sorted(counts.items()) if n)


def _batches(after: UUID | None, size: int) -> Any:  # noqa: ANN401 - a generator of ID lists
    """Notebook entries, unpurged, in ID order after ``after``, ``size`` at a time."""
    entries = Entity.objects.filter(type__in=subtypes(notebooks.ENTRY), purged_at__isnull=True)
    while True:
        page = entries.filter(pk__gt=after) if after is not None else entries
        ids = list(page.order_by("pk").values_list("pk", flat=True)[:size])
        if not ids:
            return
        yield ids
        after = ids[-1]

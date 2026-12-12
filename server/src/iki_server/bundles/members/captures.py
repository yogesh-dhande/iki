"""``captures.ndjson`` (ADR 0378): the result tables the bundle's notebook entries submitted
(ADR 0335), a line each: the table's block and idempotency key, whether every row went in,
and each submitted row with the record it made, at the revisions it made.

Who captured a row is its record's: the record's first revision is theirs, with their agent
and means, and the source's ``notebook.results_submitted`` event comes in ``audit.ndjson``.
A row's ``edit`` is the sequence of the entry's edit it was captured from, which
``edits.ndjson`` carries with its number.

A capture goes with its entry, and its rows' records with it: they're the entry's project's,
so they're followed as references are. A new entry's captures come whole. For one here
already, a capture here with the same ID gets the rows it hasn't yet, when the rows it has
are the bundle's; a capture whose rows went their own ways on the two sides, or a table here
captured under another submission, is a problem the plan names, as Iki doesn't merge two.
An entry in conflict brings none. Each entry an import brings captures to is indexed for
search again, as its captured rows are searched by.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterator
from itertools import batched
from typing import Any

from django.db.models import F, Q

from iki_server.bundles import members, reading
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import stamp
from iki_server.bundles.models import EntityPlan
from iki_server.entities import notebook_search
from iki_server.entities.models import Entity, NotebookCapture, NotebookCaptureRow

NAME = "captures"
#: Captures planned or written at a time.
BATCH = 200

#: What a row is: its row's ID, the edit it was captured from, and the record and revisions
#: it made.
type _Row = tuple[str, int, str, int, int | None]


def _follow(entities: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """The records the entries' rows made, which are their projects' own."""
    rows = NotebookCaptureRow.objects.filter(
        capture__entity_id__in=list(entities),
        record__owner_project=F("capture__entity__owner_project"),
    )
    return set(rows.values_list("record_id", flat=True))


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    for batch in batched(sorted(context.entities), _ledgers.BATCH):
        captures = NotebookCapture.objects.filter(entity_id__in=batch).order_by("entity_id", "id")
        rows: dict[uuid.UUID, list[NotebookCaptureRow]] = {}
        for row in NotebookCaptureRow.objects.filter(capture__in=captures).order_by(
            "capture_id", "edit", "row_id"
        ):
            rows.setdefault(row.capture_id, []).append(row)
        for capture in captures:
            made = rows.get(capture.pk, [])
            context.references.update(row.record_id for row in made)
            yield {
                "id": str(capture.pk),
                "entity": str(capture.entity_id),
                "block_id": str(capture.block_id),
                "key": str(capture.key),
                "completed_at": stamp(capture.completed_at),
                "rows": [_row(row) for row in made],
            }


def _row(row: NotebookCaptureRow) -> dict[str, Any]:
    return {
        "row_id": str(row.row_id),
        "edit": row.edit,
        "record": str(row.record_id),
        "revision": row.revision,
        "entry_revision": row.entry_revision,
    }


def _key(row: dict[str, Any]) -> _Row:
    return (row["row_id"], row["edit"], row["record"], row["revision"], row["entry_revision"])


def _here(lines: list[dict[str, Any]]) -> tuple[dict[str, NotebookCapture], dict[str, set[_Row]]]:
    """The captures here with the lines' IDs, or their entries' tables or keys, and the rows
    of each, by its ID."""
    entities = [line["entity"] for line in lines]
    found = NotebookCapture.objects.filter(
        Q(pk__in=[line["id"] for line in lines])
        | Q(entity_id__in=entities, block_id__in=[line["block_id"] for line in lines])
        | Q(entity_id__in=entities, key__in=[line["key"] for line in lines])
    )
    captures = {str(c.pk): c for c in found}
    rows: dict[str, set[_Row]] = {pk: set() for pk in captures}
    for (
        capture,
        row_id,
        edit,
        record,
        revision,
        entry_revision,
    ) in NotebookCaptureRow.objects.filter(capture_id__in=list(captures)).values_list(
        "capture_id", "row_id", "edit", "record_id", "revision", "entry_revision"
    ):
        rows[str(capture)].add((str(row_id), edit, str(record), revision, entry_revision))
    return captures, rows


def _plan(context: members.Planning) -> dict[str, Any]:
    names = _ledgers.Names(context)
    section = {"captures": 0, "add": 0, "here": 0, "left": 0, "diverged": 0, "rows": 0}
    for batch in batched(context.lines(), BATCH):
        captures, rows_here = _here(list(batch))
        for line in batch:
            entity, pk = line["entity"], line["id"]
            label = f"{names.of(entity)}'s result table"
            section["captures"] += 1
            fate = context.fate(entity)
            if fate is None:
                context.problems.append(
                    f"The bundle has a result table of {names.of(entity)}, which it doesn't "
                    "carry. Export it again from Iki."
                )
                continue
            if fate == EntityPlan.CONFLICT:
                # An entry in conflict brings none of its history.
                section["left"] += 1
                context.decisions[pk] = {"label": label, "action": "leave"}
                continue
            theirs = {_key(row) for row in line["rows"]}
            here = captures.get(pk)
            other = next(
                (
                    c
                    for c in captures.values()
                    if str(c.pk) != pk
                    and str(c.entity_id) == entity
                    and (str(c.block_id) == line["block_id"] or str(c.key) == line["key"])
                ),
                None,
            )
            mine = rows_here.get(pk, set())
            same = here is None or (
                str(here.entity_id) == entity
                and str(here.block_id) == line["block_id"]
                and str(here.key) == line["key"]
            )
            if other is not None or not same or not (mine <= theirs or theirs <= mine):
                section["diverged"] += 1
                context.problems.append(
                    f"{label.capitalize()} was submitted both here and where the bundle is "
                    "from, and Iki won't merge two captures of a table: import it into a "
                    f"project that hasn't {names.of(entity)}, or export the bundle without it."
                )
                context.decisions[pk] = {"label": label, "action": "diverged"}
                continue
            adding = theirs - mine
            records = sorted({row[2] for row in adding})
            for gone in sorted(_ledgers.missing(context, records)):
                context.problems.append(
                    f"{label.capitalize()} made {names.of(gone)}, which isn't in the bundle or "
                    f"here: export it with {names.of(entity)}."
                )
            completes = line["completed_at"] is not None and (
                here is None or here.completed_at is None
            )
            if here is not None and not adding and not completes:
                section["here"] += 1
                context.decisions[pk] = {"label": label, "action": "keep"}
                continue
            section["add"] += 1
            section["rows"] += len(adding)
            context.decisions[pk] = {
                "label": label,
                "action": "add",
                "new": here is None,
                "rows": len(adding),
            }
    return section


def _apply(context: members.Applying) -> dict[str, int]:
    written = {"captures": 0, "rows": 0}
    entries: set[str] = set()
    for batch in batched(context.lines(), BATCH):
        adding = [
            line for line in batch if context.decisions.get(line["id"], {}).get("action") == "add"
        ]
        if not adding:
            continue
        # A table being submitted here takes its entry's lock: none is while these are added.
        list(
            Entity.objects.select_for_update(no_key=True)
            .filter(pk__in=sorted({line["entity"] for line in adding}))
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        captures, rows_here = _here(adding)
        new: list[NotebookCapture] = []
        rows: list[NotebookCaptureRow] = []
        for line in adding:
            decision = context.decisions[line["id"]]
            here = captures.get(line["id"])
            mine = rows_here.get(line["id"], set())
            coming = [row for row in line["rows"] if _key(row) not in mine]
            if (here is None) != decision["new"] or len(coming) != decision["rows"]:
                raise reading.BundleError(
                    f"{decision['label'].capitalize()} was submitted while the import was "
                    "applied, so nothing was imported. Plan it again."
                )
            if here is None:
                new.append(
                    NotebookCapture(
                        id=line["id"],
                        entity_id=line["entity"],
                        block_id=line["block_id"],
                        key=line["key"],
                        completed_at=line["completed_at"],
                    )
                )
            elif here.completed_at is None and line["completed_at"] is not None:
                here.completed_at = line["completed_at"]
                here.save(update_fields=["completed_at"])
            rows.extend(
                NotebookCaptureRow(
                    capture_id=line["id"],
                    row_id=row["row_id"],
                    edit=row["edit"],
                    record_id=row["record"],
                    revision=row["revision"],
                    entry_revision=row["entry_revision"],
                )
                for row in coming
            )
            entries.add(line["entity"])
        NotebookCapture.objects.bulk_create(new)
        NotebookCaptureRow.objects.bulk_create(rows)
        written["captures"] += len(adding)
        written["rows"] += len(rows)
    if entries:
        # Searched by the rows it captured, as a capture here would index them.
        notebook_search.rebuild_many([uuid.UUID(e) for e in sorted(entries)], force=True)
    return written


members.register(
    members.Member(
        name=NAME,
        line="notebookCapture",
        export=_export,
        plan=_plan,
        apply=_apply,
        follow=_follow,
    )
)

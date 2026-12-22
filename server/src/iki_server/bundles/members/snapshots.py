"""``snapshots.ndjson`` (ADR 0378): the worker runs' evidence the bundle's notebook entries
pinned at their signing checkpoints, a line each, with the SHA-256 that names it.

A record block pinned to a run names its snapshot by that SHA-256 (``run_snapshot``), which
is the hash of the snapshot's canonical JSON (RFC 8785). These are the snapshots any
revision of the bundle's entries, or any of their edits, names. They're stored by their
hash, in ``iki_entities.NotebookRunSnapshot``, which has no key to a record, so
``bundles/coverage.py`` lists it apart from the tables it finds.

An import works out each one's hash again, as Iki does when it pins one, and refuses one
that isn't what it says it is. One that's here already must be the same, which it is unless
one of the two deployments has it wrong: that's a problem the plan names. The rest are added.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator, Mapping
from contextlib import closing
from itertools import batched
from typing import Any

from iki_server.bundles import members
from iki_server.core.postgresql import cursors
from iki_server.entities import notebook_references, notebooks
from iki_server.entities.models import NotebookEdit, NotebookRunSnapshot
from iki_server.entities.values import shape

NAME = "snapshots"
#: Snapshots planned or written at a time.
BATCH = 200


def _bodies(context: members.Exporting) -> Generator[Any]:
    """Every document of the bundle's entries: each revision's, and each edit's."""
    ids = sorted(context.entities)
    for batch in batched(ids, BATCH):
        edits = NotebookEdit.objects.filter(entity_id__in=batch).values_list("body", flat=True)
        with cursors.rows(edits, chunk_size=BATCH) as bodies:
            yield from bodies
    by_type: dict[str, list[Any]] = {}
    for pk, entity in context.entities.items():
        if notebooks.is_entry(entity.type):
            by_type.setdefault(entity.type, []).append(pk)
    for type_name, entries in sorted(by_type.items()):
        for part in shape(type_name).parts:
            if notebooks.BODY not in part.fields:
                continue
            history = part.history._default_manager.filter(entity_id__in=entries)
            with cursors.rows(
                history.values_list(notebooks.BODY, flat=True), chunk_size=BATCH
            ) as updates:
                yield from updates


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    with closing(_bodies(context)) as bodies:
        named = {
            block["run_snapshot"]
            for body in bodies
            if isinstance(body, list)
            for block in body
            if isinstance(block, dict) and block.get("run_snapshot")
        }
    for batch in batched(sorted(named), BATCH):
        for snapshot in NotebookRunSnapshot.objects.filter(sha256__in=batch).order_by("sha256"):
            yield {"sha256": snapshot.sha256, "content": snapshot.content}


def _plan(context: members.Planning) -> dict[str, Any]:
    section = {"snapshots": 0, "add": 0, "here": 0, "conflicts": 0}
    for batch in batched(context.lines(), BATCH):
        here = _here(line["sha256"] for line in batch)
        for line in batch:
            sha = line["sha256"]
            label = f"the run snapshot {sha[:12]}"
            section["snapshots"] += 1
            if notebook_references.run_digest(line["content"]) != sha:
                context.problems.append(
                    f"The bundle's {label} isn't what its SHA-256 says, so a notebook pinned "
                    "to it couldn't be checked. Export it again from Iki."
                )
                continue
            if sha not in here:
                section["add"] += 1
                context.decisions[sha] = {"label": label, "action": "add"}
            elif here[sha] == line["content"]:
                section["here"] += 1
                context.decisions[sha] = {"label": label, "action": "keep"}
            else:
                section["conflicts"] += 1
                context.problems.append(
                    f"{label.capitalize()} is here already with other content: a snapshot never "
                    "changes, so one of the two deployments has it wrong."
                )
                context.decisions[sha] = {"label": label, "action": "conflict"}
    return section


def _here(shas: Iterator[str]) -> Mapping[str, Any]:
    return dict(
        NotebookRunSnapshot.objects.filter(sha256__in=list(shas)).values_list("sha256", "content")
    )


def _apply(context: members.Applying) -> dict[str, int]:
    written = 0
    for batch in batched(context.lines(), BATCH):
        adding = [
            NotebookRunSnapshot(sha256=line["sha256"], content=line["content"])
            for line in batch
            if context.decisions.get(line["sha256"], {}).get("action") == "add"
        ]
        # Content-addressed: one another import added meanwhile is this one.
        NotebookRunSnapshot.objects.bulk_create(adding, ignore_conflicts=True)
        written += len(adding)
    return {"snapshots": written}


members.register(
    members.Member(name=NAME, line="runSnapshot", export=_export, plan=_plan, apply=_apply)
)

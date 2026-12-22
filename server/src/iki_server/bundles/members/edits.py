"""``edits.ndjson`` (ADR 0378): every saved edit and checkpoint of the bundle's notebook
entries, a line each: an entry's lines together, by sequence from 1, its autosaves with the
checkpoints that numbered its revisions.

An entry's edits go with it. A new one's come whole. One here already, updated or skipped,
gets only the edits after its own, when its own are where the bundle's started: the same
sequences, each of the same kind, from and to the same revisions, saved at the same time.
Otherwise the two went their own ways, and Iki doesn't merge them: an entry the import
updates is a problem, since its new revisions would come without the checkpoints that
numbered them; one it skips keeps its edits as they are here. An entry in conflict brings
none.

An edit keeps its sequence, time, author (as every author is mapped), agent, means and
reason. Its ``revision`` and ``base_revision`` are revision numbers, which an import keeps,
so they need no mapping. Its document names records as the entry's does, and an import
names them as the entry's revisions name them here (ADR 0378). Each entry an import brings
edits to is indexed for search again from its latest checkpoint, as a checkpoint indexes it.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable, Iterator
from itertools import batched, groupby
from typing import Any

from iki_server.bundles import members, reading
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import ident, stamp
from iki_server.bundles.models import EntityPlan
from iki_server.core.postgresql import cursors
from iki_server.entities import notebook_search, notebooks
from iki_server.entities.models import Entity, NotebookEdit
from iki_server.signatures import proof

NAME = "edits"
#: Entries planned at a time.
BATCH = 200
#: Edits written at a time: each holds a whole document.
WRITE = 100

#: What identifies an edit, besides its entry: its sequence, kind, revisions and time.
_Edit = tuple[int, str, int, int | None, dt.datetime]


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    for batch in batched(sorted(context.entities), _ledgers.BATCH):
        edits = NotebookEdit.objects.filter(entity_id__in=batch).order_by("entity_id", "sequence")
        with cursors.rows(edits, chunk_size=WRITE) as scan:
            for edit in scan:
                if edit.user_id is not None:
                    context.people.add(edit.user_id)
                if edit.agent_id is not None:
                    context.agents.add(edit.agent_id)
                yield {
                    "entity": str(edit.entity_id),
                    "sequence": edit.sequence,
                    "kind": edit.kind,
                    "base_revision": edit.base_revision,
                    "revision": edit.revision,
                    "user": ident(edit.user_id),
                    "via": edit.via,
                    "client": edit.client,
                    "agent": ident(edit.agent_id),
                    "reason": edit.reason,
                    "created_at": stamp(edit.created_at),
                    "body": edit.body,
                    "changes": edit.changes,
                }


def _key(line: dict[str, Any]) -> _Edit:
    return (
        line["sequence"],
        line["kind"],
        line["base_revision"],
        line["revision"],
        dt.datetime.fromisoformat(line["created_at"]),
    )


def _entries(lines: Iterable[dict[str, Any]]) -> Iterator[tuple[str, list[_Edit]]]:
    """Each entry's edits, without their documents, which a plan doesn't need."""
    for entity, edits in groupby(lines, key=lambda line: str(line["entity"])):
        yield entity, [_key(line) for line in edits]


def _here(entities: list[str]) -> dict[str, list[_Edit]]:
    """Each entry's edits here, by sequence."""
    here: dict[str, list[_Edit]] = {}
    rows = NotebookEdit.objects.filter(entity_id__in=entities).order_by("entity_id", "sequence")
    for entity, *edit in rows.values_list(
        "entity_id", "sequence", "kind", "base_revision", "revision", "created_at"
    ):
        here.setdefault(str(entity), []).append(tuple(edit))  # type: ignore[arg-type]
    return here


def _plan(context: members.Planning) -> dict[str, Any]:
    names = _ledgers.Names(context)
    section = {"entries": 0, "add": 0, "here": 0, "left": 0, "diverged": 0, "edits": 0}
    missing = set(context.notebook_bodies)
    seen: set[str] = set()
    for batch in batched(_entries(context.lines()), BATCH):
        here = _here([entity for entity, _ in batch])
        for entity, edits in batch:
            label = names.of(entity)
            section["entries"] += 1
            fate = context.fate(entity)
            if entity in seen or [e[0] for e in edits] != list(range(1, len(edits) + 1)):
                context.problems.append(
                    f"{label}'s notebook edits in the bundle aren't numbered from 1 in order. "
                    "Export it again from Iki."
                )
                continue
            seen.add(entity)
            if entity in missing and context.notebook_bodies[entity].issubset(e[3] for e in edits):
                missing.remove(entity)
            if fate is None:
                context.problems.append(
                    f"The bundle has notebook edits of {label}, which it doesn't carry. Export "
                    "it again from Iki."
                )
                continue
            if fate == EntityPlan.CONFLICT:
                # An entry in conflict brings none of its history.
                section["left"] += 1
                context.decisions[entity] = {"label": label, "action": "leave"}
                continue
            mine = here.get(entity, [])
            if edits[: len(mine)] != mine and mine[: len(edits)] != edits:
                if fate == EntityPlan.UPDATE:
                    context.problems.append(
                        f"{label}'s notebook was edited both here and where the bundle is from, "
                        "and Iki won't merge two edit histories: its new revisions would come "
                        f"without the checkpoints that made them. Import it into a project that "
                        f"hasn't {label}, or export the bundle without it."
                    )
                section["diverged"] += 1
                context.decisions[entity] = {"label": label, "action": "diverged"}
                continue
            added = len(edits) - len(mine)
            if added <= 0:
                section["here"] += 1
                context.decisions[entity] = {"label": label, "action": "keep"}
                continue
            section["add"] += 1
            section["edits"] += added
            context.decisions[entity] = {
                "label": label,
                "action": "add",
                "after": len(mine),
                "edits": added,
            }
    for entity in sorted(missing):
        context.problems.append(
            f"{names.of(entity)}'s notebook content in the bundle is missing some or all of its "
            "edits, so its history is incomplete and nothing was imported. "
            "Export it again from Iki."
        )
    return section


def _apply(context: members.Applying) -> dict[str, int]:
    adding = {
        entity: decision
        for entity, decision in context.decisions.items()
        if decision.get("action") == "add"
    }
    if not adding:
        return {"entries": 0, "edits": 0}
    # Nobody saves a draft of them while their edits are written, as a save takes its entry's
    # lock; one saved since the plan was checked stops it.
    list(
        Entity.objects.select_for_update(no_key=True)
        .filter(pk__in=list(adding))
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    here = _here(list(adding))
    for entity, decision in adding.items():
        if len(here.get(entity, [])) != decision["after"]:
            raise reading.BundleError(
                f"{decision['label']}'s notebook was edited while the import was applied, so "
                "nothing was imported. Plan it again."
            )
    ids = {str(old): str(new) for old, new in context.renamed.items()}
    written = 0
    checkpoints: dict[uuid.UUID, int] = {}
    for batch in batched(_coming(context.lines(), adding), WRITE):
        NotebookEdit.objects.bulk_create(_row(context, line, ids) for line in batch)
        for line in batch:
            if line["revision"] is not None:
                checkpoints[uuid.UUID(line["entity"])] = line["revision"]
        written += len(batch)
    # Searched by its latest checkpoint, as a checkpoint here would index it.
    notebook_search.rebuild_many([uuid.UUID(e) for e in sorted(adding)], force=True)
    notebooks.require_checkpoints(checkpoints)
    return {"entries": len(adding), "edits": written}


def _coming(lines: Iterable[dict[str, Any]], adding: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for line in lines:
        decision = adding.get(line["entity"])
        if decision is not None and line["sequence"] > decision["after"]:
            yield line


def _row(context: members.Applying, line: dict[str, Any], ids: dict[str, str]) -> NotebookEdit:
    return NotebookEdit(
        entity_id=line["entity"],
        sequence=line["sequence"],
        base_revision=line["base_revision"],
        revision=line["revision"],
        kind=line["kind"],
        user=context.user(line["user"]),
        via=line["via"],
        client=line["client"],
        agent=context.agent(line["agent"]),
        # Naming the registry entries it names as the entry's revisions do here.
        body=proof.renamed_in_document(line["body"], ids),
        changes=line["changes"],
        reason=line["reason"],
        created_at=line["created_at"],
    )


members.register(
    members.Member(name=NAME, line="notebookEdit", export=_export, plan=_plan, apply=_apply)
)

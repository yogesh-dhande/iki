"""The records a state is set on (ADR 0333): its ``evidence``.

A signed state can name the records its signatures are given on, such as the certificate
of analysis a lot is released on: each the members of one of its type's ``referred_by``
sets (ADR 0320) that its ``where`` is true of. The signing page shows them, and opens
each; each signature names each its signer can open, at the revision it's in with the
SHA-256 of its content then, and counts the others, as a guard's message does
(:func:`iki_server.entities.referrers.unseen_text`). A verification checks each record's
revision still holds that content.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

import structlog

from iki_server.entities import access, notebooks, referrers
from iki_server.entities.models import Entity, NotebookCaptureRow
from iki_server.org.calendar import CalendarDate, Evaluation
from iki_spec import rules as spec_rules
from iki_spec.model import Evidence, State

if TYPE_CHECKING:
    from iki_server.accounts.models import User

__all__ = ["Found", "find", "find_each", "pinned"]

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Found:
    """One of a state's evidence, for a record: the records it finds that whoever asked
    can open, in the order they were made, and how many more it found."""

    evidence: Evidence
    records: list[Entity]
    unseen: int
    revisions: Mapping[UUID, tuple[int, int | None]] = field(default_factory=dict)


def _readable(user: User, ids: set[UUID]) -> set[UUID]:
    """Check each evidence record's own links, even during a large import."""
    if not ids:
        return set()
    scope = (
        access.projects_read_now(user) if access.resolved_projects(user) is None else nullcontext()
    )
    with scope:
        records = access.visible_of(user, Entity, by_key=tuple(ids))
        return set(records.values_list("pk", flat=True))


def find(
    user: User, entity: Entity, state: State, *, evaluation: Evaluation | None = None
) -> list[Found]:
    """``state``'s evidence for ``entity``, as ``user`` may see it."""
    return find_each(user, [(entity, state)], evaluation=evaluation)[0]


def find_each(
    user: User, asks: Sequence[tuple[Entity, State]], *, evaluation: Evaluation | None = None
) -> list[list[Found]]:
    """:func:`find` for each of ``asks``, a page of records' at once: their sets are read
    together, whoever asks' access checked once, and each ``where`` evaluated once for
    every member it's asked of."""
    out = _notebook_children(user, asks)
    _add_notebook_results(user, asks, out)
    wanted = [
        (i, entity, state)
        for i, (entity, state) in enumerate(asks)
        if state.evidence and entity.owner_project_id is not None
    ]
    if not wanted:
        return out
    records = list({e.pk: e for _, e, _ in wanted}.values())
    names = {ev.referrers for _, _, st in wanted for ev in st.evidence.values()}
    batch = evaluation or Evaluation()
    calendars = {record.pk: batch.date_for(record.owner_project) for record in records}
    members = referrers.read(records, names, calendars=calendars).members
    every = {m.entity.pk for by in members.values() for ms in by.values() for m in ms}
    readable = _readable(user, every)
    # Each ``where``, for each type, over every member it's asked of: one evaluation.
    # A member is read as the record's set has it (its `changed_since` is the record's).
    asked: dict[tuple[str, str, str], dict[tuple[UUID, UUID], referrers.Member]] = defaultdict(dict)
    for _, entity, state in wanted:
        for ev in state.evidence.values():
            if evaluation is not None:
                declared = referrers.sets_of(entity.type)[ev.referrers]
                evaluation.record(calendars[entity.pk], f"referrers.{ev.referrers}", declared.where)
                evaluation.record(calendars[entity.pk], f"evidence.{ev.name}", ev.where)
            if ev.where is not None:
                key = (entity.type, ev.referrers, ev.where)
                for m in members.get(entity.pk, {}).get(ev.referrers, []):
                    asked[key][entity.pk, m.entity.pk] = m
    kept = {key: _where(*key, found, calendars) for key, found in asked.items()}
    for i, entity, state in wanted:
        for ev in state.evidence.values():
            found = members.get(entity.pk, {}).get(ev.referrers, [])
            if ev.where is not None:
                true_of = kept.get((entity.type, ev.referrers, ev.where), set())
                found = [m for m in found if (entity.pk, m.entity.pk) in true_of]
            shown = [m.entity for m in found if m.entity.pk in readable]
            out[i].append(Found(ev, shown, len(found) - len(shown)))
    return out


_NOTEBOOK_CHILDREN = Evidence(
    name="notebook_children",
    label="Child notebook entries",
    referrers="",
    description="Each child entry at the revision this signature covers.",
)


def _notebook_children(user: User, asks: Sequence[tuple[Entity, State]]) -> list[list[Found]]:
    out: list[list[Found]] = [[] for _ in asks]
    parents = {
        entity.pk for entity, state in asks if state.signatures and notebooks.is_entry(entity.type)
    }
    if not parents:
        return out
    children = list(notebooks.children(parents))
    readable = _readable(user, {c.pk for c in children})
    found: dict[UUID, list[Entity]] = defaultdict(list)
    hidden: dict[UUID, int] = defaultdict(int)
    for child in children:
        parent = child.part_of_id
        assert parent is not None  # noqa: S101 - queried by part_of
        if child.pk in readable:
            found[parent].append(child)
        else:
            hidden[parent] += 1
    for index, (entity, state) in enumerate(asks):
        if state.signatures and (found[entity.pk] or hidden[entity.pk]):
            out[index].append(Found(_NOTEBOOK_CHILDREN, found[entity.pk], hidden[entity.pk]))
    return out


_NOTEBOOK_RESULTS = Evidence(
    name="notebook_results",
    label="Captured notebook results",
    referrers="",
    description="Each captured result at the revision created from its source row.",
)


def _add_notebook_results(
    user: User, asks: Sequence[tuple[Entity, State]], out: list[list[Found]]
) -> None:
    parents = {
        entity.pk for entity, state in asks if state.signatures and notebooks.is_entry(entity.type)
    }
    if not parents:
        return
    links = list(
        NotebookCaptureRow.objects.filter(capture__entity_id__in=parents)
        .select_related("capture", "record")
        .order_by("capture_id", "row_id")
    )
    if not links:
        return
    readable = _readable(user, {link.record_id for link in links})
    records: dict[UUID, list[Entity]] = defaultdict(list)
    pinned: dict[UUID, tuple[int, int | None]] = {}
    hidden: dict[UUID, int] = defaultdict(int)
    for link in links:
        parent = link.capture.entity_id
        if link.record_id in readable:
            records[parent].append(link.record)
            pinned[link.record_id] = (link.revision, link.entry_revision)
        else:
            hidden[parent] += 1
    for index, (entity, state) in enumerate(asks):
        if state.signatures and (records[entity.pk] or hidden[entity.pk]):
            out[index].append(
                Found(_NOTEBOOK_RESULTS, records[entity.pk], hidden[entity.pk], pinned)
            )


def _where(
    type_name: str,
    name: str,
    where: str,
    members: dict[tuple[UUID, UUID], referrers.Member],
    calendars: Mapping[UUID, CalendarDate],
) -> set[tuple[UUID, UUID]]:
    """Those of a set's members, by the record they're in the set of and their ID, that
    ``where`` is true of. One it can't be worked out for isn't evidence: a signature names
    only what it was decided on."""
    if not members:
        return set()
    keys = list(members)
    schema = referrers.schema(type_name)["fields"][name]["items"]
    variables = {"member": schema, "now": {"type": "timestamp"}, "today": {"type": "timestamp"}}
    contexts = [{"member": members[k].data, **calendars[k[0]].variables} for k in keys]
    results = spec_rules.evaluate(variables, [(where, spec_rules.CONDITION)], contexts)
    kept = set()
    for key, (outcome,) in zip(keys, results, strict=True):
        if outcome.error is not None and not outcome.empty:
            log.warning("entities.evidence_unworkable", set=name, error=outcome.error)
        if outcome.error is None and outcome.value:
            kept.add(key)
    return kept


def pinned(found: Sequence[Found]) -> dict[str, Any]:
    """What a signature names of the evidence found: by name, its label, each record at its
    revision with the SHA-256 of its content then, and how many more it found that its
    signer can't open."""
    from iki_server.signatures import proof
    from iki_server.signatures.services import canonical_content

    out: dict[str, Any] = {}
    for each in found:
        records = []
        for record in each.records:
            if record.pk in each.revisions:
                revision, entry = each.revisions[record.pk]
            else:
                revision = record.revision
                entry = (
                    Entity.objects.values_list("revision", flat=True).get(pk=record.entry_id)
                    if record.entry_id is not None
                    else None
                )
            records.append(
                {
                    "id": str(record.pk),
                    "type": record.type,
                    "hrid": record.hrid,
                    "revision": revision,
                    "entry_revision": entry,
                    "content_sha256": proof.sha256(canonical_content(record, revision, entry)),
                }
            )
        out[each.evidence.name] = {
            "label": each.evidence.label,
            "records": records,
            "unseen": each.unseen,
        }
    return out

"""``assignments.ndjson`` (ADR 0378): who was asked to review each stage of the bundle's
records (ADR 0370's review assignments), by whom, by when, and where it stands: active,
done at which revision, or needing a substitute and why.

An assignment goes with its record. For a record the import makes, its assignments come
as they were, with the people mapped. For one here already, an assignment the stage hasn't
here comes; one it has here stays as it is here, the routing being this deployment's to
change once the record is here: the plan says which differ. A record in conflict brings
none. The source's changes to them are in ``audit.ndjson`` (``review.assigned`` and the
rest), as provenance.

Nothing is announced: an imported assignment tells nobody it's ready, and its reviewer's
eligibility isn't worked out again. A reviewer who can't sign here is substituted as any
other who lost eligibility is. Each one's stage must be one of its record's pinned
procedure, which ``procedures.ndjson`` brings first: applying checks it, once the records
are written.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from itertools import batched
from typing import Any

from iki_server.bundles import members
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import stamp
from iki_server.bundles.models import EntityPlan, ImportPerson
from iki_server.entities.models import Entity
from iki_server.reviews import assignments as routing
from iki_server.reviews.models import Assignment
from iki_spec.bundles import reading


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    for batch in batched(sorted(context.entities), _ledgers.BATCH):
        rows = Assignment.objects.filter(entity_id__in=batch).order_by("entity_id", "stage")
        by_entity: dict[uuid.UUID, list[Assignment]] = {}
        for row in rows:
            by_entity.setdefault(row.entity_id, []).append(row)
            context.people.update((row.assignee_id, row.assigned_by_id))
        for entity in batch:
            if entity in by_entity:
                yield {
                    "entity": str(entity),
                    "assignments": [_assignment(a) for a in by_entity[entity]],
                }


def _assignment(a: Assignment) -> dict[str, Any]:
    return {
        "id": str(a.pk),
        "stage": a.stage,
        "assignee": str(a.assignee_id),
        "assigned_by": str(a.assigned_by_id),
        "due_at": stamp(a.due_at),
        "version": a.version,
        "active": a.active,
        "invalid_reason": a.invalid_reason,
        "completed_revision": a.completed_revision,
    }


def _plan(context: members.Planning) -> dict[str, Any]:
    names = _ledgers.Names(context)
    section = {"records": 0, "assignments": 0, "here": 0, "differ": 0, "left": 0}
    people = _people(context)
    for batch in batched(context.lines(), _ledgers.BATCH):
        ids = [line["entity"] for line in batch]
        here: dict[tuple[str, str], Assignment] = {
            (str(a.entity_id), a.stage): a for a in Assignment.objects.filter(entity_id__in=ids)
        }
        wanted = [a["id"] for line in batch for a in line["assignments"]]
        taken = {
            str(pk): (str(e), s)
            for pk, e, s in Assignment.objects.filter(pk__in=wanted).values_list(
                "pk", "entity_id", "stage"
            )
        }
        for line in batch:
            entity = line["entity"]
            label = names.of(entity)
            fate = context.fate(entity)
            if fate is None:
                raise reading.BundleError(
                    "The bundle's review assignments name a record it doesn't hold."
                )
            if fate == EntityPlan.CONFLICT:
                section["left"] += len(line["assignments"])
                context.decisions[entity] = {"label": label, "action": "leave"}
                continue
            adds: list[str] = []
            differ: list[str] = []
            for a in line["assignments"]:
                kept = here.get((entity, a["stage"]))
                if kept is None:
                    if a["id"] in taken:
                        raise reading.BundleError(
                            f"{label}'s review assignment {a['id']} is another record's here."
                        )
                    adds.append(a["id"])
                elif _same(a, kept, people):
                    section["here"] += 1
                else:
                    differ.append(a["stage"])
            section["differ"] += len(differ)
            if not adds:
                context.decisions[entity] = {"label": label, "action": "keep", "differ": differ}
                continue
            section["records"] += 1
            section["assignments"] += len(adds)
            context.decisions[entity] = {
                "label": label,
                "action": "add",
                "assignments": sorted(adds),
                "differ": differ,
            }
    return section


def _people(context: members.Planning) -> dict[str, uuid.UUID | None]:
    """Who each of the bundle's people is here, as the plan matched them: None for one who'll
    be a placeholder."""
    return {
        str(source): user
        for source, user in ImportPerson.objects.filter(bundle_import=context.made).values_list(
            "source_id", "user_id"
        )
    }


def _same(a: dict[str, Any], here: Assignment, people: dict[str, uuid.UUID | None]) -> bool:
    """Whether the bundle's assignment is the one here, as it is here."""
    return (
        a["id"] == str(here.pk)
        and people.get(a["assignee"]) == here.assignee_id
        and people.get(a["assigned_by"]) == here.assigned_by_id
        and dt.datetime.fromisoformat(a["due_at"]) == here.due_at
        and (a["version"], a["active"], a["invalid_reason"], a["completed_revision"])
        == (here.version, here.active, here.invalid_reason, here.completed_revision)
    )


def _apply(context: members.Applying) -> dict[str, int]:
    written = {"records": 0, "assignments": 0}
    for batch in batched(context.lines(), _ledgers.BATCH):
        adding = [
            line
            for line in batch
            if context.decisions.get(line["entity"], {}).get("action") == "add"
        ]
        if not adding:
            continue
        rows: list[Assignment] = []
        for line in adding:
            decision = context.decisions[line["entity"]]
            wanted = set(decision["assignments"])
            rows.extend(
                _row(context, line["entity"], a) for a in line["assignments"] if a["id"] in wanted
            )
            _check_stages(line["entity"], decision["label"], wanted, line["assignments"])
        Assignment.objects.bulk_create(rows)
        written["records"] += len(adding)
        written["assignments"] += len(rows)
    return written


def _check_stages(
    entity_id: str, label: str, wanted: set[str], assignments: list[dict[str, Any]]
) -> None:
    """Each assignment's stage is one of its record's pinned procedure here: the version it
    was pinned to where it's from, which the import installed or found here."""
    entity = Entity.objects.get(pk=entity_id)
    plan = routing.plan_of(entity)
    for a in assignments:
        if a["id"] not in wanted:
            continue
        if plan is None or a["stage"] not in plan.stages:
            raise reading.BundleError(
                f"{label}'s review assignment is for the stage {a['stage']}, which its pinned "
                "review procedure hasn't got, so nothing was imported. Export it again from Iki."
            )


def _row(context: members.Applying, entity: str, a: dict[str, Any]) -> Assignment:
    assignee, assigned_by = context.user(a["assignee"]), context.user(a["assigned_by"])
    if assignee is None or assigned_by is None:
        raise reading.BundleError("A review assignment names someone the bundle doesn't.")
    return Assignment(
        id=a["id"],
        entity_id=entity,
        stage=a["stage"],
        assignee=assignee,
        assigned_by=assigned_by,
        due_at=a["due_at"],
        version=a["version"],
        active=a["active"],
        invalid_reason=a["invalid_reason"],
        completed_revision=a["completed_revision"],
    )


members.register(
    members.Member(
        name="assignments",
        line="reviewAssignments",
        export=_export,
        plan=_plan,
        apply=_apply,
    )
)

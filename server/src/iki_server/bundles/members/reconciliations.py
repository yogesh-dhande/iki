"""``reconciliations.ndjson`` (ADR 0378): each count of the bundle's containers (ADR 0180):
what was recorded in each position when it started, what was scanned where and by whom,
what was decided about each finding, and every observation, oldest first, as it was
recorded. The moves and removals its completion made are the records' storage events, in
``storage.ndjson``.

A count goes with its container: whole, as it was, for one that isn't here; for one here
already, nothing if it's here as it is, or the rest of it when it's still open here and
everything observed here is where the bundle's observations started (it went on where the
bundle is from). Iki never merges two counts that went their own ways: the plan says so.
A container in conflict brings none.

The records a count names go with the bundle when they're the project's, and must be here
already when they aren't. The people its observations' snapshots name, as who scanned or
decided, are named as they are here, as every value naming a person is.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterator
from itertools import batched
from typing import Any

from iki_server.bundles import members
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import ident, stamp
from iki_server.bundles.models import EntityPlan
from iki_server.core.postgresql import cursors
from iki_server.storage.models import (
    ObservationEvent,
    ReceiptStatus,
    Reconciliation,
    ReconciliationLine,
)
from iki_spec.bundles import reading

#: The keys of an observation's snapshots that name a person.
_PEOPLE = ("scanned_by", "resolved_by", "cancelled_by")


def _follow(entities: Collection[uuid.UUID]) -> set[uuid.UUID]:
    return set(
        ReconciliationLine.objects.filter(
            reconciliation__container_id__in=list(entities), entity__isnull=False
        ).values_list("entity_id", flat=True)
    )


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    counts = Reconciliation.objects.filter(container_id__in=list(context.entities)).order_by(
        "container_id", "started_at", "id"
    )
    with cursors.rows(counts, _ledgers.BATCH) as scan:
        for batch in batched(scan, _ledgers.BATCH):
            ids = [r.pk for r in batch]
            lines: dict[uuid.UUID, list[ReconciliationLine]] = {}
            for line in ReconciliationLine.objects.filter(reconciliation_id__in=ids).order_by("id"):
                lines.setdefault(line.reconciliation_id, []).append(line)
            seen: dict[uuid.UUID, list[ObservationEvent]] = {}
            for o in ObservationEvent.objects.filter(reconciliation_id__in=ids).order_by(
                "created_at", "id"
            ):
                assert o.reconciliation_id is not None  # noqa: S101 - filtered so
                seen.setdefault(o.reconciliation_id, []).append(o)
            for r in batch:
                yield _count(context, r, lines.get(r.pk, []), seen.get(r.pk, []))


def _count(
    context: members.Exporting,
    r: Reconciliation,
    lines: list[ReconciliationLine],
    observations: list[ObservationEvent],
) -> dict[str, Any]:
    context.people.update(
        p for p in (r.started_by_id, r.completed_by_id, r.cancelled_by_id) if p is not None
    )
    for line in lines:
        context.people.update(p for p in (line.scanned_by_id, line.resolved_by_id) if p)
        if line.entity_id is not None:
            context.references.add(line.entity_id)
    for o in observations:
        context.people.add(o.actor_id)
        context.people.update(_named(o.before) | _named(o.after))
    return {
        "id": str(r.pk),
        "container": str(r.container_id),
        "status": r.status,
        "plan_revision": r.plan_revision,
        "note": r.note,
        "started_by": str(r.started_by_id),
        "started_at": stamp(r.started_at),
        "completed_by": ident(r.completed_by_id),
        "completed_at": stamp(r.completed_at),
        "cancelled_by": ident(r.cancelled_by_id),
        "cancel_reason": r.cancel_reason,
        "operation": str(r.operation),
        "lines": [_line(line) for line in lines],
        "observations": [_observation(o) for o in observations],
    }


def _named(snapshot: dict[str, Any] | None) -> set[uuid.UUID]:
    """The people an observation's snapshot names."""
    out: set[uuid.UUID] = set()
    for key in _PEOPLE:
        value = (snapshot or {}).get(key)
        if isinstance(value, str):
            try:
                out.add(uuid.UUID(value))
            except ValueError:
                continue
    return out


def _line(line: ReconciliationLine) -> dict[str, Any]:
    return {
        "id": str(line.pk),
        "entity": ident(line.entity_id),
        "code": line.code,
        "checked_out": line.checked_out,
        "expected_row": line.expected_row,
        "expected_column": line.expected_column,
        "found_row": line.found_row,
        "found_column": line.found_column,
        "scanned_by": ident(line.scanned_by_id),
        "scanned_at": stamp(line.scanned_at),
        "line_revision": line.line_revision,
        "current_observation": ident(line.current_observation_id),
        "resolved_finding": line.resolved_finding,
        "reviewed_observation": ident(line.reviewed_observation_id),
        "resolution": line.resolution,
        "note": line.note,
        "resolved_position": line.resolved_position,
        "resolved_by": ident(line.resolved_by_id),
        "resolved_at": stamp(line.resolved_at),
    }


def _observation(o: ObservationEvent) -> dict[str, Any]:
    return {
        "id": str(o.pk),
        "line_id": ident(o.line_id),
        "kind": o.kind,
        "before": o.before,
        "after": o.after,
        "actor": str(o.actor_id),
        "created_at": stamp(o.created_at),
        "operation": str(o.operation),
        "revision": o.revision,
        "previous": ident(o.previous_id),
        "reason": o.reason,
    }


# --- Plan --------------------------------------------------------------------------------------


def _plan(context: members.Planning) -> dict[str, Any]:
    names = _ledgers.Names(context)
    section = {"counts": 0, "observations": 0, "here": 0, "conflicts": 0, "left": 0}
    for batch in batched(context.lines(), _ledgers.BATCH):
        ids = [line["id"] for line in batch]
        kept = {str(r.pk): r for r in Reconciliation.objects.filter(pk__in=ids)}
        seen = _observed(ids)
        open_here = {
            str(container): str(pk)
            for container, pk in Reconciliation.objects.filter(
                container_id__in=[line["container"] for line in batch],
                status=ReceiptStatus.OPEN,
            ).values_list("container_id", "pk")
        }
        for line in batch:
            container = line["container"]
            label = names.of(container)
            fate = context.fate(container)
            if fate is None:
                raise reading.BundleError(
                    "The bundle's reconciliations name a container it doesn't hold."
                )
            if fate == EntityPlan.CONFLICT:
                section["left"] += 1
                context.decisions[line["id"]] = {"label": label, "action": "leave"}
                continue
            here = kept.get(line["id"])
            if here is not None and str(here.container_id) != container:
                raise reading.BundleError(
                    f"The bundle's count of {label} is a count of another container here."
                )
            there = [o["id"] for o in line["observations"]]
            adds = _ledgers.appended(seen.get(line["id"], []), there)
            if here is not None and not adds and _as_here(line, here):
                section["here"] += 1
                context.decisions[line["id"]] = {"label": label, "action": "keep"}
                continue
            if here is not None and (
                adds is None
                or here.status != ReceiptStatus.OPEN
                or here.plan_revision > line["plan_revision"]
            ):
                section["conflicts"] += 1
                context.problems.append(
                    f"{label}'s count of {_started(line)} went on both here and where the "
                    "bundle is from, and Iki won't merge two counts: import it into a project "
                    f"that hasn't {label}, or export the bundle without it."
                )
                context.decisions[line["id"]] = {"label": label, "action": "conflict"}
                continue
            if (
                here is None
                and line["status"] == ReceiptStatus.OPEN
                and container in open_here
                and open_here[container] != line["id"]
            ):
                section["conflicts"] += 1
                context.problems.append(
                    f"{label} is being counted here, and its count of {_started(line)} is still "
                    f"open where the bundle is from: a container is counted once at a time. "
                    f"Complete or cancel the count of {label} here, then plan the import again."
                )
                context.decisions[line["id"]] = {"label": label, "action": "conflict"}
                continue
            named = {x["entity"] for x in line["lines"] if x["entity"] is not None}
            for gone in sorted(_ledgers.missing(context, named)):
                context.problems.append(
                    f"{label}'s count of {_started(line)} names {names.of(gone)}, which isn't "
                    f"in the bundle or here: import {names.of(gone)} first, or export it with "
                    f"{label}."
                )
            new = adds or []
            section["counts"] += 1
            section["observations"] += len(new)
            context.decisions[line["id"]] = {
                "label": label,
                "action": "add" if here is None else "update",
                "observations": len(new),
            }
    return section


def _started(line: dict[str, Any]) -> str:
    return str(line["started_at"])[:10]


def _observed(counts: list[str]) -> dict[str, list[str]]:
    """Each count's observations here, by ID, oldest first."""
    found: dict[str, list[str]] = {}
    rows = ObservationEvent.objects.filter(reconciliation_id__in=counts).order_by(
        "created_at", "id"
    )
    for count, event in rows.values_list("reconciliation_id", "id"):
        found.setdefault(str(count), []).append(str(event))
    return found


def _as_here(line: dict[str, Any], here: Reconciliation) -> bool:
    """Whether the bundle's count is the one here as it is, by what it says of itself and of
    each line: who did what is the observations', which are the same already."""
    lines = {
        str(x.pk): x.line_revision
        for x in ReconciliationLine.objects.filter(reconciliation=here).only("line_revision")
    }
    return (line["status"], line["plan_revision"]) == (
        here.status,
        here.plan_revision,
    ) and lines == {x["id"]: x["line_revision"] for x in line["lines"]}


# --- Apply -------------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    written = {"counts": 0, "observations": 0, "lines": 0}
    for batch in batched(context.lines(), _ledgers.BATCH):
        for line in batch:
            decision = context.decisions.get(line["id"], {})
            action = decision.get("action")
            if action not in ("add", "update"):
                continue
            here = (
                Reconciliation.objects.select_for_update().filter(pk=line["id"]).first()
                if action == "update"
                else None
            )
            seen = _observed([line["id"]]).get(line["id"], [])
            adds = _ledgers.appended(seen, [o["id"] for o in line["observations"]])
            if (
                (action == "add") != (here is None)
                or adds is None
                or len(adds) != decision["observations"]
                or (here is not None and here.status != ReceiptStatus.OPEN)
            ):
                raise reading.BundleError(
                    f"{decision['label']} was counted here while the import was applied, so "
                    "nothing was imported. Plan it again."
                )
            count = _row(context, line)
            if here is None:
                count.save(force_insert=True)
            else:
                count.save(force_update=True)
                ReconciliationLine.objects.filter(reconciliation=count).delete()
            new = set(adds)
            # Oldest first: each names the one before it, which must be here already.
            ObservationEvent.objects.bulk_create(
                _observation_row(context, count, o) for o in line["observations"] if o["id"] in new
            )
            ReconciliationLine.objects.bulk_create(
                _line_row(context, count, x) for x in line["lines"]
            )
            written["counts"] += 1
            written["observations"] += len(new)
            written["lines"] += len(line["lines"])
    return written


def _person(context: members.Applying, source: str | None) -> Any:  # noqa: ANN401 - a User or None
    found = context.user(source)
    if source is not None and found is None:
        raise reading.BundleError("A count names someone the bundle doesn't.")
    return found


def _row(context: members.Applying, line: dict[str, Any]) -> Reconciliation:
    return Reconciliation(
        id=line["id"],
        container_id=line["container"],
        status=line["status"],
        plan_revision=line["plan_revision"],
        note=line["note"],
        started_by=_person(context, line["started_by"]),
        started_at=line["started_at"],
        completed_by=_person(context, line["completed_by"]),
        completed_at=line["completed_at"],
        cancelled_by=_person(context, line["cancelled_by"]),
        cancel_reason=line["cancel_reason"],
        operation=line["operation"],
    )


def _line_row(
    context: members.Applying, count: Reconciliation, x: dict[str, Any]
) -> ReconciliationLine:
    return ReconciliationLine(
        id=x["id"],
        reconciliation=count,
        entity_id=x["entity"],
        code=x["code"],
        checked_out=x["checked_out"],
        expected_row=x["expected_row"],
        expected_column=x["expected_column"],
        found_row=x["found_row"],
        found_column=x["found_column"],
        scanned_by=_person(context, x["scanned_by"]),
        scanned_at=x["scanned_at"],
        line_revision=x["line_revision"],
        current_observation_id=x["current_observation"],
        resolved_finding=x["resolved_finding"],
        reviewed_observation_id=x["reviewed_observation"],
        resolution=x["resolution"],
        note=x["note"],
        resolved_position=x["resolved_position"],
        resolved_by=_person(context, x["resolved_by"]),
        resolved_at=x["resolved_at"],
    )


def _observation_row(
    context: members.Applying, count: Reconciliation, o: dict[str, Any]
) -> ObservationEvent:
    return ObservationEvent(
        id=o["id"],
        reconciliation=count,
        line_id=o["line_id"],
        kind=o["kind"],
        before=_snapshot(context, o["before"]),
        after=_snapshot(context, o["after"]),
        actor=_person(context, o["actor"]),
        created_at=o["created_at"],
        operation=o["operation"],
        revision=o["revision"],
        previous_id=o["previous"],
        reason=o["reason"],
    )


def _snapshot(context: members.Applying, snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """A snapshot naming its people as they are here."""
    if snapshot is None:
        return None
    out = dict(snapshot)
    for key in _PEOPLE:
        value = out.get(key)
        if isinstance(value, str) and (found := context.user(value)) is not None:
            out[key] = str(found.pk)
    return out


members.register(
    members.Member(
        name="reconciliations",
        line="reconciliation",
        export=_export,
        plan=_plan,
        apply=_apply,
        follow=_follow,
    )
)

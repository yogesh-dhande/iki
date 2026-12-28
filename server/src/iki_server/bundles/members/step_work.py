"""``steps.ndjson`` (ADR 0378): the bench work done from the steps of the bundle's
notebook entries (ADR 0335), a line each: the step and idempotency key, who did it, through
which agent and means, when, and what it did: the draw from a record's amount, the analysis
run or batch launched, or the request sent.

Work keeps its ID, its time and its people, mapped as every author is: the person it was
done as, and the agent that did it for them, if one did.

**A draw is a row with two ends.** Its entry is one project's, and the stock it drew from
may be another's, whose ledger (``amounts.ndjson``) carries the draw. So the bundle of each
project holding an end carries the line, by its ID: an entry's bundle, its entries' work;
a stock's bundle, the work done by drawing from its records. An import writes the row once
both ends are where it's imported. Until then the plan lists it as waiting for the other
project, by its ID and slug where the bundle is from, and doesn't stop the import: it's kept
and written once the other end is here, whatever import brings it (:mod:`..waiting`). A
second bundle with the same work adds nothing, and one whose work differs from what's here
is a problem.

**What a run or batch launched is kept.** A run goes with the bundle when it has finished,
as the runs of the work it records are followed, and the row names it. A run that hadn't
finished, and a batch (which stays a deployment's own), stay where they were. The row then
arrives naming them as facts (``imported``: their ID, HRID, action, status or size, and the
deployment they're at), as a run keeps its batch's (ADR 0096), and the step shows them,
without a page here. A request is the entry's project's record, and goes with it.

Nothing is redone on import: no draw, run or request is made again.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterator, Mapping
from itertools import batched
from typing import Any

from django.db.models import F, Q

from iki_server.amounts.models import Movement
from iki_server.bundles import members
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import ident, stamp
from iki_server.bundles.models import EntityPlan
from iki_server.entities.models import Entity, NotebookStepWork
from iki_server.org.models import Project
from iki_server.runs.models import ActionRun, RunBatch
from iki_spec.bundles import reading

NAME = "steps"
#: Work planned or written at a time.
BATCH = 500
#: What a plan does with an end that is, or will be, where the bundle is imported.
_COMING = (EntityPlan.NEW, EntityPlan.UPDATE, EntityPlan.SKIP)


def _follow(entities: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """What the entries' work names in their own projects: the requests it sent, the stock it
    drew, and the runs it launched, alone or as a batch. Another project's stock isn't
    followed: the draw waits for it where it's imported."""
    work = NotebookStepWork.objects.filter(entity_id__in=list(entities))
    named = set(work.filter(request__isnull=False).values_list("request_id", flat=True))
    named |= set(
        work.filter(movement__entity__owner_project=F("entity__owner_project")).values_list(
            "movement__entity_id", flat=True
        )
    )
    named |= set(work.filter(run__isnull=False).values_list("run_id", flat=True))
    named |= set(
        ActionRun.objects.filter(
            batch__in=work.filter(batch__isnull=False).values("batch_id")
        ).values_list("pk", flat=True)
    )
    return named


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    found: set[uuid.UUID] = set()
    for batch in batched(sorted(context.entities), BATCH):
        found |= set(
            NotebookStepWork.objects.filter(
                Q(entity_id__in=batch) | Q(movement__entity_id__in=batch)
            ).values_list("pk", flat=True)
        )
    for batch in batched(sorted(found), BATCH):
        works = (
            NotebookStepWork.objects.filter(pk__in=batch)
            .select_related("entity__owner_project", "movement__entity__owner_project")
            .select_related("run", "batch")
            .order_by("pk")
        )
        for w in works:
            context.people.add(w.user_id)
            if w.agent_id is not None:
                context.agents.add(w.agent_id)
            if w.request_id is not None and w.entity_id in context.entities:
                context.references.add(w.request_id)
            yield {
                "id": str(w.pk),
                "entity": str(w.entity_id),
                "project": _project(w.entity.owner_project),
                "block_id": str(w.block_id),
                "key": str(w.key),
                "kind": w.kind,
                "user": str(w.user_id),
                "agent": ident(w.agent_id),
                "via": w.via,
                "client": w.client,
                "created_at": stamp(w.created_at),
                "movement": _movement(w.movement) if w.movement is not None else None,
                "run": _run(context, w),
                "batch": _batch(w),
                "request": ident(w.request_id),
            }


def _project(project: Project | None) -> dict[str, str] | None:
    """Where an end is: what a plan names the project it waits for by."""
    return members.project_of(project) if project is not None else None


def _movement(m: Movement) -> dict[str, Any]:
    return {
        "id": str(m.pk),
        "entity": str(m.entity_id),
        "project": _project(m.entity.owner_project),
    }


def _run(context: members.Exporting, w: NotebookStepWork) -> dict[str, Any] | None:
    if w.run is not None:
        return {
            "id": str(w.run.pk),
            "hrid": w.run.hrid,
            "action": w.run.action,
            "status": w.run.status,
            "carried": w.run.pk in context.runs,
            "at": None,
        }
    kept = w.imported.get("run")
    return {**kept, "carried": False} if kept else None


def _batch(w: NotebookStepWork) -> dict[str, Any] | None:
    if w.batch is not None:
        b = w.batch
        return {"id": str(b.pk), "hrid": b.hrid, "action": b.action, "size": b.size, "at": None}
    return w.imported.get("batch") or None


# --- Plan ---------------------------------------------------------------------------------------


class _Ends:
    """Whether a line's ends are, or will be, where the bundle is imported: ``fate`` says what
    the import does with one of its records (``EntityPlan``), None for one it hasn't."""

    def __init__(self, fate: Callable[[str], str | None], lines: list[dict[str, Any]]) -> None:
        self._fate = fate
        named = {line["entity"] for line in lines} | {
            line["request"] for line in lines if line["request"]
        }
        self._entities = {
            str(i) for i in Entity.objects.filter(pk__in=named).values_list("pk", flat=True)
        }
        movements = [line["movement"]["id"] for line in lines if line["movement"]]
        self.movements = {
            str(i) for i in Movement.objects.filter(pk__in=movements).values_list("pk", flat=True)
        }
        runs = [line["run"]["id"] for line in lines if line["run"]]
        self.runs = {
            str(i) for i in ActionRun.objects.filter(pk__in=runs).values_list("pk", flat=True)
        }
        batches = [line["batch"]["id"] for line in lines if line["batch"]]
        self.batches = {
            str(i) for i in RunBatch.objects.filter(pk__in=batches).values_list("pk", flat=True)
        }

    def record(self, entity_id: str) -> str:
        """``here``, ``conflict`` or ``absent``: a record in conflict brings none of its
        history, and one absent waits for its project's bundle."""
        fate = self._fate(entity_id)
        if fate == EntityPlan.CONFLICT:
            return "conflict"
        if fate in _COMING or entity_id in self._entities:
            return "here"
        return "absent"

    def movement(self, line: dict[str, Any]) -> str:
        m = line["movement"]
        if m["id"] in self.movements:
            return "here"
        # Its stock's ledger comes whole with it, in amounts.ndjson.
        return self.record(m["entity"])


def _plan(context: members.Planning) -> dict[str, Any]:
    names = _ledgers.Names(context)
    section: dict[str, Any] = {
        "work": 0,
        "add": 0,
        "here": 0,
        "left": 0,
        "conflicts": 0,
        # Work whose run or batch stays where it was, kept on it as facts.
        "kept_as_facts": 0,
    }
    waiting = members.Waiting()
    for batch in batched(context.lines(), BATCH):
        lines = list(batch)
        ends = _Ends(context.fate, lines)
        here = _here(lines)
        for line in lines:
            section["work"] += 1
            label = _label(line, names.of(line["entity"]))
            decision = _decide(line, ends, here)
            decision["label"] = label
            action = decision["action"]
            if action == "conflict":
                section["conflicts"] += 1
                context.problems.append(
                    f"{label[0].upper()}{label[1:]} is here already, and isn't the same work: "
                    "Iki won't merge two records of a step's work. Import it into a project "
                    f"that hasn't {names.of(line['entity'])}, or export the bundle without it."
                )
            elif action == "wait":
                gone = decision.pop("absent")
                decision = members.waiting(
                    waiting.add(label, decision.pop("waiting_for"), [names.of(g) for g in gone]),
                    members.Ends(entities=tuple(gone)),
                    label=label,
                )
            elif action in ("leave", "keep"):
                section["left" if action == "leave" else "here"] += 1
            else:
                section["add"] += 1
                if decision.get("run") == "facts" or decision.get("batch") == "facts":
                    section["kept_as_facts"] += 1
            context.decisions[line["id"]] = decision
    return {**section, "waiting": waiting.section()}


def _label(line: dict[str, Any], entry: str) -> str:
    return f"the {_WHAT[line['kind']]} for a step of {entry}"


def _here(lines: list[dict[str, Any]]) -> dict[str, NotebookStepWork]:
    """The work here with the lines' IDs, or their entries' and keys."""
    return {
        str(w.pk): w
        for w in NotebookStepWork.objects.filter(
            Q(pk__in=[line["id"] for line in lines])
            | Q(
                entity_id__in=[line["entity"] for line in lines],
                key__in=[line["key"] for line in lines],
            )
        )
    }


_WHAT = {"draw": "draw", "run": "analysis", "batch": "analyses", "request": "request"}


def _decide(line: dict[str, Any], ends: _Ends, here: dict[str, NotebookStepWork]) -> dict[str, Any]:
    found = here.get(line["id"]) or next(
        (
            w
            for w in here.values()
            if str(w.entity_id) == line["entity"] and str(w.key) == line["key"]
        ),
        None,
    )
    if found is not None:
        same = (
            str(found.pk) == line["id"]
            and str(found.entity_id) == line["entity"]
            and str(found.block_id) == line["block_id"]
            and found.kind == line["kind"]
        )
        return {"action": "keep" if same else "conflict"}
    entry = ends.record(line["entity"])
    if entry == "conflict":
        return {"action": "leave"}
    if entry == "absent":
        return _waits(line["project"], line["entity"])
    decision: dict[str, Any] = {"action": "add"}
    if line["movement"]:
        stock = ends.movement(line)
        if stock == "conflict":
            return {"action": "leave"}
        if stock == "absent":
            return _waits(line["movement"]["project"], line["movement"]["entity"])
    if line["request"]:
        sent = ends.record(line["request"])
        if sent == "conflict":
            return {"action": "leave"}
        if sent == "absent":
            return _waits(line["project"], line["request"])
    if line["run"]:
        ran = line["run"]["carried"] or line["run"]["id"] in ends.runs
        decision["run"] = "link" if ran else "facts"
    if line["batch"]:
        decision["batch"] = "link" if line["batch"]["id"] in ends.batches else "facts"
    return decision


def _waits(project: dict[str, str] | None, record: str) -> dict[str, Any]:
    """Work that waits for the record of another project: until its ledger is here, for a
    draw's stock."""
    return {"action": "wait", "waiting_for": project, "absent": [record]}


# --- Apply --------------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    written = {"work": 0, "kept_as_facts": 0}
    for batch in batched(context.lines(), BATCH):
        for line in batch:
            decision = context.decisions.get(line["id"], {})
            if decision.get("action") == "wait":
                context.wait(line["id"], line, decision)
        adding = [
            line for line in batch if context.decisions.get(line["id"], {}).get("action") == "add"
        ]
        if not adding:
            continue
        # Its entries are locked while their work is written, as recording work locks one.
        list(
            Entity.objects.select_for_update(no_key=True)
            .filter(pk__in=sorted({line["entity"] for line in adding}))
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        taken = NotebookStepWork.objects.filter(
            Q(pk__in=[line["id"] for line in adding])
            | Q(
                entity_id__in=[line["entity"] for line in adding],
                key__in=[line["key"] for line in adding],
            )
        )
        if taken.exists():
            label = context.decisions[adding[0]["id"]]["label"]
            raise reading.BundleError(
                f"Work was recorded against a step while the import was applied ({label} or "
                "another), so nothing was imported. Plan it again."
            )
        rows = [_row(context, line, context.decisions[line["id"]]) for line in adding]
        NotebookStepWork.objects.bulk_create(rows)
        written["work"] += len(rows)
        written["kept_as_facts"] += sum(1 for row in rows if row.imported.keys() - {"import"})
    return written


def _row(
    context: members.Applying | members.Completing,
    line: dict[str, Any],
    decision: Mapping[str, Any],
) -> NotebookStepWork:
    user = context.user(line["user"])
    if user is None:
        raise reading.BundleError(f"The bundle doesn't say who did {decision['label']}.")
    imported: dict[str, Any] = {"import": str(context.made.pk)}
    run_id = batch_id = None
    if line["run"]:
        if decision.get("run") == "link":
            run_id = line["run"]["id"]
        else:
            imported["run"] = _kept(context, line["run"], "status")
    if line["batch"]:
        if decision.get("batch") == "link":
            batch_id = line["batch"]["id"]
        else:
            imported["batch"] = _kept(context, line["batch"], "size")
    return NotebookStepWork(
        id=line["id"],
        entity_id=line["entity"],
        block_id=line["block_id"],
        key=line["key"],
        kind=line["kind"],
        movement_id=line["movement"]["id"] if line["movement"] else None,
        run_id=run_id,
        batch_id=batch_id,
        request_id=line["request"],
        user=user,
        agent=context.agent(line["agent"]),
        via=line["via"],
        client=line["client"],
        created_at=line["created_at"],
        imported=imported,
    )


def _kept(
    context: members.Applying | members.Completing, kept: dict[str, Any], extra: str
) -> dict[str, Any]:
    """A run or batch that stays where it was, as the line says it was there."""
    return {
        "id": kept["id"],
        "hrid": kept["hrid"],
        "action": kept["action"],
        extra: kept[extra],
        "at": kept["at"] or context.made.trusted_as,
    }


def _complete(context: members.Completing, waits: list[members.Wait]) -> dict[str, members.Outcome]:
    """Work an import left waiting, now that its other end is here: written whole, as that
    import would have, or here already, the other project's bundle having carried it too."""
    lines = [w.line for w in waits]
    # While an import is planned, what it brings counts as here.
    ends = _Ends(lambda i: EntityPlan.NEW if context.coming(i) else None, lines)
    here = _here(lines)
    said: dict[str, members.Outcome] = {}
    adding: list[NotebookStepWork] = []
    for wait in waits:
        line = wait.line
        decision = _decide(line, ends, here)
        action = decision["action"]
        label = wait.decision.get("label") or line["id"]
        if action == "keep":
            said[wait.key] = (members.HERE, "")
        elif action == "conflict":
            said[wait.key] = (
                members.CONFLICT,
                f"{label[0].upper()}{label[1:]} is here already, and isn't the same work: Iki "
                "won't merge two records of a step's work.",
            )
        elif action == "add" and _drawn(context, ends, line):
            adding.append(_row(context, line, {**decision, "label": label}))
            said[wait.key] = (members.WRITTEN, "")
        else:
            said[wait.key] = (members.STILL, "")
    if context.write and adding:
        list(
            Entity.objects.select_for_update(no_key=True)
            .filter(pk__in=sorted({w.entity_id for w in adding}))
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        NotebookStepWork.objects.bulk_create(adding)
    return said


def _drawn(context: members.Completing, ends: _Ends, line: dict[str, Any]) -> bool:
    """Whether a draw's movement is here (or its stock comes, while an import is planned):
    its stock may be here with its ledger still waiting, as a ledger in conflict does."""
    m = line["movement"]
    return not m or m["id"] in ends.movements or context.coming(m["entity"])


def _joins(project: Project) -> set[uuid.UUID]:
    """For a move (ADR 0380): the projects whose stock the project's entries drew from, and
    those whose entries drew from its stock. A draw is both bundles', so the two are applied
    together and it's written with both ends, never left waiting."""
    drew = (
        NotebookStepWork.objects.filter(entity__owner_project=project, movement__isnull=False)
        .exclude(movement__entity__owner_project=project)
        .values_list("movement__entity__owner_project_id", flat=True)
    )
    drawn = (
        NotebookStepWork.objects.filter(movement__entity__owner_project=project)
        .exclude(entity__owner_project=project)
        .values_list("entity__owner_project_id", flat=True)
    )
    return {*drew, *drawn}


members.register(
    members.Member(
        name=NAME,
        line="stepWork",
        export=_export,
        plan=_plan,
        apply=_apply,
        follow=_follow,
        complete=_complete,
        joins=_joins,
    )
)

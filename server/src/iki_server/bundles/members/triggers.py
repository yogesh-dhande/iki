"""``triggers.ndjson`` (ADR 0378): a whole project's triggers (ADR 0080), each on or off as
its Admins left it; and ``trigger-firings.ndjson``, every firing that settled, a line each,
by its trigger and its ordinal among the trigger's (ADR 0397): the record of what its
automation did. A trigger that fires every five minutes for decades still writes, reads,
plans and applies a firing at a time.

Which firings: those launched, failed or skipped. A pending one, or one whose run hasn't
finished, is still at work where it was made, and stays there with its run. The runs the
firings launched go with the bundle (:attr:`members.Member.runs`), even one that changed
nothing.

Where it's imported:

- **Nothing fires on the import's own writes.** The records an import makes fire no trigger
  (``quietly``), its triggers are written after them, and a firing arrives settled, never
  pending, so nothing launches it again.
- **A trigger keeps its state, unless it can't run here.** One that was on arrives paused,
  saying why, when this deployment hasn't its trigger or its action installed, or nobody
  here is the person it ran as. An Admin who can run it turns it on again, as they would one
  Iki turned off. A scheduled one that's on next runs at its next time after the import, never
  for the times it missed while it moved.
- **The project's own trigger is kept.** One the project has by its ID, or by its name, is
  that trigger: its state is the project's here, and the bundle's firings join its history.
- **A firing comes once.** One here already (by its ID) is left. One naming a record, file
  or run that's neither in the bundle nor here waits: the plan names the project its records
  are in, and it's kept and written once they're here, whatever import brings them
  (:mod:`..waiting`).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping
from itertools import batched
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from iki_server.audit import log as audit
from iki_server.bundles import members
from iki_server.bundles.members import _ledgers, _setup
from iki_server.core.postgresql import cursors
from iki_server.entities import registry
from iki_server.entities.models import Entity
from iki_server.files.models import File
from iki_server.org.models import Project
from iki_server.runs import catalog, triggers
from iki_server.runs.models import (
    FINISHED,
    ActionRun,
    FiringState,
    ProjectTrigger,
    TriggerFiring,
)
from iki_spec.bundles import reading

NAME = "triggers"
#: The member of the triggers' firings, a line each (ADR 0397).
FIRINGS = "trigger-firings"
#: The firings that go: settled, their runs launched or not.
_SETTLED = (FiringState.LAUNCHED, FiringState.FAILED, FiringState.SKIPPED)
_STATE = ("enabled", "enabled_by", "run_as", "disabled_by", "disabled_reason")


# --- Export ------------------------------------------------------------------------------------


#: Firings written, planned and applied at a time.
BATCH = 500


def _triggers(project: Project) -> QuerySet[ProjectTrigger]:
    """The project's triggers, in the order both members write them."""
    return ProjectTrigger.objects.filter(project=project).order_by("trigger", "pk")


def _runs(project: Project) -> Iterator[Any]:
    return iter(
        TriggerFiring.objects.filter(
            trigger__project=project,
            state=FiringState.LAUNCHED,
            run__status__in=[s.value for s in FINISHED],
        ).values_list("run_id", flat=True)
    )


def _files(project: Project) -> Iterator[Any]:
    return iter(
        TriggerFiring.objects.filter(
            trigger__project=project, state__in=_SETTLED, file__isnull=False
        ).values_list("file_id", flat=True)
    )


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return
    for row in _triggers(context.project):
        context.people.update(
            p for p in (row.enabled_by_id, row.run_as_id, row.disabled_by_id) if p is not None
        )
        spec = triggers.trigger(row.trigger)
        plugin = spec.plugin if spec is not None else row.trigger.partition(".")[0]
        installed = registry.plugins().get(plugin)
        yield {
            "id": str(row.pk),
            "trigger": row.trigger,
            "plugin": plugin,
            "release": installed.version if installed is not None else None,
            "action": spec.action if spec is not None else None,
            "enabled": row.enabled,
            "enabled_by": _setup.ident(row.enabled_by_id),
            "enabled_at": _setup.stamp(row.enabled_at),
            "run_as": _setup.ident(row.run_as_id),
            "next_run_at": _setup.stamp(row.next_run_at),
            "disabled_by": _setup.ident(row.disabled_by_id),
            "disabled_at": _setup.stamp(row.disabled_at),
            "disabled_reason": row.disabled_reason,
        }


def _export_firings(context: members.Exporting) -> Iterator[dict[str, Any]]:
    """Each trigger's settled firings, oldest first, a line each, read a batch at a time."""
    if not context.whole_project:
        return
    for row in _triggers(context.project).only("pk"):
        settled = (
            TriggerFiring.objects.filter(trigger=row, state__in=_SETTLED)
            .select_related("enablement")
            .order_by("pk")
        )
        ordinal = 0
        with cursors.rows(settled, BATCH) as scan:
            for batch in batched(
                (f for f in scan if f.run_id is None or f.run_id in context.runs), BATCH
            ):
                context.people.update(
                    f.enablement.actor_id for f in batch if f.enablement and f.enablement.actor_id
                )
                named = {i for f in batch for i in (f.entity_id, f.source_id) if i is not None}
                context.references.update(named)
                elsewhere = _elsewhere(context.project, named)
                for f in batch:
                    ordinal += 1
                    yield {
                        "trigger": str(row.pk),
                        "ordinal": ordinal,
                        **_firing(f),
                        "elsewhere": {
                            str(i): elsewhere[str(i)]
                            for i in (f.entity_id, f.source_id)
                            if i is not None and str(i) in elsewhere
                        },
                    }


def _elsewhere(project: Project, named: set[Any]) -> dict[str, dict[str, str | None]]:
    """The records firings name that aren't the project's, with where they are: a request
    another project sent it, say (ADR 0232)."""
    rows = (
        Entity.objects.filter(pk__in=named)
        .exclude(owner_project=project)
        .select_related("owner_project")
    )
    return {
        str(e.pk): {
            "hrid": e.hrid,
            "project": str(e.owner_project_id) if e.owner_project_id else None,
            "slug": e.owner_project.slug if e.owner_project is not None else None,
            "name": e.owner_project.name if e.owner_project is not None else None,
        }
        for e in rows
    }


def _firing(f: TriggerFiring) -> dict[str, Any]:
    return {
        "id": str(f.pk),
        "event": f.event,
        "enabled_by": _setup.ident(f.enablement.actor_id) if f.enablement else None,
        "enablement": _setup.ident(f.enablement_id),
        "entity": _setup.ident(f.entity_id),
        "revision": f.revision,
        "source": _setup.ident(f.source_id),
        "source_revision": f.source_revision,
        "file": _setup.ident(f.file_id),
        "scheduled_for": _setup.stamp(f.scheduled_for),
        "since": _setup.stamp(f.since),
        "state": f.state,
        "run": _setup.ident(f.run_id),
        "error": f.error,
        "failures": f.failures,
        "related": f.related,
        "created_at": _setup.stamp(f.created_at),
        "fired_at": _setup.stamp(f.fired_at),
    }


# --- Plan --------------------------------------------------------------------------------------


def _plan(context: members.Planning) -> dict[str, Any]:
    section: dict[str, Any] = dict.fromkeys(("triggers", "add", "here", "kept"), 0)
    section["paused"] = []
    lines = list(context.lines())
    if not lines:
        return section
    project = context.made.project
    people = _setup.people(context.made)
    here = {r.trigger: r for r in ProjectTrigger.objects.filter(project=project)}
    taken = _setup.taken(ProjectTrigger, [line["id"] for line in lines])
    for line in lines:
        section["triggers"] += 1
        row = here.get(line["trigger"])
        decision: dict[str, Any] = {"label": f"the trigger {line['trigger']}"}
        if row is not None:
            same = str(row.pk) == line["id"] and all(
                _setup.ident(getattr(row, f"{f}_id", None)) == line[f]
                if f in ("enabled_by", "run_as", "disabled_by")
                else getattr(row, f) == line[f]
                for f in _STATE
            )
            decision.update(action="here" if same else "kept", trigger=str(row.pk))
        else:
            decision.update(
                action="add",
                trigger=line["id"]
                if line["id"] not in taken
                else _setup.new_id(context, ProjectTrigger, line["id"]),
            )
            if line["enabled"] and (why := _cant_run(context, line, people)):
                decision["paused"] = why
                section["paused"].append({"trigger": line["trigger"], "why": why})
        decision["name"] = line["trigger"]
        section[decision["action"]] += 1
        context.decisions[line["id"]] = decision
    return section


def _cant_run(
    context: members.Planning, line: dict[str, Any], people: dict[str, Any]
) -> str | None:
    """Why a trigger that was on can't run here, so it arrives paused; None if it can."""
    source = context.made.trusted_as
    name = line["trigger"]
    spec = triggers.trigger(name)
    if spec is None:
        deploy = (
            f"{line['plugin']} {line['release']}"
            if line["release"]
            else f"a release of {line['plugin']} that declares it"
        )
        return (
            f"It was on in {source}, and {name} isn't installed here: deploy {deploy}, then an "
            "Admin can turn it on."
        )
    if catalog.action(spec.action) is None:
        return (
            f"It was on in {source}, and the action it runs, {spec.action}, isn't installed "
            "here: deploy its plugin, then an Admin can turn it on."
        )
    for field in ("enabled_by", "run_as"):
        person = line[field]
        if person is not None and not _setup.active(people.get(person)):
            who = _who(context, person)
            return (
                f"It was on in {source}, running as {who}, who has no account here yet: once "
                "they have, an Admin who can run it turns it on."
            )
    return None


def _who(context: members.Planning, person: str) -> str:
    for p in context.bundle.lines("people.ndjson"):
        if p["id"] == person:
            return str(p["name"] or p["email"])
    return person


def _plan_firings(context: members.Planning) -> dict[str, Any]:
    section: dict[str, Any] = {"firings": 0, "here": 0}
    waiting = members.Waiting()
    names: _ledgers.Names | None = None
    present = _Present(context)
    for batch in batched(context.lines(), BATCH):
        for line, fate in present.sort(list(batch)):
            parent = context.parents[line["trigger"]]
            counts = context.decisions.setdefault(
                line["trigger"], {"label": f"{parent['name']}'s firings", "firings": 0, "here": 0}
            )
            if fate != _WAIT:
                counts["firings" if fate == _ADD else "here"] += 1
                section["firings" if fate == _ADD else "here"] += 1
                continue
            ends = present.ends(line)
            gone = [*ends.entities, *ends.files, *ends.runs]
            elsewhere = line["elsewhere"]
            where = next((elsewhere[g] for g in gone if elsewhere.get(g, {}).get("name")), None)
            other = (
                {"id": where["project"], "slug": where["slug"], "name": where["name"]}
                if where is not None
                else None
            )
            names = names or _ledgers.Names(context)
            records = [(elsewhere.get(g) or {}).get("hrid") or names.of(g) for g in gone]
            label = _firing_label(parent["name"], line)
            context.decisions[line["id"]] = members.waiting(
                waiting.add(label, other, records), ends, label=label
            )
    return {**section, "waiting": waiting.section()}


def _firing_label(trigger: str, firing: dict[str, Any]) -> str:
    when = (firing["fired_at"] or firing["created_at"] or "")[:10]
    return f"{trigger}'s firing of {when}" if when else f"a firing of {trigger}"


#: What becomes of a firing the bundle brings: it's written, it's here already, or it waits
#: for what it names.
_ADD, _HERE, _WAIT = "add", "here", "wait"


class _Present:
    """What the bundle's firings name that's in the bundle or here, a batch of firings at a
    time: records, files and runs."""

    def __init__(self, context: members.Planning | members.Applying) -> None:
        self._context = context
        self._bundle_files: set[str] | None = None
        self._bundle_runs: set[str] | None = None
        self._records: set[str] = set()
        self._files: set[str] = set()
        self._runs: set[str] = set()

    def sort(self, batch: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
        """Each of a batch of firings, with what becomes of it."""
        context = self._context
        here = _setup.taken(TriggerFiring, [f["id"] for f in batch])
        records = {i for f in batch for i in (f["entity"], f["source"]) if i is not None}
        self._records = _setup.taken(Entity, records) | {
            r for r in records if context.fate(r) is not None
        }
        files = {f["file"] for f in batch if f["file"] is not None}
        self._files = _setup.taken(File, files)
        if files - self._files:
            if self._bundle_files is None:
                self._bundle_files = _ids(context.bundle.lines("files.ndjson"))
            self._files |= files & self._bundle_files
        runs = {f["run"] for f in batch if f["run"] is not None}
        self._runs = _setup.taken(ActionRun, runs)
        if runs - self._runs:
            if self._bundle_runs is None:
                self._bundle_runs = _ids(context.bundle.lines("runs.ndjson"))
            self._runs |= runs & self._bundle_runs
        # A file a trigger here has a firing for already is that firing: it fired once.
        targets = {
            f["trigger"]: context.parents[f["trigger"]]["trigger"]
            for f in batch
            if f["file"] is not None and context.parents[f["trigger"]]["action"] != "add"
        }
        on_here = {
            (str(trigger), str(file))
            for trigger, file in TriggerFiring.objects.filter(
                trigger_id__in=set(targets.values()), file_id__in=files
            ).values_list("trigger_id", "file_id")
        }
        return [
            (
                f,
                _HERE
                if f["id"] in here
                or (f["trigger"] in targets and (targets[f["trigger"]], f["file"]) in on_here)
                else _WAIT
                if self._absent(f)
                else _ADD,
            )
            for f in batch
        ]

    def ends(self, firing: dict[str, Any]) -> members.Ends:
        """What a firing of the last batch sorted waits for: what it names that's neither in
        the bundle nor here."""
        return members.Ends(
            entities=tuple(
                i
                for i in (firing["entity"], firing["source"])
                if i is not None and i not in self._records
            ),
            files=(firing["file"],)
            if firing["file"] is not None and firing["file"] not in self._files
            else (),
            runs=(firing["run"],)
            if firing["run"] is not None and firing["run"] not in self._runs
            else (),
        )

    def _absent(self, firing: dict[str, Any]) -> bool:
        ends = self.ends(firing)
        return bool(ends.entities or ends.files or ends.runs)


def _ids(lines: Iterable[dict[str, Any]]) -> set[str]:
    return {line["id"] for line in lines}


# --- Apply -------------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    project = context.made.project
    now = timezone.now()
    made: list[ProjectTrigger] = []
    paused: list[tuple[ProjectTrigger, str]] = []
    for line in context.lines():
        decision = context.decisions.get(line["id"], {})
        if decision.get("action") == "add":
            row = _trigger(context, line, decision, project, now)
            made.append(row)
            if "paused" in decision:
                paused.append((row, decision["paused"]))
    try:
        with transaction.atomic():
            ProjectTrigger.objects.bulk_create(made)
    except IntegrityError:
        raise _changed() from None
    for row, why in paused:
        audit.record(
            "trigger.disabled",
            actor=context.made.applied_by,
            target=row,
            project=project,
            data={"trigger": row.trigger, "reason": why, "import": str(context.made.pk)},
        )
    return {"triggers": len(made), "paused": len(paused)}


def _changed() -> reading.BundleError:
    return reading.BundleError(
        "A trigger was turned on or fired here while the import was applied, so nothing "
        "was imported. Plan it again."
    )


def _trigger(
    context: members.Applying,
    line: dict[str, Any],
    decision: Mapping[str, Any],
    project: Project,
    now: Any,  # noqa: ANN401 - a datetime
) -> ProjectTrigger:
    row = ProjectTrigger(
        id=decision["trigger"],
        project=project,
        trigger=line["trigger"],
        enabled=line["enabled"],
        enabled_by=context.user(line["enabled_by"]),
        enabled_at=line["enabled_at"],
        run_as=context.user(line["run_as"]),
        next_run_at=None,
        disabled_by=context.user(line["disabled_by"]),
        disabled_at=line["disabled_at"],
        disabled_reason=line["disabled_reason"],
    )
    if row.enabled and "paused" not in decision:
        row.enablement = audit.record(
            "trigger.authority_imported",
            actor=row.enabled_by,
            target=row,
            project=project,
            data={"import": str(context.made.pk), "trigger": row.trigger},
            agent=None,
        )
    if "paused" in decision:
        # Off as Iki turns one off: by nobody, saying why.
        row.enabled = False
        row.disabled_by = None
        row.disabled_at = now
        row.disabled_reason = decision["paused"]
    elif row.enabled:
        spec = triggers.trigger(row.trigger)
        if spec is not None and spec.scheduled:
            row.next_run_at = triggers.next_run(spec, now)
    return row


def _apply_firings(context: members.Applying) -> dict[str, int]:
    written = 0
    present = _Present(context)
    for batch in batched(context.lines(), BATCH):
        adding: list[TriggerFiring] = []
        for f, fate in present.sort(list(batch)):
            trigger = context.parents[f["trigger"]]["trigger"]
            decision = context.decisions.get(f["id"], {})
            if decision.get("action") == "wait":
                # Kept, and written once what it names is here (ADR 0378).
                context.wait(f["id"], f, {**decision, "trigger": trigger})
            elif fate == _ADD:
                adding.append(_row(context, trigger, f))
        try:
            with transaction.atomic():
                # Settled, so nothing launches them: they're what the automation did there.
                TriggerFiring.objects.bulk_create(adding)
        except IntegrityError:
            raise _changed() from None
        written += len(adding)
    return {"firings": written}


def _complete(context: members.Completing, waits: list[members.Wait]) -> dict[str, members.Outcome]:
    """Firings an import left waiting, now that what they name is here: each written settled,
    as it was there, so nothing launches it, or here already."""
    ids = [w.key for w in waits]
    here = _setup.taken(TriggerFiring, ids)
    triggers_here = _setup.taken(ProjectTrigger, [w.decision["trigger"] for w in waits])
    said: dict[str, members.Outcome] = {}
    adding: list[TriggerFiring] = []
    for wait in waits:
        f = wait.line
        trigger = wait.decision["trigger"]
        label = wait.decision.get("label") or f["id"]
        if wait.key in here or (
            f["file"] is not None
            and TriggerFiring.objects.filter(trigger_id=trigger, file_id=f["file"]).exists()
        ):
            said[wait.key] = (members.HERE, "")
        elif trigger not in triggers_here:
            said[wait.key] = (
                members.CONFLICT,
                f"{label[0].upper()}{label[1:]}: its trigger isn't in the project here any more.",
            )
        else:
            # What it names is here: it's offered only then (:mod:`..waiting`).
            adding.append(_row(context, trigger, f))
            said[wait.key] = (members.WRITTEN, "")
    if context.write and adding:
        # Settled, so nothing launches them: they're what the automation did there.
        TriggerFiring.objects.bulk_create(adding)
    return said


def _row(
    context: members.Applying | members.Completing, trigger: str, f: dict[str, Any]
) -> TriggerFiring:
    row = TriggerFiring(
        id=f["id"],
        trigger_id=trigger,
        event=f["event"],
        entity_id=f["entity"],
        revision=f["revision"],
        source_id=f["source"],
        source_revision=f["source_revision"],
        file_id=f["file"],
        scheduled_for=f["scheduled_for"],
        since=f["since"],
        state=f["state"],
        run_id=f["run"],
        error=f["error"],
        failures=f["failures"],
        related=f["related"],
        created_at=f["created_at"],
        fired_at=f["fired_at"],
    )
    if f.get("enabled_by") and (isinstance(context, members.Applying) or context.write):
        row.enablement = audit.record(
            "trigger.authority_imported",
            actor=context.user(f["enabled_by"]),
            target=row,
            project=context.made.project,
            agent=None,
            data={"import": str(context.made.pk), "enablement": f.get("enablement")},
        )
    return row


def _joins(project: Project) -> set[uuid.UUID]:
    """For a move (ADR 0380): the projects whose records or files the project's settled
    firings name. The firings wait for them otherwise; they're applied first, or together
    with this one when they join it too."""
    firings = TriggerFiring.objects.filter(trigger__project=project, state__in=_SETTLED)
    found = {
        *firings.values_list("entity__owner_project_id", flat=True),
        *firings.values_list("source__owner_project_id", flat=True),
        *firings.values_list("file__project_id", flat=True),
    }
    found.discard(None)
    return {p for p in found if p != project.pk}


members.register(
    members.Member(name=NAME, line="projectTrigger", export=_export, plan=_plan, apply=_apply)
)
members.register(
    members.Member(
        name=FIRINGS,
        line="triggerFiring",
        export=_export_firings,
        plan=_plan_firings,
        apply=_apply_firings,
        names=lambda project: {*_runs(project), *_files(project)},
        complete=_complete,
        joins=_joins,
        parent=members.Parent(NAME, "trigger"),
    )
)

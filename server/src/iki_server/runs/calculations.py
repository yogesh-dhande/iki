"""Calculations: actions that keep a record current (ADR 0310).

An action that ``keeps`` one of its inputs says what it reads of the record and of what
the input includes. Iki works out from that when it runs:

- as a record of its type, or of a subtype, is created; or, when everything it writes is
  a registry fact, once for each identity, as its entry is registered;
- when a field it reads changes: the record's own, its registry entry's, or one of a
  record a reference it reads through names; and when a reference is pointed at another
  record, as a move to a superseded entry's or a lab list option's replacement does.

Each change flags the record as needing the calculation again (:class:`Recalculation`), in
the change's transaction, and a run that works it out from what it reads now clears it. The
run is launched there and then with the credential of the person whose change it follows,
within its limits, in the record's project, wherever they may run it: the editor in their
own project, a registrar or a holder in another project wherever they're a member who may.
Elsewhere the flag stays, saying why, until someone who can runs it. No calculation runs on
an Admin's standing credential. A project's Admin may turn one off there, with a reason the
audit trail keeps: changes still flag it, and a recheck still clears. Turning it back on
works out the records that waited, as a batch under that Admin's current credential.

What a calculation's run writes wakes the calculations that read it, as any change does,
under the same person, but no automation trigger: the build refuses calculations that would
feed each other in a circle (``calculation-cycle``). A run's writes wake calculations only in
the run's own project, as far as the credential it was launched with reached; elsewhere the
records are flagged.

A calculation with ``recheck`` is a check whose result mustn't outlive what it read: an
edit of what it reads clears what it wrote, in the edit's transaction, and notes
"Needs re-verification" in its ``recheck`` field (:func:`rechecks`).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property
from typing import Any
from uuid import UUID

import structlog
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.audit.models import Agent, Via
from iki_server.entities import registry
from iki_server.entities.models import Entity, Revision, RevisionKind
from iki_server.entities.values import Invalid, shape, subtypes
from iki_server.graph.models import Edge, EdgeKind
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs import catalog
from iki_server.runs.models import (
    FINISHED,
    ActionRun,
    ProjectCalculation,
    Recalculation,
    RunBatch,
    RunInclusion,
    RunInput,
)
from iki_spec.model import Action, Keeps

__all__ = [
    "Calculation",
    "calculation",
    "calculations",
    "changed",
    "disable",
    "enable",
    "entry_changed",
    "in_project",
    "lock_disabled",
    "moved",
    "of_type",
    "read_since",
    "rechecks",
    "setting_revision",
    "through_changed",
]

logger = structlog.get_logger("iki.runs")


@dataclass(frozen=True)
class Calculation:
    """An installed action that keeps a record (ADR 0310), with what it reads, split."""

    action: Action

    @property
    def keeps(self) -> Keeps:
        assert self.action.keeps is not None  # noqa: S101 - only actions that keep one
        return self.action.keeps

    @property
    def name(self) -> str:
        return self.action.qualified_name

    @property
    def label(self) -> str:
        return self.action.label or self.name

    @property
    def input(self) -> str:
        return self.keeps.input

    @property
    def type(self) -> str:
        """The type of record it keeps, with its subtypes."""
        return self.action.inputs[self.input].type

    @property
    def include(self) -> tuple[str, ...]:
        return self.action.inputs[self.input].include

    @cached_property
    def split(self) -> tuple[frozenset[str], dict[str, frozenset[str]]]:
        return self.keeps.split(self.include)

    @property
    def own(self) -> frozenset[str]:
        """The record's own fields it reads, each reference it reads through among them."""
        return self.split[0]

    @property
    def through(self) -> dict[str, frozenset[str]]:
        """For each reference its input includes, the fields it reads of what it names."""
        return self.split[1]

    @property
    def writes(self) -> tuple[str, ...]:
        return next(u.fields for u in self.action.updates if u.input == self.input)

    def of_registry(self, entity_type: str) -> bool:
        """Whether all it writes of an ``entity_type`` record is its registry entry's facts:
        then it's worked out once for each identity, as it's registered."""
        facts = shape(entity_type).entry_fields()
        return bool(self.writes) and all(name in facts for name in self.writes)


def calculations() -> dict[str, Calculation]:
    """Every installed calculation, by its action's qualified name, in name order."""
    return {
        name: Calculation(action)
        for name, action in catalog.actions().items()
        if action.keeps is not None and action.keeps.input in action.inputs
    }


def calculation(name: str) -> Calculation | None:
    return calculations().get(name)


def of_type(entity_type: str) -> list[Calculation]:
    """The calculations a record of ``entity_type`` has: those of it, or of a parent."""
    return [c for c in calculations().values() if registry.is_a(entity_type, c.type)]


def rechecks(entity_type: str, changed: Collection[str]) -> list[Calculation]:
    """The rechecks an edit of ``changed`` clears on an ``entity_type`` record, whether or
    not its project has them on."""
    return [c for c in of_type(entity_type) if c.keeps.recheck and c.own & set(changed)]


# --- Noticing changes --------------------------------------------------------------------------


def changed(
    entity: Entity, revision: Revision, user: User | None, *, registered: Revision | None = None
) -> None:
    """A project record's new revision: each calculation it needs working out for is
    flagged, and run where ``user`` may run it. Call in the change's transaction.

    ``registered``: the record's creation registered its identity's entry too (ADR 0115)."""
    if _later(lambda: changed(entity, revision, user, registered=registered)):
        return
    kind = RevisionKind(revision.kind)
    if kind == RevisionKind.CREATED:
        for calc in of_type(entity.type):
            once = calc.of_registry(entity.type)
            if registered is not None or not once:
                verb = "was registered" if once else "was created"
                _work_out(user, [entity], calc, f"{entity.hrid} {verb}")
        return
    if kind not in (RevisionKind.EDITED, RevisionKind.CURATED, RevisionKind.MIGRATED):
        return
    names = set(revision.changed_fields)
    for calc in of_type(entity.type):
        read = calc.own & names
        if read:
            _work_out(user, [entity], calc, _what(entity, revision, read))
    through_changed([entity], revision.changed_fields, user, why=_what(entity, revision, names))


#: Changes waiting for the save making them to be done, while it isn't.
_held: ContextVar[list[Callable[[], None]] | None] = ContextVar(
    "iki_calculations_held", default=None
)


@contextlib.contextmanager
def holding() -> Iterator[None]:
    """Works out what the changes made inside need once they're all made, in the same
    transaction: a new record once it's in its project, an entry's records once their
    rechecks are cleared, so each run reads its record as the save leaves it."""
    if _held.get() is not None:
        # Inside another save's: its work waits for that save to be done.
        yield
        return
    held: list[Callable[[], None]] = []
    token = _held.set(held)
    try:
        yield
    finally:
        _held.reset(token)
    # Not reached if the save failed: then it changed nothing.
    for work in held:
        work()


def _later(work: Callable[[], None]) -> bool:
    """Holds ``work`` until the save making the change is done, if one is."""
    held = _held.get()
    if held is None:
        return False
    held.append(work)
    return True


def entry_changed(entry: Entity, revision: Revision, user: User | None) -> None:
    """A registry entry's facts changed, by a registrar or as a holder filled them in:
    every record of it reads them as its own, and records whose references name it, or one
    of its records, read them through those. A registrar's change is every holder's, so
    it's worked out as them wherever they may run it; a holder's is told to the other
    holders without who made it (ADR 0115), so it's worked out as them only in their own
    project, and flagged in the others."""
    if _later(lambda: entry_changed(entry, revision, user)):
        return
    if revision.kind == RevisionKind.CREATED:
        return
    names = set(revision.changed_fields)
    records = list(
        Entity.objects.select_related("owner_project")
        .filter(entry_id=entry.pk, archived_at__isnull=True, purged_at__isnull=True)
        .order_by("pk")
    )
    by_type: dict[tuple[str, bool], list[Entity]] = {}
    for record in records:
        theirs = revision.project_id is None or record.owner_project_id == revision.project_id
        by_type.setdefault((record.type, theirs), []).append(record)
    for (type_name, theirs), holding in by_type.items():
        for calc in of_type(type_name):
            read = calc.own & names
            if read:
                _work_out(user if theirs else None, holding, calc, _what(entry, revision, read))
    why = _what(entry, revision, names)
    if revision.project_id is None:
        through_changed([entry, *records], names, user, why=why)
        return
    mine = [r for r in records if r.owner_project_id == revision.project_id]
    through_changed(mine, names, user, why=why)
    through_changed([entry, *(r for r in records if r not in mine)], names, None, why=why)


def entries_changed(entries: Sequence[Entity], names: Collection[str], user: User) -> None:
    """:func:`entry_changed` for many entries of one type at once, a curator's change to
    the same facts of each (``names``), a few queries for them all: every record of them,
    and every record reading them through a reference, as each entry's change would."""
    if _later(lambda: entries_changed(entries, names, user)):
        return
    names = set(names)
    if not entries or not names:
        return
    records = list(
        Entity.objects.select_related("owner_project")
        .filter(
            entry_id__in=[e.pk for e in entries], archived_at__isnull=True, purged_at__isnull=True
        )
        .order_by("pk")
    )
    hrids = {e.pk: e.hrid for e in entries}
    by_entry: dict[tuple[Any, str], list[Entity]] = {}
    for record in records:
        by_entry.setdefault((record.entry_id, record.type), []).append(record)
    for (entry_id, type_name), holding in by_entry.items():
        for calc in of_type(type_name):
            read = calc.own & names
            if read:
                why = f"{hrids[entry_id]} changed {', '.join(sorted(read))}"
                _work_out(user, holding, calc, why)
    why = f"{len(entries)} of {entries[0].type} changed {', '.join(sorted(names))}"
    through_changed([*entries, *records], names, user, why=why)


def through_changed(
    parents: Sequence[Entity], names: Collection[str], user: User | None, *, why: str
) -> None:
    """``names`` of each of ``parents`` changed: each record whose calculation reads one of
    them through a reference naming the parent, or its entry, needs it again. A registry
    entry's facts are every holder's; a project record's values, its project's alone."""
    names = set(names)
    if not names or not parents:
        return
    # An entry's facts are read through a reference to it, or to any of its records, from
    # any project; a project record's values, through one to it or its entry, from its own.
    anywhere = [p.pk for p in parents if p.owner_project_id is None]
    scoped = Q(pk__in=[])
    for parent in parents:
        if parent.owner_project_id is not None:
            on = [parent.pk, *([parent.entry_id] if parent.entry_id else [])]
            scoped |= Q(on_id__in=on, node__owner_project_id=parent.owner_project_id)
    for calc in calculations().values():
        refs = {ref for ref, fields in calc.through.items() if fields & names}
        if not refs:
            continue
        fields = {ref for r in refs for ref in (r, r.partition(".")[0])}
        nodes = Edge.objects.filter(
            Q(on_id__in=anywhere) | scoped, kind=EdgeKind.REFERENCE, field__in=fields
        )
        found = (
            Entity.objects.select_related("owner_project")
            .filter(
                pk__in=nodes.values("node_id"),
                type__in=subtypes(calc.type),
                owner_project_id__isnull=False,
                archived_at__isnull=True,
                purged_at__isnull=True,
            )
            .order_by("pk")
        )
        _work_out(user, list(found), calc, why)


def moved(user: User, record: Entity, facts: Collection[str]) -> None:
    """``record`` was moved to its superseded entry's replacement (ADR 0115): it's the
    replacement's record now. Its own calculations reading the ``facts`` that differ there
    need working out again, and so does each calculation of its project's records that
    reads through a reference to it, though the reference didn't change: it names another
    identity now."""
    why = f"{record.hrid} was moved to its entry's replacement"
    for calc in of_type(record.type):
        if calc.own & set(facts):
            _work_out(user, [record], calc, why)
    if record.owner_project_id is None:
        return
    through: dict[UUID, set[str]] = {}
    for node, field in Edge.objects.filter(kind=EdgeKind.REFERENCE, on_id=record.pk).values_list(
        "node_id", "field"
    ):
        through.setdefault(node, set()).add(field)
    referrers = list(
        Entity.objects.select_related("owner_project")
        .filter(
            pk__in=through,
            owner_project_id=record.owner_project_id,
            archived_at__isnull=True,
            purged_at__isnull=True,
        )
        .order_by("pk")
    )
    for calc in calculations().values():
        heads = {ref.partition(".")[0] for ref in calc.through} | set(calc.through)
        reading = [
            r for r in referrers if registry.is_a(r.type, calc.type) and through[r.pk] & heads
        ]
        _work_out(user, reading, calc, why)


def _what(entity: Entity, revision: Revision, read: Collection[str]) -> str:
    names = ", ".join(sorted(read))
    return f"{entity.hrid} revision {revision.number} changed {names}"


# --- Working a record out ----------------------------------------------------------------------


def _writing() -> ActionRun | None:
    from iki_server.runs import triggers

    return triggers.writing_run()


def _work_out(user: User | None, records: Sequence[Entity], calc: Calculation, why: str) -> None:
    """Flags each of ``records`` as needing ``calc`` again, and launches its run as ``user``
    where they may run it: within the limits of the credential they're acting with, and,
    for a run's writes, in the run's own project. The flag stays, with why, where no run
    starts; a run that works the record out clears it. However many records, those no run
    starts for are flagged in a few queries."""
    records = [
        r
        for r in records
        if r.owner_project_id is not None and r.archived_at is None and r.purged_at is None
    ]
    if not records:
        return
    projects = {r.owner_project_id for r in records if r.owner_project_id is not None}
    # Check the setting before locking flags, as enabling does. A concurrent edit either
    # joins the catch-up or sees the enabled setting and starts the calculation itself.
    off = {row.project_id: row for row in lock_disabled(projects, [calc.name])}
    Recalculation.objects.bulk_create(
        [Recalculation(entity=r, action=calc.name) for r in records], ignore_conflicts=True
    )
    flags = {
        f.entity_id: f
        for f in Recalculation.objects.select_for_update(of=("self",))
        .select_related("run")
        .filter(entity__in=records, action=calc.name)
    }
    allowed = _may_run(user, calc, projects - off.keys())
    looped = _looped(calc, records)
    working = _working_out(flags, records)
    waiting: dict[tuple[str, bool], list[int]] = {}
    for record in records:
        flag = flags[record.pk]
        if record.pk in working:
            continue
        row = off.get(record.owner_project_id) if record.owner_project_id else None
        problem = (
            f"It's turned off in {row.project.name}: {row.reason}"
            if row is not None
            else looped.get(record.pk) or _why_not(user, calc, allowed, record)
        )
        if problem is None:
            assert user is not None  # noqa: S101 - _why_not says why otherwise
            run, problem = _launch(user, record, calc, why)
            if run is not None:
                flag.run, flag.why, flag.blocked_by_setting = run, "", False
                flag.save(update_fields=["run", "why", "blocked_by_setting"])
                continue
        blocked = row is not None
        if flag.run_id is not None or flag.why != problem or flag.blocked_by_setting != blocked:
            waiting.setdefault((problem, blocked), []).append(flag.pk)
    for (problem, blocked), ids in waiting.items():
        Recalculation.objects.filter(pk__in=ids).update(
            run=None, why=problem, blocked_by_setting=blocked
        )


#: The most calculations' runs that follow one another's results: a longer chain is
#: flagged for someone to look at, not run.
MAX_CHAIN = 50


def _looped(calc: Calculation, records: Sequence[Entity]) -> dict[UUID, str]:
    """Those of ``records`` whose ``calc`` a run being written follows from, by the chain
    of runs whose results each followed: working one out again would go round for ever.
    The build refuses calculations that could (``calculation-cycle``), except through
    references fixed as a record is made; this catches a registrar's supersession that
    makes one go round all the same."""
    run = _writing()
    chain: list[ActionRun] = []
    while run is not None and len(chain) <= MAX_CHAIN:
        chain.append(run)
        run = run.follows
    if not chain:
        return {}
    if len(chain) > MAX_CHAIN:
        why = (
            f"It follows {MAX_CHAIN} calculations' runs, each from the one before's results, "
            f"from {chain[-1].hrid}: someone should check they settle before running it."
        )
        return {r.pk: why for r in records}
    same = {r.pk: r for r in chain if r.action == calc.name}
    if not same:
        return {}
    looped: dict[UUID, str] = {}
    for entity_id, run_id in RunInput.objects.filter(
        run_id__in=same, entity__in=records
    ).values_list("entity_id", "run_id"):
        looped[entity_id] = (
            f"Its results would go round in a circle: {same[run_id].hrid} worked it out, and "
            "what that changed came back to what it reads. Someone should check its "
            "references before running it again."
        )
    return looped


def _may_run(user: User | None, calc: Calculation, projects: Collection[Any]) -> set[Any]:
    """Those of ``projects`` where ``user`` may run ``calc``'s tier, as the credential
    they're acting with allows: a project they have no role in is ruled out in one query."""
    from iki_server.runs.services import TIER_PERMISSIONS

    if user is None or not projects:
        return set()
    run = _writing()
    if run is not None:
        projects = {p for p in projects if p == run.project_id}
    found = list(Project.objects.filter(pk__in=projects))
    permissions.remember_roles(user, found)
    action = TIER_PERMISSIONS[calc.action.tier]
    return {project.pk for project in found if permissions.can(user, action, project)}


def _working_out(flags: dict[UUID, Recalculation], records: Sequence[Entity]) -> set[UUID]:
    """Those of ``records`` whose flag's run, not finished, works it out from what the
    record is now: its revision and its entry's, and those of what its references name and
    their entries. However many records, in three queries."""
    finished = {s.value for s in FINISHED}
    runs: dict[UUID, UUID] = {}
    for record in records:
        run = flags[record.pk].run
        if run is not None and run.status not in finished:
            runs[record.pk] = run.pk
    if not runs:
        return set()
    pinned = {
        (i.run_id, i.entity_id): i
        for i in RunInput.objects.filter(run_id__in=set(runs.values()), entity_id__in=runs)
    }
    included: dict[Any, list[tuple[Any, int, Any, int | None]]] = {}
    for i in RunInclusion.objects.filter(run_id__in=set(runs.values())).select_related("entity"):
        included.setdefault(i.run_id, []).append(
            (i.entity_id, i.revision, i.entity.entry_id, i.entry_revision)
        )
    reads: dict[UUID, list[tuple[Any, int, Any, int | None]]] = {}
    for record in records:
        if record.pk not in runs:
            continue
        found = pinned.get((runs[record.pk], record.pk))
        if found is None or found.revision != record.revision:
            continue
        reads[record.pk] = [
            (record.pk, found.revision, record.entry_id, found.entry_revision),
            *included.get(runs[record.pk], []),
        ]
    ids = {e for read in reads.values() for e, _, entry, _ in read} | {
        entry for read in reads.values() for _, _, entry, _ in read if entry is not None
    }
    now = dict(Entity.objects.filter(pk__in=ids).values_list("pk", "revision")) if ids else {}
    return {
        pk
        for pk, read in reads.items()
        if all(
            now.get(entity) == revision and (entry is None or now.get(entry) == entry_revision)
            for entity, revision, entry, entry_revision in read
        )
    }


def _why_not(user: User | None, calc: Calculation, allowed: set[Any], record: Entity) -> str | None:
    """Why ``calc`` can't be run on ``record`` now by ``user``, or None if it may."""
    if calc.action.plugin in registry.detached():
        return f"The {calc.action.plugin} plugin is detached, so its calculations don't run."
    if user is None:
        return "No one made the change in its project, so it waits for someone who can run it."
    if record.owner_project_id in allowed:
        return None
    run = _writing()
    if run is not None and run.project_id != record.owner_project_id:
        return (
            f"It follows the results of {run.hrid}, which ran in another project, so it waits "
            "for someone in its own project to run it."
        )
    return f"{user.name} can't run {calc.label} in its project, so it waits for someone who can."


def _launch(
    user: User, record: Entity, calc: Calculation, why: str, *, batch: RunBatch | None = None
) -> tuple[ActionRun | None, str]:
    """Launches ``calc``'s run on ``record`` as ``user``, in a savepoint, or says why not."""
    from iki_server.runs import services

    project = record.owner_project
    assert project is not None  # noqa: S101 - only project records are worked out

    try:
        with transaction.atomic(), _as_calculation():
            run = services.launch(
                user,
                calc.action,
                project,
                {calc.input: [record.pk]},
                {},
                reason=f"Calculation “{calc.label}”: {why}.",
                # It's worked out from what it reads now, never from an earlier run.
                reuse_results=False,
                batch=batch,
            )
            follows = _writing()
            if follows is not None:
                run.follows = follows
                run.save(update_fields=["follows"])
    except PermissionDenied:
        return None, f"{user.name} can't run {calc.label} in {project.name}."
    except Invalid as error:
        said = " ".join(m for messages in error.errors.values() for m in messages)
        return None, f"Its run couldn't start: {said}"
    except (Refused, services.OutsideProject) as error:
        return None, f"Its run couldn't start: {error}"
    return run, ""


@contextlib.contextmanager
def _as_calculation() -> Iterator[None]:
    """Runs launched inside are calculations', by the change's person, client and agent:
    for a run's writes, the run's."""
    run = _writing()
    if run is None:
        with audit.via(Via.CALCULATION):
            yield
        return
    agent: Agent | None = run.agent
    info = (
        audit.AgentInfo(
            client_id=agent.client_id,
            client_name=agent.client_name,
            grant=agent.grant,
            session=agent.session,
            software=agent.software,
            model=agent.model,
        )
        if agent is not None
        else None
    )
    context = audit.Context(
        via=Via.CALCULATION, credential=run.credential, oauth_client=run.client, agent=info
    )
    if info is not None and agent is not None:
        context.stored[info.key()] = agent
    with audit.using(context):
        yield


# --- A run's results ---------------------------------------------------------------------------


def read_since(run: ActionRun, calc: Calculation) -> str | None:
    """Whether anything ``calc``'s run read changed since it read it: of its record, its
    record's entry, or a record a reference it reads through names. Names the first such
    change, or None if what it read is current. A change to what it doesn't read, such as
    another calculation's values, leaves its results good."""
    pins: list[tuple[UUID, int, frozenset[str]]] = []
    for source in run.inputs.filter(name=calc.input).select_related("entity"):
        pins.append((source.entity_id, source.revision, calc.own))
        if source.entity.entry_id and source.entry_revision is not None:
            pins.append((source.entity.entry_id, source.entry_revision, calc.own))
    for evidence in run.inclusions.filter(input=calc.input).select_related("entity"):
        fields = calc.through.get(evidence.field, frozenset())
        pins.append((evidence.entity_id, evidence.revision, fields))
        if evidence.entity.entry_id and evidence.entry_revision is not None:
            pins.append((evidence.entity.entry_id, evidence.entry_revision, fields))
    from iki_server.entities import pipeline

    # Its records before their entries, as writing its results locks them (ADR 0334).
    entities = pipeline.lock_each(p[0] for p in pins)
    for entity_id, revision, fields in pins:
        entity = entities.get(entity_id)
        if entity is None or entity.revision == revision:
            continue
        for later in Revision.objects.filter(entity_id=entity_id, number__gt=revision).only(
            "kind", "changed_fields"
        ):
            if later.kind == RevisionKind.MOVED or set(later.changed_fields) & fields:
                return f"{entity.hrid} changed after this calculation read it."
    return None


# --- Turning off and on ------------------------------------------------------------------------


def lock_disabled(
    projects: Collection[UUID], actions: Collection[str]
) -> QuerySet[ProjectCalculation]:
    """Settings that can cause flags, locked before those flags are written."""
    return (
        ProjectCalculation.objects.select_for_update(no_key=True, of=("self",))
        .filter(project_id__in=projects, action__in=actions, enabled=False)
        .select_related("project")
        .order_by("action", "project_id")
    )


def in_project(project: Project) -> dict[str, ProjectCalculation]:
    """The project's calculations an Admin ever turned off, by name."""
    return {
        r.action: r
        for r in ProjectCalculation.objects.filter(project=project).select_related("changed_by")
    }


def disable(
    user: User, project: Project, name: str, *, reason: str, expected: int | None
) -> ProjectCalculation:
    """Turns the calculation off in the project, for ``reason``: changes still flag the
    records that need it, and a recheck still clears. ``expected``: the revision of its
    setting the change replaces, None if it never had one. Raises
    :class:`PermissionDenied` for anyone but the project's Admins, :class:`Refused` without
    a reason, and :class:`Stale` for an ``expected`` that isn't current."""
    return _set(user, project, name, enabled=False, reason=reason, expected=expected)


def enable(user: User, project: Project, name: str, *, expected: int | None) -> ProjectCalculation:
    """Turns the calculation on again and queues a batch for records that waited."""
    return _set(user, project, name, enabled=True, reason="", expected=expected)


class Stale(Exception):  # noqa: N818 - reads as "the setting was stale"
    """The setting changed since the revision the change was made against."""

    def __init__(self, current: int | None) -> None:
        super().__init__(current)
        self.current = current


def _set(
    user: User, project: Project, name: str, *, enabled: bool, reason: str, expected: int | None
) -> ProjectCalculation:
    permissions.require(user, permissions.Action.PROJECT_TRIGGERS_MANAGE, project)
    calc = calculation(name)
    if calc is None:
        raise Refused(f"No calculation `{name}` is installed.")
    reason = reason.strip()
    if not enabled and not reason:
        raise Refused("Say why it's turned off: the audit trail keeps it.")
    now = timezone.now()
    with transaction.atomic():
        # The project exists even before its first setting does, serializing the first change.
        Project.objects.select_for_update(no_key=True).get(pk=project.pk)
        row = (
            ProjectCalculation.objects.select_for_update(no_key=True)
            .filter(project=project, action=name)
            .first()
        )
        if (row.revision if row is not None else None) != expected:
            raise Stale(row.revision if row is not None else None)
        if row is None and enabled:
            # On, as every calculation is until an Admin turns it off.
            return ProjectCalculation(project=project, action=name, enabled=True, revision=0)
        if row is None:
            row = ProjectCalculation(project=project, action=name, revision=0)
        elif row.enabled == enabled:
            return row
        row.enabled = enabled
        row.reason = reason
        row.changed_by = user
        row.changed_at = now
        row.revision += 1
        row.save()
        audit.record(
            "calculation.enabled" if enabled else "calculation.disabled",
            actor=user,
            target=row,
            project=project,
            data={"calculation": name, **({"reason": reason} if reason else {})},
        )
        if enabled:
            _catch_up(user, project, calc)
    return row


def _catch_up(user: User, project: Project, calc: Calculation) -> None:
    """Works out active records that waited while the calculation was off, as one batch."""
    from iki_server.runs import services

    flags = list(
        Recalculation.objects.select_for_update(of=("self",))
        .filter(
            action=calc.name,
            blocked_by_setting=True,
            entity__owner_project=project,
            entity__archived_at__isnull=True,
            entity__purged_at__isnull=True,
        )
        .select_related("entity", "entity__owner_project")
        .order_by("entity_id")
    )
    if not flags:
        return
    why = "it was turned back on in this project"
    allowed = _may_run(user, calc, {project.pk})
    batch = None
    queued = 0
    with _as_calculation():
        for flag in flags:
            problem = _why_not(user, calc, allowed, flag.entity)
            run = None
            if problem is None:
                if batch is None:
                    batch = services.start_batch(
                        user,
                        calc.action,
                        project,
                        calc.input,
                        len(flags),
                        f"Calculation “{calc.label}”: {why}.",
                    )
                run, problem = _launch(user, flag.entity, calc, why, batch=batch)
                if run is not None:
                    queued += 1
            flag.run, flag.why, flag.blocked_by_setting = run, problem, False
        Recalculation.objects.bulk_update(flags, ["run", "why", "blocked_by_setting"])
        if batch is not None:
            if queued:
                if queued != batch.size:
                    batch.size = queued
                    batch.save(update_fields=["size"])
                services.audit_batch(batch, calc.action)
            else:
                batch.delete()


def setting_revision(project: Project, name: str) -> int | None:
    """Its setting's revision in the project, as its ETag: None if it was never changed."""
    return (
        ProjectCalculation.objects.filter(project=project, action=name)
        .values_list("revision", flat=True)
        .first()
    )


def flags(entities: Iterable[UUID]) -> dict[UUID, list[Recalculation]]:
    """Each entity's calculations needing working out again, by name."""
    out: dict[UUID, list[Recalculation]] = {}
    for flag in (
        Recalculation.objects.filter(entity_id__in=list(entities))
        .select_related("run")
        .order_by("action")
    ):
        out.setdefault(flag.entity_id, []).append(flag)
    return out


def label(name: str) -> str:
    calc = calculation(name)
    return calc.label if calc is not None else name

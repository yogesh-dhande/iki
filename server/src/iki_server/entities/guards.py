"""Guards on setting a record's state (ADR 0128).

A state says who may set its field to it (``set_by``, ADR 0125); its ``guards`` say
when. Each is a CEL condition, type-checked when its plugin is validated and evaluated by
iki-wasm here and in browsers alike, over:

- ``actor``: who's setting it: the person (their ID, a service account's own for a service
  account, as ``history`` names whoever made each change), the agent acting for them (ADR
  0072), their lab roles in the record's project, and whether it's a service account;
- ``record``: the record's values, every state field among them, with what its
  references refer to;
- ``state``: the change: which field, from which state and to which;
- ``history`` and ``last``: each state field's changes, oldest first, and the latest
  change into each of its states (null if it's never been in it), each with who made it,
  through which agent, when and why. A record's initial state is a change at its creation;
- ``edits``: who set which of the record's value fields since it last entered a state;
- ``holds``: the rules holding it for review (ADR 0127);
- ``covered_subjects``: the commissioned record IDs covered by this result;
- ``referrers``: the records referring to it, by its type's ``referred_by`` sets, from
  every project (ADR 0320, :mod:`iki_server.entities.referrers`).

So a plugin can say which state may follow which (``state.from == "approved"``), keep
people apart (``last.status.in_review.by != actor.person``: four eyes), and tie fields
together (a lot isn't released while it's quarantined). Every guard of the state must be
true; one that's false refuses the change with its message, and so does one that can't be
worked out, whatever the reason: a guard fails closed.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from typing import TYPE_CHECKING, Any
from uuid import UUID

import structlog

from iki_server.entities import checking, notebooks, referrers, registry, requests
from iki_server.entities.history import FieldNames
from iki_server.entities.models import Entity, ProjectLink, Revision, RevisionKind, RuleHold
from iki_server.entities.values import shape
from iki_server.org.calendar import CalendarDate, DateRule, Evaluation, project_date
from iki_spec import rules as spec_rules
from iki_spec.model import Field, Guard, State

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.reviews.pins import Pin

__all__ = ["Ask", "Refusal", "evaluate", "refusals", "refusals_of", "variables_of"]

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Refusal:
    """A guard that refuses a change: which, and what to tell whoever tries it. ``unseen``:
    the records referring to the record (ADR 0320) in the sets the guard reads that its
    message doesn't name, as whoever reads it can't open them."""

    guard: Guard
    message: str
    unseen: frozenset[UUID] = frozenset()


def _plugin_of(type_name: str, field: str) -> str:
    return shape(type_name).part_of(field).plugin


@cache
def variables_of(type_name: str, field: str, pin: Pin | None = None) -> dict[str, Any]:
    """What the guards of a state field read, as its plugin's validation checked them; for
    a reviewed record, with the states of the flow it's pinned to (ADR 0301)."""
    from iki_server.org import lab_roles
    from iki_server.reviews import pins

    entity_type = registry.types()[type_name]
    fields = shape(type_name).fields()
    if pin is not None and (found := pins.review_of(type_name)) is not None:
        fields = {**fields, found[1].field: pins.flow_field(type_name, pin)}
    record = spec_rules.record_schema(entity_type.label, fields, checking.ref_fields)
    states = {n: f for n, f in fields.items() if f.type == "state"}
    roles = spec_rules.role_names(lab_roles.declared(), _plugin_of(type_name, field))
    return spec_rules.guard_variables(
        record, states, roles, fields[field], referrers.schema(type_name)
    )


def _change(
    revision: Revision, frm: str, to: str, signers: Mapping[UUID, str] | None = None
) -> dict[str, Any]:
    agent = revision.agent
    by = str(revision.user_id) if revision.user_id else ""
    carried = list(revision.signatures or ())
    return {
        "from": frm,
        "to": to,
        "by": by,
        # Who signed it: whoever made it, or each of a parallel stage's signers (ADR 0370).
        "signers": [signers[s] for s in carried if s in signers]
        if signers is not None and len(carried) > 1
        else ([by] if carried and by else []),
        "agent": {"name": agent.client_name, "client_id": agent.client_id} if agent else None,
        "at": revision.created_at.isoformat().replace("+00:00", "Z"),
        "reason": revision.reason,
    }


def _revisions(ids: Iterable[UUID], *, with_edits: bool) -> dict[UUID, list[Revision]]:
    """The revisions guards read of each of the records, in order: one query for a page."""
    kinds = [RevisionKind.CREATED, RevisionKind.STATE_CHANGED]
    if with_edits:
        kinds.extend([RevisionKind.EDITED, RevisionKind.MIGRATED])
    found: dict[UUID, list[Revision]] = defaultdict(list)
    for revision in (
        Revision.objects.filter(entity_id__in=set(ids), kind__in=kinds)
        .select_related("agent")
        .defer("submitted")
        .order_by("entity_id", "number")
    ):
        found[revision.entity_id].append(revision)
    return found


_EDITS = frozenset({RevisionKind.EDITED, RevisionKind.MIGRATED})


def _signers(revisions: Sequence[Revision]) -> dict[UUID, str]:
    """Who gave each signature a change several people signed carries (ADR 0370): read only
    for those, as whoever made any other signed change is its one signer."""
    from iki_server.signatures.models import Signature

    wanted = {s for r in revisions if len(r.signatures or ()) > 1 for s in r.signatures}
    if not wanted:
        return {}
    return {
        pk: str(signer)
        for pk, signer in Signature.objects.filter(pk__in=wanted).values_list("pk", "signer_id")
    }


def _history(
    entity: Entity,
    states: Mapping[str, Field],
    values: Mapping[str, Any],
    *,
    with_edits: bool,
    revisions: Sequence[Revision] | None = None,
    names: FieldNames | None = None,
    notebook_authors: Mapping[tuple[UUID, int], list[dict[str, Any]]] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, list[dict[str, Any]]]]]:
    """``revisions``: the record's (:func:`_revisions`), read if not given; ``names``:
    its type's (:meth:`FieldNames.for_type`)."""
    names = FieldNames.for_type(entity.type) if names is None else names
    if revisions is None:
        revisions = _revisions([entity.pk], with_edits=with_edits).get(entity.pk, [])
    history: dict[str, list[dict[str, Any]]] = {name: [] for name in states}
    edits: list[dict[str, Any]] = []
    signers = _signers(revisions)
    # An entry points into the one chronological edit list. Re-entry replaces its offset.
    starts: dict[tuple[str, str], int] = {}
    created = None
    for revision in revisions:
        if not with_edits and revision.kind in _EDITS:
            continue
        if revision.kind == RevisionKind.CREATED:
            created = revision
        elif (name := names.current(revision.state_field, revision.history_seen)) in states:
            history[name].append(_change(revision, revision.state_from, revision.state_to, signers))
            starts[name, revision.state_to] = len(edits)
        if with_edits:
            authors = (notebook_authors or {}).get((entity.pk, revision.number), [])
            edits.extend(authors)
            fields = [
                n
                for n in names.changed(revision)
                if n not in states and (not authors or n != notebooks.BODY)
            ]
            if fields:
                edits.append(
                    {"by": str(revision.user_id) if revision.user_id else "", "fields": fields}
                )
    if created is not None:
        # Where this record actually started, even after a change to the type's default.
        for name, f in states.items():
            initial = history[name][0]["from"] if history[name] else values.get(name, f.initial)
            if initial:
                history[name].insert(0, _change(created, "", initial))
                starts.setdefault((name, initial), 0)
    return history, {
        name: {s: edits[starts.get((name, s), len(edits)) :] for s in f.states}
        for name, f in states.items()
        if with_edits
    }


def _actor(user: User, roles: frozenset[str], plugin: str) -> dict[str, Any]:
    """Who's acting, as a guard reads them. ``person`` is whoever the change will be
    recorded as made by, a service account too, so four eyes compares like with like:
    ``history`` names a service account's changes by its ID as well."""
    from iki_server.audit import log as audit

    agent = audit.current_agent_info()
    service = bool(getattr(user, "is_service_account", False))
    return {
        "person": str(user.pk),
        "agent": {"name": agent.client_name, "client_id": agent.client_id} if agent else None,
        "roles": spec_rules.role_names(roles, plugin),
        "service_account": service,
    }


def draws_of(ids: Iterable[UUID], batch: Evaluation) -> dict[UUID, list[dict[str, str]]]:
    """When each of the records was drawn from, in order: one query for a page."""
    from iki_server.amounts.models import Movement, MovementKind

    found: dict[UUID, list[dict[str, str]]] = defaultdict(list)
    for used_in, at, calendar, zone in (
        Movement.objects.filter(used_in_id__in=set(ids), kind=MovementKind.DRAWN)
        .order_by("created_at", "id")
        .values_list(
            "used_in_id", "created_at", "draw_calendar", "used_in__owner_project__time_zone"
        )
    ):
        found[used_in].append(calendar or project_date(zone or batch.default_zone, at).evidence())
    return found


@dataclass(frozen=True)
class Ask:
    """A record's state field, and states it could be set to: their guards to check.
    ``values``: the record's, as the database stores them; ``signatures``: those given
    for the change so far, for a signed state (``{index, meaning, by, at}``, ADR 0126)."""

    entity: Entity
    field: str
    states: Sequence[State]
    values: Mapping[str, Any]
    signatures: Sequence[Mapping[str, Any]] = ()
    evaluation: Evaluation | None = None


def refusals(
    user: User,
    entity: Entity,
    field: str,
    states: Sequence[State],
    values: Mapping[str, Any],
    signatures: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Refusal]:
    """For each of ``states`` the record's ``field`` could be set to, the first of its
    guards that refuses ``user`` setting it, by state. ``values``: the record's, as the
    database stores them; ``signatures``: those given for the change so far, for a
    signed state (``{index, meaning, by, at}``, ADR 0126)."""
    return refusals_of(user, [Ask(entity, field, states, values, signatures)])[0]


#: Who's acting, for a standing guard checked again when no one is (ADR 0320): it reads
#: nothing of them, as the validator holds it to.
_NO_ONE: dict[str, Any] = {"person": "", "agent": None, "roles": [], "service_account": False}


def refusals_of(
    user: User | None,
    asks: Sequence[Ask],
    held: Mapping[UUID, Sequence[RuleHold]] | None = None,
    *,
    unseen: list[dict[str, int]] | None = None,
    actors: Sequence[User] | None = None,
) -> list[dict[str, Refusal]]:
    """:func:`refusals` for each of ``asks``, a page of records' at once: what their guards
    read is read once for all of them, and they're evaluated together. ``held``: the
    records' open holds (:func:`holds.open_of`), read if not given.

    The records referring to each (ADR 0320) are read from every project. A refusal's
    message names only those ``user`` can open, and counts the rest. ``user`` None: a
    standing guard checked again, by no one, whose message names only those everyone
    reading the record can open (:func:`_hidden`), and whose refusal says which it
    doesn't. ``unseen``: filled in, for each ask, with how many records each of its states'
    guards read that ``user`` can't open, whether they refuse it or not."""
    from iki_server.entities import holds
    from iki_server.org import permissions
    from iki_server.reviews import pins

    # For a reviewer picker, evaluate the same record for several possible signers
    # while sharing the reads. No candidate receives any of the refusal messages.
    out: list[dict[str, Refusal]] = [{} for _ in asks]
    if unseen is not None:
        unseen[:] = [{} for _ in asks]
    work: list[tuple[int, Ask, list[State], _Reading]] = []
    guarding = [
        (i, ask, guarded)
        for i, ask in enumerate(asks)
        if (guarded := [s for s in ask.states if s.guards]) and ask.entity.owner_project is not None
    ]
    # The procedure and flow each was pinned to (ADR 0301), one read for each type, and the
    # roles its project plays the procedure's slots with, one read for them all.
    guarded_records = {ask.entity for _, ask, _ in guarding}
    pinned = pins.bound(guarded_records, pins.pins_of(guarded_records))
    for i, ask, guarded in guarding:
        work.append((i, ask, guarded, _reading(ask.entity, guarded, pinned)))
    if not work:
        return out
    ids = {ask.entity.pk for _, ask, _, _ in work}
    held = holds.open_of(ids) if held is None else held
    revisions = _revisions(ids, with_edits=any(r.edits for *_, r in work))
    notebook_authors = notebooks.authors_at(a.entity for _, a, _, r in work if r.edits)
    names = {t: FieldNames.for_type(t) for t in {ask.entity.type for _, ask, _, _ in work}}
    batch = Evaluation()
    drawn = draws_of({ask.entity.pk for _, ask, _, r in work if r.draws}, batch)
    # The records referring to them (ADR 0320), from every project, and which of them each
    # message can name.
    named = list({ask.entity.pk: ask.entity for _, ask, _, r in work if r.referrers}.values())
    calendars = {
        ask.entity.pk: (ask.evaluation or batch).date_for(ask.entity.owner_project)
        for _, ask, _, _ in work
    }
    sets_read = referrers.read(
        named, {n for *_, r in work for n in r.referrers}, calendars=calendars
    )
    referring = sets_read.members
    hidden = _hidden(user, named, referring)
    # What their references refer to, one read per type for all of its records.
    referenced: dict[str, dict[Any, dict[str, Any]]] = {}
    for type_name in names:
        of_type = [(ask, r) for _, ask, _, r in work if ask.entity.type == type_name]
        referenced[type_name] = checking.referenced_by(
            shape(type_name).fields(),
            sorted({n for _, r in of_type for n in r.reads}),
            [ask.values.get for ask, _ in of_type],
        )
    # Evaluated together, a call for each type, field and pinned flow (ADR 0301): their
    # guards read the same.
    groups: dict[tuple[str, str, Pin | None], _Group] = defaultdict(_Group)
    for i, ask, guarded, reading in work:
        entity, values = ask.entity, ask.values
        type_name = entity.type
        form = shape(type_name)
        refs = referenced[type_name]
        record = checking.record_json(
            form, values.get, reading.reads, refs, entity_id=entity.pk, hrid=entity.hrid
        )
        history, edits = _history(
            entity,
            reading.states,
            values,
            with_edits=reading.edits,
            revisions=revisions.get(entity.pk, []),
            names=names[type_name],
            notebook_authors=notebook_authors,
        )
        last = {
            name: {
                s: next((c for c in reversed(changes) if c["to"] == s), None)
                for s in reading.states[name].states
            }
            for name, changes in history.items()
        }
        project = entity.owner_project
        assert project is not None  # noqa: S101 - only a project's records are asked
        person = actors[i] if actors is not None else user
        if person is None:
            actor = dict(_NO_ONE)
        else:
            roles = permissions.lab_roles(person, project)
            actor = _actor(person, roles, _plugin_of(type_name, ask.field))
        if person is not None and not actor["person"]:
            # No one to tell apart from whoever made the earlier changes: no guard can say yes.
            out[i] = {
                s.name: Refusal(g, "It couldn’t be checked: no one is acting.")
                for s in guarded
                for g in list(s.guards.values())[:1]
            }
            continue
        base = {
            "record": record,
            **calendars[entity.pk].variables,
            "actor": actor,
            "history": history,
            "last": last,
            "edits": edits,
            "holds": [h.rule for h in held.get(entity.pk, ())],
            "draws": [{"on": f"{draw['today']}T00:00:00Z"} for draw in drawn.get(entity.pk, [])],
            "covered_subjects": requests.covered_subjects(entity, values)
            if reading.covered
            else [],
            "signatures": list(ask.signatures),
        }
        sets = referring.get(entity.pk, {})
        unshown = hidden.get(entity.pk, frozenset())
        base["referrers"] = {n: [m.data for m in members] for n, members in sets.items()}
        shown = (
            {
                **base,
                "referrers": {
                    n: [m.data for m in members if m.entity.pk not in unshown]
                    for n, members in sets.items()
                },
            }
            if unshown
            else None
        )
        current = values.get(ask.field) or ""
        group = groups[type_name, ask.field, pinned[entity.pk]]
        lost = checking.unread(form, values.get, reading.reads, refs)
        # A set too long to read whole isn't worked out on part of it.
        lost = {
            **lost,
            **{f"referrers.{n}": k for n, k in sets_read.partial.get(entity.pk, {}).items()},
        }
        for state in guarded:
            key = (i, state.name)
            group.guards[key] = tuple(state.guards.values())
            if ask.evaluation is not None:
                group.evaluations[key] = (ask.evaluation, calendars[entity.pk])
                if any(
                    "draws" in g.check or "draws" in (g.when or "") for g in state.guards.values()
                ):
                    for draw in drawn.get(entity.pk, []):
                        evidence: DateRule = {
                            "rule": "draws.on",
                            "time_zone": draw["time_zone"],
                            "today": draw["today"],
                        }
                        if evidence not in ask.evaluation.date_rules:
                            ask.evaluation.date_rules.append(evidence)
                declared = referrers.sets_of(entity.type)
                for name in {n for g in state.guards.values() for n in g.referrers}:
                    ask.evaluation.record(
                        calendars[entity.pk], f"referrers.{name}", declared[name].where
                    )
            change = {"field": ask.field, "from": current, "to": state.name}
            group.contexts[key] = {**base, "state": change}
            group.missing[key] = lost
            if shown is not None:
                group.shown[key] = {**shown, "state": change}
                group.unseen[key] = {
                    n: frozenset(m.entity.pk for m in members if m.entity.pk in unshown)
                    for n, members in sets.items()
                }
                if unseen is not None:
                    read = {n for g in state.guards.values() for n in g.referrers}
                    count = len(frozenset().union(*(group.unseen[key].get(n, ()) for n in read)))
                    if count:
                        unseen[i][state.name] = count
    for (type_name, name, pin), group in groups.items():
        found = evaluate(
            type_name,
            variables_of(type_name, name, pin),
            group.guards,
            group.contexts,
            group.missing,
            shown=group.shown,
            unseen=group.unseen,
            evaluations=group.evaluations,
        )
        for (i, to), refusal in found.items():
            if user is not None and refusal.unseen:
                # Whoever's refused is told how many it counted that they can't open.
                refusal = replace(
                    refusal,
                    message=f"{refusal.message} {referrers.unseen_text(len(refusal.unseen))}",
                )
            out[i][to] = refusal
    return out


def _hidden(
    user: User | None,
    records: Sequence[Entity],
    referring: Mapping[UUID, Mapping[str, Sequence[referrers.Member]]],
) -> dict[UUID, frozenset[UUID]]:
    """The records referring to each record that its guards' messages don't name: those
    ``user`` can't open, or, for no one, those not in every project the record is in, so
    one message is right for whoever reads it."""
    every = {m.entity.pk for sets in referring.values() for ms in sets.values() for m in ms}
    if not every:
        return {}
    if user is not None:
        from iki_server.entities import access

        readable = set(access.visible(user).filter(pk__in=every).values_list("pk", flat=True))
        return {
            pk: frozenset(
                m.entity.pk for ms in sets.values() for m in ms if m.entity.pk not in readable
            )
            for pk, sets in referring.items()
        }
    projects: dict[UUID, set[UUID]] = defaultdict(set)
    for entity_id, project_id in ProjectLink.objects.filter(
        entity_id__in=[r.pk for r in records]
    ).values_list("entity_id", "project_id"):
        projects[entity_id].add(project_id)
    return {
        pk: frozenset(
            m.entity.pk for ms in sets.values() for m in ms if not projects[pk] <= m.projects
        )
        for pk, sets in referring.items()
    }


@dataclass(frozen=True)
class _Reading:
    """What a record's guarded states' guards read."""

    #: Its state fields.
    states: Mapping[str, Field]
    #: The fields its guards read, and its state fields.
    reads: tuple[str, ...]
    edits: bool
    draws: bool
    covered: bool
    #: The ``referred_by`` sets its guards read (ADR 0320).
    referrers: frozenset[str] = frozenset()


def _reading(
    entity: Entity,
    guarded: Sequence[State],
    pinned: Mapping[Any, Pin | None],
) -> _Reading:
    from iki_server.entities import states as record_states

    # A reviewed record's states are its pinned flow's (ADR 0301).
    states = record_states.state_fields_of(entity, pinned)
    sources = [
        source
        for s in guarded
        for g in s.guards.values()
        for source in (g.check, g.when or "", g.message)
    ]
    return _Reading(
        states,
        tuple(
            sorted({n for s in guarded for g in s.guards.values() for n in g.reads} | set(states))
        ),
        any("edits" in s for s in sources),
        any("draws" in s for s in sources),
        any("covered_subjects" in s for s in sources),
        frozenset(n for s in guarded for g in s.guards.values() for n in g.referrers),
    )


@dataclass
class _Group:
    """The guards of one type's state field, for each record and state: one evaluation."""

    evaluations: dict[tuple[int, str], tuple[Evaluation, CalendarDate]] = field(
        default_factory=dict
    )
    guards: dict[tuple[int, str], Sequence[Guard]] = field(default_factory=dict)
    contexts: dict[tuple[int, str], Mapping[str, Any]] = field(default_factory=dict)
    missing: dict[tuple[int, str], Mapping[str, int]] = field(default_factory=dict)
    #: Its messages' contexts, where they name fewer of the records referring to it.
    shown: dict[tuple[int, str], Mapping[str, Any]] = field(default_factory=dict)
    unseen: dict[tuple[int, str], Mapping[str, frozenset[UUID]]] = field(default_factory=dict)


#: About how much of the guards' contexts one evaluation takes, in bytes of JSON: a page
#: of records whose guards read long lists is evaluated in parts, well inside the
#: module's input limit (:func:`iki_spec.wasm.call`).
EVALUATION_BYTES = 8 * 1024 * 1024


def evaluate[K: Hashable](
    type_name: str,
    variables: Mapping[str, Any],
    guards: Mapping[K, Sequence[Guard]],
    contexts: Mapping[K, Mapping[str, Any]],
    missing: Mapping[K, Mapping[str, int]],
    *,
    shown: Mapping[K, Mapping[str, Any]] | None = None,
    unseen: Mapping[K, Mapping[str, frozenset[UUID]]] | None = None,
    evaluations: Mapping[K, tuple[Evaluation, CalendarDate]] | None = None,
) -> dict[K, Refusal]:
    """Evaluate the guards for each proposed operation and return its first refusal.
    ``missing``: by operation, the fields its record refers to records it couldn't read
    (:func:`checking.unread`); an operation not in it has none. ``shown``: by operation,
    the context its messages are worked out in, where it names fewer of the records
    referring to it than its guards read; ``unseen``: those it doesn't, by set (ADR 0320)."""
    expressions: list[tuple[str, str]] = []
    at: dict[Guard, tuple[int, int | None, int]] = {}
    for guard in dict.fromkeys(g for group in guards.values() for g in group):
        check = len(expressions)
        expressions.append((guard.check, spec_rules.CONDITION))
        when = None
        if guard.when is not None:
            when = len(expressions)
            expressions.append((guard.when, spec_rules.CONDITION))
        message = len(expressions)
        expressions.append((guard.message, spec_rules.MESSAGE))
        at[guard] = check, when, message

    results: list[list[spec_rules.Outcome]] = []
    for part in _parts(list(contexts.values())):
        results.extend(spec_rules.evaluate(variables, expressions, part))
    # Messages that name fewer of the records referring to the record, worked out again.
    texts: dict[K, list[spec_rules.Outcome]] = {}
    if shown:
        keys = [k for k in contexts if k in shown]
        again: list[list[spec_rules.Outcome]] = []
        for part in _parts([shown[k] for k in keys]):
            again.extend(spec_rules.evaluate(variables, expressions, part))
        texts = dict(zip(keys, again, strict=True))
    out: dict[K, Refusal] = {}
    for key, outcomes in zip(contexts, results, strict=True):
        unread = missing.get(key, {})
        named = texts.get(key, outcomes)
        sets = (unseen or {}).get(key, {})
        evaluation = (evaluations or {}).get(key)
        for guard in guards[key]:
            check, when, message = at[guard]
            text = named[message].text or guard.message
            hidden = frozenset().union(*(sets.get(n, ()) for n in guard.referrers))
            reads = {*guard.reads, *(f"referrers.{n}" for n in guard.referrers)}
            if lost := {n: k for n, k in unread.items() if n in reads}:
                # Worked out on part of a list, it could let the change through wrongly.
                log.warning(
                    "entities.guard_unworkable", type=type_name, guard=guard.name, unread=lost
                )
                out[key] = Refusal(
                    guard, f"{text} (It couldn’t be checked: {checking.unread_text(lost)})"
                )
                break
            result = outcomes[check]
            if evaluation is not None:
                recorder, calendar = evaluation
                recorder.record(calendar, f"{guard.added_by or type_name}.{guard.name}", guard.when)
            if when is not None:
                w = outcomes[when]
                if w.empty or (w.error is None and not w.value):
                    continue
                if w.error is not None:
                    result = w
            if evaluation is not None:
                recorder, calendar = evaluation
                recorder.record(
                    calendar, f"{guard.added_by or type_name}.{guard.name}", guard.check
                )
            if result.error is None and result.value:
                continue
            if result.error is not None and not result.empty:
                log.warning(
                    "entities.guard_unworkable",
                    type=type_name,
                    guard=guard.name,
                    error=result.error,
                )
                text = f"{text} (It couldn’t be checked: {result.error})"
            out[key] = Refusal(guard, text, hidden)
            break
    return out


def _parts(contexts: list[Mapping[str, Any]]) -> Iterator[list[Mapping[str, Any]]]:
    """The contexts in order, in parts of about :data:`EVALUATION_BYTES` each."""
    part: list[Mapping[str, Any]] = []
    size = 0
    for context in contexts:
        length = len(json.dumps(context))
        if part and size + length > EVALUATION_BYTES:
            yield part
            part, size = [], 0
        part.append(context)
        size += length
    if part:
        yield part

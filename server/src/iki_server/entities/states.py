"""Records' state fields (ADR 0125).

A type's fields can include state fields (``type: state``), each with its own
states: a lot's production status beside its QA disposition, an instrument's
service beside its calibration. Each state says which lab roles (ADR 0116) may
set the field to it, from any other, and whether it locks the record. Setting
one is :func:`set_state`, a numbered revision of its own with who, how and why.
That's all core decides: which states may follow which, and who may not set
one after setting another, are a plugin's policy, for guards to come.

A state can need electronic signatures (ADR 0126): then it's set by its last
signature, never by :func:`set_state`, which refuses with :class:`NeedsSignatures`.

While any of a record's state fields is in a state that locks, the record is
locked: its other fields can't change by any path, and it can't be archived,
restored or moved to another registry entry. Its state fields stay settable by
their roles, which is how it's unlocked. The services refuse with
:func:`locked_why`, and the database refuses too: ``iki_entity.locked_by``
names the state fields locking it, and triggers on the tables holding a
record's values refuse changes while it names any (:func:`install_guards`). A state
can declare an ``on_edit`` return (ADR 0179). A reasoned correction takes that
transition and writes the changed values in the same transaction.

A state's ``guards`` (ADR 0128, :mod:`iki_server.entities.guards`) say when it may be
set: which state it follows, who mustn't set it after setting another (four eyes), what
else must be true of the record. And a record held for review by a rule (ADR 0127) can't
be set to a state that locks it until its holds are reviewed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from psycopg import sql

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.entities import guards, pipeline, registry
from iki_server.entities.models import Entity, Revision, RevisionKind
from iki_server.entities.values import Invalid
from iki_server.org import lab_roles, permissions
from iki_server.org.calendar import DateRule, Evaluation
from iki_server.org.permissions import Action
from iki_server.org.services import AlreadyDone, Archived, Locked, Refused
from iki_server.signatures import entries
from iki_spec.model import SIGNATURE_MEANINGS, Field, Signature, State, stored_in_list_table

if TYPE_CHECKING:
    from iki_server.org.models import Project
    from iki_server.reviews.pins import Pin

__all__ = [
    "CorrectionReason",
    "GuardRefused",
    "NeedsSignatures",
    "Option",
    "conditions_of",
    "install_guards",
    "locked_why",
    "locking",
    "on_edit",
    "options",
    "options_of",
    "refusal",
    "return_for_edit",
    "set_state",
    "state_fields",
    "state_fields_of",
    "values_of",
    "why_not",
    "write",
]

#: The triggers' names start with this; ``sync_plugins`` drops those no table needs.
TRIGGER_PREFIX = "iki_locked__"
#: The longest reason a state change keeps.
MAX_REASON = 2000
_RETURN = SIGNATURE_MEANINGS["correction_return"]
_RETURN_SIGNATURE = Signature("correction_return", label=_RETURN.label, statement=_RETURN.statement)


def state_fields(type_name: str) -> dict[str, Field]:
    """A type's state fields that records have values in, its ancestors' first, in the
    order they're declared. Empty for a type without any."""
    from iki_server.entities.values import shape

    if type_name == "iki/core.Entity" or type_name not in registry.types():
        return {}
    form = shape(type_name)
    return {
        name: f
        for part in form.parts
        if not part.entry
        for name, f in part.fields.items()
        if f.type == "state" and not f.removed
    }


def state_fields_of(
    entity: Entity, pinned: Mapping[Any, Pin | None] | None = None
) -> dict[str, Field]:
    """A record's state fields, as :func:`state_fields`, with its review field as its pinned
    procedure's flow has it (ADR 0301): the states, guards, roles and signatures the
    record moves through. Use it, not its type's, wherever a record's states are read.
    ``pinned`` is what :func:`pins.pins_of` read for it and others, if it was read."""
    from iki_server.entities import protocols
    from iki_server.reviews import pins

    fields = state_fields(entity.type)
    found = pins.review_of(entity.type)
    if found is None or found[1].opens or found[1].field not in fields:
        return fields
    pin = pinned[entity.pk] if pinned is not None else pins.pin_of(entity)
    review = pins.field_of(entity, pin) if pin is not None else None
    if review is None:
        # Not pinned: nothing may move it, which fails closed.
        placeholder = fields[found[1].field]
        review = replace(
            placeholder,
            states={
                n: replace(st, set_by=(), guards={}, signatures=(), returns=None)
                for n, st in placeholder.states.items()
            },
        )
    if pin is not None and protocols.is_version(entity.type):
        fields[protocols.PUBLICATION] = protocols.publication_field(
            fields[protocols.PUBLICATION], review, pin.procedure, pin.flow
        )
    return {**fields, review.name: review}


def locking(fields: Mapping[str, Field], values: Mapping[str, Any]) -> list[str]:
    """The state fields whose values lock a record, in their order."""
    return [name for name, f in fields.items() if values.get(name) in f.locking_states]


def transitions(
    entity: Entity,
    field: Field,
    current: str,
    history: Mapping[tuple[UUID, str], entries.Entry] | None = None,
) -> Mapping[str, State]:
    history = entries.for_records([entity]) if history is None else history
    entry = history.get((entity.pk, field.name))
    transitions = entry.transitions(field, current) if entry else field.states
    source = field.states.get(current)
    if source is None or source.returns is None:
        return transitions
    correction = source.returns
    target = field.states[correction.to]
    return {
        **transitions,
        target.name: replace(
            target,
            set_by=(correction.role,) if correction.role is not None else (),
            signatures=(_RETURN_SIGNATURE,),
            reason="required",
        ),
    }


def on_edit(fields: Mapping[str, Field], values: Mapping[str, Any]) -> dict[str, str]:
    """The destination of each current state that returns the record on a value edit."""
    return {
        name: st.on_edit
        for name, f in fields.items()
        if not f.removed
        and (st := f.states.get(values.get(name, ""))) is not None
        and not st.removed
        and st.on_edit is not None
        and not st.signatures
    }


def values_of(entity: Entity) -> dict[str, str]:
    """A record's state fields' values, read from its type's tables. Empty for a registry
    entry, and for a type without state fields."""
    from iki_server.entities.values import shape

    if entity.registry_id is not None or not state_fields(entity.type):
        return {}
    out: dict[str, str] = {}
    for part in shape(entity.type).parts:
        names = [n for n, f in part.fields.items() if f.type == "state" and not f.removed]
        if part.entry or not names:
            continue
        row = part.model._default_manager.filter(pk=entity.pk).values(*names).first()
        out.update(row or {})
    return out


def _label(f: Field, state: str | None) -> str:
    found = f.states.get(state or "")
    return found.label if found is not None else str(state)


def locked_why(entity: Entity, *, doing: str = "be changed") -> str | None:
    """Why a record can't change now because a state locks it, or None if it can: which
    state fields lock it, and the states that would unlock it, with who sets them."""
    if entity.released_review_revision is not None:
        return _final_release(entity)
    if not entity.locked:
        return None
    fields = state_fields_of(entity)
    values = values_of(entity)
    # In its type's order, whichever order they came to lock it in.
    by = [name for name in fields if name in entity.locked_by] or list(entity.locked_by)
    held = [
        f"its {fields[n].label} ({_label(fields[n], values.get(n))})" if n in fields else n
        for n in by
    ]
    until = []
    for name in by:
        f = fields.get(name)
        if f is None:
            continue
        ways = [
            f"{st.label} ({_either([lab_roles.label(r) for r in st.set_by])})"
            for st in f.states.values()
            if not st.removed and not st.locks and st.set_by
        ]
        if ways:
            until.append(f"its {f.label} is set to {_either(ways)}")
    how = f" until {_and(until)}" if until else ""
    return f"{entity.hrid} is locked by {_and(held)}: it can’t {doing}{how}."


def _final_release(entity: Entity) -> str:
    return (
        f"{entity.hrid} was released to the requesting project after signing "
        f"for its reviewed revision {entity.released_review_revision}. "
        "Its values and states are final."
    )


def _either(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


# --- Setting a state ----------------------------------------------------------------------------


class GuardRefused(Refused):
    """A state's guard refuses setting it now (ADR 0128): its message says why."""

    def __init__(self, message: str, guard: str, *, date_rules: Sequence[DateRule] = ()) -> None:
        super().__init__(message)
        self.guard = guard
        self.date_rules = date_rules


class CorrectionReason(Invalid):
    """A correction needs a reason in the edit request."""


@dataclass(frozen=True)
class Option:
    """A state a record's state field could be set to, and why this person may not."""

    field: Field
    state: State
    why_not: str | None
    #: The guard refusing it, if one does (ADR 0128).
    guard: str | None = None

    @property
    def signed(self) -> bool:
        """It's set by signing for it (ADR 0126), not directly."""
        return bool(self.state.signatures)


def options(
    user: User,
    entity: Entity,
    values: Mapping[str, Any],
    *,
    history: Mapping[tuple[UUID, str], entries.Entry] | None = None,
) -> dict[str, list[Option]]:
    """For each of a record's state fields, the states it could be set to (every one but
    the one it's in), each with why ``user`` may not set it. ``values``: the record's,
    as the database stores them: its guards read them."""
    return options_of(user, [entity], {entity.pk: values}, history=history).get(entity.pk, {})


def options_of(
    user: User,
    entities: Sequence[Entity],
    values: Mapping[UUID, Mapping[str, Any]],
    *,
    history: Mapping[tuple[UUID, str], entries.Entry] | None = None,
    pinned: Mapping[UUID, Pin | None] | None = None,
    services: Mapping[UUID, Project] | None = None,
) -> dict[UUID, dict[str, list[Option]]]:
    """:func:`options` for each of a page of records, by ID: their holds and what their
    guards read are read once for all of them. ``values``: each record's, by ID. A
    registry entry has none."""
    from iki_server.entities import requests
    from iki_server.reviews import pins

    records = [e for e in entities if e.registry_id is None]
    history = entries.for_records(records) if history is None else history
    pinned = pins.bound(records, pins.pins_of(records) if pinned is None else pinned)
    if services is None:
        services = requests.service_projects_of(records)
    asks: list[tuple[Entity, Field, list[State], dict[str, tuple[str, bool] | None]]] = []
    for entity in records:
        for name, f in state_fields_of(entity, pinned).items():
            current = values[entity.pk].get(name)
            candidates = [
                st
                for st in transitions(entity, f, current or "", history).values()
                if not st.removed and st.name != current
            ]
            whys = {
                st.name: _why_not_who(user, entity, name, st, pinned, services) for st in candidates
            }
            asks.append((entity, f, candidates, whys))
    conditions = conditions_of(
        user,
        [
            guards.Ask(
                entity,
                f.name,
                [st for st in candidates if whys[st.name] is None],
                values[entity.pk],
            )
            for entity, f, candidates, whys in asks
        ],
    )
    out: dict[UUID, dict[str, list[Option]]] = {e.pk: {} for e in records}
    for (entity, f, candidates, whys), found in zip(asks, conditions, strict=True):
        offered = []
        for st in candidates:
            refusal = whys[st.name]
            if refusal is not None:
                offered.append(Option(f, st, refusal[0]))
            else:
                why, guard = found.get(st.name, (None, None))
                offered.append(Option(f, st, why, guard))
        out[entity.pk][f.name] = offered
    return out


def why_not(
    user: User, entity: Entity, f: Field, state: State, values: Mapping[str, Any] | None = None
) -> str | None:
    """Why ``user`` may not set ``f`` to ``state`` on the record now, or None if they may.
    Its current state isn't checked here: :func:`set_state` does that, under its lock."""
    values = values if values is not None else values_of(entity)
    state = transitions(entity, f, values.get(f.name) or "")[state.name]
    found = _why_not_who(user, entity, f.name, state)
    if found is not None:
        return found[0]
    return condition(user, entity, f.name, state, values)


def condition(
    user: User,
    entity: Entity,
    field: str,
    state: State,
    values: Mapping[str, Any] | None = None,
    signatures: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """Why the record can't be set to ``state`` now, as it is, with ``user`` acting, if it
    can't: a hold, for a state that locks it (ADR 0127), or a guard (ADR 0128). A signed
    state is checked so at each of its signatures, with its signer acting and the
    ``signatures`` given for it so far, as its guards read them."""
    if values is None:
        from iki_server.entities import services

        values = services.current_values(services.specific(entity))
    found = _conditions(user, entity, field, [state], values, signatures)
    return found.get(state.name, (None, None))[0]


def _conditions(
    user: User,
    entity: Entity,
    field: str,
    candidates: list[State],
    values: Mapping[str, Any],
    signatures: Sequence[Mapping[str, Any]] = (),
    *,
    rules: bool = True,
    evaluation: Evaluation | None = None,
) -> dict[str, tuple[str, str | None]]:
    """Why the record can't be set to each of ``candidates`` now, as the record is, by
    state: its holds (for a state that locks it, ADR 0127), the plugins' rules reading
    the field (unless not ``rules``), or a guard (ADR 0128), with the guard's name."""
    ask = guards.Ask(entity, field, candidates, values, signatures, evaluation)
    return conditions_of(user, [ask], rules=rules)[0]


def conditions_of(
    user: User, asks: Sequence[guards.Ask], *, rules: bool = True
) -> list[dict[str, tuple[str, str | None]]]:
    """Why each of ``asks``' records can't be set to each of its states now, by state, with
    the guard refusing it, if one does (:func:`condition`): a page of records' at once.
    Their holds are read once, for the holds and the guards alike, and the plugins' rules
    reading each state field are checked for each type's records at once (unless not
    ``rules``)."""
    from iki_server.entities import (
        checking,
        holds,
        notebook_amendments,
        notebook_capture,
        notebook_references,
        notebook_templates,
        notebooks,
        protocols,
        requests,
    )

    out: list[dict[str, tuple[str, str | None]]] = [{} for _ in asks]
    pending_notebooks = notebooks.pending_ids(
        a.entity for a in asks if any(st.signatures or st.locks for st in a.states)
    )
    notebook_bodies = {
        a.entity.pk: a.values.get(notebooks.BODY) or []
        for a in asks
        if a.entity.pk not in pending_notebooks
        and notebooks.is_entry(a.entity.type)
        and any(st.signatures or st.locks for st in a.states)
    }
    uncheckpointed = notebook_references.awaiting_signing_checkpoint(
        [(a.entity, notebook_bodies[a.entity.pk]) for a in asks if a.entity.pk in notebook_bodies]
    )
    capture_blockers = notebook_capture.review_blockers(user, notebook_bodies)
    held = holds.open_of(
        {a.entity.pk for a in asks if any(st.locks or st.guards for st in a.states)}
    )
    # The rules a signed state checks again before signing, for each type's records at once.
    signed: dict[str, list[int]] = {}
    for i, ask in enumerate(asks):
        if any(st.signatures for st in ask.states):
            signed.setdefault(ask.entity.type, []).append(i)
    failures: dict[int, list[checking.Broken]] = {}
    for type_name, at in signed.items():
        savings = [
            checking.Saving(
                asks[i].values.get,
                id=asks[i].entity.pk,
                hrid=asks[i].entity.hrid,
                project=asks[i].entity.owner_project,
                evaluation=asks[i].evaluation,
            )
            for i in at
        ]
        failures.update(
            zip(at, checking.broken(type_name, savings, before_signing=True), strict=True)
        )
    by_rules = _breaking_of(asks) if rules else {}
    rest: list[guards.Ask] = []
    for i, (found, ask) in enumerate(zip(out, asks, strict=True)):
        entity, field, candidates = ask.entity, ask.field, ask.states
        if not candidates:
            rest.append(ask)
            continue
        if entity.pk in pending_notebooks:
            for candidate in candidates:
                if candidate.signatures or candidate.locks:
                    found[candidate.name] = (notebooks.CHECKPOINT_NEEDED, None)
        for candidate in candidates:
            if (candidate.signatures or candidate.locks) and entity.pk in uncheckpointed:
                found[candidate.name] = (notebooks.CHECKPOINT_NEEDED, None)
            if entity.pk in capture_blockers and (candidate.signatures or candidate.locks):
                found[candidate.name] = (capture_blockers[entity.pk], None)
            why = (
                notebook_templates.state_problem(user, entity, field, candidate, ask.values)
                if registry.is_a(entity.type, notebook_templates.TYPE)
                else protocols.state_problem(user, entity, field, candidate, ask.values)
            )
            if why is None and notebooks.is_entry(entity.type):
                why = notebook_amendments.state_problem(candidate, ask.values)
            if why and candidate.name not in found:
                found[candidate.name] = (why, None)
        completion = requests.spec_of(entity.type)
        if completion and completion.completed_field == field:
            for st in candidates:
                if st.name in completion.completed_states and (
                    why := requests.delivery_refusal(entity)
                ):
                    found[st.name] = (why, None)
        if any(st.locks for st in candidates):
            blocking = holds.blocks_locking(entity, held.get(entity.pk, []))
            if blocking:
                found.update({st.name: (blocking, None) for st in candidates if st.locks})
        if failed := failures.get(i):
            found.update(
                {
                    st.name: (failed[0].message, failed[0].rule.key)
                    for st in candidates
                    if st.signatures
                }
            )
        # The plugins' rules reading the field (ADR 0127), as a save of it checks them. A
        # state that locks can't be set while a rule holds the record, nor one that's
        # signed, whose signatures give no reason to hold it for.
        for st in candidates:
            broke = by_rules.get(i, {}).get(st.name, [])
            refusing = [b for b in broke if not b.held]
            shown = refusing or [b for b in broke if b.held and (st.locks or st.signatures)]
            if shown and st.name not in found:
                found[st.name] = (shown[0].message, None)
        rest.append(replace(ask, states=[st for st in candidates if st.name not in found]))
    for found, refused in zip(out, guards.refusals_of(user, rest, held), strict=True):
        for name, refusal in refused.items():
            found[name] = (refusal.message, refusal.guard.name)
    return out


def breaking(
    entity: Entity, field: str, states: Sequence[str], values: Mapping[str, Any]
) -> list[list[Any]]:
    """The plugins' rules (ADR 0127) the record would break in each of ``states``, as its
    state field ``field`` is a value it saves: those reading the field, as an edit of it
    checks them. Nothing for a type none of whose rules reads it."""
    from iki_server.entities import guards

    found = _breaking_of([guards.Ask(entity, field, [], values)], {0: states}).get(0, {})
    return [found.get(state, []) for state in states]


def _breaking_of(
    asks: Sequence[Any], named: Mapping[int, Sequence[str]] | None = None
) -> dict[int, dict[str, list[Any]]]:
    """:func:`breaking` for each of ``asks``, by its index and state: its states, or those
    ``named`` for it. Each type's records are checked for a field at once."""
    from iki_server.entities import checking

    def setting(values: Mapping[str, Any], field: str, state: str) -> Callable[[str], Any]:
        return lambda n: state if n == field else values.get(n)

    groups: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for i, ask in enumerate(asks):
        states = named[i] if named is not None else [st.name for st in ask.states]
        if not states or not any(ask.field in r.reads for r in checking.checks_of(ask.entity.type)):
            continue
        groups.setdefault((ask.entity.type, ask.field), []).extend((i, st) for st in states)
    out: dict[int, dict[str, list[Any]]] = {}
    for (type_name, field), at in groups.items():
        changed = frozenset({field})
        savings = [
            checking.Saving(
                setting(asks[i].values, field, state),
                changed,
                id=asks[i].entity.pk,
                hrid=asks[i].entity.hrid,
                project=asks[i].entity.owner_project,
                evaluation=asks[i].evaluation,
            )
            for i, state in at
        ]
        for (i, state), found in zip(at, checking.broken(type_name, savings), strict=True):
            out.setdefault(i, {})[state] = found
    return out


def needs_person(
    user: User, entity: Entity, pinned: Mapping[UUID, Pin | None] | None = None
) -> bool:
    """Regulated unsigned locks and hold releases are personal decisions."""
    from iki_server.reviews import pins

    if (
        permissions.token_limits(user) is None
        and not user.is_service_account
        and log.current_agent_info() is None
    ):
        return False
    pin = pinned[entity.pk] if pinned is not None else pins.pin_of(entity)
    return pin is not None and pin.regulated


def _why_not_who(
    user: User,
    entity: Entity,
    field: str,
    state: State,
    pinned: Mapping[UUID, Pin | None] | None = None,
    services: Mapping[UUID, Project] | None = None,
) -> tuple[str, bool] | None:
    """Why not, before the record's conditions: it's signed for, or ``user`` may not."""
    if state.signatures:
        return "It’s set by signing for it: see its signatures.", False
    if state.locks and needs_person(user, entity, pinned):
        return "A person must set this state in Iki because it locks a regulated record.", True
    return refusal(user, entity, state.set_by, state.label, field=field, services=services)


def refusal(
    user: User,
    entity: Entity,
    roles: tuple[str, ...],
    label: str,
    *,
    field: str,
    services: Mapping[UUID, Project] | None = None,
) -> tuple[str, bool] | None:
    """Why ``user`` may not set the record's state field ``field`` to the state ``label``,
    as one of ``roles`` may, and whether it's for who they are (True) rather than the
    record's own condition (False); None if they may. A signature's signer is checked
    with it too, holding the signature's ``roles`` (ADR 0126). A request's service field
    is set by the service's people, with the roles they hold there (ADR 0132).
    ``services``: a page's sent requests' services (:func:`requests.field_project`)."""
    from iki_server.entities import notebook_amendments, requests

    if entity.owner_project is None:
        return "It's a registry entry: its projects' records have states, not it.", False
    owner = requests.field_project(entity, field, services)
    if owner is None:
        return (
            "It’s the service’s: the project the request is sent to sets it, once it’s submitted.",
            False,
        )
    if entity.released_review_revision is not None:
        return _final_release(entity), False
    if notebook_amendments.seals(entity):
        return "This signed version is part of an amendment chain.", False
    if entity.purged_at is not None:
        return "Its plugin's data was purged.", False
    if entity.archived_at is not None:
        return "It's archived: restore it first.", False
    if registry.detached() and _frozen(entity):
        return "Its plugin is detached: its records can be read but not changed.", False
    if not permissions.can(user, Action.PROJECT_SET_STATE, owner):
        if permissions.token_limits(user) is not None and permissions.can(
            user, Action.PROJECT_READ, owner
        ):
            return "This token can't change records in the project.", True
        if owner.is_archived:
            return f"{owner.name} is archived.", False
        return f"It needs a role in {owner.name}.", True
    if not roles:
        return f"No one sets it to {label}: new records start in it.", False
    if not permissions.lab_roles(user, owner) & set(roles):
        named = _either([lab_roles.label(r) for r in roles])
        return f"It needs someone with the {named} role in {owner.name}.", True
    return None


def _frozen(entity: Entity) -> bool:
    from iki_server.entities import services
    from iki_server.entities.values import shape

    return services.frozen(shape(entity.type)) is not None


def set_state(
    user: User,
    entity: Entity,
    field: str,
    state: str,
    *,
    expected_revision: int,
    reason: str = "",
    _edited: bool = False,
) -> Revision:
    """Sets the record's state field ``field`` to ``state``: checked, then a revision of
    its own, told to webhooks and triggers, and in the audit log. ``_edited``: it's an
    edit's return (:func:`return_for_edit`), whose save checks the plugins' rules with the
    state and the edit's values together. Raises
    :class:`PermissionDenied` when ``user`` may not, :class:`Refused` when the record
    can't take it now (:class:`NeedsSignatures` for a state its signatures set), and
    :class:`Invalid` for an unknown state or a missing reason."""
    from iki_server.entities import services

    with transaction.atomic():
        locked = (
            Entity.objects.select_for_update(of=("self",), no_key=True)
            .select_related("owner_project")
            .get(pk=entity.pk)
        )
        if locked.registry_id is not None:
            raise Refused(f"{locked.hrid} is a registry entry: its projects' records have states.")
        fields = state_fields_of(locked)
        f = fields.get(field)
        if f is None:
            type_label = registry.types()[locked.type].label
            raise Refused(f"{type_label} records have no state field `{field}`.")
        target = f.states.get(state)
        if target is None or target.removed:
            live = ", ".join(f"`{n}`" for n in f.live_states)
            raise Invalid({"state": [f"{f.label} has no state `{state}`: it's one of {live}."]})
        if locked.revision != expected_revision:
            raise services.Stale(locked.revision)
        values = values_of(locked)
        current = values.get(field)
        if current == state:
            raise AlreadyDone(f"{locked.hrid}'s {f.label} is {target.label} already.")
        if locked.released_review_revision is not None:
            raise Locked(_final_release(locked))
        target = transitions(locked, f, current or "")[state]
        if target.signatures:
            count = len(target.signatures)
            raise NeedsSignatures(
                f"Setting its {f.label} to {target.label} is signed: it’s set once "
                + ("its signature is given" if count == 1 else f"its {count} signatures are given")
                + ", each by a person who signs in again in Iki’s web app (21 CFR Part 11)."
            )
        found = _why_not_who(user, locked, field, target)
        if found is not None:
            why, forbidden = found
            if forbidden:
                raise PermissionDenied(why)
            raise Archived(why) if locked.archived_at else Refused(why)
        reason = reason.strip()
        change = plan(locked, f, state, user, reason)
        # Checked as a save is (ADR 0127); a return, with its edit's values together.
        checked = None if _edited else pipeline.evaluate(change)
        record = services.current_values(services.specific(locked))
        # Its rules are checked above, as a save checks them.
        condition = _conditions(
            user, locked, field, [target], record, rules=False, evaluation=change.evaluation
        ).get(state)
        if condition is not None:
            why, guard = condition
            if guard is not None:
                raise GuardRefused(why, guard, date_rules=change.evaluation.date_rules)
            raise Refused(why)
        if target.reason == "required" and not reason:
            raise Invalid(
                {"reason": [f"Setting its {f.label} to {target.label} needs a reason: say why."]}
            )
        if len(reason) > MAX_REASON:
            raise Invalid({"reason": [f"Say why in {MAX_REASON} characters or fewer."]})
        return write(change, checked)


def return_for_edit(user: User, locked: Entity, targets: Mapping[str, str], reason: str) -> None:
    """Take each return under the edit's row lock, checking its actual predecessor.
    A refused transition or failed value edit rolls them all back."""
    reason = reason.strip()
    if not reason:
        raise CorrectionReason({"reason": ["Say why these reviewed values need a correction."]})
    if len(reason) > MAX_REASON:
        raise CorrectionReason({"reason": [f"Say why in {MAX_REASON} characters or fewer."]})
    number = locked.revision
    for name, target in targets.items():
        change = set_state(
            user, locked, name, target, expected_revision=number, reason=reason, _edited=True
        )
        number = change.number


class NeedsSignatures(Refused):
    """The state is set only by signing for it (ADR 0126)."""


def plan(
    locked: Entity,
    f: Field,
    state: str,
    user: User,
    reason: str,
    *,
    signatures: tuple[Any, ...] = (),
) -> pipeline.Plan:
    """Setting ``f`` to ``state`` on a record whose row this transaction has locked, as the
    write pipeline takes it (ADR 0280): a revision of its own with its history row. A state
    that locks the record isn't set while a rule would hold it (ADR 0128). A signed
    state's revision carries the signatures that set it, in order (ADR 0126)."""
    from iki_server.entities import services
    from iki_server.entities.values import shape

    form = shape(locked.type)
    current = values_of(locked).get(f.name) or ""
    target = f.states[state]
    return pipeline.Plan(
        user=user,
        form=form,
        kind=RevisionKind.STATE_CHANGED,
        entity=locked,
        rows=services.Rows.of(services.specific(locked)),
        values={f.name: state},
        reason=reason,
        project=locked.owner_project if locked.owner_project_id else None,
        hold_reason=reason,
        locking=target.label if target.locks else "",
        # A state isn't an edit of what a check reads (ADR 0080).
        rechecks=False,
        state=(f.name, current, state),
        signatures=signatures,
    )


def transition_lock(
    record: UUID, before: Sequence[str], after: Sequence[str], *, remember: bool = False
) -> None:
    """Move the lock from its known state under the record's row lock (ADR 0025)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.iki_transition_record_lock(%s, %s::varchar[], %s::varchar[], %s)",
            [record, list(before), list(after), remember],
        )


def write(change: pipeline.Plan, checked: pipeline.Checked | None) -> Revision:
    """Writes a state change (:func:`plan`) once it's been checked: by :func:`set_state`,
    or for a signed state by its last signature, whose revision carries them all. Whoever
    the new state makes it the work of is told (ADR 0122), and it's held by the rules
    ``checked`` found that hold it."""
    from iki_server.entities import notebook_amendments, requests

    locked = change.entity
    assert change.state is not None  # noqa: S101 - a state change's plan
    name, current, state = change.state
    user, reason, signatures = change.user, change.reason, change.signatures
    fields = state_fields_of(locked)
    f = fields[name]
    values = values_of(locked)
    # The field changes while the record is unlocked, under its row's lock: the
    # database's guard refuses every change to a locked record, this one too.
    if locked.locked_by:
        transition_lock(locked.pk, locked.locked_by, [])
    # Its rows as they are now, unlocked, so saving them doesn't write the lock back.
    from iki_server.entities import services

    change.rows = services.Rows.of(services.specific(locked))
    # A request's state field is its side's to write (ADR 0132), checked by who set it.
    change.sides = frozenset({requests.side_of(locked.type, f.name)})
    revision = pipeline.commit(change, checked).revision
    assert revision is not None  # noqa: S101 - a state change's
    after = locking(fields, {**values, f.name: state})
    if after:
        transition_lock(locked.pk, [], after)
    # A result released goes back to the project that asked for it (ADR 0132).
    requests.released(user, locked, f.name, state, revision)
    notebook_amendments.released(user, locked, revision)
    # Beside its history: the audit log is where QA reviews who released what.
    log.record(
        "entity.state_changed",
        actor=user,
        target=locked,
        project=locked.owner_project,
        data={
            "field": f.name,
            "from": current,
            "to": state,
            "revision": revision.number,
            **({"date_rules": revision.date_rules} if revision.date_rules else {}),
            "reason": reason,
            **({"signatures": [str(i) for i in signatures]} if signatures else {}),
        },
    )
    return revision


# --- The database's guard -----------------------------------------------------------------------


def guarded_tables() -> list[tuple[str, str]]:
    """Every table holding values of records with state fields, with its column naming the
    record: (table, column)."""
    from iki_server.entities.values import row_tables, shape

    out: dict[str, str] = {}
    for entity_type in registry.types().values():
        if entity_type.abstract or not state_fields(entity_type.qualified_name):
            continue
        for part in shape(entity_type.qualified_name).parts:
            if part.entry:
                continue
            out[part.model._meta.db_table] = "entity_id"
            for f in part.fields.values():
                if not f.removed and f.is_rows:
                    for held in row_tables(part, f):
                        out[held.model._meta.db_table] = "entity_id"
                elif not f.removed and stored_in_list_table(f):
                    out[part.list_model(f.name)._meta.db_table] = "entity_id"
    return sorted(out.items())


def install_guards(cursor: Any, wanted: Iterable[tuple[str, str]]) -> list[str]:  # noqa: ANN401 - Django's cursor
    """Puts the guard on each table, and takes it off tables that no longer need it."""
    wanted = list(wanted)
    cursor.execute(
        "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "WHERE t.tgname LIKE %s",
        [TRIGGER_PREFIX.replace("_", r"\_") + "%"],
    )
    needed = {table: _trigger(table) for table, _ in wanted}
    for table, name in cursor.fetchall():
        if needed.get(table) != name:
            cursor.execute(
                sql.SQL("DROP TRIGGER {} ON {}").format(sql.Identifier(name), sql.Identifier(table))
            )
    for table, column in wanted:
        cursor.execute(
            sql.SQL(
                "CREATE OR REPLACE TRIGGER {name} BEFORE INSERT OR UPDATE OR DELETE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION iki_locked_guard({column})"
            ).format(
                name=sql.Identifier(needed[table]),
                table=sql.Identifier(table),
                column=sql.Literal(column),
            )
        )
    return sorted(needed)


def _trigger(table: str) -> str:
    return (TRIGGER_PREFIX + table)[:63]

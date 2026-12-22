"""A record's hold (ADR 0321): who sets it, who lifts it, and what it stops.

A type that can be held says so with ``holds:``, and has the fields it makes: ``on_hold``,
``hold_reason`` and ``held_as``, the lab role the hold was set as. They change only here,
never by an edit: :func:`hold` and :func:`lift` each write a revision of their own, with
the reason, through the write pipeline (ADR 0280), so the record's history says who held
it and who lifted it, as what, when and why, and its triggers and notifications fire as
for any change of those fields.

Whoever holds a record holds one of ``set_by``'s lab roles in its project, and acts as
one of them; whoever lifts it holds one of the roles that lift a hold set as that one.

A hold extended from another record's (a run's, holding the stock made from a withdrawn
container) is set by whoever may change the record, since a hold only protects, and says
so: it names that record and its revision (``held_because``), and is held as the role its
setter holds of ``set_by`` there, or none. It's lifted as the hold it extends is, as that
revision says: a QA hold's by QA, whoever extended it (:func:`lifters`).
A hold stops what its type's ``blocks`` say: drawing, transferring and splitting its
amount (:mod:`iki_server.amounts.services`), and booking it (:func:`booking_refusals`).
Anything else goes on: a held record is edited, reviewed and set to its other states, a
released lot stays released.

This isn't a rule's hold (ADR 0127, :mod:`iki_server.entities.holds`), which a review
clears and which stops a record being locked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from django.core.exceptions import PermissionDenied
from django.db import transaction

from iki_server.audit import log
from iki_server.entities import constraints, pipeline, registry
from iki_server.entities.models import Entity, Revision, RevisionKind
from iki_server.entities.values import Invalid
from iki_server.org import lab_roles, permissions
from iki_server.org.services import Refused
from iki_spec.model import HOLD_AMOUNT_BLOCKS, HoldsSpec

if TYPE_CHECKING:
    from iki_server.accounts.models import User

__all__ = [
    "MAX_REASON",
    "SET_AS_A_HOLD",
    "AlreadyOnHold",
    "Current",
    "Lifted",
    "NotOnHold",
    "RoleNeeded",
    "Source",
    "because",
    "blocks",
    "booking_refusals",
    "current_of",
    "hold",
    "hold_roles",
    "holds_amount",
    "is_held",
    "lift",
    "lift_refusal",
    "lifters",
    "source_of",
    "spec_of",
]

#: The longest reason a hold, or its lifting, keeps.
MAX_REASON = 2000
#: Why an edit doesn't change a hold's fields.
SET_AS_A_HOLD = "changes only as a hold is set or lifted: POST /entities/{ref}/hold, or /hold/lift."


class AlreadyOnHold(Refused):
    """It's on hold already: one hold at a time, lifted before another is set."""

    code = "already_on_hold"


class NotOnHold(Refused):
    """It isn't on hold, so there's no hold to lift."""

    code = "not_on_hold"


class RoleNeeded(Invalid):
    """Whoever holds it has several of the roles that set a hold, and didn't say which."""


def spec_of(type_name: str) -> HoldsSpec | None:
    """Who holds ``type_name``'s records and lifts their holds, and what a hold stops: its
    own ``holds:`` or the ancestor's it narrows. None for a type that isn't held."""
    if type_name not in registry.types():
        return None
    return registry.effective(type_name).holds


@dataclass(frozen=True)
class Source:
    """The hold a derived hold extends, as the revision it names had it."""

    entity: Entity
    revision: int
    reason: str
    #: The lab role it was set as, qualified; empty if none.
    held_as: str
    #: Who put it on hold, and when, by its revision that did.
    by: User | None
    at: datetime | None
    #: The revision that lifted that hold since, if one did: its history's, as it is now.
    lifted: Lifted | None = None


@dataclass(frozen=True)
class Lifted:
    """The lifting of a hold that a derived hold extends: who, when, at which revision."""

    revision: int
    by: User | None
    at: datetime


@dataclass(frozen=True)
class Current:
    """A record's hold, as its revision set it."""

    reason: str
    #: The lab role it was set as, qualified; empty for a derived hold its setter held as
    #: none.
    held_as: str
    by: User | None
    at: datetime
    revision: int
    via: str
    agent: Any = None
    #: For a derived hold, the hold it extends.
    because: Source | None = None


def _values(entity: Entity) -> dict[str, Any]:
    from iki_server.entities import services

    return services.current_values_of([entity])[entity.pk]


def current_of(
    entities: Sequence[Entity], values: Mapping[Any, Mapping[str, Any]]
) -> dict[Any, Current]:
    """The hold on each of ``entities`` that's on hold, by ID, from the revision that set
    it: one query for them all."""
    held = [
        e
        for e in entities
        if e.registry_id is None
        and spec_of(e.type) is not None
        and values.get(e.pk, {}).get("on_hold") is True
    ]
    if not held:
        return {}
    revisions = (
        Revision.objects.filter(entity_id__in=[e.pk for e in held], kind=RevisionKind.HELD)
        .select_related("user", "agent")
        .order_by("entity_id", "-number")
        .distinct("entity_id")
    )
    out: dict[Any, Current] = {}
    for revision in revisions:
        mine = values[revision.entity_id]
        because = None
        if mine.get("held_because") and mine.get("held_because_revision"):
            because = source_of(mine["held_because"], mine["held_because_revision"])
        out[revision.entity_id] = Current(
            reason=mine.get("hold_reason") or "",
            held_as=mine.get("held_as") or "",
            by=revision.user,
            at=revision.created_at,
            revision=revision.number,
            via=revision.via,
            agent=revision.agent,
            because=because,
        )
    return out


def source_of(entity_id: Any, number: int) -> Source | None:  # noqa: ANN401 - its ID
    """The hold ``entity_id`` had at revision ``number``, which a derived hold extends, from
    its history; None if it wasn't on hold then."""
    from iki_server.entities import services

    entity = Entity.objects.filter(pk=entity_id).first()
    if entity is None or number > entity.revision:
        return None
    then = services.values_at(entity, number)
    if then.get("on_hold") is not True:
        return None
    set_by = (
        Revision.objects.filter(entity=entity, kind=RevisionKind.HELD, number__lte=number)
        .select_related("user")
        .order_by("-number")
        .first()
    )
    lifted_by = (
        Revision.objects.filter(entity=entity, kind=RevisionKind.HOLD_LIFTED, number__gt=number)
        .select_related("user")
        .order_by("number")
        .first()
    )
    return Source(
        entity=entity,
        revision=number,
        reason=then.get("hold_reason") or "",
        held_as=then.get("held_as") or "",
        by=set_by.user if set_by is not None else None,
        at=set_by.created_at if set_by is not None else None,
        lifted=(
            Lifted(revision=lifted_by.number, by=lifted_by.user, at=lifted_by.created_at)
            if lifted_by is not None
            else None
        ),
    )


def blocks(entity: Entity, what: str, values: Mapping[str, Any] | None = None) -> str | None:
    """Why ``entity`` can't take part in ``what`` (``draw``, ``transfer``, ``split`` or
    ``book``) because it's on hold, naming the hold's reason; None if it can."""
    spec = spec_of(entity.type)
    if spec is None or what not in spec.blocks or entity.registry_id is not None:
        return None
    if values is None:
        values = _values(entity)
    if values.get("on_hold") is not True:
        return None
    reason = (values.get("hold_reason") or "").strip()
    said = f": {reason.rstrip('.')}." if reason else "."
    doing = {
        "draw": "none of it can be drawn",
        "transfer": "nothing is transferred out of it or into it",
        "split": "it can't be split",
        "book": "it can't be booked",
    }[what]
    return f"{entity.hrid} is on hold{said} Until its hold is lifted, {doing}."


def is_held(entity: Entity, values: Mapping[str, Any] | None = None) -> bool:
    """Whether ``entity`` is on hold."""
    if spec_of(entity.type) is None or entity.registry_id is not None:
        return False
    if values is None:
        values = _values(entity)
    return values.get("on_hold") is True


def holds_amount(entity: Entity, values: Mapping[str, Any] | None = None) -> bool:
    """Whether a hold on ``entity`` keeps its amount from being taken in any way."""
    spec = spec_of(entity.type)
    if spec is None or not set(HOLD_AMOUNT_BLOCKS) & set(spec.blocks):
        return False
    if values is None:
        values = _values(entity)
    return values.get("on_hold") is True


# --- Who may --------------------------------------------------------------------------------


def _refusal(
    user: User, entity: Entity, roles: Sequence[str], doing: str
) -> tuple[str, bool] | None:
    """Why ``user`` may not change ``entity``'s hold as one of ``roles``, and whether it's
    for who they are; None if they may. Its project's rules for setting a state apply."""
    from iki_server.entities import states

    return states.refusal(user, entity, tuple(roles), doing, field="on_hold")


def hold_roles(user: User, entity: Entity) -> tuple[list[str], str | None]:
    """The roles ``user`` may put ``entity`` on hold as, and why not when there are none."""
    spec = spec_of(entity.type)
    if spec is None:
        return [], "Its type isn't put on hold."
    found = _refusal(user, entity, spec.set_by, "On hold")
    if found is not None:
        return [], found[0]
    # Its project, as the refusal read it: one a page of records has loaded already, so
    # asking for each of its rows makes no query of its own.
    owner = entity.owner_project
    assert owner is not None  # noqa: S101 - the refusal turns a registry entry away
    mine = permissions.lab_roles(user, owner)
    return [r for r in spec.set_by if r in mine], None


#: How far back a derived hold's sources are read for the role that lifts it, at most: as
#: far as a derived hold reaches (ADR 0264).
MAX_SOURCES = 10


def lifters(entity: Entity, values: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """The role ``entity``'s hold is lifted as, and the roles that lift it. A hold set by
    hand is lifted as its own role says. A derived hold is lifted as the hold it extends
    was set, at the revision it names, following that one back if it's derived too: by
    this type's lifters for that role, or the source type's if this one sets no hold as
    it. With no role found, or none that lifts it, it's lifted by the roles that lift
    every hold its type sets, the strictest: QA's, for the first-party types."""
    spec = spec_of(entity.type)
    if spec is None:
        return "", ()
    role = values.get("held_as") or ""
    if values.get("held_because"):
        role, found = _source_lifters(spec, values)
        if found:
            return role, found
    elif role and spec.lifters(role):
        return role, spec.lifters(role)
    return role, _strictest(spec)


def _source_lifters(spec: HoldsSpec, values: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    from iki_server.entities import services

    at, number = values.get("held_because"), values.get("held_because_revision")
    for _ in range(MAX_SOURCES):
        if not at or not number:
            break
        source = source_of(at, number)
        if source is None:
            break
        if source.held_as:
            if source.held_as in spec.lifted_by:
                return source.held_as, spec.lifters(source.held_as)
            theirs = spec_of(source.entity.type)
            if theirs is not None and theirs.lifters(source.held_as):
                return source.held_as, theirs.lifters(source.held_as)
            return source.held_as, ()
        then = services.values_at(source.entity, source.revision)
        at, number = then.get("held_because"), then.get("held_because_revision")
    return "", ()


def _strictest(spec: HoldsSpec) -> tuple[str, ...]:
    """The roles that lift a hold set as any of ``spec``'s roles; if none lifts them all,
    those that lift any."""
    every = [spec.lifters(r) for r in spec.set_by]
    common = [r for r in (every[0] if every else ()) if all(r in e for e in every)]
    if common:
        return tuple(common)
    return tuple(dict.fromkeys(r for e in every for r in e))


def lift_refusal(user: User, entity: Entity, values: Mapping[str, Any]) -> str | None:
    """Why ``user`` may not lift ``entity``'s hold now; None if they may."""
    spec = spec_of(entity.type)
    if spec is None:
        return "Its type isn't put on hold."
    if values.get("on_hold") is not True:
        return "It isn't on hold."
    refusal = _cannot_lift(user, entity, values)
    return refusal[0] if refusal else None


def _cannot_lift(user: User, entity: Entity, values: Mapping[str, Any]) -> tuple[str, bool] | None:
    from iki_server.entities import states

    if states.needs_person(user, entity):
        return "A person must lift this hold in Iki because the record is regulated.", True
    role, lifting = lifters(entity, values)
    found = _refusal(user, entity, lifting, "lifted")
    if found is None:
        return None
    why, forbidden = found
    if forbidden and lifting:
        named = _either([lab_roles.label(r) for r in lifting])
        if values.get("held_because"):
            extends = f"one set as {lab_roles.label(role)}" if role else "one set as no role"
            return (
                f"This hold extends {extends}, so it's lifted by someone with the {named} role.",
                True,
            )
        return f"A hold set as {_role(role)} is lifted by someone with the {named} role.", True
    return why, forbidden


def _role(role: str | None) -> str:
    return lab_roles.label(role) if role else "a role it no longer has"


def _either(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]


# --- Holding and lifting ---------------------------------------------------------------------


def _reason(reason: str, doing: str) -> str:
    reason = reason.strip()
    if not reason:
        raise Invalid({"reason": [f"{doing} needs a reason: say why."]})
    if len(reason) > MAX_REASON:
        raise Invalid({"reason": [f"Say why in {MAX_REASON} characters or fewer."]})
    return reason


def _locked(entity: Entity, expected_revision: int) -> tuple[Entity, HoldsSpec]:
    locked = (
        Entity.objects.select_for_update(of=("self",), no_key=True)
        .select_related("owner_project")
        .get(pk=entity.pk)
    )
    spec = spec_of(locked.type)
    if spec is None or locked.registry_id is not None:
        what = registry.types()[locked.type].label
        raise Refused(f"{what} records aren't put on hold.")
    if locked.revision != expected_revision:
        from iki_server.entities import services

        raise services.Stale(locked.revision)
    return locked, spec


def hold(
    user: User,
    entity: Entity,
    reason: str,
    *,
    expected_revision: int,
    role: str | None = None,
    like: Entity | None = None,
    via: str | None = None,
) -> Revision:
    """Puts ``entity`` on hold for ``reason``, as ``role``: one of its type's ``set_by``
    roles that ``user`` holds in its project, which they needn't say when they hold only
    one. ``like``: a record it was made from, whose hold it extends (a run's derived hold,
    ADR 0321): set by whoever may change ``entity``, as the one of ``set_by``'s roles they
    hold there, or none if they hold none or several; ``reason`` is then a note after why
    ``like`` is on hold, and may be empty. ``via``: how it's made, when not the request's
    (``run``). Raises :class:`PermissionDenied` when ``user`` may not,
    :class:`AlreadyOnHold`, :class:`RoleNeeded`, :class:`Invalid` for a missing reason,
    and ``services.Stale``."""
    if like is None:
        reason = _reason(reason, "Putting it on hold")
    with transaction.atomic():
        locked, spec = _locked(entity, expected_revision)
        values = _values(locked)
        if values.get("on_hold") is True:
            how = (
                "extending another record's hold"
                if values.get("held_because") and not values.get("held_as")
                else f"as {_role(values.get('held_as'))}"
            )
            raise AlreadyOnHold(
                f"{locked.hrid} is on hold already, {how}: lift that hold before setting another."
            )
        derived: dict[str, Any] = {}
        if like is not None:
            from iki_server.entities import access, services

            if not access.can_edit(user, locked):
                raise PermissionDenied(f"{user.name} can't change {locked.hrid}.")
            source = source_of(like.pk, like.revision)
            if source is None:
                raise Refused(f"{like.hrid} isn't on hold, so there's no hold to extend.")
            mine = [
                r
                for r in spec.set_by
                if r in permissions.lab_roles(user, services.owner_of(locked))
            ]
            # As the endpoint chooses: their one role; none when they hold none, or
            # several and so can't be said to act as one.
            role = mine[0] if len(mine) == 1 else None
            reason = because(source, reason)
            derived = {"held_because": like.pk, "held_because_revision": like.revision}
        else:
            found = _refusal(user, locked, spec.set_by, "On hold")
            if found is not None:
                why, forbidden = found
                raise PermissionDenied(why) if forbidden else Refused(why)
            from iki_server.entities import services

            mine = [
                r
                for r in spec.set_by
                if r in permissions.lab_roles(user, services.owner_of(locked))
            ]
            if role is None:
                if len(mine) > 1:
                    raise RoleNeeded(
                        {
                            "role": [
                                "You hold "
                                + " and ".join(lab_roles.label(r) for r in mine)
                                + ": say which you're holding it as, as "
                                + _either([f"`{r}`" for r in mine])
                                + "."
                            ]
                        }
                    )
                role = mine[0]
            elif role not in spec.set_by:
                raise Invalid(
                    {
                        "role": [
                            f"`{role}` doesn't put it on hold: "
                            + _either([f"`{r}`" for r in spec.set_by])
                            + " does."
                        ]
                    }
                )
            elif role not in mine:
                where = locked.owner_project.name if locked.owner_project else "its project"
                raise PermissionDenied(
                    f"You don't hold the {lab_roles.label(role)} role in {where}."
                )
        return _write(
            user,
            locked,
            {"on_hold": True, "hold_reason": reason, "held_as": role, **derived},
            RevisionKind.HELD,
            reason,
            via=via,
        )


def because(source: Source, note: str = "") -> str:
    """A derived hold's reason: "Held because TUB-000123 is on hold (QA: its reason)", and
    ``note`` after it, within :data:`MAX_REASON`."""
    role = lab_roles.label(source.held_as) if source.held_as else "no role"
    note = note.strip()
    after = f" {note}" if note else ""
    start = f"Held because {source.entity.hrid} is on hold ({role}: "
    room = MAX_REASON - len(start) - len(")") - len(after)
    said = source.reason.strip()
    if len(said) > room:
        said = said[: max(room - 1, 0)].rstrip() + "…"
    return f"{start}{said}){after}"


def lift(user: User, entity: Entity, reason: str, *, expected_revision: int) -> Revision:
    """Lifts ``entity``'s hold, for ``reason``: by someone with a role that lifts a hold set
    as the one it was. Raises :class:`PermissionDenied` when ``user`` may not,
    :class:`NotOnHold`, :class:`Invalid` for a missing reason, and ``services.Stale``."""
    reason = _reason(reason, "Lifting its hold")
    with transaction.atomic():
        locked, _ = _locked(entity, expected_revision)
        values = _values(locked)
        if values.get("on_hold") is not True:
            raise NotOnHold(f"{locked.hrid} isn't on hold.")
        refusal = _cannot_lift(user, locked, values)
        if refusal is not None:
            why, forbidden = refusal
            raise PermissionDenied(why) if forbidden else Refused(why)
        return _write(
            user,
            locked,
            {
                "on_hold": False,
                "hold_reason": None,
                "held_as": None,
                "held_because": None,
                "held_because_revision": None,
            },
            RevisionKind.HOLD_LIFTED,
            reason,
            held_as=values.get("held_as") or "",
        )


def _write(
    user: User,
    locked: Entity,
    values: dict[str, Any],
    kind: str,
    reason: str,
    *,
    via: str | None = None,
    held_as: str = "",
) -> Revision:
    """Writes the hold's fields as a revision of its own, checked as any change is, under
    the row's lock. A state that locks the record doesn't stop it: the fields change
    while it's unlocked, as a state's do."""
    from iki_server.entities import services, states
    from iki_server.entities.values import shape

    before = list(locked.locked_by)
    plan = pipeline.Plan(
        user=user,
        form=shape(locked.type),
        kind=kind,
        entity=locked,
        rows=services.Rows.of(services.specific(locked)),
        values=values,
        reason=reason,
        via=via,
        project=locked.owner_project,
        hold_reason=reason,
        # A hold isn't an edit of what a check reads (ADR 0080).
        rechecks=False,
    )
    checked = pipeline.evaluate(plan)
    if before:
        states.transition_lock(locked.pk, before, [])
        plan.rows = services.Rows.of(services.specific(locked))
    revision = pipeline.commit(plan, checked).revision
    assert revision is not None  # noqa: S101 - a hold's revision
    if before:
        states.transition_lock(locked.pk, [], before)
    held = kind == RevisionKind.HELD
    # Beside its history: the audit log is where QA reviews who held and lifted what.
    log.record(
        "entity.put_on_hold" if held else "entity.hold_lifted",
        actor=user,
        target=locked,
        project=locked.owner_project,
        data={
            "revision": revision.number,
            "reason": reason,
            "held_as": (values["held_as"] if held else held_as) or None,
            **(
                {
                    "held_because": str(values["held_because"]),
                    "held_because_revision": values["held_because_revision"],
                }
                if held and values.get("held_because")
                else {}
            ),
        },
    )
    return revision


# --- Booking ---------------------------------------------------------------------------------


def booking_refusals(plan: pipeline.Plan) -> dict[str, list[str]]:
    """Why a save of a booking can't book what it books (ADR 0321): for each reference a
    ``no_overlap`` rule of its type keeps its times apart per, naming a record on hold whose
    hold stops ``book``. A booking that doesn't count for the rule, such as a cancelled one,
    books nothing; an edit that leaves what it books and when alone books nothing again."""
    declared = registry.effective(plan.type_name)
    fields = plan.form.fields()
    out: dict[str, list[str]] = {}
    for rule in declared.rules.values():
        if not rule.no_overlap:
            continue
        if not all(
            n in fields and constraints.counts(fields[n], plan.current(n), allowed)
            for n, allowed in rule.only_while
        ):
            continue
        touched = {*rule.no_overlap, *rule.per, *(f for f, _ in rule.only_while)}
        if not plan.new and not touched & (set(plan.values) | set(plan.also)):
            continue
        for name in rule.per:
            f = fields.get(name)
            target = plan.current(name)
            if f is None or f.type != "ref" or target is None or name in out:
                continue
            pk = getattr(target, "pk", target)
            booked = Entity.objects.filter(pk=pk).first()
            if booked is None:
                continue
            why = blocks(booked, "book")
            if why is not None:
                out[name] = [why]
    return out

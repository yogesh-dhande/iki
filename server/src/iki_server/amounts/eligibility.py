"""Type-declared conditions on taking material from a record (ADR 0139)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

from iki_server.accounts.models import User
from iki_server.amounts.models import DrawPurpose
from iki_server.entities import checking, guards, registry
from iki_server.entities.models import Entity
from iki_server.entities.values import shape
from iki_server.org import lab_roles, permissions
from iki_server.org.calendar import Evaluation
from iki_server.org.models import Project
from iki_spec import rules
from iki_spec.model import Guard


@cache
def draw_guards(type_name: str) -> tuple[Guard, ...]:
    """The type's draw guards, including every ancestor's."""
    return tuple(registry.effective(type_name).draws.guards.values())


@cache
def purpose_roles(type_name: str) -> dict[str, tuple[str, ...]]:
    """For each declared draw purpose, the roles on the nearest declaring type."""
    return dict(registry.effective(type_name).draws.purposes)


def purpose_refusal(
    user: User, type_name: str, project: Project | None, purpose: DrawPurpose
) -> str | None:
    """Whether an editor may draw for this purpose in the source record's owning project."""
    roles = purpose_roles(type_name).get(purpose)
    if roles is None:
        return (
            None
            if purpose == DrawPurpose.ROUTINE
            else f"{type_name} does not allow {purpose.label}."
        )
    limits = permissions.token_limits(user)
    if limits is not None and (
        project is None or not limits.allows(permissions.Action.PROJECT_EDIT, project)
    ):
        return f"This token cannot use {purpose.label} in the record's owning project."
    if project is not None and not permissions.lab_roles(user, project).isdisjoint(roles):
        return None
    named = " or ".join(lab_roles.label(role) for role in roles)
    return f"{purpose.label} requires the {named} role in the record's owning project."


@cache
def _variables(type_name: str) -> dict[str, Any]:
    return rules.draw_variables(registry.types()[type_name].label, shape(type_name).fields())


def follows(type_name: str) -> tuple[str, ...]:
    """The references whose records a draw from ``type_name``'s also meets (ADR 0180)."""
    from iki_server.amounts.services import spec

    found = spec(type_name)
    return found.follows if found is not None else ()


# The guards follow material through at most three references (ADR 0180).
MAX_DEPTH = 3


def _sources(type_name: str, values: Mapping[str, Any]) -> dict[str, str]:
    return {field: str(values[field]) for field in follows(type_name) if values.get(field)}


@dataclass(frozen=True)
class Material:
    """The material and its values needed to describe a page of records."""

    records: Mapping[str, Entity]
    values: Mapping[str, Mapping[str, Any]]


def material_of(entities: Sequence[Entity], values: Mapping[Any, Mapping[str, Any]]) -> Material:
    """Read each level of the draw sources together, including source project roles."""
    from iki_server.entities.services import current_values_of

    records: dict[str, Entity] = {}
    stored: dict[str, Mapping[str, Any]] = {}
    missing: set[str] = set()
    pending = {
        pk for entity in entities for pk in _sources(entity.type, values[entity.pk]).values()
    }
    for _ in range(MAX_DEPTH):
        if not pending:
            break
        found = list(Entity.objects.filter(pk__in=pending).select_related("owner_project"))
        records.update((str(source.pk), source) for source in found)
        missing.update(pending - records.keys())
        batch = current_values_of(found)
        stored.update((str(pk), row) for pk, row in batch.items())
        pending = (
            {pk for source in found for pk in _sources(source.type, batch[source.pk]).values()}
            - records.keys()
            - missing
        )
    return Material(records, stored)


def followed(
    entity: Entity, values: Mapping[str, Any] | None = None, *, material: Material | None = None
) -> list[tuple[str, Entity]]:
    """The records ``entity``'s material came from, as its type's ``follows`` names them,
    each with its field's label: its lot, its sample."""
    if not follows(entity.type):
        return []
    if values is None:
        from iki_server.entities.services import current_values_of

        values = current_values_of([entity])[entity.pk]
    fields = shape(entity.type).fields()
    ids = _sources(entity.type, values)
    found = (
        material.records
        if material is not None
        else {str(e.pk): e for e in Entity.objects.filter(pk__in=list(ids.values()))}
    )
    return [
        (fields[n].label.lower(), found[pk])
        for n, pk in ids.items()
        if pk in found and found[pk].pk != entity.pk
    ]


def purpose_refusals(
    user: User,
    entity: Entity,
    purpose: DrawPurpose,
    values: Mapping[str, Any] | None = None,
    *,
    material: Material | None = None,
) -> str | None:
    """Whether ``user`` may draw from ``entity`` for ``purpose``: its type's roles in its
    project, and each followed record's in that record's, where its type names any. A
    purpose other than routine use is refused unless one of them declares it."""
    sources = followed(entity, values, material=material)
    own = purpose_roles(entity.type).get(purpose)
    theirs = [(n, s) for n, s in sources if purpose_roles(s.type).get(purpose) is not None]
    if own is None and not theirs:
        return purpose_refusal(user, entity.type, entity.owner_project, purpose)
    if own is not None:
        refused = purpose_refusal(user, entity.type, entity.owner_project, purpose)
        if refused is not None:
            return refused
    for name, source in theirs:
        refused = purpose_refusal(user, source.type, source.owner_project, purpose)
        if refused is not None:
            return f"Its {name}, {source.hrid}: {refused}"
    return None


def refusals(
    entity: Entity,
    purposes: Sequence[str],
    values: Mapping[str, Any] | None = None,
    *,
    operation: str = "draw",
    depth: int = 0,
    evaluation: Evaluation | None = None,
    material: Material | None = None,
) -> dict[str, str]:
    """The reason each purpose is refused, using the same checks for display and withdrawal:
    its own draw guards, then those of what its material came from (ADR 0180), which also
    refuse it while a state holds their amount."""
    conditions = draw_guards(entity.type)
    names = follows(entity.type) if depth < MAX_DEPTH else ()
    if not conditions and not names:
        return {}
    if values is None:
        from iki_server.entities.services import current_values_of

        values = current_values_of([entity])[entity.pk]
    evaluation = evaluation or Evaluation()
    own = _own_refusals(entity, purposes, values, operation, evaluation) if conditions else {}
    if not names:
        return own
    from iki_server.amounts.services import held_why
    from iki_server.entities.services import current_values_of

    for name, source in followed(entity, values, material=material):
        theirs = (
            material.values[str(source.pk)]
            if material is not None
            else current_values_of([source])[source.pk]
        )
        # A hold on what it holds, or its state, keeps it from use (ADR 0321).
        why = held_why(source, theirs, operation=operation, through=name)
        if why is not None:
            for p in purposes:
                own.setdefault(p, why)
            continue
        for p, message in refusals(
            source,
            purposes,
            theirs,
            operation=operation,
            depth=depth + 1,
            evaluation=evaluation,
            material=material,
        ).items():
            own.setdefault(p, f"Its {name}, {source.hrid}: {message}")
    return own


def _own_refusals(
    entity: Entity,
    purposes: Sequence[str],
    values: Mapping[str, Any],
    operation: str,
    evaluation: Evaluation,
) -> dict[str, str]:
    conditions = draw_guards(entity.type)
    fields = shape(entity.type).fields()
    reads = {n for g in conditions for n in g.reads}
    record = {
        "id": str(entity.pk),
        "hrid": entity.hrid,
        **{n: checking.cel_value(fields[n], values.get(n)) for n in reads},
    }
    calendar = evaluation.date_for(entity.owner_project)
    base = {"record": record, "operation": operation, **calendar.variables}
    found = guards.evaluate(
        entity.type,
        _variables(entity.type),
        dict.fromkeys(purposes, conditions),
        {p: {**base, "purpose": p} for p in purposes},
        {},
        evaluations=dict.fromkeys(purposes, (evaluation, calendar)),
    )
    return {p: refused.message for p, refused in found.items()}

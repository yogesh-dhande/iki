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
    own_of: Mapping[Any, Mapping[str, str]] | None = None,
) -> dict[str, str]:
    """The reason each purpose is refused, using the same checks for display and withdrawal:
    its own draw guards, then those of what its material came from (ADR 0180), which also
    refuse it while a state holds their amount. ``own_of``: each record's own guards'
    refusals, by ID, as :func:`refusals_of` reads them for a page."""
    conditions = draw_guards(entity.type)
    names = follows(entity.type) if depth < MAX_DEPTH else ()
    if not conditions and not names:
        return {}
    if values is None:
        from iki_server.entities.services import current_values_of

        values = current_values_of([entity])[entity.pk]
    evaluation = evaluation or Evaluation()
    if not conditions:
        own: dict[str, str] = {}
    elif own_of is not None and entity.pk in own_of:
        own = dict(own_of[entity.pk])
    else:
        own = own_refusals_of([(entity, values)], purposes, operation, evaluation)[entity.pk]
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
            own_of=own_of,
        ).items():
            own.setdefault(p, f"Its {name}, {source.hrid}: {message}")
    return own


def refusals_of(
    entities: Sequence[Entity],
    purposes: Sequence[str],
    values: Mapping[Any, Mapping[str, Any]],
    *,
    evaluation: Evaluation,
    material: Material,
    operation: str = "draw",
) -> dict[Any, dict[str, str]]:
    """:func:`refusals` for each of a page of records, by ID, with ``material`` from
    :func:`material_of`: the draw guards of the records, and of what their material came
    from, evaluated once for each type."""
    records: dict[Any, tuple[Entity, Mapping[str, Any]]] = {}
    level = [(entity, values[entity.pk]) for entity in entities]
    for depth in range(MAX_DEPTH + 1):
        following: list[tuple[Entity, Mapping[str, Any]]] = []
        for entity, own in level:
            if entity.pk in records:
                continue
            records[entity.pk] = (entity, own)
            if depth < MAX_DEPTH:
                following.extend(
                    (source, material.values[str(source.pk)])
                    for _, source in followed(entity, own, material=material)
                )
        level = following
    own_of = own_refusals_of(list(records.values()), purposes, operation, evaluation)
    return {
        entity.pk: refusals(
            entity,
            purposes,
            values[entity.pk],
            operation=operation,
            evaluation=evaluation,
            material=material,
            own_of=own_of,
        )
        for entity in entities
    }


def own_refusals_of(
    records: Sequence[tuple[Entity, Mapping[str, Any]]],
    purposes: Sequence[str],
    operation: str,
    evaluation: Evaluation,
) -> dict[Any, dict[str, str]]:
    """The refusals of each record's own draw guards, by ID, for each purpose that one
    refuses: each with its values, as stored. One evaluation for each type."""
    by_type: dict[str, list[tuple[Entity, Mapping[str, Any]]]] = {}
    for entity, values in records:
        by_type.setdefault(entity.type, []).append((entity, values))
    out: dict[Any, dict[str, str]] = {}
    for type_name, of_type in by_type.items():
        conditions = draw_guards(type_name)
        fields = shape(type_name).fields()
        reads = {n for g in conditions for n in g.reads}
        contexts: dict[tuple[Any, str], dict[str, Any]] = {}
        evaluations = {}
        for entity, values in of_type:
            record = {
                "id": str(entity.pk),
                "hrid": entity.hrid,
                **{n: checking.cel_value(fields[n], values.get(n)) for n in reads},
            }
            calendar = evaluation.date_for(entity.owner_project)
            base = {"record": record, "operation": operation, **calendar.variables}
            for p in purposes:
                contexts[entity.pk, p] = {**base, "purpose": p}
                evaluations[entity.pk, p] = (evaluation, calendar)
        found = (
            guards.evaluate(
                type_name,
                _variables(type_name),
                dict.fromkeys(contexts, conditions),
                contexts,
                {},
                evaluations=evaluations,
            )
            if conditions
            else {}
        )
        for entity, _ in of_type:
            out[entity.pk] = {
                p: found[entity.pk, p].message for p in purposes if (entity.pk, p) in found
            }
    return out

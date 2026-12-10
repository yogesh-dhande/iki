"""The records referring to a record, by its type's ``referred_by`` sets (ADR 0320).

A type, or a plugin's extension of it, declares named sets of the records that refer to
its records: those of a type, its subtypes' included, whose reference field names the
record, and that the set's ``where`` finds. Its states' guards read them as
``referrers.<name>``, worked out here before they run, from every project: a lot's
release accounts for every investigation of it, wherever it's recorded. Each member is
read as :func:`iki_spec.rules.referrers_schema` says: its ID, HRID, type and revision,
whether it's archived and whether its review is final, its values (its references as IDs)
and its states, and, where the set names the field keeping it, the revision of this
record it refers to and this record's value fields changed since (``changed_since``).

Who reads a guard's message is told only of the members they can open, and counts of the
rest (:func:`unseen_text`); what the guard decides reads them all.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any
from uuid import UUID

import structlog
from django.db.models import Exists, OuterRef

from iki_server.entities import checking, registry
from iki_server.entities.models import Entity, ProjectLink, Revision, RevisionKind
from iki_server.entities.values import shape
from iki_server.org.calendar import CalendarDate, Evaluation
from iki_spec import rules as spec_rules
from iki_spec.model import ReferredBy

__all__ = [
    "Member",
    "Sets",
    "every_set",
    "read",
    "schema",
    "sets_of",
    "unseen_text",
    "watching",
]

log = structlog.get_logger(__name__)

#: The most members a set reads of one record. A set this long can't be checked whole: its
#: guards refuse, saying so, as a guard reading part of a list does.
MAX_MEMBERS = 1000

#: The revisions that change a record's values, which ``changed_since`` reads.
_VALUES = (RevisionKind.EDITED, RevisionKind.MIGRATED, RevisionKind.MOVED)


@dataclass(frozen=True)
class Member:
    """A record in a set: the record, as a guard reads it, and the projects it's in."""

    entity: Entity
    data: dict[str, Any]
    projects: frozenset[UUID]


@dataclass(frozen=True)
class Declared:
    """A set, and the type whose records it's of: the type declaring it, or the type an
    extension declaring it extends."""

    on: str
    wanted: ReferredBy


@cache
def sets_of(type_name: str) -> dict[str, ReferredBy]:
    """Every set a type's records have: its lineage's, then its installed extensions'."""
    if type_name not in registry.types() or type_name == "iki/core.Entity":
        return {}
    declared = registry.effective(type_name)
    out = dict(declared.referred_by)
    for extension in registry.extensions():
        if extension.adds_to in declared.chain:
            for name, wanted in extension.referred_by.items():
                out.setdefault(name, wanted)
    return {n: w for n, w in out.items() if w.type in registry.types()}


@cache
def every_set() -> tuple[Declared, ...]:
    """Every set declared, once each, by the type it's declared on."""
    out = [
        Declared(name, wanted)
        for name, t in registry.types().items()
        for wanted in t.referred_by.values()
    ]
    out.extend(
        Declared(e.adds_to, wanted)
        for e in registry.extensions()
        if e.adds_to in registry.types()
        for wanted in e.referred_by.values()
    )
    return tuple(d for d in out if d.wanted.type in registry.types())


@cache
def watching(type_name: str) -> tuple[Declared, ...]:
    """The sets a record of ``type_name`` is a member of, when its reference names one:
    those of its type or an ancestor."""
    return tuple(d for d in every_set() if registry.is_a(type_name, d.wanted.type))


@cache
def schema(type_name: str) -> dict[str, Any]:
    """What a type's guards read as ``referrers``, as its plugin's validation checked it."""
    every = registry.types()
    sets: dict[str, tuple[str, Mapping[str, Any], Sequence[str]]] = {}
    for name, wanted in sets_of(type_name).items():
        types = sorted(
            t for t in registry.subtypes(wanted.type) if t in every and not every[t].abstract
        )
        sets[name] = (every[wanted.type].label, _fields(wanted.type), types)
    own = shape(type_name).fields()
    return spec_rules.referrers_schema(sets, sorted(n for n, f in own.items() if f.type != "state"))


def _fields(type_name: str) -> dict[str, Any]:
    if type_name == "iki/core.Entity":
        return {}
    return shape(type_name).fields()


@dataclass(frozen=True)
class Sets:
    """Each record's sets, by name, each a list of its members in the order they were
    made, and which of them it can't read whole."""

    members: dict[UUID, dict[str, list[Member]]]
    #: Each record's sets too long to read whole, by name, with how many records were
    #: read of each: more than :data:`MAX_MEMBERS` refer to it, its ``where``'s or not.
    #: A guard reading one refuses rather than work it out on part of it.
    partial: dict[UUID, dict[str, int]]


def read(
    records: Sequence[Entity],
    names: Iterable[str] | None = None,
    *,
    calendars: Mapping[UUID, CalendarDate] | None = None,
) -> Sets:
    """Each record's sets, by name, those of ``names`` (all of its type's when None): a
    few queries a set."""
    out: dict[UUID, dict[str, list[Member]]] = {r.pk: {} for r in records}
    partial: dict[UUID, dict[str, int]] = defaultdict(dict)
    wanted_names = set(names) if names is not None else None
    found: dict[tuple[UUID, str], list[UUID]] = {}
    batch = Evaluation()
    by_type: dict[str, list[Entity]] = defaultdict(list)
    for record in records:
        if record.registry_id is None and record.type in registry.types():
            by_type[record.type].append(record)
    for type_name, of_type in by_type.items():
        for name, wanted in sets_of(type_name).items():
            if wanted_names is not None and name not in wanted_names:
                continue
            for record in of_type:
                out[record.pk][name] = []
            referring, overflowing = _referring(wanted, of_type)
            if wanted.where is not None and any(referring.values()):
                dates = calendars or {r.pk: batch.date_for(r.owner_project) for r in of_type}
                referring = _where(wanted, referring, dates)
            for target, ids in referring.items():
                found[target, name] = ids
            for target, read_ in overflowing.items():
                partial[target][name] = read_
    every = {i for ids in found.values() for i in ids}
    if not every:
        return Sets(out, dict(partial))
    entities = {
        e.pk: e
        for e in Entity.objects.filter(pk__in=every, purged_at__isnull=True)
        if e.type in registry.types()
    }
    from iki_server.entities.services import current_values_of

    values = current_values_of(list(entities.values()))
    projects: dict[UUID, set[UUID]] = defaultdict(set)
    for entity_id, project_id in ProjectLink.objects.filter(entity_id__in=entities).values_list(
        "entity_id", "project_id"
    ):
        projects[entity_id].add(project_id)
    targets = {r.pk: r for r in records}
    changes = _changes(targets.values())
    for type_name, of_type in by_type.items():
        for name, wanted in sets_of(type_name).items():
            if name not in out[of_type[0].pk]:
                continue
            for record in of_type:
                members = []
                for i in found.get((record.pk, name), []):
                    entity = entities.get(i)
                    if entity is None:
                        continue
                    members.append(
                        Member(
                            entity,
                            _member(
                                entity, wanted, values.get(i, {}), record, changes.get(record.pk)
                            ),
                            frozenset(projects[i]),
                        )
                    )
                out[record.pk][name] = members
    return Sets(out, dict(partial))


def _referring(
    wanted: ReferredBy, records: Sequence[Entity]
) -> tuple[dict[UUID, list[UUID]], dict[UUID, int]]:
    """The IDs of the records of ``wanted``'s type, its subtypes' included, whose reference
    names each of ``records`` (or its registry entry, among its project's), and that its
    ``where`` finds, in the order they were made; and the records more than
    :data:`MAX_MEMBERS` refer to, with how many were read. Its ``where`` is applied to
    every record read, so it never finds a set's first members only and calls them all:
    more than that many referring to a record, its set can't be read whole, whatever
    ``where`` finds of them."""
    form = shape(wanted.type)
    f = form.fields().get(wanted.field)
    if f is None:
        return {}, {}
    from iki_server.entities import search

    col = search.column(form, wanted.field)
    if col is None or col.entry is not None:
        return {}, {}
    named = form.model._default_manager.filter(registry__isnull=True, purged_at__isnull=True)
    out: dict[UUID, list[UUID]] = {}
    overflowing: dict[UUID, int] = {}
    for record in records:
        keys = [record.pk]
        query = named
        if record.entry_id is not None:
            keys.append(record.entry_id)
        if col.items is not None:
            query = query.filter(
                Exists(
                    col.items._default_manager.filter(entity_id=OuterRef("pk"), item_id__in=keys)
                )
            )
        else:
            query = query.filter(**{f"{col.path}__in": keys})
        ids = list(
            query.order_by("created_at", "pk").values_list("pk", flat=True)[: MAX_MEMBERS + 1]
        )
        if len(ids) > MAX_MEMBERS:
            log.warning(
                "entities.referrers_too_many",
                type=record.type,
                set=wanted.name,
                record=str(record.pk),
                at_most=MAX_MEMBERS,
            )
            overflowing[record.pk] = len(ids)
        out[record.pk] = ids
    return out, overflowing


def _where(
    wanted: ReferredBy, found: dict[UUID, list[UUID]], calendars: Mapping[UUID, CalendarDate]
) -> dict[UUID, list[UUID]]:
    """Of each record's referring records, those its set's ``where`` is true of. One that
    can't be worked out is kept: a guard reading the set then counts it, as a guard fails
    closed."""
    from iki_server.entities.services import current_values_of

    every = {i for ids in found.values() for i in ids}
    if not every:
        return found
    entities = list(Entity.objects.filter(pk__in=every))
    values = current_values_of(entities)
    fields = _fields(wanted.type)
    variables = spec_rules.rule_variables(
        spec_rules.record_schema(registry.types()[wanted.type].label, fields, None)
    )
    records = {e.pk: e for e in entities}
    dates = {d.time_zone: d for d in calendars.values()}
    order = list(
        dict.fromkeys(
            (calendars[target].time_zone, pk)
            for target, ids in found.items()
            for pk in ids
            if pk in records
        )
    )
    contexts = [
        {
            "record": {
                "id": str(pk),
                "hrid": records[pk].hrid,
                **{n: checking.cel_value(f, values[pk].get(n)) for n, f in fields.items()},
            },
            **dates[zone].variables(),
        }
        for zone, pk in order
    ]
    results = spec_rules.evaluate(variables, [(wanted.where or "", spec_rules.CONDITION)], contexts)
    keep = set()
    for pk, (outcome,) in zip(order, results, strict=True):
        if outcome.error is not None and not outcome.empty:
            log.warning("entities.referrers_where_unworkable", set=wanted.name, error=outcome.error)
            keep.add(pk)
        elif outcome.value:
            keep.add(pk)
    return {
        target: [i for i in ids if (calendars[target].time_zone, i) in keep]
        for target, ids in found.items()
    }


def _changes(records: Iterable[Entity]) -> dict[UUID, list[tuple[int, list[str]]]]:
    """Each record's revisions that changed its values: their numbers, and which fields."""
    from iki_server.entities.history import FieldNames

    by_id = {r.pk: r for r in records}
    out: dict[UUID, list[tuple[int, list[str]]]] = defaultdict(list)
    if not by_id:
        return out
    names: dict[str, FieldNames] = {}
    for revision in Revision.objects.filter(entity_id__in=by_id, kind__in=_VALUES).order_by(
        "entity_id", "number"
    ):
        type_name = by_id[revision.entity_id].type
        if type_name not in names:
            names[type_name] = FieldNames.for_type(type_name)
        out[revision.entity_id].append((revision.number, names[type_name].changed(revision)))
    return out


def _member(
    entity: Entity,
    wanted: ReferredBy,
    values: Mapping[str, Any],
    record: Entity,
    changes: Sequence[tuple[int, list[str]]] | None,
) -> dict[str, Any]:
    from iki_server.reviews import pins

    fields = _fields(wanted.type)
    review = pins.review_of(entity.type)
    final = False
    if review is not None and not review[1].opens:
        final = values.get(review[1].field) in review[1].needs.final
    referred = values.get(wanted.revision) if wanted.revision is not None else None
    changed: list[str] | None = None
    if isinstance(referred, int):
        own = shape(record.type).fields()
        seen = {
            n
            for number, names in changes or ()
            if number > referred
            for n in names
            if n in own and own[n].type != "state"
        }
        changed = sorted(seen)
    return {
        "id": str(entity.pk),
        "hrid": entity.hrid,
        "type": entity.type,
        "revision": entity.revision,
        "archived": entity.archived_at is not None,
        "final": final,
        "values": {
            n: checking.cel_value(f, values.get(n)) for n, f in fields.items() if f.type != "state"
        },
        "states": {n: values.get(n) for n, f in fields.items() if f.type == "state"},
        "referred_revision": referred if isinstance(referred, int) else None,
        "changed_since": changed,
    }


def unseen_text(count: int) -> str:
    """What a guard's message adds when it counted records whoever reads it can't open."""
    return (
        f"Iki also counted {count:,} record{'s' if count != 1 else ''} in "
        f"{'a project' if count == 1 else 'projects'} you can’t open."
    )

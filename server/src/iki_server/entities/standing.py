"""Standing guards (ADR 0320): a state's guards that hold for as long as a record is in it.

A guard is checked as its state is set (ADR 0128). One marked ``standing`` holds after
too, while the record stays in the state: its check reads the records referring to it
(``referrers``, :mod:`iki_server.entities.referrers`), which change without it changing.
So when a record in one of a type's ``referred_by`` sets is created or revised, in any
project, the standing guards of each record it refers to, in the state that record is in,
are checked again (:func:`noticed`), by no one, as the validator holds them to read
nothing of who's acting:

- one that doesn't hold flags the record: a :class:`GuardLapse`, saying which guard, its
  message and since which records' changes, shown on its page, in the API and in MCP.
  It's audited (``entity.guard_lapsed``), and the people with a lab role setting the state
  are told, in the record's project, as each new record is added to why;
- one that holds again clears it (``entity.guard_holds``), and so does the record leaving
  the state.

A released lot with an investigation opened on it since, in any project, is so flagged,
not silently left standing. The flag's message names only the records everyone who can
read the lot can open; the API names, to each reader, those they can open of the records
it's since, and counts the rest.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from functools import cache
from typing import TYPE_CHECKING, Any
from uuid import UUID

import structlog
from django.db.models.functions import Now

from iki_server.entities import referrers, registry
from iki_server.entities.models import (
    Entity,
    GuardLapse,
    Revision,
    RevisionKind,
    StandingChecked,
)
from iki_server.notifications import kinds
from iki_server.org.calendar import DateRule, Evaluation

if TYPE_CHECKING:
    from iki_server.accounts.models import User

__all__ = [
    "LAPSED",
    "before",
    "changed",
    "deployed",
    "digest_of",
    "imported",
    "lapses_of",
    "noticed",
    "noticed_alike",
    "recheck",
    "referred_by",
    "watched_fields",
]

log = structlog.get_logger(__name__)

LAPSED = kinds.register(
    kinds.Kind(
        "records.guard_lapsed",
        "A condition on a record's state is no longer met",
        "A record you may set to its state is in it, and a record referring to it was "
        "made or revised since, so a condition on that state is no longer met: such as "
        "an investigation opened on a released lot (ADR 0320).",
        group="Work",
    )
)

#: The most records a flag says it's since: the latest are kept.
MAX_SINCE = 20


#: The revisions of a record that change what its own standing guards read of it.
_OWN = frozenset({RevisionKind.EDITED, RevisionKind.MIGRATED, RevisionKind.MOVED})


def noticed(entity: Entity, revision: Revision, was: Mapping[str, Any]) -> None:
    """After a record's revision (``was``: the values it changed, as they were): the
    standing guards of the records it refers to through the sets it's in are checked
    again; and its own, if it's flagged, or its values changed in a state that has them."""
    if entity.registry_id is not None or entity.type not in registry.types():
        return
    change = "created" if revision.kind == RevisionKind.CREATED else "revised"
    because = {"id": str(entity.pk), "hrid": entity.hrid, "change": change}
    if referred := referred_by(entity.type, [entity], {entity.pk: was}):
        recheck(referred, because=because)
    if not has_standing(entity.type):
        return
    if GuardLapse.objects.filter(entity_id=entity.pk).exists():
        recheck([entity.pk])
    elif revision.kind in _OWN and _stands(entity):
        recheck([entity.pk], because=because)


def noticed_alike(
    type_name: str, records: Sequence[Entity], was: Mapping[UUID, Mapping[str, Any]]
) -> None:
    """:func:`noticed`, for records of one type revised or made together, by a bulk
    import or a recheck: each record they refer to checked again once."""
    if type_name not in registry.types() or not records:
        return
    for target, because in _referred_each(type_name, records, was).items():
        recheck([target], because=because)


def before(ids: Iterable[UUID]) -> dict[UUID, dict[str, Any]]:
    """What each of these records refers to through the sets it's a member of, before a
    change that bypasses the write pipeline: for :func:`changed` to pass as ``was``."""
    from iki_server.entities.services import current_values_of

    records = [
        e
        for e in Entity.objects.filter(pk__in=list(ids), registry_id__isnull=True)
        if e.type in registry.types() and referrers.watching(e.type)
    ]
    if not records:
        return {}
    values = current_values_of(records)
    out: dict[UUID, dict[str, Any]] = {}
    for record in records:
        watched = watched_fields(record.type)
        out[record.pk] = {n: v for n, v in values[record.pk].items() if n in watched}
    return out


def changed(ids: Iterable[UUID], was: Mapping[UUID, Mapping[str, Any]] | None = None) -> None:
    """After records were made, revised, brought or purged by a path that bypasses the
    write pipeline (a bundle, a registry entry's change reaching its records, a deploy's
    migrations, a plugin's purge): the standing guards of the records they refer to, and
    their own, checked again, as :func:`noticed` checks them for one record. ``was``: what
    they referred to before (:func:`before`)."""
    records = [
        e
        for e in Entity.objects.filter(pk__in=list(ids), registry_id__isnull=True)
        if e.type in registry.types()
    ]
    by_type: dict[str, list[Entity]] = defaultdict(list)
    for record in records:
        by_type[record.type].append(record)
    for type_name, of_type in sorted(by_type.items()):
        for start in range(0, len(of_type), _CHUNK):
            noticed_alike(type_name, of_type[start : start + _CHUNK], was or {})
        if has_standing(type_name):
            for start in range(0, len(of_type), _CHUNK):
                recheck([r.pk for r in of_type[start : start + _CHUNK]])


def digest_of(type_name: str) -> str:
    """What a type's records in a state are checked again against: its standing guards, its
    sets, and the versions of the plugins of it and of every type in its sets (a migration,
    or a state moved, comes with a version)."""
    from iki_server.entities.states import state_fields

    plugins = registry.plugins()
    types = registry.types()
    sets = referrers.sets_of(type_name)
    found = [
        (field, state, g)
        for field, f in state_fields(type_name).items()
        for state, st in f.states.items()
        for g in st.guards.values()
        if g.standing
    ]
    guards = sorted(
        [field, state, g.name, g.check, g.when, g.message, g.added_by, list(g.referrers)]
        for field, state, g in found
    )
    # The type, and each type whose records may be in a set: its type's subtypes too.
    of = {type_name} | {
        t
        for t in types
        if not types[t].abstract
        and any(w.type in registry.effective(t).chain for w in sets.values())
    }
    owners = {types[c].plugin for t in of for c in registry.effective(t).chain if c in types}
    owners |= {g.added_by for _, _, g in found if g.added_by}
    owners |= {w.plugin for w in sets.values() if w.plugin}
    data = {
        "guards": guards,
        "sets": sorted(
            [n, w.type, w.field, w.where, w.revision, w.plugin] for n, w in sets.items()
        ),
        "plugins": sorted([p, plugins[p].version] for p in owners if p in plugins),
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def deployed() -> int:
    """After a deploy: the records in a state of each type whose standing guards, sets, or
    the versions of the plugins of it or of the types in its sets changed since a deploy
    last did, checked again (:func:`digest_of`). Returns how many it checked. Call it in the
    sync's transaction."""
    count = 0
    standing: set[str] = set()
    for type_name in sorted(registry.types()):
        entity_type = registry.types()[type_name]
        if entity_type.abstract or not has_standing(type_name):
            continue
        standing.add(type_name)
        digest = digest_of(type_name)
        known = StandingChecked.objects.filter(type=type_name).first()
        if known is not None and known.digest == digest:
            continue
        ids = list(
            Entity.objects.filter(type=type_name, registry_id__isnull=True, purged_at__isnull=True)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        for start in range(0, len(ids), _CHUNK):
            recheck(ids[start : start + _CHUNK])
        count += len(ids)
        StandingChecked.objects.update_or_create(
            type=type_name, defaults={"digest": digest, "checked_at": Now()}
        )
    StandingChecked.objects.exclude(type__in=standing).delete()
    # Those flagged of a type that no longer has standing guards, or isn't installed. A
    # type's guard that's gone changes its digest, and its recheck clears them.
    for lapse in GuardLapse.objects.exclude(entity__type__in=standing).select_related("entity"):
        lapse.delete()
        _held(lapse.entity, lapse, left=False)
    return count


#: How many records a recheck reads at once.
_CHUNK = 200


def imported(run: Any) -> None:  # noqa: ANN401 - an ActionRun
    """:func:`noticed_alike`, for the records a bulk import (ADR 0056) created."""
    from iki_server.runs.models import EffectKind, RunEffect

    created = RunEffect.objects.filter(run=run, kind=EffectKind.CREATED).values("entity_id")
    entities = Entity.objects.filter(pk__in=created, registry_id__isnull=True)
    for type_name in entities.values_list("type", flat=True).distinct():
        if not referrers.watching(type_name):
            continue
        ids = list(entities.filter(type=type_name).values_list("pk", flat=True))
        for start in range(0, len(ids), 500):
            chunk = list(Entity.objects.filter(pk__in=ids[start : start + 500]))
            noticed_alike(type_name, chunk, {})


@cache
def has_standing(type_name: str) -> bool:
    """A type's states have standing guards, its own or its extensions'."""
    from iki_server.entities.states import state_fields

    return any(
        g.standing
        for f in state_fields(type_name).values()
        for st in f.states.values()
        for g in st.guards.values()
    )


def _stands(entity: Entity) -> bool:
    """The record's current states have standing guards."""
    from iki_server.entities.services import current_values, specific
    from iki_server.entities.states import state_fields_of

    found = state_fields_of(entity)
    values = current_values(specific(entity))
    for name, f in found.items():
        state = f.states.get(values.get(name) or "")
        if state is not None and any(g.standing for g in state.guards.values()):
            return True
    return False


def watched_fields(type_name: str) -> frozenset[str]:
    """The reference fields of a type's records through which they're in others' sets."""
    return frozenset(d.wanted.field for d in referrers.watching(type_name))


def referred_by(
    type_name: str, records: Sequence[Entity], was: Mapping[UUID, Mapping[str, Any]]
) -> set[UUID]:
    """The records ``records`` refer to through the sets they're members of, before their
    revisions (``was``, by record) and after."""
    return set(_referred_each(type_name, records, was))


def _referred_each(
    type_name: str, records: Sequence[Entity], was: Mapping[UUID, Mapping[str, Any]]
) -> dict[UUID, dict[str, str]]:
    """:func:`referred_by`, each with the latest of ``records`` referring to it."""
    watching = referrers.watching(type_name)
    if not watching:
        return {}
    from iki_server.entities.services import current_values_of
    from iki_server.entities.values import shape

    fields = shape(type_name).fields()
    now = current_values_of(list(records))
    candidates: dict[UUID, set[str]] = defaultdict(set)
    by: dict[UUID, dict[str, str]] = {}
    for record in records:
        for declared in watching:
            f = fields.get(declared.wanted.field)
            if f is None:
                continue
            before = was.get(record.pk, {})
            for value in (now.get(record.pk, {}).get(f.name), before.get(f.name)):
                for target in value if isinstance(value, list) else [value]:
                    if isinstance(target, UUID):
                        candidates[target].add(declared.on)
                        by[target] = {
                            "id": str(record.pk),
                            "hrid": record.hrid,
                            "change": "created" if record.revision == 1 else "revised",
                        }
    if not candidates:
        return {}
    out: dict[UUID, dict[str, str]] = {}
    for target in Entity.objects.filter(pk__in=candidates, registry_id__isnull=True).only(
        "pk", "type"
    ):
        if any(registry.is_a(target.type, on) for on in candidates[target.pk]):
            out[target.pk] = by[target.pk]
    return out


def recheck(ids: Iterable[UUID], *, because: Mapping[str, str] | None = None) -> None:
    """Checks again the standing guards of each record's states as they are now, flagging
    it where one doesn't hold, ``because`` a record referring to it changed, and clearing
    the flags of those that hold, or that are on a state it's left."""
    from iki_server.entities import guards
    from iki_server.entities.services import current_values_of
    from iki_server.entities.states import state_fields_of

    records = list(
        Entity.objects.filter(pk__in=set(ids), registry_id__isnull=True, purged_at__isnull=True)
        .select_related("owner_project")
        .order_by("pk")
    )
    records = [r for r in records if r.type in registry.types() and r.owner_project is not None]
    if not records:
        return
    values = current_values_of(records)
    asks: list[guards.Ask] = []
    at = Evaluation().instant
    standing: dict[tuple[UUID, str], str] = {}
    for record in records:
        for name, f in state_fields_of(record).items():
            current = values[record.pk].get(name)
            state = f.states.get(current or "")
            if state is None:
                continue
            standing[record.pk, name] = state.name
            # Each on its own: a state's guards stop at the first that refuses, and each
            # that doesn't hold is its own flag.
            asks.extend(
                guards.Ask(
                    record,
                    name,
                    [replace(state, guards={n: g})],
                    values[record.pk],
                    evaluation=Evaluation(at),
                )
                for n, g in state.guards.items()
                if g.standing
            )
    found = guards.refusals_of(None, asks)
    failing: dict[tuple[UUID, str, str], guards.Refusal] = {}
    date_rules: dict[tuple[UUID, str, str], list[DateRule]] = {}
    for ask, refused in zip(asks, found, strict=True):
        if ask.evaluation is not None and ask.evaluation.date_rules:
            name = next(iter(ask.states[0].guards))
            date_rules[ask.entity.pk, ask.field, name] = ask.evaluation.date_rules
        for refusal in refused.values():
            failing[ask.entity.pk, ask.field, refusal.guard.name] = refusal
    by_id = {r.pk: r for r in records}
    existing = {
        (lapse.entity_id, lapse.field, lapse.guard): lapse
        for lapse in GuardLapse.objects.select_for_update().filter(entity_id__in=by_id)
    }
    for key, lapse in existing.items():
        entity_id, name, _ = key
        if key in failing and standing.get((entity_id, name)) == lapse.state:
            continue
        lapse.delete()
        left = standing.get((entity_id, name)) != lapse.state
        _held(by_id[entity_id], lapse, left=left, date_rules=date_rules.get(key, ()))
    for key, refusal in failing.items():
        entity_id, name, _ = key
        _lapsed(
            by_id[entity_id],
            name,
            standing[entity_id, name],
            refusal,
            existing.get(key),
            because,
            date_rules=date_rules.get(key, ()),
        )


def _lapsed(
    record: Entity,
    field: str,
    state: str,
    refusal: Any,  # noqa: ANN401 - a guards.Refusal
    lapse: GuardLapse | None,
    because: Mapping[str, str] | None,
    *,
    date_rules: Sequence[DateRule] = (),
) -> None:
    from iki_server.audit import log as audit

    guard = refusal.guard
    since = list(lapse.since) if lapse is not None else []
    new = because is not None and all(s.get("id") != because["id"] for s in since)
    if because is not None:
        since = [s for s in since if s.get("id") != because["id"]] + [dict(because)]
    since = since[-MAX_SINCE:]
    fields = {
        "state": state,
        "added_by": guard.added_by or "",
        "label": guard.description or guard.name,
        "message": refusal.message,
        "since": since,
        "unseen": sorted(refusal.unseen),
    }
    if lapse is None:
        lapse = GuardLapse.objects.create(entity=record, field=field, guard=guard.name, **fields)
        new = True
    else:
        for k, v in fields.items():
            setattr(lapse, k, v)
        lapse.updated_at = Now()
        lapse.save()
    if not new:
        return
    audit.record(
        "entity.guard_lapsed",
        target=record,
        project=record.owner_project,
        data={
            "field": field,
            "state": state,
            "guard": guard.name,
            "added_by": guard.added_by,
            "revision": record.revision,
            "since": [s["id"] for s in since],
            **({"date_rules": date_rules} if date_rules else {}),
        },
    )
    log.info(
        "entities.guard_lapsed",
        entity=str(record.pk),
        field=field,
        state=state,
        guard=guard.name,
    )
    _tell(record, field, state, guard)


def _held(
    record: Entity, lapse: GuardLapse, *, left: bool, date_rules: Sequence[DateRule] = ()
) -> None:
    from iki_server.audit import log as audit

    audit.record(
        "entity.guard_holds",
        target=record,
        project=record.owner_project,
        data={
            "field": lapse.field,
            "state": lapse.state,
            "guard": lapse.guard,
            "added_by": lapse.added_by or None,
            "revision": record.revision,
            "left_the_state": left,
            **({"date_rules": date_rules} if date_rules else {}),
        },
    )


def _tell(
    record: Entity,
    field: str,
    state: str,
    guard: Any,  # noqa: ANN401 - a spec Guard
) -> None:
    """Whoever may set the record's state in its project hears its guard lapsed: of the
    record itself, never of the record whose change lapsed it, which may be in a project
    they can't open. A notification is one text for everyone told, and its email leaves
    Iki; the record's page names what its reader may open (:func:`lapses_of`)."""
    from iki_server.entities import holds
    from iki_server.entities.states import state_fields_of
    from iki_server.notifications import services as notifications

    f = state_fields_of(record).get(field)
    target = f.states.get(state) if f is not None else None
    if target is None or record.owner_project is None:
        return
    people = list(holds.reviewers(record.owner_project, target.set_by))
    if not people:
        return
    condition = guard.description or guard.message
    notifications.notify(
        people,
        LAPSED,
        title=f"{record.hrid} is {target.label}, but a condition on it is no longer met",
        body=f"This is no longer met: {condition} Its page says what changed and what to do.",
        path=f"/entities/{record.pk}",
        project=record.owner_project,
        about=[record],
    )


def lapses_of(user: User, ids: Sequence[UUID]) -> dict[UUID, list[dict[str, Any]]]:
    """The flags on these records, as ``LapseOut``, by record. Each guard is checked again
    as ``user`` reads it, so its message names the records referring to the record they
    can open, and counts the rest; ``since`` names those of the records whose changes found
    it they can open, and ``unseen`` counts the others."""
    from iki_server.entities import access, guards
    from iki_server.entities.services import current_values_of
    from iki_server.entities.states import state_fields_of

    rows = list(GuardLapse.objects.filter(entity_id__in=ids).order_by("found_at", "pk"))
    if not rows:
        return {}
    records = {
        e.pk: e
        for e in Entity.objects.filter(pk__in={r.entity_id for r in rows}).select_related(
            "owner_project"
        )
    }
    values = current_values_of(list(records.values()))
    asks: list[guards.Ask] = []
    at: dict[int, int] = {}
    for row in rows:
        record = records[row.entity_id]
        f = state_fields_of(record).get(row.field)
        state = f.states.get(row.state) if f is not None else None
        guard = state.guards.get(row.guard) if state is not None else None
        if state is None or guard is None or values[record.pk].get(row.field) != row.state:
            continue
        at[row.pk] = len(asks)
        asks.append(
            guards.Ask(
                record, row.field, [replace(state, guards={guard.name: guard})], values[record.pk]
            )
        )
    unseen: list[dict[str, int]] = []
    refused = guards.refusals_of(user, asks, unseen=unseen)
    mentioned = {UUID(s["id"]) for row in rows for s in row.since}
    readable = set(access.visible(user).filter(pk__in=mentioned).values_list("pk", flat=True))
    out: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        record = records[row.entity_id]
        f = state_fields_of(record).get(row.field)
        state = f.states.get(row.state) if f is not None else None
        message, hidden = row.message, len(row.unseen)
        if (n := at.get(row.pk)) is not None:
            hidden = unseen[n].get(row.state, 0)
            if (now := refused[n].get(row.state)) is not None:
                message = now.message
        shown = [s for s in row.since if UUID(s["id"]) in readable]
        out[row.entity_id].append(
            {
                "field": row.field,
                "state": row.state,
                "state_label": state.label if state is not None else row.state,
                "guard": row.guard,
                "added_by": row.added_by or None,
                "label": row.label,
                "message": message,
                "since": [{"id": s["id"], "hrid": s["hrid"], "change": s["change"]} for s in shown],
                "unseen": max(hidden, len(row.since) - len(shown)),
                "found_at": row.found_at,
                "updated_at": row.updated_at,
            }
        )
    return out

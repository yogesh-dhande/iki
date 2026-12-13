"""Whether what happened to a record is an event a trigger or a type's notification selects
(ADR 0312): one matcher for both, so a trigger and a notification declared with the same
selector fire on exactly the same changes.

What happened is :class:`Happened`: a record made (``created``), registered as a new
registry entry (``registered``), edited or set to another state (``changed``, with each field
it changed, before and after), sent to a service (``received``), or one of its results
released back (``released``). Each consumer gives :func:`matching` the selectors that may
fire, as :class:`Selecting`, and gets back each one that does with the record it fires for:

- the record itself, if it's of the selector's type (or a subtype), the event is one of its
  ``event``, and for ``changed``, one of its own ``field`` changed, into its ``to`` values and
  out of its ``from`` ones (or, without ``field``, any of the record's own did);
- for ``changed``, each record of the selector's type whose reference names the record that
  changed, for a ``ref.field`` whose field changed that way: a booking whose instrument went
  out of service. At most :data:`MAX_REFERRING` of them, newest first, and only in
  ``project``'s records when it's given;

and of those, only the records its ``where`` finds, as the change leaves them. A registry
entry's own change fans out to nothing: it changes in the registry, not with a project's
record (ADR 0115).

Who is told, or whose run starts, stays the consumer's: a notification checks each person
it would tell, and a trigger fires only where a project's Admin turned it on, and never for
a triggered run's changes (ADR 0080, ADR 0310).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

import structlog

from iki_spec.model import EventSelector

if TYPE_CHECKING:
    from iki_server.entities.models import Entity

__all__ = ["MAX_REFERRING", "Happened", "Selecting", "matching", "shown"]

logger = structlog.get_logger("iki.entities")

#: The most records a change to one they refer to fires a selector for: a booking's
#: instrument's, say.
MAX_REFERRING = 1000


@dataclass(frozen=True)
class Happened:
    """Something that happened to a record, as a selector matches it."""

    #: ``created``, ``registered``, ``changed``, ``received`` or ``released``.
    event: str
    entity: Entity
    #: For ``changed``: each field it changed, (before, after), as the database stores them.
    values: Mapping[str, tuple[Any, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class Selecting[K]:
    """A selector one consumer may fire: ``key`` is the consumer's (a trigger turned on in a
    project, a declared notification), and ``type`` the type, with its subtypes, whose
    records it fires for."""

    key: K
    type: str
    when: EventSelector
    #: What its log lines call it.
    name: str = ""


def shown(when: EventSelector) -> dict[str, Any]:
    """A selector's keys, as its manifest says them (ADR 0312), for the API."""
    return {
        "event": list(when.on),
        "field": list(when.fields),
        "to": list(when.to_values),
        "from": list(when.from_values),
        "where": when.where,
    }


def matching[K](
    happened: Happened, selecting: Sequence[Selecting[K]], *, project: UUID | None = None
) -> list[tuple[Selecting[K], Entity]]:
    """Each of ``selecting`` that ``happened`` fires, with the record it fires for: the one it
    happened to, or for a ``ref.field``, each record naming it, of ``project``'s only when
    it's given. In order: ``selecting``'s, each one's records newest first."""
    from iki_server.entities import registry

    entity = happened.entity
    if entity.registry_id is not None:
        return []
    out: list[tuple[Selecting[K], Entity]] = []
    for s in selecting:
        if happened.event not in s.when.on:
            continue
        if (
            registry.is_a(entity.type, s.type)
            and _own(s.when, happened)
            and (s.when.where is None or _found(entity, s.type, s.when.where, s.name))
        ):
            out.append((s, entity))
        if happened.event == "changed":
            out.extend((s, record) for record in _referring(s, happened, project))
    return out


def _own(when: EventSelector, happened: Happened) -> bool:
    """Whether the event, as it happened to the record itself, is one ``when`` selects."""
    if happened.event != "changed":
        return True
    if not when.fields:
        return any(before != after for before, after in happened.values.values())
    return any(
        name in happened.values and when.changes(*happened.values[name]) for name in when.own
    )


def _referring[K](s: Selecting[K], happened: Happened, project: UUID | None) -> list[Entity]:
    """The records of ``s``'s type naming the one that changed through a reference, for each
    of its ``ref.field`` whose field changed as it selects, that its ``where`` finds."""
    from iki_server.entities import registry
    from iki_server.entities.values import shape

    if not s.when.referenced or s.type not in registry.types():
        return []
    entity = happened.entity
    fields = shape(s.type).fields()
    found: dict[Any, Entity] = {}
    for ref, name in s.when.referenced:
        f = fields.get(ref)
        if f is None or not any(registry.is_a(entity.type, t) for t in f.to):
            continue
        if name not in happened.values or not s.when.changes(*happened.values[name]):
            continue
        for record in _referrers(s, ref, entity, project):
            if record.pk not in found and (
                s.when.where is None or _found(record, s.type, s.when.where, s.name)
            ):
                found[record.pk] = record
    return list(found.values())


def _referrers[K](s: Selecting[K], ref: str, target: Entity, project: UUID | None) -> list[Entity]:
    """The records of ``s``'s type whose ``ref`` names ``target``: by it, or by its registry
    entry, among those in its project (ADR 0115). Of ``project``'s only, when it's given."""
    from iki_server.entities import search
    from iki_server.entities.values import shape

    form = shape(s.type)
    col = search.column(form, ref)
    if col is None or col.entry is not None:
        return []
    named = form.model._default_manager.filter(
        archived_at__isnull=True, purged_at__isnull=True, registry__isnull=True
    )
    if project is not None:
        named = named.filter(owner_project_id=project)
    if target.entry_id is not None:
        found = named.filter(
            **{col.path: target.entry_id}, owner_project_id=target.owner_project_id
        )
    else:
        found = named.filter(**{col.path: target.pk})
    records = list(found.order_by("-created_at")[: MAX_REFERRING + 1])
    if len(records) > MAX_REFERRING:
        logger.warning(
            "selector_too_many_referring",
            selector=s.name,
            entity=str(target.pk),
            at_most=MAX_REFERRING,
        )
        records = records[:MAX_REFERRING]
    return records


def _found(record: Entity, type_name: str, where: Mapping[str, Any], name: str) -> bool:
    """Whether a selector's conditions, on ``type_name`` and its subtypes, find the record
    as it is now."""
    from iki_server.entities import search
    from iki_server.entities.values import shape, subtypes

    form = shape(record.type)
    compiler = search._Compiler(None, form, None, subtypes(type_name))
    q = compiler.condition(where, "#/where")
    if compiler.errors:
        logger.warning("selector_conditions_failed", selector=name, errors=compiler.errors)
        return False
    return bool(form.model._default_manager.filter(pk=record.pk).filter(q).exists())

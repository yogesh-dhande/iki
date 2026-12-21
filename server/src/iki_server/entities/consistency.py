"""Compare current record values with committed history (ADR 0025)."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db.models import OuterRef, Subquery

from iki_server.core.snapshots import snapshot
from iki_server.entities import registry, services
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import shape
from iki_spec.model import stored_in_list_table


@dataclass(frozen=True)
class CurrentCheck:
    revision: int
    entry_revision: int | None
    ok: bool | None
    detail: str | None = None


def type_not_installed(name: str) -> str:
    return (
        f"The record type {name} isn’t installed. "
        "Iki can’t check this record until the type is installed."
    )


def check_current(ids: Sequence[UUID]) -> dict[UUID, CurrentCheck]:
    """Read both sides anew in one snapshot, including the current entry for each record.

    The history reader composes each part at or before the head, in the installed
    schema. Migrations already transform both tables, including units. A list
    added since the last write to its part has no history yet and reads as empty.
    """
    with snapshot():
        records = list(Entity.objects.filter(pk__in=ids, purged_at=None))
        keys = {e.pk for e in records} | {e.entry_id for e in records if e.entry_id}
        latest = Revision.objects.filter(entity_id=OuterRef("pk")).order_by("-number")
        heads = {
            key: (revision, revision == last)
            for key, revision, last in Entity.objects.filter(pk__in=keys, purged_at=None)
            .annotate(last=Subquery(latest.values("number")[:1]))
            .values_list("pk", "revision", "last")
        }
        readable = []
        results = {}
        for entity in records:
            if entity.type in registry.types():
                readable.append(entity)
            else:
                results[entity.pk] = CurrentCheck(
                    entity.revision, None, None, type_not_installed(entity.type)
                )
        current = services.current_values_of(readable)
        wanted = [
            (e, e.revision, heads.get(e.entry_id, (0, False))[0] if e.entry_id else None)
            for e in readable
        ]
        kept = services.values_and_entries_at(wanted)
        for (entity, number, entry), (history, _) in zip(wanted, kept, strict=True):
            ok = heads[entity.pk][1]
            if entity.entry_id:
                ok = ok and heads.get(entity.entry_id, (0, False))[1]
            for name, field in shape(entity.type).fields().items():
                if name in history and history[name] is None and stored_in_list_table(field):
                    history[name] = []
            results[entity.pk] = CurrentCheck(number, entry, ok and current[entity.pk] == history)
        return results

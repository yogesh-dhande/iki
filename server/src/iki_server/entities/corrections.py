"""When a change needs an explanation, at the form, at launch and again at save (ADR 0392)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.db import connection

from iki_server.entities.models import Entity, RevisionKind

if TYPE_CHECKING:
    from iki_server.reviews.pins import Pin

KINDS = (RevisionKind.EDITED, RevisionKind.ARCHIVED, RevisionKind.RESTORED)


@dataclass(frozen=True)
class Reasons:
    regulated: bool
    records_data: bool
    pending: bool
    shared: bool
    reopened: bool

    @property
    def regulated_data(self) -> bool:
        return self.regulated and self.records_data

    def flags(self) -> dict[str, bool | None]:
        return {
            "edit_reason_required": self.pending or self.shared or self.reopened or None,
            "correction_reason_required": self.regulated_data or None,
            "archive_reason_required": self.regulated or self.pending or None,
        }

    def take_requires_reason(self, current: Any) -> bool:  # noqa: ANN401 - one assignment value
        # A list take only appends. A stale single assignment is replaced.
        return (
            self.reopened
            or self.pending
            or (self.regulated_data and current is not None and not isinstance(current, list))
        )

    def missing(
        self, previous: Iterable[Any], *, archive: bool = False, shared: bool = False
    ) -> str:
        if self.pending or (shared and self.shared):
            return "Give a reason for this change. A pending signature will lapse."
        if self.regulated and archive:
            return "Give a reason for archiving or restoring this record."
        if self.regulated_data and any(value not in (None, "", [], {}) for value in previous):
            return "Give a reason for changing a saved value on this record."
        return ""


def _regulated(records: Sequence[Entity], *, writing: bool) -> set[UUID]:
    """A record follows its owner. An entry follows all projects holding it.

    Writers already hold the record or shared entry lock. Share the project
    locks in key order until commit so administrators cannot switch policy
    between this decision and the write. Concurrent edits can share them.
    """
    owners = {r.pk: r.owner_project_id for r in records if r.owner_project_id}
    entries = [r.pk for r in records if r.registry_id]
    holders = (
        list(
            Entity.objects.filter(entry_id__in=entries)
            .order_by()
            .values_list("entry_id", "owner_project_id")
            .distinct()
        )
        if entries
        else []
    )
    projects = set(owners.values()) | {pk for _, pk in holders}
    if not projects:
        return set()
    with connection.cursor() as cursor:
        # Lock even the projects currently in Research. After waiting for a
        # concurrent switch, PostgreSQL returns the updated row.
        query = "SELECT id, regulated FROM iki_project WHERE id = ANY(%s::uuid[]) ORDER BY id"
        if writing:
            query += " FOR SHARE"
        cursor.execute(query, [list(projects)])
        enabled = {pk for pk, regulated in cursor if regulated}
    return {record for record, pk in owners.items() if pk in enabled} | {
        entry for entry, pk in holders if pk in enabled
    }


def rules(
    records: Sequence[Entity],
    *,
    writing: bool = False,
    pinned: Mapping[UUID, Pin | None] | None = None,
) -> dict[UUID, Reasons]:
    """Read the records' own pins and signatures, including on shared facts, in batches."""
    from iki_server.entities import notebook_library, protocols
    from iki_server.reviews import pins
    from iki_server.signatures import services as signatures

    # These definitions are written as drafts and approved as immutable editions.
    editions = {notebook_library.TEMPLATE, protocols.VERSION}
    protected = _regulated(records, writing=writing)
    if pinned is None:
        pinned = pins.pins_of(records)
    pending = signatures.pending_targets(records)
    return {
        r.pk: Reasons(
            regulated=r.pk in protected or ((pin := pinned[r.pk]) is not None and pin.regulated),
            records_data=r.pk in protected or r.type not in editions,
            pending=r.pk in pending,
            shared=r.entry_id in pending,
            reopened=r.has_been_locked and not r.locked_by,
        )
        for r in records
    }


def preserves_items(before: Sequence[Any] | None, after: Sequence[Any] | None) -> bool:
    """Each saved item must match a distinct item, in order, even with duplicates."""
    remaining = iter(after or ())
    return all(item in remaining for item in before or ())


def _saved(record: Entity, name: str, value: Any) -> Any:  # noqa: ANN401 - a typed field's value
    from iki_server.entities import notebook_library, protocols

    # An unset sharing column already means that only the owner has access.
    if name == notebook_library.SHARING and record.type in {
        protocols.PROTOCOL,
        notebook_library.TEMPLATE,
    }:
        return value or notebook_library.PRIVATE
    return value


def check(
    records: Sequence[Entity],
    kind: str,
    previous: Mapping[Any, Mapping[str, Any]],
    values: Mapping[str, Any],
) -> None:
    """Check a reason-free change against the locked records and the values it replaces.
    Changes to a shared entry commit on that entry, under its own lock."""
    from iki_server.entities import states
    from iki_server.entities.values import shape

    if kind not in KINDS:
        return
    required = rules(records, writing=True)
    for record in records:
        rule = required[record.pk]
        if rule.reopened and kind == RevisionKind.EDITED:
            raise states.CorrectionReason(
                {"reason": ["Give a reason for editing this record after its lock was lifted."]}
            )
        replaced = (
            _saved(record, name, old)
            for name, old in previous[record.pk].items()
            if (field := shape(record.type).current_fields.get(name)) is None
            or field.type != "list"
            or not preserves_items(old, values.get(name))
        )
        if why := rule.missing(replaced, archive=kind != RevisionKind.EDITED):
            raise states.CorrectionReason({"reason": [why]})


def launch(
    records: Sequence[Entity],
    fields: Mapping[UUID, set[str]],
    replacements: Mapping[UUID, set[str]],
) -> str:
    """What a run declaring these updates must explain before the work starts."""
    from iki_server.entities import services
    from iki_server.entities.values import shape

    required = rules(records)
    only: dict[str, set[str]] = {}
    regulated = []
    for record in records:
        if required[record.pk].regulated_data and replacements[record.pk]:
            regulated.append(record)
            only.setdefault(record.type, set()).update(replacements[record.pk])
    current = services.current_values_of(regulated, only=only)
    for record in records:
        rule = required[record.pk]
        if rule.reopened:
            return f"Give a reason for changing {record.hrid} after its lock was lifted."
        names = fields[record.pk]
        previous = current.get(record.pk, {})
        shared = rule.shared and not names.isdisjoint(shape(record.type).entry_fields())
        if why := rule.missing(
            (_saved(record, n, previous.get(n)) for n in replacements[record.pk]), shared=shared
        ):
            return why
    return ""

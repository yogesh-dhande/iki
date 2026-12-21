"""When a change needs an explanation, at the form, at launch and again at save (ADR 0392)."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from iki_server.entities.models import Entity, RevisionKind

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


def rules(records: Sequence[Entity]) -> dict[UUID, Reasons]:
    """Read the records' own pins and signatures, including on shared facts, in batches."""
    from iki_server.entities import notebook_library, protocols
    from iki_server.reviews import pins
    from iki_server.signatures import services as signatures

    # These definitions are written as drafts and approved as immutable editions.
    editions = {notebook_library.TEMPLATE, protocols.VERSION}
    pinned = pins.pins_of(records)
    pending = signatures.pending_targets(records)
    return {
        r.pk: Reasons(
            regulated=(pin := pinned[r.pk]) is not None and pin.regulated,
            records_data=r.type not in editions,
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
    required = rules(records)
    for record in records:
        rule = required[record.pk]
        if rule.reopened and kind == RevisionKind.EDITED:
            raise states.CorrectionReason(
                {"reason": ["Give a reason for editing this record after its lock was lifted."]}
            )
        replaced = (
            old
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
        if why := rule.missing((previous.get(n) for n in replacements[record.pk]), shared=shared):
            return why
    return ""

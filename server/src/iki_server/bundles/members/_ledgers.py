"""What the ledger members (``amounts`` and ``storage``, ADR 0378) share.

Each is an append-only ledger per entity that goes with its entity: whole for a new one;
for one here already, only the rows the target doesn't have yet, when the target's are where
the bundle's started; and nothing for one in conflict. Iki never merges two ledgers that
went their own ways: that's a problem the plan names.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable, Sequence
from decimal import Decimal

from iki_server.bundles import members
from iki_server.bundles.models import ImportEntity
from iki_server.entities.models import Entity

#: Ledgers planned and written at a time.
BATCH = 500


def stamp(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def exact(value: Decimal | None) -> str | None:
    """A decimal as its digits, never in exponent form: ``0E-12`` is ``0.000000000000``."""
    return format(value, "f") if value is not None else None


def ident(value: uuid.UUID | None) -> str | None:
    return str(value) if value is not None else None


def appended(here: Sequence[str], there: Sequence[str]) -> list[str] | None:
    """The rows (by ID) ``there`` adds to ``here``; None when ``here`` isn't where ``there``
    started, so the two ledgers went their own ways."""
    if list(there[: len(here)]) != list(here):
        return None
    return list(there[len(here) :])


class Names:
    """What the plan calls records: the bundle's own and what it lists as outside by their
    HRIDs where it's from, others by their HRIDs here."""

    def __init__(self, context: members.Planning) -> None:
        self._known = dict(
            ImportEntity.objects.filter(bundle_import=context.made).values_list("entity_id", "hrid")
        )
        self._bundle = context.bundle
        self._outside: dict[str, str] | None = None

    def of(self, entity_id: str) -> str:
        known = self._known.get(uuid.UUID(entity_id))
        if known:
            return known
        if self._outside is None:
            # Read only when a plan names a record that isn't the bundle's own: a pass over
            # the archive.
            self._outside = {
                o["id"]: o["hrid"] for o in self._bundle.lines("outside.ndjson") if o["hrid"]
            }
        if entity_id in self._outside:
            return self._outside[entity_id]
        here = Entity.objects.filter(pk=entity_id).values_list("hrid", flat=True).first()
        return here or entity_id


def missing(context: members.Planning, ids: Iterable[str]) -> set[str]:
    """Those of ``ids`` neither in the bundle nor here: a row naming one can't be written."""
    absent = {i for i in ids if context.fate(i) is None}
    if not absent:
        return set()
    here = {str(i) for i in Entity.objects.filter(pk__in=absent).values_list("pk", flat=True)}
    return absent - here

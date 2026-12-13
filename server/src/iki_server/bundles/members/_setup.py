"""What the members carrying a project's own setup share (ADR 0378): its saved searches,
dashboard, calculations' settings, triggers, and spreadsheet mappings and imports.

They're the project's, not a record's, so only a whole project's bundle carries them: records
picked from it go without them. Where it's imported, each row is one here already when the
project has it by its ID (brought by an earlier import), or by what names it there (a
person's search of that name, a trigger or a calculation of that name). One here is kept as
it is: the project here was set up by its own people, and the plan says where the bundle's
differs. The others are made, with their IDs where those are free, and new ones otherwise,
the same each time the import is planned.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING

from django.db import models

from iki_server.bundles import members
from iki_server.bundles.models import BundleImport, ImportPerson

if TYPE_CHECKING:
    from iki_server.accounts.models import User

#: What a row the bundle brings is called when the project has one of its name already, and
#: they differ: its name, then this, numbered from the second.
IMPORTED = " (imported)"


def stamp(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def ident(value: uuid.UUID | None) -> str | None:
    return str(value) if value is not None else None


def people(made: BundleImport) -> dict[str, User | None]:
    """Who each person the bundle names is here, by their ID in the bundle: None for one
    nobody here is, whom applying makes a placeholder for (ADR 0096)."""
    rows = ImportPerson.objects.filter(bundle_import=made).select_related("user")
    return {str(p.source_id): p.user for p in rows}


def active(person: User | None) -> bool:
    """Whether someone the bundle names can act here: they have an account, and it's on."""
    return person is not None and person.is_active


def taken(model: type[models.Model], ids: Iterable[str]) -> set[str]:
    """Those of ``ids`` that rows of ``model`` here have."""
    return {
        str(pk)
        for pk in model._default_manager.filter(pk__in=list(ids)).values_list("pk", flat=True)
    }


def new_id(context: members.Planning, model: type[models.Model], source: str) -> str:
    """An ID for a row whose own is another's here: the same every time it's planned."""
    attempt = 0
    while True:
        candidate = uuid.uuid5(context.made.pk, f"{context.member.name}:{source}:{attempt}")
        if not model._default_manager.filter(pk=candidate).exists():
            return str(candidate)
        attempt += 1


def free_name(name: str, used: Collection[str], limit: int) -> str:
    """``name``, or, if it's used, the first of ``name (imported)``, ``name (imported 2)``
    and so on that isn't, each within ``limit`` characters."""
    if name not in used:
        return name
    number = 1
    while True:
        suffix = IMPORTED if number == 1 else f"{IMPORTED[:-1]} {number})"
        candidate = name[: limit - len(suffix)].rstrip() + suffix
        if candidate not in used:
            return candidate
        number += 1

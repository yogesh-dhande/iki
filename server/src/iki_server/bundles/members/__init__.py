"""A bundle's optional members (ADR 0378): each a kind of history beside its entities, such as
their comments or the project's folders, in a module of its own here.

A member is one NDJSON file, ``<name>.ndjson``, whose lines have a ``$def`` in
``bundle/v1``. Each member has four sides, and the rest of the bundle code calls them
for every registered member, in the order they're listed in :data:`MODULES`:

- export (:mod:`..export`): its lines, written inside the export's snapshot. The
  people and agents they name join ``people.ndjson`` and ``agents.ndjson``, so an import
  matches them as it matches every author. ``bundle.json`` lists the file with its
  SHA-256 and size, and counts its lines under ``counts[<name>]``. A member whose lines
  name other records, as a movement names what it was used in, says which with
  ``follow``, so they're found as the bundle's references are: the project's go with it,
  and another's are listed as outside, to be here already where it's imported.
- read (:mod:`..reading`): its lines, each checked against its ``$def``.
- plan (:mod:`..imports`): the section ``plan["sections"][<name>]`` saying what it adds
  and what conflicts, with any problem that keeps the import from being applied. Its
  decisions, by row, are compared before applying like the files' and runs'. Rows joining the
  project's records to another's that wait for that project (ADR 0378) go in the section's
  ``waiting`` (``count`` and ``first``, each with a ``label``, ``project`` and ``records``),
  which the plan gathers into one list.
- apply (:mod:`..applying`): writing its rows in the import's transaction, after the
  entities and runs, before what is rebuilt from them. A member the entities' own rows need
  (``first``), as a reviewed record's row needs the procedure it's pinned to, is written
  before them, once the people and agents are.

A member is optional: a bundle without it has nothing of that kind, so a bundle made
before the member existed still reads, plans and applies. Adding one is a module here that
calls :func:`register`, a line in :data:`MODULES`, a ``$def`` and a ``counts`` key in
``bundle/v1``, and its line in spec/README.md's archive layout.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.audit.models import Agent
    from iki_server.bundles import reading
    from iki_server.bundles.models import BundleImport
    from iki_server.entities.models import Entity
    from iki_server.org.models import Project
    from iki_server.runs.models import ActionRun

#: The modules of the members, in the order they're written, planned and applied.
MODULES: tuple[str, ...] = (
    # The source's events first: what other members bring may name them.
    "iki_server.bundles.members.audit",
    "iki_server.bundles.members.comments",
    "iki_server.bundles.members.amounts",
    "iki_server.bundles.members.storage",
    # Requests join the project's records to another's: their receipts check in its tubes.
    "iki_server.bundles.members.requests",
    "iki_server.bundles.members.reconciliations",
    "iki_server.bundles.members.procedures",
    "iki_server.bundles.members.assignments",
    "iki_server.bundles.members.folders",
    "iki_server.bundles.members.edits",
    "iki_server.bundles.members.snapshots",
    "iki_server.bundles.members.captures",
    # After the ledgers: a draw for a step names its movement.
    "iki_server.bundles.members.step_work",
    # A whole project's own setup: what its lab configured, after the records it names.
    "iki_server.bundles.members.searches",
    "iki_server.bundles.members.dashboard",
    "iki_server.bundles.members.calculations",
    "iki_server.bundles.members.triggers",
    "iki_server.bundles.members.mappings",
    "iki_server.bundles.members.spreadsheets",
    "iki_server.bundles.members.collections",
)
#: The members every bundle has, and an inspection pack's: their names are taken, in the
#: archive and among the plan's decisions.
_RESERVED = frozenset(
    (
        "people",
        "agents",
        "files",
        "entries",
        "entities",
        "outside",
        "runs",
        "signatures",
        "inspection",
    )
)

_registered: list[Member] = []


@dataclass
class Exporting:
    """What a member's export side reads, and what it adds to: everything is read at the
    export's one moment (its snapshot)."""

    project: Project
    #: The selection is the whole project (ADR 0378), not records picked from it.
    whole_project: bool
    #: Who exports it.
    by: User
    #: What goes, by ID: the project's entities, the registry entries they are of, and the
    #: finished runs that made or changed them.
    entities: Mapping[uuid.UUID, Entity]
    entries: Mapping[uuid.UUID, Entity]
    runs: Mapping[uuid.UUID, ActionRun]
    #: The people and agents its lines name, by their IDs here: add each, and they go in
    #: ``people.ndjson`` and ``agents.ndjson``.
    people: set[uuid.UUID] = field(default_factory=set)
    agents: set[uuid.UUID] = field(default_factory=set)
    #: The records its lines identify: the exporter must be able to read each, now and at
    #: every download (ADR 0096).
    references: set[uuid.UUID] = field(default_factory=set)


@dataclass
class Planning:
    """What a member's plan side reads, and what it adds to. The entities' fates are
    decided first, so a member's rows can follow their entity's."""

    made: BundleImport
    bundle: reading.Bundle
    member: Member
    #: What keeps the import from being applied, said so the admin knows what to do.
    problems: list[str]
    #: This member's decisions, by row: each a dict with a ``label`` naming the row. They're
    #: compared with the reviewed plan's before applying, as the files' and runs' are.
    decisions: dict[str, dict[str, Any]]
    _fates: dict[str, str] | None = None

    def lines(self) -> Iterator[dict[str, Any]]:
        """The member's lines, each checked against its schema; none if the bundle hasn't it."""
        return self.bundle.lines(self.member.path)

    def fate(self, entity_id: str) -> str | None:
        """What the plan does with the bundle's entity (``EntityPlan``): new, update, skip or
        conflict; None for one the bundle hasn't."""
        if self._fates is None:
            self._fates = _fates(self.made)
        return self._fates.get(entity_id)


@dataclass
class Applying:
    """What a member's apply side reads: it writes inside the import's transaction."""

    made: BundleImport
    bundle: reading.Bundle
    member: Member
    #: The section and decisions of the plan being applied, as the plan side made them.
    section: Mapping[str, Any]
    decisions: Mapping[str, Mapping[str, Any]]
    #: Who and what its lines' people and agents are here, by their IDs in the bundle.
    user: Callable[[str | None], User | None]
    agent: Callable[[str | None], Agent | None]
    #: Each registry entry's ID here, by its ID in the bundle, where they differ: what its
    #: lines name by those IDs, they name by these.
    renamed: Mapping[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    _fates: dict[str, str] | None = None

    def lines(self) -> Iterator[dict[str, Any]]:
        return self.bundle.lines(self.member.path)

    def fate(self, entity_id: str) -> str | None:
        """What the import did with the bundle's entity (``EntityPlan``)."""
        if self._fates is None:
            self._fates = _fates(self.made)
        return self._fates.get(entity_id)


@dataclass(frozen=True)
class Member:
    """An optional member: its name (its file is ``<name>.ndjson``, its count and plan section
    are named so), its lines' ``$def`` in ``bundle/v1``, and its sides."""

    name: str
    line: str
    export: Callable[[Exporting], Iterable[dict[str, Any]]]
    plan: Callable[[Planning], dict[str, Any]]
    #: Writes its rows, and says how many of what it wrote, for the import's audit event.
    apply: Callable[[Applying], dict[str, int]]
    #: The other records, files and runs its lines about these entities (by ID) will name,
    #: asked as the export finds what goes, before its lines are written: the project's go
    #: too, as ``ref`` values' and a notebook document's do (its finished runs), and another
    #: project's are listed in ``outside.ndjson``.
    follow: Callable[[Collection[uuid.UUID]], Iterable[uuid.UUID]] | None = None
    #: For a whole project's bundle: the files, runs and records its lines name that no
    #: entity's need be, such as the file a rule collected, a trigger firing's run that changed
    #: nothing or the workbook a spreadsheet import read (by ID), asked before what goes is
    #: found. The project's own go, as a notebook's mentions' do: its files, its finished runs
    #: and its records, which are followed as references are (ADR 0378).
    names: Callable[[Project], Iterable[uuid.UUID]] | None = None
    #: Applied before the entities, whose rows need its: the review procedures they're
    #: pinned to (ADR 0378). Others are applied after the entities and runs.
    first: bool = False

    @property
    def path(self) -> str:
        return f"{self.name}.ndjson"


def register(member: Member) -> Member:
    """Adds a member: each member's module calls this once, as it's imported."""
    if member.name in _RESERVED or any(m.name == member.name for m in _registered):
        raise ValueError(f"A bundle member is named {member.name} already.")
    _registered.append(member)
    return member


def registered() -> list[Member]:
    """Every member, in :data:`MODULES` order."""
    for module in MODULES:
        import_module(module)
    return list(_registered)


def line_of(path: str) -> str | None:
    """The ``$def`` of a member's lines, by its file's name; None if no member has it."""
    return next((m.line for m in registered() if m.path == path), None)


def _fates(made: BundleImport) -> dict[str, str]:
    from iki_server.bundles.models import ImportEntity

    rows = ImportEntity.objects.filter(bundle_import=made).values_list("entity_id", "action")
    return {str(entity): action for entity, action in rows.iterator()}

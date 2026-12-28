"""A bundle's optional members (ADR 0378): each a kind of history beside its entities, such as
their comments or the project's folders, in a module of its own here.

A member is one NDJSON file, ``<name>.ndjson``, whose lines have a ``$def`` in
``bundle/v2``. Each member has four sides, and the rest of the bundle code calls them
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
  decisions, by row, are compared before applying like the files' and runs'.
- apply (:mod:`..applying`): writing its rows in the import's transaction, after the
  entities and runs, before what is rebuilt from them. A member the entities' own rows need
  (``first``), as a reviewed record's row needs the procedure it's pinned to, is written
  before them, once the people and agents are.

**Rows that wait for another project** (ADR 0378). A row that joins the project's records to
another project's, such as a request sent to a core or a tube kept in a core's freezer box,
can't be written while the other end isn't here. It doesn't stop the import: it *waits*.

- Its plan lists it in the section's ``waiting`` (:class:`Waiting`: ``count`` and ``first``,
  each with a ``label``, the ``project`` it waits for and the ``records`` it names), which
  the plan gathers into one list, and its decision says what it waits for (:class:`Ends`).
- Its apply side keeps it with :meth:`Applying.wait`: the line as the bundle carried it and
  its ends. :mod:`..waiting` keeps it, with who its people and agents were here.
- Its ``complete`` side writes it once its ends are here, whatever import brings them and in
  whatever order: after each import is applied, in its transaction, and (``write`` off)
  while one is planned, to say what it would complete and what would conflict.

**Rows that are another member's children** (ADR 0397). A row of which there may be any
number, such as a trigger's firings or the records placed in a folder, is a line of its own,
in a member of its own: each line names its parent's ID in the parent member and its
``ordinal`` among the parent's children, numbered from 1, and the parents come in their
member's order. The child member names its ``parent`` (:class:`Parent`) and comes right
after it. Its lines are checked for that as they're read, and its plan and apply sides read
the parent's decisions (:attr:`Planning.parents`), so it streams its lines, however many a
parent has.

A member is optional: a bundle without it has nothing of that kind, so a bundle made
before the member existed still reads, plans and applies. Adding one is a module here that
calls :func:`register`, a line in :data:`MODULES`, a ``$def`` and a ``counts`` key in
``bundle/v2``, and its line in spec/README.md's archive layout.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from importlib import import_module
from typing import TYPE_CHECKING, Any

from iki_server.core.postgresql import cursors

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.audit.models import Agent
    from iki_server.bundles.models import BundleImport
    from iki_server.entities.models import Entity
    from iki_server.org.models import Project
    from iki_server.runs.models import ActionRun
    from iki_spec.bundles import reading

#: The rows waiting for another project a plan lists by name; it counts the rest.
WAITING_SHOWN = 100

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
        "types",
        "people",
        "agents",
        "files",
        "entries",
        "entry-history",
        "entities",
        "entity-history",
        "outside",
        "runs",
        "signatures",
        "inspection",
        "contents",
    )
)

_ORDER = {module: i for i, module in enumerate(MODULES)}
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
    notebook_bodies: dict[str, set[int]] = field(default_factory=dict)
    #: Every member's decisions so far, by member: those planned before this one.
    planned: Mapping[str, Mapping[str, Mapping[str, Any]]] = field(default_factory=dict)
    _fates: dict[str, str] | None = None

    def lines(self) -> Iterator[dict[str, Any]]:
        """The member's lines, each checked against its schema, and a child member's against
        its parent's (:class:`Parent`); none if the bundle hasn't it."""
        return self.member.lines(self.bundle)

    @property
    def parents(self) -> Mapping[str, Mapping[str, Any]]:
        """A child member's parent member's decisions, by row."""
        return _parents(self.member, self.planned)

    def fate(self, entity_id: str) -> str | None:
        """What the plan does with the bundle's entity (``EntityPlan``): new, update, skip or
        conflict; None for one the bundle hasn't."""
        if self._fates is None:
            self._fates = fates(self.made)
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

    #: Which notebooks to publish after edits, captures and signatures have arrived.
    notebooks: set[uuid.UUID] = field(default_factory=set)
    checkpoints: dict[uuid.UUID, int] = field(default_factory=dict)

    #: The rows it leaves waiting (:meth:`wait`), which the import keeps once it's written.
    waits: list[Wait] = field(default_factory=list)
    #: Every member's decisions in the plan being applied, by member.
    planned: Mapping[str, Mapping[str, Mapping[str, Any]]] = field(default_factory=dict)

    def lines(self) -> Iterator[dict[str, Any]]:
        return self.member.lines(self.bundle)

    @property
    def parents(self) -> Mapping[str, Mapping[str, Any]]:
        """A child member's parent member's decisions, by row."""
        return _parents(self.member, self.planned)

    def fate(self, entity_id: str) -> str | None:
        """What the import did with the bundle's entity (``EntityPlan``)."""
        if self._fates is None:
            self._fates = fates(self.made)
        return self._fates.get(entity_id)

    def wait(self, key: str, line: Mapping[str, Any], decision: Mapping[str, Any]) -> None:
        """Keeps a row its plan left waiting (``decision``, with its ``waiting`` and ``ends``):
        ``line``, as the bundle carried it, is written by the member's ``complete`` side once
        its ends are here. ``key`` is the row's source ID among the member's, which a later
        bundle carrying the same row has too."""
        self.waits.append(Wait(self.member.name, key, dict(line), dict(decision)))


@dataclass(frozen=True)
class Wait:
    """A row an import leaves waiting: its member, its key, the line it'll write and the
    plan's decision for it."""

    member: str
    key: str
    line: dict[str, Any]
    decision: dict[str, Any]


@dataclass
class Waiting:
    """The rows a member's plan leaves waiting for another project, as the plan lists them:
    how many, and the first :data:`WAITING_SHOWN`, each with what it is, the project it waits
    for (as it is where the bundle is from) or else the records it waits for."""

    count: int = 0
    first: list[dict[str, Any]] = field(default_factory=list)

    def add(
        self, label: str, project: Mapping[str, str] | None, records: Iterable[str] = ()
    ) -> dict[str, Any]:
        """Lists a row; gives what it lists, for the row's decision."""
        shown = {
            "label": label,
            "project": (
                {"id": project["id"], "slug": project["slug"], "name": project["name"]}
                if project is not None
                else None
            ),
            "entities": sorted(records),
        }
        self.count += 1
        if len(self.first) < WAITING_SHOWN:
            self.first.append(shown)
        return shown

    def section(self) -> dict[str, Any]:
        return {"count": self.count, "first": self.first}


@dataclass(frozen=True)
class Ends:
    """What a waiting row waits for, each by its ID where the bundle is from: the projects
    (found here by the imports of them), and the records, runs and files (here by the same
    IDs, which an import keeps). It's written once they're all here."""

    projects: tuple[str, ...] = ()
    entities: tuple[str, ...] = ()
    runs: tuple[str, ...] = ()
    files: tuple[str, ...] = ()

    def json(self) -> dict[str, list[str]]:
        return {
            "projects": sorted(set(self.projects)),
            "entities": sorted(set(self.entities)),
            "runs": sorted(set(self.runs)),
            "files": sorted(set(self.files)),
        }


def waiting(shown: Mapping[str, Any], ends: Ends, **decided: Any) -> dict[str, Any]:  # noqa: ANN401
    """A waiting row's decision: what the plan lists of it and what it waits for."""
    return {**decided, "action": "wait", "waiting": dict(shown), "ends": ends.json()}


def project_of(project: Project) -> dict[str, str]:
    """A project as a bundle's lines name it, by its ID, slug and name here: where the bundle
    is from, the project a waiting row waits for."""
    return {"id": str(project.pk), "slug": project.slug, "name": project.name}


class Projects:
    """The projects here that projects where a bundle is from went to: its import's own, and
    each that an applied import of that project, from the same deployment, went into, or
    that ``also`` goes into, an import being applied or planned.

    The same deployment is told by its ID (ADR 0380): two personal installs, both named
    ``personal``, may each have a project with the same ID, if one was imported from the
    other, and neither's rows wait for the other's."""

    def __init__(self, made: BundleImport, *, also: BundleImport | None = None) -> None:
        self._deployment = made.source_deployment
        self._own = {_source_project(made): made.project}
        if also is not None and also.source_deployment == self._deployment:
            self._own.setdefault(_source_project(also), also.project)
        self._found: dict[str, Project | None] = {}

    def here(self, source: str) -> Project | None:
        if source in self._own:
            return self._own[source]
        if source not in self._found:
            from iki_server.bundles.models import BundleImport, ImportState

            earlier = (
                BundleImport.objects.filter(
                    state=ImportState.APPLIED,
                    source__project__id=source,
                    source_deployment=self._deployment,
                )
                .select_related("project")
                .order_by("-applied_at", "-pk")
                .first()
            )
            self._found[source] = earlier.project if earlier is not None else None
        return self._found[source]


def _source_project(made: BundleImport) -> str:
    return str(((made.source or {}).get("project") or {}).get("id", ""))


#: What a member's ``complete`` side says of each row it's offered (:class:`Completing`).
WRITTEN = "written"  # it wrote it
HERE = "here"  # it's here already, as the bundle has it: another bundle carried it too
STILL = "waiting"  # it still can't be written, though its ends are here; it waits on
CONFLICT = "conflict"  # what's here differs, and Iki doesn't merge: it waits, saying why


@dataclass
class Completing:
    """What a member's ``complete`` side reads: rows that an import (``made``) left waiting,
    whose ends are all here now, or will be once the import being planned (``by``) is
    applied. ``write`` off, it only says what it would do. It writes in ``by``'s transaction,
    each row as the import that brought it would have: its people and agents are who they
    were for that import (``user``, ``agent``), never whoever completes it."""

    made: BundleImport
    by: BundleImport
    member: Member
    write: bool
    user: Callable[[str | None], User | None]
    agent: Callable[[str | None], Agent | None]
    #: Whether the bundle being planned brings a record (by its ID): while it's planned, what
    #: it brings counts as here.
    coming: Callable[[str], bool] = lambda _: False


#: What ``complete`` says of a row: one of :data:`WRITTEN`, :data:`HERE`, :data:`STILL` or
#: :data:`CONFLICT`, and why, for the last two.
type Outcome = tuple[str, str]


@dataclass(frozen=True)
class Parent:
    """The member whose lines a child member's lines are children of (ADR 0397), by its name,
    and the property of each child's line that holds its parent's ``id``."""

    member: str
    key: str


def _parents(
    member: Member, planned: Mapping[str, Mapping[str, Mapping[str, Any]]]
) -> Mapping[str, Mapping[str, Any]]:
    if member.parent is None:
        raise TypeError(f"The bundle member {member.name} has no parent.")
    return planned.get(member.parent.member, {})


@dataclass(frozen=True)
class Member:
    """An optional member: its name (its file is ``<name>.ndjson``, its count and plan section
    are named so), its lines' ``$def`` in ``bundle/v2``, and its sides."""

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
    #: Writes the rows it left waiting (:meth:`Applying.wait`) whose ends are here now, or
    #: says what it would (``write`` off): what became of each, by its key.
    complete: Callable[[Completing, list[Wait]], dict[str, Outcome]] | None = None
    #: What ``follow`` names needn't be here where the bundle is imported: the member's rows
    #: wait for it (ADR 0378), so another project's is listed as outside, as a ledger's
    #: (``why``: ``ledger``), without stopping the import.
    waits_for_follow: bool = False
    #: For a whole project moving with others (ADR 0380): the other projects, by ID, that
    #: its rows join this one to, such as a request sent to another project's service. A
    #: move applies those first, or together with this one when they join it too.
    joins: Callable[[Project], Iterable[uuid.UUID]] | None = None
    #: For a member whose lines are another's children, a child a line (ADR 0397): that
    #: member, which comes right before it, and how its lines name their parent.
    parent: Parent | None = None

    @property
    def path(self) -> str:
        return f"{self.name}.ndjson"

    def lines(self, bundle: reading.Bundle) -> Iterator[dict[str, Any]]:
        """Its lines in ``bundle``, each checked against its schema, and a child's against
        its parent's lines; none if the bundle hasn't it."""
        if self.parent is None:
            return bundle.lines(self.path)
        return bundle.children(self.path, f"{self.parent.member}.ndjson", self.parent.key)


def register(member: Member) -> Member:
    """Adds a member: each member's module calls this once, as it's imported."""
    if member.name in _RESERVED or any(m.name == member.name for m in _registered):
        raise ValueError(f"A bundle member is named {member.name} already.")
    if member.parent is not None and (
        not _registered or _registered[-1].name != member.parent.member
    ):
        raise ValueError(f"The bundle member {member.name} must come right after its parent.")
    _registered.append(member)
    return member


def registered() -> list[Member]:
    """Every member, in :data:`MODULES` order."""
    for module in MODULES:
        import_module(module)
    # A caller can import an individual module before the first export. Use its
    # declared position, keeping registration order within it (parent then children).
    return sorted(_registered, key=lambda m: _ORDER.get(m.export.__module__, len(MODULES)))


def line_of(path: str) -> str | None:
    """The ``$def`` of a member's lines, by its file's name; None if no member has it."""
    return next((m.line for m in registered() if m.path == path), None)


def fates(made: BundleImport) -> dict[str, str]:
    """What the plan does with each of the import's entities (``EntityPlan``), by ID."""
    from iki_server.bundles.models import ImportEntity

    rows = ImportEntity.objects.filter(bundle_import=made).values_list("entity_id", "action")
    with cursors.rows(rows) as scan:
        return {str(entity): action for entity, action in scan}

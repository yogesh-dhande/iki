"""Searching entities (ADR 0037): typed conditions on a type's fields, sorted by one.

A search names a type, and its conditions name that type's fields: its own,
its parents', and those extensions add. Entities of every subtype match too,
since each type's table holds its subtypes' rows. Without a type (or with
``iki/core.Entity``), only the columns every entity has can be named: ``hrid``,
``type``, ``owner_project``, ``sent_to`` (the project a request was sent to, ADR
0132), ``created_by``, ``created_at``, ``updated_at``,
``archived_at``, and ``made``: how it was made (ADR 0106), matched with ``has``
against one making at a time, ``{"software": "AlphaFold", "by": "iki"}``.
A state field (ADR 0125) is searched as an enum of its states, by name.
``upstream`` and ``downstream`` (ADR 0123) find what an entity was derived from, or what
was derived from it, through references and runs: ``{"field": "downstream", "op": "of",
"value": "TUB-000001"}``, or with ``{"entity": …, "depth": …, "edges": […]}``; ``is_set``
finds entities with anything that way, or nothing.
``held`` and ``breaks`` (ADR 0127, ADR 0135) find what plugins' rules caught: records held
for review by a rule, and records that break a rule they were saved before, by the rule's
name (``eq``, ``ne``, ``in``), or by any rule (``is_set``).

A sequence (a string with a sequence format) also takes ``motif`` (ADR 0175): bases or
residues in IUPAC codes, ``GAATTY``, found on a duplex's other strand as its reverse
complement, and across a circle's origin, as its ``strands`` and ``topology`` fields say.

A text field's ``matches`` finds words, as a search engine takes them, in its first
100,000 characters (``conditions.WORDS_SEARCHED``, ADR 0233): what its full-text index
holds. A text field that isn't ``searchable`` (machine text, such as a Molfile) has no
such index, and takes ``contains`` only.

A date or a time can be compared with ``{{ now }}``: when the search runs. Date fields use
the project’s calendar date or, for an unscoped search, the deployment’s calendar date.
Fields naming people (ADR 0122) take a person's ID, their email address, or
``{{ me }}``, whoever searches (so a saved search shared with a project means each
of its people); ``created_by`` does too. ``assigned`` finds records someone is
assigned now, in any of their type's assignment fields that counts in their state,
and ``needs_reassigning`` those whose assignees can't be named there any more.

Conditions are JSON, so the same search can be sent, saved and shared::

    {
        "all": [
            {"field": "organism", "op": "eq", "value": "TAX-000001"},
            {"field": "molecular_weight", "op": "gte", "value": {"value": 50, "unit": "ku"}},
            {"not": {"field": "name", "op": "contains", "value": "fragment"}},
        ]
    }

Each kind of field takes the operators that make sense for it, and values
as it stores them: a quantity in any unit of its kind, a reference by ID or
HRID. Mistakes are reported with a JSON pointer to the condition.

A search can be limited to the members of a collection (``iki/core.Collection``):
those it lists, or those its own search finds, run as the same caller.

Results come in pages, sorted by one field, then by ID. Pages are keyset
pages, so they stay fast and stable however deep they go. Searches run with
a time limit, so one search can't hold the database for long.

A sort can go on to others (``then``) for what it ties, as a core's queue is sorted by
its own ranking, then priority, then when each is needed (ADR 0232). Requests also sort
by the projects on their two sides, by name (``asked_by``, ``sent_to``), which each side
sees of the other (ADR 0132). Blanks are last in each, either way.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, cast

from django.contrib.postgres.expressions import ArraySubquery
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.search import SearchQuery, SearchVectorExact
from django.core import signing
from django.core.exceptions import EmptyResultSet
from django.db import OperationalError, connection, transaction
from django.db.models import (
    BooleanField,
    Case,
    Exists,
    F,
    Func,
    IntegerField,
    Model,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    TextField,
    UUIDField,
    Value,
    When,
)
from django.db.models.expressions import RawSQL
from django.db.models.functions import Concat, Left, Length, Lower, Right
from django.db.models.lookups import Exact, GreaterThanOrEqual, IRegex

from iki_server.accounts.models import User
from iki_server.core.ids import uuid_array
from iki_server.core.snapshots import snapshot
from iki_server.entities import access, registry, words
from iki_server.entities.models import Entity, NotebookSearchDocument, ProjectLink
from iki_server.entities.page_order import RecordOrder
from iki_server.entities.values import FOREIGN_KEYS, Shape, row_tables, shape, subtypes
from iki_server.org.calendar import Evaluation
from iki_server.org.models import Project
from iki_spec import conditions, identity, motifs, naming, titles, units
from iki_spec.model import Field, stored_in_list_table
from iki_spec.selectors import now_of

#: Bounds on one search, so none is too costly to plan or run.
MAX_CONDITIONS = 50
MAX_DEPTH = 6
MAX_VALUES = 100
MAX_TEXT = 200
#: How long a search may run, in milliseconds.
TIME_LIMIT_MS = 15_000

# Each kind of field's operators, and what can be sorted by: the validator checks the
# searches components declare with the same table (ADR 0117).
EQUALITY, ORDER = conditions.EQUALITY, conditions.ORDER
OPERATORS = conditions.OPERATORS
ALL_OPERATORS = conditions.ALL_OPERATORS
SORTABLE = conditions.SORTABLE


class SearchError(Exception):
    """What's wrong with a search: ``(pointer, detail)`` pairs, pointers into its JSON."""

    def __init__(self, errors: list[tuple[str, str]]) -> None:
        super().__init__("; ".join(f"{p}: {d}" for p, d in errors))
        self.errors = errors


class TooSlow(Exception):  # noqa: N818 - reads as "the search is too slow"
    """The search ran out of time, or would: ``detail`` says why, when it's known."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(detail)
        self.detail = detail


#: Sorting by a field without an index sorts every match: past this many, too slow for a
#: page (about half a second a million, ADR 0103).
UNINDEXED_SORT_MAX = 1_000_000
#: The columns every entity has that an index orders. The rest of them don't.
_INDEXED_BUILT_IN = frozenset({"hrid", "created_at", "updated_at"})


@dataclass(frozen=True)
class Column:
    """What a condition or sort names: how to reach it, and what kind of value it holds."""

    name: str
    kind: str
    path: str
    field: Field | None = None
    #: For lists of references or files: the table of their items.
    items: type[Model] | None = None
    #: For a registry entry's field (ADR 0115): the table of the type's entries, which
    #: ``path`` starts from. A record matches by its entry.
    entry: type[Model] | None = None


_BUILT_IN = {
    "hrid": Column("hrid", "string", "hrid"),
    "type": Column("type", "type", "type"),
    "owner_project": Column("owner_project", "project", "owner_project_id"),
    # The service a request was sent to (ADR 0132): its queue is ``sent_to`` eq its project.
    "sent_to": Column("sent_to", "project", "iki_request__service_id"),
    "created_by": Column("created_by", "user", "created_by_id"),
    "created_at": Column("created_at", "datetime", "created_at"),
    "updated_at": Column("updated_at", "datetime", "updated_at"),
    "archived_at": Column("archived_at", "datetime", "archived_at"),
    "made": Column("made", "making", "pk"),
    # Worked out by :mod:`iki_server.entities.assignments` (ADR 0122).
    "assigned": Column("assigned", "person", "pk"),
    "needs_reassigning": Column("needs_reassigning", "bool", "pk"),
    # Across the graph (ADR 0123), worked out by :mod:`iki_server.graph.queries`.
    "upstream": Column("upstream", "graph", "pk"),
    "downstream": Column("downstream", "graph", "pk"),
    # What plugins' rules caught (ADR 0127): open holds, and breaches found after a save.
    "held": Column("held", "rule", "pk"),
    "breaks": Column("breaks", "rule", "pk"),
}

#: The most conditions across the graph one search may have: each is a walk of its own.
MAX_GRAPH_CONDITIONS = 3

#: Columns whose conditions :mod:`iki_server.entities.assignments` compiles.
_ASSIGNMENT_COLUMNS = frozenset({"assigned", "needs_reassigning"})

#: Columns whose conditions name plugins' rules (ADR 0127).
_RULE_COLUMNS = frozenset({"held", "breaks"})

#: The longest name a rule has (``RuleHold.rule``).
MAX_RULE_NAME = 160

#: What a condition's value can say for the person searching (ADR 0117, ADR 0122).
ME = "{{ me }}"


@dataclass(frozen=True)
class Search:
    """A search, as the API takes it (and saved searches keep it)."""

    type: str | None = None
    exact_type: bool = False
    project: uuid.UUID | None = None
    archived: bool | None = None
    q: str | None = None
    where: Mapping[str, Any] | None = None
    sort: str | None = None
    descending: bool = False
    #: Only members of this collection: its ID or HRID.
    collection: str | None = None
    #: Only what this run wrote, or found already written: its ID or HRID. A spreadsheet
    #: import's records (ADR 0178), say.
    run: str | None = None
    #: Of any one of these types, or their subtypes: what a reference to several types may
    #: name (ADR 0136). Conditions then name only the columns every entity has.
    types: tuple[str, ...] = ()
    #: Further sorts, each a field and whether it's descending, for what ``sort`` ties.
    then: tuple[tuple[str, bool], ...] = ()


#: What a dynamic collection keeps as its ``search``: a search without paging,
#: or a collection of its own (collections don't nest).
STORED_KEYS = (
    "project",
    "type",
    "exact_type",
    "archived",
    "q",
    "where",
    "sort",
    "descending",
    "then",
)
#: The most sorts a search has, its first among them.
MAX_SORTS = 4


def then_of(value: Any) -> tuple[tuple[str, bool], ...]:  # noqa: ANN401 - JSON
    """A search's further sorts, as JSON keeps them: ``[{"field": …, "descending": …}]``.
    Raises :class:`SearchError`."""
    if value is None:
        return ()
    if not isinstance(value, list | tuple):
        raise SearchError([("#/then", "must be a list of sorts.")])
    out = []
    for index, item in enumerate(value):
        if isinstance(item, list | tuple) and len(item) == 2:
            field, descending = item
        elif isinstance(item, Mapping) and set(item) <= {"field", "descending"}:
            field, descending = item.get("field"), item.get("descending", False)
        else:
            raise SearchError([(f"#/then/{index}", "must be a field and its direction.")])
        if not isinstance(field, str) or not isinstance(descending, bool):
            raise SearchError([(f"#/then/{index}", "must be a field and its direction.")])
        out.append((field, descending))
    return tuple(out)


def then_json(then: Iterable[tuple[str, bool]]) -> list[dict[str, Any]]:
    """Further sorts, as JSON keeps them."""
    return [{"field": f, "descending": d} for f, d in then]


def stored(data: Mapping[str, Any]) -> Search:
    """The search a dynamic collection keeps, as JSON. Raises :class:`SearchError`."""
    unknown = sorted(set(data) - set(STORED_KEYS))
    if unknown:
        raise SearchError([(f"#/{k}", "isn't part of a search.") for k in unknown])
    values = dict(data)
    if values.get("project") is not None:
        try:
            values["project"] = uuid.UUID(str(values["project"]))
        except ValueError:
            raise SearchError([("#/project", "must be a project's ID.")]) from None
    values["then"] = then_of(values.get("then"))
    return Search(**values)


def _by_run(user: Any, reference: str) -> Q:  # noqa: ANN401 - User
    """Entities the run wrote, or found written (ADR 0044), as ``user`` may see the run.
    Raises :class:`SearchError`."""
    from iki_server.runs.models import RunEffect
    from iki_server.runs.services import visible_runs

    try:
        lookup = Q(pk=uuid.UUID(reference))
    except ValueError:
        lookup = Q(hrid=reference.upper())
    run = visible_runs(user).filter(lookup).first()
    if run is None:
        raise SearchError([("#/run", "No such run, or you can’t see it.")])
    return Q(pk__in=RunEffect.objects.filter(run=run).values("entity_id"))


def _collection(user: User, reference: str) -> Q | tuple[str, Search]:
    """Entities in the collection, as ``user`` may see them. Raises :class:`SearchError`."""
    model = cast("type[Entity]", registry.model("iki/core.Collection"))
    try:
        lookup = Q(pk=uuid.UUID(reference))
    except ValueError:
        lookup = Q(hrid=reference)
    collection = access.visible_of(user, model).filter(lookup).first()
    if collection is None:
        raise SearchError([("#/collection", "No such collection, or you can’t see it.")])
    data = collection.search  # type: ignore[attr-defined]
    if data is None:
        items = shape("iki/core.Collection").part_of("members").list_model("members")
        members = items._default_manager.filter(entity_id=collection.pk).values("item_id")
        # A member of a type with an identity is its registry entry: its records match.
        return Q(pk__in=members) | Q(entry_id__in=members)
    with _collection_errors(collection.hrid):
        return collection.hrid, stored(data)


@contextmanager
def _collection_errors(hrid: str) -> Iterator[None]:
    try:
        yield
    except SearchError as error:
        details = " ".join(d for _, d in error.errors)
        raise SearchError(
            [("#/collection", f"{hrid}'s search no longer works: {details}")]
        ) from error


def _in_collection(user: User, member: Q | tuple[str, Search], *, validating: bool) -> Q:
    if isinstance(member, Q):
        return member
    hrid, wanted = member
    with _collection_errors(hrid):
        if validating:
            validate(user, wanted)
            return Q()
        inner = queryset(user, wanted)
    return Q(pk__in=inner.values("pk"))


class _Compiler:
    def __init__(
        self,
        user: Any,  # noqa: ANN401 - User
        form: Shape | None,
        templated: Callable[[Any], bool] | None = None,
        within: Iterable[str] | None = None,
        project_id: uuid.UUID | None = None,
    ) -> None:
        self.user = user
        self.project_id = project_id
        self.clock = Evaluation()
        self.form = form
        #: The types searched (with their subtypes), or None for every type.
        self.within = within
        self.templated = templated
        self.errors: list[tuple[str, str]] = []
        self.count = 0
        self.graphs = 0
        self._named: Column | None = None

    def fail(self, pointer: str, detail: str) -> Q:
        self.errors.append((pointer, detail))
        return Q()

    def column(self, name: Any, pointer: str) -> Column | None:  # noqa: ANN401 - JSON
        if not isinstance(name, str):
            self.fail(pointer, "must name a field.")
            return None
        found = column(self.form, name)
        if found is None:
            where = f"{self.form.entity_type.qualified_name}" if self.form else "every entity"
            self.fail(
                pointer,
                f"{where} has no field `{name}`."
                + ("" if self.form else " Name a type to search its fields."),
            )
        return found

    def condition(self, node: Any, pointer: str, depth: int = 1) -> Q:  # noqa: ANN401 - JSON
        if not isinstance(node, Mapping):
            return self.fail(pointer, "must be a condition: an object.")
        if depth > MAX_DEPTH:
            return self.fail(pointer, f"nests too deeply: at most {MAX_DEPTH} levels.")
        groups = [k for k in ("all", "any", "not") if k in node]
        if groups:
            if len(node) != 1:
                return self.fail(pointer, f"has `{groups[0]}`, so it can't have anything else.")
            key = groups[0]
            if key == "not":
                return ~self.condition(node["not"], f"{pointer}/not", depth + 1)
            children = node[key]
            if not isinstance(children, list) or not children:
                return self.fail(f"{pointer}/{key}", "must be a list of conditions.")
            combined = Q()
            for index, child in enumerate(children):
                q = self.condition(child, f"{pointer}/{key}/{index}", depth + 1)
                combined = combined & q if key == "all" else combined | q
            return combined
        return self.leaf(node, pointer)

    def leaf(self, node: Mapping[str, Any], pointer: str) -> Q:
        condition = self._condition(node, pointer)
        col = self._named
        if col is None or col.entry is None or not condition:
            return condition
        # A registry entry's field (ADR 0115): the records whose entry matches.
        return Q(entry_id__in=col.entry._default_manager.filter(condition).values("pk"))

    def _condition(self, node: Mapping[str, Any], pointer: str) -> Q:
        self._named = None
        self.count += 1
        if self.count == MAX_CONDITIONS + 1:
            return self.fail(pointer, f"is one condition too many: at most {MAX_CONDITIONS}.")
        if self.count > MAX_CONDITIONS:
            return Q()
        extra = sorted(set(node) - {"field", "op", "value"})
        if extra:
            return self.fail(
                pointer, f"has `{extra[0]}`: conditions have `field`, `op` and `value`."
            )
        if "field" not in node:
            return self.fail(pointer, "needs a `field`, or `all`, `any` or `not`.")
        col = self.column(node["field"], f"{pointer}/field")
        if col is None:
            return Q()
        self._named = col
        op = node.get("op")
        allowed = (
            "is_set",
            *conditions.operators(
                col.kind,
                col.field.format if col.field else None,
                searchable=col.field.searchable if col.field else True,
            ),
        )
        if op not in allowed:
            return self.fail(
                f"{pointer}/op",
                f"`{col.name}` takes {_either(allowed)}"
                + (f", not `{op}`." if isinstance(op, str) else "."),
            )
        if "value" not in node:
            return self.fail(f"{pointer}/value", "is missing.")
        value = node["value"]
        at = f"{pointer}/value"
        if self.templated is not None and self.templated(value):
            # Worked out where it's used (an app's expression, checked on its own), so only
            # the field and operator are checked here.
            return Q()
        if col.kind == "graph":
            return self.graph(col, op, value, at)
        if col.name in _ASSIGNMENT_COLUMNS and col.field is None:
            return self.assignment(col, op, value, at)
        if col.name in _RULE_COLUMNS and col.field is None:
            return self.caught(col, op, value, at)
        if op == "is_set":
            if not isinstance(value, bool):
                return self.fail(at, "must be true or false.")
            return _is_set(col) if value else ~_is_set(col)
        if op == "in":
            if not isinstance(value, list) or not 1 <= len(value) <= MAX_VALUES:
                return self.fail(at, f"must be a list of 1 to {MAX_VALUES} values.")
            converted = [self.value(col, v, f"{at}/{i}") for i, v in enumerate(value)]
            if any(v is _BAD for v in converted):
                return Q()
            if col.kind in ("float", "quantity"):
                return _any(_equal(col, v) for v in converted)
            return Q(**{f"{col.path}__in": converted})
        if op == "has" and col.kind == "making":
            return self.making(value, at)
        if op == "has" and col.field is not None and col.field.is_rows:
            return self.row(col, value, at)
        if op == "has":
            assert col.field is not None and col.field.items is not None  # noqa: S101 - lists
            item = Column(col.name, col.field.items.type, col.path, col.field.items)
            converted = self.value(item, value, at)
            if converted is _BAD:
                return Q()
            if col.items is not None:
                return Q(
                    Exists(col.items._default_manager.filter(entity=OuterRef("pk"), item=converted))
                )
            return Q(**{f"{col.path}__contains": [converted]})
        if op == "motif":
            return self.motif(col, value, at)
        if op in ("contains", "starts_with", "matches"):
            if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
                return self.fail(at, f"must be some text, up to {MAX_TEXT} characters.")
            if op == "matches":
                # `-fragment` matches text without the word, not entities without text. The
                # words are its first characters', as its index has them (ADR 0233).
                return Q(**{f"{col.path}__isnull": False}) & Q(
                    SearchVectorExact(
                        words.vector(col.path),
                        SearchQuery(value, config=words.CONFIG, search_type="websearch"),
                    )
                )
            lookup = "containing" if op == "contains" else "starting_with"
            return Q(**{f"{col.path}__{lookup}": value})
        converted = self.value(col, value, at)
        if converted is _BAD:
            return Q()
        if op in ("eq", "ne"):
            equal = (
                _equal(col, converted)
                if col.kind in ("float", "quantity")
                else Q(**{col.path: converted})
            )
            return equal if op == "eq" else ~equal
        return Q(**{f"{col.path}__{op}": converted})

    def motif(self, col: Column, value: Any, at: str) -> Q:  # noqa: ANN401 - JSON
        """A sequence's ``motif`` (ADR 0175): its alphabet's IUPAC codes, matching a residue
        each certainly is; on a duplex's other strand too, and across a circle's origin."""
        assert col.field is not None and col.field.format is not None  # noqa: S101 - sequences
        format = col.field.format
        if not isinstance(value, str):
            return self.fail(at, "must be bases or residues in IUPAC codes, such as `GAATTC`.")
        try:
            wanted = motifs.read(format, value)
        except motifs.MotifError as error:
            return self.fail(at, str(error))
        if len(wanted) > MAX_TEXT:
            return self.fail(at, f"must be at most {MAX_TEXT} codes long.")
        return having_motif(
            col.path,
            format,
            wanted,
            topology=self.beside(col, col.field.topology),
            strands=self.beside(col, col.field.strands),
        )

    def beside(self, col: Column, name: str | None) -> str | None:
        """The path to a field a sequence's identity reads it by (ADR 0138), from where the
        sequence is: its topology or its strands."""
        found = column(self.form, name) if name is not None else None
        if found is None or found.entry is not col.entry:
            return None
        return found.path

    def graph(self, col: Column, op: str, value: Any, at: str) -> Q:  # noqa: ANN401 - JSON
        """``upstream`` and ``downstream`` (ADR 0123): what an entity was derived from, or
        what was derived from it, as far as the searcher can read."""
        from iki_server.graph import queries

        self.graphs += 1
        if self.graphs > MAX_GRAPH_CONDITIONS:
            return self.fail(
                at.removesuffix("/value"),
                f"is one condition across the graph too many: at most {MAX_GRAPH_CONDITIONS}.",
            )
        if op == "is_set":
            if not isinstance(value, bool):
                return self.fail(at, "must be true or false.")
            return queries.condition(self.user, col.name, None, is_set=value)
        given = value if isinstance(value, Mapping) else {"entity": value}
        extra = sorted(set(given) - {"entity", "depth", "edges"})
        if extra:
            return self.fail(f"{at}/{extra[0]}", "isn't one: give `entity`, `depth` and `edges`.")
        depth = given.get("depth", queries.DEFAULT_DEPTH)
        if isinstance(depth, bool) or not isinstance(depth, int):
            return self.fail(f"{at}/depth", "must be a whole number.")
        if not 1 <= depth <= queries.MAX_DEPTH:
            return self.fail(f"{at}/depth", f"must be from 1 to {queries.MAX_DEPTH}.")
        edges = given.get("edges")
        if edges is not None and (
            not isinstance(edges, list)
            or not edges
            or any(not isinstance(e, str) or e not in queries.KINDS for e in edges)
        ):
            return self.fail(f"{at}/edges", f"must be a list of {_either(queries.KINDS)}.")
        root = self.root(given.get("entity"), f"{at}/entity" if given is value else at)
        if root is None:
            return Q()
        wanted = queries.Query(root, col.name, depth, queries.kinds_of(edges))
        return queries.condition(self.user, col.name, wanted)

    def root(self, value: Any, at: str) -> uuid.UUID | None:  # noqa: ANN401 - JSON
        """Where a walk starts: a record by its ID, or what an HRID names. An identity's
        HRID is its registry entry, whose records the walk reaches first (ADR 0115)."""
        if not isinstance(value, str) or not value.strip():
            self.fail(at, "must be an entity's ID or HRID.")
            return None
        records = access.visible(self.user)
        entries = access.visible_entries(self.user)
        try:
            key = uuid.UUID(value)
        except ValueError:
            hrid = value.strip().upper()
            found = entries.filter(hrid=hrid).values_list("pk", flat=True).first()
            if found is None:
                found = (
                    records.filter(hrid=hrid, entry__isnull=True)
                    .values_list("pk", flat=True)
                    .first()
                )
        else:
            found = records.filter(pk=key).values_list("pk", flat=True).first()
            if found is None:
                found = entries.filter(pk=key).values_list("pk", flat=True).first()
        if found is None:
            self.fail(at, "refers to no entity you can read.")
        return found

    def assignment(self, col: Column, op: str, value: Any, at: str) -> Q:  # noqa: ANN401 - JSON
        """``assigned`` and ``needs_reassigning`` (ADR 0122)."""
        from iki_server.entities import assignments

        if op == "is_set" or col.name == "needs_reassigning":
            if not isinstance(value, bool):
                return self.fail(at, "must be true or false.")
            return assignments.condition(self.within, col.name, op, value=value)
        values = value if op == "in" else [value]
        if op == "in" and (not isinstance(value, list) or not 1 <= len(value) <= MAX_VALUES):
            return self.fail(at, f"must be a list of 1 to {MAX_VALUES} values.")
        persons = [
            self.value(col, v, f"{at}/{i}" if op == "in" else at) for i, v in enumerate(values)
        ]
        if any(p is _BAD for p in persons):
            return Q()
        return assignments.condition(self.within, col.name, op, persons)

    def caught(self, col: Column, op: str, value: Any, at: str) -> Q:  # noqa: ANN401 - JSON
        """``held`` and ``breaks`` (ADR 0127): records a rule holds for review now, and
        records that break a rule they were saved before, by the rule, or by any."""
        from iki_server.entities.models import RuleBreach, RuleHold

        rows: QuerySet[Any] = (
            RuleHold.objects.filter(reviewed_at__isnull=True)
            if col.name == "held"
            else RuleBreach.objects.all()
        )
        if op == "is_set":
            if not isinstance(value, bool):
                return self.fail(at, "must be true or false.")
            caught = Q(pk__in=rows.values("entity_id"))
            return caught if value else ~caught
        if op == "in" and (not isinstance(value, list) or not 1 <= len(value) <= MAX_VALUES):
            return self.fail(at, f"must be a list of 1 to {MAX_VALUES} rules.")
        given = value if op == "in" else [value]
        names = [self.rule(col, v, f"{at}/{i}" if op == "in" else at) for i, v in enumerate(given)]
        if any(n is None for n in names):
            return Q()
        caught = Q(pk__in=rows.filter(rule__in=names).values("entity_id"))
        return ~caught if op == "ne" else caught

    def rule(self, col: Column, value: Any, at: str) -> str | None:  # noqa: ANN401 - JSON
        """A rule's name, as ``held`` or ``breaks`` takes it: with a type, one of its rules
        that could catch a record that way, or one that has (a rule its plugin dropped
        or changed since still holds what it held)."""
        from iki_server.entities import checking
        from iki_server.entities.models import RuleBreach, RuleHold

        if not isinstance(value, str) or not value.strip() or len(value) > MAX_RULE_NAME:
            self.fail(at, "must name a rule, such as `purity_in_specification`.")
            return None
        if self.within is None or self.form is None:
            return value
        searched = self.form.entity_type.qualified_name
        holding = col.name == "held"
        # In the order the type declares them, its subtypes' after.
        known = list(
            dict.fromkeys(
                r.key
                for name in sorted(self.within, key=lambda n: (n != searched, n))
                if name in registry.types()
                for r in checking.checks_of(name)
                if bool(r.hold) == holding
            )
        )
        if value in known:
            return value
        rows = RuleHold.objects if holding else RuleBreach.objects
        if rows.filter(entity__type__in=self.within, rule=value).exists():
            return value
        what = self.form.entity_type.label_plural or self.form.entity_type.label
        if not known:
            self.fail(
                at,
                f"{what} have no rules that "
                + ("ask for review." if holding else "they can break once saved."),
            )
        else:
            kind = "that asks for review" if holding else "they can break once saved"
            self.fail(at, f"isn't a rule {kind}: {what} have {_either(tuple(known))}.")
        return None

    def row(self, col: Column, value: Any, at: str) -> Q:  # noqa: ANN401 - JSON
        """Entities a row of whose list of rows (ADR 0137) has every value ``value`` gives:
        one row, so "a heavy chain of PRT-000001" can't match PRT-000001 as a light chain
        beside another heavy chain."""
        assert col.field is not None and col.field.items is not None  # noqa: S101 - rows
        assert col.items is not None  # noqa: S101 - rows have a table
        cells = col.field.items.fields
        if not isinstance(value, Mapping) or not value:
            return self.fail(at, f"must be an object with any of {_either(tuple(cells))}.")
        extra = sorted(set(value) - set(cells))
        if extra:
            return self.fail(f"{at}/{extra[0]}", f"isn't one: give {_either(tuple(cells))}.")
        rows = col.items._default_manager.filter(entity=OuterRef("pk"))
        # The cells a subtype adds are in its own table, a row of it at each row's position
        # (ADR 0325): each is matched in the same row.
        added: dict[str, Any] = {}
        if self.form is not None and set(value) & set(col.field.items.added):
            for held in row_tables(self.form.part_of(col.name), col.field)[1:]:
                added.update(dict.fromkeys(held.columns, held.model))
        for key, given in value.items():
            cell = cells[key]
            path = f"{key}_id" if cell.type in FOREIGN_KEYS else key
            item = Column(key, cell.type, path, cell)
            if cell.type not in _CONVERT or cell.type in ("text", "file"):
                return self.fail(f"{at}/{key}", f"`{key}` can't be searched for in a row.")
            converted = self.value(item, given, f"{at}/{key}")
            if converted is _BAD:
                return Q()
            if cell.type in ("float", "quantity"):
                margin = abs(converted) * RELATIVE_TOLERANCE
                matched = {f"{path}__gte": converted - margin, f"{path}__lte": converted + margin}
            else:
                matched = {path: converted}
            if key in added:
                same = added[key]._default_manager.filter(
                    entity=OuterRef("entity"), position=OuterRef("position"), **matched
                )
                rows = rows.filter(Exists(same))
            else:
                rows = rows.filter(**matched)
        return Q(Exists(rows))

    def making(self, value: Any, at: str) -> Q:  # noqa: ANN401 - JSON
        """Entities one of whose makings (ADR 0106) has every key ``value`` gives: one row,
        so "AlphaFold, recorded by Iki" can't match a source's AlphaFold and Iki's
        ImmuneBuilder. Software is matched whatever its case; the rest exactly."""
        from iki_server.runs.models import EntityMaking, MadeBy, Making

        if not isinstance(value, Mapping) or not value:
            return self.fail(at, f"must be an object with any of {_either(_MAKING_KEYS)}.")
        extra = sorted(set(value) - set(_MAKING_KEYS))
        if extra:
            return self.fail(f"{at}/{extra[0]}", f"isn't one: give {_either(_MAKING_KEYS)}.")
        allowed = {"kind": Making.values, "by": MadeBy.values}
        rows = EntityMaking.objects.filter(entity=OuterRef("pk"))
        for key, given in value.items():
            if not isinstance(given, str) or not given.strip() or len(given) > 100:
                return self.fail(f"{at}/{key}", "must be some text, up to 100 characters.")
            if key in allowed and given not in allowed[key]:
                return self.fail(f"{at}/{key}", f"must be {_either(tuple(allowed[key]))}.")
            if key == "software":
                rows = rows.alias(named=Lower("software")).filter(named=given.strip().lower())
            else:
                rows = rows.filter(**{key: given})
        return Q(Exists(rows))

    def value(self, col: Column, value: Any, pointer: str) -> Any:  # noqa: ANN401 - JSON
        try:
            return _CONVERT[col.kind](self, col, value)
        except ValueError as error:
            self.fail(pointer, str(error))
            return _BAD


_BAD = object()


#: How near a number must be to be equal: values converted between units (86 °F is
#: 30.000000000000004 °C) differ from what was typed in their last digits.
RELATIVE_TOLERANCE = 1e-9


def _equal(col: Column, value: float) -> Q:
    margin = abs(value) * RELATIVE_TOLERANCE
    return Q(**{f"{col.path}__gte": value - margin, f"{col.path}__lte": value + margin})


def _any(conditions: Iterable[Q]) -> Q:
    out = Q()
    for q in conditions:
        out |= q
    return out


#: What a condition on ``made`` may give: each must match the same making.
_MAKING_KEYS = ("software", "version", "kind", "by")


def having_motif(
    path: str, format: str, wanted: str, *, topology: str | None, strands: str | None
) -> Q:
    """Where a sequence at ``path`` has the motif (ADR 0175): as it's written; as its other
    strand reads it, where ``strands`` says it's a duplex; and across its origin, in the
    last bases and the first, where ``topology`` says it's a circle.

    A motif without ambiguity is found as text, with ``ILIKE``, and one with it as a
    regular expression (``~*``): a trigram index on the field serves both (ADR 0037). The
    origin is read in a window of each circle's ends, which no index holds."""
    reverse = (
        motifs.reverse_complement(format, wanted)
        if strands is not None and format in identity.NUCLEIC_FORMATS
        else None
    )
    if reverse == wanted:
        # A palindrome, as most restriction sites are: the other strand reads the same.
        reverse = None
    double = Q(**{strands: "double"}) if strands is not None else Q()

    def on(sequence: str | Concat, given: str) -> Q:
        if isinstance(sequence, str):
            if motifs.plain(format, given):
                return Q(**{f"{sequence}__containing": given})
            return Q(**{f"{sequence}__iregex": motifs.pattern(format, given)})
        return Q(IRegex(sequence, motifs.pattern(format, given)))

    def strands_of(sequence: str | Concat) -> Q:
        found = on(sequence, wanted)
        return found | (double & on(sequence, reverse)) if reverse is not None else found

    found = strands_of(path)
    k = len(wanted)
    if topology is not None and k > 1:
        bases = F(path)
        ends = Concat(Right(bases, k - 1), Left(bases, k - 1), output_field=TextField())
        found |= (
            Q(**{topology: "circular"})
            # A motif longer than the circle would read it round more than once.
            & Q(GreaterThanOrEqual(Length(bases), k))
            & strands_of(ends)
        )
    return found


def _is_set(col: Column) -> Q:
    if col.kind == "making":
        from iki_server.runs.models import EntityMaking

        return Q(Exists(EntityMaking.objects.filter(entity=OuterRef("pk"))))
    if col.items is not None:
        return Q(Exists(col.items._default_manager.filter(entity=OuterRef("pk"))))
    if col.kind == "list":
        return Q(**{f"{col.path}__isnull": False}) & ~Q(**{col.path: []})
    return Q(**{f"{col.path}__isnull": False})


def _either(choices: tuple[str, ...]) -> str:
    quoted = [f"`{c}`" for c in choices]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} or {quoted[-1]}"


# --- Values -------------------------------------------------------------------------------------


def _text(_: _Compiler, col: Column, value: Any) -> str:  # noqa: ANN401 - JSON
    if not isinstance(value, str):
        raise ValueError("must be text.")
    if col.kind == "enum" and col.field is not None and value not in col.field.values:
        raise ValueError(f"must be one of {_either(tuple(col.field.values or ()))}.")
    return value


def _int(_: _Compiler, __: Column, value: Any) -> int:  # noqa: ANN401 - JSON
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("must be a whole number.")
    return value


def _float(_: _Compiler, __: Column, value: Any) -> float:  # noqa: ANN401 - JSON
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("must be a number.")
    return float(value)


def _quantity(c: _Compiler, col: Column, value: Any) -> float:  # noqa: ANN401 - JSON
    assert col.field is not None and col.field.unit is not None  # noqa: S101 - quantities
    unit = col.field.unit
    if isinstance(value, Mapping):
        if set(value) != {"value", "unit"} or not isinstance(value["unit"], str):
            raise ValueError(f'must be a number in {unit}, or {{"value": …, "unit": …}}.')
        number = _float(c, col, value["value"])
        try:
            return units.convert(number, value["unit"], unit)
        except units.UnitError as error:
            raise ValueError(f"has a unit Iki can't use here: {error}") from None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f'must be a number in {unit}, or {{"value": …, "unit": …}}.')
    return _float(c, col, value)


def _bool(_: _Compiler, __: Column, value: Any) -> bool:  # noqa: ANN401 - JSON
    if not isinstance(value, bool):
        raise ValueError("must be true or false.")
    return value


def _date(c: _Compiler, __: Column, value: Any) -> dt.date:  # noqa: ANN401 - JSON
    if now_of(value):
        zone = (
            Project.objects.filter(pk=c.project_id).values_list("time_zone", flat=True).first()
            if c.project_id is not None
            else None
        )
        return c.clock.date_in(zone).today
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("must be a date, such as 2026-03-01.") from None


def _datetime(c: _Compiler, __: Column, value: Any) -> dt.datetime:  # noqa: ANN401 - JSON
    if now_of(value):
        return c.clock.instant
    try:
        parsed = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("must be a date and time, such as 2026-03-01T09:30:00Z.") from None
    if parsed.tzinfo is None:
        raise ValueError("needs a time zone, such as Z or +01:00.")
    return parsed


def _uuid(_: _Compiler, __: Column, value: Any) -> uuid.UUID:  # noqa: ANN401 - JSON
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        raise ValueError("must be an ID.") from None


#: Someone nobody is: an email address no person has finds nothing, as one who's in no
#: record does, so a search says nothing about who exists.
_NOBODY = uuid.UUID(int=0)


def _person(c: _Compiler, _: Column, value: Any) -> uuid.UUID:  # noqa: ANN401 - JSON
    """A person, by their ID, their email address, or ``{{ me }}``."""
    if isinstance(value, str) and value.replace(" ", "") == ME.replace(" ", ""):
        return cast("uuid.UUID", c.user.pk)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("must name a person: their ID, their email address, or `{{ me }}`.")
    try:
        return uuid.UUID(value)
    except ValueError:
        pass
    if "@" not in value:
        raise ValueError("must name a person: their ID, their email address, or `{{ me }}`.")
    from iki_server.accounts.models import User

    found = User.objects.filter(email=value.strip()).values_list("pk", flat=True).first()
    return found or _NOBODY


def _ref(c: _Compiler, _: Column, value: Any) -> uuid.UUID:  # noqa: ANN401 - JSON
    if not isinstance(value, str):
        raise ValueError("must be an entity's ID or HRID.")
    try:
        lookup = Q(pk=uuid.UUID(value))
    except ValueError:
        lookup = Q(hrid=value)
    # A reference to a record of a registry entry holds the entry (ADR 0115).
    record = access.visible(c.user).filter(lookup).values_list("pk", "entry_id").first()
    if record is not None:
        own: uuid.UUID = record[0]
        entry: uuid.UUID | None = record[1]
        return entry or own
    found: uuid.UUID | None = (
        access.visible_entries(c.user).filter(lookup).values_list("pk", flat=True).first()
    )
    if found is None:
        raise ValueError("refers to no entity you can read.")
    return found


def _type(_: _Compiler, __: Column, value: Any) -> str:  # noqa: ANN401 - JSON
    if not isinstance(value, str) or value not in registry.types():
        raise ValueError("must be an entity type, such as iki/protein.Protein.")
    return value


_CONVERT: Mapping[str, Callable[[_Compiler, Column, Any], Any]] = {
    "string": _text,
    "text": _text,
    "enum": _text,
    "int": _int,
    "float": _float,
    "quantity": _quantity,
    "bool": _bool,
    "date": _date,
    "datetime": _datetime,
    "ref": _ref,
    "file": _uuid,
    "user": _person,
    "person": _person,
    "project": _uuid,
    "type": _type,
}


# --- Columns ------------------------------------------------------------------------------------


def column(form: Shape | None, name: str) -> Column | None:
    """The column a search names, on a type (with its parents and extensions), or None."""
    if name in _BUILT_IN:
        return _BUILT_IN[name]
    if form is None or (f := form.fields().get(name)) is None:
        # A type may already have a field with this name. Its existing meaning takes precedence.
        return _BUILT_IN["held"] if name == conditions.REVIEW_REQUIRED else None
    part = form.part_of(name)
    entry = None
    if part.entry:
        # From the type's entries' table, under which are its parents' (ADR 0165): an
        # extension's entry fields are beside it.
        entry = form.entry_model
        prefix = f"{naming.entry_related_name(part.plugin)}__" if part.extension else ""
    else:
        prefix = f"{naming.extension_related_name(part.plugin)}__" if part.extension else ""
    if stored_in_list_table(f):
        return Column(name, f.type, prefix + name, f, items=part.list_model(name), entry=entry)
    if f.type in FOREIGN_KEYS:
        return Column(name, f.type, f"{prefix}{name}_id", f, entry=entry)
    if f.type == "state":
        # A state field (ADR 0125) is searched as an enum of its states.
        states = Field(name=name, type="enum", label=f.label, values=f.live_states)
        return Column(name, "enum", prefix + name, states, entry=entry)
    return Column(name, f.type, prefix + name, f, entry=entry)


def form_of(type_name: str | None) -> Shape | None:
    """The shape a search's conditions name fields of: None for any entity."""
    if type_name is None or type_name == "iki/core.Entity":
        return None
    return shape(type_name)


# --- Running ------------------------------------------------------------------------------------


def validate(user: User, search: Search, templated: Callable[[Any], bool] | None = None) -> None:
    """Check a search without probing links or looking for its literal text.
    Its input schema checks q. App expressions supply templated values later."""
    _queryset(user, search, validating=True, templated=templated)


def queryset(user: User, search: Search, *, paging: bool = False) -> QuerySet[Entity]:
    """The entities the user can read that match. Raises :class:`SearchError`.

    A collection can itself contain a text search. Resolve projects once for
    the whole statement. A membership subquery can make the probe, page and
    count each scan every project's links (ADR 0103). Rebuild on a new snapshot.
    """
    if (search.q or search.collection) and access.resolved_projects(user) is None:
        with access.projects_read_now(user):
            return _queryset(user, search, paging=paging)
    return _queryset(user, search, paging=paging)


def _record_order(search: Search) -> RecordOrder:
    one_type = None
    if (search.type or search.types) and "iki/core.Entity" not in search.types:
        names = _text_types(search)
        if len(names) == 1:
            (one_type,) = names
    return RecordOrder(
        "hrid" if search.sort == "hrid" else "updated_at", search.descending, one_type
    )


def _queryset(
    user: User,
    search: Search,
    *,
    validating: bool = False,
    paging: bool = False,
    by_key: Sequence[uuid.UUID] | None = None,
    page_links: access.PageLinks | None = None,
    templated: Callable[[Any], bool] | None = None,
) -> QuerySet[Entity]:
    if search.type is not None and search.type not in registry.types():
        raise SearchError([("#/type", f"There’s no entity type {search.type}.")])
    unknown = [t for t in search.types if t not in registry.types()]
    if unknown:
        raise SearchError([("#/types", f"There’s no entity type {unknown[0]}.")])
    if search.types and search.type is not None:
        raise SearchError([("#/types", "Give a `type` or `types`, not both.")])
    form = form_of(search.type)
    # A type's table holds its subtypes' rows too. What's found is what the counts count
    # (ADR 0176): a template's working editions are its staff's alone, as everywhere.
    # A page with only common filters has everything it needs on Entity. Its
    # concrete field values are read for the returned IDs when the page is rendered.
    typed = form is not None and (
        search.where is not None
        or (search.sort is not None and search.sort not in _INDEXED_BUILT_IN)
        or bool(search.then)
    )
    model = form.model if form is not None and typed else Entity
    keyed = by_key is not None or page_links is not None
    names: set[str] | None = None
    if search.type is not None and search.exact_type:
        names = {search.type}
    elif form is not None and not typed:
        names = subtypes(form.entity_type.qualified_name)
    if search.types and "iki/core.Entity" not in search.types:
        names = _text_types(search)

    # Let access enforce a known single type alongside its view permission rule.
    only_type = next(iter(names)) if keyed and names and len(names) == 1 else None
    if page_links is not None:
        found = access.page_candidates(user, model, only_type=only_type)
    else:
        found = access.visible_of(
            user, model, by_key=by_key, project=search.project, only_type=only_type
        )
    # Keep the type check on the row until page() can bind both ends of
    # the ordered index, starting at the cursor if there is one.
    row_check = keyed or (
        paging
        and search.sort in {"hrid", "updated_at"}
        and not search.then
        and _record_order(search).one_type is not None
    )
    if names is not None and only_type is None:
        types = Q(type__in=sorted(names))
        # For a key lookup, test type on the row. Even a correlated equality on
        # the primary key can otherwise scan the whole type for each hit.
        found = found.filter(Case(When(types, then=True), default=False) if row_check else types)

    if search.project is None and access.resolved_projects(user) is None:
        # Otherwise visible_of already uses the project IDs directly.
        found = found.filter(_in_projects_named(user))
    if search.archived is not None:
        found = found.filter(archived_at__isnull=not search.archived)
    if search.collection is not None:
        found = found.filter(
            _in_collection(user, _collection(user, search.collection), validating=validating)
        )
    if search.run is not None:
        found = found.filter(_by_run(user, search.run))
    if not validating:
        found = found.filter(_text_predicate(user, search))
    errors: list[tuple[str, str]] = []
    if search.where is not None:
        within = (
            None
            if search.type is None or search.type == "iki/core.Entity"
            else ({search.type} if search.exact_type else subtypes(search.type))
        )
        compiler = _Compiler(user, form, templated, within, project_id=search.project)
        where = compiler.condition(search.where, "#/where")
        errors += compiler.errors
        found = found.filter(where)
    if search.sort is not None:
        errors += _sort_problems(form, search.sort, "#/sort/0")
    if search.then and search.sort is None:
        errors.append(("#/then", "goes on from a sort: give `sort` first."))
    elif search.then:
        if len(search.then) >= MAX_SORTS:
            errors.append(("#/then", f"A search sorts by at most {MAX_SORTS} fields."))
        seen = {search.sort}
        for index, (name, _) in enumerate(search.then):
            if name in seen:
                errors.append((f"#/sort/{index + 1}", f"`{name}` is sorted by already."))
            seen.add(name)
            errors += _sort_problems(form, name, f"#/sort/{index + 1}")
    if errors:
        raise SearchError(errors)
    # A join to the creator can drive a stale plan from the whole created_by index.
    return found.prefetch_related("created_by") if keyed else found.select_related("created_by")


def _sort_problems(form: Shape | None, name: str, pointer: str) -> list[tuple[str, str]]:
    col = sort_column(form, name)
    if col is None:
        return [(pointer, f"There’s no field `{name}` to sort by.")]
    if (col.kind not in SORTABLE and name not in _SIDES) or col.items is not None:
        return [(pointer, f"`{name}` can't be sorted by.")]
    return []


#: What requests also sort by (ADR 0132, ADR 0232): the project on either side, by its name,
#: which each side's people see of the other. Other records have none.
_SIDES = {
    "asked_by": Column("asked_by", "project", "owner_project_id"),
    "sent_to": _BUILT_IN["sent_to"],
}


def sort_column(form: Shape | None, name: str) -> Column | None:
    """The column a search sorts by, or None: a field, a column every entity has, or a
    request's side."""
    return _SIDES.get(name) or column(form, name)


def _sort_expression(col: Column) -> Any:  # noqa: ANN401 - a query expression
    """What a search sorts by for a column: its value, its registry entry's, or for a
    request's side, its project's name."""
    if col.name in _SIDES:
        from iki_server.entities.requests import request_types

        name = Subquery(Project.objects.filter(pk=OuterRef(col.path)).values("name")[:1])
        if col.name == "sent_to":
            return name
        return Case(
            When(type__in=request_types(), then=name),
            default=Value(None),
            output_field=TextField(),
        )
    value: Any = F(col.path)
    if col.entry is not None:
        # A registry entry's field: each record sorts by its entry's.
        value = Subquery(
            col.entry._default_manager.filter(pk=OuterRef("entry_id")).values(col.path)[:1]
        )
    if col.kind == "enum" and col.field is not None and col.field.values:
        # An enum, or a state field's states, in the order its type declares them, as a
        # queue's priority is routine then urgent (ADR 0232): a value it no longer has is
        # blank.
        return Case(
            *(When(Exact(value, Value(v)), then=Value(i)) for i, v in enumerate(col.field.values)),
            default=Value(None),
            output_field=IntegerField(),
        )
    return value


#: The most projects a search across them names one by one, for Postgres to plan by.
PROJECTS_NAMED_MAX = 500


def _in_projects_named(user: Any) -> Q:  # noqa: ANN401 - User
    """Linked into one of the projects the user can read, named by ID.

    It adds nothing to what :func:`access.visible_of` finds, but it lets Postgres plan by
    how many records those projects hold, which its statistics know by project and can't
    see through a subquery of memberships. Without it, someone whose one project holds a
    handful of records among millions had their page found by reading everyone's records
    newest first until theirs turned up: twelve seconds at two million (ADR 0176). With
    it, Postgres reads their projects' links and sorts the few it finds."""
    named = list(
        access.readable_projects(user).values_list("pk", flat=True)[: PROJECTS_NAMED_MAX + 1]
    )
    if len(named) > PROJECTS_NAMED_MAX:
        # So many projects hold most records anyway: reading newest first finds them soon.
        return Q()
    return Q(Exists(ProjectLink.objects.filter(entity=OuterRef("pk"), project_id__in=named)))


def title_text_fields(type_name: str) -> list[str]:
    """The text fields a type's title shows, which ``q`` searches."""
    entity_type = registry.types().get(type_name)
    template = (
        registry.effective(entity_type.qualified_name).display_title
        if entity_type is not None
        else None
    )
    if template is None:
        return []
    fields = shape(type_name).fields()
    words = {m.group("word") for m in titles.TOKEN.finditer(template) if m.group("word")}
    return sorted(w for w in words if w in fields and fields[w].type in ("string", "text"))


#: The start of an HRID, as people type one: its prefix, a hyphen, and some of its number.
_HRID_START = re.compile(r"[A-Za-z][A-Za-z0-9]{1,7}-[0-9]*")


def looks_like_hrid(q: str) -> bool:
    """Whether ``q`` is shaped like an HRID, or the start of one: ``prt-0001``, ``PRT-``."""
    return _HRID_START.fullmatch(q) is not None


def _prefix_bounds(text: str) -> tuple[str, str]:
    # A shaped prefix ends in '-' or an ASCII digit. In the HRID indexes' C
    # collation the next byte ('.' after '-', ':' after '9') ends its range.
    prefix = text.upper()
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _hrid_match(text: str) -> Q:
    if not looks_like_hrid(text):
        return Q(hrid__containing=text)
    # LIKE can choose the trigram index, or lose its range in a generic plan.
    low, high = _prefix_bounds(text)
    return Q(hrid__gte=low, hrid__lt=high)


def indexed_page_joins(project: uuid.UUID | None, q: str | None) -> bool:
    """Keep scoped pages on their indexes. ID searches already probe by key,
    and need hash joins between the notebook hits and their access checks."""
    return project is not None and not looks_like_hrid((q or "").strip())


def named_by(q: str | None) -> Q | None:
    """The records ``q`` names, if it's a whole HRID: ``prt-000018`` names PRT-000018. None
    for other text, and for the start of an HRID, which names none whole."""
    text = (q or "").strip()
    return Q(hrid=text.upper()) if looks_like_hrid(text) else None


def _text_types(search: Search) -> set[str]:
    types = (search.type,) if search.type else search.types
    names = {
        name
        for type_name in types
        for name in ((type_name,) if search.exact_type else subtypes(type_name))
    }
    return names or set(registry.types())


def _text_predicate(user: User, search: Search) -> Q:
    text = (search.q or "").strip()
    return matching(user, text, _text_types(search), project=search.project) if text else Q()


# At 50,000 links even a word in every name left half the page budget (ADR 0103).
_LINK_LIMIT = 50_000
# At the cap the project join wins. Only a strictly smaller hit set changes the plan.
_HIT_LIMIT = 1_001


def _scoped_type(project: uuid.UUID | None, types: set[str]) -> bool:
    return project is not None and len(types) == 1


def _few_links(links: QuerySet[ProjectLink]) -> bool:
    return not links[_LINK_LIMIT:].exists()


def _readable_links(
    projects: tuple[uuid.UUID, ...], project: uuid.UUID | None
) -> QuerySet[ProjectLink]:
    links = ProjectLink.objects.filter(project_id__in=projects)
    return links.filter(project_id=project) if project is not None else links


def _small_scope(user: User, project: uuid.UUID | None, types: set[str]) -> Q | None:
    """Probe for one link past the cap, including shares. Only the plan depends
    on this answer. Read the links again in the search statement, where the
    usual visibility checks still decide which records can appear."""
    projects = access.resolved_projects(user)
    if projects is None:
        raise RuntimeError("Text search needs the reader’s projects resolved before matching.")
    links = _readable_links(projects, project)
    if not _few_links(links):
        return None
    # Reuse the scoped_type plan. _queryset already joins this readable
    # project's links and checks titles by key. Adding ANY here makes the
    # planner join all inherited tables before sorting (ADR 0103).
    if _scoped_type(project, types) and project in projects:
        return Q()
    # One array for the statement. ANY lets the primary-key index look up the
    # linked rows once each, including records shared into several projects.
    return access.by_keys(ArraySubquery(links.values("entity_id")))


def matching(
    user: User,
    q: str,
    type_names: set[str],
    *,
    project: uuid.UUID | None = None,
) -> Q:
    """Entities matching ``q`` by HRID, title fields or notebook document.

    A small scope checks the titles of linked records by key. For larger
    searches the union lets each source use its own trigram index.
    ``q`` shaped like the start of an HRID (``prt-0001``) finds the HRIDs that start
    with it, by the HRIDs' own index: their digits' trigrams are in nearly every HRID,
    so at 100M entities a trigram search for one took most of a second (ADR 0103).
    """
    linked = None if looks_like_hrid(q) else _small_scope(user, project, type_names)
    return _text_condition(user, q, type_names, project, linked)


def _rare_project_hits(
    user: User, q: str, types: set[str], project: uuid.UUID, *, documents: bool
) -> Q | None:
    """One type in a project over the link cap would test every linked title
    for a rare word. Other wide searches already start from hits or a window.
    A short substring has no trigram to seek (ADR 0103)."""
    if len(q) < 3 or looks_like_hrid(q):
        return None
    _, parts = _titles(user, q, types, project, scoped_type=False, documents=documents)
    parts.append(Entity.objects.filter(hrid__containing=q).values("pk"))
    # Each source returns unique IDs. Limit before UNION so even a word in
    # every name needs at most the cap from each source to settle the choice.
    sample = _union([part[:_HIT_LIMIT] for part in parts])
    if sample[:_HIT_LIMIT].count() == _HIT_LIMIT:
        return None
    # A queryset can be evaluated later. Read the uncapped hits in the
    # statement that checks the project's links, access and filters.
    return access.by_keys(ArraySubquery(_union(parts)))


def _text_condition(
    user: User,
    q: str,
    type_names: set[str],
    project: uuid.UUID | None,
    linked: Q | None,
    *,
    documents: bool = True,
) -> Q:
    if linked is None and project is not None and _scoped_type(project, type_names):
        hits = _rare_project_hits(user, q, type_names, project, documents=documents)
        if hits is not None:
            return hits
    direct, parts = _text_sources(
        user, q, type_names, project, by_key=linked is not None, documents=documents
    )
    if parts:
        direct |= Q(pk__in=_union(parts))
    return linked & direct if linked is not None else direct


def _text_sources(
    user: User,
    q: str,
    type_names: set[str],
    project: uuid.UUID | None,
    *,
    by_key: bool,
    documents: bool,
) -> tuple[Q, list[QuerySet[Any]]]:
    scoped_type = _scoped_type(project, type_names)
    direct, parts = _titles(
        user,
        q,
        type_names,
        project,
        scoped_type=scoped_type,
        link_first=by_key,
        documents=documents,
    )
    hrid = _hrid_match(q)
    if by_key or scoped_type:
        direct |= hrid
    else:
        parts.insert(0, Entity.objects.filter(hrid).values("pk"))
    if project is not None:
        parts = [part.filter(links__project_id=project).values("pk") for part in parts]
    return direct, parts


def _union(parts: list[QuerySet[Any]]) -> QuerySet[Any]:
    return parts[0].union(*parts[1:]) if len(parts) > 1 else parts[0]


def _title_fields(name: str) -> Iterator[tuple[type[Model], str, bool]]:
    """Tables owning the fields named by this type's display title (ADR 0115)."""
    form = shape(name)
    for field in title_text_fields(name):
        part = form.part_of(field)
        if not part.extension:
            yield part.model, field, bool(part.entry)


def _titles(
    user: User,
    q: str,
    type_names: set[str],
    project: uuid.UUID | None,
    *,
    scoped_type: bool,
    documents: bool = True,
    link_first: bool = False,
    window: bool = False,
) -> tuple[Q, list[QuerySet[Any]]]:
    from iki_server.entities import notebook_search, notebooks

    direct = Q()
    parts: list[QuerySet[Any]] = []
    inherited: dict[tuple[type[Model], str], list[str]] = {}
    if documents and any(notebooks.is_entry(name) for name in type_names):
        parts.append(notebook_search.matching(user, q, project=project).values("pk"))
    for name in sorted(type_names):
        entity_type = registry.types()[name]
        if name == "iki/core.Entity" or entity_type.abstract:
            continue
        own: dict[type[Model], Q] = {}
        held: dict[type[Model], Q] = {}
        for model, field, entry in _title_fields(name):
            test = Q(**{f"{field}__containing": q})
            if entry:
                held[model] = held.get(model, Q()) | test
            elif link_first or scoped_type:
                own[model] = own.get(model, Q()) | test
            else:
                inherited.setdefault((model, field), []).append(name)
        for model, text in own.items():
            if window:
                # Constrain a possible hash to the window. Test text on the
                # candidate row so a trigram scan cannot run once per key.
                in_window = Case(
                    When(pk__in=RawSQL("SELECT id FROM first_keys", ()), then=True), default=False
                )
                row = model._default_manager.filter(
                    in_window, Case(When(text, then=True), default=False), pk=OuterRef("pk")
                )
                direct |= Q(type=name) & Q(Case(When(Exists(row), then=True), default=False))
            else:
                titles = model._default_manager.filter(text, type=name).values("pk")
                # Only look up the linked record's own type, including inherited fields.
                hit = Q(pk=Subquery(titles.filter(pk=OuterRef("pk"))[:1]))
                direct |= Q(type=name) & hit if len(type_names) > 1 else hit
        for model, text in held.items():
            entries = model._default_manager.filter(text).values("pk")
            if link_first:
                # Only this type's records look up its entries: unguarded, each
                # key probed every registry's entry table (ADR 0103).
                hit = Q(entry_id=Subquery(entries.filter(pk=OuterRef("entry_id"))[:1]))
                direct |= Q(type=name) & hit if len(type_names) > 1 else hit
            else:
                parts.append(Entity.objects.filter(entry_id__in=entries).values("pk"))
    # An inherited field can supply titles for several types. Search it once,
    # checking the type only on a hit. Joining Entity first can probe the title
    # table for every record of the type after a large import (ADR 0103).
    for (model, field), names in inherited.items():
        kind = Entity.objects.filter(pk=OuterRef("pk")).values("type")[:1]
        hits = model._default_manager.filter(**{f"{field}__containing": q})
        # When every requested type uses this title, the outer type check
        # already decides it. Do not join the parent table again for each hit.
        if set(names) != type_names:
            hits = hits.alias(_kind=Subquery(kind)).filter(_kind__in=names)
        parts.append(hits.values("pk"))
    return direct, parts


@dataclass(frozen=True)
class _Matches:
    ids: Q
    titles: QuerySet[Any] | None
    window: _Window | None
    links: access.PageLinks


@dataclass(frozen=True)
class _Window:
    check: Q
    indexed: QuerySet[Any]
    bounds: tuple[str, str] | None = None
    linked_first: bool = False
    # An unindexed substring can use the window only. A word can continue
    # from at most this many index hits. None leaves the continuation intact.
    hit_budget: int | None = None


@dataclass(frozen=True)
class _Documents:
    """Notebook text hits in a wide page, past a cursor and within some entries if given."""

    user: User
    text: str
    project: uuid.UUID | None
    by_hrid: bool
    descending: bool

    def candidates(
        self,
        cursor: uuid.UUID | None,
        *,
        links: QuerySet[Any] | None = None,
        window: QuerySet[Any] | None = None,
    ) -> tuple[str, tuple[Any, ...]] | None:
        from iki_server.entities import notebook_search

        page = notebook_search.DocumentPage(self.by_hrid, self.descending, cursor, links, window)
        try:
            return notebook_search.page_candidates(self.user, self.text, self.project, page)
        except EmptyResultSet:
            return None


@dataclass(frozen=True)
class _TextHits:
    links: access.PageLinks
    names: _Window
    documents: _Documents | None


# 128 fits a 100-row page and its look-ahead, with a quarter of the keys per lookup of 512.
_HIT_BATCH = 128
# Entries checked by key, in order, before reading every notebook hit: enough
# for a palette's 1,001 keys from a phrase in a quarter of the entries.
_DOCUMENT_WINDOW = 4_096
# 4,096 missed the first matching name after the notebooks. Even 16,384
# left some one-in-a-hundred searches doing a full index lookup (ADR 0103).
_NAME_WINDOW = 32_768
_SHORT_LINKS = 500_000
_CONTINUATION_HITS = 250_000


def _key_batches(keys: str) -> str:
    """Group distinct hits into arrays. The batch size precedes the hit parameters."""
    return f"""SELECT array_agg(key) AS ids FROM (
            SELECT (row_number() OVER () - 1) / %s AS number, key
            FROM ({keys}) distinct_hits(key)
        ) g GROUP BY number"""  # noqa: S608 - compiled key query


def _batch_sql(
    ordered: QuerySet[Entity], *fields: str, links: access.PageLinks | None = None
) -> tuple[str, tuple[Any, ...]]:
    # Bind the whole batch to Entity. A scalar lookup paid a separate index
    # descent per hit. Title and document hits still need the page's link
    # check here. HRID continuation keys already come from readable links.
    if links is not None:
        ordered = ordered.filter(links.check(RawSQL("SELECT unnest(batch.ids)", ())))
    batch = Func(F("pk"), template="%(expressions)s = ANY(batch.ids)", output_field=BooleanField())
    sql, params = ordered.filter(batch).order_by().values(*fields).query.sql_with_params()
    return sql, params


def _window_sql(
    ordered: QuerySet[Entity],
    names: _Window,
    count: int,
    descending: bool,
    position: tuple[Any, uuid.UUID] | None,
    lookup: str,
    params: tuple[Any, ...],
    *,
    by_hrid: bool = True,
) -> tuple[str, tuple[Any, ...]]:
    """Check a bounded run of keys in order, then use indexed hits beyond it.

    An unbounded ordered walk can rescan a million materialized hits for each
    non-match. Here the first part checks one key at a time. Only a full
    window with too few visible hits needs the second part. Its lateral
    OFFSET 0 keeps each visibility lookup within one batch of indexed hits.
    """
    direction, reverse, past = ("DESC", "ASC", "<") if descending else ("ASC", "DESC", ">")
    hrids = RecordOrder(descending=descending)
    conditions = []
    bounds = names.bounds
    start: tuple[str, ...] = bounds or ()
    if bounds:
        low, high = bounds
        # Inside the range the strict pair alone starts the scan, including
        # within ties. Repeating its HRID as a scalar bound makes PostgreSQL
        # multiply the selectivities and sort a bitmap of the remaining keys.
        if position and low <= position[0] < high:
            start = (low,) if descending else (high,)
            conditions.append("hrid >= %s" if descending else "hrid < %s")
        else:
            conditions.append("hrid >= %s AND hrid < %s")
    cursor: tuple[Any, ...] = ()
    if position:
        conditions.append(hrids.past_sql() if by_hrid else f"id {past} %s")
        cursor = position if by_hrid else (position[1],)
    columns = "hrid, id" if by_hrid else "id"
    forward = hrids.sql() if by_hrid else f"id {direction}"
    backward = RecordOrder(descending=not descending).sql() if by_hrid else f"id {reverse}"
    early_order = hrids.sql("w.") if by_hrid else f"w.id {direction}"
    beyond = hrids.beyond_edge() if by_hrid else f"v.id {past} (SELECT id FROM edge)"  # noqa: S608
    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    within = "AND v.hrid >= %s AND v.hrid < %s" if bounds else ""
    head = ordered.filter(names.check, pk=RawSQL("w.id", (), output_field=UUIDField())).order_by()
    check, check_args = head.values("pk")[:1].query.sql_with_params()
    indexed, index_args = names.indexed.query.sql_with_params()
    source = "iki_entity"
    if names.linked_first:
        # Start from readable links for a small scope. The range and cursor
        # apply after each key lookup, including for a shared record.
        source = f"""({indexed}) links(key) CROSS JOIN LATERAL (
            SELECT hrid, id FROM iki_entity WHERE id = links.key LIMIT 1
        ) linked"""  # noqa: S608
    window = f"""WITH first_keys AS MATERIALIZED (
        SELECT hrid, id FROM {source} {where}
        ORDER BY {forward} LIMIT %s
    ), early AS MATERIALIZED (
        SELECT w.hrid, w.id FROM first_keys w CROSS JOIN LATERAL ({check}) h
        ORDER BY {early_order} LIMIT %s
    ), edge AS (
        SELECT hrid, id FROM first_keys ORDER BY {backward} LIMIT 1
    ), needed AS MATERIALIZED (
        SELECT 1 WHERE (SELECT count(*) FROM early) < %s
                   AND (SELECT count(*) FROM first_keys) = %s
    )"""  # noqa: S608
    args = (
        *(index_args if names.linked_first else ()),
        *start,
        *cursor,
        _NAME_WINDOW,
        *check_args,
        count,
        count,
        _NAME_WINDOW,
    )
    take = "SELECT id FROM early"
    more = "EXISTS (SELECT FROM needed)"
    # A NULL key signals refusal even if there are no visible rows. Never
    # let an incomplete candidate set produce a page or a cursor.
    if names.hit_budget == 0:
        return f"{window} {take} UNION ALL SELECT NULL::uuid FROM needed", args  # noqa: S608
    if names.hit_budget is not None:
        # LIMIT before deduplication. PostgreSQL need not read even one
        # candidate when the ordered window already supplies the page.
        window += f""", candidates(key) AS MATERIALIZED (
            SELECT * FROM ({indexed}) hits WHERE {more} LIMIT %s
        ), overflow AS MATERIALIZED (
            SELECT 1 FROM candidates OFFSET %s LIMIT 1
        )"""  # noqa: S608
        args = (*args, *index_args, names.hit_budget + 1, names.hit_budget)
        indexed, index_args = "SELECT DISTINCT key FROM candidates", ()
        take += " UNION ALL SELECT NULL::uuid FROM overflow"
        more += " AND NOT EXISTS (SELECT FROM overflow)"
    sql = f"""{window} {take}
    UNION ALL (SELECT v.id FROM (
        {_key_batches(indexed)}
    ) batch CROSS JOIN LATERAL ({lookup} OFFSET 0) v({columns})
    WHERE {more} AND {beyond} {within}
    ORDER BY {forward} LIMIT %s)"""  # noqa: S608
    return sql, (
        *args,
        _HIT_BATCH,
        *index_args,
        *params,
        *(bounds or ()),
        count,
    )


def _text_page(
    ordered: QuerySet[Entity],
    hits: _TextHits,
    count: int,
    by_hrid: bool,
    descending: bool,
    position: tuple[Any, uuid.UUID] | None,
) -> QuerySet[Entity]:
    """Combine up to count visible names and documents in the page snapshot."""
    fields = ("sort_value", "pk") if by_hrid else ("pk",)
    try:
        lookup, params = _batch_sql(ordered, *fields, links=hits.links)
        titles, title_params = _window_sql(
            ordered, hits.names, count, descending, position, lookup, params, by_hrid=by_hrid
        )
    except EmptyResultSet:
        return ordered.none()
    if hits.names.hit_budget is not None:
        # At most a window's page plus a continuation page. The request's
        # repeatable-read snapshot covers the documents and final fetch too.
        with connection.cursor() as cursor:
            cursor.execute(titles, title_params)
            ids = [row[0] for row in cursor.fetchall()]
        if None in ids:
            raise TooSlow
        titles, title_params = "SELECT unnest(%s::uuid[])", (uuid_array(ids),)
    documents = _document_sql(hits, count, by_hrid, descending, position, lookup, params)
    if documents is None:
        return ordered.filter(access.by_keys(RawSQL(f"ARRAY({titles})", title_params)))[:count]  # noqa: S611
    doc_sql, doc_params = documents
    # Build one array of at most two pages including look-ahead. IN (subquery)
    # let PostgreSQL walk the HRID index and rescan both pages for each row.
    # The final lookup counts a record found by both its title and its body once.
    page_ids = RawSQL(  # noqa: S611 - compiled queries
        f"ARRAY(({titles}) UNION ALL ({doc_sql}))",
        (*title_params, *doc_params),
        output_field=ArrayField(UUIDField()),
    )
    return ordered.filter(access.by_keys(page_ids))[:count]


def _document_sql(
    hits: _TextHits,
    count: int,
    by_hrid: bool,
    descending: bool,
    position: tuple[Any, uuid.UUID] | None,
    lookup: str,
    params: tuple[Any, ...],
) -> tuple[str, tuple[Any, ...]] | None:
    """Up to count visible entries with notebook hits past the cursor, in order.

    In an ID order the next entries are checked by key first, as the name
    window checks records (ADR 0103). A phrase in many entries fills the page
    there, without reading its hits in every other entry. Only a full window
    that leaves the page short reads the indexed hits beyond its last entry.
    """
    documents = hits.documents
    if documents is None:
        return None
    if by_hrid:
        found = documents.candidates(None)
        return _documents_page(found, hits, count, by_hrid, descending, position, lookup, params)
    cursor = position[1] if position is not None else None
    entries = NotebookSearchDocument.objects.order_by(
        "-entity_id" if descending else "entity_id"
    ).values_list("entity_id", flat=True)
    if cursor is not None:
        entries = entries.filter(**{"entity_id__lt" if descending else "entity_id__gt": cursor})
    ids: list[uuid.UUID] = []
    window = documents.candidates(cursor, window=entries[:_DOCUMENT_WINDOW])
    page = _documents_page(window, hits, count, by_hrid, descending, None, lookup, params)
    if page is not None:
        with connection.cursor() as each:
            each.execute(*page)
            ids = [row[0] for row in each.fetchall()]
    edge = list(entries[_DOCUMENT_WINDOW - 1 : _DOCUMENT_WINDOW]) if len(ids) < count else []
    if edge:
        rest = documents.candidates(edge[0])
        beyond = _documents_page(rest, hits, count, by_hrid, descending, None, lookup, params)
        if beyond is not None:
            with connection.cursor() as each:
                each.execute(*beyond)
                ids += [row[0] for row in each.fetchall()][: count - len(ids)]
    return "SELECT unnest(%s::uuid[])", (uuid_array(ids),)


def _documents_page(
    found: tuple[str, tuple[Any, ...]] | None,
    hits: _TextHits,
    count: int,
    by_hrid: bool,
    descending: bool,
    position: tuple[Any, uuid.UUID] | None,
    lookup: str,
    params: tuple[Any, ...],
) -> tuple[str, tuple[Any, ...]] | None:
    """The first count visible entries of these notebook hits, in order."""
    from iki_server.entities import notebook_search

    if found is None:
        return None
    documents, args = found
    hrids = RecordOrder(descending=descending)
    predicate = ""
    if position is not None and by_hrid:
        predicate = " WHERE " + hrids.past_sql("entity_id")
        args = (*args, *position)
    # The link check only skips keys with no readable project, counting shares too.
    # The normal access and filter query decides every result before the page cut.
    # OFFSET 0 keeps the lookup on the entity side of each batch.
    keys = "hrid, id" if by_hrid else "id"
    columns = "hrid, entity_id" if by_hrid else "entity_id"
    direction = "DESC" if descending else "ASC"
    sort = hrids.sql() if by_hrid else f"id {direction}"
    # Grouping consecutive hits preserves their global order. The last
    # batch may supply only part of the page, so order its visible rows too.
    # Both branches take the page and look-ahead in the same order.
    # A readable note is independent of the document. Keep that fact when
    # the same entry also matches in an out-of-date document.
    return (
        f"""SELECT checked.id FROM (
            SELECT number, array_agg(id) AS ids, array_agg(id) FILTER (WHERE note) AS notes FROM (
                SELECT (row_number() OVER (ORDER BY {sort}) - 1) / %s AS number, id, note
                FROM ({documents} SELECT {columns}, bool_or(note) FROM matches{predicate}
                      GROUP BY {columns}) hit({keys}, note)
            ) ranked GROUP BY number ORDER BY number
        ) hits
        CROSS JOIN LATERAL (
            SELECT array_agg(entity_id) AS ids FROM (
                SELECT DISTINCT r.entity_id FROM unnest(hits.ids) h(k)
                CROSS JOIN LATERAL (SELECT entity_id, project_id FROM iki_entity_project
                    WHERE entity_id=h.k OFFSET 0) r
                WHERE r.project_id = ANY(%s::uuid[]) OFFSET 0
            ) links WHERE entity_id = ANY(hits.notes) OR {notebook_search.CURRENT_IN_BATCH}
        ) batch
        CROSS JOIN LATERAL ({lookup} OFFSET 0) checked({keys})
        ORDER BY hits.number, {sort} LIMIT %s""",  # noqa: S608 - compiled queries, fixed columns and directions
        (
            max(count, _HIT_BATCH),
            *args,
            uuid_array(hits.links.projects),
            *params,
            count,
        ),
    )


_SALT = "iki.entities.search"
#: Cursors of pages in an HRID order, since HRIDs sort by bytes (ADR 0103). One signed
#: before then names a place in the old order, so it's no cursor of this API's, and a
#: search starts again from its first page. Other orders' cursors are as they were.
_HRID_SALT = "iki.entities.search.hrid-bytes"


def _linked_keys(project: uuid.UUID) -> tuple[uuid.UUID, ...] | None:
    """A single project's links are unique. Return at most the link budget,
    without transferring keys for a larger project. Use the page's snapshot."""
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT array_agg(entity_id) FROM (
            SELECT entity_id FROM iki_entity_project WHERE project_id=%s LIMIT %s
        ) linked HAVING count(*) <= %s""",
            [project, _LINK_LIMIT + 1, _LINK_LIMIT],
        )
        row = cursor.fetchone()
    return tuple(row[0] or ()) if row else None


def _linked_titles(name: str, text: str, keys: tuple[uuid.UUID, ...]) -> Q:
    """Check the title once for the bound IDs. A correlated lookup can walk a
    secondary index for every key during the first publication (ADR 0103)."""
    own: dict[type[Model], Q] = {}
    entries = Q()
    for model, field, entry in _title_fields(name):
        match = Q(**{f"{field}__containing": text})
        if entry:
            matches = model._default_manager.filter(match).values("pk")
            entries |= Q(entry_id__in=matches)
        else:
            own[model] = own.get(model, Q()) | match
    bound = access.by_keys(RawSQL("%s::uuid[]", [uuid_array(keys)]))
    titles = [
        model._default_manager.filter(
            bound, Case(When(condition, then=True), default=False)
        ).values("pk")
        for model, condition in own.items()
    ]
    condition = entries | Q(hrid__containing=text)
    if titles:
        found = list(_union(titles).values_list("pk", flat=True))
        condition |= access.by_keys(RawSQL("%s::uuid[]", [uuid_array(found)]))
    return Q(Case(When(condition, then=True), default=False))


def _linked_page(
    rows: QuerySet[Entity], search: Search, cursor: str | None, limit: int
) -> tuple[list[Entity], str | None]:
    """Order the authorized rows from at most _LINK_LIMIT project links."""
    key = search.sort, search.descending
    position = _decode(cursor, key) if cursor else None
    by_hrid = search.sort == "hrid"
    descending = search.sort is not None and search.descending
    direction, past = ("DESC", "<") if descending else ("ASC", ">")
    hrids = RecordOrder(descending=descending)
    order = hrids.sql() if by_hrid else f"id {direction}"
    where = ""
    after: tuple[Any, ...] = ()
    if position is not None:
        where = "WHERE " + (hrids.past_sql() if by_hrid else f"id {past} %s")
        after = position if by_hrid else (position[1],)
    try:
        # A field condition may join a subtype. Render the common Entity
        # columns here, as for a search without a condition.
        fields = [f.attname for f in Entity._meta.concrete_fields]
        statement, params = rows.order_by().values(*fields).query.sql_with_params()
    except EmptyResultSet:
        return [], None
    # Keep ORDER BY and LIMIT outside the key lookup. Otherwise PostgreSQL can
    # walk (hrid, id) for an id-only predicate to get the requested order.
    sql = f"""WITH authorized AS MATERIALIZED ({statement})
        SELECT * FROM authorized {where} ORDER BY {order} LIMIT %s"""  # noqa: S608
    got = list(Entity.objects.raw(sql, (*params, *after, limit + 1)).prefetch_related("created_by"))
    if len(got) <= limit:
        return got, None
    last = got[limit - 1]
    return got[:limit], _encode(key, last.hrid if by_hrid else None, last.pk)


def _plain_page(
    user: User,
    search: Search,
    cursor: str | None,
    limit: int,
    text: str,
    types: set[str],
    scope: access.PageLinks,
    *,
    keys_only: bool,
) -> tuple[list[Entity], str | None]:
    from iki_server.entities import notebooks

    project = search.project
    has_documents = any(notebooks.is_entry(name) for name in types)
    empty = replace(search, q=None)
    # A readable project and one type can bind small pages directly, even
    # without a word. All filters and permissions still run on the Entity fetch.
    scoped = (
        project is not None and project in scope.projects and len(types) == 1 and not has_documents
    )
    if scoped and project is not None:
        keys = _linked_keys(project)
        if keys is not None:
            rows = _queryset(user, empty, by_key=keys)
            if keys and text:
                rows = rows.filter(_linked_titles(next(iter(types)), text, keys))
            return _linked_page(rows, search, cursor, limit)
        linked = None
    else:
        linked = _small_scope(user, project, types)
    budget = None
    if (
        linked is None
        and text
        and not looks_like_hrid(text)
        and not (search.where or search.collection or search.run)
    ):
        if len(text) < 3:
            # No trigram. Only the reader's own links count toward this
            # limit, including shares. Small projects retain substring search.
            readable = _readable_links(scope.projects, project)
            if readable[_SHORT_LINKS:].exists():
                budget = 0
        elif project is None:
            budget = _CONTINUATION_HITS
    if scoped and budget is None:
        # The requested project is readable. Its link alone establishes
        # membership. Check type on each candidate so an ordered scan can
        # stop at a page without pairing project links with all matching names.
        rows = _queryset(user, empty, paging=True, page_links=scope).filter(scope.check())
        if text:
            rows = rows.filter(_text_condition(user, text, types, project, None, documents=False))
        return page(rows, search, cursor, limit)
    if not text:
        return page(queryset(user, search, paging=True), search, cursor, limit)
    candidates = _queryset(user, empty, paging=True, page_links=scope if linked is None else None)
    if keys_only:
        candidates = candidates.select_related(None).prefetch_related(None).only("pk")
    documents = None
    if has_documents:
        documents = _Documents(
            user, text, project, search.sort == "hrid", bool(search.sort) and search.descending
        )
    if linked is not None:
        condition = _text_condition(user, text, types, project, Q(), documents=False)
        if documents is not None:
            position = _decode(cursor, (search.sort, search.descending))[1] if cursor else None
            readable = _readable_links(scope.projects, project)
            found = documents.candidates(position, links=readable.values("entity_id").distinct())
            if found is not None:
                sql, params = found
                condition |= Q(pk__in=RawSQL(sql + "SELECT entity_id FROM matches", params))  # noqa: S608, S611
        return page(candidates.filter(linked, condition), search, cursor, limit)
    _, parts = _text_sources(user, text, types, None, by_key=False, documents=False)
    direct, _ = _titles(
        user, text, types, None, scoped_type=False, documents=False, link_first=True, window=True
    )
    hrid = _hrid_match(text)
    check = Q(Case(When(direct | hrid, then=True), default=False))
    indexed = parts[0].union(*parts[1:], all=True) if budget else _union(parts)
    names = _Window(
        check & scope.check(RawSQL("SELECT id FROM first_keys", ())),
        indexed,
        hit_budget=budget,
    )
    return page(candidates, search, cursor, limit, matches=_TextHits(scope, names, documents))


def _collection_page(
    user: User,
    search: Search,
    cursor: str | None,
    limit: int,
    scope: access.PageLinks,
    reference: str,
) -> tuple[list[Entity], str | None]:
    member = _collection(user, reference)
    outer_search = replace(search, collection=None)
    if isinstance(member, Q) or not (member[1].q or "").strip():
        condition = _in_collection(user, member, validating=False)
        return page(
            queryset(user, outer_search, paging=True).filter(condition), search, cursor, limit
        )
    hrid, wanted = member
    text = (wanted.q or "").strip()
    types = _text_types(wanted)
    if _small_scope(user, wanted.project, types) is not None:
        condition = _in_collection(user, member, validating=False)
        return page(
            queryset(user, outer_search, paging=True).filter(condition), search, cursor, limit
        )
    with _collection_errors(hrid):
        inner = _queryset(user, replace(wanted, q=None), page_links=scope)
    outer = _queryset(user, outer_search, page_links=scope)
    # Each hit must satisfy both searches, including different project scopes.
    # The outer scope is checked by _take on each distinct key batch.
    if wanted.project is not None and wanted.project != scope.project:
        inner = inner.filter(access.PageLinks(scope.projects, wanted.project).check())
    if inner.model == outer.model:
        candidates = inner & outer
    else:
        candidates = outer.filter(Exists(inner.filter(pk=OuterRef("pk"))))
    # Keep the saved project's short-phrase and entry access rules. Its
    # record links are checked in the batch, not joined to every title.
    _, parts = _text_sources(user, text, types, None, by_key=False, documents=False)
    from iki_server.entities import notebook_search, notebooks

    if any(notebooks.is_entry(name) for name in types):
        parts.append(notebook_search.matching(user, text, project=wanted.project).values("pk"))
    return page(
        candidates,
        search,
        cursor,
        limit,
        matches=_Matches(Q(Value(False)), _union(parts), None, scope),
    )


def id_cursor(key: str | None) -> str | None:
    """Continue the default ordering from a list cursor."""
    if key is None:
        return None
    try:
        return _encode((None, False), None, uuid.UUID(key))
    except ValueError as error:
        raise SearchError([("#/cursor", "Not a cursor from this API.")]) from error


def result_page(
    user: User, search: Search, cursor: str | None, limit: int, *, keys_only: bool = False
) -> tuple[list[Entity], str | None]:
    """Read the exact HRID first, then the visible page in the requested order."""
    from iki_server.entities import notebooks

    text = (search.q or "").strip()
    by_id = not search.then and search.sort in (None, "created_at", "hrid")
    prefix_order = looks_like_hrid(text)
    if not text and not search.collection and not (search.project and search.type and by_id):
        return page(queryset(user, search, paging=True), search, cursor, limit)
    projects = access.resolved_projects(user)
    if projects is None:
        with access.projects_read_now(user):
            return result_page(user, search, cursor, limit, keys_only=keys_only)
    scope = access.PageLinks(projects, search.project)
    if not text and search.collection:
        return _collection_page(user, search, cursor, limit, scope, search.collection)
    if by_id and (
        not prefix_order
        or (search.sort != "hrid" and any(notebooks.is_entry(n) for n in _text_types(search)))
    ):
        return _plain_page(
            user, search, cursor, limit, text, _text_types(search), scope, keys_only=keys_only
        )
    if not prefix_order:
        return page(queryset(user, search, paging=True), search, cursor, limit)
    candidates = _queryset(user, replace(search, q=None), page_links=scope)
    if keys_only:
        candidates = candidates.prefetch_related(None).only("pk")
    window = None
    ids = _hrid_match(text)
    if search.sort == "hrid" and not search.then:
        # If the bounded range didn't fill a page, continue from the reader's
        # links. A reader with 25 records never needs to walk a million IDs.
        linked = ProjectLink.objects.filter(project_id__in=projects)
        if search.project in projects:
            linked = linked.filter(project_id=search.project)
        window = _Window(
            scope.check(RawSQL("SELECT id FROM first_keys", ())),
            linked.values("entity_id").distinct(),
            _prefix_bounds(text),
            _few_links(linked),
        )
    # Even one project may hold millions of rows. Start from text hits, including
    # notebook passages, and check the project on each key in _take.
    _, parts = _titles(user, text, _text_types(search), None, scoped_type=False)
    matches = _Matches(ids, _union(parts) if parts else None, window, scope)
    return page(candidates, search, cursor, limit, matches=matches)


def page(
    found: QuerySet[Entity],
    search: Search,
    cursor: str | None,
    limit: int,
    *,
    matches: _Matches | _TextHits | None = None,
) -> tuple[list[Entity], str | None]:
    """One page of the search's results, and the cursor for the next (or None).

    A whole HRID typed (``q``) names its records, which lead the first page ahead of the
    order asked for and aren't repeated after it: the record someone typed the ID of comes
    first, not the newer ones that mention it, as search everything has it."""
    named = named_by(search.q)
    if named is None or limit < 2:
        return _page(found, search, cursor, limit, matches)
    rest = found.exclude(named)
    if cursor:
        return _page(rest, search, cursor, limit, matches)
    exact = found.filter(named)
    if matches is not None:
        # An empty exact match should never sort a whole project’s links.
        exact = exact.filter(matches.links.check(Entity.objects.filter(named).values("pk")))
    first = list(exact.order_by("pk")[: limit - 1])
    if not first:
        return _page(found, search, cursor, limit, matches)
    rows, after = _page(rest, search, None, limit - len(first), matches)
    return [*first, *rows], after


def _take(
    ordered: QuerySet[Entity],
    count: int,
    matches: _Matches | _TextHits | None,
    order: tuple[tuple[str, bool], ...] = (("pk", False),),
    after: Q | None = None,
    position: tuple[Any, uuid.UUID] | None = None,
    record_order: RecordOrder | None = None,
) -> QuerySet[Entity]:
    """Take the same ordered, visible page from each branch, including the look-ahead.

    The ID index can stop at count. The title union must drive the other branch:
    letting Postgres reverse that join can walk every HRID or hash every project
    link, even for a handful of hits. The lateral LIMIT keeps the lookup tied to
    one distinct key. Check access, filters and cursor before ordering and
    cutting the page. The final key lookup removes overlap between branches.
    """
    if isinstance(matches, _TextHits):
        return _text_page(ordered, matches, count, len(order) == 2, order[-1][1], position)
    remaining = ordered.filter(after) if after is not None else ordered
    if matches is None:
        return remaining[:count]
    ids = remaining.filter(matches.ids, matches.links.check())[:count]
    if matches.titles is None and matches.window is None:
        return ids
    # Keep the link check bounded even if the prefix occurs in many
    # titles. The last column in order is the entity's primary key.
    visible = ordered.filter(
        matches.links.check(RawSQL("SELECT id FROM title_keys", ())),
        pk=RawSQL("hit.id", (), output_field=UUIDField()),
    ).order_by()
    # The lookup's LIMIT 1 prevents PostgreSQL from pushing this boolean
    # back into the scan. As an index condition the cursor can make it walk
    # the HRID range once per hit instead of looking each one up by key.
    visible = visible.annotate(past_cursor=after if after is not None else Value(True))
    final = ordered
    try:
        if matches.window is not None:
            # Sort just the authorized keys. With separate ORDER BY columns
            # PostgreSQL can walk the entire HRID index for one final ID.
            # Both parts of the pair are non-null and hrid is in byte order.
            pair = RecordOrder().pair()
            final = ordered.order_by(pair.desc() if order[-1][1] else pair.asc())
            # Continuation keys already come from readable links.
            continuation = ordered
            if (
                matches.links.project is not None
                and matches.links.project not in matches.links.projects
            ):
                continuation = continuation.filter(matches.links.check())
            lookup, params = _batch_sql(continuation, "hrid", "pk")
            id_sql, id_args = _window_sql(
                ordered,
                matches.window,
                count,
                order[-1][1],
                position,
                lookup,
                params,
            )
        else:
            id_sql, id_args = ids.values("pk").query.sql_with_params()
        if matches.titles is None:
            return final.filter(access.by_keys(RawSQL(f"ARRAY({id_sql})", id_args)))[:count]  # noqa: S611
        hit_sql, hit_args = matches.titles.query.sql_with_params()
        row_sql, row_args = visible.values(
            *(field for field, _ in order), "past_cursor"
        ).query.sql_with_params()
    except EmptyResultSet:
        return ids
    # Only generated column numbers and directions enter the SQL. Django
    # compiles each subquery and all search values stay bound parameters.
    columns = ", ".join(f"k{i}" for i in range(len(order)))
    sort = (
        RecordOrder("k0", record_order.descending).sql("v.", "k1")
        if record_order
        else ", ".join(
            f"v.k{i} DESC NULLS LAST" if down else f"v.k{i} ASC"
            for i, (_, down) in enumerate(order)
        )
    )
    title_ids = f"SELECT DISTINCT id FROM ({hit_sql}) titles(id)"  # noqa: S608
    keys = RawSQL(  # noqa: S611 - query fragments above
        f"""ARRAY(({id_sql}) UNION ALL (
            SELECT v.k{len(order) - 1} FROM (
                {_key_batches(title_ids)}
            ) batch CROSS JOIN LATERAL (
                WITH title_keys AS MATERIALIZED (SELECT unnest(batch.ids) AS id)
                SELECT r.* FROM title_keys hit
                CROSS JOIN LATERAL ({row_sql} LIMIT 1) r({columns}, past_cursor)
                WHERE r.past_cursor OFFSET 0
            ) v
            ORDER BY {sort} LIMIT %s
        ))""",  # noqa: S608 - generated identifiers and compiled queries
        (*id_args, _NAME_WINDOW, *hit_args, *row_args, count),
        output_field=ArrayField(UUIDField()),
    )
    # Both branches checked links before their cut in this same statement.
    # Only their authorized keys reach this final lookup.
    return final.filter(access.by_keys(keys))[:count]


def _page(
    found: QuerySet[Entity],
    search: Search,
    cursor: str | None,
    limit: int,
    matches: _Matches | _TextHits | None,
) -> tuple[list[Entity], str | None]:
    form = form_of(search.type)
    if search.sort and search.then:
        return _page_by_sorts(found, search, form, cursor, limit, matches)
    col = sort_column(form, search.sort) if search.sort else None
    key = search.sort, search.descending
    # Sorting by when entities were made is sorting by ID (UUIDv7), which is indexed.
    by_id = col is None or col.name == "created_at"
    after = _decode(cursor, key) if cursor else None
    if by_id:
        descending = col is not None and search.descending
        ordered = found.order_by("-pk" if descending else "pk")
        position = None
        if after is not None:
            position = Q(pk__lt=after[1]) if descending else Q(pk__gt=after[1])
        got = list(_take(ordered, limit + 1, matches, (("pk", descending),), position, after))
        more = len(got) > limit
        got = got[:limit]
        last = got[-1] if got and more else None
        return got, _encode(key, None, last.pk) if last is not None else None
    assert col is not None  # noqa: S101 - not by ID
    expression: Any = _sort_expression(col)
    nullable = col.name not in {"hrid", "updated_at"}
    pair = None if nullable else _record_order(search)
    if (
        col.field is None
        and search.type is not None
        and not search.exact_type
        and found.model is not Entity
    ):
        # Every entity's own columns (when it changed) are indexed after its type. The type's
        # table holds only it and its subtypes, but saying so lets that index serve.
        names = sorted(subtypes(search.type))
        if not pair or not pair.one_type:
            found = found.filter(type__in=names)
    ordered = found.annotate(sort_value=expression)
    value, pk = (_restore(col, after[0]), after[1]) if after is not None else (None, None)
    in_blanks = after is not None and value is None
    rows: list[Entity] = []
    if not in_blanks:
        # Those with a value first, in an order its index reads: descending, that's with
        # blanks first, which there are none of here (blanks last, no index would serve),
        # and ties newest first, as an index on the value and the ID reads backwards.
        valued = ordered.filter(sort_value__isnull=False) if nullable else ordered
        position = None
        if pair is not None:
            if pk is not None and value is not None:
                position = pair.past(value, pk)
            elif matches is None:
                valued = valued.filter(pair.scope())
            valued = valued.order_by(*pair.columns())
        else:
            if after is not None:
                near, past, tie = ("lte", "lt", "lt") if search.descending else ("gte", "gt", "gt")
                position = Q(
                    Q(**{f"sort_value__{near}": value}),
                    Q(**{f"sort_value__{past}": value}) | Q(**{f"pk__{tie}": pk}),
                )
            by = (
                expression.desc(nulls_first=True)
                if search.descending
                else expression.asc(nulls_last=True)
            )
            valued = valued.order_by(by, "-pk" if search.descending else "pk")
        order = (("sort_value", search.descending), ("pk", search.descending))
        selected = _take(valued, limit + 1, matches, order, position, after, pair)
        if not _indexed(col):
            _refuse_a_long_sort(selected, col, form)
        rows = list(selected)
    if nullable and len(rows) <= limit:
        # Then those without one, oldest first.
        blanks = ordered.filter(sort_value__isnull=True).order_by("pk")
        position = Q(pk__gt=pk) if in_blanks else None
        rows += list(_take(blanks, limit + 1 - len(rows), matches, after=position))
    more = len(rows) > limit
    rows = rows[:limit]
    last = rows[-1] if rows and more else None
    if last is None:
        return rows, None
    return rows, _encode(key, _plain(getattr(last, "sort_value", None)), last.pk)


def _page_by_sorts(
    found: QuerySet[Entity],
    search: Search,
    form: Shape | None,
    cursor: str | None,
    limit: int,
    matches: _Matches | _TextHits | None,
) -> tuple[list[Entity], str | None]:
    """A page sorted by several fields: each in its direction, blanks last in each, then
    by ID. Keyset pages, as one sort's, past the row each ends with."""
    assert search.sort is not None  # noqa: S101 - only with sorts
    sorts = [(search.sort, search.descending), *search.then]
    cols = [sort_column(form, name) for name, _ in sorts]
    assert all(c is not None for c in cols)  # noqa: S101 - checked by the search
    key = (search.sort, search.descending, [[n, d] for n, d in search.then])
    names = [f"sort_{i}" for i in range(len(sorts))]
    ordered = found.annotate(
        **{n: _sort_expression(c) for n, c in zip(names, cols, strict=True) if c is not None}
    )
    order = (*((n, down) for n, (_, down) in zip(names, sorts, strict=True)), ("pk", False))
    ordered = ordered.order_by(
        *(
            F(name).desc(nulls_last=True) if down else F(name).asc(nulls_last=True)
            for name, down in order
        )
    )
    position = None
    if cursor:
        values, pk = _decode(cursor, key)
        if not isinstance(values, list) or len(values) != len(sorts):
            raise SearchError([("#/cursor", "This cursor is from a search sorted another way.")])
        restored = [_restore(c, v) for c, v in zip(cols, values, strict=True) if c is not None]
        position = _past(names, [d for _, d in sorts], restored, pk)
    first = cols[0]
    assert first is not None  # noqa: S101 - checked by the search
    selected = _take(ordered, limit + 1, matches, order, position)
    _refuse_a_long_sort(selected, first, form)
    rows = list(selected)
    more = len(rows) > limit
    rows = rows[:limit]
    if not rows or not more:
        return rows, None
    last = rows[-1]
    return rows, _encode(key, [_plain(getattr(last, n)) for n in names], last.pk)


def _past(names: list[str], descending: list[bool], values: list[Any], pk: uuid.UUID) -> Q:
    """The rows after one with these sort values and ID, blanks last in each sort."""
    after = Q(pk__gt=pk)
    for name, down, value in reversed(list(zip(names, descending, values, strict=True))):
        if value is None:
            # Blank: only blanks are level with it, and none come after it.
            after = Q(**{f"{name}__isnull": True}) & after
        else:
            beyond = Q(**{f"{name}__{'lt' if down else 'gt'}": value}) | Q(
                **{f"{name}__isnull": True}
            )
            after = beyond | (Q(**{name: value}) & after)
    return after


def _indexed(col: Column) -> bool:
    if col.entry is not None:
        # Indexed in its entries' table, which can't order the records.
        return False
    if col.field is None:
        return col.name in _INDEXED_BUILT_IN
    # An enum sorts in its declared order, which its index on the values can't read.
    return col.field.indexed and col.kind != "enum"


def _refuse_a_long_sort(query: QuerySet[Entity], col: Column, form: Shape | None) -> None:
    """Raises :class:`TooSlow` at once, rather than after its time, if Postgres expects to
    sort more than :data:`UNINDEXED_SORT_MAX` rows to answer."""
    rows = _sorted_rows(json.loads(query.explain(format="json"))[0]["Plan"])
    if rows <= UNINDEXED_SORT_MAX:
        return
    what = (form.entity_type.label_plural.lower() or "entities") if form else "entities"
    label = col.field.label if col.field is not None and col.field.label else col.name
    raise TooSlow(
        f"Sorting about {_about(rows)} {what} by {label} would take too long: it isn't "
        "indexed. Narrow the search with conditions on indexed fields, or sort by an "
        "indexed field."
    )


def _sorted_rows(plan: Mapping[str, Any], workers: int = 1) -> float:
    """The most rows a sort in the plan takes, by Postgres's estimate: a parallel plan's
    are each worker's, and the leader's."""
    if plan["Node Type"] in ("Gather", "Gather Merge"):
        workers = plan.get("Workers Planned", 0) + 1
    own = plan["Plan Rows"] * workers if plan["Node Type"] == "Sort" else 0.0
    return max([own, *(_sorted_rows(p, workers) for p in plan.get("Plans", []))])


def _about(rows: float) -> str:
    """A count, roughly: 120 million, 3.4 million, 20,000."""
    if rows >= 1_000_000:
        millions = rows / 1_000_000
        return f"{millions:.0f} million" if millions >= 10 else f"{millions:.1f} million"
    return f"{round(rows, -3):,.0f}"


def _plain(value: Any) -> Any:  # noqa: ANN401 - a column's value
    return value.isoformat() if isinstance(value, dt.date | dt.datetime) else value


def _restore(col: Column, value: Any) -> Any:  # noqa: ANN401 - from a cursor
    if value is None:
        return None
    if col.kind == "datetime":
        return dt.datetime.fromisoformat(value)
    if col.kind == "date":
        return dt.date.fromisoformat(value)
    return value


def _signer(key: tuple[Any, ...]) -> signing.Signer:
    """What signs the cursors of a search sorted so: ``key`` is its sort, its direction and,
    sorted by several fields, the rest of them with theirs."""
    sorts = [key[0], *(name for name, _ in (key[2] if len(key) > 2 else []))]
    return signing.Signer(salt=_HRID_SALT if "hrid" in sorts else _SALT)


def _encode(key: tuple[Any, ...], value: Any, pk: uuid.UUID) -> str:  # noqa: ANN401
    return _signer(key).sign_object([*key, value, str(pk)], compress=True)


def _decode(cursor: str, key: tuple[Any, ...]) -> tuple[Any, uuid.UUID]:
    try:
        *sorted_by, value, pk = _signer(key).unsign_object(cursor)
        found = uuid.UUID(pk)
    except (signing.BadSignature, ValueError, TypeError) as error:
        raise SearchError([("#/cursor", "Not a cursor from this API.")]) from error
    if sorted_by != list(key):
        raise SearchError([("#/cursor", "This cursor is from a search sorted another way.")])
    return value, found


#: What :func:`time_limit` sets, for the rest of its block.
_LIMITED = (
    "statement_timeout",
    "join_collapse_limit",
    "from_collapse_limit",
    "enable_mergejoin",
    "enable_hashjoin",
)


@contextmanager
def time_limit(
    ms: int = TIME_LIMIT_MS,
    *,
    pages: bool = True,
    indexed_joins: bool = False,
    consistent: bool = False,
) -> Iterator[None]:
    """Runs the block's queries in a transaction that cancels any taking longer than ``ms``.
    Raises :class:`TooSlow` if one does. Inside a transaction already (a trigger's firing,
    say), what it set is put back after the block, so what the transaction does next isn't
    limited. A consistent page starts the snapshot in this transaction, so its
    probe, selection and rendering use one snapshot and one timeout scope.

    ``pages`` plans the block's joins for pages deep into large tables, as below. Planning
    so takes longer: searching everything (ADR 0176) reads only the first few of each kind,
    and turns it off. When a bounded graph preview needs `indexed_joins`, it also avoids
    hash joins across the large relations it is reading a few keys from."""
    outer = connection.in_atomic_block
    try:
        with snapshot() if consistent else transaction.atomic():
            with connection.cursor() as cursor:
                # SET LOCAL expires at commit. Restore settings explicitly only
                # when returning to a caller's transaction.
                before = None
                if outer:
                    cursor.execute(
                        "SELECT " + ", ".join(f"current_setting('{name}')" for name in _LIMITED)
                    )
                    before = cursor.fetchone()
                cursor.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    [f"{ms}ms"],
                )
            if pages:
                with connection.cursor() as cursor:
                    # A page is at most a hundred rows, of a join of a type's tables (its own,
                    # its parents', Entity's), its projects' and its caller's (ADR 0103):
                    # - Postgres reorders at most 8 by default; past that it joins them as
                    #   written, matches last, reading every row before narrowing to a few.
                    # - A merge join reads each table's key from its start: a page deep into
                    #   100M rows would read 100M of each. Looking each row up in the others,
                    #   by key, reads a page's worth wherever the page is.
                    cursor.execute(
                        "SELECT set_config('join_collapse_limit', '12', true), "
                        "set_config('from_collapse_limit', '12', true), "
                        "set_config('enable_mergejoin', 'off', true)"
                    )
            if indexed_joins:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT set_config('enable_hashjoin', 'off', true)")
            yield
            if before is not None:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT "
                        + ", ".join(f"set_config('{name}', %s, true)" for name in _LIMITED),
                        list(before),
                    )
    except OperationalError as error:
        if getattr(error.__cause__, "sqlstate", None) == "57014":  # query_canceled
            raise TooSlow from error
        raise

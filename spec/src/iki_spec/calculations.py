"""Calculations: actions that keep a record current, and the rules beyond their schema
(ADR 0310).

An action that ``keeps`` one of its inputs is a calculation: Iki runs it by itself, as a
record of the input's type is created and whenever anything it reads changes. So what it
says it reads must be what it reads, and it must be safe to run on anyone's edit:

- it keeps one input, which its ``effects.updates`` writes, and updates nothing else;
- its reads are the record's own fields, or ``reference.field`` of what its input includes;
  every reference the input includes is read, if only for which record it names; none is a
  state, and none is a field it writes;
- it runs on the backend tier, is ``deterministic``, and creates nothing, calls no outside
  API, and uses no network and no secrets, so an edit never starts spending by itself;
- it's given only the record, so its other inputs are optional and its params have
  defaults;
- with ``recheck``, what it writes is optional and computed by runs, as the edit clears it,
  and ``recheck`` names a text field it writes.

The calculations of the plugin and the plugins it depends on, together, must settle: what
each reads, through references too, never depends on what it writes (``calculation-cycle``).
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import pairwise
from typing import TYPE_CHECKING

from iki_spec import schemas
from iki_spec.components import EVERY_RECORD
from iki_spec.effective import carried
from iki_spec.model import (
    Action,
    EntityType,
    Field,
    Input,
    Keeps,
    included_reference,
    reads_through,
)

if TYPE_CHECKING:
    from iki_spec import validate as _validate
    from iki_spec.yamlsource import Document

__all__ = ["check"]

#: A field of a type, by the type's qualified name: a node of the calculations' graph.
Node = tuple[str, str]


def check(semantics: _validate._Semantics) -> None:
    _Rules(semantics).run()


class _Rules:
    def __init__(self, semantics: _validate._Semantics) -> None:
        self.s = semantics
        self.add = semantics.add
        self.plugin = semantics.plugin

    def run(self) -> None:
        for name, action in self.plugin.actions.items():
            if action.keeps is not None:
                self.keeps(action, action.keeps, self.s.loaded.action_sources[name])
        self.cycles()

    # One calculation ------------------------------------------------------------------------

    def keeps(self, action: Action, keeps: Keeps, source: Document) -> None:
        put = action.inputs.get(keeps.input)
        if put is None:
            self.add(
                "keeps-unknown-input",
                f"This action has no input `{keeps.input}` to keep.",
                source,
                ("keeps", keeps.input),
                key=True,
                hint=schemas._did_you_mean(keeps.input, list(action.inputs)),
            )
            return
        self.pure(action, source)
        writes = next((u.fields for u in action.updates if u.input == keeps.input), None)
        if writes is None:
            self.add(
                "keeps-not-updated",
                f"A calculation keeps the record its update writes, and `effects.updates` "
                f"doesn't write `{keeps.input}`.",
                source,
                ("keeps", keeps.input),
                key=True,
                hint=f"Add `{keeps.input}: {{ fields: [...] }}` under `effects.updates`, "
                "naming what it works out.",
            )
        for update in action.updates:
            if update.input != keeps.input:
                self.add(
                    "keeps-updates-other",
                    f"A calculation writes only the record it keeps, `{keeps.input}`, and this "
                    f"one updates `{update.input}` too.",
                    source,
                    ("effects", "updates", update.input),
                    key=True,
                    hint="Keep each record with a calculation of its own.",
                )
        for name, other in action.inputs.items():
            if name != keeps.input and not other.optional and not other.from_project:
                self.add(
                    "keeps-input-missing",
                    f"A calculation is given only the record it keeps, and this one needs "
                    f"`{name}` too.",
                    source,
                    ("inputs", name),
                    key=True,
                    hint=f"Include what it reads through `{keeps.input}`'s references instead, "
                    "or make it optional.",
                )
        for name, param in action.params.items():
            if param.required and not param.has_default:
                self.add(
                    "keeps-param-missing",
                    f"A calculation runs by itself, with each param's default, and `{name}` "
                    "has none.",
                    source,
                    ("params", name),
                    key=True,
                    hint=f"Give `{name}` a `default`.",
                )
        target = self.s.types.get(put.type)
        if target is None:
            return  # reported on the input
        self.reads(action, keeps, put.include, target, frozenset(writes or ()), source)
        self.sent(keeps, put, target, source)
        if keeps.recheck:
            self.recheck(keeps, target, writes or (), source)

    def pure(self, action: Action, source: Document) -> None:
        """A calculation runs on anyone's edit: on the backend tier, the same each time, and
        reaching nothing outside Iki, so an edit never starts spending by itself."""
        if action.tier != "backend":
            self.add(
                "keeps-not-backend",
                f"A calculation runs on the backend tier, as any edit starts it, and this one "
                f"runs on `{action.tier}`, which an edit mustn't start by itself.",
                source,
                ("runs_on", "tier"),
                hint="Run it on `backend`, or drop `keeps` and let people run it.",
            )
        if not action.deterministic:
            self.add(
                "keeps-not-deterministic",
                "A calculation's values must be what its reads give, so it's `deterministic`.",
                source,
                ("deterministic",) if "deterministic" in source.data else ("keeps",),
                key="deterministic" in source.data,
                hint="Add `deterministic: true`, if the same reads always give the same values.",
            )
        if action.creates:
            self.add(
                "keeps-creates",
                "A calculation only works out values of the record it keeps: it creates nothing.",
                source,
                ("effects", "creates"),
                key=True,
            )
        for key, used in (
            ("apis", action.apis),
            ("network", action.network),
            ("secrets", action.secrets),
        ):
            if used:
                self.add(
                    "keeps-reaches-out",
                    f"A calculation runs on anyone's edit, so it reaches nothing outside Iki, "
                    f"and this one has `{key}`.",
                    source,
                    (key,),
                    key=True,
                    hint="Drop `keeps` and let people, or a trigger an Admin turns on, run it.",
                )

    def reads(
        self,
        action: Action,
        keeps: Keeps,
        include: tuple[str, ...],
        target: EntityType,
        writes: frozenset[str],
        source: Document,
    ) -> None:
        own = self.fields(target)
        read_through: set[str] = set()
        for index, read in enumerate(keeps.reads):
            path = ("keeps", keeps.input, "reads", index)
            reference, field_name = reads_through(read, include)
            if reference is None:
                first = read.partition(".")[0]
                if "." in read:
                    f = own.get(first)
                    referring = f is not None and _is_reference(f)
                    self.add(
                        "keeps-read-not-included",
                        f"`{read}` reads through `{first}`, which `{keeps.input}` doesn't "
                        "include, so the run isn't given what it names."
                        if referring
                        else f"`{read}` isn't one of `{target.qualified_name}`'s fields or a "
                        f"field of what `{keeps.input}` includes.",
                        source,
                        path,
                        hint=f"Add `{first}` to `inputs.{keeps.input}.include`."
                        if referring
                        else "Name a field of the record, or `reference.field` of an included "
                        "reference.",
                    )
                    continue
                self.read_field(target.qualified_name, own, read, path, source)
                if read in writes:
                    self.written(read, path, source)
                continue
            read_through.add(reference)
            holder = reference.partition(".")[0]
            if holder in writes:
                self.written(holder, path, source)
            if not field_name:
                continue
            ref = included_reference(own, reference)
            if ref is None:
                continue  # reported on the include
            if EVERY_RECORD in _names(ref):
                # Any record's: of any type, installed or not, so its fields are by name.
                continue
            theirs = self.fields_of(self.targets(ref))
            self.read_field(f"what `{reference}` names", theirs, field_name, path, source)
        for index, reference in enumerate(include):
            if reference not in read_through:
                self.add(
                    "keeps-reference-unread",
                    f"`{keeps.input}` includes `{reference}`, and `keeps` doesn't say what "
                    "the calculation reads of it: a change to it would leave the values as "
                    "they were.",
                    source,
                    ("inputs", keeps.input, "include", index),
                    hint=f"Add `{reference}.<field>` to `reads` for each field of it it reads, "
                    f"or `{reference}` alone if it reads only which record it names; or stop "
                    "including it.",
                )

    def sent(self, keeps: Keeps, put: Input, target: EntityType, source: Document) -> None:
        """An input that ``reads`` some of its fields (ADR 0284) is sent only those, its
        roles' and its references: each of the record's own fields a calculation reads
        is among them, or its run would work the values out without it."""
        carries = carried(self.s.effective_of(target), put.reads, put.include)
        if carries is None:
            return
        for index, read in enumerate(keeps.reads):
            reference, _ = reads_through(read, put.include)
            name = read if reference is None else reference.partition(".")[0]
            if name not in carries:
                self.add(
                    "keeps-read-not-sent",
                    f"`{keeps.input}` reads only some of its fields, and not `{name}`, so the "
                    "run isn't given what the calculation reads.",
                    source,
                    ("keeps", keeps.input, "reads", index),
                    hint=f"Add `{name}` to `inputs.{keeps.input}.reads`.",
                )

    def read_field(
        self,
        owner: str,
        fields: dict[str, Field],
        name: str,
        path: tuple[str | int, ...],
        source: Document,
    ) -> None:
        f = fields.get(name)
        if f is None or f.removed:
            self.add(
                "unknown-field",
                f"{owner if owner.startswith('what') else f'`{owner}`'} has no field `{name}`"
                + (" any more (it was removed)." if f is not None else "."),
                source,
                path,
                hint=schemas._did_you_mean(name, [n for n, x in fields.items() if not x.removed]),
            )
        elif f.type == "state":
            self.add(
                "keeps-read-state",
                f"`{name}` is a state field: setting it isn't a change of the record's values "
                "(ADR 0125), so a calculation doesn't read it.",
                source,
                path,
                hint=f"Have a trigger `on: changed` with `field: {name}` run what follows from it.",
            )

    def written(self, name: str, path: tuple[str | int, ...], source: Document) -> None:
        self.add(
            "keeps-read-written",
            f"The calculation writes `{name}`, so it can't read it too: each of its runs would "
            "change what it worked the values out from.",
            source,
            path,
            hint=f"Drop `{name}` from `reads`, or from what it updates.",
        )

    def recheck(
        self, keeps: Keeps, target: EntityType, writes: tuple[str, ...], source: Document
    ) -> None:
        """An edit of what a recheck reads clears what it wrote, so that's optional and
        computed by runs, and it notes why in a text field it writes."""
        path = ("keeps", keeps.input, "recheck")
        fields = self.fields(target)
        f = fields.get(keeps.recheck)
        if keeps.recheck not in writes or f is None or f.type != "text":
            self.add(
                "keeps-recheck",
                f"`recheck` names the text field the calculation notes that it needs "
                f"re-verification in, one it writes, and `{keeps.recheck}` "
                + ("isn't one it writes." if keeps.recheck not in writes else "isn't text."),
                source,
                path,
                hint="Name a `text` field among the update's `fields`.",
            )
        for name in writes:
            g = fields.get(name)
            if g is None:
                continue  # reported on the update
            why = (
                "is required"
                if g.required
                else "is immutable"
                if g.immutable
                else "is its registry entry's"
                if g.registry
                else "isn't computed"
                if not g.set_by_runs
                else ""
            )
            if why:
                self.add(
                    "keeps-recheck",
                    f"An edit of what a recheck reads clears what it wrote, and `{name}` {why}, "
                    "so it can't be cleared.",
                    source,
                    path,
                    hint="Write only optional fields computed by runs, `computed: true`, of the "
                    "record itself.",
                )

    # Types and their fields -----------------------------------------------------------------

    def is_a(self, child: str, parent: str) -> bool:
        if child == parent:
            return True
        found = self.s.types.get(child)
        return found is not None and any(
            each.qualified_name == parent for each in self.s.ancestors(found)
        )

    def fields(self, target: EntityType) -> dict[str, Field]:
        """A record's fields: its type's, its parents', and what the plugin's extensions add
        to any of them."""
        out = {n: f for n, (f, _) in self.s.all_fields(target).items()}
        chain = {target.qualified_name, *(t.qualified_name for t in self.s.ancestors(target))}
        for extension in self.plugin.extensions:
            if extension.adds_to in chain:
                for n, f in extension.fields.items():
                    out.setdefault(n, f)
        return out

    def targets(self, ref: Field) -> list[EntityType]:
        """The types a reference, or a list of them, can name: every installed type, for a
        reference to any record."""
        names = _names(ref)
        if EVERY_RECORD in names:
            return [t for t in self.s.types.values() if t.qualified_name != EVERY_RECORD]
        return [t for n in names if (t := self.s.types.get(n)) is not None]

    def fields_of(self, targets: list[EntityType]) -> dict[str, Field]:
        """Every field a record of ``targets`` can have: theirs, their parents', their
        subtypes', and what the plugin's extensions add to any of them."""
        kinds = {t.qualified_name for t in targets}
        out: dict[str, Field] = {}
        for t in self.s.types.values():
            if any(self.is_a(t.qualified_name, k) for k in kinds):
                for n, f in self.fields(t).items():
                    out.setdefault(n, f)
        for t in targets:
            for parent in self.s.ancestors(t):
                for n, f in self.fields(parent).items():
                    out.setdefault(n, f)
        return out

    # Every calculation, together ------------------------------------------------------------

    def cycles(self) -> None:
        """The calculations of the plugin and those it depends on, as a graph from each field
        they read to each they write, record by record and through references: one with a
        circle never settles, so each of the plugin's own in one is refused."""
        mine = [a for a in self.plugin.actions.values() if a.keeps is not None]
        if not mine:
            return
        # Its dependencies', and theirs: whatever's installed with it.
        every = [
            *mine,
            *(
                a
                for other in self.s.others.values()
                if other.plugin is not None and other.plugin.name != self.plugin.name
                for a in other.plugin.actions.values()
            ),
        ]
        calculations = [a for a in every if a.keeps is not None]
        concrete = [t for t in self.s.types.values() if not t.abstract]
        edges: dict[Node, dict[Node, str]] = {}
        #: How each edge goes: within a record (OWN), or from a record its reference names,
        #: one that can change (THROUGH) or one fixed as it's made (EARLIER).
        how: dict[tuple[Node, Node], int] = {}
        for action in calculations:
            assert action.keeps is not None  # noqa: S101 - filtered on it
            put = action.inputs.get(action.keeps.input)
            if put is None:
                continue
            writes = next((u.fields for u in action.updates if u.input == put.name), ())
            for record in concrete:
                if not self.is_a(record.qualified_name, put.type):
                    continue
                own = self.fields(record)
                sources: dict[Node, int] = {}
                for read in action.keeps.reads:
                    reference, field_name = reads_through(read, put.include)
                    if reference is None:
                        if read in own:
                            _strongest(sources, (record.qualified_name, read), OWN)
                        continue
                    head = reference.partition(".")[0]
                    _strongest(sources, (record.qualified_name, head), OWN)
                    ref = included_reference(own, reference) if field_name else None
                    if ref is None:
                        continue
                    fixed = ref.immutable or (head in own and own[head].immutable)
                    for target in self.targets(ref):
                        for named in concrete:
                            if self.is_a(named.qualified_name, target.qualified_name) and (
                                field_name in self.fields(named)
                            ):
                                _strongest(
                                    sources,
                                    (named.qualified_name, field_name),
                                    EARLIER if fixed else THROUGH,
                                )
                for read_node, kind in sources.items():
                    for name in writes:
                        written = (record.qualified_name, name)
                        if read_node == written and kind == OWN:
                            continue  # keeps-read-written says so
                        edges.setdefault(read_node, {})[written] = action.qualified_name
                        _strongest(how, (read_node, written), kind)
        mine_names = {a.qualified_name for a in mine}
        for circle in _circles(edges, how):
            by = [edges[a][b] for a, b in pairwise(circle)]
            blamed = sorted({name for name in by if name in mine_names})
            if not blamed:
                continue  # its own plugin's build says so
            shown = " → ".join(
                f"`{_shown_node(a)}`" + (f" ({self.s.shown(by[i - 1])})" if i else "")
                for i, a in enumerate(circle)
            )
            action = self.plugin.actions[blamed[0].rpartition(".")[2]]
            self.add(
                "calculation-cycle",
                "These calculations work each other's values out in a circle, so a change would "
                f"never settle: {shown}, each worked out by the calculation named after it.",
                self.s.loaded.action_sources[action.name],
                ("keeps",),
                key=True,
                hint="Have one of them read nothing the others write.",
            )


#: An edge of the calculations' graph within one record...
OWN = 2
#: ...from a record a reference that can change names...
THROUGH = 1
#: ...or from one a reference fixed as the record was made names: a record made before it,
#: such as a complex's part. Following such references only ever reaches older records, so
#: a circle that leaves each record only by them ends: a complex of a complex works out
#: from its parts' chain counts, never its own.
EARLIER = 0


def _circles(
    edges: dict[Node, dict[Node, str]], how: dict[tuple[Node, Node], int]
) -> list[list[Node]]:
    """A circle of each part of the graph that would never settle: one through a
    reference that can change, or within one record. A part whose every circle leaves each
    record by a fixed reference, to an earlier record, settles."""
    found = []
    for component in _strongly_connected(edges):
        inside = set(component)
        through = next(
            (
                (a, b)
                for a in component
                for b in sorted(edges.get(a, {}))
                if b in inside and how[a, b] == THROUGH
            ),
            None,
        )
        if through is not None:
            a, b = through
            found.append([a, *_path(b, a, inside, edges)])
            continue
        own = {
            a: {b: by for b, by in out.items() if b in inside and how[a, b] == OWN}
            for a, out in edges.items()
            if a in inside
        }
        found.extend(_circle(part, own) for part in _strongly_connected(own))
    return found


def _path(
    start: Node, end: Node, inside: set[Node], edges: dict[Node, dict[Node, str]]
) -> list[Node]:
    """A shortest path from ``start`` to ``end`` within ``inside``, both ends included."""
    if start == end:
        return [start]
    came: dict[Node, Node] = {}
    queue = [start]
    while queue:
        node = queue.pop(0)
        for child in sorted(edges.get(node, {})):
            if child not in inside or child in came or child == start:
                continue
            came[child] = node
            if child == end:
                path = [end]
                while path[-1] != start:
                    path.append(came[path[-1]])
                return list(reversed(path))
            queue.append(child)
    return [start, end]


def _strongest[K](kinds: dict[K, int], key: K, kind: int) -> None:
    kinds[key] = max(kinds.get(key, kind), kind)


def _names(ref: Field) -> tuple[str, ...]:
    return ref.items.to if ref.type == "list" and ref.items is not None else ref.to


def _is_reference(f: Field) -> bool:
    """A reference, or a list of them."""
    return f.type == "ref" or (f.type == "list" and f.items is not None and f.items.type == "ref")


def _shown_node(node: Node) -> str:
    type_name, field_name = node
    return f"{type_name.rpartition('.')[2]}.{field_name}"


def _strongly_connected(edges: dict[Node, dict[Node, str]]) -> list[list[Node]]:
    """The graph's strongly connected components that hold a circle: more than one field,
    or one that reads itself. Tarjan's, without recursion; in a stable order."""
    index: dict[Node, int] = {}
    low: dict[Node, int] = {}
    stack: list[Node] = []
    on: set[Node] = set()
    found: list[list[Node]] = []
    nodes = sorted({*edges, *(b for out in edges.values() for b in out)})
    counter = 0
    for root in nodes:
        if root in index:
            continue
        work: list[tuple[Node, Iterable[Node]]] = [(root, iter(sorted(edges.get(root, {}))))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on.add(child)
                    work.append((child, iter(sorted(edges.get(child, {})))))
                    advanced = True
                    break
                if child in on:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component: list[Node] = []
                while True:
                    member = stack.pop()
                    on.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1 or node in edges.get(node, {}):
                    found.append(sorted(component))
    return found


def _circle(component: list[Node], edges: dict[Node, dict[Node, str]]) -> list[Node]:
    """A shortest circle through the component's first field, from it back to it."""
    start = component[0]
    inside = set(component)
    came: dict[Node, Node] = {}
    queue = [start]
    while queue:
        node = queue.pop(0)
        for child in sorted(edges.get(node, {})):
            if child not in inside:
                continue
            if child == start:
                path = [node]
                while path[-1] != start:
                    path.append(came[path[-1]])
                return [*reversed(path), start]
            if child not in came:
                came[child] = node
                queue.append(child)
    return [start, start]

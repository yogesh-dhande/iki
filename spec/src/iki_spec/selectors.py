"""Event selectors (ADR 0312): which of a record's events a trigger or a type's notification
fires on, checked once for both.

A selector's keys sit at the top of a trigger and of a notification: ``on``, one event or a
list; for ``changed``, ``field`` (a name, a list, or ``ref.field``, a field of the record
one of its references names), and with one field, ``to`` and ``from`` (its states, an
enum's values, or true or false); and ``where``, a search condition over the record,
checked as the event happens. The schema says which events each takes; this checks the
rest against the type:

- each field is one of the type's, or through a reference to one record of one type, one
  of that type's; none is its registry entry's, which changes in the registry, not with a
  project's record (``event-in-registry``);
- ``field``, ``to`` and ``from`` narrow ``changed`` only, and ``to`` and ``from`` take one
  field (``event-field``), whose values they are (``event-values``, ``unknown-state``);
- ``where`` compiles: its fields compared with values of their kind, or ``{{ now }}`` for a
  date or a time (``event-where``, ``unknown-operator``, ``search-too-big``);
- ``received`` and ``released`` are a request type's (``event-not-a-request``), and
  ``registered`` a type's with an identity (``event-no-identity``).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from iki_spec import conditions, schemas
from iki_spec.model import EntityType, EventSelector, Field
from iki_spec.problems import Path, Severity

if TYPE_CHECKING:
    from iki_spec.checker_context import CheckerContext
    from iki_spec.yamlsource import Document

__all__ = ["NOW", "VALUED_TYPES", "check", "now_of"]

#: The kinds of field whose change can say ``to`` and ``from``: a few values, each named.
VALUED_TYPES = frozenset({"state", "enum", "bool"})
#: The kinds of field a selector's conditions compare with values. Any field can be
#: ``is_set``.
_COMPARED = frozenset(
    {"string", "text", "int", "float", "quantity", "enum", "state", "date", "datetime", "bool"}
)
#: The one context a selector's condition can name: when the event happens.
NOW = "{{ now }}"


def now_of(value: Any) -> bool:  # noqa: ANN401 - JSON
    """Whether a condition's value is ``{{ now }}``, spaced any way."""
    return isinstance(value, str) and value.replace(" ", "") == NOW.replace(" ", "")


def check(
    s: CheckerContext,
    entity_type: EntityType,
    when: EventSelector,
    source: Document,
    at: Path,
    *,
    noun: str,
) -> Field | None:
    """Checks a selector against the type whose records it fires for, at ``at`` in
    ``source``: ``noun`` is what declares it, "trigger" or "notification". Returns the one
    field ``to`` and ``from`` narrow, once checked, or None."""
    return _Selector(s, entity_type, when, source, at, noun).run()


def fields_in_scope(
    s: CheckerContext, entity_type: EntityType
) -> dict[str, tuple[Field, EntityType]]:
    """The type's fields and the fields this plugin adds to it or to a parent."""
    every = dict(s.all_fields(entity_type))
    chain = {entity_type.qualified_name, *(t.qualified_name for t in s.ancestors(entity_type))}
    for extension in s.plugin.extensions:
        if extension.adds_to in chain:
            for name, f in extension.fields.items():
                every.setdefault(name, (f, entity_type))
    return {n: row for n, row in every.items() if not row[0].removed}


class _Selector:
    def __init__(
        self,
        s: CheckerContext,
        entity_type: EntityType,
        when: EventSelector,
        source: Document,
        at: Path,
        noun: str,
    ) -> None:
        self.s = s
        self.entity_type = entity_type
        self.when = when
        self.source = source
        self.at = at
        self.noun = noun
        every = fields_in_scope(s, entity_type)
        self.every = {n: f for n, (f, _) in every.items()}
        self.owners = {n: owner for n, (_, owner) in every.items()}

    def add(
        self,
        code: str,
        message: str,
        path: Path,
        *,
        hint: str | None = None,
        key: bool = False,
        severity: Severity = Severity.ERROR,
    ) -> None:
        self.s.add(
            code, message, self.source, (*self.at, *path), hint=hint, key=key, severity=severity
        )

    def run(self) -> Field | None:
        self.events()
        changed = self.fields()
        if self.when.where is not None:
            self.where(self.when.where)
        return changed

    # Events -------------------------------------------------------------------------------

    def events(self) -> None:
        on = self.when.on
        name = self.entity_type.qualified_name
        for event in ("received", "released"):
            if event in on and self.s.request_of(self.entity_type) is None:
                self.add(
                    "event-not-a-request",
                    f"`{name}` isn't a request type, so its records are never sent to a "
                    "service"
                    + (" or their results released back." if event == "released" else "."),
                    ("on",),
                    hint="Name a request type, such as one that extends `iki/requests.Request`."
                    if self.noun == "trigger"
                    else "Declare `request:` on the type, or choose another `on`.",
                )
        if "registered" in on and not self.s.registered(self.entity_type):
            self.add(
                "event-no-identity",
                f"`{name}` has no identity, so its entities are never registered.",
                ("on",),
                hint="Use `on: created`, which fires for each new entity.",
            )

    # Fields -------------------------------------------------------------------------------

    def fields(self) -> Field | None:
        """The fields whose change it fires on, checked; the one ``to`` and ``from``
        narrow, or None."""
        w = self.when
        changed = "changed" in w.on
        shown = w.on[0] if len(w.on) == 1 else f"[{', '.join(w.on)}]"
        for key, given in (("field", w.fields), ("to", w.to_values), ("from", w.from_values)):
            if given and not changed:
                self.add(
                    "event-field",
                    f"Only a change has fields that changed: `{key}` narrows `changed`, and "
                    f"this {self.noun} is `on: {shown}`.",
                    (key,),
                    key=True,
                    hint="Add `changed` to `on`, or remove it.",
                )
        if not changed:
            return None
        found: list[Field | None] = []
        for index, name in enumerate(w.fields):
            path: Path = ("field", index) if len(w.fields) > 1 else ("field",)
            if "." in name:
                ref, target = name.split(".", 1)
                found.append(self.referenced(ref, target, path))
            else:
                found.append(self.own_field(name, path))
        narrowed = [k for k, v in (("to", w.to_values), ("from", w.from_values)) if v]
        if not narrowed:
            return None
        if len(w.fields) != 1:
            self.add(
                "event-field",
                f"`{narrowed[0]}` is a value of one field: "
                + ("name it with `field`." if not w.fields else f"this names {len(w.fields)}."),
                (narrowed[0],),
                key=True,
                hint="Name one field, or declare a " + self.noun + " for each with its own values.",
            )
            return None
        f = found[0]
        if f is None:
            return None
        for key, values in (("to", w.to_values), ("from", w.from_values)):
            if values:
                self.values(f, values, (key,))
        return f

    def own_field(self, name: str, path: Path) -> Field | None:
        """A field of the record's own, which changes with its revisions."""
        f = self.every.get(name)
        if f is None:
            self.add(
                "unknown-field",
                f"`{name}` isn't a field of `{self.entity_type.qualified_name}`.",
                path,
                hint=schemas._did_you_mean(name, sorted(self.every)),
            )
            return None
        owner = self.owners[name]
        if f.registry is not None or name in owner.identity:
            self.add(
                "event-in-registry",
                f"`{name}` is its registry entry's, every project's: it changes in the "
                f"registry, not with a project's record, so no {self.noun} fires on it.",
                path,
            )
            return None
        return f

    def referenced(self, ref: str, name: str, path: Path) -> Field | None:
        """``ref.name``: a field of the record a reference of the record names."""
        f = self.own_field(ref, path)
        if f is None:
            return None
        if f.type != "ref":
            self.add(
                "event-field",
                f"`{ref}` is a {f.type} field: `{ref}.{name}` needs `{ref}` to be a reference "
                "to one record.",
                path,
            )
            return None
        if len(f.to) != 1:
            # A reference to one of several types (ADR 0136) has no one set of fields.
            self.add(
                "event-field",
                f"`{ref}` refers to one of several types ({', '.join(f.to)}): `{ref}.{name}` "
                f"needs `{ref}` to be a reference to one record of one type.",
                path,
            )
            return None
        target = self.s.types.get(f.to[0])
        if target is None:
            return None  # its `to` is reported where it's declared
        fields = {n: (g, o) for n, (g, o) in self.s.all_fields(target).items() if not g.removed}
        found = fields.get(name)
        if found is None:
            self.add(
                "unknown-field",
                f"`{name}` isn't a field of `{target.qualified_name}`, which `{ref}` refers to.",
                path,
                hint=schemas._did_you_mean(name, sorted(fields)),
            )
            return None
        g, owner = found
        if g.registry is not None or name in owner.identity:
            self.add(
                "event-in-registry",
                f"`{name}` is its registry entry's: it changes in the registry, not with a "
                f"project's record, so no {self.noun} fires on it.",
                path,
            )
            return None
        return g

    def values(self, f: Field, values: tuple[Any, ...], path: Path) -> None:
        if f.type not in VALUED_TYPES:
            self.add(
                "event-values",
                f"`{f.name}` is a {f.type} field: only a state field, an enum or a yes-or-no "
                "field says which values it changes to or from.",
                path,
                hint="Remove it: any change fires it.",
            )
            return
        allowed: list[Any] = (
            list(f.live_states)
            if f.type == "state"
            else list(f.values)
            if f.type == "enum"
            else [True, False]
        )
        for index, value in enumerate(values):
            if value in allowed and (f.type == "bool") == isinstance(value, bool):
                continue
            what = "states" if f.type == "state" else "values"
            self.add(
                "unknown-state" if f.type == "state" else "event-values",
                f"`{value}` isn't one of `{f.name}`'s {what}"
                + (", or it's removed." if f.type == "state" else "."),
                (*path, index) if len(values) > 1 else path,
                hint=schemas._did_you_mean(str(value), [str(a) for a in allowed])
                or f"It's one of {', '.join(f'`{a}`' for a in allowed)}.",
            )

    # Where --------------------------------------------------------------------------------

    def where(self, where: Mapping[str, Any]) -> None:
        depth, count = _size(where)
        if depth > conditions.MAX_DEPTH or count > conditions.MAX_CONDITIONS:
            self.add(
                "search-too-big",
                f"A {self.noun}'s conditions may be at most {conditions.MAX_CONDITIONS}, "
                f"{conditions.MAX_DEPTH} levels deep: these are {count}, {depth} deep.",
                ("where",),
            )
            return
        self.condition(where, ("where",))

    def condition(self, node: Mapping[str, Any], path: Path) -> None:
        for key in ("all", "any"):
            if key in node:
                for index, child in enumerate(node[key]):
                    self.condition(child, (*path, key, index))
                return
        if "not" in node:
            self.condition(node["not"], (*path, "not"))
            return
        name, op = node["field"], node["op"]
        f = self.own_field(name, (*path, "field"))
        if f is None:
            return
        if op == "is_set":
            return
        if f.type not in _COMPARED:
            self.add(
                "event-where",
                f"`{name}` is a {f.type} field: a {self.noun}'s conditions compare it only "
                "with `is_set`.",
                (*path, "op"),
            )
            return
        kind = "enum" if f.type == "state" else f.type
        allowed = ("is_set", *conditions.operators(kind, f.format, searchable=f.searchable))
        if op not in allowed:
            self.add(
                "unknown-operator",
                f"`{name}` takes {', '.join(f'`{o}`' for o in allowed)}, not `{op}`.",
                (*path, "op"),
            )
            return
        value = node["value"]
        for index, item in enumerate(value if op == "in" and isinstance(value, list) else [value]):
            at: Path = (*path, "value", index) if op == "in" else (*path, "value")
            problem = _value_problem(f, item, self.noun)
            if problem is not None:
                self.add("event-where", f"`{name}` {problem}", at)


def _size(node: Mapping[str, Any]) -> tuple[int, int]:
    for key in ("all", "any"):
        if key in node:
            sizes = [_size(child) for child in node[key]]
            return 1 + max((d for d, _ in sizes), default=0), sum(c for _, c in sizes)
    if "not" in node:
        depth, count = _size(node["not"])
        return depth + 1, count
    return 1, 1


def _value_problem(f: Field, value: Any, noun: str) -> str | None:  # noqa: ANN401 - JSON
    """What's wrong with a value a condition compares ``f`` with, or None."""
    if isinstance(value, str) and "{{" in value:
        if now_of(value) and f.type in ("date", "datetime"):
            return None
        return (
            "is compared with `{{ now }}`, when the event happens, only if it's a date or a time."
            if now_of(value)
            else f"can't be compared with `{value}`: a value, or `{{{{ now }}}}` for a date "
            f"or a time, is all a {noun}'s condition takes."
        )
    if f.type == "state":
        if value not in f.live_states:
            return f"has no state `{value}`: it's one of {', '.join(f.live_states)}."
        return None
    if f.type == "enum":
        return None if value in f.values else f"has no value `{value}`."
    if f.type == "bool":
        return None if isinstance(value, bool) else "is true or false."
    if f.type in ("int", "float"):
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        return None if ok else "is a number."
    if f.type == "date":
        return None if _parses(dt.date.fromisoformat, value) else "is a date, such as 2026-03-01."
    if f.type == "datetime":
        return (
            None
            if _parses(dt.datetime.fromisoformat, value)
            else "is a date and time, such as 2026-03-01T09:30:00Z."
        )
    if f.type in ("string", "text"):
        return None if isinstance(value, str) else "is text."
    return None


def _parses(parse: Any, value: Any) -> bool:  # noqa: ANN401 - a parser, and JSON
    try:
        parse(value)
    except (TypeError, ValueError):
        return False
    return True

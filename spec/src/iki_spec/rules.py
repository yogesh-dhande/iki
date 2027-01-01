"""Rules checked at save (ADR 0127) and guards on state changes (ADR 0128): reading them,
what their expressions can read, and checking them when a plugin is validated.

Both are Google's Common Expression Language (CEL), checked and evaluated by iki-wasm
(:mod:`iki_spec.wasm`), the module browsers run, so the validator, the server and a
form agree on what an expression means. An expression reads **variables**, each with a
schema the module type-checks it against: a rule reads ``record`` (the record as it will
be saved, and one step into what it refers to), ``now`` and ``today``; a guard reads
those, and who is acting (``actor``), the change (``state``), each state field's changes
(``history``, and ``last``, the latest change into each state), the value edits since each
state's latest entry (``edits``) and the record's open holds (``holds``). A computed field's
expression (``computed: {cel: …}``, ADR 0297) reads ``record`` alone, its own values with
its references as IDs, and works out to the field's kind of value. The server builds the
same schemas from the installed types, so what was checked here is what is evaluated
there.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from iki_spec import effective, procedures, wasm
from iki_spec.model import (
    SIGNATURE_MEANINGS,
    EntityType,
    Extension,
    Field,
    FieldGroup,
    Guard,
    ReferredBy,
    Rule,
    State,
    in_entry,
    lab_role_name,
)
from iki_spec.problems import Severity

if TYPE_CHECKING:
    from iki_spec.checker_context import CheckerContext
    from iki_spec.problems import Path
    from iki_spec.yamlsource import Document

__all__ = [
    "COMPUTED_TYPES",
    "CONDITION",
    "MESSAGE",
    "SEMANTICS",
    "VALUE",
    "Checked",
    "Outcome",
    "check",
    "computed_order",
    "computed_result",
    "computed_variables",
    "draw_variables",
    "evaluate",
    "guard_variables",
    "read",
    "record_schema",
    "referrers_schema",
    "rule_variables",
    "state_origins",
    "type_check",
]

#: The kinds of expression: one that's true or false, text with expressions in it, and a
#: computed field's value (ADR 0297).
CONDITION = "condition"
MESSAGE = "message"
VALUE = "value"

#: What evaluating an expression means, as a number: iki-wasm's CEL, and the values the
#: server gives it and keeps of what it answers. A release that changes what any expression
#: works out to gives it the next number, and its deploy then works out computed values and
#: checks rules and standing guards again (ADR 0297). A build of the module that answers
#: every expression as before keeps it.
SEMANTICS = 1

#: A ``referred_by`` set a guard reads (ADR 0320).
_REFERRERS = re.compile(r"\breferrers\s*\.\s*([a-z_][a-z0-9_]*)")
#: A lab list option's code, read through one of the record's references.
_LIST_CODE = re.compile(r"\brecord\s*\.\s*([a-z][a-z0-9_]*)\s*\.\s*code\b")
#: CEL's string literals, which read nothing: raw, triple-quoted, and quoted.
_CEL_STRING = re.compile(
    "[rR]?(?:'''.*?'''|\"\"\".*?\"\"\"|'(?:[^'\\\\\\n]|\\\\.)*'|\"(?:[^\"\\\\\\n]|\\\\.)*\")",
    re.DOTALL,
)

#: A field's type, and the CEL type its value is.
SCALARS: Mapping[str, str] = {
    "string": "string",
    "text": "string",
    "int": "int",
    "float": "double",
    "quantity": "double",
    "bool": "bool",
    "date": "timestamp",
    "datetime": "timestamp",
    "person": "string",
    "file": "string",
    "json": "dyn",
}
#: Fields a combination of `unique` fields can be: those whose values are equal or not.
UNIQUE_TYPES = frozenset(
    {"string", "int", "bool", "enum", "state", "date", "datetime", "ref", "person"}
)
#: Fields a range can start and end at, and the kind of range each makes.
RANGE_TYPES: Mapping[str, str] = {
    "date": "date",
    "datetime": "datetime",
    "int": "number",
    "float": "number",
    "quantity": "number",
}
#: Fields `while` can name.
WHILE_TYPES = frozenset({"enum", "state", "bool"})
#: The kinds of field an expression can compute: one value each (ADR 0297).
COMPUTED_TYPES = frozenset(
    {"string", "text", "int", "float", "quantity", "bool", "enum", "date", "datetime"}
)

_TIMESTAMP: dict[str, Any] = {"type": "timestamp"}
_STRING: dict[str, Any] = {"type": "string"}


def read(data: object, plugin: str, *, extension: bool = False) -> dict[str, Rule]:
    """A manifest's ``rules``, by name."""
    if not isinstance(data, dict):
        return {}
    return {
        name: Rule.from_manifest(name, body, plugin=plugin, extension=extension)
        for name, body in data.items()
        if isinstance(body, dict)
    }


# --- What expressions read ----------------------------------------------------------------------

#: A type's label and its fields, by its qualified name, for what a reference reads; None
#: for a type that can't be found.
RefFields = Callable[[str], "tuple[str, Mapping[str, Field]] | None"]


def field_schema(f: Field, refs: RefFields | None) -> dict[str, Any]:
    """What a field's value is to an expression. A reference is the record it refers to
    (its ID, HRID and fields, its own references as IDs) when ``refs`` gives them."""
    if f.type == "enum":
        return {"type": "string", "label": f.label, "values": list(f.values)}
    if f.type == "state":
        return {"type": "string", "label": f.label, "values": list(f.live_states)}
    if f.type == "list":
        assert f.items is not None  # noqa: S101 - lists always have items
        return {"type": "list", "items": field_schema(f.items, refs)}
    if f.type == "ref":
        if refs is None:
            return dict(_STRING)
        if len(f.to) > 1:
            # A reference to one of several types (ADR 0136): what every one of them has.
            return record_schema(f"{f.label} ({', '.join(f.to)})", {}, None)
        target = refs(f.to[0]) if f.to else None
        if target is None:
            return dict(_STRING)
        label, fields = target
        return record_schema(f"{f.label} ({label})", fields, None)
    return {"type": SCALARS.get(f.type, "dyn")}


def record_schema(
    label: str, fields: Mapping[str, Field], refs: RefFields | None
) -> dict[str, Any]:
    """A record to an expression: its ID and HRID, and each of its current fields."""
    out: dict[str, Any] = {"id": dict(_STRING), "hrid": dict(_STRING)}
    for name, f in fields.items():
        if not f.removed:
            out[name] = field_schema(f, refs)
    return {"type": "object", "label": label, "fields": out}


def rule_variables(record: dict[str, Any]) -> dict[str, Any]:
    """What a rule's expressions read: the record as it will be saved, and the time."""
    return {"record": record, "now": dict(_TIMESTAMP), "today": dict(_TIMESTAMP)}


def computed_variables(label: str, fields: Mapping[str, Field]) -> dict[str, Any]:
    """What a computed field's expression reads (ADR 0297): the record as it will be saved,
    its references as their IDs. Nothing else: the validator refuses reading a reference,
    a registry field, a state, the record's ID or HRID, ``now`` or ``today``, which it
    declares here only to say so."""
    return {
        "record": record_schema(label, fields, None),
        "now": dict(_TIMESTAMP),
        "today": dict(_TIMESTAMP),
    }


def computed_result(f: Field) -> dict[str, Any]:
    """What a computed field's expression must work out to: its value, as an expression
    reads one (a quantity's number in its unit, a date's midnight UTC)."""
    return field_schema(f, None)


def computed_order(fields: Mapping[str, Field]) -> list[str]:
    """The computed fields among ``fields`` with expressions, in an order where each comes
    after those it reads (the validator refuses a cycle), and otherwise as declared."""
    worked = {n: f for n, f in fields.items() if f.cel is not None and not f.removed}
    out: list[str] = []
    seen: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in seen or name in path:
            return
        for read in worked[name].cel_reads:
            if read in worked:
                visit(read, (*path, name))
        seen.add(name)
        out.append(name)

    for name in worked:
        visit(name, ())
    return out


def draw_variables(label: str, fields: Mapping[str, Field]) -> dict[str, Any]:
    """A draw guard reads the record's own values, clock, operation and purpose.
    References are IDs. Its refusal may be shown to anyone who can read this record."""
    return {
        **rule_variables(record_schema(label, fields, None)),
        "operation": {"type": "string", "values": ["draw", "transfer", "split"]},
        "purpose": {"type": "string", "values": ["routine", "qa_sampling"]},
    }


def _agent() -> dict[str, Any]:
    return {
        "type": "object",
        "label": "An agent",
        "fields": {"name": dict(_STRING), "client_id": dict(_STRING)},
    }


#: The parts of a guard's variables about the change, not the record: a standing guard
#: (ADR 0320) is checked again when no one is changing it, so it reads none of them.
CHANGE_VARIABLES = ("actor", "state", "signatures")


def referrers_schema(
    sets: Mapping[str, tuple[str, Mapping[str, Field], Sequence[str]]],
    value_names: Sequence[str] = (),
) -> dict[str, Any]:
    """What a guard reads as ``referrers`` (ADR 0320): each ``referred_by`` set, by name, a
    list of the records referring to this one, given as (the referring type's label, its
    fields, the types its records can be). Each member has its ID, HRID, type, revision,
    whether it's archived and whether its review is in a final state, its values (its
    references as IDs) and its states, and, where its set names the field keeping it, the
    revision of this record it refers to and the value fields of this record changed since
    (``changed_since``, of ``value_names``; null where it keeps no revision)."""

    def member(label: str, fields: Mapping[str, Field], types: Sequence[str]) -> dict[str, Any]:
        live = {n: f for n, f in fields.items() if not f.removed}
        return {
            "type": "object",
            "label": f"A {label} referring to it",
            "fields": {
                "id": dict(_STRING),
                "hrid": dict(_STRING),
                "type": (
                    {"type": "string", "label": "Its type", "values": list(types)}
                    if types
                    else dict(_STRING)
                ),
                "revision": {"type": "int"},
                "archived": {"type": "bool"},
                "final": {"type": "bool"},
                "values": {
                    "type": "object",
                    "label": f"A {label}'s values",
                    "fields": {
                        n: field_schema(f, None) for n, f in live.items() if f.type != "state"
                    },
                },
                "states": {
                    "type": "object",
                    "label": f"A {label}'s states",
                    "fields": {
                        n: field_schema(f, None) for n, f in live.items() if f.type == "state"
                    },
                },
                "referred_revision": {"type": "int"},
                "changed_since": {
                    "type": "list",
                    "items": (
                        {"type": "string", "label": "A value field", "values": list(value_names)}
                        if value_names
                        else dict(_STRING)
                    ),
                },
            },
        }

    return {
        "type": "object",
        "label": "The records referring to it",
        "fields": {name: {"type": "list", "items": member(*given)} for name, given in sets.items()},
    }


def guard_variables(
    record: dict[str, Any],
    states: Mapping[str, Field],
    roles: Iterable[str],
    field: Field | None = None,
    referrers: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What a guard's expressions read, besides a rule's: who's acting and their lab roles
    in the record's project (``roles``: every name they could be written as), the change
    (of ``field``, whose states it's from and to), each state field's changes, and the
    record's open holds, and the signatures given for the change so far (ADR 0126), and
    the records referring to it, by its type's ``referred_by`` sets (``referrers``, from
    :func:`referrers_schema`; ADR 0320)."""
    live = {name: f for name, f in states.items() if not f.removed}
    named = list(field.states) if field is not None else None

    def change(f: Field) -> dict[str, Any]:
        values = list(f.states)
        return {
            "type": "object",
            "label": f"A change of its {f.label}",
            "fields": {
                "from": {"type": "string", "label": f.label, "values": ["", *values]},
                "to": {"type": "string", "label": f.label, "values": values},
                "by": dict(_STRING),
                "signers": {"type": "list", "items": dict(_STRING)},
                "agent": _agent(),
                "at": dict(_TIMESTAMP),
                "reason": dict(_STRING),
            },
        }

    value_names = sorted(record["fields"].keys() - {"id", "hrid"} - live.keys())
    edit = {
        "type": "object",
        "label": "An edit to the record's values",
        "fields": {
            "by": dict(_STRING),
            "fields": {
                "type": "list",
                "items": {"type": "string", "label": "A value field", "values": value_names},
            },
        },
    }
    names = sorted(set(roles))
    return {
        **rule_variables(record),
        "actor": {
            "type": "object",
            "label": "Who's acting",
            "fields": {
                "person": dict(_STRING),
                "agent": _agent(),
                "roles": {
                    "type": "list",
                    "items": {"type": "string", "label": "A lab role", "values": names},
                },
                "service_account": {"type": "bool"},
            },
        },
        "state": {
            "type": "object",
            "label": "The change",
            "fields": {
                "field": {"type": "string", "label": "A state field", "values": sorted(live)},
                "from": (
                    {"type": "string", "label": field.label, "values": ["", *named]}
                    if field is not None and named is not None
                    else dict(_STRING)
                ),
                "to": (
                    {"type": "string", "label": field.label, "values": named}
                    if field is not None and named is not None
                    else dict(_STRING)
                ),
            },
        },
        "history": {
            "type": "object",
            "label": "Its states' history",
            "fields": {n: {"type": "list", "items": change(f)} for n, f in live.items()},
        },
        "last": {
            "type": "object",
            "label": "The latest change into each state",
            "fields": {
                n: {
                    "type": "object",
                    "label": f"The latest change into each of its {f.label}'s states",
                    "fields": {s: change(f) for s in f.states},
                }
                for n, f in live.items()
            },
        },
        "edits": {
            "type": "object",
            "label": "Value edits since a state was entered",
            "fields": {
                n: {
                    "type": "object",
                    "label": f"Value edits since each of its {f.label}'s states",
                    "fields": {s: {"type": "list", "items": edit} for s in f.states},
                }
                for n, f in live.items()
            },
        },
        "holds": {"type": "list", "items": {"type": "string", "label": "A rule"}},
        "covered_subjects": {
            "type": "list",
            "items": {"type": "string", "label": "Commissioned record ID"},
        },
        "draws": {
            "type": "list",
            "items": {
                "type": "object",
                "label": "A recorded draw into this record",
                "fields": {"on": dict(_TIMESTAMP)},
            },
        },
        "referrers": dict(referrers) if referrers is not None else referrers_schema({}),
        "signatures": {
            "type": "list",
            "items": {
                "type": "object",
                "label": "A signature given for the change",
                "fields": {
                    "index": {"type": "int"},
                    "meaning": {
                        "type": "string",
                        "label": "A signature's meaning",
                        "values": list(SIGNATURE_MEANINGS),
                    },
                    "by": dict(_STRING),
                    "at": dict(_TIMESTAMP),
                },
            },
        },
    }


# --- Checking and evaluating, with iki-wasm -----------------------------------------------------


@dataclass(frozen=True)
class Checked:
    """What one expression reads, or why it doesn't type-check."""

    #: For each variable it reads, the fields it selects of it (when it's a record).
    reads: Mapping[str, tuple[str, ...]] | None = None
    error: str | None = None
    hint: str | None = None
    line: int | None = None
    column: int | None = None

    @property
    def valid(self) -> bool:
        return self.error is None

    def of(self, variable: str) -> tuple[str, ...]:
        return tuple((self.reads or {}).get(variable, ()))


def _fuel(sources: Iterable[str], count: int = 1) -> int:
    size = sum(len(s) for s in sources)
    return wasm.FUEL * (1 + size // 1000) * max(1, count)


def state_origins(field: Field, target: str, origins: Sequence[str]) -> list[bool | None]:
    """Whether a destination's guards hold given just the origin. None means a guard
    needs the actual record or its expression cannot be settled from the transition."""
    guards = field.states[target].guards.values()
    if not guards:
        return [True] * len(origins)
    sources = [s for g in guards for s in (g.check, g.when) if s is not None]
    found = wasm.call(
        "iki_state_origins",
        {
            "field": field.name,
            "target": target,
            "origins": list(origins),
            "guards": [{"check": g.check, "when": g.when} for g in guards],
        },
        _fuel(sources, len(origins)),
    )
    results: list[bool | None] = found["origins"]
    return results


#: An expression to check or evaluate: its source and kind, and for a value, the schema of
#: what it must work out to (:func:`computed_result`).
Asked = tuple[str, str] | tuple[str, str, Mapping[str, Any]]


def _asked(expression: Asked) -> dict[str, Any]:
    out: dict[str, Any] = {"source": expression[0], "kind": expression[1]}
    if len(expression) == 3:
        out["result"] = dict(expression[2])
    return out


def type_check(variables: Mapping[str, Any], expressions: Sequence[Asked]) -> list[Checked]:
    """Whether each (source, kind[, result]) type-checks against ``variables``' schemas,
    and what it reads. Raises :class:`iki_spec.wasm.UnavailableError` without the
    module."""
    if not expressions:
        return []
    found = wasm.call(
        "iki_check_rules",
        {
            "variables": dict(variables),
            "expressions": [_asked(e) for e in expressions],
        },
        _fuel(e[0] for e in expressions),
    )["checked"]
    out = []
    for each in found:
        if "error" in each:
            out.append(
                Checked(
                    error=str(each["error"]),
                    hint=each.get("hint"),
                    line=each.get("line"),
                    column=each.get("column"),
                )
            )
        else:
            out.append(Checked(reads={k: tuple(v) for k, v in each["reads"].items()}))
    return out


@dataclass(frozen=True)
class Outcome:
    """One expression's result in one context: a condition's value, a message's text, a
    computed value (as JSON: ``result``, None when it's empty), or why it has none, and
    whether that's because a value it reads is empty."""

    value: bool | None = None
    text: str | None = None
    error: str | None = None
    empty: bool = False
    result: Any = None


def evaluate(
    variables: Mapping[str, Any],
    expressions: Sequence[Asked],
    contexts: Sequence[Mapping[str, Any]],
) -> list[list[Outcome]]:
    """Each (source, kind[, result]) in each context (the variables' values, as JSON): a
    list per context. Raises :class:`iki_spec.wasm.UnavailableError` without the module,
    or when evaluating runs out of its budget."""
    if not expressions or not contexts:
        return [[] for _ in contexts]
    found = wasm.call(
        "iki_evaluate_rules",
        {
            "variables": dict(variables),
            "expressions": [_asked(e) for e in expressions],
            "contexts": [dict(c) for c in contexts],
        },
        _fuel((e[0] for e in expressions), len(contexts)),
    )["results"]
    return [
        [
            Outcome(
                value=each.get("value"),
                text=each.get("text"),
                error=each.get("error"),
                empty=bool(each.get("empty", False)),
                result=each.get("result"),
            )
            for each in results
        ]
        for results in found
    ]


# --- Validating a plugin's rules and guards -----------------------------------------------------


def check(
    semantics: CheckerContext,
) -> tuple[dict[str, EntityType], tuple[Extension, ...]]:
    """Checks the plugin's rules and guards against its types' fields. Returns its types
    and extensions with what each rule and guard reads filled in."""
    return _Rules(semantics).run()


class _Rules:
    def __init__(self, semantics: CheckerContext) -> None:
        self.s = semantics
        self.add = semantics.add
        self.plugin = semantics.plugin
        self.loaded = semantics.loaded
        self.reported = False

    # What a type's records hold, as the server will have them.

    def extensions_of(self, entity_type: EntityType) -> list[Extension]:
        chain = {entity_type.qualified_name} | {
            a.qualified_name for a in self.s.ancestors(entity_type)
        }
        out = [e for e in self.plugin.extensions if e.adds_to in chain]
        for other in self.s.others.values():
            assert other.plugin is not None  # noqa: S101 - an invariant
            out.extend(e for e in other.plugin.extensions if e.adds_to in chain)
        return out

    def fields_of(self, entity_type: EntityType) -> dict[str, Field]:
        """Every current field of its records: its chain's and installed extensions'."""
        declared = effective.resolve_one(self.s.types, entity_type.qualified_name)
        out = dict(declared.current_fields)
        for extension in self.extensions_of(entity_type):
            for name, f in extension.current_fields.items():
                out.setdefault(name, f)
        return out

    def ref_fields(self, name: str) -> tuple[str, Mapping[str, Field]] | None:
        found = self.s.types.get(name)
        if found is None:
            return None
        fields = self.fields_of(found)
        identity = effective.resolve_one(self.s.types, name).identity
        if identity:
            # A reference to a type with an identity is to its registry entry (ADR 0115).
            fields = {n: f for n, f in fields.items() if in_entry(f, identity)}
        return found.label, fields

    def fixed_ref_fields(self, name: str) -> tuple[str, Mapping[str, Field]] | None:
        """As :meth:`ref_fields`, without what a lab list's curators can change (ADR 0270)."""
        found = self.ref_fields(name)
        if found is None or not self.s.types[name].is_lab_list:
            return found
        label, fields = found
        return label, {n: f for n, f in fields.items() if f.immutable}

    def curated(self, entity_type: EntityType) -> list[str]:
        """The facts of the lab lists its records refer to that their curators can change,
        as ``List.fact``."""
        out: set[str] = set()
        for f in self.fields_of(entity_type).values():
            targets = f.to if f.type == "ref" else ()
            if f.items is not None:
                targets = f.items.to if f.items.type == "ref" else ()
                for cell in f.items.fields.values():
                    targets = (*targets, *(cell.to if cell.type == "ref" else ()))
            for target in targets:
                listed = self.s.types.get(target)
                found = self.ref_fields(target)
                if listed is None or found is None or not listed.is_lab_list:
                    continue
                out.update(f"{listed.name}.{n}" for n, x in found[1].items() if not x.immutable)
        return sorted(out)

    def record(self, entity_type: EntityType, *, fixed: bool = False) -> dict[str, Any]:
        refs = self.fixed_ref_fields if fixed else self.ref_fields
        return record_schema(entity_type.label, self.fields_of(entity_type), refs)

    def roles(self) -> list[str]:
        return role_names(self.s.roles, self.plugin.name)

    # The records referring to a type's (ADR 0320).

    def referred_sets(self, entity_type: EntityType) -> dict[str, ReferredBy]:
        """Every ``referred_by`` set its guards can read: its lineage's and installed
        extensions'."""
        out = dict(effective.resolve_one(self.s.types, entity_type.qualified_name).referred_by)
        for extension in self.extensions_of(entity_type):
            for name, wanted in extension.referred_by.items():
                out.setdefault(name, wanted)
        return out

    def referring(self, wanted: ReferredBy) -> tuple[EntityType, dict[str, Field]] | None:
        """A set's referring type and its records' fields, or None if it can't be found."""
        referrer = self.s.types.get(wanted.type)
        if referrer is None:
            return None
        return referrer, self.fields_of(referrer)

    def referrers(self, entity_type: EntityType) -> dict[str, Any]:
        """The ``referrers`` its guards read, as :func:`referrers_schema` gives it."""
        sets: dict[str, tuple[str, Mapping[str, Field], Sequence[str]]] = {}
        for name, wanted in self.referred_sets(entity_type).items():
            found = self.referring(wanted)
            if found is None:
                continue
            referrer, fields = found
            types = sorted(
                t.qualified_name
                for t in self.s.types.values()
                if not t.abstract
                and effective.is_a(self.s.types, t.qualified_name, referrer.qualified_name)
            )
            sets[name] = (referrer.label, fields, types)
        own = self.fields_of(entity_type)
        return referrers_schema(sets, sorted(n for n, f in own.items() if f.type != "state"))

    def referred_where(self, sets: Mapping[str, ReferredBy], source: Document) -> None:
        """Type-checks each set's ``where`` against its referring records."""
        for name, wanted in sets.items():
            if wanted.where is None:
                continue
            found = self.referring(wanted)
            if found is None:
                continue
            referrer, fields = found
            variables = rule_variables(record_schema(referrer.label, fields, None))
            self.expressions(
                variables,
                [(name, wanted.where, CONDITION, ("referred_by", name, "where"))],
                source,
            )

    # Running.

    def run(self) -> tuple[dict[str, EntityType], tuple[Extension, ...]]:
        types = dict(self.plugin.types)
        for qualified, entity_type in self.plugin.types.items():
            if qualified in self.s.invalid_types:
                continue
            source = self.loaded.type_sources[qualified]
            types[qualified] = self.entity_type(entity_type, source)
        if self.s.group_index is not None:
            sources = self.s.group_index.sources(self.plugin.name)
            for name, group in self.plugin.groups.items():
                self.field_group(group, sources[name])
        extensions = []
        for extension, source in zip(
            self.plugin.extensions, self.loaded.extension_sources, strict=True
        ):
            extensions.append(self.extension(extension, source))
        return types, tuple(extensions)

    def field_group(self, group: FieldGroup, source: Document) -> None:
        """A field group's rules, guards and computed fields (ADR 0313), checked against its
        fields as a type with only them has them: a mistake in one is found in the group's
        file, not only in a plugin that includes it. Each including type's copy is checked
        again against that type's fields."""
        stand_in = EntityType(
            plugin=group.plugin,
            name=group.name,
            schema_version=group.schema_version,
            label=group.label,
            abstract=True,
            fields=group.fields,
            rules=group.rules,
        )
        types, name = self.s.types, stand_in.qualified_name
        had = types.get(name)
        types[name] = stand_in
        try:
            self.entity_type(stand_in, source)
        finally:
            if had is None:
                del types[name]
            else:
                types[name] = had

    def entity_type(self, entity_type: EntityType, source: Document) -> EntityType:
        inherited = {
            name: ancestor
            for ancestor in reversed(self.s.ancestors(entity_type))
            for name in ancestor.rules
        }
        for name, rule in entity_type.rules.items():
            if name in inherited:
                self.add(
                    "rule-shadows-parent",
                    f"`{name}` is already a rule of `{inherited[name].qualified_name}`, which "
                    "this type extends, and its records keep it"
                    + (": a unique field is a rule named for it." if rule.from_field else "."),
                    source,
                    ("fields", name, "unique") if rule.from_field else ("rules", name),
                    key=True,
                    hint="Give this field another name."
                    if rule.from_field
                    else "Give this rule another name.",
                )
        self.names_taken(entity_type.rules, source)
        fields = self.fields_of(entity_type)
        own = {n: f for n, f in entity_type.fields.items() if not f.removed}
        rules = self.rules(
            entity_type.rules,
            entity_type,
            fields,
            own,
            source,
            ("rules",),
            identity=entity_type.identity,
        )
        changed = dict(entity_type.fields)
        self.referred_where(entity_type.referred_by, source)
        referrers = self.referrers(entity_type)
        for name, f in entity_type.fields.items():
            if f.type == "state" and any(st.guards for st in f.states.values()):
                states = {n: x for n, x in fields.items() if x.type == "state"}
                variables = guard_variables(
                    self.record(entity_type), states, self.roles(), f, referrers
                )
                fixed = guard_variables(
                    self.record(entity_type, fixed=True), states, self.roles(), f, referrers
                )
                checked_states = {}
                for state_name, state in f.states.items():
                    path: Path = ("fields", name, "states", state_name, "guards")
                    checked = self.guards(
                        state.guards, variables, fields, source, path, fixed=(entity_type, fixed)
                    )
                    checked_states[state_name] = replace(state, guards=checked)
                changed[name] = replace(f, states=checked_states)
        for name, f in entity_type.fields.items():
            if f.type != "state":
                continue
            for state_name, state in f.states.items():
                if state.evidence:
                    path = ("fields", name, "states", state_name, "evidence")
                    self.evidence(state, referrers, source, path)
        review = entity_type.review
        effective_review = self.s.review_spec(entity_type) if review is not None else None
        if (
            review is not None
            and effective_review is not None
            and (review.guards or review.independent_of)
            and effective_review.field in fields
        ):
            # Check this type's guards using all the states its review names, including
            # those its own refinement requires (ADR 0301).
            f = fields[effective_review.field]
            if review.inherited:
                f = replace(
                    f,
                    states={
                        name: f.states.get(name, State(name=name, label=name))
                        for name in effective_review.needs.named
                    },
                )
            states = {n: x for n, x in fields.items() if x.type == "state"}
            states[f.name] = f
            variables = guard_variables(
                self.record(entity_type), states, self.roles(), f, referrers
            )
            fixed = guard_variables(
                self.record(entity_type, fixed=True), states, self.roles(), f, referrers
            )
            review_guards = {n: g.guard for n, g in review.guards.items()}
            if review.independent_of:
                # The people it adds to every independent state, with their conditions.
                labels = {n: st.label for n, st in f.states.items()}
                review_guards["independent"] = procedures.exclusion_guard(
                    review.field,
                    review.independent_of,
                    open=review.needs.open,
                    labels=labels,
                    people=self.s.people_kind(entity_type),
                )
            checked = self.guards(
                review_guards,
                variables,
                fields,
                source,
                ("review", "guards"),
                fixed=(entity_type, fixed),
            )
            review = replace(
                review,
                guards={n: replace(g, guard=checked[n]) for n, g in review.guards.items()},
                reads=checked["independent"].reads if "independent" in checked else (),
            )
        draw = entity_type.draws.guards
        if draw:
            draw = self.guards(
                draw, draw_variables(entity_type.label, fields), fields, source, ("draws", "guards")
            )
        self.same_condition(entity_type, inherited, source)
        changed.update(self.computed(entity_type, fields, own, source))
        return replace(
            entity_type,
            rules=rules,
            fields=changed,
            draws=replace(entity_type.draws, guards=draw),
            review=review,
        )

    def same_condition(
        self, entity_type: EntityType, inherited: Mapping[str, EntityType], source: Document
    ) -> None:
        """A rule whose check can't be worked out, because a value it reads is empty, passes
        (ADR 0127); a guard's refuses (ADR 0128). The same expression in both reads an empty
        value both ways, which its author is told: a warning, as both may be meant."""
        checks: dict[str, str] = {}
        for name, rule in [
            *((n, inherited[n].rules[n]) for n in inherited if n not in entity_type.rules),
            *entity_type.rules.items(),
        ]:
            if rule.check is not None:
                checks.setdefault(" ".join(rule.check.split()), name)
        if not checks:
            return
        guards: list[tuple[str, Guard, Path]] = [
            (f"`{n}` on {f.name}'s {s} state", g, ("fields", f.name, "states", s, "guards", n))
            for f in entity_type.fields.values()
            if f.type == "state" and not f.removed
            for s, state in f.states.items()
            for n, g in state.guards.items()
        ]
        guards.extend(
            (f"draw guard `{n}`", g, ("draws", "guards", n))
            for n, g in entity_type.draws.guards.items()
        )
        for what, guard, at in guards:
            same = checks.get(" ".join(guard.check.split()))
            if same is None:
                continue
            self.add(
                "same-condition-rule-and-guard",
                f"Rule `{same}` and guard {what} check the same expression, and they treat an "
                "empty value oppositely: the rule passes when a value it reads is empty, and "
                "the guard refuses.",
                source,
                (*at, "check"),
                severity=Severity.WARNING,
                hint="If an empty value should be refused at every save, make the field "
                "`required`; if the guard should allow it, say so in its check, as in "
                "`record.x == null || …`.",
            )

    def extension(self, extension: Extension, source: Document) -> Extension:
        target = self.s.types.get(extension.adds_to)
        if target is None:
            return extension  # The extension's own check says what's wrong.
        self.names_taken(extension.rules, source)
        fields = self.fields_of(target)
        own = extension.current_fields
        rules = (
            self.rules(extension.rules, target, fields, own, source, ("rules",))
            if extension.rules
            else extension.rules
        )
        computed = self.computed(target, fields, own, source)
        self.referred_where(extension.referred_by, source)
        return replace(
            extension,
            rules=rules,
            fields={**extension.fields, **computed},
            guards=self.added_guards(extension, target, fields, source),
        )

    def added_guards(
        self,
        extension: Extension,
        target: EntityType,
        fields: Mapping[str, Field],
        source: Document,
    ) -> dict[str, dict[str, dict[str, Guard]]]:
        """The guards an extension adds to its type's states (ADR 0320), checked as the
        type's own are: against its records, with its lab roles named as the type's plugin
        names them, which is how the server evaluates them beside its own."""
        if not extension.guards:
            return extension.guards
        states = {n: x for n, x in fields.items() if x.type == "state"}
        roles = role_names(self.s.roles, target.plugin)
        referrers = self.referrers(target)
        out: dict[str, dict[str, dict[str, Guard]]] = {}
        for name, by_state in extension.guards.items():
            f = states.get(name)
            if f is None:
                out[name] = by_state  # The extension's own check says what's wrong.
                continue
            variables = guard_variables(self.record(target), states, roles, f, referrers)
            fixed = guard_variables(self.record(target, fixed=True), states, roles, f, referrers)
            out[name] = {
                state: self.guards(
                    guards,
                    variables,
                    fields,
                    source,
                    ("guards", name, state),
                    fixed=(target, fixed),
                )
                for state, guards in by_state.items()
            }
        return out

    # Computed fields (ADR 0297).

    def computed(
        self,
        entity_type: EntityType,
        fields: Mapping[str, Field],
        own: Mapping[str, Field],
        source: Document,
    ) -> dict[str, Field]:
        """Checks the computed fields with expressions among ``own`` against the record's
        ``fields``: their kind, what they read and that none reads itself through others.
        Returns them with what each reads filled in."""
        worked = {n: f for n, f in fields.items() if f.cel is not None}
        if not any(f.cel is not None for f in own.values()):
            return {}
        owner = next((t for t in [entity_type, *self.s.ancestors(entity_type)] if t.identity), None)
        identity = owner.identity if owner is not None else ()
        mine: list[str] = []
        for name, f in own.items():
            if f.cel is None:
                continue
            at: Path = ("fields", name, "computed")
            if f.type not in COMPUTED_TYPES:
                self.add(
                    "computed-kind",
                    f"`{name}` is a {f.type} field: an expression works out one value, a "
                    "string, text, int, float, quantity, bool, enum, date or datetime.",
                    source,
                    at,
                    hint="Set it with an action (`set_by_runs: true`) instead.",
                )
                continue
            if in_entry(f, identity):
                self.add(
                    "computed-registry",
                    f"`{name}` is its registry entry's, which no project's record saves: only "
                    "a record's own field is worked out at its saves.",
                    source,
                    at,
                    hint="Leave `registry` off, and keep it out of the identity.",
                )
                continue
            mine.append(name)
        names = [n for n, f in worked.items() if f.type in COMPUTED_TYPES]
        if not names:
            return {}
        variables = computed_variables(entity_type.label, fields)
        try:
            checked = type_check(
                variables,
                [(worked[n].cel or "", VALUE, computed_result(worked[n])) for n in names],
            )
        except wasm.UnavailableError as error:
            if not self.reported:
                self.reported = True
                self.add(
                    "expressions-unchecked",
                    f"Computed fields can't be checked without iki-wasm: {error}",
                    source,
                    (),
                    hint="Build it with scripts/build-wasm.sh, or install iki-spec from a "
                    "release, which includes it.",
                )
            return {}
        # An expression that only checks with its references as the records they refer to
        # reads through one: say so, rather than that a field can't be read of text.
        failed = [n for n, r in zip(names, checked, strict=True) if not r.valid and n in mine]
        through = set()
        if failed:
            deep = {
                **variables,
                "record": record_schema(entity_type.label, fields, self.ref_fields),
            }
            again = type_check(
                deep, [(worked[n].cel or "", VALUE, computed_result(worked[n])) for n in failed]
            )
            through = {n for n, r in zip(failed, again, strict=True) if r.valid}
        reads: dict[str, tuple[str, ...]] = {}
        for name, result in zip(names, checked, strict=True):
            at = ("fields", name, "computed", "cel")
            if name in through:
                self.add(
                    "computed-reads",
                    f"`{name}` reads what a reference refers to, which changes without this "
                    "record being saved. A computed value is worked out from the record's own "
                    "values alone, so each revision's can be worked out again.",
                    source,
                    at,
                    hint="Work out a value that depends on another record with an action that "
                    "includes it, and a trigger.",
                )
                continue
            if not result.valid:
                if name in mine:
                    where = (
                        f" (line {result.line}, column {result.column})"
                        if result.line is not None and result.column is not None
                        else ""
                    )
                    self.add(
                        "invalid-expression",
                        f"`{name}`'s expression doesn't work{where}: {result.error}",
                        source,
                        at,
                        hint=result.hint,
                    )
                continue
            reads[name] = result.of("record")
            if name in mine:
                self.computed_reads(name, result, fields, source, at)
        self.computed_cycles([n for n in mine if n in reads], reads, source)
        return {n: replace(own[n], cel_reads=reads[n]) for n in mine if n in reads}

    def computed_reads(
        self,
        name: str,
        result: Checked,
        fields: Mapping[str, Field],
        source: Document,
        at: Path,
    ) -> None:
        """Refuses an expression reading what can change without the record being saved,
        or what it doesn't have yet: its value couldn't be worked out again from a
        revision."""
        why = [
            f"`{clock}`, which is different tomorrow"
            for clock in ("now", "today")
            if clock in (result.reads or {})
        ]
        for read in result.of("record"):
            f = fields.get(read)
            if read in ("id", "hrid"):
                why.append(f"its `{read}`, which it's given only once it's created")
            elif f is None:
                continue
            elif f.type == "ref" or (f.items is not None and f.items.type == "ref"):
                why.append(
                    f"`{read}`, a reference: the record it refers to changes without this one "
                    "being saved"
                )
            elif f.registry is not None:
                why.append(
                    f"`{read}`, its registry entry's, which a registrar changes without this "
                    "record being saved"
                )
            elif f.type == "state":
                why.append(f"`{read}`, a state, which changes by its own step, not a save")
        if why:
            self.add(
                "computed-reads",
                f"`{name}` reads {'; and '.join(why)}. A computed value is worked out from the "
                "record's own values alone, so each revision's can be worked out again.",
                source,
                at,
                hint="Work out a value that depends on another record with an action that "
                "includes it, and a trigger.",
            )

    def computed_cycles(
        self, names: Sequence[str], reads: Mapping[str, tuple[str, ...]], source: Document
    ) -> None:
        """Refuses a computed field that reads itself, through others or not."""
        for name in names:
            path = [name]
            stack: list[tuple[str, list[str]]] = [(name, path)]
            found: list[str] | None = None
            seen: set[str] = set()
            while stack and found is None:
                at, trail = stack.pop()
                for read in reads.get(at, ()):
                    if read == name:
                        found = [*trail, name]
                        break
                    if read in reads and read not in seen:
                        seen.add(read)
                        stack.append((read, [*trail, read]))
            if found is not None:
                shown = " → ".join(f"`{n}`" for n in found)
                self.add(
                    "computed-cycle",
                    f"`{name}` is worked out from itself: {shown}.",
                    source,
                    ("fields", name, "computed", "cel"),
                    hint="Work one of them out from the values they're worked out from.",
                )

    def names_taken(self, rules: Mapping[str, Rule], source: Document) -> None:
        """A declared rule named as a unique field is: the field's rule has the name."""
        declared = self._raw(source, ("rules",))
        for name, rule in rules.items():
            if rule.from_field and name in declared:
                self.add(
                    "rule-name-taken",
                    f"`{name}` is a unique field, which is a rule named for it: this rule "
                    "needs another name.",
                    source,
                    ("rules", name),
                    key=True,
                    hint="Give this rule another name.",
                )

    # Rules.

    def rules(
        self,
        rules: Mapping[str, Rule],
        entity_type: EntityType,
        fields: Mapping[str, Field],
        own: Mapping[str, Field],
        source: Document,
        path: Path,
        *,
        identity: tuple[str, ...] = (),
    ) -> dict[str, Rule]:
        out: dict[str, Rule] = {}
        checks: list[tuple[str, str, Path]] = []
        for name, rule in rules.items():
            out[name] = rule
            if rule.from_field:
                # A field's `unique: true`: its field's checks say what's wrong with it, a
                # computed field's being unique among them (`computed-unique`).
                f = fields.get(name)
                if f is not None and f.cel is not None:
                    continue
                self.own_field(
                    name,
                    fields,
                    own,
                    source,
                    ("fields", name, "unique"),
                    UNIQUE_TYPES,
                    "",
                    within=rule.within,
                    identity=identity,
                )
                continue
            at: Path = (*path, name)
            kinds = [k for k in ("check", "unique", "no_overlap") if self._has(rule, k)]
            if len(kinds) != 1:
                self.add(
                    "rule-kind",
                    f"`{name}` needs exactly one of `check`, `unique` and `no_overlap`"
                    + (f", not {' and '.join(f'`{k}`' for k in kinds)}." if kinds else "."),
                    source,
                    at,
                    key=True,
                    hint="Split it into one rule for each.",
                )
                continue
            raw = self._raw(source, at)
            if "within" in raw and rule.kind != "unique":
                self.add(
                    "rule-kind",
                    f"`within` is for `unique` rules: a `{rule.kind}` rule holds within a project.",
                    source,
                    (*at, "within"),
                    key=True,
                )
            if rule.kind == "check":
                for key in ("while", "per"):
                    if key in raw:
                        self.add(
                            "rule-kind",
                            f"`{key}` is for `unique` and `no_overlap` rules: a check says "
                            "when it applies with `when`.",
                            source,
                            (*at, key),
                            key=True,
                        )
                for index, field_name in enumerate(rule.fields):
                    if field_name not in fields:
                        self.unknown_field(field_name, fields, source, (*at, "fields", index))
                for ref, number in rule.reference_revisions:
                    if ref not in fields or fields[ref].type != "ref":
                        self.add(
                            "rule-reference-revision",
                            f"`{ref}` must be a reference.",
                            source,
                            (*at, "reference_revisions", ref),
                            key=True,
                        )
                    if number not in fields or fields[number].type != "int":
                        self.add(
                            "rule-reference-revision",
                            f"`{number}` must be an integer revision.",
                            source,
                            (*at, "reference_revisions", ref),
                        )
                for index, role in enumerate(rule.hold):
                    self.s.lab_role(role, source, (*at, "hold", "reviewed_by", index))
                assert rule.check is not None  # noqa: S101 - its kind says so
                checks.append((name, rule.check, (*at, "check")))
                if rule.when is not None:
                    checks.append((name, rule.when, (*at, "when")))
            else:
                for key in (
                    "when",
                    "hold",
                    "fields",
                    "reference_revisions",
                    "recheck_before_signing",
                ):
                    if key in raw:
                        self.add(
                            "rule-kind",
                            f"`{key}` is for `check` rules: a `{rule.kind}` rule is the "
                            "database's, which refuses whatever breaks it.",
                            source,
                            (*at, key),
                            key=True,
                        )
                if rule.kind == "unique":
                    self.unique(rule, entity_type, fields, own, source, at, identity)
                else:
                    self.overlap(rule, fields, own, source, at)
                self.while_(rule, fields, own, source, at, identity)
        for _, expression, at in checks:
            self.list_codes(expression, fields, source, at)
        found = self.expressions(
            rule_variables(self.record(entity_type)),
            [
                *((n, e, CONDITION, p) for n, e, p in checks),
                *(
                    (n, r.message, MESSAGE, (*path, n, "message"))
                    for n, r in out.items()
                    if r.message and not r.from_field
                ),
            ],
            source,
            fixed=(entity_type, rule_variables(self.record(entity_type, fixed=True))),
        )
        for name, rule in list(out.items()):
            reads = found.get(name)
            if reads is None:
                continue
            record = tuple(sorted(r for r in reads if r in fields))
            own_fields = rule.unique or (*rule.no_overlap, *rule.per, *rule.unless_same)
            pointed = rule.fields or (
                tuple(sorted(r for r in found.get((name, "check"), ()) if r in fields))
                if rule.kind == "check"
                else tuple(own_fields)
            )
            out[name] = replace(
                rule,
                reads=tuple(
                    sorted(
                        {
                            *record,
                            *own_fields,
                            *(f for f, _ in rule.only_while),
                            *(n for pair in rule.reference_revisions for n in pair),
                        }
                    )
                ),
                fields=pointed,
            )
        return out

    @staticmethod
    def _has(rule: Rule, kind: str) -> bool:
        return bool(rule.check if kind == "check" else getattr(rule, kind))

    def _raw(self, source: Document, path: Path) -> dict[str, Any]:
        node: Any = self.loaded.raw.get(id(source)) or {}
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        return node if isinstance(node, dict) else {}

    def unknown_field(
        self, name: str, fields: Mapping[str, Field], source: Document, path: Path
    ) -> None:
        from iki_spec import schemas

        self.add(
            "unknown-field",
            f"`{name}` isn't one of its type's fields, or it's removed.",
            source,
            path,
            hint=schemas._did_you_mean(name, sorted(fields)),
        )

    def own_field(
        self,
        name: str,
        fields: Mapping[str, Field],
        own: Mapping[str, Field],
        source: Document,
        path: Path,
        allowed: Iterable[str],
        what: str,
        *,
        within: str = "project",
        identity: tuple[str, ...] = (),
    ) -> Field | None:
        """A field of the rule's own table, of a type ``allowed``, or None, reported: a
        project's record's own field, or ``within`` a registry, its entry's."""
        if name not in fields:
            self.unknown_field(name, fields, source, path)
            return None
        if name not in own:
            self.add(
                "rule-field",
                f"`{name}` isn't a field this manifest declares: the database holds a rule "
                "like this in one table, so its fields are the ones beside it.",
                source,
                path,
                hint="Declare the rule where the field is declared: on its type, or on the "
                "extension that adds it.",
            )
            return None
        f = own[name]
        if f.cel is not None:
            self.add(
                "computed-unique",
                f"`{name}` is worked out by an expression (ADR 0297): a clash on a value no one "
                "typed can't be fixed by changing it.",
                source,
                path,
                hint="Name the fields it's worked out from instead.",
            )
            return None
        entry = in_entry(f, identity)
        if entry and within != "registry":
            what_it_is = f"a registry {f.registry}" if f.registry else "its identity's"
            self.add(
                "rule-field",
                f"`{name}` is {what_it_is}, the same for every project's record of an entry "
                "(ADR 0115): a rule like this holds within a project, of its own fields.",
                source,
                path,
                hint="Add `within: registry` for no two entries in a registry to share them."
                if path[-2:-1] == ("unique",)
                else None,
            )
            return None
        if not entry and within == "registry":
            self.add(
                "rule-within-registry",
                f"`{name}` is each project's record's own, and `within: registry` holds of "
                "registry entries' fields (`registry: fact` or `derived`, ADR 0115).",
                source,
                path,
                hint="Leave `within` out for no two of a project's records to share them.",
            )
            return None
        if f.type not in allowed:
            self.add("rule-field", f"`{name}` is a {f.type} field: {what}.", source, path)
            return None
        return f

    def unique(
        self,
        rule: Rule,
        entity_type: EntityType,
        fields: Mapping[str, Field],
        own: Mapping[str, Field],
        source: Document,
        path: Path,
        identity: tuple[str, ...],
    ) -> None:
        if rule.within == "registry" and not self.has_entries(entity_type):
            self.add(
                "rule-within-registry",
                f"`{entity_type.name}` has no registry entries: `within: registry` holds of "
                "the entries of a type with an identity (ADR 0115).",
                source,
                (*path, "within"),
                key=True,
                hint="Leave `within` out for no two of a project's records to share them.",
            )
            return
        for index, name in enumerate(rule.unique):
            self.own_field(
                name,
                fields,
                own,
                source,
                (*path, "unique", index),
                UNIQUE_TYPES,
                "a combination of `unique` fields is of strings, ints, bools, enums, states, "
                "dates, datetimes, references and people",
                within=rule.within,
                identity=identity,
            )

    def has_entries(self, entity_type: EntityType) -> bool:
        """Whether a type's records are registry entries' (ADR 0115): it or an ancestor has
        an identity."""
        return any(t.identity for t in (entity_type, *self.s.ancestors(entity_type)))

    def overlap(
        self,
        rule: Rule,
        fields: Mapping[str, Field],
        own: Mapping[str, Field],
        source: Document,
        path: Path,
    ) -> None:
        start, end = rule.no_overlap
        found = [
            self.own_field(
                name,
                fields,
                own,
                source,
                (*path, "no_overlap", key),
                RANGE_TYPES,
                "a range is from and to dates, datetimes, ints or floats",
            )
            for key, name in (("from", start), ("to", end))
        ]
        if start == end:
            self.add(
                "rule-field",
                "A range goes from one field to another: `from` and `to` are the same field.",
                source,
                (*path, "no_overlap", "to"),
            )
        elif found[0] is not None and found[1] is not None:
            kinds = {RANGE_TYPES[f.type] for f in found if f is not None}
            units = {f.unit for f in found if f is not None and f.type == "quantity"}
            if len(kinds) != 1 or len(units) > 1:
                self.add(
                    "rule-field",
                    f"`{start}` is a {found[0].type} and `{end}` a {found[1].type}: a range is "
                    "from and to the same kind of value.",
                    source,
                    (*path, "no_overlap", "to"),
                )
        for index, name in enumerate(rule.per):
            if name in rule.no_overlap:
                self.add(
                    "rule-field",
                    f"`{name}` is where a range starts or ends, so it can't also be what ranges "
                    "are compared per.",
                    source,
                    (*path, "no_overlap", "per", index),
                )
                continue
            self.own_field(
                name,
                fields,
                own,
                source,
                (*path, "no_overlap", "per", index),
                UNIQUE_TYPES,
                "ranges are compared per strings, ints, bools, enums, states, dates, "
                "datetimes, references and people",
            )
        for index, name in enumerate(rule.unless_same):
            if name in rule.no_overlap or name in rule.per:
                self.add(
                    "rule-field",
                    f"`{name}` is where a range starts or ends, or what ranges are compared "
                    "per, so it can't also say which records may overlap.",
                    source,
                    (*path, "no_overlap", "unless_same", index),
                )
                continue
            self.own_field(
                name,
                fields,
                own,
                source,
                (*path, "no_overlap", "unless_same", index),
                UNIQUE_TYPES,
                "records are alike by strings, ints, bools, enums, states, dates, "
                "datetimes, references and people",
            )

    def while_(
        self,
        rule: Rule,
        fields: Mapping[str, Field],
        own: Mapping[str, Field],
        source: Document,
        path: Path,
        identity: tuple[str, ...] = (),
    ) -> None:
        for name, values in rule.only_while:
            f = self.own_field(
                name,
                fields,
                own,
                source,
                (*path, "while", "field"),
                WHILE_TYPES,
                "`while` names enum, state and bool fields",
                within=rule.within,
                identity=identity,
            )
            if f is None:
                continue
            if f.type == "bool":
                allowed: list[str] = ["true", "false"]
            elif f.type == "state":
                allowed = list(f.live_states)
            else:
                allowed = list(f.values)
            for index, value in enumerate(values):
                if value not in allowed:
                    shown = ", ".join(f"`{a}`" for a in allowed)
                    self.add(
                        "rule-while",
                        f"`{value}` isn't one of `{name}`'s values: it's one of {shown}.",
                        source,
                        (*path, "while", "states", index),
                    )

    # Guards.

    def guards(
        self,
        guards: Mapping[str, Guard],
        variables: Mapping[str, Any],
        fields: Mapping[str, Field],
        source: Document,
        path: Path,
        *,
        fixed: tuple[EntityType, Mapping[str, Any]] | None = None,
    ) -> dict[str, Guard]:
        asked: list[tuple[str, str, str, Path]] = []
        declared = set((variables.get("referrers") or {}).get("fields") or ())
        for name, guard in guards.items():
            at: Path = (*path, name)
            if self.undeclared_referrers(guard, declared, source, at):
                continue
            asked.append((name, guard.check, CONDITION, (*at, "check")))
            self.list_codes(guard.check, fields, source, (*at, "check"))
            if guard.when is not None:
                asked.append((name, guard.when, CONDITION, (*at, "when")))
                self.list_codes(guard.when, fields, source, (*at, "when"))
            asked.append((name, guard.message, MESSAGE, (*at, "message")))
        read: dict[Any, dict[str, set[str]]] = {}
        found = self.expressions(variables, asked, source, fixed=fixed, read=read)
        out = {}
        for name, guard in guards.items():
            sets = tuple(sorted(read.get(name, {}).get("referrers", ())))
            if guard.standing and name in read:
                self.standing(guard, read[name], source, (*path, name))
            out[name] = replace(
                guard, reads=tuple(r for r in found.get(name, ()) if r in fields), referrers=sets
            )
        return out

    def evidence(
        self, state: State, referrers: Mapping[str, Any], source: Document, path: Path
    ) -> None:
        """A state's evidence (ADR 0333) is what its signatures are given on, so it's a
        signed state's; each is of one of its type's ``referred_by`` sets, and its
        ``where`` is a condition on the set's member."""
        if not state.signatures:
            self.add(
                "evidence-unsigned",
                f"`{state.name}` is set without signatures, and its evidence is what each "
                "signature setting it names.",
                source,
                path,
                key=True,
                hint="Give the state its `signatures`, or leave `evidence` out.",
            )
        sets = (referrers.get("fields") or {}) if referrers else {}
        for name, wanted in state.evidence.items():
            at: Path = (*path, name)
            found = sets.get(wanted.referrers)
            if found is None:
                self.add(
                    "evidence-referrers-undeclared",
                    f"`{wanted.referrers}` isn't one of its type's `referred_by` sets"
                    + (
                        ": it has " + ", ".join(f"`{n}`" for n in sorted(sets)) + "."
                        if sets
                        else ": it has none."
                    ),
                    source,
                    (*at, "referrers"),
                    hint="Declare the set under `referred_by` on the type, or name one it has.",
                )
                continue
            if wanted.where is not None:
                variables = {
                    "member": found["items"],
                    "now": dict(_TIMESTAMP),
                    "today": dict(_TIMESTAMP),
                }
                self.expressions(
                    variables, [(name, wanted.where, CONDITION, (*at, "where"))], source
                )

    def undeclared_referrers(
        self, guard: Guard, declared: set[str], source: Document, at: Path
    ) -> bool:
        """Refuses a guard reading a ``referrers`` set its type doesn't declare (ADR 0320):
        whether it did."""
        found = False
        for part, expression in (
            ("check", guard.check),
            ("when", guard.when),
            ("message", guard.message),
        ):
            if not expression:
                continue
            bare = _CEL_STRING.sub('""', expression) if part != "message" else expression
            for name in dict.fromkeys(m[1] for m in _REFERRERS.finditer(bare)):
                if name in declared:
                    continue
                found = True
                self.add(
                    "referrers-undeclared",
                    f"It reads `referrers.{name}`, which isn't one of its type's `referred_by` "
                    "sets"
                    + (
                        ": it has " + ", ".join(f"`{n}`" for n in sorted(declared)) + "."
                        if declared
                        else ": it has none."
                    ),
                    source,
                    (*at, part),
                    hint="Declare the set under `referred_by`, on the type or in an extension "
                    "of it, or read one it has.",
                )
        return found

    def standing(
        self, guard: Guard, read: Mapping[str, set[str]], source: Document, at: Path
    ) -> None:
        """A standing guard (ADR 0320) is checked again when a record referring to its
        record changes, as no one changes the record: so it reads a ``referrers`` set, and
        nothing of who's acting, the change or its signatures."""
        if not read.get("referrers"):
            self.add(
                "standing-without-referrers",
                "A standing guard is checked again when a record in one of the `referred_by` "
                "sets it reads is created or revised; this one reads none, so it never would "
                "be.",
                source,
                (*at, "standing"),
                hint="Read a `referrers` set in its check, or leave `standing` off.",
            )
        changes = [v for v in CHANGE_VARIABLES if v in read]
        if changes:
            shown = ", ".join(f"`{v}`" for v in changes)
            self.add(
                "standing-reads-change",
                f"It reads {shown}: a standing guard is checked again when no one is changing "
                "the record, so it reads the record and the records referring to it, not "
                "who's acting, the change or its signatures.",
                source,
                (*at, "check"),
                hint="Put what it reads of the change in a guard of its own, without `standing`.",
            )

    # Expressions.

    def list_codes(
        self, expression: str, fields: Mapping[str, Field], source: Document, path: Path
    ) -> None:
        """Warns where a condition reads a lab list option's code: a curator supersedes a
        wrong code, and records then name the new one, so a rule or guard comparing the
        old one stops applying to them without anyone being told (ADR 0270)."""
        bare = _CEL_STRING.sub('""', expression)
        for name in dict.fromkeys(m[1] for m in _LIST_CODE.finditer(bare)):
            f = fields.get(name)
            if f is None or f.type != "ref":
                continue
            lists = [t for t in f.to if (found := self.s.types.get(t)) and found.is_lab_list]
            if not lists:
                continue
            self.add(
                "list-code-in-expression",
                f"It reads `{name}.code`, an option of the lab list `{lists[0]}`, which its "
                "curators keep: an option they supersede gives records a new code, and "
                "this stops applying to them.",
                source,
                path,
                severity=Severity.WARNING,
                hint="A value a rule or guard reads should be the plugin's: make it an `enum` "
                "field. Reading an option's other facts is fine.",
            )

    def expressions(
        self,
        variables: Mapping[str, Any],
        asked: Sequence[tuple[Any, str, str, Path]],
        source: Document,
        *,
        fixed: tuple[EntityType, Mapping[str, Any]] | None = None,
        read: dict[Any, dict[str, set[str]]] | None = None,
    ) -> dict[Any, tuple[str, ...]]:
        """Type-checks each (key, source, kind, path), reporting those that don't; returns
        the record's fields each key's expressions read, and each (key, "check")'s own.
        ``fixed``: the type, and its variables without the facts of the lab lists it refers
        to that their curators can change. A condition that reads one is refused. ``read``:
        filled in with each key's variables its valid expressions read, and what of each."""
        if not asked:
            return {}
        try:
            checked = type_check(variables, [(e, k) for _, e, k, _ in asked])
        except wasm.UnavailableError as error:
            if not self.reported:
                self.reported = True
                self.add(
                    "expressions-unchecked",
                    f"Rules and guards can't be checked without iki-wasm: {error}",
                    source,
                    (),
                    hint="Build it with scripts/build-wasm.sh, or install iki-spec from a "
                    "release, which includes it.",
                )
            return {}
        if fixed is not None:
            self.curated_reads(fixed, asked, checked, source)
        out: dict[Any, set[str]] = {}
        for (key, _, kind, path), result in zip(asked, checked, strict=True):
            if not result.valid:
                where = {CONDITION: "doesn't work", MESSAGE: "has an expression that doesn't work"}
                at = (
                    f" (line {result.line}, column {result.column})"
                    if result.line is not None and result.column is not None
                    else ""
                )
                self.add(
                    "invalid-expression",
                    f"It {where[kind]}{at}: {result.error}",
                    source,
                    path,
                    hint=result.hint,
                )
                continue
            reads = result.of("record")
            out.setdefault(key, set()).update(reads)
            if read is not None:
                into = read.setdefault(key, {})
                for variable, selected in (result.reads or {}).items():
                    into.setdefault(variable, set()).update(selected)
            if path and path[-1] == "check":
                out.setdefault((key, "check"), set()).update(reads)
        return {k: tuple(sorted(v)) for k, v in out.items()}

    def curated_reads(
        self,
        fixed: tuple[EntityType, Mapping[str, Any]],
        asked: Sequence[tuple[Any, str, str, Path]],
        checked: Sequence[Checked],
        source: Document,
    ) -> None:
        """Refuses a condition that reads a fact a lab list's curators can change: what a
        state, guard or rule reads is the plugin's (ADR 0270), so it's fixed once the option
        is added (ADR 0143). A message may show one, as it says what's wrong."""
        entity_type, variables = fixed
        curated = self.curated(entity_type)
        if not curated:
            return
        conditions = [
            (each, result)
            for each, result in zip(asked, checked, strict=True)
            if each[2] == CONDITION and result.valid
        ]
        if not conditions:
            return
        again = type_check(variables, [(e, k) for (_, e, k, _), _ in conditions])
        for ((_, expression, _, path), _), result in zip(conditions, again, strict=True):
            if result.valid:
                continue
            named = [c for c in curated if c.split(".", 1)[1] in expression] or curated
            shown = ", ".join(f"`{c}`" for c in named)
            self.add(
                "reads-curated-fact",
                f"It reads {shown}, which the list's curators can change: what a rule or "
                "guard reads is the plugin's (ADR 0270).",
                source,
                path,
                hint="Declare the fact `immutable: true`, so it's fixed once an option is "
                "added and a wrong one is superseded (ADR 0143).",
            )


def role_names(roles: Iterable[str], plugin: str) -> list[str]:
    """Every name ``roles`` (qualified) can be written as in a plugin's guards: each one
    in full, and the plugin's own by their short names too."""
    out: set[str] = set()
    for role in roles:
        full = lab_role_name(role, plugin)
        out.add(full)
        owner, _, short = full.rpartition(".")
        if owner == plugin:
            out.add(short)
    return sorted(out)

"""Field groups (ADR 0313): fields and rules several types or rows have, expanded into each.

A plugin declares a group as ``kind: FieldGroup`` in ``groups/``, and a type, a list's row or
another group names it under ``includes:``. When a plugin is read, each include is expanded:
the group's fields become the including type's own, columns of its table, before its own
fields and under the group's names, each recording the group that declares it
(``Field.group``); its rules become the type's; and the type records every group its fields
come from, with the version it was built with (``EntityType.includes``). What the build and
the server read is the expanded type, as what they read of a lab list is the list's fields
added to its own (ADR 0295).

An include narrows what the type takes of a group's fields as a subtype's ``refines`` narrows
its parent's (ADR 0283), and may make them immutable, or computed by the type's actions.
:func:`expand` reports what it can tell from the declarations alone. What needs the other
types, such as whether a narrowed reference's types are within the group's, is checked with
the rest of the plugin, from the :class:`Narrowing` each include records.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from iki_spec import effective, schemas
from iki_spec.model import (
    Field,
    FieldGroup,
    Refinement,
    Rule,
    entered_unit_field,
    qualify,
    with_entered_units,
)
from iki_spec.problems import Path
from iki_spec.rules import read as read_rules
from iki_spec.yamlsource import Document

__all__ = ["DIRECTORY", "Expanded", "Index", "Narrowing"]

#: Where a plugin's groups are.
DIRECTORY = "groups"

#: What a row's fields can't be or have (``field/v1#/$defs/cell``): a group a row includes
#: has only fields a row can.
ROW_KINDS_REFUSED = frozenset({"list", "json", "state"})
_ROW_FLAGS = ("immutable", "computed", "indexed", "unique", "registry", "assignment")

#: Reports a problem: its code, message, document and path, and a hint.
Report = Callable[..., None]


@dataclass(frozen=True)
class Narrowing:
    """An include's refinement of one of its group's fields, for the checks that need the
    plugin's types: the field as the group has it, what's asked of it, and where."""

    above: Field
    refinement: Refinement
    source: Document
    path: Path


@dataclass
class Expanded:
    """What an ``includes:`` gives: the fields, in order, each with its group, the rules,
    and every group they come from, with its version."""

    fields: dict[str, Field] = field(default_factory=dict)
    rules: dict[str, Rule] = field(default_factory=dict)
    includes: dict[str, int] = field(default_factory=dict)


@dataclass
class _Declared:
    plugin: str
    document: Document
    report: Report


class Index:
    """Every field group the plugins being read declare, by qualified name, each built (its
    includes expanded) the first time it's asked for."""

    def __init__(self) -> None:
        self._declared: dict[str, _Declared] = {}
        self._built: dict[str, FieldGroup | None] = {}
        #: The groups each plugin's types, rows and groups name, by the plugin: the ones of
        #: other plugins its dependencies pin (ADR 0313).
        self.named: dict[str, dict[str, tuple[Document, Path]]] = {}
        #: Each plugin's narrowings, checked with its other declarations.
        self.narrowings: dict[str, list[Narrowing]] = {}

    def declare(self, plugin: str, document: Document, report: Report) -> None:
        """Adds a group's manifest: one whose schema checks passed."""
        name = qualify(document.data["name"], plugin)
        if name in self._declared:
            first = self._declared[name].document
            report(
                "duplicate-group",
                f"`{document.data['name']}` is defined twice "
                f"(first in {first.file}, line {first.start.line}).",
                document,
                ("name",),
            )
            return
        self._declared[name] = _Declared(plugin, document, report)

    def of(self, plugin: str) -> dict[str, FieldGroup]:
        """The groups ``plugin`` declares that could be built, by qualified name."""
        out = {}
        for name, declared in self._declared.items():
            if declared.plugin == plugin and (group := self.group(name)) is not None:
                out[name] = group
        return out

    def sources(self, plugin: str) -> dict[str, Document]:
        return {n: d.document for n, d in self._declared.items() if d.plugin == plugin}

    def version(self, name: str) -> int | None:
        declared = self._declared.get(name)
        return declared.document.data["schema_version"] if declared is not None else None

    def group(self, name: str, stack: Sequence[str] = ()) -> FieldGroup | None:
        """The group ``name``, built; None if no plugin being read declares it, or its own
        includes go round in a circle."""
        if name in self._built:
            return self._built[name]
        declared = self._declared.get(name)
        if declared is None:
            return None
        body, plugin, document, report = (
            declared.document.data,
            declared.plugin,
            declared.document,
            declared.report,
        )
        own = with_entered_units(
            {
                n: Field.from_manifest(n, spec, plugin=plugin)
                for n, spec in (body.get("fields") or {}).items()
            }
        )
        own = self.rows(plugin, own, body.get("fields") or {}, document, ("fields",), report)
        included = self.expand(
            plugin,
            body.get("includes"),
            document,
            ("includes",),
            report,
            stack=(*stack, name),
        )
        if included is None:
            self._built[name] = None
            return None
        fields = dict(included.fields)
        for n, f in own.items():
            if n in fields:
                report(
                    "include-collision",
                    f"`{n}` is already a field of `{fields[n].group}`, which this group includes.",
                    document,
                    ("fields", n),
                    key=True,
                    hint="Rename it, or use the included group's field.",
                )
                continue
            fields[n] = dataclasses.replace(f, group=name)
        rules = dict(included.rules)
        for n, rule in read_rules(body.get("rules"), plugin).items():
            if n in rules:
                report(
                    "include-collision",
                    f"`{n}` is already a rule of a group this group includes.",
                    document,
                    ("rules", n),
                    key=True,
                    hint="Give this rule another name.",
                )
                continue
            rules[n] = rule
        built = FieldGroup(
            plugin=plugin,
            name=body["name"],
            schema_version=body["schema_version"],
            label=body.get("label") or _words(body["name"]),
            description=body.get("description"),
            fields=fields,
            rules=rules,
            includes={**included.includes, name: body["schema_version"]},
            file=document.file,
            annotations=dict(body.get("annotations") or {}),
        )
        self._built[name] = built
        return built

    def expand(
        self,
        plugin: str,
        includes: Any,  # noqa: ANN401 - manifest data, checked by its schema
        source: Document,
        path: Path,
        report: Report,
        *,
        row: bool = False,
        stack: Sequence[str] = (),
    ) -> Expanded | None:
        """The fields, rules and groups an ``includes:`` list gives the type, row or group
        declared in ``source`` by ``plugin``. None for a group that includes itself."""
        out = Expanded()
        if not isinstance(includes, list):
            return out
        for index, entry in enumerate(includes):
            at: Path = (*path, index)
            spec = {"group": entry} if isinstance(entry, str) else entry
            if not isinstance(spec, dict) or not isinstance(spec.get("group"), str):
                continue
            name = qualify(spec["group"], plugin)
            self.named.setdefault(plugin, {}).setdefault(name, (source, at))
            if name in stack:
                report(
                    "include-cycle",
                    "These groups include each other in a circle: "
                    + " → ".join(f"`{n}`" for n in [*stack[stack.index(name) :], name])
                    + ".",
                    source,
                    at,
                )
                return None
            group = self.group(name, stack)
            if group is None:
                if name not in self._declared:
                    owner = name.rsplit(".", 1)[0]
                    report(
                        "unknown-group",
                        f"There's no field group `{name}`"
                        + (" in this plugin." if owner == plugin else f" in {owner}."),
                        source,
                        at if isinstance(entry, str) else (*at, "group"),
                        hint="Declare it as a `kind: FieldGroup` in groups/"
                        if owner == plugin
                        else f"Pass the {owner} plugin's directory with `--with`, or check "
                        "its groups/ for the name.",
                    )
                continue
            if row and group.rules:
                report(
                    "group-rules-in-row",
                    f"`{name}` has rules, and a row has none: a row can include only a group "
                    "without rules.",
                    source,
                    at,
                    hint="Include it in the type instead, or move its rules to the type.",
                )
                continue
            fields = self._taken(plugin, group, spec, source, at, report, row=row)
            for n, f in fields.items():
                if n in out.fields:
                    report(
                        "include-collision",
                        f"`{n}` is a field of both `{out.fields[n].group}` and `{f.group}`.",
                        source,
                        at,
                        hint="Include only one of them, or declare the other's fields here.",
                    )
                    continue
                out.fields[n] = f
            for n, rule in group.rules.items():
                if n in out.rules:
                    report(
                        "include-collision",
                        f"`{n}` is a rule of two groups included here.",
                        source,
                        at,
                    )
                    continue
                out.rules[n] = rule
            out.includes.update(group.includes)
        return out

    def _taken(
        self,
        plugin: str,
        group: FieldGroup,
        spec: Mapping[str, Any],
        source: Document,
        at: Path,
        report: Report,
        *,
        row: bool,
    ) -> dict[str, Field]:
        """The group's fields, as ``plugin``'s include takes them."""
        fields = dict(group.fields)
        for flag in ("immutable", "computed"):
            chosen = spec.get(flag)
            if chosen is None:
                continue
            if row:
                report(
                    "include-row-flag",
                    f"A row's fields can't be `{flag}`: the record's are, as a whole.",
                    source,
                    (*at, flag),
                    key=True,
                    hint=f"Make the list of rows `{flag}` instead.",
                )
                continue
            names = list(fields) if chosen is True else [n for n in chosen if isinstance(n, str)]
            for i, n in enumerate(names):
                f = fields.get(n)
                if f is None:
                    report(
                        "include-unknown-field",
                        f"`{group.qualified_name}` has no field `{n}`.",
                        source,
                        (*at, flag, i),
                        hint=_did_you_mean(n, list(fields)),
                    )
                    continue
                if flag == "immutable":
                    fields[n] = dataclasses.replace(f, immutable=True)
                    # Its entered unit is as immutable as it is (ADR 0316).
                    made = entered_unit_field(f)
                    if made is not None and made in fields:
                        fields[made] = dataclasses.replace(fields[made], immutable=True)
                elif f.cel is None:
                    # Set by the type's actions, so nobody gives it at create.
                    fields[n] = dataclasses.replace(f, computed=True, required=False)
        refines = spec.get("refines")
        for n, body in (refines or {}).items() if isinstance(refines, dict) else ():
            if not isinstance(body, dict):
                continue
            where: Path = (*at, "refines", n)
            f = fields.get(n)
            if f is None:
                report(
                    "include-unknown-field",
                    f"`{group.qualified_name}` has no field `{n}`.",
                    source,
                    where,
                    key=True,
                    hint=_did_you_mean(n, list(fields)),
                )
                continue
            # Its names are the including plugin's, as in its own `refines`.
            refinement = Refinement.from_manifest(body, plugin=plugin)
            self.narrowings.setdefault(plugin, []).append(Narrowing(f, refinement, source, where))
            narrowed = effective.narrowed(f, refinement)
            shown: dict[str, Any] = {}
            if isinstance(body.get("label"), str):
                shown["label"] = body["label"]
            if isinstance(body.get("description"), str):
                shown["description"] = body["description"]
            if body.get("indexed") is True:
                if row:
                    report(
                        "include-row-flag",
                        "A row's fields aren't indexed: its type's search reads the list.",
                        source,
                        (*where, "indexed"),
                        key=True,
                    )
                else:
                    shown["indexed"] = True
            fields[n] = dataclasses.replace(narrowed, **shown) if shown else narrowed
        if row:
            for n, f in fields.items():
                wrong = [flag for flag in _ROW_FLAGS if getattr(f, flag)]
                if f.type in ROW_KINDS_REFUSED or f.items is not None:
                    wrong.insert(0, f"a {f.type}")
                if wrong:
                    report(
                        "group-not-a-row",
                        f"A row's fields can't be what `{group.qualified_name}`'s `{n}` is: "
                        + ", ".join(f"`{w}`" if not w.startswith("a ") else w for w in wrong)
                        + ".",
                        source,
                        at,
                        hint="Include it in the type instead, or give the row its own field.",
                    )
        return fields

    def rows(
        self,
        plugin: str,
        fields: dict[str, Field],
        raw: Mapping[str, Any],
        source: Document,
        path: Path,
        report: Report,
    ) -> dict[str, Field]:
        """``fields`` with each list of rows that includes groups given their fields."""
        out = dict(fields)
        for name, f in fields.items():
            spec = raw.get(name)
            items = spec.get("items") if isinstance(spec, dict) else None
            if f.items is None or not isinstance(items, dict) or not items.get("includes"):
                continue
            at: Path = (*path, name, "items", "includes")
            included = self.expand(plugin, items["includes"], source, at, report, row=True)
            if included is None:
                continue
            cells = dict(included.fields)
            for n, cell in f.items.fields.items():
                if n in cells:
                    report(
                        "include-collision",
                        f"`{n}` is already a field of `{cells[n].group}`, which these rows "
                        "include.",
                        source,
                        (*path, name, "items", "fields", n),
                        key=True,
                        hint="Rename it, or use the included group's field.",
                    )
                    continue
                cells[n] = cell
            out[name] = dataclasses.replace(f, items=dataclasses.replace(f.items, fields=cells))
        return out


def _words(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)


def _did_you_mean(name: str, options: list[str]) -> str | None:
    return schemas._did_you_mean(name, options)

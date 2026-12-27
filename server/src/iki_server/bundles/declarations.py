"""``types.ndjson`` (ADR 0415): what a bundle's values mean, from the bundle alone.

A bundle carries each record's values as its history keeps them: a quantity as a number in
its canonical unit, an enum or a state by its code, a reference or a file by its ID. Its
``types.ndjson`` says what those are, with one line for each type its records and registry
entries are of, as the exporting deployment's compiled declarations have it:

- ``tables``: each table its history names (``table`` in ``entity-history.ndjson``), with
  every field the table has had, removed ones included, since history keeps them;
- each field by its path (``model.field_paths``): ``concentration``, ``masses[]`` for a list's
  items, ``assignments[].concentration`` for a list of rows' cell (ADR 0137);
- its ``kind`` (its declared ``type``) and ``label``; a quantity's ``unit``, which its values
  are in, and the units it may be entered in; a reference's targets and a file's media types;
  an enum's codes with their labels; a state field's states, with who may set each, what
  signatures and reason it needs, what it locks, where an edit or a correction returns it;
  a ``json`` field's JSON Schema; and whether it was removed.

Every value line is described by these, however old: plugins' migrations rewrite kept history
into the type's current names and units (ADR 0148), and removed fields stay declared. Its
lines are bounded: one per type, of its fields only, never a plugin's whole manifest.

A plugin's logic never comes from a bundle: this is what the values mean, to be read. An
import checks the bundle's types against its own declarations (``imports``), not this.

No Django: :func:`describe` and :func:`shown` run wherever ``iki`` does, so a reader shows a
value with its label and unit from the bundle alone.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from iki_spec import titles
from iki_spec.model import EntityType, Field, State, field_paths

#: The member, and its counted name in ``bundle.json``.
MEMBER = "types.ndjson"


def describe(
    entity_type: EntityType, tables: Iterable[tuple[str, Mapping[str, Field]]]
) -> dict[str, Any]:
    """The line of ``types.ndjson`` describing ``entity_type``: each of ``tables``, by the
    name its history gives it, with each field it has had."""
    return {
        "type": entity_type.qualified_name,
        "plugin": entity_type.plugin,
        "label": entity_type.label,
        "schema_version": entity_type.schema_version,
        **({"extends": entity_type.extends} if entity_type.extends else {}),
        "tables": [
            {"table": name, "fields": [_field(path, f) for path, f in field_paths(fields)]}
            for name, fields in tables
        ],
    }


def _field(path: str, f: Field) -> dict[str, Any]:
    """A field as a reader needs it, each part left out at its default."""
    out: dict[str, Any] = {"path": path, "kind": f.type}
    if not path.endswith("[]"):  # a list's items are read by the list's label
        out["label"] = f.label
        if f.description:
            out["description"] = f.description
    if f.removed:
        out["removed"] = True
    if f.type == "quantity" and f.unit:
        out["unit"] = f.unit
        if f.display_unit:
            out["display_unit"] = f.display_unit
        if f.units:
            out["entered_in"] = list(f.units)
    if f.format:
        out["format"] = f.format
    if f.to:
        out["to"] = list(f.to)
    if f.media_types:
        out["media_types"] = list(f.media_types)
    if f.type == "enum" and f.values:
        out["values"] = [{"code": v, "label": titles.value_label(f, v)} for v in f.values]
    if f.type == "state":
        if f.initial:
            out["initial"] = f.initial
        if f.procedure:
            # Its states are its records' pinned review procedure's (procedures.ndjson).
            out["procedure"] = True
        out["states"] = [_state(s) for s in f.states.values()]
    if f.type == "json" and f.schema is not None:
        out["schema"] = f.schema
    if f.cel is not None:
        out["computed"] = f.cel
    elif f.computed:
        out["computed"] = True
    return out


def _state(s: State) -> dict[str, Any]:
    """A state, with what moves a record into it: someone with one of ``set_by``, from any
    other state, giving its ``signatures`` and ``reason``; an edit returning a record in
    another to it (``on_edit``) or a correction (``returns``)."""
    out: dict[str, Any] = {"code": s.name, "label": s.label}
    if s.description:
        out["description"] = s.description
    if s.removed:
        out["removed"] = True
        if s.moved_to:
            out["moved_to"] = s.moved_to
    if s.set_by:
        out["set_by"] = list(s.set_by)
    if s.signatures:
        out["signatures"] = [
            {"meaning": w.meaning, **({"label": w.label} if w.label else {})} for w in s.signatures
        ]
    if s.reason:
        out["reason"] = s.reason
    if s.locks:
        out["locks"] = True
    if s.holds_amount:
        out["holds_amount"] = True
    if s.on_edit:
        out["on_edit"] = s.on_edit
    if s.returns is not None:
        out["returns"] = s.returns.to
    return out


@dataclass(frozen=True)
class Shown:
    """One value of a record, as its type's line in ``types.ndjson`` says to read it."""

    #: Where it is in the record's values: ``concentration``, ``masses[0]``,
    #: ``assignments[2].concentration``.
    path: str
    #: Its field's label, a list of rows' cell after its list's: ``Well assignments:
    #: Concentration``.
    label: str
    value: Any
    #: The UCUM unit a quantity is in; None for any other value.
    unit: str | None = None
    #: The label of the code an enum or a state holds; None for any other value.
    means: str | None = None


def shown(description: Mapping[str, Any], values: Mapping[str, Any]) -> Iterator[Shown]:
    """Each of ``values``, a record's values as its history keeps them (each table's at
    the revision), as ``description``, its type's line, says to read it: a list's items,
    and a list of rows' cells, one at a time. A value with no field there reads by name."""
    fields = {f["path"]: f for t in description["tables"] for f in t["fields"]}
    for name, value in values.items():
        yield from _shown(fields, name, name, fields.get(name, {}).get("label", name), value)


def _shown(
    fields: Mapping[str, Mapping[str, Any]],
    path: str,
    where: str,
    label: str,
    value: Any,  # noqa: ANN401 - JSON
) -> Iterator[Shown]:
    f = fields.get(path)
    if f is not None and f["kind"] == "list" and isinstance(value, list):
        item = fields.get(f"{path}[]") or {}
        for i, each in enumerate(value):
            if item.get("kind") == "row" and isinstance(each, dict):
                for cell, v in each.items():
                    at = f"{path}[].{cell}"
                    said = (fields.get(at) or {}).get("label", cell)
                    yield from _shown(fields, at, f"{where}[{i}].{cell}", f"{label}: {said}", v)
            else:
                yield from _shown(fields, f"{path}[]", f"{where}[{i}]", label, each)
        return
    f = f or {}
    codes = {c["code"]: c["label"] for c in (f.get("values") or f.get("states") or ())}
    yield Shown(
        path=where,
        label=label,
        value=value,
        unit=f.get("unit"),
        means=codes.get(value) if isinstance(value, str) else None,
    )

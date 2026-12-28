"""Each entity type's values as a JSON Schema (2020-12), for clients and forms.

The schema describes the ``values`` object the API returns and accepts:

- ``required`` lists what a new entity needs. An edit sends only the fields
  it changes.
- ``readOnly`` marks computed fields, which only actions set, and state
  fields (``x-iki-state``, ADR 0125), which are set on their own.
- ``x-iki-immutable`` marks fields that can be set once.
- Quantities are numbers in ``x-iki-unit`` (UCUM). An input may instead be
  ``{"value": …, "unit": …}`` in any convertible unit.
- References are entity IDs, of one of the types ``x-iki-ref`` lists (ADR 0136) or
  one of their subtypes.
- People are user IDs (``x-iki-person``), and take an email address too; only
  someone in the record's project, holding ``x-iki-role`` if it's given, can be
  named (ADR 0122).
- Files are file IDs (upload or register the file first), of
  ``x-iki-media-types`` and at most ``x-iki-max-size`` bytes.

The server checks every value itself, so the schema helps clients but
doesn't have to be complete.
"""

from __future__ import annotations

from typing import Any

from iki_server.entities import registry
from iki_server.entities.values import shape
from iki_spec.model import FORMATS, Field, entered_unit_field

DIALECT = "https://json-schema.org/draft/2020-12/schema"


def for_type(qualified: str) -> dict[str, Any]:
    form = shape(qualified)
    entity_type = form.entity_type
    fields = form.fields()
    out: dict[str, Any] = {
        "$schema": DIALECT,
        "title": entity_type.label or entity_type.name,
        "type": "object",
        "properties": {name: field_schema(f) for name, f in fields.items()},
        "required": [n for n, f in fields.items() if f.required and not f.computed],
        "additionalProperties": False,
    }
    if entity_type.description:
        out["description"] = entity_type.description
    return out


def for_params(title: str, params: dict[str, Field]) -> dict[str, Any]:
    """An action's params, as one JSON object: the shape of a run's `params`."""
    return {
        "$schema": DIALECT,
        "title": title,
        "type": "object",
        "properties": {name: field_schema(f) for name, f in params.items()},
        "required": [n for n, f in params.items() if f.required and not f.has_default],
        "additionalProperties": False,
    }


def field_schema(f: Field) -> dict[str, Any]:
    schema = _value(f)
    if not f.required and f.type != "state":
        schema = {"anyOf": [schema, {"type": "null"}]}
    schema["title"] = f.label
    if f.description:
        schema["description"] = f.description
    if f.computed or f.type == "state":
        schema["readOnly"] = True
    if f.immutable:
        schema["x-iki-immutable"] = True
    if f.has_default:
        schema["default"] = f.default
    return schema


def _value(f: Field) -> dict[str, Any]:
    kind = f.type
    if kind in ("string", "text"):
        out: dict[str, Any] = {"type": "string", "minLength": 1 if f.min_length is None else 0}
        if f.min_length:
            out["minLength"] = f.min_length
        if f.max_length is not None:
            out["maxLength"] = f.max_length
        patterns = [FORMATS[f.format]] if f.format else []
        if f.pattern:
            patterns.append(f.pattern)
        if kind == "string":
            patterns.append(r"^[^\r\n]*$")
        if len(patterns) == 1:
            out["pattern"] = patterns[0]
        elif patterns:
            out["allOf"] = [{"pattern": p} for p in patterns]
        if f.format:
            out["x-iki-format"] = f.format
        if f.pattern_help:
            out["x-iki-pattern-help"] = f.pattern_help
        return out
    if kind in ("int", "float", "quantity"):
        out = {"type": "integer" if kind == "int" else "number"}
        if f.min is not None:
            out["minimum"] = f.min
        if f.max is not None:
            out["maximum"] = f.max
        if kind == "quantity":
            out["x-iki-unit"] = f.unit
            if f.display_unit:
                out["x-iki-display-unit"] = f.display_unit
            if f.units:
                # Given as {"value": …, "unit": …} in one of these, kept in x-iki-unit
                # beside the unit it was entered in (ADR 0316).
                out["x-iki-units"] = list(f.units)
                out["x-iki-entered-unit-field"] = entered_unit_field(f)
            if not f.computed:
                # Bounds apply in the canonical unit, after conversion on the server.
                unit: dict[str, Any] = {"type": "string", "minLength": 1}
                if f.units:
                    unit["enum"] = list(f.units)
                return {
                    "anyOf": [
                        out,
                        {
                            "type": "object",
                            "properties": {"value": {"type": "number"}, "unit": unit},
                            "required": ["value", "unit"],
                            "additionalProperties": False,
                        },
                    ]
                }
        return out
    if kind == "bool":
        return {"type": "boolean"}
    if kind == "enum":
        enum: dict[str, Any] = {"type": "string", "enum": list(f.values)}
        if f.format == "ucum":
            enum["x-iki-format"] = "ucum"
        return enum
    if kind == "state":
        # Set on its own, by its states' lab roles (ADR 0125): never with other values.
        return {"type": "string", "enum": list(f.live_states), "x-iki-state": True}
    if kind == "date":
        return {"type": "string", "format": "date"}
    if kind == "datetime":
        return {"type": "string", "format": "date-time"}
    if kind == "ref":
        # Any one of its types, or their subtypes (ADR 0136).
        return {"type": "string", "format": "uuid", "x-iki-ref": list(f.to)}
    if kind == "person":
        person: dict[str, Any] = {"type": "string", "x-iki-person": True}
        if f.role is not None:
            person["x-iki-role"] = f.role
        return person
    if kind == "file":
        out = {"type": "string", "format": "uuid", "x-iki-file": True}
        if f.media_types:
            out["x-iki-media-types"] = list(registry.file_formats().expand(f.media_types))
        if f.max_size is not None:
            out["x-iki-max-size"] = f.max_size
        return out
    if kind == "row":
        # A list's row (ADR 0137): an object of its fields; roles are checked on save.
        return {
            "type": "object",
            "properties": {n: field_schema(cell) for n, cell in f.fields.items()},
            "required": [n for n, c in f.fields.items() if c.required and not c.has_default],
            "additionalProperties": False,
            **({"x-iki-role-field": f.by} if f.by else {}),
        }
    if kind == "list":
        assert f.items is not None  # noqa: S101 - lists always have items
        out = {"type": "array", "items": _value(f.items)}
        if f.min_items is not None:
            out["minItems"] = f.min_items
        if f.max_items is not None:
            out["maxItems"] = f.max_items
        return out
    # json
    return dict(f.schema) if f.schema is not None else {}

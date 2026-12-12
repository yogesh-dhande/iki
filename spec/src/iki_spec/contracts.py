"""Compare the values accepted by record fields and action parameters (ADRs 0095, 0385)."""

from dataclasses import fields
from typing import Any

from iki_spec.model import Field

# Presentation, indexing and the origin of a field don't change what it can hold.
_SHOWN = frozenset(
    {
        "label",
        "description",
        "display_unit",
        "value_labels",
        "pattern_help",
        "link",
        "indexed",
        "group",
        "made_by",
    }
)


def field_contract(field: Field) -> dict[str, Any]:
    """Keep constraints at every depth, including list items and named object fields."""
    contract = {
        attr.name: getattr(field, attr.name) for attr in fields(field) if attr.name not in _SHOWN
    }
    if field.items is not None:
        contract["items"] = field_contract(field.items)
    if field.fields:
        contract["fields"] = {key: field_contract(cell) for key, cell in field.fields.items()}
    return contract

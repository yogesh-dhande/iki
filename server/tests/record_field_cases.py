"""The values used to exercise each storage shape of an installed record."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

TYPE = "acme/protein.FieldValues"
WHEN = "2026-11-01T01:15:32.123456-07:00"
WHEN_UTC = "2026-11-01T08:15:32.123456Z"
DECIMAL = "1234567890123456789012345678.123456789012"


@dataclass(frozen=True)
class Case:
    given: Any
    read: Any
    cell: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


# Reference values are resolved against the records, files and people in the test project.
SCALARS = {
    "string": Case("Échantillon №7", "Échantillon №7", "Échantillon №7"),
    "text": Case("β sheet\n測定 e\u0301", "β sheet\n測定 e\u0301", "β sheet\n測定 e\u0301"),
    "int": Case(9223372036854775807, 9223372036854775807, "9223372036854775807"),
    "float": Case(1.2345678901234567, 1.2345678901234567, "1.2345678901234567"),
    "bool": Case(False, False, "no"),
    "enum": Case("pending", "pending", "pending", {"values": ["pending", "done"]}),
    "date": Case("2028-02-29", "2028-02-29", "2028-02-29"),
    "datetime": Case(WHEN, WHEN_UTC, WHEN),
    "quantity": Case({"value": 1.25, "unit": "mg"}, 1250.0, "1.25 mg", {"unit": "ug"}),
    "file": Case("$file", "$file"),
    "ref": Case("$ref", "$ref", "$hrid", {"to": "FieldValues"}),
    "person": Case("$person", "$person", "$email"),
}

OTHER = {
    "json": Case(
        {"items": [None, False, 1.2345678901234567], "note": {"text": "溶液"}},
        {"items": [None, False, 1.2345678901234567], "note": {"text": "溶液"}},
    ),
    "state": Case(
        None,
        "new",
        options={
            "initial": "new",
            "states": {
                "new": {"label": "New", "description": "The record has just been created."},
                "checked": {
                    "label": "Checked",
                    "description": "Its values have been checked.",
                    "set_by": ["qa"],
                },
            },
        },
    ),
}


CELLS = {**SCALARS, "json": OTHER["json"]}


# Lists can hold each scalar. A row can hold each scalar or a JSON value in its own column.
def declarations() -> dict[str, Any]:
    scalars = {kind: {"type": kind, **case.options} for kind, case in SCALARS.items()}
    return {
        "name": {"type": "string", "required": True},
        **{f"value_{kind}": spec for kind, spec in scalars.items()},
        **{f"value_{kind}": {"type": kind, **case.options} for kind, case in OTHER.items()},
        "entered": {"type": "quantity", "unit": "ug", "units": ["ug", "mg"]},
        **{f"list_{kind}": {"type": "list", "items": spec} for kind, spec in scalars.items()},
        "rows": {
            "type": "list",
            "items": {
                "type": "row",
                "fields": {
                    "key": {"type": "string"},
                    **{f"cell_{k}": {"type": k, **case.options} for k, case in CELLS.items()},
                },
                "row_id": "key",
            },
        },
    }


def write_type(plugins: Path) -> None:
    document = {
        "apiVersion": "iki/v1",
        "kind": "EntityType",
        "name": "FieldValues",
        "label": "Field value record",
        "label_plural": "Field value records",
        "schema_version": 1,
        "hrid": {"prefix": "FLDV"},
        "amount": {"unit": "uL"},
        "fields": declarations(),
    }
    path = plugins / "protein" / "types" / "field_values.yaml"

    # A manifest has independent entries even where a scalar declaration is reused.
    class ManifestDumper(yaml.SafeDumper):
        def ignore_aliases(self, data: Any) -> bool:
            return True

    path.write_text(yaml.dump(document, Dumper=ManifestDumper, sort_keys=False))


def resolve(value: Any, context: Mapping[str, str]) -> Any:
    return context[value] if isinstance(value, str) and value.startswith("$") else value

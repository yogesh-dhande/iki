"""One API spelling for notebook documents, including entity values (ADR 0427).

Only typed references cross the boundary to signed revisions. Column names,
row labels, text and values belonging to plugins stay exactly as supplied.
"""

from typing import Any

from iki_server.api.problems import Problem
from iki_server.entities import notebooks, protocols, registry
from iki_server.entities.values import shape

_PINS = {notebooks.ORIGIN, notebooks.AMENDMENT, notebooks.TEMPLATE_ORIGIN, protocols.SOURCE}
_GROUP = "iki/core.NotebookDocument"
_PUBLIC = {
    "record_id": "entity_id",
    "record_revision": "entity_revision",
    "file_records": "file_entities",
}
_DOCUMENT = {value: key for key, value in _PUBLIC.items()}


def public_pin(pin: dict[str, Any]) -> dict[str, Any]:
    return {_PUBLIC.get(k, k): v for k, v in pin.items()}


def _refuse(old: str, new: str) -> None:
    raise Problem(
        422,
        "Some fields are invalid.",
        errors=[{"pointer": "#/values", "detail": f"Use {new} in place of {old}."}],
    )


def stored_pin(pin: dict[str, Any]) -> dict[str, Any]:
    for key in pin:
        if key in _PUBLIC:
            _refuse(key, _PUBLIC[key])
    return {_DOCUMENT.get(k, k): v for k, v in pin.items()}


def block(item: dict[str, Any], *, public: bool) -> dict[str, Any]:
    """Keep invalid shapes intact for the field validator."""

    reference = public_pin if public else stored_pin
    result = reference(item)
    if not public and item.get("kind") == "record":
        _refuse("record", "entity")
    if item.get("kind") == ("record" if public else "entity"):
        result["kind"] = "entity" if public else "record"
    files = "file_entities" if public else "file_records"
    if isinstance(result.get(files), list):
        result[files] = [reference(pin) if isinstance(pin, dict) else pin for pin in result[files]]
    table = item.get("working_table")
    if isinstance(table, dict) and isinstance(table.get("rows"), list):
        rows = []
        for row in table["rows"]:
            if not isinstance(row, dict):
                rows.append(row)
                continue
            converted = row.copy()
            for field in ("cells", "pins"):
                if isinstance(row.get(field), dict):
                    converted[field] = {
                        name: reference(value) if isinstance(value, dict) else value
                        for name, value in row[field].items()
                    }
            rows.append(converted)
        result["working_table"] = {**table, "rows": rows}
    return result


def _pin_field(type_name: str, name: str) -> bool:
    return name in _PINS and shape(type_name).part_of(name).name == notebooks.ENTRY


def value(type_name: str, name: str, data: Any, *, public: bool = True) -> Any:  # noqa: ANN401 - JSON
    if not isinstance(data, list):
        return data
    if name == notebooks.BODY and shape(type_name).part_of(name).fields[name].group == _GROUP:
        return [block(b, public=public) if isinstance(b, dict) else b for b in data]
    if _pin_field(type_name, name):
        convert = public_pin if public else stored_pin
        return [convert(pin) if isinstance(pin, dict) else pin for pin in data]
    return data


def stored_values(type_name: str, values: dict[str, Any]) -> dict[str, Any]:
    if not values.keys() & (_PINS | {notebooks.BODY}) or type_name not in registry.types():
        return values
    fields = shape(type_name).fields()
    return {
        name: value(type_name, name, v, public=False) if name in fields else v
        for name, v in values.items()
    }


def describe(type_name: str, fields: list[dict[str, Any]], schema: dict[str, Any]) -> None:
    """Use the same keys in the type's row fields and writable JSON Schema."""
    for field in fields:
        name = field["name"]
        if field["group"] == _GROUP or _pin_field(type_name, name):
            for cell in field["row"]["fields"]:
                cell["name"] = _PUBLIC.get(cell["name"], cell["name"])
                if cell["name"] == "kind":
                    cell["values"] = ["entity" if k == "record" else k for k in cell["values"]]
            schema["properties"][name] = _schema(schema["properties"][name])


def _schema(value: Any) -> Any:  # noqa: ANN401 - only the fixed NotebookDocument schema
    if isinstance(value, list):
        return [_schema(v) for v in value]
    if isinstance(value, dict):
        return {_PUBLIC.get(k, k): _schema(v) for k, v in value.items()}
    if isinstance(value, str):
        return "entity" if value == "record" else _PUBLIC.get(value, value)
    return value

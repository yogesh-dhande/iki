"""Results as pandas DataFrames: ``pip install 'ikisci[pandas]'``."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from iki.errors import IkiError

if TYPE_CHECKING:
    import pandas as pd

    from iki.schema import EntityTypeOut, FieldOut

__all__ = ["entities", "records", "runs"]

#: What every entity has, before its own fields.
_ENTITY_COLUMNS = ("type", "revision", "archived", "created_at", "updated_at", "id")
#: What plugins' rules caught (ADR 0127): the rules holding it for review, and those it
#: breaks that it was saved before, by name, as a search's `held` and `breaks` name them.
_CAUGHT_COLUMNS = (("held", "holds"), ("breaks", "breaches"))
_RUN_COLUMNS = (
    "action",
    "status",
    "project",
    "requested_by",
    "via",
    "reason",
    "tier",
    "created_at",
    "started_at",
    "finished_at",
    "id",
)
_TIMES = ("created_at", "updated_at", "started_at", "finished_at", "archived_at")


def _pandas() -> Any:  # noqa: ANN401 - the module
    try:
        import pandas as pd
    except ImportError:
        raise IkiError(
            "DataFrames need pandas: pip install 'ikisci[pandas]' (or pip install pandas)."
        ) from None
    return pd


def _dates(frame: pd.DataFrame, columns: Sequence[str] = _TIMES) -> pd.DataFrame:
    pd = _pandas()
    for column in columns:
        if column in frame.columns:
            frame[column] = pd.to_datetime(frame[column], utc=True, format="ISO8601")
    return frame


def _readable(
    value: object,
    field: FieldOut | None,
    refs: Mapping[str, Any],
) -> Any:  # noqa: ANN401 - a plugin field value
    """Read references only where the type declares one, including in rows."""
    if field is None:
        return value
    if field["type"] == "ref" and isinstance(value, str):
        return refs.get(value, {}).get("hrid", value)
    if field["type"] == "list" and isinstance(value, list):
        if field.get("items") == "ref":
            return [refs.get(v, {}).get("hrid", v) if isinstance(v, str) else v for v in value]
        if row := field.get("row"):
            cells = {f["name"]: f for f in row["fields"]}
            return [
                {k: _readable(v, cells.get(k), refs) for k, v in item.items()}
                if isinstance(item, Mapping)
                else item
                for item in value
            ]
    return value


def entities(
    items: Sequence[Mapping[str, Any]], describe: Callable[[str], EntityTypeOut]
) -> pd.DataFrame:
    """One row per entity, indexed by HRID: what every entity has, the rules holding it for
    review (``held``) and those it breaks (``breaks``), then its values, one column per
    field; a state field's are its states' names. References show the HRIDs of the
    entities they refer to."""
    pd = _pandas()
    rows = []
    types: dict[str, dict[str, FieldOut]] = {}
    for entity in items:
        refs = entity.get("refs") or {}
        name = entity["type"]
        if refs and name not in types:
            types[name] = {f["name"]: f for f in describe(name)["fields"]}
        fields = types.get(name, {})
        row: dict[str, Any] = {"hrid": entity["hrid"]}
        row.update({key: entity.get(key) for key in _ENTITY_COLUMNS})
        owner = entity.get("owner_project")
        row["project"] = owner.get("slug") if isinstance(owner, Mapping) else None
        for column, key in _CAUGHT_COLUMNS:
            row[column] = [r["rule"] for r in entity.get(key) or ()]
        for field, value in (entity.get("values") or {}).items():
            # A field named like a column above keeps both: the field gets a prefix.
            row[field if field not in row else f"values.{field}"] = _readable(
                value, fields.get(field), refs
            )
        rows.append(row)
    empty = ["hrid", *_ENTITY_COLUMNS, "project", *(c for c, _ in _CAUGHT_COLUMNS)]
    frame = pd.DataFrame(rows, columns=None if rows else empty)
    return _dates(frame, ("created_at", "updated_at")).set_index("hrid")


def runs(items: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """One row per run, indexed by HRID, with who asked for it and how it went."""
    pd = _pandas()
    rows = []
    for run in items:
        row: dict[str, Any] = {"hrid": run["hrid"]}
        row.update({key: run.get(key) for key in _RUN_COLUMNS})
        person = run.get("requested_by")
        row["requested_by"] = person.get("name") if isinstance(person, Mapping) else person
        row["inputs"] = [i.get("hrid") for i in run.get("inputs") or []]
        row.update({f"metrics.{k}": v for k, v in (run.get("metrics") or {}).items()})
        rows.append(row)
    frame = pd.DataFrame(rows, columns=None if rows else ["hrid", *_RUN_COLUMNS])
    return _dates(frame).set_index("hrid")


def walk(items: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """What a walk across the graph found (ADR 0123): one row each, by HRID, with its
    depth and the steps of its path, as ``field`` or ``kind`` and the HRID they reach."""
    pd = _pandas()
    rows = []
    for item in items:
        e = item["entity"]
        rows.append(
            {
                "hrid": e["hrid"],
                "title": e["title"],
                "type": e["type"],
                "project": (e.get("project") or {}).get("name"),
                "depth": item["depth"],
                "archived": e["archived"],
                "path": " ← ".join(
                    f"{s['field'] or s['kind']} {s['entity']['hrid']}" for s in item["path"]
                ),
                "id": e["id"],
            }
        )
    columns = ["hrid", "title", "type", "project", "depth", "archived", "path", "id"]
    return _dates(pd.DataFrame(rows, columns=columns)).set_index("hrid")


def records(items: Sequence[Any]) -> pd.DataFrame:
    """Anything else: nested objects become dotted columns."""
    pd = _pandas()
    return _dates(pd.json_normalize(list(items)))

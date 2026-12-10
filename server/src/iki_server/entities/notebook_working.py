"""Working tables use the notebook's draft, checkpoint and revision history."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from iki_server.entities import (
    access,
    notebook_library,
    notebook_references,
    notebooks,
    registry,
    services,
)
from iki_server.entities.values import RowProblem, RowProblems, shape
from iki_server.entities.working_math import (
    CalculationError,
    Formula,
    Quantity,
    WorkingProblemKind,
    check_grammar,
    unit,
)

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities.models import Entity
    from iki_server.org.models import Project

KINDS = frozenset({"working_table", "working_values"})
NUMERIC_FIELDS = frozenset({"int", "float", "quantity", "decimal"})
#: What a text cell can't hold: line breaks, tabs and other control characters.
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _is_text(column: Mapping[str, Any]) -> bool:
    """A column of labels, such as a fraction's name: text formulas can't use (ADR 0335)."""
    return column.get("type") == "text"


def _amount(value: Any, code: str | None) -> Quantity:  # noqa: ANN401 - JSON cell
    if type(value) not in (int, float, Decimal):
        raise CalculationError("Enter a number.", WorkingProblemKind.NEEDS_INPUT)
    return Quantity.of(value, unit(code))


def _row_problem(error: ValueError) -> RowProblem:
    kind = (
        error.kind if isinstance(error, CalculationError) else WorkingProblemKind.CALCULATION_FAULT
    )
    return RowProblem(str(error), kind)


def prepare(
    user: User,
    project: Project,
    type_name: str,
    body: list[dict[str, Any]],
    before: Sequence[dict[str, Any]] = (),
    *,
    checkpoint: bool = False,
    preview: bool = False,
) -> None:
    """Check unsaved input, or replace calculated results and pins at a checkpoint."""
    blocks = [(i, row) for i, row in enumerate(body) if row["kind"] in KINDS]
    if not blocks:
        return
    if not notebooks.is_entry(type_name) and not registry.is_a(
        type_name, notebook_library.TEMPLATE
    ):
        raise RowProblems(
            {
                str(i): ["Working tables belong to notebook entries and templates."]
                for i, _ in blocks
            }
        )
    errors: dict[str, list[str | RowProblem]] = {}
    names: dict[str, Quantity | None] = {}
    name_inputs: dict[str, None] = {}
    formula_inputs: dict[str, None] = {}
    for _, block in blocks:
        if block["kind"] == "working_values":
            name_inputs.update(dict.fromkeys(block["working_values"]))
        else:
            for column in block["working_table"]["columns"]:
                name_inputs[column["name"]] = None
                if (formula := column.get("formula")) is not None:
                    formula_inputs[formula] = None
    grammar = check_grammar(list(name_inputs), list(formula_inputs))
    name_issues = dict(zip(name_inputs, grammar["names"], strict=True))
    readings = dict(zip(formula_inputs, grammar["formulas"], strict=True))
    old_targets = _record_ids([(i, row) for i, row in enumerate(before) if row["kind"] in KINDS])
    ids = _record_ids(blocks)
    needed = ids if checkpoint or preview else ids - old_targets
    targets = (
        access.shareable_into(user, project).filter(pk__in=needed).select_related("entry").in_bulk()
        if needed
        else {}
    )
    pinned = list(targets.values()) if checkpoint or preview else []
    wanted = [
        (record, record.revision, notebook_references.entry_revision(record)) for record in pinned
    ]
    snapshots = {
        record.pk: values
        for (record, _, _), (values, _) in zip(
            wanted, services.values_and_entries_at(wanted), strict=True
        )
    }
    for i, row in blocks:
        if row["kind"] != "working_values":
            continue
        for name, given in row["working_values"].items():
            try:
                if issue := name_issues[name]:
                    raise CalculationError(issue, WorkingProblemKind.BAD_FORMULA)
                if name in names:
                    raise CalculationError("Each named value needs a unique name in the entry.")
                using = unit(given.get("unit"))
                names[name] = None if given["value"] is None else Quantity.of(given["value"], using)
            except ValueError as error:
                errors[f"{i}/working_values/{name}"] = [_row_problem(error)]

    for i, block in blocks:
        if block["kind"] != "working_table":
            continue
        path = f"{i}/working_table"
        table = block["working_table"]
        columns = {column["name"]: column for column in table["columns"]}
        formulas = {}
        try:
            if len(columns) != len(table["columns"]):
                raise CalculationError("Each column needs a unique name.")
            for key, column in columns.items():
                if issue := name_issues[key]:
                    raise CalculationError(issue, WorkingProblemKind.BAD_FORMULA)
                if not column["label"].strip() or "\x00" in column["label"]:
                    raise CalculationError("Each column needs a label.")
                if key in names:
                    raise CalculationError(f"Column {key} also names an entry value.")
                if _is_text(column) and (
                    column.get("unit") or column.get("formula") or column.get("planned")
                ):
                    raise CalculationError(
                        f"{column['label']} holds text: give it no unit, formula or planned column."
                    )
                unit(column.get("unit"))
                if (formula := column.get("formula")) is not None:
                    formulas[key] = Formula.from_reading(readings[formula])
                    for name in sorted(formulas[key].names()):
                        if name in columns and _is_text(columns[name]):
                            raise CalculationError(
                                f"{columns[name]['label']} holds text, which a formula can't "
                                f"calculate with. Use a number column in {column['label']}'s "
                                "formula.",
                                WorkingProblemKind.BAD_FORMULA,
                            )
                if planned := column.get("planned"):
                    if planned == key or planned not in columns:
                        raise CalculationError("Choose another column for the planned value.")
                    if _is_text(columns[planned]):
                        raise CalculationError(
                            "Choose a number column for the planned value: "
                            f"{columns[planned]['label']} holds text."
                        )
                    _amount(0, column.get("unit")).require_compatible(
                        _amount(0, columns[planned].get("unit"))
                    )
        except ValueError as error:
            errors[f"{path}/columns"] = [_row_problem(error)]
            continue
        seen = set()
        for row in table["rows"]:
            row_id = row["id"]
            row_path = f"{path}/rows/{row_id}"
            if row_id in seen:
                errors[row_path] = ["Each row needs a unique ID."]
                continue
            seen.add(row_id)
            row.pop("pins", None)
            row.pop("differences", None)
            cells = row["cells"]
            for key, value in cells.items():
                if key not in columns:
                    errors[f"{row_path}/{key}"] = ["No such column."]
                elif isinstance(value, str):
                    if not _is_text(columns[key]):
                        errors[f"{row_path}/{key}"] = ["Enter a number in this column."]
                    elif not value.strip() or CONTROL.search(value):
                        errors[f"{row_path}/{key}"] = ["Use one line of text."]
                elif _is_text(columns[key]) and type(value) in (int, float):
                    errors[f"{row_path}/{key}"] = ["Enter text in this column."]
                elif isinstance(value, dict):
                    pk = UUID(value["record_id"])
                    if key in formulas or columns[key].get("unit") or columns[key].get("planned"):
                        errors[f"{row_path}/{key}"] = ["Use a number in this column."]
                    elif pk in needed and (
                        pk not in targets or notebooks.is_entry(targets[pk].type)
                    ):
                        errors[f"{row_path}/{key}"] = ["Choose a record this project can use."]
                    elif checkpoint:
                        row.setdefault("pins", {})[key] = notebook_references.record_pin(
                            targets[pk]
                        )
            if not (checkpoint or preview):
                _differences(cells, columns, row, errors, row_path)
                continue
            _calculate_row(
                cells,
                columns,
                formulas,
                names,
                targets,
                snapshots,
                errors,
                row_path,
                row,
                preview=preview,
            )
    if errors:
        raise RowProblems(errors)


def _record_ids(blocks: Sequence[tuple[int, dict[str, Any]]]) -> set[UUID]:
    return {
        UUID(value["record_id"])
        for _, block in blocks
        if block["kind"] == "working_table"
        for row in block["working_table"]["rows"]
        for value in row["cells"].values()
        if isinstance(value, dict)
    }


def _calculate_row(
    cells: dict[str, Any],
    columns: Mapping[str, dict[str, Any]],
    formulas: Mapping[str, Formula],
    names: Mapping[str, Quantity | None],
    targets: Mapping[UUID, Entity],
    snapshots: Mapping[UUID, dict[str, Any]],
    errors: dict[str, list[str | RowProblem]],
    path: str,
    row: dict[str, Any],
    *,
    preview: bool,
) -> None:
    calculated: dict[str, Quantity] = {}
    active: set[str] = set()

    def resolve(name: str, field: str | None) -> Quantity:
        if field is not None:
            ref = cells.get(name)
            if name not in columns:
                raise CalculationError(f"Unknown column {name}.", WorkingProblemKind.BAD_FORMULA)
            if not isinstance(ref, dict):
                if _is_text(columns[name]) or not any(
                    columns[name].get(key) for key in ("unit", "formula", "planned")
                ):
                    raise CalculationError(
                        f"Choose a record for {columns[name]['label']}.",
                        WorkingProblemKind.NEEDS_INPUT,
                    )
                raise CalculationError(
                    f"Use a column that can hold a record for {name}.{field}.",
                    WorkingProblemKind.BAD_FORMULA,
                )
            pk = UUID(ref["record_id"])
            record = targets.get(pk)
            if record is None or notebooks.is_entry(record.type):
                raise CalculationError("Choose a record this project can use.")
            spec = shape(record.type).fields().get(field)
            if spec is None or spec.type not in NUMERIC_FIELDS:
                raise CalculationError(
                    f"{field} is not a numeric record field.", WorkingProblemKind.BAD_FORMULA
                )
            value = snapshots[pk].get(field)
            if value is None:
                raise CalculationError(
                    f"The referenced record has no value for {field}.",
                    WorkingProblemKind.MISSING_RECORD_VALUE,
                )
            if type(value) not in (int, float, Decimal):
                raise CalculationError(f"The referenced record’s {field} value is not a number.")
            return Quantity.of(value, unit(spec.unit))
        if name in names:
            value = names[name]
            if value is None:
                raise CalculationError(f"Enter a value for {name}.", WorkingProblemKind.NEEDS_INPUT)
            return value
        if name not in columns:
            raise CalculationError(f"Unknown name {name}.", WorkingProblemKind.BAD_FORMULA)
        if name not in formulas:
            if type(cells.get(name)) not in (int, float, Decimal):
                raise CalculationError(
                    f"Enter a number for {columns[name]['label']}.",
                    WorkingProblemKind.NEEDS_INPUT,
                )
            return _amount(cells.get(name), columns[name].get("unit"))
        if name in active:
            raise CalculationError(
                "Calculated columns cannot depend on each other in a cycle.",
                WorkingProblemKind.BAD_FORMULA,
            )
        if name not in calculated:
            active.add(name)
            try:
                calculated[name] = (
                    formulas[name].calculate(resolve).expressed(unit(columns[name].get("unit")))
                )
            finally:
                active.remove(name)
        return calculated[name]

    for key in formulas:
        try:
            result = resolve(key, None).in_unit(unit(columns[key].get("unit")))
            expected = cells.get(key)
            if not preview and (type(expected) not in (int, float) or expected != result):
                raise CalculationError(
                    f"The calculated value is {result:g}. Refresh the table before signing."
                )
            cells[key] = result
        except ValueError as error:
            errors[f"{path}/{key}"] = [_row_problem(error)]
    _differences(cells, columns, row, errors, path, lambda name: resolve(name, None))


def _differences(
    cells: dict[str, Any],
    columns: Mapping[str, dict[str, Any]],
    row: dict[str, Any],
    errors: dict[str, list[str | RowProblem]],
    path: str,
    resolved: Callable[[str], Quantity] | None = None,
) -> None:
    def amount(name: str) -> Quantity:
        if resolved is not None:
            return resolved(name)
        return _amount(cells.get(name), columns[name].get("unit"))

    for key, column in columns.items():
        if (planned := column.get("planned")) and (
            cells.get(key) is not None and cells.get(planned) is not None
        ):
            try:
                actual, plan = amount(key), amount(planned)
                actual.require_compatible(plan)
                delta = actual.with_base(actual.base - plan.base)
                row.setdefault("differences", {})[key] = delta.in_unit(unit(column.get("unit")))
            except ValueError as error:
                errors[f"{path}/{key}"] = [_row_problem(error)]

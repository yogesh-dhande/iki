"""Shared CEL variables and manifest validation for action launch checks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from iki_spec import effective, rules, wasm
from iki_spec.model import Action, Field, Input, LaunchCheck

if TYPE_CHECKING:
    from iki_spec.checker_context import CheckerContext
    from iki_spec.problems import Path
    from iki_spec.yamlsource import Document


def input_fields(declared: effective.Effective, put: Input) -> dict[str, Field]:
    """Fields the launch check may read, limited by the action's input projection."""
    wanted = effective.carried(declared, put.reads, put.include) if put.reads else None
    return {
        name: field
        for name, field in declared.fields.items()
        if not field.removed and (wanted is None or name in wanted)
    }


def variables(action: Action, fields: Mapping[str, Mapping[str, Field]]) -> dict[str, Any]:
    def values(label: str, spec: Mapping[str, Field]) -> dict[str, Any]:
        return {
            "type": "object",
            "label": label,
            "fields": {n: rules.field_schema(f, None) for n, f in spec.items()},
        }

    return {
        "inputs": {
            "type": "object",
            "label": "Run inputs",
            "fields": {
                name: {
                    "type": "list",
                    "items": {
                        "type": "object",
                        "label": action.inputs[name].label or name,
                        "fields": {
                            "id": {"type": "string"},
                            "hrid": {"type": "string"},
                            "values": values("Input values", spec),
                        },
                    },
                }
                for name, spec in fields.items()
            },
        },
        "params": values("Run params", action.params),
    }


def expressions(rule: LaunchCheck) -> dict[str, tuple[str, str]]:
    return {
        "check": (rule.check, rules.CONDITION),
        "when": (rule.when or "true", rules.CONDITION),
        "message": (rule.message, rules.MESSAGE),
    }


def validate(semantics: CheckerContext, action: Action, source: Document, path: Path) -> None:
    if not action.checks:
        return
    asked: list[tuple[str, str]] = []
    locations: list[Path] = []
    for name, rule in action.checks.items():
        if rule.param not in action.params:
            semantics.add(
                "unknown-param",
                f"This action has no param `{rule.param}`.",
                source,
                (*path, name, "param"),
            )
        for key, expr in expressions(rule).items():
            asked.append(expr)
            locations.append((*path, name, key))
    if any(put.type not in semantics.types for put in action.inputs.values()):
        return  # The input type's own check reports which declaration is missing.
    fields = {
        name: input_fields(effective.resolve_one(semantics.types, put.type), put)
        for name, put in action.inputs.items()
    }
    try:
        checked = rules.type_check(variables(action, fields), asked)
    except wasm.UnavailableError as error:
        semantics.add("check-unavailable", str(error), source, path)
        return
    for result, at in zip(checked, locations, strict=True):
        if result.error is not None:
            semantics.add("launch-check", result.error, source, at, hint=result.hint)

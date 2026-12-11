"""Evaluate action launch checks against the revisions a run will read."""

from collections.abc import Mapping, Sequence
from itertools import batched
from typing import Any
from uuid import UUID

import structlog

from iki_server.entities import registry, services
from iki_server.entities.checking import cel_value
from iki_server.entities.models import Entity
from iki_server.entities.values import Invalid, reference_positions
from iki_server.org.services import Refused
from iki_spec import launch_checks, rules, wasm
from iki_spec.model import Action

log = structlog.get_logger(__name__)


def check(
    action: Action,
    inputs: Mapping[str, Sequence[Entity]],
    values: Mapping[str, Any],
    entry_revisions: Mapping[UUID, int | None],
    reference_mask: Sequence[str],
) -> None:
    if not action.checks:
        return
    fields = {
        name: launch_checks.input_fields(registry.effective(put.type), put)
        for name, put in action.inputs.items()
    }
    inputs_json: dict[str, list[dict[str, Any]]] = {name: [] for name in fields}
    masked = set(reference_mask)
    rows = [
        (name, position, entity)
        for name, group in inputs.items()
        for position, entity in enumerate(group)
    ]
    snapshots = services.values_and_entries_at(
        [(entity, entity.revision, entry_revisions[entity.pk]) for _, _, entity in rows]
    )
    for (name, position, entity), (snapshot, _) in zip(rows, snapshots, strict=True):
        spec = fields[name]
        shown = {n: snapshot.get(n) for n in spec}
        unreadable = {
            at[0]
            for at, _ in reference_positions(spec, shown)
            if f"/{name}/{position}/values/{'/'.join(map(str, at))}" in masked
        }
        inputs_json[name].append(
            {
                "id": str(entity.pk),
                "hrid": entity.hrid,
                "values": {
                    n: cel_value(f, shown[n]) if n not in unreadable else None
                    for n, f in spec.items()
                },
            }
        )
    context = {
        "inputs": inputs_json,
        "params": {
            name: cel_value(f, values.get(name), from_json=True)
            for name, f in action.params.items()
        },
    }
    expressions = [
        expr for rule in action.checks.values() for expr in launch_checks.expressions(rule).values()
    ]
    try:
        outcomes = rules.evaluate(launch_checks.variables(action, fields), expressions, [context])[
            0
        ]
    except wasm.UnavailableError as error:
        log.warning(
            "runs.launch_checks_unavailable", action=action.qualified_name, error=str(error)
        )
        raise Refused("Iki couldn’t check this action’s launch rules. Try again.") from None
    problems: dict[str, list[str]] = {}
    for (name, rule), (condition, when, message) in zip(
        action.checks.items(), batched(outcomes, 3), strict=True
    ):
        if when.value is False or (when.value is True and condition.value is True):
            continue
        if when.error or condition.error:
            log.warning(
                "runs.launch_check_unworkable",
                action=action.qualified_name,
                check=name,
                error=when.error or condition.error,
            )
        problems.setdefault(f"params/{rule.param}", []).append(
            message.text or f"Iki couldn’t check the launch rule {name.replace('_', ' ')}."
        )
    if problems:
        raise Invalid(problems)

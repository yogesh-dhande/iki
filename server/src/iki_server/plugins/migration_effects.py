"""Classify the same Django operations on the source and recovery standby."""

from __future__ import annotations

import re
from collections.abc import Iterable
from itertools import groupby
from typing import TYPE_CHECKING

from django.db import migrations, models
from django.db.models.fields import NOT_PROVIDED

from iki_spec import migration_policy
from iki_spec.migration_policy import Kind

if TYPE_CHECKING:
    from django.db.migrations.operations.base import Operation

_PART_NAME = re.compile(r"(\d+)_part\d+_(?:schema|data)_(.+)")


def generated_change_name(name: str) -> str:
    """Return the final migration name for a generated fragment or whole change."""
    part = _PART_NAME.fullmatch(name)
    return f"{part[1]}_{part[2]}" if part else name


def _sql_strings(parts: migrations.RunSQL) -> Iterable[str]:
    for sql in (parts.sql, parts.reverse_sql):
        if isinstance(sql, str):
            yield sql
        elif sql:
            for statement in sql:
                yield statement if isinstance(statement, str) else statement[0]


def operation_kind(operation: Operation) -> Kind:
    if isinstance(operation, migrations.SeparateDatabaseAndState):
        kinds = [operation_kind(child) for child in operation.database_operations]
        if operation.state_operations:
            kinds.append("schema")
        migration_policy.require_single_kind(kinds)
        return kinds[0] if kinds else "schema"
    if isinstance(operation, migrations.RunSQL):
        kind = migration_policy.operation_kind(
            "RunSQL", operation.hints.get(migration_policy.KIND_HINT)
        )
        if kind == "data" and operation.state_operations:
            raise ValueError("A data RunSQL operation cannot change Django's schema state.")
        migration_policy.verify_sql(
            kind,
            _sql_strings(operation),
            core_schema_block=(
                type(operation) is migrations.RunSQL
                and operation.hints.get("iki_core_schema_block") is True
            ),
        )
        return kind
    if isinstance(operation, migrations.RunPython):
        return "data"
    kind = migration_policy.operation_kind(type(operation).__name__)
    if isinstance(operation, migrations.AddField):
        _check_field(operation.field)
    return kind


def _check_field(field: models.Field[object, object]) -> None:
    if getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False):
        raise ValueError("A schema migration cannot fill existing rows with the current time.")
    for value in (field.default, field.db_default):
        if value is NOT_PROVIDED or isinstance(value, models.Value):
            continue
        if callable(value) and value not in (dict, list, tuple):
            raise ValueError(
                "Use a deterministic schema default. Fill existing rows in a data migration."
            )
        if hasattr(value, "resolve_expression"):
            raise ValueError(
                "Use a deterministic schema default. Fill existing rows in a data migration."
            )


def migration_kind(operations: Iterable[Operation]) -> Kind | None:
    kinds = [operation_kind(operation) for operation in operations]
    migration_policy.require_single_kind(kinds)
    return kinds[0] if kinds else None


def split_generated(migrations_to_write: list[migrations.Migration]) -> None:
    """Split newly generated operations without moving their final dependency key."""
    result = []
    for migration in migrations_to_write:
        groups = [
            (kind, list(group)) for kind, group in groupby(migration.operations, operation_kind)
        ]
        if len(groups) > 1:
            number, _, description = migration.name.partition("_")
            dependencies = migration.dependencies
            for index, (kind, operations) in enumerate(groups[:-1], 1):
                # Django resolves migration targets by prefix. Preserve the full final name
                # as an unambiguous target and keep the same number for the whole change.
                part = migrations.Migration(
                    f"{number}_part{index:02d}_{kind}_{description}",
                    migration.app_label,
                )
                part.dependencies = dependencies  # type: ignore[misc]
                part.operations = operations  # type: ignore[misc]
                part.initial = migration.initial  # type: ignore[misc]
                result.append(part)
                dependencies = [(part.app_label, part.name)]
            migration.dependencies = dependencies  # type: ignore[misc]
            migration.operations = groups[-1][1]  # type: ignore[misc]
        result.append(migration)
    migrations_to_write[:] = result

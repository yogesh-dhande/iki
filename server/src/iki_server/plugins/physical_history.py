"""Run historical migration state without performing its release-owned word-index DDL."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.ddl_references import Statement
from django.db.backends.postgresql.schema import DatabaseSchemaEditor
from django.db.models import Index, Model, TextField

from iki_server.plugins.physical import is_legacy_index
from iki_spec import naming


def _legacy(model: type[Model], index: Index) -> bool:
    meta = model._meta
    text_fields = {field.name for field in meta.local_fields if isinstance(field, TextField)}
    return naming.plugin_of_label(meta.app_label) is not None and is_legacy_index(
        meta.db_table, text_fields, index
    )


class _SchemaEditor(DatabaseSchemaEditor):
    def _model_indexes_sql(self, model: type[Model]) -> list[Statement]:
        # Django builds these after CreateModel, separately from its field indexes.
        original = model._meta.indexes
        model._meta.indexes = [index for index in original if not _legacy(model, index)]
        try:
            return cast("list[Statement]", super()._model_indexes_sql(model))  # type: ignore[misc]
        finally:
            model._meta.indexes = original

    def add_index(self, model: type[Model], index: Index, concurrently: bool = False) -> None:
        if not _legacy(model, index):
            super().add_index(model, index, concurrently=concurrently)

    def remove_index(self, model: type[Model], index: Index, concurrently: bool = False) -> None:
        if not _legacy(model, index):
            super().remove_index(model, index, concurrently=concurrently)

    def rename_index(self, model: type[Model], old_index: Index, new_index: Index) -> None:
        old_managed, new_managed = _legacy(model, old_index), _legacy(model, new_index)
        if old_managed and not new_managed:
            self.add_index(model, new_index)
        elif new_managed and not old_managed:
            self.remove_index(model, old_index)
        elif not old_managed and not new_managed:
            super().rename_index(model, old_index, new_index)


@contextmanager
def release_owns_word_indexes(*, using: str = DEFAULT_DB_ALIAS) -> Iterator[None]:
    # The deploy connection is thread-local. Restore its regular editor before sync.
    connection = connections[using]
    editor = connection.SchemaEditorClass
    connection.SchemaEditorClass = _SchemaEditor
    try:
        yield
    finally:
        connection.SchemaEditorClass = editor

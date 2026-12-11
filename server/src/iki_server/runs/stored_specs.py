"""Keep the layout version in the saved spec, outside the runtime's declaration."""

from typing import Any

from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models.expressions import Expression
from django.db.models.fields.json import KeyTransform

from iki_spec.stored import read_v1


class RunSpecField(models.JSONField):
    def get_db_prep_save(self, value: object, connection: BaseDatabaseWrapper) -> Any:  # noqa: ANN401 - Django's JSONField hook
        if isinstance(value, dict):
            boundary = f"{self.model.__name__}.{self.name}"
            value = {"format_version": 1, **read_v1(value, boundary)}
        return super().get_db_prep_save(value, connection)

    def from_db_value(
        self, value: str | None, expression: Expression, connection: BaseDatabaseWrapper
    ) -> Any:  # noqa: ANN401 - Django's JSONField hook
        decoded = super().from_db_value(value, expression, connection)
        if isinstance(decoded, dict) and not isinstance(expression, KeyTransform):
            return read_v1(decoded, f"{self.model.__name__}.{self.name}")
        return decoded

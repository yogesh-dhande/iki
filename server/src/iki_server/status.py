"""Wording carried by core statuses that are shown to people."""

from typing import Self

from django.db import models


class DescribedStatus(models.TextChoices):
    description: str

    def __new__(cls, value: str, description: str = "") -> Self:
        status = str.__new__(cls, value)
        status._value_ = value
        status.description = description
        return status

    def wording(self) -> dict[str, str]:
        return {"name": self.value, "label": self.label, "description": self.description}

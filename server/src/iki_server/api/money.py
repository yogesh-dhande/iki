"""Money crosses the API as decimal text, including fractions of a cent."""

import re
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema

_PATTERN = r"^-?[0-9]+(?:\.[0-9]+)?$"


def _text(value: object) -> str:
    return format(Decimal(str(value)), "f")


def _given(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(_PATTERN, value):
        raise ValueError("Give a decimal string such as 12.50.")
    return value


Money = Annotated[str, Field(pattern=_PATTERN), BeforeValidator(_text)]
MoneyIn = Annotated[
    Decimal,
    Field(gt=0, decimal_places=2),
    BeforeValidator(_given),
    WithJsonSchema({"type": "string", "pattern": _PATTERN}),
]

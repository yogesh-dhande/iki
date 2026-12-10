"""Working-table bounds shared by the API, editor and formula parser (ADR 0335)."""

import json
from pathlib import Path
from typing import TypedDict, cast


class _Limits(TypedDict):
    columns: int
    rows: int
    values: int
    formula: int
    name: int
    name_start: str
    name_digits: str


LIMITS = cast("_Limits", json.loads(Path(__file__).with_suffix(".json").read_text()))

_NAME_START = LIMITS["name_start"]
_NAME_CONTINUE = _NAME_START + LIMITS["name_digits"]
NAME_PATTERN = rf"^[{_NAME_START}][{_NAME_CONTINUE}]{{0,{LIMITS['name'] - 1}}}$"

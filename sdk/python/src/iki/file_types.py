"""Types for browsing files with the Python SDK."""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Literal, TypedDict

from iki.schema import FileDetailOut, PageHoldingEntityOut, PageSampleOut, PageUsingRunOut

type FileSort = Literal["-created_at", "created_at", "name", "-name", "-acquired_at", "acquired_at"]


class FileFilters(TypedDict, total=False):
    """Keyword filters shared by ``files.list`` and ``files.count``."""

    project: str | Mapping[str, Any] | None
    q: str | None
    format: str | Sequence[str] | None
    from_: date | str | None
    to: date | str | None
    sample: str | None
    run: str | None
    accepts: str | Sequence[str] | None
    max_size: int | None
    unused: bool | None


class FileWithUses(FileDetailOut):
    """File metadata with independently paged samples, record revisions and runs."""

    samples: PageSampleOut
    entities: PageHoldingEntityOut
    runs: PageUsingRunOut

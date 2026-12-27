"""Validated collection rule editions and worker reports."""

import re
from datetime import UTC, datetime
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal
from uuid import UUID

from ninja import Field, Schema
from pydantic import AwareDatetime, field_validator, model_validator

from iki_server.api.inputs import RequestBody
from iki_server.entities.resolve import RecordRef
from iki_server.runs.models import LABEL_PATTERN

Checksum = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PathText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"^[^\x00-\x1f\x7f]+$")]
Glob = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f\x7f\\]+$")]


class CollectionLinkTarget(RequestBody):
    reason: (
        Annotated[
            str,
            Field(
                max_length=2000, description="Required when linking by hand in a regulated project."
            ),
        ]
        | None
    ) = None
    run_id: UUID | None = None
    entity_id: RecordRef | None = None

    @model_validator(mode="after")
    def one_target(self) -> "CollectionLinkTarget":
        if (self.run_id is None) == (self.entity_id is None):
            raise ValueError("Give exactly one run or record ID.")
        return self


class CollectionLinkRule(RequestBody):
    from_path: Literal["name", "folder"] | None = None
    pattern: Annotated[str, Field(min_length=4, max_length=256)] | None = None
    content_field: Literal["sample_id", "plate_id", "run_name"] | None = None
    entity_type: Annotated[str, Field(max_length=112)] | None = None
    field: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")] | None = None

    @model_validator(mode="after")
    def capture(self) -> "CollectionLinkRule":
        if self.pattern is not None:
            prefix, sep, suffix = self.pattern.partition("{id}")
            if not sep or any(char in prefix + suffix for char in "{}"):
                raise ValueError("The pattern must contain exactly one {id} capture.")
        if (self.from_path is None) != (self.pattern is None):
            raise ValueError("Give both a path selection and its pattern.")
        if self.pattern is None and self.content_field is None:
            raise ValueError("Give a content field, a path pattern, or both.")
        return self

    def value(self, relative_path: str) -> str:
        if self.pattern is None:
            return ""
        path = PurePosixPath(relative_path)
        text = path.name if self.from_path == "name" else str(path.parent)
        prefix, _, suffix = self.pattern.partition("{id}")
        if not text.startswith(prefix) or not text.endswith(suffix):
            return ""
        value = text[len(prefix) : len(text) - len(suffix)]
        return value if 0 < len(value) <= 255 else ""


class CollectionGrouping(RequestBody):
    by: Literal["folder", "prefix"]
    separator: Annotated[str, Field(min_length=1, max_length=16)] | None = None

    @model_validator(mode="after")
    def prefix_separator(self) -> "CollectionGrouping":
        if (self.by == "prefix") != (self.separator is not None):
            raise ValueError("A shared prefix needs its separator.")
        return self

    def key(self, relative_path: str) -> str:
        path = PurePosixPath(relative_path)
        if self.by == "folder":
            value = str(path.parent)
        elif self.separator and self.separator in path.name:
            value = str(path.with_name(path.name.partition(self.separator)[0] or path.name))
        else:
            value = ""
        return value if len(value) <= 255 else ""


class CollectionRuleConfig(RequestBody):
    instrument: Annotated[str, Field(min_length=1, max_length=160)]
    folder: PathText
    worker_id: UUID | None = None
    label: Annotated[str, Field(pattern=LABEL_PATTERN)] | None = None
    enabled: bool = True
    include: list[Glob] = Field(default_factory=lambda: ["**"], min_length=1, max_length=30)
    exclude: list[Glob] = Field(default_factory=list, max_length=30)
    effective_from: AwareDatetime | Literal["all"] | None = Field(
        None,
        description="Include file modification times on or after this UTC instant, according to "
        "the instrument PC's own filesystem clock. Omit it to begin when the rule is turned on, "
        "or use all to include every file.",
    )
    stable_seconds: int = Field(10, ge=1, le=3600)
    marker_suffix: Annotated[str, Field(pattern=r"^\.[a-zA-Z0-9_.-]{1,32}$")] | None = None
    mode: Literal["upload", "in_place"] = "upload"
    object_prefix: PathText | None = None
    linking: CollectionLinkRule | None = None
    grouping: CollectionGrouping | None = None
    quiet_seconds: int = Field(3600, ge=60, le=30 * 86400)

    @field_validator("effective_from")
    @classmethod
    def in_utc(cls, value: datetime | Literal["all"] | None) -> datetime | Literal["all"] | None:
        return value.astimezone(UTC) if isinstance(value, datetime) else value

    @model_validator(mode="after")
    def valid_rule(self) -> "CollectionRuleConfig":
        if any(pattern.split("/").count("**") > 1 for pattern in (*self.include, *self.exclude)):
            raise ValueError("Each pattern may have one recursive ** segment.")
        if (self.worker_id is None) == (self.label is None):
            raise ValueError("Choose exactly one worker or one worker label.")
        folder = PureWindowsPath(self.folder) if "\\" in self.folder else PurePosixPath(self.folder)
        if not folder.is_absolute() and PureWindowsPath(self.folder).is_absolute():
            folder = PureWindowsPath(self.folder)
        if not folder.is_absolute() or ".." in folder.parts:
            raise ValueError("Use an absolute instrument folder or UNC share path.")
        if self.mode == "in_place":
            if self.object_prefix is None or not self.object_prefix.endswith("/"):
                raise ValueError("In-place collection needs the mounted bucket's object prefix.")
        elif self.object_prefix is not None:
            raise ValueError("The object prefix applies only to in-place collection.")
        return self


class CollectionHealthIn(Schema):
    version: int = Field(ge=1)
    folder_missing: bool = False
    backlog: int = Field(0, ge=0, le=2**31 - 1)
    error: str = Field("", max_length=2000)


def safe_relative_path(path: str) -> str:
    pieces = path.split("/")
    if any(p in ("", ".", "..") for p in pieces) or re.search(r"[\\:]", path):
        raise ValueError("Use a relative path under the instrument folder, with / separators.")
    return path


class CollectionObservation(Schema):
    version: int = Field(ge=1)
    relative_path: PathText
    observed_at: AwareDatetime
    sha256: Checksum | None = None
    size: int | None = Field(None, ge=0, le=2**63 - 1)
    modified_at: AwareDatetime | None = None
    created_at: AwareDatetime | None = None
    changed_at: AwareDatetime | None = None
    first_seen_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def facts(self) -> "CollectionObservation":
        safe_relative_path(self.relative_path)
        if self.sha256 is not None and (self.size is None or self.modified_at is None):
            raise ValueError("An observed file needs its size and modification time.")
        return self


class CollectionTransferIn(Schema):
    version: int = Field(ge=1)


class CollectionPartsIn(CollectionTransferIn):
    numbers: list[int] = Field(min_length=1, max_length=32)


class CollectionWorkerRule(Schema):
    id: UUID
    version: int
    config: CollectionRuleConfig
    started_at: datetime | None
    effective_from: datetime | None
    preview_id: UUID | None


class CollectionPreviewFile(Schema):
    relative_path: PathText
    size: int = Field(ge=0, le=2**63 - 1)
    complete: bool
    # Only the bounded prefix used by the server's CSV metadata reader.
    modified_at: AwareDatetime
    csv_prefix: str | None = Field(None, max_length=22000)

    @model_validator(mode="after")
    def relative(self) -> "CollectionPreviewFile":
        safe_relative_path(self.relative_path)
        return self


class CollectionPreviewIn(CollectionTransferIn):
    preview_id: UUID
    files: list[CollectionPreviewFile] = Field(default_factory=list, max_length=16)
    finished: bool = False
    reset: bool = False


class CollectionTransferOut(Schema):
    id: UUID
    state: Literal[
        "missing", "pending", "checking", "scanning", "ready", "failed", "retry", "skipped"
    ]
    size: int = 0
    part_size: int = 0
    error: str = ""


class CollectionTrackedSource(Schema):
    relative_path: str
    observed_at: datetime


class CollectionTrackedSourcePage(Schema):
    items: list[CollectionTrackedSource]
    next_cursor: str | None

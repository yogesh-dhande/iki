"""Validated collection rule editions and worker reports."""

import re
from datetime import datetime
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal
from uuid import UUID

from ninja import Field, Schema
from pydantic import AwareDatetime, model_validator

Checksum = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PathText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"^[^\x00-\x1f\x7f]+$")]
Glob = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f\x7f\\]+$")]


class LinkTarget(Schema):
    run_id: UUID | None = None
    entity_id: UUID | None = None

    @model_validator(mode="after")
    def one_target(self) -> "LinkTarget":
        if (self.run_id is None) == (self.entity_id is None):
            raise ValueError("Give exactly one run or record ID.")
        return self


class Linking(Schema):
    from_path: Literal["name", "folder"]
    pattern: Annotated[str, Field(min_length=4, max_length=256)]
    entity_type: Annotated[str, Field(max_length=112)] | None = None
    field: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")] | None = None

    @model_validator(mode="after")
    def capture(self) -> "Linking":
        prefix, sep, suffix = self.pattern.partition("{id}")
        if not sep or any(char in prefix + suffix for char in "{}"):
            raise ValueError("The pattern must contain exactly one {id} capture.")
        if self.field is not None and self.entity_type is None:
            raise ValueError("A field match needs a record type. Runs are matched by HRID.")
        return self

    def value(self, relative_path: str) -> str:
        path = PurePosixPath(relative_path)
        text = path.name if self.from_path == "name" else str(path.parent)
        prefix, _, suffix = self.pattern.partition("{id}")
        if not text.startswith(prefix) or not text.endswith(suffix):
            return ""
        value = text[len(prefix) : len(text) - len(suffix)]
        return value if 0 < len(value) <= 255 else ""


class RuleConfig(Schema):
    instrument: Annotated[str, Field(min_length=1, max_length=160)]
    folder: PathText
    worker_id: UUID | None = None
    label: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")] | None = None
    enabled: bool = True
    include: list[Glob] = Field(default_factory=lambda: ["**"], min_length=1, max_length=30)
    exclude: list[Glob] = Field(default_factory=list, max_length=30)
    stable_seconds: int = Field(10, ge=1, le=3600)
    marker_suffix: Annotated[str, Field(pattern=r"^\.[a-zA-Z0-9_.-]{1,32}$")] | None = None
    mode: Literal["upload", "in_place"] = "upload"
    object_prefix: PathText | None = None
    linking: Linking | None = None
    quiet_seconds: int = Field(3600, ge=60, le=30 * 86400)

    @model_validator(mode="after")
    def valid_rule(self) -> "RuleConfig":
        if any(pattern.split("/").count("**") > 1 for pattern in (*self.include, *self.exclude)):
            raise ValueError("Each pattern may have one recursive ** segment.")
        if (self.worker_id is None) == (self.label is None):
            raise ValueError("Choose exactly one worker or one worker label.")
        folder = PureWindowsPath(self.folder) if "\\" in self.folder else PurePosixPath(self.folder)
        if not folder.is_absolute() or ".." in folder.parts:
            raise ValueError("Use an absolute instrument folder or UNC share path.")
        if self.mode == "in_place":
            if self.object_prefix is None or not self.object_prefix.endswith("/"):
                raise ValueError("In-place collection needs the mounted bucket's object prefix.")
        elif self.object_prefix is not None:
            raise ValueError("The object prefix applies only to in-place collection.")
        return self


class HealthIn(Schema):
    version: int = Field(ge=1)
    backlog: int = Field(0, ge=0, le=2**31 - 1)
    error: str = Field("", max_length=2000)


class Observation(Schema):
    version: int = Field(ge=1)
    relative_path: PathText
    observed_at: AwareDatetime
    sha256: Checksum | None = None
    size: int | None = Field(None, ge=0, le=2**63 - 1)
    modified_at: AwareDatetime | None = None
    created_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def facts(self) -> "Observation":
        pieces = self.relative_path.split("/")
        if any(p in ("", ".", "..") for p in pieces) or re.search(r"[\\:]", self.relative_path):
            raise ValueError("Use a relative path under the instrument folder, with / separators.")
        if self.sha256 is not None and (self.size is None or self.modified_at is None):
            raise ValueError("An observed file needs its size and modification time.")
        return self


class TransferIn(Schema):
    version: int = Field(ge=1)


class PartsIn(TransferIn):
    numbers: list[int] = Field(min_length=1, max_length=32)


class WorkerRule(Schema):
    id: UUID
    version: int
    config: RuleConfig


class TransferOut(Schema):
    id: UUID
    state: Literal["missing", "pending", "checking", "scanning", "ready", "failed"]
    size: int = 0
    part_size: int = 0
    error: str = ""


class TrackedSource(Schema):
    relative_path: str
    observed_at: datetime

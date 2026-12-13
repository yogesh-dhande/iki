"""The manifest data and shared checks used by the individual spec checkers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path as FilePath
    from typing import Any

    from iki_spec.effective import Effective
    from iki_spec.formats import FormatRegistry
    from iki_spec.groups import Index
    from iki_spec.model import Action, EntityType, Field, LabRole, Plugin, ReviewSpec, Storage
    from iki_spec.problems import Path, Problem, Severity
    from iki_spec.yamlsource import Document


class LoadedManifest(Protocol):
    """The parsed manifests and their source locations."""

    directory: FilePath
    plugin: Plugin | None
    type_sources: dict[str, Document]
    extension_sources: list[Document]
    action_sources: dict[str, Document]
    environment_sources: dict[str, Document]
    workflow_sources: dict[str, Document]
    trigger_sources: dict[str, Document]
    component_sources: dict[str, Document]
    raw: dict[int, dict[str, Any]]


class Diagnostics(Protocol):
    problems: list[Problem]


class CheckerContext(Protocol):
    """The portion of manifest validation state shared by the checkers."""

    plugin: Plugin
    source: Document
    types: dict[str, EntityType]
    invalid_types: set[str]
    roles: dict[str, LabRole]
    formats: FormatRegistry | None
    group_index: Index | None

    @property
    def loaded(self) -> LoadedManifest: ...
    @property
    def others(self) -> Mapping[str, LoadedManifest]: ...
    @property
    def checker(self) -> Diagnostics: ...

    def add(
        self,
        code: str,
        message: str,
        source: Document | None = ...,
        path: Path = ...,
        *,
        hint: str | None = ...,
        key: bool = ...,
        severity: Severity = ...,
        file: str | None = ...,
    ) -> None: ...

    def action(self, ref: str, code: str, source: Document, path: Path) -> Action | None: ...
    def actions(self) -> dict[str, Action]: ...
    def all_fields(self, entity_type: EntityType) -> dict[str, tuple[Field, EntityType]]: ...
    def ancestors(self, entity_type: EntityType) -> list[EntityType]: ...
    def effective_of(self, entity_type: EntityType) -> Effective: ...
    def file_choices(self, field: Field, source: Document, path: Path) -> None: ...
    def lab_role(self, ref: str, source: Document, path: Path) -> LabRole | None: ...
    def options(self, f: Field, source: Document, path: Path) -> None: ...
    def people_kind(self, entity_type: EntityType) -> Callable[[str], bool | None]: ...
    def quantity(self, f: Field, source: Document, path: Path, *, item: bool = ...) -> None: ...
    def reference(self, ref: str, source: Document, path: Path) -> EntityType | None: ...
    def registered(self, entity_type: EntityType) -> bool: ...
    def request_of(self, entity_type: EntityType) -> EntityType | None: ...
    def review_spec(self, entity_type: EntityType) -> ReviewSpec | None: ...
    def shown(self, action: str) -> str: ...
    def storage_of(self, entity_type: EntityType) -> Storage | None: ...
    def value_labels(self, f: Field, source: Document, path: Path) -> None: ...

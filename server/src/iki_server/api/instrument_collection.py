"""Project administration and evidence for automatic instrument file collection."""

from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from django.http import HttpRequest
from django.utils import timezone
from ninja import Field, Query, Router, Schema

from iki_server.api.common import caller, project, require
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.files import instrument_collection as collection
from iki_server.files.collection_config import CollectionLinkTarget, CollectionRuleConfig
from iki_server.files.collection_models import (
    Collection,
    CollectionAcquisition,
    CollectionFlag,
    CollectionLink,
    CollectionPreviewEntry,
    CollectionRule,
    CollectionRuleVersion,
)
from iki_server.org.permissions import Action

router = Router(tags=["instrument collection"])
MANAGE = Action.PROJECT_MANAGE


class CollectionRuleUpdate(Schema):
    version: int = Field(
        ge=1, description="The current rule version, to check for concurrent edits."
    )
    config: CollectionRuleConfig


class CollectionRuleVersionOut(Schema):
    version: int
    configured_by_id: UUID
    created_at: datetime
    config: CollectionRuleConfig


class CollectionRuleOut(Schema):
    id: UUID
    project_id: UUID
    version: int
    config: CollectionRuleConfig
    worker_id: UUID | None
    heartbeat_at: datetime | None
    last_collection_at: datetime | None
    backlog: int
    error: str
    quiet_notified: bool
    approved_at: datetime | None
    started_at: datetime | None
    preview_at: datetime | None
    effective_from: datetime | None
    status: Literal["starting", "online", "unresponsive", "folder_not_found", "stopped"]

    @staticmethod
    def resolve_status(rule: CollectionRule) -> str:
        return collection.rule_status(rule)

    @staticmethod
    def resolve_effective_from(rule: CollectionRule) -> datetime | None:
        return collection.effective_date(
            rule, CollectionRuleConfig.model_validate(collection.edition(rule).config)
        )

    @staticmethod
    def resolve_config(rule: CollectionRule) -> dict[str, Any]:
        return cast("dict[str, Any]", collection.edition(rule).config)


class CollectionLinkOut(Schema):
    run_id: UUID | None
    entity_id: UUID | None
    created_at: datetime


class CollectedFileOut(Schema):
    id: UUID
    file_id: UUID
    folder: str = Field(alias="source.folder")
    relative_path: str = Field(alias="source.relative_path")
    rule_id: UUID = Field(alias="source.rule_id")
    rule_version: int = Field(alias="edition.version")
    instrument: str
    worker_id: UUID
    sha256: str
    size: int
    source_created_at: datetime | None
    source_changed_at: datetime | None
    first_seen_at: datetime | None
    source_modified_at: datetime
    observed_at: datetime
    collected_at: datetime
    acquisition_id: UUID | None
    original_id: UUID | None
    link: CollectionLinkOut | None

    @staticmethod
    def resolve_instrument(item: Collection) -> str:
        return str(item.edition.config["instrument"])

    @staticmethod
    def resolve_link(item: Collection) -> CollectionLink | None:
        return getattr(item, "link", None)


class CollectionFlagOut(Schema):
    id: UUID
    relative_path: str = Field(alias="source.relative_path")
    folder: str = Field(alias="source.folder")
    rule_version: int = Field(alias="edition.version")
    worker_id: UUID
    kind: Literal["changed", "missing"]
    previous_sha256: str
    observed_sha256: str | None
    observed_at: datetime
    created_at: datetime


class CollectedFilters(PageParams):
    unmatched: bool = False
    acquisition: UUID | None = None


def _rule(project_id: UUID, rule_id: UUID) -> CollectionRule:
    found = CollectionRule.objects.filter(project_id=project_id, pk=rule_id).first()
    if found is None:
        raise Problem(404, "No such collection rule.")
    return found


@router.get("/projects/{project_id}/collection-rules", response=Page[CollectionRuleOut])
def list_collection_rules(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    target = project(caller(request), project_id, MANAGE)
    return page(CollectionRule.objects.filter(project=target), params)


@router.post("/projects/{project_id}/collection-rules", response=CollectionRuleOut)
def create_collection_rule(
    request: HttpRequest, project_id: UUID, payload: CollectionRuleConfig
) -> CollectionRule:
    actor = caller(request)
    return collection.configure(project(actor, project_id, MANAGE), actor, payload)


@router.get("/projects/{project_id}/collection-rules/{rule_id}", response=CollectionRuleOut)
def get_collection_rule(request: HttpRequest, project_id: UUID, rule_id: UUID) -> CollectionRule:
    project(caller(request), project_id, MANAGE)
    return _rule(project_id, rule_id)


@router.put("/projects/{project_id}/collection-rules/{rule_id}", response=CollectionRuleOut)
def update_collection_rule(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    payload: CollectionRuleUpdate,
) -> CollectionRule:
    actor = caller(request)
    target = project(actor, project_id, MANAGE)
    _rule(project_id, rule_id)
    return collection.configure(
        target,
        actor,
        payload.config,
        rule_id=rule_id,
        version=payload.version,
    )


@router.get(
    "/projects/{project_id}/collection-rules/{rule_id}/versions",
    response=Page[CollectionRuleVersionOut],
)
def list_collection_rule_versions(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    params: Query[PageParams],
) -> dict[str, Any]:
    project(caller(request), project_id, MANAGE)
    rule = _rule(project_id, rule_id)
    return page(CollectionRuleVersion.objects.filter(rule=rule), params, newest_first=True)


@router.get(
    "/projects/{project_id}/collection-rules/{rule_id}/files",
    response=Page[CollectedFileOut],
)
def list_collected_files(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    params: Query[CollectedFilters],
) -> dict[str, Any]:
    project(caller(request), project_id, MANAGE)
    rule = _rule(project_id, rule_id)
    found = Collection.objects.filter(source__rule=rule, file__isnull=False)
    if params.acquisition is not None:
        found = found.filter(acquisition_id=params.acquisition)
    if params.unmatched:
        found = found.filter(link__isnull=True)
    return page(found.select_related("source", "edition", "link"), params, newest_first=True)


@router.get("/projects/{project_id}/files/{file_id}/collection", response=CollectedFileOut)
def get_file_collection(request: HttpRequest, project_id: UUID, file_id: UUID) -> Collection:
    project(caller(request), project_id, MANAGE)
    item = (
        Collection.objects.filter(source__rule__project_id=project_id, file_id=file_id)
        .select_related(
            "source",
            "edition",
            "link",
        )
        .first()
    )
    if item is None:
        raise Problem(404, "No collection evidence for this file.")
    return item


@router.get(
    "/projects/{project_id}/collection-rules/{rule_id}/flags", response=Page[CollectionFlagOut]
)
def list_collection_flags(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    params: Query[PageParams],
) -> dict[str, Any]:
    project(caller(request), project_id, MANAGE)
    rule = _rule(project_id, rule_id)
    return page(
        CollectionFlag.objects.filter(source__rule=rule).select_related("source", "edition"),
        params,
        newest_first=True,
    )


@router.post("/projects/{project_id}/collected-files/{item_id}/link", response=CollectionLinkOut)
def link_collected_file(
    request: HttpRequest,
    project_id: UUID,
    item_id: UUID,
    payload: CollectionLinkTarget,
) -> CollectionLink:
    actor = caller(request)
    target = project(actor, project_id, MANAGE)
    try:
        return collection.link(target, item_id, payload, actor)
    except LookupError as error:
        raise Problem(404, str(error)) from error


class CollectionRuleControl(Schema):
    version: int = Field(ge=1)
    change: Literal["approve", "preview", "start", "stop"]


class CollectionPreviewEntryOut(Schema):
    id: UUID
    relative_path: str
    size: int
    complete: bool
    modified_at: datetime
    acquisition: str
    entity_id: UUID | None
    run_id: UUID | None


class CollectionPreviewPage(Page[CollectionPreviewEntryOut]):
    before: int
    on_or_after: int
    effective_from: datetime | None
    completed_at: datetime | None


class CollectionAcquisitionOut(Schema):
    id: UUID
    rule_id: UUID
    key: str
    created_at: datetime


@router.post(
    "/projects/{project_id}/collection-rules/{rule_id}/control", response=CollectionRuleOut
)
def control_collection_rule(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    payload: CollectionRuleControl,
) -> CollectionRule:
    actor = caller(request)
    if payload.change == "approve":
        require(actor, Action.COMPUTE_MANAGE)
    else:
        project(actor, project_id, MANAGE)
    _rule(project_id, rule_id)
    return collection.set_state(
        rule_id,
        payload.version,
        actor,
        payload.change,
    )


@router.get(
    "/projects/{project_id}/collection-rules/{rule_id}/preview", response=CollectionPreviewPage
)
def list_collection_preview(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    params: Query[PageParams],
) -> dict[str, Any]:
    project(caller(request), project_id, MANAGE)
    rule = _rule(project_id, rule_id)
    entries = CollectionPreviewEntry.objects.filter(rule=rule)
    rows = (
        entries.filter(preview=rule.preview_id) if rule.preview_id is not None else entries.none()
    )
    config = CollectionRuleConfig.model_validate(collection.edition(rule).config)
    date = collection.effective_date(rule, config)
    if date is None and config.effective_from is None:
        date = rule.preview_at or timezone.now()
    before = rows.filter(modified_at__lt=date).count() if date is not None else 0
    return {
        **page(rows, params),
        "before": before,
        "on_or_after": rows.count() - before,
        "effective_from": date,
        "completed_at": rule.preview_at,
    }


@router.get(
    "/projects/{project_id}/collection-rules/{rule_id}/acquisitions",
    response=Page[CollectionAcquisitionOut],
)
def list_collection_acquisitions(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    params: Query[PageParams],
) -> dict[str, Any]:
    project(caller(request), project_id, MANAGE)
    return page(CollectionAcquisition.objects.filter(rule=_rule(project_id, rule_id)), params)

"""Project administration and evidence for automatic instrument file collection."""

from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from django.http import HttpRequest
from ninja import Field, Query, Router, Schema

from iki_server.api.common import caller, project
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.files import instrument_collection as collection
from iki_server.files.collection_config import LinkTarget, RuleConfig
from iki_server.files.collection_models import (
    Collection,
    CollectionFlag,
    CollectionLink,
    CollectionRule,
    CollectionRuleVersion,
)
from iki_server.org.permissions import Action

router = Router(tags=["instrument collection"])
MANAGE = Action.PROJECT_MANAGE


class RuleUpdate(Schema):
    version: int = Field(
        ge=1, description="The current rule version, to check for concurrent edits."
    )
    config: RuleConfig


class RuleVersionOut(Schema):
    version: int
    configured_by_id: UUID
    created_at: datetime
    config: RuleConfig


class RuleOut(Schema):
    id: UUID
    project_id: UUID
    version: int
    config: RuleConfig
    worker_id: UUID | None
    heartbeat_at: datetime | None
    last_collection_at: datetime | None
    backlog: int
    error: str
    quiet_notified: bool

    @staticmethod
    def resolve_config(rule: CollectionRule) -> dict[str, Any]:
        return cast("dict[str, Any]", collection.edition(rule).config)


class CollectionLinkOut(Schema):
    run_id: UUID | None
    entity_id: UUID | None
    created_at: datetime


class CollectedOut(Schema):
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
    source_modified_at: datetime
    observed_at: datetime
    collected_at: datetime
    original_id: UUID | None
    link: CollectionLinkOut | None

    @staticmethod
    def resolve_instrument(item: Collection) -> str:
        return str(item.edition.config["instrument"])

    @staticmethod
    def resolve_link(item: Collection) -> CollectionLink | None:
        return getattr(item, "link", None)


class FlagOut(Schema):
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


def _rule(project_id: UUID, rule_id: UUID) -> CollectionRule:
    found = CollectionRule.objects.filter(project_id=project_id, pk=rule_id).first()
    if found is None:
        raise Problem(404, "No such collection rule.")
    return found


@router.get("/projects/{project_id}/collection-rules", response=Page[RuleOut])
def list_collection_rules(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    target = project(caller(request), project_id, MANAGE)
    return page(CollectionRule.objects.filter(project=target), params)


@router.post("/projects/{project_id}/collection-rules", response=RuleOut)
def create_collection_rule(
    request: HttpRequest, project_id: UUID, payload: RuleConfig
) -> CollectionRule:
    actor = caller(request)
    return collection.configure(project(actor, project_id, MANAGE), actor, payload)


@router.get("/projects/{project_id}/collection-rules/{rule_id}", response=RuleOut)
def get_collection_rule(request: HttpRequest, project_id: UUID, rule_id: UUID) -> CollectionRule:
    project(caller(request), project_id, MANAGE)
    return _rule(project_id, rule_id)


@router.put("/projects/{project_id}/collection-rules/{rule_id}", response=RuleOut)
def update_collection_rule(
    request: HttpRequest,
    project_id: UUID,
    rule_id: UUID,
    payload: RuleUpdate,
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
    response=Page[RuleVersionOut],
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
    response=Page[CollectedOut],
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
    if params.unmatched:
        found = found.filter(link__isnull=True)
    return page(found.select_related("source", "edition", "link"), params, newest_first=True)


@router.get("/projects/{project_id}/files/{file_id}/collection", response=CollectedOut)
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


@router.get("/projects/{project_id}/collection-rules/{rule_id}/flags", response=Page[FlagOut])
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
    payload: LinkTarget,
) -> CollectionLink:
    actor = caller(request)
    target = project(actor, project_id, MANAGE)
    try:
        return collection.link(target, item_id, payload, actor)
    except LookupError as error:
        raise Problem(404, str(error)) from error

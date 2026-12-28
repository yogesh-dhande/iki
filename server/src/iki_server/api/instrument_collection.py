"""Project administration and evidence for automatic instrument file collection."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID

from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status

from iki_server.api.common import caller, project, require
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page, page_by
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page, PersonRef, ProjectRef
from iki_server.entities import resolve
from iki_server.entities.models import Entity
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
from iki_server.runs import catalog, workers
from iki_server.runs.models import ActionRun, Worker, WorkerAdmission

router = Router(tags=["instrument collection"])
MANAGE = Action.PROJECT_MANAGE


class CollectionRuleUpdate(RequestBody):
    version: int = Field(
        ge=1, description="The current rule version, to check for concurrent edits."
    )
    config: CollectionRuleConfig


class CollectionRuleVersionOut(Schema):
    version: int
    configured_by_id: UUID
    configured_by: PersonRef
    created_at: datetime
    config: CollectionRuleConfig


class CollectionWorkerRef(Schema):
    id: UUID
    name: str


class LinkedEntityOut(Schema):
    """A record a collected file is (or would be) linked to."""

    id: UUID
    hrid: str
    type: str


class LinkedRunOut(Schema):
    """A run a collected file is (or would be) linked to."""

    id: UUID
    hrid: str
    action: str
    label: str = Field(description="Its action's label.")


def _current(rule: CollectionRule) -> CollectionRuleVersion:
    """The rule's current edition, read once for each rule a page lists (`_with_editions`)."""
    found: CollectionRuleVersion | None = getattr(rule, "current_edition", None)
    return found if found is not None else collection.edition(rule)


def _with_editions(rules: list[CollectionRule]) -> list[CollectionRule]:
    """Each rule with its current edition, and the worker its edition names, in two reads."""
    current = Q(pk__in=())
    for rule in rules:
        current |= Q(rule=rule, version=rule.version)
    editions = {
        row.rule_id: row
        for row in CollectionRuleVersion.objects.select_related("configured_by").filter(current)
    }
    for rule in rules:
        rule.current_edition = editions.get(rule.pk)  # type: ignore[attr-defined]
    chosen = {
        UUID(str(worker_id))
        for rule in rules
        if (worker_id := _current(rule).config.get("worker_id"))
    }
    names = {w.pk: w for w in Worker.objects.filter(pk__in=chosen).only("id", "name")}
    for rule in rules:
        worker_id = _current(rule).config.get("worker_id")
        rule.chosen_worker = names.get(UUID(str(worker_id))) if worker_id else None  # type: ignore[attr-defined]
    return rules


class CollectionRuleOut(Schema):
    id: UUID
    project_id: UUID
    version: int
    config: CollectionRuleConfig
    configured_by: PersonRef = Field(description="Who saved its current edition.")
    configured_at: datetime = Field(description="When its current edition was saved.")
    chosen_worker: CollectionWorkerRef | None = Field(
        description="The worker its edition names, when it names one rather than a label."
    )
    worker_id: UUID | None = Field(description="The worker collecting for it now.")
    worker_name: str = Field(description="That worker's name; empty when none is.")
    heartbeat_at: datetime | None
    last_collection_at: datetime | None
    backlog: int
    error: str
    quiet_notified: bool
    approved_at: datetime | None
    started_at: datetime | None
    preview_at: datetime | None
    effective_from: datetime | None
    paused: str = Field(
        description="Why it can't collect here until an Admin edits it, such as a rule "
        "imported from another deployment whose collector or location isn't here; empty "
        "when it can."
    )
    status: Literal["starting", "online", "unresponsive", "folder_not_found", "stopped", "paused"]

    @staticmethod
    def resolve_status(rule: CollectionRule) -> str:
        return collection.rule_status(rule)

    @staticmethod
    def resolve_effective_from(rule: CollectionRule) -> datetime | None:
        return collection.effective_date(
            rule, CollectionRuleConfig.model_validate(_current(rule).config)
        )

    @staticmethod
    def resolve_config(rule: CollectionRule) -> dict[str, Any]:
        return cast("dict[str, Any]", _current(rule).config)

    @staticmethod
    def resolve_configured_by(rule: CollectionRule) -> Any:  # noqa: ANN401 - a User
        return _current(rule).configured_by

    @staticmethod
    def resolve_configured_at(rule: CollectionRule) -> datetime:
        return _current(rule).created_at

    @staticmethod
    def resolve_chosen_worker(rule: CollectionRule) -> Worker | None:
        if not hasattr(rule, "chosen_worker"):
            _with_editions([rule])
        return cast("Worker | None", rule.chosen_worker)  # type: ignore[attr-defined]

    @staticmethod
    def resolve_worker_name(rule: CollectionRule) -> str:
        return rule.worker.name if rule.worker is not None else ""


class CollectionRuleToApproveOut(CollectionRuleOut):
    project: ProjectRef


class CollectionLinkOut(Schema):
    run_id: UUID | None
    entity_id: UUID | None
    entity: LinkedEntityOut | None = None
    run: LinkedRunOut | None = None
    created_at: datetime

    @staticmethod
    def resolve_entity(link: CollectionLink) -> Entity | None:
        return getattr(link, "linked_entity", None)

    @staticmethod
    def resolve_run(link: CollectionLink) -> dict[str, Any] | None:
        return getattr(link, "linked_run", None)


class CollectedFileOut(Schema):
    id: UUID
    file_id: UUID
    file_name: str = Field(alias="file.name")
    original_file_id: UUID | None = Field(
        description="The file first collected from the same source path, when this is a "
        "later version of it."
    )
    folder: str = Field(alias="source.folder")
    relative_path: str = Field(alias="source.relative_path")
    rule_id: UUID = Field(alias="source.rule_id")
    rule_version: int = Field(alias="edition.version")
    instrument: str
    worker_id: UUID | None = Field(
        description="The worker that observed it; null when that was another deployment's."
    )
    worker_name: str = Field(description="That worker's name, as it was then.")
    sha256: str
    size: int
    source_created_at: datetime | None
    source_changed_at: datetime | None
    first_seen_at: datetime | None
    source_modified_at: datetime
    observed_at: datetime
    collected_at: datetime
    acquisition_id: UUID | None
    acquisition_key: str | None = Field(
        description="Its acquisition's folder or shared prefix, as the rule's grouping found it."
    )
    original_id: UUID | None
    link: CollectionLinkOut | None

    @staticmethod
    def resolve_instrument(item: Collection) -> str:
        return str(item.edition.config["instrument"])

    @staticmethod
    def resolve_link(item: Collection) -> CollectionLink | None:
        return getattr(item, "link", None)

    @staticmethod
    def resolve_acquisition_key(item: Collection) -> str | None:
        return item.acquisition.key if item.acquisition is not None else None

    @staticmethod
    def resolve_original_file_id(item: Collection) -> UUID | None:
        return item.original.file_id if item.original is not None else None


def _run_out(run: ActionRun) -> dict[str, Any]:
    action = catalog.action(run.action)
    return {
        "id": run.pk,
        "hrid": run.hrid,
        "action": run.action,
        "label": (action.label or action.name) if action is not None else run.action,
    }


def _linked(
    rows: Iterable[Any], *, records: dict[UUID, Entity] | None = None
) -> tuple[dict[UUID, Entity], dict[UUID, dict[str, Any]]]:
    """The records and runs `rows` name by `entity_id` and `run_id`, each read once."""
    rows = list(rows)
    entity_ids = {row.entity_id for row in rows if row.entity_id is not None}
    run_ids = {row.run_id for row in rows if row.run_id is not None}
    found = records or {
        e.pk: e for e in Entity.objects.filter(pk__in=entity_ids).only("id", "hrid", "type")
    }
    runs = {
        run.pk: _run_out(run)
        for run in ActionRun.objects.filter(pk__in=run_ids).only("id", "hrid", "action")
    }
    return found, runs


def _with_links(items: list[Collection]) -> list[Collection]:
    links = [item.link for item in items if getattr(item, "link", None) is not None]
    records, runs = _linked(links)
    for link in links:
        link.linked_entity = records.get(link.entity_id) if link.entity_id else None  # type: ignore[attr-defined]
        link.linked_run = runs.get(link.run_id) if link.run_id else None  # type: ignore[attr-defined]
    return items


class CollectionFlagOut(Schema):
    id: UUID
    relative_path: str = Field(alias="source.relative_path")
    folder: str = Field(alias="source.folder")
    rule_version: int = Field(alias="edition.version")
    worker_id: UUID | None = Field(
        description="The worker that observed it; null when that was another deployment's."
    )
    worker_name: str = Field(description="That worker's name, as it was then.")
    kind: Literal["changed", "missing"]
    previous_sha256: str
    observed_sha256: str | None
    observed_at: datetime
    created_at: datetime


class CollectedFilters(PageParams):
    unmatched: bool = False
    acquisition: UUID | None = None


def _rule(project_id: UUID, rule_id: UUID) -> CollectionRule:
    found = (
        CollectionRule.objects.select_related("worker")
        .filter(project_id=project_id, pk=rule_id)
        .first()
    )
    if found is None:
        raise Problem(404, "No such collection rule.")
    return found


def _rules() -> Any:  # noqa: ANN401 - a QuerySet of CollectionRule
    return CollectionRule.objects.select_related("worker")


@router.get("/projects/{project_id}/collection-rules", response=Page[CollectionRuleOut])
def list_collection_rules(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    target = project(caller(request), project_id, MANAGE)
    found = page(_rules().filter(project=target), params)
    found["items"] = _with_editions(found["items"])
    return found


class CollectionWorkerOut(Schema):
    id: UUID
    name: str
    hostname: str
    labels: list[str]
    online: bool
    last_seen_at: datetime


#: A collector not heard from in this long reads as offline, as Compute → Workers says.
COLLECTOR_OFFLINE_AFTER = timedelta(minutes=2)


@router.get(
    "/projects/{project_id}/collection-workers",
    response=Page[CollectionWorkerOut],
    summary="The collectors a rule can name",
)
def list_collection_workers(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Approved instrument collectors whose teams and projects cover this project, by name:
    a rule names one of them, or one of their labels. Covered as a self-hosted worker's runs
    are (workers.covered): one of its teams' projects, unless it lists some of that team's
    projects and not this one."""
    target = project(caller(request), project_id, MANAGE)
    listed = Worker.projects.through.objects
    found = page_by(
        Worker.objects.filter(
            tier=workers.SELF_HOSTED,
            collection_only=True,
            admission=WorkerAdmission.APPROVED,
            revoked_at__isnull=True,
            teams=target.team_id,
        ).filter(
            Q(pk__in=listed.filter(project_id=target.pk).values("worker_id"))
            | ~Q(pk__in=listed.filter(project__team_id=target.team_id).values("worker_id"))
        ),
        params,
        by=("name", "pk"),
    )
    now = timezone.now()
    found["items"] = [
        {
            "id": w.pk,
            "name": w.name,
            "hostname": w.hostname,
            "labels": w.labels,
            "online": now - w.last_seen_at < COLLECTOR_OFFLINE_AFTER,
            "last_seen_at": w.last_seen_at,
        }
        for w in found["items"]
    ]
    return found


@router.get(
    "/compute/collection-rules",
    response=Page[CollectionRuleToApproveOut],
    summary="Collection rules waiting for a Compute admin",
)
def list_rules_to_approve(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """Every active project's rule whose current edition's source no Compute admin has
    approved yet, oldest first, with what a Compute admin approves: its project, instrument,
    folder, worker or label, mode and paths."""
    require(caller(request), Action.COMPUTE_MANAGE)
    found = page(
        _rules()
        .select_related("project")
        .filter(
            approved_at__isnull=True,
            version__gte=1,
            project__archived_at__isnull=True,
            # A paused rule waits for its project's Admin to edit it first.
            paused="",
        ),
        params,
    )
    found["items"] = _with_editions(found["items"])
    return found


@router.post("/projects/{project_id}/collection-rules", response={201: CollectionRuleOut})
def create_collection_rule(
    request: HttpRequest, project_id: UUID, payload: CollectionRuleConfig, response: HttpResponse
) -> Status[CollectionRule]:
    actor = caller(request)
    rule = collection.configure(project(actor, project_id, MANAGE), actor, payload)
    response["Location"] = f"/api/v1/projects/{project_id}/collection-rules/{rule.pk}"
    return Status(201, rule)


@router.get("/projects/{project_id}/collection-rules/{rule_id}", response=CollectionRuleOut)
def get_collection_rule(request: HttpRequest, project_id: UUID, rule_id: UUID) -> CollectionRule:
    project(caller(request), project_id, MANAGE)
    return _with_editions([_rule(project_id, rule_id)])[0]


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
    return page(
        CollectionRuleVersion.objects.select_related("configured_by").filter(rule=rule),
        params,
        newest_first=True,
    )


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
    listed = page(
        found.select_related("source", "edition", "link", "file", "original", "acquisition"),
        params,
        newest_first=True,
    )
    listed["items"] = _with_links(listed["items"])
    return listed


@router.get("/projects/{project_id}/files/{file_id}/collection", response=CollectedFileOut)
def get_file_collection(request: HttpRequest, project_id: UUID, file_id: UUID) -> Collection:
    project(caller(request), project_id, MANAGE)
    item = (
        Collection.objects.filter(source__rule__project_id=project_id, file_id=file_id)
        .select_related("source", "edition", "link", "file", "original", "acquisition")
        .first()
    )
    if item is None:
        raise Problem(404, "No collection evidence for this file.")
    return _with_links([item])[0]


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
        if payload.entity_id is not None:
            payload.entity_id = resolve.record_ids(actor, [payload.entity_id], project_id)[
                payload.entity_id
            ]
        return collection.link(target, item_id, payload, actor)
    except LookupError as error:
        raise Problem(404, str(error)) from error


class CollectionRuleControl(RequestBody):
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
    entity: LinkedEntityOut | None = Field(None, description="The record it would link to.")
    run: LinkedRunOut | None = Field(None, description="The run it would link to.")

    @staticmethod
    def resolve_entity(entry: CollectionPreviewEntry) -> Entity | None:
        return getattr(entry, "linked_entity", None)

    @staticmethod
    def resolve_run(entry: CollectionPreviewEntry) -> dict[str, Any] | None:
        return getattr(entry, "linked_run", None)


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
    collection.set_state(
        rule_id,
        payload.version,
        actor,
        payload.change,
    )
    return _with_editions([_rule(project_id, rule_id)])[0]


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
    listed = page(rows, params)
    records, runs = _linked(listed["items"])
    for entry in listed["items"]:
        entry.linked_entity = records.get(entry.entity_id) if entry.entity_id else None
        entry.linked_run = runs.get(entry.run_id) if entry.run_id else None
    return {
        **listed,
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

"""Page reads for the record UI. The resource endpoints remain independently usable."""

from collections import defaultdict
from typing import Any
from uuid import UUID

from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema

from iki_server.accounts.models import User
from iki_server.api import (
    apps,
    common,
    entities,
    folders,
    graph,
    notebooks,
    notifications,
    registries,
    request_lines,
    reviews,
    signatures,
)
from iki_server.api.common import caller
from iki_server.api.pagination import PageParams
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page, ProjectRef
from iki_server.components import places
from iki_server.components.installed import components
from iki_server.entities import access, app_specs, resolve, search
from iki_server.entities import folders as filing
from iki_server.entities import notebooks as notebook_entries
from iki_server.entities.models import Entity
from iki_server.notifications import watches
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_spec.model import CORE_ENTITY

router = Router(tags=["record pages"])

# The same number of apps the record's tab strip has room for.
_APP_TABS = 20
_LINEAGE_PER_DIRECTION = 8


class RecordPageParams(Schema):
    project_slug: str | None = Field(
        None, description="Whose record, when an entry's HRID names several.", max_length=100
    )


class ComponentTabOut(Schema):
    name: str
    label: str


class LineageReferenceOut(Schema):
    node: UUID
    on: UUID
    field: str


class RecordLineageOut(Schema):
    root: UUID
    entities: list[graph.GraphNodeOut]
    edges: list[LineageReferenceOut]


class RecordFilingOut(Schema):
    placements: list[folders.FolderMembership]
    projects: list[ProjectRef] = Field(
        description="Readable projects where the caller can file this record, owner first."
    )


class RecordPageOut(Schema):
    record: entities.EntityOut
    type: entities.EntityTypeOut | None
    watch: notifications.WatchOut | None
    apps: list[apps.EntityAppOut]
    components: list[ComponentTabOut]
    linked_count: int | None = Field(
        description="Readable links within one step, including those beyond the rail preview."
    )
    audit_count: int = Field(description="Revisions of this record and its registry entry.")
    lineage_preview: RecordLineageOut | None = Field(
        description="The Overview's one-step rail preview. Null if the graph timed out."
    )
    signatures: signatures.SignaturesOut
    filing: RecordFilingOut
    review_flow: entities.TypeFlowOut | None = Field(
        description="A reviewed record's type flow, drawn for the review flow it's pinned to in "
        "its project: as `GET /entity-types/{name}/flow?project=&procedure=&flow=` answers. "
        "Null for a record that isn't pinned to one."
    )
    review_assignments: reviews.ReviewAssignmentsOut | None = Field(
        description="Who reviews each of its signed review stages: as `GET "
        "/entities/{ref}/review-assignments` answers. Null for a record with none."
    )


def _record(me: User, ref: str, params: RecordPageParams) -> Entity:
    project_id = None
    if params.project_slug is not None:
        project_id = (
            permissions.visible_projects(me)
            .filter(slug=params.project_slug)
            .values_list("pk", flat=True)
            .first()
        )
        if project_id is None:
            raise Problem(404, "There’s no such project, or you can’t see it.")
    return resolve.find(me, ref, project_id)


def _review_flow(me: User, entity: Entity, record: dict[str, Any]) -> dict[str, Any] | None:
    """Its states and header badges name a reviewed record's states as its pinned flow does
    ("QA released"): read with the page, so they're right as it's drawn, not a moment later."""
    procedure = record["values"].get("review_procedure")
    flow = record["values"].get("review_flow")
    found = entities._types().get(entity.type)
    if found is None or not isinstance(procedure, str) or not isinstance(flow, str):
        return None
    owner = record["owner_project"]
    try:
        readable = common.project(me, owner.pk, Action.PROJECT_READ) if owner else None
        return entities.type_flow(entity.type, found.label or found.name, readable, procedure, flow)
    except Problem:
        return None


def _review_assignments(me: User, entity: Entity) -> dict[str, Any] | None:
    found = reviews.review_assignments(me, entity)
    return found if found["stages"] else None


def _component_tabs(me: User, entity: Entity) -> list[dict[str, str]]:
    tabs = []
    for name, component in sorted(components().items()):
        slot = places.tab_for(component, entity.type)
        if slot is None:
            continue
        if slot.type == CORE_ENTITY:
            try:
                with search.time_limit():
                    _, matches = places.found(me, component, places.Place(entity=entity.pk), None)
                    if not matches.exists():
                        continue
            except (places.NotFound, places.Refused, places.Misdeclared, search.TooSlow):
                # Retain the tab so its own page can explain a failed search.
                pass
        tabs.append({"name": name, "label": slot.label})
    return tabs


def _lineage(me: User, entity: Entity) -> tuple[int | None, dict[str, Any] | None]:
    try:
        preview = graph.record_graph(
            me, entity, graph.GraphParams(project=None, up=1, down=1), preview=True
        )
    except Problem as error:
        if error.code != "search_too_slow":
            raise
        return None, None

    # The rail groups a registry entry and its project records by HRID and direction.
    # Include all candidates in the displayed groups, so it can prefer the own-project
    # record and keep the field labels on the aliases.
    groups: dict[int, dict[str, list[dict[str, Any]]]] = {
        -1: defaultdict(list),
        1: defaultdict(list),
    }
    for node in preview["entities"]:
        if node["at"] != 0:
            groups[node["at"]][node["hrid"]].append(node)
    shown = [
        node
        for direction in groups.values()
        for group in list(direction.values())[:_LINEAGE_PER_DIRECTION]
        for node in group
    ]
    ids = {node["id"] for node in shown}
    root = preview["root"]
    edges = [
        edge
        for edge in preview["edges"]
        if edge["kind"] == "reference"
        and edge["field"]
        and (
            (edge["node"] == root and edge["on"] in ids)
            or (edge["on"] == root and edge["node"] in ids)
        )
    ]
    return sum(map(len, groups.values())), {"root": root, "entities": shown, "edges": edges}


@router.get(
    "/entities/{ref}/page",
    response=RecordPageOut,
    summary="The record and what its page header shows",
    by_alias=True,
)
def record_page(
    request: HttpRequest, ref: str, params: Query[RecordPageParams], response: HttpResponse
) -> dict[str, Any]:
    """The current record with its permissions, type, watch state, and tab labels and
    counts. Audit history, full lineage and the contents of other tabs are separate reads."""
    me = caller(request)
    with access.projects_read_now(me):
        return _record_page(me, ref, params, response)


def _record_page(
    me: User, ref: str, params: RecordPageParams, response: HttpResponse
) -> dict[str, Any]:
    entity = _record(me, ref, params)
    # The record's reference lookups start with a known set of record keys.
    with search.time_limit(0, indexed_joins=True):
        record = entities._one(me, entity, response)
    # The record's revision is a write precondition, not a validator for caller-specific
    # data such as watch state or the accessible neighbours.
    del response["ETag"]
    response["Cache-Control"] = "no-store"
    found_type = entities._types().get(entity.type)
    linked_count, preview = _lineage(me, entity)
    entry = record["entry"]
    projects = [p for p in record["projects"] if p.archived_at is None]
    permissions.remember_roles(me, projects)
    return {
        "record": record,
        "type": entities._type_out(found_type) if found_type is not None else None,
        "watch": notifications._watch_out(watches.of(me, entity))
        if record["owner_project"] is not None
        else None,
        "apps": [
            apps._app_out(app)
            for app in app_specs.about(me, entity).order_by(*app_specs.BY_NAME)[:_APP_TABS]
        ],
        "components": _component_tabs(me, entity),
        "linked_count": linked_count,
        "audit_count": entity.revision + (entry["revision"] if entry else 0),
        "lineage_preview": preview,
        "signatures": signatures.record_signatures(me, entity),
        "review_flow": _review_flow(me, entity, record),
        "review_assignments": _review_assignments(me, entity),
        "filing": {
            "placements": folders.placement_paths(
                list(filing.placements(me, entity).order_by("pk"))
            ),
            "projects": [
                p for p in projects if permissions.can(me, permissions.Action.PROJECT_EDIT, p)
            ],
        },
    }


class RecordOverviewOut(Schema):
    provenance: dict[str, entities.RevisionOut]
    projects: Page[entities.EntityProjectOut]
    origins: Page[entities.OriginOut]
    makings: Page[entities.MakingOut]
    bundles: Page[entities.BundleOriginOut]
    entry_records: list[registries.EntryRecordOut]
    mentioned_in: Page[notebooks.NotebookMentionOut] = Field(
        description="The first notebook entries you can read whose latest revision mentions "
        "it, or shows it as a record block: as `GET /notebook-references/{id}/mentioned-in`."
    )
    sent_in: request_lines.SentInPage = Field(
        description="The first requests it went on that you can read, newest first: as "
        "`GET /entities/{ref}/request-lines`."
    )
    used_by: Page[notebooks.NotebookUsedByOut] | None = Field(
        None,
        description="For a notebook entry, the first later entries you can read that used "
        "what it made: as `GET /notebook-entries/{ref}/used-by`. Null for other records.",
    )


@router.get(
    "/entities/{ref}/overview",
    response=RecordOverviewOut,
    summary="The sources and project details shown on a record's Overview tab",
    by_alias=True,
)
def record_overview(request: HttpRequest, ref: str, response: HttpResponse) -> dict[str, Any]:
    """The first page of each of the Overview's source lists, with their cursors.
    The full collections can be read separately."""
    me = caller(request)
    entity = resolve.find(me, ref)
    first = PageParams(cursor=None, limit=50)
    response["Cache-Control"] = "no-store"
    return {
        "provenance": entities.record_provenance(me, entity),
        "projects": entities.record_projects(me, entity, first),
        "origins": entities.record_origins(me, entity, first),
        "makings": entities.record_makings(me, entity, first),
        "bundles": entities.record_bundle_origins(me, entity, first),
        "entry_records": registries.entry_records(me, entity.entry_id) if entity.entry_id else [],
        "mentioned_in": notebooks.mentioned_in(me, entity.pk, PageParams(cursor=None, limit=20)),
        "sent_in": request_lines.sent_in(me, entity, PageParams(cursor=None, limit=20)),
        "used_by": notebooks.used_by(me, entity, PageParams(cursor=None, limit=20))
        if notebook_entries.is_entry(entity.type)
        else None,
    }

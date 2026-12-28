"""The shared project header and the first reads for its Overview and Entities tabs."""

from typing import Any
from uuid import UUID

from django.http import HttpRequest, HttpResponse
from ninja import Router, Schema

from iki_server.amounts import stock
from iki_server.api import apps, components, costs, entities, projects, requests, searches
from iki_server.api.common import caller, project
from iki_server.api.pagination import PageParams
from iki_server.api.problems import Problem
from iki_server.api.schemas import ProjectMemberOut, ProjectOut, ProjectRef, ProjectRoleOut
from iki_server.components.installed import components as installed_components
from iki_server.entities import access
from iki_server.entities import requests as lab_requests
from iki_server.entities.models import Request
from iki_server.notifications import services as notifications
from iki_server.org import permissions
from iki_server.org.models import Project, ProjectRole
from iki_server.org.permissions import Action
from iki_server.runs import triggers, workflows
from iki_server.runs.models import ProjectTrigger
from iki_server.searches import services as saved_searches
from iki_server.webhooks.models import Webhook

router = Router(tags=["project pages"])


class ProjectPageOut(Schema):
    project: ProjectOut
    role: ProjectRoleOut | None
    member_count: int
    has_admin: bool
    members_preview: list[ProjectMemberOut]
    counts: entities.CountsOut | None
    request_count: int | None
    intake: requests.IntakeOut | None
    receives_requests: bool
    sends_requests: bool
    has_stock: bool
    can_choose_notifications: bool


@router.get(
    "/projects/{project_id}/page", response=ProjectPageOut, summary="A project's page header"
)
def project_page(request: HttpRequest, project_id: UUID, response: HttpResponse) -> dict[str, Any]:
    """The project, tab counts, and the caller's role. Project data is for members."""
    me = caller(request)
    found = permissions.visible_projects(me).filter(pk=project_id).first()
    if found is None:
        raise Problem(404, "There’s no such project, or you can’t see it.")
    response["Cache-Control"] = "no-store"
    role = permissions.project_role(me, found)
    can_read = permissions.can(me, Action.PROJECT_READ, found)
    members = found.memberships.all()
    counts = entities.record_counts(me, found.pk) if can_read else None
    types = entities._types()
    request_types = [name for name in types if lab_requests.spec_of(name) is not None]
    request_counts = (
        [row["count"] for row in counts["types"] if row["type"] in request_types] if counts else []
    )
    intake = lab_requests.intake_of(found) if can_read and request_types else None
    sent = received = False
    if intake is not None:
        visible = access.visible(me)
        sent = Request.objects.filter(entity__owner_project=found).exists() or (
            visible.filter(owner_project=found, type__in=request_types).exists()
        )
        received = (
            bool(intake.types)
            or Request.objects.filter(service=found, entity__in=visible.values("pk")).exists()
        )

    return {
        "project": found,
        "role": projects.role_out(role) if role else None,
        "member_count": members.count(),
        "has_admin": members.filter(role=ProjectRole.ADMIN).exists(),
        "members_preview": list(projects._memberships(found).order_by("pk")[:12])
        if can_read
        else [],
        "counts": counts,
        "request_count": sum(request_counts) if counts and None not in request_counts else None,
        "intake": requests._intake_out(found, intake) if intake else None,
        "receives_requests": received,
        "sends_requests": sent,
        "has_stock": bool(stock.catalogues()),
        "can_choose_notifications": can_read
        and any(kind.declared for kind in notifications.kinds_for(me)),
    }


class ProjectAutomationOut(Schema):
    workflows: int
    triggers: int
    triggers_on: int
    webhooks: int | None


class ProjectOverviewOut(Schema):
    changes: list[entities.ProjectChangeOut]
    dashboard: apps.DashboardOut
    automation: ProjectAutomationOut
    costs: costs.ProjectCostSummaryOut
    has_plugin_panels: bool


@router.get(
    "/projects/{project_id}/overview",
    response=ProjectOverviewOut,
    summary="The cards on a project's Overview tab",
    by_alias=True,
)
def project_overview(
    request: HttpRequest, project_id: UUID, response: HttpResponse
) -> dict[str, Any]:
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_READ)
    response["Cache-Control"] = "no-store"
    installed = triggers.triggers()
    return {
        "changes": entities.recent_project_changes(me, found.pk, PageParams(cursor=None, limit=8))[
            "items"
        ],
        "dashboard": apps._dashboard_out(me, found),
        "automation": {
            "workflows": len(workflows.workflows()),
            "triggers": len(installed),
            "triggers_on": ProjectTrigger.objects.filter(
                project=found, trigger__in=installed, enabled=True
            ).count(),
            "webhooks": Webhook.objects.filter(project=found).count()
            if permissions.can(me, Action.PROJECT_WEBHOOKS_MANAGE, found)
            else None,
        },
        "costs": costs.project_cost_summary(found, costs.ProjectParams.model_validate({})),
        "has_plugin_panels": any(
            component.entities and any(slot.slot == "project.page" for slot in component.slots)
            for component in installed_components().values()
        ),
    }


class ProjectEntitiesOut(Schema):
    types: list[entities.EntityTypeOut]
    views: list[components.ComponentOut]
    saved_searches: list[searches.SavedSearchOut]
    sent_to: list[ProjectRef]


@router.get(
    "/projects/{project_id}/entities-page",
    response=ProjectEntitiesOut,
    summary="The filters and views on a project's Entities tab",
    by_alias=True,
)
def project_entities(
    request: HttpRequest, project_id: UUID, response: HttpResponse
) -> dict[str, Any]:
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_READ)
    response["Cache-Control"] = "no-store"
    sent_to = Request.objects.filter(entity__owner_project=found).values("service_id")
    return {
        "types": [entities._type_out(t) for _, t in sorted(entities._types().items())],
        "views": [
            components._out(component)
            for _, component in sorted(installed_components().items())
            if any(slot.slot == "search.results" for slot in component.slots)
        ],
        "saved_searches": [
            searches._out(me, saved)
            for saved in saved_searches.visible(me, found)
            .select_related("project__team", "created_by")
            .order_by("name", "pk")
        ],
        "sent_to": list(Project.objects.filter(pk__in=sent_to).order_by("name", "pk")),
    }

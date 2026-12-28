"""Projects and who has access to them."""

from typing import Any, Literal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import BooleanField, Count, Exists, ExpressionWrapper, OuterRef, Q, QuerySet
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema, Status

from iki_server.api.common import caller, person, project, require, team
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page, page_by, page_sorted
from iki_server.api.problems import Problem
from iki_server.api.schemas import (
    LabRoleOut,
    LabRolesIn,
    Page,
    ProjectIn,
    ProjectMemberOut,
    ProjectOut,
    ProjectPatch,
    ProjectRoleOut,
    RoleIn,
    TeamRef,
    parse_role,
)
from iki_server.audit import log as audit
from iki_server.entities.models import Entity
from iki_server.org import lab_roles, permissions, registries, services
from iki_server.org.calendar import ZONE_ERROR, validate_zone, zone_names
from iki_server.org.models import (
    PROJECT_ROLE_DESCRIPTIONS,
    Project,
    ProjectMembership,
    ProjectRole,
    Registry,
    Team,
)
from iki_server.org.permissions import Action
from iki_server.setup.models import Installation

router = Router(tags=["projects"])


class DeploymentCalendar(RequestBody):
    time_zone: str = Field(description="The IANA time zone assigned to new projects by default.")


class TimeZones(Schema):
    zones: list[str] = Field(description="IANA time zone names: UTC, then each region's by name.")


def _valid_zone(value: str) -> str:
    try:
        validate_zone(value)
    except ValidationError:
        raise Problem(
            422,
            ZONE_ERROR,
            code="validation_failed",
            errors=[{"pointer": "#/time_zone", "detail": ZONE_ERROR}],
        ) from None
    return value


@router.get("/time-zones", response=TimeZones, summary="Time zones a project can use")
def time_zones(request: HttpRequest) -> dict[str, list[str]]:
    """The IANA time zones pickers offer, in order: UTC, then each region's by name. Any
    IANA name is accepted where a time zone is set; these are the ones people choose from."""
    caller(request)
    return {"zones": list(zone_names())}


@router.get("/deployment/calendar", response=DeploymentCalendar)
def deployment_calendar(request: HttpRequest) -> dict[str, str]:
    caller(request)
    return {"time_zone": Installation.get().time_zone}


@router.patch("/deployment/calendar", response=DeploymentCalendar)
def change_deployment_calendar(request: HttpRequest, payload: DeploymentCalendar) -> dict[str, str]:
    me = caller(request)
    require(me, Action.ORG_MANAGE)
    zone = _valid_zone(payload.time_zone)
    with transaction.atomic():
        installation = Installation.locked()
        previous = installation.time_zone
        if previous != zone:
            installation.time_zone = zone
            installation.save(update_fields=["time_zone", "updated_at"])
            audit.record(
                "deployment.time_zone_changed", actor=me, data={"from": previous, "to": zone}
            )
    return {"time_zone": zone}


ProjectSort = Literal["created_at", "name"]


class ProjectFilters(PageParams):
    team: UUID | None = None
    slug: str | None = Field(None, description="The project's address, as in its page's URL.")
    archived: bool | None = None
    member: bool | None = Field(
        None, description="true: only projects you have a role in. Org Admins see all names."
    )
    sort: ProjectSort = Field(
        "created_at",
        description="created_at: oldest first. name: archived ones last, then by team and name, "
        "as people browse them.",
    )


def _reload(user: Any, found: Project) -> Project:  # noqa: ANN401
    permissions.forget(user)
    return project(user, found.pk)


@router.get(
    "/project-roles", response=Page[ProjectRoleOut], summary="The project roles, lowest first"
)
def project_roles(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """Each role includes everything the roles before it can do."""
    caller(request)
    found = page_sorted(ProjectRole, params, by=("rank",), key=lambda r: (int(r),))
    return {
        **found,
        "items": [role_out(role) for role in found["items"]],
    }


def role_out(role: ProjectRole) -> dict[str, str]:
    return {
        "name": role.name.lower(),
        "label": role.label,
        "description": PROJECT_ROLE_DESCRIPTIONS[role],
    }


@router.get("/lab-roles", response=Page[LabRoleOut], summary="The lab roles plugins declare")
def list_lab_roles(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """Named roles such as QA (ADR 0116), which a project's Admins give its members beside
    their project role, and what each lets its holders do. A lab role grants nothing by
    itself."""
    caller(request)
    labels = lab_roles.labels()
    found = page_sorted(lab_roles.declared().items(), params, by=("name",), key=lambda r: (r[0],))
    return {
        **found,
        "items": [
            {
                "name": name,
                "label": labels[name],
                "description": role.description,
                "plugin": role.plugin,
                "uses": lab_roles.uses(name),
            }
            for name, role in found["items"]
        ],
    }


@router.get("/projects", response=Page[ProjectOut], summary="Projects you can see")
def list_projects(request: HttpRequest, filters: Query[ProjectFilters]) -> dict[str, Any]:
    me = caller(request)
    projects: QuerySet[Project] = permissions.visible_projects(me).select_related(
        "regulated_changed_by"
    )
    if filters.team:
        projects = projects.filter(team_id=filters.team)
    if filters.slug:
        projects = projects.filter(slug=filters.slug)
    if filters.archived is not None:
        projects = projects.filter(archived_at__isnull=not filters.archived)
    if filters.member is not None:
        projects = projects.filter(my_role__isnull=not filters.member)  # type: ignore[misc]
    if permissions.can(me, Action.REGISTRIES_MANAGE):
        # Whether each may still move to another registry.
        projects = projects.annotate(
            has_entities=Exists(Entity.objects.filter(owner_project=OuterRef("pk")))
        )
    if filters.sort == "name":
        found = page_by(
            projects.annotate(
                sort_archived=ExpressionWrapper(
                    Q(archived_at__isnull=False), output_field=BooleanField()
                )
            ),
            filters,
            by=("sort_archived", "team__name", "name", "pk"),
        )
    else:
        found = page(projects, filters)
    # What the caller may do in each, decided for the whole page at once.
    permissions.remember_roles(me, found["items"])
    return found


@router.post("/projects", response={201: ProjectOut}, summary="Create a project")
def create_project(request: HttpRequest, payload: ProjectIn) -> Status[Project]:
    """Any member of the team can create a project in it, and becomes its Admin."""
    me = caller(request)
    owner = team(me, payload.team, Action.PROJECT_CREATE)
    chosen = None
    if payload.registry is not None:
        chosen = registries.for_team(owner).filter(pk=payload.registry).first()
        if chosen is None:
            raise Problem(
                422,
                f"That isn’t a registry {owner.name}’s projects may be in.",
                code="validation_failed",
                errors=[{"pointer": "#/registry", "detail": "isn't one the team may use."}],
            )
    created = services.create_project(
        owner,
        payload.name.strip(),
        payload.description,
        by=me,
        registry=chosen,
        time_zone=_valid_zone(payload.time_zone) if payload.time_zone is not None else None,
    )
    return Status(201, _reload(me, created))


@router.get("/projects/{project_id}", response=ProjectOut, summary="A project")
def get_project(request: HttpRequest, project_id: UUID) -> Project:
    return project(caller(request), project_id)


@router.patch(
    "/projects/{project_id}",
    response=ProjectOut,
    summary="Change project settings, require correction reasons, archive or restore",
)
def patch_project(request: HttpRequest, project_id: UUID, payload: ProjectPatch) -> Project:
    """Archived projects are read-only: restore one (``archived: false``) to change it,
    in the same request if you like. Whether its entities may be shared can change either
    way, since restricting it only protects them. A project Admin may enable regulated
    corrections. Only an Org Admin may disable them. Give a reason for either change."""
    me = caller(request)
    if payload.regulated is False and payload.model_fields_set <= {"regulated", "reason"}:
        found = project(me, project_id)
        require(me, Action.ORG_MANAGE)
    elif payload.registry is not None and payload.model_fields_set <= {"registry", "reason"}:
        # Org Admins choose registries, with or without a role in the project.
        found = project(me, project_id)
    else:
        found = project(me, project_id, Action.PROJECT_MANAGE)
    edits = payload.name is not None or payload.description is not None
    with transaction.atomic():
        if payload.registry is not None and payload.registry != found.registry_id:
            require(me, Action.REGISTRIES_MANAGE)
            chosen = Registry.objects.filter(pk=payload.registry).first()
            if chosen is None:
                raise Problem(
                    422,
                    "There’s no such registry.",
                    code="validation_failed",
                    errors=[{"pointer": "#/registry", "detail": "isn't a registry."}],
                )
            registries.set_project_registry(found, chosen, by=me)
        if payload.archived is False and found.is_archived:
            services.set_project_archived(found, False, by=me)
        if edits:
            if found.is_archived:
                raise services.Refused("Restore the project before changing it.")
            services.update_project(
                found,
                payload.name.strip() if payload.name is not None else found.name,
                payload.description if payload.description is not None else found.description,
                by=me,
            )
        if payload.time_zone is not None:
            services.set_project_time_zone(found, _valid_zone(payload.time_zone), by=me)
        if payload.regulated is not None:
            services.set_project_regulated(
                found, payload.regulated, by=me, reason=payload.reason or ""
            )
        if payload.allow_sharing is not None:
            services.set_project_sharing(found, payload.allow_sharing, by=me)
        if payload.archived is True and not found.is_archived:
            services.set_project_archived(found, True, by=me)
    return _reload(me, found)


def _memberships(found: Project) -> QuerySet[ProjectMembership]:
    return (
        found.memberships.select_related("user", "team")
        .prefetch_related("lab_roles__granted_by")
        .annotate(team_size=Count("team__memberships"))
    )


@router.get(
    "/projects/{project_id}/members", response=Page[ProjectMemberOut], summary="Who has access"
)
def list_project_members(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Each grant goes to one person (or service account) or to a whole team."""
    return page(_memberships(project(caller(request), project_id)), params)


@router.put(
    "/projects/{project_id}/members/users/{user_id}",
    response=ProjectMemberOut,
    summary="Give someone a role",
)
def grant_user(
    request: HttpRequest, project_id: UUID, user_id: UUID, payload: RoleIn
) -> ProjectMembership:
    """Replaces their direct grant, if any. Their teams' grants still apply."""
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_MEMBERS_MANAGE)
    membership = services.grant_project_role(
        found, parse_role(payload.role), user=person(user_id), by=me
    )
    return _memberships(found).get(pk=membership.pk)


@router.put(
    "/projects/{project_id}/members/teams/{team_id}",
    response=ProjectMemberOut,
    summary="Give a whole team a role",
)
def grant_team(
    request: HttpRequest, project_id: UUID, team_id: UUID, payload: RoleIn
) -> ProjectMembership:
    """Everyone in the team gets the role, including people who join it later."""
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_MEMBERS_MANAGE)
    grantee = _team_for_grant(team_id)
    membership = services.grant_project_role(found, parse_role(payload.role), team=grantee, by=me)
    return _memberships(found).get(pk=membership.pk)


@router.get(
    "/projects/{project_id}/grantable-teams",
    response=Page[TeamRef],
    summary="Teams you could give access",
)
def grantable_teams(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Any active team without a grant yet, whether or not you belong to it."""
    found = project(caller(request), project_id, Action.PROJECT_MEMBERS_MANAGE)
    granted = found.memberships.filter(team__isnull=False).values("team")
    return page(Team.objects.filter(archived_at__isnull=True).exclude(pk__in=granted), params)


def _team_for_grant(team_id: UUID) -> Team:
    # Like the members page: any team can be granted access, whether or not
    # the caller belongs to it, except archived ones.
    grantee = Team.objects.filter(pk=team_id).first()
    if grantee is None:
        raise Problem(404, "No such team.")
    if grantee.is_archived:
        raise services.Refused(f"{grantee.name} is archived.")
    return grantee


@router.put(
    "/projects/{project_id}/members/{membership_id}/lab-roles",
    response=ProjectMemberOut,
    summary="Set a grant's lab roles",
)
def set_lab_roles(
    request: HttpRequest, project_id: UUID, membership_id: UUID, payload: LabRolesIn
) -> ProjectMembership:
    """Gives the person or team exactly these lab roles here, beside their role (ADR 0116):
    roles it has that aren't listed are taken away. Each change is audited, and a person is
    told."""
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_MEMBERS_MANAGE)
    membership = _memberships(found).filter(pk=membership_id).first()
    if membership is None:
        raise Problem(404, "No such grant in this project.")
    held = set(membership.lab_roles.values_list("role", flat=True))
    declared = lab_roles.declared()
    errors = [
        {"pointer": f"#/roles/{i}", "detail": "isn't a lab role any installed plugin declares."}
        for i, role in enumerate(payload.roles)
        if role not in declared and role not in held
    ]
    if errors:
        raise Problem(422, "Those aren't all lab roles.", code="validation_failed", errors=errors)
    services.set_lab_roles(membership, set(payload.roles), by=me)
    permissions.forget(me)
    return _memberships(found).get(pk=membership.pk)


@router.delete(
    "/projects/{project_id}/members/{membership_id}",
    response={204: None},
    summary="Remove a grant",
)
def remove_project_member(
    request: HttpRequest, project_id: UUID, membership_id: UUID
) -> Status[None]:
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_MEMBERS_MANAGE)
    membership = _memberships(found).filter(pk=membership_id).first()
    if membership is None:
        raise Problem(404, "No such grant in this project.")
    services.remove_project_membership(membership, by=me)
    return Status(204, None)

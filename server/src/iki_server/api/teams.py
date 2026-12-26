"""Teams and their members."""

from typing import Annotated, Any
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Prefetch
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema, Status

from iki_server.api.common import caller, person, require, team
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import (
    Page,
    ProjectRef,
    ProjectRoleName,
    TeamDetailOut,
    TeamIn,
    TeamMemberOut,
    TeamOut,
    TeamPatch,
    TeamRoleName,
    role_name,
)
from iki_server.org import permissions, roster, services
from iki_server.org.models import Team, TeamMembership, TeamRole
from iki_server.org.permissions import Action
from iki_server.org.services import RosterOperation

router = Router(tags=["teams"])

#: A preview's plan (ADR 0365): the change is made only if it still does what that showed.
Reviewed = Annotated[
    str | None,
    Query(
        pattern="^[0-9a-f]{64}$",
        description="The `plan` of the preview you reviewed. The change is made only if it "
        "still does what that preview showed; otherwise nothing changes (409 "
        "`roster_plan_changed`): preview it again. Without it, it's made as things are now.",
    ),
]


def _plan_changed(error: services.RosterPlanChanged) -> Problem:
    return Problem(409, str(error), code="roster_plan_changed")


class TeamFilters(PageParams):
    slug: str | None = Field(None, description="The team's address, as in its page's URL.")
    archived: bool | None = None
    can_create_projects: bool | None = Field(
        None, description="true: only the teams you may create projects in."
    )


@router.get("/teams", response=Page[TeamOut], summary="Teams you can see")
def list_teams(request: HttpRequest, filters: Query[TeamFilters]) -> dict[str, Any]:
    """Org Admins see every team; others see the teams they belong to."""
    me = caller(request)
    teams = (
        permissions.visible_teams(me)
        .annotate(member_count=Count("memberships", distinct=True))
        .prefetch_related(
            Prefetch("scim_groups", to_attr="linked_group_list"),
            Prefetch(
                "memberships",
                queryset=TeamMembership.objects.filter(role=TeamRole.ADMIN)
                .select_related("user")
                .order_by("user__name", "user__email"),
                to_attr="admin_list",
            ),
            Prefetch(
                "memberships",
                queryset=TeamMembership.objects.filter(user=me),
                to_attr="my_membership_list",
            ),
        )
    )
    if filters.slug is not None:
        teams = teams.filter(slug=filters.slug)
    if filters.archived is not None:
        teams = teams.filter(archived_at__isnull=not filters.archived)
    if filters.can_create_projects is not None:
        creatable = permissions.teams_for_new_project(me).values("pk")
        teams = (
            teams.filter(pk__in=creatable)
            if filters.can_create_projects
            else teams.exclude(pk__in=creatable)
        )
    result = page(teams, filters)
    for item in result["items"]:
        item.linked_group_names = [g.display_name for g in item.linked_group_list]
    return result


@router.post("/teams", response={201: TeamOut}, summary="Create a team")
def create_team(request: HttpRequest, payload: TeamIn) -> Status[Team]:
    me = caller(request)
    require(me, Action.TEAM_CREATE)
    return Status(201, services.create_team(payload.name.strip(), payload.description, by=me))


@router.get("/teams/{team_id}", response=TeamDetailOut, summary="A team")
def get_team(request: HttpRequest, team_id: UUID) -> Team:
    return team(caller(request), team_id)


@router.patch("/teams/{team_id}", response=TeamOut, summary="Rename, describe, archive or restore")
def patch_team(request: HttpRequest, team_id: UUID, payload: TeamPatch) -> Team:
    me = caller(request)
    found = team(me, team_id, Action.TEAM_MANAGE)
    with transaction.atomic():
        if payload.name is not None or payload.description is not None:
            services.update_team(
                found,
                payload.name.strip() if payload.name is not None else found.name,
                payload.description if payload.description is not None else found.description,
                by=me,
            )
        if payload.archived is not None and payload.archived != found.is_archived:
            services.set_team_archived(found, payload.archived, by=me)
    return found


@router.get("/teams/{team_id}/members", response=Page[TeamMemberOut], summary="A team's members")
def list_team_members(
    request: HttpRequest, team_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    found = team(caller(request), team_id)
    return page(found.memberships.select_related("user", "added_by"), params)


@router.put(
    "/teams/{team_id}/members/{user_id}", response=TeamMemberOut, summary="Add someone to a team"
)
def add_member(
    request: HttpRequest, team_id: UUID, user_id: UUID, plan: Reviewed = None
) -> TeamMembership:
    """Refused while identity provider groups decide the team's members."""
    me = caller(request)
    found = team(me, team_id, Action.TEAM_ROSTER_MANAGE)
    try:
        return services.add_team_member(found, person(user_id), by=me, reviewed=plan)
    except services.RosterPlanChanged as error:
        raise _plan_changed(error) from None


@router.delete(
    "/teams/{team_id}/members/{user_id}", response={204: None}, summary="Remove someone from a team"
)
def remove_team_member(
    request: HttpRequest, team_id: UUID, user_id: UUID, plan: Reviewed = None
) -> Status[None]:
    me = caller(request)
    found = team(me, team_id, Action.TEAM_ROSTER_MANAGE)
    try:
        removed = services.remove_team_member(found, person(user_id), by=me, reviewed=plan)
    except services.RosterPlanChanged as error:
        raise _plan_changed(error) from None
    if not removed:
        raise Problem(404, "That person isn’t in the team.")
    return Status(204, None)


class TeamRoleIn(RequestBody):
    role: TeamRoleName


@router.put(
    "/teams/{team_id}/members/{user_id}/role",
    response=TeamMemberOut,
    summary="Appoint or remove a Team Admin",
)
def set_member_role(
    request: HttpRequest, team_id: UUID, user_id: UUID, payload: TeamRoleIn
) -> TeamMembership:
    """Only Org Admins can change the role of an existing team member."""
    me = caller(request)
    found = team(me, team_id, Action.TEAM_MANAGE)
    membership = services.set_team_role(found, person(user_id), TeamRole(payload.role), by=me)
    if membership is None:
        raise Problem(404, "That person isn’t in the team.")
    return membership


class TeamRosterPreviewIn(RequestBody):
    operation: RosterOperation
    assignment_cursor: str | None = Field(
        None, description="The previous preview’s next_assignment_cursor.", max_length=1024
    )


class TeamRosterProjectImpact(Schema):
    project: ProjectRef
    role_before: ProjectRoleName | None
    role_after: ProjectRoleName | None
    lab_roles_gained: list[str]
    lab_roles_lost: list[str]

    @staticmethod
    def resolve_role_before(impact: roster.ProjectImpact) -> ProjectRoleName | None:
        return role_name(impact.role_before)

    @staticmethod
    def resolve_role_after(impact: roster.ProjectImpact) -> ProjectRoleName | None:
        return role_name(impact.role_after)


class TeamRosterAssignmentImpact(Schema):
    id: UUID = Field(description="ID of the assigned record.")
    hrid: str
    type: str
    project_id: UUID = Field(description="The project whose members can do this assignment.")
    field: str
    field_label: str
    required_lab_role: str | None
    eligible_after: bool
    stage: str | None = Field(None, description="The pinned stage of a review assignment.")
    review_assignment_id: UUID | None = Field(None, description="ID of the review assignment.")


class TeamRosterPreviewOut(Schema):
    changes_membership: bool
    projects: list[TeamRosterProjectImpact]
    assignments: list[TeamRosterAssignmentImpact] = Field(
        description="Open work and pinned review assignments whose eligibility would change, "
        "among records the caller can read. At most 100 per page."
    )
    next_assignment_cursor: str | None
    plan: str = Field(
        description="What the change does to the person's access, as a digest. Send it as "
        "`plan` when making the change, so it's made only if it still does this."
    )


@router.post(
    "/teams/{team_id}/members/{user_id}/preview",
    response=TeamRosterPreviewOut,
    summary="Preview a proposed roster change",
)
def preview_member_change(
    request: HttpRequest, team_id: UUID, user_id: UUID, payload: TeamRosterPreviewIn
) -> roster.Preview:
    """Shows changes in the person's effective roles and named open work without saving."""
    me = caller(request)
    found = team(me, team_id, Action.TEAM_ROSTER_MANAGE)
    try:
        return roster.preview(
            found,
            person(user_id),
            payload.operation,
            by=me,
            assignment_cursor=payload.assignment_cursor,
        )
    except roster.BadCursor as error:
        raise Problem(
            422,
            "That cursor doesn’t belong to this roster preview.",
            errors=[{"pointer": "#/assignment_cursor", "detail": "Use this preview’s cursor."}],
        ) from error

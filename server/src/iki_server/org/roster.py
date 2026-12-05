"""Preview the access and named work affected by a change to a team roster."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

from django.core import signing
from django.db import transaction
from django.db.models import Q

from iki_server.accounts.models import User
from iki_server.entities import assignments
from iki_server.org import lab_roles, services
from iki_server.org.models import Project, ProjectMembership, ProjectRole, Team, TeamMembership
from iki_server.org.services import RosterOperation
from iki_server.reviews import assignments as reviews

ASSIGNMENT_LIMIT = 100
_CURSOR_SALT = "iki.org.roster.assignments"


@dataclass(frozen=True)
class ProjectImpact:
    project: Project
    role_before: ProjectRole | None
    role_after: ProjectRole | None
    lab_roles_gained: list[str]
    lab_roles_lost: list[str]
    lab_roles_after: frozenset[str]


@dataclass(frozen=True)
class Preview:
    changes_membership: bool
    projects: list[ProjectImpact]
    assignments: list[assignments.NamedWork]
    next_assignment_cursor: str | None
    plan: str


class BadCursor(ValueError):  # noqa: N818 - reads as "the cursor is bad"
    """The cursor doesn't belong to this roster preview."""


def _roles(grants: list[ProjectMembership]) -> tuple[ProjectRole | None, frozenset[str]]:
    if not grants:
        return None, frozenset()
    declared = lab_roles.declared()
    return (
        ProjectRole(max(grant.role for grant in grants)),
        frozenset(
            role.role for grant in grants for role in grant.lab_roles.all() if role.role in declared
        ),
    )


def _project_impacts(team: Team, user: User, *, adding: bool) -> list[ProjectImpact]:
    if not user.is_active:
        return []
    team_grants = ProjectMembership.objects.filter(team=team).values("project_id")
    other_teams = TeamMembership.objects.filter(user=user).values("team_id")
    grants = (
        ProjectMembership.objects.filter(project_id__in=team_grants)
        .filter(Q(team=team) | Q(user=user) | Q(team_id__in=other_teams))
        .select_related("project")
        .prefetch_related("lab_roles")
        .order_by("project__name", "project_id", "pk")
    )
    by_project: dict[UUID, list[ProjectMembership]] = defaultdict(list)
    for grant in grants:
        by_project[grant.project_id].append(grant)

    impacts = []
    for project_grants in by_project.values():
        project = project_grants[0].project
        with_team = _roles(project_grants)
        without = _roles([grant for grant in project_grants if grant.team_id != team.pk])
        if with_team == without:
            continue
        (role_before, labs_before), (role_after, labs_after) = (
            (without, with_team) if adding else (with_team, without)
        )
        impacts.append(
            ProjectImpact(
                project,
                role_before,
                role_after,
                sorted(labs_after - labs_before),
                sorted(labs_before - labs_after),
                labs_after,
            )
        )
    return impacts


def plan(
    team: Team,
    user: User,
    operation: RosterOperation,
    membership: TeamMembership | None,
    projects: list[ProjectImpact],
) -> str:
    """What a change does to the person's access, as a digest (ADR 0365): whether it changes
    the roster, the team role they hold, and each project's role and lab roles before and
    after. A change made with it is made only if it still does exactly that. Named work isn't
    in it: it can change at any moment, and roster changes flag what needs someone else."""
    shown = {
        "team": str(team.pk),
        "user": str(user.pk),
        "operation": operation,
        "changes_membership": (operation == "add") == (membership is None),
        "team_role": membership.role if membership is not None else None,
        "projects": [
            [
                str(impact.project.pk),
                impact.role_before,
                impact.role_after,
                impact.lab_roles_gained,
                impact.lab_roles_lost,
            ]
            for impact in projects
        ],
    }
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()


def current_plan(
    team: Team, user: User, operation: RosterOperation, membership: TeamMembership | None
) -> str:
    """The plan of the change as it would be made now. Call it with the team and the projects
    it's granted locked, so it's what is made."""
    adding = operation == "add"
    changes = adding == (membership is None)
    projects = _project_impacts(team, user, adding=adding) if changes else []
    return plan(team, user, operation, membership, projects)


@transaction.atomic
def preview(
    team: Team,
    user: User,
    operation: RosterOperation,
    *,
    by: User,
    assignment_cursor: str | None = None,
) -> Preview:
    locked = Team.objects.select_for_update(no_key=True).get(pk=team.pk)
    membership = services.roster_membership(locked, user, operation, by=by)
    signer = signing.Signer(salt=_CURSOR_SALT)
    context = [str(locked.pk), str(user.pk), str(by.pk), operation]
    after_work = None
    after_review = None
    if assignment_cursor:
        try:
            cursor_context, kind, *position = signer.unsign_object(assignment_cursor)
            if cursor_context != context or kind not in {"work", "review"}:
                raise ValueError
            if kind == "review":
                (assignment_id,) = position
                after_review = UUID(assignment_id)
            else:
                type_name, field, record_id = position
                after_work = (type_name, field, UUID(record_id))
        except (signing.BadSignature, ValueError) as error:
            raise BadCursor from error
    adding = operation == "add"
    if adding == (membership is not None):
        return Preview(False, [], [], None, plan(locked, user, operation, membership, []))
    projects = _project_impacts(locked, user, adding=adding)
    named_work: list[assignments.NamedWork] = []
    if projects and not user.is_placeholder and not user.is_service_account:
        changed_roles: dict[UUID, frozenset[str | None]] = {}
        for impact in projects:
            roles: set[str | None] = set(impact.lab_roles_gained + impact.lab_roles_lost)
            if impact.role_before is None or impact.role_after is None:
                roles.add(None)
            if roles:
                changed_roles[impact.project.pk] = frozenset(roles)
        if changed_roles and after_review is None:
            named_work = assignments.named_open_work(
                by,
                user,
                changed_roles,
                eligible_after=adding,
                limit=ASSIGNMENT_LIMIT + 1,
                after=after_work,
            )
        if not adding and len(named_work) <= ASSIGNMENT_LIMIT:
            named_work.extend(
                reviews.preview_role_losses(
                    by,
                    user,
                    {p.project.pk: p.lab_roles_after for p in projects if p.lab_roles_lost},
                    after=after_review,
                    limit=ASSIGNMENT_LIMIT + 1 - len(named_work),
                )
            )
    next_cursor = None
    if len(named_work) > ASSIGNMENT_LIMIT:
        last = named_work[ASSIGNMENT_LIMIT - 1]
        if isinstance(last, reviews.NamedReview):
            next_cursor = signer.sign_object([context, "review", str(last.review_assignment_id)])
        else:
            next_cursor = signer.sign_object([context, "work", last.type, last.field, str(last.id)])
    return Preview(
        True,
        projects,
        named_work[:ASSIGNMENT_LIMIT],
        next_cursor,
        plan(locked, user, operation, membership, projects),
    )

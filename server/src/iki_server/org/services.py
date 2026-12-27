"""Changes to org roles, teams, projects and memberships.

Callers check permissions first (:mod:`iki_server.org.permissions`); these
functions keep the invariants that hold no matter who asks:

- The organization always keeps at least one active Org Admin, because
  otherwise only cluster access (``setup_link --recover``) could fix it.
- Nobody deactivates themselves.
- A project keeps at least one Admin, so its members can manage it. (Org
  Admins can still recover a project whose Admins have all left.)
- Inactive people can't be given new roles or memberships.
- Service accounts can't be Org Admins or team members (ADR 0027).
- A lab role (ADR 0116) is one an installed plugin declares, and goes with the
  membership it was given with.

Every change is recorded in the audit log, in the same transaction, and
the people it's about are notified (ADR 0030).
"""

from typing import Any, Literal
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.notifications import kinds as notification_kinds
from iki_server.notifications.services import notify
from iki_server.org import permissions
from iki_server.org.models import (
    LabRoleGrant,
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
    Registry,
    Team,
    TeamMembership,
    TeamRole,
)
from iki_server.org.permissions import Action

RosterOperation = Literal["add", "remove"]


class Refused(Exception):  # noqa: N818 - reads as "the change was refused"
    """A change that would break an invariant. The message explains it to people.

    ``field`` names the input it's about, when there is one, so forms can show
    the message next to it.
    """

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class AlreadyDone(Refused):
    code = "already_done"


class Archived(Refused):
    code = "archived"


class Locked(Refused):
    code = "locked"


class AlreadyExists(Refused):
    """Only point to records the caller can see."""

    code = "already_exists"

    def __init__(self, message: str, visible: UUID | None) -> None:
        super().__init__(message, field="name")
        self.extensions = {"existing": {"id": str(visible)}} if visible is not None else {}


def _team_exists(name: str, by: User) -> AlreadyExists:
    team = Team.objects.filter(name=name).first()
    return AlreadyExists(
        f"There's already a team called “{name}”.",
        team.pk if team and permissions.can(by, Action.TEAM_VIEW, team) else None,
    )


def _project_exists(team: Team, name: str, by: User) -> AlreadyExists:
    project = Project.objects.filter(team=team, name=name).first()
    return AlreadyExists(
        f"{team.name} already has a project called “{name}”.",
        project.pk if project and permissions.can(by, Action.PROJECT_SEE, project) else None,
    )


def _require_active(user: User) -> None:
    if not user.is_active:
        raise Refused(f"{user.email} is deactivated.")


def _require_assignable(user: User, roles: set[OrgRole]) -> None:
    if user.is_service_account and OrgRole.ORG_ADMIN in roles:
        raise Refused("Service accounts can’t be Org Admins.")


# --- Org roles and people ------------------------------------------------------


def _other_active_org_admins(user: User) -> bool:
    return (
        OrgRoleAssignment.objects.filter(role=OrgRole.ORG_ADMIN, user__is_active=True)
        .exclude(user=user)
        .exists()
    )


def _lock_org_admins() -> None:
    """Serializes changes that could leave no active Org Admin."""
    list(
        OrgRoleAssignment.objects.select_for_update()
        .filter(role=OrgRole.ORG_ADMIN)
        .values_list("pk", flat=True)
    )


def set_org_roles(user: User, roles: set[OrgRole], *, by: User | None) -> None:
    """Gives the user exactly these org roles."""
    with transaction.atomic():
        _lock_org_admins()
        current = {
            OrgRole(r)
            for r in OrgRoleAssignment.objects.filter(user=user).values_list("role", flat=True)
        }
        added, removed = roles - current, current - roles
        if added:
            _require_active(user)
            _require_assignable(user, added)
        if OrgRole.ORG_ADMIN in removed and not _other_active_org_admins(user):
            raise Refused("Iki needs at least one Org Admin. Make someone else an Org Admin first.")
        OrgRoleAssignment.objects.filter(user=user, role__in=removed).delete()
        OrgRoleAssignment.objects.bulk_create(
            OrgRoleAssignment(user=user, role=role, granted_by=by) for role in sorted(added)
        )
        for role in sorted(added):
            audit.record("org_role.granted", actor=by, target=user, data={"role": str(role)})
        for role in sorted(removed):
            audit.record("org_role.revoked", actor=by, target=user, data={"role": str(role)})


def grant_org_role(user: User, role: OrgRole, *, by: User | None, setup_grant: str = "") -> None:
    _require_active(user)
    _require_assignable(user, {role})
    with transaction.atomic():
        _, created = OrgRoleAssignment.objects.get_or_create(
            user=user, role=role, defaults={"granted_by": by}
        )
        if created:
            data = {"role": str(role)}
            if setup_grant:
                data["setup_grant"] = setup_grant
            audit.record("org_role.granted", actor=by, target=user, data=data)


def set_active(user: User, active: bool, *, by: User) -> None:
    """Deactivates or reactivates someone. Deactivation ends their sessions at once.

    People provisioned over SCIM are activated and deactivated by the
    identity provider only, so the two never disagree (ADR 0026).
    """
    if user.is_active == active:
        return
    if user.is_provisioned:
        raise Refused(
            f"{user.email} is managed by your identity provider. "
            "Assign or unassign Iki for them there."
        )
    if user.is_placeholder:
        from iki_server.scim.tokens import scim_enabled

        address = str(user.imported_identity.get("claimable_by") or "")
        becomes = (
            "it becomes their account once your identity provider provisions them"
            if scim_enabled()
            else "it becomes their account when they sign in through your identity provider"
        ) + (
            f" with {address}, verified, or the ID their identity provider gave them there"
            if address
            else " with the ID their identity provider gave them there: nobody verified "
            "their address"
        )
        who = user.name or str(user.imported_identity.get("email") or user.email)
        raise Refused(f"{who} stands for someone from {user.imported_from}: {becomes}.")
    with transaction.atomic():
        if not active:
            if user.pk == by.pk:
                raise Refused("You can't deactivate yourself.")
            _lock_org_admins()
            is_org_admin = OrgRoleAssignment.objects.filter(
                user=user, role=OrgRole.ORG_ADMIN
            ).exists()
            if is_org_admin and not _other_active_org_admins(user):
                raise Refused("Iki needs at least one active Org Admin.")
        user.is_active = active
        user.save(update_fields=["is_active"])
        audit.record("user.activated" if active else "user.deactivated", actor=by, target=user)


def end_sessions(user: User, *, by: User) -> int:
    """Signs someone out everywhere, at once: browser sessions and OAuth tokens.
    They can sign in again."""
    from iki_server.accounts.models import UserSession
    from iki_server.oauth.services import revoke_user_tokens

    with transaction.atomic():
        ended, _ = UserSession.objects.filter(user=user).delete()
        tokens = revoke_user_tokens(user)
        audit.record(
            "user.sessions_revoked",
            actor=by,
            target=user,
            data={"sessions": ended, "tokens_revoked": tokens, "reason": "signed_out_by_admin"},
        )
    return ended


# --- Teams ---------------------------------------------------------------------


def linked_groups(team: Team) -> list[str]:
    """The identity provider groups that decide this team's members, if any."""
    from iki_server.scim.models import ScimGroup

    return list(
        ScimGroup.objects.filter(team=team)
        .order_by("display_name")
        .values_list("display_name", flat=True)
    )


def _require_hand_managed(team: Team) -> None:
    groups = linked_groups(team)
    if groups:
        raise Refused(
            f"{team.name}’s members come from the identity provider group "
            f"{', '.join(groups)}. Change the group there."
        )


def create_team(name: str, description: str, *, by: User) -> Team:
    try:
        with transaction.atomic():
            team = Team.objects.create(name=name, description=description)
            audit.record("team.created", actor=by, target=team, team=team)
    except IntegrityError as error:
        raise _team_exists(name, by) from error
    return team


def update_team(team: Team, name: str, description: str, *, by: User) -> None:
    before = {"name": team.name, "description": team.description}
    team.name, team.description = name, description
    try:
        with transaction.atomic():
            team.save(update_fields=["name", "description"])
            audit.record(
                "team.updated", actor=by, target=team, team=team, data=_changes(before, team)
            )
    except IntegrityError as error:
        raise _team_exists(name, by) from error


def set_team_archived(team: Team, archived: bool, *, by: User) -> None:
    with transaction.atomic():
        team.archived_at = timezone.now() if archived else None
        team.save(update_fields=["archived_at"])
        audit.record(
            "team.archived" if archived else "team.restored", actor=by, target=team, team=team
        )


def roster_membership(
    team: Team, user: User, operation: RosterOperation, *, by: User
) -> TeamMembership | None:
    """Validate a proposed change and return the current membership, if any."""
    permissions.require(by, Action.TEAM_ROSTER_MANAGE, team)
    _require_hand_managed(team)
    if operation == "add":
        if user.pk == by.pk and not permissions.can(by, Action.TEAM_MANAGE, team):
            raise Refused("You can’t add yourself to a team you administer.")
        _require_active(user)
        if user.is_service_account:
            raise Refused(
                "Service accounts don’t join teams. Give them a role in each project they need."
            )
    membership = TeamMembership.objects.filter(team=team, user=user).first()
    if (
        operation == "remove"
        and membership is not None
        and membership.role == TeamRole.ADMIN
        and not permissions.can(by, Action.TEAM_MANAGE, team)
    ):
        raise Refused("Only an Org Admin can remove a Team Admin from the roster.")
    return membership


class RosterPlanChanged(Exception):  # noqa: N818 - reads as "the plan changed"
    """What a roster change does isn't what was previewed (ADR 0365), so nothing changed."""

    def __init__(self) -> None:
        super().__init__(
            "What this change does has changed since it was previewed, so nothing changed. "
            "Preview it again, then confirm."
        )


def _locked_team(team: Team) -> Team:
    return Team.objects.select_for_update(no_key=True).get(pk=team.pk)


def _require_plan(
    team: Team,
    user: User,
    operation: RosterOperation,
    membership: TeamMembership | None,
    reviewed: str | None,
) -> None:
    """With the team and its projects locked: the change does what was previewed, if a plan
    was reviewed."""
    from iki_server.org import roster

    if reviewed is not None and roster.current_plan(team, user, operation, membership) != reviewed:
        raise RosterPlanChanged


def add_team_member(
    team: Team, user: User, *, by: User, reviewed: str | None = None
) -> TeamMembership:
    """Adds ``user`` to ``team``. With ``reviewed``, a preview's plan, only if it still does
    what that preview showed."""
    from iki_server.reviews import assignments

    with transaction.atomic():
        team = _locked_team(team)
        membership = roster_membership(team, user, "add", by=by)
        if membership is not None:
            return membership
        projects = Project.objects.filter(memberships__team=team)
        assignments.lock_membership_projects(projects)
        _require_plan(team, user, "add", membership, reviewed)
        membership = TeamMembership.objects.create(team=team, user=user, added_by=by)
        assignments.roles_changed(
            actor=by, projects=projects, users=User.objects.filter(pk=user.pk)
        )
        audit.record("team.member_added", actor=by, target=user, team=team)
        notify(
            [user],
            notification_kinds.TEAM_ADDED,
            title=f"{by.get_full_name()} added you to the team {team.name}",
            path=f"/teams/{team.slug}/",
            actor=by,
        )
        return membership


def remove_team_member(team: Team, user: User, *, by: User, reviewed: str | None = None) -> bool:
    """Removes ``user`` from ``team``. With ``reviewed``, a preview's plan, only if it still
    does what that preview showed."""
    from iki_server.reviews import assignments

    with transaction.atomic():
        team = _locked_team(team)
        membership = roster_membership(team, user, "remove", by=by)
        if membership is None:
            return False
        projects = Project.objects.filter(memberships__team=team)
        assignments.lock_membership_projects(projects)
        _require_plan(team, user, "remove", membership, reviewed)
        if membership.role == TeamRole.ADMIN:
            _record_team_role(team, user, TeamRole.ADMIN, TeamRole.MEMBER, by=by, path="/teams/")
        membership.delete()
        assignments.roles_changed(
            actor=by, projects=projects, users=User.objects.filter(pk=user.pk)
        )
        audit.record("team.member_removed", actor=by, target=user, team=team)
        notify(
            [user],
            notification_kinds.TEAM_REMOVED,
            title=f"{by.get_full_name()} removed you from the team {team.name}",
            path="/teams/",
            actor=by,
        )
        return True


def set_team_role(team: Team, user: User, role: TeamRole, *, by: User) -> TeamMembership | None:
    """Change roster authority. Project grants depend on the membership itself."""
    with transaction.atomic():
        team = _locked_team(team)
        permissions.require(by, Action.TEAM_MANAGE, team)
        _require_hand_managed(team)
        membership = TeamMembership.objects.filter(team=team, user=user).first()
        if membership is not None and role != membership.role:
            if role == TeamRole.ADMIN:
                _require_active(user)
                if user.is_service_account or user.is_placeholder:
                    raise Refused("Choose an active person on the team as a Team Admin.")
            before = TeamRole(membership.role)
            membership.role = role
            membership.save(update_fields=["role"])
            _record_team_role(team, user, before, role, by=by, path=f"/teams/{team.slug}/")
        return membership


def _record_team_role(
    team: Team, user: User, before: TeamRole, role: TeamRole, *, by: User, path: str
) -> None:
    if role == TeamRole.ADMIN:
        kind = notification_kinds.TEAM_ADMIN_GRANTED
        title = f"{by.get_full_name()} made you a Team Admin of {team.name}"
    else:
        kind = notification_kinds.TEAM_ADMIN_REVOKED
        title = f"{by.get_full_name()} removed your Team Admin role in {team.name}"
    audit.record(
        kind.key,
        actor=by,
        target=user,
        team=team,
        data={"role": [before, role]},
    )
    notify([user], kind, title=title, path=path, actor=by)


# --- Projects ------------------------------------------------------------------


def _changes(before: dict[str, str], obj: Project | Team) -> dict[str, Any]:
    """The fields that changed, as {field: [old, new]}."""
    return {
        field: [old, getattr(obj, field)]
        for field, old in before.items()
        if getattr(obj, field) != old
    }


def create_project(
    team: Team,
    name: str,
    description: str,
    *,
    by: User,
    registry: Registry | None = None,
    time_zone: str | None = None,
) -> Project:
    """Creates a project in the team. Its creator becomes its first Admin. It's in the
    default registry unless it's given another its team may use (ADR 0115)."""
    from iki_server.org import registries

    chosen = registry or Registry.default()
    registries.check_for_team(chosen, team)
    try:
        with transaction.atomic():
            project = Project.objects.create(
                team=team,
                name=name,
                description=description,
                created_by=by,
                registry=chosen,
                **({"time_zone": time_zone} if time_zone is not None else {}),
            )
            ProjectMembership.objects.create(
                project=project, user=by, role=ProjectRole.ADMIN, added_by=by
            )
            audit.record(
                "project.created",
                actor=by,
                target=project,
                project=project,
                team=team,
                data={"time_zone": project.time_zone},
            )
    except IntegrityError as error:
        raise _project_exists(team, name, by) from error
    return project


def update_project(project: Project, name: str, description: str, *, by: User) -> None:
    before = {"name": project.name, "description": project.description}
    project.name, project.description = name, description
    try:
        with transaction.atomic():
            project.save(update_fields=["name", "description"])
            audit.record(
                "project.updated",
                actor=by,
                target=project,
                project=project,
                data=_changes(before, project),
            )
    except IntegrityError as error:
        raise _project_exists(project.team, name, by) from error


def set_project_time_zone(project: Project, zone: str, *, by: User) -> None:
    with transaction.atomic():
        locked = Project.objects.select_for_update().get(pk=project.pk)
        if locked.is_archived:
            raise Refused("Restore the project before changing its time zone.")
        previous = locked.time_zone
        if previous == zone:
            return
        locked.time_zone = project.time_zone = zone
        locked.save(update_fields=["time_zone"])
        audit.record(
            "project.time_zone_changed",
            actor=by,
            target=locked,
            project=locked,
            data={"from": previous, "to": zone},
        )


def can_change_regulated(project: Project, by: User) -> bool:
    if by.is_service_account or project.is_archived:
        return False
    if project.regulated:
        return permissions.can(by, Action.ORG_MANAGE)
    return permissions.can(by, Action.PROJECT_MANAGE, project)


@transaction.atomic
def set_project_regulated(project: Project, regulated: bool, *, by: User, reason: str) -> None:
    from django.core.exceptions import PermissionDenied

    locked = Project.objects.select_for_update().get(pk=project.pk)
    permissions.forget(by)
    if locked.regulated == regulated:
        return
    if not can_change_regulated(locked, by):
        raise PermissionDenied
    reason = reason.strip()
    if not reason or len(reason) > 2000:
        raise Refused(
            "Give a reason for this change in 2,000 characters or fewer.",
            field="reason",
        )
    locked.regulated = regulated
    locked.regulated_changed_by = by
    change = audit.record(
        "project.regulated_changed",
        actor=by,
        target=locked,
        project=locked,
        data={"from": not regulated, "to": regulated, "reason": reason},
    )
    locked.regulated_changed_at = change.occurred_at
    locked.save(update_fields=["regulated", "regulated_changed_by", "regulated_changed_at"])
    project.regulated = regulated
    project.regulated_changed_by = by
    project.regulated_changed_at = locked.regulated_changed_at


def set_project_archived(project: Project, archived: bool, *, by: User) -> None:
    with transaction.atomic():
        project.archived_at = timezone.now() if archived else None
        project.save(update_fields=["archived_at"])
        action = "project.archived" if archived else "project.restored"
        audit.record(action, actor=by, target=project, project=project)


def set_project_sharing(project: Project, allowed: bool, *, by: User) -> None:
    """Whether its entities may be shared with other projects (ADR 0067). Entities already
    shared stay so until someone takes them out."""
    with transaction.atomic():
        locked = Project.objects.select_for_update().get(pk=project.pk)
        if locked.allow_sharing == allowed:
            return
        locked.allow_sharing = project.allow_sharing = allowed
        locked.save(update_fields=["allow_sharing"])
        action = "project.sharing_allowed" if allowed else "project.sharing_restricted"
        audit.record(action, actor=by, target=project, project=project)


def _other_admins(project: Project, membership: ProjectMembership) -> bool:
    """Whether someone active other than this grant's holder(s) stays an Admin."""
    return (
        ProjectMembership.objects.filter(project=project, role=ProjectRole.ADMIN)
        .exclude(pk=membership.pk)
        .filter(Q(user__is_active=True) | Q(team__memberships__user__is_active=True))
        .exists()
    )


def _lock(project: Project) -> None:
    Project.objects.select_for_update().filter(pk=project.pk).first()


def grant_project_role(
    project: Project,
    role: ProjectRole,
    *,
    user: User | None = None,
    team: Team | None = None,
    by: User,
) -> ProjectMembership:
    """Gives a person or a team a role in the project, replacing any earlier grant.

    An Org Admin granting themselves a role (to recover a project, or to
    read its data) is recorded like any other grant, with ``self: true``.
    """
    if (user is None) == (team is None):
        raise TypeError("grant to exactly one of user or team")
    if user is not None:
        _require_active(user)
    with transaction.atomic():
        _lock(project)
        membership = ProjectMembership.objects.filter(project=project, user=user, team=team).first()
        previous = membership.role if membership else None
        if membership is None:
            membership = ProjectMembership.objects.create(
                project=project, user=user, team=team, role=role, added_by=by
            )
        elif membership.role != role:
            if membership.role == ProjectRole.ADMIN and not _other_admins(project, membership):
                raise Refused("A project needs at least one Admin. Make someone else Admin first.")
            membership.role = role
            membership.save(update_fields=["role"])
        else:
            return membership
        data: dict[str, Any] = {"role": ProjectRole(role).label}
        if previous is not None:
            data["previous_role"] = ProjectRole(previous).label
        if user is not None and user.pk == by.pk:
            data["self"] = True
        audit.record(
            "project.role_granted",
            actor=by,
            target=user or team,
            project=project,
            team=team,
            data=data,
        )
        if user is not None:
            role_label = ProjectRole(role).label
            if previous is None:
                kind = notification_kinds.PROJECT_ADDED
                title = f"{by.get_full_name()} added you to {project.name} as {role_label}"
            else:
                kind = notification_kinds.PROJECT_ROLE_CHANGED
                title = (
                    f"{by.get_full_name()} made you {role_label} in {project.name} "
                    f"(you were {ProjectRole(previous).label})"
                )
            notify(
                [user],
                kind,
                title=title,
                path=f"/projects/{project.slug}/",
                project=project,
                actor=by,
            )
    return membership


def remove_project_membership(membership: ProjectMembership, *, by: User) -> None:
    from iki_server.reviews import assignments

    project = membership.project
    with transaction.atomic():
        _lock(project)
        if membership.role == ProjectRole.ADMIN and not _other_admins(project, membership):
            raise Refused("A project needs at least one Admin. Make someone else Admin first.")
        # Its lab roles go with it (ADR 0116), and the record says which.
        held = sorted(membership.lab_roles.values_list("role", flat=True))
        membership.delete()
        assignments.roles_changed(actor=by, projects=Project.objects.filter(pk=project.pk))
        data: dict[str, Any] = {"role": ProjectRole(membership.role).label}
        if held:
            data["lab_roles"] = held
        audit.record(
            "project.member_removed",
            actor=by,
            target=membership.user or membership.team,
            project=project,
            team=membership.team,
            data=data,
        )
        if membership.user is not None:
            notify(
                [membership.user],
                notification_kinds.PROJECT_REMOVED,
                title=f"{by.get_full_name()} removed you from {project.name}",
                path="/projects/",
                project=project,
                actor=by,
            )


def set_lab_roles(membership: ProjectMembership, roles: set[str], *, by: User) -> list[str]:
    """Gives a membership exactly these lab roles (ADR 0116), adding and taking away what
    differs, each change audited. Returns the roles it has now.

    A role must be one an installed plugin declares, except one the membership has already:
    a plugin that stopped declaring a role leaves its grants, which count for nothing, until
    someone takes them away. Lab roles can change while the project is archived, as its
    members can.
    """
    from iki_server.org import lab_roles
    from iki_server.reviews import assignments

    project = membership.project
    with transaction.atomic():
        _lock(project)
        held = set(membership.lab_roles.values_list("role", flat=True))
        declared = lab_roles.declared()
        unknown = sorted(roles - held - declared.keys())
        if unknown:
            raise Refused(
                f"`{unknown[0]}` isn't a lab role: no installed plugin declares it.", field="roles"
            )
        added, removed = sorted(roles - held), sorted(held - roles)
        if added and membership.user is not None:
            _require_active(membership.user)
        if removed:
            LabRoleGrant.objects.filter(membership=membership, role__in=removed).delete()
        for role in added:
            LabRoleGrant.objects.create(membership=membership, role=role, granted_by=by)
        if removed:
            assignments.roles_changed(actor=by, projects=Project.objects.filter(pk=project.pk))
        holder = membership.user or membership.team
        for action, changed in (
            ("project.lab_role_granted", added),
            ("project.lab_role_revoked", removed),
        ):
            for role in changed:
                data: dict[str, Any] = {"role": role, "label": lab_roles.label(role)}
                if membership.user is not None and membership.user.pk == by.pk:
                    data["self"] = True
                audit.record(
                    action,
                    actor=by,
                    target=holder,
                    project=project,
                    team=membership.team,
                    data=data,
                )
        if membership.user is not None and (added or removed):
            notify(
                [membership.user],
                notification_kinds.LAB_ROLES_CHANGED,
                title=_lab_roles_title(by, project, added, removed),
                path=f"/projects/{project.slug}/members/",
                project=project,
                actor=by,
            )
    return sorted(roles)


def _lab_roles_title(by: User, project: Project, added: list[str], removed: list[str]) -> str:
    """ "Ada Lovelace made you QA and Reviewer in Atlas", or took them away."""
    from iki_server.org import lab_roles

    def listed(roles: list[str]) -> str:
        names = [lab_roles.label(r) for r in roles]
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

    who = by.get_full_name()
    if added and removed:
        return (
            f"{who} made you {listed(added)} in {project.name}, "
            f"and you're no longer {listed(removed)}"
        )
    if added:
        return f"{who} made you {listed(added)} in {project.name}"
    roles = "roles" if len(removed) > 1 else "role"
    return f"{who} took away your {listed(removed)} {roles} in {project.name}"

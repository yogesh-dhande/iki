"""What the API sends and accepts."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from ninja import Field, Schema

from iki_server.accounts.models import User
from iki_server.api.inputs import RequestBody
from iki_server.org.models import (
    LabRoleGrant,
    OrgRole,
    Project,
    ProjectMembership,
    ProjectRole,
    Team,
    TeamRole,
)

if TYPE_CHECKING:
    from iki_server.audit.log import AgentInfo
    from iki_server.audit.models import Agent

ProjectRoleName = Literal["viewer", "editor", "runner", "admin"]
OrgRoleName = Literal["org_admin", "compute_admin", "auditor", "quarantine_admin"]
KindName = Literal["person", "service"]
TeamRoleName = Literal["member", "admin"]
TriggerEvent = Literal["created", "registered", "changed", "received", "schedule", "file_added"]


def role_name(role: int | None) -> ProjectRoleName | None:
    return None if role is None else ProjectRole(role).name.lower()  # type: ignore[return-value]


def parse_role(name: ProjectRoleName) -> ProjectRole:
    return ProjectRole[name.upper()]


class NotebookSearchExcerptOut(Schema):
    """Plain text around a matched phrase. Render every part as text. An object replacement
    character (U+FFFC) stands where the text mentions a record: show it as a record mention,
    as the passage doesn't say which record, whose name depends on who reads it."""

    before: str
    match: str
    after: str


class NotebookSearchResultOut(Schema):
    """The result revision a row captured. Open it at ``/entities/{id}/revisions/{revision}``,
    with ``entry_revision`` for a registered record."""

    id: UUID
    hrid: str
    type: str
    revision: int = Field(description="The result's revision that the row captured.")
    entry_revision: int | None = Field(
        description="Its registry entry's revision at capture, for a registered record."
    )


class NotebookSearchMatchOut(Schema):
    revision: int = Field(description="Open this numbered revision of the result's notebook entry.")
    block_id: UUID | None = Field(
        description="Focus this block in the numbered revision; null for a note the entry "
        "shows above its document: an amendment's or a return's reason."
    )
    note: Literal["deviation", "skip", "amendment", "return"] | None = Field(
        None,
        description="Set when the match is what the entry says beside its document: what was "
        "done in place of a protocol step and why (deviation), why one was skipped (skip), "
        "why it amends a released entry (amendment), or why a review returned it for "
        "correction (return), opened at the revision that recorded it, or for a step's "
        "outcome or an amendment's reason, the entry's latest.",
    )
    excerpt: NotebookSearchExcerptOut | None = None
    block_kind: str | None = Field(
        None,
        description="The matched block's kind, as the document names it: section, prose, "
        "checklist, step, prompt, table, image or file.",
    )
    section: str | None = Field(
        None,
        description="The heading of the section the block is in, as the entry has it; null "
        "before its first section, or for a section without a heading.",
    )
    row_id: UUID | None = Field(None, description="For a captured value, the table row.")
    field: str | None = Field(None, description="For a captured value, the result's field.")
    unit: str | None = Field(
        None, description="A captured quantity's displayed unit, as a UCUM code."
    )
    result: NotebookSearchResultOut | None = Field(
        None, description="For a captured value, the readable result revision it was read from."
    )


class Page[T](Schema):
    items: list[T]
    next_cursor: str | None = Field(
        description="Pass as cursor for the next page; null at the end."
    )


class StatusWording(Schema):
    name: str
    label: str
    description: str


class UserOut(Schema):
    id: UUID
    email: str = Field(
        description="For service accounts, an address that receives no mail. For a "
        "placeholder, their address where their records were imported from (ADR 0382)."
    )
    name: str
    kind: KindName
    active: bool = Field(alias="is_active")
    imported_from: str = Field(
        description="A placeholder's: the deployment their records were imported from. It "
        "becomes the account of whoever signs in with the ID their identity provider gave "
        "them there, or with the verified address it stands for (ADR 0096, ADR 0382)."
    )

    @staticmethod
    def resolve_email(user: User | dict[str, Any]) -> str:
        # A placeholder's own address may be a made-up one nobody reads (ADR 0382).
        if isinstance(user, dict):
            return str(user["email"])
        if user.is_placeholder:
            return str(user.imported_identity.get("email") or user.email)
        return user.email


class AgentReportedOut(Schema):
    software: str | None = Field(
        description="What software the agent says it is (MCP's clientInfo). Iki can't check it."
    )
    model: str | None = Field(
        description="What model the agent says it is (its Iki-Agent-Model header). Iki can't "
        "check it."
    )


class AgentOut(Schema):
    """The agent that acted for the person (ADR 0072): an OAuth client, through one of
    the person's grants."""

    client_id: str = Field(description="The OAuth client's ID.")
    name: str = Field(description="The client's name when it acted.")
    grant: UUID | None = Field(
        description="The person's grant to the client it acted under, if recorded."
    )
    mcp_session: str | None = Field(description="The MCP session, if it came through one.")
    reported: AgentReportedOut


def agent_out(agent: Agent | AgentInfo | None) -> dict[str, Any] | None:
    """The stored or current agent’s attribution."""
    if agent is None:
        return None
    return {
        "client_id": agent.client_id,
        "name": agent.client_name,
        "grant": agent.grant,
        "mcp_session": agent.session or None,
        "reported": {"software": agent.software or None, "model": agent.model or None},
    }


class FileScanOut(Schema):
    state: Literal["pending", "clean", "infected", "not_scanned"]
    usable: bool = Field(description="Whether the scan decision allows this file to be used.")
    decision_id: UUID | None = Field(description="The immutable scan decision, once recorded.")
    scanner: str = Field(description="Scanner identity, when known.")
    signature_version: str = Field(description="Signatures used by the scanner, when available.")
    scanned_at: datetime | None = Field(description="When the decision was recorded.")
    reason: str = Field(description="The finding or reason the file could not be scanned.")
    released: bool = Field(description="A Quarantine Admin released this infected decision.")
    max_bytes: int | None = Field(None, description="Scan ceiling in bytes at the decision.")
    oversize_policy: str | None = Field(None, description="Oversize policy at the decision.")


class MeCan(Schema):
    manage_org: bool = Field(description="People, teams, sign-in and apps settings.")
    read_audit: bool
    create_projects: bool = Field(description="In at least one of your teams.")
    manage_webhooks: bool = Field(description="The organization's webhooks.")
    read_costs: bool = Field(description="What runs cost, across the organization.")
    manage_compute: bool = Field(description="Workers, quotas and budgets.")
    manage_quarantine: bool = Field(
        description="Review held file scans and release false positives."
    )


class OrgRolesIn(RequestBody):
    roles: list[OrgRoleName]


class OrgRolesOut(Schema):
    roles: list[OrgRoleName]


class UserPatch(RequestBody):
    active: bool | None = None


class PersonRef(Schema):
    """Someone, by name, or by email address when they have none."""

    id: UUID
    name: str

    @staticmethod
    def resolve_name(person: User) -> str:
        return person.get_full_name()


#: What a trigger or a type's notification can fire on (ADR 0311, ADR 0312).
Event = Literal["created", "registered", "changed", "received", "released", "schedule"]


class EventSelectorOut(Schema):
    """Which events a trigger or a type's notification fires on, as its manifest says them
    (ADR 0312)."""

    event: list[Event] = Field(
        description="Its events: a record made (`created`), registered as a new registry "
        "entry (`registered`), edited or set to another state (`changed`); a request "
        "arriving at a service (`received`) or a result of it released back (`released`); "
        "or a trigger's schedule (`schedule`)."
    )
    field: list[str] = Field(
        description="For `changed`: it fires only when one of these changed, the record's own "
        "or `ref.field`, a field of the record one of its references names. Empty for any "
        "change."
    )
    to: list[str | bool] = Field(
        description="With one field: only when it changed to one of these. Empty for any."
    )
    from_: list[str | bool] = Field(
        alias="from",
        description="With one field: only when it changed from one of these. Empty for any.",
    )
    where: dict[str, Any] | None = Field(
        description="Only for records this search condition finds, as the event happens."
    )


class MeDelegationOut(Schema):
    """A person's delegation a token acts under (ADR 0073)."""

    service_account: PersonRef = Field(description="The service account whose agent acts.")
    expires_at: datetime = Field(description="When the delegation, and its tokens, stop.")


class MeSessionOut(Schema):
    """When the browser session a request is signed in with ends (ADR 0153), in seconds
    from the answer, so a browser warns on time whatever its clock says."""

    idle_timeout_seconds: int = Field(
        description="How long the session stays open with nothing the person does."
    )
    idle_ends_in_seconds: int = Field(
        description="Until the idle timeout signs the person out, unless something they do "
        "first moves it. This request moved it if it counted as activity."
    )
    ends_in_seconds: int = Field(
        description="Until the session's absolute lifetime signs the person out. Nothing moves it."
    )


class MeOut(UserOut):
    org_roles: list[OrgRoleName]
    can: MeCan
    agent: AgentOut | None = Field(
        description="The agent this token acts through (ADR 0072), if any. Null in the web app."
    )
    delegation: MeDelegationOut | None = Field(
        description="For a token an agent got by acting for you (ADR 0073), your delegation "
        "to it. Null otherwise."
    )
    unread_notifications: int | None = Field(
        None, description="The browser's initial unread notification count."
    )
    session: MeSessionOut | None = Field(
        None, description="The browser session's deadlines. Null for a token."
    )


class ProjectRef(Schema):
    id: UUID
    name: str
    slug: str


class TeamRef(Schema):
    id: UUID
    name: str
    slug: str


class RegistryRef(Schema):
    """A registry (ADR 0115): an identity boundary. Within it, each identity is one entry
    with one ID, which each project holding it keeps its own record of."""

    id: UUID
    name: str
    slug: str


class TeamOut(TeamRef):
    description: str
    archived: bool = Field(alias="is_archived")
    created_at: datetime
    linked_groups: list[str] = Field(
        description="Identity provider groups that decide the members, if any."
    )
    member_count: int = Field(description="How many people are in it.")
    admins: list[PersonRef] = Field(
        description="Its Team Admins (ADR 0341), by name: who keeps its roster."
    )
    my_role: TeamRoleName | None = Field(
        description="Your role in it: null when you're not in it, as an Org Admin may not be."
    )

    @staticmethod
    def resolve_linked_groups(team: Team) -> list[str]:
        cached = getattr(team, "linked_group_names", None)
        if cached is not None:
            return list(cached)
        from iki_server.org.services import linked_groups

        return linked_groups(team)

    @staticmethod
    def resolve_member_count(team: Team) -> int:
        cached = getattr(team, "member_count", None)
        return cached if cached is not None else team.memberships.count()

    @staticmethod
    def resolve_admins(team: Team) -> list[User]:
        cached = getattr(team, "admin_list", None)
        if cached is None:
            cached = (
                team.memberships.filter(role=TeamRole.ADMIN)
                .select_related("user")
                .order_by("user__name", "user__email")
            )
        return [membership.user for membership in cached]

    @staticmethod
    def resolve_my_role(team: Team, context: dict[str, Any]) -> str | None:
        cached = getattr(team, "my_membership_list", None)
        if cached is None:
            cached = list(team.memberships.filter(user=context["request"].auth))
        return cached[0].role if cached else None


class TeamCan(Schema):
    manage: bool = Field(description="Rename, describe, archive or restore the team.")
    manage_roster: bool = Field(description="Preview, add and remove ordinary team members.")
    manage_admins: bool = Field(description="Appoint and remove Team Admins.")
    create_projects: bool = Field(description="Create projects in the team.")


class TeamDetailOut(TeamOut):
    can: TeamCan

    @staticmethod
    def resolve_can(team: Team, context: dict[str, Any]) -> dict[str, bool]:
        from iki_server.org import permissions
        from iki_server.org.permissions import Action

        managed_by_hand = not TeamOut.resolve_linked_groups(team)
        user = context["request"].auth
        manage = permissions.can(user, Action.TEAM_MANAGE, team)
        return {
            "manage": manage,
            "manage_roster": managed_by_hand
            and permissions.can(user, Action.TEAM_ROSTER_MANAGE, team),
            "manage_admins": managed_by_hand and manage,
            "create_projects": permissions.can(user, Action.PROJECT_CREATE, team),
        }


class TeamIn(RequestBody):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=1000)


class TeamPatch(RequestBody):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)
    archived: bool | None = None


class TeamMemberOut(Schema):
    user: UserOut
    added_at: datetime
    added_by: PersonRef | None = Field(
        description="Who added them by hand. Null when an identity provider group did."
    )
    role: TeamRoleName


class ProjectCan(Schema):
    change_regulated: bool = Field(
        description="Turn on regulated corrections as Project Admin, or turn them off as Org Admin."
    )
    read: bool = Field(description="Read the project's data.")
    edit: bool = Field(description="Add entities and files, and change its entities.")
    manage: bool = Field(
        description="Rename, describe, archive or restore it, and allow or restrict sharing."
    )
    manage_members: bool = Field(description="Give and remove access.")
    manage_webhooks: bool = Field(description="Add and change the project's webhooks.")
    export: bool = Field(
        description="Export its entities, with their history, in a bundle for another deployment."
    )
    import_bundles: bool = Field(
        description="Import bundles from other deployments into it: an Org Admin who is also "
        "its Admin (ADR 0096)."
    )
    change_registry: bool = Field(
        description="Move it to another registry: an Org Admin, while it has no entities "
        "(ADR 0115)."
    )
    run: list[Literal["self_hosted", "backend", "container", "vm"]] = Field(
        description="The tiers whose actions you may run here, and whose runs you may cancel. "
        "None while it's archived."
    )


class DateRuleOut(Schema):
    rule: str
    time_zone: str
    today: date


class CalendarDateOut(Schema):
    time_zone: str
    today: date


class ProjectOut(Schema):
    regulated: bool = Field(description="Require reasons for corrections across the project.")
    regulated_changed_by: PersonRef | None
    regulated_changed_at: datetime | None
    time_zone: str = Field(description="The IANA time zone used to judge dates in this project.")
    id: UUID
    name: str
    slug: str
    description: str
    team: TeamRef
    archived: bool = Field(alias="is_archived")
    allow_sharing: bool = Field(
        description="Whether its entities may be shared with other projects: linked into "
        "them, used in their runs, referred to by their entities, or reused as their "
        "duplicates. Off for confidential work (ADR 0067)."
    )
    registry: RegistryRef = Field(
        description="Its registry (ADR 0115): what it registers is one entry, with one ID, "
        "with the same identity in every other project there."
    )
    created_at: datetime
    my_role: ProjectRoleName | None = Field(
        description="Your role, from your own grant or your teams'; null if you have none."
    )
    my_lab_roles: list[str] = Field(
        description="The lab roles you hold here (ADR 0116), from your own grant or your "
        "teams', by name, such as iki/lab_roles.qa: what /lab-roles describes."
    )
    can: ProjectCan = Field(description="What you may do with it.")

    @staticmethod
    def resolve_my_role(project: object) -> ProjectRoleName | None:
        return role_name(getattr(project, "my_role", None))

    @staticmethod
    def resolve_my_lab_roles(project: Project, context: dict[str, Any]) -> list[str]:
        from iki_server.org import permissions

        return sorted(permissions.lab_roles(context["request"].auth, project))

    @staticmethod
    def resolve_can(project: Project, context: dict[str, Any]) -> dict[str, Any]:
        from iki_server.org import permissions, services
        from iki_server.org.permissions import Action
        from iki_server.runs.models import SERVER_TIER
        from iki_server.runs.services import TIER_PERMISSIONS

        user = context["request"].auth
        return {
            "change_regulated": services.can_change_regulated(project, user),
            "read": permissions.can(user, Action.PROJECT_READ, project),
            "edit": permissions.can(user, Action.PROJECT_EDIT, project),
            "manage": permissions.can(user, Action.PROJECT_MANAGE, project),
            "manage_members": permissions.can(user, Action.PROJECT_MEMBERS_MANAGE, project),
            "manage_webhooks": permissions.can(user, Action.PROJECT_WEBHOOKS_MANAGE, project),
            "export": permissions.can(user, Action.PROJECT_EXPORT, project),
            "import_bundles": permissions.can(user, Action.PROJECT_IMPORT, project),
            "change_registry": permissions.can(user, Action.REGISTRIES_MANAGE)
            and not _has_entities(project),
            "run": []
            if project.is_archived
            else [
                t
                for t, a in TIER_PERMISSIONS.items()
                # Iki's own runs are launched by what they do, not from an action's page.
                if t != SERVER_TIER and permissions.can(user, a, project)
            ],
        }


def _has_entities(project: Project) -> bool:
    from iki_server.entities.models import Entity

    known: bool | None = getattr(project, "has_entities", None)  # a list's annotation
    if known is not None:
        return known
    return Entity.objects.filter(owner_project=project).exists()


class ProjectIn(RequestBody):
    time_zone: str | None = Field(None, description="Defaults to the deployment time zone.")
    team: UUID
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=2000)
    registry: UUID | None = Field(
        None,
        description="Its registry (ADR 0115), one its team may use: the default one if not "
        "given. It's fixed once the project has entities.",
    )


class ProjectPatch(RequestBody):
    regulated: bool | None = Field(
        None,
        description="Require reasons for corrections across this project. "
        "Only an Org Admin can turn this off.",
    )
    reason: str | None = Field(
        None, max_length=2000, description="Required when changing regulated."
    )
    time_zone: str | None = Field(None, description="The IANA time zone for future date decisions.")
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=2000)
    archived: bool | None = None
    allow_sharing: bool | None = Field(
        None,
        description="Turning it off keeps entities already shared with other projects there, "
        "until someone takes them out. It can change while the project is archived.",
    )
    registry: UUID | None = Field(
        None,
        description="Move it to another registry its team may use: Org Admins, while it has "
        "no entities (ADR 0115).",
    )


class LabRoleGrantOut(Schema):
    role: str = Field(description="The lab role, by name, such as iki/lab_roles.qa.")
    label: str = Field(
        description="What people call it, such as QA: with its plugin's title after it where "
        "another plugin's role has the same label, such as QA (Lots)."
    )
    declared: bool = Field(
        description="Whether an installed plugin declares it. One that stopped declaring it "
        "leaves its grants, which count for nothing until someone takes them away."
    )
    granted_by: UserOut | None
    granted_at: datetime

    @staticmethod
    def resolve_label(grant: LabRoleGrant) -> str:
        from iki_server.org import lab_roles

        return lab_roles.label(grant.role)

    @staticmethod
    def resolve_declared(grant: LabRoleGrant) -> bool:
        from iki_server.org import lab_roles

        return grant.role in lab_roles.declared()


class ProjectMemberOut(Schema):
    id: UUID
    role: ProjectRoleName
    user: UserOut | None
    team: TeamRef | None
    team_size: int | None = Field(description="For a team's grant, how many people it covers.")
    added_at: datetime
    lab_roles: list[LabRoleGrantOut] = Field(
        description="The lab roles this grant carries beside its role (ADR 0116): its person's, "
        "or everyone's in its team."
    )

    @staticmethod
    def resolve_lab_roles(membership: ProjectMembership) -> list[LabRoleGrant]:
        return list(membership.lab_roles.all())

    @staticmethod
    def resolve_team_size(membership: ProjectMembership) -> int | None:
        team = membership.team
        if team is None:
            return None
        cached = getattr(membership, "team_size", None)
        return int(cached) if cached is not None else team.memberships.count()

    @staticmethod
    def resolve_role(membership: ProjectMembership) -> ProjectRoleName | None:
        return role_name(membership.role)


class ProjectRoleOut(Schema):
    name: ProjectRoleName
    label: str
    description: str


class RoleIn(RequestBody):
    role: ProjectRoleName


class LabRolesIn(RequestBody):
    roles: list[str] = Field(
        max_length=50,
        description="Every lab role the grant should carry, by name (such as "
        "iki/lab_roles.qa): those it has and aren't listed are taken away.",
    )


class LabRoleUseOut(Schema):
    kind: Literal["approval", "field", "state", "signature", "draw"] = Field(
        description=(
            "approval: a workflow step's, which someone with the role approves. field: a "
            "type's field naming people, who must hold the role. state: a state field "
            "(ADR 0125), some of whose states someone with the role sets. signature: an "
            "electronic signature setting one of a state field's states needs (ADR 0126), "
            "which someone with the role gives; `name` is the state field. draw: a purpose "
            "for which the role permits taking material (ADR 0139)."
        )
    )
    owner: str = Field(description="The workflow or type it's in, by name.")
    name: str = Field(description="The step, field or draw purpose.")
    description: str = Field(
        description="What it lets them do: approve “Weigh” in Review, set Status to Approved "
        "or Released on samples, …"
    )


class LabRoleOut(Schema):
    name: str = Field(description="Its name, such as iki/lab_roles.qa.")
    label: str = Field(
        description="What people call it: its label, and where another plugin's role has the "
        "same one, its plugin's title after it, such as QA (Lots)."
    )
    description: str | None
    plugin: str = Field(description="The plugin that declares it.")
    uses: list[LabRoleUseOut] = Field(description="What it lets its holders do.")


class ServiceAccountOut(UserOut):
    description: str
    org_roles: list[OrgRoleName]
    created_at: datetime
    created_by: UserOut | None

    @staticmethod
    def resolve_description(user: User) -> str:
        return user.service_account.description

    @staticmethod
    def resolve_created_at(user: User) -> datetime:
        return user.service_account.created_at

    @staticmethod
    def resolve_created_by(user: User) -> User | None:
        return user.service_account.created_by

    @staticmethod
    def resolve_org_roles(user: User) -> list[str]:
        return org_role_names(user)


class ServiceAccountIn(RequestBody):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=1000)


class ServiceAccountPatch(RequestBody):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)
    active: bool | None = None


def org_role_names(user: User) -> list[str]:
    return sorted(str(r) for r in user.org_roles.values_list("role", flat=True))


def org_roles_from(names: list[OrgRoleName]) -> set[OrgRole]:
    return {OrgRole(name) for name in names}


class NotebookAmendmentVersion(Schema):
    id: UUID
    revision: int


class NotebookAmendmentChain(Schema):
    amends: NotebookAmendmentVersion | None
    amended_by: NotebookAmendmentVersion | None
    pending: NotebookAmendmentVersion | None
    current: NotebookAmendmentVersion | None
    reason: str | None


class NotebookStepIn(RequestBody):
    """The step this work belongs to (ADR 0335). Retry the same submission with the same
    Idempotency-Key header within 24 hours. A new piece of work needs a new key."""

    entry: str = Field(max_length=64, description="The notebook entry, by ID or HRID.")
    block_id: UUID = Field(description="The step block's ID in the entry's document.")

"""Triggers, and what they fired (ADR 0080). Calculations, which run by themselves, are
:mod:`iki_server.api.calculations`' (ADR 0310).

``GET /triggers`` lists the triggers installed plugins provide. None runs until a project's
Admin turns it on there (``POST /projects/{id}/triggers/{name}/enable``), in the web app:
its runs are then launched as them, so no token, and so no agent, can turn one on. Anyone
who can read the project sees which are on, and what each change fired.
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db.models import BooleanField, ExpressionWrapper, Max, Q
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema

from iki_server.accounts.models import User
from iki_server.api.common import caller, project
from iki_server.api.graph import FollowedName
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page, page_sorted
from iki_server.api.problems import Problem
from iki_server.api.runs import Tier
from iki_server.api.schemas import EventSelectorOut, Page, PersonRef, TriggerEvent
from iki_server.entities import access, selectors
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs import catalog, triggers
from iki_server.runs.models import ProjectTrigger, TriggerFiring
from iki_spec.model import Trigger

router = Router(tags=["triggers"])


class RelatedOut(Schema):
    direction: Literal["downstream", "upstream"] = Field(
        description="`downstream`: what was derived from it; `upstream`: what it was derived from."
    )
    depth: int = Field(description="How many edges away, at most.")
    edges: list[FollowedName] = Field(description="The kinds of edge it walks; empty for all.")


class TriggerOut(EventSelectorOut):
    name: str = Field(description="Its qualified name, such as `iki/inventory.hold_derived_tubes`.")
    plugin: str
    label: str
    description: str | None
    event: list[TriggerEvent] = Field(  # type: ignore[assignment]
        description="What fires it (ADR 0311): a record of its type made (`created`), "
        "registered as a new registry entry (`registered`, ADR 0115) or edited or set to "
        "another state (`changed`), any of those listed; a request of its type sent to the "
        "project as a service (`received`, ADR 0232); its schedule (`schedule`); or a "
        "file added in its format (`file_added`)."
    )
    runs_as_account: bool = Field(
        False,
        description="Its runs are launched as a service account the Admin who turns it on "
        "chooses, on their authority: on a schedule, or as a request arrives, since nobody in "
        "the project made it happen (ADR 0081, ADR 0232).",
    )
    type: str = Field(
        description="The entity type it fires for, with its subtypes; empty on a schedule."
    )
    schedule: str = Field(
        description="On a schedule: when it runs, in cron's five fields. Empty otherwise."
    )
    timezone: str = Field(description="On a schedule: the timezone of its times.")
    action: str = Field(description="The qualified name of the action it runs.")
    action_label: str
    input: str = Field(description="The action's input that takes the entity; empty on a schedule.")
    related: dict[str, RelatedOut] = Field(
        description="Other inputs it gives the entities related to the one that fired it "
        "(ADR 0123), by input: each, every one of the input's type in the project that way of "
        "it. All of them or none: past the most an input takes, it fails."
    )
    params: dict[str, Any]
    format: str = ""
    file_param: str = ""
    tier: Tier | None = Field(
        description="Its tier. Costly launches need the enabling Admin’s approval or "
        "pre-authorisation. Null once its action isn’t installed."
    )


def _trigger_out(spec: Trigger) -> dict[str, Any]:
    action = catalog.action(spec.action)
    return {
        "name": spec.qualified_name,
        "plugin": spec.plugin,
        "label": spec.label,
        "description": spec.description,
        **selectors.shown(spec.when),
        "runs_as_account": spec.runs_as_account,
        "type": spec.type,
        "schedule": spec.schedule,
        "timezone": spec.timezone or ("UTC" if spec.schedule else ""),
        "action": spec.action,
        "action_label": action.label if action is not None else spec.action,
        "input": spec.input,
        "related": {
            name: {"direction": r.direction, "depth": r.depth, "edges": list(r.edges)}
            for name, r in spec.related.items()
        },
        "params": spec.params,
        "format": spec.format,
        "file_param": spec.file_param,
        "tier": action.tier if action is not None else None,
    }


def _page(params: PageParams) -> dict[str, Any]:
    return page_sorted(triggers.triggers().items(), params, by=("name",), key=lambda t: (t[0],))


@router.get("/triggers", response=Page[TriggerOut], summary="Installed triggers", by_alias=True)
def list_triggers(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """By name."""
    caller(request)
    found = _page(params)
    return {**found, "items": [_trigger_out(t) for _, t in found["items"]]}


# --- In a project ------------------------------------------------------------------------------


class ProjectTriggerCan(Schema):
    enable: bool = Field(
        description="You may turn it on, or on as you: you're an Admin who can run its action "
        "here, in the web app."
    )
    disable: bool = Field(description="You may turn it off: you're one of the project's Admins.")


class ProjectTriggerOut(TriggerOut):
    enabled: bool
    enabled_by: PersonRef | None = Field(
        description="Who turned it on last: whom an entity trigger's runs are launched as, and on "
        "whose authority a service account's are. Null if nobody ever has."
    )
    enabled_at: datetime | None
    run_as: PersonRef | None = Field(
        description="On a schedule or a request's arrival: the service account its runs are "
        "launched as."
    )
    next_run_at: datetime | None = Field(
        description="On a schedule, while it's on: when it next runs."
    )
    run_as_choices: list[PersonRef] = Field(
        description="For one whose runs are launched as a service account, for the project's "
        "Admins: the accounts it may run as, members who can run its action here."
    )
    disabled_by: PersonRef | None = Field(
        description="Who turned it off. Null while it's on, or when Iki did (see "
        "`disabled_reason`)."
    )
    disabled_at: datetime | None
    disabled_reason: str = Field(
        description="Why Iki turned it off, if it did: its runs could no longer be launched as "
        "the Admin who turned it on."
    )
    last_fired_at: datetime | None
    why_not_enable: str | None = Field(
        description="Why you can't turn it on, for one of the project's Admins who can't."
    )
    can: ProjectTriggerCan


def _project_triggers_out(
    me: User, found: Project, specs: list[tuple[str, Trigger]]
) -> list[dict[str, Any]]:
    rows = triggers.in_project(found)
    last = _last_fired(found)
    web = permissions.token_limits(me) is None
    admin = permissions.can(me, permissions.Action.PROJECT_TRIGGERS_MANAGE, found)
    out = []
    for name, spec in specs:
        row = rows.get(name)
        why = triggers.why_not_enable(me, found, spec) if admin else None
        # One run as a service account can be turned on again to choose another account.
        mine = (
            row is not None
            and row.enabled
            and row.enabled_by_id == me.pk
            and not spec.runs_as_account
        )
        enabled = row.enabled if row is not None else False
        out.append(
            {
                **_trigger_out(spec),
                **_state(row),
                "enabled": enabled,
                "last_fired_at": last.get(name),
                "run_as_choices": triggers.run_as_choices(found, spec) if admin else [],
                "why_not_enable": why,
                "can": {
                    "enable": admin and web and why is None and not mine,
                    "disable": admin and enabled,
                },
            }
        )
    return out


def _last_fired(found: Project) -> dict[str, datetime]:
    return dict(
        TriggerFiring.objects.filter(trigger__project=found)
        .values("trigger__trigger")
        .annotate(last=Max("created_at"))
        .values_list("trigger__trigger", "last")
    )


def _state(row: ProjectTrigger | None) -> dict[str, Any]:
    if row is None:
        return {
            "enabled": False,
            "enabled_by": None,
            "enabled_at": None,
            "disabled_by": None,
            "disabled_at": None,
            "disabled_reason": "",
            "run_as": None,
            "next_run_at": None,
        }
    return {
        "enabled": row.enabled,
        "enabled_by": row.enabled_by,
        "enabled_at": row.enabled_at,
        "run_as": row.run_as,
        "next_run_at": row.next_run_at if row.enabled else None,
        "disabled_by": None if row.enabled else row.disabled_by,
        "disabled_at": None if row.enabled else row.disabled_at,
        "disabled_reason": "" if row.enabled else row.disabled_reason,
    }


@router.get(
    "/projects/{project_id}/triggers",
    response=Page[ProjectTriggerOut],
    summary="Triggers in a project",
    by_alias=True,
)
def project_triggers(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Every installed trigger, by name, and whether it's on in the project, as whom."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_READ)
    paged = _page(params)
    return {**paged, "items": _project_triggers_out(me, found, paged["items"])}


def _one(me: User, found: Project, name: str) -> dict[str, Any]:
    spec = triggers.trigger(name)
    if spec is None:
        raise Problem(404, f"There’s no trigger {name}.")
    return _project_triggers_out(me, found, [(name, spec)])[0]


def _installed(name: str) -> Trigger:
    spec = triggers.trigger(name)
    if spec is None:
        raise Problem(404, f"No trigger `{name}` is installed.")
    return spec


class EnableIn(RequestBody):
    run_as: UUID | None = Field(
        None,
        description="For a trigger whose runs are launched as a service account (on a schedule, "
        "or as a request arrives): the account, one of its `run_as_choices`.",
    )


@router.post(
    "/projects/{project_id}/triggers/{qualified:name}/enable",
    response=ProjectTriggerOut,
    summary="Turn a trigger on in a project",
    by_alias=True,
)
def enable_trigger(
    request: HttpRequest, project_id: UUID, name: str, payload: EnableIn | None = None
) -> dict[str, Any]:
    """From now on an entity trigger's runs are launched as you, and a scheduled one's, or one
    on a request's arrival, as the service account you choose (`run_as`), on your authority:
    either way you must be able to run its action here. Only in the web app: no token, and so
    no agent, can turn one on."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_TRIGGERS_MANAGE)
    _installed(name)
    if permissions.token_limits(me) is not None:
        raise Problem(
            403,
            "Turn triggers on in Iki’s web app. Their runs are launched as you, so tokens "
            "can’t, and no agent can turn one on for you.",
            code="web_only",
        )
    run_as = None
    if payload is not None and payload.run_as is not None:
        run_as = User.objects.filter(pk=payload.run_as).first()
        if run_as is None:
            raise Problem(
                422,
                "Some fields are invalid.",
                errors=[{"pointer": "#/run_as", "detail": "No such service account."}],
            )
    try:
        triggers.enable(me, found, name, run_as=run_as)
    except PermissionDenied:
        raise Problem(403) from None
    except Refused as error:
        raise Problem(409, str(error), code="refused") from None
    return _one(me, found, name)


class DisableIn(RequestBody):
    reason: str = Field("", max_length=2000)


@router.post(
    "/projects/{project_id}/triggers/{qualified:name}/disable",
    response=ProjectTriggerOut,
    summary="Turn a trigger off in a project",
    by_alias=True,
)
def disable_trigger(
    request: HttpRequest, project_id: UUID, name: str, payload: DisableIn | None = None
) -> dict[str, Any]:
    """Changes after this fire nothing; runs it already launched carry on."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_TRIGGERS_MANAGE)
    _installed(name)
    try:
        triggers.disable(me, found, name, reason=payload.reason if payload else "")
    except Refused as error:
        raise Problem(
            422, "Some fields are invalid.", errors=[{"pointer": "#/reason", "detail": str(error)}]
        ) from None
    return _one(me, found, name)


# --- Firings -----------------------------------------------------------------------------------


class FiredEntityOut(Schema):
    id: UUID
    hrid: str
    type: str


class FiredRunOut(Schema):
    id: UUID
    hrid: str
    status: str


class FiringErrorOut(Schema):
    code: str
    message: str


class FiringOut(Schema):
    enabled_by: PersonRef | None = Field(description="The Admin whose authority launched this run.")

    @staticmethod
    def resolve_enabled_by(firing: TriggerFiring) -> User | None:
        return firing.enablement.actor if firing.enablement else None

    id: UUID
    trigger: str = Field(description="The trigger's qualified name.")
    label: str
    event: TriggerEvent
    file_id: UUID | None = Field(None, description="The visible file that fired the trigger.")
    entity: FiredEntityOut | None = Field(
        description="The visible entity its run takes: the one whose change fired it, or one "
        "naming it (`source`)."
    )
    revision: int | None = Field(
        description="The visible entity's revision: the one its change made, or as it was "
        "when `source` changed."
    )
    source: FiredEntityOut | None = Field(
        description="For a trigger on `ref.field` (ADR 0312): the visible record whose change "
        "fired it, which `entity` names. Null otherwise, or when you can't read it."
    )
    source_revision: int | None = Field(description="The revision `source`'s change made.")
    by_reference: bool = Field(
        description="Whether a change to a record `entity` refers to fired it: `source`, when "
        "you can read it."
    )

    @staticmethod
    def resolve_by_reference(firing: TriggerFiring) -> bool:
        return bool(getattr(firing, "by_reference", False))

    scheduled_for: datetime | None = Field(description="On a schedule: the time it was for.")
    since: datetime | None = Field(
        description="On a schedule: the time the last run that succeeded was for, which its "
        "command carries on from. Null for the first."
    )
    state: Literal["pending", "launched", "failed", "skipped"] = Field(
        description="`pending` until its run is launched, just after the change or the time; "
        "`failed` if it couldn't be, or its related entities were too many to give an input "
        "or took too long to find; `skipped` if the trigger was turned off or the entity "
        "archived first, if nothing was related for an input that needs some, or, on a "
        "schedule, while its last run hadn't finished."
    )
    related: dict[str, int] | None = Field(
        description="For a trigger that gives inputs related entities (ADR 0123): how many "
        "each was given, by input, once found."
    )
    run: FiredRunOut | None
    error: FiringErrorOut | None
    created_at: datetime
    fired_at: datetime | None

    @staticmethod
    def resolve_trigger(firing: TriggerFiring) -> str:
        return firing.trigger.trigger

    @staticmethod
    def resolve_label(firing: TriggerFiring) -> str:
        return triggers.label(firing.trigger)


@router.get(
    "/projects/{project_id}/trigger-firings",
    response=Page[FiringOut],
    summary="What a project's triggers fired",
)
def trigger_firings(
    request: HttpRequest,
    project_id: UUID,
    params: Query[PageParams],
    trigger: str | None = None,
) -> dict[str, Any]:
    """Newest first. `trigger` narrows it to one trigger's."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_READ)
    # Kept when its source is hidden below.
    rows = triggers.firings(found).annotate(
        by_reference=ExpressionWrapper(Q(source__isnull=False), output_field=BooleanField())
    )
    if trigger is not None:
        rows = rows.filter(trigger__trigger=trigger)
    result = page(rows, params, newest_first=True)
    firings = result["items"]
    named = {i for f in firings for i in (f.entity_id, f.source_id) if i is not None}
    readable = set(access.traced(me).filter(pk__in=named).values_list("pk", flat=True))
    files = {f.file_id for f in firings if f.file_id is not None}
    readable_files = set(
        access.readable_files(me).filter(pk__in=files).values_list("pk", flat=True)
    )
    for firing in firings:
        if firing.file_id is not None and firing.file_id not in readable_files:
            firing.file = None
        if firing.source_id and firing.source_id not in readable:
            firing.source = None
            firing.source_revision = None
        if firing.entity_id and firing.entity_id not in readable:
            firing.entity = None
            firing.revision = None
            if firing.error:
                firing.error = {
                    **firing.error,
                    "message": "The trigger concerned an entity you can’t read.",
                }
    return result

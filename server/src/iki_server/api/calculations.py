"""Calculations, and where they're turned off (ADR 0310).

``GET /calculations`` lists the calculations installed plugins provide: actions that keep a
record current, with what they read and write. Each runs by itself in every project, with
the credential of whoever made the change it follows. A project's Admin may turn one off
there, with a reason the audit trail keeps (``POST /projects/{id}/calculations/{name}/
disable``), and on again; a change names the revision of the setting it replaces, as its
``ETag``, or ``If-None-Match: *`` where it was never changed.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema

from iki_server.accounts.models import User
from iki_server.api import preconditions
from iki_server.api.common import caller, project
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page_sorted
from iki_server.api.preconditions import IfMatch, IfNoneMatch
from iki_server.api.problems import Problem
from iki_server.api.runs import Tier
from iki_server.api.schemas import Page, PersonRef
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs import calculations
from iki_server.runs.models import ProjectCalculation, Recalculation

router = Router(tags=["calculations"])


class CalculationOut(Schema):
    name: str = Field(
        description="Its action's qualified name, such as `iki/protein.compute_protein_lot`."
    )
    plugin: str
    label: str
    description: str | None
    type: str = Field(description="The type of record it keeps, with its subtypes.")
    input: str = Field(description="The action's input that takes the record.")
    reads: list[str] = Field(
        description="What it reads: the record's own fields, and `reference.field` of what "
        "the references it includes name. A change to any of them works it out again."
    )
    writes: list[str] = Field(description="The fields of the record it works out.")
    recheck: str | None = Field(
        description="For a check whose result mustn't outlive what it read: the text field "
        "an edit of what it reads notes “Needs re-verification” in, clearing what it wrote, "
        "in the edit's transaction. Null for any other calculation."
    )
    registry: bool = Field(
        description="All it writes is its registry entry's facts, so it's worked out once for "
        "each identity, as it's registered, rather than for each project's record."
    )
    tier: Tier


def _calculation_out(calc: calculations.Calculation) -> dict[str, Any]:
    return {
        "name": calc.name,
        "plugin": calc.action.plugin,
        "label": calc.label,
        "description": calc.action.description,
        "type": calc.type,
        "input": calc.input,
        "reads": list(calc.keeps.reads),
        "writes": list(calc.writes),
        "recheck": calc.keeps.recheck or None,
        "registry": calc.of_registry(calc.type),
        "tier": calc.action.tier,
    }


def _page(params: PageParams) -> dict[str, Any]:
    return page_sorted(
        calculations.calculations().values(), params, by=("name",), key=lambda c: (c.name,)
    )


@router.get("/calculations", response=Page[CalculationOut], summary="Installed calculations")
def list_calculations(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """By name."""
    caller(request)
    found = _page(params)
    return {**found, "items": [_calculation_out(c) for c in found["items"]]}


# --- In a project ------------------------------------------------------------------------------


class ProjectCalculationCan(Schema):
    disable: bool = Field(description="You may turn it off: you're one of the project's Admins.")
    enable: bool = Field(description="You may turn it on again: you're one of its Admins.")


class ProjectCalculationOut(CalculationOut):
    enabled: bool = Field(
        description="Whether it runs by itself in the project: on unless an Admin turned it off."
    )
    revision: int | None = Field(
        description="Its setting's revision in the project, as its ETag: send it as If-Match "
        "to change it. Null if it was never changed: send `If-None-Match: *`."
    )
    changed_by: PersonRef | None = Field(description="Who turned it off, or on again, last.")
    changed_at: datetime | None
    reason: str = Field(description="Why it was turned off, while it's off.")
    flagged: int = Field(
        description="How many of the project's records need it worked out again: something it "
        "reads changed, and no run has worked it out from that yet."
    )
    can: ProjectCalculationCan


def _project_out(
    me: User, found: Project, installed: list[calculations.Calculation]
) -> list[dict[str, Any]]:
    rows = calculations.in_project(found)
    admin = permissions.can(me, permissions.Action.PROJECT_TRIGGERS_MANAGE, found)
    flagged = dict(
        Recalculation.objects.filter(entity__owner_project=found)
        .values("action")
        .annotate(n=Count("pk"))
        .values_list("action", "n")
    )
    out = []
    for calc in installed:
        name = calc.name
        row = rows.get(name)
        enabled = row is None or row.enabled
        out.append(
            {
                **_calculation_out(calc),
                **_state(row),
                "flagged": flagged.get(name, 0),
                "can": {"disable": admin and enabled, "enable": admin and not enabled},
            }
        )
    return out


def _state(row: ProjectCalculation | None) -> dict[str, Any]:
    if row is None:
        return {
            "enabled": True,
            "revision": None,
            "changed_by": None,
            "changed_at": None,
            "reason": "",
        }
    return {
        "enabled": row.enabled,
        "revision": row.revision,
        "changed_by": row.changed_by,
        "changed_at": row.changed_at,
        "reason": "" if row.enabled else row.reason,
    }


@router.get(
    "/projects/{project_id}/calculations",
    response=Page[ProjectCalculationOut],
    summary="Calculations in a project",
)
def project_calculations(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Every installed calculation, by name, and whether it's on in the project."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_READ)
    paged = _page(params)
    return {**paged, "items": _project_out(me, found, paged["items"])}


def _one(me: User, found: Project, name: str, response: HttpResponse) -> dict[str, Any]:
    [out] = _project_out(me, found, [_installed(name)])
    if out["revision"] is not None:
        preconditions.tagged(response, out["revision"])
    return out


def _installed(name: str) -> calculations.Calculation:
    calc = calculations.calculation(name)
    if calc is None:
        raise Problem(404, f"No calculation `{name}` is installed.")
    return calc


@router.get(
    "/projects/{project_id}/calculations/{qualified:name}",
    response=ProjectCalculationOut,
    summary="A calculation in a project",
    openapi_extra=preconditions.reads(),
)
def project_calculation(
    request: HttpRequest, project_id: UUID, name: str, response: HttpResponse
) -> dict[str, Any]:
    """Whether it's on in the project, with its setting's ETag once it was ever changed."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_READ)
    _installed(name)
    return _one(me, found, name, response)


class CalculationDisableIn(RequestBody):
    reason: str = Field(
        min_length=1,
        max_length=2000,
        description="Why it shouldn't run by itself here: the audit trail keeps it.",
    )


def _change(
    me: User,
    found: Project,
    name: str,
    if_match: str | None,
    if_none_match: str | None,
    *,
    reason: str | None,
) -> None:
    _installed(name)
    expected = preconditions.expected_or_nothing(if_match, if_none_match)
    try:
        if reason is None:
            calculations.enable(me, found, name, expected=expected)
        else:
            calculations.disable(me, found, name, reason=reason, expected=expected)
    except PermissionDenied:
        raise Problem(403) from None
    except calculations.Stale as stale:
        if stale.current is None:
            raise preconditions.stale(
                None,
                "It was never turned off here, and you sent an ETag: send If-None-Match: * "
                "instead.",
            ) from None
        raise preconditions.stale(stale.current) from None
    except Refused as error:
        raise Problem(409, str(error), code="refused") from None


@router.post(
    "/projects/{project_id}/calculations/{qualified:name}/disable",
    response=ProjectCalculationOut,
    summary="Turn a calculation off in a project",
    openapi_extra=preconditions.changes(),
)
def disable_calculation(
    request: HttpRequest,
    project_id: UUID,
    name: str,
    payload: CalculationDisableIn,
    response: HttpResponse,
    if_match: IfMatch = None,
    if_none_match: IfNoneMatch = None,
) -> dict[str, Any]:
    """From now on it doesn't run by itself here: changes to what it reads still flag the
    records that need it, a recheck still clears its result as an edit is saved, and
    anyone who may run it can. Runs it already started carry on."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_TRIGGERS_MANAGE)
    _change(me, found, name, if_match, if_none_match, reason=payload.reason)
    return _one(me, found, name, response)


@router.post(
    "/projects/{project_id}/calculations/{qualified:name}/enable",
    response=ProjectCalculationOut,
    summary="Turn a calculation on again in a project",
    openapi_extra=preconditions.changes(),
)
def enable_calculation(
    request: HttpRequest,
    project_id: UUID,
    name: str,
    response: HttpResponse,
    if_match: IfMatch = None,
    if_none_match: IfNoneMatch = None,
) -> dict[str, Any]:
    """Runs it by itself here again and queues a batch for records that waited."""
    me = caller(request)
    found = project(me, project_id, permissions.Action.PROJECT_TRIGGERS_MANAGE)
    _change(me, found, name, if_match, if_none_match, reason=None)
    return _one(me, found, name, response)

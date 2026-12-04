"""Review procedures and who chose which (ADRs 0301, 0302).

- ``/review-procedures``: the installed procedures a plugin declares, with their slots
  and flows.
- ``/review-choices/{type}``: the procedure a type's new records are pinned to: the
  deployment's default, which an Org Admin sets or clears with a reason, and with
  ``project``, the project's own choice, which its Admin makes. ``effective`` says which
  applies to the project's next record, if any: without one, creating it is refused
  (409 ``procedure_not_chosen``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema
from pydantic import AwareDatetime, ConfigDict

from iki_server.accounts.models import User
from iki_server.api import common, preconditions
from iki_server.api.entities import _find
from iki_server.api.pagination import PageParams, page_by, page_sorted
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.core.postgresql.patterns import contains_text
from iki_server.entities import services as entity_services
from iki_server.org.permissions import Action
from iki_server.reviews import assignments, choices, pins, readiness, sync
from iki_server.reviews.models import Assignment, Choice
from iki_spec import procedures

router = Router(tags=["reviews"])


class ProcedureSlotOut(Schema):
    id: str
    label: str
    description: str | None = None


class ProcedureFlowOut(Schema):
    id: str
    label: str
    summary: str
    readiness_problem: str | None = Field(
        default=None, description="What the deployment needs before this flow can be chosen."
    )
    route: list[str] = Field(description="Its states in order: the first is where records start.")
    states: list[str] = Field(description="Every state its records can be in.")
    final: str


class ProcedureReturnOut(Schema):
    to: str = Field(description="The earlier unsigned state a signed return sets.")
    by: str = Field(description="The procedure slot that may sign the return.")


class ProcedureStateOut(Schema):
    id: str
    label: str
    description: str | None = None
    set_by: list[str] = Field(description="The slots whose holders set it.")
    locks: bool
    signed: bool
    returns: ProcedureReturnOut | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="A signed return for correction from this state, if declared.",
    )
    signer: str | None = Field(
        default=None,
        description="Who may sign it, or who may not, in words: from its `maker` and "
        "`independent_of`.",
    )


class ProcedureOut(Schema):
    id: str = Field(description="`plugin.name@version`, such as `iki/core.result_review@1`.")
    label: str
    description: str | None = None
    slots: list[ProcedureSlotOut]
    states: list[ProcedureStateOut]
    flows: list[ProcedureFlowOut]


class ReviewChoiceOut(Schema):
    entity_type: str
    project: UUID | None = Field(description="Null for the deployment's default.")
    procedure: str
    flow: str
    binding: dict[str, str] = Field(description="Each slot, to the lab role that plays it.")
    starter: str | None = None
    reason: str | None = None
    chosen_by: UUID
    chosen_at: datetime


class ReviewChoicesOut(Schema):
    entity_type: str
    default: ReviewChoiceOut | None = Field(description="The deployment's default.")
    project: ReviewChoiceOut | None = Field(
        default=None, description="The project's own choice, when a project is given."
    )
    effective: ReviewChoiceOut | None = Field(
        default=None,
        description="What the project's next record is pinned to: its choice for the type "
        "or an ancestor, else the deployment's. Null: creating one is refused.",
    )
    fitting: dict[str, list[str]] = Field(
        description="Each installed procedure that fits the type, with the flows that do."
    )


class ReviewChoiceIn(Schema):
    model_config = ConfigDict(extra="forbid")
    procedure: str = Field(min_length=1, max_length=160)
    flow: str = Field(min_length=1, max_length=63)
    binding: dict[str, str] | None = Field(
        default=None,
        description="Lab roles for some of its slots; the rest play their `iki/lab_roles` role.",
    )
    reason: str = Field(
        default="",
        max_length=choices.MAX_REASON,
        description="Why. Required for the deployment's default.",
    )


class ReviewClearIn(Schema):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=choices.MAX_REASON)


def _procedure_out(qualified: str) -> dict[str, Any]:
    p = sync.declared()[qualified]
    labels = {n: s.label for n, s in p.states.items()}
    states = []
    for name, st in p.states.items():
        # Its edits window: the first state of the first flow it's in.
        window = next((f.open for f in p.flows.values() if name in f.states), "")
        signer = None
        if st.maker is not None:
            signer = procedures.maker_words(st.maker, window, labels)
        elif st.independent_of:
            signer = procedures.exclusion_words(st.independent_of, open=window, labels=labels)
        states.append(
            {
                "id": name,
                "label": st.label,
                "description": st.description,
                "set_by": list(st.set_by),
                "locks": st.locks,
                "signed": st.signature is not None,
                "returns": {"to": st.returns.to, "by": st.returns.by} if st.returns else None,
                "signer": signer,
            }
        )
    return {
        "id": qualified,
        "label": p.label,
        "description": p.description,
        "slots": [
            {"id": n, "label": s.label, "description": s.description} for n, s in p.slots.items()
        ],
        "states": states,
        "flows": [
            {
                "id": n,
                "label": f.label,
                "summary": f.summary,
                "readiness_problem": readiness.signing_problem(p, n),
                "route": list(f.route),
                "states": list(f.states),
                "final": f.final,
            }
            for n, f in p.flows.items()
        ],
    }


def _choice_out(c: Choice | None) -> dict[str, Any] | None:
    if c is None:
        return None
    return {
        "entity_type": c.entity_type,
        "project": c.project_id,
        "procedure": c.procedure_id,
        "flow": c.flow,
        "binding": c.binding,
        "starter": c.starter or None,
        "reason": c.reason or None,
        "chosen_by": c.chosen_by_id,
        "chosen_at": c.chosen_at,
    }


@router.get(
    "/review-procedures", response=Page[ProcedureOut], summary="List installed review procedures"
)
def list_procedures(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    me = common.caller(request)
    common.require_scope(me, "read")
    found = page_sorted(sync.declared(), params, by=("id",), key=lambda q: (q,))
    return {**found, "items": [_procedure_out(q) for q in found["items"]]}


def _current(project: Any, type_name: str) -> Choice | None:  # noqa: ANN401 - a Project or None
    return (
        Choice.objects.filter(project=project, entity_type=type_name, superseded_at__isnull=True)
        .select_related("procedure")
        .first()
    )


def _choices(type_name: str, project: Any) -> dict[str, Any]:  # noqa: ANN401 - a Project or None
    return {
        "entity_type": type_name,
        "default": _choice_out(_current(None, type_name)),
        "project": _choice_out(_current(project, type_name)) if project is not None else None,
        "effective": _choice_out(pins.chosen(project, type_name)) if project is not None else None,
        "fitting": choices.fitting(type_name),
    }


@router.get(
    "/review-choices/{qualified:name}",
    response=ReviewChoicesOut,
    summary="A type's review procedure choices",
)
def get_choices(request: HttpRequest, name: str, project: UUID | None = None) -> dict[str, Any]:
    me = common.caller(request)
    common.require_scope(me, "read")
    found = common.project(me, project, Action.PROJECT_READ) if project else None
    choices.fitting(name)  # refuses a type that isn't reviewed
    return _choices(name, found)


@router.put(
    "/review-choices/{qualified:name}",
    response=ReviewChoicesOut,
    summary="Choose a type's review procedure",
)
def put_choice(
    request: HttpRequest, name: str, payload: ReviewChoiceIn, project: UUID | None = None
) -> dict[str, Any]:
    """Without ``project``: the deployment's default, for Org Admins, with a reason. With
    it: the project's choice, for its Admins. Records already made keep their procedure."""
    me = common.caller(request)
    common.require_scope(me, "write")
    found = common.project(me, project, Action.PROJECT_MANAGE) if project else None
    choices.choose(
        me,
        project=found,
        type_name=name,
        procedure=payload.procedure,
        flow=payload.flow,
        binding=payload.binding,
        reason=payload.reason,
    )
    return _choices(name, found)


@router.post(
    "/review-choices/{qualified:name}/clear",
    response=ReviewChoicesOut,
    summary="Clear a type's review procedure choice",
)
def clear_choice(
    request: HttpRequest, name: str, payload: ReviewClearIn, project: UUID | None = None
) -> dict[str, Any]:
    me = common.caller(request)
    common.require_scope(me, "write")
    found = common.project(me, project, Action.PROJECT_MANAGE) if project else None
    choices.clear(me, project=found, type_name=name, reason=payload.reason)
    return _choices(name, found)


class ReviewPersonOut(Schema):
    id: UUID
    name: str


class EligibleReviewerOut(ReviewPersonOut):
    email: str


class ReviewAssignmentOut(Schema):
    id: UUID
    entity: UUID
    hrid: str
    entity_type: str
    project: UUID
    stage: str
    assignee: ReviewPersonOut
    assigned_by: ReviewPersonOut
    due_at: datetime
    version: int
    status: Literal["planned", "pending", "needs_reassignment", "completed"]
    invalid_reason: str | None
    completed_revision: int | None


class ReviewStageOut(Schema):
    id: str
    label: str
    ready: bool
    can_assign: bool
    assignment: ReviewAssignmentOut | None


class ReviewAssignmentsOut(Schema):
    entity: UUID
    revision: int
    field: str | None
    stages: list[ReviewStageOut]


class EligibleReviewerFilters(PageParams):
    q: str = Field("", max_length=200, description="Filter by part of a name or email address.")


class ReviewAssignmentIn(Schema):
    model_config = ConfigDict(extra="forbid")

    assignee: UUID
    due_at: AwareDatetime
    version: int | None = Field(
        ge=1, description="The current assignment version. Use null for the first assignment."
    )
    reason: str = Field("", max_length=choices.MAX_REASON, description="Required for a change.")


def _person_out(user: User) -> dict[str, Any]:
    return {"id": user.pk, "name": user.name}


def _assignment_out(row: Assignment) -> dict[str, Any]:
    if row.completed_revision is not None:
        status = "completed"
    elif row.invalid_reason:
        status = "needs_reassignment"
    else:
        status = "pending" if row.active else "planned"
    return {
        "id": row.pk,
        "entity": row.entity_id,
        "hrid": row.entity.hrid,
        "entity_type": row.entity.type,
        "project": row.entity.owner_project_id,
        "stage": row.stage,
        "assignee": _person_out(row.assignee),
        "assigned_by": _person_out(row.assigned_by),
        "due_at": row.due_at,
        "version": row.version,
        "status": status,
        "invalid_reason": row.invalid_reason or None,
        "completed_revision": row.completed_revision,
    }


@router.get(
    "/entities/{ref}/review-assignments",
    response=ReviewAssignmentsOut,
    summary="Review stages and their assignments",
)
def get_review_assignments(
    request: HttpRequest, ref: str, project: UUID | None = None
) -> dict[str, Any]:
    me = common.caller(request)
    entity = _find(me, ref, project)
    plan = assignments.plan_of(entity)
    stages = []
    if plan is not None:
        assigned = assignments.for_entity(entity)
        for name, state in plan.stages.items():
            row = assigned.get(name)
            stages.append(
                {
                    "id": name,
                    "label": state.label,
                    "ready": plan.current in plan.sources[name],
                    "can_assign": assignments.changeable(plan, name, row)
                    and assignments.can_assign(me, entity, plan, row),
                    "assignment": _assignment_out(row) if row else None,
                }
            )
    return {
        "entity": entity.pk,
        "revision": entity.revision,
        "field": plan.field if plan else None,
        "stages": stages,
    }


@router.get(
    "/entities/{ref}/review-assignments/{stage}/eligible",
    response=Page[EligibleReviewerOut],
    summary="List people eligible to sign a review stage",
)
def list_eligible_reviewers(
    request: HttpRequest,
    ref: str,
    stage: str,
    filters: Query[EligibleReviewerFilters],
    project: UUID | None = None,
) -> dict[str, Any]:
    me = common.caller(request)
    entity = _find(me, ref, project)
    plan = assignments.plan_of(entity)
    if plan is None or stage not in plan.stages:
        raise Problem(404, "This record's pinned procedure has no such review stage.")
    row = assignments.for_entity(entity).get(stage)
    if not assignments.can_assign(me, entity, plan, row):
        raise Problem(403, "The author can name the reviewer, and a project Admin can substitute.")
    candidates = assignments.candidates(plan, plan.stages[stage])
    if row is not None and row.invalid_reason:
        candidates = candidates.exclude(pk=row.assignee_id)
    if text := filters.q.strip():
        candidates = candidates.filter(Q(name__icontains=text) | Q(contains_text("email", text)))
    eligible = assignments.eligible(entity, plan, plan.stages[stage], candidates)
    found = page_sorted(
        eligible,
        filters,
        by=("name", "id"),
        key=lambda user: ((user.name or user.email).casefold(), str(user.pk)),
    )
    return {**found, "items": [{**_person_out(u), "email": u.email} for u in found["items"]]}


@router.put(
    "/entities/{ref}/review-assignments/{stage}",
    response=ReviewAssignmentOut,
    summary="Name or substitute the reviewer for a stage",
    openapi_extra=preconditions.changes(tagged=False),
)
def put_review_assignment(
    request: HttpRequest,
    ref: str,
    stage: str,
    payload: ReviewAssignmentIn,
    project: UUID | None = None,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Use the record revision as If-Match and the current assignment version in the body.
    Substituting a reviewer or changing a due date requires a reason."""
    me = common.caller(request)
    common.require_scope(me, "write")
    entity = _find(me, ref, project)
    try:
        row = assignments.assign(
            me,
            entity,
            stage,
            assignee=payload.assignee,
            due_at=payload.due_at,
            reason=payload.reason,
            expected_revision=preconditions.expected(if_match),
            expected_version=payload.version,
        )
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except entity_services.Stale as stale:
        raise preconditions.stale_revision(stale.current) from None
    except assignments.StaleAssignment as stale_assignment:
        raise Problem(409, str(stale_assignment), code="review_assignment_changed") from None
    except assignments.IneligibleReviewer as ineligible:
        raise Problem(409, str(ineligible), code="reviewer_ineligible") from None
    except assignments.AssignmentRefused as refused:
        raise Problem(
            409,
            str(refused),
            code="review_assignment_refused",
            errors=[{"pointer": f"#/{refused.field}", "detail": str(refused)}]
            if refused.field
            else None,
        ) from None
    return _assignment_out(row)


@router.get(
    "/me/review-assignments",
    response=Page[ReviewAssignmentOut],
    summary="Pending review assignments, by due date",
)
def list_my_review_assignments(
    request: HttpRequest, params: Query[PageParams], project: UUID | None = None
) -> dict[str, Any]:
    me = common.caller(request)
    common.require_scope(me, "read")
    rows = assignments.inbox(me)
    if project is not None:
        rows = rows.filter(entity__owner_project=project)
    found = page_by(rows, params, by=("due_at", "pk"))
    return {**found, "items": [_assignment_out(row) for row in found["items"]]}

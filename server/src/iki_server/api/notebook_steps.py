"""Bench work done from a notebook entry's step (ADR 0335): what each step did.

The work itself is the ordinary operation, a draw or a run, sent with a ``step`` that names
the entry, the step's block and an idempotency key (:class:`NotebookStepIn`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.db.models import Count
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema

from iki_server.accounts.models import User
from iki_server.amounts.services import shown
from iki_server.api.common import caller
from iki_server.api.entities import RefOut
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import AgentOut, NotebookStepIn, Page, PersonRef, ProjectRef, agent_out
from iki_server.entities import access, notebook_steps, notebooks, resolve, services
from iki_server.entities.models import NotebookStepWork, Request, RequestLine
from iki_server.entities.values import UNREADABLE_REFERENCE, Invalid
from iki_server.runs.models import ActionRun, RunBatch, RunStatus
from iki_spec import units

router = Router(tags=["notebook entries"])


def step_of(user: User, given: NotebookStepIn) -> notebook_steps.Step:
    """The step ``given`` names, in an entry the user can read: else 422 at ``step/entry``."""
    try:
        entry = resolve.find(user, given.entry)
    except Problem:
        entry = None
    if entry is None or not notebooks.is_entry(entry.type):
        raise Invalid({"step/entry": ["isn't a notebook entry you can read."]})
    return notebook_steps.Step(entry, given.block_id, given.idempotency_key)


class StepWorkDrawOut(Schema):
    movement: UUID = Field(description="The draw in the record's ledger.")
    record: UUID | Literal["unreadable"] = Field(
        description="What it was drawn from, or `unreadable` if you can't read it."
    )
    amount: str = Field(pattern=r"^\d+(\.\d+)?$", description="How much, in `unit`.")
    unit: str
    unit_symbol: str = Field(description="`unit` as people write it, such as μL.")
    purpose: str | None


#: What ``at`` says of a run or batch launched where the work was done before it was imported.
_AT = (
    "The deployment it stayed at, when the work was imported without it (ADR 0378): it has no "
    "page here, and is as it was there. Null for one here."
)


class StepWorkRunOut(Schema):
    id: UUID
    hrid: str = Field(description="Such as RUN-000123.")
    action: str
    status: RunStatus
    at: str | None = Field(None, description=_AT)


class StepWorkBatchOut(Schema):
    id: UUID
    hrid: str = Field(description="Such as BAT-000123.")
    action: str
    size: int = Field(description="How many runs it launched.")
    at: str | None = Field(None, description=_AT)


class StepWorkRequestOut(Schema):
    id: UUID
    hrid: str = Field(description="Such as REQ-000123.")
    title: str
    service: ProjectRef = Field(description="The service it was sent to.")
    counts: dict[str, int] = Field(
        description="How many of its samples' lines are in each state (ADR 0335): "
        "`GET /entities/{ref}/request/lines` lists them."
    )


class StepWorkOut(Schema):
    id: UUID
    step: UUID = Field(description="The step block's ID in the entry's document.")
    kind: Literal["draw", "run", "batch", "request"] = Field(
        description="`draw`: stock drawn for the step; `run`: an analysis launched from it; "
        "`batch`: an analysis launched on each of several records; `request`: its samples "
        "sent to a service."
    )
    user: PersonRef = Field(description="Who did it.")
    agent: AgentOut | None = Field(description="The agent that did it for them, if one did.")
    via: str
    created_at: datetime
    draw: StepWorkDrawOut | None = Field(description="For a draw.")
    run: StepWorkRunOut | None = Field(description="For a run, if you can read its project.")
    batch: StepWorkBatchOut | None = Field(description="For a batch, if you can read its project.")
    request: StepWorkRequestOut | None = Field(description="For a request, if you can read it.")


class StepWorkPage(Page[StepWorkOut]):
    refs: dict[str, RefOut] = Field(
        default_factory=dict, description="The records drawn from that you can read, by ID."
    )


def _requests_out(user: User, ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    """The requests sent from steps that ``user`` can read, with their lines' counts."""
    if not ids:
        return {}
    found = {
        r.entity_id: r
        for r in Request.objects.select_related("entity", "service").filter(
            entity__in=access.visible(user).filter(pk__in=ids)
        )
    }
    counts: dict[UUID, dict[str, int]] = {pk: {} for pk in found}
    for request_id, state, n in (
        RequestLine.objects.filter(request_id__in=found)
        .values_list("request_id", "state")
        .annotate(n=Count("id"))
        .order_by()
    ):
        counts[request_id][state] = n
    titles = services.titles_of([r.entity for r in found.values()])
    return {
        pk: {
            "id": pk,
            "hrid": r.entity.hrid,
            "title": titles.get(pk, r.entity.hrid),
            "service": {"id": r.service.pk, "name": r.service.name, "slug": r.service.slug},
            "counts": counts[pk],
        }
        for pk, r in found.items()
    }


def work_out(user: User, items: list[NotebookStepWork]) -> dict[str, Any]:
    """The step work as ``StepWorkOut``s, with the records drawn from that ``user`` reads."""
    from iki_server.runs import services as runs

    drawn = {w.movement.entity_id for w in items if w.movement is not None}
    refs, _ = resolve.lookup(user, {"ref": drawn, "file": set()})
    readable_runs = set(
        runs.visible_runs(user)
        .filter(pk__in=[w.run_id for w in items if w.run_id])
        .values_list("pk", flat=True)
    )
    readable_batches = set(
        runs.visible_batches(user)
        .filter(pk__in=[w.batch_id for w in items if w.batch_id])
        .values_list("pk", flat=True)
    )
    # What imported work launched where it was done (ADR 0378): shown as it was there, or
    # as it is here once a later bundle brought it.
    kept = {k: [w.imported[k]["id"] for w in items if k in w.imported] for k in ("run", "batch")}
    arrived_runs: dict[str, ActionRun | RunBatch] = {
        str(r.pk): r for r in runs.visible_runs(user).filter(pk__in=kept["run"])
    }
    arrived_batches: dict[str, ActionRun | RunBatch] = {
        str(b.pk): b for b in runs.visible_batches(user).filter(pk__in=kept["batch"])
    }
    sent = _requests_out(user, [w.request_id for w in items if w.request_id])
    out = []
    for w in items:
        m = w.movement
        out.append(
            {
                "id": w.pk,
                "step": w.block_id,
                "kind": w.kind,
                "user": w.user,
                "agent": agent_out(w.agent),
                "via": w.via,
                "created_at": w.created_at,
                "draw": {
                    "movement": m.pk,
                    "record": m.entity_id if m.entity_id in refs else UNREADABLE_REFERENCE,
                    "amount": shown(m.change.copy_abs()),
                    "unit": m.unit,
                    "unit_symbol": units.symbol(m.unit),
                    "purpose": m.purpose,
                }
                if m is not None
                else None,
                "run": _launched(
                    w.run if w.run is not None and w.run.pk in readable_runs else None,
                    w.imported.get("run"),
                    arrived_runs,
                    "status",
                ),
                "batch": _launched(
                    w.batch if w.batch is not None and w.batch.pk in readable_batches else None,
                    w.imported.get("batch"),
                    arrived_batches,
                    "size",
                ),
                "request": sent.get(w.request_id) if w.request_id else None,
            }
        )
    return {"items": out, "refs": {str(pk): ref for pk, ref in refs.items()}}


def _launched(
    here: ActionRun | RunBatch | None,
    kept: dict[str, Any] | None,
    arrived: dict[str, ActionRun | RunBatch],
    detail: str,
) -> dict[str, Any] | None:
    """A run or batch a step launched: ``here``, the user's to read; or as an import ``kept``
    it, from where the work was done, unless it has arrived here since."""
    if here is None and kept is not None:
        here = arrived.get(kept["id"])
        if here is None:
            return {**kept, "id": UUID(kept["id"])}
    if here is None:
        return None
    return {
        "id": here.pk,
        "hrid": here.hrid,
        "action": here.action,
        detail: getattr(here, detail),
        "at": None,
    }


@router.get(
    "/notebook-entries/{ref}/step-work",
    response=StepWorkPage,
    summary="What an entry's steps did",
)
def list_step_work(request: HttpRequest, ref: str, params: Query[PageParams]) -> dict[str, Any]:
    """Oldest first: the stock drawn for each step and the analyses launched from it, each
    once, with who did it and when (ADR 0335). Readers of the entry read it."""
    me = caller(request)
    entry = resolve.find(me, ref)
    if not notebooks.is_entry(entry.type) or not access.can_read(me, entry):
        raise Problem(404, "No such notebook entry.")
    found = page(
        NotebookStepWork.objects.filter(entity=entry).select_related(
            "movement", "run", "batch", "request", "user", "agent"
        ),
        params,
        key="id",
    )
    shown = work_out(me, found["items"])
    return {**found, **shown}

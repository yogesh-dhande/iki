"""Bench work done from a notebook entry's step (ADR 0335): what each step did.

The work itself is the ordinary operation, a draw or a run, sent with a ``step`` that names
the entry, the step's block and an idempotency key (:class:`NotebookStepIn`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.http import HttpRequest
from ninja import Field, Query, Router, Schema

from iki_server.accounts.models import User
from iki_server.amounts.services import shown
from iki_server.api.common import caller
from iki_server.api.entities import RefOut
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import AgentOut, Page, PersonRef, agent_out
from iki_server.entities import access, notebook_steps, notebooks, resolve
from iki_server.entities.models import NotebookStepWork
from iki_server.entities.values import UNREADABLE_REFERENCE, Invalid
from iki_server.runs.models import RunStatus
from iki_spec import units

router = Router(tags=["notebook entries"])


class NotebookStepIn(Schema):
    """The step of a notebook entry this work is done from (ADR 0335). Iki records the work
    against the step once per key: send the same key to retry the same work after a
    timeout, and it's found rather than done again. A new piece of work needs a new key."""

    entry: str = Field(max_length=64, description="The notebook entry, by ID or HRID.")
    block_id: UUID = Field(description="The step block's ID in the entry's document.")
    idempotency_key: UUID = Field(
        description="Chosen by the client for this piece of work, such as a random UUID."
    )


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


class StepWorkRunOut(Schema):
    id: UUID
    hrid: str = Field(description="Such as RUN-000123.")
    action: str
    status: RunStatus


class StepWorkBatchOut(Schema):
    id: UUID
    hrid: str = Field(description="Such as BAT-000123.")
    action: str
    size: int = Field(description="How many runs it launched.")


class StepWorkOut(Schema):
    id: UUID
    step: UUID = Field(description="The step block's ID in the entry's document.")
    kind: Literal["draw", "run", "batch"] = Field(
        description="`draw`: stock drawn for the step; `run`: an analysis launched from it; "
        "`batch`: an analysis launched on each of several records."
    )
    user: PersonRef = Field(description="Who did it.")
    agent: AgentOut | None = Field(description="The agent that did it for them, if one did.")
    via: str
    created_at: datetime
    draw: StepWorkDrawOut | None = Field(description="For a draw.")
    run: StepWorkRunOut | None = Field(description="For a run, if you can read its project.")
    batch: StepWorkBatchOut | None = Field(description="For a batch, if you can read its project.")


class StepWorkPage(Page[StepWorkOut]):
    refs: dict[str, RefOut] = Field(
        default_factory=dict, description="The records drawn from that you can read, by ID."
    )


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
                "run": {
                    "id": w.run.pk,
                    "hrid": w.run.hrid,
                    "action": w.run.action,
                    "status": w.run.status,
                }
                if w.run is not None and w.run.pk in readable_runs
                else None,
                "batch": {
                    "id": w.batch.pk,
                    "hrid": w.batch.hrid,
                    "action": w.batch.action,
                    "size": w.batch.size,
                }
                if w.batch is not None and w.batch.pk in readable_batches
                else None,
            }
        )
    return {"items": out, "refs": {str(pk): ref for pk, ref in refs.items()}}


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
            "movement", "run", "batch", "user", "agent"
        ),
        params,
        key="id",
    )
    shown = work_out(me, found["items"])
    return {**found, **shown}

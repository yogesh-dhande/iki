"""Bench work done from a notebook entry's step (ADR 0335, roadmap 62w).

A scientist working through an entry draws stock for a step, launches the step's
analysis and sends its samples to a service from the step itself. Each is the ordinary
operation, a draw from a record's amount (ADR 0139), an action run (ADR 0042), or a request
made and sent (ADR 0132), made with what says which step it was for:
the entry and the step's block. The POST receipt (ADR 0413) commits alongside
the work. The work keeps its own identity for the lifetime of the entry.

A step's work is recorded only while the entry can change: an entry locked by review or
released is amended instead (ADR 0361). The work stays attributed and append-only, as
the ledger and the run it points to are.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction

from iki_server.audit import log
from iki_server.core.ids import uuid7
from iki_server.entities import access, notebooks
from iki_server.entities.models import Entity, NotebookStepWork, StepWorkKind
from iki_server.entities.values import Invalid
from iki_server.org.services import Refused

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.amounts.models import Movement
    from iki_server.runs.models import ActionRun

__all__ = ["Step", "draw", "launch", "launch_each", "of_entry", "step_blocks"]

#: Where a problem with the step is reported, as the API names it.
FIELD = "step"


@dataclass(frozen=True)
class Step:
    """Which step of which entry the work is for."""

    entry: Entity
    block_id: UUID


def step_blocks(entry: Entity) -> dict[str, dict[str, Any]]:
    """The entry's step blocks in its current draft, by block ID."""
    _, body, _ = notebooks.draft(entry)
    return {b["block_id"]: b for b in body if b.get("kind") == "step" and b.get("block_id")}


def _may_record(user: User, step: Step) -> None:
    """Whether the work may be recorded against the step now: by an Editor of the entry,
    while it can change, against a step it has."""
    from iki_server.entities import states

    entry = Entity.objects.get(pk=step.entry.pk)
    if not notebooks.is_entry(entry.type):
        raise Invalid({f"{FIELD}/entry": ["isn't a notebook entry."]})
    if not access.can_edit(user, entry):
        raise PermissionDenied(f"Recording work against {entry.hrid} needs Editor in its project.")
    if entry.archived_at is not None or entry.purged_at is not None:
        raise Refused(f"{entry.hrid} is archived: restore it before recording work in it.")
    if why := states.locked_why(entry, doing="have work recorded against it"):
        raise Refused(why)
    if str(step.block_id) not in step_blocks(entry):
        raise Invalid({f"{FIELD}/block_id": [f"isn't a step of {entry.hrid}."]})


def _record[T](
    user: User,
    step: Step,
    kind: StepWorkKind,
    work: Callable[[], T],
    target: Callable[[T], dict[str, Any]],
) -> T:
    _may_record(user, step)
    with transaction.atomic():
        made = work()
        resources = target(made)
        recorded = NotebookStepWork.objects.create(
            entity=step.entry,
            block_id=step.block_id,
            key=uuid7(),
            kind=kind,
            user=user,
            agent=log.current_agent(),
            via=log.current_via(),
            client=log.current_oauth_client(),
            **resources,
        )
        log.record(
            "notebook.step_work_recorded",
            actor=user,
            target=step.entry,
            project=step.entry.owner_project,
            data={
                "work": str(recorded.pk),
                "step": str(step.block_id),
                "kind": kind.value,
                **{k: str(v.pk) for k, v in resources.items()},
            },
        )
    return made


def draw(user: User, step: Step, do: Callable[[Entity], Movement]) -> Movement:
    return _record(user, step, StepWorkKind.DRAW, lambda: do(step.entry), lambda m: {"movement": m})


def _same_project(step: Step, project_id: UUID, what: str = "analysis runs") -> None:
    if step.entry.owner_project_id != project_id:
        owner = step.entry.owner_project
        name = owner.name if owner is not None else "the entry's project"
        raise Invalid({f"{FIELD}/entry": [f"is in {name}: a step's {what} there."]})


def launch(user: User, step: Step, project_id: UUID, do: Callable[[], ActionRun]) -> ActionRun:
    _same_project(step, project_id)
    return _record(user, step, StepWorkKind.RUN, do, lambda run: {"run": run})


def launch_each(
    user: User, step: Step, project_id: UUID, do: Callable[[], Sequence[ActionRun]]
) -> list[ActionRun]:
    _same_project(step, project_id)
    return _record(
        user, step, StepWorkKind.BATCH, lambda: list(do()), lambda rows: {"batch": rows[0].batch}
    )


def send(user: User, step: Step, project_id: UUID, do: Callable[[], Entity]) -> Entity:
    _same_project(step, project_id, "request is made")
    return _record(user, step, StepWorkKind.REQUEST, do, lambda request: {"request": request})


def of_entry(entry: Entity) -> list[NotebookStepWork]:
    """What the entry's steps did, oldest first."""
    return list(
        NotebookStepWork.objects.filter(entity=entry)
        .select_related("movement", "run", "batch", "request", "user", "agent")
        .order_by("created_at", "pk")
    )

"""Bench work done from a notebook entry's step (ADR 0335, roadmap 62w).

A scientist working through an entry draws stock for a step, launches the step's
analysis and sends its samples to a service from the step itself. Each is the ordinary
operation, a draw from a record's amount (ADR 0139), an action run (ADR 0042), or a request
made and sent (ADR 0132), made with what says which step it was for:
the entry, the step's block and an idempotency key the client chose for this piece of
work. Iki records the work against the step in :class:`NotebookStepWork`, in the same
transaction as the work, once per key. A retried submission, after a timeout or a lost
response, sends the same key and gets the work already done back instead of doing it
again: no second draw from the tube, no second run, and no second request.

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
from django.db import IntegrityError, transaction

from iki_server.audit import log
from iki_server.entities import access, notebooks
from iki_server.entities.models import Entity, NotebookStepWork, StepWorkKind
from iki_server.entities.values import Invalid
from iki_server.org.services import Refused

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.amounts.models import Movement
    from iki_server.runs.models import ActionRun, RunBatch

__all__ = ["Step", "draw", "launch", "launch_each", "of_entry", "step_blocks"]

#: Where a problem with the step is reported, as the API names it.
FIELD = "step"
KEY_REUSED = (
    "was used for other work in this entry. Send a new key for new work, and the same key "
    "only to retry the same work."
)


@dataclass(frozen=True)
class Step:
    """Which step of which entry the work is for, and the key that makes it once."""

    entry: Entity
    block_id: UUID
    key: UUID


def step_blocks(entry: Entity) -> dict[str, dict[str, Any]]:
    """The entry's step blocks in its current draft, by block ID."""
    _, body, _ = notebooks.draft(entry)
    return {b["block_id"]: b for b in body if b.get("kind") == "step" and b.get("block_id")}


def _done(user: User, step: Step, kind: StepWorkKind) -> NotebookStepWork | None:
    """The work this key already did, if it did: refused if the key did other work."""
    found = (
        NotebookStepWork.objects.select_related("movement", "run", "batch", "request")
        .filter(entity=step.entry, key=step.key)
        .first()
    )
    if found is None:
        return None
    if found.kind != kind or found.block_id != step.block_id or found.user_id != user.pk:
        raise Invalid({f"{FIELD}/idempotency_key": [KEY_REUSED]})
    return found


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


def _once[T](
    user: User,
    step: Step,
    kind: StepWorkKind,
    work: Callable[[], T],
    target: Callable[[T], dict[str, Any]],
    replayed: Callable[[NotebookStepWork], T],
) -> tuple[T, bool]:
    """Does ``work`` and records it against the step, together, unless the key did it
    already: then returns what it did, and True."""
    found = _done(user, step, kind)
    if found is not None:
        return replayed(found), True
    _may_record(user, step)
    try:
        with transaction.atomic():
            made = work()
            recorded = NotebookStepWork.objects.create(
                entity=step.entry,
                block_id=step.block_id,
                key=step.key,
                kind=kind,
                user=user,
                agent=log.current_agent(),
                via=log.current_via(),
                client=log.current_oauth_client(),
                **target(made),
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
                    **{k: str(v.pk) for k, v in target(made).items()},
                },
            )
    except IntegrityError:
        # The same key, sent twice at once: the first to commit did the work, and this
        # attempt's work was rolled back with it.
        found = _done(user, step, kind)
        if found is None:
            raise
        return replayed(found), True
    return made, False


def draw(
    user: User,
    step: Step,
    entity: Entity,
    do: Callable[[Entity], Movement],
) -> tuple[Movement, bool]:
    """Draws from ``entity`` into the entry for the step: ``do`` makes the draw, with the
    entry as what it was used in. Returns the movement, and whether a retry found it."""

    def replayed(found: NotebookStepWork) -> Movement:
        assert found.movement is not None  # noqa: S101 - a draw's
        if found.movement.entity_id != entity.pk:
            raise Invalid({f"{FIELD}/idempotency_key": [KEY_REUSED]})
        return found.movement

    return _once(
        user,
        step,
        StepWorkKind.DRAW,
        lambda: do(step.entry),
        lambda movement: {"movement": movement},
        replayed,
    )


def _same_project(step: Step, project_id: UUID, what: str = "analysis runs") -> None:
    if step.entry.owner_project_id != project_id:
        owner = step.entry.owner_project
        name = owner.name if owner is not None else "the entry's project"
        raise Invalid({f"{FIELD}/entry": [f"is in {name}: a step's {what} there."]})


def launch(
    user: User, step: Step, project_id: UUID, do: Callable[[], ActionRun]
) -> tuple[ActionRun, bool]:
    """Launches the step's analysis with ``do``, in the entry's project."""

    def replayed(found: NotebookStepWork) -> ActionRun:
        assert found.run is not None  # noqa: S101 - a run's
        return found.run

    _same_project(step, project_id)
    return _once(user, step, StepWorkKind.RUN, do, lambda run: {"run": run}, replayed)


def launch_each(
    user: User, step: Step, project_id: UUID, do: Callable[[], Sequence[ActionRun]]
) -> tuple[list[ActionRun], bool]:
    """Launches the step's analysis on each of several records, as one batch."""
    from iki_server.runs.models import ActionRun

    def replayed(found: NotebookStepWork) -> list[ActionRun]:
        return list(ActionRun.objects.filter(batch=found.batch).order_by("created_at", "pk"))

    def target(runs: list[ActionRun]) -> dict[str, RunBatch | None]:
        return {"batch": runs[0].batch}

    _same_project(step, project_id)
    return _once(user, step, StepWorkKind.BATCH, lambda: list(do()), target, replayed)


def send(user: User, step: Step, project_id: UUID, do: Callable[[], Entity]) -> tuple[Entity, bool]:
    """Sends the step's samples to a service: ``do`` makes the request, in the entry's
    project, and sends it."""

    def replayed(found: NotebookStepWork) -> Entity:
        assert found.request is not None  # noqa: S101 - a request's
        return found.request

    def target(request: Entity) -> dict[str, Entity]:
        return {"request": request}

    _same_project(step, project_id, "request is made")
    return _once(user, step, StepWorkKind.REQUEST, do, target, replayed)


def of_entry(entry: Entity) -> list[NotebookStepWork]:
    """What the entry's steps did, oldest first."""
    return list(
        NotebookStepWork.objects.filter(entity=entry)
        .select_related("movement", "run", "batch", "request", "user", "agent")
        .order_by("created_at", "pk")
    )

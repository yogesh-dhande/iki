"""How much there is of a record (ADR 0139), and what changes it.

- ``GET /entities/{ref}/amount``: how much there is now, and whether a state holds it.
- ``GET /entities/{ref}/amount/movements``: its ledger, newest first.
- ``POST /entities/{ref}/amount/draw``: use some up.
- ``POST /entities/{ref}/amount/transfer``: move some to another record.
- ``POST /entities/{ref}/amount/adjust``: set it to what it was found to be, saying why.
- ``POST /entities/{ref}/aliquots``: split it into aliquots, each a new record.

Each change needs Editor in the record's project (and the other record's, for a transfer).
Amounts are exact decimals, given and answered as strings or numbers: ``"12.5"``.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema, Status

from iki_server.accounts.models import User
from iki_server.amounts import services
from iki_server.amounts.models import Amount, DrawPurpose, Movement, MovementKind
from iki_server.api import preconditions
from iki_server.api.common import caller
from iki_server.api.entities import AmountIn, AmountOut, RefOut, _amount, _invalid, _plain
from iki_server.api.inputs import RequestBody
from iki_server.api.notebook_steps import step_of
from iki_server.api.pagination import PageParams, page
from iki_server.api.preconditions import IfMatch, IfNoneMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import (
    AgentOut,
    CalendarDateOut,
    DateRuleOut,
    NotebookStepIn,
    Page,
    UserOut,
    agent_out,
)
from iki_server.api.storage import ConfirmationIn
from iki_server.entities import access, notebook_steps, resolve
from iki_server.entities.models import Entity
from iki_server.entities.values import UNREADABLE_REFERENCE, Invalid
from iki_server.storage import services as storage
from iki_spec import units

router = Router(tags=["amounts"])


QuantityIn = AmountIn


class GivenOut(Schema):
    value: str
    unit: str
    unit_symbol: str = Field(description="`unit` as people write it, such as μL.")


class MovementOut(Schema):
    date_rules: list[DateRuleOut] = Field(default_factory=list)
    draw_calendar: CalendarDateOut | None = None
    id: UUID
    purpose: DrawPurpose | None = Field(description="The purpose recorded for a draw.")
    kind: Literal[
        "recorded", "drawn", "transferred_out", "transferred_in", "aliquoted", "aliquot", "adjusted"
    ] = Field(
        description="`recorded`: how much it had to start with; `drawn`: used up; "
        "`transferred_out` and `transferred_in`: moved to or from `counterpart`; "
        "`aliquoted`: split into aliquots, and `aliquot`: an aliquot's first, split from "
        "`counterpart`; `adjusted`: set to what it was found to be."
    )
    change: str = Field(
        pattern=r"^-?\d+(\.\d+)?$", description="What it took (below zero) or gave, in `unit`."
    )
    balance: str = Field(pattern=r"^\d+(\.\d+)?$", description="How much it had after.")
    unit: str
    unit_symbol: str = Field(description="`unit` as people write it, such as μL.")
    given: GivenOut | None = Field(description="What was asked for, in the unit it was asked in.")
    counterpart: UUID | Literal["unreadable"] | None = Field(
        description="The other record's ID, or `unreadable` if you can't read it."
    )
    used_in: UUID | Literal["unreadable"] | None = Field(
        None, description="What a draw went into. An unreadable record is shown as `unreadable`."
    )
    source: UUID | Literal["unreadable"] | None = Field(
        None,
        description="Where a container's material came from, as its type's `follows` says: "
        "its lot (ADR 0180).",
    )
    confirmed: str = Field("", description="The code scanned to confirm it, if one was.")
    operation: UUID = Field(
        description="One per request: a transfer's two movements, and a split's and its "
        "aliquots', share it."
    )
    user: UserOut | None
    via: str
    client: str
    agent: AgentOut | None
    reason: str
    created_at: datetime


class MovementsOut(Page[MovementOut]):
    refs: dict[str, RefOut] = Field(
        description="The counterparts, sources and what draws went into that you can read, by ID.",
        default_factory=dict,
    )


class AmountTakeIn(RequestBody):
    amount: QuantityIn = Field(
        description="How much to draw: in its unit, one that converts to it, or (for a type "
        "with a concentration) a mass of a volume or a volume of a mass."
    )
    reason: str = Field("", max_length=2000, description="What it was used for.")


class DrawIn(AmountTakeIn):
    purpose: DrawPurpose = Field(DrawPurpose.ROUTINE, description="Why material is being drawn.")
    used_in: str | None = Field(
        None,
        max_length=64,
        description="What it went into, by ID or HRID: a record in a project you edit, such as "
        "an analysis or an experiment, which depends on it from then on (ADR 0180).",
    )
    confirm: ConfirmationIn = Field(
        "",
        description="For a type that requires a scan: its unique label or printed Iki code, "
        "a link to the record, or its HRID explicitly entered from the tube.",
    )
    step: NotebookStepIn | None = Field(
        None,
        description="The notebook entry's step it's drawn for (ADR 0335): the entry is what "
        "it's used in, so `used_in` is left out or names the entry. The draw is recorded "
        "against the step once per idempotency key: a retry with the same key answers with "
        "the draw already made, and draws nothing more.",
    )


class TransferIn(AmountTakeIn):
    to: str = Field(max_length=64, description="The record it goes to, by ID or HRID.")


class AdjustIn(RequestBody):
    amount: QuantityIn = Field(description="How much there is: what it was found to be.")
    reason: str = Field(min_length=1, max_length=2000, description="Why: a recount, a spill.")


class SplitIn(RequestBody):
    count: int = Field(ge=1, le=services.MAX_ALIQUOTS, description="How many aliquots.")
    each: QuantityIn = Field(description="How much each holds.")
    values: list[dict[str, Any]] | dict[str, Any] | None = Field(
        None,
        description="The aliquots' own values: one object for all, or a list, one each. An "
        "aliquot of its own type has the record's values, but not its unique ones or states.",
    )
    reason: str = Field("", max_length=2000)


class AmountMovedOut(Schema):
    amount: AmountOut
    movement: MovementOut


class AliquotsOut(AmountMovedOut):
    aliquots: list[RefOut] = Field(description="The new records, in order.")
    ids: list[UUID] = Field(description="Their IDs, in the same order.")


def amount_out(
    entity: Entity, amount: Amount | None, values: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """``entity``'s amount as ``AmountOut``: None for a type without one, or a record with
    none recorded."""
    if amount is None:
        return None
    if values is None:
        from iki_server.entities import services as entities

        values = entities.current_values_of([entity])[entity.pk]
    return _amount(entity, amount, values)


def movement_out(m: Movement, refs: Collection[str]) -> dict[str, Any]:
    def readable(value: UUID | None) -> UUID | str | None:
        return value if value is None or str(value) in refs else UNREADABLE_REFERENCE

    return {
        "id": m.id,
        "kind": m.kind,
        "purpose": m.purpose,
        "change": _plain(m.change),
        "balance": _plain(m.balance),
        "unit": m.unit,
        "unit_symbol": units.symbol(m.unit),
        "given": {
            "value": _plain(m.given_value),
            "unit": m.given_unit,
            "unit_symbol": units.symbol(m.given_unit),
        }
        if m.given_value is not None
        else None,
        "counterpart": readable(m.counterpart_id),
        "used_in": readable(m.used_in_id),
        "source": readable(m.source_id),
        "confirmed": m.confirmed,
        "operation": m.operation,
        "user": m.user,
        "via": m.via,
        "client": m.client,
        "agent": agent_out(m.agent),
        "reason": m.reason,
        "date_rules": m.date_rules,
        "draw_calendar": m.draw_calendar,
        "created_at": m.created_at,
    }


def _refs_out(me: User, ids: set[Any]) -> dict[str, dict[str, Any]]:
    refs, _ = resolve.lookup(me, {"ref": ids, "file": set()})
    return {str(pk): ref for pk, ref in refs.items()}


def _movement_refs(me: User, movements: Iterable[Movement]) -> dict[str, dict[str, Any]]:
    return _refs_out(
        me,
        {
            ref
            for m in movements
            for ref in (m.counterpart_id, m.used_in_id, m.source_id)
            if ref is not None
        },
    )


def _record(me: User, ref: str, *, edit: bool = True, keeper: bool = False) -> Entity:
    """The record, if it has an amount the caller may change: Editor in its project, or,
    for a draw (``keeper``), in the project whose storage keeps it (ADR 0180)."""
    entity = resolve.find(me, ref)
    if services.spec(entity.type) is None:
        raise Problem(404, f"{entity.hrid} is a {entity.type}, which has no amount.")
    if edit and not access.can_edit(me, entity):
        if keeper and storage.holds_material(me, entity):
            return entity
        raise Problem(
            403,
            f"Drawing from {entity.hrid} needs Editor in its project, or in the project keeping it."
            if keeper
            else f"Changing {entity.hrid}'s amount needs Editor in its project.",
        )
    return entity


def _given(q: QuantityIn, name: str = "amount", *, zero: bool = False) -> services.Given:
    try:
        return services.Given.of({"value": str(q.value), "unit": q.unit}, name, zero=zero)
    except Invalid as error:
        raise _invalid(error) from None


def _moved(me: User, entity: Entity, movement: Movement) -> dict[str, Any]:
    amount = Amount.objects.get(pk=entity.pk)
    return {
        "amount": amount_out(entity, amount),
        "movement": movement_out(movement, _movement_refs(me, [movement])),
    }


@router.get(
    "/entities/{ref}/amount",
    response=AmountOut,
    summary="How much there is of it",
    openapi_extra=preconditions.reads(),
)
def get_amount(request: HttpRequest, ref: str, response: HttpResponse) -> dict[str, Any]:
    """404 for a type without an amount, or a record with none recorded yet: adjust it to
    record one. Its ETag is its `revision`, which a recount sends as If-Match."""
    me = caller(request)
    entity = _record(me, ref, edit=False)
    found = Amount.objects.filter(pk=entity.pk).first()
    out = amount_out(entity, found)
    if out is None:
        raise Problem(404, f"{entity.hrid} has no amount recorded.")
    preconditions.tagged(response, out["revision"])
    return out


@router.get(
    "/entities/{ref}/amount/movements",
    response=MovementsOut,
    summary="Its amount's ledger",
)
def list_movements(request: HttpRequest, ref: str, params: Query[PageParams]) -> dict[str, Any]:
    """Newest first: each change to its amount, who made it, how, when and why."""
    me = caller(request)
    entity = _record(me, ref, edit=False)
    movements = Movement.objects.filter(entity=entity).select_related("user", "agent")
    result = page(movements, params, key="id", newest_first=True)
    items: list[Movement] = result["items"]
    refs = _movement_refs(me, items)
    result["items"] = [movement_out(m, refs) for m in items]
    result["refs"] = refs
    return result


@router.post("/entities/{ref}/amount/draw", response=AmountMovedOut, summary="Draw from its amount")
def draw(request: HttpRequest, ref: str, payload: DrawIn) -> dict[str, Any]:
    """Takes some of it for the given purpose, saying what it went into. Editors of its
    project may draw, and so may those of the project keeping it (ADR 0180). A purpose you
    cannot use answers 403.
    An insufficient balance, a state hold or a draw guard refusing the draw answers 422.
    Two people drawing at once take turns."""
    me = caller(request)
    entity = _record(me, ref, keeper=True)
    if payload.step is not None:
        return _draw_for_step(me, entity, payload)
    used_in = None
    if payload.used_in:
        try:
            used_in = resolve.find(me, payload.used_in)
        except Problem:
            raise _invalid(services.Wrong({"used_in": ["isn't a record you can read."]})) from None
        if not access.can_edit(me, used_in):
            raise Problem(403, f"Saying {used_in.hrid} used material needs Editor in its project.")
    try:
        movement = services.draw(
            me,
            entity,
            _given(payload.amount),
            purpose=payload.purpose,
            reason=payload.reason,
            used_in=used_in,
            confirm=payload.confirm
            if isinstance(payload.confirm, str)
            else storage.Confirmation(payload.confirm.code, payload.confirm.mode),
        )
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except Invalid as error:
        raise _invalid(error) from None
    return _moved(me, entity, movement)


def _draw_for_step(me: User, entity: Entity, payload: DrawIn) -> dict[str, Any]:
    """A draw for a notebook entry's step, made once per idempotency key (ADR 0335)."""
    assert payload.step is not None  # noqa: S101 - asked for
    try:
        step = step_of(me, payload.step)
        if payload.used_in:
            named = resolve.find(me, payload.used_in)
            if named.pk != step.entry.pk:
                raise services.Wrong(
                    {"used_in": [f"isn't {step.entry.hrid}: a step's draw goes into its entry."]}
                )
        movement, _ = notebook_steps.draw(
            me,
            step,
            entity,
            lambda entry: services.draw(
                me,
                entity,
                _given(payload.amount),
                purpose=payload.purpose,
                reason=payload.reason,
                used_in=entry,
                confirm=payload.confirm
                if isinstance(payload.confirm, str)
                else storage.Confirmation(payload.confirm.code, payload.confirm.mode),
                step=step.block_id,
            ),
        )
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except services.Wrong as error:
        raise _invalid(error) from None
    except Invalid as error:
        # Where in the request, as a draw's own problems are: the step's.
        raise _invalid(services.Wrong(error.errors)) from None
    return _moved(me, entity, movement)


@router.post(
    "/entities/{ref}/amount/transfer",
    response=AmountMovedOut,
    summary="Transfer some of its amount",
)
def transfer(request: HttpRequest, ref: str, payload: TransferIn) -> dict[str, Any]:
    """Moves some of it to another record with an amount: pooled, or topped up. Each is
    changed, and each keeps a movement naming the other. Needs Editor in both projects."""
    me = caller(request)
    entity = _record(me, ref)
    target = _record(me, payload.to)
    try:
        sent, _ = services.transfer(
            me, entity, target, _given(payload.amount), reason=payload.reason
        )
    except Invalid as error:
        raise _invalid(error) from None
    return _moved(me, entity, sent)


@router.post(
    "/entities/{ref}/amount/adjust",
    response=AmountMovedOut,
    summary="Adjust its amount",
    openapi_extra=preconditions.changes(),
)
def adjust(
    request: HttpRequest,
    ref: str,
    payload: AdjustIn,
    response: HttpResponse,
    if_match: IfMatch = None,
    if_none_match: IfNoneMatch = None,
) -> dict[str, Any]:
    """Records an absolute count, with a reason. Send the amount's ETag you read as
    If-Match, or `If-None-Match: *` if it had none recorded. Neither answers 428. A
    balance that changed since answers 412: recount it."""
    me = caller(request)
    entity = _record(me, ref)
    revision = preconditions.expected_or_nothing(if_match, if_none_match)
    try:
        movement = services.adjust(
            me,
            entity,
            _given(payload.amount, zero=True),
            reason=payload.reason,
            expected_revision=revision,
        )
    except services.StaleBalanceError as stale:
        raise preconditions.stale(
            stale.current, "The stock balance changed. Refresh it and recount before submitting."
        ) from None
    except Invalid as error:
        raise _invalid(error) from None
    moved = _moved(me, entity, movement)
    preconditions.tagged(response, moved["amount"]["revision"])
    return moved


@router.post(
    "/entities/{ref}/aliquots", response={201: AliquotsOut}, summary="Split it into aliquots"
)
def split(request: HttpRequest, ref: str, payload: SplitIn) -> Status[dict[str, Any]]:
    """Makes ``count`` new records in its project, each holding ``each`` of its amount and
    split from it (an edge of the graph), and takes exactly that much from it: nothing is
    made or lost. All of them, or none."""
    me = caller(request)
    entity = _record(me, ref)
    try:
        done = services.split(
            me,
            entity,
            payload.count,
            _given(payload.each, "each"),
            values=payload.values,
            reason=payload.reason,
        )
    except Invalid as error:
        raise _invalid(error) from None
    refs = _refs_out(me, {a.pk for a in done.aliquots})
    return Status(
        201,
        {
            **_moved(me, entity, done.source),
            "aliquots": [refs[str(a.pk)] for a in done.aliquots],
            "ids": [a.pk for a in done.aliquots],
        },
    )


__all__ = ["AmountOut", "MovementKind", "QuantityIn", "amount_out", "router"]

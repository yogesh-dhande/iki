"""Each sample a request sent, on a line of its own (ADR 0335): where it is, and what came of it.

- ``GET /entities/{ref}/request/lines`` lists a sent request's lines, for both its sides.
- ``POST /entities/{ref}/request/lines/state`` sets lines' state, for its service.
- ``GET /entities/{ref}/request-lines`` lists the lines a record went on, in the requests
  you can read: the "Sent to services" of a sample's page.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema

from iki_server.accounts.models import User
from iki_server.api.common import caller
from iki_server.api.entities import RefOut
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page, ProjectRef
from iki_server.entities import access, notebook_steps, request_lines, requests, resolve
from iki_server.entities.models import (
    Entity,
    LineState,
    NotebookStepWork,
    Request,
    RequestLine,
    RequestLineResult,
)
from iki_server.entities.values import UNREADABLE_REFERENCE, Invalid
from iki_server.org.services import Refused

router = Router(tags=["requests"])

State = Literal[
    "expected", "received", "rejected", "in_progress", "failed", "released", "withdrawn"
]
Shown = UUID | Literal["unreadable"]


class LineResultOut(Schema):
    result: Shown = Field(description="The released result, or `unreadable`.")
    revision: int = Field(description="The result's revision that released it.")


class RequestLineOut(Schema):
    id: UUID
    number: int = Field(description="Its place in the request, from 1.")
    sample: Shown = Field(description="The sample's record, or `unreadable`.")
    item: Shown = Field(
        description="What the request names that it went in: the sample, or its plate, rack or box."
    )
    container: Shown | None = Field(description="The container that held it, if any.")
    container_revision: int | None = Field(
        description="The container's revision sent, whose contents the lines were filled from."
    )
    position: str = Field(description="Where in its container, as the container names it: A1.")
    by_receipt: bool = Field(
        description="Whether its service receives it with a receipt, rather than marking it "
        "received by hand."
    )
    state: State = Field(
        description="`expected` as it's sent; `received` or `rejected` by its service, with a "
        "receipt or by hand; `in_progress`; `failed`; `released` once a result covering it "
        "is released; `withdrawn` once its project takes it off the request."
    )
    reason: str = Field(description="Why it's rejected, failed or withdrawn.")
    revision: int = Field(description="The line's revision: send it back to change its state.")
    updated_at: datetime
    results: list[LineResultOut] = Field(description="Its released results, oldest first.")


class SentFromStepOut(Schema):
    entry: UUID = Field(description="The notebook entry, in `refs`.")
    block_id: UUID = Field(description="Its step's block.")
    instruction: str = Field(description="What the step says, in the entry as it is now.")


class RequestLinePage(Page[RequestLineOut]):
    refs: dict[str, RefOut] = Field(
        default_factory=dict, description="The samples, containers and results you can read."
    )
    can_set: list[Literal["received", "rejected", "in_progress", "failed"]] = Field(
        description="The states you may set its lines to: its service's Editors' until it's "
        "delivered. Empty for anyone else."
    )
    counts: dict[str, int] = Field(description="How many of its lines are in each state.")
    from_step: SentFromStepOut | None = Field(
        None,
        description="The notebook entry's step it was sent from (ADR 0335), if it was and you "
        "can read the entry.",
    )


class SentInOut(RequestLineOut):
    request: UUID = Field(description="The request it went on.")
    service: ProjectRef = Field(description="The service it was sent to.")


class SentInPage(Page[SentInOut]):
    refs: dict[str, RefOut] = Field(
        default_factory=dict,
        description="The requests, containers and results you can read, by ID.",
    )


class LineIn(RequestBody):
    id: UUID
    revision: int = Field(ge=1, description="The line's revision you last read.")


class LineStateIn(RequestBody):
    lines: list[LineIn] = Field(min_length=1, max_length=request_lines.MOST_CHANGED)
    state: Literal["received", "rejected", "in_progress", "failed"]
    reason: str = Field(
        "", max_length=2000, description="Why: required to reject a sample or record a failure."
    )


class LinesOut(Schema):
    lines: list[RequestLineOut]
    refs: dict[str, RefOut]


def _shown(pk: Any, refs: dict[Any, Any]) -> Any:  # noqa: ANN401 - an ID
    if pk is None:
        return None
    return pk if pk in refs else UNREADABLE_REFERENCE


def lines_out(
    user: User, lines: list[RequestLine], also: set[Any] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The lines as ``RequestLineOut``s, and the refs of what in them ``user`` can read."""
    results: dict[Any, list[RequestLineResult]] = {}
    for r in RequestLineResult.objects.filter(line__in=lines).order_by("created_at", "id"):
        results.setdefault(r.line_id, []).append(r)
    wanted = {
        *(line.sample_id for line in lines),
        *(line.item_id for line in lines),
        *(line.container_id for line in lines if line.container_id),
        *(r.result_id for found in results.values() for r in found),
        *(also or set()),
    }
    refs, _ = resolve.lookup(user, {"ref": wanted, "file": set()})
    out = [
        {
            "id": line.pk,
            "number": line.number,
            "sample": _shown(line.sample_id, refs),
            "item": _shown(line.item_id, refs),
            "container": _shown(line.container_id, refs),
            "container_revision": line.container_revision,
            "position": line.position,
            "by_receipt": line.by_receipt,
            "state": line.state,
            "reason": line.reason,
            "revision": line.line_revision,
            "updated_at": line.updated_at,
            "results": [
                {"result": _shown(r.result_id, refs), "revision": r.revision}
                for r in results.get(line.pk, [])
            ],
        }
        for line in lines
    ]
    return out, {str(pk): ref for pk, ref in refs.items()}


def _request(user: User, ref: str) -> tuple[Entity, Request]:
    entity = resolve.find(user, ref)
    if requests.spec_of(entity.type) is None:
        raise Problem(404, f"{entity.hrid} isn’t a request.")
    sent = Request.objects.select_related("service", "entity").filter(entity=entity).first()
    if sent is None:
        raise Problem(404, f"{entity.hrid} isn’t sent to a service yet: it has no lines.")
    return entity, sent


def _can_set(user: User, entity: Entity, sent: Request) -> list[str]:
    from iki_server.entities import states

    if request_lines.why_not_service(user, sent):
        return []
    spec = requests.spec_of(entity.type)
    if (
        spec is not None
        and spec.completed_field
        and states.values_of(entity).get(spec.completed_field) in spec.completed_states
    ):
        return []
    return list(request_lines.SERVICE_SETS)


@router.get(
    "/entities/{ref}/request/lines",
    response=RequestLinePage,
    summary="Each sample a request sent",
)
def list_lines(
    request: HttpRequest,
    ref: str,
    params: Query[PageParams],
    state: State | None = None,
) -> dict[str, Any]:
    """In the order sent: each sample, what it went in and where, its state, and the results
    released for it (ADR 0335). Both the project that asked and its service read them.
    `state` lists only the lines in it."""
    me = caller(request)
    entity, sent = _request(me, ref)
    lines = RequestLine.objects.filter(request=sent)
    counts: dict[str, int] = dict.fromkeys(LineState.values, 0)
    for group in lines.order_by().values("state").annotate(total=Count("id")):
        counts[group["state"]] = group["total"]
    if state is not None:
        lines = lines.filter(state=state)
    shown = page(lines, params, key="number")
    items, refs = lines_out(me, shown["items"])
    from_step, entry_refs = _from_step(me, entity)
    return {
        **shown,
        "items": items,
        "refs": refs | entry_refs,
        "can_set": _can_set(me, entity, sent),
        "counts": counts,
        "from_step": from_step,
    }


def _from_step(user: User, entity: Entity) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The step a request was sent from, if ``user`` can read its entry, and the entry's ref."""
    work = NotebookStepWork.objects.filter(request=entity).first()
    if work is None or not access.visible(user).filter(pk=work.entity_id).exists():
        return None, {}
    refs, _ = resolve.lookup(user, {"ref": {work.entity_id}, "file": set()})
    block = notebook_steps.step_blocks(work.entity).get(str(work.block_id), {})
    return (
        {
            "entry": work.entity_id,
            "block_id": work.block_id,
            "instruction": block.get("instruction", ""),
        },
        {str(pk): ref for pk, ref in refs.items()},
    )


@router.post(
    "/entities/{ref}/request/lines/state",
    response=LinesOut,
    summary="Set where a request's samples are",
)
def set_line_state(request: HttpRequest, ref: str, payload: LineStateIn) -> dict[str, Any]:
    """For its service's Editors: marks lines received by hand (for material it doesn't receive
    with a receipt), rejected, in progress or failed, each from the state before it, giving a
    reason to reject or fail. Every line changes, or none does: a line at another revision
    than the one sent answers 422, as one that can't go to `state` does. Released is set by
    releasing a result that covers the line; a delivered request's lines are final (409)."""
    me = caller(request)
    entity, _ = _request(me, ref)
    try:
        changed = request_lines.set_state(
            me,
            entity,
            [request_lines.Given(g.id, g.revision) for g in payload.lines],
            payload.state,
            payload.reason,
        )
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except Refused as refused:
        raise Problem(409, str(refused), code="refused") from None
    except Invalid as error:
        raise Problem(
            422,
            "Those values aren’t valid.",
            code="validation_failed",
            errors=[
                {"pointer": f"#/{key}", "detail": " ".join(messages)}
                for key, messages in error.errors.items()
            ],
        ) from None
    items, refs = lines_out(me, changed)
    return {"lines": items, "refs": refs}


@router.get(
    "/entities/{ref}/request-lines",
    response=SentInPage,
    summary="The requests a sample went on",
)
def list_sent_in(request: HttpRequest, ref: str, params: Query[PageParams]) -> dict[str, Any]:
    """Newest first: each line the record went on, in the requests you can read, with its
    state and released results (ADR 0335)."""
    me = caller(request)
    return sent_in(me, resolve.find(me, ref), params)


def sent_in(user: User, sample: Entity, params: PageParams) -> dict[str, Any]:
    """A page of the lines ``sample`` went on, in the requests ``user`` can read."""
    found = page(
        RequestLine.objects.filter(
            sample=sample, request__entity__in=access.visible(user).values("pk")
        ).select_related("request__service"),
        params,
        key="id",
        newest_first=True,
    )
    lines: list[RequestLine] = found["items"]
    items, refs = lines_out(user, lines, {line.request_id for line in lines})
    for item, line in zip(items, lines, strict=True):
        service = line.request.service
        item["request"] = line.request_id
        item["service"] = {"id": service.pk, "name": service.name, "slug": service.slug}
    return {**found, "items": items, "refs": refs}

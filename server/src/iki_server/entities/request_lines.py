"""Each sample a request sends, on a line of its own (ADR 0335).

A request names its material: samples and tubes, or a plate, rack or box sent as one item.
Sending it gives each sample a line. A sample sent alone is its own item. A container's
lines are what each of its positions holds as it's sent, with the container's revision and
the position named as the container names it, so moving a tube later doesn't change what
was sent. A container in a container is opened in turn: a rack's boxes are opened to their
tubes.

A line's state is the service's (:class:`LineState`): expected as it's sent, then received
or rejected, in progress, failed, and released. Receiving with a receipt (ADR 0180) sets
received or rejected for the lines the receipt's records carried. A line a receipt doesn't
receive (its type receives other material, or none) the service marks received by hand. The
service then starts work on it or records its failure, with a reason. A result released
for a sample, or for the container it went in, links to its line and releases it
(:func:`released`). A line taken off the request by its project is withdrawn. Rejected,
failed, released and withdrawn are final: a request is delivered only once each line is.

Every change appends a :class:`RequestLineEvent`, with who made it and why, or the receipt
or result that did.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.entities.models import (
    Entity,
    LineState,
    Request,
    RequestLine,
    RequestLineEvent,
    RequestLineResult,
)
from iki_server.entities.values import Invalid
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused

#: States no change leaves.
FINAL = frozenset({LineState.REJECTED, LineState.FAILED, LineState.RELEASED, LineState.WITHDRAWN})
#: States set only with a reason.
EXPLAINED = frozenset({LineState.REJECTED, LineState.FAILED, LineState.WITHDRAWN})
#: What the service sets by hand, and from which states. Released is its results' release.
SERVICE_SETS: Mapping[str, frozenset[str]] = {
    LineState.RECEIVED: frozenset({LineState.EXPECTED}),
    LineState.REJECTED: frozenset({LineState.EXPECTED, LineState.RECEIVED}),
    LineState.IN_PROGRESS: frozenset({LineState.RECEIVED}),
    LineState.FAILED: frozenset({LineState.RECEIVED, LineState.IN_PROGRESS}),
}
#: The most lines one change sets: a 1536-well plate's.
MOST_CHANGED = 1536
#: The deepest containers are opened: a rack's boxes' tubes, but no further.
DEEPEST = 3
TAKEN_OFF = "Taken off the request by the project that sent it."


@dataclass(frozen=True)
class Sent:
    """A sample as it's sent: in ``item``, which the request names, and where in it."""

    sample: uuid.UUID
    item: uuid.UUID
    container: uuid.UUID | None = None
    container_revision: int | None = None
    row: int | None = None
    column: int | None = None
    position: str = ""


def material(entity: Entity, values: Mapping[str, Any]) -> list[tuple[uuid.UUID, bool]]:
    """The physical records a request names, in order, each once, with whether its service
    receives them with a receipt. Registry entries are left out, as for coverage: they name
    no one sample (:func:`requests.materials_of`)."""
    from iki_server.entities import requests

    spec = requests.spec_of(entity.type)
    if spec is None or not spec.materials:
        return []
    named: dict[uuid.UUID, bool] = {}
    for name in spec.materials:
        value = values.get(name)
        for v in value if isinstance(value, list) else [value]:
            if v is not None:
                named.setdefault(uuid.UUID(str(v)), name == spec.receives)
    records = set(
        Entity.objects.filter(pk__in=named, registry__isnull=True).values_list("pk", flat=True)
    )
    return [(r, by_receipt) for r, by_receipt in named.items() if r in records]


def contents(items: Sequence[uuid.UUID]) -> list[Sent]:
    """Each sample ``items`` carry, as they hold them now: an item that holds nothing is
    sent alone."""
    out: list[Sent] = []
    for item in items:
        out.extend(_open(item, 1) or [Sent(item, item)])
    return out


def _open(container: uuid.UUID, depth: int) -> list[Sent]:
    from iki_server.storage import services as storage
    from iki_server.storage.models import Place

    held = list(
        Place.objects.filter(container_id=container).order_by("row", "column", "entity__hrid")
    )
    if not held:
        return []
    revision = Entity.objects.values_list("revision", flat=True).get(pk=container)
    shape = storage.shapes([container]).get(container)
    out: list[Sent] = []
    for place in held:
        inner = _open(place.entity_id, depth + 1) if depth < DEEPEST else []
        if inner:
            out.extend(inner)
            continue
        out.append(
            Sent(
                sample=place.entity_id,
                item=container,
                container=container,
                container_revision=revision,
                row=place.row,
                column=place.column,
                position=storage.label(shape, place.row, place.column) or "",
            )
        )
    return out


def opened(items: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    """The samples inside ``items``, which go with them: linked into the service as they are."""
    return [s.sample for s in contents(list(items)) if s.sample != s.item]


def create(user: User, request: Request, values: Mapping[str, Any]) -> list[RequestLine]:
    """The lines of a request as it's sent: one per sample its material carries."""
    return _add(user, request, material(request.entity, values), start=1)


def sent_again(user: User, request: Request, values: Mapping[str, Any]) -> None:
    """After the asking project changes a sent request's material: lines for what it names
    now and didn't before, and those it took off withdrawn."""
    named = material(request.entity, values)
    items = {i for i, _ in named}
    lines = list(RequestLine.objects.select_for_update(no_key=True).filter(request=request))
    for line in lines:
        if line.item_id not in items and line.state not in FINAL:
            _change(line, LineState.WITHDRAWN, TAKEN_OFF, user=user)
    there = {line.item_id for line in lines}
    new = [(i, by_receipt) for i, by_receipt in named if i not in there]
    if new:
        _add(user, request, new, start=max((line.number for line in lines), default=0) + 1)


def _add(
    user: User, request: Request, named: Sequence[tuple[uuid.UUID, bool]], *, start: int
) -> list[RequestLine]:
    receipt = dict(named)
    taken = set(RequestLine.objects.filter(request=request).values_list("sample_id", flat=True))
    made: list[RequestLine] = []
    for sent in contents([i for i, _ in named]):
        if sent.sample in taken:
            continue
        taken.add(sent.sample)
        made.append(
            RequestLine(
                request=request,
                number=start + len(made),
                sample_id=sent.sample,
                item_id=sent.item,
                container_id=sent.container,
                container_revision=sent.container_revision,
                row=sent.row,
                column=sent.column,
                position=sent.position,
                by_receipt=receipt[sent.item],
            )
        )
    RequestLine.objects.bulk_create(made)
    agent, via = _who()
    RequestLineEvent.objects.bulk_create(
        RequestLineEvent(
            line=line,
            line_revision=1,
            before=None,
            state=LineState.EXPECTED,
            user=user,
            agent=agent,
            via=via,
        )
        for line in made
    )
    return made


def _who() -> tuple[Any, str]:
    return log.current_agent(), log.current_via()


def _change(
    line: RequestLine,
    state: str,
    reason: str = "",
    *,
    user: User | None,
    receipt: Any = None,  # noqa: ANN401 - a Receipt, whose app depends on this one
    result: Entity | None = None,
) -> None:
    before = line.state
    line.state = state
    line.reason = reason
    line.line_revision += 1
    line.updated_at = timezone.now()
    line.save(update_fields=["state", "reason", "line_revision", "updated_at"])
    agent, via = _who()
    RequestLineEvent.objects.create(
        line=line,
        line_revision=line.line_revision,
        before=before,
        state=state,
        reason=reason,
        receipt=receipt,
        result=result,
        user=user,
        agent=agent,
        via=via,
    )


# --- The service's changes ----------------------------------------------------------------------


@dataclass(frozen=True)
class Given:
    """A line someone changes, at the revision they last read it."""

    id: uuid.UUID
    revision: int


def why_not_service(user: User, request: Request) -> str | None:
    """Why ``user`` may not set the request's lines: only its service's Editors may."""
    if not permissions.can(user, Action.PROJECT_EDIT, request.service):
        return f"Setting where its samples are needs you as an Editor in {request.service.name}."
    return None


def set_state(
    user: User, entity: Entity, given: Sequence[Given], state: str, reason: str
) -> list[RequestLine]:
    """Sets ``given`` lines of the request ``entity`` to ``state``, as its service: all of them,
    or none, saying which can't and why. A line already in ``state`` for the same reason is
    left as it is, so a retry changes nothing more. Raises :class:`PermissionDenied` for
    anyone not its service's Editor, :class:`Refused` once it's delivered, and
    :class:`Invalid` for a line."""
    from iki_server.entities import requests, states

    reason = reason.strip()
    with transaction.atomic():
        request = (
            Request.objects.select_related("entity", "service")
            .select_for_update(of=("self",), no_key=True)
            .filter(entity=entity)
            .first()
        )
        if request is None:
            raise Refused(f"{entity.hrid} isn't sent to a service yet.")
        if why := why_not_service(user, request):
            raise PermissionDenied(why)
        spec = requests.spec_of(entity.type)
        if (
            spec is not None
            and spec.completed_field
            and states.values_of(request.entity).get(spec.completed_field) in spec.completed_states
        ):
            raise Refused(f"{entity.hrid} has been delivered: its samples' lines are final.")
        wrong: dict[str, list[str]] = {}
        if state not in SERVICE_SETS:
            wrong["state"] = [
                "must be received, rejected, in_progress or failed: a line is released by "
                "releasing its results."
            ]
        if state in EXPLAINED and not reason:
            wrong["reason"] = [f"is required: say why it's {LineState(state).label.lower()}."]
        if len(reason) > 2000:
            wrong["reason"] = ["must be at most 2000 characters."]
        if not given:
            wrong["lines"] = ["must name at least one line."]
        if len({g.id for g in given}) != len(given):
            wrong["lines"] = ["must name each line once."]
        if wrong:
            raise Invalid(wrong)
        lines = {
            line.pk: line
            # The lines alone: their samples are read, never locked (ADR 0334).
            for line in RequestLine.objects.select_for_update(of=("self",), no_key=True)
            .select_related("sample")
            .filter(request=request, pk__in=[g.id for g in given])
        }
        allowed = SERVICE_SETS[state]
        done: set[uuid.UUID] = set()
        for i, g in enumerate(given):
            line = lines.get(g.id)
            if line is None:
                wrong[f"lines/{i}/id"] = ["isn't a line of this request."]
            elif line.state == state and line.reason == reason:
                # Set already, as a retry after a lost answer finds it: nothing more to do.
                done.add(line.pk)
            elif line.line_revision != g.revision:
                wrong[f"lines/{i}/revision"] = [
                    f"is {g.revision}, but {line.sample.hrid}'s line is at revision "
                    f"{line.line_revision} now: read it again."
                ]
            elif line.state not in allowed:
                wrong[f"lines/{i}/id"] = [_cant(line, state)]
            elif state == LineState.RECEIVED and line.by_receipt:
                wrong[f"lines/{i}/id"] = [
                    f"{line.sample.hrid} is received with a receipt, where it's checked "
                    "against what was sent."
                ]
        if wrong:
            raise Invalid(wrong)
        changed = [lines[g.id] for g in given if g.id not in done]
        for line in changed:
            _change(line, state, reason, user=user)
        if not changed:
            return [lines[g.id] for g in given]
        data = {
            "request": str(entity.pk),
            "request_hrid": entity.hrid,
            "state": state,
            "reason": reason,
            "lines": [str(line.pk) for line in changed],
            "samples": [str(line.sample_id) for line in changed],
        }
        for project in {request.service, request.entity.owner_project}:
            log.record(
                "request.lines_changed", actor=user, target=entity, project=project, data=data
            )
        return [lines[g.id] for g in given]


def _cant(line: RequestLine, state: str) -> str:
    now = LineState(line.state).label.lower()
    if line.state in FINAL:
        return f"{line.sample.hrid} is {now}, which is final."
    wanted = LineState(state).label.lower()
    return f"{line.sample.hrid} is {now}: it can't be {wanted} from there."


# --- Receiving and release ----------------------------------------------------------------------


def received(user: User, receipt: Any, checked: Sequence[Any]) -> None:  # noqa: ANN401 - storage's
    """A completed receipt's outcomes, on the lines of what it received: each line its records
    carried is received, or rejected with the receipt's note. A missing record's lines stay
    expected, for a later receipt."""
    from iki_server.storage.models import Outcome

    request = Request.objects.filter(entity_id=receipt.request_id).first()
    if request is None:
        return
    for checked_line in checked:
        if checked_line.entity_id is None or checked_line.outcome not in (
            Outcome.MATCHED,
            Outcome.DAMAGED,
            Outcome.REJECTED,
        ):
            continue
        if checked_line.outcome == Outcome.REJECTED:
            state, reason = LineState.REJECTED, checked_line.note
        else:
            state = LineState.RECEIVED
            reason = f"Damaged: {checked_line.note}" if checked_line.outcome == "damaged" else ""
        for line in RequestLine.objects.select_for_update(no_key=True).filter(
            request=request, item_id=checked_line.entity_id, state=LineState.EXPECTED
        ):
            _change(line, state, reason, user=user, receipt=receipt)


def released(
    user: User | None, request: Request, result: Entity, material: object, revision: int
) -> list[RequestLine]:
    """A result released for ``request``, of ``material``, links to each line it covers: the
    sample's, through its aliquots and draws as coverage is found (ADR 0149), or every line
    of the container it names. Each covered line not yet final is released."""
    from iki_server.entities import requests

    if material is None:
        return []
    lines = list(RequestLine.objects.select_for_update(no_key=True).filter(request=request))
    if not lines:
        return []
    subjects = {line.sample_id for line in lines} | {line.item_id for line in lines}
    covered = set(requests._covered_subjects(subjects, uuid.UUID(str(material))))
    out = [line for line in lines if line.sample_id in covered or line.item_id in covered]
    have = set(
        RequestLineResult.objects.filter(line__in=out, result=result).values_list(
            "line_id", flat=True
        )
    )
    RequestLineResult.objects.bulk_create(
        RequestLineResult(line=line, result=result, revision=revision)
        for line in out
        if line.pk not in have
    )
    for line in out:
        if line.state not in FINAL:
            _change(line, LineState.RELEASED, user=user, result=result)
    return out


def has_lines(request: Entity) -> bool:
    return RequestLine.objects.filter(request_id=request.pk).exists()


def unfinished(request: Entity) -> list[RequestLine]:
    """The lines a request can't be delivered with: those not yet final."""
    return list(
        RequestLine.objects.filter(request_id=request.pk)
        .exclude(state__in=FINAL)
        .select_related("sample")
        .order_by("number")
    )

"""``requests.ndjson`` and ``intakes.ndjson`` (ADR 0378): the requests between projects (ADR
0132), and what each service takes.

A request joins two projects: the asking project owns its record, and the service it was
sent to works it, receives its samples and releases results back. So its rows are *join
rows*: the bundle of each project that holds one of its ends carries them, keyed by their
source IDs. A whole project's bundle carries every request it sent and every request sent
to it; a bundle of picked records carries the requests among them.

- **A line is a request, whole.** Its ``Request`` row; the links the request made (itself
  and what it sent into the service, its released results back into the asking project);
  each sample's line with every change to its state, oldest first, who made it and why,
  and the results released against it; and the service's receipts of its material, each
  with its lines and every observation. A request is created here only whole, once all its
  ends are: its record, its service project, and every record its rows name. Until then
  the plan lists it as waiting for the project that isn't here yet (by its slug and ID
  where the bundle is from), and doesn't let that stop the import. It's kept, and written
  once its ends are here, whatever import brings them (:mod:`..waiting`); a later bundle that
  carries the same rows finds it here then. So two projects that sent each other requests
  can be imported in either order.
- **Here already, it's left as it is.** A request whose rows here are the bundle's adds
  nothing, so importing a bundle again changes nothing. One whose rows here differ is a
  problem the plan names: Iki doesn't merge two copies of one request's history.
- **The rows are written as they were.** A line's state is its service's, and changes only
  through :mod:`iki_server.entities.request_lines`, which appends an event for each change.
  The bundle's lines and events are that history already: the plan checks that each line's
  events are numbered from 1, each from the state the one before left, and that the line
  is where its last event put it, so writing them as they were is the history the
  services wrote, not a new change. Nothing an import writes fires a notification or a
  trigger.
- **What its exporter can't read isn't named.** A receipt can name what only its service
  can read: an extra the core scanned, the box it put a tube away in. Then the asking
  project's bundle carries the request without its rows (``withheld``), and the service's
  bundle, which names them, creates it.

An intake (``intakes.ndjson``) is its service project's: a whole project's bundle carries
its own, and each other project's that names it as a source, with that source alone. The
intake arrives where its service has none here, and its sources join it as their projects
arrive. One here already that takes other request types, or from all its registry or not,
stays as its admins set it, and the plan says the bundle's was left. A request type not
installed here is kept, and taken once its plugin is deployed.

Imported entities keep their IDs, so the records a request names are found by them. A
project is found by its ID where the bundle is from: the import's own, or the project an
applied import of that project went into.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import batched
from typing import Any

from django.db.models import Q

from iki_server.accounts.models import User
from iki_server.audit.models import Agent
from iki_server.bundles import members
from iki_server.bundles.members._ledgers import ident, stamp
from iki_server.bundles.models import EntityPlan, ImportEntity
from iki_server.core.postgresql import cursors
from iki_server.entities import access, registry
from iki_server.entities.models import (
    Entity,
    Intake,
    IntakeSource,
    ProjectLink,
    Request,
    RequestLine,
    RequestLineEvent,
    RequestLineResult,
)
from iki_server.org.models import Project
from iki_server.storage.models import ObservationEvent, Receipt, ReceiptLine
from iki_spec.bundles import reading

REQUESTS = "requests"
INTAKES = "intakes"
#: Requests read or written at a time.
BATCH = 200

#: The fields of each kind of row that name a person, and an agent, by their IDs.
_PEOPLE = {
    "request": ("submitted_by",),
    "link": ("linked_by",),
    "event": ("user",),
    "receipt": ("started_by", "received_by", "cancelled_by"),
    "receipt_line": ("checked_by",),
    "observation": ("actor",),
}
_AGENTS = {"request": ("agent",), "event": ("agent",)}


_project = members.project_of


# --- Export ------------------------------------------------------------------------------------


def _export_requests(context: members.Exporting) -> Iterator[dict[str, Any]]:
    asked = Q(entity_id__in=list(context.entities))
    if context.whole_project:
        asked |= Q(service=context.project)
    found = (
        Request.objects.filter(asked)
        .select_related("entity", "entity__owner_project", "service")
        .order_by("entity_id")
    )
    with cursors.rows(found, BATCH) as scan:
        for batch in batched(scan, BATCH):
            units = _units(list(batch))
            named = {i for unit in units for i in _named(unit)}
            readable = access.readable_reference_ids(context.by, named) if named else set()
            for request, unit in zip(batch, units, strict=True):
                context.references.add(request.entity_id)
                context.people.update(uuid.UUID(p) for p in _ids(unit, _PEOPLE))
                context.agents.update(uuid.UUID(a) for a in _ids(unit, _AGENTS))
                if _named(unit) <= readable:
                    context.references.update(_named(unit))
                    yield unit
                else:
                    # Its rows name what its exporter can't read: the other project's bundle
                    # carries them.
                    yield {**unit, "withheld": True, "links": [], "lines": [], "receipts": []}


def _units(requests: list[Request]) -> list[dict[str, Any]]:
    """Each request, whole, as a line: from the database, in the bundle's shape."""
    ids = [r.entity_id for r in requests]
    lines: dict[uuid.UUID, list[RequestLine]] = {}
    for line in RequestLine.objects.filter(request_id__in=ids).order_by("request_id", "number"):
        lines.setdefault(line.request_id, []).append(line)
    line_ids = [line.pk for found in lines.values() for line in found]
    events: dict[uuid.UUID, list[RequestLineEvent]] = {}
    for e in RequestLineEvent.objects.filter(line_id__in=line_ids).order_by(
        "line_id", "line_revision"
    ):
        events.setdefault(e.line_id, []).append(e)
    results: dict[uuid.UUID, list[RequestLineResult]] = {}
    for released in RequestLineResult.objects.filter(line_id__in=line_ids).order_by(
        "line_id", "id"
    ):
        results.setdefault(released.line_id, []).append(released)
    receipts: dict[uuid.UUID, list[Receipt]] = {}
    for receipt in Receipt.objects.filter(request_id__in=ids).order_by("request_id", "id"):
        receipts.setdefault(receipt.request_id, []).append(receipt)
    receipt_ids = [r.pk for found in receipts.values() for r in found]
    checked: dict[uuid.UUID, list[ReceiptLine]] = {}
    for found_line in ReceiptLine.objects.filter(receipt_id__in=receipt_ids).order_by(
        "receipt_id", "id"
    ):
        checked.setdefault(found_line.receipt_id, []).append(found_line)
    observed: dict[uuid.UUID, list[ObservationEvent]] = {}
    for o in ObservationEvent.objects.filter(receipt_id__in=receipt_ids).order_by(
        "receipt_id", "revision", "id"
    ):
        assert o.receipt_id is not None  # noqa: S101 - filtered by it
        observed.setdefault(o.receipt_id, []).append(o)
    links: dict[uuid.UUID, list[ProjectLink]] = {}
    for link in ProjectLink.objects.filter(via_request_id__in=ids).order_by("entity_id", "pk"):
        assert link.via_request_id is not None  # noqa: S101 - filtered by it
        links.setdefault(link.via_request_id, []).append(link)
    out = []
    for r in requests:
        asking = r.entity.owner_project
        assert asking is not None  # noqa: S101 - a request is a record
        sides = {r.service_id: "service", asking.pk: "asking"}
        out.append(
            {
                "request": str(r.entity_id),
                "hrid": r.entity.hrid,
                "asking": _project(asking),
                "service": _project(r.service),
                "submitted_by": str(r.submitted_by_id),
                "agent": ident(r.agent_id),
                "submitted_at": stamp(r.submitted_at),
                "revision": r.revision,
                "withheld": False,
                "links": [
                    {
                        "entity": str(link.entity_id),
                        "project": sides[link.project_id],
                        "linked_by": ident(link.linked_by_id),
                        "linked_at": stamp(link.linked_at),
                    }
                    for link in links.get(r.entity_id, [])
                    if link.project_id in sides
                ],
                "lines": [
                    _line(line, events.get(line.pk, []), results.get(line.pk, []))
                    for line in lines.get(r.entity_id, [])
                ],
                "receipts": [
                    _receipt(receipt, checked.get(receipt.pk, []), observed.get(receipt.pk, []))
                    for receipt in receipts.get(r.entity_id, [])
                ],
            }
        )
    return out


def _line(
    line: RequestLine, events: list[RequestLineEvent], results: list[RequestLineResult]
) -> dict[str, Any]:
    return {
        "id": str(line.pk),
        "number": line.number,
        "sample": str(line.sample_id),
        "item": str(line.item_id),
        "container": ident(line.container_id),
        "container_revision": line.container_revision,
        "row": line.row,
        "column": line.column,
        "position": line.position,
        "by_receipt": line.by_receipt,
        "state": line.state,
        "reason": line.reason,
        "line_revision": line.line_revision,
        "updated_at": stamp(line.updated_at),
        "events": [
            {
                "id": str(e.pk),
                "line_revision": e.line_revision,
                "before": e.before,
                "state": e.state,
                "reason": e.reason,
                "receipt": ident(e.receipt_id),
                "result": ident(e.result_id),
                "user": ident(e.user_id),
                "agent": ident(e.agent_id),
                "via": e.via,
                "created_at": stamp(e.created_at),
            }
            for e in events
        ],
        "results": [
            {
                "id": str(r.pk),
                "result": str(r.result_id),
                "revision": r.revision,
                "created_at": stamp(r.created_at),
            }
            for r in results
        ],
    }


def _receipt(
    receipt: Receipt, lines: list[ReceiptLine], observations: list[ObservationEvent]
) -> dict[str, Any]:
    return {
        "id": str(receipt.pk),
        "status": receipt.status,
        "plan_revision": receipt.plan_revision,
        "cancelled_by": ident(receipt.cancelled_by_id),
        "cancel_reason": receipt.cancel_reason,
        "handed_over_by": receipt.handed_over_by,
        "note": receipt.note,
        "started_by": str(receipt.started_by_id),
        "started_at": stamp(receipt.started_at),
        "received_by": ident(receipt.received_by_id),
        "completed_at": stamp(receipt.completed_at),
        "operation": str(receipt.operation),
        "lines": [
            {
                "id": str(line.pk),
                "entity": ident(line.entity_id),
                "code": line.code,
                "expected": line.expected,
                "line_revision": line.line_revision,
                "removed": line.removed,
                "outcome": line.outcome,
                "note": line.note,
                "checked_by": ident(line.checked_by_id),
                "checked_at": stamp(line.checked_at),
                "put_in": ident(line.put_in_id),
                "put_row": line.put_row,
                "put_column": line.put_column,
            }
            for line in lines
        ],
        # As recorded: their snapshots keep the IDs they were written with.
        "observations": [
            {
                "id": str(o.pk),
                "line_id": ident(o.line_id),
                "kind": o.kind,
                "before": o.before,
                "after": o.after,
                "actor": str(o.actor_id),
                "created_at": stamp(o.created_at),
                "operation": str(o.operation),
                "revision": o.revision,
                "previous": ident(o.previous_id),
                "reason": o.reason,
            }
            for o in observations
        ],
    }


def _rows(unit: Mapping[str, Any]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Each row of a request's line, with its kind."""
    yield "request", unit
    for link in unit["links"]:
        yield "link", link
    for line in unit["lines"]:
        yield "line", line
        for event in line["events"]:
            yield "event", event
        for result in line["results"]:
            yield "result", result
    for receipt in unit["receipts"]:
        yield "receipt", receipt
        for checked in receipt["lines"]:
            yield "receipt_line", checked
        for observation in receipt["observations"]:
            yield "observation", observation


def _ids(unit: Mapping[str, Any], fields: Mapping[str, tuple[str, ...]]) -> set[str]:
    return {
        row[name]
        for kind, row in _rows(unit)
        for name in fields.get(kind, ())
        if row[name] is not None
    }


def _named(unit: Mapping[str, Any]) -> set[uuid.UUID]:
    """The records a request's rows name: itself and what it sent, the results released
    against it, and what its receipts checked and put things away in."""
    named = {unit["request"]}
    for link in unit["links"]:
        named.add(link["entity"])
    for line in unit["lines"]:
        named |= {line["sample"], line["item"]}
        if line["container"]:
            named.add(line["container"])
        named |= {e["result"] for e in line["events"] if e["result"]}
        named |= {r["result"] for r in line["results"]}
    for receipt in unit["receipts"]:
        for checked in receipt["lines"]:
            named |= {n for n in (checked["entity"], checked["put_in"]) if n}
        for o in receipt["observations"]:
            for snapshot in (o["before"], o["after"]):
                if isinstance(snapshot, dict) and snapshot.get("entity_id"):
                    named.add(snapshot["entity_id"])
    return {uuid.UUID(str(n)) for n in named}


def _export_intakes(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return  # what a project takes is its own, which a whole project's bundle carries
    own = Intake.objects.filter(project=context.project).first()
    if own is not None:
        sources = Project.objects.filter(pk__in=own.sources.values("project_id"))
        yield _intake(context, own, list(sources))
    # Each service that takes requests from it: the row naming it is this project's too.
    for intake in (
        Intake.objects.filter(sources__project=context.project)
        .exclude(project=context.project)
        .select_related("project")
        .order_by("project_id")
    ):
        yield _intake(context, intake, [context.project])


def _intake(context: members.Exporting, intake: Intake, sources: list[Project]) -> dict[str, Any]:
    if intake.updated_by_id is not None:
        context.people.add(intake.updated_by_id)
    return {
        "service": _project(intake.project),
        "types": sorted(intake.types),
        "from_registry": intake.from_registry,
        "updated_by": ident(intake.updated_by_id),
        "updated_at": stamp(intake.updated_at),
        "sources": [_project(s) for s in sorted(sources, key=lambda p: str(p.pk))],
    }


# --- Comparing ---------------------------------------------------------------------------------


@dataclass
class _Who:
    """Who a row names, by what identifies them on every deployment: a person's email, an
    agent's key. ``people`` and ``agents`` map the IDs a side names them by."""

    people: Mapping[str, str]
    agents: Mapping[str, str]

    @classmethod
    def of_bundle(cls, bundle: reading.Bundle) -> _Who:
        return cls(
            {p["id"]: p["email"].lower() for p in bundle.lines("people.ndjson")},
            {a["id"]: a["key"] for a in bundle.lines("agents.ndjson")},
        )

    @classmethod
    def here(cls, units: Iterable[Mapping[str, Any]]) -> _Who:
        people = {i for unit in units for i in _ids(unit, _PEOPLE)}
        agents = {i for unit in units for i in _ids(unit, _AGENTS)}
        return cls(
            {
                str(pk): e.lower()
                for pk, e in User.objects.filter(pk__in=people).values_list("pk", "email")
            },
            {str(pk): k for pk, k in Agent.objects.filter(pk__in=agents).values_list("pk", "key")},
        )

    def same(self, unit: Mapping[str, Any], *, whole: bool = True) -> list[tuple[str, Any]]:
        """A request's rows as both sides can compare them, or, not ``whole``, its request
        row alone: each person and agent by what identifies them anywhere, and each link by
        its record and side alone (one here before the request came keeps who linked it).
        Its projects are its ends, compared apart."""
        out: list[tuple[str, Any]] = []
        for kind, row in _rows(unit):
            if not whole and kind != "request":
                continue
            kept = {k: v for k, v in row.items() if k not in _NESTED.get(kind, ())}
            for name in _PEOPLE.get(kind, ()):
                kept[name] = self.people.get(kept[name], kept[name]) if kept[name] else None
            for name in _AGENTS.get(kind, ()):
                kept[name] = self.agents.get(kept[name], kept[name]) if kept[name] else None
            if kind == "link":
                kept = {"entity": row["entity"], "project": row["project"]}
            out.append((f"{kind}:{kept.get('id') or kept.get('entity') or ''}", kept))
        return sorted(out, key=lambda pair: (pair[0], str(pair[1])))


#: What a row's comparison leaves out: the rows nested in it, compared on their own, and a
#: request's ends and what the bundle says of them.
_NESTED = {
    "request": ("hrid", "asking", "service", "withheld", "links", "lines", "receipts"),
    "line": ("events", "results"),
    "receipt": ("lines", "observations"),
}


# --- Plan --------------------------------------------------------------------------------------


class _Present:
    """Whether the records a request's rows name are here, or come with the import."""

    def __init__(self, context: members.Planning) -> None:
        self._context = context

    def missing(self, ids: Iterable[uuid.UUID]) -> set[str]:
        wanted = {str(i) for i in ids}
        coming = {i for i in wanted if self._context.fate(i) not in (None, EntityPlan.CONFLICT)}
        absent = wanted - coming
        if not absent:
            return set()
        here = {str(i) for i in Entity.objects.filter(pk__in=absent).values_list("pk", flat=True)}
        return absent - here

    def conflicted(self, ids: Iterable[uuid.UUID]) -> bool:
        return any(self._context.fate(str(i)) == EntityPlan.CONFLICT for i in ids)


def _plan_requests(context: members.Planning) -> dict[str, Any]:
    section = dict.fromkeys(("requests", "add", "here", "waits", "left", "conflicts"), 0)
    rows = dict.fromkeys(("lines", "events", "results", "receipts", "observations"), 0)
    waiting = members.Waiting()
    projects = members.Projects(context.made)
    present = _Present(context)
    who: _Who | None = None
    hrids = dict(
        ImportEntity.objects.filter(bundle_import=context.made).values_list("entity_id", "hrid")
    )
    for batch in batched(context.lines(), BATCH):
        kept = {
            str(r.entity_id): r
            for r in Request.objects.filter(
                entity_id__in=[u["request"] for u in batch]
            ).select_related("entity", "entity__owner_project", "service")
        }
        mine = _units(list(kept.values()))
        here = {u["request"]: u for u in mine}
        here_who = _Who.here(mine)
        for unit in batch:
            section["requests"] += 1
            request = unit["request"]
            label = hrids.get(uuid.UUID(request)) or unit["hrid"]
            named = _named(unit)
            if present.conflicted(named):
                # A record it names is in conflict: it brings none of its rows.
                section["left"] += 1
                context.decisions[request] = {"label": label, "action": "leave"}
                continue
            service = projects.here(unit["service"]["id"])
            if service is None:
                section["waits"] += 1
                shown = waiting.add(f"{label}, sent to {unit['service']['name']}", unit["service"])
                ends = members.Ends(
                    projects=(unit["service"]["id"],), entities=tuple(present.missing(named))
                )
                context.decisions[request] = members.waiting(shown, ends, label=label)
                continue
            if present.missing([uuid.UUID(request)]):
                section["waits"] += 1
                shown = waiting.add(f"{label}, sent by {unit['asking']['name']}", unit["asking"])
                ends = members.Ends(entities=tuple(present.missing(named)))
                context.decisions[request] = members.waiting(shown, ends, label=label)
                continue
            found = kept.get(request)
            if found is not None:
                if who is None:
                    who = _Who.of_bundle(context.bundle)
                whole = not unit["withheld"]
                if found.service_id != service.pk or here_who.same(
                    here[request], whole=whole
                ) != who.same(unit, whole=whole):
                    section["conflicts"] += 1
                    context.problems.append(
                        f"{label} is a request here already, and its history here isn't the "
                        "bundle's: Iki doesn't merge two copies of a request's lines, receipts "
                        "and results. Import it into a deployment that hasn't it, or export "
                        "the bundle again from where it's worked."
                    )
                    context.decisions[request] = {"label": label, "action": "conflict"}
                    continue
                section["here"] += 1
                context.decisions[request] = {"label": label, "action": "here"}
                continue
            if unit["withheld"]:
                # Its rows are in the service's bundle, which writes it, or an import of it
                # left waiting here: its project is here, so it's offered once that's written.
                section["waits"] += 1
                shown = waiting.add(
                    f"{label}: its receipts name what only {unit['service']['name']} can read, "
                    f"so {unit['service']['name']}'s bundle brings it",
                    unit["service"],
                )
                ends = members.Ends(projects=(unit["service"]["id"],))
                context.decisions[request] = members.waiting(shown, ends, label=label)
                continue
            gone = present.missing(named)
            if gone:
                section["waits"] += 1
                shown = waiting.add(
                    f"{label}, sent to {unit['service']['name']}", None, _labels(context, gone)
                )
                ends = members.Ends(entities=tuple(gone))
                context.decisions[request] = members.waiting(shown, ends, label=label)
                continue
            if why := _unsound(unit) or _taken(unit):
                section["conflicts"] += 1
                context.problems.append(f"{label}: {why}")
                context.decisions[request] = {"label": label, "action": "conflict"}
                continue
            section["add"] += 1
            for kind, _ in _rows(unit):
                key = {"line": "lines", "event": "events", "result": "results"}.get(kind)
                key = key or {"receipt": "receipts", "observation": "observations"}.get(kind)
                if key:
                    rows[key] += 1
            context.decisions[request] = {
                "label": label,
                "action": "add",
                "service": str(service.pk),
            }
    return {**section, **rows, "waiting": waiting.section()}


def _labels(context: members.Planning, ids: Iterable[str]) -> list[str]:
    outside = {o["id"]: o["hrid"] for o in context.bundle.lines("outside.ndjson") if o["hrid"]}
    return [outside.get(i, i) for i in ids]


def _unsound(unit: Mapping[str, Any]) -> str | None:
    """Why a request's rows aren't a history its services could have written: each line's
    events numbered from 1, each from where the one before left it, and the line where its
    last event put it."""
    for line in unit["lines"]:
        events = line["events"]
        numbers = [e["line_revision"] for e in events]
        befores = [e["before"] for e in events]
        states = [e["state"] for e in events]
        if (
            numbers != list(range(1, len(events) + 1))
            or befores != [None, *states[:-1]]
            or (events and (line["state"], line["line_revision"]) != (states[-1], numbers[-1]))
        ):
            return (
                f"line {line['number']}'s changes aren't each from the state before it, so "
                "they aren't a history Iki could have written. Export it again from Iki."
            )
    return None


def _taken(unit: Mapping[str, Any]) -> str | None:
    """Why its rows can't be added: one of its IDs is another row's here."""
    lines = [line["id"] for line in unit["lines"]]
    receipts = [r["id"] for r in unit["receipts"]]
    if (
        RequestLine.objects.filter(pk__in=lines).exists()
        or Receipt.objects.filter(pk__in=receipts).exists()
    ):
        return (
            "a line or receipt of it is here already, on another request: Iki doesn't merge "
            "two copies of a request's history."
        )
    return None


# --- Apply -------------------------------------------------------------------------------------


def _apply_requests(context: members.Applying) -> dict[str, int]:
    written = dict.fromkeys(
        ("requests", "links", "lines", "events", "results", "receipts", "observations"), 0
    )
    for batch in batched(context.lines(), BATCH):
        for unit in batch:
            decision = context.decisions.get(unit["request"], {})
            if decision.get("action") == "wait":
                context.wait(unit["request"], unit, decision)
        adding = [
            u for u in batch if context.decisions.get(u["request"], {}).get("action") == "add"
        ]
        if not adding:
            continue
        # Locked as sending locks a request: nothing sends one meanwhile.
        list(
            Entity.objects.select_for_update(of=("self",), no_key=True)
            .filter(pk__in=[u["request"] for u in adding])
            .order_by("pk")
        )
        there = set(
            Request.objects.filter(entity_id__in=[u["request"] for u in adding]).values_list(
                "entity_id", flat=True
            )
        )
        for unit in adding:
            decision = context.decisions[unit["request"]]
            if uuid.UUID(unit["request"]) in there or _taken(unit):
                raise reading.BundleError(
                    f"{decision['label']} was sent here while the import was applied, so "
                    "nothing was imported. Plan it again."
                )
            for name, n in _write(
                context, unit, Project.objects.get(pk=decision["service"])
            ).items():
                written[name] += n
    return written


def _write(
    context: members.Applying | members.Completing, unit: Mapping[str, Any], service: Project
) -> dict[str, int]:
    request = Entity.objects.select_related("owner_project").get(pk=unit["request"])
    Request.objects.create(
        entity=request,
        service=service,
        submitted_by=_who(context, unit["submitted_by"]),
        agent=context.agent(unit["agent"]),
        submitted_at=unit["submitted_at"],
        revision=unit["revision"],
    )
    links = 0
    for link in unit["links"]:
        project = service if link["project"] == "service" else request.owner_project
        made, created = ProjectLink.objects.get_or_create(
            entity_id=link["entity"],
            project=project,
            defaults={
                "linked_by": context.user(link["linked_by"]),
                "linked_at": link["linked_at"],
                "via_request": request,
            },
        )
        if not created and made.via_request_id is None:
            # Here some other way already: it came with the request too, and stays with it.
            made.via_request = request
            made.save(update_fields=["via_request"])
        links += created
    RequestLine.objects.bulk_create(
        RequestLine(
            id=line["id"],
            request_id=unit["request"],
            number=line["number"],
            sample_id=line["sample"],
            item_id=line["item"],
            container_id=line["container"],
            container_revision=line["container_revision"],
            row=line["row"],
            column=line["column"],
            position=line["position"],
            by_receipt=line["by_receipt"],
            state=line["state"],
            reason=line["reason"],
            line_revision=line["line_revision"],
            updated_at=line["updated_at"],
        )
        for line in unit["lines"]
    )
    # The receipts before the line events that name them.
    observations = 0
    for receipt in unit["receipts"]:
        Receipt.objects.create(
            id=receipt["id"],
            request=request,
            project=service,
            status=receipt["status"],
            plan_revision=receipt["plan_revision"],
            cancelled_by=context.user(receipt["cancelled_by"]),
            cancel_reason=receipt["cancel_reason"],
            handed_over_by=receipt["handed_over_by"],
            note=receipt["note"],
            started_by=_who(context, receipt["started_by"]),
            started_at=receipt["started_at"],
            received_by=context.user(receipt["received_by"]),
            completed_at=receipt["completed_at"],
            operation=receipt["operation"],
        )
        ReceiptLine.objects.bulk_create(
            ReceiptLine(
                id=line["id"],
                receipt_id=receipt["id"],
                entity_id=line["entity"],
                code=line["code"],
                expected=line["expected"],
                line_revision=line["line_revision"],
                removed=line["removed"],
                outcome=line["outcome"],
                note=line["note"],
                checked_by=context.user(line["checked_by"]),
                checked_at=line["checked_at"],
                put_in_id=line["put_in"],
                put_row=line["put_row"],
                put_column=line["put_column"],
            )
            for line in receipt["lines"]
        )
        # One at a time, oldest first: the database checks each names an earlier one of
        # its line and kind.
        for o in receipt["observations"]:
            ObservationEvent.objects.bulk_create(
                [
                    ObservationEvent(
                        id=o["id"],
                        receipt_id=receipt["id"],
                        line_id=o["line_id"],
                        kind=o["kind"],
                        before=o["before"],
                        after=o["after"],
                        actor=_who(context, o["actor"]),
                        created_at=o["created_at"],
                        operation=o["operation"],
                        revision=o["revision"],
                        previous_id=o["previous"],
                        reason=o["reason"],
                    )
                ]
            )
            observations += 1
    events = [
        RequestLineEvent(
            id=e["id"],
            line_id=line["id"],
            line_revision=e["line_revision"],
            before=e["before"],
            state=e["state"],
            reason=e["reason"],
            receipt_id=e["receipt"],
            result_id=e["result"],
            user=context.user(e["user"]),
            agent=context.agent(e["agent"]),
            via=e["via"],
            created_at=e["created_at"],
        )
        for line in unit["lines"]
        for e in line["events"]
    ]
    RequestLineEvent.objects.bulk_create(events)
    results = [
        RequestLineResult(
            id=r["id"],
            line_id=line["id"],
            result_id=r["result"],
            revision=r["revision"],
            created_at=r["created_at"],
        )
        for line in unit["lines"]
        for r in line["results"]
    ]
    RequestLineResult.objects.bulk_create(results)
    return {
        "requests": 1,
        "links": links,
        "lines": len(unit["lines"]),
        "events": len(events),
        "results": len(results),
        "receipts": len(unit["receipts"]),
        "observations": observations,
    }


def _who(context: members.Applying | members.Completing, person: str) -> User:
    user = context.user(person)
    if user is None:
        raise reading.BundleError(
            "Someone a request's history names isn't among the bundle's people. Export it "
            "again from Iki."
        )
    return user


def _complete_requests(
    context: members.Completing, waits: list[members.Wait]
) -> dict[str, members.Outcome]:
    """Each request an import left waiting, now that its ends are here: written, as that
    import would have, or here already from the other project's bundle."""
    projects = members.Projects(context.made, also=context.by)
    said: dict[str, members.Outcome] = {}
    for wait in waits:
        unit = wait.line
        label = wait.decision.get("label") or unit["hrid"]
        service = projects.here(unit["service"]["id"])
        found = (
            Request.objects.filter(entity_id=unit["request"])
            .select_related("entity", "entity__owner_project", "service")
            .first()
        )
        if found is not None:
            said[wait.key] = _same(context, unit, found, service, label)
            continue
        named = _named(unit)
        here = {str(i) for i in Entity.objects.filter(pk__in=named).values_list("pk", flat=True)}
        absent = {str(i) for i in named} - here
        if unit["withheld"] or service is None or any(not context.coming(i) for i in absent):
            said[wait.key] = (members.STILL, "")
            continue
        if why := _unsound(unit) or _taken(unit):
            said[wait.key] = (members.CONFLICT, f"{label}: {why}")
            continue
        if context.write:
            list(
                Entity.objects.select_for_update(of=("self",), no_key=True).filter(
                    pk=unit["request"]
                )
            )
            _write(context, unit, service)
        said[wait.key] = (members.WRITTEN, "")
    return said


def _same(
    context: members.Completing,
    unit: Mapping[str, Any],
    found: Request,
    service: Project | None,
    label: str,
) -> members.Outcome:
    """A waiting request that's here now, by the other project's bundle: the same, or not."""
    people = {p: context.user(p) for p in _ids(unit, _PEOPLE)}
    agents = {a: context.agent(a) for a in _ids(unit, _AGENTS)}
    who = _Who(
        {p: u.email.lower() for p, u in people.items() if u is not None},
        {a: g.key for a, g in agents.items() if g is not None},
    )
    (mine,) = _units([found])
    whole = not unit["withheld"]
    if (service is None or found.service_id == service.pk) and _Who.here([mine]).same(
        mine, whole=whole
    ) == who.same(unit, whole=whole):
        return (members.HERE, "")
    return (
        members.CONFLICT,
        f"{label} is a request here already, and its history here isn't the bundle's: Iki "
        "doesn't merge two copies of a request's lines, receipts and results.",
    )


# --- Intakes -----------------------------------------------------------------------------------


def _plan_intakes(context: members.Planning) -> dict[str, Any]:
    section = dict.fromkeys(("intakes", "add", "here", "kept", "sources", "waits"), 0)
    waiting = members.Waiting()
    projects = members.Projects(context.made)
    installed = registry.types()
    not_installed: set[str] = set()
    for line in context.lines():
        section["intakes"] += 1
        decision = _decide_intake(line, projects)
        context.decisions[line["service"]["id"]] = decision
        action = decision["action"]
        if action == "wait":
            section["waits"] += 1
            decision.update(
                members.waiting(
                    waiting.add(decision["label"], line["service"]),
                    _intake_ends(line, projects),
                    label=decision["label"],
                )
            )
            continue
        section[action] += 1
        if action == "kept":
            continue
        not_installed.update(t for t in line["types"] if t not in installed)
        for source in line["sources"]:
            joins = decision["sources"][source["id"]]
            if joins == "wait":
                section["waits"] += 1
                shown = waiting.add(_source_label(line, source), source)
                decision.setdefault("waiting_sources", {})[source["id"]] = shown
            elif joins not in ("leave", "here"):
                section["sources"] += 1
    return {**section, "types_not_here": sorted(not_installed), "waiting": waiting.section()}


def _source_label(line: Mapping[str, Any], source: Mapping[str, str]) -> str:
    return f"{line['service']['name']} takes requests from {source['name']}"


def _intake_ends(line: Mapping[str, Any], projects: members.Projects) -> members.Ends:
    """What an intake waits for: its service and the sources that aren't here."""
    named = [line["service"]["id"], *(s["id"] for s in line["sources"])]
    return members.Ends(projects=tuple(p for p in named if projects.here(p) is None))


def _decide_intake(line: Mapping[str, Any], projects: members.Projects) -> dict[str, Any]:
    """What importing an intake does: its service's, if it's here (``add`` it, or it's
    ``here`` as the bundle has it, or ``kept`` as its admins here set it), with each source
    (``wait``, ``leave``, ``here`` or the project it joins as); or it waits for its service."""
    name = line["service"]["name"]
    label = f"{name}'s intake"
    service = projects.here(line["service"]["id"])
    if service is None:
        return {"label": label, "action": "wait"}
    here = Intake.objects.filter(project=service).first()
    if here is None:
        action = "add"
    elif sorted(here.types) == line["types"] and here.from_registry == line["from_registry"]:
        action = "here"
    else:
        # Its admins here set what it takes: the bundle's is left, as they set it.
        return {"label": label, "action": "kept"}
    kept = set(
        IntakeSource.objects.filter(intake=here).values_list("project_id", flat=True)
        if here is not None
        else []
    )
    sources: dict[str, str] = {}
    for source in line["sources"]:
        asking = projects.here(source["id"])
        if asking is None:
            sources[source["id"]] = "wait"
        elif asking.pk == service.pk:
            sources[source["id"]] = "leave"
        elif asking.pk in kept:
            sources[source["id"]] = "here"
        else:
            sources[source["id"]] = str(asking.pk)
    return {"label": label, "action": action, "service": str(service.pk), "sources": sources}


def _apply_intakes(context: members.Applying) -> dict[str, int]:
    written = {"intakes": 0, "sources": 0}
    for line in context.lines():
        key = line["service"]["id"]
        decision = context.decisions.get(key, {})
        if decision.get("action") == "wait":
            context.wait(key, line, decision)
            continue
        for source, shown in decision.get("waiting_sources", {}).items():
            # Each source not here yet joins once its project is: a row of its own.
            alone = {**line, "sources": [s for s in line["sources"] if s["id"] == source]}
            context.wait(
                f"{key}:{source}",
                alone,
                members.waiting(shown, members.Ends(projects=(source,)), label=shown["label"]),
            )
        if decision.get("action") not in ("add", "here"):
            continue
        for name, n in _write_intake(context, line, decision).items():
            written[name] += n
    return written


def _write_intake(
    context: members.Applying | members.Completing,
    line: Mapping[str, Any],
    decision: Mapping[str, Any],
) -> dict[str, int]:
    written = {"intakes": 0, "sources": 0}
    service = Project.objects.select_for_update().get(pk=decision["service"])
    intake = Intake.objects.filter(project=service).first()
    if intake is None:
        if decision["action"] != "add":
            raise reading.BundleError(
                f"{decision['label']} changed while the import was applied, so nothing was "
                "imported. Plan it again."
            )
        intake = Intake.objects.create(
            project=service,
            types=line["types"],
            from_registry=line["from_registry"],
            updated_by=context.user(line["updated_by"]),
            updated_at=line["updated_at"],
        )
        written["intakes"] += 1
    adding = {
        uuid.UUID(p) for p in decision["sources"].values() if p not in ("wait", "leave", "here")
    }
    adding -= set(intake.sources.values_list("project_id", flat=True))
    IntakeSource.objects.bulk_create(
        IntakeSource(intake=intake, project_id=p) for p in sorted(adding)
    )
    written["sources"] += len(adding)
    return written


def _complete_intakes(
    context: members.Completing, waits: list[members.Wait]
) -> dict[str, members.Outcome]:
    """Each intake, or source of one, an import left waiting, now that its projects are here:
    joined as that import would have, unless its service's admins here set it otherwise."""
    projects = members.Projects(context.made, also=context.by)
    said: dict[str, members.Outcome] = {}
    for wait in waits:
        decision = _decide_intake(wait.line, projects)
        if decision["action"] == "wait":
            said[wait.key] = (members.STILL, "")
            continue
        if decision["action"] == "kept":
            # As its admins here set it: nothing of the bundle's joins it.
            said[wait.key] = (members.HERE, "")
            continue
        joins = decision["sources"].values()
        if context.write:
            _write_intake(context, wait.line, decision)
        if "wait" in joins:
            said[wait.key] = (members.STILL, "")
        elif decision["action"] == "here" and all(j in ("leave", "here") for j in joins):
            said[wait.key] = (members.HERE, "")
        else:
            said[wait.key] = (members.WRITTEN, "")
    return said


def _request_joins(project: Project) -> set[uuid.UUID]:
    """For a move (ADR 0380): the services the project sent requests to, and the projects
    that sent it requests. Each request's rows are both bundles', so the two are applied
    together and it's written whole, never left waiting."""
    sent = (
        Request.objects.filter(entity__owner_project=project)
        .exclude(service=project)
        .values_list("service_id", flat=True)
    )
    received = (
        Request.objects.filter(service=project)
        .exclude(entity__owner_project=project)
        .values_list("entity__owner_project_id", flat=True)
    )
    return {*sent, *received}


def _intake_joins(project: Project) -> set[uuid.UUID]:
    """For a move (ADR 0380): the projects the project's service takes requests from, and
    the services that take its requests: each source's row is both projects'."""
    sources = (
        IntakeSource.objects.filter(intake__project=project)
        .exclude(project=project)
        .values_list("project_id", flat=True)
    )
    services = (
        IntakeSource.objects.filter(project=project)
        .exclude(intake__project=project)
        .values_list("intake__project_id", flat=True)
    )
    return {*sources, *services}


members.register(
    members.Member(
        name=REQUESTS,
        line="serviceRequest",
        export=_export_requests,
        plan=_plan_requests,
        apply=_apply_requests,
        complete=_complete_requests,
        joins=_request_joins,
    )
)
members.register(
    members.Member(
        name=INTAKES,
        line="serviceIntake",
        export=_export_intakes,
        plan=_plan_intakes,
        apply=_apply_intakes,
        complete=_complete_intakes,
        joins=_intake_joins,
    )
)

"""``storage.ndjson`` (ADR 0378): where each of the bundle's entities is kept (ADR 0180): a
container's grid, as it was first used; its place now and who has it; and every event of its
ledger, oldest first, with where from and to, the custodians, the handover and what
confirmed it.

The containers an entity is or was in go with the bundle when they're the project's.
Another project's needn't be here (ADR 0378): an entity whose ledger names one that isn't
waits, its whole ledger and where it is now as one, so it never arrives with a hole in its
history; its own grid, if it's a container, comes at once, for what's kept in it. The ledger
is kept and written once the containers are here, whatever import brings them
(:mod:`..waiting`). Where it is now goes where it's imported, unless something else is there
here: then the plan names both, and nothing is put anywhere.

Receipts go with their requests (:mod:`.requests`), and a container's counts in
``reconciliations.ndjson`` (:mod:`.reconciliations`).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterator
from itertools import batched
from typing import Any

from django.db import IntegrityError, connection, transaction
from django.db.models import Q

from iki_server.bundles import members
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import ident, stamp
from iki_server.bundles.models import EntityPlan
from iki_server.entities.models import Entity
from iki_server.storage import services
from iki_server.storage.grids import Shape
from iki_server.storage.models import Container, Event, Place
from iki_spec.bundles import reading

#: A position: its container, row and column.
type _Position = tuple[str, int, int]


def _follow(entities: Collection[uuid.UUID]) -> set[uuid.UUID]:
    ids = list(entities)
    named = set(
        Place.objects.filter(entity_id__in=ids, container__isnull=False).values_list(
            "container_id", flat=True
        )
    )
    events = Event.objects.filter(entity_id__in=ids).filter(
        Q(from_container__isnull=False) | Q(to_container__isnull=False)
    )
    for e in events.only("from_container_id", "to_container_id"):
        named.update(c for c in (e.from_container_id, e.to_container_id) if c is not None)
    return named


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    for batch in batched(sorted(context.entities), _ledgers.BATCH):
        grids = {c.entity_id: c for c in Container.objects.filter(entity_id__in=batch)}
        places = {p.entity_id: p for p in Place.objects.filter(entity_id__in=batch)}
        moved: dict[uuid.UUID, list[Event]] = {}
        for e in Event.objects.filter(entity_id__in=batch).order_by("entity_id", "id"):
            moved.setdefault(e.entity_id, []).append(e)
        for entity in batch:
            grid, place, events = grids.get(entity), places.get(entity), moved.get(entity, [])
            if grid is None and place is None and not events:
                continue
            for e in events:
                context.people.update(
                    p for p in (e.user_id, e.from_custodian_id, e.custodian_id) if p is not None
                )
                if e.agent_id is not None:
                    context.agents.add(e.agent_id)
                context.references.update(
                    c for c in (e.from_container_id, e.to_container_id) if c is not None
                )
            if place is not None:
                if place.custodian_id is not None:
                    context.people.add(place.custodian_id)
                if place.container_id is not None:
                    context.references.add(place.container_id)
            yield {
                "entity": str(entity),
                "container": _grid(grid) if grid is not None else None,
                "place": _place(place) if place is not None else None,
                "events": [_event(e) for e in events],
            }


def _grid(grid: Container) -> dict[str, Any]:
    return {
        "rows": grid.rows,
        "columns": grid.columns,
        "labels": grid.labels,
        "order": grid.order,
    }


def _place(place: Place) -> dict[str, Any]:
    return {
        "container": ident(place.container_id),
        "row": place.row,
        "column": place.column,
        "custodian": ident(place.custodian_id),
        "custody_since": stamp(place.custody_since),
        "updated_at": stamp(place.updated_at),
    }


def _event(e: Event) -> dict[str, Any]:
    return {
        "id": str(e.id),
        "kind": e.kind,
        "from_container": ident(e.from_container_id),
        "from_row": e.from_row,
        "from_column": e.from_column,
        "to_container": ident(e.to_container_id),
        "to_row": e.to_row,
        "to_column": e.to_column,
        "from_custodian": ident(e.from_custodian_id),
        "custodian": ident(e.custodian_id),
        "handed_over_by": e.handed_over_by,
        "confirmed": e.confirmed,
        "operation": str(e.operation),
        "user": ident(e.user_id),
        "via": e.via,
        "client": e.client,
        "agent": ident(e.agent_id),
        "reason": e.reason,
        "created_at": stamp(e.created_at),
    }


def _shape(grid: Container | dict[str, Any]) -> Shape | None:
    if isinstance(grid, Container):
        grid = _grid(grid)
    if grid["rows"] is None or grid["columns"] is None:
        return None
    return Shape(grid["rows"], grid["columns"], grid["labels"], grid["order"])


def _plan(context: members.Planning) -> dict[str, Any]:
    names = _ledgers.Names(context)
    section = {"ledgers": 0, "events": 0, "grids": 0, "here": 0, "conflicts": 0, "left": 0}
    waiting = members.Waiting()
    #: Where each entity whose place is set goes, by position; and the bundle's grids.
    wanted: dict[_Position, str] = {}
    placed: set[str] = set()
    grids: dict[str, Shape | None] = {}
    for batch in batched(context.lines(), _ledgers.BATCH):
        ids = [line["entity"] for line in batch]
        here = _here(ids)
        kept = {str(c.entity_id): c for c in Container.objects.filter(entity_id__in=ids)}
        has_place = {
            str(p) for p in Place.objects.filter(entity_id__in=ids).values_list("pk", flat=True)
        }
        for line in batch:
            entity = line["entity"]
            label = names.of(entity)
            fate = context.fate(entity)
            if fate is None:
                raise reading.BundleError("The bundle's storage names a record it doesn't hold.")
            if line["container"] is not None:
                grids[entity] = _shape(line["container"])
            if fate == EntityPlan.CONFLICT:
                section["left"] += 1
                context.decisions[entity] = {"label": label, "action": "leave"}
                continue
            adds = _ledgers.appended(here.get(entity, []), [e["id"] for e in line["events"]])
            if adds is None:
                section["conflicts"] += 1
                context.problems.append(
                    f"{label} has moved both here and where the bundle is from, and Iki won't "
                    f"merge two storage ledgers: import it into a project that hasn't {label}, "
                    "or export the bundle without it."
                )
                context.decisions[entity] = {"label": label, "action": "conflict"}
                continue
            grid = line["container"] if entity not in kept else None
            if (
                line["container"] is not None
                and entity in kept
                and _grid(kept[entity]) != line["container"]
            ):
                section["conflicts"] += 1
                context.problems.append(
                    f"{label}'s grid here isn't its grid where the bundle is from: a "
                    "container's grid never changes, so it can't hold both's contents."
                )
                context.decisions[entity] = {"label": label, "action": "conflict"}
                continue
            place = line["place"] is not None and (bool(adds) or entity not in has_place)
            if not (adds or grid or place):
                section["here"] += 1
                context.decisions[entity] = {"label": label, "action": "keep"}
                continue
            new = set(adds)
            named = {
                c
                for e in line["events"]
                if e["id"] in new
                for c in (e["from_container"], e["to_container"])
                if c is not None
            }
            if place and line["place"]["container"] is not None:
                named.add(line["place"]["container"])
            if gone := sorted(_ledgers.missing(context, named)):
                # Another project's container, not here yet: the ledger waits for it, whole.
                section["grids"] += grid is not None
                shown = waiting.add(
                    f"Where {label} is kept, and how it moved", None, [names.of(g) for g in gone]
                )
                context.decisions[entity] = members.waiting(
                    shown, members.Ends(entities=tuple(gone)), label=label, grid=grid
                )
                continue
            if place:
                placed.add(entity)
                at = line["place"]
                if at["row"] is not None:
                    wanted[(at["container"], at["row"], at["column"])] = entity
            section["ledgers"] += 1
            section["events"] += len(adds)
            section["grids"] += grid is not None
            context.decisions[entity] = {
                "label": label,
                "action": "add",
                "events": len(adds),
                "grid": grid,
                "place": place,
            }
    section["conflicts"] += _positions(context, names, wanted, placed, grids)
    return {**section, "waiting": waiting.section()}


def _positions(
    context: members.Planning,
    names: _ledgers.Names,
    wanted: dict[_Position, str],
    placed: set[str],
    grids: dict[str, Shape | None],
) -> int:
    """Each position the import puts something in is one of its container's here, and
    nothing that stays is in it: one record per position, as every move here keeps. Gives
    how many aren't."""
    containers = {c for c, _, _ in wanted}
    keys = [uuid.UUID(c) for c in containers]
    kept = {str(c.entity_id): _shape(c) for c in Container.objects.filter(entity_id__in=keys)}
    # Kept here, or the bundle's, or, for one here that hasn't held anything yet, its type's.
    shapes = {**grids, **kept}
    shapes |= {
        str(c): s
        for c, s in services.shapes([uuid.UUID(c) for c in containers - set(shapes)]).items()
    }
    there = {
        (str(p.container_id), p.row, p.column): str(p.entity_id)
        for p in Place.objects.filter(container_id__in=keys, row__isnull=False)
    }
    clashes = 0
    for (container, row, column), entity in sorted(wanted.items()):
        if container not in shapes and context.fate(container) is None:
            continue  # neither in the bundle nor here, which the plan says already
        label, holder = names.of(entity), names.of(container)
        shape = shapes.get(container)
        if shape is None or row > shape.rows or column > shape.columns:
            context.problems.append(
                f"{label} is at row {row}, column {column} of {holder} where the bundle is "
                f"from, which isn't one of {holder}'s positions here."
            )
            context.decisions[entity]["action"] = "conflict"
            clashes += 1
            continue
        occupant = there.get((container, row, column))
        if occupant is not None and occupant != entity and occupant not in placed:
            context.problems.append(
                f"{label} is at {shape.label(row, column)} in {holder} where the bundle is "
                f"from, and {names.of(occupant)} is there here: move {names.of(occupant)} "
                "elsewhere, then plan the import again."
            )
            context.decisions[entity]["action"] = "conflict"
            clashes += 1
    return clashes


def _here(entities: list[str]) -> dict[str, list[str]]:
    """Each entity's storage events here, by ID, oldest first."""
    here: dict[str, list[str]] = {}
    rows = Event.objects.filter(entity_id__in=entities).order_by("entity_id", "id")
    for entity, event in rows.values_list("entity_id", "id"):
        here.setdefault(str(entity), []).append(str(event))
    return here


def _apply(context: members.Applying) -> dict[str, int]:
    written = {"ledgers": 0, "events": 0, "grids": 0, "places": 0}
    # The bundle's grids first, as the plan has them: the database checks each position
    # against its container's.
    grids = [
        Container(entity_id=entity, **decision["grid"])
        for entity, decision in context.decisions.items()
        if decision.get("grid")
    ]
    Container.objects.bulk_create(grids)
    written["grids"] = len(grids)
    for batch in batched(context.lines(), _ledgers.BATCH):
        for line in batch:
            if (decision := _decision(context, line)).get("action") == "wait":
                context.wait(line["entity"], line, decision)
        adding = [line for line in batch if _decision(context, line).get("action") == "add"]
        if not adding:
            continue
        ids = [line["entity"] for line in adding]
        targets = {
            line["place"]["container"]
            for line in adding
            if _decision(context, line)["place"] and line["place"]["container"] is not None
        }
        # As a move does: nothing moves them, or into or out of where they go, meanwhile.
        services.lock([*ids, *targets])
        here = _here(ids)
        # A container here that hasn't held anything yet keeps its shape now, as when a
        # move first puts something in it.
        for container in Entity.objects.filter(pk__in=targets).exclude(
            pk__in=Container.objects.filter(entity_id__in=targets).values("pk")
        ):
            if services.is_container(container.type):
                services.ensure_container(container)
        events: list[Event] = []
        for line in adding:
            decision = _decision(context, line)
            adds = _ledgers.appended(
                here.get(line["entity"], []), [e["id"] for e in line["events"]]
            )
            if adds is None or len(adds) != decision["events"]:
                raise reading.BundleError(
                    f"{decision['label']} was moved while the import was applied, so nothing "
                    "was imported. Plan it again."
                )
            new = set(adds)
            events.extend(
                _row(context, line["entity"], e) for e in line["events"] if e["id"] in new
            )
            if decision["place"]:
                at = line["place"]
                Place.objects.update_or_create(
                    entity_id=line["entity"],
                    defaults={
                        "container_id": at["container"],
                        "row": at["row"],
                        "column": at["column"],
                        "custodian": context.user(at["custodian"]),
                        "custody_since": at["custody_since"],
                        "updated_at": at["updated_at"],
                    },
                )
                written["places"] += 1
        Event.objects.bulk_create(events)
        written["ledgers"] += len(adding)
        written["events"] += len(events)
    _one_per_position()
    return written


def _decision(context: members.Applying, line: dict[str, Any]) -> dict[str, Any]:
    return dict(context.decisions.get(line["entity"], {}))


def _one_per_position() -> None:
    """One record per position, checked now: something put in a position the plan found free
    stops the import, saying so, rather than failing as it commits."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS iki_storage_place_one_per_position IMMEDIATE")
    except IntegrityError:
        raise reading.BundleError(
            "Something was put where the import puts a record while it was applied, so nothing "
            "was imported. Plan it again."
        ) from None
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS iki_storage_place_one_per_position DEFERRED")


def _complete(context: members.Completing, waits: list[members.Wait]) -> dict[str, members.Outcome]:
    """Ledgers an import left waiting for another project's containers, now that they're
    here: each written whole, events and place, as that import would have, unless it moved
    here meanwhile, or its place is taken."""
    said: dict[str, members.Outcome] = {}
    for wait in waits:
        line = wait.line
        entity = line["entity"]
        label = wait.decision.get("label") or entity
        if not Entity.objects.filter(pk=entity).exists():
            said[wait.key] = (members.STILL, "")
            continue
        here = _here([entity]).get(entity, [])
        adds = _ledgers.appended(here, [e["id"] for e in line["events"]])
        kept = Container.objects.filter(entity_id=entity).first()
        if adds is None or (
            kept is not None and line["container"] is not None and _grid(kept) != line["container"]
        ):
            said[wait.key] = (
                members.CONFLICT,
                f"{label} has moved here since, and Iki won't merge two storage ledgers.",
            )
            continue
        new = set(adds)
        place = line["place"] is not None and (
            bool(adds) or not Place.objects.filter(entity_id=entity).exists()
        )
        at = line["place"] if place else None
        named = {
            c
            for e in line["events"]
            if e["id"] in new
            for c in (e["from_container"], e["to_container"])
            if c is not None
        } | ({at["container"]} if at is not None and at["container"] is not None else set())
        present = {str(i) for i in Entity.objects.filter(pk__in=named).values_list("pk", flat=True)}
        if any(c not in present and not context.coming(c) for c in named):
            said[wait.key] = (members.STILL, "")
            continue
        # A container the import being planned brings isn't here to check yet: once it is,
        # applying checks again.
        placed_in = (
            at is not None
            and at["container"] is not None
            and at["row"] is not None
            and at["container"] in present
        )
        if at is not None and placed_in and (why := _taken_place(entity, at, label)):
            said[wait.key] = (members.CONFLICT, why)
            continue
        if context.write:
            _write_waited(context, line, new, at)
        said[wait.key] = (members.WRITTEN if adds or at is not None else members.HERE, "")
    if context.write:
        _one_per_position()
    return said


def _taken_place(entity: str, at: dict[str, Any], label: str) -> str | None:
    """Why a waiting ledger's place can't be taken here: not one of its container's
    positions, or something else is there."""
    container = at["container"]
    shape = services.shapes([uuid.UUID(container)]).get(uuid.UUID(container))
    holder = Entity.objects.filter(pk=container).values_list("hrid", flat=True).first() or container
    if shape is None or at["row"] > shape.rows or at["column"] > shape.columns:
        return (
            f"{label} is at row {at['row']}, column {at['column']} of {holder} where the bundle "
            f"is from, which isn't one of {holder}'s positions here."
        )
    occupant = (
        Place.objects.filter(container_id=container, row=at["row"], column=at["column"])
        .exclude(entity_id=entity)
        .select_related("entity")
        .first()
    )
    if occupant is not None:
        return (
            f"{label} is at {shape.label(at['row'], at['column'])} in {holder} where the bundle "
            f"is from, and {occupant.entity.hrid} is there here: move it elsewhere, and {label} "
            "is put there with the next import."
        )
    return None


def _write_waited(
    context: members.Completing, line: dict[str, Any], new: set[str], at: dict[str, Any] | None
) -> None:
    targets = [at["container"]] if at is not None and at["container"] is not None else []
    services.lock([line["entity"], *targets])
    for container in Entity.objects.filter(pk__in=targets).exclude(
        pk__in=Container.objects.filter(entity_id__in=targets).values("pk")
    ):
        if services.is_container(container.type):
            services.ensure_container(container)
    Event.objects.bulk_create(
        _row(context, line["entity"], e) for e in line["events"] if e["id"] in new
    )
    if at is not None:
        Place.objects.update_or_create(
            entity_id=line["entity"],
            defaults={
                "container_id": at["container"],
                "row": at["row"],
                "column": at["column"],
                "custodian": context.user(at["custodian"]),
                "custody_since": at["custody_since"],
                "updated_at": at["updated_at"],
            },
        )


def _row(context: members.Applying | members.Completing, entity: str, e: dict[str, Any]) -> Event:
    return Event(
        id=e["id"],
        entity_id=entity,
        kind=e["kind"],
        from_container_id=e["from_container"],
        from_row=e["from_row"],
        from_column=e["from_column"],
        to_container_id=e["to_container"],
        to_row=e["to_row"],
        to_column=e["to_column"],
        from_custodian=context.user(e["from_custodian"]),
        custodian=context.user(e["custodian"]),
        handed_over_by=e["handed_over_by"],
        confirmed=e["confirmed"],
        operation=e["operation"],
        user=context.user(e["user"]),
        via=e["via"],
        client=e["client"],
        agent=context.agent(e["agent"]),
        reason=e["reason"],
        created_at=e["created_at"],
    )


members.register(
    members.Member(
        name="storage",
        line="storageLedger",
        export=_export,
        plan=_plan,
        apply=_apply,
        follow=_follow,
        complete=_complete,
        waits_for_follow=True,
    )
)

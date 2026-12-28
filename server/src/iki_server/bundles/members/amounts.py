"""``amounts.ndjson`` (ADR 0378): how much there is of each of the bundle's entities that has
an amount (ADR 0139), and every movement of its ledger, oldest first.

A movement names other records: where a transfer went or came from, what a draw was used
in, the lot it came from. They go with the bundle when they're the project's. Another
project's needn't be here (ADR 0378): the movement is written without that link, which
waits for the record and is filled in once it's here, whatever import brings it
(:mod:`..waiting`), so the ledger arrives whole and in order.

Low-stock alerts aren't carried: they say whom this deployment told. The hourly maintenance
pass works them out from the carried ledgers, as it does after any draw here (ADR 0190).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterator
from decimal import Decimal
from itertools import batched
from typing import Any

from django.db import connection
from django.db.models import Q

from iki_server.amounts.models import Amount, Movement
from iki_server.bundles import members
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import exact, ident, stamp
from iki_server.bundles.models import EntityPlan
from iki_spec.bundles import reading

#: What a movement names besides its own record.
_NAMES = ("counterpart", "used_in", "source")
#: What each kind of movement is called in a plan's list.
_KINDS = {
    "drawn": "draw",
    "transferred_out": "transfer out",
    "transferred_in": "transfer in",
    "aliquoted": "split into aliquots",
    "aliquot": "split",
}
#: What each of a movement's links is, for a plan listing one that waits.
_LINKS = {
    "counterpart": "where it went or came from",
    "used_in": "what it was used in",
    "source": "the lot it came from",
}


def _follow(entities: Collection[uuid.UUID]) -> set[uuid.UUID]:
    named: set[uuid.UUID] = set()
    rows = Movement.objects.filter(entity_id__in=list(entities)).filter(
        Q(counterpart__isnull=False) | Q(used_in__isnull=False) | Q(source__isnull=False)
    )
    for m in rows.only("counterpart_id", "used_in_id", "source_id"):
        named.update(n for n in (m.counterpart_id, m.used_in_id, m.source_id) if n is not None)
    return named


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    for batch in batched(sorted(context.entities), _ledgers.BATCH):
        amounts = {a.entity_id: a for a in Amount.objects.filter(entity_id__in=batch)}
        moved: dict[uuid.UUID, list[Movement]] = {}
        for m in Movement.objects.filter(entity_id__in=batch).order_by("entity_id", "id"):
            moved.setdefault(m.entity_id, []).append(m)
        for entity in batch:
            amount = amounts.get(entity)
            if amount is None:
                continue
            movements = moved.get(entity, [])
            for m in movements:
                if m.user_id is not None:
                    context.people.add(m.user_id)
                if m.agent_id is not None:
                    context.agents.add(m.agent_id)
                context.references.update(
                    n for n in (m.counterpart_id, m.used_in_id, m.source_id) if n is not None
                )
            yield {
                "entity": str(entity),
                "unit": amount.unit,
                "value": exact(amount.value),
                "revision": amount.revision,
                "updated_at": stamp(amount.updated_at),
                "movements": [_movement(m) for m in movements],
            }


def _movement(m: Movement) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "kind": m.kind,
        "purpose": m.purpose,
        "change": exact(m.change),
        "balance": exact(m.balance),
        "unit": m.unit,
        "given_value": exact(m.given_value),
        "given_unit": m.given_unit,
        "counterpart": ident(m.counterpart_id),
        "used_in": ident(m.used_in_id),
        "source": ident(m.source_id),
        "confirmed": m.confirmed,
        "operation": str(m.operation),
        "user": ident(m.user_id),
        "via": m.via,
        "client": m.client,
        "agent": ident(m.agent_id),
        "reason": m.reason,
        "created_at": stamp(m.created_at),
        "draw_calendar": m.draw_calendar,
        "date_rules": m.date_rules,
    }


def _plan(context: members.Planning) -> dict[str, Any]:
    names = _ledgers.Names(context)
    section = {"ledgers": 0, "movements": 0, "here": 0, "conflicts": 0, "left": 0}
    waiting = members.Waiting()
    for batch in batched(context.lines(), _ledgers.BATCH):
        here = _here([line["entity"] for line in batch])
        has = set(
            Amount.objects.filter(entity_id__in=[line["entity"] for line in batch]).values_list(
                "entity_id", flat=True
            )
        )
        for line in batch:
            entity = line["entity"]
            label = names.of(entity)
            fate = context.fate(entity)
            if fate is None:
                raise reading.BundleError("The bundle's amounts name a record it doesn't hold.")
            if fate == EntityPlan.CONFLICT:
                # An entity in conflict brings none of its history.
                section["left"] += 1
                context.decisions[entity] = {"label": label, "action": "leave"}
                continue
            there = [m["id"] for m in line["movements"]]
            adds = _ledgers.appended(here.get(entity, []), there)
            if adds is None:
                section["conflicts"] += 1
                context.problems.append(
                    f"{label}'s amount has changed both here and where the bundle is from, "
                    "and Iki won't merge two ledgers: import it into a project that hasn't "
                    f"{label}, or export the bundle without it."
                )
                context.decisions[entity] = {"label": label, "action": "conflict"}
                continue
            if not adds and uuid.UUID(entity) in has:
                section["here"] += 1
                context.decisions[entity] = {"label": label, "action": "keep"}
                continue
            new = set(adds)
            added = [m for m in line["movements"] if m["id"] in new]
            links: dict[str, dict[str, Any]] = {}
            for m in added:
                gone = _ledgers.missing(context, (m[n] for n in _NAMES if m[n]))
                for link in (n for n in _NAMES if m[n] in gone):
                    # Written without it, and filled in once it's here.
                    kind = _KINDS.get(m["kind"], "movement")
                    what = f"{label}'s {kind} on {m['created_at'][:10]}"
                    shown = waiting.add(f"{what}: {_LINKS[link]}", None, [names.of(m[link])])
                    links[f"{m['id']}:{link}"] = members.waiting(
                        shown, members.Ends(entities=(m[link],)), label=what
                    )
            section["ledgers"] += 1
            section["movements"] += len(added)
            context.decisions[entity] = {
                "label": label,
                "action": "add",
                "movements": len(added),
                **({"links": links} if links else {}),
            }
    return {**section, "waiting": waiting.section()}


def _here(entities: list[str]) -> dict[str, list[str]]:
    """Each entity's movements here, by ID, oldest first."""
    here: dict[str, list[str]] = {}
    rows = Movement.objects.filter(entity_id__in=entities).order_by("entity_id", "id")
    for entity, movement in rows.values_list("entity_id", "id"):
        here.setdefault(str(entity), []).append(str(movement))
    return here


def _apply(context: members.Applying) -> dict[str, int]:
    written = {"ledgers": 0, "movements": 0}
    for batch in batched(context.lines(), _ledgers.BATCH):
        adding = [line for line in batch if _action(context, line) == "add"]
        if not adding:
            continue
        ids = [line["entity"] for line in adding]
        # Nothing's drawn from them while their movements are added, as a draw waits for its
        # amount's lock; one drawn since the plan was checked stops it.
        list(Amount.objects.select_for_update().filter(entity_id__in=ids).order_by("entity_id"))
        here = _here(ids)
        movements: list[Movement] = []
        for line in adding:
            decision = context.decisions[line["entity"]]
            adds = _ledgers.appended(
                here.get(line["entity"], []), [m["id"] for m in line["movements"]]
            )
            if adds is None or len(adds) != decision["movements"]:
                raise reading.BundleError(
                    f"{decision['label']}'s amount changed while the import was applied, so "
                    "nothing was imported. Plan it again."
                )
            new = set(adds)
            links = decision.get("links", {})
            for m in line["movements"]:
                if m["id"] not in new:
                    continue
                waits = [n for n in _NAMES if f"{m['id']}:{n}" in links]
                movements.append(_row(context, line["entity"], {**m, **dict.fromkeys(waits)}))
                for n in waits:
                    key = f"{m['id']}:{n}"
                    link = {"entity": line["entity"], "movement": m["id"], "link": n}
                    context.wait(key, {**link, "target": m[n]}, links[key])
            # Its amount as it is where it's from, which is its last movement's.
            Amount.objects.update_or_create(
                entity_id=line["entity"],
                defaults={
                    "unit": line["unit"],
                    "value": Decimal(line["value"]),
                    "revision": line["revision"],
                    "updated_at": line["updated_at"],
                },
            )
        Movement.objects.bulk_create(movements)
        written["ledgers"] += len(adding)
        written["movements"] += len(movements)
    return written


def _action(context: members.Applying, line: dict[str, Any]) -> str | None:
    return context.decisions.get(line["entity"], {}).get("action")


def _row(context: members.Applying, entity: str, m: dict[str, Any]) -> Movement:
    return Movement(
        id=m["id"],
        entity_id=entity,
        kind=m["kind"],
        purpose=m["purpose"],
        change=Decimal(m["change"]),
        balance=Decimal(m["balance"]),
        unit=m["unit"],
        given_value=Decimal(m["given_value"]) if m["given_value"] is not None else None,
        given_unit=m["given_unit"],
        counterpart_id=m["counterpart"],
        used_in_id=m["used_in"],
        source_id=m["source"],
        confirmed=m["confirmed"],
        operation=m["operation"],
        user=context.user(m["user"]),
        via=m["via"],
        client=m["client"],
        agent=context.agent(m["agent"]),
        reason=m["reason"],
        created_at=m["created_at"],
        draw_calendar=m["draw_calendar"],
        date_rules=m["date_rules"],
    )


def _complete(context: members.Completing, waits: list[members.Wait]) -> dict[str, members.Outcome]:
    """Fills in each link an import wrote its movement without, now that the record it names
    is here: the one thing ever written to a movement after it, and only while it's empty."""
    rows = Movement.objects.in_bulk([w.line["movement"] for w in waits])
    said: dict[str, members.Outcome] = {}
    for wait in waits:
        link, target = wait.line["link"], wait.line["target"]
        m = rows.get(uuid.UUID(wait.line["movement"]))
        now = getattr(m, f"{link}_id", None) if m is not None else None
        if m is not None and now is not None:
            same = str(now) == target
            said[wait.key] = (
                (members.HERE, "")
                if same
                else (
                    members.CONFLICT,
                    f"{wait.decision.get('label', 'A movement')} names another record here: "
                    "Iki doesn't change what a movement recorded.",
                )
            )
            continue
        if m is None and not context.coming(wait.line["entity"]):
            said[wait.key] = (members.STILL, "")
            continue
        if context.write:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT iki_amount_movement_link_arrived(%s, %s, %s)",
                    [wait.line["movement"], link, target],
                )
                (filled,) = cursor.fetchone()
            if not filled:
                said[wait.key] = (members.STILL, "")
                continue
        said[wait.key] = (members.WRITTEN, "")
    return said


members.register(
    members.Member(
        name="amounts",
        line="amountLedger",
        export=_export,
        plan=_plan,
        apply=_apply,
        follow=_follow,
        complete=_complete,
        waits_for_follow=True,
    )
)

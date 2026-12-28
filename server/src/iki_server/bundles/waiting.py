"""Rows that wait for another project (ADR 0378), kept until what they join is here.

A row joining a project's records to another project's, such as a request sent to a core, a
trigger's firing about another project's record, or a tube's storage in a core's freezer
box, can't be written while the other end isn't here. Its import doesn't stop for it: the
member's plan leaves it waiting (:class:`members.Waiting`), and as the import is applied
the member keeps it (:meth:`members.Applying.wait`). :func:`keep` stores it as a
:class:`WaitingRow`: the line as the bundle carried it, the plan's decision, what it waits
for, and who its people and agents were for that import.

After any later import is applied, in its transaction, :func:`complete` offers each member
its rows whose ends are all here now, whatever brought them: the member writes each as it
would have (people as that import mapped them, never re-attributed), or finds it here
already, since both projects' bundles may carry it. Either way the row ends, ``completed``
by that import. One whose writing would conflict with what's here stays waiting, saying
why, and doesn't stop the import that would complete it; that import's plan says so
(:func:`preview`). The same bundle imported again while its rows wait replaces them
(``abandoned``): they're the same lines. Another bundle's copy of a row, the other
project's, waits beside it, since one may hold what the other can't.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import batched, groupby
from typing import Any

from django.db import DatabaseError, transaction
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit.models import Agent
from iki_server.bundles import members
from iki_server.bundles.models import BundleImport, WaitingRow, WaitingState
from iki_server.core.postgresql import cursors
from iki_server.entities.models import Entity
from iki_server.files.models import File
from iki_server.runs.models import ActionRun
from iki_spec.bundles import reading

#: Rows read at a time.
BATCH = 500
#: How many times one import goes over the waiting rows: a row it completes can be what
#: another waits for, such as a request a receipt names.
PASSES = 3
#: What the plan lists by name of the rows an import would complete; it counts the rest.
SHOWN = members.WAITING_SHOWN


def keep(
    made: BundleImport,
    waits: Iterable[members.Wait],
    people: Mapping[str, User],
    agents: Mapping[str, Agent],
) -> int:
    """Stores the rows an import's members left waiting, as it's applied, with who the
    people and agents their lines name are here (``people`` and ``agents``, by their IDs in
    the bundle). An earlier import's copy of one that still waits is replaced. Gives how
    many it kept."""
    now = timezone.now()
    kept = 0
    for batch in batched(waits, BATCH):
        rows = [_row(made, w, people, agents) for w in batch]
        for member, keys in _by_member(rows):
            # The same bundle imported again leaves the same rows waiting: its earlier copies
            # give way. Another bundle's copy of a row (the other project's) waits beside it,
            # since one may hold what the other can't, as a request withheld from one does.
            WaitingRow.objects.filter(
                state=WaitingState.WAITING,
                member=member,
                key__in=keys,
                bundle_import__bundle_id=made.bundle_id,
            ).exclude(bundle_import=made).update(
                state=WaitingState.ABANDONED, ended_by=made, ended_at=now
            )
        WaitingRow.objects.bulk_create(rows)
        kept += len(rows)
    return kept


def _row(
    made: BundleImport,
    wait: members.Wait,
    people: Mapping[str, User],
    agents: Mapping[str, Agent],
) -> WaitingRow:
    shown = wait.decision.get("waiting") or {}
    ends = wait.decision.get("ends") or {}
    named = set(_strings(wait.line)) | set(_strings(wait.decision))
    return WaitingRow(
        bundle_import=made,
        member=wait.member,
        key=wait.key,
        label=shown.get("label") or wait.decision.get("label") or wait.key,
        project=shown.get("project"),
        entity_hrids=shown.get("entities") or [],
        line=wait.line,
        decision={k: v for k, v in wait.decision.items() if k not in ("waiting", "ends")},
        projects=ends.get("projects", []),
        entities=ends.get("entities", []),
        runs=ends.get("runs", []),
        files=ends.get("files", []),
        who={
            "people": {s: str(people[s].pk) for s in sorted(named) if s in people},
            "agents": {s: str(agents[s].pk) for s in sorted(named) if s in agents},
        },
    )


def _by_member(rows: list[WaitingRow]) -> Iterator[tuple[str, list[str]]]:
    keyed = sorted(((r.member, r.key) for r in rows), key=lambda pair: pair)
    for member, pairs in groupby(keyed, key=lambda pair: pair[0]):
        yield member, [key for _, key in pairs]


def _strings(value: Any) -> Iterator[str]:  # noqa: ANN401 - JSON
    """Every string in a line: the IDs of the people and agents it names among them."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


# --- Completing -------------------------------------------------------------------------------


@dataclass
class _Brought:
    """What an import being planned brings, which counts as here: its records (by the plan's
    fates), runs and files, by ID."""

    records: Callable[[str], bool]
    runs: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)


@dataclass
class Outcomes:
    """What became of the waiting rows an import was offered: each row's ID, with its row,
    and what its member said of it."""

    rows: dict[int, tuple[WaitingRow, members.Outcome]] = field(default_factory=dict)


def complete(by: BundleImport) -> dict[str, int]:
    """Writes each waiting row whose ends are all here now, in the import ``by``'s
    transaction, once its own rows are written (its own waiting rows among them, which
    another it completes may let go). Gives how many it completed, how many it left waiting
    (its own), and how many still conflict with what's here."""
    last: dict[int, tuple[WaitingRow, members.Outcome]] = {}
    completed = 0
    for _ in range(PASSES):
        found = _offer(by, write=True, brought=None)
        last.update(found.rows)
        done = sum(1 for _, (o, _w) in found.rows.values() if o in (members.WRITTEN, members.HERE))
        completed += done
        if not done:
            break
    return {
        "completed": completed,
        "left": WaitingRow.objects.filter(bundle_import=by, state=WaitingState.WAITING).count(),
        "conflicts": sum(
            1
            for row, (outcome, _why) in last.values()
            if outcome == members.CONFLICT and row.state == WaitingState.WAITING
        ),
    }


def preview(made: BundleImport, bundle: reading.Bundle, fates: Mapping[str, str]) -> dict[str, Any]:
    """What applying the import being planned would complete of the rows earlier imports
    left waiting, and which would still wait because what's here differs: listed by name up
    to :data:`SHOWN`. They never stop it."""
    from iki_server.bundles.models import EntityPlan

    coming = {EntityPlan.NEW, EntityPlan.UPDATE, EntityPlan.SKIP}
    brought = _Brought(
        records=lambda i: fates.get(i) in coming,
        runs={r["id"] for r in bundle.lines("runs.ndjson")},
        files={f["id"] for f in bundle.lines("files.ndjson")},
    )
    found = _offer(made, write=False, brought=brought)
    first: list[dict[str, Any]] = []
    count = conflicts = 0
    for row, (outcome, why) in found.rows.values():
        if outcome == members.STILL:
            continue
        count += outcome != members.CONFLICT
        conflicts += outcome == members.CONFLICT
        if len(first) < SHOWN:
            first.append(
                {
                    "member": row.member,
                    "label": row.label,
                    "import": str(row.bundle_import_id),
                    "completes": outcome != members.CONFLICT,
                    "why": why if outcome == members.CONFLICT else "",
                }
            )
    return {"count": count, "conflicts": conflicts, "first": first}


def _offer(by: BundleImport, *, write: bool, brought: _Brought | None) -> Outcomes:
    """Offers each member the waiting rows whose ends are all here (or brought by ``by``,
    while it's planned), oldest import first: ``write``, it writes them and ends them."""
    outcomes = Outcomes()
    waiting = (
        WaitingRow.objects.filter(state=WaitingState.WAITING)
        .select_related("bundle_import__project")
        .order_by("id")
    )
    if write:
        # Another import being applied meanwhile completes the rows it holds: this one
        # leaves them to it.
        waiting = waiting.select_for_update(of=("self",), skip_locked=True)
    ready: list[WaitingRow] = []
    with cursors.rows(waiting, BATCH) as scan:
        for batch in batched(scan, BATCH):
            ready.extend(_ready(by, list(batch), brought))
    registered = members.registered()
    order = {m.name: n for n, m in enumerate(registered)}
    named = {m.name: m for m in registered}
    groups: dict[tuple[uuid.UUID, str], list[WaitingRow]] = {}
    for row in ready:
        groups.setdefault((row.bundle_import_id, row.member), []).append(row)

    def first(group: tuple[tuple[uuid.UUID, str], list[WaitingRow]]) -> tuple[Any, ...]:
        # Earlier imports' rows first, and the import's own last; each import's in the order
        # its members are applied.
        (made, name), rows = group
        return (made == by.pk, rows[0].bundle_import.created_at, order.get(name, 0))

    for (_, name), rows in sorted(groups.items(), key=first):
        member = named.get(name)
        if member is None or member.complete is None:
            continue
        said = _attempt(by, member, rows, write=write, brought=brought)
        now = timezone.now()
        for row in rows:
            outcome, why = said.get(row.key, (members.STILL, ""))
            outcomes.rows[row.id] = (row, (outcome, why))
            if not write:
                continue
            if outcome in (members.WRITTEN, members.HERE):
                row.state = WaitingState.COMPLETED
                row.ended_by = by
                row.ended_at = now
                row.why = ""
                row.save(update_fields=["state", "ended_by", "ended_at", "why"])
            elif row.why != why:
                # What still keeps it waiting, for its import's page.
                row.why = why
                row.save(update_fields=["why"])
    return outcomes


def _attempt(
    by: BundleImport,
    member: members.Member,
    rows: list[WaitingRow],
    *,
    write: bool,
    brought: _Brought | None,
) -> dict[str, members.Outcome]:
    """What the member says of the rows, writing them when ``write``: all at once, or, if
    that fails, each alone, so one that can't be written here doesn't keep the rest, or the
    import completing them, from going."""
    try:
        with transaction.atomic():
            return _complete(by, member, rows, write=write, brought=brought)
    except (DatabaseError, reading.BundleError) as error:
        if len(rows) == 1:
            return {rows[0].key: (members.CONFLICT, _said(error))}
    said: dict[str, members.Outcome] = {}
    for row in rows:
        try:
            with transaction.atomic():
                said.update(_complete(by, member, [row], write=write, brought=brought))
        except (DatabaseError, reading.BundleError) as error:
            said[row.key] = (members.CONFLICT, _said(error))
    return said


def _said(error: Exception) -> str:
    if isinstance(error, reading.BundleError):
        return str(error)
    return "Writing it here clashed with what's here now, so it waits on."


def _complete(
    by: BundleImport,
    member: members.Member,
    rows: list[WaitingRow],
    *,
    write: bool,
    brought: _Brought | None,
) -> dict[str, members.Outcome]:
    assert member.complete is not None  # noqa: S101 - offered only to a member that completes
    made = rows[0].bundle_import
    people = {k: v for row in rows for k, v in (row.who.get("people") or {}).items()}
    agents = {k: v for row in rows for k, v in (row.who.get("agents") or {}).items()}
    users = User.objects.in_bulk([uuid.UUID(v) for v in set(people.values())])
    found_agents = Agent.objects.in_bulk([uuid.UUID(v) for v in set(agents.values())])

    def user(source: str | None) -> User | None:
        return users.get(uuid.UUID(people[source])) if source and source in people else None

    def agent(source: str | None) -> Agent | None:
        return found_agents.get(uuid.UUID(agents[source])) if source and source in agents else None

    context = members.Completing(
        made=made,
        by=by,
        member=member,
        write=write,
        user=user,
        agent=agent,
        coming=brought.records if brought is not None else lambda _: False,
    )
    waits = [members.Wait(row.member, row.key, row.line, row.decision) for row in rows]
    return member.complete(context, waits)


def _ready(by: BundleImport, rows: list[WaitingRow], brought: _Brought | None) -> list[WaitingRow]:
    """Those of the rows whose ends are all here, or brought by the import being planned."""
    entities = {str(i) for r in rows for i in r.entities}
    runs = {str(i) for r in rows for i in r.runs}
    files = {str(i) for r in rows for i in r.files}
    here = {str(i) for i in Entity.objects.filter(pk__in=entities).values_list("pk", flat=True)}
    here |= {str(i) for i in ActionRun.objects.filter(pk__in=runs).values_list("pk", flat=True)}
    here |= {str(i) for i in File.objects.filter(pk__in=files).values_list("pk", flat=True)}
    if brought is not None:
        here |= {i for i in entities if brought.records(i)}
        here |= (runs & brought.runs) | (files & brought.files)
    projects: dict[uuid.UUID, members.Projects] = {}
    ready = []
    for row in rows:
        if not {str(i) for i in (*row.entities, *row.runs, *row.files)} <= here:
            continue
        found = projects.setdefault(
            row.bundle_import_id, members.Projects(row.bundle_import, also=by)
        )
        if all(found.here(str(p)) is not None for p in row.projects):
            ready.append(row)
    return ready


# --- What an import's page shows --------------------------------------------------------------


def of_import(made: BundleImport) -> dict[str, Any] | None:
    """The rows an applied import left waiting, as they are now: how many, how many have
    since completed, and the first :data:`members.WAITING_SHOWN` with each one's state; None
    if it left none."""
    rows = WaitingRow.objects.filter(bundle_import=made)
    states = Counter(rows.values_list("state", flat=True))
    if not states:
        return None
    first = [
        {
            "member": r.member,
            "label": r.label,
            "project": r.project,
            "entities": r.entity_hrids,
            "state": r.state,
            "why": r.why,
            "ended_at": r.ended_at,
        }
        for r in rows.order_by("id")[: members.WAITING_SHOWN]
    ]
    return {
        "count": sum(states.values()),
        "completed": states[WaitingState.COMPLETED],
        "first": first,
    }

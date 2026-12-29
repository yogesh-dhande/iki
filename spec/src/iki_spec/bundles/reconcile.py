"""Reconciling a copy of the audit log stream with a bundle or the database (ADR 0423).

Every audit event reaches the ``iki.audit`` log stream once it commits (ADR 0025), and a
lab keeps its own copy of the stream, outside Iki. Each line carries the event's database
time (``occurred_at``) and ``event_sha256``: the SHA-256 of the event's RFC 8785 canonical
JSON, as a bundle's ``audit.ndjson`` carries it (:func:`document`). So an event can be
compared by its ID, and its digest worked out again, from the copy, from a bundle's line,
or from the database's row.

A comparison (:func:`compare`) reads the copy into a store on disk, then the events of
the other side one at a time, so it holds a fixed amount however long the log. It finds:

- **matched**: the event is on both sides, the same;
- **changed**: it's on both sides, but its digests differ, or the copy's line isn't what
  its own digest says, or the copy has it twice, differently;
- **not in the copy**: the other side has it and the copy doesn't;
- **missing**: the copy has it, within the other side's scope, logged before its cutoff,
  and the other side doesn't. An event logged at or after the cutoff may have committed
  after the other side was read, so it's counted as **later**, not missing.

No Django: ``iki bundle reconcile`` uses it, and runs anywhere ``iki`` does.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from iki_spec.bundles import proof, spool

#: What each discrepancy is called, in the order a report lists them.
KINDS = ("changed", "missing", "not_in_copy")


def document(event_id: object, event: Any) -> dict[str, Any]:  # noqa: ANN401 - an event row
    """An event as a bundle's ``audit.ndjson`` carries it, and as ``event_sha256`` digests
    it: what it is, when, by whom, about what, and its details. The client's address and
    OAuth client, which a bundle leaves out, are on the log line beside it."""
    return {
        "id": str(event_id),
        "occurred_at": event.occurred_at.isoformat(),
        "action": event.action,
        "actor": str(event.actor_id) if event.actor_id else None,
        "actor_label": event.actor_label,
        "actor_name": event.actor_name,
        "project_name": event.project_name,
        "agent": str(event.agent_id) if event.agent_id else None,
        "via": event.via,
        "target": {"type": event.target_type, "id": event.target_id, "label": event.target_label},
        "data": event.data,
        "request_id": event.request_id,
    }


def digest(doc: Mapping[str, Any]) -> str:
    """The SHA-256, in hex, of ``doc`` as RFC 8785 canonical JSON."""
    return hashlib.sha256(proof.canonical_bytes(doc)).hexdigest()


def from_log(line: Mapping[str, Any]) -> dict[str, Any]:
    """The event a line of the ``iki.audit`` stream gives, as :func:`document` makes it."""
    return {
        "id": line["audit_id"],
        "occurred_at": line["occurred_at"],
        "action": line["event"],
        "actor": line.get("actor_id"),
        "actor_label": line.get("actor") or "",
        "actor_name": line.get("actor_name") or "",
        "project_name": line.get("project_name") or "",
        "agent": line.get("agent_id"),
        "via": line["via"],
        "target": {
            "type": line.get("target_type") or "",
            "id": line.get("target_id") or "",
            "label": line.get("target") or "",
        },
        "data": line.get("data") or {},
        "request_id": line.get("request_id") or "",
    }


def from_bundle(line: Mapping[str, Any]) -> dict[str, Any]:
    """The event an ``audit.ndjson`` line of the deployment that recorded it gives."""
    return {k: v for k, v in line.items() if k not in ("deployment", "deployment_id")}


@dataclass(frozen=True)
class Scope:
    """Which of the copy's events the other side should have: those logged before
    ``cutoff`` that occurred from ``start`` to ``end``, where given, and of those, every
    one, or those in ``project`` (by its ID) or about one of ``about`` (target IDs)."""

    cutoff: dt.datetime
    everything: bool = False
    project: str = ""
    about: Callable[[str], bool] = lambda _: False
    start: dt.datetime | None = None
    end: dt.datetime | None = None

    def holds(self, line: Mapping[str, Any]) -> bool:
        if self.start is not None or self.end is not None:
            at = _time(str(line.get("occurred_at") or ""))
            if at is None or (self.start and at < self.start) or (self.end and at > self.end):
                return False
        if self.everything:
            return True
        if self.project and line.get("project_id") == self.project:
            return True
        return bool(line.get("target_id")) and self.about(str(line["target_id"]))


@dataclass
class Report:
    """What a comparison found: how many of each, and each discrepancy, kept on disk."""

    matched: int = 0
    later: int = 0
    #: The copy's lines that aren't audit events (other loggers' lines, say).
    skipped: int = 0
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(KINDS, 0))
    _found: spool.Spool = field(default_factory=spool.Spool, repr=False)

    @property
    def reconciled(self) -> bool:
        return not any(self.counts.values())

    def add(self, kind: str, event_id: str, detail: str) -> None:
        self.counts[kind] += 1
        self._found.map(kind).put(event_id, detail)

    def found(self, kind: str) -> Iterator[tuple[str, str]]:
        """Each event of ``kind``, by its ID, with what's wrong, in the order found."""
        return self._found.map(kind).items()

    def close(self) -> None:
        self._found.close()


def read_copy(path: Path) -> Iterator[dict[str, Any] | None]:
    """Each line of a copy of the stream, one JSON object a line, as the stream wrote it;
    None for a line that isn't JSON."""
    with path.open(encoding="utf-8") as stream:
        for text in stream:
            if not text.strip():
                continue
            try:
                row = json.loads(text)
            except ValueError:
                yield None
                continue
            yield row if isinstance(row, dict) else None


def compare(
    copy: Iterable[Mapping[str, Any] | None],
    events: Iterable[Mapping[str, Any]],
    scope: Scope,
) -> Report:
    """Reconciles ``copy``, a copy of the stream's lines, with ``events``, the other side's
    events as :func:`document` makes them, by event ID."""
    report = Report()
    with spool.Spool() as store:
        logged = store.map("logged")
        for line in copy:
            if line is None or not line.get("audit_id"):
                report.skipped += 1
                continue
            event_id = str(line["audit_id"])
            try:
                worked_out = digest(from_log(line))
            except (KeyError, TypeError, proof.NotCanonical):
                worked_out = ""
            said = str(line.get("event_sha256") or "")
            entry = {
                "sha": said,
                "wrong": ""
                if worked_out and worked_out == said
                else "its line isn't what its event_sha256 says",
                "logged": str(line.get("timestamp") or ""),
                "held": scope.holds(line),
                "seen": False,
            }
            if not logged.put(event_id, entry):
                earlier = logged.get(event_id)
                if earlier["sha"] != said:
                    earlier["wrong"] = "the copy has it twice, differently"
                elif entry["wrong"] and not earlier["wrong"]:
                    earlier["wrong"] = entry["wrong"]
                else:
                    continue
                logged.replace(event_id, earlier)
        for event in events:
            event_id = str(event["id"])
            entry = logged.get(event_id)
            if entry is None:
                report.add("not_in_copy", event_id, f"{event['action']} at {event['occurred_at']}")
                continue
            entry["seen"] = True
            logged.replace(event_id, entry)
            if entry["wrong"]:
                report.add("changed", event_id, entry["wrong"])
            elif entry["sha"] != digest(event):
                report.add("changed", event_id, "it isn't what the copy's line says")
            else:
                report.matched += 1
        for event_id, entry in logged.items():
            if entry["seen"] or not entry["held"]:
                continue
            if _before(entry["logged"], scope.cutoff):
                report.add("missing", event_id, f"logged {entry['logged']}")
            else:
                report.later += 1
    return report


#: The members whose lines' IDs a bundle's audit events are about: every bundle's, and a
#: selection's folders and counts besides, as the server's audit member picks them.
ABOUT = ("entities.ndjson", "entries.ndjson", "runs.ndjson")
ABOUT_SELECTION = ("folders.ndjson", "reconciliations.ndjson")


def with_bundle(
    bundle: Any,  # noqa: ANN401 - a bundles.reading.Bundle
    copy: Iterable[Mapping[str, Any] | None],
) -> tuple[Report, int]:
    """Reconciles ``copy`` with the events ``bundle``'s source recorded, in its scope (its
    ``audit`` in ``bundle.json``), and says how many it carries that another deployment
    recorded, which that deployment's own copy reconciles."""
    stated = bundle.manifest["audit"]
    whole = stated["scope"] == "project"
    with spool.Spool() as store:
        about = store.map("about")
        for member in (*ABOUT, *(() if whole else ABOUT_SELECTION)):
            for line in bundle.lines(member):
                about.put(str(line["id"]), True)
        scope = Scope(
            cutoff=dt.datetime.fromisoformat(stated["through"]),
            project=str(bundle.manifest["project"]["id"]) if whole else "",
            about=about.__contains__,
        )
        elsewhere = 0

        def recorded_there() -> Iterator[dict[str, Any]]:
            nonlocal elsewhere
            for line in bundle.lines("audit.ndjson"):
                if line.get("deployment"):
                    elsewhere += 1
                else:
                    yield from_bundle(line)

        report = compare(copy, recorded_there(), scope)
    return report, elsewhere


def _before(logged: str, cutoff: dt.datetime) -> bool:
    """Whether a line was logged before ``cutoff``. One without a readable time was."""
    at = _time(logged)
    return at is None or at < cutoff


def _time(text: str) -> dt.datetime | None:
    """An ISO 8601 time, in UTC where it names no offset, as the stream writes it."""
    try:
        at = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=dt.UTC)


def window(copy: Iterable[Mapping[str, Any] | None]) -> tuple[dt.datetime, dt.datetime] | None:
    """When the copy's first and last events occurred, or None if it has none."""
    first = last = None
    for line in copy:
        if line is None or not line.get("audit_id"):
            continue
        at = _time(str(line.get("occurred_at") or ""))
        if at is not None:
            first = at if first is None else min(first, at)
            last = at if last is None else max(last, at)
    return (first, last) if first is not None and last is not None else None


def write(report: Report, out: TextIO, *, against: str) -> None:
    """``report`` in words, each discrepancy a line."""
    print(
        f"{report.matched} event{'s match' if report.matched != 1 else ' matches'} {against}"
        + (f"; {report.later} logged after it was read" if report.later else "")
        + ".",
        file=out,
    )
    words = {
        "changed": "differs from the copy",
        "missing": f"is in the copy but not in {against}",
        "not_in_copy": f"is in {against} but not in the copy",
    }
    for kind in KINDS:
        for event_id, detail in report.found(kind):
            print(f"FAIL {event_id} {words[kind]}: {detail}", file=out)
    if report.reconciled:
        print("The copy and it reconcile.", file=out)


def as_json(report: Report) -> dict[str, Any]:
    return {
        "reconciled": report.reconciled,
        "matched": report.matched,
        "later": report.later,
        "skipped": report.skipped,
        **{kind: [{"id": i, "detail": d} for i, d in report.found(kind)] for kind in KINDS},
    }

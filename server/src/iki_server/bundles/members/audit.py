"""``audit.ndjson``: the source's audit events (ADR 0378), which an import keeps as
provenance, never as part of its own audit log.

Which events go: every event about one of the bundle's entities, registry entries, runs or
folders (a comment's events are about its record), or about a count of its containers, and
for a whole project, every event recorded
in it. That includes the export's own request (``bundle.export_requested``), which is part
of the project's history there like any other. Events recorded at deployment level, with no
project and about nothing that goes, don't. Each line keeps the event as it was recorded,
but not the client's IP address or OAuth client, which are about the source's network.

An event the source itself imported from a third deployment goes too, as the source holds
it, naming that deployment: so a project that moves twice keeps its first home's history.

Applying stores every line of the member, byte for byte, as an
:class:`~iki_server.bundles.models.ImportedEvent` of the import, so
``iki-server verify_imported_history`` can rehash them against the signed ``bundle.json``
the import keeps. An event an earlier import brought is stored again for this one, and
readers show each source event once (:func:`first`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import heapq
import uuid
from collections.abc import Iterable, Iterator
from typing import Any

from django.db.models import Exists, OuterRef, Q, QuerySet

from iki_server.audit.models import AuditEvent
from iki_server.bundles import members
from iki_server.bundles.models import ImportedEvent
from iki_server.core.postgresql import cursors
from iki_server.entities import folders
from iki_server.storage.models import Reconciliation
from iki_spec.bundles import reading

NAME = "audit"
PATH = f"{NAME}.ndjson"
#: How many rows are read, checked or written at once.
BATCH = 2000


def first(events: QuerySet[ImportedEvent]) -> QuerySet[ImportedEvent]:
    """Each source event once: the row of the first import that brought it."""
    earlier = ImportedEvent.objects.filter(event_id=OuterRef("event_id"), pk__lt=OuterRef("pk"))
    return events.filter(~Exists(earlier))


def deployment(event: ImportedEvent) -> str:
    """Where the event happened: the deployment that recorded it, as people know it (its
    label, ADR 0380), as its import says."""
    source = event.bundle_import.source
    return event.origin or str(source.get("label") or source.get("deployment", ""))


def deployment_id(event: ImportedEvent) -> str:
    """The ID of the deployment that recorded it, when it's known (ADR 0380)."""
    if event.origin:
        return event.origin_id
    return str(event.bundle_import.source.get("deployment_id", ""))


# --- Export ------------------------------------------------------------------------------------


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    about = [str(pk) for pk in (*context.entities, *context.entries, *context.runs)]
    if not context.whole_project:
        # The folders that go with them, whose events no record's are (``folders.ndjson``).
        about.extend(str(pk) for pk in folders.holding(context.project, list(context.entities)))
        # Its containers' counts, whose observations' events are the count's
        # (``reconciliations.ndjson``).
        about.extend(
            str(pk)
            for pk in Reconciliation.objects.filter(
                container_id__in=list(context.entities)
            ).values_list("pk", flat=True)
        )
    own = Q(target_id__in=about)
    imported = Q(target_id__in=about)
    if context.whole_project:
        own |= Q(project=context.project)
        imported |= Q(bundle_import__project=context.project)
    local = AuditEvent.objects.filter(own).order_by("occurred_at", "id")
    remote = (
        first(ImportedEvent.objects.filter(imported))
        .select_related("bundle_import")
        .order_by("occurred_at", "event_id")
    )
    with cursors.rows(local, BATCH) as events, cursors.rows(remote, BATCH) as imports:
        recorded = (_line(e.pk, e, "") for e in events)
        brought = (_line(e.event_id, e, deployment(e), deployment_id(e)) for e in imports)
        # Both in the order they happened, as the member's lines are.
        for _, line, event in heapq.merge(recorded, brought, key=lambda item: item[0]):
            if event.actor_id is not None:
                context.people.add(event.actor_id)
            if event.agent_id is not None:
                context.agents.add(event.agent_id)
            yield line


def _line(
    pk: uuid.UUID, event: AuditEvent | ImportedEvent, recorded_by: str, recorded_id: str = ""
) -> tuple[tuple[dt.datetime, str], dict[str, Any], AuditEvent | ImportedEvent]:
    """An event's line, with what orders it, and the event. An event this deployment
    imported goes as it holds it: by the people and agents it matched them to here, naming
    the deployment that recorded it."""
    line = {
        "id": str(pk),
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
        **({"deployment": recorded_by} if recorded_by else {}),
        **({"deployment_id": recorded_id} if recorded_by and recorded_id else {}),
    }
    return (event.occurred_at, str(pk)), line, event


# --- Plan --------------------------------------------------------------------------------------


def _plan(context: members.Planning) -> dict[str, Any]:
    """How many events it brings, from when to when, and how many an earlier import here
    brought already. Every line is kept, so there's nothing to decide line by line."""
    count = here = 0
    earliest: dt.datetime | None = None
    latest: dt.datetime | None = None
    seen: set[str] = set()
    batch: list[str] = []
    sha = hashlib.sha256()
    size = 0
    for text, line in context.bundle.texts(PATH):
        sha.update(text)
        size += len(text)
        count += 1
        at = dt.datetime.fromisoformat(line["occurred_at"])
        earliest = at if earliest is None else min(earliest, at)
        latest = at if latest is None else max(latest, at)
        if line["id"] in seen:
            context.problems.append(
                f"Its audit.ndjson lists event {line['id']} twice. Export it again from Iki."
            )
        seen.add(line["id"])
        batch.append(line["id"])
        if len(batch) >= BATCH:
            here += _here(batch)
            batch.clear()
    here += _here(batch)
    if count and not _matches(context.bundle, sha.hexdigest(), size):
        context.problems.append(
            "Its audit.ndjson has blank lines, so its events couldn't be checked against the "
            "bundle's signature once imported. Export it again from Iki."
        )
    return {
        "events": count,
        "earliest": earliest.isoformat() if earliest else None,
        "latest": latest.isoformat() if latest else None,
        "here_already": here,
    }


def _here(ids: Iterable[str]) -> int:
    return (
        ImportedEvent.objects.filter(event_id__in=list(ids)).values("event_id").distinct().count()
    )


def _matches(bundle: reading.Bundle, sha256: str, size: int) -> bool:
    """Whether the lines as read are the member as ``bundle.json`` lists it."""
    listed = next(m for m in bundle.manifest["members"] if m["path"] == PATH)
    return (listed["sha256"], listed["size"]) == (sha256, size)


# --- Apply -------------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    rows: list[ImportedEvent] = []
    count = 0
    sha = hashlib.sha256()
    size = 0
    for number, (text, line) in enumerate(context.bundle.texts(PATH), start=1):
        sha.update(text)
        size += len(text)
        target = line["target"]
        rows.append(
            ImportedEvent(
                bundle_import=context.made,
                number=number,
                line=text,
                event_id=line["id"],
                occurred_at=dt.datetime.fromisoformat(line["occurred_at"]),
                action=line["action"],
                via=line["via"],
                target_type=target["type"],
                target_id=target["id"],
                target_label=target["label"],
                data=line["data"],
                request_id=line["request_id"],
                origin=line.get("deployment", ""),
                origin_id=line.get("deployment_id", ""),
                actor_label=line["actor_label"],
                actor_name=line.get("actor_name", ""),
                project_name=line.get("project_name", ""),
                actor=context.user(line["actor"]),
                agent=context.agent(line["agent"]),
            )
        )
        if len(rows) >= BATCH:
            ImportedEvent.objects.bulk_create(rows)
            count += len(rows)
            rows.clear()
    ImportedEvent.objects.bulk_create(rows)
    count += len(rows)
    if count and not _matches(context.bundle, sha.hexdigest(), size):
        # The plan says so first; this keeps an import from storing lines that wouldn't
        # verify, whatever planned it.
        raise reading.BundleError(
            "Its audit.ndjson has blank lines, so nothing was imported. Export it again from Iki."
        )
    return {"events": count, "new": count - int(context.section.get("here_already", 0))}


members.register(
    members.Member(name=NAME, line="auditEvent", export=_export, plan=_plan, apply=_apply)
)

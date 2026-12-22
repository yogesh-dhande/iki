"""One ordered audit history over events and record revisions (ADR 0025)."""

from collections.abc import Generator
from datetime import datetime
from heapq import merge
from itertools import islice
from uuid import UUID

from django.db.models import Q, QuerySet

from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import cursors
from iki_server.entities import corrections
from iki_server.entities.models import Revision, RevisionKind

#: What each kind of revision did, as the audit log and a grant's history name it. Every
#: kind needs one: a kind added without one fails here, on import.
LABELS = {
    RevisionKind.CREATED: "Created a record",
    RevisionKind.EDITED: "Edited a record",
    RevisionKind.MIGRATED: "Migrated a record’s values",
    RevisionKind.ARCHIVED: "Archived a record",
    RevisionKind.RESTORED: "Restored a record",
    RevisionKind.STATE_CHANGED: "Set a record’s state",
    RevisionKind.CURATED: "Curated a registry entry",
    RevisionKind.SUPERSEDED: "Superseded a registry entry",
    RevisionKind.MOVED: "Moved a record to the entry that superseded its own",
    RevisionKind.HELD: "Put a record on hold",
    RevisionKind.HOLD_LIFTED: "Lifted a record’s hold",
    RevisionKind.SENT: "Sent a request to a service",
}
ACTIONS = {"revision." + kind.value: LABELS[kind] for kind in RevisionKind}


def revisions() -> QuerySet[Revision]:
    return Revision.objects.select_related("entity__owner_project", "project", "agent", "user")


def project(row: Revision) -> AuditEvent:
    """Read-only projection. Keep the revision's own key and never copy record values."""
    return AuditEvent(
        pk=row.pk,
        occurred_at=row.created_at,
        action="revision." + row.kind,
        actor=row.user,
        actor_label=row.user_email,
        actor_name=row.user_name,
        project_name=row.project_name,
        via=row.via,
        target_type="entity",
        target_id=str(row.entity_id),
        target_label=row.entity.hrid,
        project=row.project or row.entity.owner_project,
        oauth_client=row.client,
        agent=row.agent,
        data={
            "revision": row.number,
            "changed_fields": row.changed_fields,
            **({"reason": row.reason} if row.kind in corrections.KINDS and row.reason else {}),
        },
    )


def history(
    events: QuerySet[AuditEvent],
    changes: QuerySet[Revision],
    *,
    before: UUID | None = None,
    limit: int | None = None,
) -> Generator[AuditEvent]:
    """Keyset pagination across both sources. Bound both queries for pages and
    stream both in chunks for CSV. Only a row in this view can serve as a cursor."""
    if before:
        at: datetime | None = events.filter(pk=before).values_list("occurred_at", flat=True).first()
        if at is None:
            at = changes.filter(pk=before).values_list("created_at", flat=True).first()
        if at:
            events = events.filter(Q(occurred_at__lt=at) | Q(occurred_at=at, pk__lt=before))
            changes = changes.filter(Q(created_at__lt=at) | Q(created_at=at, pk__lt=before))
    events = events.order_by("-occurred_at", "-pk")
    changes = changes.order_by("-created_at", "-pk")
    if limit is not None:
        events = events[:limit]
        changes = changes[:limit]
    with cursors.rows(events, 500) as recorded, cursors.rows(changes, 500) as revisions:
        ordered = merge(
            recorded,
            map(project, revisions),
            key=lambda e: (e.occurred_at, e.pk),
            reverse=True,
        )
        yield from islice(ordered, limit)

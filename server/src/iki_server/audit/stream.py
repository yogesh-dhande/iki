"""Commit revision receipts in the transaction that writes the history (ADR 0025)."""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from iki_server.audit import log
from iki_server.audit.models import Pending
from iki_server.entities.models import Revision


def _pending(row: Revision, project_id: UUID | None) -> Pending:
    """Capture attribution while the historical migration model is still available."""
    agent = row.agent if getattr(row, "agent_id", None) else None
    place = getattr(row, "project_id", None) or project_id
    return Pending(
        id=row.pk,
        receipt={
            "event": "revision." + row.kind,
            "occurred_at": row.created_at.isoformat(),
            "revision_id": str(row.pk),
            "target_type": "entity",
            "target_id": str(row.entity_id),
            "actor_id": str(row.user_id) if row.user_id else None,
            "via": row.via,
            "oauth_client": row.client or None,
            "agent": log.agent_data(agent),
            "project_id": str(place) if place else None,
            "data": {
                "revision": row.number,
                "changed_fields": list(row.changed_fields),
                "reason": row.reason,
            },
        },
    )


def revision(row: Revision, *, using: str, project_id: UUID | None = None) -> None:
    _pending(row, project_id).save(using=using, force_insert=True)


def revisions(rows: Iterable[Revision], *, using: str) -> None:
    Pending.objects.using(using).bulk_create(_pending(row, None) for row in rows)


def insert(cursor: Any, sql: str, params: Any, *, using: str, **context: Any) -> None:  # noqa: ANN401 - SQL parameters
    """One receipt per nonempty INSERT ... SELECT. Even a 10M-row operation queues
    only its count, time range and the digest of its sorted, fixed-width UUIDs."""
    cursor.execute(
        "WITH written AS (" + sql + " RETURNING id, created_at)"  # noqa: S608 - internal INSERT, bound parameters
        " SELECT count(*), encode(sha256(string_agg(uuid_send(id), ''::bytea ORDER BY id)), 'hex'),"
        " min(created_at), max(created_at) FROM written",
        params,
    )
    count, digest, first, last = cursor.fetchone()
    if count:
        pending = Pending()
        pending.receipt = {
            "event": "revision.inserted",
            "receipt_id": str(pending.pk),
            "count": count,
            "revision_ids_sha256": digest,
            "occurred_at": first.isoformat(),
            "through": last.isoformat(),
            **context,
        }
        pending.save(using=using, force_insert=True)

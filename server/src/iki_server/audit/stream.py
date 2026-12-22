"""The commit boundary for revision and migration log messages (ADR 0025)."""

from functools import partial
from typing import Any
from uuid import UUID

from django.db import transaction

from iki_server.audit import log
from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import cursors
from iki_server.entities.models import Revision


def revision(row: Revision, *, using: str, project_id: UUID | None = None) -> None:
    """Snapshot the revision before returning it to its caller. A historical model
    from a plugin migration may predate agent attribution."""
    agent = row.agent if getattr(row, "agent_id", None) else None
    transaction.on_commit(
        partial(
            log.logger.info,
            "revision." + row.kind,
            revision_id=str(row.pk),
            target_type="entity",
            target_id=str(row.entity_id),
            actor_id=str(row.user_id) if row.user_id else None,
            via=row.via,
            oauth_client=row.client or None,
            agent=log.agent_data(agent),
            project_id=str(place)
            if (place := getattr(row, "project_id", None) or project_id)
            else None,
            data={
                "revision": row.number,
                "changed_fields": list(row.changed_fields),
                "reason": row.reason,
            },
        ),
        using=using,
    )


def insert(cursor: Any, sql: str, params: Any, *, using: str, **context: Any) -> None:  # noqa: ANN401 - SQL parameters
    """One receipt per nonempty INSERT ... SELECT, in the same statement. The
    digest covers sorted, fixed-width UUIDs. Only the summary crosses the wire."""
    cursor.execute(
        "WITH written AS (" + sql + " RETURNING id)"  # noqa: S608 - internal INSERT, bound parameters
        " SELECT count(*), encode(sha256(string_agg(uuid_send(id), ''::bytea ORDER BY id)), 'hex')"
        " FROM written",
        params,
    )
    count, digest = cursor.fetchone()
    if count:
        transaction.on_commit(
            partial(
                log.logger.info,
                "revision.inserted",
                count=count,
                revision_ids_sha256=digest,
                **context,
            ),
            using=using,
        )


def migration_events(ids: list[UUID], *, using: str) -> None:
    """Only rows returned by this operation, even if other transactions commit."""

    def emit() -> None:
        rows = AuditEvent.objects.using(using).filter(pk__in=ids).order_by("pk")
        with cursors.rows(rows) as scan:
            for event in scan:
                log._emit(event)

    if ids:
        transaction.on_commit(emit, using=using)

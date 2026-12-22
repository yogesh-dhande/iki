"""Short transactions for a long activity export. Only the ordered keys are pinned."""

from collections.abc import Iterator

from django.core.exceptions import EmptyResultSet
from django.db import connection
from django.db.models import QuerySet, Value

from iki_server.audit import activity
from iki_server.audit.models import ACTIVITY_BATCH, ActivityBatch, AuditEvent
from iki_server.core.snapshots import snapshot
from iki_server.entities.models import RecordExport, Revision


class MissingRowError(Exception):
    """An attempt must reselect the log if even one selected row is missing."""


def pin(made: RecordExport, events: QuerySet[AuditEvent], changes: QuerySet[Revision]) -> int:
    """Number both sources together in the page's order, newest first, within PostgreSQL."""
    selected = (
        events.order_by()
        .values_list("pk", "occurred_at", Value(False))
        .union(changes.order_by().values_list("pk", "created_at", Value(True)), all=True)
    )
    try:
        query, params = selected.query.sql_with_params()
    except EmptyResultSet:
        return 0
    with connection.cursor() as cursor:
        cursor.execute(
            f"""WITH selected(id, stamp, revision) AS ({query}),
                numbered AS (
                    SELECT id,revision,
                           row_number() OVER (ORDER BY stamp DESC,id DESC,revision) - 1 AS pos
                    FROM selected
                )
                INSERT INTO iki_activity_batch (id,export_id,position,events,revisions)
                SELECT public.iki_uuidv7(), %s, pos / %s AS page,
                    COALESCE(array_agg(id ORDER BY pos) FILTER (WHERE NOT revision), '{{}}'),
                    COALESCE(array_agg(id ORDER BY pos) FILTER (WHERE revision), '{{}}')
                FROM numbered GROUP BY page""",  # noqa: S608 - query from the ORM
            [*params, made.pk, ACTIVITY_BATCH],
        )
        return int(cursor.rowcount)


def read(made: RecordExport, pages: int) -> Iterator[AuditEvent]:
    """Read details and current labels for one page, closing its cursors before yielding."""
    for position in range(pages):
        with snapshot():
            page = ActivityBatch.objects.filter(export=made, position=position).first()
            if page is None:
                raise MissingRowError
            events = AuditEvent.objects.select_related("project", "team", "agent", "actor").filter(
                pk__in=page.events
            )
            changes = activity.revisions().filter(pk__in=page.revisions)
            rows = list(activity.history(events, changes))
            if len(rows) != len(page.events) + len(page.revisions):
                raise MissingRowError
        yield from rows

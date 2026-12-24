"""Deliver committed windows to the independent audit stream (ADR 0025)."""

import time
from datetime import timedelta
from uuid import UUID

from django.db import connection, transaction

from iki_server.audit import log, transport
from iki_server.audit.models import AuditEvent, Pending, StreamCursor
from iki_server.core import fence, identity, read_only, recovery_mode, standby_drain
from iki_server.core.ids import uuid7
from iki_server.core.postgresql import clock, cursors

LOCK = "iki.audit.delivery"
HEARTBEAT = timedelta(minutes=1)


def restored(point: UUID) -> None:
    """Under the recovery fence, link the first new seal to the last acknowledged one."""
    with connection.cursor() as sql:
        sql.execute("SELECT iki_restore_audit_window(%s)", [point])


def _seal() -> StreamCursor | None:
    """Persist membership before the first byte. No high-water mark can skip a late commit."""
    with transaction.atomic():
        cursor, _ = StreamCursor.objects.get_or_create(pk=1)
        if cursor.sealed_at:
            return cursor
        members = list(
            Pending.objects.order_by("queued_at", "pk").values_list("pk", flat=True)[
                : transport.WINDOW
            ]
        )
        now = clock.now()
        if (
            not members
            and not cursor.recovery_point
            and cursor.acknowledged_at
            and now - cursor.acknowledged_at < HEARTBEAT
        ):
            return None
        cursor.predecessor = cursor.window_id
        cursor.window_id = uuid7()
        cursor.number += 1
        cursor.members = members
        cursor.sealed_at = now
        cursor.save()
        return cursor


def _write(cursor: StreamCursor, deployment: str) -> None:
    assert cursor.sealed_at  # noqa: S101 - a sealed window
    window = transport.Window(deployment, cursor.number, str(cursor.window_id))
    pending = Pending.objects.filter(pk__in=cursor.members)
    ids = []
    with cursors.rows(pending.filter(receipt__isnull=False), chunk_size=1) as receipts:
        for row in receipts:
            assert row.receipt is not None  # noqa: S101 - filtered above
            transport.emit(row.receipt, window)
            ids.append(row.pk)
    events = (
        AuditEvent.objects.filter(pk__in=pending.filter(receipt__isnull=True).values("pk"))
        .select_related("agent")
        .order_by("pk")
    )
    with cursors.rows(events, chunk_size=1) as records:
        for event in records:
            transport.emit(log.message(event), window)
            ids.append(event.pk)
    if sorted(ids) != sorted(cursor.members):
        raise transport.StreamError("A sealed audit window is missing a committed record.")
    transport.emit(
        {
            "event": transport.CHECKPOINT,
            "occurred_at": cursor.sealed_at.isoformat(),
            "count": len(ids),
            "ids_sha256": transport.digest(ids),
            "predecessor": str(cursor.predecessor) if cursor.predecessor else None,
            "recovery_point": str(cursor.recovery_point) if cursor.recovery_point else None,
        },
        window,
    )


def _acknowledge(cursor: StreamCursor) -> None:
    with transaction.atomic():
        Pending.objects.filter(pk__in=cursor.members).delete()
        cursor.members = []
        cursor.sealed_at = None
        cursor.acknowledged_at = clock.now()
        cursor.recovery_point = None
        cursor.save(update_fields=["members", "sealed_at", "acknowledged_at", "recovery_point"])


def drain(*, through: UUID | None = None) -> int:
    """A single publisher across all tasks pods and migration Jobs.

    The read-only fence stops lab changes, but their evidence must still leave.
    A recovery fence, a deposed source and the final standby drain stop this writer.
    """
    with (
        recovery_mode.background_writes() as (paused, mode),
        fence.background(standby_drain.LOCK),
        fence.try_background(LOCK) as acquired,
    ):
        if not acquired:
            if through:
                raise Busy("The audit stream is busy. Retry the deployment.")
            return 0
        if paused or mode == read_only.DEPOSED_REASON or standby_drain.current() is not None:
            if through and Pending.objects.filter(pk=through).exists():
                raise transport.StreamError("The audit stream is fenced. Retry the deployment.")
            return 0
        delivered = 0
        while cursor := _seal():
            _write(cursor, identity.deployment_id())
            delivered += len(cursor.members)
            _acknowledge(cursor)
            if not through or not Pending.objects.filter(pk=through).exists():
                break
        return delivered


def migrate(event: AuditEvent | None = None) -> None:
    """Publish the deploy marker before schema changes, even without a tasks pod."""
    with connection.cursor() as sql:
        sql.execute("SELECT to_regclass('iki_audit_pending')")
        installed = sql.fetchone()[0] is not None
    if not installed:
        # The outgoing release predates the queue. Before its first schema change,
        # the committed deployment receipt is itself the only available window.
        if event is not None:
            window = transport.Window(identity.deployment_id(), 0, str(event.pk))
            transport.emit(log.message(event), window)
            transport.emit(
                {
                    "event": transport.CHECKPOINT,
                    "count": 1,
                    "ids_sha256": transport.digest([event.pk]),
                    "occurred_at": event.occurred_at.isoformat(),
                },
                window,
            )
        return
    if event is None:
        # Drain through the last visible receipt even on the initial install.
        last = Pending.objects.order_by("-queued_at", "-pk").values_list("pk", flat=True).first()
        if last is None:
            drain()
        elif (
            not recovery_mode.reason()
            and not standby_drain.current()
            and read_only.reason() != read_only.DEPOSED_REASON
        ):
            _publish_through(last)
    else:
        _publish_through(event.pk)


def _publish_through(key: UUID) -> None:
    deadline = time.monotonic() + 60
    while Pending.objects.filter(pk=key).exists():
        try:
            drain(through=key)
        except Busy:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


class Busy(transport.StreamError):
    """A concurrent runner is publishing a window."""

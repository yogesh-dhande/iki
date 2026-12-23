"""The deployment-wide pause for scheduling, maintenance and outside effects."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from asgiref.sync import ThreadSensitiveContext, sync_to_async
from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.utils import timezone

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.core import fence, read_only, standby_drain
from iki_server.core.models import RecoverySession

if TYPE_CHECKING:
    from iki_server.core.recovery_authority import Promotion

LOCK = 0x494B495245434F56
in_async_window: ContextVar[bool] = ContextVar("recovery_window", default=False)


def active() -> RecoverySession | None:
    return RecoverySession.objects.filter(ended_at__isnull=True).first()


def reason() -> str:
    if configured := settings.IKI_RECOVERY_MODE_REASON:
        return str(configured)
    return (
        RecoverySession.objects.filter(ended_at__isnull=True)
        .values_list("reason", flat=True)
        .first()
        or ""
    )


@contextmanager
def window() -> Iterator[str]:
    """Yield the reason for a pause or drain admitted work before the pause begins."""
    with fence.background(LOCK):
        yield reason()


@contextmanager
def background_writes() -> Iterator[tuple[str, str]]:
    """Hold both fences while an admitted operation may write in several transactions."""
    with fence.background(LOCK, read_only.LOCK):
        # Read in a new statement after the locks. It must see any operator's change we
        # waited for, even when the lock acquisition began before that transaction ended.
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT (SELECT reason FROM iki_recovery_session WHERE ended_at IS NULL),"
                " (SELECT CASE WHEN deposed_generation <> ''"
                " AND deposed_generation = COALESCE(NULLIF(%s, ''), deposed_generation)"
                " THEN %s ELSE reason END FROM iki_deployment_mode WHERE id = 1)",
                [read_only.authority_generation(), read_only.DEPOSED_REASON],
            )
            paused, read_only_reason = cursor.fetchone()
        yield str(settings.IKI_RECOVERY_MODE_REASON or paused or ""), read_only_reason or ""


@asynccontextmanager
async def async_window() -> AsyncIterator[str]:
    """Keep a gateway call and its database work on one admitted connection."""
    async with ThreadSensitiveContext():
        state = window()
        entered = False

        def enter() -> str:
            nonlocal entered
            close_old_connections()
            why = state.__enter__()
            entered = True
            return why

        def leave() -> None:
            try:
                if entered:
                    state.__exit__(None, None, None)
            finally:
                close_old_connections()

        marker = in_async_window.set(True)
        try:
            yield await sync_to_async(enter, thread_sensitive=True)()
        finally:
            in_async_window.reset(marker)
            await sync_to_async(leave, thread_sensitive=True)()


@contextmanager
def change(operator: str) -> Iterator[None]:
    with audit.cli(operator=operator), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK])
        standby_drain.lock_control()
        yield


def attribution(operator: str, explanation: str) -> dict[str, str]:
    operator, explanation = operator.strip(), explanation.strip()
    if not operator or len(operator) > 254:
        raise ValueError("Supply the operator's name or deployment identity.")
    if not explanation or len(explanation) > 1000:
        raise ValueError("Supply a reason between 1 and 1000 characters.")
    return {"operator": operator, "reason": explanation}


def enable(
    *,
    operator: str,
    explanation: str,
    restored_at: datetime | None = None,
    promotion: "Promotion | None" = None,
) -> RecoverySession:
    from iki_server.core import recovery_reconcile

    data = attribution(operator, explanation)
    restored = restored_at is not None
    if restored_at is not None and (timezone.is_naive(restored_at) or restored_at > timezone.now()):
        raise ValueError("Supply the restored database point as a past, timezone-aware timestamp.")
    with change(data["operator"]):
        previous = active()
        if previous is not None and (previous.restored or not restored):
            if restored_at is not None and previous.restored_at != restored_at:
                raise ValueError("The active recovery session names a different restore point.")
            if (
                promotion is not None
                and not AuditEvent.objects.filter(
                    action="deployment.recovery_mode_enabled",
                    target_id=str(previous.pk),
                    data__contains=promotion.model_dump(mode="json"),
                ).exists()
            ):
                raise ValueError("The active recovery session records a different promotion.")
            return previous
        if previous is None:
            session = RecoverySession.objects.create(
                reason=data["reason"], restored=restored, restored_at=restored_at
            )
        else:
            previous.restored = True
            previous.restored_at = restored_at
            previous.reason = data["reason"]
            previous.save(update_fields=["restored", "restored_at", "reason"])
            session = previous
        if restored:
            from iki_server.audit import delivery

            # PITR and standby promotion have a recovery session even when there
            # was no pre-upgrade marker. A verified rollback has that marker too.
            verified = AuditEvent.objects.filter(
                action="deployment.rollback_verified",
                data__restorable_at=restored_at.isoformat() if restored_at else "",
            ).first()
            delivery.restored(UUID(verified.data["marker"]) if verified else session.pk)
            recovery_reconcile.capture(session)
        evidence: dict[str, object] = {**data, "restored": restored}
        if promotion is not None:
            evidence.update(promotion.model_dump(mode="json"))
            # A previous drain can have reached this copy even if the source
            # could no longer be reached when the operator made the decision.
            evidence["drain_recorded"] = AuditEvent.objects.filter(
                action="deployment.recovery_mode_enabled",
                target_id=str(session.pk),
                data__restored=False,
            ).exists()
        audit.record("deployment.recovery_mode_enabled", target=session, data=evidence)
        standby_drain.synchronize_modes()
        return session


def disable(*, operator: str, explanation: str, accept: set[UUID] | None = None) -> None:
    from iki_server.core import recovery_reconcile

    data = attribution(operator, explanation)
    with change(data["operator"]):
        session = active()
        if session is None:
            if accept:
                raise ValueError("There is no active recovery session.")
            return
        if session.restored or accept:
            recovery_reconcile.finish(session, accept or set(), data)
        session.ended_at = timezone.now()
        session.save(update_fields=["ended_at"])
        audit.record("deployment.recovery_mode_disabled", target=session, data=data)
        standby_drain.synchronize_modes()

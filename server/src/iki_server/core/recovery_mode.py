"""The deployment-wide pause for scheduling, maintenance and outside effects."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from iki_server.audit import log as audit
from iki_server.core import fence
from iki_server.core.models import RecoverySession

LOCK = 0x494B495245434F56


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
def change() -> Iterator[None]:
    with audit.cli(), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK])
        yield


def attribution(operator: str, explanation: str) -> dict[str, str]:
    operator, explanation = operator.strip(), explanation.strip()
    if not operator or len(operator) > 254:
        raise ValueError("Supply the operator's name or deployment identity.")
    if not explanation or len(explanation) > 1000:
        raise ValueError("Supply a reason between 1 and 1000 characters.")
    return {"operator": operator, "reason": explanation}


def enable(*, operator: str, explanation: str, restored: bool = False) -> RecoverySession:
    data = attribution(operator, explanation)
    with change():
        previous = active()
        if previous is not None and (previous.restored or not restored):
            return previous
        if previous is None:
            session = RecoverySession.objects.create(reason=data["reason"], restored=restored)
        else:
            previous.restored = True
            previous.reason = data["reason"]
            previous.save(update_fields=["restored", "reason"])
            session = previous
        audit.record(
            "deployment.recovery_mode_enabled",
            target=session,
            data={**data, "restored": restored},
        )
        return session


def disable(*, operator: str, explanation: str) -> None:
    data = attribution(operator, explanation)
    with change():
        session = active()
        if session is not None:
            session.ended_at = timezone.now()
            session.save(update_fields=["ended_at"])
            audit.record("deployment.recovery_mode_disabled", target=session, data=data)

"""The deployment-wide write fence, shared by web processes and background writers."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.conf import settings
from django.db import connection, transaction

from iki_server.audit import log as audit
from iki_server.core import fence
from iki_server.core.models import DeploymentMode

# Separate from migration, provisioning, quota and storage locks. PostgreSQL queues an
# exclusive acquisition behind admitted writers and ahead of later shared acquisitions.
LOCK = 0x494B49524F4D4F44


DEPOSED_REASON = "This deployment was replaced by recovery. It is read-only."


def authority_generation() -> str:
    return str((settings.IKI_BACKUP_HEALTH.get("authority") or {}).get("generation", ""))


def reason() -> str:
    row = DeploymentMode.objects.filter(pk=1).values_list("reason", "deposed_generation").first()
    if row and row[1] and row[1] == authority_generation():
        return DEPOSED_REASON
    return row[0] if row else ""


@contextmanager
def write_window() -> Iterator[str]:
    """Yields the refusal reason, or holds the fence until this transaction commits."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock_shared(%s)", [LOCK])
        yield reason()


@contextmanager
def background_window() -> Iterator[str]:
    """A session lock for multi-transaction jobs, including their external side effects."""
    with fence.background(LOCK):
        yield reason()


def set_mode(*, enabled: bool, explanation: str, operator: str) -> bool:
    explanation, operator = explanation.strip(), operator.strip()
    if not explanation or len(explanation) > 1000:
        raise ValueError("Supply a reason between 1 and 1000 characters.")
    if not operator or len(operator) > 254:
        raise ValueError("Supply the operator's name or deployment identity.")
    with audit.cli(), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK])
        previous = (
            DeploymentMode.objects.filter(pk=1).values_list("reason", flat=True).first() or ""
        )
        current = explanation if enabled else ""
        if previous == current:
            return False
        mode, _ = DeploymentMode.objects.update_or_create(pk=1, defaults={"reason": current})
        audit.record(
            "deployment.read_only_enabled" if enabled else "deployment.read_only_disabled",
            target=mode,
            data={"operator": operator, "reason": explanation, "previous_reason": previous},
        )
    return True

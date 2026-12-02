"""The deployment-wide write fence, shared by web processes and background writers."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection, transaction

from iki_server.audit import log as audit
from iki_server.core.models import DeploymentMode

# Separate from migration, provisioning, quota and storage locks. PostgreSQL queues an
# exclusive acquisition behind admitted writers and ahead of later shared acquisitions.
LOCK = 0x494B49524F4D4F44


def reason() -> str:
    return DeploymentMode.objects.filter(pk=1).values_list("reason", flat=True).first() or ""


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
    with connection.cursor() as cursor:
        physical = connection.connection
        reusable = False
        try:
            cursor.execute("SELECT pg_advisory_lock_shared(%s)", [LOCK])
            try:
                yield reason()
            finally:
                cursor.execute("SELECT pg_advisory_unlock_shared(%s)", [LOCK])
                reusable = True
        finally:
            if not reusable:
                # A connection with uncertain lock ownership must not return to the pool.
                if physical is not None:
                    physical.close()
                connection.close()


def set_mode(*, enabled: bool, explanation: str, operator: str) -> bool:
    explanation, operator = explanation.strip(), operator.strip()
    if not explanation or len(explanation) > 1000:
        raise ValueError("Supply a reason between 1 and 1000 characters.")
    if not operator or len(operator) > 254:
        raise ValueError("Supply the operator's name or deployment identity.")
    with audit.cli(), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK])
        previous = reason()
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

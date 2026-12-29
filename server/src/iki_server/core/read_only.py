"""The deployment-wide write fence, shared by web processes and background writers."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import structlog
from django.conf import settings
from django.db import OperationalError, connection, transaction
from psycopg.errors import LockNotAvailable

from iki_server.audit import log as audit
from iki_server.core import fence, standby_drain, worker_leases
from iki_server.core.models import DeploymentMode

# Separate from migration, provisioning, quota and storage locks. PostgreSQL queues an
# exclusive acquisition behind admitted writers and ahead of later shared acquisitions.
LOCK = 0x494B49524F4D4F44


WAIT_MS = 60_000
PROGRESS_SECONDS = 5


class _Pending(str):
    """A transient refusal, distinct from any operator-supplied reason."""


CHANGING = _Pending("Iki is changing read-only mode. Try again in a few seconds.")
DEPOSED_REASON = "This deployment was replaced by recovery. It is read-only."


def authority_generation() -> str:
    return str((settings.IKI_BACKUP_HEALTH.get("authority") or {}).get("generation", ""))


def reason() -> str:
    row = DeploymentMode.objects.filter(pk=1).values_list("reason", "deposed_generation").first()
    generation = authority_generation()
    if row and row[1] and (not generation or row[1] == generation):
        return DEPOSED_REASON
    return row[0] if row else ""


@contextmanager
def write_window() -> Iterator[str]:
    """Yields the refusal reason, or holds the fence until this transaction commits."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock_shared(%s)", [LOCK])
            admitted = cursor.fetchone()[0]
        yield reason() if admitted else CHANGING


@contextmanager
def background_window() -> Iterator[str]:
    """A session lock for multi-transaction jobs, including their external side effects."""
    with fence.background(LOCK, try_last=True) as admitted:
        yield reason() if admitted else CHANGING


def set_mode(
    *, enabled: bool, explanation: str, operator: str, progress: Callable[[str], None] | None = None
) -> bool:
    explanation, operator = explanation.strip(), operator.strip()
    if not explanation or len(explanation) > 1000:
        raise ValueError("Supply a reason between 1 and 1000 characters.")
    if not operator or len(operator) > 254:
        raise ValueError("Supply the operator's name or deployment identity.")
    with audit.cli(operator=operator), transaction.atomic():
        _exclusive(progress)
        standby_drain.lock_control()
        previous = (
            DeploymentMode.objects.filter(pk=1).values_list("reason", flat=True).first() or ""
        )
        current = explanation if enabled else ""
        if previous == current:
            standby_drain.synchronize_modes()
            return False
        _switch(current, explanation, previous, data={"operator": operator}, progress=progress)
        standby_drain.synchronize_modes()
    return True


class AlreadyReadOnlyError(Exception):
    """Read-only mode is on already, for another reason."""


def enter(explanation: str, *, actor: Any, data: dict[str, Any]) -> None:  # noqa: ANN401 - a User
    """Turns read-only mode on for ``explanation``, waiting for the writes already admitted,
    in the caller's transaction: what someone does, such as starting a move (ADR 0380).
    Raises :class:`AlreadyReadOnlyError` if it's on already."""
    _exclusive()
    previous = reason()
    if previous:
        raise AlreadyReadOnlyError(previous)
    _switch(explanation, explanation, previous, actor=actor, data=data)


def leave(explanation: str, *, actor: Any, data: dict[str, Any]) -> bool:  # noqa: ANN401 - a User
    """Turns read-only mode off if it's still on for ``explanation``, in the caller's
    transaction. If an operator changed it since, it stays as they left it: False."""
    _exclusive()
    previous = reason()
    if previous != explanation:
        return False
    _switch("", explanation, previous, actor=actor, data=data)
    return True


class SwitchTimeoutError(ValueError):
    """The admitted writers still hold the fence."""


@contextmanager
def _waiting(progress: Callable[[str], None] | None, limit: int) -> Iterator[None]:
    # Keep one uninterrupted place in the lock queue. Reporting takes no database session.
    done = threading.Event()
    start = time.monotonic()

    def report() -> None:
        while not done.wait(PROGRESS_SECONDS):
            elapsed = int(time.monotonic() - start)
            if progress:
                progress(f"Waiting for writes to finish ({elapsed}s of {limit / 1000:g}s).")
            else:
                structlog.get_logger("iki").info("read_only.waiting", elapsed_seconds=elapsed)

    reporter = threading.Thread(target=report, name="read-only-progress", daemon=True)
    reporter.start()
    try:
        yield
    finally:
        done.set()
        reporter.join()


def _exclusive(progress: Callable[[str], None] | None = None) -> None:
    """Drain admitted writers and hold the fence until the transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [LOCK])
        if cursor.fetchone()[0]:
            return
        cursor.execute("SELECT setting::int FROM pg_settings WHERE name = 'lock_timeout'")
        previous = cursor.fetchone()[0]
        limit = min(previous or WAIT_MS, WAIT_MS)
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [str(limit)])
        try:
            with _waiting(progress, limit):
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK])
        except OperationalError as error:
            if not isinstance(error.__cause__, LockNotAvailable):
                raise
            raise SwitchTimeoutError(
                "Timed out waiting for writes to finish. Try changing read-only mode again."
            ) from None
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [str(previous)])


def _switch(
    current: str,
    explanation: str,
    previous: str,
    *,
    actor: Any = audit.UNSET,  # noqa: ANN401 - a User, or the command line's operator
    data: dict[str, Any],
    progress: Callable[[str], None] | None = None,
) -> None:
    standby_drain.lock_control()
    mode, _ = DeploymentMode.objects.update_or_create(pk=1, defaults={"reason": current})
    worker_leases.synchronize(progress)
    audit.record(
        "deployment.read_only_enabled" if current else "deployment.read_only_disabled",
        actor=actor,
        target=mode,
        data={**data, "reason": explanation, "previous_reason": previous},
    )

"""The deployment-wide write fence, shared by web processes and background writers."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.db import connection, transaction

from iki_server.audit import log as audit
from iki_server.core import fence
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
    with fence.background(LOCK):
        yield reason()


def set_mode(*, enabled: bool, explanation: str, operator: str) -> bool:
    explanation, operator = explanation.strip(), operator.strip()
    if not explanation or len(explanation) > 1000:
        raise ValueError("Supply a reason between 1 and 1000 characters.")
    if not operator or len(operator) > 254:
        raise ValueError("Supply the operator's name or deployment identity.")
    with audit.cli(operator=operator), transaction.atomic():
        previous = _exclusive()
        current = explanation if enabled else ""
        if previous == current:
            return False
        _switch(current, explanation, previous, data={"operator": operator})
    return True


class AlreadyReadOnlyError(Exception):
    """Read-only mode is on already, for another reason."""


def enter(explanation: str, *, actor: Any, data: dict[str, Any]) -> None:  # noqa: ANN401 - a User
    """Turns read-only mode on for ``explanation``, waiting for the writes already admitted,
    in the caller's transaction: what someone does, such as starting a move (ADR 0380).
    Raises :class:`AlreadyReadOnlyError` if it's on already."""
    previous = _exclusive()
    if previous:
        raise AlreadyReadOnlyError(previous)
    _switch(explanation, explanation, previous, actor=actor, data=data)


def leave(explanation: str, *, actor: Any, data: dict[str, Any]) -> bool:  # noqa: ANN401 - a User
    """Turns read-only mode off if it's still on for ``explanation``, in the caller's
    transaction. If an operator changed it since, it stays as they left it: False."""
    previous = _exclusive()
    if previous != explanation:
        return False
    _switch("", explanation, previous, actor=actor, data=data)
    return True


def _exclusive() -> str:
    """Waits for every admitted write, holds the fence until this transaction ends, and
    gives the current reason."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK])
    return reason()


def _switch(
    current: str,
    explanation: str,
    previous: str,
    *,
    actor: Any = audit.UNSET,  # noqa: ANN401 - a User, or the command line's operator
    data: dict[str, Any],
) -> None:
    mode, _ = DeploymentMode.objects.update_or_create(pk=1, defaults={"reason": current})
    audit.record(
        "deployment.read_only_enabled" if current else "deployment.read_only_disabled",
        actor=actor,
        target=mode,
        data={**data, "reason": explanation, "previous_reason": previous},
    )

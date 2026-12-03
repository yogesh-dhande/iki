"""Execution timestamps reported by the worker holding the attempt's lease."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from django.utils import timezone

if TYPE_CHECKING:
    from iki_server.runs.models import Job

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
CLOCK_TOLERANCE = timedelta(seconds=5)
MAX_MICROS = 253370764799999999  # last microsecond of year 9998


@dataclass(frozen=True)
class Span:
    start_us: int
    end_us: int | None
    exit_code: int | None


def note(job: "Job", span: Span | None) -> None:
    """Keep consistent timestamps. Missing or invalid telemetry leaves a visible gap."""
    if span is None or job.started_at is None:
        return
    start = EPOCH + timedelta(microseconds=span.start_us)
    end = None if span.end_us is None else EPOCH + timedelta(microseconds=span.end_us)
    lower = job.started_at - CLOCK_TOLERANCE
    upper = timezone.now() + CLOCK_TOLERANCE
    if not lower <= start <= upper or (end is not None and not start <= end <= upper):
        return
    if job.usage_started_at not in (None, start) or job.usage_ended_at is not None:
        return
    job.usage_started_at = start
    job.usage_ended_at = end
    job.usage_exit_code = span.exit_code if end is not None else None
    job.save(update_fields=["usage_started_at", "usage_ended_at", "usage_exit_code"])

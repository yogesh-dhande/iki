"""Project independently allocated attempts onto the usage journal."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from uuid import UUID, uuid5

from django.db import close_old_connections, transaction
from django.db.models import F, Q
from django.utils import timezone
from opentelemetry import metrics
from opentelemetry.metrics import CallbackOptions, Observation

from iki_server.core.models import UsageJournal
from iki_server.runs.models import Job, JobState, Launch, SlurmJob, UsagePendingAttempt
from iki_server.usage import journal

BATCH_SIZE = 250
RECHECK_AFTER = timedelta(minutes=10)
ZERO_ALLOCATION = {"cpu": 0, "memory": 0, "gpu_count": 0}


def _stamp(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value is not None else None


def _amounts(value: object, *, optional: bool = False) -> tuple[int, int, int] | None:
    if not isinstance(value, dict):
        return None
    quantities = [value.get(key) for key in ("cpu", "memory", "gpu_count")]
    if optional:
        quantities = [0 if amount is None else amount for amount in quantities]
    cpu, memory, gpus = quantities
    if type(cpu) not in (int, float) or type(memory) is not int or type(gpus) is not int:
        return None
    try:
        millis = int((Decimal(str(cpu)) * 1000).to_integral_value(rounding=ROUND_CEILING))
    except (InvalidOperation, OverflowError, ValueError):
        return None
    if not (
        0 <= millis <= journal.MAX_COUNT
        and 0 <= memory <= journal.MAX_BYTES
        and 0 <= gpus <= journal.MAX_COUNT
    ):
        return None
    return millis, memory, gpus


def _reason(job: Job, launch: Launch | None, placement: SlurmJob | None) -> str:
    if placement is not None:
        if placement.state in {"NODE_FAIL", "BOOT_FAIL"}:
            return "node_loss"
        if placement.state == "PREEMPTED":
            return "preemption"
        if placement.state in {"OUT_OF_MEMORY", "TIMEOUT"}:
            return "resource_limit"
        exit_code = placement.exit_code.partition(":")[0]
        if placement.state == "FAILED" and exit_code.isdigit() and int(exit_code) > 0:
            return "user_exit"
    # A later event on a persistent machine must not reclassify an earlier job.
    if (
        launch is not None
        and launch.ended_at is not None
        and job.finished_at is not None
        and launch.ended_at <= job.finished_at
        and job.state == JobState.INTERRUPTED
    ):
        if launch.ended_reason in {"reclaimed", "preemption"}:
            return "preemption"
        if launch.ended_reason == "node_loss":
            return "node_loss"
    if job.state == JobState.TIMED_OUT:
        return "resource_limit"
    if job.usage_exit_code not in (None, 0) and job.state == JobState.FAILED:
        return "user_exit"
    return "unknown"


def observation(job: Job, deployment: UUID) -> dict[str, object] | None:
    """A fact or None when an allocation's evidence is incomplete."""
    start, end = job.usage_started_at, job.usage_ended_at
    worker = job.worker
    launch = worker.launch if worker is not None else None
    placement: SlurmJob | None = getattr(job, "slurm", None)
    ownership = (
        "managed" if launch is not None or job.tier in {"container", "vm"} else "self_hosted"
    )
    pool = job.tier
    if placement is not None:
        # Placement comes from the deployment's registered Slurm cluster and its template.
        ownership = "self_hosted"
        pool = f"slurm:{placement.cluster}:{job.template}"
        start, end = placement.started_at, placement.ended_at
        allocated = (placement.usage or {}).get("alloc")
        reserved = _amounts(
            {**allocated, "gpu_count": allocated.get("gpu_count") or 0}
            if isinstance(allocated, dict)
            else None
        )
    elif launch is not None:
        pool = f"{launch.provisioner}:{launch.template}"
        reserved = _amounts(launch.usage_allocation)
    elif worker is not None:
        ownership = "self_hosted"
        pool = f"registered:{job.tier}:{worker.registration_id}"
        reserved = _amounts(job.resources, optional=True)
    else:
        reserved = _amounts(ZERO_ALLOCATION)

    outcomes: dict[str, str] = {
        JobState.SUCCEEDED: "succeeded",
        JobState.PARKED: "succeeded",
        JobState.CANCELLED: "cancelled",
    }
    outcome = outcomes.get(job.state, "failed")
    never_started = (worker is None and job.started_at is None and outcome != "succeeded") or (
        placement is not None
        and start is None
        and outcome != "succeeded"
        and (placement.usage or {}).get("elapsed") == 0
    )
    if never_started:
        start, end, reserved = None, None, (0, 0, 0)
    elif (
        start is None
        or end is None
        or end < start
        or reserved is None
        or not 2000 <= start.year <= end.year <= 9998
        or (ownership == "managed" and reserved[0] == reserved[2] == 0)
    ):
        return None

    previous = None
    if job.attempt > 1 and job.resumes_id is None:
        previous = (
            Job.objects.filter(run_id=job.run_id, attempt=job.attempt - 1)
            .values_list("id", flat=True)
            .first()
        )
        if previous is None:
            return None
    cpu, memory, gpus = reserved
    return {
        "kind": "attempt",
        "id": str(job.pk),
        "run_id": str(job.run_id),
        "retry_of": str(previous) if previous is not None else None,
        "pool_id": str(uuid5(deployment, pool)),
        "pool": ownership,
        "cpu_millis": cpu,
        "memory_bytes": memory,
        "gpus": gpus,
        "start": _stamp(start),
        "end": _stamp(end),
        "outcome": outcome,
        "failure_reason": _reason(job, launch, placement) if outcome == "failed" else None,
    }


@transaction.atomic
def collect() -> int:
    """Publish ready facts and retain the gaps for later reconciliation."""
    now = timezone.now()
    deployment = UsageJournal.objects.values_list("deployment_id", flat=True).get(pk=1)
    pending = list(
        UsagePendingAttempt.objects.filter(
            Q(checked_at__isnull=True) | Q(checked_at__lt=now - RECHECK_AFTER)
        )
        .select_related("job__worker__launch", "job__slurm")
        .order_by(F("checked_at").asc(nulls_first=True), "job_id")
        .select_for_update(skip_locked=True, of=("self",))[:BATCH_SIZE]
    )
    records = []
    resolved = []
    missing = []
    for item in pending:
        if item.job.packed_into_id is not None:
            resolved.append(item.pk)
            continue
        fact = observation(item.job, deployment)
        if fact is None:
            missing.append(item.pk)
        else:
            records.append(fact)
            resolved.append(item.pk)

    changed = journal.append(records)
    UsagePendingAttempt.objects.filter(pk__in=resolved).delete()
    UsagePendingAttempt.objects.filter(pk__in=missing).update(checked_at=now)
    return changed


def _observations(_options: CallbackOptions) -> Iterable[Observation]:
    close_old_connections()
    try:
        yield Observation(UsagePendingAttempt.objects.filter(checked_at__isnull=False).count())
    finally:
        close_old_connections()


def observe() -> None:
    metrics.get_meter("iki.usage").create_observable_gauge(
        "iki.usage.unresolved_attempts", callbacks=[_observations]
    )

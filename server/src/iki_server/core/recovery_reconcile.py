"""Inventory, evidence and replay decisions for an isolated database restore."""

from collections.abc import Generator
from contextlib import closing
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db.models import QuerySet
from django.tasks.base import TaskResultStatus
from django.utils import timezone

from iki_server.audit import log as audit
from iki_server.core import recovery_mode
from iki_server.core.models import RecoveryItem, RecoveryKind, RecoveryOutcome, RecoverySession
from iki_server.core.postgresql import cursors
from iki_server.core.recovery_receipts import Receipt, Unreadable, since
from iki_server.notifications.models import Notification
from iki_server.runs import endings
from iki_server.runs.models import (
    FINISHED,
    HELD,
    SETUP_FINISHED,
    ActionRun,
    ApiCall,
    FiringState,
    Job,
    JobState,
    ParkOutcome,
    ProjectTrigger,
    RunPark,
    RunStatus,
    SetupBuild,
    SetupState,
    TriggerFiring,
    WorkflowRun,
    WorkflowStatus,
)
from iki_server.tasks.models import TaskRecord
from iki_server.webhooks.models import Delivery, DeliveryStatus

JOB_CANDIDATES = (JobState.AWAITING_APPROVAL, JobState.QUEUED, *HELD)
EMAIL_TASK = "iki_server.notifications.tasks.send_email"


def _candidates(session: RecoverySession) -> Generator[RecoveryItem]:
    jobs = Job.objects.filter(state__in=JOB_CANDIDATES, packed_into__isnull=True)
    with cursors.rows(jobs.values_list("pk", "run__hrid")) as job_rows:
        for pk, hrid in job_rows:
            yield RecoveryItem(session=session, kind=RecoveryKind.JOB, object_id=pk, reference=hrid)

    deliveries = Delivery.objects.filter(status=DeliveryStatus.PENDING)
    with cursors.rows(deliveries.values_list("pk", "message_id")) as delivery_rows:
        for pk, message in delivery_rows:
            yield RecoveryItem(
                session=session, kind=RecoveryKind.WEBHOOK, object_id=pk, reference=message
            )

    email_tasks = TaskRecord.objects.filter(
        task_path=EMAIL_TASK, status__in=(TaskResultStatus.READY, TaskResultStatus.RUNNING)
    )
    with cursors.rows(email_tasks.values_list("args")) as task_rows:
        queued_emails = {notification for (notification,) in task_rows}
    emails = Notification.objects.filter(pk__in=queued_emails, emailed_at__isnull=True)
    with cursors.rows(emails.values_list("pk", flat=True)) as email_ids:
        for pk in email_ids:
            yield RecoveryItem(session=session, kind=RecoveryKind.EMAIL, object_id=pk)

    parks = RunPark.objects.filter(ended_at__isnull=True)
    with cursors.rows(parks.values_list("pk", "job_id", "external_id")) as park_rows:
        for pk, job, reference in park_rows:
            yield RecoveryItem(
                session=session,
                kind=RecoveryKind.OUTSIDE_JOB,
                object_id=pk,
                reference=reference,
                job_id=job,
            )

    # Restored scheduling and fan-out records can otherwise recreate jobs with
    # entirely new IDs, after their original workers already acted.
    with cursors.rows(
        SetupBuild.objects.exclude(state__in=SETUP_FINISHED).values_list("pk", "hrid")
    ) as build_rows:
        for pk, hrid in build_rows:
            yield RecoveryItem(
                session=session, kind=RecoveryKind.SETUP, object_id=pk, reference=hrid
            )
    with cursors.rows(
        WorkflowRun.objects.filter(status=WorkflowStatus.RUNNING).values_list("pk", "hrid")
    ) as workflow_rows:
        for pk, hrid in workflow_rows:
            yield RecoveryItem(
                session=session, kind=RecoveryKind.WORKFLOW, object_id=pk, reference=hrid
            )
    with cursors.rows(
        TriggerFiring.objects.filter(state=FiringState.PENDING).values_list(
            "pk", "trigger__trigger"
        )
    ) as firing_rows:
        for pk, trigger in firing_rows:
            yield RecoveryItem(
                session=session, kind=RecoveryKind.FIRING, object_id=pk, reference=trigger
            )
    due = ProjectTrigger.objects.filter(enabled=True, next_run_at__lte=timezone.now())
    with cursors.rows(due.values_list("pk", "next_run_at")) as trigger_rows:
        for pk, at in trigger_rows:
            assert at is not None  # noqa: S101 - constrained by the query
            yield RecoveryItem(
                session=session, kind=RecoveryKind.SCHEDULE, object_id=pk, reference=at.isoformat()
            )


def capture(session: RecoverySession) -> None:
    # The copy inherits the attempts for reconciliation, never the source workers' rights.
    Job.objects.filter(state__in=HELD, lease_token__isnull=False).update(
        lease_token=None, lease_expires_at=None
    )
    SetupBuild.objects.filter(lease_token__isnull=False).update(
        lease_token=None, lease_expires_at=None
    )
    # Capture before exposing the restore, so queued work created during recovery
    # does not need evidence about a time before it existed.
    batch = []
    with closing(_candidates(session)) as candidates:
        for item in candidates:
            batch.append(item)
            if len(batch) == 500:
                RecoveryItem.objects.bulk_create(batch, ignore_conflicts=True)
                batch = []
    RecoveryItem.objects.bulk_create(batch, ignore_conflicts=True)


def _record(
    item: RecoveryItem,
    outcome: RecoveryOutcome,
    evidence: str,
    data: dict[str, str],
    observed_at: datetime | None = None,
) -> None:
    if item.outcome == outcome:
        return
    item.outcome = outcome
    item.evidence = evidence
    item.observed_at = observed_at
    item.settled_at = timezone.now()
    item.save(update_fields=["outcome", "evidence", "observed_at", "settled_at"])
    audit.record(
        "deployment.recovery_item_settled",
        target=item,
        data={
            **data,
            "session": str(item.session_id),
            "kind": item.kind,
            "object": str(item.object_id),
            "reference": item.reference,
            "outcome": outcome,
            "evidence": evidence,
        },
    )


def _active_restore() -> RecoverySession:
    session = recovery_mode.active()
    if session is None or session.restored_at is None:
        raise ValueError("There is no restored deployment in recovery mode.")
    return session


def _known(receipt: Receipt) -> bool:
    """Does this database already know what the receipt says?"""
    match receipt.kind:
        case RecoveryKind.JOB:
            return (
                Job.objects.filter(pk=receipt.object_id).exclude(state__in=JOB_CANDIDATES).exists()
            )
        case RecoveryKind.WEBHOOK:
            return Delivery.objects.filter(
                pk=receipt.object_id, status=DeliveryStatus.SUCCEEDED
            ).exists()
        case RecoveryKind.EMAIL:
            return Notification.objects.filter(
                pk=receipt.object_id, emailed_at__isnull=False
            ).exists()
        case RecoveryKind.OUTSIDE_JOB:
            return RunPark.objects.filter(pk=receipt.object_id, ended_at__isnull=False).exists()
        case RecoveryKind.OUTSIDE_WRITE:
            return ApiCall.objects.filter(
                recovery_id=receipt.object_id, status__gte=200, status__lt=300
            ).exists()
        case _:
            return False


def reconcile(*, operator: str, explanation: str) -> None:
    data = recovery_mode.attribution(operator, explanation)
    session = _active_restore()
    assert session.restored_at is not None  # noqa: S101 - checked above
    # Fetch the receipt inventory before taking the exclusive database lock.
    # A failed read must leave the session active and the scan incomplete.
    receipts: dict[tuple[RecoveryKind, UUID], Receipt] = {}
    unreadable: list[str] = []
    involved = set(session.items.values_list("object_id", flat=True))
    for receipt in since(session.restored_at, involved):
        if isinstance(receipt, Unreadable):
            unreadable.append(receipt.key)
            continue
        key = (receipt.kind, receipt.object_id)
        if receipt.result == "done" or key not in receipts:
            receipts[key] = receipt
    with recovery_mode.change(data["operator"]):
        if _active_restore().pk != session.pk:
            raise ValueError("The active recovery session changed. Run reconciliation again.")
        for receipt in receipts.values():
            if _known(receipt):
                continue
            item, _ = session.items.get_or_create(
                kind=receipt.kind,
                object_id=receipt.object_id,
                defaults={"reference": receipt.reference, "job_id": receipt.job_id},
            )
            if receipt.result == "done":
                _record(
                    item,
                    RecoveryOutcome.DONE,
                    "retained outside acknowledgement",
                    data,
                    receipt.observed_at,
                )
        # A receipt it can't read may say an effect happened. Each is an item, named by its
        # key, which the operator settles or accepts by its ID before work resumes.
        for stored in unreadable:
            session.items.get_or_create(
                kind=RecoveryKind.RECEIPT,
                object_id=_unreadable_id(stored),
                defaults={"reference": stored[:254]},
            )
        session.evidence_checked_at = timezone.now()
        session.save(update_fields=["evidence_checked_at"])
        audit.record(
            "deployment.recovery_evidence_checked",
            target=session,
            data={
                **data,
                "receipts": len(receipts),
                "unreadable": len(unreadable),
                "unresolved": _unresolved(session).count(),
            },
        )


def _unreadable_id(key: str) -> UUID:
    """The one item an unreadable receipt is, however often reconciliation finds it."""
    return uuid5(NAMESPACE_URL, "iki:recovery-receipt:" + key)


def settle(
    item_id: UUID,
    outcome: RecoveryOutcome,
    *,
    operator: str,
    explanation: str,
    evidence: str,
) -> None:
    if outcome not in (RecoveryOutcome.DONE, RecoveryOutcome.NOT_DONE):
        raise ValueError("Settle each item as done or not_done.")
    data = recovery_mode.attribution(operator, explanation)
    evidence = evidence.strip()
    if not evidence or len(evidence) > 254:
        raise ValueError("Supply an evidence reference of at most 254 characters.")
    with recovery_mode.change(data["operator"]):
        item = _active_restore().items.filter(pk=item_id).first()
        if item is None:
            raise ValueError(f"No recovery item {item_id}.")
        if item.outcome == RecoveryOutcome.DONE and outcome != RecoveryOutcome.DONE:
            raise ValueError("This item has positive evidence. It cannot be approved for replay.")
        _record(item, outcome, evidence, data)


def _unresolved(session: RecoverySession) -> QuerySet[RecoveryItem]:
    return session.items.filter(outcome=RecoveryOutcome.UNRESOLVED)


def finish(session: RecoverySession, accept: set[UUID], data: dict[str, str]) -> None:
    if session.evidence_checked_at is None:
        raise ValueError("Check for outside evidence with recovery_mode reconcile before resuming.")
    pending = list(_unresolved(session).order_by("pk"))
    if {item.pk for item in pending} != accept:
        raise ValueError(
            "Unresolved items must be settled or explicitly accepted as a set: "
            + ", ".join(str(item.pk) for item in pending)
        )
    for item in pending:
        _record(item, RecoveryOutcome.ACCEPTED, "operator accepted the unresolved item", data)
    blocked_jobs = set(
        session.items.filter(
            kind=RecoveryKind.OUTSIDE_WRITE,
            outcome__in=(RecoveryOutcome.DONE, RecoveryOutcome.ACCEPTED),
        )
        .exclude(job_id=None)
        .values_list("job_id", flat=True)
    )
    blocked_workflows = set(
        session.items.filter(kind=RecoveryKind.WORKFLOW)
        .exclude(outcome=RecoveryOutcome.NOT_DONE)
        .values_list("object_id", flat=True)
    )
    with cursors.rows(session.items.order_by("kind", "pk")) as scan:
        for item in scan:
            _apply(item, blocked_jobs, blocked_workflows, data)


def _apply(
    item: RecoveryItem,
    blocked_jobs: set[UUID | None],
    blocked_workflows: set[UUID],
    data: dict[str, str],
) -> None:
    now = timezone.now()
    allowed = item.outcome == RecoveryOutcome.NOT_DONE
    if item.kind == RecoveryKind.JOB:
        if allowed and (
            item.object_id in blocked_jobs
            or Job.objects.filter(
                pk=item.object_id, run__workflow_id__in=blocked_workflows
            ).exists()
        ):
            audit.record("deployment.recovery_replay_held", target=item, data=data)
            allowed = False
        _job(item, allowed, now)
    elif item.kind == RecoveryKind.WEBHOOK and not allowed:
        deliveries = Delivery.objects.filter(pk=item.object_id, status=DeliveryStatus.PENDING)
        deliveries.update(
            status=(
                DeliveryStatus.SUCCEEDED
                if item.outcome == RecoveryOutcome.DONE
                else DeliveryStatus.FAILED
            ),
            finished_at=now,
        )
    elif item.kind == RecoveryKind.EMAIL and item.outcome == RecoveryOutcome.DONE:
        Notification.objects.filter(pk=item.object_id, emailed_at__isnull=True).update(
            emailed_at=item.observed_at or now
        )
    elif item.kind == RecoveryKind.OUTSIDE_JOB and not allowed:
        park = RunPark.objects.filter(pk=item.object_id, ended_at__isnull=True).first()
        if park is not None:
            park.ended_at = now
            park.outcome = (
                ParkOutcome.DONE if item.outcome == RecoveryOutcome.DONE else ParkOutcome.ENDED
            )
            park.message = "Settled during deployment recovery."
            park.save(update_fields=["ended_at", "outcome", "message"])
            _hold_runs([park.run_id], item, now)

    elif item.kind == RecoveryKind.SETUP:
        builds = SetupBuild.objects.filter(pk=item.object_id).exclude(state__in=SETUP_FINISHED)
        if allowed:
            builds.filter(state__in=[SetupState.RUNNING, SetupState.SNAPSHOTTING]).update(
                state=SetupState.QUEUED,
                worker=None,
                lease_token=None,
                lease_expires_at=None,
                started_at=None,
            )
        else:
            builds.update(
                state=SetupState.FAILED,
                lease_token=None,
                lease_expires_at=None,
                finished_at=now,
                error=_held(item),
            )
    elif item.kind == RecoveryKind.WORKFLOW and not allowed:
        workflow = (
            WorkflowRun.objects.select_for_update()
            .filter(pk=item.object_id, status=WorkflowStatus.RUNNING)
            .first()
        )
        if workflow:
            workflow.status, workflow.finished_at, workflow.error = (
                WorkflowStatus.FAILED,
                now,
                _held(item),
            )
            workflow.save(update_fields=["status", "finished_at", "error"])
            endings.disposition(workflow)
    elif item.kind == RecoveryKind.FIRING and not allowed:
        TriggerFiring.objects.filter(pk=item.object_id, state=FiringState.PENDING).update(
            state=FiringState.SKIPPED,
            fired_at=now,
            error=_held(item),
        )
    elif item.kind == RecoveryKind.SCHEDULE and not allowed:
        _skip_due_schedule(item, now)


def _skip_due_schedule(item: RecoveryItem, now: datetime) -> None:
    from iki_server.runs import triggers

    row = (
        ProjectTrigger.objects.select_for_update()
        .filter(pk=item.object_id, enabled=True, next_run_at=item.reference)
        .first()
    )
    if row is not None:
        spec = triggers.trigger(row.trigger)
        row.next_run_at = triggers.next_run(spec, now) if spec and spec.scheduled else None
        row.save(update_fields=["next_run_at"])


def _job(item: RecoveryItem, allowed: bool, now: datetime) -> None:
    leader = Job.objects.filter(pk=item.object_id, state__in=JOB_CANDIDATES).first()
    if leader is None:
        return
    jobs = Job.objects.filter(pk__in=[leader.pk, *leader.packed.values_list("pk", flat=True)])
    if allowed:
        if leader.state in HELD:
            runs = list(jobs.values_list("run_id", flat=True))
            jobs.update(
                state=JobState.QUEUED,
                worker=None,
                lease_token=None,
                lease_expires_at=None,
                packed_into=None,
                started_at=None,
            )
            ActionRun.objects.filter(pk__in=runs).exclude(status__in=FINISHED).update(
                status=RunStatus.QUEUED
            )
    else:
        runs = list(jobs.values_list("run_id", flat=True))
        jobs.update(
            state=JobState.REJECTED,
            lease_token=None,
            lease_expires_at=None,
            finished_at=now,
            error=_held(item),
        )
        _hold_runs(runs, item, now)


def _held(item: RecoveryItem) -> dict[str, str]:
    return {
        "code": "recovery_replay_held",
        "message": "Recovery held this work from replay. See the deployment recovery audit.",
        "recovery_item": str(item.pk),
    }


def _hold_runs(ids: list[UUID], item: RecoveryItem, now: datetime) -> None:
    # These are recovery decisions, not new run endings that should emit another
    # set of deliveries or move a workflow beyond its verified state.
    for run in (
        ActionRun.objects.select_for_update().filter(pk__in=ids).exclude(status__in=FINISHED)
    ):
        run.status, run.finished_at, run.error = RunStatus.REJECTED, now, _held(item)
        run.save(update_fields=["status", "finished_at", "error"])
        endings.disposition(run, run.jobs.order_by("-attempt").first())

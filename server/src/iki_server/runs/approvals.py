"""Costly launches outside the web app need authority from a person (ADR 0050).

One decision covers the non-reused runs of a batch. A launch without a covering
pre-authorisation waits for a person for up to a week. Approval rechecks the
project, permissions, spending limits, and quotas before releasing the jobs.
"""

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.audit.models import Via
from iki_server.entities.values import Invalid
from iki_server.notifications import kinds
from iki_server.notifications.services import notify
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs import (
    budgets,
    catalog,
    endings,
    grants,
    live,
    output_reviews,
    outside,
    preauthorisations,
    queue,
    quotas,
)
from iki_server.runs.models import (
    ActionRun,
    ApprovalState,
    Job,
    JobState,
    ProjectTrigger,
    RunApproval,
    RunStatus,
)
from iki_spec.model import Action, action_from_dict

#: Tiers whose runs an agent can't start by itself.
APPROVAL_TIERS = frozenset({"container", "vm"})
#: How long a request waits for a decision.
EXPIRES_AFTER = timedelta(days=7)

#: The project's trigger launching runs, while it is.
_trigger: ContextVar[ProjectTrigger | None] = ContextVar("iki_approval_trigger", default=None)


@contextlib.contextmanager
def for_trigger(trigger: ProjectTrigger) -> Iterator[None]:
    """Marks runs launched inside as the trigger's: those that wait, wait for it."""
    token = _trigger.set(trigger)
    try:
        yield
    finally:
        _trigger.reset(token)


def launch_evidence() -> dict[str, str]:
    trigger = _trigger.get()
    if trigger is None:
        return {}
    return {"trigger": trigger.trigger, "enablement": str(trigger.enablement_id)}


def in_person(user: User) -> bool:
    """Only a signed-in person deciding in the web app can authorize a launch.

    Later workflow steps restore the original launch context. An OAuth grant,
    including the SDK's, authorizes requests, not an individual spend or transfer.
    """
    return (
        audit.current_via() == Via.WEB
        and audit.current_agent_info() is None
        and permissions.token_limits(user) is None
        and user.is_active
        and not user.is_service_account
    )


def needed(user: User, action: Action) -> bool:
    """Whether a launch needs a pre-authorisation or a decision from a person."""
    return not in_person(user) and (
        action.tier in APPROVAL_TIERS or bool(action.apis) or outside.priced(action)
    )


def ask(
    user: User, action: Action, project: Project, *, runs: int = 1
) -> tuple[RunApproval | None, preauthorisations.Coverage]:
    """The approval a launch's runs wait for, if they need one. Call inside the launch's
    transaction, then :func:`announce` once its runs exist."""
    if not runs or not needed(user, action):
        return None, preauthorisations.Coverage()
    coverage = preauthorisations.cover(user, project, action, runs)
    if coverage.authority:
        return None, coverage
    trigger = _trigger.get()
    approval = RunApproval.objects.create(
        reason=coverage.reason,
        refer_to=coverage.refer_to,
        project=project,
        requested_by=user,
        client=audit.current_oauth_client(),
        agent=audit.current_agent(),
        trigger=trigger,
        enablement=trigger.enablement if trigger else None,
        expires_at=timezone.now() + EXPIRES_AFTER,
    )
    audit.record(
        "run.approval_requested",
        actor=user,
        target=approval,
        project=project,
        data={"action": action.qualified_name, "tier": action.tier, "runs": runs},
    )
    return approval, coverage


def announce(approval: RunApproval, runs: int, label: str, *, path: str) -> None:
    """Tells the person their agent, or their trigger, is asking, with a link to decide."""
    what = f"{runs} runs of {label}" if runs > 1 else f"a run of {label}"
    first = ActionRun.objects.filter(approval=approval).order_by("id").first()
    sending = first is not None and bool(first.spec.get("apis"))
    why = approval.reason or (
        "It sends data to outside APIs, which needs your agreement."
        if sending
        else "It runs on a tier that needs your approval."
    )
    notify(
        [decider(approval)],
        kinds.RUN_APPROVAL_REQUESTED,
        title=f"{asker(approval)} asks to start {what} in {approval.project.name}",
        body=f"{why} Approve or decline it in Iki; it expires in {EXPIRES_AFTER.days} days.",
        path=path,
        project=approval.project,
    )


def asker(approval: RunApproval) -> str:
    """Who asks, as people read it: the trigger, the agent, or the app."""
    if approval.trigger_id is not None:
        from iki_server.runs import triggers

        return f"The trigger “{triggers.label(approval.trigger)}”"  # type: ignore[arg-type]
    return approval.client or "An app"


def _may_decide(user: User, approval: RunApproval) -> None:
    # Tokens can't, whatever their scopes: else an agent could approve its own request.
    if not in_person(user):
        raise PermissionDenied
    if decider(approval).pk != user.pk:
        raise PermissionDenied


def decider(approval: RunApproval) -> User:
    """The person behind the launch, its service account budget or its trigger."""
    if approval.refer_to is not None:
        return approval.refer_to
    if approval.enablement is not None and approval.enablement.actor is not None:
        return approval.enablement.actor
    return approval.requested_by


def _pending(approval: RunApproval) -> RunApproval:
    """The approval, locked, if it still waits for a decision; else raises why not. Call
    inside a transaction, after :func:`_expire_if_due`."""
    locked = RunApproval.objects.select_for_update().get(pk=approval.pk)
    if locked.state != ApprovalState.PENDING:
        raise Refused(f"This request is {locked.get_state_display().lower()} already.")
    return locked


def _expire_if_due(approval: RunApproval) -> None:
    """Expires it if its time is up, in a transaction of its own, so it stays expired."""
    with transaction.atomic():
        locked = RunApproval.objects.select_for_update().get(pk=approval.pk)
        if locked.state == ApprovalState.PENDING and locked.expires_at <= timezone.now():
            _end(locked, ApprovalState.EXPIRED, None)


def _waiting(approval: RunApproval) -> list[ActionRun]:
    # Jobs before their runs, as the queue locks them, so the two never deadlock.
    list(
        Job.objects.select_for_update().filter(
            run__approval=approval, state=JobState.AWAITING_APPROVAL
        )
    )
    return list(
        ActionRun.objects.select_for_update(of=("self",))
        .select_related("project")
        .filter(approval=approval, status=RunStatus.AWAITING_APPROVAL)
        .order_by("id")
    )


def approve(user: User, approval: RunApproval) -> list[ActionRun]:
    """Queues the runs `approval` holds, as the person who asked."""
    from iki_server.runs import services
    from iki_server.runs.services import TIER_PERMISSIONS

    _may_decide(user, approval)
    _expire_if_due(approval)
    with transaction.atomic():
        approval = _pending(approval)
        runs = _waiting(approval)
        if runs:
            grants.require(runs[0])
        for run in runs:
            if not permissions.can(user, TIER_PERMISSIONS[run.tier], run.project):
                raise PermissionDenied
            if run.project.archived_at is not None:
                raise Refused(f"{run.project.name} is archived, so nothing new can run in it.")
        now = timezone.now()
        # What was asked for is what's approved: runs whose plugin has moved on since end,
        # as a workflow's step does (ADR 0079's 2026-12-11 amendment).
        changed = (
            services.changed_since(
                runs[0].action,
                runs[0].plugin_sha,
                since="it was asked for",
                then="Launch it again to run it as it is now.",
            )
            if runs
            else None
        )
        if changed:
            _approved(approval, user, runs, now)
            for job in Job.objects.filter(run__in=runs, state=JobState.AWAITING_APPROVAL):
                queue.fail_queued(job, "action_changed", changed)
            return runs
        # Spending may have gone on since it was asked for (ADR 0071).
        action = catalog.action(runs[0].action) if runs else None
        if action is not None:
            budgets.check_launch(runs[0].project, action, len(runs))
        launched = action_from_dict(runs[0].spec) if runs else None
        # The project may have changed its review choices while these runs were held.
        if launched is not None and runs[0].reproduces_id is None:
            output_reviews.check(runs[0].project, launched.creates)
        # What they send to outside APIs: still approved there, and agreed to by approving.
        if launched is not None and launched.apis:
            outside.check_approved(runs[0].project, launched)
            agreed = outside.record_consent(
                user,
                runs[0].project,
                launched.qualified_name,
                outside.statements(launched),
                via=Via.WEB,
                client=approval.client,
                agent=approval.agent,
            )
            ActionRun.objects.filter(pk__in=[r.pk for r in runs]).update(consent=agreed)
        for run in runs:
            quotas.check_queued(run.project, run.tier)
            run.status = RunStatus.QUEUED
            run.save(update_fields=["status"])
        Job.objects.filter(run__in=runs, state=JobState.AWAITING_APPROVAL).update(
            state=JobState.QUEUED, queued_at=now
        )
        _approved(approval, user, runs, now)
    for tier in {r.tier for r in runs}:
        queue.notify(tier)
    for run in runs:
        live.changed(run.pk, run.batch_id)
    return runs


def _approved(approval: RunApproval, user: User, runs: list[ActionRun], now: datetime) -> None:
    approval.state = ApprovalState.APPROVED
    approval.decided_by = user
    approval.decided_at = now
    approval.save(update_fields=["state", "decided_by", "decided_at"])
    audit.record(
        "run.approved",
        actor=user,
        target=approval,
        project=approval.project,
        data={"runs": [r.hrid for r in runs]},
    )


def decline(user: User, approval: RunApproval, *, note: str) -> list[ActionRun]:
    """Ends the runs `approval` holds, unstarted, recording why."""
    _may_decide(user, approval)
    note = note.strip()
    if not note:
        raise Invalid({"note": ["Say why it's declined."]})
    _expire_if_due(approval)
    with transaction.atomic():
        approval = _pending(approval)
        return _end(approval, ApprovalState.DECLINED, user, note=note)


def _end(
    approval: RunApproval, state: ApprovalState, user: User | None, *, note: str = ""
) -> list[ActionRun]:
    """Declines or expires `approval`, ending its waiting runs. Call inside a transaction,
    with it locked."""
    runs = _waiting(approval)
    now = timezone.now()
    Job.objects.filter(run__in=runs, state=JobState.AWAITING_APPROVAL).update(
        state=JobState.CANCELLED, finished_at=now
    )
    ActionRun.objects.filter(pk__in=[r.pk for r in runs]).update(
        status=RunStatus.DECLINED, finished_at=now
    )
    approval.state = state
    approval.decided_by = user
    approval.decided_at = now
    approval.note = note.strip()
    approval.save(update_fields=["state", "decided_by", "decided_at", "note"])
    data: dict[str, Any] = {"runs": [r.hrid for r in runs]}
    if note.strip():
        data["note"] = note.strip()
    audit.record(
        "run.declined" if state == ApprovalState.DECLINED else "run.approval_expired",
        actor=user,
        target=approval,
        project=approval.project,
        data=data,
    )
    jobs = {job.run_id: job for job in Job.objects.filter(run__in=runs)}
    for run in runs:
        run.status, run.finished_at = RunStatus.DECLINED, now
        endings.ended(run, jobs.get(run.pk))
        transaction.on_commit(partial(live.changed, run.pk, run.batch_id))
    return runs


def settle(approval: RunApproval, by: User | None) -> None:
    """After a run it holds was cancelled: with none left waiting, nothing is left to
    decide. Call inside the cancelling transaction. ``by`` is None when Iki cancelled them."""
    if approval.state != ApprovalState.PENDING:
        return
    if ActionRun.objects.filter(approval=approval, status=RunStatus.AWAITING_APPROVAL).exists():
        return
    approval.state = ApprovalState.DECLINED
    approval.decided_by = by
    approval.decided_at = timezone.now()
    approval.note = "Its runs were cancelled."
    approval.save(update_fields=["state", "decided_by", "decided_at", "note"])
    audit.record(
        "run.declined",
        actor=by,
        target=approval,
        project=approval.project,
        data={"automatic": True, "reason": "runs_cancelled"},
    )


def expire() -> int:
    """Expires requests nobody decided in time. The maintenance job runs it."""
    expired = 0
    for pk in RunApproval.objects.filter(
        state=ApprovalState.PENDING, expires_at__lte=timezone.now()
    ).values_list("pk", flat=True):
        with transaction.atomic():
            approval = RunApproval.objects.select_for_update().get(pk=pk)
            if approval.state == ApprovalState.PENDING:
                _end(approval, ApprovalState.EXPIRED, None)
                expired += 1
    return expired

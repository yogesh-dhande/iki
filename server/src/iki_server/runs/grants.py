"""What may still start on an agent's grant (ADR 0072)."""

from collections.abc import Sequence
from uuid import UUID

from iki_server.audit import log as audit
from iki_server.oauth import access
from iki_server.oauth.models import Consent, GrantRestriction
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs.models import ActionRun, WorkflowRun

STOPPED = (
    "The grant for this run was revoked, narrowed or expired. Start a new run with current access."
)


def restrictions(runs: Sequence[ActionRun | WorkflowRun]) -> dict[UUID, GrantRestriction]:
    """First change that stopped each run, in one query for a page."""
    grouped: dict[UUID, list[ActionRun | WorkflowRun]] = {}
    for run in runs:
        if run.agent and run.agent.grant:
            grouped.setdefault(run.agent.grant, []).append(run)
    found: dict[UUID, GrantRestriction] = {}
    if grouped:
        changes = GrantRestriction.objects.filter(grant__in=grouped).select_related("event")
        for change in changes.order_by("at", "id"):
            for run in grouped[change.grant]:
                if change.at >= run.created_at:
                    found.setdefault(run.pk, change)
    return found


def _allowed(grant: UUID, project: Project, permission: permissions.Action) -> bool:
    # Hold through the start decision, never through execution or result recording.
    consent = Consent.objects.select_for_update().filter(grant=grant).first()
    person = access.under(consent) if consent else None
    return person is not None and permissions.can(person, permission, project)


def check_launch(project: Project, permission: permissions.Action) -> None:
    info = audit.current_agent_info()
    if info and info.grant and not _allowed(info.grant, project, permission):
        raise Refused(STOPPED)


def stopped(run: ActionRun | WorkflowRun) -> bool:
    if not run.agent or not run.agent.grant:
        return False
    from iki_server.runs.queue import TIER_ACTIONS

    permission = (
        TIER_ACTIONS[run.tier] if isinstance(run, ActionRun) else permissions.Action.RUN_BACKEND
    )
    return not _allowed(run.agent.grant, run.project, permission) or bool(restrictions([run]))


def require(run: ActionRun | WorkflowRun) -> None:
    if stopped(run):
        raise Refused(STOPPED)

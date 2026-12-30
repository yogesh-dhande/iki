"""Candidate checks for the task runner's independent housekeeping sweeps.

Every guard covers at least the rows its sweep can act on. The sweep rechecks
eligibility and takes its own locks after admission. Time alone can change
backup health, so that check runs every minute.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db.models import Exists, Q
from django.tasks import TaskResultStatus
from django.utils import timezone

from iki_server.core import backup_health
from iki_server.core.models import UsageJournal
from iki_server.files import instrument_collection
from iki_server.files.collection_models import CollectionRule
from iki_server.runs import (
    budgets,
    imports,
    queue,
    scan_waits,
    setups,
    triggers,
    worker_auth,
    workers,
    workflows,
)
from iki_server.runs.models import (
    HELD,
    Budget,
    FiringState,
    ImportPhase,
    Job,
    JobState,
    ProjectTrigger,
    RunImport,
    SetupBuild,
    SetupState,
    TriggerFiring,
    UsagePendingAttempt,
    Worker,
    WorkerAdmission,
    WorkerProof,
    WorkflowRun,
    WorkflowStatus,
)
from iki_server.spreadsheets import services as spreadsheets
from iki_server.spreadsheets.models import ImportState, SpreadsheetImport
from iki_server.tasks.models import TaskRecord
from iki_server.usage import attempts, storage


@dataclass(frozen=True)
class Sweep:
    done: str
    run: Callable[[], int]
    guard: Exists | Q | None = None
    read_allowed: bool = False


def plan(*, schedules: bool, alerts: bool) -> Iterator[Sweep]:
    from iki_server.bundles import exports, moves
    from iki_server.bundles import imports as bundles
    from iki_server.bundles.models import BundleExport, BundleImport, ExportState, Move
    from iki_server.bundles.models import ImportState as BundleState

    now = timezone.now()
    # Queued jobs can lose their last compatible template. Packed attempts
    # share their parent's timeout and have their own lease check.
    yield Sweep(
        "jobs_recovered",
        queue.recover_expired,
        Exists(
            Job.objects.filter(
                Q(lease_expires_at__lt=now)
                | Q(state__in=HELD, packed_into__isnull=True)
                | Q(state=JobState.QUEUED, packed_into__isnull=True)
            )
        ),
    )
    yield Sweep(
        "setups_recovered",
        setups.recover_expired,
        Exists(SetupBuild.objects.filter(state=SetupState.RUNNING)),
    )
    yield Sweep("scan_waits_ended", scan_waits.recover, Exists(scan_waits.waiting()))
    yield Sweep(
        "usage_attempts_published",
        attempts.collect,
        Exists(
            UsagePendingAttempt.objects.filter(
                Q(checked_at__isnull=True) | Q(checked_at__lt=now - attempts.RECHECK_AFTER)
            )
        ),
    )
    yield Sweep("usage_days_published", storage.tick, storage.due(now))
    if schedules:
        yield Sweep(
            "workflows_recovered",
            workflows.recover,
            Exists(WorkflowRun.objects.filter(status=WorkflowStatus.RUNNING)),
        )
        yield Sweep(
            "triggers_scheduled",
            triggers.tick,
            Exists(ProjectTrigger.objects.filter(enabled=True, next_run_at__lte=now)),
        )
        yield Sweep(
            "triggers_recovered",
            triggers.recover,
            Exists(
                TriggerFiring.objects.filter(
                    state=FiringState.PENDING, created_at__lte=now - triggers.RECOVER_AFTER
                )
            ),
        )
        yield Sweep(
            "instrument_collection_quiet",
            instrument_collection.quiet_rules,
            Exists(CollectionRule.objects.filter(started_at__isnull=False)),
        )
        days = settings.IKI_WORKER_QUARANTINE_DAYS
        if days:
            yield Sweep(
                "workers_quarantined",
                workers.quarantine_silent,
                Exists(
                    Worker.objects.filter(
                        admission=WorkerAdmission.APPROVED,
                        revoked_at__isnull=True,
                        last_seen_at__lt=now - timedelta(days=days),
                    ).exclude(key_fingerprint="")
                ),
            )
        yield Sweep(
            "worker_proofs_pruned",
            worker_auth.prune,
            Exists(WorkerProof.objects.filter(expires_at__lt=now)),
        )
    yield Sweep(
        "imports_recovered",
        imports.recover,
        Exists(
            RunImport.objects.exclude(phase=ImportPhase.ENDED).filter(
                updated_at__lt=now - imports.STALLED_AFTER
            )
        ),
    )
    # Outgoing moves keep writes paused until their exports finish.
    yield Sweep(
        "exports_recovered",
        exports.recover,
        Exists(
            BundleExport.objects.filter(
                inspection__isnull=True, state__in=[ExportState.QUEUED, ExportState.WRITING]
            )
        ),
        read_allowed=True,
    )
    yield Sweep(
        "moves_recovered",
        moves.recover,
        Exists(
            Move.objects.filter(
                confirmation__isnull=False, completed_at__isnull=True, abandoned_at__isnull=True
            )
        ),
    )
    yield Sweep(
        "bundles_recovered",
        bundles.recover,
        Exists(BundleImport.objects.filter(state__in=[BundleState.PLANNING, BundleState.APPLYING])),
    )
    yield Sweep(
        "spreadsheet_imports_recovered",
        spreadsheets.recover,
        Exists(
            SpreadsheetImport.objects.filter(
                state__in=[ImportState.READING, ImportState.PREVIEWING, ImportState.COMMITTING]
            )
        ),
    )
    if alerts:
        yield Sweep("budget_alerts_sent", budgets.send_alerts, Exists(Budget.objects.all()))
        yield Sweep("backup_alerts_sent", backup_health.send_alerts)


def candidates(sweeps: list[Sweep]) -> tuple[bool, list[Sweep]]:
    """Read all the guards together with the deployment's storage publication date."""
    guards = {s.done: s.guard for s in sweeps if s.guard is not None}
    expired = TaskRecord.objects.filter(
        status=TaskResultStatus.RUNNING, lease_expires_at__lt=timezone.now()
    )
    due = dict(UsageJournal.objects.values(expired=Exists(expired), **guards).get(pk=1))
    return bool(due["expired"]), [s for s in sweeps if s.guard is None or due[s.done]]

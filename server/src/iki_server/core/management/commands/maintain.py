"""``iki-server maintain``: routine cleanup. The Helm chart runs it as a CronJob.

- Deletes expired sessions (they are already ignored; this keeps the table small).
- Prunes rate-limit windows older than an hour and POST receipts after 24 hours.
- Deletes expired OAuth tokens, codes and device grants.
- Deletes self-registered OAuth apps nobody asked to approve within a week.
- Deletes finished background tasks after a week (failed ones after 30 days).
- Cancels uploads left unfinished for a day, deleting what of them arrived, and fails
  registrations still being read after a day.
- Removes discarded draft files whose grace period has ended.
- Expires requests for runs that agents asked for and nobody approved within a week.
- Deletes runs' artifacts whose retention is over (ADR 0068), every version of them.
- Deletes checkpoints no attempt will resume from (ADR 0069): those of ended runs, and those
  a newer one replaced, in case the task that deletes them didn't.
- Deletes apps' drafts (ADR 0090) once they expire, a day after they're made.
- Deletes exported bundles' archives (ADR 0096) a week after they're written, except in
  projects under a legal hold.
- Deletes the files of many records' exports (ADR 0229) a week after they're written,
  except those of records in projects under a legal hold.
- Discards spreadsheet imports (ADR 0178) nobody committed or touched for a fortnight,
  and the rows their previews kept.
- Notifies project stock managers of catalogue items at or below their reorder threshold.
"""

from typing import Any

import structlog
from django.core.management.base import CommandError
from django.utils import timezone

from iki_server.accounts.models import UserSession
from iki_server.amounts import stock_alerts
from iki_server.audit.commands import ServiceCommand
from iki_server.bundles import exports as bundle_exports
from iki_server.bundles import imports as bundle_imports
from iki_server.core import read_only, recovery_mode, standby_drain
from iki_server.core.models import IdempotencyReceipt
from iki_server.entities import app_drafts, record_exports
from iki_server.files import drafts, scan_recovery
from iki_server.files import services as files
from iki_server.files.cleanup import Cleanup
from iki_server.oauth import maintenance as oauth_maintenance
from iki_server.plugins import purge
from iki_server.runs import approvals, artifacts, checkpoints, queue
from iki_server.spreadsheets import services as spreadsheets
from iki_server.tasks import maintenance as task_maintenance
from iki_server.web import ratelimit
from iki_server.webhooks import maintenance as webhook_maintenance

logger = structlog.get_logger("iki.maintenance")


class Command(ServiceCommand):
    service = "iki-maintain"
    help = (
        "Delete expired sessions, tokens, rate-limit counters, finished tasks and old "
        "webhook deliveries, and cancel abandoned uploads."
    )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        with recovery_mode.window() as paused:
            if paused:
                self.stdout.write("Maintenance is paused during recovery.")
                return
            if standby_drain.current() is None:
                try:
                    self._maintain()
                    return
                except Exception as error:
                    if standby_drain.refusal(error) is None:
                        raise
            self.stdout.write("Maintenance is paused during the standby drain.")

    def _maintain(self) -> None:
        sessions, _ = UserSession.objects.filter(expire_date__lt=timezone.now()).delete()
        counters = ratelimit.prune()
        receipts, _ = IdempotencyReceipt.objects.filter(
            created_at__lte=timezone.now() - IdempotencyReceipt.lifetime
        ).delete()
        tasks = task_maintenance.prune()
        deliveries = webhook_maintenance.prune()
        cleanup = Cleanup()
        artifacts_deleted = artifacts.delete_expired(cleanup=cleanup)
        checkpoints_deleted = checkpoints.delete_stale(cleanup=cleanup)
        draft_files = drafts.prune()
        bundles = bundle_exports.expire(cleanup=cleanup)
        discarded_archives = bundle_imports.delete_discarded(cleanup=cleanup)
        record_files = record_exports.expire(cleanup=cleanup)
        interrupted_exports = record_exports.interrupted()
        with read_only.background_window() as why:
            if why:
                apps = lapsed_webhooks = uploads = registrations = scans = 0
                approvals_expired = app_drafts_deleted = detached = tombstoned = sheets = alerts = 0
            else:
                apps = oauth_maintenance.prune()
                lapsed_webhooks = webhook_maintenance.lapse()
                uploads = files.expire(cleanup=cleanup)
                registrations = files.expire_registrations()
                scans = scan_recovery.recover()
                approvals_expired = approvals.expire()
                app_drafts_deleted = app_drafts.prune()
                detached = queue.end_detached()
                tombstoned = purge.tombstone_due()
                sheets = spreadsheets.expire()
                alerts = stock_alerts.send_alerts()
        logger.info(
            "maintenance_done",
            failed_cleanup_items=cleanup.failures,
            skipped_cleanup_items=cleanup.skipped,
            expired_sessions=sessions,
            rate_limit_windows=counters,
            expired_receipts=receipts,
            abandoned_oauth_apps=apps,
            finished_tasks=tasks,
            old_webhook_deliveries=deliveries,
            lapsed_app_webhooks=lapsed_webhooks,
            queued_file_scans=scans,
            abandoned_uploads=uploads,
            stalled_registrations=registrations,
            expired_run_approvals=approvals_expired,
            deleted_artifacts=artifacts_deleted,
            deleted_checkpoints=checkpoints_deleted,
            removed_draft_files=draft_files,
            expired_app_drafts=app_drafts_deleted,
            expired_bundles=bundles,
            discarded_archives=discarded_archives,
            expired_record_exports=record_files,
            interrupted_record_exports=interrupted_exports,
            ended_detached_runs=detached,
            tombstoned_entities=tombstoned,
            abandoned_spreadsheet_imports=sheets,
            low_stock_notifications=alerts,
        )
        self.stdout.write(
            f"Deleted {sessions} expired session(s), {counters} old rate-limit window(s), "
            f"{apps} abandoned app registration(s), {tasks} finished task(s) and "
            f"{deliveries} old webhook deliveries, turned off {lapsed_webhooks} webhook(s) "
            f"apps added and may no longer, cancelled {uploads} abandoned upload(s), "
            f"failed {registrations} stalled registration(s), expired "
            f"{approvals_expired} run approval request(s), deleted {artifacts_deleted} "
            f"run artifact(s) whose retention was over, deleted {checkpoints_deleted} "
            f"run checkpoint(s) nothing will resume from, removed {draft_files} unused draft "
            f"file(s), deleted {app_drafts_deleted} expired app "
            f"draft(s), deleted {bundles} expired bundle(s) and {record_files} expired record "
            f"export(s), failed {interrupted_exports} interrupted record export(s), discarded "
            f"{sheets} abandoned spreadsheet import(s), ended {detached} run(s) of detached "
            f"plugins, and tombstoned {tombstoned} entit{'y' if tombstoned == 1 else 'ies'} "
            "of purged plugins. "
            f"Sent {alerts} low-stock notification(s) and queued {scans} outstanding file scan(s)."
        )
        if cleanup.failures:
            raise CommandError(
                f"Storage cleanup failed for {cleanup.failures} item(s) "
                f"and skipped {cleanup.skipped}. "
                "The next maintenance pass will retry them."
            )

"""Compare committed history with live records, one resumable snapshot at a time."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from django.core.management.base import CommandError

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.audit.commands import ServiceCommand
from iki_server.audit.models import RecordCheck
from iki_server.core import fence, recovery_mode, standby_drain
from iki_server.core.postgresql import clock
from iki_server.core.snapshots import snapshot
from iki_server.entities.consistency import check_current
from iki_server.entities.models import Entity
from iki_server.notifications import kinds
from iki_server.notifications.services import notify
from iki_server.org.models import OrgRole, OrgRoleAssignment

BATCH = 500
LIMIT = timedelta(hours=4)
LOCK = "iki.verify_records"


@contextmanager
def admitted() -> Iterator[None]:
    # Let an operator fence writes between batches, even on a long scan.
    with (
        recovery_mode.background_writes() as (paused, reason),
        fence.background(standby_drain.LOCK),
    ):
        if paused or reason or standby_drain.current():
            raise CommandError("Record verification is paused while the deployment is fenced.")
        with snapshot(writable=True):
            yield


def start() -> RecordCheck:
    progress = RecordCheck.objects.filter(pk=1).first()
    if progress and progress.running:
        progress.interrupted = False
        progress.advanced_at = clock.now()
        progress.save(update_fields=["advanced_at", "interrupted"])
        return progress
    now = clock.now()
    through = (
        Entity.objects.filter(purged_at=None).order_by("-pk").values_list("pk", flat=True).first()
    )
    progress, _ = RecordCheck.objects.update_or_create(
        pk=1,
        defaults={
            "started_at": now,
            "advanced_at": now,
            "through": through,
            "last_key": None,
            "running": True,
            "interrupted": False,
            "checked": 0,
            "mismatched": 0,
            "unavailable": 0,
            "first_missing_type": "",
        },
    )
    return progress


def advance(progress: RecordCheck) -> bool:
    if not progress.through:
        return False
    rows = Entity.objects.filter(purged_at=None, pk__lte=progress.through)
    if progress.last_key:
        rows = rows.filter(pk__gt=progress.last_key)
    keys = list(rows.order_by("pk").values_list("pk", flat=True)[:BATCH])
    if not keys:
        return False
    results = check_current(keys)
    progress.checked += len(results)
    for key, result in results.items():
        if result.ok:
            continue
        record = Entity.objects.get(pk=key)
        data: dict[str, object] = {
            "revision": result.revision,
            "entry_revision": result.entry_revision,
        }
        if result.ok is None:
            progress.unavailable += 1
            if not progress.first_missing_type:
                progress.first_missing_type = record.type
            data["reason"] = result.detail
            action = kinds.RECORD_VERIFICATION_UNAVAILABLE.key
        else:
            progress.mismatched += 1
            action = kinds.RECORD_VERIFICATION_FAILED.key
        log.record(action, target=record, data=data)
    progress.last_key = keys[-1]
    progress.advanced_at = clock.now()
    progress.save()
    return True


def finish(progress: RecordCheck) -> str:
    alerts = {}
    if progress.mismatched:
        alerts[kinds.RECORD_VERIFICATION_FAILED] = (
            f"{progress.mismatched} of {progress.checked} records failed verification."
        )
    if progress.unavailable:
        alerts[kinds.RECORD_VERIFICATION_UNAVAILABLE] = (
            f"{progress.unavailable} of {progress.checked} records couldn’t be checked. "
            f"The record type {progress.first_missing_type} isn’t installed. "
            "Install the missing types and run the check again."
        )
    progress.advanced_at = progress.finished_at = clock.now()
    progress.running = False
    progress.last_seconds = max(
        0, int((progress.finished_at - progress.started_at).total_seconds())
    )
    progress.last_checked = progress.checked
    progress.last_mismatched = progress.mismatched
    progress.last_unavailable = progress.unavailable
    if not alerts:
        progress.last_success = progress.finished_at
    progress.save()
    if alerts:
        auditors = OrgRoleAssignment.objects.filter(role=OrgRole.AUDITOR).values("user")
        for kind, message in alerts.items():
            notify(
                User.objects.filter(pk__in=auditors),
                kind,
                title=kind.label,
                body=f"{message} See the audit log for the records and revisions.",
                path=f"/admin/audit/?action={kind.key}",
            )
    return " ".join(alerts.values())


class Command(ServiceCommand):
    service = "iki-verify-records"
    help = "Compare current records with their latest revisions and alert Auditors."

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django
        deadline = time.monotonic() + LIMIT.total_seconds()
        with fence.try_background(LOCK) as acquired:
            if not acquired:
                raise CommandError("Record verification is already running.")
            with admitted():
                progress = start()
            while True:
                with admitted():
                    try:
                        if time.monotonic() >= deadline:
                            raise CommandError(
                                "Record verification reached four hours. Run it again to resume."
                            )
                        with snapshot(writable=True):
                            if not advance(progress):
                                message = finish(progress)
                                break
                    except Exception as error:
                        RecordCheck.objects.filter(pk=1).update(interrupted=True)
                        failure = error
                    else:
                        continue
                raise failure
        if message:
            raise CommandError(message)
        self.stdout.write(f"Verified {progress.checked} records.")

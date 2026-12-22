"""Check every live record in bounded batches and notify Auditors (ADR 0025)."""

from itertools import batched
from typing import Any

from django.core.management.base import CommandError
from django.db import transaction

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.audit.commands import ServiceCommand
from iki_server.core.postgresql import cursors
from iki_server.entities.consistency import check_current
from iki_server.entities.models import Entity
from iki_server.notifications import kinds
from iki_server.notifications.services import notify
from iki_server.org.models import OrgRole, OrgRoleAssignment


class Command(ServiceCommand):
    service = "iki-verify-records"
    help = "Compare current records with their latest revisions and alert Auditors."

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django
        total = failed = unavailable = 0
        missing_types: set[str] = set()
        ids = Entity.objects.filter(purged_at=None).order_by("pk").values_list("pk", flat=True)
        with log.cli():
            with cursors.rows(ids, chunk_size=500) as scan:
                for batch in batched(scan, 500):
                    results = check_current(batch)
                    total += len(results)
                    for key, result in results.items():
                        if result.ok:
                            continue
                        record = Entity.objects.get(pk=key)
                        data: dict[str, object] = {
                            "revision": result.revision,
                            "entry_revision": result.entry_revision,
                        }
                        if result.ok is None:
                            unavailable += 1
                            missing_types.add(record.type)
                            data["reason"] = result.detail
                            action = kinds.RECORD_VERIFICATION_UNAVAILABLE.key
                        else:
                            failed += 1
                            action = kinds.RECORD_VERIFICATION_FAILED.key
                        log.record(action, target=record, data=data)

            alerts = {}
            if failed:
                alerts[kinds.RECORD_VERIFICATION_FAILED] = (
                    f"{failed} of {total} records failed verification."
                )
            if unavailable:
                names = ", ".join(sorted(missing_types))
                reason = (
                    f"The record type {names} isn’t installed. Install it and run the check again."
                    if len(missing_types) == 1
                    else f"The record types {names} aren’t installed. "
                    "Install them and run the check again."
                )
                alerts[kinds.RECORD_VERIFICATION_UNAVAILABLE] = (
                    f"{unavailable} of {total} records couldn’t be checked. {reason}"
                )
            if alerts:
                auditors = OrgRoleAssignment.objects.filter(role=OrgRole.AUDITOR).values("user")
                with transaction.atomic():
                    for kind, message in alerts.items():
                        notify(
                            User.objects.filter(pk__in=auditors),
                            kind,
                            title=kind.label,
                            body=f"{message} See the audit log for the records and revisions.",
                            path=f"/admin/audit/?action={kind.key}",
                        )
                raise CommandError(" ".join(alerts.values()))
        self.stdout.write(f"Verified {total} records.")

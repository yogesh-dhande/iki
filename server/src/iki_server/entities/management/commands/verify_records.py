"""Check every live record in bounded batches and notify Auditors (ADR 0025)."""

from itertools import batched
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.entities.consistency import check_current
from iki_server.entities.models import Entity
from iki_server.notifications import kinds
from iki_server.notifications.services import notify
from iki_server.org.models import OrgRole, OrgRoleAssignment


class Command(BaseCommand):
    help = "Compare current records with their latest revisions and alert Auditors."

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django
        checked = failed = 0
        ids = Entity.objects.filter(purged_at=None).order_by("pk").values_list("pk", flat=True)
        with log.cli():
            for batch in batched(ids.iterator(chunk_size=500), 500):
                results = check_current(batch)
                checked += len(results)
                for key, result in results.items():
                    if result.ok:
                        continue
                    failed += 1
                    log.record(
                        "entity.verification_failed",
                        target=Entity.objects.get(pk=key),
                        data={"revision": result.revision, "entry_revision": result.entry_revision},
                    )
            if failed:
                auditors = OrgRoleAssignment.objects.filter(role=OrgRole.AUDITOR).values("user")
                with transaction.atomic():
                    notify(
                        User.objects.filter(pk__in=auditors),
                        kinds.RECORD_VERIFICATION_FAILED,
                        title="Record verification needs review",
                        body=(
                            f"{failed} of {checked} records need review. "
                            "See the audit log for the records and revisions."
                        ),
                        path="/admin/audit/?action=entity.verification_failed",
                    )
                raise CommandError(f"{failed} of {checked} records failed verification.")
        self.stdout.write(f"Verified {checked} records.")

from typing import Any

from iki_server.audit.commands import ServiceCommand
from iki_server.core import backup_health


class Command(ServiceCommand):
    service = "iki-collect-backup-health"
    help = "Read database backup and file replication status from the deployment's provider."

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        row = backup_health.collect()
        self.stdout.write(f"Recorded {row.source} backup health at {row.observed_at.isoformat()}.")

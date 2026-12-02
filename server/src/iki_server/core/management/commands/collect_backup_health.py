from typing import Any

from django.core.management.base import BaseCommand

from iki_server.core import backup_health


class Command(BaseCommand):
    help = "Read database backup and file replication status from the deployment's provider."

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        row = backup_health.collect()
        self.stdout.write(f"Recorded {row.source} backup health at {row.observed_at.isoformat()}.")

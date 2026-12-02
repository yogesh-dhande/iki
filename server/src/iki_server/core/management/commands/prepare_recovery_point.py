from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.core import recovery


class Command(BaseCommand):
    help = "Write a source marker before restoring a database to verify a recovery point."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--image", required=True, help="The running server's pinned image.")
        parser.add_argument("--operator", required=True)

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        try:
            marker = recovery.prepare(options["image"], options["operator"])
        except recovery.RecoveryError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f"{marker.pk} {marker.occurred_at.isoformat()}")

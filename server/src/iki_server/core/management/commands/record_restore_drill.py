from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.core import recovery


class Command(BaseCommand):
    help = "Record a completed restore drill on its source deployment."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--evidence", required=True)
        parser.add_argument("--operator", required=True)

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        try:
            recovery.record_drill(recovery.read_evidence(options["evidence"]), options["operator"])
        except recovery.RecoveryError as error:
            raise CommandError(str(error)) from error

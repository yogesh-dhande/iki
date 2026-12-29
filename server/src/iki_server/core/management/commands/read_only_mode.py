"""Operator control of the deployment-wide write fence."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.core import read_only
from iki_server.core.standby_operations import recorded


class Command(BaseCommand):
    help = "Show, enable, or disable read-only mode. Changes require deployment access."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("mode", choices=["status", "enable", "disable"])
        parser.add_argument("--reason", help="Explain the change in the audit log.")
        parser.add_argument(
            "--operator", help="Name the responsible person or automation identity."
        )

    @recorded
    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        mode = options["mode"]
        if mode == "status":
            why = read_only.reason()
            self.stdout.write(f"Read-only mode is on. {why}" if why else "Read-only mode is off.")
            return
        try:
            read_only.set_mode(
                enabled=mode == "enable",
                explanation=options["reason"] or "",
                operator=options["operator"] or "",
                progress=self.stderr.write,
            )
        except ValueError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(f"Read-only mode is {'on' if mode == 'enable' else 'off'}.")

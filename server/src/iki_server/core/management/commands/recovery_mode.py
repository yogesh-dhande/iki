"""Operator control of the pause on scheduling and outside effects."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.core import recovery_mode


class Command(BaseCommand):
    help = "Show, enable, or disable recovery mode. Changes require deployment access."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("mode", choices=["status", "enable", "disable"])
        parser.add_argument("--operator", default="")
        parser.add_argument("--reason", default="")

    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        mode = options["mode"]
        try:
            if mode == "enable":
                recovery_mode.enable(operator=options["operator"], explanation=options["reason"])
            elif mode == "disable":
                recovery_mode.disable(operator=options["operator"], explanation=options["reason"])
        except ValueError as error:
            raise CommandError(str(error)) from None
        why = recovery_mode.reason()
        self.stdout.write(f"Recovery mode is on. {why}" if why else "Recovery mode is off.")

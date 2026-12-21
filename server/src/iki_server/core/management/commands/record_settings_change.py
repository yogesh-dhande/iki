"""``iki-server record_settings_change --report -``: the single-machine installer tells Iki
that its external services' settings changed, or that a change was rolled back (ADR 0393)."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from pydantic import ValidationError

from iki_server.core import installer_settings
from iki_server.core.management.commands.record_backup import explain, read_report


class Command(BaseCommand):
    help = "Record a change of settings the installer made, as JSON (schema_version 1)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--report", required=True, help="The report's file, or - for stdin.")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        payload = read_report(options["report"])
        try:
            report = installer_settings.SettingsReport.model_validate_json(payload)
        except ValidationError as error:
            raise CommandError(explain(error)) from None
        event = installer_settings.record(report)
        self.stdout.write(f"Recorded the settings change ({report.result}) as {event.pk}.")

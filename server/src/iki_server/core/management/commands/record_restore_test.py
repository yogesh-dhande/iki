"""``iki-server record_restore_test --report -``: the single-machine installer tells Iki
how its restore test went (ADR 0360). A pass is recorded as a verified restore drill; a
failure is audited and shown on Admin → Backup health as an alert."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from pydantic import ValidationError

from iki_server.core import installer_backups, recovery
from iki_server.core.management.commands.record_backup import explain, read_report


class Command(BaseCommand):
    help = "Record the installer's restore test, passed or failed, as JSON (schema_version 1)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--report", required=True, help="The report's file, or - for stdin.")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        payload = read_report(options["report"])
        try:
            report = installer_backups.RestoreTestReport.model_validate_json(payload)
        except ValidationError as error:
            raise CommandError(explain(error)) from None
        try:
            installer_backups.record_restore_test(report)
        except recovery.RecoveryError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f"Recorded the restore test ({report.result}).")

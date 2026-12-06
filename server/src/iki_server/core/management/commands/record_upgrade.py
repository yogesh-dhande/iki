"""``iki-server record_upgrade --report -``: the single-machine installer tells Iki how an
upgrade went (ADR 0360): upgraded, rolled back to its recovery point, or stopped before it
changed Iki. The record is checked against the database before it is audited."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from pydantic import ValidationError

from iki_server.core import installer_upgrades
from iki_server.core.management.commands.record_backup import explain, read_report

#: A rollback's report carries the failed attempt's audit events.
LIMIT = 512 * 1024


class Command(BaseCommand):
    help = "Record an upgrade the installer ran, as JSON (schema_version 1)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--report", required=True, help="The report's file, or - for stdin.")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        payload = read_report(options["report"], LIMIT)
        try:
            report = installer_upgrades.UpgradeReport.model_validate_json(payload)
        except ValidationError as error:
            raise CommandError(explain(error)) from None
        try:
            event = installer_upgrades.record_upgrade(report)
        except installer_upgrades.UpgradeError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(f"Recorded the upgrade ({report.result}) as audit event {event.pk}.")

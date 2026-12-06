"""``iki-server record_backup --report -``: the single-machine installer tells Iki how its
latest backup run went (ADR 0360), for Admin → Backup health."""

import sys
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from pydantic import ValidationError

from iki_server.core import installer_backups

#: A report is a few kilobytes; anything much larger isn't one.
LIMIT = 64 * 1024


def read_report(filename: str, limit: int = LIMIT) -> bytes:
    try:
        if filename == "-":
            payload = sys.stdin.buffer.read(limit + 1)
        else:
            with Path(filename).open("rb") as stream:
                payload = stream.read(limit + 1)
    except OSError as error:
        raise CommandError("The report can't be read.") from error
    if len(payload) > limit:
        raise CommandError("The report is too large to be one.")
    return payload


def explain(error: ValidationError) -> str:
    """Which fields are wrong, without echoing their values."""
    fields = sorted({".".join(str(part) for part in e["loc"]) or "report" for e in error.errors()})
    return "The report isn't one Iki accepts. Check " + ", ".join(fields) + "."


class Command(BaseCommand):
    help = "Record the installer's latest backup run, as JSON (schema_version 1)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--report", required=True, help="The report's file, or - for stdin.")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        payload = read_report(options["report"])
        try:
            report = installer_backups.BackupReport.model_validate_json(payload)
        except ValidationError as error:
            raise CommandError(explain(error)) from None
        installer_backups.record_backup(report)
        self.stdout.write(f"Recorded the backup run at {report.at.isoformat()} ({report.result}).")

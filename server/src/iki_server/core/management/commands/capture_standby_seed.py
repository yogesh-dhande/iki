"""Record the source timestamp and commit boundary for recovery standby seeding."""

import json
from argparse import ArgumentParser
from datetime import timedelta
from typing import Any

from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS

from iki_server.audit.commands import OperatorCommand
from iki_server.core import recovery_standby, standby_seed, standby_transport
from iki_server.core.standby_operations import recorded


class Command(OperatorCommand):
    help = "Drain writers briefly and capture the source WAL boundary for a standby PITR seed."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--slot", required=True)
        parser.add_argument("--publication", required=True)
        parser.add_argument("--clock-error-ms", required=True, type=int)

    @recorded
    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django options
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            boundary = standby_seed.capture(
                options["slot"],
                options["publication"],
                max_clock_error=timedelta(milliseconds=options["clock_error_ms"]),
            )
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            json.dumps(
                {
                    "restore_at": boundary.restore_at.isoformat(),
                    "before": boundary.before.marker,
                    "after": boundary.after.marker,
                    "commit_lsn": recovery_standby.format_lsn(boundary.before.commit_lsn),
                    "origin_lsn": recovery_standby.format_lsn(boundary.origin_lsn),
                    "after_end_lsn": recovery_standby.format_lsn(boundary.after.end_lsn),
                    "slot_consistent_lsn": recovery_standby.format_lsn(
                        boundary.slot_consistent_lsn
                    ),
                }
            )
        )

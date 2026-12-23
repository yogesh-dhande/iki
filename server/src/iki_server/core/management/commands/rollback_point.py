"""``iki-server rollback_point``: what to recover after an upgrade went wrong (ADR 0344).

Reads the deploy record an upgrade's migrations began with (``deployment.migration_started``)
from the external audit stream, as a log archive keeps it, or from a database that can
still be read, and writes the rollback point: the backup and time to restore a new database
at, the source image by digest, its plugin lockfile and key versions, and the file manifest.
It reads no database with ``--audit-stream``, so it works after the database is lost.
"""

import sys
from argparse import ArgumentParser
from pathlib import Path
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from iki_server.core import rollback


class Command(BaseCommand):
    help = "Write the recovery point a deployment attempt started from, from its deploy record."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--audit-stream",
            type=Path,
            metavar="FILE",
            help="The iki.audit log stream, one JSON object per line ('-' for stdin). "
            "Without it, the deploy record is read from this database.",
        )
        parser.add_argument(
            "--attempt",
            type=UUID,
            help="The deploy record's audit ID (default: the newest attempt).",
        )
        parser.add_argument(
            "--output",
            type=Path,
            required=True,
            help="Where to write the rollback point's JSON: a new file, or '-' for one line "
            "on stdout.",
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        stream = options["audit_stream"]
        try:
            if stream is None:
                point = rollback.point_from_database(options["attempt"])
            elif str(stream) == "-":
                point = rollback.point_from_stream(
                    sys.stdin, options["attempt"], report=self.stderr.write
                )
            else:
                with stream.open(encoding="utf-8") as lines:
                    point = rollback.point_from_stream(
                        lines, options["attempt"], report=self.stderr.write
                    )
        except (rollback.RollbackError, OSError) as error:
            raise CommandError(str(error)) from None
        output = options["output"]
        if str(output) == "-":
            self.stdout.write(rollback.as_text(point, one_line=True), ending="")
            return
        try:
            with output.open("x", encoding="utf-8") as written:
                written.write(rollback.as_text(point))
        except OSError as error:
            raise CommandError(str(error)) from None
        for line in point.describe():
            self.stdout.write(line)

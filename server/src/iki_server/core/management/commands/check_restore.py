"""``iki-server check_restore``: whether a restored deployment is whole (ADR 0099).

Run it after restoring the database and the files, before people use it. It exits 1 if
anything is wrong, naming what. ``--json`` prints the report on one line, for a script to compare
with the deployment the backup came from.
"""

import json
from argparse import ArgumentParser
from datetime import datetime
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from iki_server.core import recovery_mode, restore


class Command(BaseCommand):
    help = (
        "Check a restored deployment: its schema, encrypted values, stored files and "
        "versions of environments' volumes."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--sample",
            type=int,
            metavar="N",
            help="Check N files of each kind, chosen at random, rather than every one.",
        )
        parser.add_argument(
            "--hashes",
            action="store_true",
            help="Read each file checked and compare its SHA-256 with the one recorded.",
        )
        parser.add_argument(
            "--external",
            action="store_true",
            help="Also check files registered from other buckets.",
        )
        parser.add_argument(
            "--volumes",
            action="store_true",
            help="Read each ready version of an environment's volume back and compare it with "
            "what its build recorded. Run with the provisioner's identity.",
        )
        parser.add_argument(
            "--volume-timeout",
            type=float,
            metavar="SECONDS",
            help="How long reading the volumes may take (default: an hour).",
        )
        parser.add_argument(
            "--only",
            action="append",
            choices=restore.CHECKS,
            default=[],
            help="Run only this check (repeatable): with the provisioner's identity, which "
            "can't read the files bucket, --only volumes.",
        )
        parser.add_argument(
            "--json", action="store_true", help="Print the report as JSON, on one line."
        )
        parser.add_argument(
            "--restored-at",
            type=datetime.fromisoformat,
            help="Enter recovery mode for a copy restored to this timezone-aware point.",
        )
        parser.add_argument("--operator", default="", help="Who is verifying the restored copy.")
        parser.add_argument("--reason", default="Verify restored data before resuming work.")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        sample = options["sample"]
        if sample is not None and sample < 1:
            raise CommandError("--sample takes a number of files, 1 or more.")
        if options["restored_at"] is not None:
            try:
                recovery_mode.enable(
                    restored_at=options["restored_at"],
                    operator=options["operator"],
                    explanation=options["reason"],
                    warn=self.stderr.write,
                )
            except ValueError as error:
                raise CommandError(str(error)) from None
        timeout = options["volume_timeout"]
        if timeout is not None and timeout <= 0:
            raise CommandError("--volume-timeout takes a number of seconds, more than 0.")
        report = restore.check(
            sample=sample,
            hashes=options["hashes"],
            external=options["external"],
            restored_at=options["restored_at"],
            read_volumes=options["volumes"],
            volume_timeout=timeout,
            only=options["only"],
        )
        if options["json"]:
            # One line: logs go to stdout too, and a script picks this out by its keys.
            self.stdout.write(json.dumps(report.as_json()))
        else:
            self._say(report)
        if not report.ok:
            raise CommandError("The restore isn't whole: see above.")

    def _say(self, report: restore.Report) -> None:
        for line in restore.describe(report):
            self.stdout.write(line)

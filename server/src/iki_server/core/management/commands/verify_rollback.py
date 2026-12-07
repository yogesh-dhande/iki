"""``iki-server verify_rollback``: is this the version an upgrade started from (ADR 0344)?

Run it with the source image, against the database restored at the rollback point, before
anyone writes to it, then ``check_restore --external --hashes``. It checks the deploy
record's signature and marker, that the database is at the point and the source's schema,
that this is the source build with its plugins and key versions, and that the records name
exactly the manifest's file versions, at their bytes. It exits 1, naming what, if not. With
``--operator``, a pass is recorded in the database's audit trail.
"""

import json
from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from iki_server.core import recovery, restore, rollback


class Command(BaseCommand):
    help = "Check a database restored for a rollback against its deploy record and manifest."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--rollback-point", type=Path, required=True, metavar="FILE")
        parser.add_argument(
            "--manifest", type=Path, required=True, metavar="FILE", help="The archived manifest."
        )
        parser.add_argument(
            "--image", required=True, help="The source server image this runs, by digest."
        )
        parser.add_argument("--operator", default="", help="Who verified it, to record a pass.")
        parser.add_argument(
            "--json", action="store_true", help="Print the report as JSON, on one line."
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        try:
            point = rollback.read_point(options["rollback_point"].read_text(encoding="utf-8"))
            text = options["manifest"].read_text(encoding="utf-8")
            manifest = rollback.read_manifest(text, point)
            report = rollback.verify(
                point, options["image"], manifest, operator=options["operator"]
            )
        except (rollback.RollbackError, recovery.RecoveryError, OSError) as error:
            raise CommandError(str(error)) from None
        if options["json"]:
            self.stdout.write(json.dumps(report.as_json()))
        else:
            for line in restore.describe(report):
                self.stdout.write(line)
        if not report.ok:
            raise CommandError("This isn't the version the upgrade started from: see above.")

"""``iki-server restore_file_versions``: put a recovery point's file versions back (ADR 0344).

Run it against the database restored at the point, fenced, before ``verify_rollback``. For
each object the records read without a version that was written over after the point, it
makes the manifest's version current again; pinned versions are only checked. It deletes
nothing. ``--dry-run`` says what it would do.
"""

from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from iki_server.core import recovery, rollback


class Command(BaseCommand):
    help = "Make a rollback point's file versions current again where they were written over."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--rollback-point", type=Path, required=True, metavar="FILE")
        parser.add_argument(
            "--manifest", type=Path, required=True, metavar="FILE", help="The archived manifest."
        )
        parser.add_argument("--operator", required=True, help="Who is recovering the files.")
        parser.add_argument("--reason", default="", help="Why, for the audit trail.")
        parser.add_argument("--dry-run", action="store_true", help="Change nothing.")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        try:
            point = rollback.read_point(options["rollback_point"].read_text(encoding="utf-8"))
            text = options["manifest"].read_text(encoding="utf-8")
            manifest = rollback.read_manifest(text, point)
            found = rollback.restore_versions(
                point,
                manifest,
                operator=options["operator"],
                reason=options["reason"],
                dry_run=options["dry_run"],
            )
        except (rollback.RollbackError, recovery.RecoveryError, OSError) as error:
            raise CommandError(str(error)) from None
        self.stdout.write(f"{found.checked} file versions checked. {found.note}")
        for problem in found.problems:
            self.stdout.write(f"  - {problem}")
        if found.problem_count > len(found.problems):
            self.stdout.write(f"  and {found.problem_count - len(found.problems)} more")
        if not found.ok:
            raise CommandError("Some file versions couldn't be recovered: see above.")

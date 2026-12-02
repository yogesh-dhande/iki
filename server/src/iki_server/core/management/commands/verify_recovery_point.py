from pathlib import Path
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError, CommandParser
from pydantic import ValidationError

from iki_server.core import recovery


class Command(BaseCommand):
    help = "Check a restored database and every file version it references, as the source build."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--marker", type=UUID, required=True)
        parser.add_argument("--image", required=True, help="The source server's pinned image.")
        parser.add_argument(
            "--restorable-at", required=True, help="The database restore timestamp."
        )
        parser.add_argument(
            "--backup", required=True, help="The source backup or snapshot locator."
        )
        parser.add_argument(
            "--manifest", required=True, help="Where the file manifest is archived."
        )
        parser.add_argument("--manifest-output", type=Path, required=True)
        parser.add_argument("--evidence-output", type=Path, required=True)

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        try:
            with options["manifest_output"].open("x", encoding="utf-8", newline="\n") as output:
                evidence = recovery.verify(
                    options["marker"],
                    options["image"],
                    options["restorable_at"],
                    options["backup"],
                    options["manifest"],
                    output,
                )
            with options["evidence_output"].open("x", encoding="utf-8") as output:
                output.write(evidence.model_dump_json() + "\n")
        except (recovery.RecoveryError, OSError, ValidationError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            f"Verified {evidence.files_checked} file versions at {evidence.restorable_at}."
        )

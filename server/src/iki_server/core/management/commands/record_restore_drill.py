from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.core import recovery


class Command(BaseCommand):
    help = "Record a completed restore drill on its source deployment."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--evidence", required=True)
        parser.add_argument("--operator", required=True)
        parser.add_argument(
            "--measured",
            default="",
            help="JSON of what the drill measured against the targets: data lost and time "
            "taken from the declared incident (ADR 0375).",
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        try:
            extra = None
            if options["measured"]:
                measured = recovery.read_measured(options["measured"])
                extra = {
                    "measured": measured.model_dump(mode="json"),
                    "within_targets": measured.within_targets,
                }
            recovery.record_drill(
                recovery.read_evidence(options["evidence"]), options["operator"], extra
            )
        except recovery.RecoveryError as error:
            raise CommandError(str(error)) from error

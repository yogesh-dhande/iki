"""Check a candidate image against the live source using the read-only connection."""

from argparse import ArgumentParser
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError

from iki_server.plugins import upgrade_preflight


class Command(BaseCommand):
    help = "Check one upgrade hop using this candidate image. Print the versioned JSON report."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--request", required=True, type=Path, help="Path to the request JSON.")

    def handle(self, *args: object, request: Path, **options: object) -> None:
        try:
            proposed = upgrade_preflight.DeploymentPreflightRequest.model_validate_json(
                request.read_bytes()
            )
        except (OSError, ValidationError) as error:
            raise CommandError(
                f"Could not read deployment preflight request. {error}", returncode=2
            ) from error
        report = upgrade_preflight.assess(proposed, settings.IKI_DEPLOYMENT_IMAGE)
        self.stdout.write(report.model_dump_json())
        if report.verdict != "approved":
            raise SystemExit(2 if report.verdict == "incomplete" else 1)

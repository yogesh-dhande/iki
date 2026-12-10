"""Set the durable table inventory of the recovery logical publication."""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from iki_server.core.standby_publisher import configure_publication


class Command(BaseCommand):
    help = "Publish the checked set of durable Iki tables to the recovery standby."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--publication", required=True)
        parser.add_argument("--reader", required=True)

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django options
        try:
            names = configure_publication(options["publication"], options["reader"])
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f"Published {len(names)} durable relations.")

"""Control a recovery-owned native subscription."""

import sys
from argparse import ArgumentParser
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from psycopg import Error

from iki_server.core import standby_subscription


class Command(BaseCommand):
    help = "Start a recovery standby from a quiet-window seed, or detach it for promotion."

    def add_arguments(self, parser: ArgumentParser) -> None:
        commands = parser.add_subparsers(dest="action", required=True)
        create = commands.add_parser("create-seed")
        create.add_argument("--subscription", required=True)
        create.add_argument("--publication", required=True)
        create.add_argument("--slot", required=True)
        start = commands.add_parser("start-seed")
        start.add_argument("--subscription", required=True)
        start.add_argument("--slot", required=True)
        start.add_argument("--before", required=True, type=UUID)
        start.add_argument("--after", required=True, type=UUID)
        start.add_argument("--origin-lsn", required=True)
        detach = commands.add_parser("detach")
        detach.add_argument("--subscription", required=True)

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django options
        try:
            if options["action"] == "create-seed":
                try:
                    standby_subscription.create_seed(
                        options["subscription"],
                        publication=options["publication"],
                        slot=options["slot"],
                        conninfo=sys.stdin.read().strip(),
                    )
                except (DatabaseError, Error):
                    raise CommandError(
                        "Could not create the standby subscription. Inspect the recovery database."
                    ) from None
            elif options["action"] == "start-seed":
                standby_subscription.start_seed(
                    options["subscription"],
                    before=options["before"],
                    after=options["after"],
                    slot=options["slot"],
                    origin_lsn=options["origin_lsn"],
                )
            else:
                standby_subscription.detach(options["subscription"])
        except (ValueError, TimeoutError) as error:
            raise CommandError(str(error)) from error

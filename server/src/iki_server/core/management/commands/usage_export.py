"""Read one page of the local usage journal without changing it."""

import json
import re
from argparse import ArgumentParser

from django.core.management.base import BaseCommand, CommandError

from iki_server.usage import journal


class Command(BaseCommand):
    help = "Read one page of the deployment's usage journal."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--cursor", default="")

    def handle(self, *args: object, cursor: str, **kwargs: object) -> None:
        if re.fullmatch(journal.CURSOR, cursor) is None:
            raise CommandError("The usage cursor has an invalid format.")
        try:
            self.stdout.write(json.dumps(journal.read(cursor), sort_keys=True))
        except journal.CursorUnavailable as error:
            raise CommandError(
                "That cursor is unavailable. Check the deployment and recovery point, then "
                "resume at a confirmed cursor or replay from the beginning."
            ) from error

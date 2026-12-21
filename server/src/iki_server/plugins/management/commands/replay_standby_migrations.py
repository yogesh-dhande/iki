"""Run the checked schema portion of a release on its paused recovery standby."""

import sys
from argparse import ArgumentParser

from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, connections
from pydantic import BaseModel, ValidationError

from iki_server.audit.commands import OperatorCommand
from iki_server.core.standby_operations import recorded
from iki_server.plugins.standby_executor import replay_schema_segment


class Step(BaseModel):
    app: str
    name: str
    backwards: bool


class Statement(BaseModel):
    subscription: str
    steps: list[Step]


class Command(OperatorCommand):
    help = "Replay the approved migration segment on a paused standby. Read the segment from stdin."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--database", default=DEFAULT_DB_ALIAS, choices=connections)

    @recorded
    def handle(self, *args: object, database: str, **options: object) -> None:
        try:
            segment = Statement.model_validate_json(sys.stdin.read())
            replay_schema_segment(
                connections[database],
                subscription=segment.subscription,
                steps=[(step.app, step.name, step.backwards) for step in segment.steps],
            )
        except (ValueError, ValidationError) as error:
            raise CommandError(str(error)) from error

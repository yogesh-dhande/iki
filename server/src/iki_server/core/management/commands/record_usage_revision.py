"""Record a reconciled observation, with its operator and reason in the audit log."""

import json
from argparse import ArgumentParser
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from iki_server.audit import log as audit
from iki_server.audit.models import Via
from iki_server.usage import journal


class Command(BaseCommand):
    help = "Append an audited replacement observation or retraction to the usage journal."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("source", type=Path, help="One JSON observation without a revision.")
        parser.add_argument("--operator", required=True)
        parser.add_argument("--reason", required=True)

    def handle(
        self, *args: object, source: Path, operator: str, reason: str, **kwargs: object
    ) -> None:
        if not operator.strip() or len(operator) > 254 or not reason.strip():
            raise CommandError("Name the operator and explain the evidence for this change.")
        try:
            with source.open(encoding="utf-8") as stream:
                observation = json.load(stream)
            if not isinstance(observation, dict) or "revision" in observation:
                raise ValueError("Expected one JSON observation without a revision.")
            context = audit.Context(via=Via.CLI, actor_label=operator.strip())
            with transaction.atomic(), audit.using(context):
                count = journal.append([observation])
                if count:
                    audit.record(
                        "usage.reconciled",
                        data={
                            "source_id": observation["id"],
                            "kind": observation["kind"],
                            "reason": reason.strip(),
                        },
                    )
        except (ValueError, OSError) as error:
            raise CommandError(
                "The observation could not be read or did not match the format."
            ) from error
        self.stdout.write(
            "Recorded a usage revision." if count else "The observation is unchanged."
        )

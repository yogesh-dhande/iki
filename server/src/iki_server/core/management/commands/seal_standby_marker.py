"""Commit a fresh marker and prove it reached the standby's durable origin."""

import json
from argparse import ArgumentParser
from uuid import uuid4

from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, connections

from iki_server.audit.commands import OperatorCommand
from iki_server.core import fence, standby_drain, standby_transport
from iki_server.core.standby_metrics import applied_marker
from iki_server.core.standby_operations import recorded
from iki_server.core.standby_seed import write_marker
from iki_server.core.standby_verify import wait_for_marker


class Command(OperatorCommand):
    help = "Write a source marker and wait for it to be durable on the standby."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--standby", required=True, choices=connections)
        parser.add_argument("--subscription", required=True)
        parser.add_argument("--timeout", type=float, default=30)

    @recorded
    def handle(self, *, standby: str, subscription: str, timeout: float, **_: object) -> None:
        if standby == DEFAULT_DB_ALIAS or timeout <= 0:
            raise CommandError("Supply an independent subscriber and a positive timeout.")
        marker = uuid4()
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            standby_transport.require_operator(standby)
            with fence.background(standby_drain.LOCK, exclusive=True):
                write_marker(marker)
            wait_for_marker(marker, using=standby, timeout=timeout)
        except (ValueError, TimeoutError) as error:
            raise CommandError(str(error)) from error
        cutoff = applied_marker(standby, subscription, marker)
        if cutoff is None:
            raise CommandError("The subscriber has not durably applied the marker.")
        self.stdout.write(json.dumps({"marker": str(marker), "cutoff_at": cutoff.isoformat()}))

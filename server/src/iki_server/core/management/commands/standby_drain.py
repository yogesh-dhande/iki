"""Enter, abort or finish a standby drain using the database owner connection."""

from argparse import ArgumentParser
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connection, transaction

from iki_server.core import read_only, recovery_mode, standby_drain, standby_transport


class Command(BaseCommand):
    help = "Control the standby write guard as the database owner."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=("begin", "abort", "end"))
        parser.add_argument("--operator", required=True)
        parser.add_argument("--reason", required=True)
        parser.add_argument("--accept", action="append", default=[])

    def handle(
        self, *args: object, action: str, operator: str, reason: str, accept: list[str], **_: object
    ) -> None:
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            if accept and action != "end":
                raise ValueError("Accept reconciliation items only when ending recovery.")
            with transaction.atomic(), connection.cursor() as cursor:
                # Existing dispatch admission acquires the recovery lock before read-only.
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [recovery_mode.LOCK])
                session = recovery_mode.active()
                if action == "begin":
                    if session is not None and session.restored:
                        raise ValueError("Finish recovery before draining this deployment.")
                    prior = read_only.reason()
                    if prior and prior != reason:
                        raise ValueError("Resolve the existing read-only mode first.")
                    read_only.set_mode(enabled=True, explanation=reason, operator=operator)
                    recovery_mode.enable(explanation=reason, operator=operator)
                    if standby_drain.current() is None:
                        raise ValueError(
                            "Configure the source publication before starting a drain."
                        )
                else:
                    if read_only.reason() == read_only.DEPOSED_REASON:
                        raise ValueError("The deposed source must remain drained.")
                    if session is None or session.restored != (action == "end"):
                        raise ValueError("Use abort on the source or end on the restored copy.")
                    if action == "abort":
                        read_only.set_mode(enabled=False, explanation=reason, operator=operator)
                    recovery_mode.disable(
                        explanation=reason,
                        operator=operator,
                        accept={UUID(item) for item in accept},
                    )
                    if standby_drain.current() is not None:
                        raise ValueError(
                            "Resolve the remaining read-only mode before ending the drain."
                        )
        except ValueError as error:
            raise CommandError(str(error)) from error

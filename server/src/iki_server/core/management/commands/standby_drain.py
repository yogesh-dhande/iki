"""Enter, abort or finish a standby drain using the database owner connection."""

from argparse import ArgumentParser
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connection, transaction

from iki_server.core import (
    read_only,
    recovery_authority,
    recovery_mode,
    standby_drain,
    standby_transport,
)
from iki_server.core.standby_operations import recorded


def _promotion() -> recovery_authority.Promotion:
    health = settings.IKI_BACKUP_HEALTH
    location = health.get("authority")
    if not location:
        raise ValueError("Configure the recovery authority for the incoming generation.")
    journal, _ = recovery_authority.read_version({"provider": health["provider"], **location})
    decision = journal.promotion
    if (
        journal.state != "promoting"
        or not decision
        or journal.incoming != location.get("generation")
        or decision.new_generation != journal.incoming
        or decision.previous_generation != journal.generation
        or not journal.selected
        or journal.selected.marker != decision.cutoff_marker
        or journal.selected.cutoff_at != decision.data_until
    ):
        raise ValueError("Confirm promotion to this generation in the recovery journal first.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT FROM pg_subscription WHERE subdbid = "
            "(SELECT oid FROM pg_database WHERE datname = current_database()))"
        )
        if cursor.fetchone()[0]:
            raise ValueError("Detach the standby before promoting it.")
        cursor.execute(
            "SELECT recorded_at FROM iki_recovery_seed_marker WHERE id = %s",
            [UUID(decision.cutoff_marker)],
        )
        if cursor.fetchone() != (decision.data_until,):
            raise ValueError("The restored database does not contain the selected recovery cutoff.")
    return decision


class Command(BaseCommand):
    help = "Control the standby write guard as the database owner."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=("begin", "abort", "promote", "end"))
        parser.add_argument("--operator", required=True)
        parser.add_argument("--reason", required=True)
        parser.add_argument("--accept", action="append", default=[])

    @recorded
    def handle(
        self, *args: object, action: str, operator: str, reason: str, accept: list[str], **_: object
    ) -> None:
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            if accept and action != "end":
                raise ValueError("Accept reconciliation items only when ending recovery.")
            promotion = _promotion() if action == "promote" else None
            with transaction.atomic(), connection.cursor() as cursor:
                # Existing dispatch admission acquires the recovery lock before read-only.
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [recovery_mode.LOCK])
                session = recovery_mode.active()
                if promotion is not None:
                    recovery_mode.enable(
                        operator=operator,
                        explanation=reason,
                        restored_at=promotion.data_until,
                        promotion=promotion,
                        warn=self.stderr.write,
                    )
                elif action == "begin":
                    if session is not None and session.restored:
                        raise ValueError("Finish recovery before draining this deployment.")
                    prior = read_only.reason()
                    if prior and prior != reason:
                        raise ValueError("Resolve the existing read-only mode first.")
                    read_only.set_mode(
                        enabled=True,
                        explanation=reason,
                        operator=operator,
                        progress=self.stderr.write,
                    )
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

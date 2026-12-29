"""Control recovery mode and reconcile an isolated restore."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.core import recovery_mode, recovery_reconcile
from iki_server.core.models import RecoveryOutcome
from iki_server.core.standby_operations import recorded


class Command(BaseCommand):
    help = "Pause work during recovery and reconcile effects before resuming."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("mode", choices=["status", "enable", "reconcile", "settle", "disable"])
        parser.add_argument("--operator", default="")
        parser.add_argument("--reason", default="")
        parser.add_argument("--restored-at", type=datetime.fromisoformat)
        parser.add_argument("--item", type=UUID)
        parser.add_argument("--outcome", choices=[RecoveryOutcome.DONE, RecoveryOutcome.NOT_DONE])
        parser.add_argument("--evidence", default="", help="Reference to the provider's evidence.")
        parser.add_argument("--accept", type=UUID, action="append", default=[])
        parser.add_argument("--json", action="store_true")

    @recorded
    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        mode = options["mode"]
        data = {"operator": options["operator"], "explanation": options["reason"]}
        if options["accept"] and mode != "disable":
            raise CommandError("--accept is only valid when disabling recovery mode.")
        if options["restored_at"] is not None and mode != "enable":
            raise CommandError("--restored-at is only valid when enabling recovery mode.")
        try:
            if mode == "enable":
                recovery_mode.enable(
                    **data, restored_at=options["restored_at"], warn=self.stderr.write
                )
            elif mode == "reconcile":
                recovery_reconcile.reconcile(**data)
            elif mode == "settle":
                if not options["item"] or not options["outcome"]:
                    raise ValueError("Supply --item and --outcome when settling an item.")
                recovery_reconcile.settle(
                    options["item"],
                    RecoveryOutcome(options["outcome"]),
                    **data,
                    evidence=options["evidence"],
                )
            elif mode == "disable":
                recovery_mode.disable(**data, accept=set(options["accept"]))
        except ValueError as error:
            raise CommandError(str(error)) from None
        self._status(options["json"])

    def _status(self, as_json: bool) -> None:
        session = recovery_mode.active()
        why = recovery_mode.reason()
        items = (
            list(
                session.items.order_by("kind", "pk").values(
                    "id", "kind", "object_id", "reference", "outcome", "evidence"
                )
            )
            if session is not None
            else []
        )
        if as_json:
            self.stdout.write(
                json.dumps(
                    {
                        "active": bool(why),
                        "reason": why,
                        "session": session.pk if session else None,
                        "items": items,
                    },
                    default=str,
                )
            )
            return
        self.stdout.write(f"Recovery mode is on. {why}" if why else "Recovery mode is off.")
        for item in items:
            self.stdout.write(
                f"{item['id']} {item['outcome']} {item['kind']} "
                f"{item['object_id']} {item['reference']} {item['evidence']}".rstrip()
            )

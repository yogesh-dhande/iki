"""List source-side audit receipts absent from the recovered database."""

import json
import sys
from argparse import ArgumentParser
from collections.abc import Generator, Iterable, Iterator
from contextlib import closing
from datetime import datetime
from itertools import batched
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections
from pydantic import AwareDatetime, BaseModel, ValidationError

from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import cursors
from iki_server.core.snapshots import snapshot
from iki_server.core.standby_transport import require_operator


class Receipt(BaseModel):
    id: UUID
    occurred_at: AwareDatetime
    action: str
    target_type: str = ""
    target_id: str = ""


def _audit_receipts(alias: str, since: datetime) -> Generator[Receipt]:
    events = (
        AuditEvent.objects.using(alias)
        .filter(occurred_at__gte=since)
        .order_by("occurred_at", "pk")
        .values_list("pk", "occurred_at", "action", "target_type", "target_id")
    )
    with cursors.rows(events, chunk_size=1000) as scan:
        for pk, at, action, kind, target in scan:
            yield Receipt(id=pk, occurred_at=at, action=action, target_type=kind, target_id=target)


def _missing(receipts: Iterable[Receipt], recovered: str) -> Iterator[Receipt]:
    for batch in batched(receipts, 1000):
        surviving = set(
            AuditEvent.objects.using(recovered)
            .filter(pk__in=[row.id for row in batch])
            .values_list("pk", flat=True)
        )
        yield from (row for row in batch if row.id not in surviving)


class Command(BaseCommand):
    help = "Read the former source's audit or external NDJSON receipts and list missing activity."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--recovered", choices=connections, required=True)
        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("--since", type=datetime.fromisoformat)
        source.add_argument("--receipts", action="store_true", help="Read saved receipts on stdin.")

    def handle(
        self, *, recovered: str, since: datetime | None, receipts: bool, **_: object
    ) -> None:
        if not receipts and (
            since is None or since.utcoffset() is None or recovered == DEFAULT_DB_ALIAS
        ):
            raise CommandError("Supply distinct database aliases and an aware start timestamp.")
        report = 0
        try:
            require_operator(recovered)
            if not receipts:
                require_operator(DEFAULT_DB_ALIAS)
            with snapshot(recovered):
                if receipts:
                    report = self._emit_receipts(
                        _missing(
                            (
                                Receipt.model_validate_json(line)
                                for line in sys.stdin
                                if line.strip()
                            ),
                            recovered,
                        )
                    )
                elif since is not None:
                    with snapshot(), closing(_audit_receipts(DEFAULT_DB_ALIAS, since)) as source:
                        report = self._emit_receipts(_missing(source, recovered))
        except ValidationError as error:
            raise CommandError("A receipt is missing its ID, timestamp or action.") from error
        except ValueError as error:
            raise CommandError(str(error)) from error
        if receipts:
            self.stderr.write(json.dumps({"missing": report, "evidence": "external_receipts_only"}))
        else:
            self.stderr.write(json.dumps({"missing": report, "evidence": "source_audit"}))

    def _emit_receipts(self, receipts: Iterable[Receipt]) -> int:
        count = 0
        for receipt in receipts:
            self.stdout.write(receipt.model_dump_json())
            count += 1
        return count

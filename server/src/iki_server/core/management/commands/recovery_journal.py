"""Read or transition the recovery-owned authority journal."""

import json
import sys
from argparse import ArgumentParser
from datetime import timedelta
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections
from django.utils import timezone
from pydantic import BaseModel

from iki_server.core import recovery_authority as journal
from iki_server.core import standby_operations, standby_transport
from iki_server.core.standby_metrics import applied_marker


class Change(BaseModel):
    expected_generation: str
    expected_version: str | None = None
    incoming: str | None = None
    disposition: str | None = None
    point: journal.RecoveryPoint | None = None
    reason: str = ""
    failure: journal.StandbyFailure | None = None


class Command(BaseCommand):
    help = "Make a conditional recovery journal transition under recovery credentials."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("provider", choices=("aws", "gcp"))
        parser.add_argument("bucket")
        parser.add_argument("key")
        parser.add_argument("--region")
        parser.add_argument("--operator", help="Name the responsible person or automation service.")
        parser.add_argument("--subscriber", default=DEFAULT_DB_ALIAS, choices=connections)
        parser.add_argument("--subscription")
        parser.add_argument(
            "action",
            choices=(
                "read",
                "initialize",
                "begin-release",
                "applied",
                "verified",
                "degraded",
                "begin-promotion",
                "finish-promotion",
            ),
        )

    def handle(
        self,
        *,
        provider: str,
        bucket: str,
        key: str,
        region: str | None,
        operator: str | None,
        action: str,
        subscriber: str,
        subscription: str | None,
        **_: object,
    ) -> None:
        if provider == "aws" and not region:
            raise CommandError("Provide the AWS Region of the authority bucket.")
        config = {"provider": provider, "bucket": bucket, "key": key, "region": region}
        try:
            standby_operations.warn_unfinished(config, self.stderr.write)
            self._apply(config, action, subscriber, subscription, operator or "")
        except ValueError as error:
            raise CommandError(str(error)) from error

    def _apply(
        self,
        config: dict[str, str | None],
        action: str,
        subscriber: str,
        subscription: str | None,
        operator: str,
    ) -> None:
        if action == "read":
            current, version = journal.read_version(config)
            self.stdout.write(
                json.dumps({"version": version, "authority": current.model_dump(mode="json")})
            )
            return
        change = Change.model_validate_json(sys.stdin.read())
        if action == "initialize":
            record = journal.Authority(
                generation=change.expected_generation, deposed=set(), state="degraded"
            )
            journal.store(config, record, expected=None)
            return
        current, version = journal.read_version(config)
        if version != change.expected_version or current.generation != change.expected_generation:
            raise journal.JournalConflictError("The recovery authority changed.")
        if action == "applied":
            if not subscription or change.point is None:
                raise ValueError("Identify the subscriber and its applied marker.")
            standby_transport.require_operator(subscriber)
            at = applied_marker(subscriber, subscription, UUID(change.point.marker))
            target = timedelta(minutes=30 if config["provider"] == "aws" else 5)
            if at is None or timezone.now() - at > target or at != change.point.cutoff_at:
                raise ValueError("Wait for a durable standby marker within the regional RPO.")
        record = _transition(current, action, change, operator=operator)
        journal.store(config, record, expected=version)


def _transition(
    current: journal.Authority, action: str, change: Change, *, operator: str = ""
) -> journal.Authority:
    point = change.point
    if action == "begin-promotion":
        return journal.begin_promotion(
            current,
            expected_generation=change.expected_generation,
            incoming=change.incoming or "",
            disposition=change.disposition or "",
            operator=operator,
        )
    if current.state == "promoting":
        if action != "finish-promotion" or change.incoming != current.incoming:
            raise ValueError("Finish the active promotion for its recorded recovery generation.")
        return current.model_copy(
            update={
                "generation": current.incoming,
                "state": "degraded",
                "incoming": None,
                "selected": None,
                "pending": None,
                "reading": None,
                "fence_started_at": None,
                "failure": None,
                "detail": "The new writer needs an independently owned standby.",
            }
        )
    if action == "begin-release" and current.state == "current" and point and point.backup:
        return current.model_copy(
            update={
                "state": "migrating",
                "selected": point,
                "pending": None,
                "fence_started_at": timezone.now(),
            }
        )
    if action == "applied" and current.state in {"migrating", "degraded"} and point is not None:
        return current.model_copy(
            update={
                "state": "verifying",
                "pending": point,
                "fence_started_at": None,
                "failure": None,
            }
        )
    if action == "verified" and current.state == "verifying" and point == current.pending:
        return current.model_copy(
            update={
                "state": "current",
                "selected": point,
                "pending": None,
                "detail": "",
                "failure": None,
            }
        )
    if action == "degraded" and change.reason:
        return current.model_copy(
            update={
                "state": "degraded",
                "pending": None,
                "detail": change.reason[:1024],
                "fence_started_at": None,
                "failure": change.failure,
            }
        )
    raise ValueError("The requested transition does not match the recovery journal and evidence.")

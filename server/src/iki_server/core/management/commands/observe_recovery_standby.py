"""Publish lag and slot observations from the recovery side."""

import sys
import time
from argparse import ArgumentParser
from collections import deque
from datetime import datetime, timedelta

from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, close_old_connections, connections
from django.db.utils import DatabaseError
from django.utils import timezone

from iki_server.audit.commands import ServiceCommand
from iki_server.core import recovery_authority as journal
from iki_server.core import standby_credentials, standby_transport
from iki_server.core.backup_health import LockedReading, recovery_standby_backups
from iki_server.core.standby_metrics import apply_stalled, observe_growth, sample


class Command(ServiceCommand):
    service = "observe_recovery_standby"
    help = "Observe the standby every 30 seconds and publish samples in the recovery journal."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("provider", choices=("aws", "gcp"))
        parser.add_argument("bucket")
        parser.add_argument("key")
        parser.add_argument("--region")
        parser.add_argument("--standby", choices=connections, required=True)
        parser.add_argument("--slot", required=True)
        parser.add_argument("--publisher-secret", required=True)
        parser.add_argument("--publisher-secret-version", required=True)
        parser.add_argument("--publisher-ca-sha256", required=True)
        parser.add_argument("--database")
        parser.add_argument("--vault")
        parser.add_argument("--database-arn")
        parser.add_argument("--project")
        parser.add_argument("--backup-plan")
        parser.add_argument("--window-days", type=int, default=35)
        parser.add_argument("--once", action="store_true")

    def handle(
        self,
        *,
        provider: str,
        bucket: str,
        key: str,
        region: str | None,
        standby: str,
        slot: str,
        publisher_secret: str,
        publisher_secret_version: str,
        publisher_ca_sha256: str,
        database: str | None,
        vault: str | None,
        database_arn: str | None,
        project: str | None,
        backup_plan: str | None,
        window_days: int,
        once: bool,
        **_: object,
    ) -> None:
        if standby == DEFAULT_DB_ALIAS or (provider == "aws" and not region):
            raise CommandError("Configure independent database connections and the bucket Region.")
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            standby_transport.require_operator(standby)
            conninfo = standby_credentials.connection_string(
                sys.stdin.read().strip(), provider, publisher_secret, publisher_secret_version
            )
        except ValueError as error:
            raise CommandError(str(error)) from error
        config = {"provider": provider, "bucket": bucket, "key": key, "region": region}
        if (database or vault) and not (
            database and vault and (database_arn if provider == "aws" else project and backup_plan)
        ):
            raise CommandError("Provide the recovery database, vault and provider backup inputs.")
        if not 7 <= window_days <= 35:
            raise CommandError("Configure 7 to 35 days of recovery retention.")
        protection = {
            "provider": provider,
            "region": region,
            "database": database,
            "project": project,
            "recoveryCopy": {"vault": vault, "plan": backup_plan, "databaseArn": database_arn},
        }
        window: deque[journal.StandbyReading] = deque()
        checked_at: datetime | None = None
        locked = LockedReading()
        while True:
            close_old_connections()
            current, version = journal.read_version(config)
            if current.state != "promoting":
                try:
                    reading = sample(DEFAULT_DB_ALIAS, standby, slot)
                except DatabaseError:
                    reading = journal.StandbyReading(observed_at=timezone.now())
                try:
                    standby_transport.check_publisher(
                        conninfo, ca_sha256=publisher_ca_sha256, provider=provider
                    )
                except ValueError:
                    reading.publisher_auth_ok = False
                else:
                    reading.publisher_auth_ok = True
                if current.state == "migrating":
                    window.clear()
                else:
                    reading.falling_behind = observe_growth(window, reading)
                    reading.apply_stalled = apply_stalled(window, reading)
                if vault:
                    now = timezone.now()
                    if checked_at is None or now - checked_at >= timedelta(minutes=5):
                        locked = recovery_standby_backups(protection, now)
                        checked_at = now
                    reading.locked_at = locked.point
                    reading.locked_window_days = locked.days
                    reading.lock_target_days = window_days
                updates: dict[str, object] = {"reading": reading}
                failure = _failure(current, reading)
                if failure:
                    updates.update(state="degraded", pending=None, failure=failure)
                try:
                    journal.store(config, current.model_copy(update=updates), expected=version)
                except journal.JournalConflictError:
                    if once:
                        raise CommandError(
                            "The recovery authority changed. Retry sampling."
                        ) from None
            close_old_connections()
            if once:
                return
            time.sleep(journal.POLL_SECONDS)


def _failure(
    current: journal.Authority, reading: journal.StandbyReading
) -> journal.StandbyFailure | None:
    if reading.slot == "lost":
        return "standby_slot_lost"
    # A release intentionally pauses apply and modifies the two catalogs in sequence.
    if current.state == "migrating" or reading.subscriber_unreadable:
        return None
    if reading.relation_missing:
        return "standby_relation_missing"
    if reading.apply_errors and reading.subscription_enabled is False:
        return "standby_apply_stalled"
    previous = current.reading
    # PostgreSQL counts an abrupt WAL connection loss as an apply error too.
    # Allow the native worker to reconnect. Repeated errors without marker
    # progress on a reachable, publishing source call for a replacement.
    reading.apply_retry_pending = bool(
        previous
        and not reading.source_heartbeat_missing
        and timedelta() < reading.observed_at - previous.observed_at <= journal.STALE_AFTER
        and reading.applied_at == previous.applied_at
        and reading.apply_errors > previous.apply_errors
    )
    if reading.apply_retry_pending and previous and previous.apply_retry_pending:
        return "standby_apply_stalled"
    return None

"""Turn measured WAL generation into a provider flag and source storage reserve."""

import json
from argparse import ArgumentParser
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from iki_server.core.recovery_standby import WalReserve


class Command(BaseCommand):
    help = "Calculate max_slot_wal_keep_size and the source's required spare storage."

    def add_arguments(self, parser: ArgumentParser) -> None:
        for arg in (
            "busiest-72h-bytes",
            "planned-bytes-per-second",
            "burst-bytes",
            "checkpoint-bytes",
            "provider-min-mib",
            "provider-max-mib",
            "available-source-bytes",
            "seed-and-retry-hours",
        ):
            parser.add_argument(f"--{arg}", type=int, required=True)

    def handle(
        self,
        *,
        busiest_72h_bytes: int,
        planned_bytes_per_second: int,
        burst_bytes: int,
        checkpoint_bytes: int,
        provider_min_mib: int,
        provider_max_mib: int,
        available_source_bytes: int,
        seed_and_retry_hours: int,
        **_: object,
    ) -> None:
        try:
            reserve = WalReserve.plan(
                busiest_72h_bytes=busiest_72h_bytes,
                planned_bytes_per_second=planned_bytes_per_second,
                forecast_seed_and_retry=timedelta(hours=seed_and_retry_hours),
                burst_bytes=burst_bytes,
                checkpoint_bytes=checkpoint_bytes,
                provider_min_mib=provider_min_mib,
                provider_max_mib=provider_max_mib,
            )
        except ValueError as error:
            raise CommandError(str(error)) from error
        if available_source_bytes < reserve.source_headroom_bytes:
            raise CommandError("Increase source disk headroom and its autoscaling ceiling.")
        self.stdout.write(
            json.dumps(
                {
                    "max_slot_wal_keep_size_mib": reserve.slot_keep_mib,
                    "source_headroom_bytes": reserve.source_headroom_bytes,
                    "retention_hours": reserve.horizon.total_seconds() / 3600,
                }
            )
        )

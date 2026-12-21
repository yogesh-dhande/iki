"""Compare published data after pinning a common snapshot under a brief fence."""

from argparse import ArgumentParser

from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, connections

from iki_server.audit.commands import OperatorCommand
from iki_server.core import recovery_authority as journal
from iki_server.core import standby_transport, standby_verify
from iki_server.core.standby_operations import recorded


class Command(OperatorCommand):
    help = "Scan a common source and recovery snapshot and report any differences."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--standby", choices=connections, required=True)
        parser.add_argument("--publication", required=True)
        parser.add_argument("--apply-timeout", type=float, default=10)
        parser.add_argument("--scan-timeout", type=int, default=7200)
        parser.add_argument("--provider", choices=("aws", "gcp"))
        parser.add_argument("--bucket")
        parser.add_argument("--key")
        parser.add_argument("--region")

    @recorded
    def handle(
        self,
        *args: object,
        standby: str,
        publication: str,
        apply_timeout: float,
        scan_timeout: int,
        provider: str | None,
        bucket: str | None,
        key: str | None,
        region: str | None,
        **options: object,
    ) -> None:
        if apply_timeout <= 0 or scan_timeout <= 0:
            raise CommandError("Timeouts must be positive.")
        config = {"provider": provider, "bucket": bucket, "key": key, "region": region}
        generation = point = None
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            standby_transport.require_operator(standby)
            if provider:
                if not bucket or not key or (provider == "aws" and not region):
                    raise ValueError("Supply the recovery authority bucket, key and Region.")
                current, _ = journal.read_version(config)
                if current.state != "verifying" or current.pending is None:
                    raise ValueError("The recovery journal has no standby awaiting verification.")
                generation, point = current.generation, current.pending
            with standby_verify.matching_snapshots(
                standby, apply_timeout=apply_timeout, scan_timeout=scan_timeout
            ) as marker:
                self.stderr.write(f"Source and standby snapshots pinned at {marker}.")
                self.stderr.flush()
                report = standby_verify.compare(marker, standby, publication)
            if generation is not None and point is not None:
                journal.finish_verification(
                    config,
                    generation=generation,
                    point=point,
                    differences=report.differences,
                    failure=report.failure,
                )
        except (ValueError, TimeoutError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(report.model_dump_json())
        if report.differences:
            raise CommandError("The standby failed verification and requires reseeding.")

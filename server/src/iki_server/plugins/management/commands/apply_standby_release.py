"""Apply the approved forward migration plan to a publisher and its recovery standby."""

import json
import sys
from argparse import ArgumentParser
from functools import partial
from uuid import UUID

from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, connection, connections
from django.db.migrations.executor import MigrationExecutor
from pydantic import BaseModel

from iki_server.audit.commands import OperatorCommand
from iki_server.core import read_only, recovery, recovery_mode, standby_drain, standby_transport
from iki_server.core import recovery_authority as journal
from iki_server.core.standby_operations import recorded
from iki_server.core.standby_publisher import configure_publication
from iki_server.plugins import deploy, standby_release


class Approval(BaseModel):
    generation: str
    retained_point: journal.RecoveryPoint
    steps: list[tuple[str, str]]


class Command(OperatorCommand):
    help = "Run an approved forward plan with the retained recovery cutoff. Read approval on stdin."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--standby", choices=connections, required=True)
        for option in ("subscription", "publication", "reader", "bucket", "key"):
            parser.add_argument(f"--{option}", required=True)
        parser.add_argument("--provider", choices=("aws", "gcp"), required=True)
        parser.add_argument("--region")
        parser.add_argument("--app-role", required=True)
        parser.add_argument("--apply-timeout", type=int, default=60)

    @recorded
    def handle(
        self,
        *args: object,
        standby: str,
        subscription: str,
        publication: str,
        reader: str,
        bucket: str,
        key: str,
        provider: str,
        region: str | None,
        apply_timeout: int,
        app_role: str,
        **_: object,
    ) -> None:
        if provider == "aws" and not region:
            raise CommandError("Supply the AWS Region of the recovery authority bucket.")
        if apply_timeout <= 0:
            raise CommandError("The apply timeout must be positive.")
        config = {"provider": provider, "bucket": bucket, "key": key, "region": region}
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            standby_transport.require_operator(standby)
            if (
                read_only.reason() in ("", read_only.DEPOSED_REASON)
                or not recovery_mode.reason()
                or standby_drain.current() is None
            ):
                raise CommandError(
                    "Enable maintenance and pause dispatch before applying the release."
                )
            approval = Approval.model_validate_json(sys.stdin.read())
            executor = MigrationExecutor(connection)
            plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
            if (
                any(backwards for _, backwards in plan)
                or [(migration.app_label, migration.name) for migration, _ in plan]
                != approval.steps
            ):
                raise CommandError("The source's migration plan differs from the approved plan.")

            def preserve(_marker: UUID) -> None:
                current, _version = journal.read_version(config)
                if (
                    current.state != "migrating"
                    or current.generation != approval.generation
                    or current.selected != approval.retained_point
                    or not approval.retained_point.backup
                ):
                    raise CommandError("The approved prior cutoff is no longer selected.")

            def finalize() -> None:
                report = deploy.migrate_deployment(
                    app_role=app_role, applied_before_finalize=approval.steps
                )
                # The final marker must cover this source event on the standby.
                recovery.finish(None, "", word_indexes=report.synced.word_indexes)

            marker = standby_release.apply(
                standby=standby,
                subscription=subscription,
                plan=plan,
                update_publication=partial(configure_publication, publication, reader),
                preserve=preserve,
                apply_timeout=apply_timeout,
                finalize=finalize,
            )
        except (ValueError, TimeoutError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(json.dumps({"applied_marker": str(marker)}))

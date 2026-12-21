"""``iki-server sync_plugins``: triggers, HRID sequences, comments and views for installed plugins.

``migrate_deployment`` does this in its transaction on every deploy (ADR 0134). Run it
alone to make them again outside a deploy. See :mod:`iki_server.plugins.sync`.
"""

from typing import Any

from django.core.management.base import CommandError, CommandParser

from iki_server.audit import log as audit
from iki_server.audit.commands import OperatorCommand
from iki_server.core import recovery
from iki_server.entities import constraints, narrowings, targets
from iki_server.plugins import physical, sync
from iki_server.plugins.deploy import DeployError
from iki_server.reviews import sync as reviews


class Command(OperatorCommand):
    help = "Make the installed plugins' triggers, HRID sequences, comments and analyst views."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--analyst-role",
            help="A Postgres role to give read-only access to the views (or IKI_DB_ANALYST_ROLE).",
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        analyst = options.get("analyst_role") or sync.analyst_role()
        if analyst and (problem := sync.check_analyst(analyst)):
            raise CommandError(problem)
        try:
            with recovery.deploy_lock(), audit.cli():
                indexes = physical.prepare(sync.word_index_plan())
                report = sync.sync(analyst, word_indexes=indexes)
                audit.record("deployment.plugins_synced", data={"analyst": analyst})
        except (
            DeployError,
            constraints.Clash,
            narrowings.Unfit,
            targets.Mismatch,
            reviews.Changed,
            physical.PhysicalError,
            recovery.RecoveryError,
        ) as error:
            raise CommandError(str(error)) from None
        for line in sync.describe(report):
            self.stdout.write(line)

"""``iki-server migrate_deployment``: migrate the database to this build, forwards or back.

The Helm migrate Job runs it as the migrator, in place of ``migrate``,
``sync_plugins`` and ``grant_app_privileges``: after Iki's own migrations, it does
the three in one transaction (ADR 0134). See :mod:`iki_server.plugins.deploy`.
"""

from typing import Any

from django.conf import settings
from django.core.management.base import CommandError, CommandParser

from iki_server.audit import delivery, transport
from iki_server.audit.commands import OperatorCommand
from iki_server.core import recovery
from iki_server.core.management.commands.grant_app_privileges import app_role, wait_for
from iki_server.core.postgresql import version
from iki_server.entities import constraints, narrowings
from iki_server.plugins import physical, sync, upgrade_preflight
from iki_server.plugins.deploy import KEPT_NOTHING, DeployError, Report, migrate_deployment
from iki_spec import naming


class Command(OperatorCommand):
    help = (
        "Migrate the database to this build: reverse plugin migrations it lacks, migrate, "
        "sync the plugins and grant the app role its privileges, in one transaction."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--require-recovery", action="store_true")
        parser.add_argument("--recovery-evidence", default="")
        parser.add_argument("--deployment-image", default="")
        parser.add_argument(
            "--deployment-preflight", default="", help="Approved JSON for this exact hop."
        )
        parser.add_argument("--recovery-override-reason", default="")
        parser.add_argument("--recovery-override-operator", default="")
        parser.add_argument(
            "--acknowledge-preflight",
            action="append",
            default=[],
            metavar="DIGEST",
            help="Acknowledge the preflight findings for this candidate digest (repeatable).",
        )
        parser.add_argument(
            "--role", help="The app's Postgres role (or IKI_DB_APP_ROLE, or IKI_APP_DATABASE_URL)."
        )
        parser.add_argument(
            "--no-grant",
            action="store_true",
            help="Grant no app role anything: for a database with one role, such as a test's.",
        )
        parser.add_argument(
            "--timeout",
            type=float,
            default=120,
            help="Seconds to wait for the app's role to exist (an operator may be creating it).",
        )
        parser.add_argument(
            "--analyst-role",
            help="A Postgres role to give read-only access to the views (or IKI_DB_ANALYST_ROLE).",
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        role = None
        if not options["no_grant"]:
            try:
                role = app_role(options.get("role"))
            except CommandError as error:
                raise CommandError(
                    f"{error} Or pass --no-grant for a database with one role."
                ) from None
        try:
            version.require_supported()
            if role is not None:
                wait_for(role, options["timeout"], self.stderr)
            analyst = options.get("analyst_role") or sync.analyst_role()
            if analyst and (problem := sync.check_analyst(analyst)):
                raise CommandError(problem)
            require_preflight = settings.IKI_ENVIRONMENT not in {"dev", "test", "build"}
            if (
                require_preflight
                or options["deployment_image"]
                or options["deployment_preflight"]
                or options["require_recovery"]
                or options["recovery_evidence"]
                or options["recovery_override_reason"]
                or options["recovery_override_operator"]
            ):
                with recovery.deploy_lock():
                    image = options["deployment_image"]
                    if settings.IKI_DEPLOYMENT_IMAGE and image != settings.IKI_DEPLOYMENT_IMAGE:
                        raise DeployError(
                            "The migration image differs from the configured deployment image."
                        )
                    # Proved from the database and this build, before anything runs.
                    same = upgrade_preflight.unchanged(image)
                    index_plan = upgrade_preflight.guard_apply(
                        options["deployment_preflight"],
                        image,
                        required=require_preflight,
                        unchanged=same is not None,
                    )
                    attempt = recovery.authorize(
                        filename=options["recovery_evidence"],
                        image=options["deployment_image"],
                        override_reason=options["recovery_override_reason"],
                        operator=options["recovery_override_operator"],
                        unchanged=same,
                        word_index_plan=sync.word_index_plan()
                        if index_plan is None
                        else index_plan,
                    )
                    if attempt is not None and attempt.action == recovery.UNCHANGED:
                        self.stdout.write(
                            "Nothing to migrate: this is the build the database last finished "
                            "deploying, so it needs no recovery point."
                        )
                    if attempt is not None:
                        delivery.migrate(attempt)
                        self.stdout.write(f"Deployment audit record {attempt.pk}.")
                    report = self._migrate(role, analyst, options)
                    recovery.finish(
                        attempt,
                        options["deployment_image"],
                        word_indexes=report.synced.word_indexes,
                    )
            else:
                with recovery.deploy_lock():
                    report = self._migrate(role, analyst, options)
                    recovery.finish(None, "", word_indexes=report.synced.word_indexes)
            delivery.migrate()
        except (
            transport.StreamError,
            recovery.RecoveryError,
            version.UnsupportedPostgreSQLVersionError,
        ) as error:
            raise CommandError(str(error)) from error
        except DeployError as error:
            raise CommandError(str(error)) from None
        except (constraints.Clash, narrowings.Unfit, physical.PhysicalError) as error:
            raise CommandError(f"{error}\n{KEPT_NOTHING}") from None
        for line in report.purged:
            self.stdout.write(f"  Purged {line}")
        for app, name in report.reversed:
            self.stdout.write(f"  Reversed {_plugin(app)} {name} (rolled back)")
        for app, name in report.archived:
            self.stdout.write(
                f"  Kept a copy of {_plugin(app)} {name}, to reverse it on a rollback"
            )
        for line in sync.describe(report.synced):
            self.stdout.write(line)
        for statement in report.granted:
            self.stdout.write(f"  {statement}")
        if role:
            self.stdout.write(f"Granted app privileges to {role}.")
        self.stdout.write(
            "The database matches this build: the plugins' migrations, their guards, views "
            "and grants committed in one transaction."
        )

    def _migrate(self, role: str | None, analyst: str | None, options: dict[str, Any]) -> Report:
        return migrate_deployment(
            self.stdout,
            app_role=role,
            analyst_role=analyst,
            acknowledge_preflight=options["acknowledge_preflight"],
        )


def _plugin(label: str) -> str:
    """The plugin an app label is, by name: ``iki/protein`` for ``iki__protein``."""
    return naming.plugin_of_label(label) or label

"""Control a recovery-owned native subscription."""

import sys
from argparse import ArgumentParser
from typing import Any
from uuid import UUID

from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections, transaction
from psycopg import Cursor, Error

from iki_server.audit.commands import OperatorCommand
from iki_server.core import standby_credentials, standby_subscription, standby_transport
from iki_server.core.standby_operations import recorded


class Command(OperatorCommand):
    help = "Start a recovery standby from a quiet-window seed, or detach it for promotion."

    def add_arguments(self, parser: ArgumentParser) -> None:
        commands = parser.add_subparsers(dest="action", required=True)
        for action in ("create-seed", "rotate-publisher"):
            use = commands.add_parser(action)
            use.add_argument("--subscription", required=True)
            use.add_argument("--publication", required=True)
            use.add_argument("--slot", required=True)
            use.add_argument("--provider", required=True, choices=("aws", "gcp"))
            use.add_argument("--secret", required=True)
            use.add_argument("--secret-version", required=True)
            use.add_argument("--ca-sha256", required=True)
            use.add_argument("--worker-ca")
        issue = commands.add_parser("issue-publisher")
        issue.add_argument("--provider", required=True, choices=("aws", "gcp"))
        issue.add_argument("--secret", required=True)
        issue.add_argument("--role", required=True)
        start = commands.add_parser("start-seed")
        start.add_argument("--subscription", required=True)
        start.add_argument("--slot", required=True)
        start.add_argument("--before", required=True, type=UUID)
        start.add_argument("--after", required=True, type=UUID)
        start.add_argument("--origin-lsn", required=True)
        detach = commands.add_parser("detach")
        detach.add_argument("--subscription", required=True)

    @recorded
    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django options
        try:
            standby_transport.require_operator(DEFAULT_DB_ALIAS)
            if options["action"] == "issue-publisher":
                self._issue(options["provider"], options["secret"], options["role"])
            elif options["action"] in {"create-seed", "rotate-publisher"}:
                operation = (
                    standby_subscription.create_seed
                    if options["action"] == "create-seed"
                    else standby_subscription.rotate_publisher
                )
                try:
                    mode = operation(
                        options["subscription"],
                        publication=options["publication"],
                        slot=options["slot"],
                        conninfo=standby_credentials.connection_string(
                            sys.stdin.read().strip(),
                            options["provider"],
                            options["secret"],
                            options["secret_version"],
                        ),
                        ca_sha256=options["ca_sha256"],
                        worker_ca=options["worker_ca"],
                        provider=options["provider"],
                    )
                    self.stdout.write(f"Standby publisher TLS mode is {mode}.")
                except (DatabaseError, Error):
                    raise CommandError(
                        "Could not configure the standby connection. Inspect the recovery database."
                    ) from None
            elif options["action"] == "start-seed":
                standby_subscription.start_seed(
                    options["subscription"],
                    before=options["before"],
                    after=options["after"],
                    slot=options["slot"],
                    origin_lsn=options["origin_lsn"],
                )
            else:
                standby_subscription.detach(options["subscription"])
        except (ValueError, TimeoutError) as error:
            raise CommandError(str(error)) from error

    def _issue(self, provider: str, secret: str, role: str) -> None:
        """Assign a generated verifier to a dedicated login on the source."""
        source = connections[DEFAULT_DB_ALIAS]
        standby_transport.check_source(source.connection, provider)
        with source.cursor() as cursor:
            cursor.execute(
                "SELECT rolcanlogin "
                "AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls) "
                "AND (rolreplication OR EXISTS (SELECT FROM pg_roles r "
                "WHERE r.rolname = 'rds_replication' AND pg_has_role(p.oid, r.oid, 'MEMBER'))) "
                "AND NOT EXISTS (SELECT FROM pg_roles r WHERE r.rolname IN "
                "('rds_iam', 'cloudsqliamuser', 'cloudsqliamserviceaccount', 'cloudsqlsuperuser') "
                "AND pg_has_role(p.oid, r.oid, 'MEMBER')) FROM pg_roles p WHERE p.rolname = %s",
                [role],
            )
            if cursor.fetchone() != (True,):
                raise ValueError(
                    "Use a dedicated publisher login without administrator or IAM roles."
                )
            password, version = standby_credentials.issue(provider, secret)
            verifier = source.connection.pgconn.encrypt_password(
                password.encode(), role.encode(), b"scram-sha-256"
            ).decode()
        try:
            with source.cursor() as cursor:
                cursor.execute(
                    "SELECT current_setting('log_parameter_max_length'), "
                    "current_setting('log_parameter_max_length_on_error')"
                )
                if cursor.fetchone() != ("0", "0"):
                    raise ValueError(
                        "Set both source bind logging limits to zero before issuing credentials."
                    )
            with transaction.atomic(), Cursor(source.connection) as cursor:
                cursor.execute("SELECT set_config('iki.publisher_role', %s, true)", [role])
                cursor.execute("SELECT set_config('iki.publisher_verifier', %s, true)", [verifier])
                cursor.execute("""
                        DO $issue$
                        BEGIN
                            EXECUTE format('ALTER ROLE %I PASSWORD %L',
                                current_setting('iki.publisher_role'),
                                current_setting('iki.publisher_verifier'));
                        EXCEPTION WHEN OTHERS THEN
                            RAISE EXCEPTION 'Could not set the publisher login verifier.';
                        END $issue$
                        """)
                standby_transport.grant_publisher_policy_check(cursor, role, provider)
        except (DatabaseError, Error):
            raise CommandError("Could not set the publisher login verifier.") from None
        self.stdout.write(version)

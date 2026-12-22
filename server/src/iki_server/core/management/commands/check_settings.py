"""``iki-server check_settings``: whether Iki could run with this pod's settings (ADR 0393).

The single-machine installer runs it in a short-lived pod that has a change's new settings,
before Iki uses them. It changes nothing but a test file it writes to the store and deletes,
sends nothing but a test message to the address the operator gives, and prints a JSON report
whose problems hold no address, login or server message.
"""

import json
import uuid
from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from iki_server.core import installer_settings


class Command(BaseCommand):
    # What's checked is the services, in a pod that never serves anyone.
    requires_system_checks = ()
    help = "Check the external services this pod's settings name, as JSON (schema_version 1)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--database", action="store_true", help="Check the database's roles.")
        parser.add_argument("--files", action="store_true", help="Check the object store.")
        parser.add_argument(
            "--lock", type=int, help="Whether another session holds this advisory lock here."
        )
        parser.add_argument(
            "--marker", type=uuid.UUID, help="Whether this recovery marker is in the database."
        )
        parser.add_argument(
            "--email-to", help="Send a test message to this address through the mail server."
        )
        parser.add_argument(
            "--operator", default="", help="Who changes the settings, for the test message."
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        report = installer_settings.check(
            database=options["database"],
            files=options["files"],
            lock=options["lock"],
            marker=options["marker"],
            email_to=options["email_to"],
            operator=options["operator"],
        )
        self.stdout.write(json.dumps(report))

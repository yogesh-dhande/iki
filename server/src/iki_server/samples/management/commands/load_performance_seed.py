"""Load the shared synthetic performance seed into a disposable deployment."""

import json
from typing import Any

from django.core.management.base import CommandError, CommandParser

from iki_server.accounts.models import Kind, User
from iki_server.audit.commands import ServiceCommand
from iki_server.samples import performance


class Command(ServiceCommand):
    service = "iki-load-performance-seed"
    help = "Load the shared large performance dataset and grant an existing person access."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--for", dest="email", required=True, help="Existing user's email.")

    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        person = User.objects.filter(email__iexact=options["email"], kind=Kind.PERSON).first()
        if person is None:
            raise CommandError("Nobody here has that email address.")
        try:
            loaded = performance.load(person)
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(json.dumps(loaded.as_json()))

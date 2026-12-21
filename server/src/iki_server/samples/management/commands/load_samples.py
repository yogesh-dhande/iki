"""Load sample data to try Iki with, into a project of its own (iki_server.samples)."""

import json
from typing import Any

from django.core.management.base import CommandError, CommandParser

from iki_server.accounts.models import Kind, User
from iki_server.audit import log as audit
from iki_server.audit.commands import OperatorCommand
from iki_server.org.services import Refused
from iki_server.samples import loading as samples


class Command(OperatorCommand):
    help = (
        "Load a sample into a project of its own, in a registry named for it that no team "
        "is offered for new projects. Running it again changes nothing that's there."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--sample", default=samples.DEFAULT, choices=sorted(samples.SAMPLES), help="which"
        )
        parser.add_argument(
            "--for",
            dest="for_email",
            default="",
            help="an Org Admin's email: they join the project and its notebook entries are "
            "written. Default: the personal installation's owner, once they've signed in.",
        )
        parser.add_argument("--json", action="store_true", help="report as one JSON object")

    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        person = None
        if options["for_email"]:
            person = User.objects.filter(
                email__iexact=options["for_email"], kind=Kind.PERSON
            ).first()
            if person is None:
                raise CommandError("Nobody here has that email address.")
        try:
            with audit.cli():
                loaded = samples.load(options["sample"], for_user=person)
        except Refused as refusal:
            raise CommandError(str(refusal)) from None
        if options["json"]:
            self.stdout.write(json.dumps(loaded.as_json()))
            return
        where = f"project {loaded.project.name} (registry {loaded.registry.name})"
        if loaded.archived:
            message = f"The sample {loaded.title} is already loaded in {where}; it's archived."
        elif loaded.created:
            message = f"Loaded the sample {loaded.title} into {where}."
        elif loaded.finished:
            message = f"Finished loading the sample {loaded.title} in {where}."
        else:
            message = f"The sample {loaded.title} is already loaded in {where}."
        if not loaded.complete and not loaded.archived:
            message += (
                " Its notebook entries are written when the owner first signs in, or run this "
                "again with --for an Org Admin's email."
            )
        self.stdout.write(message)

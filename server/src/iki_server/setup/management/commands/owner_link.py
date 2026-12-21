"""``iki-server owner_link``: a new invitation for a personal installation's owner.

Before setup completes, it replaces the first owner's unused invitation, which expired or
was lost. After, it lets the owner replace a lost passkey: the new one replaces the old
and ends the owner's sessions (ADR 0358's amendment). It writes the code to a new private
file, never to the terminal; the installer turns it into the link it prints
(``{IKI_PUBLIC_URL}/accounts/passkey/setup/#code=...``). Being able to run it in the
deployment is the authority it needs, and the audit log records each invitation.
"""

import os
from pathlib import Path
from typing import Any

from django.core.management.base import CommandError, CommandParser
from django.db import transaction

from iki_server.audit import log as audit
from iki_server.audit.commands import OperatorCommand
from iki_server.setup import bootstrap, personal


class Command(OperatorCommand):
    help = "Invite a personal installation's owner to set up or replace their passkey."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--invitation-out",
            required=True,
            help="Create this private file for the invitation code.",
        )

    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        path = Path(options["invitation_out"])
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise CommandError("Could not create the private invitation file.") from None
        try:
            with audit.cli(), transaction.atomic(), os.fdopen(fd, "w") as stream:
                invitation, token, replacing = personal.owner_link()
                stream.write(token + "\n")
        except (bootstrap.BootstrapRefusedError, OSError) as error:
            path.unlink()
            if isinstance(error, bootstrap.BootstrapRefusedError):
                raise CommandError(str(error)) from None
            raise CommandError("Could not write the private invitation file.") from None
        except BaseException:
            path.unlink()
            raise
        what = "replace their passkey" if replacing else "set up a passkey"
        self.stdout.write(f"Owner invited to {what} until {invitation.expires_at.isoformat()}.")

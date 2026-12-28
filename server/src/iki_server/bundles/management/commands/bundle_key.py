"""``iki-server bundle_key``: makes a bundle signing key, or prints this deployment's.

Bundles carry entities between deployments, signed by the one that made them (ADR 0096).
With no options it makes a new key and prints only it on standard output, for the
deployment's secret (``IKI_BUNDLE_SIGNING_KEY``)::

    iki-server bundle_key > key
    kubectl create secret generic iki-bundle-key -n iki --from-file=key

The public key goes to standard error. ``--public`` prints this deployment's public key,
named by the deployment's ID (ADR 0380), for the deployments that import its bundles to
list as trusted: ``<deployment-id>=ed25519:...``. ``--history`` prints every key it has
signed with, oldest first, with when it began and stopped (ADR 0425): what to archive, so
a bundle signed with a retired key can be checked against it, whenever it's read.
"""

import sys
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.bundles import keys
from iki_server.core import identity


class Command(BaseCommand):
    help = "Make a bundle signing key (printed alone on standard output), or print the public key."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--public",
            action="store_true",
            help="Print this deployment's public key, for others to trust its bundles.",
        )
        parser.add_argument(
            "--history",
            action="store_true",
            help="Print every key this deployment has signed with, and when.",
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        if options["history"]:
            from iki_server.bundles import signing

            here = identity.current()
            found = signing.history()
            if not found:
                sys.stderr.write(
                    "It hasn't signed anything yet: its first bundle records its key.\n"
                )
            for k in found:
                since, until = k["first_signed_at"], k["retired_at"]
                state = f"retired {until.isoformat()}" if until else "signing now"
                self.stdout.write(
                    f"{here.id}={k['key']}  first signed {since.isoformat()}, {state}"
                )
            return
        if options["public"]:
            if not settings.IKI_BUNDLE_SIGNING_KEY:
                raise CommandError(
                    "This deployment has no bundle signing key (IKI_BUNDLE_SIGNING_KEY)."
                )
            public = keys.public_text(keys.private_key(settings.IKI_BUNDLE_SIGNING_KEY))
            here = identity.current()
            # By ID: every personal install's environment is "personal" (ADR 0380).
            self.stdout.write(f"{here.id}={public}")
            sys.stderr.write(f"{here.label}: its bundles name it {here.id}.\n")
            return
        private, public = keys.generate()
        self.stdout.write(private)
        sys.stderr.write(
            f"Its public key is {public}.\n"
            "Store the key above in this deployment's secret (IKI_BUNDLE_SIGNING_KEY). "
            "Deployments that import its bundles list the public key as trusted "
            f"(IKI_BUNDLE_TRUSTED_KEYS: {identity.deployment_id()}={public}).\n"
        )

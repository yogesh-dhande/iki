"""Which deployment this is (ADR 0380): a stable ID, and a label people recognise.

The ID is generated once, by the first migration, and kept in the database: it is the
same after an upgrade, and a restored copy of the database is the same deployment. It's
the ID the usage journal has always carried (ADR 0345). The environment's name
(``IKI_ENVIRONMENT``) isn't unique: every personal install is ``personal``, and an
installer's server is named by its hostname's first label. So what another deployment
brought here is matched to where it came from by the ID, and the label, the organization's
or owner's name with the host, is what people read.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings


@dataclass(frozen=True)
class Identity:
    #: The deployment's ID, a UUID as text.
    id: str
    #: Its name and host, for people: "Raman lab notebook (localhost:8460)".
    label: str
    #: Its environment's name (``IKI_ENVIRONMENT``), which older bundles name it by.
    name: str


def deployment_id() -> str:
    from iki_server.core.models import UsageJournal

    journal, _ = UsageJournal.objects.get_or_create(pk=1)
    return str(journal.deployment_id)


def label() -> str:
    """The organization's name, or a personal install's owner's, with the host it answers
    at: what someone who has used it recognises. Signed files keep it, so it's never cut:
    the bundle format's ``deploymentLabel`` holds the longest name and host Iki accepts."""
    from iki_server.setup.models import Installation, PersonalPasskey

    installation = Installation.objects.filter(pk=1).first()
    who = installation.organization_name.strip() if installation else ""
    if installation is not None and installation.is_personal and not who:
        owner = (
            PersonalPasskey.objects.select_related("owner")
            .filter(installation=installation)
            .first()
        )
        if owner is not None:
            who = f"{owner.owner.name}'s personal Iki"
    host = urlsplit(settings.IKI_PUBLIC_URL).netloc or "no address set"
    who = who or f"Iki {settings.IKI_ENVIRONMENT}"
    return f"{who} ({host})"


def current() -> Identity:
    return Identity(id=deployment_id(), label=label(), name=str(settings.IKI_ENVIRONMENT))

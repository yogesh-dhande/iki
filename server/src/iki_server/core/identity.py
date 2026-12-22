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

#: The longest a label is: it's kept where a deployment's name was (100 characters).
LABEL_LENGTH = 100


@dataclass(frozen=True)
class Identity:
    #: The deployment's ID, a UUID as text.
    id: str
    #: Its name and host, for people: "Raman lab notebook (localhost:8460)".
    label: str
    #: Its environment's name (``IKI_ENVIRONMENT``), which older bundles name it by.
    name: str


class MissingDeploymentIdError(RuntimeError):
    """The row holding the deployment's ID isn't in the database."""


def deployment_id() -> str:
    """This deployment's ID, as the first migration made it. Never made here: an ID made on
    demand would be new whenever the row was missing, and lost with a transaction that rolls
    back, so its bundles and signatures would name a deployment that doesn't exist."""
    from iki_server.core.models import UsageJournal

    try:
        found = UsageJournal.objects.values_list("deployment_id", flat=True).get(pk=1)
    except UsageJournal.DoesNotExist:
        raise MissingDeploymentIdError(
            "This deployment's ID is missing: the database has no usage journal row "
            "(iki_usage_journal), which its migrations make. Run the migrations "
            "(migrate_deployment) before Iki signs, exports or imports anything."
        ) from None
    return str(found)


def label() -> str:
    """The organization's name, or a personal install's owner's, with the host it answers
    at: what someone who has used it recognises."""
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
    host = host[:40]
    return f"{who[: LABEL_LENGTH - len(host) - 3].rstrip()} ({host})"


def current() -> Identity:
    return Identity(id=deployment_id(), label=label(), name=str(settings.IKI_ENVIRONMENT))

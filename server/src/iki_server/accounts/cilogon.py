"""CILogon brokers many upstream identity providers behind one issuer (ADR 0402).

The lab names who can sign in: the upstream providers, by the ``idp`` CILogon sends, and
email domains whose addresses the ID token verifies. Nobody else gets in.
"""

import re
from typing import Any
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import DomainNameValidator

#: The most entries a deployment can allow.
MOST = 200


def is_provider(entry: str) -> bool:
    """An upstream provider's ID, such as ``https://idp.example.edu/idp/shibboleth`` or
    ``urn:mace:incommon:example.edu``, rather than an email domain."""
    return ":" in entry


def parse(text: str) -> list[str]:
    """The entries in ``text``, separated by commas or spaces, checked and in order.

    Raises ValidationError, with a message for the setup page, for an entry that is neither
    an absolute provider ID nor a complete domain name.
    """
    entries: list[str] = []
    domain = DomainNameValidator(accept_idna=False)
    for raw in re.split(r"[,\s]+", text):
        if not raw:
            continue
        if is_provider(raw):
            parts = urlsplit(raw)
            if parts.scheme not in ("https", "http", "urn") or not (parts.netloc or parts.path):
                raise ValidationError(
                    "Enter provider IDs as CILogon sends them, such as "
                    "https://idp.example.edu/idp/shibboleth."
                )
            entry = raw
        else:
            entry = raw.lower().removesuffix(".")
            try:
                domain(entry)
            except ValidationError:
                raise ValidationError("Enter complete domain names, such as example.edu.") from None
        if entry not in entries:
            entries.append(entry)
    if len(entries) > MOST:
        raise ValidationError(f"Enter at most {MOST} providers and domains.")
    return entries


def admits(allowed: object, claims: dict[str, Any], email: str, email_verified: bool) -> bool:
    """Whether a sign-in through CILogon is someone the lab allows: its upstream provider
    is listed, or its address is at a listed domain and the ID token verified it."""
    if not isinstance(allowed, list):
        return False
    upstream = claims.get("idp")
    if isinstance(upstream, str) and upstream and upstream in allowed:
        return True
    if not (email_verified and "@" in email):
        return False
    return email.rsplit("@", 1)[1].lower() in allowed

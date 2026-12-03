"""Operator-issued setup for a first administrator with a passkey."""

import secrets
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_domain_name
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from iki_server.accounts.models import IdentityProvider, User
from iki_server.audit import log as audit
from iki_server.setup.bootstrap import INVITATION_LIFETIME, BootstrapRefusedError
from iki_server.setup.models import (
    BootstrapInvitation,
    Installation,
    PasskeyChallenge,
    PasskeyInvitation,
    SetupProfile,
    SetupToken,
)


def origin_of(value: str) -> str:
    """The configured WebAuthn origin, independent of client-supplied headers."""
    try:
        url = urlsplit(value)
        host = url.hostname
        port = url.port
        if (
            not host
            or not host.isascii()
            or host.endswith(".")
            or port == 0
            or url.scheme not in ("http", "https")
            or (url.scheme == "http" and host != "localhost" and not host.endswith(".localhost"))
            or url.username is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
        ):
            raise ValueError
        if host != "localhost":
            validate_domain_name(host)
        if port == (443 if url.scheme == "https" else 80):
            port = None
        return f"{url.scheme}://{host}" + (f":{port}" if port is not None else "")
    except (ValueError, ValidationError):
        raise BootstrapRefusedError(
            "Set IKI_PUBLIC_URL to an HTTPS origin or a localhost HTTP origin."
        ) from None


def origin() -> str:
    return origin_of(settings.IKI_PUBLIC_URL)


def digest(token: str) -> str:
    return salted_hmac("iki.personal-bootstrap", token, algorithm="sha256").hexdigest()


def stage(organization: str, name: str, email: str) -> tuple[PasskeyInvitation, str]:
    expected_origin = origin()
    with transaction.atomic():
        installation = Installation.locked()
        if installation.is_set_up:
            raise BootstrapRefusedError("Iki is already set up.")
        if (
            installation.setup_profile == SetupProfile.ORGANIZATION
            or IdentityProvider.objects.exists()
            or SetupToken.objects.exists()
            or BootstrapInvitation.objects.exists()
            or User.objects.exists()
        ):
            raise BootstrapRefusedError("Personal setup requires an empty deployment.")
        installation.setup_profile = SetupProfile.PERSONAL
        installation.passkey_origin = expected_origin
        installation.organization_name = organization
        installation.save(
            update_fields=["setup_profile", "passkey_origin", "organization_name", "updated_at"]
        )
        PasskeyInvitation.objects.filter(installation=installation).delete()
        PasskeyChallenge.objects.filter(purpose__in=("register", "enroll")).delete()
        token = secrets.token_urlsafe(32)
        invitation = PasskeyInvitation.objects.create(
            installation=installation,
            admin_name=name,
            admin_email=email,
            token_digest=digest(token),
            expires_at=timezone.now() + INVITATION_LIFETIME,
        )
        audit.record(
            "setup.bootstrap_invited",
            data={
                "method": "passkey",
                "invitation_id": str(invitation.pk),
                "expires_at": invitation.expires_at.isoformat(),
            },
        )
        return invitation, token

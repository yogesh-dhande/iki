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
    PersonalPasskey,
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


def stage(
    organization: str, name: str, email: str, *, time_zone: str
) -> tuple[PasskeyInvitation, str]:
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
        installation.time_zone = time_zone
        installation.save(
            update_fields=[
                "setup_profile",
                "passkey_origin",
                "organization_name",
                "time_zone",
                "updated_at",
            ]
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
                "profile": SetupProfile.PERSONAL.value,
                "origin": expected_origin,
                "invitation_id": str(invitation.pk),
                "expires_at": invitation.expires_at.isoformat(),
            },
        )
        return invitation, token


def is_loopback(origin_url: str) -> bool:
    """Whether the origin is reached only on the machine itself (``http://localhost``)."""
    host = urlsplit(origin_url).hostname or ""
    return host == "localhost" or host.endswith(".localhost")


def owner_link() -> tuple[PasskeyInvitation, str, bool]:
    """A new owner invitation, replacing any unused one, for the operator to hand over as a
    link (ADR 0358's amendment). Before setup completes, it reissues the first owner's
    invitation. After, it lets the owner replace a lost passkey: the new passkey replaces
    the old one and ends the owner's sessions. Returns it, its token and whether it
    replaces a passkey. Running the command needs the machine's root: the same authority
    that could already read the deployment's database."""
    expected_origin = origin()
    with transaction.atomic():
        installation = Installation.locked()
        if not installation.is_personal:
            raise BootstrapRefusedError(
                "Only a personal installation has an owner who signs in with a passkey."
            )
        if installation.passkey_origin != expected_origin:
            raise BootstrapRefusedError(
                "IKI_PUBLIC_URL changed since personal setup. Restore it before inviting the owner."
            )
        token = secrets.token_urlsafe(32)
        expires = timezone.now() + INVITATION_LIFETIME
        if not installation.is_set_up:
            earlier = PasskeyInvitation.objects.filter(installation=installation).first()
            if earlier is None:
                raise BootstrapRefusedError(
                    "Personal setup was never staged. Run the installer's install again."
                )
            earlier.token_digest = digest(token)
            earlier.expires_at = expires
            earlier.save(update_fields=["token_digest", "expires_at"])
            PasskeyChallenge.objects.filter(purpose__in=("register", "enroll")).delete()
            audit.record(
                "setup.bootstrap_invited",
                data={
                    "method": "passkey",
                    "profile": SetupProfile.PERSONAL.value,
                    "origin": expected_origin,
                    "invitation_id": str(earlier.pk),
                    "expires_at": expires.isoformat(),
                    "reissued": True,
                },
            )
            return earlier, token, False
        passkey = (
            PersonalPasskey.objects.select_related("owner")
            .filter(installation=installation)
            .first()
        )
        if passkey is None or not passkey.owner.is_active:
            raise BootstrapRefusedError("This installation has no active owner to invite.")
        owner = passkey.owner
        PasskeyInvitation.objects.filter(installation=installation).delete()
        PasskeyChallenge.objects.filter(purpose__in=("register", "enroll")).delete()
        invitation = PasskeyInvitation.objects.create(
            installation=installation,
            admin_name=owner.name,
            admin_email=owner.email,
            token_digest=digest(token),
            expires_at=expires,
        )
        audit.record(
            "setup.owner_reset_invited",
            target=owner,
            data={
                "invitation_id": str(invitation.pk),
                "expires_at": expires.isoformat(),
                "owner": str(owner.pk),
                "origin": expected_origin,
            },
        )
        return invitation, token, True

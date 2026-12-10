"""Verified WebAuthn ceremonies for the personal administrator."""

import struct
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from hmac import compare_digest
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from django.contrib.auth import login
from django.http import HttpRequest
from django.utils import timezone
from fido2.server import Fido2Server
from fido2.webauthn import (
    AttestedCredentialData,
    AuthenticationResponse,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    RegistrationResponse,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from iki_server.accounts.models import Kind, User, UserSession
from iki_server.audit import log as audit
from iki_server.org import services
from iki_server.org.models import OrgRole
from iki_server.setup import bootstrap, personal
from iki_server.setup.models import (
    Installation,
    PasskeyChallenge,
    PasskeyInvitation,
    PersonalPasskey,
    hash_token,
)

Purpose = Literal["register", "enroll", "login", "sign"]
CHALLENGE_LIFETIME = timedelta(minutes=5)
UV = UserVerificationRequirement.REQUIRED


INVALID_RESPONSE = (
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    OverflowError,
    struct.error,
    RecursionError,
)


class PasskeyError(ValueError):
    """The requested ceremony is unavailable or its proof didn't check out."""


class AssertionRejectedError(PasskeyError):
    """An assertion for an active challenge failed WebAuthn verification."""


@dataclass(frozen=True)
class VerifiedCredential:
    data: AttestedCredentialData
    counter: int
    backup_eligible: bool


def at_origin(request: HttpRequest, installation: Installation) -> bool:
    """Both the public address and the incoming host must match the enrolled origin."""
    try:
        return (
            installation.passkey_origin == personal.origin()
            and installation.passkey_origin == personal.origin_of(request.build_absolute_uri("/"))
        )
    except bootstrap.BootstrapRefusedError:
        return False


def available(installation: Installation) -> bool:
    return installation.is_personal and installation.is_set_up


def for_owner(user: User) -> PersonalPasskey | None:
    if not user.is_active or user.is_service_account or user.is_placeholder:
        return None
    return PersonalPasskey.objects.filter(
        owner=user,
        installation__setup_profile="personal",
        installation__setup_completed_at__isnull=False,
    ).first()


def _server(installation: Installation) -> Fido2Server:
    expected = installation.passkey_origin
    rp = PublicKeyCredentialRpEntity(
        id=urlsplit(expected).hostname, name=installation.organization_name or "Iki"
    )
    return Fido2Server(rp, verify_origin=lambda value: value == expected)


def _session(request: HttpRequest) -> str:
    if not request.session.session_key:
        request.session.create()
        request.session["_iki_passkey"] = True  # persist the anonymous browser's session
    return hash_token(request.session.session_key or "")


def _remember(
    request: HttpRequest,
    purpose: Purpose,
    state: dict[str, Any],
    options: Mapping[str, Any],
    *,
    related_id: UUID | None = None,
    credential: VerifiedCredential | None = None,
) -> dict[str, Any]:
    session = _session(request)
    now = timezone.now()
    PasskeyChallenge.objects.filter(expires_at__lte=now).delete()
    PasskeyChallenge.objects.filter(session_digest=session, purpose=purpose).delete()
    challenge = PasskeyChallenge.objects.create(
        purpose=purpose,
        session_digest=session,
        state=state,
        expires_at=now + CHALLENGE_LIFETIME,
        related_id=related_id,
        credential=bytes(credential.data) if credential else None,
        counter=credential.counter if credential else 0,
        backup_eligible=credential.backup_eligible if credential else False,
    )
    return {"ceremony": str(challenge.pk), **options}


def _take(request: HttpRequest, key: str, purpose: Purpose) -> PasskeyChallenge:
    if not request.session.session_key:
        raise PasskeyError
    challenge = (
        PasskeyChallenge.objects.select_for_update()
        .filter(
            pk=UUID(key),
            purpose=purpose,
            session_digest=hash_token(request.session.session_key),
            expires_at__gt=timezone.now(),
        )
        .first()
    )
    if challenge is None:
        raise PasskeyError
    challenge.delete()
    return challenge


def _invitation(installation: Installation, invitation_id: UUID | None = None) -> PasskeyInvitation:
    """The live owner invitation: the first owner's before setup, or after it, the
    owner's to replace their passkey (``iki-server owner_link``)."""
    if not installation.is_personal:
        raise PasskeyError
    invitations = PasskeyInvitation.objects.filter(
        installation=installation, expires_at__gt=timezone.now()
    )
    grant = invitations.filter(pk=invitation_id).first() if invitation_id else invitations.first()
    if grant is None:
        raise PasskeyError
    return grant


def _current(installation: Installation) -> PersonalPasskey:
    """The owner's passkey that an invitation after setup replaces."""
    passkey = (
        PersonalPasskey.objects.select_related("owner")
        .select_for_update(of=("self",))
        .filter(installation=installation)
        .first()
    )
    if passkey is None or not passkey.owner.is_active:
        raise PasskeyError
    return passkey


def registration_options(
    request: HttpRequest, installation: Installation, token: str
) -> dict[str, Any]:
    grant = _invitation(installation)
    if not compare_digest(personal.digest(token), grant.token_digest):
        raise PasskeyError
    if installation.is_set_up:
        # The replacement carries the owner's own user handle, which sign-in checks.
        owner = _current(installation).owner
        user = PublicKeyCredentialUserEntity(
            id=owner.pk.bytes, name=owner.email, display_name=owner.name
        )
    else:
        user = PublicKeyCredentialUserEntity(
            id=grant.pk.bytes, name=grant.admin_email, display_name=grant.admin_name
        )
    options, state = _server(installation).register_begin(
        user,
        resident_key_requirement=ResidentKeyRequirement.REQUIRED,
        user_verification=UV,
    )
    return _remember(request, "register", state, dict(options), related_id=grant.pk)


def register(
    request: HttpRequest, installation: Installation, key: str, response: dict[str, Any]
) -> dict[str, Any]:
    challenge = _take(request, key, "register")
    grant = _invitation(installation, challenge.related_id)
    registration = RegistrationResponse.from_dict(response)
    if (
        registration.response.client_data.cross_origin
        or registration.response.attestation_object.auth_data.credential_data is None
    ):
        raise PasskeyError
    verifier = _server(installation)
    data = verifier.register_complete(challenge.state, registration)
    credential = data.credential_data
    if credential is None or (
        credential.credential_id != registration.raw_id
        or credential.public_key.ALGORITHM
        not in [algorithm.alg for algorithm in verifier.allowed_algorithms]
    ):
        raise PasskeyError
    # A discoverable assertion proves this authenticator holds the new key. Account
    # creation and consumption wait for that proof, including user verification.
    options, state = verifier.authenticate_begin(user_verification=UV)
    return _remember(
        request,
        "enroll",
        state,
        dict(options),
        related_id=grant.pk,
        credential=VerifiedCredential(credential, data.counter, data.is_backup_eligible()),
    )


def assertion_options(
    request: HttpRequest,
    installation: Installation,
    *,
    signing_id: UUID | None = None,
    passkey: PersonalPasskey | None = None,
) -> dict[str, Any]:
    if not available(installation):
        raise PasskeyError
    credentials = [AttestedCredentialData(bytes(passkey.credential))] if passkey else None
    options, state = _server(installation).authenticate_begin(credentials, user_verification=UV)
    purpose: Purpose = "sign" if signing_id is not None else "login"
    return _remember(request, purpose, state, dict(options), related_id=signing_id)


def _assertion(
    installation: Installation,
    challenge: PasskeyChallenge,
    credential: VerifiedCredential,
    owner: UUID,
    response: dict[str, Any],
) -> int:
    assertion = AuthenticationResponse.from_dict(response)
    data = assertion.response.authenticator_data
    handle = assertion.response.user_handle
    if (
        assertion.response.client_data.cross_origin
        or (
            handle != owner.bytes
            if challenge.purpose != "sign"
            else handle not in (None, owner.bytes)
        )
        or data.is_backup_eligible() != credential.backup_eligible
    ):
        raise PasskeyError
    _server(installation).authenticate_complete(challenge.state, [credential.data], assertion)
    # Synced passkeys can have different counters on different devices. For a
    # device-bound key that supplies a counter, a non-increase is suspect.
    if (
        not credential.backup_eligible
        and (credential.counter or data.counter)
        and data.counter <= credential.counter
    ):
        raise PasskeyError
    return max(credential.counter, data.counter)


def enroll(
    request: HttpRequest, installation: Installation, key: str, response: dict[str, Any]
) -> User:
    challenge = _take(request, key, "enroll")
    grant = _invitation(installation, challenge.related_id)
    if challenge.credential is None:
        raise PasskeyError
    credential = VerifiedCredential(
        AttestedCredentialData(bytes(challenge.credential)),
        challenge.counter,
        challenge.backup_eligible,
    )
    if installation.is_set_up:
        owner = _replace(installation, challenge, credential, grant, response)
        # Every session of the owner's ended, this browser's too if it was signed in: it
        # signs in again under a new session key (Django's login keeps the key when the
        # same user is already signed in, and that row is gone).
        request.session.cycle_key()
        return owner
    # The first person: Iki's own service accounts, such as the sample data's, may be here
    # already (iki-server load_samples runs before the owner enrolls).
    if User.objects.filter(kind=Kind.PERSON).exists():
        raise PasskeyError
    counter = _assertion(installation, challenge, credential, grant.pk, response)
    user = User.objects.create_user(grant.admin_email, name=grant.admin_name, id=grant.pk)
    PersonalPasskey.objects.create(
        installation=installation,
        owner=user,
        credential=bytes(credential.data),
        counter=counter,
        backup_eligible=credential.backup_eligible,
    )
    audit.record("user.created", actor=user, target=user, data={"name": user.name})
    services.grant_org_role(user, OrgRole.ORG_ADMIN, by=None)
    installation.setup_completed_at = timezone.now()
    installation.save(update_fields=["setup_completed_at", "updated_at"])
    audit.record(
        "setup.completed",
        actor=user,
        target=user,
        data={
            "method": "passkey",
            "invitation_id": str(grant.pk),
            "recovery": False,
            "time_zone": installation.time_zone,
        },
    )
    grant.delete()
    PasskeyChallenge.objects.filter(purpose__in=("register", "enroll")).delete()
    # Sample data loaded before the owner enrolled is theirs to open (iki-server load_samples).
    from iki_server import samples

    samples.add_owner(user)
    return user


def _replace(
    installation: Installation,
    challenge: PasskeyChallenge,
    credential: VerifiedCredential,
    grant: PasskeyInvitation,
    response: dict[str, Any],
) -> User:
    """The owner's new passkey, proven by its own assertion, replaces the old one. Every
    session the owner had ends: a lost passkey may have opened them."""
    passkey = _current(installation)
    owner = passkey.owner
    counter = _assertion(installation, challenge, credential, owner.pk, response)
    passkey.credential = bytes(credential.data)
    passkey.counter = counter
    passkey.backup_eligible = credential.backup_eligible
    passkey.save(update_fields=["credential", "counter", "backup_eligible"])
    invitation_id = str(grant.pk)
    grant.delete()
    PasskeyChallenge.objects.filter(purpose__in=("register", "enroll", "login", "sign")).delete()
    ended, _ = UserSession.objects.filter(user=owner).delete()
    audit.record(
        "setup.owner_passkey_replaced",
        actor=owner,
        target=owner,
        data={
            "invitation_id": invitation_id,
            "backup_eligible": credential.backup_eligible,
            "sessions_ended": ended,
        },
    )
    return owner


def authenticate(
    request: HttpRequest,
    installation: Installation,
    key: str,
    response: dict[str, Any],
    *,
    signing_id: UUID | None = None,
) -> User:
    if not available(installation):
        raise PasskeyError
    challenge = _take(request, key, "sign" if signing_id else "login")
    if challenge.related_id != signing_id:
        raise PasskeyError
    passkey = (
        PersonalPasskey.objects.select_related("owner").filter(installation=installation).first()
    )
    if (
        passkey is None
        or not passkey.owner.is_active
        or passkey.owner.is_service_account
        or passkey.owner.is_placeholder
    ):
        raise PasskeyError
    if signing_id is not None and request.user.pk != passkey.owner_id:
        raise PasskeyError
    credential = VerifiedCredential(
        AttestedCredentialData(bytes(passkey.credential)), passkey.counter, passkey.backup_eligible
    )
    try:
        counter = _assertion(installation, challenge, credential, passkey.owner_id, response)
    except INVALID_RESPONSE:
        raise AssertionRejectedError from None
    if counter != passkey.counter:
        passkey.counter = counter
        passkey.save(update_fields=["counter"])
    return passkey.owner


def sign_in(request: HttpRequest, user: User) -> None:
    login(request, user, backend="allauth.account.auth_backends.AuthenticationBackend")

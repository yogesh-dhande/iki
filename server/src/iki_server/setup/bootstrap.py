"""Operator setup stages a provider. Verified SSO consumes its admin invitation."""

from datetime import timedelta
from hmac import compare_digest
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone

from iki_server.accounts.models import SERVICE_ACCOUNT_DOMAIN, IdentityProvider, User, UserSession
from iki_server.audit import log as audit
from iki_server.org import services
from iki_server.org.models import OrgRole
from iki_server.setup.models import (
    GRANT_LIFETIME,
    BootstrapInvitation,
    Installation,
    PasskeyChallenge,
    PersonalPasskey,
    SetupProfile,
    SetupToken,
    hash_token,
)
from iki_server.web import csp

if TYPE_CHECKING:
    from allauth.socialaccount.models import SocialLogin

INVITATION_LIFETIME = timedelta(minutes=30)


class BootstrapRefusedError(Exception):
    """An operator can correct the setup state and retry."""


def stage(
    organization: str,
    provider: IdentityProvider,
    subject: str,
    *,
    time_zone: str,
    convert_personal: bool = False,
) -> BootstrapInvitation:
    """Keep the configuration disabled until the invited identity signs in."""
    with transaction.atomic():
        installation = Installation.locked()
        if convert_personal:
            if not installation.is_personal or not installation.is_set_up:
                raise BootstrapRefusedError("Only a completed personal setup can switch to SSO.")
            if organization != installation.organization_name:
                raise BootstrapRefusedError(
                    "Use the current organization_name when switching to SSO."
                )
            if IdentityProvider.objects.filter(is_enabled=True).exists():
                raise BootstrapRefusedError("An enabled identity provider already exists.")
        else:
            if installation.is_set_up:
                raise BootstrapRefusedError("Iki is already set up.")
            if installation.is_personal:
                raise BootstrapRefusedError("Personal setup has already been selected.")
        now = timezone.now()
        manual_setup = SetupToken.objects.live().filter(
            Q(exchanged_at__isnull=True, expires_at__gt=now)
            | Q(exchanged_at__gt=now - GRANT_LIFETIME)
        )
        if manual_setup.exists():
            raise BootstrapRefusedError("A manual setup link or session is still active.")
        existing = IdentityProvider.objects.filter(
            protocol=provider.protocol, issuer=provider.issuer
        ).first()
        if existing:
            if existing.is_enabled or (
                not provider.is_saml and provider.provider_id != existing.provider_id
            ):
                raise BootstrapRefusedError(
                    "The identity provider already exists with different settings."
                )
            provider.provider_id = existing.provider_id
            provider.pk = existing.pk
            provider.created_at = existing.created_at
        elif IdentityProvider.objects.filter(provider_id=provider.provider_id).exists():
            raise BootstrapRefusedError("The provider ID is already in use.")
        provider.save(force_insert=existing is None, force_update=existing is not None)
        if not convert_personal:
            installation.organization_name = organization
            installation.time_zone = time_zone
            installation.setup_profile = SetupProfile.ORGANIZATION
            installation.save(
                update_fields=["organization_name", "time_zone", "setup_profile", "updated_at"]
            )
        BootstrapInvitation.objects.filter(installation=installation).delete()
        invitation = BootstrapInvitation.objects.create(
            installation=installation,
            provider=provider,
            subject_hash=hash_token(subject),
            expires_at=now + INVITATION_LIFETIME,
            converts_personal=convert_personal,
        )
        audit.record(
            "setup.sso_switch_invited" if convert_personal else "setup.bootstrap_invited",
            target=provider,
            data={
                "invitation_id": str(invitation.pk),
                "expires_at": invitation.expires_at.isoformat(),
            },
        )
        return invitation


def pending(request: HttpRequest) -> BootstrapInvitation | None:
    """Use the same invitation for provider selection and claim within a callback."""
    if not hasattr(request, "iki_bootstrap_invitation"):
        request.iki_bootstrap_invitation = (  # type: ignore[attr-defined]
            BootstrapInvitation.objects.select_related("provider")
            .filter(
                Q(
                    converts_personal=True,
                    installation__setup_profile=SetupProfile.PERSONAL,
                    installation__setup_completed_at__isnull=False,
                )
                | (
                    Q(converts_personal=False, installation__setup_completed_at__isnull=True)
                    & ~Q(installation__setup_profile=SetupProfile.PERSONAL)
                ),
                provider__is_enabled=False,
                expires_at__gt=timezone.now(),
            )
            .first()
        )
    return request.iki_bootstrap_invitation  # type: ignore[attr-defined, no-any-return]


def claim(
    request: HttpRequest,
    invitation: BootstrapInvitation,
    sociallogin: "SocialLogin",
    *,
    email: str,
    name: str,
    email_verified: bool,
) -> str | None:
    """Claim once, using the subject of an authenticated SSO response. ``email_verified``
    says whether the provider verified the address, which it then vouches for (ADR 0382)."""
    subject = sociallogin.account.uid
    if not invitation.provider.is_saml:
        data = sociallogin.account.extra_data or {}
        if (data.get("id_token") or {}).get("sub") != subject:
            return "bootstrap_invitation_required"
    if not subject or not compare_digest(invitation.subject_hash, hash_token(subject)):
        return "bootstrap_invitation_required"
    with transaction.atomic():
        installation = Installation.locked()
        now = timezone.now()
        if not BootstrapInvitation.objects.filter(
            pk=invitation.pk,
            installation=installation,
            expires_at__gt=now,
            provider__is_enabled=False,
        ).exists():
            return "bootstrap_invitation_required"
        if email.lower().endswith("@" + SERVICE_ACCOUNT_DOMAIN) or len(email) > 254:
            return "email_in_use"
        passkey = None
        if invitation.converts_personal:
            if not installation.is_personal or not installation.is_set_up:
                return "bootstrap_invitation_required"
            passkey = (
                PersonalPasskey.objects.select_related("owner")
                .filter(installation=installation)
                .first()
            )
            if passkey is None or sociallogin.is_existing:
                return "bootstrap_invitation_required"
            user: User = passkey.owner
        else:
            if installation.is_set_up or installation.is_personal:
                return "bootstrap_invitation_required"
            user = sociallogin.user
        if User.objects.filter(email=email).exclude(pk=user.pk).exists():
            return "email_in_use"
        if not user.is_active or user.is_service_account or user.is_placeholder:
            return "bootstrap_invitation_required"
        verified_by = invitation.provider if email_verified else None
        if passkey is not None:
            _convert_personal(
                request,
                sociallogin,
                installation,
                passkey,
                email=email,
                name=name,
                verified_by=verified_by,
            )
        else:
            user.email, user.name, user.email_verified_by = email, name, verified_by
            if sociallogin.is_existing:
                user.save(update_fields=["email", "name", "email_verified_by"])
            else:
                user.set_unusable_password()
                sociallogin.save(request)
                audit.record("user.created", actor=user, target=user, data={"name": user.name})
            services.grant_org_role(user, OrgRole.ORG_ADMIN, by=None)
            installation.setup_completed_at = now
            installation.save(update_fields=["setup_completed_at", "updated_at"])
        provider = invitation.provider
        provider.is_enabled = True
        provider.enabled_at = now
        provider.save(
            actor=user,
            setup_operation=str(invitation.pk),
            update_fields=["is_enabled", "enabled_at", "updated_at"],
        )
        BootstrapInvitation.objects.filter(pk=invitation.pk).delete()
        audit.record(
            "identity_provider.enabled",
            actor=user,
            target=provider,
            data={
                "issuer": provider.issuer,
                "provider_id": provider.provider_id,
                "protocol": provider.protocol,
                "signing_assurance": provider.signing_assurance,
                "signing_contexts": provider.signing_contexts,
            },
        )
        if invitation.converts_personal:
            audit.record(
                "setup.sso_switched",
                actor=user,
                target=provider,
                data={"invitation_id": str(invitation.pk)},
            )
        else:
            audit.record(
                "setup.completed",
                actor=user,
                target=user,
                data={
                    "method": "operator",
                    "invitation_id": str(invitation.pk),
                    "recovery": False,
                    "time_zone": installation.time_zone,
                },
            )
        transaction.on_commit(csp.clear_cache)
    return None


def _convert_personal(
    request: HttpRequest,
    sociallogin: "SocialLogin",
    installation: Installation,
    passkey: PersonalPasskey,
    *,
    email: str,
    name: str,
    verified_by: IdentityProvider | None,
) -> None:
    user = passkey.owner
    user.email, user.email_verified_by = email, verified_by
    if name:
        user.name = name
    user.save(update_fields=["email", "name", "email_verified_by"])
    sociallogin.connect(request, user)
    installation.setup_profile = SetupProfile.ORGANIZATION
    installation.passkey_origin = ""
    installation.save(update_fields=["setup_profile", "passkey_origin", "updated_at"])
    passkey.delete()
    PasskeyChallenge.objects.all().delete()
    UserSession.objects.filter(user=user).delete()

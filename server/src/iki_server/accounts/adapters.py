"""allauth adapters: sign-in through the configured identity provider only.

- Identity providers come from :class:`IdentityProvider` (secrets encrypted
  at rest), not from allauth's own table or from settings.
- An account is matched by the provider's subject identifier. Iki never
  links a sign-in to an existing account by an email address alone, which
  would let anyone who controls a matching address take the account over.
  The exceptions are someone the identity provider itself provisioned over
  SCIM (ADR 0026), and someone a bundle's records named (ADR 0096): their
  first sign-in links by what the provider vouches for, their immutable ID
  first, and an email address only if the provider verified it
  (:mod:`iki_server.accounts.linking`, ADR 0151).
- While SCIM provisioning is on, only provisioned people have accounts. A
  sign-in from anyone else is refused and recorded.
- A provider's callback only signs people in. It never adds another identity
  to the signed-in person's account (ADR 0407); an identity added any other
  way is recorded (:func:`iki_server.accounts.signals.record_identity`).
- With CILogon, only the upstream providers and email domains the lab named
  sign in (:mod:`iki_server.accounts.cilogon`).
- The user's name and email follow the identity provider on every sign-in.
"""

from dataclasses import dataclass, replace
from typing import Any

import requests
import structlog
from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialAccount, SocialLogin
from allauth.socialaccount.providers.base.constants import AuthProcess
from django.http import HttpRequest
from django.shortcuts import render

from iki_server.accounts import cilogon, google_workspace, linking, live_capture
from iki_server.accounts.models import (
    IdentityProvider,
    Kind,
    User,
    claim_placeholder,
)
from iki_server.accounts.oidc import CILOGON_ISSUER, is_shared_entra_issuer, provider_trust
from iki_server.audit import log as audit
from iki_server.http import same_origin_redirects
from iki_server.web.read_only import refused as read_only_refused

logger = structlog.get_logger("iki.accounts")

#: Session key: the identity provider the current user signed in with.
LOGIN_PROVIDER_SESSION_KEY = "_iki_login_provider"


class AccountAdapter(DefaultAccountAdapter):
    def add_message(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        """Iki's pages say what happened themselves; allauth's generic messages are dropped."""

    def is_open_for_signup(self, request: HttpRequest) -> bool:
        # People sign up through verified SSO or operator-invited personal setup.
        return False


def _available_providers(request: HttpRequest | None) -> list[IdentityProvider]:
    """The enabled provider, plus the one being set up if this session holds a setup grant."""
    from iki_server.setup import bootstrap, grants

    providers = list(IdentityProvider.objects.filter(is_enabled=True))
    if request is None:
        return providers
    if not providers and (invitation := bootstrap.pending(request)) is not None:
        providers.append(invitation.provider)
    grant = grants.current(request)
    if grant is not None:
        pending = grant.identity_provider()
        if pending is not None and all(p.pk != pending.pk for p in providers):
            providers.append(pending)
    return providers


@dataclass(frozen=True)
class Identity:
    """Who the identity provider says signed in."""

    email: str
    name: str
    #: What the provider vouches for, to link a first sign-in to an account.
    vouched: linking.Vouched


def _claims(sociallogin: SocialLogin) -> dict[str, Any]:
    data = sociallogin.account.extra_data or {}
    claims: dict[str, Any] = {**data.get("id_token", {}), **data.get("userinfo", {})}
    return claims


def display_name(claims: dict[str, Any]) -> str:
    name = claims.get("name")
    if not name:
        name = " ".join(p for p in (claims.get("given_name"), claims.get("family_name")) if p)
    return str(name or claims.get("preferred_username") or "")[:200]


def _identity(sociallogin: SocialLogin, data: dict[str, Any] | None = None) -> Identity:
    """The email and name from this sign-in, for either protocol, and what the provider
    vouches for.

    ``data`` is allauth's extraction of the response (for SAML, mapped from
    attributes or the NameID). It is only available while the response is
    being read, so :meth:`SocialAccountAdapter.populate_user` keeps the
    result on the sign-in for :meth:`~SocialAccountAdapter.pre_social_login`.
    """
    kept: Identity | None = getattr(sociallogin, "_iki_identity", None)
    if kept is not None and data is None:
        return kept
    provider = IdentityProvider.objects.filter(provider_id=sociallogin.account.provider).first()
    if provider is not None and provider.is_saml:
        data = data or {}
        claims = {
            "name": data.get("name"),
            "given_name": data.get("first_name"),
            "family_name": data.get("last_name"),
        }
        email = User.objects.normalize_email(str(data.get("email") or "")).strip()
        vouched = linking.from_saml(str(sociallogin.account.uid or ""), data, email, provider)
    else:
        claims = _claims(sociallogin)
        if provider is not None and provider.issuer == CILOGON_ISSUER:
            # Check ownership of the selected address only against the broker's ID token.
            token = (sociallogin.account.extra_data or {}).get("id_token") or {}
            claims["sub"] = sociallogin.account.uid
            claims["email_verified"] = token.get("email_verified") is True and claims.get(
                "email"
            ) == token.get("email")
        email = User.objects.normalize_email(str(claims.get("email") or "")).strip()
        vouched = linking.from_oidc(claims, provider) if provider is not None else linking.Vouched()
    identity = Identity(email=email, name=display_name(claims), vouched=vouched)
    sociallogin._iki_identity = identity
    return identity


def sign_in_error(
    request: HttpRequest, reason: str, status: int = 403, email: str = ""
) -> ImmediateHttpResponse:
    """Refuses a sign-in that the identity provider authenticated.

    Only reachable after a real sign-in at the provider, so recording it can't
    be used to flood the audit log. (Failed or forged callbacks are only
    logged; see ``on_authentication_error``.)
    """
    audit.record("user.sign_in_refused", data={"reason": reason, "email": email})
    return ImmediateHttpResponse(
        render(request, "accounts/sign_in_error.html", {"reason": reason}, status=status)
    )


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def get_requests_session(self) -> requests.Session:
        session: requests.Session = super().get_requests_session()
        session.verify = provider_trust()
        return same_origin_redirects(session)

    def list_apps(
        self, request: HttpRequest | None, provider: str | None = None, client_id: str | None = None
    ) -> list[Any]:
        apps = []
        providers = _available_providers(request)
        # SAML providers share one set of URLs, so only one may answer. The
        # provider being set up comes last, and wins in the session setting it up.
        saml = [p for p in providers if p.is_saml][-1:]
        for idp in [p for p in providers if not p.is_saml] + saml:
            if provider not in (None, idp.allauth_provider, idp.provider_id):
                continue
            app = idp.to_social_app()
            if client_id is not None and app.client_id != client_id:
                continue
            apps.append(app)
        return apps

    def is_open_for_signup(self, request: HttpRequest, sociallogin: SocialLogin) -> bool:
        return True

    def is_auto_signup_allowed(self, request: HttpRequest, sociallogin: SocialLogin) -> bool:
        return True

    def populate_user(self, request: HttpRequest, sociallogin: SocialLogin, data: Any) -> User:  # noqa: ANN401
        user: User = sociallogin.user
        identity = _identity(sociallogin, data if isinstance(data, dict) else {})
        user.email, user.name = identity.email, identity.name
        return user

    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        from iki_server.scim.tokens import scim_enabled
        from iki_server.setup import bootstrap, grants

        provider = next(
            (
                p
                for p in _available_providers(request)
                if p.provider_id == sociallogin.account.provider
            ),
            None,
        )
        if provider is None:  # pragma: no cover - allauth only calls us for a listed app
            raise sign_in_error(request, "unknown_provider")
        if sociallogin.state.get("process") != AuthProcess.LOGIN:
            # A sign-in is the one thing a provider's callback does. An account gains an
            # identity only through the linking below, never by connecting another one.
            raise sign_in_error(request, "sign_in_only")
        if not provider.is_saml and is_shared_entra_issuer(provider.issuer):
            raise sign_in_error(request, "entra_tenant_required")
        if provider.is_google_workspace_oidc:
            claims = (sociallogin.account.extra_data or {}).get("id_token") or {}
            if not google_workspace.permits_domain(provider.google_workspace_domains, claims):
                raise sign_in_error(request, "google_workspace_domain")
        if provider.is_cilogon:
            identity = _identity(sociallogin)
            if not cilogon.admits(
                provider.cilogon_allowed,
                _claims(sociallogin),
                identity.email,
                identity.vouched.email_verified,
            ):
                raise sign_in_error(request, "cilogon_not_allowed", email=identity.email)
        # The identity this sign-in saves passed Iki's checks (``signals.record_identity``).
        sociallogin.account._iki_signed_in = True
        why = getattr(request, "iki_read_only_sign_in", "")
        if why:
            if not provider.is_enabled or not sociallogin.is_existing:
                raise ImmediateHttpResponse(read_only_refused(request, why))
            # Existing people can sign in. Refresh their profile on a later sign-in.
            request.session[LOGIN_PROVIDER_SESSION_KEY] = str(provider.pk)
            return
        identity = _identity(sociallogin)
        if not provider.is_saml and live_capture.armed():
            shape = sociallogin.account.extra_data or {}
            pairwise = linking.entra_tenant(provider.issuer) is not None
            live_capture.record(
                "oidc",
                {
                    key: live_capture.claims(shape[key], pairwise=pairwise)
                    for key in ("id_token", "userinfo")
                    if key in shape
                },
            )
        email, name = identity.email, identity.name
        if not email:
            academic = provider.saml_scopes or provider.issuer == CILOGON_ISSUER
            raise sign_in_error(request, "academic_no_email" if academic else "no_email")
        invitation = bootstrap.pending(request) if not provider.is_enabled else None
        if invitation is not None and invitation.provider_id == provider.pk:
            refusal = bootstrap.claim(
                request,
                invitation,
                sociallogin,
                email=email,
                name=name,
                email_verified=identity.vouched.email_verified,
            )
            if refusal:
                raise sign_in_error(request, refusal)
            request.session[LOGIN_PROVIDER_SESSION_KEY] = str(provider.pk)
            return
        email_owners = User.objects.filter(email=email)
        if sociallogin.is_existing:
            user: User = sociallogin.user
            if email_owners.exclude(pk=user.pk).exists():
                raise sign_in_error(request, "email_in_use", email=email)
        else:
            grant = grants.current(request)
            setting_up = grant is not None and grant.identity_provider() == provider
            vouched = identity.vouched
            if setting_up and not vouched.email_verified:
                # Whoever holds the setup link proved cluster access (ADR 0023), so they
                # vouch for the address themselves: recovery after a change of identity
                # provider must reach the accounts the old one provisioned.
                vouched = replace(vouched, email_verified=True)
            link = linking.provisioned_account(vouched, email)
            if link is not None:
                provisioned = link.account
                if email_owners.exclude(pk=provisioned.pk).exists():
                    raise sign_in_error(request, "email_in_use", email=email)
                if SocialAccount.objects.filter(
                    user=provisioned, provider=provider.provider_id
                ).exists():
                    raise sign_in_error(request, "already_linked", email=email)
                sociallogin.connect(request, provisioned)
                audit.record(
                    "user.identity_linked",
                    actor=provisioned,
                    target=provisioned,
                    data={
                        "provider_id": provider.provider_id,
                        "protocol": provider.protocol,
                        "matched_by": link.matched_by,
                    },
                )
                user = provisioned
            else:
                verified = vouched.email_verified
                if not verified and linking.provisioned_by_address(email):
                    # Only the address could link them, and the provider doesn't vouch for it.
                    raise sign_in_error(request, "email_unverified", email=email)
                # Someone a bundle's records named (ADR 0096), by what the provider vouches
                # for: the same ID it gave them where they came from, or a verified address
                # that one claims (ADR 0382).
                claim = linking.placeholder_for(provider, vouched.ids, email, verified)
                others = email_owners.exclude(pk=claim.account.pk) if claim else email_owners
                if others.exists():
                    held = others.filter(kind=Kind.PERSON).exclude(imported_from="").exists()
                    raise sign_in_error(
                        request,
                        "email_unverified" if held and not verified else "email_in_use",
                        email=email,
                    )
                if scim_enabled() and not setting_up:
                    raise sign_in_error(request, "not_provisioned", email=email)
                if claim is not None:
                    placeholder = claim.account
                    claim_placeholder(placeholder, claim.matched_by)
                    sociallogin.connect(request, placeholder)
                    user = placeholder
                else:
                    user = sociallogin.user
        # Who vouches for their address now (ADR 0382): this provider, if it verified it;
        # or still whoever did, SCIM included, if it hasn't changed.
        verified_by = (
            provider
            if identity.vouched.email_verified
            else (user.email_verified_by if user.email == email else None)
        )
        if sociallogin.is_existing and (user.email, user.name, user.email_verified_by) != (
            email,
            name,
            verified_by,
        ):
            user.email, user.name, user.email_verified_by = email, name, verified_by
            user.save(update_fields=["email", "name", "email_verified_by"])
        elif not sociallogin.is_existing:
            user.email_verified_by = verified_by
        request.session[LOGIN_PROVIDER_SESSION_KEY] = str(provider.pk)

    def on_authentication_error(
        self,
        request: HttpRequest,
        provider: Any,  # noqa: ANN401
        error: str | None = None,
        exception: Exception | None = None,
        extra_context: dict[str, Any] | None = None,
    ) -> None:
        # Log what went wrong for operators; users see a generic message. Not an
        # audit event: anyone can send a forged callback, and the audit log
        # must not be something an unauthenticated caller can grow.
        logger.warning(
            "sign_in_failed",
            provider=getattr(getattr(provider, "app", None), "provider_id", None),
            error=error,
            exception=type(exception).__name__ if exception else None,
        )

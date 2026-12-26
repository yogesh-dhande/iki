"""The first-run wizard.

1. **Open the setup link** created by ``iki-server setup_link`` (cluster
   access is the proof of authority). The token becomes a setup grant in
   this browser's session.
2. **Name the organization.**
3. **Connect the identity provider**, over OpenID Connect (Iki checks the
   discovery document) or SAML 2.0 (Iki reads the metadata and pins the
   signing certificate), before saving anything.
4. **Sign in through it.** This proves the configuration works end to end.
5. **Finish**: the provider is enabled and the person who signed in becomes
   the first administrator.

There is no local administrator account at any point. In recovery mode
(``setup_link --recover``) the same steps reconfigure sign-in on an
installation that is already set up.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

import structlog
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from iki_server.accounts import saml
from iki_server.accounts.adapters import LOGIN_PROVIDER_SESSION_KEY
from iki_server.accounts.models import (
    SAML_SLUG,
    IdentityProvider,
    Protocol,
    TokenAuthMethod,
    User,
    new_provider_id,
)
from iki_server.accounts.oidc import CILOGON_ISSUER, CILOGON_PROVIDER_ID, DiscoveryError, discover
from iki_server.accounts.signing import SigningPolicy, active_provider
from iki_server.accounts.signing_forms import SigningAssuranceForm
from iki_server.audit import log as audit
from iki_server.org import services
from iki_server.org.calendar import host_zone, validate_zone
from iki_server.org.models import OrgRole
from iki_server.setup import grants
from iki_server.setup.forms import (
    IdentityProviderForm,
    SamlProviderForm,
    SetupOrganizationForm,
    TokenForm,
)
from iki_server.setup.models import Installation
from iki_server.web import csp, timezones
from iki_server.web.ratelimit import RateLimiter, client_key

logger = structlog.get_logger("iki.setup")

#: Setup codes one client address can try per minute (per web pod).
exchange_limiter = RateLimiter("setup_exchange", limit_per_minute=10)

STEPS = ("Organization", "Identity provider", "Sign in", "Finish")
_PENDING_PROVIDER_ID = "_iki_setup_provider_id"

View = Callable[..., HttpResponse]


def requires_grant(view: View) -> View:
    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:  # noqa: ANN401
        if request.method == "POST":
            with transaction.atomic():
                Installation.locked()
                if grants.current(request) is None:
                    return redirect("setup:start")
                return view(request, *args, **kwargs)
        if grants.current(request) is None:
            return redirect("setup:start")
        return view(request, *args, **kwargs)

    return never_cache(require_http_methods(["GET", "POST"])(wrapper))


def _render(
    request: HttpRequest, template: str, step: int, context: dict[str, Any], status: int = 200
) -> HttpResponse:
    grant = grants.current(request)
    return render(
        request,
        template,
        {"steps": STEPS, "step": step, "recovery": bool(grant and grant.recovery), **context},
        status=status,
    )


def _redirect_uri(request: HttpRequest, provider_id: str) -> str:
    path = reverse("openid_connect_callback", kwargs={"provider_id": provider_id})
    return request.build_absolute_uri(path)


def _saml_urls(request: HttpRequest) -> dict[str, str]:
    """What the administrator enters at the identity provider for a SAML app."""

    def url(name: str) -> str:
        return request.build_absolute_uri(reverse(name, kwargs={"organization_slug": SAML_SLUG}))

    metadata = url("saml_metadata")
    # allauth uses the metadata URL as the service provider's entity ID.
    return {"acs_url": url("saml_acs"), "entity_id": metadata, "metadata_url": metadata}


@never_cache
@require_http_methods(["GET", "POST"])
def start(request: HttpRequest) -> HttpResponse:
    installation = Installation.get()
    grant = grants.current(request)
    if grant is not None:
        return redirect("setup:identity_provider" if grant.recovery else "setup:organization")
    form = TokenForm(request.POST or None)
    if request.method == "POST":
        if not exchange_limiter.allow(client_key(request)):
            form.add_error(None, "Too many attempts. Wait a minute and try again.")
        elif form.is_valid():
            grant = grants.exchange(request, form.cleaned_data["token"])
            if grant is not None and installation.is_set_up and not grant.recovery:
                grants.end(request)
                grant = None
            if grant is not None:
                logger.info("setup_started", recovery=grant.recovery)
                return redirect(
                    "setup:identity_provider" if grant.recovery else "setup:organization"
                )
            logger.warning("setup_link_rejected")
            form.add_error(
                "token",
                "This setup link is invalid, expired or already used. "
                'Create a new one with iki-server setup_link --operator "$USER".',
            )
    template = (
        "setup/already_set_up.html"
        if installation.is_set_up and request.method == "GET"
        else "setup/start.html"
    )
    return render(
        request,
        template,
        {"form": form, "steps": STEPS, "step": 0},
        status=400 if form.errors else 200,
    )


def _suggested_zone(request: HttpRequest) -> str:
    """The zone a first setup suggests: the administrator's browser's, which iki.js names
    in a cookie on the page before, else the host's."""
    browser = request.COOKIES.get(timezones.COOKIE, "")
    try:
        validate_zone(browser)
    except ValidationError:
        return host_zone()
    return browser


@requires_grant
def organization(request: HttpRequest) -> HttpResponse:
    installation = Installation.get()
    if installation.is_set_up:
        return redirect("setup:identity_provider")
    form = SetupOrganizationForm(
        request.POST if request.method == "POST" else None,
        initial={
            "organization_name": installation.organization_name,
            "time_zone": installation.time_zone
            if installation.organization_name
            else _suggested_zone(request),
        },
    )
    if request.method == "POST" and form.is_valid():
        installation.organization_name = form.cleaned_data["organization_name"]
        installation.time_zone = form.cleaned_data["time_zone"]
        installation.save(update_fields=["organization_name", "time_zone", "updated_at"])
        return redirect("setup:identity_provider")
    return _render(
        request, "setup/organization.html", 1, {"form": form}, status=400 if form.errors else 200
    )


@requires_grant
def identity_provider(request: HttpRequest) -> HttpResponse:
    grant = grants.current(request)
    assert grant is not None  # noqa: S101 - guaranteed by @requires_grant
    current = grant.identity_provider() or (
        IdentityProvider.objects.filter(is_enabled=True).first() if grant.recovery else None
    )
    requested = request.POST.get("protocol") or request.GET.get("protocol")
    if requested in Protocol.values:
        protocol = Protocol(requested)
    else:
        protocol = Protocol(current.protocol) if current else Protocol.OIDC
    if current is not None and current.protocol != protocol:
        current = None
    signing_form = SigningAssuranceForm(
        request.POST if request.method == "POST" else None,
        protocol=protocol,
        provider=current,
        pending=grant.signing_policy if current is not None else None,
    )
    if protocol == Protocol.SAML:
        return _saml_provider(request, current, signing_form, str(grant.token.pk))
    return _oidc_provider(request, current, signing_form, str(grant.token.pk))


def _oidc_provider(
    request: HttpRequest,
    current: IdentityProvider | None,
    signing_form: SigningAssuranceForm,
    operation: str,
) -> HttpResponse:
    cilogon = (
        request.POST.get("issuer", "").strip() == CILOGON_ISSUER
        if request.method == "POST"
        else request.GET.get("provider") == "cilogon"
    )
    if cilogon:
        current = IdentityProvider.objects.filter(
            protocol=Protocol.OIDC, issuer=CILOGON_ISSUER
        ).first()
    if current:
        provider_id = current.provider_id
    elif cilogon and not IdentityProvider.objects.filter(provider_id=CILOGON_PROVIDER_ID).exists():
        provider_id = CILOGON_PROVIDER_ID
    else:
        provider_id = request.session.setdefault(_PENDING_PROVIDER_ID, new_provider_id())
    initial = (
        {
            "display_name": current.display_name,
            "issuer": current.issuer,
            "google_workspace_domains": ", ".join(current.google_workspace_domains),
            "cilogon_allowed": ", ".join(current.cilogon_allowed),
            "client_id": current.client_id,
        }
        if current
        else {"display_name": "CILogon", "issuer": CILOGON_ISSUER}
        if cilogon
        else {}
    )
    form = IdentityProviderForm(
        request.POST or None, initial=initial, has_secret=current is not None
    )
    if request.method == "POST" and form.is_valid() and signing_form.is_valid():
        data = form.cleaned_data
        existing = IdentityProvider.objects.filter(
            protocol=Protocol.OIDC, issuer=data["issuer"]
        ).first()
        if existing is None and not data["client_secret"]:
            form.add_error("client_secret", "Enter the client secret.")
        else:
            try:
                metadata = discover(data["issuer"], allow_http=not settings.HTTPS)
            except DiscoveryError as error:
                form.add_error("issuer", str(error))
            else:
                provider = existing or IdentityProvider(
                    protocol=Protocol.OIDC,
                    issuer=data["issuer"],
                    provider_id=provider_id if current is None else new_provider_id(),
                )
                provider.display_name = data["display_name"]
                provider.client_id = data["client_id"]
                if data["client_secret"]:
                    provider.client_secret = data["client_secret"]
                provider.token_auth_method = metadata.token_auth_method
                provider.google_workspace_domains = data["google_workspace_domains"]
                provider.cilogon_allowed = data["cilogon_allowed"]
                provider.authorization_endpoint = metadata.authorization_endpoint
                if existing:
                    provider.save(
                        setup_operation=operation,
                        update_fields=[
                            "display_name",
                            "client_id",
                            "client_secret_encrypted",
                            "token_auth_method",
                            "google_workspace_domains",
                            "cilogon_allowed",
                            "authorization_endpoint",
                            "updated_at",
                        ],
                    )
                else:
                    provider.save(setup_operation=operation)
                if provider.is_google_workspace_oidc:
                    # Recovery must prove the saved domains with a fresh Google callback.
                    request.session.pop(LOGIN_PROVIDER_SESSION_KEY, None)
                return _saved(request, provider, signing_form.cleaned_data["policy"])
    return _render(
        request,
        "setup/identity_provider.html",
        2,
        {
            "form": form,
            "signing_form": signing_form,
            "protocol": Protocol.OIDC,
            "cilogon": cilogon or (current is not None and current.issuer == CILOGON_ISSUER),
            "redirect_uri": _redirect_uri(request, provider_id),
        },
        status=400 if form.errors or signing_form.errors else 200,
    )


def _saml_provider(
    request: HttpRequest,
    current: IdentityProvider | None,
    signing_form: SigningAssuranceForm,
    operation: str,
) -> HttpResponse:
    initial = (
        {"display_name": current.display_name, "metadata_url": current.saml_metadata_url}
        if current
        else {}
    )
    form = SamlProviderForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid() and signing_form.is_valid():
        data = form.cleaned_data
        metadata_source = "metadata_url" if data["metadata_url"] else "metadata_xml"
        read = saml.fetch_metadata if data["metadata_url"] else saml.parse_metadata
        try:
            metadata = read(
                data[metadata_source],
                aggregate_entity_id=data["aggregate_entity_id"],
                federation_certificate=data["federation_certificate"],
            )
            existing = IdentityProvider.objects.filter(
                protocol=Protocol.SAML, issuer=metadata.entity_id
            ).first()
            if existing and existing.saml_scopes and not metadata.scopes:
                raise DiscoveryError(
                    "This provider’s metadata must still declare its shibmd:Scope."
                )
        except DiscoveryError as error:
            form.add_error(metadata_source, str(error))
        else:
            provider = existing or IdentityProvider(
                protocol=Protocol.SAML,
                issuer=metadata.entity_id,
                provider_id=request.session.pop(_PENDING_PROVIDER_ID, None) or new_provider_id(),
            )
            provider.display_name = data["display_name"]
            provider.authorization_endpoint = metadata.sso_url
            provider.saml_certificate = metadata.certificate
            provider.saml_certificate_expires_at = metadata.certificate_expires_at
            provider.saml_metadata_url = data["metadata_url"] or ""
            provider.saml_scopes = list(metadata.scopes)
            provider.client_id, provider.client_secret_encrypted = "", ""
            provider.token_auth_method = TokenAuthMethod.CLIENT_SECRET_BASIC
            if existing:
                provider.save(
                    setup_operation=operation,
                    update_fields=[
                        "display_name",
                        "authorization_endpoint",
                        "saml_certificate",
                        "saml_certificate_expires_at",
                        "saml_metadata_url",
                        "saml_scopes",
                        "client_id",
                        "client_secret_encrypted",
                        "token_auth_method",
                        "updated_at",
                    ],
                )
            else:
                provider.save(setup_operation=operation)
            return _saved(request, provider, signing_form.cleaned_data["policy"])
    return _render(
        request,
        "setup/identity_provider.html",
        2,
        {
            "form": form,
            "signing_form": signing_form,
            "protocol": Protocol.SAML,
            **_saml_urls(request),
        },
        status=400 if form.errors or signing_form.errors else 200,
    )


def _saved(request: HttpRequest, provider: IdentityProvider, policy: SigningPolicy) -> HttpResponse:
    grants.set_identity_provider(request, provider, policy)
    request.session.pop(_PENDING_PROVIDER_ID, None)
    logger.info(
        "identity_provider_saved",
        provider_id=provider.provider_id,
        protocol=provider.protocol,
    )
    return redirect("setup:verify")


def _signed_in_with(request: HttpRequest, provider: IdentityProvider) -> bool:
    return bool(
        request.user.is_authenticated
        and request.session.get(LOGIN_PROVIDER_SESSION_KEY) == str(provider.pk)
    )


@requires_grant
def verify(request: HttpRequest) -> HttpResponse:
    grant = grants.current(request)
    provider = grant.identity_provider() if grant else None
    if provider is None:
        return redirect("setup:identity_provider")
    if _signed_in_with(request, provider):
        return redirect("setup:complete")
    return _render(
        request,
        "setup/verify.html",
        3,
        {
            "provider": provider,
            "redirect_uri": _redirect_uri(request, provider.provider_id),
            "sign_in_url": provider.sign_in_url(),
            "next": reverse("setup:complete"),
            **(_saml_urls(request) if provider.is_saml else {}),
        },
    )


@requires_grant
def complete(request: HttpRequest) -> HttpResponse:
    grant = grants.current(request)
    provider = grant.identity_provider() if grant else None
    if grant is None or provider is None or not _signed_in_with(request, provider):
        return redirect("setup:verify")
    policy = grant.signing_policy or SigningPolicy.read(provider)
    user: User = request.user  # type: ignore[assignment]
    if request.method == "POST":
        recovery = grant.recovery
        with transaction.atomic():
            active_provider(lock=True)
            now = timezone.now()
            for previous in IdentityProvider.objects.exclude(pk=provider.pk).filter(
                is_enabled=True
            ):
                previous.is_enabled = False
                previous.enabled_at = None
                previous.save(
                    actor=user,
                    setup_operation=str(grant.token.pk),
                    update_fields=["is_enabled", "enabled_at"],
                )
            provider.is_enabled = True
            provider.enabled_at = now
            provider.signing_assurance = policy.mode
            provider.signing_contexts = list(policy.contexts)
            provider.save(
                actor=user,
                setup_operation=str(grant.token.pk),
                update_fields=[
                    "is_enabled",
                    "enabled_at",
                    "updated_at",
                    "signing_assurance",
                    "signing_contexts",
                ],
            )
            services.grant_org_role(
                user, OrgRole.ORG_ADMIN, by=None, setup_grant=str(grant.token.pk)
            )
            installation = Installation.get()
            if installation.setup_completed_at is None:
                installation.setup_completed_at = now
                installation.save(update_fields=["setup_completed_at", "updated_at"])
            grants.end(request)
            audit.record(
                "identity_provider.enabled",
                actor=user,
                target=provider,
                data={
                    "issuer": provider.issuer,
                    "provider_id": provider.provider_id,
                    "protocol": provider.protocol,
                    "signing_assurance": policy.mode,
                    "signing_contexts": list(policy.contexts),
                },
            )
            audit.record(
                "setup.completed",
                actor=user,
                target=user,
                data={
                    "recovery": recovery,
                    "time_zone": installation.time_zone,
                    "setup_grant": str(grant.token.pk),
                },
            )
        csp.clear_cache()
        return redirect("setup:done")
    return _render(request, "setup/complete.html", 4, {"provider": provider})


@never_cache
@require_http_methods(["GET"])
def done(request: HttpRequest) -> HttpResponse:
    if not (Installation.get().is_set_up and request.user.is_authenticated):
        return redirect("home")
    from iki_server.scim.tokens import scim_enabled

    return render(
        request, "setup/done.html", {"steps": STEPS, "step": 5, "provisioned": scim_enabled()}
    )

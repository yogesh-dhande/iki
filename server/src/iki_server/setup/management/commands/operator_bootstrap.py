"""Stage initial setup from a private JSON file or standard input."""

import json
import sys
from pathlib import Path
from typing import Any

from django import forms
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from requests import RequestException

from iki_server.accounts import saml
from iki_server.accounts.models import IdentityProvider, Protocol
from iki_server.accounts.oidc import DiscoveryError, check_url, discover
from iki_server.accounts.signing_forms import SigningAssuranceForm
from iki_server.audit import log as audit
from iki_server.setup import bootstrap
from iki_server.setup.forms import IdentityProviderForm, OrganizationForm, SamlProviderForm
from iki_server.setup.models import Installation

MAX_CONFIG_BYTES = 256 * 1024


def _read_config(source: str) -> dict[str, str]:
    try:
        if source == "-":
            raw = sys.stdin.buffer.read(MAX_CONFIG_BYTES + 1)
        else:
            with Path(source).open("rb") as stream:
                raw = stream.read(MAX_CONFIG_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_CONFIG_BYTES else None
    except (OSError, ValueError, RecursionError):
        raise CommandError("Cannot read the bootstrap configuration as JSON.") from None
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise CommandError("Supply a JSON object of string settings within 256 KiB.")
    return data


def _provider(config: dict[str, str]) -> IdentityProvider:
    protocol = config.get("protocol")
    if protocol is None or protocol not in Protocol.values:
        raise CommandError("Set protocol to oidc or saml.")
    oidc = protocol == Protocol.OIDC
    form = IdentityProviderForm(config) if oidc else SamlProviderForm(config)
    signing = SigningAssuranceForm(config, protocol=protocol)
    allowed = {"protocol", "organization_name", "admin_subject", *form.fields, *signing.fields}
    if oidc:
        allowed.add("provider_id")
    if config.keys() - allowed:
        raise CommandError("The bootstrap configuration contains an unknown setting.")
    if not form.is_valid() or not signing.is_valid():
        invalid = ", ".join(sorted(set(form.errors) | set(signing.errors)))
        raise CommandError(f"Correct the bootstrap settings for: {invalid}.")
    data = form.cleaned_data
    policy = signing.cleaned_data["policy"]
    provider = IdentityProvider(
        protocol=protocol,
        display_name=data["display_name"],
        signing_assurance=policy.mode,
        signing_contexts=list(policy.contexts),
    )
    try:
        if oidc:
            provider.provider_id = forms.SlugField(max_length=32).clean(
                config.get("provider_id", "")
            )
            provider.issuer = data["issuer"]
            metadata = discover(provider.issuer, allow_http=not settings.HTTPS)
            provider.authorization_endpoint = metadata.authorization_endpoint
            provider.token_auth_method = metadata.token_auth_method
            provider.client_id = data["client_id"]
            provider.client_secret = data["client_secret"]
            provider.google_workspace_domains = data["google_workspace_domains"]
        else:
            url = data["metadata_url"]
            if url:
                check_url(url, allow_http=not settings.HTTPS, what="metadata URL")
            read = saml.fetch_metadata if url else saml.parse_metadata
            saml_metadata = read(
                url or data["metadata_xml"],
                aggregate_entity_id=data["aggregate_entity_id"],
                federation_certificate=data["federation_certificate"],
            )
            check_url(
                saml_metadata.sso_url, allow_http=not settings.HTTPS, what="single sign-on URL"
            )
            provider.issuer = saml_metadata.entity_id
            provider.authorization_endpoint = saml_metadata.sso_url
            provider.saml_certificate = saml_metadata.certificate
            provider.saml_certificate_expires_at = saml_metadata.certificate_expires_at
            provider.saml_metadata_url = url
            provider.saml_scopes = list(saml_metadata.scopes)
    except forms.ValidationError:
        raise CommandError(
            "Set provider_id to the OIDC callback slug, up to 32 characters."
        ) from None
    except (DiscoveryError, RequestException, ValueError):
        # Discovery errors may contain operator input or data returned by the IdP.
        raise CommandError("Could not verify the identity provider's metadata.") from None
    if len(provider.authorization_endpoint) > 500:
        raise CommandError("The identity provider's sign-in endpoint is too long.")
    return provider


class Command(BaseCommand):
    help = "Stage initial sign-in and invite the first Org Admin. Run with deployment access."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--config", required=True, help="Read a private JSON file, or use - for standard input."
        )

    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        if Installation.get().is_set_up:
            raise CommandError("Iki is already set up.")
        config = _read_config(options["config"])
        form = OrganizationForm(config)
        subject = config.get("admin_subject", "")
        if not form.is_valid():
            raise CommandError("Set a non-empty organization_name up to 100 characters.")
        if not subject.strip() or len(subject) > 255 or "\x00" in subject:
            raise CommandError("Set admin_subject to the designated administrator's SSO subject.")
        provider = _provider(config)
        try:
            with audit.cli():
                invitation = bootstrap.stage(
                    form.cleaned_data["organization_name"], provider, subject
                )
        except bootstrap.BootstrapRefusedError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(
            f"First administrator invited until {invitation.expires_at.isoformat()}. "
            "They can open Iki's sign-in page to complete setup."
        )

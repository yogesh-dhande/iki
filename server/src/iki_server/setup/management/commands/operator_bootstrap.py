"""Stage initial setup from a private JSON file or standard input."""

import json
import os
import sys
from pathlib import Path
from typing import Any

from django import forms
from django.conf import settings
from django.core.management.base import CommandError, CommandParser
from django.db import transaction
from requests import RequestException

from iki_server.accounts import saml
from iki_server.accounts.models import SERVICE_ACCOUNT_DOMAIN, IdentityProvider, Protocol
from iki_server.accounts.oidc import (
    DiscoveryError,
    ProviderConnectionError,
    ProviderTLSError,
    check_url,
    discover,
)
from iki_server.accounts.signing_forms import SigningAssuranceForm
from iki_server.audit import log as audit
from iki_server.audit.commands import OperatorCommand
from iki_server.setup import bootstrap, personal
from iki_server.setup.forms import IdentityProviderForm, SamlProviderForm, SetupOrganizationForm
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
    allowed = {
        "protocol",
        "organization_name",
        "time_zone",
        "admin_subject",
        *form.fields,
        *signing.fields,
    }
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
            provider.cilogon_allowed = data["cilogon_allowed"]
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
    except ProviderTLSError:
        raise CommandError(
            "Could not verify the identity provider's TLS certificate. Check its hostname "
            "and certificate chain. For a private CA, use --identity-provider-ca-file."
        ) from None
    except ProviderConnectionError:
        raise CommandError(
            "Could not connect to the identity provider. Check DNS, the port and the "
            "network policy. For a private network, use --identity-provider-network."
        ) from None
    except (DiscoveryError, RequestException, ValueError):
        # Discovery errors may contain operator input or data returned by the IdP.
        raise CommandError(
            "Could not verify the identity provider's metadata. Check the OIDC issuer "
            "and discovery document or the SAML metadata."
        ) from None
    if len(provider.authorization_endpoint) > 500:
        raise CommandError("The identity provider's sign-in endpoint is too long.")
    return provider


def _personal(config: dict[str, str], output: str | None) -> str:
    if config.keys() - {"organization_name", "time_zone", "admin_name", "admin_email"}:
        raise CommandError("The personal bootstrap configuration contains an unknown setting.")
    form = SetupOrganizationForm(config)
    try:
        name = forms.CharField(max_length=200).clean(config.get("admin_name", ""))
        email = forms.EmailField(max_length=254).clean(config.get("admin_email", ""))
    except forms.ValidationError:
        raise CommandError("Set admin_name and a valid admin_email.") from None
    if not form.is_valid():
        raise CommandError(form.errors.as_text())
    if email.lower().endswith("@" + SERVICE_ACCOUNT_DOMAIN):
        raise CommandError("Set a valid organization_name and personal admin_email.")
    if not output:
        raise CommandError("Set --invitation-out to a new private file for the invitation code.")
    path = Path(output)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        raise CommandError("Could not create the private invitation file.") from None
    try:
        with audit.cli(), transaction.atomic(), os.fdopen(fd, "w") as stream:
            invitation, token = personal.stage(
                form.cleaned_data["organization_name"],
                name,
                email,
                time_zone=form.cleaned_data["time_zone"],
            )
            stream.write(token + "\n")
    except (bootstrap.BootstrapRefusedError, OSError) as error:
        path.unlink()
        if isinstance(error, bootstrap.BootstrapRefusedError):
            raise CommandError(str(error)) from None
        raise CommandError("Could not write the private invitation file.") from None
    except BaseException:
        path.unlink()
        raise
    return invitation.expires_at.isoformat()


class Command(OperatorCommand):
    help = "Stage initial sign-in and invite the first Org Admin. Run with deployment access."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--config", required=True, help="Read a private JSON file, or use - for standard input."
        )

        parser.add_argument(
            "--invitation-out", help="Create this private file for the personal invitation code."
        )

        parser.add_argument(
            "--convert-to-sso",
            action="store_true",
            help="Invite the existing personal administrator to switch to OIDC or SAML.",
        )

    def handle(self, *args: object, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        convert = options["convert_to_sso"]
        installation = Installation.get()
        if convert and (not installation.is_set_up or not installation.is_personal):
            raise CommandError("Only a completed personal setup can switch to SSO.")
        if not convert and installation.is_set_up:
            raise CommandError("Iki is already set up.")
        config = _read_config(options["config"])
        profile = config.pop("profile", "organization")
        if profile == "personal":
            if convert:
                raise CommandError("Use the organization profile to switch to SSO.")
            expires = _personal(config, options["invitation_out"])
            self.stdout.write(f"First administrator invited until {expires}. Open Iki to enroll.")
            return
        if profile != "organization" or options["invitation_out"]:
            raise CommandError(
                "Set profile to organization or personal. Only personal uses --invitation-out."
            )
        if installation.is_personal and not convert:
            raise CommandError("Personal setup has already been selected.")
        if convert:
            config["time_zone"] = installation.time_zone
        form = SetupOrganizationForm(config)
        subject = config.get("admin_subject", "")
        if not form.is_valid():
            raise CommandError(form.errors.as_text())
        if not subject.strip() or len(subject) > 255 or "\x00" in subject:
            raise CommandError("Set admin_subject to the designated administrator's SSO subject.")
        provider = _provider(config)
        try:
            with audit.cli():
                invitation = bootstrap.stage(
                    form.cleaned_data["organization_name"],
                    provider,
                    subject,
                    time_zone=form.cleaned_data["time_zone"],
                    convert_personal=convert,
                )
        except bootstrap.BootstrapRefusedError as error:
            raise CommandError(str(error)) from None
        admin = "Administrator" if convert else "First administrator"
        action = "switch to SSO" if convert else "complete setup"
        self.stdout.write(
            f"{admin} invited until {invitation.expires_at.isoformat()}. "
            f"They can open Iki's sign-in page to {action}."
        )

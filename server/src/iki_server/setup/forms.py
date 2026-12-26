import re
from typing import Any, cast

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import DomainNameValidator

from iki_server.accounts import cilogon
from iki_server.accounts.google_workspace import is_google
from iki_server.accounts.oidc import CILOGON_ISSUER
from iki_server.org.calendar import ZONE_LENGTH, validate_zone, zone_label, zone_names


class TokenForm(forms.Form):
    token = forms.CharField(
        label="Setup code",
        max_length=200,
        strip=True,
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "spellcheck": "false", "autofocus": True}
        ),
        help_text="The code after # in the link from iki-server setup_link.",
    )


class OrganizationForm(forms.Form):
    organization_name = forms.CharField(
        label="Organization name",
        max_length=100,
        strip=True,
        widget=forms.TextInput(attrs={"autocomplete": "organization", "autofocus": True}),
        help_text="Shown on the sign-in page and in page titles.",
    )


class SetupOrganizationForm(OrganizationForm):
    time_zone = forms.CharField(
        label="Deployment time zone",
        max_length=ZONE_LENGTH,
        validators=[validate_zone],
        widget=forms.Select(attrs={"autocomplete": "off"}),
        help_text="New projects start in this time zone.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(*args, **kwargs)
        # Each zone with its offset now, as the web app's picker shows them. A zone that's
        # chosen but not offered (a host's US/Pacific) is offered too, so it stays chosen.
        names = list(zone_names())
        chosen = self["time_zone"].value()
        if isinstance(chosen, str) and chosen not in names:
            try:
                validate_zone(chosen)
            except ValidationError:
                pass
            else:
                names.insert(0, chosen)
        widget = cast("forms.Select", self.fields["time_zone"].widget)
        widget.choices = [(name, zone_label(name)) for name in names]


class IdentityProviderForm(forms.Form):
    display_name = forms.CharField(
        label="Provider name",
        max_length=100,
        strip=True,
        help_text=(
            "The sign-in button reads “Continue with …”, "
            "for example “Okta” or “Microsoft Entra ID”."
        ),
    )
    issuer = forms.URLField(
        label="Issuer URL",
        max_length=500,
        assume_scheme="https",
        widget=forms.URLInput(
            attrs={"spellcheck": "false", "placeholder": "https://login.example.com/"}
        ),
        help_text=(
            "Exactly as your provider reports it. "
            "Iki reads /.well-known/openid-configuration under it."
        ),
    )
    google_workspace_domains = forms.CharField(
        label="Google Workspace domains",
        max_length=4000,
        required=False,
        widget=forms.TextInput(attrs={"spellcheck": "false", "placeholder": "example.edu"}),
        help_text="For Google, enter the Workspace domains that can sign in, separated by commas.",
    )
    cilogon_allowed = forms.CharField(
        label="Who can sign in",
        max_length=20_000,
        required=False,
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "spellcheck": "false",
                "placeholder": "https://idp.example.edu/idp/shibboleth, example.edu",
            }
        ),
        help_text=(
            "Institutions’ identity provider IDs, or email domains, separated by commas. "
            "Nobody else can sign in."
        ),
    )
    client_id = forms.CharField(
        label="Client ID",
        max_length=255,
        strip=True,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    client_secret = forms.CharField(
        label="Client secret",
        max_length=2000,
        strip=True,
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
        help_text="Stored encrypted.",
    )

    def __init__(self, *args: Any, has_secret: bool = False, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(*args, **kwargs)
        self.has_secret = has_secret
        if has_secret:
            self.fields[
                "client_secret"
            ].help_text = "Stored encrypted. Leave empty to keep the current secret."

    def clean_issuer(self) -> str:
        return str(self.cleaned_data["issuer"]).strip()

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if not self.has_secret and not data.get("client_secret"):
            self.add_error("client_secret", "Enter the client secret.")
        issuer = data.get("issuer")
        raw_domains = data.get("google_workspace_domains", "")
        if issuer and is_google(issuer):
            domains = sorted(
                {
                    domain.lower().removesuffix(".")
                    for domain in re.split(r"[,\s]+", raw_domains)
                    if domain
                }
            )
            if not domains:
                self.add_error(
                    "google_workspace_domains", "Enter at least one Google Workspace domain."
                )
            else:
                validate_domain = DomainNameValidator(accept_idna=False)
                try:
                    for domain in domains:
                        validate_domain(domain)
                except ValidationError:
                    self.add_error(
                        "google_workspace_domains",
                        "Enter complete domain names, such as example.edu.",
                    )
                else:
                    data["google_workspace_domains"] = domains
        elif issuer and raw_domains:
            self.add_error(
                "google_workspace_domains", "These domains apply only to Google Workspace."
            )
        else:
            data["google_workspace_domains"] = []
        raw_allowed = data.get("cilogon_allowed", "")
        if issuer == CILOGON_ISSUER:
            try:
                allowed = cilogon.parse(raw_allowed)
            except ValidationError as error:
                self.add_error("cilogon_allowed", error)
            else:
                if allowed:
                    data["cilogon_allowed"] = allowed
                else:
                    self.add_error(
                        "cilogon_allowed",
                        "Enter at least one identity provider ID or email domain.",
                    )
        elif issuer and raw_allowed:
            self.add_error("cilogon_allowed", "These apply only to CILogon.")
        else:
            data["cilogon_allowed"] = []
        return data


class SamlProviderForm(forms.Form):
    display_name = forms.CharField(
        label="Provider name",
        max_length=100,
        strip=True,
        help_text=(
            "The sign-in button reads “Continue with …”, "
            "for example “Okta” or “Microsoft Entra ID”."
        ),
    )
    metadata_url = forms.URLField(
        label="Metadata URL",
        max_length=1000,
        required=False,
        assume_scheme="https",
        widget=forms.URLInput(attrs={"spellcheck": "false"}),
        help_text=(
            "Entra ID calls it the App Federation Metadata URL; Okta shows it as the "
            "Metadata URL on the app’s Sign On tab."
        ),
    )
    metadata_xml = forms.CharField(
        label="Or paste the metadata XML",
        max_length=200_000,
        required=False,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 5, "spellcheck": "false"}),
    )

    aggregate_entity_id = forms.CharField(
        label="Campus IdP entity ID",
        max_length=500,
        required=False,
        widget=forms.TextInput(attrs={"spellcheck": "false"}),
        help_text="The exact entity ID in the federation metadata.",
    )
    federation_certificate = forms.CharField(
        label="Federation signing certificate",
        max_length=16_000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 5, "spellcheck": "false"}),
        help_text="Paste the PEM certificate from the federation’s trusted distribution channel.",
    )

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if not data.get("metadata_url") and not data.get("metadata_xml"):
            self.add_error("metadata_url", "Enter the metadata URL, or paste the metadata XML.")
        elif data.get("metadata_url") and data.get("metadata_xml"):
            self.add_error("metadata_xml", "Give either the URL or the XML, not both.")
        if data.get("aggregate_entity_id") and not data.get("federation_certificate"):
            self.add_error("federation_certificate", "Enter the federation’s signing certificate.")
        elif data.get("federation_certificate") and not data.get("aggregate_entity_id"):
            self.add_error("aggregate_entity_id", "Enter the campus IdP entity ID.")
        return data

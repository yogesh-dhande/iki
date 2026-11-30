"""Signing assurance settings used in setup and by Org Admins."""

from typing import Any

from django import forms

from iki_server.accounts.models import IdentityProvider, SigningAssurance
from iki_server.accounts.signing import SigningPolicy, modes


class SigningAssuranceForm(forms.Form):
    signing_contexts = forms.CharField(
        label="Authentication context",
        required=False,
        max_length=2000,
        help_text=(
            "For OpenID Connect acr or SAML, enter the provider’s second-factor context values "
            "separated by spaces. For Microsoft Entra, enter one context ID, such as c1. "
            "Leave empty for the other methods."
        ),
        widget=forms.TextInput(attrs={"spellcheck": "false"}),
    )

    def __init__(
        self,
        data: Any = None,  # noqa: ANN401 - Django form data
        *,
        protocol: str,
        provider: IdentityProvider | None = None,
        pending: SigningPolicy | None = None,
        require_reason: bool = False,
    ) -> None:
        self.protocol = protocol
        contexts = pending.contexts if pending else provider.signing_contexts if provider else ()
        if not isinstance(contexts, (list, tuple)) or not all(isinstance(c, str) for c in contexts):
            contexts = ()
        initial = {
            "signing_assurance": pending.mode
            if pending
            else (provider.signing_assurance if provider else SigningAssurance.RE_SIGN_IN),
            "signing_contexts": " ".join(contexts),
        }
        # Setup clients without optional signing settings keep the provider's existing policy.
        if data is not None and "signing_assurance" not in data and not require_reason:
            data = {
                **initial,
                "signing_contexts": data.get("signing_contexts", initial["signing_contexts"]),
            }
        super().__init__(data, initial=initial)
        self.fields["signing_assurance"] = forms.ChoiceField(
            label="Signing assurance", choices=[(m.value, m.label) for m in modes(protocol)]
        )
        if require_reason:
            self.fields["signing_reason"] = forms.CharField(
                label="Reason for the change",
                max_length=2000,
                widget=forms.TextInput(),
                help_text="Recorded in the audit log.",
            )

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if "signing_assurance" in data and "signing_contexts" in data:
            candidate = IdentityProvider(
                protocol=self.protocol,
                signing_assurance=data["signing_assurance"],
                signing_contexts=list(dict.fromkeys(data["signing_contexts"].split())),
            )
            try:
                data["policy"] = SigningPolicy.read(candidate)
            except ValueError as error:
                self.add_error("signing_contexts", str(error))
        return data

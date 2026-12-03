"""The authentication evidence an identity provider must supply for a signature."""

import re
from dataclasses import dataclass

from iki_server.accounts import google_workspace
from iki_server.accounts.models import IdentityProvider, Protocol, SigningAssurance
from iki_server.accounts.oidc import is_shared_entra_issuer

CONTEXT_MODES = frozenset(
    {SigningAssurance.OIDC_ACR, SigningAssurance.ENTRA_ACRS, SigningAssurance.SAML_CONTEXT}
)

# RFC 8176 reports authentication methods, some of which are single factors.
# Accept an explicit MFA assertion or reported methods from distinct factor types.
_FACTOR_METHODS = (
    frozenset({"pwd", "pin", "kba"}),
    frozenset({"otp", "hwk", "swk", "sms", "tel", "sc"}),
    frozenset({"face", "fpt", "iris", "retina", "vbm"}),
)
SECOND_FACTOR_REQUIRED = (
    "This review procedure needs signatures with a second factor, which Iki doesn’t require "
    "yet. An Org Admin can require one in Admin → Sign-in and provisioning → Signing assurance."
)


@dataclass(frozen=True)
class SigningPolicy:
    mode: SigningAssurance
    contexts: tuple[str, ...] = ()

    @property
    def requires_second_factor(self) -> bool:
        return self.mode != SigningAssurance.RE_SIGN_IN

    @classmethod
    def read(cls, provider: IdentityProvider) -> "SigningPolicy":
        """Validate even stored settings before using them to make or describe a signature."""
        mode = SigningAssurance(provider.signing_assurance)
        contexts = provider.signing_contexts
        if not isinstance(contexts, list) or any(
            not isinstance(c, str)
            or not c
            or len(c) > 500
            or any(ch.isspace() or not ch.isprintable() for ch in c)
            for c in contexts
        ):
            raise ValueError("Enter context values separated by spaces.")
        if mode not in modes(provider.protocol):
            raise ValueError("Choose an assurance method for this provider’s sign-in protocol.")
        if mode in CONTEXT_MODES and not contexts:
            raise ValueError("Enter the authentication context your provider returns.")
        if mode not in CONTEXT_MODES and contexts:
            raise ValueError("Clear the authentication context values for this method.")
        if mode == SigningAssurance.ENTRA_ACRS and (
            len(contexts) != 1 or not re.fullmatch(r"c(?:[1-9]|1[0-9]|2[0-5])", contexts[0])
        ):
            raise ValueError("Enter one Microsoft Entra authentication context ID, c1 through c25.")
        return cls(mode, tuple(contexts))

    def verified_context(
        self, context: str, methods: tuple[str, ...], entra_contexts: tuple[str, ...]
    ) -> str | None:
        """The context to record on success, or None when the evidence doesn't suffice."""
        if self.mode == SigningAssurance.RE_SIGN_IN:
            return context
        if self.mode == SigningAssurance.OIDC_AMR:
            supplied = set(methods)
            if "mfa" in supplied or sum(bool(supplied & group) for group in _FACTOR_METHODS) >= 2:
                return context
            return None
        if self.mode == SigningAssurance.ENTRA_ACRS:
            return self.contexts[0] if self.contexts[0] in entra_contexts else None
        return context if context in self.contexts else None


def modes(protocol: str) -> tuple[SigningAssurance, ...]:
    if protocol == Protocol.SAML:
        return SigningAssurance.RE_SIGN_IN, SigningAssurance.SAML_CONTEXT
    if protocol == Protocol.OIDC:
        return (
            SigningAssurance.RE_SIGN_IN,
            SigningAssurance.OIDC_ACR,
            SigningAssurance.OIDC_AMR,
            SigningAssurance.ENTRA_ACRS,
        )
    return ()


def unavailable_reason(provider: IdentityProvider) -> str | None:
    if provider.is_google_workspace_oidc:
        return google_workspace.SIGNING_UNAVAILABLE
    if not provider.is_saml and is_shared_entra_issuer(provider.issuer):
        return "Ask an Org Admin to configure a Microsoft Entra issuer for your tenant."
    return None


def requires_second_factor(provider: IdentityProvider | None) -> bool:
    if provider is None or unavailable_reason(provider):
        return False
    try:
        return SigningPolicy.read(provider).requires_second_factor
    except ValueError:
        return False


def active_provider(*, lock: bool = False) -> IdentityProvider | None:
    providers = IdentityProvider.objects.filter(is_enabled=True)
    if lock:
        providers = providers.select_for_update(no_key=True)
    return providers.first()

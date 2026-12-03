"""Google's OIDC issuer serves many organizations and personal accounts."""

from typing import Any
from urllib.parse import urlsplit

ISSUER = "https://accounts.google.com"
SIGNING_UNAVAILABLE = (
    "Google Workspace over OpenID Connect can’t be used for Part 11 signing. "
    "Ask an Org Admin to connect an identity provider that supports signing in again on demand."
)


def is_google(issuer: str) -> bool:
    return urlsplit(issuer).hostname == "accounts.google.com"


def permits_domain(domains: object, claims: dict[str, Any]) -> bool:
    hosted_domain = claims.get("hd")
    return (
        isinstance(domains, list)
        and isinstance(hosted_domain, str)
        and hosted_domain.lower() in domains
    )

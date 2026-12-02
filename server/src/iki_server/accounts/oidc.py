"""OpenID Connect discovery, used to check a provider before it is saved."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from allauth.socialaccount.providers.openid_connect.provider import OpenIDConnectProvider

from iki_server import __version__

TIMEOUT = (5, 10)  # connect, read (seconds)
MAX_BYTES = 512 * 1024
CILOGON_ISSUER = "https://cilogon.org"
CILOGON_PROVIDER_ID = "cilogon"


def scopes(issuer: str) -> list[str]:
    defaults = ["openid", "profile", "email"]
    if issuer == CILOGON_ISSUER:
        defaults.append("org.cilogon.userinfo")
    return defaults


class DiscoveryError(Exception):
    """The provider can't be used. The message is safe to show to the administrator."""


@dataclass(frozen=True)
class ProviderMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    token_auth_method: str


def discovery_url(issuer: str) -> str:
    return issuer.rstrip("/") + "/.well-known/openid-configuration"


def check_url(url: str, *, allow_http: bool, what: str, allow_query: bool = False) -> None:
    parts = urlsplit(url)
    allowed = {"https", "http"} if allow_http else {"https"}
    if parts.scheme not in allowed or not parts.hostname:
        need = "an http(s)" if allow_http else "an https"
        raise DiscoveryError(f"The {what} must be {need} URL.")
    if parts.username or parts.password:
        raise DiscoveryError(f"The {what} must not contain credentials.")
    if parts.fragment or (parts.query and not allow_query):
        raise DiscoveryError(f"The {what} must not have a query or fragment.")


@contextmanager
def open_document(url: str, *, accept: str, redirect_hint: str) -> Iterator[requests.Response]:
    """Open a discovery or metadata response without following redirects."""
    host = urlsplit(url).hostname
    try:
        with requests.get(
            url,
            timeout=TIMEOUT,
            allow_redirects=False,
            stream=True,
            headers={"Accept": accept, "User-Agent": f"iki-server/{__version__}"},
        ) as response:
            if response.is_redirect:
                raise DiscoveryError(f"{url} redirects elsewhere. {redirect_hint}")
            if response.status_code != 200:
                raise DiscoveryError(f"{url} returned HTTP {response.status_code}.")
            yield response
    except requests.exceptions.SSLError:
        raise DiscoveryError(f"Couldn't verify the TLS certificate of {host}.") from None
    except requests.exceptions.Timeout:
        raise DiscoveryError(f"{host} didn't answer in time.") from None
    except requests.exceptions.ConnectionError:
        raise DiscoveryError(
            f"Couldn't connect to {host}. Check the URL, and that Iki's network policy allows it."
        ) from None
    except requests.RequestException:
        raise DiscoveryError(f"Couldn't read the document from {host}.") from None


def fetch(url: str, *, accept: str, what: str, redirect_hint: str) -> bytes:
    """Get a small discovery or metadata document."""
    with open_document(url, accept=accept, redirect_hint=redirect_hint) as response:
        body: bytes = response.raw.read(MAX_BYTES + 1, decode_content=True)
    if len(body) > MAX_BYTES:
        raise DiscoveryError(f"The {what} is too large.")
    return body


def discover(issuer: str, *, allow_http: bool = False) -> ProviderMetadata:
    """Fetches and validates the provider's discovery document (OpenID Connect Discovery 1.0)."""
    check_url(issuer, allow_http=allow_http, what="issuer URL")
    url = discovery_url(issuer)
    body = fetch(
        url,
        accept="application/json",
        what="discovery document",
        redirect_hint="Enter the issuer exactly as the provider reports it.",
    )
    try:
        document: Any = json.loads(body)
    except ValueError:
        raise DiscoveryError(f"{url} didn't return JSON.") from None
    if not isinstance(document, dict):
        raise DiscoveryError(f"{url} didn't return a JSON object.")
    return _validate(issuer, document, allow_http=allow_http)


def _validate(issuer: str, doc: dict[str, Any], *, allow_http: bool) -> ProviderMetadata:
    if doc.get("issuer") != issuer:
        raise DiscoveryError(
            f"The provider reports its issuer as {doc.get('issuer')!r}, not {issuer!r}. "
            "Enter it exactly as reported, including any trailing slash."
        )
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri", "userinfo_endpoint"):
        value = doc.get(key)
        if not isinstance(value, str) or not value:
            raise DiscoveryError(f"The discovery document has no {key}.")
        check_url(value, allow_http=allow_http, what=key.replace("_", " "))
    response_types = doc.get("response_types_supported") or []
    if "code" not in response_types:
        raise DiscoveryError("The provider doesn't support the authorization code flow.")
    pkce_methods = doc.get("code_challenge_methods_supported")
    # Some providers support PKCE without advertising it; only a list without S256 is fatal.
    if isinstance(pkce_methods, list) and "S256" not in pkce_methods:
        raise DiscoveryError("The provider doesn't support PKCE with S256.")
    auth_methods = doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    if issuer == CILOGON_ISSUER and "client_secret_post" in auth_methods:
        # CILogon client IDs contain colons. POST keeps both credentials in separate fields.
        method = "client_secret_post"
    elif "client_secret_basic" in auth_methods:
        method = "client_secret_basic"
    elif "client_secret_post" in auth_methods:
        method = "client_secret_post"
    else:
        raise DiscoveryError("The provider doesn't accept client secrets at its token endpoint.")
    return ProviderMetadata(
        issuer=issuer,
        authorization_endpoint=doc["authorization_endpoint"],
        token_endpoint=doc["token_endpoint"],
        token_auth_method=method,
    )


class IkiOIDCProvider(OpenIDConnectProvider):  # type: ignore[misc]
    def extract_uid(self, data: dict[str, Any]) -> str:
        if self.app.settings["server_url"] != discovery_url(CILOGON_ISSUER):
            return str(super().extract_uid(data))
        claims = data.get("id_token") or {}
        sub = claims.get("sub")
        if (
            not isinstance(sub, str)
            or not sub
            or claims.get("iss") != CILOGON_ISSUER
            or (data.get("userinfo") or {}).get("sub") != sub
        ):
            raise OAuth2Error("CILogon did not return one consistent subject.")
        return sub

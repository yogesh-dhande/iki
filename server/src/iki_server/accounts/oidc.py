"""OpenID Connect discovery, used to check a provider before it is saved."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests
from allauth.socialaccount.internal import jwtkit
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from allauth.socialaccount.providers.oauth2.views import OAuth2CallbackView
from allauth.socialaccount.providers.openid_connect.provider import OpenIDConnectProvider
from allauth.socialaccount.providers.openid_connect.views import OpenIDConnectOAuth2Adapter
from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse

from iki_server import __version__
from iki_server.accounts import google_workspace

TIMEOUT = (5, 10)  # connect, read (seconds)
MAX_BYTES = 512 * 1024
CILOGON_ISSUER = "https://cilogon.org"
CILOGON_PROVIDER_ID = "cilogon"


def scopes(issuer: str) -> list[str]:
    defaults = ["openid", "profile", "email"]
    if issuer == CILOGON_ISSUER:
        defaults.append("org.cilogon.userinfo")
    return defaults


#: The hosts of Microsoft Entra ID's issuers and SAML entity IDs, in each of its clouds.
ENTRA_HOSTS = frozenset(
    {
        "login.microsoftonline.com",
        "login.microsoftonline.us",
        "login.partner.microsoftonline.cn",
        "login.chinacloudapi.cn",
        "sts.windows.net",
        "sts.chinacloudapi.cn",
    }
)


class DiscoveryError(Exception):
    """The provider can't be used. The message is safe to show to the administrator."""


class ProviderTLSError(DiscoveryError):
    """The HTTPS connection failed certificate verification."""


class ProviderConnectionError(DiscoveryError):
    """The provider could not be reached in time."""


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


def provider_trust() -> str | bool:
    """The CA bundle for discovery and sign-in, or Requests' default trust roots."""
    return settings.IKI_IDENTITY_PROVIDER_CA_FILE or True


@contextmanager
def open_document(url: str, *, accept: str, redirect_hint: str) -> Iterator[requests.Response]:
    """Open a discovery or metadata response without following redirects."""
    host = urlsplit(url).hostname
    try:
        with requests.get(
            url,
            timeout=TIMEOUT,
            verify=provider_trust(),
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
        raise ProviderTLSError(f"Couldn't verify the TLS certificate of {host}.") from None
    except requests.exceptions.Timeout:
        raise ProviderConnectionError(f"{host} didn't answer in time.") from None
    except requests.exceptions.ConnectionError:
        raise ProviderConnectionError(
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


def is_shared_entra_issuer(issuer: str) -> bool:
    parts = urlsplit(issuer)
    authority = parts.path.strip("/").split("/")[0].lower()
    return parts.hostname in ENTRA_HOSTS and authority in {"common", "organizations", "consumers"}


def discover(issuer: str, *, allow_http: bool = False) -> ProviderMetadata:
    """Fetches and validates the provider's discovery document (OpenID Connect Discovery 1.0)."""
    check_url(issuer, allow_http=allow_http, what="issuer URL")
    if is_shared_entra_issuer(issuer):
        raise DiscoveryError("Enter your Microsoft Entra tenant’s issuer URL.")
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
    if not isinstance(response_types, list) or "code" not in response_types:
        raise DiscoveryError("The provider doesn't support the authorization code flow.")
    pkce_methods = doc.get("code_challenge_methods_supported")
    # Some providers support PKCE without advertising it; only a list without S256 is fatal.
    if isinstance(pkce_methods, list) and "S256" not in pkce_methods:
        raise DiscoveryError("The provider doesn't support PKCE with S256.")
    auth_methods = doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    if not isinstance(auth_methods, list):
        raise DiscoveryError("The provider's token authentication methods must be a list.")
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


class _CallbackAdapter(OpenIDConnectOAuth2Adapter):  # type: ignore[misc]
    def _decode_id_token(self, app: SocialApp, id_token: str) -> dict[str, Any]:
        server_url = app.settings["server_url"]
        if server_url == discovery_url(CILOGON_ISSUER):
            issuer = CILOGON_ISSUER
        elif google_workspace.is_google(server_url):
            issuer = google_workspace.ISSUER
        else:
            return super()._decode_id_token(app, id_token)  # type: ignore[no-any-return]
        config = self.openid_config
        if config.get("issuer") != issuer:
            raise OAuth2Error("Unexpected discovery issuer.")
        claims: dict[str, Any] = jwtkit.verify_and_decode(
            credential=id_token,
            keys_url=config["jwks_uri"],
            issuer=issuer,
            audience=app.client_id,
            lookup_kid=jwtkit.lookup_kid_jwk,
            verify_signature=True,
        )
        return claims


def callback(request: HttpRequest, provider_id: str) -> HttpResponse:
    try:
        view = OAuth2CallbackView.adapter_view(_CallbackAdapter(request, provider_id))
        return view(request)  # type: ignore[no-any-return]
    except SocialApp.DoesNotExist:
        raise Http404 from None

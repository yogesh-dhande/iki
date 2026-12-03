"""Google's OIDC issuer serves many organizations and personal accounts."""

from typing import Any
from urllib.parse import urlsplit

from allauth.socialaccount.internal import jwtkit
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from allauth.socialaccount.providers.oauth2.views import OAuth2CallbackView
from allauth.socialaccount.providers.openid_connect.views import OpenIDConnectOAuth2Adapter
from django.http import Http404, HttpRequest, HttpResponse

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


class _CallbackAdapter(OpenIDConnectOAuth2Adapter):  # type: ignore[misc]
    def _decode_id_token(self, app: SocialApp, id_token: str) -> dict[str, Any]:
        if not is_google(app.settings["server_url"]):
            return super()._decode_id_token(app, id_token)  # type: ignore[no-any-return]
        config = self.openid_config
        if config.get("issuer") != ISSUER:
            raise OAuth2Error("Unexpected Google discovery issuer.")
        claims: dict[str, Any] = jwtkit.verify_and_decode(
            credential=id_token,
            keys_url=config["jwks_uri"],
            issuer=ISSUER,
            audience=app.client_id,
            lookup_kid=jwtkit.lookup_kid_jwk,
            verify_signature=True,
        )
        return claims


def oidc_callback(request: HttpRequest, provider_id: str) -> HttpResponse:
    try:
        view = OAuth2CallbackView.adapter_view(_CallbackAdapter(request, provider_id))
        return view(request)  # type: ignore[no-any-return]
    except SocialApp.DoesNotExist:
        raise Http404 from None

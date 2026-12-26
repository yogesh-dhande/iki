"""Test helpers that drive Iki the way a browser and a person would."""

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from django.test import Client
from fake_idp import FakeIdP

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse
    from fake_saml_idp import AuthnRequest, FakeSamlIdP

    Response = _MonkeyPatchedWSGIResponse
else:
    Response = Any

CSRF_INPUT = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class Browser(Client):
    """Django's test client over https, with CSRF checks enforced like in production."""

    def __init__(self) -> None:
        super().__init__(enforce_csrf_checks=True)

    def generic(
        self,
        method: str,
        path: Any,
        data: Any = "",
        content_type: str | None = "application/octet-stream",
        secure: bool = True,
        *,
        headers: Mapping[str, str] | None = None,
        query_params: Mapping[Any, Any] | None = None,
        **extra: Any,
    ) -> "Response":
        # Real browsers always send Host; python3-saml reads it to check Destination.
        extra.setdefault("HTTP_HOST", "testserver")
        if method not in ("GET", "HEAD", "OPTIONS"):
            # Browsers send Origin on every POST; Django's CSRF check relies on it over https.
            extra.setdefault("HTTP_ORIGIN", "https://testserver")
        return super().generic(
            method,
            path,
            data,
            content_type,
            secure=True,
            headers=headers,
            query_params=query_params,
            **extra,
        )

    def submit(
        self, page_url: str, data: dict[str, str] | None = None, action: str | None = None
    ) -> Response:
        """Loads ``page_url``, then posts its form (to ``action`` if given) with the CSRF token."""
        page = self.get(page_url)
        assert page.status_code == 200, (page_url, page.status_code)
        match = CSRF_INPUT.search(page.content.decode())
        assert match, f"no CSRF token on {page_url}"
        return self.post(
            action or page_url, {"csrfmiddlewaretoken": match.group(1), **(data or {})}
        )


def path_of(response: Response) -> str:
    return urlsplit(response["Location"]).path


def sign_in_at_idp(
    browser: Browser, idp: FakeIdP, start: Response, claims: dict[str, Any]
) -> Response:
    """Follows a redirect to the provider, signs in there, and returns Iki's callback response."""
    assert start.status_code == 302, start.status_code
    authorization_url = start["Location"]
    assert authorization_url.startswith(idp.discovery()["authorization_endpoint"]), (
        authorization_url
    )
    callback = urlsplit(idp.authorize(authorization_url, claims))
    return browser.get(f"{callback.path}?{callback.query}")


def setup_link_token(*args: str) -> str:
    """Runs ``iki-server setup_link`` and returns the token from the printed link."""
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    call_command(
        "setup_link", "--operator", "Ada", "--url", "https://testserver", *args, stdout=out
    )
    match = re.search(r"https://testserver/setup/#(\S+)", out.getvalue())
    assert match, out.getvalue()
    return match.group(1)


def complete_setup(
    browser: Browser,
    idp: FakeIdP,
    claims: dict[str, Any],
    organization: str = "Example Bio",
    recover: bool = False,
    signing: dict[str, str] | None = None,
    provider: dict[str, str] | None = None,
) -> Response:
    """Runs the whole first-run wizard and returns the final response.

    ``provider`` adds to the provider's settings. CILogon admits the institution that
    ``claims`` sign in from, unless it says otherwise.
    """
    from iki_server.accounts.oidc import CILOGON_ISSUER

    admits = {"cilogon_allowed": claims.get("idp", "")} if idp.issuer == CILOGON_ISSUER else {}
    token = setup_link_token(*(["--recover"] if recover else []))
    response = browser.submit("/setup/", {"token": token})
    assert response.status_code == 302, response.content.decode()
    if not recover:
        assert path_of(response) == "/setup/organization/"
        response = browser.submit(
            "/setup/organization/", {"organization_name": organization, "time_zone": "Asia/Tokyo"}
        )
        assert path_of(response) == "/setup/identity-provider/"
    response = browser.submit(
        "/setup/identity-provider/",
        {
            "display_name": "Test SSO",
            "issuer": idp.issuer,
            "client_id": idp.client_id,
            "client_secret": idp.client_secret,
            **admits,
            **(provider or {}),
            **(signing or {}),
        },
    )
    assert response.status_code == 302, response.content.decode()
    assert path_of(response) == "/setup/verify/"
    verify = browser.get("/setup/verify/")
    action = re.search(r'<form method="post" action="([^"]+)"', verify.content.decode())
    assert action
    start = browser.submit("/setup/verify/", {"next": "/setup/complete/"}, action=action.group(1))
    callback = sign_in_at_idp(browser, idp, start, claims)
    assert callback.status_code == 302, callback.content.decode()
    assert path_of(callback) == "/setup/complete/"
    return browser.submit("/setup/complete/")


def sign_in(browser: Browser, idp: FakeIdP, claims: dict[str, Any]) -> Response:
    """Signs in from the login page; returns the callback response."""
    page = browser.get("/login/")
    action = re.search(r'<form method="post" action="([^"]+)"', page.content.decode())
    assert action, page.content.decode()
    start = browser.submit("/login/", {"next": "/"}, action=action.group(1))
    return sign_in_at_idp(browser, idp, start, claims)


def saml_start(browser: Browser, start: Response) -> "AuthnRequest":
    """Reads the AuthnRequest from Iki's redirect to the SAML provider."""
    from fake_saml_idp import FakeSamlIdP

    assert start.status_code == 302, start.content.decode()
    return FakeSamlIdP.read_request(start["Location"])


def post_saml_response(browser: Browser, saml_response: str, relay_state: str = "") -> Response:
    """Posts a SAMLResponse to the ACS like the provider's page would, and follows to the finish."""
    acs = browser.post(
        "/accounts/saml/sso/acs/",
        {"SAMLResponse": saml_response, "RelayState": relay_state},
        HTTP_ORIGIN="https://idp.example.com",
    )
    assert acs.status_code == 302, acs.content.decode()
    return browser.get(path_of(acs))


def saml_sign_in(
    browser: Browser, idp: "FakeSamlIdP", name_id: str, attributes: dict[str, str] | None = None
) -> Response:
    """Signs in from the login page through the SAML provider; returns Iki's final response."""
    page = browser.get("/login/")
    action = re.search(r'<form method="post" action="([^"]+)"', page.content.decode())
    assert action, page.content.decode()
    start = browser.submit("/login/", {"next": "/"}, action=action.group(1))
    request = saml_start(browser, start)
    return post_saml_response(
        browser, idp.respond(request, name_id=name_id, attributes=attributes), request.relay_state
    )


def complete_saml_setup(
    browser: Browser,
    idp: "FakeSamlIdP",
    name_id: str,
    attributes: dict[str, str] | None = None,
    recover: bool = False,
    metadata: dict[str, str] | None = None,
) -> Response:
    """Runs the wizard with a SAML provider and returns the final response."""
    token = setup_link_token(*(["--recover"] if recover else []))
    response = browser.submit("/setup/", {"token": token})
    assert response.status_code == 302, response.content.decode()
    if not recover:
        response = browser.submit(
            "/setup/organization/", {"organization_name": "Example Bio", "time_zone": "Asia/Tokyo"}
        )
    response = browser.submit(
        "/setup/identity-provider/?protocol=saml",
        {
            "protocol": "saml",
            "display_name": "Test SAML",
            **(metadata or {"metadata_url": idp.metadata_url}),
        },
    )
    assert response.status_code == 302, response.content.decode()
    assert path_of(response) == "/setup/verify/"
    verify = browser.get("/setup/verify/")
    action = re.search(r'<form method="post" action="([^"]+)"', verify.content.decode())
    assert action
    start = browser.submit("/setup/verify/", {"next": "/setup/complete/"}, action=action.group(1))
    request = saml_start(browser, start)
    finish = post_saml_response(
        browser, idp.respond(request, name_id=name_id, attributes=attributes), request.relay_state
    )
    assert finish.status_code == 302, finish.content.decode()
    assert path_of(finish) == "/setup/complete/", finish.content.decode()
    return browser.submit("/setup/complete/")

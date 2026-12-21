"""Google Workspace sign-in through the wizard and a local OIDC provider."""

import json
import re
from io import StringIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import requests
from allauth.socialaccount.models import SocialAccount
from browser import Browser, complete_setup, path_of, setup_link_token, sign_in
from django.core.management import CommandError, call_command
from fake_idp import FakeIdP
from requests import PreparedRequest, Response

from iki_server.accounts.google_workspace import ISSUER
from iki_server.accounts.models import IdentityProvider, User
from iki_server.accounts.oidc import DiscoveryError, discover
from iki_server.audit.models import AuditEvent

pytestmark = pytest.mark.django_db
CLAIMS = {"name": "Ada Lovelace", "email": "ada@example.net", "hd": "example.edu"}


@pytest.fixture
def google(fake_idp: FakeIdP, monkeypatch: pytest.MonkeyPatch) -> FakeIdP:
    endpoints = fake_idp.discovery()
    fake_idp.discovery_overrides = {**endpoints, "issuer": ISSUER}
    monkeypatch.setattr(FakeIdP, "issuer", property(lambda _idp: ISSUER))
    send = requests.Session.send

    def to_local_provider(
        session: requests.Session, request: PreparedRequest, **kwargs: Any
    ) -> Response:
        if urlsplit(request.url or "").hostname == "accounts.google.com":
            assert request.url == f"{ISSUER}/.well-known/openid-configuration"
            request.url = endpoints["issuer"] + "/.well-known/openid-configuration"
        return send(session, request, **kwargs)

    monkeypatch.setattr(requests.Session, "send", to_local_provider)
    return fake_idp


@pytest.fixture
def configured(client: Browser, google: FakeIdP) -> IdentityProvider:
    response = complete_setup(
        client,
        google,
        CLAIMS,
        signing={"google_workspace_domains": "EXAMPLE.EDU, lab.example.org, example.edu"},
    )
    assert path_of(response) == "/setup/done/"
    provider = IdentityProvider.objects.get(is_enabled=True)
    assert provider.google_workspace_domains == ["example.edu", "lab.example.org"]
    return provider


@pytest.mark.parametrize("domains", ["", "*.example.edu", "https://example.edu", "a@example.edu"])
def test_google_setup_requires_complete_domain_names(client: Browser, domains: str) -> None:
    client.submit("/setup/", {"token": setup_link_token()})
    response = client.submit(
        "/setup/identity-provider/",
        {
            "display_name": "Google Workspace",
            "issuer": ISSUER,
            "client_id": "iki-test",
            "client_secret": "test",
            "google_workspace_domains": domains,
        },
    )
    assert response.status_code == 400
    expected = (
        "Enter complete domain names" if domains else "Enter at least one Google Workspace domain"
    )
    assert expected in response.content.decode()
    assert not IdentityProvider.objects.exists()


def test_a_second_workspace_domain_can_sign_in(
    configured: IdentityProvider, google: FakeIdP
) -> None:
    browser = Browser()
    response = sign_in(
        browser,
        google,
        {**CLAIMS, "sub": "bob", "email": "bob@example.net", "hd": "lab.example.org"},
    )
    assert path_of(response) == "/"
    assert SocialAccount.objects.get(uid="bob").user.email == "bob@example.net"


def test_operator_bootstrap_requires_and_enforces_workspace_domains(
    client: Browser, google: FakeIdP, tmp_path: Path
) -> None:
    path = tmp_path / "bootstrap.json"
    config = {
        "protocol": "oidc",
        "organization_name": "Example Lab",
        "time_zone": "Asia/Tokyo",
        "display_name": "Google Workspace",
        "issuer": ISSUER,
        "provider_id": "example-sso",
        "client_id": google.client_id,
        "client_secret": google.client_secret,
        "admin_subject": "operator-admin",
    }
    path.write_text(json.dumps(config))
    with pytest.raises(CommandError, match="google_workspace_domains"):
        call_command(
            "operator_bootstrap", "--operator", "Ada", "--config", str(path), stdout=StringIO()
        )
    assert not IdentityProvider.objects.exists()

    path.write_text(json.dumps({**config, "google_workspace_domains": "example.edu"}))
    call_command(
        "operator_bootstrap", "--operator", "Ada", "--config", str(path), stdout=StringIO()
    )
    assert IdentityProvider.objects.get().google_workspace_domains == ["example.edu"]
    claims = {**CLAIMS, "sub": "operator-admin"}
    assert sign_in(Browser(), google, {**claims, "hd": "example.net"}).status_code == 403
    assert not User.objects.exists()
    assert path_of(sign_in(client, google, claims)) == "/"
    assert IdentityProvider.objects.get().is_enabled


@pytest.mark.parametrize("hd", [None, "elsewhere.example", "lab.example.org.elsewhere.example"])
def test_workspace_membership_comes_from_the_id_token(
    configured: IdentityProvider, google: FakeIdP, hd: str | None
) -> None:
    browser = Browser()
    response = sign_in(
        browser, google, {**CLAIMS, "sub": "bob", "email": "bob@example.edu", "hd": hd}
    )
    assert response.status_code == 403
    assert "Sign in with your organization’s Google Workspace account" in response.content.decode()
    assert (
        AuditEvent.objects.filter(
            action="user.sign_in_refused", data__reason="google_workspace_domain"
        ).count()
        == 1
    )
    assert path_of(browser.get("/")) == "/login/"
    assert not User.objects.filter(email="bob@example.edu").exists()


@pytest.mark.parametrize("read_only", [False, True])
def test_existing_accounts_require_workspace_membership_again(
    configured: IdentityProvider, google: FakeIdP, read_only: bool
) -> None:
    if read_only:
        call_command(
            "read_only_mode", "enable", "--reason", "Maintenance", "--operator", "Operator"
        )
    response = sign_in(Browser(), google, {**CLAIMS, "hd": None})
    assert response.status_code == 403
    assert path_of(sign_in(Browser(), google, CLAIMS)) == "/"
    assert SocialAccount.objects.filter(provider=configured.provider_id, uid="subject-1").exists()


def test_existing_google_configuration_requires_domains(
    configured: IdentityProvider, google: FakeIdP
) -> None:
    configured.google_workspace_domains = []
    configured.save(update_fields=["google_workspace_domains"])
    assert sign_in(Browser(), google, CLAIMS).status_code == 403
    assert AuditEvent.objects.filter(
        action="user.sign_in_refused", data__reason="google_workspace_domain"
    ).exists()
    response = complete_setup(
        Browser(),
        google,
        CLAIMS,
        recover=True,
        signing={"google_workspace_domains": "example.edu"},
    )
    assert path_of(response) == "/setup/done/"
    assert User.objects.count() == 1


def test_google_refusal_blocks_the_next_sign_in(
    client: Browser, configured: IdentityProvider
) -> None:
    other_browser = Browser()
    login = other_browser.get("/login/").content.decode()
    action = re.search(r'<form method="post" action="([^"]+)"', login)
    assert action
    started = other_browser.submit("/login/", {"next": "/"}, action=action.group(1))
    state = parse_qs(urlsplit(started["Location"]).query)["state"][0]
    callback = f"/accounts/oidc/{configured.provider_id}/login/callback/"
    response = other_browser.get(
        f"{callback}?{urlencode({'error': 'access_denied', 'state': state})}"
    )
    assert response.status_code != 302 or path_of(response) != "/"
    assert path_of(other_browser.get("/")) == "/login/"
    assert client.get("/").status_code == 200


@pytest.mark.parametrize("authority", ["common", "organizations", "consumers"])
def test_shared_entra_authorities_require_a_tenant(authority: str) -> None:
    with pytest.raises(DiscoveryError, match="tenant’s issuer"):
        discover(f"https://login.microsoftonline.com/{authority}/v2.0")

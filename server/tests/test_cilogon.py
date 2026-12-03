"""CILogon’s OIDC dialect using the in-process test provider, with no broker requests."""

import time
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests
from allauth.socialaccount.models import SocialAccount
from browser import Browser, complete_setup, path_of, setup_link_token, sign_in
from django.utils import timezone
from fake_idp import FakeIdP
from org_world import World
from test_api_entities import api_as
from test_runs import world
from test_signatures import at_idp, lab, lot, ready, start

from iki_server.accounts.models import IdentityProvider, User
from iki_server.accounts.oidc import CILOGON_ISSUER
from iki_server.audit.models import AuditEvent

__all__ = ["lab", "world"]  # fixtures

pytestmark = pytest.mark.django_db
CLAIMS = {
    "sub": "http://cilogon.org/serverA/users/1234",
    "idp": "https://campus.example.edu/idp/shibboleth",
    "eppn": "ada@campus.example.edu",
    "eptid": "https://campus.example.edu/idp/shibboleth!https://cilogon.org/shibboleth!12345",
    "email": "ada@example.edu",
    "affiliation": "member@campus.example.edu;student@campus.example.edu",
    "given_name": "Ada",
    "family_name": "Lovelace",
}


@pytest.fixture
def cilogon(fake_idp: FakeIdP, monkeypatch: pytest.MonkeyPatch) -> FakeIdP:
    endpoints = fake_idp.discovery()
    fake_idp.client_id = "cilogon:/client_id/fictional"
    fake_idp.discovery_overrides = {
        **endpoints,
        "issuer": CILOGON_ISSUER,
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
        "scopes_supported": ["openid", "email", "profile", "org.cilogon.userinfo"],
        "claims_supported": list(CLAIMS),
    }
    monkeypatch.setattr(FakeIdP, "issuer", property(lambda _idp: CILOGON_ISSUER))
    send = requests.Session.send

    def to_local_provider(
        session: requests.Session, request: requests.PreparedRequest, **kwargs: Any
    ) -> requests.Response:
        if urlsplit(request.url or "").hostname == "cilogon.org":
            assert request.url == f"{CILOGON_ISSUER}/.well-known/openid-configuration"
            request.url = endpoints["issuer"] + "/.well-known/openid-configuration"
        return send(session, request, **kwargs)

    monkeypatch.setattr(requests.Session, "send", to_local_provider)
    return fake_idp


def test_wizard_shows_the_exact_redirect_uri_for_a_new_cilogon_client(client: Browser) -> None:
    client.submit("/setup/", {"token": setup_link_token()})
    page = client.get("/setup/identity-provider/?protocol=oidc&provider=cilogon").content.decode()
    assert 'value="https://cilogon.org"' in page
    assert "https://testserver/accounts/oidc/cilogon/login/callback/" in page
    assert "org.cilogon.userinfo" in page


def test_cilogon_callback_stays_distinct_from_an_existing_provider(
    client: Browser, cilogon: FakeIdP
) -> None:
    IdentityProvider.objects.create(
        display_name="Another provider", issuer="https://oidc.example.edu", provider_id="cilogon"
    )
    assert path_of(complete_setup(client, cilogon, CLAIMS)) == "/setup/done/"
    assert IdentityProvider.objects.get(issuer=CILOGON_ISSUER).provider_id != "cilogon"


def test_cilogon_sign_in_maps_profile_and_keeps_the_broker_subject(
    client: Browser, cilogon: FakeIdP
) -> None:
    assert path_of(complete_setup(client, cilogon, CLAIMS)) == "/setup/done/"
    provider = IdentityProvider.objects.get(is_enabled=True)
    assert provider.provider_id == "cilogon"
    assert provider.token_auth_method == "client_secret_post"
    account = SocialAccount.objects.get()
    assert account.uid == CLAIMS["sub"]
    assert (account.user.name, account.user.email) == ("Ada Lovelace", CLAIMS["email"])
    assert all(account.extra_data["userinfo"][key] == value for key, value in CLAIMS.items())
    assert set(cilogon.authorizations[-1]["scope"].split()) == {
        "openid",
        "email",
        "profile",
        "org.cilogon.userinfo",
    }
    assert cilogon.token_requests[-1]["client_id"] == cilogon.client_id
    updated = {**CLAIMS, "eppn": "new@campus.example.edu", "email": "ada.new@example.edu"}
    assert path_of(sign_in(Browser(), cilogon, updated)) == "/"
    assert User.objects.count() == 1


def test_cilogon_first_sign_in_links_by_sub_and_requires_vouched_email(
    client: Browser,
    cilogon: FakeIdP,
) -> None:
    assert path_of(complete_setup(client, cilogon, CLAIMS)) == "/setup/done/"
    claims = {
        **CLAIMS,
        "email": "bea@example.edu",
        "eppn": "bea@campus.example.edu",
        "sub": "http://cilogon.org/serverA/users/2345",
    }
    user = User.objects.create_user(
        claims["email"], name="Bea", provisioned_at=timezone.now(), scim_external_id=claims["eppn"]
    )
    assert sign_in(Browser(), cilogon, claims).status_code == 403
    assert AuditEvent.objects.filter(data__reason="email_unverified").exists()
    user.scim_external_id = claims["sub"]
    user.save(update_fields=["scim_external_id"])
    assert path_of(sign_in(Browser(), cilogon, claims)) == "/"
    assert SocialAccount.objects.get(uid=claims["sub"]).user_id == user.pk
    assert AuditEvent.objects.filter(
        action="user.identity_linked", data__matched_by="external_id"
    ).exists()


def test_cilogon_requires_fresh_authentication_for_signing(lab: World, cilogon: FakeIdP) -> None:
    IdentityProvider.objects.all().delete()
    SocialAccount.objects.all().delete()
    provider = IdentityProvider(
        issuer=CILOGON_ISSUER,
        provider_id="cilogon",
        display_name="CILogon",
        client_id=cilogon.client_id,
        token_auth_method="client_secret_post",
        authorization_endpoint=cilogon.discovery()["authorization_endpoint"],
        is_enabled=True,
    )
    provider.client_secret = cilogon.client_secret
    provider.save()
    ready(lab, provider)
    SocialAccount.objects.filter(user=lab.users["editor"]).update(uid=CLAIMS["sub"])
    api = api_as(lab, "editor")
    made = lot(lab)
    stale = start(api, made["id"], "in_review", reason="Ready")
    at_idp(api, cilogon, stale, **{**CLAIMS, "auth_time": int(time.time()) - 3600})
    refused = api.get(f"/signings/{stale['id']}").json()
    assert refused["status"] == "failed"
    assert "didn’t make you sign in again" in refused["message"]

    fresh = start(api, made["id"], "in_review", reason="Ready")
    at_idp(api, cilogon, fresh, **CLAIMS)
    done = api.get(f"/signings/{fresh['id']}").json()
    assert done["status"] == "signed", done
    request = cilogon.authorizations[-1]
    assert request["max_age"] == "0"
    assert request["prompt"] == "login"
    assert "org.cilogon.userinfo" in request["scope"].split()

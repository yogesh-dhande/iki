"""The next sign-in after an idle session requests and observes fresh authentication."""

import time
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from browser import (
    Browser,
    complete_saml_setup,
    complete_setup,
    path_of,
    post_saml_response,
    saml_start,
    sign_in,
    sign_in_at_idp,
)
from django.core.management import call_command
from django.utils import timezone
from fake_idp import FakeIdP
from fake_saml_idp import FakeSamlIdP
from idp import browser as live
from test_accounts import ADMIN
from test_saml import ADA

from iki_server.accounts import oidc, session_policy
from iki_server.accounts.models import IdentityProvider, UserSession
from iki_server.audit.models import AuditEvent

pytestmark = pytest.mark.django_db


def expire(browser: Browser, cleaned: bool) -> None:
    key = browser.cookies["__Host-iki_session"].value
    assert (
        UserSession.objects.filter(pk=key, user__isnull=False).update(
            expire_date=timezone.now() - timedelta(seconds=1)
        )
        == 1
    )
    if cleaned:
        UserSession.objects.filter(pk=key).delete()


def last_sign_in() -> AuditEvent:
    return AuditEvent.objects.filter(action="user.signed_in").latest("occurred_at", "id")


def test_live_probe_expires_only_its_own_cookie_and_checks_a_new_event(
    client: Browser,
    fake_idp: FakeIdP,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    complete_setup(client, fake_idp, ADMIN)
    other = Browser()
    sign_in(other, fake_idp, ADMIN)
    user = last_sign_in().actor
    assert user
    key = client.cookies["__Host-iki_session"].value

    def command(name: str, *args: str) -> str:
        assert key not in " ".join(args)
        call_command(name, *args)
        return capsys.readouterr().out

    monkeypatch.setattr(live, "dev_command", command)
    before = live.expire_session(user.pk, key)
    assert client.get("/api/v1/me").status_code == 401
    assert other.get("/api/v1/me").status_code == 200
    with pytest.raises(RuntimeError, match="Expected a new sign-in"):
        live.fresh_result(user.pk, "oidc", before)
    sign_in(client, fake_idp, {**ADMIN, "auth_time": None})
    assert live.fresh_result(user.pk, "oidc", before) == "not_stated"


def test_a_login_post_can_notice_expiry_itself_and_keeps_its_own_request_time(
    client: Browser, fake_idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client, fake_idp, ADMIN)
    action = IdentityProvider.objects.get().sign_in_url()
    expire(client, cleaned=True)
    earlier = int(time.time()) - 180
    with monkeypatch.context() as patch:
        patch.setattr(oidc, "time", SimpleNamespace(time=lambda: earlier))
        start = client.post(
            action, {"next": "/"}, HTTP_X_CSRFTOKEN=client.cookies["__Host-iki_csrf"].value
        )
    assert parse_qs(urlsplit(start["Location"]).query)["max_age"] == ["0"]
    # A second tab starts three minutes later, but the first callback
    # still answers the earlier request.
    client.submit("/login/", action=action)
    response = sign_in_at_idp(client, fake_idp, start, {**ADMIN, "auth_time": earlier})
    assert path_of(response) == "/"
    assert last_sign_in().data["fresh_sign_in"] == "confirmed"


def test_the_clock_allowance_is_bounded_on_both_sides() -> None:
    now = time.time()
    assert session_policy.freshness(now, now - 60) == "confirmed"
    assert session_policy.freshness(now, now - 61) == "not_confirmed"
    assert session_policy.freshness(now, now + 300) == "not_confirmed"
    for invalid in (None, True, "today", float("inf")):
        assert session_policy.freshness(now, invalid) == "not_stated"


@pytest.mark.parametrize(
    ("offset", "expected"), [(0, "confirmed"), (-300, "not_confirmed"), (None, "not_stated")]
)
@pytest.mark.parametrize("cleaned", [True, False])
def test_oidc_after_idle(
    client: Browser, fake_idp: FakeIdP, cleaned: bool, offset: int | None, expected: str
) -> None:
    complete_setup(client, fake_idp, ADMIN)
    assert "max_age" not in fake_idp.authorizations[-1]
    assert "fresh_sign_in" not in last_sign_in().data
    provider = IdentityProvider.objects.get()
    expire(client, cleaned)
    response = client.get("/api/v1/me", headers={"Iki-Background": "1"})
    assert response.status_code == 401
    marker = response.cookies["__Host-iki_session_fresh"]
    assert marker["httponly"] and marker["secure"] and not marker["max-age"]
    action = provider.sign_in_url() + "?auth_params=prompt%3Dnone%26max_age%3D900"
    first = client.submit("/login/", action=action)
    params = parse_qs(urlsplit(first["Location"]).query)
    assert params["max_age"] == ["0"] and "prompt" not in params
    # An abandoned first attempt cannot clear the request for a fresh login.
    start = client.submit("/login/", {"next": "/"}, action=provider.sign_in_url())
    live.check_fresh_request("oidc", start["Location"])
    stated = None if offset is None else int(time.time()) + offset
    fake_idp.userinfo_claims = {**ADMIN, "auth_time": int(time.time())}
    response = sign_in_at_idp(client, fake_idp, start, {**ADMIN, "auth_time": stated})
    assert path_of(response) == "/"
    assert fake_idp.authorizations[-1]["max_age"] == "0"
    assert last_sign_in().data == {
        "identity_provider_id": str(provider.pk),
        "fresh_sign_in": expected,
    }
    client.submit("/account/notifications/", action="/logout/")
    sign_in(client, fake_idp, ADMIN)
    assert "max_age" not in fake_idp.authorizations[-1]
    assert "fresh_sign_in" not in last_sign_in().data


@pytest.mark.parametrize(
    ("offset", "expected"), [(0, "confirmed"), (-300, "not_confirmed"), (None, "not_stated")]
)
@pytest.mark.parametrize("cleaned", [True, False])
def test_saml_after_idle(
    client: Browser, saml_idp: FakeSamlIdP, cleaned: bool, offset: int | None, expected: str
) -> None:
    complete_saml_setup(client, saml_idp, "ada-1", ADA)
    provider = IdentityProvider.objects.get()
    expire(client, cleaned)
    start = client.submit("/login/", {"next": "/"}, action=provider.sign_in_url())
    request = saml_start(client, start)
    assert request.force_authn
    live.check_fresh_request("saml", start["Location"])
    original = last_sign_in()
    response = post_saml_response(
        client,
        saml_idp.respond(
            request,
            name_id="ada-1",
            attributes=ADA,
            authn_instant=timezone.now() + timedelta(seconds=offset or 0),
            omit_authn_instant=offset is None,
        ),
        request.relay_state,
    )
    if offset is None:
        # Unlike OIDC, the signed assertion cannot pass schema validation without this field.
        assert session_policy.freshness(time.time(), None) == expected
        assert last_sign_in() == original
        assert path_of(client.get("/")) == "/login/"
    else:
        assert path_of(response) == "/"
        assert last_sign_in().data == {
            "identity_provider_id": str(provider.pk),
            "fresh_sign_in": expected,
        }

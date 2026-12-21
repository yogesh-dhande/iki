"""Personal bootstrap and signature proof through the normal HTTP endpoints."""

import datetime as dt
import json
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from allauth.socialaccount.models import SocialAccount
from api_client import Api
from browser import Browser, Response, path_of, sign_in_at_idp
from deploy.dev.virtual_passkey import VirtualPasskey
from django.conf import settings
from django.core.management import CommandError, call_command
from django.utils import timezone
from fake_idp import FakeIdP
from test_api_entities import create
from test_signatures import LOT, start
from test_states import ANALYST

from iki_server.accounts.models import IdentityProvider, Kind, User
from iki_server.audit.models import AuditEvent
from iki_server.org import services as org
from iki_server.org.models import (
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
    Team,
)
from iki_server.setup.models import Installation, PasskeyInvitation, PersonalPasskey
from iki_server.signatures import services
from iki_server.signatures.models import Signature

pytestmark = pytest.mark.django_db
ORIGIN = "https://testserver.test"
PERSONAL = {
    "profile": "personal",
    "organization_name": "Notebook",
    "time_zone": "Asia/Tokyo",
    "admin_name": "First Admin",
    "admin_email": "admin@example.test",
}


class PersonalBrowser(Browser):
    def generic(self, method: str, path: Any, *args: Any, **kwargs: Any) -> Response:
        kwargs.setdefault("HTTP_HOST", "testserver.test")
        kwargs.setdefault("HTTP_ORIGIN", ORIGIN)
        return super().generic(method, path, *args, **kwargs)

    def send(self, endpoint: str, body: dict[str, Any], **headers: str) -> Response:
        csrf = self.cookies[settings.CSRF_COOKIE_NAME].value
        path = endpoint if endpoint.startswith("/") else f"/accounts/passkey/{endpoint}/"
        headers.setdefault("HTTP_X_CSRFTOKEN", csrf)
        return self.generic("POST", path, json.dumps(body), "application/json", **headers)

    def challenge(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
        answer = self.send(endpoint, body)
        assert answer.status_code == 200, answer.content
        return dict(answer.json())

    def answer(
        self, endpoint: str, options: dict[str, Any], credential: dict[str, Any]
    ) -> Response:
        return self.send(endpoint, {"ceremony": options["ceremony"], "credential": credential})


@pytest.fixture
def invitation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(settings, "IKI_PUBLIC_URL", ORIGIN)
    monkeypatch.setattr(settings, "ALLOWED_HOSTS", ["testserver", "testserver.test", "other.test"])
    return issue(tmp_path, "first")


def issue(tmp_path: Path, suffix: str) -> str:
    config = tmp_path / "personal.json"
    config.write_text(json.dumps(PERSONAL))
    private = tmp_path / suffix
    call_command(
        "operator_bootstrap",
        "--operator",
        "Ada",
        config=str(config),
        invitation_out=str(private),
        stdout=StringIO(),
    )
    return private.read_text().strip()


def register(browser: PersonalBrowser, code: str, key: VirtualPasskey) -> dict[str, Any]:
    assert browser.get("/login/").status_code == 200
    registration = browser.challenge("register", {"code": code})
    assert registration["publicKey"]["authenticatorSelection"] == {
        "residentKey": "required",
        "userVerification": "required",
        "requireResidentKey": True,
    }
    credential = key.register(registration["publicKey"])
    return browser.challenge(
        "confirm", {"ceremony": registration["ceremony"], "credential": credential}
    )


def enroll(browser: PersonalBrowser, code: str, key: VirtualPasskey) -> User:
    challenge = register(browser, code, key)
    assert "allowCredentials" not in challenge["publicKey"]
    response = browser.answer("enroll", challenge, key.assert_key(challenge["publicKey"]))
    assert response.status_code == 200, response.content
    return User.objects.get(email=PERSONAL["admin_email"])


def test_admin_is_created_after_passkey_sign_in_and_can_return(invitation: str) -> None:
    browser = PersonalBrowser()
    key = VirtualPasskey(ORIGIN)
    grant = PasskeyInvitation.objects.get()
    challenge = register(browser, invitation, key)
    assert not User.objects.exists()
    assert not PersonalPasskey.objects.exists()
    assert not Installation.get().is_set_up
    proof = key.assert_key(challenge["publicKey"])
    assert browser.answer("enroll", challenge, proof).status_code == 200

    owner = User.objects.get()
    assert owner.pk == grant.pk and owner.name == PERSONAL["admin_name"]
    assert not owner.has_usable_password()
    assert OrgRoleAssignment.objects.filter(user=owner, role=OrgRole.ORG_ADMIN).exists()
    assert not IdentityProvider.objects.exists()
    assert not PasskeyInvitation.objects.exists()
    assert Installation.get().is_set_up
    assert browser.session["_auth_user_id"] == str(owner.pk)
    completion = AuditEvent.objects.get(action="setup.completed")
    assert completion.actor == owner and completion.data["method"] == "passkey"
    assert AuditEvent.objects.filter(action="user.signed_in", actor=owner).exists()
    with pytest.raises(CommandError, match="already set up"):
        call_command("operator_bootstrap", "--operator", "Ada", config="/unused", stdout=StringIO())

    again = PersonalBrowser()
    assert again.get("/login/").status_code == 200
    assert again.answer("enroll", challenge, proof).status_code == 403
    assert again.send("register", {"code": invitation}).status_code == 403
    login = again.challenge("login", {})
    signed = again.answer("authenticate", login, key.assert_key(login["publicKey"]))
    assert signed.status_code == 200
    assert again.session["_auth_user_id"] == str(owner.pk)
    assert again.answer("authenticate", login, proof).status_code == 403


def test_the_owner_enrolls_after_the_sample_data_and_gets_it(
    invitation: str, s3: Any, django_capture_on_commit_callbacks: Any
) -> None:
    """The installer loads the samples before the owner enrolls: the sample data's service
    account is no reason to refuse the first person, who then gets the sample finished."""
    from iki_server.samples import load

    loaded = load()
    assert not loaded.complete
    assert User.objects.filter(kind=Kind.SERVICE).exists()
    with django_capture_on_commit_callbacks(execute=True):
        owner = enroll(PersonalBrowser(), invitation, VirtualPasskey(ORIGIN))
    assert Installation.get().is_set_up
    membership = ProjectMembership.objects.get(project=loaded.project, user=owner)
    assert membership.role == ProjectRole.ADMIN
    again = load()
    assert again.complete and not again.created


def test_invitation_request_requires_csrf_the_deployment_and_its_origin(
    invitation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = PersonalBrowser()
    assert browser.get("/login/").status_code == 200
    body = {"code": invitation}
    assert browser.send("register", body, HTTP_X_CSRFTOKEN="").status_code == 403
    with monkeypatch.context() as other:
        other.setattr(settings, "CSRF_TRUSTED_ORIGINS", [ORIGIN, "https://other.test"])
        assert browser.get("/login/", HTTP_HOST="other.test").status_code == 404
        assert browser.send("register", body, HTTP_HOST="other.test").status_code == 403
        assert browser.send("register", body, HTTP_ORIGIN="https://other.test").status_code == 403
        other.setattr(settings, "SECRET_KEY", "other-deployment-database-copy")
        assert browser.send("register", body).status_code == 403
    assert browser.send("register", body).status_code == 200


def test_enrollment_can_resume_after_expiry_and_reissue(invitation: str, tmp_path: Path) -> None:
    browser = PersonalBrowser()
    key = VirtualPasskey(ORIGIN)
    attempt = register(browser, invitation, key)
    PasskeyInvitation.objects.update(expires_at=timezone.now() - dt.timedelta(seconds=1))
    assert browser.send("register", {"code": invitation}).status_code == 403
    assert (
        browser.answer("enroll", attempt, key.assert_key(attempt["publicKey"])).status_code == 403
    )
    replacement = issue(tmp_path, "replacement")
    assert browser.send("register", {"code": invitation}).status_code == 403
    assert enroll(browser, replacement, VirtualPasskey(ORIGIN)).email == PERSONAL["admin_email"]


@pytest.mark.parametrize("bad_proof", ["origin", "cross-origin", "device", "presence", "handle"])
def test_enrollment_rejects_invalid_assertions(invitation: str, bad_proof: str) -> None:
    browser = PersonalBrowser()
    key = VirtualPasskey(ORIGIN)
    attempt = register(browser, invitation, key)
    if bad_proof == "device":
        other = VirtualPasskey(ORIGIN)
        other.handle = key.handle
        key = other
    if bad_proof == "handle":
        key.handle = None
    proof = key.assert_key(
        attempt["publicKey"],
        verified=bad_proof != "presence",
        origin="https://other.test" if bad_proof == "origin" else None,
        cross_origin=bad_proof == "cross-origin",
    )
    other_browser = PersonalBrowser()
    assert other_browser.get("/login/").status_code == 200
    assert other_browser.answer("enroll", attempt, proof).status_code == 403
    assert browser.answer("enroll", attempt, proof).status_code == 403
    assert not User.objects.exists()
    assert not Installation.get().is_set_up


def test_passkey_signing_requires_a_fresh_verified_assertion(invitation: str) -> None:
    browser = PersonalBrowser()
    key = VirtualPasskey(ORIGIN)
    owner = enroll(browser, invitation, key)
    team = Team.objects.create(name="Lab")
    project = Project.objects.create(team=team, name="Notebook")
    membership = ProjectMembership.objects.create(
        user=owner, project=project, role=ProjectRole.ADMIN
    )
    org.set_lab_roles(membership, {ANALYST}, by=owner)
    services.certify(owner, dt.date(2026, 11, 1), "QA-001")
    api = Api(browser)
    made = create(api, project, {"label": "LOT A"}, LOT)
    assert made.status_code == 201, made.content
    ref = made.json()["id"]
    started = start(api, ref, "in_review", reason="Ready")
    path = started["sign_in_url"]
    page = browser.get(path)
    assert page.status_code == 200 and b"Verify your signature" in page.content
    begin_path = f"{path}passkey/begin/"
    finish_path = f"{path}passkey/finish/"

    other = PersonalBrowser()
    other_login = other.get("/login/")
    assert other_login.status_code == 200
    login = other.challenge("login", {})
    proof = key.assert_key(login["publicKey"])
    assert other.answer("authenticate", login, proof).status_code == 200
    assert other.send(begin_path, {}).status_code == 403
    assert browser.answer(finish_path, login, proof).status_code == 403

    attempt = browser.challenge(begin_path, {})
    assert attempt["publicKey"]["userVerification"] == "required"
    proof = key.assert_key(attempt["publicKey"], verified=False)
    assert browser.answer(finish_path, attempt, proof).status_code == 200
    assert not Signature.objects.exists()
    assert AuditEvent.objects.filter(action="signature.failed", data__counts=True).exists()
    assert (
        browser.answer(finish_path, attempt, key.assert_key(attempt["publicKey"])).status_code
        == 403
    )
    path = start(api, ref, "in_review", reason="Ready")["sign_in_url"]
    finish_path = f"{path}passkey/finish/"
    fresh = browser.challenge(f"{path}passkey/begin/", {})
    proof = key.assert_key(fresh["publicKey"])
    assert browser.answer(finish_path, fresh, proof).status_code == 200
    signature = Signature.objects.get()
    authentication = services.parsed(signature)["authentication"]
    assert authentication["protocol"] == "webauthn"
    assert authentication["issuer"] == ORIGIN and authentication["subject"] == str(owner.pk)
    assert authentication["methods"] == ["user_verification"]
    assert browser.answer(finish_path, fresh, proof).status_code == 403
    # The API lists it as signed with the passkey.
    listed = api.get(f"/entities/{ref}/signatures")
    assert listed.status_code == 200, listed.content
    [shown] = listed.json()["signatures"]
    assert shown["authentication"]["protocol"] == "webauthn"
    assert shown["authentication"]["issuer"] == ORIGIN


def test_conversion_attaches_the_verified_subject_to_the_same_owner(
    invitation: str, fake_idp: FakeIdP, tmp_path: Path
) -> None:
    browser = PersonalBrowser()
    owner = enroll(browser, invitation, VirtualPasskey(ORIGIN))
    initial = AuditEvent.objects.get(action="setup.completed")
    config = tmp_path / "adoption.json"
    config.write_text(
        json.dumps(
            {
                "organization_name": PERSONAL["organization_name"],
                "protocol": "oidc",
                "display_name": "Lab SSO",
                "provider_id": "lab-sso",
                "issuer": fake_idp.issuer,
                "client_id": fake_idp.client_id,
                "client_secret": fake_idp.client_secret,
                "admin_subject": "the-owner",
            }
        )
    )
    call_command(
        "operator_bootstrap",
        "--operator",
        "Ada",
        config=str(config),
        convert_to_sso=True,
        stdout=StringIO(),
    )
    action = IdentityProvider.objects.get().sign_in_url()
    assert Installation.get().is_personal

    def claim(subject: str) -> Response:
        start = new.submit("/login/", action=action)
        return sign_in_at_idp(
            new,
            fake_idp,
            start,
            {"sub": subject, "name": "Owner at Lab", "email": "lab@example.test"},
        )

    new = PersonalBrowser()
    assert claim("wrong-subject").status_code == 403
    assert Installation.get().is_personal and not SocialAccount.objects.exists()
    assert path_of(claim("the-owner")) == "/"
    assert new.session["_auth_user_id"] == str(owner.pk)
    assert User.objects.count() == 1
    assert OrgRoleAssignment.objects.filter(user=owner, role=OrgRole.ORG_ADMIN).exists()
    assert AuditEvent.objects.get(pk=initial.pk).actor == owner
    assert SocialAccount.objects.get().user_id == owner.pk
    switched = AuditEvent.objects.get(action="setup.sso_switched")
    assert switched.actor == owner
    issued = AuditEvent.objects.get(action="setup.sso_switch_invited")
    assert switched.data["invitation_id"] == issued.data["invitation_id"]
    assert Installation.get().is_set_up and not Installation.get().is_personal
    assert Installation.get().setup_completed_at is not None
    assert not PersonalPasskey.objects.exists() and IdentityProvider.objects.get().is_enabled
    assert path_of(browser.get("/")) == "/login/"
    assert browser.get("/login/").status_code == 200
    assert browser.send("login", {}).status_code == 403

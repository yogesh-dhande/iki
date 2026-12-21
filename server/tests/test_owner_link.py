"""A personal installation's owner link (``iki-server owner_link``): reissued before setup,
and after it, the owner's way back in when their passkey is lost (ADR 0358's amendment)."""

import datetime as dt
import json
from io import StringIO
from pathlib import Path

import pytest
from deploy.dev.virtual_passkey import VirtualPasskey
from django.conf import settings
from django.core.management import CommandError, call_command
from django.utils import timezone
from fido2.utils import websafe_decode
from test_passkeys import ORIGIN, PERSONAL, PersonalBrowser, enroll, invitation

from iki_server.accounts.models import User, UserSession
from iki_server.audit.models import AuditEvent
from iki_server.scim import tokens
from iki_server.setup.models import Installation, PasskeyInvitation, PersonalPasskey, SetupProfile

pytestmark = pytest.mark.django_db
__all__ = ["invitation"]


def owner_link(tmp_path: Path, name: str) -> tuple[str, str]:
    """The new code, and what the command printed."""
    out = StringIO()
    private = tmp_path / name
    call_command("owner_link", "--operator", "Ada", invitation_out=str(private), stdout=out)
    assert private.stat().st_mode & 0o777 == 0o600
    return private.read_text().strip(), out.getvalue()


def no_codes_in_audit(*codes: str) -> None:
    for event in AuditEvent.objects.all():
        recorded = json.dumps(event.data)
        assert not any(code in recorded for code in codes), event.action


def refused(code: str) -> bool:
    """Whether a new browser, opening the link, can't start with this code."""
    browser = PersonalBrowser()
    assert browser.get("/accounts/passkey/setup/").status_code == 200
    return browser.send("register", {"code": code}).status_code == 403


def signed_in(browser: PersonalBrowser) -> bool:
    return browser.get("/").status_code == 200


def login(browser: PersonalBrowser, key: VirtualPasskey) -> int:
    assert browser.get("/login/").status_code == 200
    challenge = browser.challenge("login", {})
    proof = key.assert_key(challenge["publicKey"])
    return browser.answer("authenticate", challenge, proof).status_code


def test_a_link_before_setup_replaces_the_unused_invitation(
    invitation: str, tmp_path: Path
) -> None:
    grant = PasskeyInvitation.objects.get()
    code, printed = owner_link(tmp_path, "again")
    assert printed.startswith("Owner invited to set up a passkey until ")
    browser = PersonalBrowser()
    assert browser.get("/accounts/passkey/setup/").status_code == 200
    assert browser.send("register", {"code": invitation}).status_code == 403
    owner = enroll(browser, code, VirtualPasskey(ORIGIN))
    # The reissued invitation is the same grant: the owner is who the operator staged.
    assert owner.pk == grant.pk and owner.name == PERSONAL["admin_name"]
    first, again = AuditEvent.objects.filter(action="setup.bootstrap_invited").order_by(
        "occurred_at"
    )
    assert first.data["profile"] == "personal" and first.data["origin"] == ORIGIN
    assert again.data["reissued"] is True and again.data["invitation_id"] == str(grant.pk)
    assert again.via == "cli" and again.actor is None
    no_codes_in_audit(invitation, code)
    # Used once: the same link can't enroll again.
    assert refused(code)


def test_an_expired_link_is_refused_until_another_is_made(invitation: str, tmp_path: Path) -> None:
    code, _ = owner_link(tmp_path, "late")
    PasskeyInvitation.objects.update(expires_at=timezone.now() - dt.timedelta(seconds=1))
    browser = PersonalBrowser()
    assert browser.get("/accounts/passkey/setup/").status_code == 200
    assert browser.send("register", {"code": code}).status_code == 403
    fresh, _ = owner_link(tmp_path, "fresh")
    assert enroll(browser, fresh, VirtualPasskey(ORIGIN)).email == PERSONAL["admin_email"]


def test_the_owner_replaces_a_lost_passkey_and_every_session_ends(
    invitation: str, tmp_path: Path
) -> None:
    laptop = PersonalBrowser()
    lost = VirtualPasskey(ORIGIN)
    owner = enroll(laptop, invitation, lost)
    other = PersonalBrowser()
    assert login(other, lost) == 200
    assert signed_in(laptop) and signed_in(other)
    before = bytes(PersonalPasskey.objects.get().credential)

    code, printed = owner_link(tmp_path, "reset")
    assert printed.startswith("Owner invited to replace their passkey until ")
    invited = AuditEvent.objects.get(action="setup.owner_reset_invited")
    assert invited.actor is None and invited.via == "cli"
    assert invited.data["owner"] == str(owner.pk) and invited.data["origin"] == ORIGIN
    # The old passkey still signs in until the new one is made.
    assert signed_in(laptop)

    browser = PersonalBrowser()
    page = browser.get("/accounts/passkey/setup/")
    assert page.status_code == 200 and b"Replace your passkey" in page.content
    new = VirtualPasskey(ORIGIN)
    registration = browser.challenge("register", {"code": code})
    assert websafe_decode(registration["publicKey"]["user"]["id"]) == owner.pk.bytes
    assert registration["publicKey"]["user"]["name"] == owner.email
    challenge = browser.challenge(
        "confirm",
        {
            "ceremony": registration["ceremony"],
            "credential": new.register(registration["publicKey"]),
        },
    )
    done = browser.answer("enroll", challenge, new.assert_key(challenge["publicKey"]))
    assert done.status_code == 200, done.content
    assert browser.session["_auth_user_id"] == str(owner.pk)
    assert User.objects.count() == 1 and Installation.get().is_personal

    passkey = PersonalPasskey.objects.get()
    assert passkey.owner == owner and bytes(passkey.credential) != before
    assert not PasskeyInvitation.objects.exists()
    assert not signed_in(laptop) and not signed_in(other)
    assert UserSession.objects.filter(user=owner).count() == 1
    assert login(PersonalBrowser(), lost) == 403
    assert login(PersonalBrowser(), new) == 200
    replaced = AuditEvent.objects.get(action="setup.owner_passkey_replaced")
    assert replaced.actor == owner and replaced.target_id == str(owner.pk)
    assert replaced.data["invitation_id"] == invited.data["invitation_id"]
    assert replaced.data["sessions_ended"] >= 2
    no_codes_in_audit(invitation, code)
    # Used once.
    assert refused(code)


def test_a_signed_in_owner_can_replace_their_passkey(invitation: str, tmp_path: Path) -> None:
    browser = PersonalBrowser()
    owner = enroll(browser, invitation, VirtualPasskey(ORIGIN))
    code, _ = owner_link(tmp_path, "reset")
    assert browser.get("/accounts/passkey/setup/").status_code == 200
    before = browser.session.session_key
    key = VirtualPasskey(ORIGIN)
    registration = browser.challenge("register", {"code": code})
    credential = key.register(registration["publicKey"])
    challenge = browser.challenge(
        "confirm", {"ceremony": registration["ceremony"], "credential": credential}
    )
    proof = key.assert_key(challenge["publicKey"])
    assert browser.answer("enroll", challenge, proof).status_code == 200
    assert browser.session["_auth_user_id"] == str(owner.pk)
    assert browser.session.session_key != before
    assert list(UserSession.objects.filter(user=owner).values_list("session_key", flat=True)) == [
        browser.session.session_key
    ]
    assert login(PersonalBrowser(), key) == 200


def test_a_replacement_link_expires(invitation: str, tmp_path: Path) -> None:
    enroll(PersonalBrowser(), invitation, VirtualPasskey(ORIGIN))
    code, _ = owner_link(tmp_path, "reset")
    PasskeyInvitation.objects.update(expires_at=timezone.now() - dt.timedelta(seconds=1))
    browser = PersonalBrowser()
    assert browser.get("/accounts/passkey/setup/").status_code == 200
    assert browser.send("register", {"code": code}).status_code == 403


def test_only_a_personal_installation_has_an_owner_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "IKI_PUBLIC_URL", ORIGIN)
    monkeypatch.setattr(settings, "ALLOWED_HOSTS", ["testserver.test"])
    target = tmp_path / "code"
    with pytest.raises(CommandError, match="Only a personal installation"):
        call_command(
            "owner_link", "--operator", "Ada", invitation_out=str(target), stdout=StringIO()
        )
    assert not target.exists()
    assert PersonalBrowser().get("/accounts/passkey/setup/").status_code == 404
    installation = Installation.get()
    installation.setup_profile = SetupProfile.ORGANIZATION
    installation.save()
    with pytest.raises(CommandError, match="Only a personal installation"):
        call_command(
            "owner_link", "--operator", "Ada", invitation_out=str(target), stdout=StringIO()
        )
    assert not target.exists()
    assert PersonalBrowser().get("/accounts/passkey/setup/").status_code == 404
    assert not AuditEvent.objects.filter(action__startswith="setup.").exists()


def test_the_link_needs_a_new_private_file_and_the_recorded_origin(
    invitation: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = tmp_path / "existing"
    existing.write_text("keep\n")
    with pytest.raises(CommandError, match="private invitation file"):
        call_command(
            "owner_link", "--operator", "Ada", invitation_out=str(existing), stdout=StringIO()
        )
    assert existing.read_text() == "keep\n"
    monkeypatch.setattr(settings, "CSRF_TRUSTED_ORIGINS", [ORIGIN, "https://other.test"])
    monkeypatch.setattr(settings, "ALLOWED_HOSTS", ["testserver.test", "other.test"])
    assert (
        PersonalBrowser().get("/accounts/passkey/setup/", HTTP_HOST="other.test").status_code == 404
    )
    monkeypatch.setattr(settings, "IKI_PUBLIC_URL", "https://other.test")
    target = tmp_path / "moved"
    with pytest.raises(CommandError, match="IKI_PUBLIC_URL changed"):
        call_command(
            "owner_link", "--operator", "Ada", invitation_out=str(target), stdout=StringIO()
        )
    assert not target.exists()


def test_the_admin_page_shows_personal_mode_and_how_to_switch(invitation: str) -> None:
    browser = PersonalBrowser()
    enroll(browser, invitation, VirtualPasskey(ORIGIN))
    page = browser.get("/admin/sign-in/")
    assert page.status_code == 200
    text = page.content.decode()
    assert "How people sign in" in text and "Personal mode." in text
    assert f"{PERSONAL['admin_name']} ({PERSONAL['admin_email']})" in text
    assert f"<code>{ORIGIN}</code>" in text
    assert "Any computer that can reach the address, over HTTPS." in text
    assert "install.py switch-to-sso --bootstrap-config FILE" in text
    assert "install.py owner-reset" in text
    assert "?action=setup.completed" in text
    assert "SCIM provisioning" not in text
    refused = browser.submit("/admin/sign-in/", {"action": "create_token"})
    assert refused.status_code == 302
    assert "Switch to SSO first" in browser.get("/admin/sign-in/").content.decode()
    assert not tokens.live().exists()

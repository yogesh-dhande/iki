"""An account signs in as the identities Iki linked to it, and no others (ADR 0407)."""

import pytest
from allauth.socialaccount.models import SocialAccount
from api_client import Api
from browser import Browser, complete_setup, path_of, sign_in, sign_in_at_idp
from fake_idp import FakeIdP

from iki_server.accounts.models import IdentityProvider, User
from iki_server.audit.models import AuditEvent

pytestmark = pytest.mark.django_db

ADA = {"sub": "admin-1", "email": "ada@example.com", "name": "Ada Lovelace"}
#: Someone else at the same provider, who has never used Iki.
MALLORY = {"sub": "mallory-7", "email": "mallory@example.com", "name": "Mallory"}


@pytest.mark.parametrize("process", ["connect", "redirect"])
def test_a_signed_in_person_cant_add_another_identity_to_their_account(
    client: Browser, fake_idp: FakeIdP, process: str
) -> None:
    complete_setup(client, fake_idp, ADA)
    ada = User.objects.get(email=ADA["email"])
    provider = IdentityProvider.objects.get(is_enabled=True)

    # In Ada's signed-in browser, a sign-in that asks to add an identity, then Mallory at
    # the provider.
    start = client.submit(
        "/oauth/device/", {"process": process, "next": "/"}, action=provider.sign_in_url()
    )
    refused = sign_in_at_idp(client, fake_idp, start, MALLORY)

    assert refused.status_code == 403
    assert "can’t add a second sign-in to your account" in refused.content.decode()
    assert list(SocialAccount.objects.filter(user=ada).values_list("uid", flat=True)) == [
        ADA["sub"]
    ]
    assert AuditEvent.objects.filter(
        action="user.sign_in_refused", data__reason="sign_in_only"
    ).exists()
    ada.refresh_from_db()
    assert (ada.email, ada.name) == (ADA["email"], ADA["name"])

    # Mallory, in her own browser, signs in as herself.
    other = Browser()
    assert path_of(sign_in(other, fake_idp, MALLORY)) == "/"
    assert Api(other).get("/me").json()["email"] == MALLORY["email"]


def test_signing_in_records_no_identity_of_its_own(client: Browser, fake_idp: FakeIdP) -> None:
    complete_setup(client, fake_idp, ADA)
    sign_in(Browser(), fake_idp, MALLORY)
    assert SocialAccount.objects.count() == 2
    assert not AuditEvent.objects.filter(action="user.identity_added").exists()


def test_an_identity_added_outside_sign_in_is_recorded(client: Browser, fake_idp: FakeIdP) -> None:
    complete_setup(client, fake_idp, ADA)
    ada = User.objects.get(email=ADA["email"])
    provider = IdentityProvider.objects.get(is_enabled=True)

    SocialAccount.objects.create(user=ada, provider=provider.provider_id, uid=MALLORY["sub"])

    event = AuditEvent.objects.get(action="user.identity_added")
    assert event.target_id == str(ada.pk)
    assert event.data == {"provider_id": provider.provider_id, "uid": MALLORY["sub"]}

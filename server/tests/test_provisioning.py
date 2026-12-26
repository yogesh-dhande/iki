"""How SCIM provisioning shapes sign-in, teams and the admin pages (ADR 0026)."""

import json
import re
from typing import Any
from uuid import UUID

import pytest
from allauth.socialaccount.models import SocialAccount
from browser import Browser, complete_saml_setup, complete_setup, path_of, saml_sign_in, sign_in
from django.test import Client
from fake_idp import FakeIdP
from fake_saml_idp import FakeSamlIdP
from live_scim import live_token
from org_world import post

from iki_server.accounts import linking
from iki_server.accounts.models import IdentityProvider, Protocol, User, UserSession
from iki_server.audit.models import AuditEvent
from iki_server.org import services as org_services
from iki_server.org.models import OrgRole, OrgRoleAssignment, Team, TeamMembership
from iki_server.scim import tokens
from iki_server.scim.models import ScimGroup

pytestmark = pytest.mark.django_db

ADMIN = {"sub": "admin-1", "email": "ada@example.com", "name": "Ada Lovelace"}
#: A sign-in whose address the provider verified, as Okta and Keycloak say of one.
ROSALIND = {"sub": "r-1", "email": "rosalind@example.com", "email_verified": True}


def scim(token: str, method: str, path: str, body: Any = None) -> Any:
    response = Client().generic(
        method,
        "/scim/v2" + path,
        json.dumps(body) if body is not None else "",
        content_type="application/scim+json",
        secure=True,
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    return json.loads(response.content) if response.content else response.status_code


def provision(token: str, email: str, name: str = "", **extra: Any) -> str:
    body = {"userName": email, "emails": [{"value": email, "primary": True}], "displayName": name}
    result = scim(token, "POST", "/Users", {**body, **extra})
    return str(result["id"])


@pytest.fixture
def admin_browser(client: Browser, fake_idp: FakeIdP) -> Browser:
    complete_setup(client, fake_idp, ADMIN)
    return client


@pytest.fixture
def admin() -> User:
    return User.objects.get(email="ada@example.com")


@pytest.fixture
def token(admin_browser: Browser, admin: User) -> str:
    return live_token(admin)


def refused(response: Any, reason_text: str) -> None:
    assert response.status_code == 403, response.status_code
    assert reason_text in response.content.decode()


# --- Who may sign in ------------------------------------------------------------------


def test_while_scim_is_on_only_provisioned_people_get_accounts(
    token: str, fake_idp: FakeIdP
) -> None:
    response = sign_in(Browser(), fake_idp, {"sub": "x-1", "email": "eve@example.com"})
    refused(response, "haven’t been given access yet")
    assert not User.objects.filter(email="eve@example.com").exists()
    event = AuditEvent.objects.get(action="user.sign_in_refused")
    assert event.data == {"reason": "not_provisioned", "email": "eve@example.com"}


def test_people_who_had_accounts_before_scim_keep_signing_in(token: str, fake_idp: FakeIdP) -> None:
    assert path_of(sign_in(Browser(), fake_idp, ADMIN)) == "/"


def test_without_scim_people_get_accounts_on_first_sign_in(
    admin_browser: Browser, fake_idp: FakeIdP
) -> None:
    sign_in(Browser(), fake_idp, {"sub": "r-1", "email": "rosalind@example.com"})
    assert User.objects.filter(email="rosalind@example.com").exists()


def placeholder(address: str, **identity: Any) -> User:
    """Someone a bundle from another deployment named, whom nobody here was (ADR 0096), and
    whose address the provider there verified (ADR 0382)."""
    made = User(
        email=address,
        name="Rosalind Franklin",
        is_active=False,
        imported_from="lab-a",
        imported_identity={
            "deployment": "lab-a",
            "email": address,
            "email_verified_by": {"issuer": "https://login.lab-a.example", "protocol": "oidc"},
            "claimable_by": address,
            **identity,
        },
    )
    made.set_unusable_password()
    made.save()
    return made


def test_signing_in_takes_over_ones_placeholder(admin_browser: Browser, fake_idp: FakeIdP) -> None:
    stood_in = placeholder("rosalind@example.com")
    browser = Browser()
    assert path_of(sign_in(browser, fake_idp, ROSALIND)) == "/"
    assert str(browser.session["_auth_user_id"]) == str(stood_in.pk)
    stood_in.refresh_from_db()
    assert stood_in.is_active and not stood_in.is_placeholder
    claimed = AuditEvent.objects.get(action="user.placeholder_claimed")
    assert claimed.data == {"from": "lab-a", "matched_by": "email"}
    assert User.objects.filter(email="rosalind@example.com").count() == 1


def test_signing_in_with_the_id_the_same_provider_gave_claims_a_placeholder_at_a_new_address(
    admin_browser: Browser, fake_idp: FakeIdP
) -> None:
    """Rosalind signed in to the lab's server through the same realm; she has a new address
    now, which the realm doesn't say it verified. Her ID there is still hers (ADR 0382)."""
    stood_in = placeholder(
        "rosalind@lab-a.example",
        identities=[{"issuer": fake_idp.issuer, "protocol": "oidc", "ids": ["r-1"]}],
    )
    browser = Browser()
    claims = {"sub": "r-1", "email": "r.franklin@institute.example.org"}
    assert path_of(sign_in(browser, fake_idp, claims)) == "/"
    assert str(browser.session["_auth_user_id"]) == str(stood_in.pk)
    stood_in.refresh_from_db()
    assert stood_in.is_active and not stood_in.is_placeholder
    assert stood_in.email == "r.franklin@institute.example.org"
    assert stood_in.email_verified_by is None  # the realm didn't say it verified it
    claimed = AuditEvent.objects.get(action="user.placeholder_claimed")
    assert claimed.data == {"from": "lab-a", "matched_by": "external_id"}


def test_an_id_another_provider_gave_claims_nothing(
    admin_browser: Browser, fake_idp: FakeIdP
) -> None:
    stood_in = placeholder(
        "rosalind@lab-a.example",
        identities=[{"issuer": "https://login.lab-a.example", "protocol": "oidc", "ids": ["r-1"]}],
    )
    browser = Browser()
    sign_in(browser, fake_idp, {"sub": "r-1", "email": "r.franklin@institute.example.org"})
    assert str(browser.session["_auth_user_id"]) != str(stood_in.pk)
    stood_in.refresh_from_db()
    assert stood_in.is_placeholder and not stood_in.is_active


def test_a_placeholder_whose_address_nobody_verified_claims_nothing_by_it(
    admin_browser: Browser, fake_idp: FakeIdP
) -> None:
    """A personal install's owner typed it (ADR 0358): whoever owns it here signs in as
    themselves, and the placeholder stays one."""
    stood_in = placeholder(
        "a1b2c3@placeholders.iki.invalid",
        email="rosalind@example.com",
        email_verified_by=None,
        email_typed=True,
        claimable_by=None,
    )
    browser = Browser()
    assert path_of(sign_in(browser, fake_idp, ROSALIND)) == "/"
    assert str(browser.session["_auth_user_id"]) != str(stood_in.pk)
    stood_in.refresh_from_db()
    assert stood_in.is_placeholder and not stood_in.is_active


def test_signing_in_records_whether_the_provider_vouched_for_the_address(
    admin_browser: Browser, fake_idp: FakeIdP
) -> None:
    sign_in(Browser(), fake_idp, ROSALIND)
    rosalind = User.objects.get(email="rosalind@example.com")
    assert rosalind.email_verified_by == IdentityProvider.objects.get(is_enabled=True)
    sign_in(
        Browser(),
        fake_idp,
        {**ROSALIND, "email": "r.franklin@example.com", "email_verified": False},
    )
    rosalind.refresh_from_db()
    assert rosalind.email == "r.franklin@example.com" and rosalind.email_verified_by is None


def provision_new_hire(token: str) -> Any:
    return scim(
        token,
        "POST",
        "/Users",
        {
            "userName": "newhire@example.com",
            "externalId": "00u-newhire",
            "emails": [{"value": "newhire@example.com", "primary": True}],
            "displayName": "New Hire",
        },
    )


def assert_not_taken_over(account: User, result: Any) -> None:
    assert result["status"] == "409" and result["scimType"] == "uniqueness", result
    assert "hasn't verified that address" in result["detail"]
    account.refresh_from_db()
    assert not account.is_provisioned and account.scim_external_id == ""
    assert not AuditEvent.objects.filter(action="user.provisioned").exists()
    event = AuditEvent.objects.get(action="user.provisioning_refused")
    assert event.target_id == str(account.pk)
    assert event.data == {"reason": "not_vouched", "external_id": "00u-newhire"}


def test_provisioning_takes_over_an_account_whose_address_the_provider_verified(
    admin_browser: Browser, admin: User, fake_idp: FakeIdP
) -> None:
    sign_in(Browser(), fake_idp, ROSALIND)  # before SCIM is on
    rosalind = User.objects.get(email="rosalind@example.com")
    token = live_token(admin)
    assert provision(token, "rosalind@example.com", "Rosalind Franklin") == str(rosalind.pk)
    assert AuditEvent.objects.get(action="user.provisioned").data["adopted"] is True


def test_provisioning_takes_over_an_account_that_signs_in_with_the_providers_id(
    admin_browser: Browser, admin: User, fake_idp: FakeIdP
) -> None:
    sign_in(Browser(), fake_idp, {"sub": "00u-newhire", "email": "newhire@example.com"})
    hire = User.objects.get(email="newhire@example.com")
    assert hire.email_verified_by is None
    result = provision_new_hire(live_token(admin))
    assert result["id"] == str(hire.pk)


def test_an_address_nobody_verified_before_scim_takes_over_no_one(
    admin_browser: Browser, admin: User, fake_idp: FakeIdP
) -> None:
    """Eve signs in before SCIM is on, with the new hire's address, which nobody verified."""
    unverified = {"sub": "eve-1", "email": "newhire@example.com", "email_verified": False}
    sign_in(Browser(), fake_idp, unverified)
    eve = User.objects.get(email="newhire@example.com")
    assert_not_taken_over(eve, provision_new_hire(live_token(admin)))


def test_an_address_changed_to_one_nobody_verified_takes_over_no_one(
    admin_browser: Browser, admin: User, fake_idp: FakeIdP
) -> None:
    """Eve had an account before SCIM, then changed her address at the provider, unverified,
    to the new hire's, and signed in again."""
    sign_in(Browser(), fake_idp, {"sub": "eve-1", "email": "eve@example.com"})
    token = live_token(admin)
    changed = {"sub": "eve-1", "email": "newhire@example.com", "email_verified": False}
    assert path_of(sign_in(Browser(), fake_idp, changed)) == "/"
    eve = User.objects.get(email="newhire@example.com")
    assert_not_taken_over(eve, provision_new_hire(token))


def test_provisioning_takes_over_a_placeholder(token: str, fake_idp: FakeIdP) -> None:
    stood_in = placeholder("rosalind@example.com")
    assert provision(token, "rosalind@example.com", "Rosalind Franklin") == str(stood_in.pk)
    stood_in.refresh_from_db()
    assert stood_in.is_active and stood_in.is_provisioned and not stood_in.is_placeholder
    browser = Browser()
    assert path_of(sign_in(browser, fake_idp, ROSALIND)) == "/"
    assert str(browser.session["_auth_user_id"]) == str(stood_in.pk)


def test_a_placeholder_isnt_activated_by_hand(admin_browser: Browser, admin: User) -> None:
    stood_in = placeholder("rosalind@example.com")
    with pytest.raises(org_services.Refused, match="stands for someone from lab-a"):
        org_services.set_active(stood_in, True, by=admin)
    stood_in.refresh_from_db()
    assert not stood_in.is_active


def test_while_scim_is_on_a_placeholder_isnt_taken_over_by_signing_in(
    token: str, fake_idp: FakeIdP
) -> None:
    stood_in = placeholder("rosalind@example.com")
    response = sign_in(Browser(), fake_idp, ROSALIND)
    refused(response, "haven’t been given access yet")
    stood_in.refresh_from_db()
    assert stood_in.is_placeholder and not stood_in.is_active


def test_a_provisioned_persons_first_sign_in_links_to_their_account(
    token: str, fake_idp: FakeIdP
) -> None:
    user_id = provision(token, "rosalind@example.com", "Rosalind Franklin")
    browser = Browser()
    assert path_of(sign_in(browser, fake_idp, {**ROSALIND, "email": "Rosalind@example.com"})) == "/"
    assert User.objects.filter(email__iexact="rosalind@example.com").count() == 1
    assert str(browser.session["_auth_user_id"]) == user_id
    linked = AuditEvent.objects.get(action="user.identity_linked")
    assert linked.target_id == user_id
    assert linked.data["matched_by"] == "email"
    # From then on the subject identifier decides, as for anyone else, verified or not.
    again = Browser()
    assert path_of(sign_in(again, fake_idp, {"sub": "r-1", "email": "rosalind@example.com"})) == "/"
    assert str(again.session["_auth_user_id"]) == user_id


def test_linking_also_matches_the_scim_user_name(token: str, fake_idp: FakeIdP) -> None:
    user_id = provision(
        token, "rfranklin@corp.example.com", emails=[{"value": "rosalind@example.com"}]
    )
    assert User.objects.get(pk=user_id).email == "rosalind@example.com"
    browser = Browser()
    sign_in(browser, fake_idp, {**ROSALIND, "email": "rfranklin@corp.example.com"})
    assert str(browser.session["_auth_user_id"]) == user_id


def test_a_provisioned_account_links_to_only_one_identity(token: str, fake_idp: FakeIdP) -> None:
    provision(token, "rosalind@example.com")
    sign_in(Browser(), fake_idp, ROSALIND)
    response = sign_in(Browser(), fake_idp, {**ROSALIND, "sub": "impostor"})
    refused(response, "linked to a different identity")


def test_deactivated_provisioned_people_cant_sign_in(token: str, fake_idp: FakeIdP) -> None:
    user_id = provision(token, "rosalind@example.com", active=False)
    browser = Browser()
    sign_in(browser, fake_idp, ROSALIND)
    assert "_auth_user_id" not in browser.session
    assert not User.objects.get(pk=user_id).is_active


def test_a_deactivated_persons_address_links_nobody_else(token: str, fake_idp: FakeIdP) -> None:
    # IT reassigned a deactivated person's address and sign-in name to a colleague, who signs
    # in before the provider tells Iki: names pass to other people, so they link only an
    # active account.
    user_id = provision(token, "rosalind@example.com", active=False)
    browser = Browser()
    refused(sign_in(browser, fake_idp, {**ROSALIND, "sub": "colleague"}), "already uses")
    assert "_auth_user_id" not in browser.session
    assert not SocialAccount.objects.filter(user_id=user_id).exists()
    assert not AuditEvent.objects.filter(action="user.identity_linked").exists()
    by_name = linking.Vouched(user_name="rosalind@example.com")
    assert linking.provisioned_account(by_name, "") is None
    # Their immutable ID at the provider is still theirs alone.
    scim(
        token,
        "PATCH",
        f"/Users/{user_id}",
        {
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
            "Operations": [{"op": "replace", "path": "externalId", "value": "00u1rosalind"}],
        },
    )
    link = linking.provisioned_account(linking.Vouched(ids=frozenset({"00u1rosalind"})), "")
    assert link is not None and str(link.account.pk) == user_id


def test_provisioned_people_link_through_saml_by_its_subject(
    client: Browser, saml_idp: FakeSamlIdP
) -> None:
    complete_saml_setup(client, saml_idp, "ada-1", {"email": "ada@example.com"})
    token = live_token(User.objects.get())
    grace = provision(token, "grace@example.com", "Grace Hopper")
    alan = provision(token, "alan@example.com", "Alan Turing", externalId="alan-1")
    # A SAML assertion says nothing of whether its email attribute was verified.
    refused(
        saml_sign_in(Browser(), saml_idp, "grace-1", {"email": "grace@example.com"}),
        "didn’t confirm that your email address is yours",
    )
    # Its subject is what the provider vouches for: Entra and Okta send it as userName too,
    browser = Browser()
    response = saml_sign_in(browser, saml_idp, "grace@example.com", {"email": "grace@example.com"})
    assert path_of(response) == "/"
    assert str(browser.session["_auth_user_id"]) == grace
    # or as externalId, when it's the person's ID at the provider.
    browser = Browser()
    assert path_of(saml_sign_in(browser, saml_idp, "alan-1", {"email": "alan@example.com"})) == "/"
    assert str(browser.session["_auth_user_id"]) == alan
    matched = AuditEvent.objects.filter(action="user.identity_linked").order_by("occurred_at")
    assert [e.data["matched_by"] for e in matched] == ["user_name", "external_id"]
    refused(
        saml_sign_in(Browser(), saml_idp, "eve-1", {"email": "eve@example.com"}),
        "haven’t been given access yet",
    )


def test_saml_links_by_an_address_it_says_it_verified(
    client: Browser, saml_idp: FakeSamlIdP
) -> None:
    complete_saml_setup(client, saml_idp, "ada-1", {"email": "ada@example.com"})
    token = live_token(User.objects.get())
    grace = provision(token, "grace@example.com", "Grace Hopper")
    browser = Browser()
    attributes = {"email": "grace@example.com", "http://schemas.auth0.com/email_verified": "true"}
    assert path_of(saml_sign_in(browser, saml_idp, "auth0|grace", attributes)) == "/"
    assert str(browser.session["_auth_user_id"]) == grace


# --- Which account a first sign-in is ----------------------------------------------------


@pytest.mark.parametrize("verified", [False, "false", None], ids=["false", "string", "absent"])
def test_an_address_the_provider_didnt_verify_links_no_provisioned_account(
    token: str, fake_idp: FakeIdP, verified: object
) -> None:
    user_id = provision(token, "rosalind@example.com", "Rosalind Franklin")
    claims = {**ROSALIND, "sub": "someone-else", "email_verified": verified}
    response = sign_in(Browser(), fake_idp, claims)
    refused(response, "didn’t confirm that your email address is yours")
    assert not SocialAccount.objects.filter(user_id=user_id).exists()
    event = AuditEvent.objects.get(action="user.sign_in_refused")
    assert event.data == {"reason": "email_unverified", "email": "rosalind@example.com"}
    # Once the provider vouches for the address, the account links.
    browser = Browser()
    assert path_of(sign_in(browser, fake_idp, ROSALIND)) == "/"
    assert str(browser.session["_auth_user_id"]) == user_id


@pytest.mark.parametrize("verified", [False, None], ids=["false", "absent"])
def test_an_address_the_provider_didnt_verify_claims_no_placeholder(
    admin_browser: Browser, fake_idp: FakeIdP, verified: object
) -> None:
    stood_in = placeholder("rosalind@example.com")
    response = sign_in(Browser(), fake_idp, {**ROSALIND, "email_verified": verified})
    refused(response, "didn’t confirm that your email address is yours")
    stood_in.refresh_from_db()
    assert stood_in.is_placeholder and not stood_in.is_active
    assert not SocialAccount.objects.filter(user=stood_in).exists()


def test_the_providers_user_id_links_whatever_the_address(token: str, fake_idp: FakeIdP) -> None:
    # Okta sends its user ID as SCIM's externalId and as the sign-in's subject.
    user_id = provision(token, "rosalind@example.com", externalId="00u1rosalind")
    browser = Browser()
    claims = {"sub": "00u1rosalind", "email": "rosalind@example.com"}
    assert path_of(sign_in(browser, fake_idp, claims)) == "/"
    assert str(browser.session["_auth_user_id"]) == user_id
    linked = AuditEvent.objects.get(action="user.identity_linked")
    assert linked.data["matched_by"] == "external_id"


def test_an_id_two_accounts_share_links_nobody(token: str, fake_idp: FakeIdP) -> None:
    provision(token, "rosalind@example.com", externalId="shared")
    provision(token, "grace@example.com", externalId="shared")
    response = sign_in(Browser(), fake_idp, {**ROSALIND, "sub": "shared"})
    assert response.status_code == 403
    assert not SocialAccount.objects.filter(uid="shared").exists()


def test_recovery_links_the_operator_by_their_address(token: str, fake_idp: FakeIdP) -> None:
    # Whoever completes break-glass recovery proved cluster access, so their address links
    # them to the account the identity provider provisioned, verified or not.
    user_id = provision(token, "ops@example.com")
    browser = Browser()
    response = complete_setup(
        browser, fake_idp, {"sub": "ops-1", "email": "ops@example.com"}, recover=True
    )
    assert path_of(response) == "/setup/done/"
    assert User.objects.filter(email="ops@example.com").count() == 1
    assert SocialAccount.objects.get(uid="ops-1").user_id == UUID(user_id)


ENTRA_TENANT = "6f1c2b9e-0d6a-4c3b-8e5f-1a2d9c0b7e6f"


def entra(protocol: str = Protocol.OIDC) -> IdentityProvider:
    issuer = (
        f"https://login.microsoftonline.com/{ENTRA_TENANT}/v2.0"
        if protocol == Protocol.OIDC
        else f"https://sts.windows.net/{ENTRA_TENANT}/"
    )
    return IdentityProvider(issuer=issuer, protocol=protocol)


def test_entra_ids_tenant_comes_from_its_issuer() -> None:
    assert linking.entra_tenant(f"https://login.microsoftonline.com/{ENTRA_TENANT}/v2.0") == (
        ENTRA_TENANT
    )
    assert linking.entra_tenant(f"https://sts.windows.net/{ENTRA_TENANT}/") == ENTRA_TENANT
    assert linking.entra_tenant("https://login.microsoftonline.com/common/v2.0") is None
    assert linking.entra_tenant(f"https://evil.example/{ENTRA_TENANT}/v2.0") is None
    assert linking.entra_tenant("https://acme.okta.com") is None


def test_entra_id_links_by_its_object_id_in_the_issuers_tenant() -> None:
    oid = "1c0a4d3e-5b6f-4a7b-8c9d-0e1f2a3b4c5d"
    # Entra's sub is different for each app; its object ID is the person's, as SCIM sends it.
    claims = {"sub": "pairwise-sub", "oid": oid, "tid": ENTRA_TENANT, "email": "r@example.com"}
    vouched = linking.from_oidc(claims, entra())
    assert vouched.ids == {"pairwise-sub", oid}
    assert not vouched.email_verified
    other_tenant = linking.from_oidc({**claims, "tid": "0" * 8 + ENTRA_TENANT[8:]}, entra())
    assert oid not in other_tenant.ids
    okta = IdentityProvider(issuer="https://acme.okta.com", protocol=Protocol.OIDC)
    assert oid not in linking.from_oidc(claims, okta).ids


def test_entra_ids_xms_edov_doesnt_vouch_for_a_persons_address() -> None:
    # xms_edov says the address's domain is verified as its owner's, not that the mailbox is
    # this person's: https://learn.microsoft.com/entra/identity-platform/optional-claims-reference
    claims = {"sub": "s", "oid": "o", "tid": ENTRA_TENANT, "xms_edov": True}
    assert not linking.from_oidc(claims, entra()).email_verified
    assert not linking.from_oidc({**claims, "xms_edov": "true"}, entra()).email_verified
    okta = IdentityProvider(issuer="https://acme.okta.com", protocol=Protocol.OIDC)
    assert not linking.from_oidc(claims, okta).email_verified
    assert linking.from_oidc({"sub": "s", "email_verified": "true"}, okta).email_verified


def test_an_entra_sign_in_links_by_object_id_not_by_its_address(token: str) -> None:
    # Entra's default SCIM mapping sends mailNickname as externalId, so the IDs don't match:
    # the address alone, which IT may have reassigned, links nobody.
    provision(token, "rosalind@example.com", externalId="rfranklin")
    oid = "1c0a4d3e-5b6f-4a7b-8c9d-0e1f2a3b4c5d"
    claims = {"sub": "pairwise-sub", "oid": oid, "tid": ENTRA_TENANT, "xms_edov": True}
    vouched = linking.from_oidc({**claims, "email": "rosalind@example.com"}, entra())
    assert linking.provisioned_account(vouched, "rosalind@example.com") is None
    assert linking.provisioned_by_address("rosalind@example.com")  # so the page says why


def test_entra_id_links_by_its_object_id_over_saml() -> None:
    oid = "1c0a4d3e-5b6f-4a7b-8c9d-0e1f2a3b4c5d"
    data = {"object_id": oid, "tenant_id": ENTRA_TENANT}
    vouched = linking.from_saml(
        "rosalind@corp.example", data, "rosalind@example.com", entra("saml")
    )
    assert vouched.ids == {"rosalind@corp.example", oid}
    assert vouched.user_name == "rosalind@corp.example"
    assert not vouched.email_verified  # the subject isn't the address
    assert linking.from_saml("r@example.com", {}, "R@example.com", entra("saml")).email_verified


def test_an_entra_object_id_finds_the_account_scim_made(token: str) -> None:
    oid = "1c0a4d3e-5b6f-4a7b-8c9d-0e1f2a3b4c5d"
    user_id = provision(token, "rosalind@example.com", externalId=oid)
    claims = {"sub": "pairwise-sub", "oid": oid.upper(), "tid": ENTRA_TENANT}
    link = linking.provisioned_account(linking.from_oidc(claims, entra()), "")
    assert link is not None
    assert (str(link.account.pk), link.matched_by) == (user_id, "external_id")


def test_recovery_isnt_blocked_by_provisioning(token: str, fake_idp: FakeIdP) -> None:
    # Whoever completes break-glass recovery proves cluster access; they may be new.
    response = complete_setup(
        Browser(), fake_idp, {"sub": "ops-1", "email": "ops@example.com"}, recover=True
    )
    assert path_of(response) == "/setup/done/"


# --- Teams from groups ------------------------------------------------------------------


@pytest.fixture
def chemistry(token: str, admin: User) -> tuple[ScimGroup, Team, dict[str, str]]:
    people = {n: provision(token, f"{n}@example.com", n.title()) for n in ("rosalind", "dorothy")}
    group_id = scim(
        token,
        "POST",
        "/Groups",
        {"displayName": "Chemistry", "members": [{"value": people["rosalind"]}]},
    )["id"]
    team = org_services.create_team("Crystallography", "", by=admin)
    org_services.add_team_member(team, User.objects.get(pk=people["dorothy"]), by=admin)
    return ScimGroup.objects.get(pk=group_id), team, people


def members(team: Team) -> set[str]:
    return set(TeamMembership.objects.filter(team=team).values_list("user__email", flat=True))


def test_linking_a_group_shows_who_joins_and_leaves_then_decides_the_team(
    admin_browser: Browser, chemistry: tuple[ScimGroup, Team, dict[str, str]], token: str
) -> None:
    group, team, people = chemistry
    settings_page = admin_browser.get("/admin/sign-in/").content.decode()
    assert "Chemistry" in settings_page and "not linked" in settings_page
    review = admin_browser.get(f"/admin/sign-in/groups/{group.pk}/?team={team.pk}")
    page = review.content.decode()
    assert "Joining (1)" in page and "rosalind@example.com" in page
    assert "Leaving (1)" in page and "dorothy@example.com" in page
    assert members(team) == {"dorothy@example.com"}  # nothing changes until confirmed
    response = post(
        admin_browser,
        f"/admin/sign-in/groups/{group.pk}/",
        {"action": "link", "team": str(team.pk)},
    )
    # Back to sign-in settings, which says so: the team's page is the web app's.
    assert path_of(response) == "/admin/sign-in/"
    said = admin_browser.get(response["Location"]).content.decode()
    assert "Linked Chemistry to Crystallography. It now decides who is on it." in said
    assert "ordinary member" not in said  # It had no Team Admins.
    assert members(team) == {"rosalind@example.com"}
    linked = AuditEvent.objects.get(action="scim.group_linked")
    assert (linked.actor_label, linked.team_id) == ("ada@example.com", team.pk)
    removed = AuditEvent.objects.get(action="team.member_removed")
    assert removed.data == {"groups": ["Chemistry"]}

    # Group changes at the identity provider now reach the team.
    scim(
        token,
        "PATCH",
        f"/Groups/{group.pk}",
        {"Operations": [{"op": "add", "path": "members", "value": [{"value": people["dorothy"]}]}]},
    )
    assert members(team) == {"rosalind@example.com", "dorothy@example.com"}
    scim(
        token,
        "PATCH",
        f"/Groups/{group.pk}",
        {"Operations": [{"op": "remove", "path": f'members[value eq "{people["rosalind"]}"]'}]},
    )
    assert members(team) == {"dorothy@example.com"}


def test_a_linked_teams_members_cant_be_changed_by_hand(
    admin_browser: Browser, chemistry: tuple[ScimGroup, Team, dict[str, str]], admin: User
) -> None:
    group, team, people = chemistry
    from iki_server.scim import services

    services.link_group(group, team, by=admin)
    with pytest.raises(org_services.Refused, match="come from the identity provider group"):
        org_services.add_team_member(team, admin, by=admin)
    rosalind = User.objects.get(pk=people["rosalind"])
    with pytest.raises(org_services.Refused, match="come from the identity provider group"):
        org_services.remove_team_member(team, rosalind, by=admin)
    assert "rosalind@example.com" in members(team)


def test_linking_a_group_first_makes_the_team_admins_it_showed_members(
    admin_browser: Browser, chemistry: tuple[ScimGroup, Team, dict[str, str]], admin: User
) -> None:
    """A team's Team Admins become ordinary members as a group is linked to it (ADR 0341),
    as the review page says: only those it showed, each told and audited. Anyone appointed
    after it was shown refuses the link, and nothing changes."""
    from iki_server.org.models import TeamRole

    group, team, people = chemistry
    dorothy = User.objects.get(pk=people["dorothy"])
    org_services.set_team_role(team, dorothy, TeamRole.ADMIN, by=admin)
    review = admin_browser.get(f"/admin/sign-in/groups/{group.pk}/?team={team.pk}")
    page = review.content.decode()
    assert "Team Admins (1)" in page and "dorothy@example.com" in page
    assert "Its Team Admin becomes an ordinary member first" in page
    assert "Remove the Team Admin role and link group" in page

    rosalind = User.objects.get(pk=people["rosalind"])
    org_services.add_team_member(team, rosalind, by=admin)
    org_services.set_team_role(team, rosalind, TeamRole.ADMIN, by=admin)
    shown = {"action": "link", "team": str(team.pk), "demote": [str(dorothy.pk)]}
    refused = post(admin_browser, f"/admin/sign-in/groups/{group.pk}/", shown)
    assert refused["Location"] == f"/admin/sign-in/groups/{group.pk}/?team={team.pk}"
    group.refresh_from_db()
    assert group.team is None
    assert set(team.memberships.filter(role=TeamRole.ADMIN).values_list("user", flat=True)) == {
        dorothy.pk,
        rosalind.pk,
    }
    assert "Rosalind became a Team Admin" in admin_browser.get(refused["Location"]).content.decode()

    shown["demote"] = [str(dorothy.pk), str(rosalind.pk)]
    response = post(admin_browser, f"/admin/sign-in/groups/{group.pk}/", shown)
    assert path_of(response) == "/admin/sign-in/"
    assert (
        "Linked Chemistry to Crystallography. It now decides who is on it. "
        "Dorothy and Rosalind are ordinary members now."
    ) in admin_browser.get(response["Location"]).content.decode()
    assert ScimGroup.objects.get(pk=group.pk).team == team
    assert not team.memberships.filter(role=TeamRole.ADMIN).exists()
    revoked = AuditEvent.objects.filter(action="team.admin_revoked", team=team)
    assert set(revoked.values_list("target_id", flat=True)) == {str(dorothy.pk), str(rosalind.pk)}


def test_unlinking_keeps_members_and_hands_the_team_back(
    admin_browser: Browser, chemistry: tuple[ScimGroup, Team, dict[str, str]], admin: User
) -> None:
    group, team, _ = chemistry
    from iki_server.scim import services

    services.link_group(group, team, by=admin)
    response = post(admin_browser, f"/admin/sign-in/groups/{group.pk}/", {"action": "unlink"})
    assert path_of(response) == "/admin/sign-in/"
    assert members(team) == {"rosalind@example.com"}
    org_services.add_team_member(team, admin, by=admin)
    assert AuditEvent.objects.filter(action="scim.group_unlinked").exists()


def test_a_group_can_become_a_new_team(
    admin_browser: Browser, chemistry: tuple[ScimGroup, Team, dict[str, str]]
) -> None:
    group, _, _ = chemistry
    review = admin_browser.get(f"/admin/sign-in/groups/{group.pk}/?team=new")
    assert "Link Chemistry to a new team" in review.content.decode()
    response = post(
        admin_browser, f"/admin/sign-in/groups/{group.pk}/", {"action": "link", "team": "new"}
    )
    assert path_of(response) == "/admin/sign-in/"
    assert (
        "Linked Chemistry to Chemistry. It now decides who is on it."
        in admin_browser.get(response["Location"]).content.decode()
    )
    team = Team.objects.get(name="Chemistry")
    assert members(team) == {"rosalind@example.com"}


def test_several_groups_can_decide_one_team(
    chemistry: tuple[ScimGroup, Team, dict[str, str]], token: str, admin: User
) -> None:
    group, team, people = chemistry
    from iki_server.scim import services

    other = services.create_group("Biology", "", [User.objects.get(pk=people["dorothy"]).pk])
    services.link_group(group, team, by=admin)
    services.link_group(other, team, by=admin)
    assert members(team) == {"rosalind@example.com", "dorothy@example.com"}
    scim(token, "DELETE", f"/Groups/{other.pk}")
    assert members(team) == {"rosalind@example.com"}
    scim(token, "DELETE", f"/Groups/{group.pk}")
    # The last group gone: the team keeps its members and is managed by hand again.
    assert members(team) == {"rosalind@example.com"}
    org_services.add_team_member(team, admin, by=admin)


def test_deprovisioning_removes_someone_from_linked_teams(
    chemistry: tuple[ScimGroup, Team, dict[str, str]], token: str, admin: User
) -> None:
    group, team, people = chemistry
    from iki_server.scim import services

    services.link_group(group, team, by=admin)
    assert scim(token, "DELETE", f"/Users/{people['rosalind']}") == 204
    assert members(team) == set()


# --- People ---------------------------------------------------------------------------


def test_provisioned_people_are_activated_only_by_the_identity_provider(
    admin_browser: Browser, token: str, admin: User
) -> None:
    user_id = provision(token, "rosalind@example.com", "Rosalind Franklin")
    page = admin_browser.get(f"/admin/people/{user_id}/").content.decode()
    assert "over SCIM" in page
    assert "unassign Iki from" in page
    assert 'value="deactivate"' not in page
    with pytest.raises(org_services.Refused, match="managed by your identity provider"):
        org_services.set_active(User.objects.get(pk=user_id), False, by=admin)


def test_an_org_admin_can_sign_anyone_out_everywhere(
    admin_browser: Browser, token: str, admin: User
) -> None:
    user = User.objects.get(pk=provision(token, "rosalind@example.com", "Rosalind"))
    Client().force_login(user)
    Client().force_login(user)
    response = post(admin_browser, f"/admin/people/{user.pk}/", {"action": "end_sessions"})
    assert path_of(response) == f"/admin/people/{user.pk}/"
    assert not UserSession.objects.filter(user=user).exists()
    event = AuditEvent.objects.get(action="user.sessions_revoked", actor=admin)
    assert event.data == {"sessions": 2, "tokens_revoked": 0, "reason": "signed_out_by_admin"}
    assert user.is_active


# --- The settings page --------------------------------------------------------------------


def second_org_admin() -> Browser:
    grace = User.objects.create_user("grace@example.com", "Grace Hopper")
    OrgRoleAssignment.objects.create(user=grace, role=OrgRole.ORG_ADMIN)
    browser = Browser()
    browser.force_login(grace)
    return browser


def approve_on_page(approver: Browser) -> None:
    """The second Org Admin approves the waiting token on Sign-in and provisioning."""
    waiting = tokens.pending().get()
    page = approver.get("/admin/sign-in/").content.decode()
    assert f'aria-label="Approve SCIM token ending in {waiting.hint}"' in page
    post(approver, "/admin/sign-in/", {"action": "approve_token", "token": str(waiting.pk)})
    assert not tokens.pending().exists()


def test_token_rotation_lists_both_credentials_and_shows_each_secret_once(
    admin_browser: Browser,
) -> None:
    page = admin_browser.get("/admin/sign-in/").content.decode()
    assert "Turn on provisioning" in page
    assert "https://testserver/scim/v2/" in page
    created = post(admin_browser, "/admin/sign-in/", {"action": "create_token"})
    assert created.status_code == 200
    first = re.search(r'id="scim-token">([^<]+)<', created.content.decode())
    assert first
    assert created["Cache-Control"].startswith("no-store") or "no-store" in created["Cache-Control"]
    later = admin_browser.get("/admin/sign-in/").content.decode()
    assert first.group(1) not in later
    assert f"…{first.group(1)[-4:]}" in later
    assert scim_status(first.group(1), "GET", "/Users")[0] == 401
    approver = second_org_admin()
    approve_on_page(approver)
    assert scim(first.group(1), "GET", "/Users")["totalResults"] == 0
    replaced = post(admin_browser, "/admin/sign-in/", {"action": "create_token"})
    rotated = replaced.content.decode()
    second = re.search(r'id="scim-token">([^<]+)<', rotated)
    assert second
    assert f"…{first.group(1)[-4:]}" in rotated
    assert f"…{second.group(1)[-4:]}" in rotated
    assert "Last used" in rotated
    approve_on_page(approver)
    # The overlap starts when the replacement works.
    assert "Expires <time" in admin_browser.get("/admin/sign-in/").content.decode()
    assert scim(first.group(1), "GET", "/Users")["totalResults"] == 0
    assert scim(second.group(1), "GET", "/Users")["totalResults"] == 0
    later = admin_browser.get("/admin/sign-in/").content.decode()
    assert first.group(1) not in later and second.group(1) not in later
    post(admin_browser, "/admin/sign-in/", {"action": "create_token"})
    assert tokens.live().count() == 2
    assert tokens.pending().count() == 0  # two live tokens: neither is replaced again yet
    post(admin_browser, "/admin/sign-in/", {"action": "disable"})
    assert not tokens.scim_enabled()
    actions = list(
        AuditEvent.objects.filter(action__startswith="scim.token").values_list("action", flat=True)
    )
    assert sorted(actions) == [
        "scim.token_approved",
        "scim.token_approved",
        "scim.token_created",
        "scim.token_created",
        "scim.token_revoked",
        "scim.token_revoked",
        "scim.token_rotated",
    ]


def test_settings_page_counts_people_not_yet_provisioned(
    admin_browser: Browser, token: str
) -> None:
    provision(token, "rosalind@example.com")
    page = admin_browser.get("/admin/sign-in/").content.decode()
    assert "1 provisioned, 1 active and not provisioned" in page


def test_settings_page_warns_before_the_saml_certificate_expires(
    client: Browser, saml_idp: FakeSamlIdP
) -> None:
    from datetime import timedelta

    from django.utils import timezone

    from iki_server.accounts.models import IdentityProvider

    complete_saml_setup(client, saml_idp, "ada-1", {"email": "ada@example.com"})
    page = client.get("/admin/sign-in/").content.decode()
    assert "SAML 2.0" in page and "expires soon" not in page
    IdentityProvider.objects.update(saml_certificate_expires_at=timezone.now() + timedelta(days=10))
    assert "expires soon" in client.get("/admin/sign-in/").content.decode()


def test_the_nav_shows_sign_in_settings_to_org_admins(admin_browser: Browser) -> None:
    # The sidebar's Admin opens the admin area (ADR 0176), whose own sidebar lists them.
    assert 'href="/admin/"' in admin_browser.get("/account/notifications/").content.decode()
    assert 'href="/admin/sign-in/"' in admin_browser.get("/admin/email/").content.decode()


# --- Who someone is at the provider ----------------------------------------------------

PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


def scim_status(token: str, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    response = Client().generic(
        method,
        "/scim/v2" + path,
        json.dumps(body) if body is not None else "",
        content_type="application/scim+json",
        secure=True,
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    return response.status_code, json.loads(response.content) if response.content else None


def second_token(admin: User) -> str:
    """Another live token, beside the provider's, as a rotation makes."""
    second = User.objects.create_user("grace@example.com", "Grace Hopper")
    secret = tokens.create(by=admin)
    tokens.approve(tokens.pending().get().pk, by=second)
    return secret


def test_until_someone_signs_in_only_the_token_that_provisioned_them_changes_who_they_are(
    token: str, admin: User, fake_idp: FakeIdP
) -> None:
    rosalind = provision(token, "rosalind@example.com", "Rosalind Franklin", externalId="00u-r")
    other = second_token(admin)
    for change in ({"externalId": "ada-alt"}, {"userName": "alt@example.com"}):
        status, body = scim_status(
            other,
            "PATCH",
            f"/Users/{rosalind}",
            {"schemas": [PATCH], "Operations": [{"op": "replace", "value": change}]},
        )
        assert status == 403, body
        assert "provisioned with another SCIM token" in body["detail"]
    status, body = scim_status(
        other,
        "PUT",
        f"/Users/{rosalind}",
        {"userName": "rosalind@example.com", "emails": [{"value": "alt@example.com"}]},
    )
    assert status == 403, body
    # Deprovisioning and provisioning again doesn't hand the account to the other token.
    assert scim_status(other, "DELETE", f"/Users/{rosalind}")[0] == 204
    status, body = scim_status(
        other,
        "POST",
        "/Users",
        {"userName": "rosalind@example.com", "externalId": "ada-alt"},
    )
    assert status == 403, body
    # Nobody signing in as the other identity becomes her.
    response = sign_in(Browser(), fake_idp, {"sub": "ada-alt", "email": "alt@example.com"})
    refused(response, "haven’t been given access yet")
    assert not SocialAccount.objects.filter(uid="ada-alt").exists()
    # The token that provisioned her still says who she is.
    status, body = scim_status(
        token, "POST", "/Users", {"userName": "rosalind@example.com", "externalId": "00u-r2"}
    )
    assert status == 201, body
    assert User.objects.get(pk=rosalind).scim_external_id == "00u-r2"


def test_once_someone_has_signed_in_any_live_token_keeps_their_profile(
    token: str, admin: User, fake_idp: FakeIdP
) -> None:
    rosalind = provision(token, "rosalind@example.com", "Rosalind Franklin", externalId="r-1")
    assert path_of(sign_in(Browser(), fake_idp, ROSALIND)) == "/"
    other = second_token(admin)
    status, body = scim_status(
        other,
        "PATCH",
        f"/Users/{rosalind}",
        {"schemas": [PATCH], "Operations": [{"op": "replace", "value": {"userName": "rf"}}]},
    )
    assert status == 200, body
    assert body["userName"] == "rf"

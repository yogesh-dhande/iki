"""The SCIM 2.0 API, driven with the requests Microsoft Entra ID and Okta send."""

import json
import re
from datetime import timedelta
from typing import Any

import pytest
from browser import Browser
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from live_scim import live_token
from org_world import build_world, post

from iki_server.accounts.models import IdentityProvider, User, UserSession
from iki_server.audit.models import AuditEvent, Via
from iki_server.org.models import OrgRole, OrgRoleAssignment
from iki_server.org.services import Refused
from iki_server.scim import tokens
from iki_server.scim.models import ScimGroup, ScimToken

pytestmark = pytest.mark.django_db

BASE = "/scim/v2"
USER = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


class Result:
    """A SCIM response: status, headers and the parsed JSON body."""

    def __init__(self, response: Any) -> None:
        self.status_code: int = response.status_code
        self.headers = response.headers
        self.json_body: Any = json.loads(response.content) if response.content else None

    def __getitem__(self, header: str) -> str:
        return str(self.headers[header])


class Scim:
    """An identity provider calling Iki's SCIM API."""

    def __init__(self, token: str) -> None:
        self.client = Client()
        self.token = token

    def call(self, method: str, path: str, body: Any = None, token: str | None = None) -> Result:
        response = self.client.generic(
            method,
            BASE + path,
            json.dumps(body) if body is not None else "",
            content_type="application/scim+json",
            secure=True,
            HTTP_AUTHORIZATION=f"Bearer {token or self.token}",
        )
        return Result(response)

    def get(self, path: str) -> Result:
        return self.call("GET", path)

    def post(self, path: str, body: Any) -> Result:
        return self.call("POST", path, body)

    def patch(self, path: str, *operations: dict[str, Any]) -> Result:
        return self.call("PATCH", path, {"schemas": [PATCH], "Operations": list(operations)})


@pytest.fixture
def admin() -> User:
    return User.objects.create_user("admin@example.com", "Org Admin")


def enabled_provider() -> IdentityProvider:
    """The identity provider that provisions people and that they sign in with."""
    return IdentityProvider.objects.create(
        display_name="Okta",
        issuer="https://example.okta.com",
        authorization_endpoint="https://example.okta.com/oauth2/v1/authorize",
        is_enabled=True,
    )


@pytest.fixture
def okta() -> IdentityProvider:
    return enabled_provider()


@pytest.fixture
def scim(admin: User, okta: IdentityProvider) -> Scim:
    return Scim(live_token(admin))


def okta_user(user_name: str = "ada@example.com", **extra: Any) -> dict[str, Any]:
    return {
        "schemas": [USER],
        "userName": user_name,
        "name": {"givenName": "Ada", "familyName": "Lovelace"},
        "emails": [{"primary": True, "value": user_name, "type": "work"}],
        "displayName": "Ada Lovelace",
        "externalId": "00u1okta",
        "active": True,
        **extra,
    }


def entra_user(upn: str = "rosalind@example.com") -> dict[str, Any]:
    return {
        "schemas": [USER, "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"],
        "externalId": "entra-object-id",
        "userName": upn,
        "active": True,
        "displayName": "Rosalind Franklin",
        "emails": [{"primary": True, "type": "work", "value": upn}],
        "name": {
            "formatted": "Rosalind Franklin",
            "familyName": "Franklin",
            "givenName": "Rosalind",
        },
        "title": "Crystallographer",
        "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User": {"department": "Chemistry"},
    }


# --- Authentication ---------------------------------------------------------------


def test_each_live_token_can_authenticate_until_revoked(scim: Scim, admin: User) -> None:
    for token in ("", "iki_scim_wrong", "not-even-ours"):
        response = scim.call("GET", "/Users", token=token or " ")
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == 'Bearer realm="iki-scim"'
        assert response.json_body["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"]
    old = scim.token
    replacement = tokens.create(by=admin)
    assert scim.call("GET", "/Users", token=replacement).status_code == 401
    approve(admin)
    assert scim.call("GET", "/Users", token=old).status_code == 200
    assert scim.call("GET", "/Users", token=replacement).status_code == 200
    retiring = tokens.live().get(expires_at__isnull=False)
    tokens.revoke(retiring.pk, by=admin)
    assert scim.call("GET", "/Users", token=old).status_code == 401
    assert scim.call("GET", "/Users", token=replacement).status_code == 200
    assert tokens.scim_enabled()


def test_a_retiring_token_expires_at_the_chosen_time(
    scim: Scim, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: start)
    replacement = tokens.create(by=admin, overlap_hours=3)
    monkeypatch.setattr(timezone, "now", lambda: start + timedelta(hours=1))
    approve(admin)
    # The overlap counts from the approval, when the replacement starts working.
    retiring = tokens.live().get(expires_at__isnull=False)
    assert retiring.expires_at == start + timedelta(hours=4)
    monkeypatch.setattr(timezone, "now", lambda: start + timedelta(hours=4))
    assert scim.call("GET", "/Users").status_code == 401
    assert scim.call("GET", "/Users", token=replacement).status_code == 200
    assert tokens.scim_enabled()


def approve(admin: User) -> ScimToken:
    """The waiting token, approved by a second Org Admin."""
    second = User.objects.filter(email="grace@example.com").first() or User.objects.create_user(
        "grace@example.com", "Grace Hopper"
    )
    return tokens.approve(tokens.pending().get().pk, by=second)


def test_a_token_works_once_another_org_admin_approves_it(admin: User) -> None:
    secret = tokens.create(by=admin)
    assert scim_call(secret) == 401
    assert not tokens.scim_enabled()
    with pytest.raises(Refused, match="Another Org Admin approves it"):
        tokens.approve(tokens.pending().get().pk, by=admin)
    assert scim_call(secret) == 401
    with pytest.raises(Refused, match="waiting for approval"):
        tokens.create(by=admin)
    approved = approve(admin)
    assert approved.approved_by is not None and approved.approved_by != admin
    assert scim_call(secret) == 200
    assert tokens.scim_enabled()
    event = AuditEvent.objects.get(action="scim.token_approved")
    assert event.actor_id == approved.approved_by_id


def test_a_waiting_token_can_be_revoked(admin: User) -> None:
    secret = tokens.create(by=admin)
    assert tokens.revoke(tokens.pending().get().pk, by=admin)
    assert not tokens.pending().exists()
    assert scim_call(secret) == 401


def scim_call(token: str) -> int:
    return Scim(token).get("/Users").status_code


def test_only_a_hash_of_the_token_is_stored(scim: Scim) -> None:
    record = tokens.live().get()
    assert scim.token not in record.token_hash
    assert record.hint == scim.token[-4:]


def test_requests_without_a_valid_token_are_rate_limited(scim: Scim) -> None:
    statuses = [scim.call("GET", "/Users", token="iki_scim_x").status_code for _ in range(31)]
    assert statuses[:30] == [401] * 30
    assert statuses[30] == 429
    assert scim.get("/Users").status_code == 200  # the real IdP isn't affected


def test_token_use_is_recorded(scim: Scim) -> None:
    scim.get("/Users")
    record = tokens.live().get()
    assert record.last_used_at is not None


def test_discovery_endpoints(scim: Scim) -> None:
    config = scim.get("/ServiceProviderConfig").json_body
    assert config["patch"]["supported"] is True
    assert config["bulk"]["supported"] is False
    assert config["authenticationSchemes"][0]["type"] == "oauthbearertoken"
    assert {r["id"] for r in scim.get("/ResourceTypes").json_body["Resources"]} == {"User", "Group"}
    assert {s["id"] for s in scim.get("/Schemas").json_body["Resources"]} == {USER, GROUP}


def test_unknown_paths_and_methods_answer_in_scim_shape(scim: Scim) -> None:
    missing = scim.get("/Users/not-a-uuid")
    assert missing.status_code == 404
    assert missing.json_body["status"] == "404"
    assert scim.get("/Users/0190f7b6-7a1e-7000-8000-000000000000").status_code == 404
    assert scim.call("DELETE", "/Users").status_code == 405
    bad = scim.client.post(
        BASE + "/Users",
        "{not json",
        content_type="application/scim+json",
        secure=True,
        HTTP_AUTHORIZATION=f"Bearer {scim.token}",
    )
    assert bad.status_code == 400
    assert json.loads(bad.content)["scimType"] == "invalidSyntax"


# --- Users -------------------------------------------------------------------------


def test_okta_creates_a_person(scim: Scim) -> None:
    response = scim.post("/Users", okta_user())
    assert response.status_code == 201, response.json_body
    body = response.json_body
    user = User.objects.get(email="ada@example.com")
    assert body["id"] == str(user.pk)
    assert response["Location"] == f"https://testserver{BASE}/Users/{user.pk}"
    assert body["userName"] == "ada@example.com"
    assert body["externalId"] == "00u1okta"
    assert body["active"] is True
    assert body["emails"] == [{"value": "ada@example.com", "type": "work", "primary": True}]
    assert body["groups"] == []
    assert user.name == "Ada Lovelace"
    assert user.is_provisioned
    assert not user.has_usable_password()
    event = AuditEvent.objects.get(action="user.provisioned")
    assert event.via == Via.SCIM
    assert event.actor is None
    assert event.actor_label == f"SCIM token …{scim.token[-4:]}"
    assert event.data == {"adopted": False, "external_id": "00u1okta"}


def test_entra_creates_a_person_and_extra_attributes_are_ignored(scim: Scim) -> None:
    response = scim.post("/Users", entra_user())
    assert response.status_code == 201, response.json_body
    user = User.objects.get(email="rosalind@example.com")
    assert user.name == "Rosalind Franklin"
    assert user.scim_external_id == "entra-object-id"


def test_a_person_needs_a_user_name_and_an_email(scim: Scim) -> None:
    assert scim.post("/Users", {"schemas": [USER]}).status_code == 400
    response = scim.post("/Users", {"schemas": [USER], "userName": "ada"})
    assert response.status_code == 400
    assert response.json_body["scimType"] == "invalidValue"


def test_provisioning_someone_twice_conflicts(scim: Scim) -> None:
    scim.post("/Users", okta_user())
    response = scim.post("/Users", okta_user())
    assert response.status_code == 409
    assert response.json_body["scimType"] == "uniqueness"


def test_provisioning_takes_over_an_account_whose_address_the_provider_verified(
    scim: Scim, okta: IdentityProvider
) -> None:
    existing = User.objects.create_user("ADA@example.com", "Ada", email_verified_by=okta)
    response = scim.post("/Users", okta_user())
    assert response.status_code == 201
    assert response.json_body["id"] == str(existing.pk)
    existing.refresh_from_db()
    assert existing.is_provisioned
    assert AuditEvent.objects.get(action="user.provisioned").data["adopted"] is True


def test_provisioning_takes_over_no_account_whose_address_nobody_verified(scim: Scim) -> None:
    existing = User.objects.create_user("ADA@example.com", "Ada")
    response = scim.post("/Users", okta_user())
    assert response.status_code == 409
    assert response.json_body["scimType"] == "uniqueness"
    existing.refresh_from_db()
    assert not existing.is_provisioned
    assert AuditEvent.objects.get(action="user.provisioning_refused").data == {
        "reason": "not_vouched",
        "external_id": "00u1okta",
    }


def test_people_are_found_by_user_name_external_id_and_email(scim: Scim) -> None:
    scim.post("/Users", okta_user())
    scim.post("/Users", entra_user())
    User.objects.create_user("unprovisioned@example.com")
    for query in (
        'userName eq "ADA@example.com"',
        'externalId eq "00u1okta"',
        'emails[type eq "work"].value eq "ada@example.com"',
        'emails.value eq "ada@example.com"',
        'userName eq "ada@example.com" and externalId eq "00u1okta"',
    ):
        found = scim.call("GET", f"/Users?filter={query}").json_body
        assert found["totalResults"] == 1, query
        assert found["Resources"][0]["userName"] == "ada@example.com"
    everyone = scim.get("/Users").json_body
    assert everyone["totalResults"] == 2  # only provisioned people are visible over SCIM
    assert scim.get('/Users?filter=userName eq "nobody@example.com"').json_body["totalResults"] == 0
    bad = scim.get('/Users?filter=title sw "Dr"')
    assert bad.status_code == 400
    assert bad.json_body["scimType"] == "invalidFilter"


def test_listing_people_is_paginated(scim: Scim) -> None:
    for n in range(5):
        scim.post("/Users", okta_user(f"p{n}@example.com", externalId=f"x{n}"))
    page = scim.get("/Users?startIndex=2&count=2").json_body
    assert (page["totalResults"], page["startIndex"], page["itemsPerPage"]) == (5, 2, 2)
    assert [r["userName"] for r in page["Resources"]] == ["p1@example.com", "p2@example.com"]
    assert scim.get("/Users?count=abc").status_code == 400


def test_entra_deactivates_with_a_string_boolean_and_sessions_end(scim: Scim) -> None:
    user_id = scim.post("/Users", entra_user()).json_body["id"]
    user = User.objects.get(pk=user_id)
    Client().force_login(user)
    assert UserSession.objects.filter(user=user).exists()
    response = scim.patch(
        f"/Users/{user_id}", {"op": "Replace", "path": "active", "value": "False"}
    )
    assert response.status_code == 200
    assert response.json_body["active"] is False
    user.refresh_from_db()
    assert not user.is_active
    assert not UserSession.objects.filter(user=user).exists()
    event = AuditEvent.objects.get(action="user.deactivated")
    assert (event.via, event.target_id) == (Via.SCIM, user_id)
    scim.patch(f"/Users/{user_id}", {"op": "Replace", "path": "active", "value": "True"})
    user.refresh_from_db()
    assert user.is_active


def test_okta_deactivates_with_a_value_object(scim: Scim) -> None:
    user_id = scim.post("/Users", okta_user()).json_body["id"]
    scim.patch(f"/Users/{user_id}", {"op": "replace", "value": {"active": False}})
    assert not User.objects.get(pk=user_id).is_active


def test_profile_changes_follow_the_identity_provider(scim: Scim) -> None:
    user_id = scim.post("/Users", entra_user()).json_body["id"]
    response = scim.patch(
        f"/Users/{user_id}",
        {"op": "Replace", "path": "name.familyName", "value": "Franklin-Klug"},
        {"op": "Replace", "path": "displayName", "value": ""},
        {"op": "Replace", "path": 'emails[type eq "work"].value', "value": "rf@example.com"},
        {"op": "Add", "path": "title", "value": "ignored"},
        {"op": "Replace", "value": {"name.givenName": "Ros", "externalId": "new-id"}},
    )
    assert response.status_code == 200, response.json_body
    user = User.objects.get(pk=user_id)
    assert (user.email, user.name, user.scim_external_id) == (
        "rf@example.com",
        "Ros Franklin-Klug",
        "new-id",
    )
    changed = AuditEvent.objects.get(action="user.updated")
    assert changed.data["email"] == ["rosalind@example.com", "rf@example.com"]


def test_put_replaces_a_person(scim: Scim) -> None:
    user_id = scim.post("/Users", okta_user()).json_body["id"]
    body = okta_user(
        name={"givenName": "Augusta", "familyName": "King"}, displayName="", active=False
    )
    response = scim.call("PUT", f"/Users/{user_id}", body)
    assert response.status_code == 200
    user = User.objects.get(pk=user_id)
    assert (user.name, user.is_active) == ("Augusta King", False)


def test_changing_to_someone_elses_email_conflicts(scim: Scim) -> None:
    scim.post("/Users", okta_user())
    other = scim.post("/Users", entra_user()).json_body["id"]
    response = scim.patch(
        f"/Users/{other}", {"op": "replace", "path": "userName", "value": "ada@example.com"}
    )
    assert response.status_code == 409


def test_delete_deactivates_and_keeps_the_account(scim: Scim) -> None:
    user_id = scim.post("/Users", okta_user()).json_body["id"]
    assert scim.call("DELETE", f"/Users/{user_id}").status_code == 204
    user = User.objects.get(pk=user_id)
    assert not user.is_active
    assert not user.is_provisioned
    assert scim.get(f"/Users/{user_id}").status_code == 404
    assert AuditEvent.objects.filter(action="user.deprovisioned", target_id=user_id).exists()
    # Provisioning them again takes the same account back over.
    again = scim.post("/Users", okta_user())
    assert again.status_code == 201
    assert again.json_body["id"] == user_id
    assert again.json_body["active"] is True


# --- Groups ------------------------------------------------------------------------


def _people(scim: Scim, *names: str) -> list[str]:
    return [
        scim.post("/Users", okta_user(f"{n}@example.com", externalId=n)).json_body["id"]
        for n in names
    ]


def _member_ids(scim: Scim, group_id: str) -> set[str]:
    return {m["value"] for m in scim.get(f"/Groups/{group_id}").json_body["members"]}


def test_groups_are_created_with_members(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    response = scim.post(
        "/Groups",
        {
            "schemas": [GROUP],
            "displayName": "Chemistry",
            "externalId": "g1",
            "members": [{"value": ada}],
        },
    )
    assert response.status_code == 201, response.json_body
    body = response.json_body
    assert body["displayName"] == "Chemistry"
    assert [m["value"] for m in body["members"]] == [ada]
    assert response["Location"].endswith(f"/Groups/{body['id']}")
    assert scim.post("/Groups", {"displayName": "chemistry"}).status_code == 409
    listed = scim.get(f"/Users/{ada}").json_body["groups"]
    assert [g["display"] for g in listed] == ["Chemistry"]
    assert grace not in _member_ids(scim, body["id"])


def test_groups_are_found_by_display_name_even_with_and_in_it(scim: Scim) -> None:
    scim.post("/Groups", {"displayName": "Research and Development"})
    scim.post("/Groups", {"displayName": "Chemistry"})
    found = scim.get(
        '/Groups?filter=displayName eq "Research and Development"&excludedAttributes=members'
    ).json_body
    assert found["totalResults"] == 1
    assert "members" not in found["Resources"][0]


def test_okta_changes_members_by_path(scim: Scim) -> None:
    ada, grace, alan = _people(scim, "ada", "grace", "alan")
    group_id = scim.post(
        "/Groups", {"displayName": "Chemistry", "members": [{"value": ada}]}
    ).json_body["id"]
    response = scim.patch(
        f"/Groups/{group_id}",
        {"op": "add", "path": "members", "value": [{"value": grace}, {"value": alan}]},
    )
    assert response.status_code == 204
    assert _member_ids(scim, group_id) == {ada, grace, alan}
    scim.patch(f"/Groups/{group_id}", {"op": "remove", "path": f'members[value eq "{grace}"]'})
    assert _member_ids(scim, group_id) == {ada, alan}
    scim.patch(
        f"/Groups/{group_id}", {"op": "replace", "value": {"id": group_id, "displayName": "Chem"}}
    )
    assert ScimGroup.objects.get(pk=group_id).display_name == "Chem"
    event = AuditEvent.objects.filter(action="scim.group_updated").order_by("occurred_at").first()
    assert event is not None
    assert event.data["added"] == ["alan@example.com", "grace@example.com"]


def test_entra_removes_members_with_a_value_list_and_replaces_them(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    group_id = scim.post(
        "/Groups", {"displayName": "Chemistry", "members": [{"value": ada}, {"value": grace}]}
    ).json_body["id"]
    scim.patch(
        f"/Groups/{group_id}", {"op": "Remove", "path": "members", "value": [{"value": ada}]}
    )
    assert _member_ids(scim, group_id) == {grace}
    scim.patch(
        f"/Groups/{group_id}", {"op": "Replace", "path": "members", "value": [{"value": ada}]}
    )
    assert _member_ids(scim, group_id) == {ada}
    scim.patch(f"/Groups/{group_id}", {"op": "Remove", "path": "members"})
    assert _member_ids(scim, group_id) == set()


def test_unknown_members_are_ignored(scim: Scim) -> None:
    group_id = scim.post(
        "/Groups",
        {
            "displayName": "Chemistry",
            "members": [{"value": "0190f7b6-7a1e-7000-8000-000000000000"}, {"value": "x"}],
        },
    ).json_body["id"]
    assert _member_ids(scim, group_id) == set()


def test_put_replaces_a_group_and_delete_removes_it(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    group_id = scim.post(
        "/Groups", {"displayName": "Chemistry", "members": [{"value": ada}]}
    ).json_body["id"]
    response = scim.call(
        "PUT", f"/Groups/{group_id}", {"displayName": "Biology", "members": [{"value": grace}]}
    )
    assert response.status_code == 200
    assert response.json_body["displayName"] == "Biology"
    assert _member_ids(scim, group_id) == {grace}
    assert scim.call("DELETE", f"/Groups/{group_id}").status_code == 204
    assert scim.get(f"/Groups/{group_id}").status_code == 404
    assert AuditEvent.objects.filter(action="scim.group_deleted").exists()


def test_renaming_into_another_groups_name_conflicts(scim: Scim) -> None:
    scim.post("/Groups", {"displayName": "Chemistry"})
    group_id = scim.post("/Groups", {"displayName": "Biology"}).json_body["id"]
    response = scim.patch(
        f"/Groups/{group_id}", {"op": "replace", "path": "displayName", "value": "Chemistry"}
    )
    assert response.status_code == 409


# --- PATCH operations apply in order (RFC 7644 §3.5.2) -------------------------------


def _group(scim: Scim, *member_ids: str) -> str:
    body = {"displayName": "Chemistry", "members": [{"value": m} for m in member_ids]}
    return str(scim.post("/Groups", body).json_body["id"])


def test_a_member_added_then_removed_in_one_patch_isnt_a_member(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    group_id = _group(scim, ada)
    response = scim.patch(
        f"/Groups/{group_id}",
        {"op": "add", "path": "members", "value": [{"value": grace}]},
        {"op": "remove", "path": f'members[value eq "{grace}"]'},
    )
    assert response.status_code == 204
    assert _member_ids(scim, group_id) == {ada}
    # Nothing changed in the end, so nothing is recorded as changed.
    assert not AuditEvent.objects.filter(action="scim.group_updated").exists()


def test_a_member_removed_then_added_in_one_patch_stays(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    group_id = _group(scim, ada, grace)
    scim.patch(
        f"/Groups/{group_id}",
        {"op": "Remove", "path": "members", "value": [{"value": grace}]},
        {"op": "Add", "path": "members", "value": [{"value": grace}]},
    )
    assert _member_ids(scim, group_id) == {ada, grace}


def test_a_replace_decides_the_members_whatever_came_before_it(scim: Scim) -> None:
    ada, grace, alan = _people(scim, "ada", "grace", "alan")
    group_id = _group(scim, grace)
    scim.patch(
        f"/Groups/{group_id}",
        {"op": "add", "path": "members", "value": [{"value": alan}]},
        {"op": "replace", "path": "members", "value": [{"value": ada}]},
    )
    assert _member_ids(scim, group_id) == {ada}
    scim.patch(
        f"/Groups/{group_id}",
        {"op": "replace", "path": "members", "value": [{"value": grace}]},
        {"op": "add", "path": "members", "value": [{"value": alan}]},
    )
    assert _member_ids(scim, group_id) == {grace, alan}
    last = AuditEvent.objects.filter(action="scim.group_updated").order_by("occurred_at").last()
    assert last is not None
    assert (last.data["added"], last.data["removed"]) == (
        ["alan@example.com", "grace@example.com"],
        ["ada@example.com"],
    )


def test_a_clear_then_an_add_leaves_only_the_added(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    group_id = _group(scim, ada)
    scim.patch(
        f"/Groups/{group_id}",
        {"op": "remove", "path": "members"},
        {"op": "add", "path": "members", "value": [{"value": grace}]},
    )
    assert _member_ids(scim, group_id) == {grace}


# --- A selector that can't match is refused, never read as "everyone" -----------------


@pytest.mark.parametrize(
    ("operation", "scim_type"),
    [
        ({"op": "remove", "path": 'members[value eq "00u1okta"]'}, "noTarget"),
        ({"op": "remove", "path": "members", "value": [{"value": "nope"}]}, "noTarget"),
        ({"op": "remove", "path": "members", "value": [{"display": "ada"}]}, "noTarget"),
        ({"op": "remove", "path": 'members[type eq "direct"]'}, "invalidFilter"),
        ({"op": "remove", "path": 'members[display eq "ada@example.com"]'}, "invalidFilter"),
        ({"op": "remove", "path": 'members[value ne "x"]'}, "invalidFilter"),
        ({"op": "add", "path": 'members[value eq "x"]', "value": []}, "invalidPath"),
    ],
    ids=[
        "not-an-id",
        "value-not-an-id",
        "value-without-id",
        "type-filter",
        "display-filter",
        "other-operator",
        "filtered-add",
    ],
)
def test_a_member_selector_that_cant_match_is_refused_and_changes_nothing(
    scim: Scim, operation: dict[str, Any], scim_type: str
) -> None:
    ada, grace, alan = _people(scim, "ada", "grace", "alan")
    group_id = _group(scim, ada, grace)
    response = scim.patch(
        f"/Groups/{group_id}",
        {"op": "add", "path": "members", "value": [{"value": alan}]},
        operation,
    )
    assert response.status_code == 400, response.json_body
    assert response.json_body["scimType"] == scim_type
    # The PATCH is refused whole: the earlier operation didn't happen either.
    assert _member_ids(scim, group_id) == {ada, grace}


def test_removing_someone_who_isnt_a_member_changes_nothing(scim: Scim) -> None:
    (ada,) = _people(scim, "ada")
    group_id = _group(scim, ada)
    unknown = "0190f7b6-7a1e-7000-8000-000000000000"
    response = scim.patch(
        f"/Groups/{group_id}", {"op": "remove", "path": f'members[value eq "{unknown}"]'}
    )
    assert response.status_code == 204
    assert _member_ids(scim, group_id) == {ada}


# --- Every change to a person is audited ----------------------------------------------


def test_a_change_to_a_name_part_is_audited_even_when_the_display_name_stays(
    scim: Scim,
) -> None:
    user_id = scim.post("/Users", okta_user()).json_body["id"]
    change = {"op": "replace", "path": "name.givenName", "value": "Augusta"}
    response = scim.patch(f"/Users/{user_id}", change)
    assert response.status_code == 200
    assert response.json_body["displayName"] == "Ada Lovelace"
    assert response.json_body["name"]["givenName"] == "Augusta"
    event = AuditEvent.objects.get(action="user.updated")
    assert (event.via, event.target_id) == (Via.SCIM, user_id)
    before, after = event.data["scim_name"]
    assert (before["givenName"], after["givenName"]) == ("Ada", "Augusta")
    assert "name" not in event.data  # the displayed name didn't change
    # The same change again changes nothing, and records nothing.
    scim.patch(f"/Users/{user_id}", change)
    assert AuditEvent.objects.filter(action="user.updated").count() == 1


# --- Listing costs the same few queries however long the page --------------------------


def _queries(scim: Scim, path: str) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = scim.get(path)
    assert response.status_code == 200
    return len(queries)


def test_listing_people_takes_the_same_queries_for_one_or_many(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    scim.post("/Groups", {"displayName": "Chemistry", "members": [{"value": ada}]})
    scim.post("/Groups", {"displayName": "Biology", "members": [{"value": ada}, {"value": grace}]})
    _queries(scim, "/Users")  # the token's last use is recorded at most once a minute
    one = _queries(scim, "/Users?count=1")
    _people(scim, *(f"p{n}" for n in range(20)))
    many = scim.get("/Users?count=200").json_body
    assert many["itemsPerPage"] == 22
    first = next(r for r in many["Resources"] if r["id"] == ada)
    assert [g["display"] for g in first["groups"]] == ["Biology", "Chemistry"]
    assert _queries(scim, "/Users?count=200") == one


def test_listing_groups_takes_the_same_queries_for_one_or_many(scim: Scim) -> None:
    ada, grace = _people(scim, "ada", "grace")
    scim.post("/Groups", {"displayName": "G0", "members": [{"value": ada}]})
    _queries(scim, "/Groups")
    one = _queries(scim, "/Groups?count=1")
    lean = _queries(scim, "/Groups?count=1&excludedAttributes=members")
    for n in range(1, 20):
        scim.post(
            "/Groups", {"displayName": f"G{n}", "members": [{"value": ada}, {"value": grace}]}
        )
    listed = scim.get("/Groups?count=200").json_body["Resources"]
    assert len(listed) == 20
    assert [m["display"] for m in listed[1]["members"]] == ["ada@example.com", "grace@example.com"]
    assert _queries(scim, "/Groups?count=200") == one
    assert _queries(scim, "/Groups?count=200&excludedAttributes=members") == lean < one


def test_the_sign_in_page_offers_a_tokens_approval_only_to_another_org_admin() -> None:
    world = build_world()
    maker = world.browser("org_admin")
    made = post(maker, "/admin/sign-in/", {"action": "create_token"}).content.decode()
    secret = re.search(r'id="scim-token">([^<]+)<', made)
    assert secret is not None
    assert "It works once another Org Admin approves it on this page." in made
    shown = maker.get("/admin/sign-in/").content.decode()
    assert "Waiting for approval" in shown
    assert 'value="approve_token"' not in shown
    assert "Another Org Admin approves it." in shown
    assert scim_call(secret.group(1)) == 401
    second = User.objects.create_user("grace@example.com", "Grace Hopper")
    OrgRoleAssignment.objects.create(user=second, role=OrgRole.ORG_ADMIN)
    other = Browser()
    other.force_login(second)
    page = other.get("/admin/sign-in/").content.decode()
    assert 'value="approve_token"' in page
    waiting = tokens.pending().get()
    post(maker, "/admin/sign-in/", {"action": "approve_token", "token": str(waiting.pk)})
    assert tokens.pending().exists()
    post(other, "/admin/sign-in/", {"action": "approve_token", "token": str(waiting.pk)})
    assert not tokens.pending().exists()
    assert scim_call(secret.group(1)) == 200
    assert "approved by Grace Hopper" in maker.get("/admin/sign-in/").content.decode()

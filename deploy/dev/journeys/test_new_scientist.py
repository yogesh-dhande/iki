"""Bring a new scientist into the lab: provisioned, given a project, and doing their work.

Dana joins the lab. The identity team creates her account at the identity provider
(Keycloak, through its admin API, as its admin does). Bob, the Org Admin, connects the
provider's provisioning (SCIM) under Admin → Sign-in and provisioning, Alice, a second
Org Admin, approves its token, and the provider pushes Dana to Iki with her provider user
ID. Bob adds her to the project she'll work in
as an Editor. Dana signs in for the first time through Keycloak, which finds the account
provisioned for her, opens the project and records her first DNA sequence: the M13/pUC
multiple cloning site she'll clone into. Bob sees her first sign-in on her page.

Provisioning is left as it was found: turned off again if it was off; rotated, not turned
off, if it was on (other systems may hold its token). Dana's Keycloak account is deleted at
the end; her Iki account stays, as a person's records do.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k new_scientist
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import requests
from deploy.dev import sso
from deploy.dev.journeys.lab import (
    IKI,
    Lab,
    SignIn,
    hrid_of,
    new_record,
    password,
    stamp,
    step,
    toast,
)
from playwright.sync_api import Page, expect

KEYCLOAK = sso.ISSUER.removesuffix("/realms/iki")
#: pUC19's multiple cloning site (L09137.2, 396-454): EcoRI to HindIII.
MCS = "GAATTCGAGCTCGGTACCCGGGGATCCTCTAGAGTCGACCTGCAGGCATGCAAGCTT"


def keycloak_admin() -> dict[str, str]:
    """The identity provider's admin, signed in to its admin API."""
    token = requests.post(
        f"{KEYCLOAK}/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": sso.secret("keycloak-dev", "KC_BOOTSTRAP_ADMIN_USERNAME"),
            "password": sso.secret("keycloak-dev", "KC_BOOTSTRAP_ADMIN_PASSWORD"),
        },
        allow_redirects=False,
        timeout=30,
    )
    assert token.status_code == 200, token.text[:300]
    return {"Authorization": f"Bearer {token.json()['access_token']}"}


@pytest.fixture
def newcomer() -> Iterator[dict[str, Any]]:
    """Dana's account at the identity provider, with the dev users' password, deleted after."""
    tag = stamp()
    person = {
        "username": f"dana-{tag}",
        "email": f"dana.{tag}@iki.test",
        "firstName": "Dana",
        "lastName": "Okafor",
    }
    made = requests.post(
        f"{KEYCLOAK}/admin/realms/iki/users",
        json={
            **person,
            "enabled": True,
            "emailVerified": True,
            "credentials": [{"type": "password", "value": password(), "temporary": False}],
        },
        headers=keycloak_admin(),
        allow_redirects=False,
        timeout=30,
    )
    assert made.status_code == 201, made.text[:300]
    person["id"] = made.headers["Location"].rsplit("/", 1)[1]
    yield person
    requests.delete(
        f"{KEYCLOAK}/admin/realms/iki/users/{person['id']}",
        headers=keycloak_admin(),
        allow_redirects=False,
        timeout=30,
    )


def scim_token(page: Page) -> tuple[str, bool]:
    """On Sign-in and provisioning, a new SCIM token for the identity provider, as bob
    makes one; and whether provisioning was on before."""
    section = page.locator("section", has=page.get_by_role("heading", name="SCIM provisioning"))
    status = section.locator("dt", has_text=re.compile(r"^Status$")).locator(
        "xpath=following-sibling::dd[1]"
    )
    was_on = status.inner_text().strip() == "On"
    rotate = section.get_by_role("button", name="Rotate token")
    if was_on and rotate.count():
        section.get_by_label("Previous token expires in (hours)").fill("1")
        rotate.click()
    else:
        if was_on:
            # Two tokens live (one being replaced): start again from one.
            section.get_by_role("button", name="Turn off provisioning").click()
            page.get_by_text("Provisioning is off.").wait_for()
        page.get_by_role("button", name="Turn on provisioning").click()
    page.get_by_text("Copy this token now.").wait_for()
    return page.locator("#scim-token").inner_text().strip(), was_on


@contextmanager
def org_admin_meanwhile(lab: Lab, username: str) -> Iterator[None]:
    """That person is an Org Admin meanwhile, as Bob makes them under Admin → People."""
    me = sso.api_call(lab.api(username), "GET", "/me").json()
    path = f"/users/{me['id']}/org-roles"
    granted = sso.api_call(lab.admin, "PUT", path, {"roles": [*me["org_roles"], "org_admin"]})
    assert granted.status_code == 200, granted.text[:300]
    try:
        yield
    finally:
        sso.api_call(lab.admin, "PUT", path, {"roles": me["org_roles"]}).raise_for_status()


def test_provision_a_new_scientist_who_records_her_first_sequence(
    lab: Lab, sign_in: SignIn, newcomer: dict[str, Any]
) -> None:
    project = lab.project("Cloning")
    email = newcomer["email"]
    bob = sign_in("bob", project)

    with step("Bob turns on provisioning from Keycloak, and gives it a token"):
        page = bob.open("/admin/sign-in/")
        page.get_by_role("heading", name="SCIM provisioning").wait_for()
        token, was_on = scim_token(page)

    with step("Alice, a second Org Admin, approves the token, as its maker can't"):
        expect(page.get_by_text("Another Org Admin approves it.")).to_be_visible()
        with org_admin_meanwhile(lab, "alice"):
            page = sign_in("alice", project).open("/admin/sign-in/")
            page.get_by_role("button", name=re.compile(r"^Approve SCIM token")).click()
            page.get_by_text("Approved the SCIM token.").wait_for()

    try:
        with step("Keycloak provisions Dana to Iki, with her user ID there"):
            pushed = requests.post(
                f"{IKI}/scim/v2/Users",
                json={
                    "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
                    "userName": email,
                    "externalId": newcomer["id"],
                    "name": {"givenName": "Dana", "familyName": "Okafor"},
                    "emails": [{"value": email, "primary": True}],
                    "active": True,
                },
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/scim+json",
                },
                allow_redirects=False,
                timeout=30,
            )
            assert pushed.status_code == 201, pushed.text[:300]

        with step("Bob finds her among the lab's people, not signed in yet"):
            page = bob.open("/admin/people/")
            page.get_by_role("listitem").filter(has_text=email).get_by_role(
                "link", name="Dana Okafor"
            ).click()
            facts = page.locator("dl.summary")
            last = facts.locator("dt", has_text=re.compile(r"^Last sign-in$")).locator(
                "xpath=following-sibling::dd[1]"
            )
            expect(last).to_have_text("—")
            expect(facts).to_contain_text("over SCIM")
            dana_page = page.url

        with step("He adds her to the project as an Editor, from its Members page"):
            page = bob.open(f"/projects/{project['slug']}/members/")
            adding = page.locator(
                "section", has=page.get_by_role("heading", name="Add a person", exact=True)
            )
            adding.get_by_role("textbox", name="Email address").fill(email)
            adding.get_by_role("group", name="Role").get_by_role(
                "radio", name=re.compile(r"^Editor")
            ).check()
            adding.get_by_role("button", name="Add person").click()
            toast(page, "Dana Okafor is now an Editor.")
            expect(page.get_by_role("list", name="Members")).to_contain_text("Dana Okafor")

        with step("Dana signs in for the first time, through Keycloak"):
            dana = sign_in(newcomer["username"], project)

        with step("She records her first sequence in the project: pUC19's cloning site"):
            page = new_record(dana, project, "iki/dna.DNASequence")
            expect(page.get_by_role("heading", name="New DNA sequence")).to_be_visible()
            page.get_by_role("textbox", name="Name (optional)", exact=True).fill(
                "pUC19 multiple cloning site"
            )
            page.get_by_label("Bases", exact=True).fill(MCS)
            page.get_by_role("button", name="Create DNA sequence").click()
            toast(page, re.compile(r"Registered DNA-|DNA-\S+ was registered already"))
            hrid_of(page)
            expect(page.get_by_role("heading", level=1)).to_contain_text(
                "pUC19 multiple cloning site"
            )
            # The project's history says it's hers.
            page = dana.open(f"/projects/{project['slug']}/")
            expect(page.get_by_role("list", name="Recent changes")).to_contain_text(
                "Dana Okafor created DNA-"
            )

        with step("Bob sees her first sign-in on her page"):
            page = bob.page
            page.goto(dana_page)
            expect(
                page.locator("dl.summary dt", has_text=re.compile(r"^Last sign-in$")).locator(
                    "xpath=following-sibling::dd[1]"
                )
            ).not_to_have_text("—")
    finally:
        if not was_on:
            page = bob.open("/admin/sign-in/")
            page.get_by_role("button", name="Turn off provisioning").click()
            page.get_by_text("Provisioning is off.").wait_for()

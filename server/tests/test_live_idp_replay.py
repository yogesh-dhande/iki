# ruff: noqa: F811 - imported pytest fixtures
"""Replay provider captures through the same endpoints as their live run."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from api_client import Api
from browser import Browser, complete_saml_setup, complete_setup, post_saml_response, sign_in
from django.test import Client
from fake_idp import FakeIdP
from fake_saml_idp import EMAIL_FORMAT, FakeSamlIdP
from org_world import World
from test_api_entities import api_as
from test_saml import start_sign_in
from test_signatures import at_idp, lab, lot, oidc, start, world  # noqa: F401 - fixtures

from iki_server.accounts.live_capture import EMAIL, GROUP_ID, OBJECT_ID, TENANT_ID, USER_ID
from iki_server.accounts.models import IdentityProvider, User
from iki_server.audit.models import AuditEvent
from iki_server.scim import tokens

pytestmark = pytest.mark.django_db
FIXTURES = Path(__file__).parent / "data" / "live_idp"
ADMIN = {"sub": "setup-admin", "email": "setup@example.test", "name": "Fixture admin"}
SAML_EMAIL = "saml-setup@example.test"
CLAIM_ISSUER = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"
DYNAMIC = frozenset({"iss", "aud", "azp", "iat", "exp", "nbf", "auth_time", "nonce", "at_hash"})


def fixtures(kind: str) -> Iterator[tuple[str, Any, str]]:
    for path in sorted(FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_text())
        for index, event in enumerate(fixture["events"]):
            if event["kind"] == kind:
                yield fixture["provider"], event["data"], f"{path.stem}-{index}"


def issued(captured: dict[str, Any]) -> dict[str, Any]:
    claims = {key: value for key, value in captured.items() if key not in DYNAMIC}
    if "jti" in claims:
        # A replay keeps the claim but issues a new token. Reusing the redacted
        # ID can trigger allauth's duplicate-token check across fixture cases.
        claims["jti"] = str(uuid4())
    return claims


def record(method: str, path: str, body: Any, token: str, headers: dict[str, str]) -> Any:
    return Client().generic(
        method,
        path,
        json.dumps(body) if body is not None else "",
        content_type=headers.get("content-type", "application/scim+json"),
        secure=True,
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_ACCEPT=headers.get("accept", "application/scim+json"),
    )


def provision(external_id: str) -> str:
    admin = User.objects.get(email=ADMIN["email"])
    answer = record(
        "POST",
        "/scim/v2/Users",
        {
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
            "userName": EMAIL,
            "displayName": "Fixture Person",
            "externalId": external_id,
        },
        tokens.create(by=admin),
        {},
    )
    assert answer.status_code == 201
    return str(answer.json()["id"])


@pytest.mark.parametrize(
    ("provider", "shape"),
    [pytest.param(provider, shape, id=label) for provider, shape, label in fixtures("oidc")],
)
def test_oidc_capture_links_the_provisioned_account(
    client: Browser,
    fake_idp: FakeIdP,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    shape: dict[str, Any],
) -> None:
    assert complete_setup(client, fake_idp, ADMIN).status_code == 302
    captured = shape["id_token"]
    claims = issued(captured)
    if "auth_time" not in captured:
        claims["auth_time"] = None
    if provider == "entra":
        # Use the real issuer namespace and signed tid/oid claim shape while
        # routing this provider's discovery document to the test HTTP server.
        import requests

        original = requests.Session.request
        local = fake_idp.issuer
        expected = captured["iss"]
        assert expected == CLAIM_ISSUER

        def route(session: requests.Session, method: str, url: str, **kwargs: Any) -> Any:
            if url.startswith(expected + "/"):
                url = local + url.removeprefix(expected)
            return original(session, method, url, **kwargs)

        monkeypatch.setattr(requests.Session, "request", route)
        fake_idp.discovery_overrides["issuer"] = expected
        IdentityProvider.objects.filter(is_enabled=True).update(issuer=expected)
        claims["iss"] = expected
    if provider == "entra":
        assert claims["oid"] != claims["sub"]
    external = claims["oid"] if provider == "entra" else claims["sub"]
    user_id = provision(external)
    fake_idp.userinfo_claims = shape.get("userinfo")
    signed_in = Browser()
    callback = sign_in(signed_in, fake_idp, claims)
    assert callback.status_code == 302
    me = Api(signed_in).get("/me").json()
    assert str(me["id"]) == user_id
    assert me["org_roles"] == []
    assert AuditEvent.objects.get(action="user.identity_linked").data["matched_by"] == "external_id"


def xml_elements(tree: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield tree
    for child in tree.get("children", []):
        yield from xml_elements(child)


def has_signature(node: dict[str, Any]) -> bool:
    return any(child["tag"].endswith("}Signature") for child in node.get("children", []))


@pytest.mark.parametrize(
    "tree", [pytest.param(shape, id=label) for _, shape, label in fixtures("saml")]
)
def test_saml_capture_with_a_test_signing_key(
    client: Browser, saml_idp: FakeSamlIdP, tree: dict[str, Any]
) -> None:
    assert (
        complete_saml_setup(client, saml_idp, SAML_EMAIL, {"email": SAML_EMAIL}).status_code == 302
    )
    nodes = list(xml_elements(tree))
    assertion = next(node for node in nodes if node["tag"].endswith("}Assertion"))
    name_id = next(node for node in nodes if node["tag"].endswith("}NameID"))
    name_format = name_id["attributes"]["Format"]
    attributes = {}
    for node in nodes:
        if node["tag"].endswith("}Attribute"):
            name = node["attributes"]["Name"]
            attributes[name] = (
                EMAIL if name.rsplit("/", 1)[-1] in {"email", "emailaddress"} else "Fixture Person"
            )
    browser, request = start_sign_in(Browser())
    answer = post_saml_response(
        browser,
        saml_idp.respond(
            request,
            name_id=EMAIL if name_format == EMAIL_FORMAT else OBJECT_ID,
            attributes=attributes,
            name_id_format=name_format,
            sign_assertion=has_signature(assertion),
            sign_response=has_signature(tree),
        ),
        request.relay_state,
    )
    if has_signature(assertion):
        assert answer.status_code == 302
        assert Api(browser).get("/me").json()["email"] == EMAIL
    else:
        assert answer.status_code == 401
        assert not User.objects.filter(email=EMAIL).exists()


def shape_for_signing() -> Iterator[tuple[str, dict[str, Any], str]]:
    signed = list(fixtures("oidc_signing"))
    yield from signed
    # The older development image captures regular sign-in, including Okta's
    # auth_time and amr shape, before it can record the signing callback itself.
    yield from (
        (provider, claims["id_token"], label)
        for provider, claims, label in fixtures("oidc")
        if all(found != provider for found, _, _ in signed)
    )


@pytest.mark.parametrize(
    ("provider", "shape"),
    [pytest.param(provider, shape, id=label) for provider, shape, label in shape_for_signing()],
)
def test_oidc_signing_capture_requires_fresh_sign_in(
    lab: World, oidc: FakeIdP, provider: str, shape: dict[str, Any]
) -> None:
    if provider == "entra" and shape.get("acrs"):
        IdentityProvider.objects.filter(is_enabled=True).update(
            signing_assurance="entra_acrs", signing_contexts=shape["acrs"]
        )
    made = lot(lab)
    api = api_as(lab, "editor")
    signing = start(api, made["id"], "in_review", reason="Fixture review")
    claims = issued(shape)
    claims["sub"] = "uid-editor"
    at_idp(api, oidc, signing, **claims)
    authorization = oidc.authorizations[-1]
    assert (authorization["prompt"], authorization["max_age"]) == ("login", "0")
    if provider == "entra" and shape.get("acrs"):
        assert json.loads(authorization["claims"])["id_token"]["acrs"]["value"] in shape["acrs"]
    result = api.get(f"/signings/{signing['id']}").json()
    assert result["status"] == "signed", result.get("message")


def substitute(value: Any, ids: dict[str, str]) -> Any:
    if isinstance(value, list):
        return [substitute(item, ids) for item in value]
    if isinstance(value, dict):
        return {key: substitute(item, ids) for key, item in value.items()}
    if isinstance(value, str):
        for placeholder, actual in ids.items():
            value = value.replace(placeholder, actual)
    return value


def scim_fixtures() -> Iterator[tuple[list[dict[str, Any]], str]]:
    for path in sorted(FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_text())
        steps = [e["data"] for e in fixture["events"] if e["kind"] == "scim"]
        if steps:
            yield steps, path.stem


@pytest.mark.parametrize(
    "steps", [pytest.param(steps, id=label) for steps, label in scim_fixtures()]
)
def test_scim_requests_replay_in_order(steps: list[dict[str, Any]]) -> None:
    admin = User.objects.create_user(ADMIN["email"], ADMIN["name"])
    token = tokens.create(by=admin)
    ids: dict[str, str] = {}
    for step in steps:
        path = substitute(step["path"], ids)
        response = record(
            step["method"], path, substitute(step["body"], ids), token, step["headers"]
        )
        assert response.status_code == step["status"], (step["method"], path)
        if response.status_code == 201:
            resource = urlsplit(path).path.rsplit("/", 1)[-1]
            ids[GROUP_ID if resource == "Groups" else USER_ID] = response.json()["id"]


def test_capture_redacts_unknown_claims_wire_secrets_and_identity_values() -> None:
    import base64

    from iki_server.accounts import live_capture as capture

    private = "private-fixture.project.example"
    identity = f"someone@{private}"
    token = "private-token-2318"
    safe_claims = capture.claims(
        {
            "email": identity,
            "name": private,
            private: token,
            "access_token": token,
            "groups": [private],
            "amr": ["pwd", "mfa"],
            "auth_time": 1111111111,
            "_claim_names": {"groups": "src1"},
            "_claim_sources": {
                "src1": {"endpoint": f"https://{private}/members", "access_token": token}
            },
        }
    )
    pairwise = capture.claims({"sub": "private-subject", "oid": "private-object"}, pairwise=True)
    assert pairwise["sub"] != pairwise["oid"] == OBJECT_ID
    safe_body = capture.scim_body(
        {
            "Operations": [
                {"op": "Replace", "path": "active", "value": "False"},
                {"op": "remove", "path": f'emails[value eq "{identity}"]', "value": identity},
            ],
            "userName": identity,
            "password": token,
        }
    )
    response = f'''
    <samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol"
        xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion"
        xmlns:ds="http://www.w3.org/2000/09/xmldsig#" Destination="https://{private}">
      <saml:Assertion>
        <ds:Signature><ds:SignatureValue>{token}</ds:SignatureValue></ds:Signature>
        <saml:Subject><saml:NameID Format="{EMAIL_FORMAT}">{identity}</saml:NameID></saml:Subject>
      </saml:Assertion>
    </samlp:Response>'''
    saml = capture.saml_shape(base64.b64encode(response.encode()).decode())
    tunnel = "private-quick-tunnel.trycloudflare.com"
    request = capture.scim_shape(
        "PATCH",
        f"/scim/v2/Users/{OBJECT_ID}",
        "",
        {
            "authorization": f"Bearer {token}",
            "content-type": "application/scim+json",
            "user-agent": f"fixture {tunnel}",
        },
        json.dumps(
            {"Operations": [{"op": "Replace", "path": "displayName", "value": tunnel}]}
        ).encode(),
        200,
    )
    public = json.dumps([safe_claims, safe_body, saml, request])
    assert tunnel not in public
    assert request["headers"]["authorization"] == "Bearer [redacted]"
    assert request["headers"]["content-type"] == "application/scim+json"
    assert request["path"] == f"/scim/v2/Users/{USER_ID}"
    assert private not in public
    assert identity not in public
    assert token not in public
    assert safe_claims["email"] == EMAIL
    assert safe_claims["_claim_names"] == {"groups": "src1"}
    assert safe_claims["_claim_sources"] == {
        "src1": {"endpoint": "https://graph.example.test/fixture"}
    }
    assert safe_claims["amr"] == ["pwd", "mfa"]
    assert safe_body["Operations"][0] == {"op": "Replace", "path": "active", "value": "False"}
    assert safe_body["Operations"][1]["path"] == f'emails[value eq "{EMAIL}"]'
    member = f'members[value eq "{TENANT_ID}"]'
    assert capture.filter_shape(member, group=True) == f'members[value eq "{USER_ID}"]'
    external = 'externalId eq "private-id"'
    assert capture.filter_shape(external) == f'externalId eq "{OBJECT_ID}"'
    assert EMAIL_FORMAT in public
    assert has_signature(saml["children"][0])

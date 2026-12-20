"""Academic attribute release and federation metadata, through the SAML setup and ACS."""

import json
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path

import pytest
import xmlsec
from allauth.socialaccount.models import SocialAccount
from browser import Browser, complete_saml_setup, path_of, post_saml_response, saml_sign_in
from cryptography.hazmat.primitives.serialization import Encoding
from django.core.management import call_command
from fake_saml_idp import EMAIL_FORMAT, FakeSamlIdP, _pem_key, make_key_and_certificate
from lxml import etree  # type: ignore[import-untyped]
from test_saml import _metadata_error, start_sign_in
from xmlsec import constants as xc

from iki_server.accounts import federation, saml
from iki_server.accounts.models import IdentityProvider, User

pytestmark = pytest.mark.django_db
SCOPE = "campus.example.edu"
EPPN, AFFILIATION = saml.EPPN[0], saml.AFFILIATION[0]
MAIL = "urn:oid:0.9.2342.19200300.100.1.3"
DISPLAY_NAME = "urn:oid:2.16.840.1.113730.3.1.241"
GIVEN_NAME = "urn:oid:2.5.4.42"
SN = "urn:oid:2.5.4.4"
ADA = {
    saml.SUBJECT_ID: f"Person-1@{SCOPE}",
    saml.PAIRWISE_ID: f"Pair-1@{SCOPE}",
    EPPN: f"ada@{SCOPE}",
    MAIL: f"ada@{SCOPE}",
    DISPLAY_NAME: "Ada Lovelace",
    GIVEN_NAME: "Augusta",
    SN: "King",
    AFFILIATION: f"member@{SCOPE}",
}


@pytest.fixture
def campus(saml_idp: FakeSamlIdP) -> FakeSamlIdP:
    saml_idp.metadata_override = saml_idp.metadata().replace(
        "<md:KeyDescriptor",
        f'<md:Extensions><shibmd:Scope xmlns:shibmd="urn:mace:shibboleth:metadata:1.0" '
        f'regexp="false">{SCOPE}</shibmd:Scope></md:Extensions><md:KeyDescriptor',
        1,
    )
    return saml_idp


@pytest.fixture
def configured(client: Browser, campus: FakeSamlIdP) -> FakeSamlIdP:
    assert path_of(complete_saml_setup(client, campus, "transient-1", ADA)) == "/setup/done/"
    assert IdentityProvider.objects.get().saml_scopes == [SCOPE]
    return campus


def test_sp_metadata_is_public_before_setup(client: Browser) -> None:
    response = client.get("/accounts/saml/sso/metadata/")
    assert response.status_code == 200
    root = federation.xml_root(response.content)
    assert root.get("entityID") == "https://testserver/accounts/saml/sso/metadata/"
    descriptor = root.find(f"{federation.MD}SPSSODescriptor")
    assert descriptor.get("WantAssertionsSigned") == "true"
    assert descriptor.find(f"{federation.MD}AssertionConsumerService").get("Location") == (
        "https://testserver/accounts/saml/sso/acs/"
    )
    assert b"urn:oasis:names:tc:SAML:profiles:subject-id:req" in response.content


def _signed_metadata(
    campus: FakeSamlIdP, *, days: int = 1, per_entity: bool = False
) -> tuple[str, str]:
    key, certificate = make_key_and_certificate()
    expiry = datetime.now(UTC) + timedelta(days=days)
    assert campus.metadata_override is not None
    entity = federation.xml_root(campus.metadata_override)
    if per_entity:
        root = entity
        root.set("ID", "_dev_federation")
        root.set("validUntil", expiry.isoformat())
    else:
        root = etree.Element(
            federation.AGGREGATE, ID="_dev_federation", validUntil=expiry.isoformat()
        )
        nested = etree.SubElement(root, federation.AGGREGATE)
        etree.SubElement(nested, federation.ENTITY, entityID="https://other.example.edu/idp")
        nested.append(entity)
    signature = xmlsec.template.create(root, xc.TransformExclC14N, xc.TransformRsaSha256)
    root.insert(0, signature)
    reference = xmlsec.template.add_reference(signature, xc.TransformSha256, uri="#_dev_federation")
    xmlsec.template.add_transform(reference, xc.TransformEnveloped)
    xmlsec.template.add_transform(reference, xc.TransformExclC14N)
    ctx = xmlsec.SignatureContext()
    ctx.register_id(root, "ID")
    ctx.key = xmlsec.Key.from_memory(_pem_key(key), xc.KeyDataFormatPem)
    ctx.sign(signature)
    return etree.tostring(root, encoding="unicode"), certificate.public_bytes(Encoding.PEM).decode()


@pytest.mark.parametrize("per_entity", [False, True], ids=["aggregate", "per-entity"])
def test_wizard_selects_the_idp_from_signed_federation_metadata(
    client: Browser, campus: FakeSamlIdP, per_entity: bool
) -> None:
    aggregate, pin = _signed_metadata(campus, per_entity=per_entity)
    campus.metadata_override = aggregate
    response = complete_saml_setup(
        client,
        campus,
        "transient-1",
        ADA,
        metadata={
            "metadata_url": campus.metadata_url,
            "aggregate_entity_id": campus.entity_id,
            "federation_certificate": pin,
        },
    )
    assert path_of(response) == "/setup/done/"
    provider = IdentityProvider.objects.get()
    assert provider.issuer == campus.entity_id
    assert provider.saml_certificate == campus.cert.public_bytes(Encoding.PEM).decode()
    assert provider.saml_scopes == [SCOPE]


def test_operator_bootstrap_uses_the_scoped_subject_from_verified_metadata(
    client: Browser, campus: FakeSamlIdP, tmp_path: Path
) -> None:
    aggregate, pin = _signed_metadata(campus)
    config = tmp_path / "bootstrap.json"
    config.write_text(
        json.dumps(
            {
                "protocol": "saml",
                "organization_name": "Example Lab",
                "time_zone": "Asia/Tokyo",
                "display_name": "Campus SSO",
                "admin_subject": f"subject-id:person-1@{SCOPE}",
                "metadata_xml": aggregate,
                "aggregate_entity_id": campus.entity_id,
                "federation_certificate": pin,
            }
        )
    )
    call_command(
        "operator_bootstrap", "--operator", "Ada", "--config", str(config), stdout=StringIO()
    )
    assert IdentityProvider.objects.get().saml_scopes == [SCOPE]
    wrong = {**ADA, EPPN: "ada@outside.example.edu"}
    assert saml_sign_in(Browser(), campus, "different-transient-id", wrong).status_code == 403
    assert not User.objects.exists()
    assert path_of(saml_sign_in(client, campus, "unrelated-transient-id", ADA)) == "/"
    assert IdentityProvider.objects.get().is_enabled


@pytest.mark.parametrize("condition", ["tampered", "wrong_pin", "unsigned", "expired", "missing"])
def test_wizard_refuses_untrusted_aggregate(
    client: Browser, campus: FakeSamlIdP, condition: str
) -> None:
    aggregate, pin = _signed_metadata(campus, days=-1 if condition == "expired" else 1)
    entity_id = campus.entity_id
    message = "signature did not verify"
    if condition == "tampered":
        aggregate = aggregate.replace(SCOPE, "altered.example.edu")
    elif condition == "wrong_pin":
        pin = campus.cert.public_bytes(Encoding.PEM).decode()
    elif condition == "unsigned":
        node = federation.xml_root(aggregate)
        node.remove(node.find(f"{federation.DS}Signature"))
        aggregate = etree.tostring(node, encoding="unicode")
    elif condition == "expired":
        message = "metadata has expired"
    else:
        entity_id = "https://absent.example.edu/idp"
        message = "exactly one entity"
    assert message in _metadata_error(
        client,
        {
            "metadata_xml": aggregate,
            "aggregate_entity_id": entity_id,
            "federation_certificate": pin,
        },
    )


def test_subject_is_stable_and_mail_and_names_follow_the_campus(configured: FakeSamlIdP) -> None:
    account = SocialAccount.objects.get()
    assert account.uid == f"subject-id:person-1@{SCOPE}"
    assert account.user.name == "Ada Lovelace"
    assert account.extra_data[EPPN] == [f"ada@{SCOPE}"]
    assert account.extra_data[AFFILIATION] == [f"member@{SCOPE}"]
    release = {**ADA, saml.SUBJECT_ID: f"PERSON-1@{SCOPE}", MAIL: f"augusta@{SCOPE}"}
    del release[DISPLAY_NAME]
    assert path_of(saml_sign_in(Browser(), configured, "different-transient", release)) == "/"
    assert User.objects.count() == 1
    account.user.refresh_from_db()
    assert (account.user.name, account.user.email) == ("Augusta King", f"augusta@{SCOPE}")


def test_pairwise_id_works_without_subject_id(configured: FakeSamlIdP) -> None:
    release = {saml.PAIRWISE_ID: f"person-1@{SCOPE}", MAIL: "bea@example.edu", "displayName": "Bea"}
    assert path_of(saml_sign_in(Browser(), configured, "unrelated", release)) == "/"
    assert SocialAccount.objects.get(user__email="bea@example.edu").uid == (
        f"pairwise-id:person-1@{SCOPE}"
    )


@pytest.mark.parametrize("attribute", [EPPN, AFFILIATION, saml.SUBJECT_ID, saml.PAIRWISE_ID])
def test_scoped_values_must_match_the_selected_idps_metadata(
    configured: FakeSamlIdP, attribute: str
) -> None:
    browser = Browser()
    response = saml_sign_in(browser, configured, "person", {**ADA, attribute: "wrong@other.edu"})
    assert response.status_code == 403
    assert "outside its registered domains" in response.content.decode()
    assert path_of(browser.get("/")) == "/login/"


def test_a_reassigned_eppn_cannot_reach_the_previous_holders_account(
    configured: FakeSamlIdP,
) -> None:
    browser = Browser()
    reused = {EPPN: ADA[EPPN], MAIL: "new-person@example.edu", "displayName": "New Person"}
    response = saml_sign_in(browser, configured, ADA[EPPN], reused)
    assert response.status_code == 403
    assert "usable permanent identifier" in response.content.decode()
    assert not User.objects.filter(email=reused[MAIL]).exists()
    reused[saml.SUBJECT_ID] = f"person-2@{SCOPE}"
    assert path_of(saml_sign_in(browser, configured, ADA[EPPN], reused)) == "/"
    assert SocialAccount.objects.get(user__email=reused[MAIL]).uid == f"subject-id:person-2@{SCOPE}"


def test_academic_sign_in_with_no_mail_tells_the_person_what_to_request(
    configured: FakeSamlIdP,
) -> None:
    browser, request = start_sign_in(Browser())
    response = post_saml_response(
        browser,
        configured.respond(
            request,
            name_id=f"kei@{SCOPE}",
            name_id_format=EMAIL_FORMAT,
            attributes={saml.PAIRWISE_ID: f"pair-2@{SCOPE}", AFFILIATION: f"member@{SCOPE}"},
        ),
        request.relay_state,
    )
    assert response.status_code == 403
    assert "Ask campus IT to release" in response.content.decode()
    assert User.objects.count() == 1


def test_the_academic_profile_still_requires_a_signed_assertion(configured: FakeSamlIdP) -> None:
    browser, request = start_sign_in(Browser())
    response = post_saml_response(
        browser,
        configured.respond(request, name_id="transient-1", attributes=ADA, sign_assertion=False),
        request.relay_state,
    )
    assert response.status_code != 302 or path_of(response) != "/"
    assert path_of(browser.get("/")) == "/login/"


def test_stable_subject_parsing_requires_one_value_and_canonicalizes_case() -> None:
    assert saml.academic_subject({saml.SUBJECT_ID: [f"Person-1@{SCOPE}\n"]}, [SCOPE]) == (
        f"subject-id:person-1@{SCOPE}"
    )
    with pytest.raises(saml.IdentityError, match="saml_subject"):
        saml.academic_subject({saml.SUBJECT_ID: [f"id@{SCOPE}", f"id2@{SCOPE}"]}, [SCOPE])
    with pytest.raises(saml.IdentityError, match="saml_scope"):
        saml.academic_subject({saml.SUBJECT_ID: [f"id@{SCOPE.upper()}"]}, [SCOPE])

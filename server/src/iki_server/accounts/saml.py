"""SAML 2.0: reading an identity provider's metadata, and how Iki checks responses.

The wizard reads the provider's metadata once, from a URL or pasted XML, and
stores what it needs: the entity ID, the single sign-on URL and the signing
certificate. The certificate is pinned. It changes only when an
administrator runs the setup wizard again, never because a URL started
serving different metadata.

Responses are checked strictly (ADR 0026):

- the assertion must be signed with the pinned certificate, using SHA-256 or
  stronger;
- the response must answer a sign-in that Iki started (no IdP-initiated
  sign-in), so a captured response can't be replayed into another session;
- python3-saml checks the audience, recipient, destination and validity
  window, and parses XML without DTDs or external entities.
"""

import base64
import binascii
import hashlib
import re
import time
from dataclasses import dataclass
from datetime import datetime
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, Any, BinaryIO

from allauth.socialaccount.models import SocialLogin
from allauth.socialaccount.providers.saml.provider import SAMLProvider
from allauth.socialaccount.providers.saml.utils import build_auth
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.conf import settings
from django.http import HttpRequest, HttpResponseRedirect
from django.utils import timezone
from lxml import etree  # type: ignore[import-untyped]
from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.constants import OneLogin_Saml2_Constants

from iki_server.accounts import federation, session_policy
from iki_server.accounts.oidc import DiscoveryError, check_url, fetch, open_document

if TYPE_CHECKING:
    from iki_server.accounts.models import IdentityProvider

#: SAML attribute names Iki reads, first match wins. They cover the standard
#: OIDs and the names Microsoft Entra ID, Okta and Keycloak send by default.
ATTRIBUTE_MAPPING: dict[str, list[str]] = {
    "email": [
        "urn:oid:0.9.2342.19200300.100.1.3",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        "email",
        "mail",
        "Email",
    ],
    "first_name": [
        "urn:oid:2.5.4.42",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname",
        "firstName",
        "givenName",
        "given_name",
    ],
    "last_name": [
        "urn:oid:2.5.4.4",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname",
        "lastName",
        "surname",
        "sn",
        "family_name",
    ],
    "name": [
        "urn:oid:2.16.840.1.113730.3.1.241",
        "http://schemas.microsoft.com/identity/claims/displayname",
        "displayName",
        "name",
    ],
    # What links a first sign-in to a provisioned account (accounts.linking).
    "email_verified": ["http://schemas.auth0.com/email_verified", "email_verified"],
    "object_id": ["http://schemas.microsoft.com/identity/claims/objectidentifier"],
    "tenant_id": ["http://schemas.microsoft.com/identity/claims/tenantid"],
}

MIN_RSA_BITS = 2048
SUBJECT_ID = "urn:oasis:names:tc:SAML:attribute:subject-id"
PAIRWISE_ID = "urn:oasis:names:tc:SAML:attribute:pairwise-id"
EPPN = ("urn:oid:1.3.6.1.4.1.5923.1.1.1.6", "eduPersonPrincipalName")
AFFILIATION = ("urn:oid:1.3.6.1.4.1.5923.1.1.1.9", "eduPersonScopedAffiliation")
SCOPE_TAG = "{urn:mace:shibboleth:metadata:1.0}Scope"
_DOMAIN_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
_SUBJECT_LOCAL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9=-]{0,126}")


class IdentityError(Exception):
    """A signed response does not identify an eligible SAML subject."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _scoped_value(value: str, scopes: list[str]) -> str:
    local, sep, scope = value.strip(" \t\n\r").partition("@")
    if not local or not sep or scope not in scopes:
        raise IdentityError("saml_scope")
    return local


def academic_subject(attributes: dict[str, list[str]], scopes: list[str]) -> str | None:
    """Check the scope of each academic claim and choose a non-reassignable subject."""
    for name in (*EPPN, *AFFILIATION):
        for value in attributes.get(name, []):
            _scoped_value(value, scopes)

    subjects: dict[str, str] = {}
    for name in (SUBJECT_ID, PAIRWISE_ID):
        if name not in attributes:
            continue
        values = attributes[name]
        if len(values) != 1:
            raise IdentityError("saml_subject")
        value = values[0].strip(" \t\n\r")
        local = _scoped_value(value, scopes)
        if not _SUBJECT_LOCAL.fullmatch(local) or len(value.split("@")[1]) > 127:
            raise IdentityError("saml_subject")
        subjects[name] = value.lower()

    for name in (SUBJECT_ID, PAIRWISE_ID):
        if name in subjects:
            value = subjects[name]
            # SocialAccount.uid is limited to 191 characters. Keep its namespaces
            # separate from one another and from a legacy NameID.
            prefix = name.rsplit(":", 1)[1]
            uid = f"{prefix}:{value}"
            return (
                uid
                if len(uid) <= 191
                else f"{prefix}:sha256:{hashlib.sha256(value.encode()).hexdigest()}"
            )

    if scopes or any(name in attributes for name in (*EPPN, *AFFILIATION)):
        raise IdentityError("saml_subject")
    return None


def _auth_time(auth: OneLogin_Saml2_Auth) -> float | None:
    """Read AuthnInstant, never the later time at which the assertion was issued."""
    # python3-saml keeps the validated, decrypted tree but has no AuthnInstant getter.
    assertion = auth._last_response.find("{urn:oasis:names:tc:SAML:2.0:assertion}Assertion")
    if assertion is None or assertion.get("ID") != auth.get_last_assertion_id():
        return None
    statement = assertion.find("{urn:oasis:names:tc:SAML:2.0:assertion}AuthnStatement")
    if statement is None or not (value := statement.get("AuthnInstant")):
        return None
    try:
        instant = datetime.fromisoformat(value)
        return instant.timestamp() if instant.tzinfo else None
    except (ValueError, OSError, OverflowError):
        return None


class SamlProvider(SAMLProvider):  # type: ignore[misc]
    def redirect(
        self,
        request: HttpRequest,
        process: str,
        next_url: str | None = None,
        data: object = None,
        **kwargs: object,
    ) -> HttpResponseRedirect:
        # allauth's SAML redirect doesn't expose python3-saml's force_authn.
        auth = build_auth(request, self)
        fresh = session_policy.ask_for_fresh_sign_in(request)
        if fresh:
            kwargs["fresh_sign_in_at"] = time.time()
        url = auth.login(return_to="", force_authn=fresh)
        self.stash_redirect_state(
            request, process, next_url, data, state_id=auth.get_last_request_id(), **kwargs
        )
        return HttpResponseRedirect(url)

    def sociallogin_from_response(
        self, request: HttpRequest, response: OneLogin_Saml2_Auth
    ) -> SocialLogin:
        login: SocialLogin = super().sociallogin_from_response(request, response)
        # Keep the time from the assertion python3-saml validated. allauth
        # matches the response to the request state immediately after this.
        login._iki_auth_time = _auth_time(response)
        return login

    def extract_uid(self, data: OneLogin_Saml2_Auth) -> str:
        uid = academic_subject(data.get_attributes(), self.app.settings["scopes"])
        if uid is not None:
            return uid
        return str(super().extract_uid(data) or "")

    def extract_common_fields(self, data: OneLogin_Saml2_Auth) -> dict[str, Any]:
        fields: dict[str, Any] = super().extract_common_fields(data)
        if self.app.settings["scopes"]:
            attributes: dict[str, list[str]] = data.get_attributes()
            # A NameID can contain a reassignable login name. Only an actual
            # mail attribute can supply the profile email in academic SAML.
            emails = next(
                (attributes[key] for key in ATTRIBUTE_MAPPING["email"] if attributes.get(key)),
                [],
            )
            verified = next(
                (
                    attributes[key]
                    for key in ATTRIBUTE_MAPPING["email_verified"]
                    if attributes.get(key)
                ),
                [],
            )
            fields["email"] = emails[0] if emails else ""
            fields["email_verified"] = len(emails) == 1 and (
                len(verified) == 1 and verified[0].lower() == "true"
            )
        return fields


@dataclass(frozen=True)
class IdpMetadata:
    entity_id: str
    sso_url: str
    certificate: str
    """PEM."""
    certificate_expires_at: datetime
    scopes: tuple[str, ...]


def _pem(der: bytes) -> str:
    body = base64.b64encode(der).decode()
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    return "-----BEGIN CERTIFICATE-----\n" + "\n".join(lines) + "\n-----END CERTIFICATE-----\n"


def _certificate(b64: str) -> tuple[str, datetime]:
    try:
        der = base64.b64decode("".join(b64.split()), validate=True)
        cert = x509.load_der_x509_certificate(der)
    except (binascii.Error, ValueError):
        raise DiscoveryError("The metadata's signing certificate can't be read.") from None
    expires = cert.not_valid_after_utc
    if expires <= timezone.now():
        raise DiscoveryError(
            f"The provider's signing certificate expired on {expires:%Y-%m-%d}. "
            "Renew it at the identity provider, then try again."
        )
    key = cert.public_key()
    if isinstance(key, rsa.RSAPublicKey):
        if key.key_size < MIN_RSA_BITS:
            raise DiscoveryError(
                f"The signing key is RSA-{key.key_size}; Iki needs at least RSA-{MIN_RSA_BITS}."
            )
    elif not isinstance(key, ec.EllipticCurvePublicKey):
        raise DiscoveryError("The signing key must be RSA or elliptic curve.")
    return _pem(der), expires


def parse_metadata(
    xml: str | bytes | BinaryIO, *, aggregate_entity_id: str = "", federation_certificate: str = ""
) -> IdpMetadata:
    """Read an IdP descriptor, or verify an aggregate and select one IdP from it."""
    md, ds = federation.MD, federation.DS
    entity = federation.xml_root(xml)
    if aggregate_entity_id:
        entity = federation.select_entity(entity, aggregate_entity_id, federation_certificate)
    entity_id = entity.get("entityID")
    role = entity.find(f"{md}IDPSSODescriptor")
    if entity.tag != federation.ENTITY or not entity_id or role is None:
        raise DiscoveryError("The metadata doesn't describe a SAML identity provider.")

    binding = OneLogin_Saml2_Constants.BINDING_HTTP_REDIRECT
    endpoint = role.find(f"{md}SingleSignOnService[@Binding='{binding}']")
    sso_url = endpoint.get("Location") if endpoint is not None else None
    if not sso_url:
        raise DiscoveryError(
            "The metadata has no single sign-on URL with the HTTP-Redirect binding."
        )
    signing = next(
        (
            cert.text
            for key in role.findall(f"{md}KeyDescriptor")
            if key.get("use") in (None, "signing")
            for cert in key.findall(f"{ds}KeyInfo/{ds}X509Data/{ds}X509Certificate")
            if cert.text
        ),
        None,
    )
    if not signing:
        raise DiscoveryError("The metadata has no signing certificate.")
    certificate, expires = _certificate(signing)
    check_url(sso_url, allow_http=not settings.HTTPS, what="single sign-on URL", allow_query=True)
    if len(entity_id) > 500:
        raise DiscoveryError("The provider's entity ID is too long.")
    if len(sso_url) > 500:
        raise DiscoveryError("The provider's single sign-on URL is too long.")
    scopes = _metadata_scopes(entity, role, required=bool(aggregate_entity_id))
    return IdpMetadata(entity_id, sso_url, certificate, expires, scopes)


def _metadata_scopes(
    entity: etree._Element, role: etree._Element, *, required: bool
) -> tuple[str, ...]:
    tags = [
        tag
        for node in (entity, role)
        for tag in node.findall(f"{federation.MD}Extensions/{SCOPE_TAG}")
    ]
    scopes = set()
    for tag in tags:
        if tag.get("regexp", "false") not in ("false", "0"):
            continue
        value = (tag.text or "").strip()
        if len(value) > 253 or not all(
            _DOMAIN_LABEL.fullmatch(label) for label in value.split(".")
        ):
            raise DiscoveryError("The provider's metadata declares an invalid literal scope.")
        scopes.add(value)
    if (required or tags) and not scopes:
        raise DiscoveryError(
            "The identity provider's metadata must declare a literal shibmd:Scope."
        )
    return tuple(sorted(scopes))


def fetch_metadata(
    url: str, *, aggregate_entity_id: str = "", federation_certificate: str = ""
) -> IdpMetadata:
    check_url(url, allow_http=not settings.HTTPS, what="metadata URL", allow_query=True)
    accept = "application/samlmetadata+xml, application/xml, text/xml"
    redirect_hint = "Enter the final URL published by the identity provider or federation."
    if not aggregate_entity_id:
        return parse_metadata(
            fetch(url, accept=accept, what="metadata document", redirect_hint=redirect_hint)
        )
    # Production federation documents can exceed 100 MB. Avoid retaining an
    # in-memory copy alongside libxml's tree while the signature is checked.
    with TemporaryFile() as file:
        with open_document(url, accept=accept, redirect_hint=redirect_hint) as response:
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if file.tell() + len(chunk) > federation.MAX_AGGREGATE_BYTES:
                    raise DiscoveryError(
                        "The federation metadata is too large. Use the federation’s signed "
                        "per-entity metadata URL."
                    )
                file.write(chunk)
        file.seek(0)
        return parse_metadata(
            file,
            aggregate_entity_id=aggregate_entity_id,
            federation_certificate=federation_certificate,
        )


def app_settings(provider: "IdentityProvider") -> dict[str, Any]:
    """allauth's settings for a SAML provider: Iki's strict defaults."""
    return {
        "attribute_mapping": ATTRIBUTE_MAPPING,
        "scopes": provider.saml_scopes,
        "idp": {
            "entity_id": provider.issuer,
            "sso_url": provider.authorization_endpoint,
            "x509cert": provider.saml_certificate,
        },
        "advanced": {
            "strict": True,
            "want_assertion_signed": True,
            "want_message_signed": False,
            "want_attribute_statement": False,
            "reject_deprecated_algorithm": True,
            "reject_idp_initiated_sso": True,
            "authn_request_signed": False,
            "digest_algorithm": OneLogin_Saml2_Constants.SHA256,
            "signature_algorithm": OneLogin_Saml2_Constants.RSA_SHA256,
            # Only development installations use single-label hosts (localhost).
            "allow_single_label_domains": not settings.HTTPS,
        },
    }


def sp_metadata(entity_id: str, acs_url: str) -> bytes:
    """Public SP registration metadata, including before any IdP is enabled."""
    md = federation.MD
    assertion = "{urn:oasis:names:tc:SAML:2.0:assertion}"
    entity_attributes = "{urn:oasis:names:tc:SAML:metadata:attribute}"
    entity = etree.Element(
        federation.ENTITY,
        nsmap={"md": md[1:-1], "mdattr": entity_attributes[1:-1], "saml": assertion[1:-1]},
        entityID=entity_id,
    )
    extensions = etree.SubElement(entity, md + "Extensions")
    attributes = etree.SubElement(extensions, entity_attributes + "EntityAttributes")
    requirement = etree.SubElement(
        attributes, assertion + "Attribute", Name="urn:oasis:names:tc:SAML:profiles:subject-id:req"
    )
    etree.SubElement(requirement, assertion + "AttributeValue").text = "any"
    sp = etree.SubElement(
        entity,
        md + "SPSSODescriptor",
        protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol",
        AuthnRequestsSigned="false",
        WantAssertionsSigned="true",
    )
    etree.SubElement(
        sp,
        md + "AssertionConsumerService",
        Binding=OneLogin_Saml2_Constants.BINDING_HTTP_POST,
        Location=acs_url,
        index="1",
    )
    return etree.tostring(entity, encoding="UTF-8", xml_declaration=True)  # type: ignore[no-any-return]

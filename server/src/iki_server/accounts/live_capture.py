"""Redact authentication and provisioning shapes before an opted-in live test writes them."""

import base64
import binascii
import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

from django.conf import settings
from lxml import etree  # type: ignore[import-untyped]

ARM = Path("/tmp/iki-live-idp-capture-enabled")  # noqa: S108 - private live test pod
EVENTS = Path("/tmp/iki-live-idp-capture.jsonl")  # noqa: S108 - private live test pod
MAX_BYTES = 2 * 1024 * 1024
EMAIL = "person@example.test"
USER_ID = "00000000-0000-4000-8000-000000000001"
GROUP_ID = "00000000-0000-4000-8000-000000000002"
OBJECT_ID = "00000000-0000-4000-8000-000000000003"
TENANT_ID = "00000000-0000-4000-8000-000000000004"
CLIENT_ID = "fixture-client"
PAIRWISE_SUBJECT = "fixture-pairwise-subject"
EPOCH = 1_800_000_000

# Only protocol vocabulary is emitted verbatim. Names of unknown extensions are
# represented by position, so a provider cannot put a tenant identifier in a key.
CLAIMS = frozenset(
    [
        "_claim_names",
        "_claim_sources",
        "acr",
        "acrs",
        "amr",
        "at_hash",
        "aud",
        "auth_time",
        "c_hash",
        "email",
        "email_verified",
        "exp",
        "family_name",
        "given_name",
        "groups",
        "hasgroups",
        "iat",
        "idp",
        "iss",
        "jti",
        "locale",
        "zoneinfo",
        "updated_at",
        "profile",
        "name",
        "nbf",
        "nonce",
        "oid",
        "picture",
        "preferred_username",
        "rh",
        "roles",
        "sid",
        "sub",
        "tid",
        "unique_name",
        "upn",
        "ver",
        "xms_edov",
        "azp",
    ]
)
SCIM_KEYS = frozenset(
    [
        "active",
        "addresses",
        "attributes",
        "costCenter",
        "country",
        "department",
        "display",
        "displayName",
        "division",
        "email",
        "emails",
        "employeeNumber",
        "externalId",
        "familyName",
        "formatted",
        "givenName",
        "honorificPrefix",
        "honorificSuffix",
        "id",
        "ims",
        "locale",
        "locality",
        "manager",
        "members",
        "meta",
        "middleName",
        "name",
        "nickName",
        "op",
        "Operations",
        "operations",
        "organization",
        "path",
        "phoneNumbers",
        "postalCode",
        "preferredLanguage",
        "primary",
        "profileUrl",
        "region",
        "roles",
        "schemas",
        "streetAddress",
        "timezone",
        "title",
        "type",
        "userName",
        "userType",
        "value",
        "version",
        "$ref",
    ]
)
SCIM_VALUES = frozenset(
    [
        "add",
        "remove",
        "replace",
        "Add",
        "Remove",
        "Replace",
        "work",
        "home",
        "other",
        "mobile",
        "fax",
        "pager",
        "direct",
        "indirect",
        "User",
        "Group",
        "user",
        "group",
        "true",
        "false",
        "True",
        "False",
    ]
)
SCIM_SCHEMA = re.compile(
    r"urn:ietf:params:scim:(?:schemas:(?:core:2\.0:(?:User|Group)|extension:enterprise:2\.0:User)"
    r"|api:messages:2\.0:PatchOp)"
)
FILTER_VALUE = re.compile(r'"(?:[^"\\]|\\.)*"')
FILTER_GRAMMAR = re.compile(r"[A-Za-z0-9_:.$\[\] =!()\t\x00-]*")
SCIM_ATTRIBUTES = (
    "userName",
    "externalId",
    "displayName",
    "id",
    "value",
    "type",
    "active",
    "members",
    "emails",
    "addresses",
    "name",
    "givenName",
    "familyName",
    "primary",
)
FILTER_WORDS = frozenset(
    [
        *(word.lower() for word in SCIM_ATTRIBUTES),
        "eq",
        "ne",
        "co",
        "sw",
        "ew",
        "pr",
        "and",
        "or",
        "not",
        "true",
        "false",
        "work",
        "home",
        "other",
    ]
)
AMR = frozenset(
    [
        "pwd",
        "mfa",
        "otp",
        "sms",
        "hwk",
        "swk",
        "fpt",
        "face",
        "sc",
        "pin",
        "pop",
        "rba",
        "wia",
        "fed",
        "tel",
        "mca",
        "ngc",
        "rsa",
    ]
)
NAMEID = re.compile(
    r"urn:oasis:names:tc:SAML:(?:1\.1|2\.0):nameid-format:"
    r"(?:emailAddress|unspecified|persistent|transient|entity|X509SubjectName|WindowsDomainQualifiedName)"
)
SAML_ATTRIBUTE = re.compile(
    r"(?:https?://(?:schemas\.microsoft\.com/(?:identity/claims|claims)|"
    r"schemas\.xmlsoap\.org/ws/2005/05/identity/claims|schemas\.okta\.com/claims)/)?"
    r"(?:email|emailaddress|email_verified|name|givenname|surname|nameidentifier|"
    r"firstname|lastname|firstName|lastName|objectidentifier|tenantid|displayname|"
    r"groups|groups\.link|role|authenticationmethod|authnclassreference|"
    r"identityprovider|authnmethodsreferences|principalname|upn)"
)
XML_NAMESPACES = frozenset(
    {
        "urn:oasis:names:tc:SAML:2.0:protocol",
        "urn:oasis:names:tc:SAML:2.0:assertion",
        "http://www.w3.org/2000/09/xmldsig#",
        "http://www.w3.org/2001/XMLSchema-instance",
        "http://www.w3.org/2001/XMLSchema",
        "http://www.w3.org/XML/1998/namespace",
    }
)
XML_NAMES = frozenset(
    [
        "Response",
        "Assertion",
        "Issuer",
        "Subject",
        "NameID",
        "SubjectConfirmation",
        "SubjectConfirmationData",
        "Conditions",
        "AudienceRestriction",
        "Audience",
        "AuthnStatement",
        "AuthnContext",
        "AuthnContextClassRef",
        "AttributeStatement",
        "Attribute",
        "AttributeValue",
        "Status",
        "StatusCode",
        "StatusMessage",
        "Signature",
        "SignedInfo",
        "CanonicalizationMethod",
        "SignatureMethod",
        "Reference",
        "Transforms",
        "Transform",
        "DigestMethod",
        "DigestValue",
        "SignatureValue",
        "KeyInfo",
        "X509Data",
        "X509Certificate",
        "InclusiveNamespaces",
        "ID",
        "Version",
        "IssueInstant",
        "Destination",
        "InResponseTo",
        "Format",
        "Name",
        "NameFormat",
        "Method",
        "NotOnOrAfter",
        "NotBefore",
        "Recipient",
        "SessionIndex",
        "AuthnInstant",
        "SessionNotOnOrAfter",
        "NameQualifier",
        "SPNameQualifier",
        "Algorithm",
        "URI",
        "Value",
        "PrefixList",
        "type",
        "nil",
        "OneTimeUse",
        "SessionIndex",
        "AuthnContextDeclRef",
    ]
)
XML_ENUMS = frozenset(
    {
        "urn:oasis:names:tc:SAML:2.0:status:Success",
        "urn:oasis:names:tc:SAML:2.0:cm:bearer",
        "urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport",
        "urn:oasis:names:tc:SAML:2.0:ac:classes:Password",
        "urn:oasis:names:tc:SAML:2.0:attrname-format:unspecified",
        "urn:oasis:names:tc:SAML:2.0:attrname-format:basic",
        "urn:oasis:names:tc:SAML:2.0:attrname-format:uri",
        "http://www.w3.org/2000/09/xmldsig#enveloped-signature",
        "http://www.w3.org/2001/04/xmlenc#sha256",
        "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256",
        "http://www.w3.org/2001/10/xml-exc-c14n#",
    }
)


def armed() -> bool:
    return settings.IKI_ENVIRONMENT == "dev" and ARM.exists()


def record(kind: str, data: Any) -> None:  # noqa: ANN401 - sanitized JSON
    """Append one small, already redacted event without involving application logs."""
    line = json.dumps({"kind": kind, "at": time.time_ns(), "data": data}) + "\n"
    if len(line) > MAX_BYTES:
        return
    try:
        if EVENTS.exists() and EVENTS.stat().st_size >= MAX_BYTES:
            return
        descriptor = os.open(EVENTS, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, line.encode())
        finally:
            os.close(descriptor)
    except OSError:
        # Recording is ancillary to the request. The harness checks for its output.
        return


def claims(value: Any, key: str = "", *, pairwise: bool = False) -> Any:  # noqa: ANN401
    if isinstance(value, dict):
        if key == "_claim_names":
            return {"groups": "src1"} if "groups" in value else {}
        if key == "_claim_sources":
            return {f"src{i}": claims(item, "source") for i, item in enumerate(value.values(), 1)}
        if key == "source":
            return {
                k: "https://graph.example.test/fixture" if k == "endpoint" else "[redacted]"
                for k in value
                if k in {"endpoint", "access_token"} and k != "access_token"
            }
        return {
            k if k in CLAIMS else f"claim{i}": claims(item, k, pairwise=pairwise)
            for i, (k, item) in enumerate(value.items(), 1)
            if k not in {"access_token", "refresh_token", "id_token", "client_secret"}
        }
    if isinstance(value, list):
        return [claims(item, key, pairwise=pairwise) for item in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        timestamp = EPOCH + {"exp": 3600, "auth_time": -5}.get(key, 0)
        return type(value)(timestamp if key in {"iat", "exp", "nbf", "auth_time"} else 1)
    if key in {"email", "upn", "preferred_username", "unique_name"}:
        return EMAIL
    if key == "tid":
        return TENANT_ID
    if key == "sub" and pairwise:
        return PAIRWISE_SUBJECT
    if key in {"oid", "sub", "groups"}:
        return OBJECT_ID
    if key in {"aud", "azp"}:
        return CLIENT_ID
    if key == "iss":
        if isinstance(value, str) and value.startswith("https://login.microsoftonline.com/"):
            return f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"
        return "https://idp.example.test"
    if key == "amr" and isinstance(value, str) and value in AMR:
        return value
    if (
        key in {"acrs", "acr"}
        and isinstance(value, str)
        and re.fullmatch(r"c(?:[1-9]|1\d|2[0-5])", value)
    ):
        return value
    return "[redacted]"


def filter_shape(value: str, *, group: bool = False) -> str:
    grammar = FILTER_VALUE.sub("\x00", value)
    if not FILTER_GRAMMAR.fullmatch(grammar):
        return ""
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_.-]*", grammar)
    if any(token.lower() not in FILTER_WORDS for token in tokens):
        return ""

    def placeholder(match: re.Match[str]) -> str:
        field = re.search(
            r"([A-Za-z_][A-Za-z0-9_.]*)[ 	]+(?:eq|ne|co|sw|ew)[ 	]*$",
            value[: match.start()],
            re.I,
        )
        attribute = field.group(1).lower() if field else ""
        if attribute == "externalid":
            return f'"{GROUP_ID if group else OBJECT_ID}"'
        if "@" in match.group():
            return f'"{EMAIL}"'
        if re.fullmatch(r'"[a-fA-F0-9-]{36}"', match.group()):
            ident = GROUP_ID if group and attribute == "id" else USER_ID
            return f'"{ident}"'
        return '"Fixture Group"' if group else '"Fixture Value"'

    return FILTER_VALUE.sub(placeholder, value)


def scim_body(value: Any, key: str = "", *, group: bool = False) -> Any:  # noqa: ANN401
    if isinstance(value, dict):
        target = value.get("path", "")
        target = target if isinstance(target, str) and target in {"active", "externalId"} else ""
        safe: dict[str, Any] = {}
        for index, (name, item) in enumerate(value.items(), 1):
            if name in {"password", "token", "access_token", "client_secret"}:
                continue
            field = name
            if name == "value":
                if key == "members":
                    field = "member"
                elif target:
                    field = target
            placeholder = (
                name
                if name in SCIM_KEYS or SCIM_SCHEMA.fullmatch(name)
                else f"extensionField{index}"
            )
            safe[placeholder] = scim_body(item, field, group=group)
        return safe
    if isinstance(value, list):
        return [scim_body(item, key, group=group) for item in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return type(value)(1)
    if not isinstance(value, str):
        return "[redacted]"
    if key in {"schemas", "op", "type", "active"} and (
        value in SCIM_VALUES or SCIM_SCHEMA.fullmatch(value)
    ):
        return value
    if key == "path":
        return filter_shape(value, group=group) or "extensionField"
    if "@" in value and key in {"userName", "value", "email"}:
        return EMAIL
    if key == "$ref":
        return f"https://iki.example.test/scim/v2/Users/{USER_ID}"
    if key == "member" or value == USER_ID or (key == "value" and group):
        return USER_ID
    if key == "id":
        return GROUP_ID if group else USER_ID
    if key == "externalId":
        return GROUP_ID if group else OBJECT_ID
    if value == "Updated Live Fixture":
        return "Updated Fixture Value"
    if key == "displayName" and group:
        return "Fixture Group"
    return "Fixture Value"


def scim_shape(
    method: str,
    path: str,
    query: str,
    request_headers: dict[str, str],
    body: bytes,
    status: int,
) -> dict[str, Any]:
    root = "/scim/v2/"
    if not path.startswith(root):
        return {}
    resource, _, ident = path[len(root) :].partition("/")
    if resource not in {"Groups", "Users", "Schemas", "ResourceTypes", "ServiceProviderConfig"}:
        return {}
    group = resource == "Groups"
    path = root + resource + (f"/{GROUP_ID if group else USER_ID}" if ident else "")
    query_items = [
        (key, filter_shape(value, group=group) if key == "filter" else value)
        for key, value in parse_qsl(query)
        if key == "filter"
        or (key in {"count", "startIndex"} and value.isascii() and value.isdigit())
    ]
    if query_items:
        path += "?" + urlencode(query_items)
    if len(body) > MAX_BYTES:
        return {}
    try:
        document = json.loads(body) if body else None
    except ValueError:
        return {}
    media = re.compile(r"(?:application/(?:scim\+json|json)(?:; *charset=utf-8)?|\*/\*)", re.I)
    headers = {"authorization": "Bearer [redacted]"}
    for header in ("accept", "content-type", "user-agent", "if-match", "prefer"):
        if value := request_headers.get(header, ""):
            headers[header] = (
                value
                if media.fullmatch(value) or value in {"return=minimal", "return=representation"}
                else "[redacted]"
            )
    return {
        "method": method,
        "path": path,
        "headers": headers,
        "body": scim_body(document, group=group),
        "status": status,
    }


def saml_shape(encoded: str) -> dict[str, Any]:
    if len(encoded) > MAX_BYTES:
        return {}
    try:
        root = etree.fromstring(
            base64.b64decode(encoded, validate=True),
            parser=etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True),
        )
    except (binascii.Error, ValueError, etree.XMLSyntaxError):
        return {}
    if root.getroottree().docinfo.doctype:
        return {}

    def safe_name(name: str, index: int) -> str:
        local = name.partition("}")[2] if name.startswith("{") else name
        namespace = name.partition("}")[0].removeprefix("{") if name.startswith("{") else ""
        if local not in XML_NAMES or (namespace and namespace not in XML_NAMESPACES):
            return f"extension{index}"
        return name

    def safe_value(key: str, value: str) -> str:
        if key == "Name" and SAML_ATTRIBUTE.fullmatch(value):
            return value
        if key == "Format" and NAMEID.fullmatch(value):
            return value
        if value in XML_ENUMS or (key == "Version" and value == "2.0"):
            return value
        return "[redacted]"

    def node(element: Any, index: int = 0) -> dict[str, Any]:  # noqa: ANN401 - lxml element
        tag = safe_name(element.tag, index)
        local = tag.rpartition("}")[2]
        result: dict[str, Any] = {"tag": tag}
        if element.attrib:
            result["attributes"] = {
                safe_name(key, i): safe_value(key, value)
                for i, (key, value) in enumerate(element.attrib.items(), 1)
            }
        if (
            element.text
            and element.text.strip()
            and local
            not in {
                "SignatureValue",
                "DigestValue",
                "X509Certificate",
            }
        ):
            result["text"] = (
                element.text
                if element.text in XML_ENUMS
                else EMAIL
                if local == "NameID" and "@" in element.text
                else "[redacted]"
            )
        if len(element):
            result["children"] = [
                node(child, i) for i, child in enumerate(element, 1) if isinstance(child.tag, str)
            ]
        return result

    return node(root)

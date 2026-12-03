"""Verify federation metadata before selecting an identity provider from it."""

import re
from datetime import datetime
from typing import BinaryIO

import xmlsec
from django.utils import timezone
from lxml import etree  # type: ignore[import-untyped]
from xmlsec import constants as xc

from iki_server.accounts.oidc import DiscoveryError

MD = "{urn:oasis:names:tc:SAML:2.0:metadata}"
DS = "{http://www.w3.org/2000/09/xmldsig#}"
AGGREGATE = MD + "EntitiesDescriptor"
ENTITY = MD + "EntityDescriptor"
MAX_AGGREGATE_BYTES = 128 * 1024 * 1024


def xml_root(xml: str | bytes | BinaryIO) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        if isinstance(xml, str | bytes):
            root = etree.fromstring(xml.encode() if isinstance(xml, str) else xml, parser=parser)
        else:
            root = etree.parse(xml, parser=parser).getroot()
    except (ValueError, etree.XMLSyntaxError):
        raise DiscoveryError("That isn't valid SAML metadata XML.") from None
    if root.getroottree().docinfo.doctype:
        raise DiscoveryError("SAML metadata must not contain a document type declaration.")
    return root


def _check_expiry(node: etree._Element, *, required: bool = False) -> None:
    valid_until = node.get("validUntil")
    if valid_until is None and not required:
        return
    try:
        expiry = datetime.fromisoformat(valid_until or "")
        if expiry.tzinfo is None:
            raise ValueError
    except ValueError:
        raise DiscoveryError("The federation metadata must have a valid expiration date.") from None
    if expiry <= timezone.now():
        raise DiscoveryError("The federation metadata has expired.")


def select_entity(root: etree._Element, entity_id: str, certificate: str) -> etree._Element:
    """Trust one enveloped signature over the metadata root, using only the supplied key."""
    error = "The aggregate's signature did not verify with the pinned federation certificate."
    if root.tag not in (AGGREGATE, ENTITY):
        raise DiscoveryError("Federation metadata must describe one or more SAML entities.")
    root_id = root.get("ID")
    signatures = root.findall(DS + "Signature")
    if (
        not root_id
        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", root_id)
        or len(signatures) != 1
    ):
        raise DiscoveryError(error)
    signature = signatures[0]
    references = signature.findall(f"{DS}SignedInfo/{DS}Reference")
    if (
        len(references) != 1
        or references[0].get("URI") != f"#{root_id}"
        or any(
            node is not root
            and root_id in (node.get("ID"), node.get("{http://www.w3.org/XML/1998/namespace}id"))
            for node in root.iter()
        )
    ):
        raise DiscoveryError(error)

    ctx = xmlsec.SignatureContext()
    # Enveloping and canonicalization cover the whole root. Do not allow filters or external data.
    for transform in (
        xc.TransformEnveloped,
        xc.TransformExclC14N,
        xc.TransformExclC14NWithComments,
        xc.TransformInclC14N,
        xc.TransformInclC14N11,
        xc.TransformSha256,
        xc.TransformSha384,
        xc.TransformSha512,
    ):
        ctx.enable_reference_transform(transform)
    for transform in (
        xc.TransformExclC14N,
        xc.TransformExclC14NWithComments,
        xc.TransformInclC14N,
        xc.TransformInclC14N11,
        xc.TransformRsaSha256,
        xc.TransformRsaSha384,
        xc.TransformRsaSha512,
        xc.TransformEcdsaSha256,
        xc.TransformEcdsaSha384,
        xc.TransformEcdsaSha512,
    ):
        ctx.enable_signature_transform(transform)
    ctx.register_id(root, "ID")
    try:
        ctx.key = xmlsec.Key.from_memory(certificate, xc.KeyDataFormatCertPem)
        ctx.verify(signature)
    except xmlsec.Error:
        raise DiscoveryError(error) from None
    _check_expiry(root, required=True)
    matches = [
        entity
        for entity in root.iter(ENTITY)
        if entity.get("entityID") == entity_id
        and all(parent.tag == AGGREGATE for parent in entity.iterancestors())
    ]
    if len(matches) != 1:
        raise DiscoveryError("The aggregate must contain exactly one entity with that entity ID.")
    entity = matches[0]
    for node in (entity, *entity.iterancestors(AGGREGATE)):
        _check_expiry(node)
    return entity

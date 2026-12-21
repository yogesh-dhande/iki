"""Which provisioned account a person's first sign-in is (ADR 0151).

An account is keyed by the provider's subject identifier (ADR 0023). The one
time Iki links a sign-in to an account by anything else is a person's first
sign-in to the account SCIM provisioned for them, or to the placeholder a
bundle's records named (ADR 0096). It links only by what the identity
provider vouches for, strongest first:

1. **The person's immutable ID at the provider**, as SCIM's ``externalId``:
   OpenID Connect's ``sub`` (Okta's user ID); Microsoft Entra ID's object ID
   (``oid``, in the tenant the provider's issuer names, since Entra's ``sub``
   differs per app); or the SAML subject, or Entra's ``objectidentifier``
   attribute.
2. **The SAML subject, as SCIM's ``userName``**: Entra and Okta send the same
   sign-in name as both by default.
3. **An email address the provider verified**: OpenID Connect's
   ``email_verified`` must be true; a SAML assertion's ``email_verified``
   attribute must be true, or its subject must be the address itself. It
   matches the account's email or SCIM ``userName``.

An address the provider doesn't say it verified links nobody: some providers
let people type in any address. Entra's ``xms_edov`` doesn't count: it says
the address's domain belongs to its owner, not that this person's mailbox is
theirs. So an Entra sign-in over OpenID Connect links by its object ID,
which the identity provider's administrator sends as SCIM's ``externalId``.

Rules 2 and 3 match names, which an organization can give to someone else,
so they link only an active account: a deactivated person's address may now
be a colleague's. When two accounts answer to the same rule, the provider's
data is ambiguous, and nobody is linked.

A placeholder (ADR 0096) is claimed by the same ladder, read against what the
deployment its records came from knew of the person (ADR 0382): an ID the same
provider (the same issuer) gave them there, then an address both providers
verified, or one an admin named for them when reviewing the import. An address
nobody verified, such as the one a personal install's owner typed, claims
nothing. The bundle's own import plan matches people by this ladder too
(:mod:`iki_server.bundles.people`).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from allauth.socialaccount.models import SocialAccount
from django.db.models import Q

from iki_server.accounts.models import IdentityProvider, Kind, User
from iki_server.accounts.oidc import ENTRA_HOSTS

_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

MatchedBy = Literal["external_id", "user_name", "email"]


def entra_tenant(issuer: str) -> str | None:
    """The Entra ID tenant an issuer or entity ID names, such as
    ``https://login.microsoftonline.com/<tenant>/v2.0``; None for any other provider."""
    parts = urlsplit(issuer)
    if parts.scheme != "https" or (parts.hostname or "") not in ENTRA_HOSTS:
        return None
    first = parts.path.strip("/").split("/")[0].lower()
    return first if _GUID.match(first) else None


def truthy(value: Any) -> bool:  # noqa: ANN401 - a claim or attribute
    """A claim that is true: JSON's ``true``, or the string some providers send instead."""
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value.strip().lower() in ("true", "1")


@dataclass(frozen=True)
class Vouched:
    """What the identity provider vouches for about who signed in, beyond the subject."""

    #: The person's immutable IDs at the provider, any of which SCIM may send as externalId.
    ids: frozenset[str] = frozenset()
    #: The SAML subject, which SCIM sends as userName.
    user_name: str = ""
    #: Whether the provider verified the sign-in's email address.
    email_verified: bool = False


def from_oidc(claims: dict[str, Any], provider: IdentityProvider) -> Vouched:
    ids = {str(claims["sub"])} if claims.get("sub") else set()
    tenant = entra_tenant(provider.issuer)
    entra = tenant is not None and str(claims.get("tid", "")).lower() == tenant
    if entra and claims.get("oid"):
        ids.add(str(claims["oid"]).lower())
    return Vouched(ids=frozenset(ids), email_verified=truthy(claims.get("email_verified")))


def from_saml(
    subject: str, data: dict[str, Any], email: str, provider: IdentityProvider
) -> Vouched:
    """``data`` is the response's attributes as :data:`~iki_server.accounts.saml.ATTRIBUTE_MAPPING`
    maps them."""
    ids = {subject} if subject else set()
    if provider.saml_scopes:
        return Vouched(ids=frozenset(ids), email_verified=truthy(data.get("email_verified")))
    tenant = entra_tenant(provider.issuer)
    in_tenant = tenant is not None and str(data.get("tenant_id") or "").lower() == tenant
    if in_tenant and data.get("object_id"):
        ids.add(str(data["object_id"]).lower())
    verified = truthy(data.get("email_verified")) or (
        bool(email) and email.lower() == subject.strip().lower()
    )
    return Vouched(ids=frozenset(ids), user_name=subject, email_verified=verified)


@dataclass(frozen=True)
class Link:
    account: User
    matched_by: MatchedBy


def provisioned_account(vouched: Vouched, email: str) -> Link | None:
    """The provisioned account this sign-in is, by the strongest rule that names exactly one."""
    by_name = Q(is_active=True)  # a name may have passed to someone else
    rules: list[tuple[MatchedBy, Q | None]] = [
        ("external_id", Q(scim_external_id__in=vouched.ids) if vouched.ids else None),
        (
            "user_name",
            by_name & Q(scim_user_name=vouched.user_name) if vouched.user_name else None,
        ),
        (
            "email",
            by_name & (Q(email=email) | Q(scim_user_name=email))
            if email and vouched.email_verified
            else None,
        ),
    ]
    provisioned = User.objects.filter(provisioned_at__isnull=False)
    for matched_by, rule in rules:
        if rule is None:
            continue
        found = list(provisioned.filter(rule)[:2])
        if len(found) == 1:
            return Link(found[0], matched_by)
        if found:
            return None  # ambiguous: two accounts answer to what the provider sent
    return None


def provisioned_by_address(email: str) -> bool:
    """Whether a provisioned account has this address, as its email or SCIM userName."""
    return (
        User.objects.filter(provisioned_at__isnull=False)
        .filter(Q(email=email) | Q(scim_user_name=email))
        .exists()
    )


def identified_at(issuer: str, ids: Iterable[str]) -> Q:
    """People here with one of ``ids`` at the provider whose issuer this is: the subject they
    sign in with, Entra's object ID, SCIM's ``externalId`` (from the enabled provider), or a
    placeholder's ID where it was imported from. Deactivated people too: an ID isn't reused."""
    wanted = sorted({i for i in ids if i})
    if not issuer or not wanted:
        return Q(pk__in=[])
    signed_in = SocialAccount.objects.filter(
        provider__in=IdentityProvider.objects.filter(issuer=issuer).values("provider_id")
    )
    found = Q(pk__in=signed_in.filter(uid__in=wanted).values("user_id"))
    if entra_tenant(issuer) is not None:
        lowered = sorted({i.lower() for i in wanted})
        found |= Q(pk__in=signed_in.filter(extra_data__id_token__oid__in=lowered).values("user_id"))
    if IdentityProvider.objects.filter(is_enabled=True, issuer=issuer).exists():
        found |= Q(scim_external_id__in=wanted)
    return found | _any(_has_id(issuer, one) for one in wanted)


def _has_id(issuer: str, one: str) -> Q:
    """A placeholder whose source knew them by ``one`` at ``issuer``."""
    return Q(imported_identity__contains={"identities": [{"issuer": issuer, "ids": [one]}]})


def known_at(issuer: str, identities: Iterable[dict[str, Any]]) -> bool:
    """Whether someone these ``identities`` name can be claimed by an ID the provider whose
    issuer this is gives (:func:`placeholder_for`'s first rule): it gave them one there."""
    return bool(issuer) and any(i["issuer"] == issuer and i.get("ids") for i in identities)


def placeholder_for(
    provider: IdentityProvider | None, ids: Iterable[str], email: str, email_verified: bool
) -> Link | None:
    """The placeholder (ADR 0096) a person signing in or being provisioned is, by the
    strongest rule that names exactly one (ADR 0382): an ID ``provider`` gave them where the
    placeholder's records came from, then an address ``provider`` verified that the source's
    provider verified too, or that an admin named for them. Never an unverified address."""
    placeholders = User.objects.filter(kind=Kind.PERSON, is_active=False).exclude(imported_from="")
    wanted = sorted({i for i in ids if i})
    rules: list[tuple[MatchedBy, Q | None]] = [
        (
            "external_id",
            _any(_has_id(provider.issuer, one) for one in wanted)
            if provider is not None and wanted
            else None,
        ),
        (
            "email",
            Q(imported_identity__claimable_by__iexact=email) if email and email_verified else None,
        ),
    ]
    for matched_by, rule in rules:
        if rule is None:
            continue
        found = list(placeholders.filter(rule)[:2])
        if len(found) == 1:
            return Link(found[0], matched_by)
        if found:
            return None  # ambiguous: two placeholders answer to it
    return None


def _any(conditions: Iterable[Q]) -> Q:
    found = Q(pk__in=[])
    for condition in conditions:
        found |= condition
    return found

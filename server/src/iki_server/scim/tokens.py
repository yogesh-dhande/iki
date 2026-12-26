"""Creating, rotating, revoking and checking SCIM bearer tokens."""

import hashlib
import secrets
from datetime import datetime, timedelta
from uuid import UUID

from django.db import connection, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.org.services import Refused
from iki_server.scim.models import ScimToken

PREFIX = "iki_scim_"
DEFAULT_OVERLAP_HOURS = 24
MAX_OVERLAP_HOURS = 72
#: ``last_used_at`` is written at most this often, not on every request.
USE_RESOLUTION = timedelta(minutes=1)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def live(at: datetime | None = None) -> QuerySet[ScimToken]:
    """The approved tokens that still work."""
    return ScimToken.objects.filter(revoked_at__isnull=True, approved_at__isnull=False).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=at or timezone.now())
    )


def pending() -> QuerySet[ScimToken]:
    """Tokens made and waiting for a second Org Admin's approval."""
    return ScimToken.objects.filter(revoked_at__isnull=True, approved_at__isnull=True)


def scim_enabled() -> bool:
    """SCIM provisioning is on while any token is live."""
    return live().exists()


def _lock() -> None:
    """Serialize changes even when no token exists yet."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ["iki.scim.tokens"])


@transaction.atomic
def create(*, by: User, overlap_hours: int = DEFAULT_OVERLAP_HOURS) -> str:
    """Returns a new token, shown once. It works once another Org Admin approves it
    (:func:`approve`), which schedules the previous token's expiry ``overlap_hours`` later."""
    if not 1 <= overlap_hours <= MAX_OVERLAP_HOURS:
        raise Refused(f"Choose an overlap from 1 to {MAX_OVERLAP_HOURS} hours.")
    _lock()
    now = timezone.now()
    if pending().exists():
        raise Refused("A token is waiting for approval. Approve or revoke it first.")
    if live(now).count() > 1:
        raise Refused("Revoke one token or wait for it to expire before rotating again.")
    secret = PREFIX + secrets.token_urlsafe(32)
    record = ScimToken.objects.create(
        token_hash=_hash(secret),
        hint=secret[-4:],
        created_by=by,
        created_at=now,
        overlap_hours=overlap_hours,
    )
    audit.record("scim.token_created", actor=by, target=record)
    return secret


@transaction.atomic
def approve(token_id: UUID, *, by: User) -> ScimToken:
    """Makes a waiting token work. Whoever made it can't approve it: a token lets its
    holder say who everyone is, so it takes two Org Admins, as a setup build that asks
    for approval takes two Compute admins (ADR 0075)."""
    _lock()
    now = timezone.now()
    token = pending().filter(pk=token_id).first()
    if token is None:
        raise Refused("That token isn't waiting for approval.")
    if token.created_by_id == by.pk:
        raise Refused("Another Org Admin approves it: you made it.")
    current = list(live(now))
    if len(current) > 1:
        raise Refused("Revoke one token or wait for it to expire before rotating again.")
    token.approved_by = by
    token.approved_at = now
    token.save(update_fields=["approved_by", "approved_at"])
    audit.record("scim.token_approved", actor=by, target=token)
    if current:
        (previous,) = current
        expires = now + timedelta(hours=token.overlap_hours)
        if previous.expires_at is None or expires < previous.expires_at:
            previous.expires_at = expires
            previous.save(update_fields=["expires_at"])
        audit.record(
            "scim.token_rotated",
            actor=by,
            target=previous,
            data={"expires_at": previous.expires_at.isoformat(), "replacement": str(token.pk)},
        )
    return token


def _revoke(token: ScimToken, *, by: User, at: datetime) -> None:
    token.revoked_at = at
    token.save(update_fields=["revoked_at"])
    audit.record("scim.token_revoked", actor=by, target=token)


@transaction.atomic
def revoke(token_id: UUID, *, by: User) -> bool:
    """Revokes a live token, or one waiting for approval."""
    _lock()
    now = timezone.now()
    current = (live(now) | pending()).filter(pk=token_id).first()
    if current is None:
        return False
    _revoke(current, by=by, at=now)
    return True


@transaction.atomic
def disable(*, by: User) -> None:
    _lock()
    now = timezone.now()
    for token in live(now) | pending():
        _revoke(token, by=by, at=now)


def authenticate(header: str) -> ScimToken | None:
    """The live token named by an ``Authorization: Bearer`` header, or None."""
    scheme, _, value = header.partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value.startswith(PREFIX) or len(value) > 200:
        return None
    now = timezone.now()
    token = live(now).filter(token_hash=_hash(value)).first()
    if token is None:
        return None
    cutoff = now - USE_RESOLUTION
    if token.last_used_at is None or token.last_used_at <= cutoff:
        updated = (
            live(now)
            .filter(Q(last_used_at__isnull=True) | Q(last_used_at__lte=cutoff), pk=token.pk)
            .update(last_used_at=now)
        )
        if updated:
            token.last_used_at = now
    return token

"""Verify workload identity against an operator-configured OIDC trust."""

import json
import time
from functools import lru_cache
from typing import Any

import jwt
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from iki_server.accounts import oidc
from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.org.services import Refused
from iki_server.runs.models import RegistrationToken, WorkerFederation

_ALGORITHMS = ("RS256", "ES256")
_KEYS_TTL = 300


class InvalidIdentity(Exception):  # noqa: N818 - follows the identity-provider error
    pass


@lru_cache(maxsize=64)
def _keyset(url: str, _window: int) -> dict[str, Any]:
    try:
        data = oidc.fetch(
            url,
            accept="application/json",
            what="workload signing keys",
            redirect_hint="Enter the issuer's published JWKS URL.",
        )
        keys = json.loads(data)
        if not isinstance(keys, dict) or not isinstance(keys.get("keys"), list):
            raise ValueError
    except (oidc.DiscoveryError, ValueError):
        raise InvalidIdentity from None
    return keys


def verify(federation: WorkerFederation, identity: str) -> None:
    if federation.revoked_at is not None or not identity or len(identity) > 12_000:
        raise InvalidIdentity
    try:
        header = jwt.get_unverified_header(identity)
        algorithm, kid = header.get("alg"), header.get("kid")
        if algorithm not in _ALGORITHMS or not isinstance(kid, str) or not 1 <= len(kid) <= 256:
            raise InvalidIdentity
        keys = _keyset(federation.keys_url, int(time.monotonic()) // _KEYS_TTL)
        candidates = [
            candidate
            for candidate in keys["keys"]
            if isinstance(candidate, dict)
            and candidate.get("kid") == kid
            and candidate.get("use") in (None, "sig")
            and candidate.get("alg") in (None, algorithm)
            and candidate.get("kty") == ("RSA" if algorithm == "RS256" else "EC")
        ]
        if len(candidates) != 1:
            raise InvalidIdentity
        key = jwt.PyJWK.from_dict(candidates[0], algorithm=algorithm)
        claims = jwt.decode(
            identity,
            key.key,
            algorithms=[algorithm],
            issuer=federation.issuer,
            audience=federation.audience,
            leeway=15,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
        if claims["sub"] != federation.subject:
            raise InvalidIdentity
    except (jwt.PyJWTError, ValueError, TypeError):
        raise InvalidIdentity from None


@transaction.atomic
def create(
    registration: RegistrationToken,
    *,
    issuer: str,
    keys_url: str,
    audience: str,
    subject: str,
    by: User,
) -> WorkerFederation:
    allow_http = not settings.HTTPS
    for field, url in (("issuer", issuer), ("keys_url", keys_url)):
        try:
            oidc.check_url(url, allow_http=allow_http, what=field)
        except (ValueError, oidc.DiscoveryError) as exc:
            raise Refused(str(exc), field=field) from None
    if registration.revoked_at is not None:
        raise Refused("Choose an active worker registration token.", field="registration")
    federation = WorkerFederation.objects.create(
        registration=registration,
        issuer=issuer,
        keys_url=keys_url,
        audience=audience,
        subject=subject,
        created_by=by,
    )
    audit.record(
        "worker_federation.created",
        actor=by,
        target=federation,
        data={
            "issuer": issuer,
            "audience": audience,
            "subject": subject,
            "registration": str(registration.pk),
            "keys_url": keys_url,
        },
    )
    return federation


@transaction.atomic
def revoke(federation: WorkerFederation, *, by: User) -> WorkerFederation:
    locked = WorkerFederation.objects.select_for_update().get(pk=federation.pk)
    if locked.revoked_at is None:
        locked.revoked_at = timezone.now()
        locked.save(update_fields=["revoked_at"])
        audit.record("worker_federation.revoked", actor=by, target=locked)
    return locked

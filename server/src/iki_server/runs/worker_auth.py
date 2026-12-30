"""Key-bound access to the worker API (RFC 7523, RFC 7638 and RFC 9449)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import UUID

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from iki_server.audit import log as audit
from iki_server.runs import worker_federation
from iki_server.runs.models import Worker, WorkerAdmission, WorkerProof
from iki_server.web.ratelimit import client_key

ACCESS_SECONDS = 300
PROOF_SECONDS = 60
CLOCK_TOLERANCE = 15
DUPLICATE_WINDOW = timedelta(minutes=2)
ACCESS_PREFIX = "iki_wat_"
_SALT = "iki.worker-access.v1"
_JTI = re.compile(r"[A-Za-z0-9_-]{16,128}\Z")
_COORDINATE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_HOST = re.compile(r"[^\x00-\x1f\x7f]{1,200}\Z")


class ProofError(Exception):
    """The request could not prove possession of its public key."""


class AdmissionRequired(Exception):  # noqa: N818 - the machine is waiting for approval
    def __init__(self, admission: str) -> None:
        super().__init__(admission)
        self.admission = admission


def sha256(value: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(value).digest()).decode().rstrip("=")


@dataclass(frozen=True)
class Key:
    jwk: dict[str, str]
    public: ec.EllipticCurvePublicKey
    fingerprint: str

    @classmethod
    def read(cls, jwk: Any) -> Key:  # noqa: ANN401 - untrusted JSON
        if not isinstance(jwk, dict) or set(jwk) != {"kty", "crv", "x", "y"}:
            raise ProofError
        if jwk["kty"] != "EC" or jwk["crv"] != "P-256":
            raise ProofError
        coordinates = []
        for coordinate in (jwk["x"], jwk["y"]):
            if not isinstance(coordinate, str) or not _COORDINATE.fullmatch(coordinate):
                raise ProofError
            try:
                raw = base64.urlsafe_b64decode(coordinate + "=")
            except binascii.Error:
                raise ProofError from None
            if base64.urlsafe_b64encode(raw).decode().rstrip("=") != coordinate:
                raise ProofError
            coordinates.append(int.from_bytes(raw, "big"))
        try:
            x, y = coordinates
            public = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
        except ValueError:
            raise ProofError from None
        canonical = json.dumps(jwk, sort_keys=True, separators=(",", ":")).encode()
        return cls(jwk, public, sha256(canonical))


def _header(encoded: str, typ: str) -> dict[str, Any]:
    if not encoded or len(encoded) > 4096:
        raise ProofError
    try:
        header = jwt.get_unverified_header(encoded)
    except (jwt.PyJWTError, ValueError):
        raise ProofError from None
    if (
        header.get("alg") != "ES256"
        or header.get("typ") != typ
        or any(key in header for key in ("crit", "jku", "x5u", "x5c"))
    ):
        raise ProofError
    return header


def _claims(encoded: str, key: Key) -> dict[str, Any]:
    try:
        return jwt.decode(
            encoded,
            key.public,
            algorithms=["ES256"],
            options={"verify_aud": False, "verify_iat": False, "verify_exp": False},
        )
    except (jwt.PyJWTError, ValueError):
        raise ProofError from None


def _fresh(claims: dict[str, Any], now: datetime) -> int:
    issued, jti = claims.get("iat"), claims.get("jti")
    if type(issued) is not int or not isinstance(jti, str) or not _JTI.fullmatch(jti):
        raise ProofError
    if not -CLOCK_TOLERANCE <= now.timestamp() - issued <= PROOF_SECONDS:
        raise ProofError
    return issued


def _spend(key: Key, claims: dict[str, Any], now: datetime) -> None:
    digest = hashlib.sha256(f"{key.fingerprint}:{claims['jti']}".encode()).hexdigest()
    try:
        with transaction.atomic():
            WorkerProof.objects.create(
                pk=digest, expires_at=now + timedelta(seconds=PROOF_SECONDS + CLOCK_TOLERANCE)
            )
    except IntegrityError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "23505":
            raise
        raise ProofError from None


def _uri(value: str) -> str:
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ProofError from None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
    ):
        raise ProofError
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if port is not None and (parts.scheme, port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def request_uri(request: HttpRequest) -> str:
    return _uri(request.build_absolute_uri(request.path))


@dataclass(frozen=True)
class Proof:
    key: Key
    host: str


def proof(
    request: HttpRequest,
    *,
    token: str = "",
    body: bytes | None = None,
    expected: str = "",
) -> Proof:
    """Validate the DPoP header and atomically spend its identifier."""
    signed = request.headers.get("DPoP", "")
    key = Key.read(_header(signed, "dpop+jwt").get("jwk"))
    if expected and not constant_time_compare(expected, key.fingerprint):
        raise ProofError
    claims = _claims(signed, key)
    uri, host = claims.get("htu"), claims.get("host")
    if (
        claims.get("htm") != request.method
        or not isinstance(uri, str)
        or _uri(uri) != request_uri(request)
        or not isinstance(host, str)
        or not _HOST.fullmatch(host)
    ):
        raise ProofError
    if token and claims.get("ath") != sha256(token.encode()):
        raise ProofError
    if body is not None and claims.get("bht") != sha256(body):
        raise ProofError
    now = timezone.now()
    _fresh(claims, now)
    _spend(key, claims, now)
    return Proof(key, host)


def verify_assertion(signed: str, key: Key, *, audience: str, worker_id: UUID) -> None:
    _header(signed, "JWT")
    claims = _claims(signed, key)
    now = timezone.now()
    issued = _fresh(claims, now)
    expiry = claims.get("exp")
    identity = str(worker_id)
    if (
        claims.get("iss") != identity
        or claims.get("sub") != identity
        or claims.get("aud") != audience
        or type(expiry) is not int
        or not issued < expiry <= issued + PROOF_SECONDS
        or expiry <= now.timestamp()
    ):
        raise ProofError
    _spend(key, claims, now)


@dataclass(frozen=True)
class Enrollment:
    received: Proof
    hostname: str
    operating_system: str
    source_ip: str | None
    certificate_fingerprint: str

    def fields(self, now: datetime) -> dict[str, Any]:
        return {
            "public_key": self.received.key.jwk,
            "key_fingerprint": self.received.key.fingerprint,
            "key_created_at": now,
            "hostname": self.hostname,
            "operating_system": self.operating_system,
            "source_ip": self.source_ip,
            "certificate_fingerprint": self.certificate_fingerprint,
            "host_contact": {"host": self.received.host},
        }


def enroll(
    request: HttpRequest, *, bearer: str, hostname: str, operating_system: str
) -> Enrollment:
    received = proof(request, token=bearer, body=request.body)
    return Enrollment(received, hostname, operating_system, ip(request), certificate(request))


def ip(request: HttpRequest) -> str | None:
    try:
        address = ipaddress.ip_address(client_key(request))
    except ValueError:
        return None
    return str(address)


def certificate(request: HttpRequest) -> str:
    """Bind a certificate the ingress already verified against its configured CA."""
    forwarded = request.headers.get("X-Iki-Worker-Certificate", "")
    secret = settings.IKI_WORKER_CERT_PROXY_SECRET
    if (
        forwarded
        and secret
        and constant_time_compare(request.headers.get("X-Iki-Worker-Cert-Proxy", ""), secret)
    ):
        if len(forwarded) > 15000:
            raise ProofError
        try:
            cert = x509.load_pem_x509_certificate(unquote(forwarded).encode())
        except ValueError:
            raise ProofError from None
        now = timezone.now()
        if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
            raise ProofError
        return cert.fingerprint(hashes.SHA256()).hex()
    if settings.IKI_WORKER_REQUIRE_CLIENT_CERT:
        raise ProofError
    return ""


def check_certificate(request: HttpRequest, worker: Worker) -> None:
    seen = certificate(request)
    if not constant_time_compare(worker.certificate_fingerprint, seen):
        raise ProofError


def access_token(worker: Worker) -> str:
    return ACCESS_PREFIX + signing.dumps(
        {"sub": str(worker.pk), "jkt": worker.key_fingerprint},
        salt=_SALT,
    )


def _token_worker(value: str, *, collection_only: bool | None) -> Worker:
    if not value.startswith(ACCESS_PREFIX) or len(value) > 1024:
        raise ProofError
    try:
        data = signing.loads(value.removeprefix(ACCESS_PREFIX), salt=_SALT, max_age=ACCESS_SECONDS)
        worker_id = UUID(data["sub"])
    except (signing.BadSignature, TypeError, ValueError, KeyError):
        raise ProofError from None
    matching = Worker.objects.select_related("launch").filter(
        pk=worker_id,
        admission=WorkerAdmission.APPROVED,
        revoked_at__isnull=True,
        federation__revoked_at__isnull=True,
    )
    if collection_only is not None:
        matching = matching.filter(collection_only=collection_only)
    worker = matching.first()
    if worker is None or data.get("jkt") != worker.key_fingerprint:
        raise ProofError
    return worker


def contact(worker: Worker, host: str, *, now: datetime) -> None:
    """Record contact and flag a key used by different host identifiers in one window."""
    last_host = worker.host_contact.get("host")
    from iki_server.runs.workers import SEEN_RESOLUTION

    if last_host == host and now - worker.last_seen_at < SEEN_RESOLUTION:
        return
    with transaction.atomic():
        locked = Worker.objects.select_for_update().get(pk=worker.pk)
        if (
            locked.revoked_at is not None
            or locked.admission != WorkerAdmission.APPROVED
            or locked.key_fingerprint != worker.key_fingerprint
        ):
            raise ProofError
        previous = locked.host_contact.get("host")
        if previous and previous != host and now - locked.last_seen_at < DUPLICATE_WINDOW:
            if locked.duplicate_key_at is None or now - locked.duplicate_key_at > DUPLICATE_WINDOW:
                audit.record(
                    "worker.key_seen_on_two_hosts",
                    target=locked,
                    data={"first": previous, "second": host, "fingerprint": locked.key_fingerprint},
                )
            locked.duplicate_key_at = now
        locked.host_contact = {"host": host}
        locked.last_seen_at = max(now, locked.last_seen_at)
        locked.save(update_fields=["host_contact", "duplicate_key_at", "last_seen_at"])
        worker.last_seen_at = locked.last_seen_at


def authenticate(request: HttpRequest, *, collection_only: bool | None = False) -> Worker | None:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "dpop":
        return None
    try:
        worker = _token_worker(token, collection_only=collection_only)
        received = proof(request, token=token, expected=worker.key_fingerprint)
        check_certificate(request, worker)
        contact(worker, received.host, now=timezone.now())
    except ProofError:
        return None
    return worker


def exchange(request: HttpRequest, worker_id: UUID, assertion: str, identity: str = "") -> str:
    worker = (
        Worker.objects.select_related("federation")
        .filter(pk=worker_id, revoked_at__isnull=True, federation__revoked_at__isnull=True)
        .first()
    )
    if worker is None or not worker.key_fingerprint:
        raise ProofError
    received = proof(request, expected=worker.key_fingerprint)
    verify_assertion(assertion, received.key, audience=request_uri(request), worker_id=worker_id)
    if worker.federation is not None:
        try:
            worker_federation.verify(worker.federation, identity)
        except worker_federation.InvalidIdentity:
            raise ProofError from None
    elif identity:
        raise ProofError
    check_certificate(request, worker)
    if worker.admission != WorkerAdmission.APPROVED:
        raise AdmissionRequired(worker.admission)
    contact(worker, received.host, now=timezone.now())
    return access_token(worker)


def rotate(
    request: HttpRequest,
    worker: Worker,
    *,
    new_key: Key,
    authorization: str,
    possession: str,
) -> Worker:
    if new_key.fingerprint == worker.key_fingerprint:
        raise ProofError
    audience = f"{request_uri(request)}#{new_key.fingerprint}"
    verify_assertion(
        authorization, Key.read(worker.public_key), audience=audience, worker_id=worker.pk
    )
    verify_assertion(possession, new_key, audience=audience, worker_id=worker.pk)
    with transaction.atomic():
        locked = Worker.objects.select_for_update().get(pk=worker.pk)
        if (
            locked.revoked_at is not None
            or locked.admission != WorkerAdmission.APPROVED
            or locked.key_fingerprint != worker.key_fingerprint
        ):
            raise ProofError
        old = locked.key_fingerprint
        locked.key_fingerprint = new_key.fingerprint
        locked.public_key = new_key.jwk
        locked.key_created_at = timezone.now()
        locked.save(update_fields=["key_fingerprint", "public_key", "key_created_at"])
        audit.record(
            "worker.key_rotated",
            target=locked,
            data={"previous_fingerprint": old, "fingerprint": new_key.fingerprint},
        )
    return locked


def prune() -> int:
    old = WorkerProof.objects.filter(expires_at__lt=timezone.now()).values("pk")[:5000]
    deleted, _ = WorkerProof.objects.filter(pk__in=old).delete()
    return deleted

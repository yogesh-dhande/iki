"""Real API tests for admission and worker proof-of-possession."""

from datetime import timedelta
from typing import Any
from urllib.parse import quote

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from django.test import override_settings
from django.utils import timezone
from org_world import World, build_world
from test_api_entities import api_as
from test_self_hosted import second_compute_admin
from test_workers import ROOMY, WorkerClient, registration

from iki_server.audit.models import AuditEvent
from iki_server.runs import worker_auth, workers
from iki_server.runs.models import Worker, WorkerAdmission

pytestmark = pytest.mark.django_db

REGISTER = {"name": "Machine", "capacity": ROOMY, "version": "0.1.0", "plugins": []}
MATCHED = {"reason": "Fingerprint matches the one the machine printed"}


def token(world: World, *, automatic: bool = False, collector: bool = False) -> tuple[str, str]:
    """A self-hosted token, as a Compute admin makes it; or, ``automatic``, one that
    approves its machines, as only the operator's do: for tests of keys, not approval."""
    if automatic:
        made, value = workers.create_registration(
            label="Instrument room",
            tier="self_hosted",
            by=None,
            scope=workers.make_scope([world.team.pk], []),
            collection_only=collector,
            auto_approve=True,
        )
        return str(made.pk), value
    # Another Compute admin makes it, so the one the tests act as can approve its machines.
    response = api_as(world, second_compute_admin(world)).post(
        "/compute/registration-tokens",
        {
            "label": "Instrument room",
            "tier": "self_hosted",
            "teams": [str(world.team.pk)],
            "collection_only": collector,
        },
    )
    assert response.status_code == 201
    return response.json()["id"], response.json()["token"]


def enroll(value: str, **facts: Any) -> tuple[WorkerClient, dict[str, Any]]:
    response = WorkerClient(value).post("/register", {**REGISTER, **facts})
    assert response.status_code == 201, response.content
    result = response.json()
    return WorkerClient(result["id"]), result


def test_registration_is_pending_until_the_compute_admin_approves_the_fingerprint() -> None:
    world = build_world()
    _, value = token(world)
    pc, result = enroll(value)
    assert result["admission"] == "pending"
    assert "token" not in result
    assert pc.exchange().status_code == 403
    editor = api_as(world, "editor")
    assert editor.post(f"/compute/workers/{result['id']}/approve", MATCHED).status_code == 403
    admin = api_as(world, "compute_admin")
    [pending] = admin.get("/compute/workers", admission="pending").json()["items"]
    assert pending["key_fingerprint"] == result["key_fingerprint"]
    assert pending["hostname"] == "test-host"
    assert pending["operating_system"] == "linux"
    assert pending["enrollment"] == "machine_key"
    assert pending["registration_label"] == "Instrument room"
    # Every decision says why, for the audit log.
    approve = f"/compute/workers/{result['id']}/approve"
    assert admin.post(approve, {}).status_code == 422
    blank = admin.post(approve, {"reason": "   "})
    assert blank.status_code == 422
    said = "Say why, for the audit log."
    assert blank.json()["errors"] == [{"pointer": "#/reason", "detail": said}]
    assert pc.exchange().status_code == 403
    assert admin.post(approve, MATCHED).status_code == 200
    assert pc.call("GET", "/me").status_code == 200
    approved = AuditEvent.objects.get(action="worker.approved", actor=world.users["compute_admin"])
    assert approved.data["reason"] == MATCHED["reason"]
    assert approved.target_id == result["id"]


def test_rejection_bulk_approval_and_cap_share_admission_rules() -> None:
    world = build_world()
    batch, value = token(world)
    admin = api_as(world, "compute_admin")
    org = api_as(world, "org_admin")
    one, a = enroll(value, name="One")
    two, b = enroll(value, name="Two")
    three, c = enroll(value, name="Three")
    unknown = {"reason": "Not a machine we know"}
    assert admin.post(f"/compute/workers/{c['id']}/reject", {}).status_code == 422
    assert admin.post(f"/compute/workers/{c['id']}/reject", unknown).json()["status"] == "rejected"
    rejected = AuditEvent.objects.get(action="worker.rejected")
    assert rejected.data["reason"] == unknown["reason"]
    assert org.put("/compute/worker-fleet", {"max_self_hosted": 1}).status_code == 200
    bulk = f"/compute/registration-tokens/{batch}/approve-workers"
    compared = {**MATCHED, "workers": [a["id"], b["id"]]}
    assert admin.post(bulk, {"workers": compared["workers"]}).status_code == 422
    # The whole batch fits the cap or stays pending.
    assert admin.post(bulk, compared).status_code == 409
    assert one.exchange().status_code == two.exchange().status_code == 403
    assert admin.post(f"/compute/workers/{a['id']}/approve", MATCHED).status_code == 200
    assert admin.post(f"/compute/workers/{b['id']}/approve", MATCHED).status_code == 409
    assert WorkerClient(value).post("/register", REGISTER).status_code == 409
    assert one.exchange().status_code == 200
    assert three.exchange().status_code == 403


def test_a_batch_approves_only_the_machines_the_admin_compared() -> None:
    world = build_world()
    batch, value = token(world)
    admin = api_as(world, "compute_admin")
    one, a = enroll(value, name="One")
    bulk = f"/compute/registration-tokens/{batch}/approve-workers"
    # A machine that registers after the admin looked waits for its own comparison.
    two, b = enroll(value, name="Two")
    assert admin.post(bulk, {**MATCHED, "workers": [a["id"]]}).json() == {"approved": 1}
    assert one.exchange().status_code == 200
    assert two.exchange().status_code == 403
    # One that's no longer waiting (approved, rejected, or another token's) refuses them all.
    _, other_value = token(world)
    _, c = enroll(other_value, name="Elsewhere")
    stale = admin.post(bulk, {**MATCHED, "workers": [b["id"], c["id"]]})
    assert stale.status_code == 409
    assert "Look at them again" in stale.json()["detail"]
    assert two.exchange().status_code == 403
    assert admin.post(bulk, {**MATCHED, "workers": [a["id"]]}).status_code == 409
    event = AuditEvent.objects.get(action="worker.approved", target_id=a["id"])
    assert (event.data["bulk"], event.data["reason"]) == (True, MATCHED["reason"])


def test_the_access_token_alone_is_useless_and_the_same_proof_is_spent_once() -> None:
    world = build_world()
    _, value = token(world, automatic=True)
    pc, worker = enroll(value)
    access = pc.exchange().json()["access_token"]
    credential = {"Authorization": f"DPoP {access}"}
    uri = "https://testserver/worker/v1/me"
    ath = worker_auth.sha256(access.encode())
    forged = pc.proof(pc.key(), "GET", uri, ath=ath)
    key = pc.identities[worker["id"]]
    real = pc.proof(key, "GET", uri, ath=ath)
    client = pc.client
    assert client.get("/worker/v1/me", secure=True, headers=credential).status_code == 401
    assert (
        client.get("/worker/v1/me", secure=True, headers={**credential, "DPoP": forged}).status_code
        == 401
    )
    valid = {**credential, "DPoP": real}
    assert client.get("/worker/v1/me", secure=True, headers=valid).status_code == 200
    assert client.get("/worker/v1/me", secure=True, headers=valid).status_code == 401
    assert pc.exchange(exp=int(timezone.now().timestamp()) - 1).status_code == 401


def test_rotation_requires_both_keys_then_refuses_the_previous_key_and_tokens() -> None:
    world = build_world()
    _, value = token(world, automatic=True)
    pc, made = enroll(value)
    previous_access = pc.exchange().json()["access_token"]
    previous = pc.identities[pc.credential]
    replacement = pc.key()
    public = pc.jwk(replacement)
    fingerprint = worker_auth.Key.read(public).fingerprint
    audience = f"https://testserver/worker/v1/keys/rotate#{fingerprint}"
    payload = {
        "public_key": public,
        "authorization": pc.assertion(previous, pc.credential, audience),
        "possession": pc.assertion(pc.key(), pc.credential, audience),
    }
    assert pc.post("/keys/rotate", payload).status_code == 401
    payload["authorization"] = pc.assertion(previous, pc.credential, audience)
    payload["possession"] = pc.assertion(replacement, pc.credential, audience)
    rotated = pc.post("/keys/rotate", payload)
    assert rotated.status_code == 200, rotated.content
    assert rotated.json()["key_fingerprint"] == fingerprint
    assert pc.exchange().status_code == 401
    uri = "https://testserver/worker/v1/me"
    assertion = pc.proof(replacement, "GET", uri, ath=worker_auth.sha256(previous_access.encode()))
    assert (
        pc.client.get(
            "/worker/v1/me",
            secure=True,
            headers={"Authorization": f"DPoP {previous_access}", "DPoP": assertion},
        ).status_code
        == 401
    )
    pc.identities[made["id"]] = replacement
    assert pc.exchange().status_code == 200


def test_revocation_key_duplication_and_quarantine() -> None:
    world = build_world()
    _, value = token(world, automatic=True)
    pc, made = enroll(value)
    response = pc.exchange()
    access = response.json()["access_token"]
    uri = "https://testserver/worker/v1/me"
    key = pc.identities[made["id"]]
    proof = pc.proof(key, "GET", uri, host="other-machine", ath=worker_auth.sha256(access.encode()))
    assert (
        pc.client.get(
            "/worker/v1/me", secure=True, headers={"Authorization": f"DPoP {access}", "DPoP": proof}
        ).status_code
        == 200
    )
    worker = Worker.objects.get(pk=pc.credential)
    assert worker.duplicate_key_at is not None
    assert AuditEvent.objects.filter(action="worker.key_seen_on_two_hosts").exists()
    Worker.objects.filter(pk=worker.pk).update(last_seen_at=timezone.now() - timedelta(days=31))
    assert workers.quarantine_silent() == 1
    worker.refresh_from_db()
    assert worker.admission == WorkerAdmission.QUARANTINED
    assert pc.exchange().status_code == 403
    workers.revoke_worker(worker, by=world.users["compute_admin"])
    assert pc.exchange().status_code == 401


def test_a_quarantined_worker_is_released_with_a_reason_and_revoked_with_one() -> None:
    world = build_world()
    _, value = token(world, automatic=True)
    pc, made = enroll(value)
    assert pc.exchange().status_code == 200
    Worker.objects.filter(pk=pc.credential).update(last_seen_at=timezone.now() - timedelta(days=31))
    assert workers.quarantine_silent() == 1
    admin = api_as(world, "compute_admin")
    [listed] = admin.get("/compute/workers", admission="quarantined").json()["items"]
    assert listed["status"] == "quarantined"
    back = {"reason": "Instrument PC was off for the lab move"}
    released = admin.post(f"/compute/workers/{made['id']}/approve", back)
    assert released.status_code == 200, released.content
    assert released.json()["status"] == "online"
    assert pc.exchange().status_code == 200
    # Released, not approved again: the log says which.
    event = AuditEvent.objects.get(action="worker.released")
    assert (event.actor, event.target_id, event.data["reason"]) == (
        world.users["compute_admin"],
        made["id"],
        back["reason"],
    )
    assert not AuditEvent.objects.filter(
        action="worker.approved", target_id=made["id"], actor=world.users["compute_admin"]
    ).exists()
    revoke = f"/compute/workers/{made['id']}/revoke"
    assert admin.post(revoke, {"reason": " "}).status_code == 422
    assert pc.exchange().status_code == 200
    gone = {"reason": "PC decommissioned"}
    assert admin.post(revoke, gone).json()["status"] == "revoked"
    assert AuditEvent.objects.get(action="worker.revoked").data == gone


def test_silent_backend_registration_is_quarantined_too() -> None:
    world = build_world()
    pod, _ = enroll(registration(world))
    assert pod.exchange().status_code == 200
    Worker.objects.filter(pk=pod.credential).update(
        last_seen_at=timezone.now() - timedelta(days=31)
    )
    assert workers.quarantine_silent() == 1
    assert pod.exchange().status_code == 403


def test_collection_key_cannot_lease_and_compute_key_cannot_collect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iki_server.realtime import views

    monkeypatch.setattr(views, "close_old_connections", lambda: None)
    world = build_world()
    _, value = token(world, automatic=True, collector=True)
    collector, _ = enroll(value, collection_only=True)
    assert collector.lease().status_code == 401
    assert collector.call("GET", "/collection/rules").status_code == 200
    _, value = token(world, automatic=True)
    compute, _ = enroll(value)
    assert compute.call("GET", "/collection/rules").status_code == 401


def test_configured_oidc_workloads_enroll_without_a_registration_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    import jwt

    from iki_server.accounts import oidc

    world = build_world()
    registration_id, _ = token(world, automatic=True)
    issuer_key = WorkerClient.key()
    issuer = "https://identity.example.test"
    audience = "iki-worker"
    subject = "system:serviceaccount:lab:instrument-reader"
    jwk = {**WorkerClient.jwk(issuer_key), "kid": "fixture-issuer", "use": "sig"}
    monkeypatch.setattr(
        oidc, "fetch", lambda *_args, **_kwargs: json.dumps({"keys": [jwk]}).encode()
    )
    org = api_as(world, "org_admin")
    federation = org.post(
        "/compute/worker-federations",
        {
            "registration_id": registration_id,
            "issuer": issuer,
            "keys_url": f"{issuer}/jwks",
            "audience": audience,
            "subject": subject,
        },
    )
    assert federation.status_code == 201, federation.content

    issued = int(timezone.now().timestamp())
    identity = jwt.encode(
        {"iss": issuer, "aud": audience, "sub": subject, "iat": issued, "exp": issued + 300},
        issuer_key,
        algorithm="ES256",
        headers={"kid": "fixture-issuer"},
    )
    key = WorkerClient.key()
    body = {
        **REGISTER,
        "hostname": "fixture-pod",
        "operating_system": "linux",
        "federation_id": federation.json()["id"],
        "identity": identity,
    }
    raw = json.dumps(body)
    client = WorkerClient("unused").client
    proof = WorkerClient.proof(
        key,
        "POST",
        "https://testserver/worker/v1/federate",
        bht=worker_auth.sha256(raw.encode()),
        ath=worker_auth.sha256(identity.encode()),
    )
    enrolled = client.post(
        "/worker/v1/federate",
        raw,
        secure=True,
        content_type="application/json",
        headers={"DPoP": proof},
    )
    assert enrolled.status_code == 201, enrolled.content
    worker_id = enrolled.json()["id"]
    # A trust an Org Admin added approves nothing itself, even on an auto-approving token.
    assert enrolled.json()["admission"] == "pending"
    [listed] = api_as(world, "compute_admin").get("/compute/workers").json()["items"]
    assert (listed["id"], listed["enrollment"]) == (worker_id, "federation")
    assert listed["made_by"] == [
        {"id": str(world.users["org_admin"].pk), "name": world.users["org_admin"].get_full_name()}
    ]
    said = api_as(world, "compute_admin").post(f"/compute/workers/{worker_id}/approve", MATCHED)
    assert said.status_code == 200, said.content

    def exchange(identity: str) -> Any:
        endpoint = "https://testserver/worker/v1/token"
        return client.post(
            "/worker/v1/token",
            {
                "worker_id": worker_id,
                "assertion": WorkerClient.assertion(key, worker_id, endpoint),
                "identity": identity,
            },
            content_type="application/json",
            secure=True,
            headers={"DPoP": WorkerClient.proof(key, "POST", endpoint)},
        )

    assert exchange("").status_code == 401
    access = exchange(identity).json()["access_token"]
    assert (
        org.post(f"/compute/worker-federations/{federation.json()['id']}/revoke").status_code == 200
    )
    assert exchange(identity).status_code == 401
    headers = {
        "Authorization": f"DPoP {access}",
        "DPoP": WorkerClient.proof(
            key,
            "GET",
            "https://testserver/worker/v1/me",
            ath=worker_auth.sha256(access.encode()),
        ),
    }
    assert client.get("/worker/v1/me", secure=True, headers=headers).status_code == 401


@override_settings(
    IKI_WORKER_REQUIRE_CLIENT_CERT=True, IKI_WORKER_CERT_PROXY_SECRET="fixture-proxy"
)
def test_device_certificate_must_be_forwarded_by_the_ingress_and_stay_bound() -> None:
    def certificate(serial: int) -> str:
        key = WorkerClient.key()
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Instrument")])
        now = timezone.now()
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(serial)
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        return quote(cert.public_bytes(serialization.Encoding.PEM).decode())

    world = build_world()
    _, value = token(world, automatic=True)
    enrolling = WorkerClient(value)
    assert enrolling.post("/register", REGISTER).status_code == 401
    forwarded = certificate(1)
    enrolling.client.defaults["HTTP_X_IKI_WORKER_CERTIFICATE"] = forwarded
    assert enrolling.post("/register", REGISTER).status_code == 401
    enrolling.client.defaults["HTTP_X_IKI_WORKER_CERT_PROXY"] = "fixture-proxy"
    enrolled = enrolling.post("/register", REGISTER)
    assert enrolled.status_code == 201, enrolled.content
    enrolled_worker = WorkerClient(enrolled.json()["id"])
    enrolled_worker.client.defaults["HTTP_X_IKI_WORKER_CERT_PROXY"] = "fixture-proxy"
    enrolled_worker.client.defaults["HTTP_X_IKI_WORKER_CERTIFICATE"] = certificate(2)
    assert enrolled_worker.exchange().status_code == 401
    enrolled_worker.client.defaults["HTTP_X_IKI_WORKER_CERTIFICATE"] = forwarded
    assert enrolled_worker.exchange().status_code == 200
    [listed] = api_as(world, "compute_admin").get("/compute/workers").json()["items"]
    assert listed["enrollment"] == "device_certificate"

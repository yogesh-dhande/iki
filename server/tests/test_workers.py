"""Workers: registering, leasing jobs, reporting on them, retries and recovery (ADR 0043)."""

import asyncio
import base64
import io
import json
import logging
import re
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from typing import Any, ClassVar

import jwt
import pytest
from api_client import problem
from asgiref.sync import sync_to_async
from cryptography.hazmat.primitives.asymmetric import ec
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.db.models.functions import Now
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from org_world import World, build_world
from structlog.testing import capture_logs
from test_api_entities import api_as
from test_runs import launch, protein

from iki_server.audit.models import AuditEvent
from iki_server.core.ids import uuid_array
from iki_server.entities.models import Entity
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.runs import catalog, leases, queue, workers
from iki_server.runs.lease_reads import JobRead, Key
from iki_server.runs.models import ActionRun, Job, JobLog, JobState, Worker
from iki_server.runs.wakeup import Waker, waker
from iki_spec import schemas

pytestmark = pytest.mark.django_db

GI = 1024**3
#: protein-tools needs half a CPU and 512Mi.
ROOMY = {"cpu": 4, "memory": 16 * GI}
#: The test plugins, from local directories, run with the host's own software.
LOCAL = [
    {"name": name, "sha": None, "environments": None, "bundle": None}
    for name in ("acme/dna", "acme/prediction", "acme/protein")
]


@pytest.fixture
def world() -> Iterator[World]:
    catalog.compute.cache_clear()
    yield build_world()
    catalog.compute.cache_clear()


@pytest.fixture(autouse=True)
def keep_connection(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """The lease view returns its connection to the pool between queries; inside a test's
    transaction that would close it, as Django's test client avoids for its own signals."""
    from iki_server.realtime import views

    if "transactional_db" not in request.fixturenames:
        monkeypatch.setattr(views, "close_old_connections", lambda: None)


class WorkerClient:
    """The test client speaks the worker proof protocol with a test-only private key."""

    identities: ClassVar[dict[str, ec.EllipticCurvePrivateKey]] = {}

    def __init__(self, credential: str) -> None:
        self.credential = credential
        self.client = Client(raise_request_exception=False)
        self.access = ""

    @staticmethod
    def key() -> ec.EllipticCurvePrivateKey:
        return ec.generate_private_key(ec.SECP256R1())

    @staticmethod
    def jwk(key: ec.EllipticCurvePrivateKey) -> dict[str, str]:
        public = key.public_key().public_numbers()

        def coordinate(number: int) -> str:
            return base64.urlsafe_b64encode(number.to_bytes(32)).decode().rstrip("=")

        return {"kty": "EC", "crv": "P-256", "x": coordinate(public.x), "y": coordinate(public.y)}

    @classmethod
    def proof(cls, key: ec.EllipticCurvePrivateKey, method: str, uri: str, **claims: Any) -> str:
        return jwt.encode(
            {
                "htm": method,
                "htu": uri.split("?")[0],
                "jti": uuid.uuid4().hex,
                "iat": int(timezone.now().timestamp()),
                "host": "test-host",
                **claims,
            },
            key,
            algorithm="ES256",
            headers={"typ": "dpop+jwt", "jwk": cls.jwk(key)},
        )

    @staticmethod
    def assertion(
        key: ec.EllipticCurvePrivateKey, identity: str, audience: str, **claims: Any
    ) -> str:
        issued = int(timezone.now().timestamp())
        return jwt.encode(
            {
                "iss": identity,
                "sub": identity,
                "aud": audience,
                "jti": uuid.uuid4().hex,
                "iat": issued,
                "exp": issued + 60,
                **claims,
            },
            key,
            algorithm="ES256",
        )

    def exchange(self, **claims: Any) -> Any:
        identity = self.credential
        key = self.identities[identity]
        audience = "https://testserver/worker/v2/token"
        return self.client.post(
            "/worker/v2/token",
            {"worker_id": identity, "assertion": self.assertion(key, identity, audience, **claims)},
            content_type="application/json",
            secure=True,
            headers={"DPoP": self.proof(key, "POST", audience)},
        )

    def call(
        self, method: str, path: str, body: Any = None, *, protocol: int = 2, **extra: Any
    ) -> Any:
        """``path`` under the worker API, of version ``protocol`` of the worker protocol."""
        from iki_server.runs.worker_auth import sha256

        headers = {"Authorization": f"Bearer {self.credential}"}
        path = f"/worker/v{protocol}{path}"
        uri = f"https://testserver{path}"
        key = None
        if path == "/worker/v2/register" and isinstance(body, dict):
            key = self.key()
            body = {"hostname": "test-host", "operating_system": "linux", **body}
            headers["DPoP"] = self.proof(
                key,
                method,
                uri,
                ath=sha256(self.credential.encode()),
                bht=sha256(json.dumps(body).encode()),
            )
        elif self.credential in self.identities:
            if not self.access:
                exchanged = self.exchange()
                if exchanged.status_code != 200:
                    return exchanged
                self.access = exchanged.json()["access_token"]
            headers = {
                "Authorization": f"DPoP {self.access}",
                "DPoP": self.proof(
                    self.identities[self.credential], method, uri, ath=sha256(self.access.encode())
                ),
            }
        response = self.client.generic(
            method,
            path,
            "" if body is None else json.dumps(body),
            content_type="application/json",
            secure=True,
            headers=headers,
            **extra,
        )
        if key is not None and response.status_code == 201:
            self.identities[response.json()["id"]] = key
        return response

    def post(self, path: str, body: Any = None) -> Any:
        return self.call("POST", path, body)

    def lease(self) -> Any:
        return self.call("POST", "/lease?wait=0")

    def report(self, job: dict[str, Any], what: str, **body: Any) -> Any:
        return self.post(
            f"/jobs/{job['job']['id']}/{what}", {"lease_token": job["job"]["lease_token"], **body}
        )

    def beat(self, job: dict[str, Any], **body: Any) -> Any:
        """A heartbeat of `job` alone, as a worker holding one job sends it."""
        lease = {"lease_token": job["job"]["lease_token"], **body}
        return self.post("/heartbeat", {"jobs": {job["job"]["id"]: lease}})

    def heartbeat(self, job: dict[str, Any], **body: Any) -> Any:
        """What a heartbeat of `job` alone says of it: its renewed lease, ``"stale"``, or
        ``{"refused": why}``."""
        answer = self.beat(job, **body)
        assert answer.status_code == 200, answer.content
        said, job_id = answer.json(), job["job"]["id"]
        if job_id in said["jobs"]:
            return said["jobs"][job_id]
        if job_id in said["stale"]:
            return "stale"
        return {"refused": said["refused"][job_id]}


def registration(world: World, tier: str = "backend") -> str:
    _, value = workers.create_registration(
        label="Pods", tier=tier, by=world.users["compute_admin"], auto_approve=True
    )
    return value


def worker(
    world: World,
    capacity: dict[str, Any] | None = None,
    name: str = "pod-1",
    plugins: list[dict[str, Any]] | None = None,
) -> Any:
    registering = WorkerClient(registration(world))
    made = registering.post(
        "/register",
        {
            "name": name,
            "version": "0.1.0",
            "capacity": capacity or ROOMY,
            "plugins": plugins or LOCAL,
        },
    )
    assert made.status_code == 201, made.content
    return WorkerClient(made.json()["id"])


def queued(world: World, project: Project | None = None) -> dict[str, Any]:
    editor = api_as(world, "editor")
    target = project or world.project
    # A distinct, valid sequence each time.
    abl = protein(editor, target, name="ACDEFGHIKLMNPQRSTVWY"[: Job.objects.count() + 1])
    made = launch(editor, target, {"protein": abl["id"]})
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def expire(job: dict[str, Any]) -> None:
    Job.objects.filter(pk=job["job"]["id"]).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1)
    )


# --- Registering -------------------------------------------------------------------------------


def test_compute_admins_make_registration_tokens(world: World) -> None:
    admin = api_as(world, "compute_admin")
    team = [str(world.team.pk)]
    made = admin.post("/compute/registration-tokens", {"label": "GPU pool", "teams": team})
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["token"].startswith("iki_wreg_")
    assert body["hint"] == body["token"][-4:]
    assert made["Cache-Control"] == "no-store"
    listed = admin.get("/compute/registration-tokens").json()["items"]
    assert [t["label"] for t in listed] == ["GPU pool"]
    assert "token" not in listed[0]
    assert AuditEvent.objects.filter(action="worker_registration.created").count() == 1
    # There's no client tier: self-hosted workers replaced it (ADR 0112).
    errors = problem(
        admin.post("/compute/registration-tokens", {"label": "Laptops", "tier": "client"}),
        422,
        "validation_failed",
    )["errors"]
    assert errors[0]["pointer"] == "#/tier"
    past = timezone.now() - timedelta(minutes=1)
    expired = admin.post(
        "/compute/registration-tokens",
        {"label": "Old", "teams": team, "expires_at": past.isoformat()},
    )
    assert problem(expired, 422, "validation_failed")["errors"][0]["pointer"] == "#/expires_at"


def test_operators_make_registration_tokens_from_the_command_line(world: World) -> None:
    out, err = io.StringIO(), io.StringIO()
    call_command(
        "create_registration_token",
        "--operator",
        "Ada",
        "--tier=backend",
        "--label=Backend pool",
        "--expires-in-days=30",
        stdout=out,
        stderr=err,
    )
    value = out.getvalue().strip()
    assert value.startswith("iki_wreg_")
    assert value not in err.getvalue()
    assert f"…{value[-4:]}" in err.getvalue()
    made = WorkerClient(value).post(
        "/register", {"name": "pod-1", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL}
    )
    assert made.status_code == 201, made.content
    (listed,) = api_as(world, "compute_admin").get("/compute/registration-tokens").json()["items"]
    assert listed["label"] == "Backend pool"
    assert listed["created_by"] is None
    assert listed["workers"] == 1
    assert 29 <= (datetime.fromisoformat(listed["expires_at"]) - timezone.now()).days <= 30
    event = AuditEvent.objects.get(action="worker_registration.created")
    assert event.actor_label == "Ada"
    assert event.actor is None
    assert event.via == "cli"
    # A self-hosted token is for some teams' machines: made in Compute → Workers.
    for bad in (["--tier=self_hosted", "--label=x"], ["--tier=vm", "--label= "]):
        with pytest.raises(CommandError):
            call_command(
                "create_registration_token", "--operator", "Ada", *bad, stdout=out, stderr=err
            )


# Committed for real, so the audit event is logged while the command runs, as in a pod.
@pytest.mark.django_db(transaction=True)
def test_the_command_prints_only_the_token_even_where_logs_go_to_stdout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # As in a container, where JSON logs (the audit event among them) go to stdout.
    handler = logging.StreamHandler(sys.stdout)
    audit_logger = logging.getLogger("iki.audit")
    audit_logger.addHandler(handler)
    level = audit_logger.level
    audit_logger.setLevel(logging.INFO)
    try:
        call_command(
            "create_registration_token", "--operator", "Ada", "--tier=backend", "--label=Pods"
        )
    finally:
        audit_logger.removeHandler(handler)
        audit_logger.setLevel(level)
    captured = capsys.readouterr()
    assert re.fullmatch(r"iki_wreg_[A-Za-z0-9_-]+", captured.out), captured.out
    assert "worker_registration.created" in captured.err
    assert handler.stream is sys.stdout


def test_workers_register_with_a_registration_token(world: World) -> None:
    value = registration(world)
    made = WorkerClient(value).post(
        "/register", {"name": "pod-1", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL}
    )
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["tier"] == "backend"
    assert body["admission"] == "approved"
    assert len(body["key_fingerprint"]) == 43
    assert body["heartbeat_every"] == 20
    me = WorkerClient(body["id"]).call("GET", "/me").json()
    assert me["name"] == "pod-1"
    assert me["capacity"] == {
        "cpu": 4.0,
        "memory": 16 * GI,
        "gpu_count": 0,
        "gpu_memory": 0,
        "scratch_disk": 0,
    }
    stored = Worker.objects.get()
    assert stored.key_fingerprint == body["key_fingerprint"]
    assert AuditEvent.objects.get(action="worker.registered").via == "system"
    # A registration token isn't a worker token, and the other way round.
    problem(WorkerClient(value).call("GET", "/me"), 401, "not_authenticated")
    problem(
        WorkerClient(body["id"]).post(
            "/register", {"name": "x", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL}
        ),
        401,
        "not_authenticated",
    )


def test_bad_tokens_are_refused_with_a_worker_challenge(world: World) -> None:
    for token in ("", "iki_wkr_nope", "iki_wreg_nope"):
        answer = WorkerClient(token).call("GET", "/me")
        assert answer.status_code == 401
        assert answer["WWW-Authenticate"] == 'Bearer realm="iki-worker"'
    assert WorkerClient("iki_wkr_nope").lease().status_code == 401


def test_revoked_and_expired_registration_tokens_register_no_one(world: World) -> None:
    admin = api_as(world, "compute_admin")
    value = registration(world)
    pod = worker(world)  # registers with a token of its own
    target = admin.get("/compute/registration-tokens").json()["items"]
    reg_id = next(t["id"] for t in target if t["hint"] == value[-4:])
    revoked = admin.post(f"/compute/registration-tokens/{reg_id}/revoke", {})
    assert revoked.status_code == 200, revoked.content
    assert revoked.json()["revoked_at"] is not None
    attempt = WorkerClient(value).post(
        "/register", {"name": "pod-2", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL}
    )
    problem(attempt, 401, "not_authenticated")
    # Workers that registered with another token are untouched.
    assert pod.call("GET", "/me").status_code == 200

    soon = workers.create_registration(
        label="Soon",
        tier="backend",
        by=world.users["compute_admin"],
        expires_at=timezone.now() - timedelta(seconds=1),
        auto_approve=True,
    )[1]
    late = WorkerClient(soon).post(
        "/register", {"name": "pod-3", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL}
    )
    problem(late, 401, "not_authenticated")


def test_revoking_a_leaked_registration_token_can_revoke_its_workers(world: World) -> None:
    admin = api_as(world, "compute_admin")
    value = registration(world)
    made = WorkerClient(value).post(
        "/register", {"name": "pod-1", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL}
    )
    pod = WorkerClient(made.json()["id"])
    reg = admin.get("/compute/registration-tokens").json()["items"][0]
    assert reg["workers"] == 1
    # By default its workers keep working, as GitHub's runners do.
    admin.post(f"/compute/registration-tokens/{reg['id']}/revoke", {})
    assert pod.call("GET", "/me").status_code == 200
    # Asked to, it revokes them too (again is fine: the token stays revoked).
    again = admin.post(f"/compute/registration-tokens/{reg['id']}/revoke", {"workers": True})
    assert again.json()["workers"] == 0
    problem(pod.call("GET", "/me"), 401, "not_authenticated")
    assert AuditEvent.objects.filter(action="worker_registration.revoked").count() == 1
    assert AuditEvent.objects.filter(action="worker.revoked").count() == 1


def test_the_fleet_limit_refuses_new_workers_without_restricting_existing_ones(
    world: World,
) -> None:
    org = api_as(world, "org_admin")
    compute = api_as(world, "compute_admin")
    policy = "/compute/worker-fleet"
    registering = WorkerClient(
        workers.create_registration(
            label="Lab PCs",
            tier="self_hosted",
            by=world.users["compute_admin"],
            scope=workers.make_scope([world.team.pk], []),
            auto_approve=True,
        )[1]
    )
    payload = {"name": "PC", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL}
    assert compute.get(policy).json() == {"max_self_hosted": None, "approved_self_hosted": 0}
    made = registering.post("/register", payload)
    assert made.status_code == 201, made.content
    assert compute.put(policy, {"max_self_hosted": 0}).status_code == 403
    assert org.put(policy, {"max_self_hosted": 0}).json() == {
        "max_self_hosted": 0,
        "approved_self_hosted": 1,
    }
    refused = registering.post("/register", payload)
    assert refused.status_code == 409
    assert "Remove a worker" in refused.json()["detail"]
    assert WorkerClient(made.json()["id"]).call("GET", "/me").status_code == 200
    assert org.put(policy, {"max_self_hosted": None}).status_code == 200
    assert registering.post("/register", payload).status_code == 201


def test_compute_admins_see_and_revoke_workers(world: World) -> None:
    admin = api_as(world, "compute_admin")
    pod = worker(world)
    run = queued(world)
    job = pod.lease().json()
    listed = admin.get("/compute/workers").json()["items"]
    assert [(w["name"], w["status"], w["jobs"]) for w in listed] == [("pod-1", "online", 1)]
    assert listed[0]["plugins"] == LOCAL
    Worker.objects.update(last_seen_at=timezone.now() - timedelta(minutes=5))
    assert admin.get("/compute/workers").json()["items"][0]["status"] == "offline"
    revoked = admin.post(
        f"/compute/workers/{listed[0]['id']}/revoke", {"reason": "Pool scaled down"}
    )
    assert revoked.status_code == 200, revoked.content
    assert revoked.json()["status"] == "revoked"
    assert admin.get("/compute/workers").json()["items"] == []
    assert len(admin.get("/compute/workers", revoked="true").json()["items"]) == 1
    problem(pod.call("GET", "/me"), 401, "not_authenticated")
    # Its job was interrupted, and (worker_lost is retried by default) queued again.
    first = Job.objects.get(pk=job["job"]["id"])
    assert first.state == JobState.INTERRUPTED
    assert first.error == {"code": "worker_lost", "message": "The worker was revoked."}
    assert ActionRun.objects.get(pk=run["id"]).status == "queued"
    assert Job.objects.filter(run_id=run["id"], attempt=2, state=JobState.QUEUED).exists()


def test_workers_can_deregister(world: World) -> None:
    pod = worker(world)
    assert pod.post("/deregister").status_code == 204
    problem(pod.call("GET", "/me"), 401, "not_authenticated")


# --- Leasing -----------------------------------------------------------------------------------


def test_a_worker_leases_a_queued_job_with_what_it_needs(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    leased = pod.lease()
    assert leased.status_code == 200, leased.content
    assert leased["Cache-Control"] == "no-store"
    job = leased.json()
    assert not list(schemas.check("run-input", job))
    assert job["run"]["hrid"] == run["hrid"]
    assert job["run"]["requested_by"] == str(world.users["editor"].pk)
    assert job["run"]["attempt"] == 1
    assert job["command"][0] == "python"
    assert job["environment"] == "acme/protein.protein-tools"
    assert job["params"] == run["params"]
    (entity,) = job["inputs"]["protein"]
    assert entity["hrid"] == run["inputs"][0]["hrid"]
    assert entity["entry_id"] == str(Entity.objects.get(pk=entity["id"]).entry_id)
    assert entity["revision"] == 1
    assert entity["values"]["sequence"].startswith("MKV")
    assert job["job"]["resources"]["cpu"] == 0.5  # protein-tools asks for half a CPU
    body = api_as(world).get(f"/runs/{run['id']}").json()
    assert body["status"] == "running"
    assert body["started_at"] is not None
    # Nothing else is queued.
    assert pod.lease().status_code == 204


def test_a_single_file_free_lease_skips_unused_database_work(world: World) -> None:
    pod = worker(world)
    queued(world)
    registered = Worker.objects.get(pk=pod.credential)

    with CaptureQueriesContext(connection) as captured:
        leased = queue.lease(registered)

    assert leased is not None
    _, document = leased
    assert "pack" not in document and not document["files"]
    statements = [query["sql"] for query in captured]
    assert not any('FROM "iki_slurm_job"' in sql for sql in statements)
    assert not any(sql.startswith('SELECT "iki_run_inclusion".') for sql in statements)
    assert not any('WHERE "iki_job"."packed_into_id" =' in sql for sql in statements)
    assert not any('UPDATE "iki_job" SET "input_files"' in sql for sql in statements)


def test_reusing_lease_statements_binds_each_shortlist_and_token(world: World) -> None:
    roomy = Worker.objects.get(pk=worker(world).credential)
    small = Worker.objects.get(
        pk=worker(world, {"cpu": 0.25, "memory": 16 * GI}, name="small").credential
    )
    first = queued(world)
    one = queue.lease(roomy)
    assert one is not None and str(one[0].run_id) == first["id"]

    second = queued(world)
    assert queue.lease(small) is None
    hits = queue._claim_reads.cache_info().hits
    two = queue.lease(roomy)
    assert queue._claim_reads.cache_info().hits > hits
    assert two is not None and str(two[0].run_id) == second["id"]
    assert one[0].lease_token != two[0].lease_token
    assert queue.lease(roomy) is None


def test_the_shortlist_expands_a_projects_head_when_its_next_job_also_ranks(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue, "TRIES", 2)
    registered = Worker.objects.get(pk=worker(world).credential)
    projects = [world.project, world.project]
    for name in ("Second", "Third"):
        other = Project.objects.create(team=world.team, name=name)
        ProjectMembership.objects.create(
            project=other, user=world.users["editor"], role=ProjectRole.EDITOR
        )
        projects.append(other)
    job_ids = []
    for priority, project in zip((10, 9, 8, 7), projects, strict=True):
        job = Job.objects.get(run_id=queued(world, project)["id"])
        Job.objects.filter(pk=job.pk).update(priority=priority)
        job_ids.append(job.pk)

    shortlist = queue._shortlist(
        queue.worker_candidates(registered), registered.tier, tries=queue.TRIES
    )
    assert shortlist is not None
    with connection.cursor() as cursor:
        cursor.execute(shortlist.sql, shortlist.params)
        assert cursor.fetchall() == [(pk,) for pk in job_ids[:2]]


def test_the_second_job_must_still_be_eligible_when_locked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered = Worker.objects.get(pk=worker(world).credential)
    head, second = [Job.objects.get(run_id=queued(world)["id"]) for _ in range(2)]
    Job.objects.filter(pk=head.pk).update(priority=10)
    original = JobRead.first
    shortlisted = []

    def before_lock(read: JobRead, keys: dict[Key, Any]) -> Job | None:
        shortlisted.append(keys[Key.IDS])
        # Another worker postponed the head. The next job now has to wait for a file.
        now = timezone.now()
        Job.objects.filter(pk=head.pk).update(queued_at=now + timedelta(hours=1))
        Job.objects.filter(pk=second.pk).update(scan_wait_started_at=now)
        return original(read, keys)

    with monkeypatch.context() as patch:
        patch.setattr(JobRead, "first", before_lock)
        assert queue.lease(registered) is None
    assert shortlisted == [uuid_array([head.pk, second.pk])]
    second.refresh_from_db()
    assert second.state == JobState.QUEUED and second.lease_token is None

    Job.objects.filter(pk=second.pk).update(scan_wait_ended_at=timezone.now())
    lease = queue.lease(registered)
    assert lease is not None and lease[0].pk == second.pk


def test_the_command_reads_the_revision_the_run_was_launched_on(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    editor = api_as(world, "editor")
    entity = editor.get(f"/entities/{run['inputs'][0]['entity']}")
    changed = editor.patch(
        f"/entities/{run['inputs'][0]['entity']}",
        {"values": {"host": "Homo sapiens"}},
        headers={"If-Match": entity["ETag"]},
    )
    assert changed.status_code == 200, changed.content
    (entity_in,) = pod.lease().json()["inputs"]["protein"]
    assert entity_in["revision"] == 1
    assert entity_in["values"]["host"] is None


@pytest.mark.parametrize(
    ("resources", "eligible"),
    [
        ({}, True),
        ({"gpu_memory": None}, True),
        ({"gpu_memory": 0}, True),
        ({"gpu_memory": 1}, False),
    ],
)
def test_absent_and_zero_requirements_fit_without_a_gpu(
    world: World, resources: dict[str, Any], eligible: bool
) -> None:
    registered = Worker.objects.get(pk=worker(world).credential)
    jobs = Job.objects.filter(run_id=queued(world)["id"])
    jobs.update(resources=resources)
    assert queue.worker_candidates(registered).filter(pk__in=jobs).exists() is eligible
    # Why a run waits weighs it the same way.
    assert workers.fits(resources, registered.capacity) is eligible


def test_workers_lease_only_what_fits_on_their_tier(world: World) -> None:
    small = worker(world, {"cpu": 0.25, "memory": 16 * GI}, name="small")
    tight = worker(world, {"cpu": 4, "memory": 256 * 1024**2}, name="tight")
    vm_value = registration(world, tier="vm")
    vm = WorkerClient(
        WorkerClient(vm_value)
        .post("/register", {"name": "vm", "version": "0.1.0", "capacity": ROOMY, "plugins": LOCAL})
        .json()["id"]
    )
    queued(world)
    assert small.lease().status_code == 204
    assert tight.lease().status_code == 204
    assert vm.lease().status_code == 204
    assert worker(world, name="roomy").lease().status_code == 200


def test_a_queued_run_no_worker_is_big_enough_for_says_why(world: World, settings: Any) -> None:
    editor = api_as(world, "editor")
    run = queued(world)
    jobs = Job.objects.filter(run_id=run["id"])
    jobs.update(resources={"cpu": 0.5, "memory": 64 * GI})
    fix = "A Compute admin can give the backend workers more."

    def why() -> Any:
        return editor.get(f"/runs/{run['hrid']}").json()["waiting"]

    # No backend worker at all, as on one machine: nothing can lease it (ADR 0400).
    assert why() == workers.NO_BACKEND_WORKER
    assert "Compute → Workers" in why()
    # A managed pool that has scaled to nothing is a backend worker's room all the same.
    settings.IKI_BACKEND_DEMAND_CAPACITY = {"cpu": 2, "memory": 64 * GI, "scratch_disk": GI}
    assert why() is None
    settings.IKI_BACKEND_DEMAND_CAPACITY = {}
    small = worker(world, {"cpu": 4, "memory": 32 * GI}, name="small")
    worker(world, {"cpu": 8, "memory": 16 * GI}, name="smaller")
    assert why() == f"No backend worker has 64 GiB of memory; the largest has 32 GiB. {fix}"
    assert small.lease().status_code == 204
    # The managed pool's size counts, though it has no pods while nothing it fits waits.
    settings.IKI_BACKEND_DEMAND_CAPACITY = {"cpu": 2, "memory": 64 * GI, "scratch_disk": GI}
    assert why() is None
    settings.IKI_BACKEND_DEMAND_CAPACITY = {}
    # Each has enough of one, and none has both.
    jobs.update(resources={"cpu": 8, "memory": 32 * GI})
    assert why() == f"No backend worker has 8 CPUs and 32 GiB of memory at once. {fix}"
    worker(world, {"cpu": 8, "memory": 64 * GI}, name="roomy")
    assert why() is None
    # A revoked worker takes nothing, so it doesn't count.
    Worker.objects.filter(name="roomy").update(revoked_at=timezone.now())
    assert why() == f"No backend worker has 8 CPUs and 32 GiB of memory at once. {fix}"
    # A run that asks for nothing fits any.
    jobs.update(resources={})
    assert why() is None


def test_what_no_worker_has_is_said_plainly() -> None:
    who = "backend worker"
    assert workers.shortfall({"cpu": 16}, [{"cpu": 8}, {"cpu": 2}], who) == (
        "No backend worker has 16 CPUs; the largest has 8."
    )
    assert workers.shortfall({"gpu_count": 1}, [{"cpu": 8}], who) == "No backend worker has a GPU."
    assert workers.shortfall({"gpu_count": 2}, [{"gpu_count": 1}], who) == (
        "No backend worker has 2 GPUs; the largest has 1."
    )
    assert workers.shortfall({"gpu_memory": 80 * GI}, [{"gpu_memory": 40 * GI}], who) == (
        "No backend worker has 80 GiB of memory per GPU; the largest has 40 GiB."
    )
    assert workers.shortfall({"scratch_disk": 100 * GI}, [{"cpu": 1}], who) == (
        "No backend worker has 100 GiB of scratch disk; none says it has any."
    )
    assert workers.shortfall({"memory": 1536 * 1024**2}, [{"memory": 512 * 1024**2}], who) == (
        "No backend worker has 1.5 GiB of memory; the largest has 512 MiB."
    )


BUILT = "sha256:" + "b" * 64


def _code(sha: str | None, environments: dict[str, str] | None) -> list[dict[str, Any]]:
    return [{"name": "acme/protein", "sha": sha, "environments": environments, "bundle": None}]


def test_workers_lease_only_runs_of_the_code_and_environments_they_have(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.runs import services

    sha = "a" * 40
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: sha)
    queued(world)
    # From a local directory: runs only what a development server launches.
    assert worker(world).lease().status_code == 204
    other = worker(world, name="pod-2", plugins=_code("c" * 40, None))
    assert other.lease().status_code == 204
    unbuilt = worker(world, name="pod-3", plugins=_code(sha, {"other-tools": BUILT}))
    assert unbuilt.lease().status_code == 204
    built = worker(world, name="pod-4", plugins=_code(sha, {"protein-tools": BUILT}))
    leased = built.lease()
    assert leased.status_code == 200, leased.content
    assert leased.json()["run"]["plugin"]["sha"] == sha
    # What ran it, for provenance.
    assert Job.objects.get(pk=leased.json()["job"]["id"]).environment_build == BUILT


def test_development_workers_record_no_environment_build(world: World) -> None:
    queued(world)
    leased = worker(world).lease()
    assert leased.status_code == 200, leased.content
    assert Job.objects.get(pk=leased.json()["job"]["id"]).environment_build == ""


def test_workers_say_what_they_run_each_time_they_start(world: World) -> None:
    pod = worker(world)
    me = pod.call("GET", "/me").json()
    assert me["plugins"] == LOCAL
    body = {
        "version": "0.2.0",
        "capacity": ROOMY,
        "plugins": _code("a" * 40, {"protein-tools": BUILT}),
    }
    updated = pod.call("PUT", "/me", body)
    assert updated.status_code == 200, updated.content
    assert updated.json()["version"] == "0.2.0"
    assert updated.json()["plugins"] == body["plugins"]
    event = AuditEvent.objects.get(action="worker.updated")
    assert set(event.data) == {"version", "plugins"}
    # Starting again with nothing new records nothing.
    assert pod.call("PUT", "/me", body).status_code == 200
    assert AuditEvent.objects.filter(action="worker.updated").count() == 1


def test_what_a_worker_runs_is_checked(world: World) -> None:
    registering = WorkerClient(registration(world))
    base = {"name": "pod-1", "version": "0.1.0", "capacity": ROOMY}
    problem(registering.post("/register", base), 422, "validation_failed")
    twice = [*LOCAL, LOCAL[0]]
    problem(registering.post("/register", {**base, "plugins": twice}), 422, "validation_failed")
    for bad in (
        {"name": "Protein", "sha": None, "environments": None},
        {"name": "acme/protein", "sha": "main", "environments": None},
        {"name": "acme/protein", "sha": None, "environments": {"tools": "md5:abc"}},
    ):
        made = registering.post("/register", {**base, "plugins": [bad]})
        problem(made, 422, "validation_failed")


def test_projects_with_fewer_jobs_running_go_first(world: World) -> None:
    pod = worker(world)
    other = Project.objects.create(team=world.project.team, name="Other")
    ProjectMembership.objects.create(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    busy = [queued(world), queued(world)]
    late = queued(world, other)
    first = pod.lease().json()
    assert first["run"]["id"] == busy[0]["id"]
    # world.project now has one running: the other project's (newer) run goes next.
    assert pod.lease().json()["run"]["id"] == late["id"]
    assert pod.lease().json()["run"]["id"] == busy[1]["id"]


def test_a_project_s_jobs_this_worker_cant_run_dont_hide_one_it_can(world: World) -> None:
    # A lease weighs each project's best few runnable jobs (queue.EACH): those this worker
    # can't run are passed over first, however many come before.
    pod = worker(world, capacity={"cpu": 4, "memory": GI})
    first = [queued(world) for _ in range(queue.EACH + 2)]
    Job.objects.filter(run_id__in=[r["id"] for r in first]).update(
        resources={"cpu": 1, "memory": 8 * GI}
    )
    fits = queued(world)
    assert pod.lease().json()["run"]["id"] == fits["id"]
    assert pod.lease().status_code == 204


# --- Reporting ---------------------------------------------------------------------------------


def test_heartbeats_keep_the_lease_and_move_the_job_along(world: World) -> None:
    pod = worker(world)
    queued(world)
    job = pod.lease().json()
    before = Job.objects.get(pk=job["job"]["id"]).lease_expires_at
    assert pod.heartbeat(job, state="staging")["cancel_requested"] is False
    stored = Job.objects.get(pk=job["job"]["id"])
    assert stored.state == JobState.STAGING
    assert stored.lease_expires_at is not None and before is not None
    assert stored.lease_expires_at >= before
    assert pod.heartbeat(job, state="running")["cancel_requested"] is False
    assert pod.heartbeat(job)["cancel_requested"] is False
    back = pod.heartbeat(job, state="staging")
    assert back == {"refused": "A job can't go from running back to staging."}
    progress = pod.report(job, "progress", fraction=0.5, message="Halfway")
    assert progress.status_code == 204
    stored.refresh_from_db()
    assert (stored.progress, stored.progress_message) == (0.5, "Halfway")


def test_only_the_current_lease_may_report(world: World) -> None:
    pod = worker(world)
    queued(world)
    job = pod.lease().json()
    wrong = {**job, "job": {**job["job"], "lease_token": "00000000-0000-0000-0000-000000000000"}}
    assert pod.heartbeat(wrong) == "stale"
    problem(pod.report(wrong, "logs", offset=0, text="x"), 409, "stale_lease")
    # Another worker can't report on it either.
    assert worker(world, name="pod-2").heartbeat(job) == "stale"
    problem(worker(world, name="pod-3").report(job, "logs", offset=0, text="x"), 409, "stale_lease")
    expire(job)
    assert pod.heartbeat(job) == "stale"
    problem(pod.report(job, "fail", reason="failed"), 409, "stale_lease")


def test_logs_arrive_in_order(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    pod = worker(world)
    queued(world)
    job = pod.lease().json()
    assert pod.heartbeat(job)["log_offset"] == 0
    first = pod.report(job, "logs", offset=0, text="héllo\n")
    assert first.json() == {"next_offset": 7}
    # A worker that restarts learns where to send the rest from.
    assert pod.heartbeat(job)["log_offset"] == 7
    # Sent again after a timeout: accepted, not duplicated.
    assert pod.report(job, "logs", offset=0, text="héllo\n").json() == {"next_offset": 7}
    gap = problem(pod.report(job, "logs", offset=10, text="x"), 409, "log_gap")
    assert gap["errors"] == [{"pointer": "#/offset", "detail": "Send from byte 7."}]
    assert gap["next_offset"] == 7
    monkeypatch.setattr(leases, "MAX_LOG_BYTES", 10)
    assert pod.report(job, "logs", offset=7, text="world\n").json() == {"next_offset": 13}
    assert pod.report(job, "logs", offset=13, text="more\x00").json() == {"next_offset": 18}
    texts = list(JobLog.objects.filter(job_id=job["job"]["id"]).values_list("text", flat=True))
    assert texts[0] == "héllo\n"
    assert texts[1].startswith("wor\n[iki: the log is over")
    assert len(texts) == 2


def test_a_failed_attempt_ends_the_run(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    job = pod.lease().json()
    failed = pod.report(job, "fail", reason="failed", message="ValueError: bad sequence")
    assert failed.json() == {"run_status": "failed"}
    event = AuditEvent.objects.get(action="run.ended", target_id=run["id"])
    assert event.data["error_code"] == event.data["outcome"] == "failed"
    assert event.data["job"] == job["job"]["id"]
    assert event.data["worker"]
    assert "bad sequence" not in str(event.data)
    body = api_as(world).get(f"/runs/{run['id']}").json()
    assert body["status"] == "failed"
    assert body["error"] == {
        "code": "failed",
        "message": "ValueError: bad sequence",
        "service": None,
        "retryable": None,
        "errors": [],
    }
    assert body["attempts"] == 1
    assert pod.heartbeat(job) == "stale"


@pytest.mark.parametrize(
    ("code", "detail", "retryable"),
    [
        (
            "outside_service_unavailable",
            "PubChem isn't answering right now. Try again in a few minutes.",
            True,
        ),
        ("outside_record_not_found", "PubChem has no compound with the name caffeine.", False),
    ],
)
def test_a_fetch_failure_exposes_its_code_on_the_run_and_attempt(
    world: World, code: str, detail: str, retryable: bool
) -> None:
    pod = worker(world)
    run = queued(world)
    job = pod.lease().json()
    report = pod.report(
        job,
        "fail",
        reason="failed",
        message=f"{detail} [iki-service:{code}:PubChem] (exit status 1)",
    )
    assert report.json() == {"run_status": "failed"}
    api = api_as(world)
    rest = api.get(f"/runs/{run['id']}")
    assert rest.status_code == 200
    result = rest.json()
    attempts = api.get(f"/runs/{run['id']}/attempts").json()["items"]
    expected = {
        "code": code,
        "service": "PubChem",
        "retryable": retryable,
        "message": detail,
        "errors": [],
    }
    assert result["error"] == attempts[0]["error"] == expected
    # Tried again only when it may succeed, by whoever may start the run.
    assert result["can"]["run_again"] is retryable
    assert api_as(world, "viewer").get(f"/runs/{run['id']}").json()["can"]["run_again"] is False
    again = launch(api, world.project, {"protein": run["inputs"][0]["entity"]}, reuse=False)
    assert again.status_code == 201, again.content
    assert again.json()["status"] == "queued"


def test_interrupted_attempts_are_retried_then_give_up(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    # compute_properties keeps the default: two retries, on worker_lost and interrupted.
    for attempt in (1, 2, 3):
        Job.objects.filter(run_id=run["id"]).update(queued_at=Now())
        job = pod.lease().json()
        assert job["run"]["attempt"] == attempt
        status = pod.report(job, "fail", reason="interrupted").json()["run_status"]
        assert status == ("queued" if attempt < 3 else "failed")
    assert api_as(world).get(f"/runs/{run['id']}").json()["attempts"] == 3

    event = AuditEvent.objects.get(action="run.ended", target_id=run["id"])
    assert (event.data["attempt"], event.data["error_code"]) == (3, "interrupted")


def test_worker_cancellation_commits_one_disposition_with_the_run(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    job = pod.lease().json()
    events = AuditEvent.objects.filter(action="run.ended", target_id=run["id"])
    with transaction.atomic():
        assert pod.report(job, "fail", reason="cancelled").json()["run_status"] == "cancelled"
        assert events.get().data["outcome"] == "cancelled"
        transaction.set_rollback(True)
    assert not events.exists()
    assert not ActionRun.objects.get(pk=run["id"]).finished
    assert pod.report(job, "fail", reason="cancelled").json()["run_status"] == "cancelled"
    assert events.get().data["error_code"] == "cancelled"


def test_a_retry_waits_a_little(world: World) -> None:
    pod = worker(world)
    queued(world)
    pod.report(pod.lease().json(), "fail", reason="interrupted")
    assert pod.lease().status_code == 204


def test_a_cancelled_run_ends_cancelled(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    job = pod.lease().json()
    api_as(world).post(f"/runs/{run['id']}/cancel", {})
    assert pod.heartbeat(job)["cancel_requested"] is True
    # Whatever the worker says next, the run was cancelled, and isn't retried.
    assert pod.report(job, "fail", reason="interrupted").json() == {"run_status": "cancelled"}
    assert Job.objects.filter(run_id=run["id"]).count() == 1


def test_watching_a_workers_jobs_answers_once_any_is_cancelled(
    world: World, django_capture_on_commit_callbacks: Any
) -> None:
    """One watch for every job a worker holds, however many (ADR 0167, 0441): it says
    which runs were cancelled, and which jobs aren't the worker's any more, as a heartbeat
    would."""
    pod = worker(world)
    first, second = queued(world), queued(world)
    one, two = pod.lease().json(), pod.lease().json()
    assert {one["run"]["id"], two["run"]["id"]} == {first["id"], second["id"]}
    jobs = {j["job"]["id"]: j["job"]["lease_token"] for j in (one, two)}
    quiet = pod.post("/watch?wait=0", {"jobs": jobs})
    assert quiet.status_code == 200, quiet.content
    assert quiet.json() == {"cancel_requested": [], "stale": []}
    assert quiet["Cache-Control"] == "no-store"
    with django_capture_on_commit_callbacks() as callbacks:
        api_as(world).post(f"/runs/{one['run']['id']}/cancel", {})
    assert callbacks, "cancelling should NOTIFY the worker watching the job"
    assert pod.post("/watch?wait=0", {"jobs": jobs}).json() == {
        "cancel_requested": [one["job"]["id"]],
        "stale": [],
    }
    # A lease the worker doesn't hold, and a job that isn't its own, are stale; neither
    # says whether its run was cancelled.
    wrong = {one["job"]["id"]: str(uuid.uuid4()), two["job"]["id"]: jobs[two["job"]["id"]]}
    assert pod.post("/watch?wait=0", {"jobs": wrong}).json() == {
        "cancel_requested": [],
        "stale": [one["job"]["id"]],
    }
    theirs = worker(world, name="pod-2").post("/watch?wait=0", {"jobs": jobs}).json()
    assert theirs == {"cancel_requested": [], "stale": sorted(jobs)}
    # It reads the same however many jobs it covers.
    bad: list[dict[str, Any]] = [
        {},
        {"jobs": {}},
        {"jobs": [one["job"]["id"]]},
        {"jobs": {"x": "y"}},
    ]
    for body in bad:
        problem(pod.post("/watch?wait=0", body), 422, "validation_failed")
    many = {str(uuid.uuid4()): str(uuid.uuid4()) for _ in range(queue.MAX_WATCHED + 1)}
    problem(pod.post("/watch?wait=0", {"jobs": many}), 422, "validation_failed")
    assert pod.call("GET", "/watch").status_code == 405
    problem(WorkerClient("iki_wkr_wrong").post("/watch", {"jobs": jobs}), 401, "not_authenticated")


def test_a_jobs_end_answers_its_workers_watch_at_once(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the worker reports how its job ended, its watch of the job answers, so a worker
    that runs one job at a time watches its next one from the start (ADR 0441)."""
    pod = worker(world)
    queued(world)
    job = pod.lease().json()
    woken: list[str] = []
    monkeypatch.setattr(queue, "notify", woken.append)
    assert pod.report(job, "fail", reason="failed", message="exit 1").status_code == 200
    assert queue.watch_key(uuid.UUID(job["job"]["id"])) in woken
    jobs = {job["job"]["id"]: job["job"]["lease_token"]}
    assert pod.post("/watch?wait=0", {"jobs": jobs}).json() == {
        "cancel_requested": [],
        "stale": [job["job"]["id"]],
    }


def test_a_watch_of_many_jobs_takes_as_many_queries_as_of_a_few(world: World) -> None:
    from django.test.utils import CaptureQueriesContext

    pod = worker(world)
    for _ in range(4):
        queued(world)
    held = [pod.lease().json() for _ in range(4)]
    leases = {j["job"]["id"]: j["job"]["lease_token"] for j in held}
    worker_row = Worker.objects.get(name="pod-1")
    counted = []
    for some in (dict(list(leases.items())[:1]), leases):
        with CaptureQueriesContext(connection) as queries:
            queue.watched(worker_row, {uuid.UUID(k): uuid.UUID(v) for k, v in some.items()})
        counted.append(len(queries))
    assert counted[0] == counted[1], counted


def beats(*held: dict[str, Any], **state: str) -> dict[str, Any]:
    """A heartbeat of each of `held`'s jobs, by its lease, moving each on to `state`."""
    return {
        "jobs": {j["job"]["id"]: {"lease_token": j["job"]["lease_token"], **state} for j in held}
    }


def test_one_heartbeat_renews_every_lease_a_worker_holds_and_answers_for_each(
    world: World,
) -> None:
    """A heartbeat of several jobs, as a Slurm cluster's worker holds many (ADR 0440): each
    job's answer is its own, as a heartbeat of it alone would be."""
    pod = worker(world)
    for _ in range(3):
        queued(world)
    one, two, three = (pod.lease().json() for _ in range(3))
    assert pod.heartbeat(three, state="running")["cancel_requested"] is False
    api_as(world).post(f"/runs/{two['run']['id']}/cancel", {})
    Job.objects.update(lease_expires_at=timezone.now() + timedelta(seconds=5))
    before = {j.pk: j.lease_expires_at for j in Job.objects.all()}
    body = beats(one, two, state="running")
    body["jobs"][three["job"]["id"]] = {
        "lease_token": three["job"]["lease_token"],
        "state": "staging",
    }
    gone = str(uuid.uuid4())
    body["jobs"][gone] = {"lease_token": str(uuid.uuid4())}
    answer = pod.post("/heartbeat", body)
    assert answer.status_code == 200, answer.content
    said = answer.json()
    renewed = said["jobs"]
    assert sorted(renewed) == sorted([one["job"]["id"], two["job"]["id"]])
    assert renewed[one["job"]["id"]]["cancel_requested"] is False
    assert renewed[two["job"]["id"]]["cancel_requested"] is True
    assert renewed[one["job"]["id"]]["log_offset"] == 0
    assert said["stale"] == [gone]
    assert said["refused"] == {three["job"]["id"]: "A job can't go from running back to staging."}
    for j in (one, two):
        job = Job.objects.get(pk=j["job"]["id"])
        assert job.state == JobState.RUNNING
        was = before[job.pk]
        assert job.lease_expires_at is not None and was is not None
        assert job.lease_expires_at > was + timedelta(seconds=30)
        said_expires = datetime.fromisoformat(renewed[j["job"]["id"]]["lease_expires_at"])
        assert abs(said_expires - job.lease_expires_at) < timedelta(milliseconds=1)
    # A job it can't move on keeps its lease as it was: a heartbeat of it alone renews it.
    assert (
        Job.objects.get(pk=three["job"]["id"]).lease_expires_at
        == before[uuid.UUID(three["job"]["id"])]
    )
    # Another worker's heartbeat of them finds none its own, and changes nothing.
    theirs = worker(world, name="pod-2").post("/heartbeat", beats(one, two, three)).json()
    assert theirs == {
        "jobs": {},
        "stale": sorted(j["job"]["id"] for j in (one, two, three)),
        "refused": {},
    }
    bad: list[dict[str, Any]] = [
        {},
        {"jobs": {}},
        {"jobs": [one["job"]["id"]]},
        {"jobs": {"x": {"lease_token": one["job"]["lease_token"]}}},
        {"jobs": {one["job"]["id"]: {"lease_token": one["job"]["lease_token"], "state": "lost"}}},
    ]
    for each in bad:
        problem(pod.post("/heartbeat", each), 422, "validation_failed")
    many = {
        str(uuid.uuid4()): {"lease_token": str(uuid.uuid4())} for _ in range(queue.MAX_BEATING + 1)
    }
    problem(pod.post("/heartbeat", {"jobs": many}), 422, "validation_failed")
    problem(WorkerClient("iki_wkr_wrong").post("/heartbeat", body), 401, "not_authenticated")


def test_a_heartbeat_of_many_jobs_takes_as_many_queries_as_of_a_few(world: World) -> None:
    from django.test.utils import CaptureQueriesContext

    pod = worker(world)
    for _ in range(4):
        queued(world)
    held = [pod.lease().json() for _ in range(4)]
    worker_row = Worker.objects.get(name="pod-1")
    counted = []
    for some in (held[:1], held):
        given = {
            uuid.UUID(j["job"]["id"]): queue.Beating(uuid.UUID(j["job"]["lease_token"]))
            for j in some
        }
        with CaptureQueriesContext(connection) as queries:
            assert len(queue.heartbeats(worker_row, given).held) == len(some)
        counted.append(len(queries))
    assert counted[0] == counted[1], counted


@pytest.fixture
async def listening() -> AsyncIterator[Waker]:
    wakes = waker()
    wakes.listen()
    try:
        await asyncio.wait_for(wakes.listening.wait(), 5)
        yield wakes
    finally:
        await wakes.close()


async def notify(key: str) -> None:
    def send() -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_notify(%s, %s)", [queue.CHANNEL, key])

    await sync_to_async(send)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["lease", "watch_jobs"])
async def test_workers_wake_for_their_tier_or_any_watched_job(listening: Waker, kind: str) -> None:
    key = "backend" if kind == "lease" else queue.watch_key(uuid.uuid4())
    other = "vm" if kind == "lease" else queue.watch_key(uuid.uuid4())
    keys = [queue.watch_key(uuid.uuid4()), key] if kind == "watch_jobs" else [key]
    with listening.observe(keys) as seen, listening.observe([other]) as unrelated:
        watching = asyncio.create_task(listening.wait(seen, 5))
        await notify(key)
        assert await asyncio.wait_for(watching, 5) is True
        assert await listening.wait(unrelated, 0) is False
    assert not listening.events


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["lease", "watch_jobs"])
async def test_notify_after_an_empty_check_reaches_the_long_poll(
    listening: Waker, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hold the database reply until the listener has delivered the notification."""
    from django.http import HttpResponse
    from django.test import RequestFactory

    from iki_server.api import worker as api

    job = uuid.uuid4()
    token = str(uuid.uuid4())
    machine = Worker(tier="backend")
    key = machine.tier if kind == "lease" else queue.watch_key(job)
    delivered = asyncio.Event()
    signal = listening.wake
    checks = 0

    def wake(channel: str | None) -> None:
        signal(channel)
        if channel == key:
            delivered.set()

    async def check(fn: Any, *args: Any) -> Any:
        nonlocal checks
        if fn is api._authenticate:
            return machine
        checks += 1
        # Exercise the first lease (which also authenticates) and the following one.
        if checks <= 2:
            delivered.clear()
            await notify(key)
            await asyncio.wait_for(delivered.wait(), 5)
        if fn is api._first_lease:
            return machine, args[1](), None
        if fn is api._lease:
            return {"job": "ready"} if checks == 3 else None
        assert fn is queue.watched
        return queue.Watched([job] if checks == 3 else [], [])

    monkeypatch.setattr(listening, "wake", wake)
    monkeypatch.setattr(api, "db", check)
    monkeypatch.setattr(api, "RECHECK", 60.0)
    body = {"jobs": {str(uuid.uuid4()): token, str(job): token}}
    request = RequestFactory().post("/?wait=30", data=body, content_type="application/json")
    expected: dict[str, Any]
    async with asyncio.timeout(10):
        if kind == "lease":
            reply = await api.lease(request)
            expected = {"job": "ready"}
        else:
            reply = await api.watch_jobs(request)
            expected = {"cancel_requested": [str(job)], "stale": []}
    assert isinstance(reply, HttpResponse) and reply.status_code == 200
    assert json.loads(reply.content) == expected
    assert checks == 3 and not listening.events


@pytest.mark.django_db(transaction=True)
async def test_watch_lifetime_follows_the_last_waiter(listening: Waker) -> None:
    key = queue.watch_key(uuid.uuid4())
    started = asyncio.Event()

    async def watch() -> bool:
        with listening.observe([key]) as seen:
            started.set()
            return await listening.wait(seen, 30)

    first = asyncio.create_task(watch())
    await started.wait()
    with listening.observe([key]) as second:
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        listening.wake(key)
        with listening.observe([key]) as third:
            assert await listening.wait(second, 0)
            assert not await listening.wait(third, 0)
            listening.wake(None)
            assert await listening.wait(third, 0)
    assert not listening.events
    started.clear()
    last = asyncio.create_task(watch())
    await started.wait()
    await listening.close()
    assert not await asyncio.wait_for(last, 5)
    assert not listening.events


@pytest.mark.django_db(transaction=True)
async def test_finished_watches_release_all_job_keys(listening: Waker) -> None:
    for start in range(0, 10_000, queue.MAX_WATCHED):
        keys = [queue.watch_key(uuid.UUID(int=start + i)) for i in range(queue.MAX_WATCHED)]
        with listening.observe(keys) as seen:
            assert not await listening.wait(seen, 0)
        assert not listening.events


# --- Recovery ----------------------------------------------------------------------------------


def test_jobs_whose_worker_went_away_are_retried(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    job = pod.lease().json()
    expire(job)
    assert queue.recover_expired() == 1
    ended = Job.objects.get(pk=job["job"]["id"])
    assert ended.state == JobState.INTERRUPTED
    assert ended.error == {
        "code": "worker_lost",
        "message": "The worker stopped sending heartbeats.",
    }
    assert ActionRun.objects.get(pk=run["id"]).status == "queued"
    assert queue.recover_expired() == 0


def test_jobs_running_far_past_their_timeout_are_ended(world: World) -> None:
    pod = worker(world)
    run = queued(world)
    job = pod.lease().json()
    Job.objects.filter(pk=job["job"]["id"]).update(
        started_at=timezone.now() - timedelta(seconds=300 + 6 * 60)
    )
    assert queue.recover_expired() == 1
    assert Job.objects.get(pk=job["job"]["id"]).state == JobState.TIMED_OUT
    body = api_as(world).get(f"/runs/{run['id']}").json()
    assert body["status"] == "timed_out"
    assert "300s timeout" in body["error"]["message"]


def long_runs(world: World, n: int) -> None:
    """`n` attempts held at once, each well within its run's ten-day timeout: a busy
    cluster's long jobs. They're attempts of one run, which recovery doesn't mind."""
    run = queued(world)
    ActionRun.objects.filter(pk=run["id"]).update(timeout=10 * 86400)
    job = Job.objects.get(run_id=run["id"])
    started = timezone.now() - timedelta(minutes=10)
    fields = {f.attname: getattr(job, f.attname) for f in Job._meta.concrete_fields}
    copies = [
        Job(
            **{
                **fields,
                "id": uuid.uuid4(),
                "attempt": attempt,
                "state": JobState.RUNNING,
                "started_at": started,
                "lease_token": uuid.uuid4(),
                "lease_expires_at": timezone.now() + queue.LEASE_TTL,
            }
        )
        for attempt in range(2, n + 2)
    ]
    Job.objects.bulk_create(copies)


def test_an_overdue_job_is_ended_however_many_long_ones_are_within_their_timeout(
    world: World,
) -> None:
    pod = worker(world)
    queued(world)
    overdue = pod.lease().json()["job"]["id"]
    # More than a pass looks at, each started before it, and none of them due.
    long_runs(world, 501)
    Job.objects.filter(pk=overdue).update(started_at=timezone.now() - timedelta(minutes=16))
    assert queue.recover_expired() == 1
    assert Job.objects.get(pk=overdue).state == JobState.TIMED_OUT
    assert Job.objects.filter(state=JobState.RUNNING).count() == 501


def test_a_job_recovery_cant_end_doesnt_keep_the_others_from_ending(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod = worker(world)
    first, second = queued(world), queued(world)
    broken, lost = pod.lease().json(), pod.lease().json()
    expire(broken)
    expire(lost)
    # The broken one's lease ran out first, so it's the first a pass ends.
    Job.objects.filter(pk=broken["job"]["id"]).update(
        lease_expires_at=timezone.now() - timedelta(minutes=1)
    )
    end_pack = queue._end_pack

    def end_or_fail(job: Job, *args: Any) -> ActionRun:
        if str(job.pk) == broken["job"]["id"]:
            raise RuntimeError("a bug in ending this one")
        return end_pack(job, *args)

    monkeypatch.setattr(queue, "_end_pack", end_or_fail)
    with capture_logs() as logs:
        assert queue.recover_expired() == 1
    assert Job.objects.get(pk=lost["job"]["id"]).state == JobState.INTERRUPTED
    assert ActionRun.objects.get(pk=second["id"]).status == "queued"
    # The one it couldn't end is as it was, for the next pass; and the log says why.
    assert Job.objects.get(pk=broken["job"]["id"]).state == JobState.LEASED
    assert ActionRun.objects.get(pk=first["id"]).status == "running"
    (failed,) = [e for e in logs if e["event"] == "job_recovery_failed"]
    assert failed["job"] == broken["job"]["id"] and failed["log_level"] == "error"


# --- Waiting for work --------------------------------------------------------------------------


def test_lease_takes_post_and_a_wait_of_up_to_30_seconds(world: World) -> None:
    pod = worker(world)
    assert pod.call("GET", "/lease").status_code == 405
    problem(pod.call("POST", "/lease?wait=31"), 422, "validation_failed")
    problem(pod.call("POST", "/lease?wait=soon"), 422, "validation_failed")


def test_queued_jobs_are_announced(world: World, django_capture_on_commit_callbacks: Any) -> None:
    with django_capture_on_commit_callbacks() as callbacks:
        queued(world)
    assert callbacks, "launching should NOTIFY waiting workers"

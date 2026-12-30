"""``/worker/v1``: the API ``iki-worker`` uses (ADR 0043).

Not for people or the SDK: a worker registers with a registration token
(``iki_wreg_…``), then uses its own token (``iki_wkr_…``) to lease jobs and
report on them. ``POST /worker/v1/lease`` waits up to 30 seconds for a job
it can run, so idle workers make two requests a minute, not hundreds. Every
report names the lease token it got with the job; one that isn't current
answers 409 ``stale_lease``, and the worker should stop that job. While a job
runs, ``POST /worker/v1/jobs/{id}/watch`` waits the same way for its run to
be cancelled, so a cancel reaches the command at once, not at the next
heartbeat; ``POST /worker/v1/watch`` does so for every job a worker holds, as
``POST /worker/v1/heartbeat`` renews every job's lease.

Its OpenAPI document is at ``/worker/v1/openapi.json``.
"""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from django.core.handlers.asgi import ASGIRequest
from django.db import IntegrityError, transaction
from django.http import (
    FileResponse,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    StreamingHttpResponse,
)
from django.views.decorators.csrf import csrf_exempt
from ninja import Field, NinjaAPI, Query, Schema, Status
from ninja.errors import AuthenticationError, HttpError, ValidationError
from ninja.security import HttpBearer
from pydantic import field_validator

from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem, from_validation, response
from iki_server.api.security import ANONYMOUS_LIMIT, _limit
from iki_server.core import recovery_mode
from iki_server.entities import registry
from iki_server.files import instrument_collection as collection
from iki_server.files import scan_state, storage
from iki_server.files import services as files
from iki_server.files.collection_config import (
    CollectionHealthIn,
    CollectionObservation,
    CollectionPartsIn,
    CollectionPreviewIn,
    CollectionTrackedSourcePage,
    CollectionTransferIn,
    CollectionTransferOut,
    CollectionWorkerRule,
)
from iki_server.files.models import Upload, UploadState
from iki_server.org.services import Refused
from iki_server.realtime.views import db
from iki_server.runs import (
    artifacts,
    catalog,
    checkpoints,
    input_files,
    launches,
    leases,
    queue,
    setups,
    slurm,
    uploads,
    wakeup,
    worker_auth,
    worker_federation,
    workers,
)
from iki_server.runs.models import TIERS, Launch, RegistrationToken, Worker, WorkerFederation
from iki_server.usage import execution as usage_execution
from iki_server.web.ratelimit import RateLimiter, client_key
from iki_server.web.read_only import problem as read_only_problem
from iki_server.web.read_only import recovery_problem

#: The longest a lease request waits for a job.
MAX_WAIT = 30.0
#: Requests one worker may make per minute: heartbeats, progress and log chunks for its jobs.
WORKER_LIMIT = 1200


def _refuse(request: HttpRequest) -> None:
    _limit(request, RateLimiter("worker_anonymous", ANONYMOUS_LIMIT), client_key(request))


class RegistrationAuth(HttpBearer):
    """A registration token the operator or a Compute admin made, or the launch token of a
    machine Iki started (ADR 0061), to register with."""

    def authenticate(self, request: HttpRequest, token: str) -> RegistrationToken | Launch | None:
        if token.startswith(launches.LAUNCH_PREFIX):
            launch = launches.for_token(token)
            if launch is None:
                _refuse(request)
            return launch
        found = workers.registration_for(f"Bearer {token}")
        if found is None:
            _refuse(request)
        return found


class WorkerAuth(HttpBearer):
    """A worker's key-bound access token and a fresh DPoP proof."""

    openapi_scheme = "dpop"

    def __init__(self, *, collection_only: bool | None = False) -> None:
        super().__init__()
        self.collection_only = collection_only

    def authenticate(self, request: HttpRequest, _token: str) -> Worker | None:
        worker = worker_auth.authenticate(request, collection_only=self.collection_only)
        if worker is None:
            _refuse(request)
            return None
        _limit(request, RateLimiter("worker", WORKER_LIMIT), f"worker:{worker.pk}")
        return worker


api = NinjaAPI(
    title="Iki worker API",
    version="1",
    description="What `iki-worker` uses to lease jobs and report on them. Not for people.",
    urls_namespace="worker-v1",
    auth=WorkerAuth(),
    docs_url=None,
    openapi_url="/openapi.json",
)


@api.exception_handler(Problem)
def _problem(request: HttpRequest, exc: Problem) -> HttpResponse:
    return response(exc)


@api.exception_handler(ValidationError)
def _invalid(request: HttpRequest, exc: ValidationError) -> HttpResponse:
    return response(from_validation(list(exc.errors)))


@api.exception_handler(AuthenticationError)
def _unauthenticated(request: HttpRequest, exc: AuthenticationError) -> HttpResponse:
    return response(Problem(401, "The worker token is missing, wrong or revoked."))


@api.exception_handler(HttpError)
def _http_error(request: HttpRequest, exc: HttpError) -> HttpResponse:
    if exc.status_code == 400:
        return response(Problem(400, "The request body isn’t valid JSON.", code="invalid_json"))
    return response(Problem(exc.status_code, str(exc) or None))


@api.exception_handler(Refused)
def _refused(request: HttpRequest, exc: Refused) -> HttpResponse:
    if exc.field is not None:
        return response(
            Problem(
                422,
                "Some fields are invalid.",
                errors=[{"pointer": f"#/{exc.field}", "detail": str(exc)}],
            )
        )
    return response(Problem(409, str(exc), code="refused"))


@api.exception_handler(LookupError)
def _missing(request: HttpRequest, exc: LookupError) -> HttpResponse:
    return response(Problem(404, str(exc)))


@api.exception_handler(queue.OutOfScope)
def _out_of_scope(request: HttpRequest, exc: queue.OutOfScope) -> HttpResponse:
    return response(
        Problem(
            409,
            "This worker no longer runs runs in this job’s project. Stop the job and lease "
            "another.",
            code="stale_lease",
        )
    )


@api.exception_handler(leases.Stale)
def _stale(request: HttpRequest, exc: leases.Stale) -> HttpResponse:
    return response(
        Problem(
            409,
            "This worker doesn’t hold the job’s lease any more. Stop the job and lease another.",
            code="stale_lease",
        )
    )


def _worker(request: HttpRequest) -> Worker:
    worker = request.auth  # type: ignore[attr-defined]
    assert isinstance(worker, Worker)  # noqa: S101 - WorkerAuth set it
    return worker


# --- Registering -------------------------------------------------------------------------------

Bytes = Annotated[int, Field(ge=0, le=2**53)]


class Capacity(Schema):
    """What the worker can give one job. Memory and disk are in bytes."""

    cpu: float = Field(gt=0, le=4096)
    memory: Bytes
    gpu_count: int = Field(0, ge=0, le=64)
    gpu_memory: Bytes = 0
    scratch_disk: Bytes = 0


#: ``namespace/name``, such as ``iki/protein`` (ADR 0113).
PluginName = Annotated[
    str,
    Field(
        min_length=5,
        max_length=61,
        pattern=r"^[a-z][a-z0-9]*(_[a-z0-9]+)*/[a-z][a-z0-9]*(_[a-z0-9]+)*$",
        examples=["iki/protein"],
    ),
]
EnvironmentName = Annotated[
    str, Field(min_length=1, max_length=63, pattern=r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
]
BuildDigest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class PluginCode(Schema):
    """Plugin code a worker has. It leases only runs launched with that very code."""

    name: PluginName
    sha: str | None = Field(
        pattern=r"^[0-9a-f]{40}$",
        description="The commit it was built from, or null for a local directory, which "
        "runs only what a development server launches.",
    )
    environments: dict[EnvironmentName, BuildDigest] | None = Field(
        max_length=100,
        description="Each environment it has built, with that build's digest; the worker "
        "leases only runs in these. Null runs every one with the host's own software, "
        "as for development.",
    )
    bundle: str | None = Field(
        None,
        pattern=r"^[0-9a-f]{64}$",
        description="For a local directory's code, which has no commit, the SHA-256 of the "
        "bundle it fetched: it leases only while that's still the code installed, so a "
        "machine started before the directory changed never runs the old code.",
    )


class WorkerIn(Schema):
    version: str = Field(min_length=1, max_length=50, description="The iki-worker version.")
    capacity: Capacity
    plugins: list[PluginCode] = Field(
        max_length=200, description="All it runs. A worker without plugins leases nothing."
    )

    @field_validator("plugins")
    @classmethod
    def _once_each(cls, plugins: list[PluginCode]) -> list[PluginCode]:
        names = [p.name for p in plugins]
        if len(set(names)) != len(names):
            raise ValueError("lists a plugin more than once.")
        return plugins


class RegisterIn(WorkerIn):
    collection_only: bool = False
    hostname: str = Field(min_length=1, max_length=200)
    operating_system: str = Field(min_length=1, max_length=30)
    name: str = Field(
        min_length=1, max_length=200, description="Its host or pod name, for people to tell it by."
    )


def _plugins(payload: WorkerIn) -> list[dict[str, Any]]:
    return [p.model_dump() for p in sorted(payload.plugins, key=lambda p: p.name)]


class RegisteredOut(Schema):
    id: UUID
    tier: str
    admission: str
    key_fingerprint: str
    key_created_at: datetime
    heartbeat_every: int = Field(description="Seconds between heartbeats while it holds a job.")
    slurm_cluster: str = Field(
        "",
        description="The Slurm cluster it submits jobs to, from its login node (ADR 0133); "
        "empty for other workers.",
    )


@api.post(
    "/register",
    auth=RegistrationAuth(),
    response={201: RegisteredOut},
    summary="Register a worker",
)
def register(request: HttpRequest, payload: RegisterIn) -> Any:  # noqa: ANN401
    """With a registration token the operator or a Compute admin made (``iki-worker
    register``), or a machine Iki started's launch token. A self-hosted worker gets the
    token's teams, projects and labels."""
    auth = request.auth  # type: ignore[attr-defined]
    details: dict[str, Any] = {
        "name": payload.name,
        "version": payload.version,
        "capacity": payload.capacity.model_dump(),
        "plugins": _plugins(payload),
    }
    if payload.collection_only != (isinstance(auth, RegistrationToken) and auth.collection_only):
        raise Problem(403, "This registration token is for a different worker capability.")
    if payload.collection_only and payload.plugins:
        raise Refused("A collection worker cannot register compute plugins.", field="plugins")
    try:
        enrollment = worker_auth.enroll(
            request,
            bearer=request.headers["Authorization"].partition(" ")[2].strip(),
            hostname=payload.hostname,
            operating_system=payload.operating_system,
        )
        if isinstance(auth, Launch):
            template = catalog.compute().templates.get(auth.template)
            if template is None:
                raise Problem(
                    409,
                    f"This deployment no longer has the compute template `{auth.template}` it was "
                    "launched for.",
                    code="template_gone",
                )
            worker = launches.register(
                auth,
                name=payload.name,
                version=payload.version,
                capacity=details["capacity"],
                template_capacity=launches.capacity_of(template),
                enrollment=enrollment,
            )
        else:
            assert isinstance(auth, RegistrationToken)  # noqa: S101 - RegistrationAuth set it
            worker = workers.register(auth, **details, enrollment=enrollment)
    except (Launch.DoesNotExist, worker_auth.ProofError):
        _refuse(request)
        raise Problem(401, "The registration proof is missing, invalid, or already used.") from None
    except workers.FleetFull as exc:
        raise Problem(409, str(exc), code="worker_fleet_full") from None
    except IntegrityError as exc:
        _check_key_conflict(exc)
        raise
    return _registered(worker)


class WorkerFederateIn(RegisterIn):
    federation_id: UUID
    identity: str = Field(min_length=1, max_length=12000)


@api.post(
    "/federate", auth=None, response={201: RegisteredOut}, summary="Enroll with a workload identity"
)
def federate(request: HttpRequest, payload: WorkerFederateIn) -> Any:  # noqa: ANN401
    _limit(request, RateLimiter("worker_federation", 30), client_key(request))
    federation = (
        WorkerFederation.objects.select_related("registration")
        .filter(pk=payload.federation_id, revoked_at__isnull=True)
        .first()
    )
    if federation is None:
        raise Problem(401)
    if payload.collection_only != federation.registration.collection_only:
        raise Problem(403, "This federation is for a different worker capability.")
    if payload.collection_only and payload.plugins:
        raise Refused("A collection worker cannot register compute plugins.", field="plugins")
    try:
        enrollment = worker_auth.enroll(
            request,
            bearer=payload.identity,
            hostname=payload.hostname,
            operating_system=payload.operating_system,
        )
        worker_federation.verify(federation, payload.identity)
        worker = workers.register(
            federation.registration,
            name=payload.name,
            version=payload.version,
            capacity=payload.capacity.model_dump(),
            plugins=_plugins(payload),
            enrollment=enrollment,
            federation=federation,
        )
    except (worker_auth.ProofError, worker_federation.InvalidIdentity):
        raise Problem(401, "The workload identity or registration proof is invalid.") from None
    except workers.FleetFull as exc:
        raise Problem(409, str(exc), code="worker_fleet_full") from None
    except IntegrityError as exc:
        _check_key_conflict(exc)
        raise
    return _registered(worker)


def _registered(worker: Worker) -> Any:  # noqa: ANN401 - Ninja's response wrapper
    return Status(
        201,
        {
            "id": worker.pk,
            "tier": worker.tier,
            "admission": worker.admission,
            "key_fingerprint": worker.key_fingerprint,
            "key_created_at": worker.key_created_at,
            "heartbeat_every": int(leases.HEARTBEAT_EVERY.total_seconds()),
            "slurm_cluster": worker.slurm_cluster,
        },
    )


def _check_key_conflict(exc: IntegrityError) -> None:
    if (
        getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        == "iki_worker_live_key"
    ):
        raise Problem(409, "This public key is already registered.") from None


class WorkerTokenIn(Schema):
    worker_id: UUID
    assertion: str = Field(min_length=1, max_length=4096)
    identity: str = Field(default="", max_length=12000)


class WorkerTokenOut(Schema):
    access_token: str
    token_type: Literal["DPoP"] = "DPoP"  # noqa: S105 - HTTP scheme
    expires_in: int


@api.post("/token", auth=None, response=WorkerTokenOut, summary="Exchange a signed assertion")
def worker_token(
    request: HttpRequest, payload: WorkerTokenIn, response: HttpResponse
) -> dict[str, Any]:
    # The unauthenticated exchange still verifies both signatures before revealing admission.
    try:
        access = worker_auth.exchange(
            request, payload.worker_id, payload.assertion, payload.identity
        )
    except worker_auth.ProofError:
        _refuse(request)
        raise Problem(
            401, "The worker assertion or proof is invalid, expired, or already used."
        ) from None
    except worker_auth.AdmissionRequired as exc:
        _refuse(request)
        raise Problem(
            403,
            f"This worker is {exc.admission}. A Compute Admin manages worker approval.",
            code="worker_admission_required",
        ) from None
    _limit(request, RateLimiter("worker_token", 30), f"worker:{payload.worker_id}")
    response["Cache-Control"] = "no-store"
    return {"access_token": access, "expires_in": worker_auth.ACCESS_SECONDS}


class WorkerRotateIn(Schema):
    public_key: dict[str, str]
    authorization: str = Field(min_length=1, max_length=4096)
    possession: str = Field(min_length=1, max_length=4096)


class WorkerKeyOut(Schema):
    key_fingerprint: str
    key_created_at: datetime


@api.post(
    "/keys/rotate",
    auth=WorkerAuth(collection_only=None),
    response=WorkerKeyOut,
    summary="Rotate the worker key",
)
def rotate_key(request: HttpRequest, payload: WorkerRotateIn) -> dict[str, Any]:
    try:
        worker = worker_auth.rotate(
            request,
            _worker(request),
            new_key=worker_auth.Key.read(payload.public_key),
            authorization=payload.authorization,
            possession=payload.possession,
        )
    except worker_auth.ProofError:
        raise Problem(
            401, "Both the current and replacement keys must sign the rotation."
        ) from None
    except IntegrityError as exc:
        _check_key_conflict(exc)
        raise
    return {"key_fingerprint": worker.key_fingerprint, "key_created_at": worker.key_created_at}


class UpdateOut(Schema):
    """A release of iki-worker to update to (ADR 0060). It checks the release's signature
    before running it."""

    version: str
    url: str = Field(
        description="The release for this computer, with `{target}` for its target, such as "
        "`aarch64-apple-darwin`."
    )
    bundle_url: str = Field(description="Its Sigstore bundle, the same way.")


class WorkerOut(Schema):
    id: UUID
    name: str
    tier: str
    version: str
    capacity: dict[str, Any]
    plugins: list[PluginCode]
    labels: list[str] = Field(
        description="A self-hosted worker's labels, which runs are matched to it by. A Compute "
        "admin sets them."
    )
    slurm_cluster: str = Field(
        description="The Slurm cluster it submits jobs to (ADR 0133); empty for other workers."
    )
    update: UpdateOut | None = Field(
        description="For a self-hosted worker: the release to update itself to, when it's "
        "idle. Null when it runs the one it should."
    )

    @staticmethod
    def resolve_update(worker: Worker) -> dict[str, str] | None:
        return workers.update_for(worker)


def _current(worker: Worker) -> None:
    """Refuses to give an outdated worker jobs (409 ``worker_outdated``), with the release
    to update to when it can update itself."""
    try:
        workers.check_version(worker.version)
    except workers.Outdated as outdated:
        raise Problem(
            409,
            str(outdated),
            code="worker_outdated",
            extensions={"update": workers.update_for(worker)},
        ) from None


@api.get("/me", response=WorkerOut, summary="This worker")
def me(request: HttpRequest) -> Worker:
    """Whether its token still works, and what the server knows of it."""
    return _worker(request)


@api.put("/me", response=WorkerOut, summary="Say what this worker runs now")
def update_me(request: HttpRequest, payload: WorkerIn) -> Worker:
    """For a worker that kept its token, each time it starts: a new image can bring a new
    version, plugins or environments."""
    return workers.update(
        _worker(request),
        version=payload.version,
        capacity=payload.capacity.model_dump(),
        plugins=_plugins(payload),
    )


class BundleOut(Schema):
    sha256: str = Field(description="Of the `.tar.gz`, which the worker checks.")
    size: int


class EnvironmentBuildOut(Schema):
    digest: BuildDigest = Field(description="What the worker reports once it has built it.")
    kind: Literal["python", "conda"]
    python: str | None = Field(None, description="For `python`: the version uv makes it with.")
    requirements: str | None = Field(
        None, description="For `python`: the pinned, hashed requirements file in the bundle."
    )
    packages: bool = Field(
        False, description="For `python`: whether the requirements file names any packages."
    )
    lockfile: str | None = Field(None, description="For `conda`: the lockfile in the bundle.")
    runtime: str | None = Field(
        None,
        description="The plugin runtime's wheel in the bundle, which the environment installs "
        "after its packages (ADR 0288). Its SHA-256 is part of the digest.",
    )
    runtime_wasm: str | None = Field(
        None,
        description="iki-wasm's module in the bundle, for the plugin runtime's HELM reader: "
        "the environment has it at `share/iki-runtime/iki_wasm.wasm` under its prefix "
        "(ADR 0288). Its SHA-256 is part of the digest.",
    )


class AvailableOut(Schema):
    name: PluginName
    version: str
    sha: str
    bundle: BundleOut
    environments: dict[str, EnvironmentBuildOut]


class AvailableListOut(Schema):
    plugins: list[AvailableOut]


@api.get("/plugins", response=AvailableListOut, summary="Plugin code to fetch")
def available(request: HttpRequest) -> dict[str, Any]:
    """The code of each plugin this deployment installs from a commit, for a self-hosted
    worker to fetch and build (ADR 0059): it then runs what's launched now.
    A machine Iki started for runs gets only its own plugin's (ADR 0061): on a development
    server, that may be one from a local directory, whose ``sha`` is ``local``."""
    worker = _worker(request)
    mine = worker.launch.environment.partition(".")[0] if worker.launch is not None else None
    plugins = [
        {
            "name": entry["name"],
            "version": entry["version"],
            "sha": entry.get("sha") or registry.LOCAL,
            "bundle": entry["bundle"],
            "environments": entry.get("environments") or {},
        }
        for entry in (registry.installed() or {}).get("plugins", ())
        if entry.get("bundle")
        and entry.get("state", "active") == "active"
        and (entry["name"] == mine if mine is not None else bool(entry.get("sha")))
    ]
    return {"plugins": sorted(plugins, key=lambda p: p["name"])}


@api.get(
    "/plugins/{plugin:name}/{sha}",
    response={200: None},
    summary="Download a plugin's code",
    openapi_extra={
        "responses": {200: {"content": {"application/gzip": {}}, "description": "The bundle"}}
    },
)
def download_plugin(request: HttpRequest, name: str, sha: str) -> HttpResponseBase:
    """A gzipped tar of the plugin's code at that commit, which ``iki deploy build`` wrote.
    Check its SHA-256 against the list before unpacking it."""
    worker = _worker(request)
    local = sha == registry.LOCAL
    # A local plugin's code goes only to the machines a development server starts for it.
    mine = worker.launch is not None and worker.launch.environment.partition(".")[0] == name
    named = re.fullmatch(r"[0-9a-f]{40}", sha) is not None or (local and mine)
    file = registry.bundle(name, sha) if named else None
    if file is None:
        raise HttpError(404, "This deployment has no code for that plugin at that commit.")
    response = _send(request, file, "application/gzip")
    # A commit's code never changes; a local directory's may with each build.
    response["Cache-Control"] = "no-store" if local else "private, max-age=31536000, immutable"
    return response


#: How much of a file a download reads at a time.
CHUNK = 1 << 20


def _send(request: HttpRequest, file: Path, content_type: str) -> HttpResponseBase:
    """Streams `file`. Served over ASGI, as in production, it's read in a thread a chunk
    at a time, rather than by Django consuming a synchronous iterator."""
    if not isinstance(request, ASGIRequest):
        return FileResponse(file.open("rb"), content_type=content_type)

    async def chunks() -> AsyncIterator[bytes]:
        handle = await asyncio.to_thread(file.open, "rb")
        try:
            while chunk := await asyncio.to_thread(handle.read, CHUNK):
                yield chunk
        finally:
            await asyncio.to_thread(handle.close)

    response = StreamingHttpResponse(chunks(), content_type=content_type)
    response["Content-Length"] = str(file.stat().st_size)
    return response


@api.post("/deregister", response={204: None}, summary="Stop being a worker")
def deregister(request: HttpRequest) -> Any:  # noqa: ANN401
    """Revokes this worker's token, when it shuts down for good. Jobs it still holds are
    interrupted, and retried elsewhere if their action allows."""
    workers.revoke_worker(_worker(request), by=None)
    return Status(204, None)


# --- Reporting on a job ------------------------------------------------------------------------

JobState = Literal["leased", "staging", "pending", "running", "uploading"]


class LeaseIn(Schema):
    lease_token: UUID


class ExecutionIn(Schema):
    start_us: int = Field(
        ge=0, le=usage_execution.MAX_MICROS, description="Unix microseconds at process start."
    )
    end_us: int | None = Field(
        None,
        ge=0,
        le=usage_execution.MAX_MICROS,
        description="Unix microseconds when the process ended.",
    )
    exit_code: int | None = Field(None, ge=0, le=2**31 - 1)

    def span(self) -> usage_execution.Span:
        return usage_execution.Span(self.start_us, self.end_us, self.exit_code)


class ExecutionLeaseIn(LeaseIn):
    execution: ExecutionIn | None = None

    def span(self) -> usage_execution.Span | None:
        return self.execution.span() if self.execution is not None else None


class HeartbeatIn(ExecutionLeaseIn):
    state: JobState | None = Field(
        None, description="What it's doing now: staging inputs, running, or uploading results."
    )


class HeartbeatOut(Schema):
    lease_expires_at: datetime
    cancel_requested: bool = Field(
        description="Someone cancelled the run: stop the command, then report `cancelled`."
    )
    log_offset: int | None = Field(
        None,
        description="How much of the job's log the server has, in bytes of UTF-8: where a "
        "worker that restarted sends the rest from. Always given; optional for workers, "
        "since servers before it don't give it (ADR 0167).",
    )


@api.post("/jobs/{job_id}/heartbeat", response=HeartbeatOut, summary="Keep a lease")
def heartbeat(request: HttpRequest, job_id: UUID, payload: HeartbeatIn) -> dict[str, Any]:
    try:
        beat = queue.heartbeat(
            _worker(request), job_id, payload.lease_token, payload.state, span=payload.span()
        )
    except ValueError as error:
        raise Problem(409, str(error), code="wrong_state") from None
    return {
        "lease_expires_at": beat.lease_expires_at,
        "cancel_requested": beat.cancel_requested,
        "log_offset": beat.log_offset,
    }


class HeartbeatsIn(Schema):
    jobs: dict[UUID, HeartbeatIn] = Field(
        min_length=1,
        max_length=queue.MAX_BEATING,
        description=f"Each job it holds, by its ID, with what a heartbeat of it says: from 1 "
        f"to {queue.MAX_BEATING} of them.",
    )


class HeartbeatsOut(Schema):
    jobs: dict[str, HeartbeatOut] = Field(
        description="Each job whose lease it renewed, with what a heartbeat of it answers."
    )
    stale: list[UUID] = Field(
        description="Jobs this worker doesn't hold any more, as `stale_lease` says of one: "
        "stop each."
    )
    refused: dict[str, str] = Field(
        description="Jobs that can't go to the state given, with why, as `wrong_state` "
        "says of one: their leases weren't renewed."
    )


@api.post("/heartbeat", response=HeartbeatsOut, summary="Keep several leases")
def heartbeats(request: HttpRequest, payload: HeartbeatsIn) -> dict[str, Any]:
    """A job's heartbeat for every job a worker holds, in one request, as a cluster's
    worker holds many (ADR 0440): each job's answer is its own."""
    beats = queue.heartbeats(
        _worker(request),
        {
            job: queue.Beating(beat.lease_token, beat.state, beat.span())
            for job, beat in payload.jobs.items()
        },
    )
    return {
        "jobs": {
            str(job): {
                "lease_expires_at": beat.lease_expires_at,
                "cancel_requested": beat.cancel_requested,
                "log_offset": beat.log_offset,
            }
            for job, beat in beats.held.items()
        },
        "stale": beats.stale,
        "refused": {str(job): why for job, why in beats.refused.items()},
    }


class SlurmAllocIn(Schema):
    cpu: float | None = Field(None, ge=0, description="CPUs Slurm allocated (`AllocTRES` cpu).")
    memory: int | None = Field(None, ge=0, description="Bytes of memory it allocated.")
    gpu_count: int | None = Field(None, ge=0, description="GPUs it allocated.")


class SlurmUsageIn(Schema):
    elapsed: int | None = Field(None, ge=0, description="Seconds it ran (`ElapsedRaw`).")
    cpu_seconds: float | None = Field(None, ge=0, description="CPU time it used (`TotalCPU`).")
    max_rss: int | None = Field(None, ge=0, description="Bytes of its largest RSS (`MaxRSS`).")
    alloc: SlurmAllocIn | None = None


class SlurmIn(LeaseIn):
    """What Slurm reports of the job, as ``sbatch``, ``squeue`` and ``sacct`` say. Each
    field is optional: the worker sends what changed."""

    slurm_id: str | None = Field(
        None, pattern=r"^[0-9]+(_[0-9]+)?(\+[0-9]+)?$", description="Its Slurm job ID."
    )
    state: slurm.State | None = Field(None, description="Its Slurm state, such as `PENDING`.")
    reason: str | None = Field(
        None, max_length=200, description="Why it's pending, or how it ended, as Slurm says."
    )
    nodes: str | None = Field(None, max_length=500, description="The nodes it ran on.")
    exit_code: str | None = Field(
        None, pattern=r"^[0-9]{1,3}:[0-9]{1,3}$", description="Its `ExitCode`, as `code:signal`."
    )
    submitted_at: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    usage: SlurmUsageIn | None = None
    image_signer: str | None = Field(
        None, max_length=500, description="Who signed the image it ran, as cosign verified."
    )


class SlurmOut(Schema):
    slurm_id: str
    state: str
    lease_expires_at: datetime


@api.post("/jobs/{job_id}/slurm", response=SlurmOut, summary="Report a Slurm job")
def slurm_report(request: HttpRequest, job_id: UUID, payload: SlurmIn) -> dict[str, Any]:
    """For a cluster's worker (ADR 0133): what Slurm reports of the job it submitted."""
    worker = _worker(request)
    given = payload.model_dump(exclude={"lease_token"}, exclude_none=True)
    with transaction.atomic():
        job = queue.held(worker, job_id, payload.lease_token)
        placed = slurm.report(job, given)
    return {
        "slurm_id": placed.slurm_id,
        "state": placed.state,
        "lease_expires_at": job.lease_expires_at,
    }


class ProgressIn(LeaseIn):
    fraction: float = Field(ge=0, le=1)
    message: str = Field("", max_length=500)


@api.post("/jobs/{job_id}/progress", response={204: None}, summary="Report progress")
def progress(request: HttpRequest, job_id: UUID, payload: ProgressIn) -> Any:  # noqa: ANN401
    queue.progress(_worker(request), job_id, payload.lease_token, payload.fraction, payload.message)
    return Status(204, None)


class LogIn(LeaseIn):
    offset: int = Field(ge=0, description="Where this chunk starts, in bytes of UTF-8.")
    text: str = Field(max_length=256 * 1024)


class LogOut(Schema):
    next_offset: int


@api.post("/jobs/{job_id}/logs", response=LogOut, summary="Send log output")
def logs(request: HttpRequest, job_id: UUID, payload: LogIn) -> dict[str, int]:
    """Chunks go in order. Sending one again (after a timeout, say) is harmless; skipping
    ahead answers 409 ``log_gap`` with where the log continues, in ``next_offset``."""
    try:
        end = queue.append_log(
            _worker(request), job_id, payload.lease_token, payload.offset, payload.text
        )
    except leases.LogGap as gap:
        raise Problem(
            409,
            str(gap),
            code="log_gap",
            errors=[{"pointer": "#/offset", "detail": f"Send from byte {gap.expected}."}],
            extensions={"next_offset": gap.expected},
        ) from None
    return {"next_offset": end}


class FailIn(ExecutionLeaseIn):
    reason: Literal["failed", "timed_out", "interrupted", "cancelled"] = Field(
        description="`failed`: the command's own error. `timed_out`: it ran past its timeout. "
        "`interrupted`: the machine was stopped. `cancelled`: it was asked to stop."
    )
    message: str = Field("", max_length=2000)


class FailOut(Schema):
    run_status: str = Field(description="`queued` again if it's retried; otherwise how it ended.")


@api.post("/jobs/{job_id}/fail", response=FailOut, summary="End an attempt without results")
def fail(request: HttpRequest, job_id: UUID, payload: FailIn) -> dict[str, str]:
    run = queue.fail(
        _worker(request),
        job_id,
        payload.lease_token,
        payload.reason,
        payload.message,
        span=payload.span(),
    )
    return {"run_status": run.status}


class CompleteIn(ExecutionLeaseIn):
    output: dict[str, Any] = Field(
        description="The command's output.json (`run-output/v1`). Up to 2.5 MB; files come "
        "separately."
    )


class OutputErrorOut(Schema):
    pointer: str = Field(description="Where in the output, as a JSON pointer.")
    detail: str


class CompleteOut(Schema):
    run_status: str = Field(
        description="`succeeded` if the results were written; `failed` (`invalid_output`) or "
        "`rejected` if they weren't. Either way the output is kept with the run. `running` "
        "when its creates came in a file: Iki is importing them (ADR 0056), and the job is "
        "over for the worker all the same. `parked` when it parked on an outside API's job "
        "(ADR 0130): Iki polls the job, and runs it again with `resume` once it's done."
    )
    code: str | None = None
    message: str | None = None
    errors: list[OutputErrorOut] = Field(default_factory=list)


@api.post("/jobs/{job_id}/complete", response=CompleteOut, summary="Finish with results")
def complete(request: HttpRequest, job_id: UUID, payload: CompleteIn) -> dict[str, Any]:
    """Writes the results in one transaction, all or none, after checking them against
    what the action declares. Whatever the answer, the attempt is over: don't retry it."""
    run = queue.complete(
        _worker(request), job_id, payload.lease_token, payload.output, span=payload.span()
    )
    error = run.error or {}
    return {
        "run_status": run.status,
        "code": error.get("code"),
        "message": error.get("message"),
        "errors": error.get("errors", []),
    }


# --- An environment's setup build (ADR 0075) ---------------------------------------------------


class SetupHeartbeatOut(Schema):
    lease_expires_at: datetime
    cancel_requested: bool = Field(
        description="Someone cancelled the build: stop the script, then report `cancelled`."
    )


@api.post(
    "/setups/{setup_id}/heartbeat", response=SetupHeartbeatOut, summary="Keep a setup's lease"
)
def setup_heartbeat(request: HttpRequest, setup_id: UUID, payload: LeaseIn) -> dict[str, Any]:
    expires, cancelled = setups.heartbeat(_worker(request), setup_id, payload.lease_token)
    return {"lease_expires_at": expires, "cancel_requested": cancelled}


@api.post("/setups/{setup_id}/progress", response={204: None}, summary="Report a setup's progress")
def setup_progress(request: HttpRequest, setup_id: UUID, payload: ProgressIn) -> Any:  # noqa: ANN401
    setups.progress(
        _worker(request), setup_id, payload.lease_token, payload.fraction, payload.message
    )
    return Status(204, None)


@api.post("/setups/{setup_id}/logs", response=LogOut, summary="Send a setup's log output")
def setup_logs(request: HttpRequest, setup_id: UUID, payload: LogIn) -> dict[str, int]:
    """As for a job's log."""
    try:
        end = setups.append_log(
            _worker(request), setup_id, payload.lease_token, payload.offset, payload.text
        )
    except leases.LogGap as gap:
        raise Problem(
            409,
            str(gap),
            code="log_gap",
            errors=[{"pointer": "#/offset", "detail": f"Send from byte {gap.expected}."}],
            extensions={"next_offset": gap.expected},
        ) from None
    return {"next_offset": end}


class VolumeManifestIn(Schema):
    files: int = Field(ge=0, description="Regular files and symbolic links in the volume.")
    bytes: int = Field(ge=0, description="The regular files' sizes, added up.")
    sha256: str = Field(
        pattern=r"^[a-f0-9]{64}$",
        description="Of the volume's canonical listing (ADR 0373): each file's path, size and "
        "SHA-256, and each link's target, sorted by path.",
    )


class SetupFinishIn(LeaseIn):
    outcome: Literal["succeeded", "failed", "timed_out", "interrupted", "cancelled"] = Field(
        description="`succeeded`: the script exited 0, and its volumes are snapshotted next. "
        "Otherwise as for a job's `fail`."
    )
    message: str = Field("", max_length=2000)
    data_version: str = Field(
        "",
        max_length=200,
        description="What the data is, as the script said in IKI_OUTPUT: `PDB 2026-10-01`, say.",
    )
    volumes: dict[str, VolumeManifestIn] = Field(
        default_factory=dict,
        description="What each volume the setup fills holds, by name, as the worker read it "
        "once the script succeeded. Required for `succeeded`: one for each volume.",
    )


class SetupFinishOut(Schema):
    state: str = Field(description="`snapshotting` once it succeeded; otherwise how it ended.")


@api.post("/setups/{setup_id}/finish", response=SetupFinishOut, summary="End a setup build")
def setup_finish(request: HttpRequest, setup_id: UUID, payload: SetupFinishIn) -> dict[str, str]:
    try:
        build = setups.finish(
            _worker(request),
            setup_id,
            payload.lease_token,
            payload.outcome,
            payload.message,
            payload.data_version,
            {name: manifest.model_dump() for name, manifest in payload.volumes.items()},
        )
    except setups.ManifestsMissing as missing:
        raise Problem(
            422,
            str(missing),
            code="volume_manifests_missing",
            errors=[{"pointer": "#/volumes", "detail": str(missing)}],
        ) from None
    return {"state": build.state}


# --- Uploading result files --------------------------------------------------------------------


class UploadIn(LeaseIn):
    name: str = Field(max_length=1000, description="Its file name, such as model_1.pdb.")
    media_type: str = Field(max_length=255, description="Such as chemical/x-pdb.")
    size: int = Field(ge=0, description="Bytes.")
    sha256: str = Field(min_length=64, max_length=64, description="Of its bytes, as hex.")


class ArtifactIn(LeaseIn):
    path: str = Field(
        max_length=500,
        description="Where the command wrote it, relative to its output directory, such as "
        "msas/uniref90.a3m. One of the action's `artifacts.keep` patterns must match it.",
    )
    media_type: str = Field(max_length=255, description="Such as text/plain.")
    size: int = Field(ge=0, description="Bytes.")
    sha256: str = Field(min_length=64, max_length=64, description="Of its bytes, as hex.")


class PartsIn(LeaseIn):
    numbers: list[int] | None = Field(
        None, max_length=1000, description="The parts to sign again; all of them if left out."
    )


class PartOut(Schema):
    number: int
    size: int = Field(description="Bytes this part must hold.")
    url: str = Field(description="PUT the part's bytes here. It works for an hour.")


class UploadOut(Schema):
    id: UUID
    state: Literal["pending", "checking", "ready", "failed", "cancelled", "expired"]
    file: UUID | None = Field(
        alias="file_id", description="Once ready: the file's ID, for output.json."
    )
    error: str = Field(description="Why it failed.")


class StartedOut(UploadOut):
    parts: list[PartOut]


def _storage() -> None:
    if not storage.configured():
        raise Problem(503, str(storage.NotConfigured()), code="storage_not_configured")


@api.post("/jobs/{job_id}/uploads", response={201: StartedOut}, summary="Upload a result file")
def start_upload(request: HttpRequest, job_id: UUID, payload: UploadIn) -> Any:  # noqa: ANN401
    """Answers with the parts to PUT. Then finish it, and finish it again until it's `ready`
    (Iki checks the bytes), and attach its file to entities in output.json."""
    _storage()
    upload = uploads.start(
        _worker(request),
        job_id,
        payload.lease_token,
        name=payload.name,
        media_type=payload.media_type,
        size=payload.size,
        sha256=payload.sha256,
    )
    parts = files.parts(upload, workers=True) if upload.state == UploadState.PENDING else []
    return Status(201, {**_upload_out(upload), "parts": parts})


@api.post("/jobs/{job_id}/artifacts", response={201: StartedOut}, summary="Upload an artifact")
def start_artifact(request: HttpRequest, job_id: UUID, payload: ArtifactIn) -> Any:  # noqa: ANN401
    """A file the command wrote that the action keeps (ADR 0068), whether the command
    succeeded or not. Answers with the parts to PUT; then finish it like a result file,
    under `uploads/{id}`. Its `file_id` stays null: an artifact isn't a file."""
    _storage()
    upload = artifacts.start(
        _worker(request),
        job_id,
        payload.lease_token,
        path=payload.path,
        media_type=payload.media_type,
        size=payload.size,
        sha256=payload.sha256,
    )
    parts = files.parts(upload, workers=True) if upload.state == UploadState.PENDING else []
    return Status(201, {**_upload_out(upload), "parts": parts})


class CheckpointIn(LeaseIn):
    size: int = Field(ge=0, description="Bytes of the packed checkpoint directory.")
    sha256: str = Field(min_length=64, max_length=64, description="Of its bytes, as hex.")


@api.post("/jobs/{job_id}/checkpoints", response={201: StartedOut}, summary="Save a checkpoint")
def start_checkpoint(request: HttpRequest, job_id: UUID, payload: CheckpointIn) -> Any:  # noqa: ANN401
    """For a checkpointable action (ADR 0069): the command's checkpoint directory, packed as
    an uncompressed tar file of its regular files and directories. Answers with the parts to
    PUT; then finish it like a result file, under `uploads/{id}`, until it's `ready`. A later
    attempt resumes from the newest one that's ready."""
    _storage()
    upload = checkpoints.start(
        _worker(request), job_id, payload.lease_token, size=payload.size, sha256=payload.sha256
    )
    parts = files.parts(upload, workers=True) if upload.state == UploadState.PENDING else []
    return Status(201, {**_upload_out(upload), "parts": parts})


class CheckpointDownloadOut(Schema):
    url: str = Field(description="GET the checkpoint's bytes here. It works for five minutes.")
    size: int = Field(description="Bytes.")
    sha256: str = Field(description="Of its bytes, as hex: check them against it.")


@api.post(
    "/jobs/{job_id}/checkpoints/{checkpoint_id}/download",
    response=CheckpointDownloadOut,
    summary="Download a checkpoint",
)
def download_checkpoint(
    request: HttpRequest, job_id: UUID, checkpoint_id: UUID, payload: LeaseIn
) -> dict[str, Any]:
    """The checkpoint the run input's `job.checkpoint.saved` names, which an earlier attempt
    saved. Ask again for a new URL if it runs out."""
    _storage()
    found, url = checkpoints.download(_worker(request), job_id, payload.lease_token, checkpoint_id)
    return {"url": url, "size": found.upload.size, "sha256": found.upload.sha256}


@api.post(
    "/jobs/{job_id}/checkpoints/{checkpoint_id}/restored",
    response={204: None},
    summary="Say a checkpoint was restored",
)
def restored_checkpoint(
    request: HttpRequest, job_id: UUID, checkpoint_id: UUID, payload: LeaseIn
) -> Status[None]:
    """Once the checkpoint is unpacked into the command's checkpoint directory, before the
    command starts: the attempt records that it resumed from it. Not said for one that
    couldn't be restored, so the attempt starts afresh."""
    checkpoints.restored(_worker(request), job_id, payload.lease_token, checkpoint_id)
    return Status(204, None)


def _upload_out(upload: Upload) -> dict[str, Any]:
    # Existing workers poll "checking" until they may attach a result or use an artifact.
    state, error = upload.state, upload.error
    if state == UploadState.SCANNING:
        state = UploadState.CHECKING
    if state == UploadState.READY:
        source = (
            upload.file.blob if upload.file_id is not None and upload.file is not None else upload
        )
        decision = scan_state.status_for(source)
        if decision.state == "pending":
            state = UploadState.CHECKING
        elif not decision.usable:
            state = UploadState.FAILED
            if decision.state == "infected":
                error = "This file is quarantined."
            elif decision.reason == "too_large":
                # As a run's held input says (runs.included.held): what the deployment can change.
                error = (
                    "This file is held: it's larger than this deployment scans, and its policy "
                    "holds files it can't scan."
                )
            else:
                error = "This file could not be scanned and is held."
    return {
        "id": upload.pk,
        "state": state,
        "file_id": upload.file_id if state == UploadState.READY else None,
        "error": error,
    }


@api.post(
    "/jobs/{job_id}/uploads/{upload_id}/parts",
    response=list[PartOut],
    summary="Sign a result file's parts again",
)
def sign_parts(
    request: HttpRequest, job_id: UUID, upload_id: UUID, payload: PartsIn
) -> list[dict[str, Any]]:
    _storage()
    return uploads.parts(_worker(request), job_id, payload.lease_token, upload_id, payload.numbers)


@api.post(
    "/jobs/{job_id}/uploads/{upload_id}/complete",
    response=UploadOut,
    summary="Finish a result file",
)
def complete_upload(
    request: HttpRequest, job_id: UUID, upload_id: UUID, payload: LeaseIn
) -> dict[str, Any]:
    """Once every part is in. Ask again until it's `ready` (or `failed`): finishing it again
    changes nothing."""
    _storage()
    return _upload_out(uploads.complete(_worker(request), job_id, payload.lease_token, upload_id))


class DownloadOut(Schema):
    url: str = Field(description="GET the file's bytes here. It works for five minutes.")
    name: str
    media_type: str
    size: int = Field(description="Bytes.")
    sha256: str = Field(description="Of its bytes, as hex: check them against it.")


@api.post("/jobs/{job_id}/files/{file_id}", response=DownloadOut, summary="Download an input file")
def download(request: HttpRequest, job_id: UUID, file_id: UUID, payload: LeaseIn) -> dict[str, Any]:
    """For a file the job's inputs hold (the run input's ``files``). Ask again for a new
    URL if it runs out."""
    _storage()
    found, url = input_files.download(_worker(request), job_id, payload.lease_token, file_id)
    return {
        "url": url,
        "name": found.name,
        "media_type": found.media_type,
        "size": found.blob.size,
        "sha256": found.blob.sha256,
    }


# --- Leasing (an async view, outside django-ninja) ---------------------------------------------


def _authenticate(request: HttpRequest) -> Worker:
    worker = worker_auth.authenticate(request)
    if worker is None:
        _refuse(request)
        raise Problem(401, "The worker token is missing, wrong or revoked.")
    _limit(request, RateLimiter("worker", WORKER_LIMIT), f"worker:{worker.pk}")
    return worker


@contextmanager
def _lease_window() -> Iterator[None]:
    with recovery_mode.background_writes() as (paused, why):
        if why:
            raise read_only_problem(why)
        if paused:
            raise recovery_problem(paused)
        yield


def _claim_lease(worker: Worker) -> dict[str, Any] | None:
    # A machine started for a setup build runs that, and nothing else (ADR 0075).
    if worker.launch_id is not None and worker.launch is not None and worker.launch.setup_id:
        setup = setups.lease(worker)
        return setup[1] if setup is not None else None
    found = queue.lease(worker)
    return found[1] if found is not None else None


def _lease(worker: Worker) -> dict[str, Any] | None:
    with _lease_window():
        return _claim_lease(worker)


def _first_lease(
    request: HttpRequest, clock: Callable[[], float]
) -> tuple[Worker, float, dict[str, Any] | None]:
    """Authenticate and make the first attempt on the same database connection."""
    # Authentication records worker contact and proof, so it also belongs inside the fence.
    with _lease_window():
        worker = _authenticate(request)
        _current(worker)
        return worker, clock(), _claim_lease(worker)


def _wait(request: HttpRequest) -> float:
    raw = request.GET.get("wait", str(MAX_WAIT))
    try:
        wait = float(raw)
    except ValueError:
        raise Problem(
            422,
            "`wait` is a number of seconds.",
            errors=[{"parameter": "wait", "detail": f"Use 0 to {MAX_WAIT:g}."}],
        ) from None
    if not 0 <= wait <= MAX_WAIT:
        raise Problem(
            422,
            f"`wait` is from 0 to {MAX_WAIT:g} seconds.",
            errors=[{"parameter": "wait", "detail": f"Use 0 to {MAX_WAIT:g}."}],
        )
    return wait


#: While waiting, how often to look again anyway (a retry's backoff ends without a notice).
RECHECK = 10.0


def _no_store(reply: HttpResponseBase) -> HttpResponseBase:
    reply["Cache-Control"] = "no-store"
    return reply


def _lease_token(request: HttpRequest) -> UUID:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        raise Problem(400, "The request body isn’t valid JSON.", code="invalid_json") from None
    try:
        return UUID(str(body["lease_token"]))
    except (KeyError, TypeError, ValueError):
        raise Problem(
            422,
            "Some fields are invalid.",
            errors=[{"pointer": "#/lease_token", "detail": "The job’s lease token."}],
        ) from None


@csrf_exempt
async def watch(request: HttpRequest, job_id: UUID) -> HttpResponseBase:
    """``POST /worker/v1/jobs/{id}/watch?wait=30`` with ``{"lease_token": …}``: answers
    ``{"cancel_requested": true}`` the moment someone cancels the run, or ``false`` after
    ``wait`` seconds, and the worker asks again. 409 ``stale_lease`` once the worker
    doesn't hold the job. It doesn't renew the lease: heartbeats do that.
    """
    if request.method != "POST":
        return response(Problem(405, headers={"Allow": "POST"}))
    try:
        wait = _wait(request)
        worker = await db(_authenticate, request)
        token = _lease_token(request)
    except Problem as problem:
        return response(problem)
    waker = wakeup.waker()
    loop_time = asyncio.get_running_loop().time
    deadline = loop_time() + wait
    while True:
        with waker.observe([queue.watch_key(job_id)]) as seen:
            try:
                cancelled = await db(queue.cancel_requested, worker, job_id, token)
            except leases.Stale as stale:
                return _stale(request, stale)
            left = deadline - loop_time()
            if cancelled or left <= 0 or waker.closing.is_set():
                return _no_store(
                    HttpResponse(
                        json.dumps({"cancel_requested": cancelled}), content_type="application/json"
                    )
                )
            await waker.wait(seen, min(left, RECHECK))


def _leases(request: HttpRequest) -> dict[UUID, UUID]:
    """A watch's ``{"jobs": {job ID: lease token, …}}``."""
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        raise Problem(400, "The request body isn’t valid JSON.", code="invalid_json") from None
    given = body.get("jobs") if isinstance(body, dict) else None
    invalid = Problem(
        422,
        "Some fields are invalid.",
        errors=[
            {
                "pointer": "#/jobs",
                "detail": f"Each job's ID, with its lease token: from 1 to "
                f"{queue.MAX_WATCHED} of them.",
            }
        ],
    )
    if not isinstance(given, dict) or not 0 < len(given) <= queue.MAX_WATCHED:
        raise invalid
    try:
        return {UUID(str(job)): UUID(str(token)) for job, token in given.items()}
    except ValueError:
        raise invalid from None


@csrf_exempt
async def watch_jobs(request: HttpRequest) -> HttpResponseBase:
    """``POST /worker/v1/watch?wait=30`` with ``{"jobs": {job ID: lease token, …}}``: a
    job's watch for every job a worker holds, in one request, as a cluster's worker holds
    many (ADR 0167). Answers ``{"cancel_requested": [...], "stale": [...]}`` the moment
    someone cancels any of their runs, or any isn't the worker's any more (as
    ``stale_lease`` says of one), or both empty after ``wait`` seconds, and the worker asks
    again. It doesn't renew the leases: heartbeats do that.
    """
    if request.method != "POST":
        return response(Problem(405, headers={"Allow": "POST"}))
    try:
        wait = _wait(request)
        worker = await db(_authenticate, request)
        leases = _leases(request)
    except Problem as problem:
        return response(problem)
    waker = wakeup.waker()
    keys = [queue.watch_key(job) for job in leases]
    loop_time = asyncio.get_running_loop().time
    deadline = loop_time() + wait
    while True:
        with waker.observe(keys) as seen:
            found = await db(queue.watched, worker, leases)
            left = deadline - loop_time()
            if found.cancel_requested or found.stale or left <= 0 or waker.closing.is_set():
                answer = {
                    "cancel_requested": [str(j) for j in found.cancel_requested],
                    "stale": [str(j) for j in found.stale],
                }
                return _no_store(HttpResponse(json.dumps(answer), content_type="application/json"))
            await waker.wait(seen, min(left, RECHECK))


@csrf_exempt
async def lease(request: HttpRequest) -> HttpResponseBase:
    """``POST /worker/v1/lease?wait=30``: the next job this worker should run.

    200 with the job's run input (``spec/…/run-input/v1``), or, on a machine started for an
    environment's setup, the build's setup input (``spec/…/setup-input/v1``); or 204 if none
    came within ``wait`` seconds, and the worker asks again.
    """
    if request.method != "POST":
        return response(Problem(405, headers={"Allow": "POST"}))
    waker = wakeup.waker()
    loop_time = asyncio.get_running_loop().time
    try:
        wait = _wait(request)
        # Authentication and the first claim share a connection. Only then do we
        # know which tier's generation matters.
        tier = None
        while True:
            with waker.observe(TIERS if tier is None else [tier]) as seen:
                if tier is None:
                    worker, began, found = await db(_first_lease, request, loop_time)
                    tier = worker.tier
                    deadline = began + wait
                else:
                    found = await db(_lease, worker)
                if found is not None:
                    break
                left = deadline - loop_time()
                if left <= 0 or waker.closing.is_set():
                    return _no_store(HttpResponse(status=204))
                await waker.wait({tier: seen[tier]}, min(left, RECHECK))
    except Problem as problem:
        return response(problem)
    return _no_store(
        HttpResponse(json.dumps(found, separators=(",", ":")), content_type="application/json")
    )


# --- Instrument file collection ----------------------------------------------------------------

collection_auth = WorkerAuth(collection_only=True)


class CollectionPartOut(Schema):
    number: int
    size: int
    url: str


@api.get("/collection/rules", response=list[CollectionWorkerRule], auth=collection_auth)
def collection_rules(request: HttpRequest) -> list[dict[str, Any]]:
    return collection.assigned(_worker(request))


@api.post("/collection/rules/{rule_id}/health", response={204: None}, auth=collection_auth)
def collection_health(
    request: HttpRequest, rule_id: UUID, payload: CollectionHealthIn
) -> Status[None]:
    collection.heartbeat(_worker(request), rule_id, payload)
    return Status(204, None)


@api.get(
    "/collection/rules/{rule_id}/sources",
    response=CollectionTrackedSourcePage,
    auth=collection_auth,
)
def collection_sources(
    request: HttpRequest,
    rule_id: UUID,
    version: int,
    params: Query[PageParams],
) -> dict[str, Any]:
    return page(collection.tracked(_worker(request), rule_id, version), params)


@api.post(
    "/collection/rules/{rule_id}/observe", response=CollectionTransferOut, auth=collection_auth
)
def collection_observe(
    request: HttpRequest, rule_id: UUID, payload: CollectionObservation
) -> dict[str, Any]:
    return collection.observe(_worker(request), rule_id, payload)


@api.post(
    "/collection/rules/{rule_id}/files/{item_id}/parts",
    response=list[CollectionPartOut],
    auth=collection_auth,
)
def collection_parts(
    request: HttpRequest,
    rule_id: UUID,
    item_id: UUID,
    payload: CollectionPartsIn,
) -> list[dict[str, Any]]:
    item = collection.uploading(_worker(request), rule_id, item_id, payload.version)
    if item.upload is None or item.upload.state != UploadState.PENDING:
        return []
    return collection.parts(item.upload, payload.numbers)


@api.post(
    "/collection/rules/{rule_id}/files/{item_id}/complete",
    response=CollectionTransferOut,
    auth=collection_auth,
)
def collection_complete(
    request: HttpRequest,
    rule_id: UUID,
    item_id: UUID,
    payload: CollectionTransferIn,
) -> dict[str, Any]:
    item = collection.uploading(_worker(request), rule_id, item_id, payload.version)
    if item.upload is not None:
        item.upload = files.complete(item.upload)
    item.refresh_from_db()
    return collection.transfer(item)


@api.post("/collection/rules/{rule_id}/preview", response={204: None}, auth=collection_auth)
def collection_preview(
    request: HttpRequest, rule_id: UUID, payload: CollectionPreviewIn
) -> Status[None]:
    collection.preview_report(_worker(request), rule_id, payload)
    return Status(204, None)

"""The container tier (ADR 0061): the provisioner starts a Kubernetes Job's pod for each
queued run, its worker registers with a token made for that pod alone and runs one job, and
what Kubernetes reports is reconciled with what Iki launched. Kubernetes here is a fake
that keeps what it's asked for; the dev cluster's end-to-end checks use a real one."""

import base64
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from api_client import problem
from django.db.models import F
from django.utils import timezone
from org_world import World, build_world
from test_api_entities import api_as
from test_runs import TEMPLATE, protein
from test_workers import WorkerClient

from iki_server.audit.models import AuditEvent
from iki_server.entities import registry
from iki_server.runs import catalog, provisioner
from iki_server.runs.kubernetes import LABEL, KubernetesError
from iki_server.runs.models import ActionRun, Job, JobState, Launch, LaunchState, RunStatus, Worker

pytestmark = pytest.mark.django_db

COLABFOLD = "acme/prediction.predict_with_colabfold"
IMAGE = (
    "ghcr.io/acme/colabfold@sha256:2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae"
)
WORKER_IMAGE = "ghcr.io/yogesh-dhande/iki-worker:0.1.0@sha256:" + "b" * 64
GI = 1024**3
CUSTOMER_IMAGE = "registry.example.com/lab/tools@sha256:" + "a" * 64
NEW_CUSTOMER_IMAGE = "registry.example.com/lab/tools@sha256:" + "b" * 64
CUSTOMER_ENVIRONMENT = "acme/prediction.colabfold"


@pytest.fixture
def world(settings: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[World]:
    settings.IKI_RUNS_NAMESPACE = "iki-runs"
    settings.IKI_RUNS_NAMESPACES = ["gpu-runs"]
    settings.IKI_RUNS_WORKER_IMAGE = WORKER_IMAGE
    settings.IKI_RUNS_SERVER_URL = "https://iki.example.com"
    compute = json.loads(Path(catalog._compute_file()).read_text())  # type: ignore[arg-type]
    compute["templates"]["gpu-t4"] = {
        **TEMPLATE,
        "name": "gpu-t4",
        "provisioner": "k8s_job",
        "lifecycle": "ephemeral",
        "capacity": {
            "cpu": 4,
            "memory": 16 * GI,
            "gpu_count": 1,
            "gpu_memory": 16 * GI,
            "scratch_disk": 50 * GI,
        },
        "max_concurrent": 3,
        "kubernetes": {
            "node_selector": {"iki.ikisci.org/pool": "gpu"},
            "tolerations": [
                {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}
            ],
            "runtime_class": "nvidia",
        },
    }
    compute["bindings"]["acme/prediction.colabfold"] = {
        "environment": "acme/prediction.colabfold",
        "templates": [["gpu-t4", 0]],
    }
    file = tmp_path / "with-containers.json"
    file.write_text(json.dumps(compute))
    monkeypatch.setenv("IKI_COMPUTE_FILE", str(file))
    catalog.compute.cache_clear()
    yield build_world()
    catalog.compute.cache_clear()


@pytest.fixture(autouse=True)
def keep_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    from iki_server.realtime import views

    monkeypatch.setattr(views, "close_old_connections", lambda: None)


class FakeCluster:
    """Keeps the Jobs, Secrets and pods the provisioner makes, as Kubernetes would."""

    def __init__(self) -> None:
        self.made: dict[tuple[str, str], dict[str, Any]] = {}
        self.secrets: dict[tuple[str, str], dict[str, Any]] = {}
        self.pod_status: dict[tuple[str, str], dict[str, Any]] = {}
        self.refuse: str | None = None
        self.deleted: list[str] = []
        self.labelled: dict[tuple[str, str], dict[str, str]] = {}
        #: PVCs and VolumeSnapshots, by kind, namespace and name (ADR 0075).
        self.objects: dict[tuple[str, str, str], dict[str, Any]] = {}

    def create_job(self, namespace: str, job: dict[str, Any], secret: dict[str, Any]) -> None:
        if self.refuse:
            raise KubernetesError(403, self.refuse)
        name = job["metadata"]["name"]
        self.secrets[(namespace, secret["metadata"]["name"])] = secret
        self.made[(namespace, name)] = {**job, "status": {}}

    def jobs(self, namespace: str) -> list[dict[str, Any]]:
        return [job for (ns, _), job in self.made.items() if ns == namespace]

    def pods(self, namespace: str) -> list[dict[str, Any]]:
        return [
            {
                "metadata": {
                    "name": f"{name}-x1y2z",
                    "labels": {
                        **job["spec"]["template"]["metadata"]["labels"],
                        **self.labelled.get((ns, f"{name}-x1y2z"), {}),
                    },
                    "creationTimestamp": status.get("created"),
                },
                "status": status.get("status", {}),
            }
            for (ns, name), job in self.made.items()
            if ns == namespace and (status := self.pod_status.get((ns, name), {})) is not None
        ]

    def delete_job(self, namespace: str, name: str) -> None:
        self.made.pop((namespace, name), None)
        self.secrets.pop((namespace, name), None)
        self.deleted.append(name)

    def label_pod(self, namespace: str, name: str, labels: dict[str, str | None]) -> None:
        mine = self.labelled.setdefault((namespace, name), {})
        for key, value in labels.items():
            if value is None:
                mine.pop(key, None)
            else:
                mine[key] = value

    def create(self, namespace: str, kind: str, manifest: dict[str, Any]) -> None:
        key = (kind, namespace, manifest["metadata"]["name"])
        if key in self.objects:
            raise KubernetesError(409, "already exists")
        self.objects[key] = {**manifest, "status": {}}

    def list(self, namespace: str, kind: str, selector: str) -> list[dict[str, Any]]:
        label, _, value = selector.partition("=")
        return [
            item
            for (k, ns, _), item in self.objects.items()
            if k == kind
            and ns == namespace
            and label in item["metadata"].get("labels", {})
            and (not value or item["metadata"]["labels"][label] == value)
        ]

    def delete(self, namespace: str, kind: str, name: str) -> None:
        self.objects.pop((kind, namespace, name), None)

    # What happens to the pods.

    def only(self) -> tuple[str, dict[str, Any]]:
        ((_, name), job), *rest = self.made.items()
        assert not rest, list(self.made)
        return name, job

    def token(self, name: str, namespace: str = "iki-runs") -> str:
        return base64.b64decode(self.secrets[(namespace, name)]["data"]["token"]).decode()

    def waiting(self, name: str, reason: str, message: str, since: datetime) -> None:
        self.pod_status[("iki-runs", name)] = {
            "created": since.isoformat(),
            "status": {
                "containerStatuses": [
                    {"name": "run", "state": {"waiting": {"reason": reason, "message": message}}}
                ]
            },
        }

    def unschedulable(self, name: str, message: str) -> None:
        self.pod_status[("iki-runs", name)] = {
            "status": {
                "conditions": [
                    {
                        "type": "PodScheduled",
                        "status": "False",
                        "reason": "Unschedulable",
                        "message": message,
                    }
                ]
            }
        }

    def finish(self, name: str, namespace: str = "iki-runs", *, ok: bool = True) -> None:
        condition = {"type": "Complete" if ok else "Failed", "status": "True"}
        if not ok:
            condition["message"] = "Pod failed: its worker exited 1."
        self.made[(namespace, name)]["status"] = {"conditions": [condition]}


def queue_run(world: World, name: str = "ACDE") -> dict[str, Any]:
    runner = api_as(world, "runner")
    abl = protein(runner, world.project, name=name)
    made = runner.post(
        f"/actions/{COLABFOLD}/runs",
        {"project": str(world.project.pk), "inputs": {"protein": abl["id"]}},
    )
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def register(token: str, name: str = "iki-run-pod") -> Any:
    return WorkerClient(token).post(
        "/register",
        {
            "name": name,
            # Whatever the pod says it has, it gets the template's.
            "version": "0.1.0",
            "capacity": {"cpu": 64, "memory": 512 * GI, "gpu_count": 8},
            "plugins": [{"name": "acme/dna", "sha": None, "environments": None}],
        },
    )


def later(minutes: float) -> datetime:
    return timezone.now() + timedelta(minutes=minutes)


@pytest.fixture
def customer_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    plugins = registry.plugins()
    plugin = plugins["acme/prediction"]
    environment = replace(
        plugin.environments["colabfold"], image=None, customer_image_required=True
    )
    monkeypatch.setitem(
        plugins,
        plugin.name,
        replace(plugin, environments={**plugin.environments, environment.name: environment}),
    )


def bind_customer_image(image: str, *, pull_secret: str | None = None) -> None:
    version = registry.plugins()["acme/prediction"].version.split("-")[0].split("+")[0]

    def change(compute: dict[str, Any]) -> None:
        compute["image_bindings"] = [
            {
                "environment": CUSTOMER_ENVIRONMENT,
                "plugin_version": f"=={version}",
                "image": image,
                "pull_secret": pull_secret,
            }
        ]

    rewrite_compute(change)


# --- Starting pods ---------------------------------------------------------------------------


def test_customer_image_runs_at_its_pinned_digest_and_uses_pull_secret_reference(
    world: World, customer_environment: None, settings: Any
) -> None:
    settings.IKI_RUNS_IMAGE_PULL_SECRETS = ["default-registry"]
    bind_customer_image(CUSTOMER_IMAGE, pull_secret="licensed-registry")
    run = queue_run(world)
    # An updated binding applies to later runs. The queued run keeps its image and pull reference.
    bind_customer_image(NEW_CUSTOMER_IMAGE, pull_secret="new-registry")
    cluster = FakeCluster()
    assert provisioner.tick(cluster) == (1, 0)
    name, job = cluster.only()
    pod = job["spec"]["template"]["spec"]
    assert pod["containers"][0]["image"] == CUSTOMER_IMAGE
    assert pod["imagePullSecrets"] == [{"name": "default-registry"}, {"name": "licensed-registry"}]
    assert Launch.objects.get(name=name).image == CUSTOMER_IMAGE

    assert start_pod(cluster, name).lease().status_code == 200
    response = api_as(world, "runner").get(f"/runs/{run['id']}/attempts")
    assert response.status_code == 200, response.content
    (attempt,) = response.json()["items"]
    assert attempt["environment_build"] == "sha256:" + "a" * 64
    assert "licensed-registry" not in response.content.decode()


def test_a_required_customer_image_without_a_matching_binding_refuses_to_queue(
    world: World, customer_environment: None
) -> None:
    runner = api_as(world, "runner")
    abl = protein(runner, world.project, name="ACDE")
    response = runner.post(
        f"/actions/{COLABFOLD}/runs",
        {"project": str(world.project.pk), "inputs": {"protein": abl["id"]}},
    )
    assert response.status_code == 409, response.content
    detail = response.json()["detail"]
    assert CUSTOMER_ENVIRONMENT in detail
    assert "deployment-supplied image" in detail and "compute.yaml" in detail
    assert not ActionRun.objects.exists()


def test_a_deployment_without_a_container_tier_says_its_actions_need_one(
    world: World, customer_environment: None
) -> None:
    """Such as an installation on one machine, whose compute has backend machines alone
    (ADR 0402): a container-tier action says what it needs before anything else, and isn't
    queued to wait."""

    def backend_only(compute: dict[str, Any]) -> None:
        kept = {n for n, t in compute["templates"].items() if t["provisioner"] == "backend_pool"}
        compute["templates"] = {n: compute["templates"][n] for n in kept}
        compute["bindings"] = {
            qualified: {**binding, "templates": [t for t in binding["templates"] if t[0] in kept]}
            for qualified, binding in compute["bindings"].items()
        }

    rewrite_compute(backend_only)
    needs = (
        "It runs in a container image of its own, on the container tier, which this "
        "deployment doesn't have. Run it on a deployment with a container tier."
    )
    assert catalog.availability(catalog.action(COLABFOLD)) == catalog.Availability(False, needs)  # type: ignore[arg-type]
    runner = api_as(world, "runner")
    abl = protein(runner, world.project, name="ACDE")
    response = runner.post(
        f"/actions/{COLABFOLD}/runs",
        {"project": str(world.project.pk), "inputs": {"protein": abl["id"]}},
    )
    assert response.status_code == 409, response.content
    assert response.json()["detail"] == needs
    assert not ActionRun.objects.exists()
    # The backend actions beside it still run there.
    assert catalog.availability(catalog.action("acme/protein.compute_properties")).available  # type: ignore[arg-type]


def test_compute_admin_sees_each_environment_needing_an_image_and_the_unused_pins(
    world: World, customer_environment: None
) -> None:
    """Each environment that asks for an image, with the binding its installed release
    matches; and the bindings none matches, each saying why, so stale pins show."""
    admin = api_as(world, "compute_admin")
    version = registry.plugins()["acme/prediction"].version
    release = version.split("-")[0].split("+")[0]
    response = admin.get("/compute/image-bindings")
    assert response.status_code == 200, response.content
    assert response.json() == {
        "environments": [
            {
                "environment": CUSTOMER_ENVIRONMENT,
                "label": "Colabfold",
                "plugin": "acme/prediction",
                "plugin_title": "Acme/prediction",
                "installed_version": version,
                "binding": None,
            }
        ],
        "unused": [],
    }

    bind_customer_image(CUSTOMER_IMAGE, pull_secret="licensed-registry")

    def stale(compute: dict[str, Any]) -> None:
        current = compute["image_bindings"][0]
        compute["image_bindings"] += [
            {**current, "plugin_version": ">=999", "pull_secret": None},
            {**current, "environment": "acme/prediction.alphafold-gpu"},
            {**current, "environment": "acme/retired.tools"},
        ]

    rewrite_compute(stale)
    response = admin.get("/compute/image-bindings")
    assert response.status_code == 200, response.content
    found = response.json()
    assert found["environments"] == [
        {
            "environment": CUSTOMER_ENVIRONMENT,
            "label": "Colabfold",
            "plugin": "acme/prediction",
            "plugin_title": "Acme/prediction",
            "installed_version": version,
            "binding": {
                "plugin_version": f"=={release}",
                "image": CUSTOMER_IMAGE,
                "pull_secret": "licensed-registry",
            },
        }
    ]
    assert [
        (u["environment"], u["plugin_version"], u["installed_version"], u["reason"])
        for u in found["unused"]
    ] == [
        ("acme/prediction.alphafold-gpu", f"=={release}", version, "not_requested"),
        (CUSTOMER_ENVIRONMENT, ">=999", version, "other_release"),
        ("acme/retired.tools", f"=={release}", None, "not_installed"),
    ]
    assert found["unused"][1]["image"] == CUSTOMER_IMAGE
    assert found["unused"][1]["pull_secret"] is None

    # Two bindings for one release: neither applies, and both say why.
    rewrite_compute(
        lambda compute: compute["image_bindings"].append(
            {**compute["image_bindings"][0], "image": NEW_CUSTOMER_IMAGE}
        )
    )
    found = admin.get("/compute/image-bindings").json()
    assert found["environments"][0]["binding"] is None
    assert [u["image"] for u in found["unused"] if u["reason"] == "overlapping"] == [
        CUSTOMER_IMAGE,
        NEW_CUSTOMER_IMAGE,
    ]
    problem(api_as(world, "runner").get("/compute/image-bindings"), 403, "forbidden")


def test_a_queued_run_gets_a_pod_that_runs_its_image_with_iki_worker(world: World) -> None:
    run = queue_run(world)
    cluster = FakeCluster()
    assert provisioner.tick(cluster) == (1, 0)
    name, job = cluster.only()
    launch = Launch.objects.get()
    assert (launch.name, launch.template, launch.environment, launch.image) == (
        name,
        "gpu-t4",
        "acme/prediction.colabfold",
        IMAGE,
    )
    assert launch.state == LaunchState.STARTING
    assert job["metadata"]["labels"][LABEL] == str(launch.pk)
    assert job["spec"]["backoffLimit"] == 0
    pod = job["spec"]["template"]["spec"]
    (init,) = pod["initContainers"]
    (main,) = pod["containers"]
    # Iki's signed worker copies itself in; the run's own image runs it.
    assert init["image"] == WORKER_IMAGE
    assert init["command"] == ["iki-worker", "install", "/iki/bin"]
    assert main["image"] == IMAGE
    assert main["command"] == ["/iki/bin/iki-worker", "start", "--once"]
    assert {"name": "iki-bin", "mountPath": "/iki/bin", "readOnly": True} in main["volumeMounts"]
    # Exactly the template's size, on its nodes.
    wanted = {
        "cpu": "4000m",
        "memory": str(16 * GI),
        "ephemeral-storage": str(50 * GI),
        "nvidia.com/gpu": "1",
    }
    assert main["resources"] == {"requests": wanted, "limits": wanted}
    assert pod["nodeSelector"] == {"iki.ikisci.org/pool": "gpu"}
    assert pod["tolerations"][0]["key"] == "nvidia.com/gpu"
    assert pod["runtimeClassName"] == "nvidia"
    # PodSecurity "restricted", and nothing of Kubernetes' API.
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    for container in (init, main):
        assert container["securityContext"] == {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        }
    env = {e["name"]: e.get("value", e.get("valueFrom")) for e in main["env"]}
    assert env["IKI_URL"] == "https://iki.example.com"
    assert env["IKI_WORKER_ENVIRONMENT"] == "acme/prediction.colabfold"
    assert env["IKI_WORKER_IMAGE"] == IMAGE
    assert env["IKI_REGISTRATION_TOKEN"] == {"secretKeyRef": {"name": name, "key": "token"}}
    assert "IKI_ALLOW_HTTP" not in env
    # The token is in the Secret alone, and only its hash in the database.
    token = cluster.token(name)
    assert token.startswith("iki_wlch_")
    assert token not in json.dumps(job)
    assert launch.token_hash != token
    event = AuditEvent.objects.get(action="worker.launched")
    assert event.data["image"] == IMAGE
    assert token not in json.dumps(event.data)
    # A pod is already starting for it.
    assert provisioner.tick(cluster) == (0, 0)
    assert ActionRun.objects.get(pk=run["id"]).status == RunStatus.QUEUED


def test_no_more_pods_start_than_the_template_allows(world: World) -> None:
    for i in range(5):
        queue_run(world, name="ACDEFGHIK"[: i + 1])
    cluster = FakeCluster()
    assert provisioner.tick(cluster) == (3, 0)
    assert provisioner.tick(cluster) == (0, 0)
    assert Launch.objects.count() == 3


def test_no_pod_starts_for_a_run_waiting_for_its_files_scans(world: World) -> None:
    """A machine for it would find nothing it may lease until the scans are done (ADR 0234)."""
    run = queue_run(world)
    waiting = Job.objects.filter(run_id=run["id"])
    waiting.update(scan_wait_started_at=timezone.now())
    cluster = FakeCluster()
    assert provisioner.tick(cluster) == (0, 0)
    assert not cluster.made
    waiting.update(scan_wait_ended_at=timezone.now())
    assert provisioner.tick(cluster) == (1, 0)


def test_a_template_in_another_namespace_runs_there_if_allowed(world: World, settings: Any) -> None:
    compute = catalog.compute()
    compute.templates["gpu-t4"].kubernetes["namespace"] = "gpu-runs"
    queue_run(world)
    cluster = FakeCluster()
    assert provisioner.tick(cluster) == (1, 0)
    assert next(iter(cluster.made))[0] == "gpu-runs"
    settings.IKI_RUNS_NAMESPACES = []
    queue_run(world, name="ACDEF")
    assert provisioner.tick(cluster) == (0, 0)


def test_when_kubernetes_refuses_the_pod_it_backs_off(world: World) -> None:
    queue_run(world)
    cluster = FakeCluster()
    cluster.refuse = 'jobs.batch is forbidden: User "system:serviceaccount:iki:iki-provisioner"'
    assert provisioner.tick(cluster) == (0, 0)
    launch = Launch.objects.get()
    assert (launch.state, launch.ended_reason) == (LaunchState.ENDED, "failed")
    assert "forbidden" in launch.message
    cluster.refuse = None
    # It waits before trying again, and longer each time.
    assert provisioner.tick(cluster) == (0, 0)
    assert provisioner.tick(cluster, later(1)) == (1, 0)


# --- The pod's worker ------------------------------------------------------------------------


def test_the_pods_worker_runs_one_job_of_its_environment_with_its_image(world: World) -> None:
    queue_run(world)
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    token = cluster.token(name)
    made = register(token, name=f"{name}-x1y2z")
    assert made.status_code == 201, made.content
    assert made.json()["tier"] == "container"
    # The token is spent.
    assert register(token).status_code == 401
    worker = Worker.objects.get(pk=made.json()["id"])
    assert worker.capacity == {
        "cpu": 4,
        "memory": 16 * GI,
        "gpu_count": 1,
        "gpu_memory": 16 * GI,
        "scratch_disk": 50 * GI,
    }
    digest = IMAGE.rpartition("@")[2]
    assert worker.plugins == [
        {"name": "acme/prediction", "sha": None, "environments": {"colabfold": digest}}
    ]
    launch = Launch.objects.get()
    assert launch.state == LaunchState.RUNNING
    # Another environment's runs aren't for it, even on its tier.
    pod = WorkerClient(made.json()["id"])
    leased = pod.lease()
    assert leased.status_code == 200, leased.content
    job = Job.objects.get(pk=leased.json()["job"]["id"])
    assert (job.template, job.environment_build) == ("gpu-t4", digest)
    # One job, then it's done.
    queue_run(world, name="ACDEF")
    assert pod.lease().status_code == 204
    # Stopping ends its launch; the pod's Job finishes and Kubernetes removes it.
    assert pod.post("/deregister").status_code == 204
    launch.refresh_from_db()
    assert (launch.state, launch.ended_reason) == (LaunchState.ENDED, "finished")


def test_a_newly_launched_worker_can_read_its_status_with_local_plugin_code(world: World) -> None:
    queue_run(world)
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    Launch.objects.filter(name=name).update(plugin_sha="")
    enrolled = register(cluster.token(name))
    assert enrolled.status_code == 201, enrolled.content
    pod = WorkerClient(enrolled.json()["id"])
    status = pod.call("GET", "/me")
    assert status.status_code == 200, status.content
    assert status.json()["plugins"][0]["sha"] is None


def test_launch_tokens_work_once_and_not_for_long(world: World) -> None:
    queue_run(world)
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    Launch.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    problem(register(cluster.token(name)), 401, "not_authenticated")
    # The pod that never registered is ended, and another started for the run.
    assert provisioner.tick(cluster, later(1)) == (1, 1)
    ended = Launch.objects.get(name=name)
    assert ended.ended_reason == "never_started"
    assert name in cluster.deleted


# --- Reconciling -----------------------------------------------------------------------------


def test_a_pod_that_cant_pull_its_image_is_ended_and_its_runs_fail_in_the_end(
    world: World,
) -> None:
    run = queue_run(world)
    cluster = FakeCluster()
    for attempt in range(provisioner.GIVE_UP_AFTER):
        started, _ = provisioner.tick(cluster)
        assert started == 1, attempt
        name, _ = cluster.only()
        pulling = 'Back-off pulling image "colabfold"'
        # A registry hiccup gets a little while to clear.
        cluster.waiting(name, "ImagePullBackOff", pulling, timezone.now())
        assert provisioner.tick(cluster) == (0, 0)
        stuck = timezone.now() - provisioner.IMAGE_GRACE - timedelta(seconds=1)
        cluster.waiting(name, "ImagePullBackOff", pulling, stuck)
        # Ended, and no other pod tried straight away.
        assert provisioner.tick(cluster) == (0, 1)
        assert name in cluster.deleted
        Launch.objects.update(ended_at=F("ended_at") - timedelta(minutes=5))
    failed = ActionRun.objects.get(pk=run["id"])
    assert failed.status == RunStatus.FAILED
    assert failed.error is not None
    assert failed.error["code"] == "machine_unavailable"
    assert IMAGE in failed.error["message"]
    assert "couldn't be pulled" in failed.error["message"]
    reasons = set(Launch.objects.values_list("ended_reason", flat=True))
    assert reasons == {"image_unavailable"}


def test_a_running_pod_that_disappears_interrupts_its_job(world: World) -> None:
    run = queue_run(world)
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    made = register(cluster.token(name))
    pod = WorkerClient(made.json()["id"])
    assert pod.lease().status_code == 200
    # Someone deleted the Job, or its node went away with it.
    cluster.made.clear()
    _, ended = provisioner.tick(cluster, later(2))
    assert ended == 1
    launch = Launch.objects.get(name=name)
    assert launch.ended_reason == "gone"
    assert Worker.objects.get(pk=made.json()["id"]).revoked_at is not None
    attempt = Job.objects.get(run_id=run["id"], attempt=1)
    assert attempt.state == JobState.INTERRUPTED
    assert pod.lease().status_code == 401


def test_a_finished_job_ends_its_launch_and_a_stray_one_is_deleted(world: World) -> None:
    queue_run(world)
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, job = cluster.only()
    cluster.finish(name, ok=False)
    provisioner.tick(cluster)
    launch = Launch.objects.get(name=name)
    assert (launch.ended_reason, launch.message) == ("failed", "Pod failed: its worker exited 1.")
    # A Job Iki didn't launch, or whose launch ended, goes.
    stray = json.loads(json.dumps(job))
    stray["metadata"]["name"] = "iki-run-stray"
    stray["metadata"]["labels"][LABEL] = "0190d2a6-0000-7000-8000-000000000000"
    stray["status"] = {}
    cluster.made[("iki-runs", "iki-run-stray")] = stray
    provisioner.reconcile(cluster, later(1))
    assert "iki-run-stray" in cluster.deleted


def test_a_run_says_what_its_pod_is_waiting_for(world: World) -> None:
    run = queue_run(world)
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    cluster.unschedulable(name, "0/3 nodes are available: 3 Insufficient nvidia.com/gpu.")
    provisioner.tick(cluster)
    got = api_as(world, "runner").get(f"/runs/{run['id']}").json()
    assert got["waiting"] == (
        "Waiting for a machine: 0/3 nodes are available: 3 Insufficient nvidia.com/gpu."
    )


# --- Warm, persistent pods (ADR 0062) --------------------------------------------------------

SCREEN = "acme/prediction.screen_with_colabfold"


def rewrite_compute(change: Any) -> None:
    file = Path(catalog._compute_file())  # type: ignore[arg-type]
    compute = json.loads(file.read_text())
    change(compute)
    file.write_text(json.dumps(compute))
    catalog.compute.cache_clear()


@pytest.fixture
def warm(world: World) -> World:
    """A persistent template, kept one pod warm, bound to ColabFold ahead of the per-run
    one: actions that ask for a persistent machine run on it."""

    def change(compute: dict[str, Any]) -> None:
        compute["templates"]["gpu-warm"] = {
            **compute["templates"]["gpu-t4"],
            "name": "gpu-warm",
            "provisioner": "k8s_deployment",
            "lifecycle": "persistent",
            "min_warm": 1,
            "idle_shutdown": 600,
        }
        compute["bindings"]["acme/prediction.colabfold"]["templates"] = [
            ["gpu-warm", 0],
            ["gpu-t4", 1],
        ]

    rewrite_compute(change)
    return world


def screen(world: World, name: str = "ACDE") -> dict[str, Any]:
    runner = api_as(world, "runner")
    abl = protein(runner, world.project, name=name)
    made = runner.post(
        f"/actions/{SCREEN}/runs",
        {"project": str(world.project.pk), "inputs": {"protein": abl["id"]}},
    )
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def start_pod(cluster: FakeCluster, name: str) -> WorkerClient:
    made = register(cluster.token(name), name=f"{name}-x1y2z")
    assert made.status_code == 201, made.content
    return WorkerClient(made.json()["id"])


def fail(pod: WorkerClient, leased: Any) -> None:
    assert leased.status_code == 200, leased.content
    ended = pod.report(leased.json(), "fail", reason="failed", message="no")
    assert ended.status_code == 200, ended.content


def test_a_persistent_template_keeps_a_pod_warm_that_runs_one_job_after_another(
    warm: World,
) -> None:
    cluster = FakeCluster()
    # With nothing queued, it starts the one pod the template keeps warm, and no more.
    assert provisioner.tick(cluster) == (1, 0)
    assert provisioner.tick(cluster) == (0, 0)
    name, job = cluster.only()
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["command"] == ["/iki/bin/iki-worker", "start"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["IKI_WORKER_CLEAN_DIR"] == "/iki/scratch"
    assert "IKI_WORKER_IDLE_EXIT" not in env
    launch = Launch.objects.get()
    assert (launch.template, launch.once, len(launch.spec)) == ("gpu-warm", False, 64)
    pod = start_pod(cluster, name)
    # A run goes to the warm pod: none starts for it.
    screen(warm)
    assert provisioner.tick(cluster) == (0, 0)
    first = pod.lease()
    assert Job.objects.get(pk=first.json()["job"]["id"]).template == "gpu-warm"
    # While it's busy, another run gets a pod of its own.
    screen(warm, name="ACDEF")
    assert provisioner.tick(cluster) == (1, 0)
    # And the warm pod takes the next job when it's done with the first.
    fail(pod, first)
    second = pod.lease()
    assert second.status_code == 200, second.content
    assert Launch.objects.get(pk=launch.pk).state == LaunchState.RUNNING


def test_a_warm_pod_cannot_lease_a_new_customer_image(
    warm: World, customer_environment: None
) -> None:
    bind_customer_image(CUSTOMER_IMAGE)
    cluster = FakeCluster()
    assert provisioner.tick(cluster) == (1, 0)
    old_name, _ = cluster.only()
    assert Launch.objects.get(name=old_name).image == CUSTOMER_IMAGE
    old = start_pod(cluster, old_name)

    bind_customer_image(NEW_CUSTOMER_IMAGE)
    run = screen(warm)
    assert old.lease().status_code == 204
    started, _ = provisioner.tick(cluster)
    assert started == 1
    new_launch = Launch.objects.get(image=NEW_CUSTOMER_IMAGE)
    assert start_pod(cluster, new_launch.name).lease().status_code == 200
    job = Job.objects.get(run_id=run["id"])
    assert job.environment_build == "sha256:" + "b" * 64


def lease_after_demand(monkeypatch: pytest.MonkeyPatch, pod: WorkerClient) -> list[Any]:
    """Has `pod` lease a job just after each tick reads what's queued, as a warm pod's
    worker, woken as a run is queued, does when it beats the provisioner to it."""
    leased: list[Any] = []
    read = provisioner.demand

    def then_lease(*args: Any, **kwargs: Any) -> Any:
        groups = read(*args, **kwargs)
        leased.append(pod.lease())
        return groups

    monkeypatch.setattr(provisioner, "demand", then_lease)
    return leased


def test_a_job_a_warm_pod_leases_as_the_provisioner_looks_gets_no_pod_of_its_own(
    warm: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    pod = start_pod(cluster, name)
    screen(warm)
    # The run was queued when the provisioner read what's queued, and the warm pod had it
    # by the time it counted the free pods: it's no job that no free pod can take.
    leased = lease_after_demand(monkeypatch, pod)
    assert provisioner.tick(cluster) == (0, 0)
    assert [each.status_code for each in leased] == [200]
    assert Launch.objects.count() == 1
    # Its next job goes to the same pod, the only one there is.
    fail(pod, leased[0])
    screen(warm, name="ACDEF")
    assert provisioner.tick(cluster) == (0, 0)
    assert [each.status_code for each in leased] == [200, 200]
    assert Launch.objects.count() == 1


def test_jobs_beyond_what_the_warm_pod_leases_as_the_provisioner_looks_get_pods(
    warm: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    pod = start_pod(cluster, name)
    screen(warm)
    screen(warm, name="ACDEF")
    leased = lease_after_demand(monkeypatch, pod)
    # The warm pod took one of the two: the other gets a pod, and only it.
    assert provisioner.tick(cluster) == (1, 0)
    assert [each.status_code for each in leased] == [200]
    assert Launch.objects.exclude(state=LaunchState.ENDED).count() == 2


def test_runs_that_ask_for_a_fresh_machine_never_go_to_a_warm_one(warm: World) -> None:
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    pod = start_pod(cluster, name)
    queue_run(warm)  # predict_with_colabfold: lifecycle ephemeral
    assert pod.lease().status_code == 204
    assert provisioner.tick(cluster) == (1, 0)
    fresh = Launch.objects.get(template="gpu-t4")
    assert fresh.once
    command = cluster.made[("iki-runs", fresh.name)]["spec"]["template"]["spec"]["containers"][0]
    assert command["command"][-1] == "--once"


def test_idle_pods_beyond_the_warm_ones_stop_and_a_busy_one_never_does(warm: World) -> None:
    cluster = FakeCluster()
    screen(warm)
    screen(warm, name="ACDEF")
    assert provisioner.tick(cluster) == (2, 0)
    pods = [start_pod(cluster, name) for (_, name) in list(cluster.made)]
    for pod in pods:
        fail(pod, pod.lease())
    # Both are idle now; not for long enough yet.
    assert provisioner.tick(cluster, later(5)) == (0, 0)
    # Past idle_shutdown, one stops: the template keeps one warm.
    assert provisioner.tick(cluster, later(11)) == (0, 1)
    stopped = Launch.objects.get(state=LaunchState.ENDED)
    assert (stopped.ended_reason, stopped.message) == ("idle", "Nothing ran on it for 10 minutes.")
    assert cluster.deleted == [stopped.name]
    assert AuditEvent.objects.filter(
        action="worker.launch_ended", target_id=str(stopped.pk), data__reason="idle"
    ).exists()
    kept = Launch.objects.get(state=LaunchState.RUNNING)
    statuses = sorted(pod.lease().status_code for pod in pods)
    assert statuses == [204, 401]  # the stopped pod's worker was revoked
    # A pod holding a job is never stopped, even when the provisioner decides to.
    screen(warm, name="ACDEFG")
    survivor = next(p for p in pods if p.lease().status_code == 200)
    assert survivor is not None
    from iki_server.runs import launches

    assert not launches.stop_if_idle(kept, "idle", "")
    assert provisioner.tick(cluster, later(60)) == (0, 0)


def test_warm_pods_are_replaced_once_idle_when_their_template_changes(warm: World) -> None:
    cluster = FakeCluster()
    provisioner.tick(cluster)
    name, _ = cluster.only()
    pod = start_pod(cluster, name)
    screen(warm)
    leased = pod.lease()

    def bigger(compute: dict[str, Any]) -> None:
        compute["templates"]["gpu-warm"]["capacity"]["cpu"] = 8

    rewrite_compute(bigger)
    # Busy, it keeps going.
    assert provisioner.tick(cluster) == (0, 0)
    fail(pod, leased)
    # Idle, it's replaced by one started as the template says now.
    assert provisioner.tick(cluster) == (1, 1)
    old = Launch.objects.get(name=name)
    assert (old.ended_reason, old.message) == (
        "replaced",
        "Its template, or how Iki starts run pods, changed.",
    )
    new = Launch.objects.exclude(state=LaunchState.ENDED).get()
    container = cluster.made[("iki-runs", new.name)]["spec"]["template"]["spec"]["containers"][0]
    assert container["resources"]["limits"]["cpu"] == "8000m"


# --- Admission (ADR 0063) --------------------------------------------------------------------

DENIED = (
    'admission webhook "policy.sigstore.dev" denied the request: validation failed: failed '
    "policy: iki-runs: spec.template.spec.containers[0].image\n" + IMAGE + " signature keyless "
    "validation failed for authority approved"
)


def test_pods_the_cluster_refuses_fail_their_runs_saying_what_to_check(world: World) -> None:
    run = queue_run(world)
    cluster = FakeCluster()
    cluster.refuse = DENIED
    assert provisioner.tick(cluster) == (0, 0)
    launch = Launch.objects.get()
    assert launch.ended_reason == "refused"
    assert launch.message.startswith(
        'The cluster refused to start it: admission webhook "policy.sigstore.dev" denied'
    )
    # It waits before trying again, and gives up after the third time.
    assert provisioner.tick(cluster, later(0.1)) == (0, 0)
    assert Launch.objects.count() == 1
    provisioner.tick(cluster, later(1))
    assert ActionRun.objects.get(pk=run["id"]).status == RunStatus.QUEUED
    provisioner.tick(cluster, later(3))
    assert Launch.objects.filter(ended_reason="refused").count() == 3
    failed = ActionRun.objects.get(pk=run["id"])
    assert failed.status == RunStatus.FAILED
    error = failed.error
    assert error is not None
    assert error["code"] == "machine_unavailable"
    assert "No machine could start for it, 3 times." in error["message"]
    assert "the deployment's build approved `" + IMAGE + "`" in error["message"]


def test_other_refusals_back_off_without_failing_runs(world: World) -> None:
    run = queue_run(world)
    cluster = FakeCluster()
    cluster.refuse = 'jobs.batch is forbidden: User "system:serviceaccount:iki:iki" cannot create'
    for minutes in (0, 1, 3, 7):
        provisioner.tick(cluster, later(minutes))
    assert set(Launch.objects.values_list("ended_reason", flat=True)) == {"failed"}
    assert ActionRun.objects.get(pk=run["id"]).status == RunStatus.QUEUED

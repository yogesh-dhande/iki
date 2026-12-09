"""After a restore, machines pull runs' images from the restored deployment's mirror of the
source's registry, by the same digest (ADR 0375): what each launch path is given, and what
the records keep."""

import json
from typing import Any

import pytest
from test_container_tier import FakeCluster, queue_run, world  # noqa: F401 - the fixture
from test_gce import IMAGE as GCE_IMAGE
from test_gce import MACHINES, request, template

from iki_server.audit.models import AuditEvent
from iki_server.runs import ec2, images, kubernetes, provisioner
from iki_server.runs.gce import startup_script
from iki_server.runs.models import Launch

SOURCE = "us-central1-docker.pkg.dev/lost-project/iki-prod-plugins"
MIRROR = "us-central1-docker.pkg.dev/new-project/iki-prod-plugins"
DIGEST = "sha256:" + "4" * 64


@pytest.fixture
def aliased(settings: Any) -> None:
    settings.IKI_IMAGE_REGISTRY_ALIASES = {
        SOURCE: MIRROR,
        f"{SOURCE}/fold": "eu.gcr.io/fold-mirror/fold",
        "ghcr.io/acme": "us-central1-docker.pkg.dev/new-project/acme",
    }


@pytest.mark.usefixtures("aliased")
@pytest.mark.parametrize(
    ("image", "pulled"),
    [
        # Moved to the mirror, by the same digest.
        (f"{SOURCE}/live_check-machine@{DIGEST}", f"{MIRROR}/live_check-machine@{DIGEST}"),
        # A tag beside the digest stays; the digest decides what runs.
        (f"{SOURCE}/tools:1.4@{DIGEST}", f"{MIRROR}/tools:1.4@{DIGEST}"),
        # The longest prefix that covers it wins.
        (f"{SOURCE}/fold/colab@{DIGEST}", f"eu.gcr.io/fold-mirror/fold/colab@{DIGEST}"),
        (f"{SOURCE}/fold@{DIGEST}", f"eu.gcr.io/fold-mirror/fold@{DIGEST}"),
        # A prefix covers whole path components, never part of one.
        (f"{SOURCE}-old/tools@{DIGEST}", f"{SOURCE}-old/tools@{DIGEST}"),
        (f"ghcr.io/acme-labs/tools@{DIGEST}", f"ghcr.io/acme-labs/tools@{DIGEST}"),
        # No alias covers it.
        (f"ghcr.io/other/tools@{DIGEST}", f"ghcr.io/other/tools@{DIGEST}"),
        # Not pinned by its digest: never moved, since a mirror's tag is whatever was last
        # pushed there.
        (f"{SOURCE}/tools:1.4", f"{SOURCE}/tools:1.4"),
        (f"{SOURCE}/tools@sha256:short", f"{SOURCE}/tools@sha256:short"),
    ],
)
def test_a_pinned_image_is_pulled_from_its_mirror_by_the_same_digest(
    image: str, pulled: str
) -> None:
    assert images.pulled(image) == pulled
    assert pulled.rpartition("@")[2] == image.rpartition("@")[2]


def test_without_aliases_every_image_is_pulled_as_pinned(settings: Any) -> None:
    settings.IKI_IMAGE_REGISTRY_ALIASES = {}
    image = f"{SOURCE}/tools@{DIGEST}"
    assert images.pulled(image) == image
    assert images.named(image) == f"`{image}`"


@pytest.mark.usefixtures("aliased")
def test_messages_name_the_mirror_and_what_it_mirrors() -> None:
    image = f"{SOURCE}/tools@{DIGEST}"
    assert images.named(image) == f"`{MIRROR}/tools@{DIGEST}` (the mirror of `{image}`)"


@pytest.mark.usefixtures("aliased")
def test_a_run_pod_runs_its_image_from_the_mirror() -> None:
    image = f"{SOURCE}/tools@{DIGEST}"
    job, _ = kubernetes.job_manifest(
        name="iki-run-1",
        launch_id="1",
        template=template(),
        environment="acme/prediction.alphafold-gpu",
        image=image,
        pods=kubernetes.RunPods(
            service_account="iki-runs",
            server_url="https://iki.example.com",
            worker_image="ghcr.io/yogesh-dhande/iki-worker@" + DIGEST,
        ),
    )
    pod = job["spec"]["template"]["spec"]
    (main,) = pod["containers"]
    assert main["image"] == f"{MIRROR}/tools@{DIGEST}"
    env = {e["name"]: e.get("value") for e in main["env"]}
    assert env["IKI_WORKER_IMAGE"] == f"{MIRROR}/tools@{DIGEST}"
    # Iki's own worker image is the chart's, never aliased.
    (init,) = pod["initContainers"]
    assert init["image"] == "ghcr.io/yogesh-dhande/iki-worker@" + DIGEST


def _host_config(script: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(
        script.split("IKI_HOST_JSON'\n")[1].split("\nIKI_HOST_JSON")[0]
    )
    return found


@pytest.mark.usefixtures("aliased")
def test_a_compute_engine_machine_signs_in_to_the_mirror_and_pulls_from_it() -> None:
    image = f"{SOURCE}/tools@{DIGEST}"
    script = startup_script(request(image=image)["instance"])
    config = _host_config(script)
    assert config["image"] == f"{MIRROR}/tools@{DIGEST}"
    assert config["env"]["IKI_WORKER_IMAGE"] == f"{MIRROR}/tools@{DIGEST}"
    assert "--password-stdin https://us-central1-docker.pkg.dev" in script
    assert "lost-project" not in script


@pytest.mark.usefixtures("aliased")
def test_an_unaliased_compute_engine_image_is_pulled_as_pinned() -> None:
    config = _host_config(startup_script(request()["instance"]))
    assert config["image"] == GCE_IMAGE


@pytest.mark.usefixtures("aliased")
def test_an_ec2_machine_pulls_from_the_mirror() -> None:
    script = ec2.user_data(
        name="iki-run-1",
        template=template(),
        environment="acme/prediction.alphafold-gpu",
        image=f"ghcr.io/acme/tools@{DIGEST}",
        machines=MACHINES,
        once=True,
        spot=False,
        token="iki_wlch_secret",
    )
    config = _host_config(script)
    assert config["image"] == f"us-central1-docker.pkg.dev/new-project/acme/tools@{DIGEST}"


@pytest.mark.django_db
def test_a_launch_keeps_the_plugins_reference_and_records_the_one_pulled(
    world: Any,  # noqa: F811 - the fixture
    settings: Any,
) -> None:
    from test_container_tier import IMAGE

    mirror = "us-central1-docker.pkg.dev/new-project/colabfold"
    settings.IKI_IMAGE_REGISTRY_ALIASES = {"ghcr.io/acme/colabfold": mirror}
    queue_run(world)
    cluster = FakeCluster()
    assert provisioner.tick(cluster) == (1, 0)
    _, job = cluster.only()
    launch = Launch.objects.get()
    digest = IMAGE.rpartition("@")[2]
    # The launch, and so which runs its worker may lease, keep the plugin's reference.
    assert launch.image == IMAGE
    (main,) = job["spec"]["template"]["spec"]["containers"]
    assert main["image"] == f"{mirror}@{digest}"
    event = AuditEvent.objects.get(action="worker.launched")
    assert (event.data["image"], event.data["pulled"]) == (IMAGE, f"{mirror}@{digest}")
    # What an administrator is told to check names the mirror.
    assert f"`{mirror}@{digest}` (the mirror of `{IMAGE}`)" in provisioner.KubernetesFleet(
        cluster
    ).check(launch, "image_unavailable")


@pytest.mark.django_db
def test_a_launch_without_an_alias_records_no_pulled_reference(
    world: Any,  # noqa: F811 - the fixture
) -> None:
    queue_run(world)
    provisioner.tick(FakeCluster())
    assert "pulled" not in AuditEvent.objects.get(action="worker.launched").data

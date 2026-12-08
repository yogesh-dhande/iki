"""What each version of an environment's volume holds (ADR 0373): its build's worker
records it once the script succeeds, a restore check reads each ready version back and
compares, and a version lost with its account counts as recovered only once the same
setup, built again, recorded the same contents. Kubernetes is a fake; the dev cluster's
release exercise reads real snapshots and directories."""

import hashlib
import json
import os
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from org_world import World
from test_api_entities import api_as
from test_container_tier import FakeCluster, register
from test_setup_builds import (
    ALPHAFOLD,
    HELD,
    approve,
    ask,
    fill_shared,
    in_a_bucket,
    keep_connection,
    publishing,
    setup_pod,
    share,
    world,
)
from test_workers import WorkerClient

from iki_server.core import restore
from iki_server.runs import provisioner, volume_checks
from iki_server.runs.models import ManagedVolume, SetupBuild, SetupState, VolumeState
from iki_server.runs.volume_manifests import Manifest, compute

pytestmark = pytest.mark.django_db

__all__ = ["keep_connection", "world"]

#: What af-db held when another build of the same release filled it.
OTHER = {
    "af-db": {
        "files": 48_213,
        "bytes": 2_540_473_159_680,  # 4 KiB more
        "sha256": hashlib.sha256(b"PDB 2026-11").hexdigest(),
    }
}


class Cluster(FakeCluster):
    """Kubernetes, as a restore check's reads see it: each read Job gets a pod whose
    container ends as `reads` says for its build (exit status and termination message),
    or never ends."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: dict[str, tuple[int, str] | None] = {}
        self.checks: list[dict[str, Any]] = []

    def create(self, namespace: str, kind: str, manifest: dict[str, Any]) -> None:
        super().create(namespace, kind, manifest)
        labels = manifest["metadata"]["labels"]
        if kind != "job" or volume_checks.CHECK_LABEL not in labels:
            return
        self.checks.append(manifest)
        ended = self.reads.get(labels["iki.ikisci.org/setup"])
        status: dict[str, Any] = {
            "conditions": [
                {
                    "type": "PodScheduled",
                    "status": "False",
                    "message": "0/3 nodes are available: waiting for a volume to be created",
                }
            ]
        }
        if ended is not None:
            code, message = ended
            status = {
                "containerStatuses": [
                    {"state": {"terminated": {"exitCode": code, "message": message}}}
                ]
            }
        self.objects[("pod", namespace, manifest["metadata"]["name"] + "-r4d9k")] = {
            "metadata": {
                "name": manifest["metadata"]["name"] + "-r4d9k",
                "labels": manifest["spec"]["template"]["metadata"]["labels"],
            },
            "status": status,
        }

    def read_back(self, hrid: str, held: dict[str, Any]) -> None:
        build = SetupBuild.objects.get(hrid=hrid)
        self.reads[str(build.pk)] = (0, Manifest.model_validate(held["af-db"]).model_dump_json())

    def jobs_left(self) -> list[str]:
        return [name for (kind, _, name) in self.objects if kind == "job" and "check" in name]


def built(world: World, cluster: Cluster, held: dict[str, Any] = HELD) -> str:
    """A build of af-db from snapshots, through to its version being ready."""
    build = ask(world)
    approve(world, build)
    provisioner.tick(cluster)
    name, _ = setup_pod(cluster)
    pod = WorkerClient(register(cluster.token(name), name=f"{name}-x1y2z").json()["id"])
    given = pod.lease().json()
    done = pod.post(
        f"/setups/{build['id']}/finish",
        {"lease_token": given["job"]["lease_token"], "outcome": "succeeded", "volumes": held},
    )
    assert done.json() == {"state": "snapshotting"}, done.content
    cluster.finish(name)
    provisioner.tick(cluster)
    provisioner.tick(cluster)
    for (kind, _, _), item in cluster.objects.items():
        if kind == "snapshot":
            item["status"] = {"readyToUse": True}
    provisioner.tick(cluster)
    hrid: str = build["hrid"]
    assert SetupBuild.objects.get(hrid=hrid).state == SetupState.SUCCEEDED
    return hrid


def snapshot_of(hrid: str) -> tuple[str, str, str]:
    volume = ManagedVolume.objects.get(build__hrid=hrid)
    return ("snapshot", volume.place, volume.handle)


def checked(cluster: Cluster, within: float = 5) -> restore.Check:
    return restore.volumes(read=True, within=within, cluster=cluster)


# --- What the build records ---------------------------------------------------------------


def test_a_build_succeeds_only_saying_what_each_volume_holds(world: World) -> None:
    build = ask(world)
    approve(world, build)
    cluster = Cluster()
    provisioner.tick(cluster)
    name, _ = setup_pod(cluster)
    pod = WorkerClient(register(cluster.token(name), name=f"{name}-x1y2z").json()["id"])
    lease = {"lease_token": pod.lease().json()["job"]["lease_token"]}
    finish = f"/setups/{build['id']}/finish"
    for volumes, said in (
        ({}, "Nothing was said of what af-db holds."),
        ({"params": HELD["af-db"]}, "It doesn't fill params."),
    ):
        refused = pod.post(finish, {**lease, "outcome": "succeeded", "volumes": volumes})
        assert refused.status_code == 422, refused.content
        body = refused.json()
        assert body["code"] == "volume_manifests_missing"
        assert said in body["detail"], body
        assert SetupBuild.objects.get(pk=build["id"]).state == SetupState.RUNNING
    malformed = {"af-db": {**HELD["af-db"], "sha256": "not-a-digest"}}
    refused = pod.post(finish, {**lease, "outcome": "succeeded", "volumes": malformed})
    assert refused.status_code == 422, refused.content
    done = pod.post(finish, {**lease, "outcome": "succeeded", "volumes": HELD})
    assert done.json() == {"state": "snapshotting"}, done.content
    assert SetupBuild.objects.get(pk=build["id"]).manifests == HELD


def test_a_failed_build_needs_no_manifest(world: World) -> None:
    build = ask(world)
    approve(world, build)
    cluster = Cluster()
    provisioner.tick(cluster)
    name, _ = setup_pod(cluster)
    pod = WorkerClient(register(cluster.token(name), name=f"{name}-x1y2z").json()["id"])
    lease = {"lease_token": pod.lease().json()["job"]["lease_token"]}
    ended = pod.post(
        f"/setups/{build['id']}/finish", {**lease, "outcome": "failed", "message": "exit 1"}
    )
    assert ended.json() == {"state": "failed"}
    assert SetupBuild.objects.get(pk=build["id"]).manifests == {}


def example(root: Path) -> None:
    """The same tree as the worker's test (manifest.rs): both must agree on it."""
    (root / "pdb/mmcif").mkdir(parents=True)
    (root / "lost+found").mkdir()
    (root / "lost+found/ignored").write_bytes(b"ext4's")
    (root / "pdb/mmcif/1abc.cif").write_bytes(b"data_1ABC\n")
    (root / "pdb/seqres.txt").write_bytes(b">1abc_A mol:protein\nMKV\n")
    (root / "README").write_text("Données de référence\n", encoding="utf-8")
    (root / "current").symlink_to("pdb/seqres.txt")
    (root / "empty").mkdir()


def test_the_listing_is_the_workers(tmp_path: Path) -> None:
    example(tmp_path)
    assert compute(tmp_path) == Manifest(
        files=4,
        bytes=58,
        sha256="fcf9e4603dfb5034e0d6df80bdd7bb42d668e14ad8f1ee7ad8f5e99b175ed010",
    )
    # Only contents count: not when or in which order they were written, nor empty
    # directories.
    (tmp_path / "more/empty").mkdir(parents=True)
    assert compute(tmp_path).sha256.startswith("fcf9e4603dfb")
    (tmp_path / "current").unlink()
    (tmp_path / "current").symlink_to("pdb/mmcif/1abc.cif")
    assert not compute(tmp_path).sha256.startswith("fcf9e4603dfb")


def test_a_special_file_or_a_name_that_isnt_utf8_cant_be_recorded(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "queue")
    with pytest.raises(ValueError, match="queue: not a regular file"):
        compute(tmp_path)
    (tmp_path / "queue").unlink()
    try:
        (tmp_path / os.fsdecode(b"caf\xe9")).write_bytes(b"1")
    except OSError:
        pytest.skip("this file system refuses names that aren't UTF-8")
    with pytest.raises(ValueError, match="isn't UTF-8"):
        compute(tmp_path)


# --- What a restore check finds in the database --------------------------------------------


def test_each_ready_version_must_record_what_it_holds(world: World) -> None:
    cluster = Cluster()
    hrid = built(world, cluster)
    # Compute admins see it with the version.
    (listed,) = api_as(world, "compute_admin").get(f"/compute/setups/{hrid}").json()["volumes"]
    assert listed["contents"] == HELD["af-db"]
    found = restore.volumes()
    assert (found.ok, found.checked) == (True, 1)
    assert "wasn't read" in found.note and "--volumes" in found.note
    SetupBuild.objects.filter(hrid=hrid).update(manifests={})
    found = restore.volumes()
    assert not found.ok
    assert found.problems == [
        f"{hrid} {ALPHAFOLD}/af-db (version 1, iki-runs): nothing records what it held when "
        "it was built"
    ]
    SetupBuild.objects.filter(hrid=hrid).update(manifests=HELD, state=SetupState.FAILED)
    (problem,) = restore.volumes().problems
    assert problem.endswith("ready, but its build is failed")


def test_a_deployment_without_volumes_passes_and_says_so(world: World) -> None:
    found = restore.volumes(read=True, cluster=Cluster())
    assert (found.ok, found.checked) == (True, 0)
    assert found.note == "No version of an environment's volume is ready."


# --- Reading versions back ------------------------------------------------------------------


def test_a_snapshot_is_read_back_from_a_copy_of_it_and_matches(world: World) -> None:
    cluster = Cluster()
    hrid = built(world, cluster)
    cluster.read_back(hrid, HELD)
    found = checked(cluster)
    assert found.ok, found.problems
    (job,) = cluster.checks
    labels = job["metadata"]["labels"]
    assert labels["app.kubernetes.io/component"] == "volume-check"
    assert "iki.ikisci.org/launch" not in labels
    assert job["spec"]["backoffLimit"] == 0
    spec = job["spec"]["template"]["spec"]
    (container,) = spec["containers"]
    assert container["command"] == ["iki-worker", "manifest", "/iki/volume"]
    assert container["terminationMessagePolicy"] == "FallbackToLogsOnError"
    assert container["volumeMounts"] == [
        {"name": "volume", "mountPath": "/iki/volume", "readOnly": True}
    ]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert spec["securityContext"]["runAsUser"] == 10001
    (volume,) = spec["volumes"]
    claim = volume["ephemeral"]["volumeClaimTemplate"]["spec"]
    assert claim["dataSource"]["name"] == snapshot_of(hrid)[2]
    assert claim["storageClassName"] == "ebs-gp3"
    # Every read Job is deleted once it has said what it found.
    assert cluster.jobs_left() == []


def test_a_version_that_holds_other_contents_fails_by_name(world: World) -> None:
    cluster = Cluster()
    hrid = built(world, cluster)
    cluster.read_back(hrid, OTHER)
    (problem,) = checked(cluster).problems
    assert problem.startswith(f"{hrid} {ALPHAFOLD}/af-db (version 1, iki-runs): holds 48213 files")
    assert "not 48212 files" in problem and "as recorded" in problem


def test_a_read_that_fails_or_never_ends_says_why(world: World) -> None:
    cluster = Cluster()
    hrid = built(world, cluster)
    build = SetupBuild.objects.get(hrid=hrid)
    cluster.reads[str(build.pk)] = (
        1,
        "iki-worker: pdb/seqres.txt: couldn't be read: Permission denied (os error 13)",
    )
    (problem,) = checked(cluster).problems
    assert problem.endswith(
        "couldn't be read: pdb/seqres.txt: couldn't be read: Permission denied (os error 13)"
    )
    cluster.reads[str(build.pk)] = None  # its pod never ends
    (problem,) = checked(cluster, within=0).problems
    assert problem.endswith(
        "couldn't be read within 0 seconds: 0/3 nodes are available: waiting for a volume to "
        "be created"
    )
    assert cluster.jobs_left() == []
    cluster.objects[snapshot_of(hrid)]["status"] = {
        "readyToUse": False,
        "error": {"message": "snapshot content is being deleted"},
    }
    (problem,) = checked(cluster).problems
    assert problem.endswith("snapshot content is being deleted")


def test_without_kubernetes_it_fails_and_says_how_to_run_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    built(world, Cluster())
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    found = restore.volumes(read=True)
    assert not found.ok
    assert "provisioner's identity" in found.problems[0]
    with pytest.raises(CommandError):
        call_command("check_restore", "--volumes", "--json")


def test_an_ec2_version_cant_be_read_yet_and_fails(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster()
    hrid = built(world, cluster)
    # Neither on Kubernetes nor on Compute Engine: an EBS snapshot, on AWS's VM tier.
    monkeypatch.setattr(volume_checks, "on_kubernetes", lambda build: False)
    (problem,) = checked(cluster).problems
    assert problem == (
        f"{hrid} {ALPHAFOLD}/af-db (version 1, iki-runs): on AWS's VM tier, whose "
        "versions this check can't read yet"
    )
    assert cluster.checks == []


def test_a_version_whose_template_is_gone_fails(world: World) -> None:
    cluster = Cluster()
    hrid = built(world, cluster)
    SetupBuild.objects.filter(hrid=hrid).update(template="retired-gpu")
    (problem,) = checked(cluster).problems
    assert problem.startswith(hrid)
    assert problem.endswith("couldn't be read: its compute template retired-gpu is gone")
    assert cluster.checks == []


@pytest.mark.parametrize("where", ["shared", "bucket"])
def test_a_directory_is_read_where_runs_mount_it(world: World, where: str) -> None:
    cluster = Cluster()
    if where == "shared":
        share()
        hrid = fill_shared(world, cluster)
    else:
        in_a_bucket()
        hrid = fill_shared(world, cluster)
        ((_, copy),) = publishing(cluster).items()
        copy["status"] = {"conditions": [{"type": "Complete", "status": "True"}], "succeeded": 1}
        provisioner.tick(cluster)
    assert ManagedVolume.objects.get(build__hrid=hrid).state == VolumeState.READY
    cluster.read_back(hrid, HELD)
    assert checked(cluster).ok
    (job,) = cluster.checks
    spec = job["spec"]["template"]["spec"]
    directory = f"{ALPHAFOLD}/af-db/{hrid}"
    claim = "iki-shared" if where == "shared" else "iki-objects"
    assert spec["volumes"] == [
        {"name": "volume", "persistentVolumeClaim": {"claimName": claim, "readOnly": True}}
    ]
    (container,) = spec["containers"]
    assert container["volumeMounts"] == [
        {"name": "volume", "mountPath": "/iki/volume", "subPath": "reference", "readOnly": True}
    ]
    # The version's own directory, under the one Iki keeps them in, so one that's gone is
    # seen as gone, not as an empty directory.
    assert container["command"] == ["iki-worker", "manifest", f"/iki/volume/{directory}"]
    cluster.reads[str(SetupBuild.objects.get(hrid=hrid).pk)] = (
        3,
        f"iki-worker: there's nothing at /iki/volume/{directory}",
    )
    (problem,) = checked(cluster).problems
    assert problem.endswith(
        f"lost, and not built again. A Compute admin can build {ALPHAFOLD} "
        "again under Compute → Volumes."
    )


# --- After losing the account: built again --------------------------------------------------


def test_a_lost_version_is_recovered_by_a_build_that_records_the_same_contents(
    world: World,
) -> None:
    cluster = Cluster()
    lost = built(world, cluster)
    # The account that held its snapshot is gone.
    del cluster.objects[snapshot_of(lost)]
    (problem,) = checked(cluster).problems
    assert problem.startswith(lost) and "lost, and not built again" in problem
    # A Compute admin builds it again, from the same plugin code, image and setup.
    again = built(world, cluster)
    cluster.read_back(again, HELD)
    found = checked(cluster)
    assert found.ok, found.problems
    assert found.note == f"Lost and built again with the same contents: {lost} by {again}."
    # The rebuild's own version was read back too.
    assert {j["metadata"]["labels"]["iki.ikisci.org/setup"] for j in cluster.checks} == {
        str(SetupBuild.objects.get(hrid=again).pk)
    }


def test_a_rebuild_with_other_contents_doesnt_recover_it(world: World) -> None:
    cluster = Cluster()
    lost = built(world, cluster)
    del cluster.objects[snapshot_of(lost)]
    again = built(world, cluster, OTHER)
    cluster.read_back(again, OTHER)
    (problem,) = checked(cluster).problems
    assert problem.startswith(lost)
    assert f"lost, and {again} built it again with other contents (48213 files" in problem
    assert problem.endswith("its reference data differs")


def test_only_the_same_setup_counts_as_a_rebuild(world: World) -> None:
    cluster = Cluster()
    lost = built(world, cluster)
    del cluster.objects[snapshot_of(lost)]
    again = built(world, cluster)
    cluster.read_back(again, HELD)
    # Other plugin code, or another image, made it: not a rebuild of the lost version.
    SetupBuild.objects.filter(hrid=again).update(plugin_sha="f" * 40)
    (problem,) = checked(cluster).problems
    assert problem.startswith(lost) and "not built again" in problem
    SetupBuild.objects.filter(hrid=again).update(
        plugin_sha=SetupBuild.objects.get(hrid=lost).plugin_sha,
        image="docker.io/acme/alphafold@sha256:" + "c" * 64,
    )
    (problem,) = checked(cluster).problems
    assert "not built again" in problem


def test_the_provisioner_runs_only_the_volume_check_from_the_command_line(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster()
    hrid = built(world, cluster)
    cluster.read_back(hrid, HELD)
    monkeypatch.setattr(restore, "_cluster", lambda: cluster)
    out = StringIO()
    call_command("check_restore", "--volumes", "--only", "volumes", "--json", stdout=out)
    (line,) = out.getvalue().splitlines()
    report = json.loads(line)
    assert report["ok"] is True
    assert [(c["name"], c["checked"]) for c in report["checks"]] == [("Volume versions", 1)]
    cluster.read_back(hrid, OTHER)
    out = StringIO()
    with pytest.raises(CommandError):
        call_command("check_restore", "--volumes", "--only", "volumes", stdout=out)
    assert "FAILED  Volume versions: 1 checked" in out.getvalue()

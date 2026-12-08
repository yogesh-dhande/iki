"""Whether each ready version of an environment's volume is still what its build recorded
(ADR 0373), for a restore check (ADR 0099).

Each version a setup build made carries the manifest its worker read once the script
succeeded. Here, a Job of Iki's worker image mounts the version read-only, as a run's pod
does (a disk made from its snapshot, or its directory on a shared file system or in a
bucket), runs ``iki-worker manifest`` and leaves the result as its container's termination
message, which this reads and compares. It needs the provisioner's Kubernetes identity: its
Role in the namespaces runs go to.

A version whose snapshot or directory is gone is lost. Volumes are derived data: after the
account that held them is lost, a Compute admin builds the environment again, and the
version counts as recovered only if a later build of the same environment, place, plugin
code, image and setup recorded exactly the same contents, and reads back as it recorded.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from iki_server.runs import catalog, setups
from iki_server.runs.kubernetes import (
    Cluster,
    KubernetesError,
    RunPods,
    _worker_job,
)
from iki_server.runs.models import ManagedVolume, SetupBuild, SetupState, VolumeState
from iki_server.runs.volume_manifests import Manifest
from iki_server.runs.volumes import SETUP_LABEL, VOLUME_LABEL
from iki_spec.compute import KUBERNETES, Template

#: Each read Job carries this label, with a value of its own, so its pod can be found.
CHECK_LABEL = "iki.ikisci.org/volume-check"
#: Where a read Job mounts the version.
VOLUME = "/iki/volume"
#: How long all the reads may take, unless the caller says otherwise.
WITHIN = 3600.0
#: ``iki-worker manifest`` exits with this when there's nothing at the version's place.
NOTHING_THERE = 3


@dataclass(frozen=True)
class Version:
    """A ready version of a volume, as the restored database records it."""

    volume: ManagedVolume
    build: SetupBuild
    recorded: Manifest | None

    @property
    def label(self) -> str:
        build = self.build
        return (
            f"{build.hrid} {build.environment}/{self.volume.name} "
            f"(version {build.version}, {build.place})"
        )


@dataclass(frozen=True)
class Read:
    """What reading a version back found: its manifest, that nothing was there, or why it
    couldn't be read."""

    manifest: Manifest | None = None
    gone: bool = False
    error: str = ""


def ready() -> list[Version]:
    """Every version machines may still get: the ready ones."""
    found = []
    rows = (
        ManagedVolume.objects.filter(state=VolumeState.READY)
        .select_related("build")
        .order_by("environment", "place", "build__version", "name")
    )
    for volume in rows:
        recorded = volume.build.manifests.get(volume.name)
        try:
            manifest = Manifest.model_validate(recorded) if recorded is not None else None
        except ValidationError:
            manifest = None
        found.append(Version(volume, volume.build, manifest))
    return found


def recorded_problems(version: Version) -> list[str]:
    """What the database says is wrong with a ready version, without reading it."""
    problems = []
    if version.build.state != SetupState.SUCCEEDED:
        state = SetupState(version.build.state).label.lower()
        problems.append(f"{version.label}: ready, but its build is {state}")
    if version.recorded is None:
        problems.append(f"{version.label}: nothing records what it held when it was built")
    return problems


def _strategy(build: SetupBuild, volume: str) -> str:
    return str(build.spec["volumes"][volume].get("strategy", "clone_from_snapshot"))


def template_of(build: SetupBuild) -> Template | None:
    return catalog.compute().templates.get(build.template)


def on_kubernetes(build: SetupBuild) -> bool:
    template = template_of(build)
    return template is not None and template.provisioner in KUBERNETES


def on_compute_engine(build: SetupBuild) -> bool:
    """Whether the build's versions are Compute Engine images (ADR 0076, 0107)."""
    template = template_of(build)
    return template is not None and template.provisioner == "gcp_gce"


def _job(version: Version, name: str, value: str, pods: RunPods) -> dict[str, Any]:
    """A Job that reads the version, mounted read-only where its runs' pods mount it."""
    build, volume = version.build, version.volume.name
    declared = build.spec["volumes"][volume]
    labels = {SETUP_LABEL: str(build.pk), VOLUME_LABEL: volume, CHECK_LABEL: value}
    if setups.shared(build, volume):
        # The directory Iki keeps versions in, so a version that's gone is seen as gone
        # rather than mounted as an empty directory Kubernetes makes for it.
        target = f"{VOLUME}/{declared['directory']}"
        volumes = [
            {
                "name": "volume",
                "persistentVolumeClaim": {"claimName": declared["claim"], "readOnly": True},
            }
        ]
        mounts = [
            {"name": "volume", "mountPath": VOLUME, "subPath": declared["root"], "readOnly": True}
        ]
    else:
        template = catalog.compute().templates.get(build.template)
        given = template.volumes.get(volume) if template is not None else None
        spec: dict[str, Any] = {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": str(declared["size"])}},
            "dataSource": {
                "apiGroup": "snapshot.storage.k8s.io",
                "kind": "VolumeSnapshot",
                "name": version.volume.handle,
            },
        }
        if given is not None and given.storage_class:
            spec["storageClassName"] = given.storage_class
        target = VOLUME
        volumes = [
            {
                "name": "volume",
                "ephemeral": {
                    "volumeClaimTemplate": {"metadata": {"labels": labels}, "spec": spec}
                },
            }
        ]
        mounts = [{"name": "volume", "mountPath": VOLUME, "readOnly": True}]
    job = _worker_job(
        name=name,
        component="volume-check",
        command=["iki-worker", "manifest", target],
        volumes=volumes,
        mounts=mounts,
        resources={
            "requests": {"cpu": "250m", "memory": "64Mi"},
            "limits": {"cpu": "1", "memory": "256Mi"},
        },
        pods=pods.with_image_pull_secret(build.image_pull_secret),
        labels=labels,
    )
    # One try: a read that fails says why, in its message, rather than trying again.
    job["spec"]["backoffLimit"] = 0
    container = job["spec"]["template"]["spec"]["containers"][0]
    container["terminationMessagePolicy"] = "FallbackToLogsOnError"
    return job


def _snapshot(cluster: Cluster, version: Version) -> Read | None:
    """Why the version's snapshot can't be read from, or None if it can."""
    found = cluster.list(version.build.place, "snapshot", f"{SETUP_LABEL}={version.build.pk}")
    for snapshot in found:
        if snapshot["metadata"]["name"] == version.volume.handle:
            status = snapshot.get("status") or {}
            if status.get("readyToUse"):
                return None
            why = (status.get("error") or {}).get("message") or "it isn't ready to use"
            return Read(error=f"its snapshot {version.volume.handle}: {str(why)[:300]}")
    return Read(gone=True)


def _outcome(pod: dict[str, Any]) -> Read | None:
    """What a read Job's pod found, once its container has ended."""
    statuses = (pod.get("status") or {}).get("containerStatuses") or []
    ended = next(
        (s["state"]["terminated"] for s in statuses if "terminated" in s.get("state", {})), None
    )
    if ended is None:
        return None
    message = str(ended.get("message") or "").strip()
    if ended.get("exitCode") == 0:
        try:
            return Read(manifest=Manifest.model_validate(json.loads(message.splitlines()[-1])))
        except (ValueError, IndexError, ValidationError):
            return Read(error="its reader said something Iki couldn't read")
    if ended.get("exitCode") == NOTHING_THERE:
        return Read(gone=True)
    last = message.splitlines()[-1] if message else f"exit status {ended.get('exitCode')}"
    return Read(error=last.removeprefix("iki-worker: ")[:300])


def _waiting(pod: dict[str, Any] | None) -> str:
    """Why a read Job's pod hasn't ended, for people."""
    if pod is None:
        return "its pod never started"
    status = pod.get("status") or {}
    for condition in status.get("conditions") or []:
        if condition.get("type") == "PodScheduled" and condition.get("status") == "False":
            return str(condition.get("message") or "its pod couldn't be placed")[:300]
    for container in status.get("containerStatuses") or []:
        waiting = (container.get("state") or {}).get("waiting")
        if waiting:
            return str(waiting.get("message") or waiting.get("reason") or "waiting")[:300]
    return "it was still reading"


def read_all(
    cluster: Cluster,
    versions: Iterable[Version],
    pods: RunPods,
    *,
    within: float = WITHIN,
    every: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[ManagedVolume, Read]:
    """Reads each version back at once, and waits up to `within` seconds for all of them.
    Every Job it starts is deleted, however it ended."""
    token = secrets.token_hex(4)
    found: dict[ManagedVolume, Read] = {}
    started: dict[str, tuple[Version, str]] = {}
    for n, version in enumerate(versions):
        if not setups.shared(version.build, version.volume.name):
            unreadable = _snapshot(cluster, version)
            if unreadable is not None:
                found[version.volume] = unreadable
                continue
        value = f"{token}-{n}"
        name = f"iki-check-{version.build.pk.hex[:24]}-{value}"
        try:
            cluster.create(version.build.place, "job", _job(version, name, value, pods))
        except KubernetesError as error:
            found[version.volume] = Read(error=f"its reader couldn't start: {error}")
            continue
        started[value] = (version, name)
    deadline = clock() + within
    pending = dict(started)
    try:
        while pending:
            places = {version.build.place for version, _ in pending.values()}
            pods_by_value: dict[str, dict[str, Any]] = {}
            for place in places:
                for pod in cluster.list(place, "pod", CHECK_LABEL):
                    value = pod["metadata"].get("labels", {}).get(CHECK_LABEL, "")
                    pods_by_value[value] = pod
            for value in list(pending):
                seen = pods_by_value.get(value)
                outcome = _outcome(seen) if seen is not None else None
                if outcome is not None:
                    version, _ = pending.pop(value)
                    found[version.volume] = outcome
            if not pending:
                break
            if clock() >= deadline:
                for value, (version, _) in pending.items():
                    why = _waiting(pods_by_value.get(value))
                    found[version.volume] = Read(
                        error=f"it couldn't be read within {int(within)} seconds: {why}"
                    )
                break
            sleep(every)
    finally:
        for version, name in started.values():
            # If it can't be, the Job's TTL and the provisioner's tidying remove it.
            with contextlib.suppress(KubernetesError):
                cluster.delete(version.build.place, "job", name)
    return found


def rebuild_of(version: Version) -> SetupBuild | None:
    """The newest later build of the same environment in the same place, from the same
    plugin code, image and setup, that succeeded: what a Compute admin builds again after
    the version was lost."""

    def same(spec: dict[str, Any]) -> dict[str, Any]:
        # Where a version goes (its own directory) differs for each build; what it's made
        # from doesn't.
        keep = ("mount", "size", "strategy")
        return {
            "script": spec.get("script"),
            "network": spec.get("network"),
            "volumes": {
                name: {k: v.get(k) for k in keep} for name, v in (spec.get("volumes") or {}).items()
            },
        }

    candidates = SetupBuild.objects.filter(
        environment=version.build.environment,
        place=version.build.place,
        state=SetupState.SUCCEEDED,
        plugin_sha=version.build.plugin_sha,
        image=version.build.image,
        version__gt=version.build.version,
    ).order_by("-version")
    wanted = same(version.build.spec)
    return next((b for b in candidates if same(b.spec) == wanted), None)

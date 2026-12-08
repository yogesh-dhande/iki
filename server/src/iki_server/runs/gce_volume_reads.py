"""Reading a Compute Engine version of an environment's volume back, for a restore check
(ADR 0373): the VM tier's twin of :func:`iki_server.runs.volume_checks.read_all`.

A version on the VM tier is a Compute Engine image (ADR 0076, 0107). It can't be mounted
in a pod, so a small machine reads it: a standard e2-small from the deployment's instance
template, named and labelled as the provisioner's machines are (``<owner>-check-…``, so the
provisioner's IAM condition allows it), with its boot disk from the template's image and
one more disk, a copy made from the version's image. Both are encrypted with the
deployment's key and deleted with the machine. Its boot script signs Docker in to the
registry with the machine's own token, mounts the copy read-only, runs ``iki-worker
manifest`` from Iki's worker image with no network at all, and writes one line to its
serial console: the manifest, that nothing was there, or why it couldn't read. It says it
again every 10 seconds until it's deleted.

The check reads each machine's console until that line appears whole or its time is up, and
deletes every machine it started, however the read ended. A machine left behind by a
check that was itself stopped is deleted by Compute Engine once its time is up
(``maxRunDuration``): it never stops by itself, so it can't sit stopped, costing its disks.

A version whose image is gone is lost; the restore check then looks for a rebuild that
recorded the same contents, as for any other version. An image that isn't ready, a machine
Compute Engine won't start, or a read that fails or doesn't finish in time is a problem
naming the version: an unread version never passes.
"""

from __future__ import annotations

import re
import secrets
import shlex
import time
import uuid
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import structlog

from iki_server.runs.gce import (
    DEVICE_NAMES,
    DEVICES,
    GCE,
    LOCKED_DOWN,
    SETUP_LABEL,
    VOLUME_LABEL,
    GceError,
    _disk_type,
    _encrypted,
    _inherited_labels,
    _labels,
    is_capacity,
    machine_name,
    public,
)
from iki_server.runs.volume_checks import Read, Version, template_of

logger = structlog.get_logger("iki.provisioner")

if TYPE_CHECKING:
    from iki_server.runs.gce_fleet import GceFleet
    from iki_server.runs.models import ManagedVolume
    from iki_spec.compute import Template

__all__ = ["CHECK_LABEL", "MACHINE_TYPE", "MARKER", "outcome", "read_all", "reader_request"]

#: Each reader carries this label, with a value of its own, as the console line does.
CHECK_LABEL = "iki-volume-check"
#: What a reader writes to its console, before its check's value and what it found.
MARKER = "IKI-VOLUME"
#: Reading a version needs no more than this, whatever the template runs on (a GPU machine
#: for its runs, say).
MACHINE_TYPE = "e2-small"
#: Where the reader mounts the version: Container-Optimized OS's writable place for disks.
MOUNT = "/mnt/disks/iki-volume-check"
#: How long past the check's time a reader may live before Compute Engine deletes it.
GRACE = 600
#: How much of a failed reader's console the check logs: its last characters.
_KEPT = 8000
_LINE = re.compile(rf"{MARKER}-(?P<what>MANIFEST|GONE|ERROR) (?P<value>\S+) ?(?P<said>.*)$")

_SCRIPT = """\
#!/bin/sh
# Iki: reads {label} back for a restore check (ADR 0373), says what it found on the
# console, and waits to be deleted.
set -u
umask 077
say() {{
    echo "{marker}-$1 {value} $2" > /dev/console 2>/dev/null || true
    echo "{marker}-$1 {value} $2"
}}
# Says it again every 10 seconds until the machine is deleted: a line cut short on the
# console, by a kernel message written into it, is followed by a whole one. It unmounts
# first, since the kernel's own message for that cut the line (live run ikic-12081031).
finish() {{
    while :; do
        say "$1" "$2"
        sleep 10
    done
}}
fail() {{
    finish ERROR "$2"
}}
{prepare}command -v docker >/dev/null 2>&1 || fail unsupported "the machine image has no Docker"
systemctl start docker >/dev/null 2>&1 || true
{logins}n=0
until docker pull {image} >/dev/null; do
    n=$((n + 1))
    [ "$n" -lt 5 ] || fail worker_unavailable "couldn't pull Iki's worker image"
    sleep $((n * 10))
done
n=0
until [ -e {device} ]; do
    n=$((n + 1))
    [ "$n" -lt 60 ] || fail unreadable "the version's disk never appeared"
    sleep 2
done
mkdir -p {mount}
mount -t ext4 -o ro,noload,nodev,nosuid,noexec {device} {mount} \\
    || fail unreadable "couldn't mount the version's disk read-only"
out=$(docker run --rm --network none --read-only --user 0:0 --entrypoint iki-worker \\
    -v {mount}:/v:ro {image} manifest /v 2>&1)
status=$?
last=$(printf '%s\\n' "$out" | tail -n 1)
case $status in
    0) what=MANIFEST ;;
    3) what=GONE ;;
    *) what=ERROR last=${{last:-iki-worker manifest exited $status}} ;;
esac
umount {mount} || true
finish "$what" "$last"
"""


def reader_script(version: Version, value: str, worker_image: str) -> str:
    """The reader's boot script: mount the version's disk read-only, read it with the worker
    image's ``iki-worker manifest`` and no network, and say what it found."""
    image = shlex.quote(worker_image)
    return _SCRIPT.format(
        label=re.sub(r"[^\x20-\x7e]", " ", version.label),
        marker=MARKER,
        value=value,
        prepare=GCE.prepare,
        logins=GCE.logins(worker_image),
        image=image,
        device=DEVICES[0],
        mount=MOUNT,
    )


def reader_request(
    fleet: GceFleet,
    version: Version,
    template: Template,
    *,
    value: str,
    zone: str,
    boot_image: str,
    source_labels: dict[str, str] | None,
    within: float,
) -> dict[str, Any]:
    """An ``instances.insert`` for a machine that reads `version` back: from the
    deployment's instance template, in `zone`, with a disk of its own made from the
    version's image, which its boot script mounts read-only. Its request ID is the read's,
    so it's started at most once."""
    build, volume = version.build, version.volume.name
    name = machine_name(fleet.machines.owner, f"iki-check-{value}")
    labels = {
        **_inherited_labels(source_labels),
        **_labels(
            fleet.machines,
            template,
            build.environment,
            **{SETUP_LABEL: str(build.pk), VOLUME_LABEL: volume, CHECK_LABEL: value},
        ),
    }
    kms_key = fleet.kms_key(template)
    instance: dict[str, Any] = {
        "name": name,
        "description": f"Iki: reads {version.label} back for a restore check"[:2048],
        "machineType": f"zones/{zone}/machineTypes/{MACHINE_TYPE}",
        "labels": labels,
        "metadata": {
            "items": [
                {
                    "key": "startup-script",
                    "value": reader_script(version, value, fleet.machines.worker_image),
                },
                *({"key": k, "value": v} for k, v in LOCKED_DOWN.items()),
            ]
        },
        "disks": [
            {
                "boot": True,
                "autoDelete": True,
                "initializeParams": {
                    "sourceImage": boot_image,
                    "diskSizeGb": "10",
                    "diskType": _disk_type(template, zone),
                    "labels": labels,
                },
                **_encrypted(kms_key),
            },
            {
                "deviceName": DEVICE_NAMES[0],
                # Attached read-write, as run machines' are: Compute Engine deletes a disk
                # with its machine only then, and refuses autoDelete on a READ_ONLY one
                # (live run ikic-12080627). It's a copy made for this read: the image is
                # never written, and the boot script mounts the copy ro,noload.
                "autoDelete": True,
                "initializeParams": {
                    "diskName": f"{name}-d1"[:63],
                    # As large as the image: it was made from the build's disk.
                    "sourceImage": version.volume.handle,
                    "diskType": _disk_type(template, zone),
                    "labels": labels,
                },
                **_encrypted(kms_key),
            },
        ],
        "shieldedInstanceConfig": {
            "enableSecureBoot": True,
            "enableVtpm": True,
            "enableIntegrityMonitoring": True,
        },
        "scheduling": {
            "provisioningModel": "STANDARD",
            "onHostMaintenance": "MIGRATE",
            "automaticRestart": False,
            # Deleted by Compute Engine if the check that started it isn't there to.
            "maxRunDuration": {"seconds": str(int(within) + GRACE)},
            "instanceTerminationAction": "DELETE",
        },
        # Whatever the instance template gives its run machines: a reader needs none.
        "guestAccelerators": [],
    }
    return {
        "sourceInstanceTemplate": fleet.source(template),
        "requestId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"iki:volume-check:{value}")),
        "instance": instance,
    }


def outcome(console: str, value: str) -> Read | None:
    """What the reader with `value` said on its console, once it has said it whole.

    Only finished lines count: the console can be read while a line is still being
    written. A manifest that doesn't parse is waited past, since the reader says its line
    again every 10 seconds and a kernel message written to the console can land inside
    one: in live run ikic-12081031, the unmount's did. Two that don't, and none that does,
    mean the reader said something else."""
    from pydantic import ValidationError

    from iki_server.runs.volume_manifests import Manifest

    unread = 0
    for line in console[: console.rfind("\n") + 1].splitlines():
        found = _LINE.search(line)
        if found is None or found["value"] != value:
            continue
        said = found["said"].strip()
        if found["what"] == "GONE":
            return Read(gone=True)
        if found["what"] == "ERROR":
            return Read(error=said.removeprefix("iki-worker: ")[:300] or "its reader failed")
        try:
            return Read(manifest=Manifest.model_validate_json(said))
        except (ValueError, ValidationError):
            unread += 1
    if unread > 1:
        return Read(error="its reader said something Iki couldn't read")
    return None


def project_of(handle: str) -> str:
    """The project a version's image is in, from its handle (``projects/<p>/global/images/
    <name>``); "" if the handle doesn't say."""
    parts = handle.split("/")
    return parts[1] if len(parts) == 5 and parts[0] == "projects" else ""


def _image(images: dict[str, dict[str, Any]], version: Version) -> Read | None:
    """Why the version's image can't be read from, or None if it can: `images` are the
    deployment's, by name."""
    name = version.volume.handle.rsplit("/", 1)[-1]
    image = images.get(name)
    if image is None:
        return Read(gone=True)
    status = str(image.get("status") or "")
    if status != "READY":
        return Read(error=f"its image {name} is {status.lower() or 'not ready'}")
    return None


def _start(fleet: GceFleet, version: Version, value: str, within: float) -> tuple[str, str] | Read:
    """Starts a reader for the version, trying the template's zones in turn: its zone and
    name, or why none started."""
    template = template_of(version.build)
    if template is None:
        return Read(error=f"its compute template {version.build.template} is gone")
    source = fleet.source(template)
    try:
        properties = fleet.gce.template(fleet.project, source)
        boot = str(template.gcp["image"])
        boot_image = fleet.gce.image(fleet.project, boot)
    except GceError as error:
        return Read(error=f"its reader couldn't start: {error.code}: {error.message}"[:300])
    if public(properties):
        return Read(error=f"its instance template, {source}, gives machines a public address")
    missing: list[str] = []
    for zone in template.gcp["zones"]:
        request = reader_request(
            fleet,
            version,
            template,
            value=value,
            zone=zone,
            boot_image=boot_image,
            source_labels=properties.get("labels"),
            within=within,
        )
        try:
            fleet.gce.insert(fleet.project, zone, request)
        except GceError as error:
            if is_capacity(error):
                missing.append(f"{zone}: {error.code}")
                continue
            return Read(error=f"its reader couldn't start: {error.code}: {error.message}"[:300])
        return zone, str(request["instance"]["name"])
    return Read(error=f"its reader couldn't start: no {MACHINE_TYPE} free ({'; '.join(missing)})")


def read_all(
    fleet: GceFleet,
    versions: Iterable[Version],
    *,
    within: float,
    every: float = 10.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[ManagedVolume, Read]:
    """Reads each version back at once, on a machine of its own, and waits up to `within`
    seconds for all of them. Every machine it starts is deleted, however its read ended."""
    token = secrets.token_hex(4)
    found: dict[ManagedVolume, Read] = {}
    started: dict[str, tuple[Version, str, str]] = {}
    versions = list(versions)
    # A version whose image is in another project was lost with it: a restored deployment
    # runs in a project of its own, and its database still names the old one's images.
    for version in versions:
        if project_of(version.volume.handle) != fleet.project:
            found[version.volume] = Read(gone=True)
    versions = [v for v in versions if v.volume not in found]
    if not versions:
        return found
    try:
        images = {
            str(i.get("name")): i for i in fleet.gce.images(fleet.project, fleet.machines.owner)
        }
    except GceError as error:
        unlisted = Read(error=f"Compute Engine's images couldn't be listed: {error.code}")
        return found | {version.volume: unlisted for version in versions}
    try:
        for n, version in enumerate(versions):
            unreadable = _image(images, version)
            if unreadable is not None:
                found[version.volume] = unreadable
                continue
            value = f"{token}-{n}"
            begun = _start(fleet, version, value, within)
            if isinstance(begun, Read):
                found[version.volume] = begun
                continue
            started[value] = (version, *begun)
        deadline = clock() + within
        pending = dict(started)
        consoles: dict[str, str] = {}
        while pending:
            for value, (version, zone, name) in list(pending.items()):
                try:
                    consoles[value] = fleet.gce.console(fleet.project, zone, name)
                    said = outcome(consoles[value], value)
                except GceError:
                    said = None  # not booted far enough to have a console: ask again
                if said is not None:
                    found[version.volume] = said
                    del pending[value]
            if not pending:
                break
            if clock() >= deadline:
                for version, _, _ in pending.values():
                    found[version.volume] = Read(
                        error=f"it couldn't be read within {int(within)} seconds: its reader "
                        "said nothing Iki could read on its console"
                    )
                break
            sleep(every)
        for value, (version, _, name) in started.items():
            read = found[version.volume]
            if read.manifest is None and not read.gone:
                # What it said, as Compute Engine has it, for whoever looks into why: the
                # reader and its console are deleted next (live run ikic-12081031).
                logger.warning(
                    "volume_reader_console",
                    instance=name,
                    error=read.error,
                    console=consoles.get(value, "")[-_KEPT:],
                )
    finally:
        for _, zone, name in started.values():
            # If it can't be, Compute Engine deletes it once its time is up.
            try:
                fleet.gce.delete(fleet.project, zone, name)
            except GceError as error:
                logger.warning("volume_reader_not_deleted", instance=name, error=str(error))
    return found

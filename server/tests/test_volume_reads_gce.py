"""Reading Compute Engine versions of a volume back for a restore check (ADR 0373): a small
machine from the deployment's instance template gets a disk from the version's image,
mounted read-only, reads it with `iki-worker manifest` and no network, and says what it
found on its console until it's deleted; the check deletes it however the read ended.
Compute Engine is :class:`test_vm_tier_gce.FakeGce`, its readers answering as `reads` says."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from org_world import World
from structlog.testing import capture_logs
from test_container_tier import FakeCluster
from test_vm_tier_gce import KEY, PROJECT, SOURCE, FakeGce
from test_vm_volumes import ALPHAFOLD, HELD
from test_vm_volumes_gce import build_version, fleet, keep_connection, world

from iki_server.core import restore
from iki_server.runs import gce_volume_reads
from iki_server.runs.gce import (
    DEVICES,
    LOCKED_DOWN,
    OWNER_LABEL,
    ROOT,
    SETUP_LABEL,
    VOLUME_LABEL,
    GceError,
    startup_script,
)
from iki_server.runs.gce_fleet import GceFleet
from iki_server.runs.gce_volume_reads import CHECK_LABEL, MARKER, outcome
from iki_server.runs.models import ManagedVolume, SetupBuild
from iki_server.runs.volume_checks import Read, Version
from iki_server.runs.volume_manifests import Manifest

pytestmark = pytest.mark.django_db

__all__ = ["keep_connection", "world"]

#: What af-db holds when another release filled it.
OTHER = {"files": 48_213, "bytes": 2_540_473_159_680, "sha256": "e" * 64}


class Readers(FakeGce):
    """Compute Engine whose readers say on their console what `reads` holds for the image
    their disk is made from: (MANIFEST, GONE or ERROR, what follows), or nothing yet."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: dict[str, tuple[str, str]] = {}
        self.console_fails = False
        #: How many more reads of a console show its line cut short: still being written,
        #: then with the kernel's message written into it, as a probe of attempt 12's
        #: reader caught it (live run ikic-12081031).
        self.cut = 0

    def read_back(self, build: SetupBuild, held: dict[str, Any] = HELD["af-db"]) -> None:
        self.reads[image_of(build)] = ("MANIFEST", json.dumps(held))

    def console(self, project: str, zone: str, name: str) -> str:
        instance = self.made[name]
        value = instance["labels"].get(CHECK_LABEL)
        if value is None:
            return super().console(project, zone, name)
        if self.console_fails:
            raise RuntimeError("the check itself broke")
        source = instance["disks"][1]["initializeParams"]["sourceImage"]
        said = self.reads.get(source.rsplit("/", 1)[-1])
        if said is None:
            return "Booting Container-Optimized OS\n"
        what, rest = said
        line = f"{MARKER}-{what} {value} {rest}"
        if self.cut:
            self.cut -= 1
            half = len(line) // 2
            if self.cut % 2:
                return f"Booting\n{line[:half]}"
            return (
                f"Booting\n{line[:half]}{UNMOUNTED}\r\n{line[half:]}\r\n"
                if self.cut % 4
                else f"Booting\n{line[:half]}{UNMOUNTED}\r\n"
            )
        # The script runner's prefix, and a carriage return, as consoles have them.
        return f"Booting\nstartup-script: {line}\r\nlogin:\n"

    def readers(self) -> list[dict[str, Any]]:
        return [i for i in self.made.values() if CHECK_LABEL in i["labels"]]


#: What the kernel says on the console as a reader unmounts its copy: a probe of attempt
#: 12's reader caught it written into the reader's line, after "IKI-VOLUME-MANIF".
UNMOUNTED = (
    "[   23.755160] EXT4-fs (sdb): unmounting filesystem 86f461bd-e80d-4ffb-ba22-ae50590f2ba5."
)


def image_of(build: SetupBuild) -> str:
    return ManagedVolume.objects.get(build=build).handle.rsplit("/", 1)[-1]


def checked(machines: GceFleet, within: float = 5) -> restore.Check:
    return restore.volumes(read=True, within=within, cluster=FakeCluster(), machines=machines)


@pytest.fixture
def gce() -> Readers:
    return Readers()


# --- The reader ------------------------------------------------------------------------------


def test_a_version_is_read_on_a_small_machine_from_a_copy_of_its_image_mounted_read_only(
    world: World, gce: Readers
) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.read_back(build)
    found = checked(machines, within=900)
    assert found.ok, found.problems
    assert found.checked == 1
    (reader,) = gce.readers()
    request = reader["request"]
    instance = request["instance"]
    assert request["sourceInstanceTemplate"] == SOURCE
    # Named for the deployment, so the provisioner's IAM condition allows it.
    assert instance["name"].startswith("iki-test-check-")
    assert instance["machineType"].endswith("/machineTypes/e2-small")
    labels = instance["labels"]
    assert labels[OWNER_LABEL] == "iki-test"
    assert labels[SETUP_LABEL] == str(build.pk)
    assert labels[VOLUME_LABEL] == "af-db"
    assert labels[CHECK_LABEL]
    boot, disk = instance["disks"]
    assert boot["boot"] is True and boot["autoDelete"] is True
    assert boot["diskEncryptionKey"] == {"kmsKeyName": KEY}
    volume = ManagedVolume.objects.get(build=build)
    # A copy of its own, deleted with the reader: Compute Engine deletes only a disk
    # attached read-write, and refuses autoDelete on a READ_ONLY one.
    assert disk.get("mode", "READ_WRITE") == "READ_WRITE"
    assert disk["autoDelete"] is True
    assert disk["deviceName"] == "iki-volume-1"
    assert disk["initializeParams"]["sourceImage"] == volume.handle
    assert disk["diskEncryptionKey"] == {"kmsKeyName": KEY}
    # No public address: the template has none, and the request adds none.
    assert "networkInterfaces" not in instance
    assert instance["guestAccelerators"] == []
    assert instance["shieldedInstanceConfig"]["enableSecureBoot"] is True
    items = {i["key"]: i["value"] for i in instance["metadata"]["items"]}
    assert {k: items[k] for k in LOCKED_DOWN} == LOCKED_DOWN
    scheduling = instance["scheduling"]
    assert scheduling["provisioningModel"] == "STANDARD"
    # Deleted by Compute Engine if the check isn't there to delete it.
    assert scheduling["maxRunDuration"] == {"seconds": str(900 + gce_volume_reads.GRACE)}
    assert scheduling["instanceTerminationAction"] == "DELETE"
    script = startup_script(instance)
    assert "mount -t ext4 -o ro,noload,nodev,nosuid,noexec /dev/disk/by-id/google-iki-volume-1" in (
        script
    )
    assert "docker run --rm --network none --read-only" in script
    assert "-v /mnt/disks/iki-volume-check:/v:ro" in script
    assert "manifest /v 2>&1)" in script
    assert f"{MARKER}-$1 {labels[CHECK_LABEL]} $2" in script
    # Done with, it's deleted, and its disks with it.
    assert reader["status"] == "DELETED"
    assert all(
        d["status"] == "DELETED"
        for (_, name), d in gce.disks_made.items()
        if name.startswith(instance["name"])
    )


def test_a_template_that_gives_a_public_address_starts_no_reader(
    world: World, gce: Readers
) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.read_back(build)
    gce.properties = {"networkInterfaces": [{"accessConfigs": [{"type": "ONE_TO_ONE_NAT"}]}]}
    (problem,) = checked(machines).problems
    assert problem.startswith(build.hrid)
    assert problem.endswith("gives machines a public address")
    assert gce.readers() == []


def test_a_version_that_holds_other_contents_fails_by_name(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.read_back(build, OTHER)
    (problem,) = checked(machines).problems
    assert problem.startswith(build.hrid)
    assert "holds 48213 files" in problem and problem.endswith("as recorded")
    assert all(r["status"] == "DELETED" for r in gce.readers())


def test_a_read_that_fails_says_why(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.reads[image_of(build)] = ("ERROR", "couldn't mount the version's disk read-only")
    (problem,) = checked(machines).problems
    assert problem == (
        f"{build.hrid} {build.environment}/af-db "
        f"(version {build.version}, {build.place}): couldn't be read: couldn't mount the "
        "version's disk read-only"
    )
    (reader,) = gce.readers()
    assert reader["status"] == "DELETED"


def test_a_reader_that_says_nothing_in_time_fails_and_is_deleted(
    world: World, gce: Readers
) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    (problem,) = checked(machines, within=0).problems
    assert problem.startswith(build.hrid)
    assert "couldn't be read within 0 seconds" in problem
    (reader,) = gce.readers()
    assert reader["status"] == "DELETED"


def test_it_waits_for_the_reader_until_its_time_is_up(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    (version,) = [v for v in restore_versions() if v.build.pk == build.pk]
    now = [0.0]

    def sleep_only(seconds: float) -> None:
        now[0] += seconds

    def sleep(seconds: float) -> None:
        now[0] += seconds
        if now[0] >= 30:
            gce.read_back(build)

    reads = gce_volume_reads.read_all(
        machines, [version], within=60, every=10, clock=lambda: now[0], sleep=sleep
    )
    assert reads[version.volume].manifest == Manifest.model_validate(HELD["af-db"])
    assert now[0] == 30
    # Nothing said, it's asked every 10 seconds until the minute is up.
    now[0] = 0.0
    gce.reads.clear()
    reads = gce_volume_reads.read_all(
        machines, [version], within=60, every=10, clock=lambda: now[0], sleep=sleep_only
    )
    assert reads[version.volume].error.startswith("it couldn't be read within 60 seconds")
    assert now[0] == 60
    assert all(r["status"] == "DELETED" for r in gce.readers())


def test_a_line_cut_short_on_the_console_is_waited_past(world: World, gce: Readers) -> None:
    # Live run ikic-12081031: the check took a cut line for the reader's answer, and
    # failed a version whose reader had read it whole.
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    (version,) = [v for v in restore_versions() if v.build.pk == build.pk]
    gce.read_back(build)
    gce.cut = 2
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    reads = gce_volume_reads.read_all(
        machines, [version], within=60, every=10, clock=lambda: now[0], sleep=sleep
    )
    assert reads[version.volume].manifest == Manifest.model_validate(HELD["af-db"])
    assert now[0] == 20


def test_a_reader_whose_lines_never_parse_says_so_when_its_time_is_up(
    world: World, gce: Readers
) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    (version,) = [v for v in restore_versions() if v.build.pk == build.pk]
    gce.read_back(build)
    gce.cut = 1_000
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    with capture_logs() as logs:
        reads = gce_volume_reads.read_all(
            machines, [version], within=60, every=10, clock=lambda: now[0], sleep=sleep
        )
    assert reads[version.volume].error == (
        "it couldn't be read within 60 seconds: its reader said nothing Iki could read on "
        "its console"
    )
    # What it did say is logged before the reader goes, so a failure shows its bytes.
    (logged,) = [e for e in logs if e["event"] == "volume_reader_console"]
    (reader,) = gce.readers()
    assert logged["instance"] == reader["request"]["instance"]["name"]
    assert logged["error"] == reads[version.volume].error
    assert f"{MARKER}-MANIFEST" in logged["console"]


def test_a_reader_that_reads_its_version_logs_nothing(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.read_back(build)
    with capture_logs() as logs:
        assert checked(machines).ok
    assert not [e for e in logs if e["event"] == "volume_reader_console"]


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (0, f"MANIFEST {{v}} {json.dumps(HELD['af-db'])}"),
        (3, "GONE {v} iki-worker: there's nothing at /v"),
        (1, "ERROR {v} iki-worker: Couldn't read /v/x: Input/output error"),
    ],
)
def test_the_reader_says_its_line_again_until_it_is_deleted(
    world: World, gce: Readers, tmp_path: Path, status: int, said: str
) -> None:
    """The boot script itself, run by sh with Container-Optimized OS's commands faked: it
    unmounts the copy first, then says its line until it's deleted."""
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.read_back(build)
    checked(machines)
    (reader,) = gce.readers()
    value = reader["request"]["instance"]["labels"][CHECK_LABEL]
    device, console = tmp_path / "device", tmp_path / "console"
    device.touch()
    script = (
        startup_script(reader["request"]["instance"])
        .replace(DEVICES[0], str(device))
        .replace(gce_volume_reads.MOUNT, str(tmp_path / "mount"))
        .replace(ROOT, str(tmp_path / "root"))
        # A file for the console: appended to, as a device is written on.
        .replace("> /dev/console", f">> {console}")
    )
    fakes = tmp_path / "bin"
    fakes.mkdir()
    printed = said.split(" ", 2)[2]
    commands = {
        "docker": f"[ \"$1\" = run ] || exit 0\nprintf '%s\\n' {json.dumps(printed)}\n"
        f"exit {status}",
        "sleep": f"n=$(($(cat {tmp_path}/slept 2>/dev/null || echo 0) + 1))\n"
        f"echo $n > {tmp_path}/slept\n"
        '[ "$n" -lt 3 ] || kill -TERM "$PPID"',
    }
    commands["umount"] = f"echo '{UNMOUNTED}' >> {console}"
    for name in ("mount", "umount", "mountpoint", "systemctl", "curl", *commands):
        fake = fakes / name
        fake.write_text("#!/bin/sh\n" + commands.get(name, "exit 0") + "\n")
        fake.chmod(0o755)
    ran = subprocess.run(  # noqa: S603 - our own script
        ["/bin/sh", "-c", script],
        env={"PATH": f"{fakes}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    line = f"{MARKER}-{said.replace('{v}', value)}"
    assert ran.stdout.splitlines() == [line] * 3, ran.stderr
    # Unmounted before it says anything: the kernel's message can't land in its line.
    assert console.read_text().splitlines() == [UNMOUNTED, *[line] * 3]


def test_every_reader_is_deleted_even_when_the_check_breaks(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build_version(world, gce, machines)
    gce.console_fails = True
    with pytest.raises(RuntimeError):
        checked(machines)
    (reader,) = gce.readers()
    assert reader["status"] == "DELETED"


def test_a_reader_compute_engine_wont_start_fails_the_version(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.no["STANDARD"] = "ZONE_RESOURCE_POOL_EXHAUSTED"
    (problem,) = checked(machines).problems
    assert problem.startswith(build.hrid)
    assert problem.endswith(
        "its reader couldn't start: no e2-small free (us-central1-a: "
        "ZONE_RESOURCE_POOL_EXHAUSTED; us-central1-b: ZONE_RESOURCE_POOL_EXHAUSTED)"
    )
    gce.no["STANDARD"] = "PERMISSION_DENIED"
    (problem,) = checked(machines).problems
    assert "its reader couldn't start: PERMISSION_DENIED" in problem
    assert all(r["status"] == "DELETED" for r in gce.readers())


def test_an_image_that_isnt_ready_fails_without_a_reader(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    gce.images_made[image_of(build)]["status"] = "FAILED"
    (problem,) = checked(machines).problems
    assert problem.endswith(f"couldn't be read: its image {image_of(build)} is failed")
    assert gce.readers() == []


def test_images_that_cant_be_listed_fail_every_version(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)

    def refused(project: str, owner: str) -> list[dict[str, Any]]:
        raise GceError("PERMISSION_DENIED", "no")

    gce.images = refused  # type: ignore[method-assign]
    (problem,) = checked(machines).problems
    assert problem.startswith(build.hrid)
    assert problem.endswith("Compute Engine's images couldn't be listed: PERMISSION_DENIED")


# --- Lost, and built again ------------------------------------------------------------------


def test_a_lost_image_is_recovered_by_a_build_that_records_the_same_contents(
    world: World, gce: Readers
) -> None:
    machines = fleet(gce)
    lost = build_version(world, gce, machines)
    # The project that held its image is gone.
    del gce.images_made[image_of(lost)]
    (problem,) = checked(machines).problems
    assert problem.startswith(lost.hrid)
    assert problem.endswith(
        f"lost, and not built again. A Compute admin can build {ALPHAFOLD} "
        "again under Compute → Volumes."
    )
    assert gce.readers() == []  # nothing to read
    again = build_version(world, gce, machines)
    gce.read_back(again)
    found = checked(machines)
    assert found.ok, found.problems
    assert found.note == (
        f"Lost and built again with the same contents: {lost.hrid} by {again.hrid}."
    )
    # The rebuild's own image was read back.
    (reader,) = gce.readers()
    assert reader["labels"][SETUP_LABEL] == str(again.pk)


def test_a_rebuild_whose_image_holds_other_contents_fails(world: World, gce: Readers) -> None:
    machines = fleet(gce)
    lost = build_version(world, gce, machines)
    del gce.images_made[image_of(lost)]
    again = build_version(world, gce, machines)
    gce.read_back(again, OTHER)
    # The rebuild recorded the same contents, but its image doesn't hold them: the check
    # fails on it, by name.
    found = checked(machines)
    (problem,) = found.problems
    assert problem.startswith(again.hrid) and "holds 48213 files" in problem


def test_an_image_in_another_project_is_lost_with_it(world: World, gce: Readers) -> None:
    """A restored deployment runs in a project of its own; the restored database names
    images in the old one. Those are lost with it, and Compute Engine isn't asked."""
    machines = fleet(gce)
    lost = build_version(world, gce, machines)
    volume = ManagedVolume.objects.get(build=lost)
    old = volume.handle.replace(f"projects/{PROJECT}/", "projects/acme-iki-lost/")
    ManagedVolume.objects.filter(pk=volume.pk).update(handle=old)
    asked: list[str] = []
    listed = gce.images

    def images(project: str, owner: str) -> list[dict[str, Any]]:
        asked.append(project)
        return listed(project, owner)

    gce.images = images  # type: ignore[method-assign]
    (problem,) = checked(machines).problems
    assert problem.startswith(lost.hrid) and "lost, and not built again" in problem
    assert asked == []
    assert gce.readers() == []
    # Built again in the new project, the rebuild's image is read, and the lost one passes.
    again = build_version(world, gce, machines)
    gce.read_back(again)
    asked.clear()
    found = checked(machines)
    assert found.ok, found.problems
    assert found.note == (
        f"Lost and built again with the same contents: {lost.hrid} by {again.hrid}."
    )
    assert asked == [PROJECT]


# --- Where it can't read -------------------------------------------------------------------


def test_without_compute_engine_settings_it_fails_and_says_so(
    world: World, gce: Readers, settings: Any
) -> None:
    machines = fleet(gce)
    build = build_version(world, gce, machines)
    settings.IKI_RUNS_VM_OWNER = ""
    found = restore.volumes(read=True, within=5, cluster=FakeCluster())
    (problem,) = found.problems
    assert problem.startswith(build.hrid)
    assert "Compute Engine settings aren't here" in problem


def restore_versions() -> list[Version]:
    from iki_server.runs import volume_checks

    return volume_checks.ready()


@pytest.mark.parametrize(
    ("console", "read"),
    [
        (
            f"startup-script: {MARKER}-MANIFEST ab12-0 "
            + json.dumps(HELD["af-db"], separators=(",", ":"))
            + "\r",
            Read(manifest=Manifest.model_validate(HELD["af-db"])),
        ),
        (
            f"{MARKER}-GONE ab12-0 iki-worker: there's nothing at /v",
            Read(gone=True),
        ),
        (
            f"{MARKER}-ERROR ab12-0 iki-worker: Couldn't read /v/x: Input/output error",
            Read(error="Couldn't read /v/x: Input/output error"),
        ),
        (f"{MARKER}-ERROR ab12-0 ", Read(error="its reader failed")),
        # A manifest cut short is waited past: the reader says it again, whole.
        (f"{MARKER}-MANIFEST ab12-0 {{not json", None),
        (
            f"{MARKER}-MANIFEST ab12-0 {{not json\n"
            f"{MARKER}-MANIFEST ab12-0 " + json.dumps(HELD["af-db"]),
            Read(manifest=Manifest.model_validate(HELD["af-db"])),
        ),
        # Said twice, and never a manifest: the reader said something else.
        (
            f"{MARKER}-MANIFEST ab12-0 {{not json\n{MARKER}-MANIFEST ab12-0 {{not json",
            Read(error="its reader said something Iki couldn't read"),
        ),
        (
            f'{MARKER}-MANIFEST ab12-0 {{"files": -1}}\n{MARKER}-MANIFEST ab12-0 {{"files": -1}}',
            Read(error="its reader said something Iki couldn't read"),
        ),
        # Another reader's line, or none yet.
        (f"{MARKER}-GONE ab12-1 iki-worker: there's nothing at /v", None),
        ("Booting\nlogin:", None),
    ],
)
def test_the_console_says_what_the_reader_found(console: str, read: Read | None) -> None:
    assert outcome(f"Booting\n{console}\nlogin:\n", "ab12-0") == read


def test_a_line_still_being_written_isnt_read_yet() -> None:
    line = f"{MARKER}-MANIFEST ab12-0 " + json.dumps(HELD["af-db"])
    assert outcome(f"Booting\n{line[:-9]}", "ab12-0") is None
    assert outcome(f"Booting\n{line}", "ab12-0") is None
    assert outcome(f"Booting\n{line}\r\n", "ab12-0") == Read(
        manifest=Manifest.model_validate(HELD["af-db"])
    )

# ruff: noqa: T201 - the drill reports on the guest console.
"""In the installer drill's guest: the machine's memory footprint, as ADR 0360 records it.

    python3 -IB installer_vm_memory.py sample OUT      # until stopped, every 2 s
    python3 -IB installer_vm_memory.py report OUT TITLE [--database-pods-not-oom-killed]
    python3 -IB installer_vm_memory.py database [unsized]
    python3 -IB installer_vm_memory.py unsize

`database` checks that Iki's PostgreSQL runs with the settings the installer recorded for
it: its pod's limit and request, and each parameter in effect (``unsized``: PostgreSQL's
defaults in a 2 GiB pod, as installers before sizing left it). `unsize` makes it so,
removing every parameter the installer set, for an upgrade to apply them again.

`sample` keeps, in OUT, the least memory available, each pod's peak (its cgroup's
memory.peak, which the kernel keeps between samples) and out-of-memory kills, by pod and
for the whole machine. `report` prints them, largest first; with the flag it fails if the
kernel killed a process in a PostgreSQL pod, Iki's or the restore test's.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

CGROUPS = Path("/sys/fs/cgroup")
#: A pod's cgroup, by the systemd or the cgroupfs driver: its UID, with _ or - between.
POD = re.compile(r"pod([0-9a-f]{8}[-_][0-9a-f]{4}[-_][0-9a-f]{4}[-_][0-9a-f]{4}[-_][0-9a-f]{12})")
KUBECTL = ["/usr/local/bin/k3s", "kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml"]
MIB = 1024 * 1024


def meminfo() -> dict[str, int]:
    found = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        found[key] = int(value.split()[0]) * 1024
    return found


def oom_kills() -> int:
    for line in Path("/proc/vmstat").read_text().splitlines():
        if line.startswith("oom_kill "):
            return int(line.split()[1])
    return 0


def pod_names() -> dict[str, str]:
    """Each pod's UID, to its namespace and name."""
    try:
        listed = subprocess.run(  # noqa: S603 - a fixed program
            [*KUBECTL, "get", "pods", "-A", "-o", "json", "--request-timeout=10s"],
            capture_output=True, check=True, timeout=20,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return {}
    return {
        pod["metadata"]["uid"]: f"{pod['metadata']['namespace']}/{pod['metadata']['name']}"
        for pod in json.loads(listed)["items"]
    }


def read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def events(path: Path) -> int:
    try:
        for line in (path / "memory.events").read_text().splitlines():
            if line.startswith("oom_kill "):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def pod_cgroups() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for top in CGROUPS.glob("kubepods*"):
        for directory, children, _ in os.walk(top):
            match = POD.search(Path(directory).name)
            if match:
                found[match.group(1).replace("_", "-")] = Path(directory)
                children.clear()
    return found


def sample(out: Path) -> None:
    info = meminfo()
    state: dict[str, Any] = {
        "total": info["MemTotal"],
        "least_available": info["MemAvailable"],
        "oom_kills_before": oom_kills(),
        "oom_kills": 0,
        "pods": {},
    }
    names: dict[str, str] = {}
    refreshed = 0.0
    while True:
        available = meminfo()["MemAvailable"]
        state["least_available"] = min(state["least_available"], available)
        state["oom_kills"] = oom_kills() - state["oom_kills_before"]
        cgroups = pod_cgroups()
        if set(cgroups) - set(names) and time.monotonic() - refreshed > 5:
            names |= pod_names()
            refreshed = time.monotonic()
        for uid, path in cgroups.items():
            name = names.get(uid)
            if name is None:
                continue
            peak = read_int(path / "memory.peak") or read_int(path / "memory.current") or 0
            pod = state["pods"].setdefault(name, {"peak": 0, "limit": None, "oom_kills": 0})
            pod["peak"] = max(pod["peak"], peak)
            pod["oom_kills"] = max(pod["oom_kills"], events(path))
            limit = (
                (path / "memory.max").read_text().strip() if (path / "memory.max").exists() else ""
            )
            pod["limit"] = int(limit) if limit.isdigit() else None
        partial = out.with_suffix(".part")
        partial.write_text(json.dumps(state, indent=1, sort_keys=True))
        partial.replace(out)
        time.sleep(2)


def report(out: Path, title: str, *, database: bool) -> None:
    state = json.loads(out.read_text())
    total, least = state["total"], state["least_available"]
    print(
        f"Memory, {title}: {total / MIB:,.0f} MiB in all, at least {least / MIB:,.0f} MiB "
        f"available (peak use {(total - least) / MIB:,.0f} MiB), "
        f"{state['oom_kills']} out-of-memory kills."
    )
    pods = sorted(state["pods"].items(), key=lambda item: -item[1]["peak"])
    for name, pod in pods:
        limit = f"{pod['limit'] / MIB:,.0f}" if pod["limit"] else "none"
        killed = f", {pod['oom_kills']} OOM kills" if pod["oom_kills"] else ""
        print(f"  {name}: peak {pod['peak'] / MIB:,.0f} MiB, limit {limit} MiB{killed}")
    if database:
        databases = [
            name for name, pod in pods
            if re.search(r"/iki(-restore)?-db-\d+$", name) and pod["oom_kills"]
        ]  # fmt: skip
        if databases:
            raise SystemExit(f"The kernel killed PostgreSQL for memory in {', '.join(databases)}.")


#: The settings the installer sizes, and their values in an installation from before.
#: The parameters the installer sizes, and PostgreSQL's defaults for them.
UNSIZED = {
    "shared_buffers": "128MB",
    "effective_cache_size": "4GB",
    "work_mem": "4MB",
    "maintenance_work_mem": "64MB",
    "max_wal_size": "1GB",
}
UNSIZED_RESOURCES = {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"memory": "2Gi"}}
UNITS = {"kB": 1024, "MB": MIB, "GB": 1024 * MIB, "TB": 1024 * 1024 * MIB}


def kubectl(*args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(  # noqa: S603 - a fixed program
        [*KUBECTL, *args], input=stdin, capture_output=True, check=True, timeout=120
    ).stdout


QUANTITIES = {"": 1, "Ki": 1024, "Mi": MIB, "Gi": 1024 * MIB, "Ti": 1024 * 1024 * MIB}


def quantity(value: str) -> int:
    """A Kubernetes memory quantity in bytes: the API server writes 2048Mi as 2Gi."""
    match = re.fullmatch(r"(\d+)(Ki|Mi|Gi|Ti)?", value)
    if match is None:
        raise SystemExit(f"{value!r} isn't a memory quantity")
    return int(match.group(1)) * QUANTITIES[match.group(2) or ""]


def memory_of(resources: dict[str, Any]) -> tuple[int, int]:
    return quantity(resources["requests"]["memory"]), quantity(resources["limits"]["memory"])


def size(value: str) -> int:
    match = re.fullmatch(r"(\d+)(kB|MB|GB|TB)", value)
    if match is None:
        raise SystemExit(f"{value!r} isn't a PostgreSQL size")
    return int(match.group(1)) * UNITS[match.group(2)]


def running_database(names: list[str]) -> tuple[dict[str, Any], dict[str, tuple[str, bool]]]:
    """The primary's resources, and each of these parameters as it runs, with whether it
    waits for a restart."""
    if not all(re.fullmatch(r"[a-z_]+", name) for name in names):
        raise SystemExit(f"{names} aren't parameter names")
    pods = json.loads(
        kubectl("-n", "iki", "get", "pods", "-o", "json",
                "-l", "cnpg.io/cluster=iki-db,cnpg.io/instanceRole=primary")
    )["items"]  # fmt: skip
    [pod] = [p for p in pods if not p["metadata"].get("deletionTimestamp")]
    [container] = [c for c in pod["spec"]["containers"] if c["name"] == "postgres"]
    listed = ", ".join(f"'{name}'" for name in names)
    rows = kubectl(
        "-n", "iki", "exec", pod["metadata"]["name"], "-c", "postgres", "--",
        "psql", "-qtAX", "-F", " ", "-d", "postgres", "-c",
        "SELECT name, pending_restart, current_setting(name) "  # noqa: S608 - checked names
        f"FROM pg_settings WHERE name IN ({listed})",
    ).decode()  # fmt: skip
    settings = {}
    for row in rows.splitlines():
        if row.strip():
            name, pending, value = row.split(" ", 2)
            settings[name] = (value, pending == "t")
    return container["resources"], settings


def same(name: str, running: str, wanted: str) -> bool:
    return size(running) == size(wanted) if name in UNSIZED else running == wanted


def database(*, unsized: bool) -> None:
    if unsized:
        # PostgreSQL's own default buffers; the other settings' defaults may be the
        # operator's.
        resources, expected = UNSIZED_RESOURCES, {"shared_buffers": "128MB"}
    else:
        state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
        recorded = state["steps"]["database"]["settings"]
        resources, expected = recorded["resources"], recorded["parameters"]
    found, settings = running_database(sorted({*expected, *UNSIZED}))
    shown = ", ".join(f"{name} {size(settings[name][0]) // MIB} MiB" for name in sorted(UNSIZED))
    others = len(expected.keys() - UNSIZED.keys())
    print(
        f"PostgreSQL runs in a pod limited to {found['limits']['memory']} (request "
        f"{found['requests']['memory']}), on {meminfo()['MemTotal'] / MIB:,.0f} MiB: {shown}"
        + (f", and {others} other parameters as recorded." if others else ".")
    )
    if memory_of(found) != memory_of(resources):
        raise SystemExit(f"PostgreSQL's pod has {found}, not {resources}.")
    wrong = {
        name: settings.get(name)
        for name, value in expected.items()
        if name not in settings or settings[name][1] or not same(name, settings[name][0], value)
    }
    if wrong:
        raise SystemExit(f"PostgreSQL runs with {wrong}, not {expected}.")


def unsize() -> None:
    cluster = json.loads(
        kubectl("-n", "iki", "get", "cluster.postgresql.cnpg.io", "iki-db", "-o", "json")
    )
    # The installer's parameters, as it recorded them; CloudNativePG's webhook writes its own
    # beside them, which stay.
    state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
    ours = {*state["steps"]["database"]["settings"]["parameters"], *UNSIZED}
    parameters = dict.fromkeys(
        cluster["spec"].get("postgresql", {}).get("parameters", {}).keys() & ours
    )
    patch = {"spec": {"resources": UNSIZED_RESOURCES, "postgresql": {"parameters": parameters}}}
    kubectl("-n", "iki", "patch", "cluster.postgresql.cnpg.io", "iki-db", "--type=merge",
            "-p", json.dumps(patch))  # fmt: skip
    deadline = time.monotonic() + 900
    while True:
        try:
            database(unsized=True)
            return
        except (SystemExit, subprocess.SubprocessError, ValueError) as error:
            if time.monotonic() > deadline:
                raise SystemExit(f"PostgreSQL didn't restart with its defaults: {error}") from None
        time.sleep(10)


def main() -> None:
    mode, *args = sys.argv[1:]
    if mode == "sample":
        sample(Path(args[0]))
    elif mode == "report":
        report(Path(args[0]), args[1], database="--database-pods-not-oom-killed" in args[2:])
    elif mode == "database":
        database(unsized=args == ["unsized"])
    elif mode == "unsize":
        unsize()
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

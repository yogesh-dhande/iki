# ruff: noqa: T201 - the CLI reports its plan and diagnostics on stdout.
"""Read-only preflight for a Linux server installation from a verified Iki package."""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Never, TypedDict, cast

GIB = 1024**3
MIN_CPUS = 4
MIN_MEMORY_GIB = 10
MIN_DISK_GIB = 40
TCP_PORTS = (80, 443, 6443, 10250)
UDP_PORTS = (8472,)
#: Personal access on this machine only (``--loopback``): Iki at http://localhost:PORT and
#: its file store at the next port, both bound to the loopback addresses alone.
LOOPBACK_PORT = 8460
#: The Linux guests iki-personal runs Iki in on a laptop without Linux (ADR 0376): Lima on
#: macOS and WSL 2 on Windows. Iki there listens on the guest's loopback, which the guest
#: brings to the laptop's own, and its pods never reach the laptop.
MANAGED_GUESTS = ("lima", "wsl")
CLUSTER_TCP_PORTS = (6443, 10250)
ARCHITECTURES = {"x86_64": "amd64", "aarch64": "arm64"}
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class Binary(TypedDict):
    url: str
    sha256: str


class K3s(TypedDict):
    version: str
    published_at: str
    support_ends_on: str
    binaries: dict[str, Binary]


class Release(TypedDict):
    tag: str
    chart: str
    chart_sha256: str
    #: The server with every first-party plugin, pinned to the release commit (ADR 0400).
    server_image: str
    #: Its backend worker, with the same plugins and their environments built (ADR 0402).
    worker_image: str
    #: The SHA-256 of that image's plugin lockfile, which upgrade preflight checks.
    plugin_lockfile_sha256: str
    #: The plugins it has, by name.
    plugins: list[str]


@dataclass(frozen=True)
class Check:
    id: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class BackupTarget:
    """Where backups go: a directory on this machine, an NFS or SMB share, or a bucket."""

    kind: str  # disk, share or bucket
    #: As the operator wrote it, without credentials: what Iki and the recovery kit show.
    location: str
    path: str = ""
    protocol: str | None = None  # nfs or smb
    host: str | None = None
    endpoint: str | None = None  # https://HOST[:PORT] for a bucket
    bucket: str | None = None
    prefix: str = ""


LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
HOST = rf"(?:{LABEL}\.)*{LABEL}"


def parse_backup_target(value: str) -> BackupTarget:
    """``/srv/iki-backup``, ``nfs://HOST/EXPORT/DIR``, ``smb://HOST/SHARE/DIR`` or
    ``s3://HOST[:PORT]/BUCKET[/PREFIX]``. Credentials never go in it: they're in a file."""
    if value.startswith("/"):
        directory = Path(value)
        if ".." in directory.parts or directory == Path("/") or "//" in value:
            raise ValueError("Provide the backup directory as an absolute path.")
        return BackupTarget("disk", str(directory), path=str(directory))
    found = re.fullmatch(rf"(nfs|smb)://({HOST})(/[^\s?#@:,]+)", value)
    if found:
        protocol, host, path = found.groups()
        parts = [p for p in path.split("/") if p]
        if ".." in parts or (protocol == "smb" and not parts):
            raise ValueError("Provide the share as nfs://HOST/EXPORT or smb://HOST/SHARE/DIR.")
        clean = "/" + "/".join(parts)
        return BackupTarget(
            "share", f"{protocol}://{host.lower()}{clean}", path=clean, protocol=protocol,
            host=host.lower(),
        )  # fmt: skip
    found = re.fullmatch(
        rf"s3://({HOST})(:[0-9]{{1,5}})?/([a-z0-9][a-z0-9.-]{{1,61}}[a-z0-9])(/[^\s?#@]*)?", value
    )
    if found:
        host, port, bucket, prefix = found.groups()
        prefix = "/".join(p for p in (prefix or "").split("/") if p)
        if ".." in prefix.split("/"):
            raise ValueError("Provide the bucket as s3://HOST/BUCKET/PREFIX.")
        endpoint = f"https://{host.lower()}{port or ''}"
        location = f"s3://{host.lower()}{port or ''}/{bucket}{'/' + prefix if prefix else ''}"
        return BackupTarget(
            "bucket", location, host=host.lower(), endpoint=endpoint, bucket=bucket, prefix=prefix
        )
    if "@" in value:
        raise ValueError("Keep credentials out of the backup target: use a credentials file.")
    raise ValueError(
        "Provide the backup target as a directory (/srv/iki-backup), nfs://HOST/EXPORT, "
        "smb://HOST/SHARE/DIR or s3://HOST/BUCKET/PREFIX."
    )


def nearest_directory(path: Path) -> Path:
    target = path
    while not target.exists():
        target = target.parent
    return target


def inspect_backup_target(target: BackupTarget, data_dir: Path) -> list[Check]:
    """Read-only: the backup target as this machine sees it now. The install or backup
    configure writes a test file and checks the room the first recovery point needs."""
    if target.kind == "disk":
        path = Path(target.path)
        data = data_dir.resolve()
        resolved = path.resolve()
        if resolved == data or data in resolved.parents or resolved in data.parents:
            return [Check("backup", False, "Keep backups outside Iki's data directory.")]
        try:
            existing = nearest_directory(resolved)
            if not existing.is_dir():
                return [Check("backup", False, f"{existing} is a file: choose a directory.")]
            if (
                existing == resolved
                and any(
                    p.name != "config" and not p.name.startswith(".") for p in resolved.iterdir()
                )
                and not (resolved / "config").is_file()
            ):
                return [
                    Check("backup", False, f"{path} holds other files: choose an empty directory.")
                ]
            free = shutil.disk_usage(existing).free
            same = existing.stat().st_dev == nearest_directory(data).stat().st_dev
        except OSError:
            return [Check("backup", False, f"Could not inspect {path}.")]
        where = (
            "on the same disk as Iki's data, so it won't survive that disk failing"
            if same
            else "on another disk than Iki's data"
        )
        return [
            Check(
                "backup",
                True,
                f"{path}: {free / GIB:.1f} GiB free, {where}. Copies on this machine don't "
                "survive losing it: a share or bucket does.",
            )
        ]
    checks = []
    if target.kind == "share":
        helper = {"nfs": "mount.nfs", "smb": "mount.cifs"}[target.protocol or ""]
        package = "nfs-common" if target.protocol == "nfs" else "cifs-utils"
        present = any(Path(d, helper).exists() for d in ("/usr/sbin", "/sbin"))
        checks.append(
            Check(
                "backup",
                present,
                f"{helper} mounts the share."
                if present
                else f"Mounting the share needs {helper}: sudo apt install {package}",
            )
        )
    try:
        resolved_host = bool(socket.getaddrinfo(target.host or "", None, type=socket.SOCK_STREAM))
    except (OSError, UnicodeError):
        resolved_host = False
    checks.append(
        Check(
            "backup",
            resolved_host,
            f"{target.host} resolves."
            if resolved_host
            else f"{target.host} doesn't resolve: check the backup target's name.",
        )
    )
    return checks


class PreflightParser(argparse.ArgumentParser):
    #: Set while preflight checks the combination of options: its messages name options
    #: only. argparse's own messages can quote a mistakenly pasted credential.
    validating = False

    def error(self, message: str) -> Never:
        if self.validating:
            self.exit(2, f"{self.prog}: {message}\n")
        super().error("Invalid preflight options. See --help for the accepted inputs.")


DEFAULT_SCAN_MAX_BYTES = 100 * 1024**2


def scan_summary(max_bytes: int, policy: str) -> str:
    larger = (
        "larger files may be used without a malware scan"
        if policy == "allow"
        else "larger files are refused"
    )
    return f"ClamAV scans files up to {max_bytes:,} bytes. {larger.capitalize()}."


def add_certificate_options(parser: argparse._ActionsContainer) -> None:
    """Iki's own certificate, at install and when it's renewed."""
    parser.add_argument("--certificate", type=Path, help="PEM leaf certificate and intermediates")
    parser.add_argument("--private-key", type=Path, help="path to the unencrypted PEM private key")
    parser.add_argument("--ca-file", type=Path, help="trusted institutional CA bundle")


def add_scan_options(parser: argparse.ArgumentParser, *, change: bool = False) -> None:
    """How ClamAV treats Iki's files: chosen at install, and changed with change-settings,
    where only what's given changes."""
    scanning = parser.add_argument_group("file scanning")
    scanning.add_argument(
        "--scan-max-bytes",
        type=int,
        default=None if change else DEFAULT_SCAN_MAX_BYTES,
        help="largest file ClamAV scans, in bytes (default 104857600, below 2 GiB)",
    )
    scanning.add_argument(
        "--scan-oversize-policy",
        choices=["refuse", "allow"],
        default=None if change else "refuse",
        help="refuse files over the scan limit (default), or allow them with an audited "
        "exception and no malware scan",
    )


def validate_scan(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.scan_max_bytes is not None and not 1 <= args.scan_max_bytes < 2 * 1024**3:
        parser.error("Set --scan-max-bytes to a positive byte count below 2 GiB.")


def add_plan_arguments(parser: argparse.ArgumentParser) -> None:
    """The explicit choices that preflight checks and install applies."""
    parser.add_argument("--hostname", help="Iki's HTTPS DNS name")
    parser.add_argument(
        "--address",
        action="append",
        type=ipaddress.ip_address,
        default=[],
        help="expected DNS address, repeat for each address",
    )
    parser.add_argument(
        "--loopback",
        action="store_true",
        help="with personal access: Iki only on this machine, at http://localhost:PORT, "
        "reached from another computer through an SSH tunnel; no hostname, address or TLS",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=LOOPBACK_PORT,
        help=f"with --loopback: Iki's port on this machine; its files use the next one "
        f"(default {LOOPBACK_PORT})",
    )
    parser.add_argument(
        "--managed-guest",
        choices=MANAGED_GUESTS,
        help="with --loopback: this machine is the Linux guest iki-personal runs on a Mac (lima) "
        "or Windows (wsl) laptop; set by iki-personal",
    )
    parser.add_argument("--data-dir", required=True, type=Path, help="absolute path for Iki data")
    parser.add_argument(
        "--access",
        required=True,
        choices=["organization", "personal"],
        help="organization sign-in through OIDC or SAML, or one owner with a passkey",
    )
    parser.add_argument("--database", required=True, choices=["bundled", "external"])
    parser.add_argument("--object-store", required=True, choices=["bundled", "external"])
    parser.add_argument("--object-hostname", help="HTTPS DNS name for bundled S3 storage")
    parser.add_argument("--tls", choices=["acme", "provided"], help="not with --loopback")
    add_certificate_options(parser)
    add_scan_options(parser)
    parser.add_argument(
        "--backup-target",
        help="where backups go: a directory, nfs://HOST/EXPORT, smb://HOST/SHARE/DIR or "
        "s3://HOST/BUCKET/PREFIX (docs/installer.md)",
    )
    parser.add_argument("--json", action="store_true", help="report the plan and checks as JSON")


def validate_plan(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not args.data_dir.is_absolute() or ".." in args.data_dir.parts or args.data_dir == Path("/"):
        parser.error("Provide an absolute data directory.")
    validate_scan(parser, args)
    if args.loopback:
        validate_loopback(parser, args)
    else:
        validate_network(parser, args)
    if args.backup_target is not None:
        try:
            parse_backup_target(args.backup_target)
        except ValueError as error:
            parser.error(str(error))


def validate_loopback(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.access != "personal":
        parser.error("--loopback is for personal access: a lab's Iki needs its own hostname.")
    given = [
        option
        for option, value in (
            ("--hostname", args.hostname),
            ("--address", args.address),
            ("--object-hostname", args.object_hostname),
            ("--tls", args.tls),
            ("--certificate", args.certificate),
            ("--private-key", args.private_key),
            ("--ca-file", args.ca_file),
        )
        if value
    ]
    if given:
        parser.error(f"With --loopback, leave out {', '.join(given)}: Iki stays on this machine.")
    if args.object_store != "bundled":
        parser.error(
            "With --loopback, Iki keeps its files on this machine: --object-store bundled."
        )
    if not 1024 <= args.port <= 65534:
        parser.error("Choose a --port from 1024 to 65534: its files use the next one.")


def validate_network(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if getattr(args, "managed_guest", None):
        parser.error("Use --managed-guest only with --loopback.")
    if args.port != LOOPBACK_PORT:
        parser.error("Use --port only with --loopback.")
    if not args.hostname or not args.address or not args.tls:
        parser.error("Set --hostname, --address and --tls, or --loopback for this machine only.")
    names = [args.hostname]
    if args.object_store == "bundled":
        if not args.object_hostname or args.object_hostname.lower() == args.hostname.lower():
            parser.error("Bundled storage needs a separate hostname.")
        names.append(args.object_hostname)
    elif args.object_hostname:
        parser.error("Object hostname is for bundled storage.")
    for name in names:
        labels = name.split(".")
        if (
            len(name) > 253
            or len(labels) < 2
            or labels[-1].isdigit()
            or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I)
                for label in labels
            )
        ):
            parser.error("Provide DNS names.")
    if args.tls == "provided" and not (args.certificate and args.private_key):
        parser.error("A provided certificate needs a certificate and private key.")
    if args.tls == "acme" and (args.certificate or args.private_key or args.ca_file):
        parser.error("Certificate files are for provided TLS.")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = PreflightParser(description=__doc__)
    parser.add_argument("command", choices=["preflight"])
    add_plan_arguments(parser)
    args = parser.parse_args(argv)
    parser.validating = True
    validate_plan(parser, args)
    return args


def meminfo(field: str) -> int:
    with Path("/proc/meminfo").open() as found:
        for line in found:
            if line.startswith(f"{field}:"):
                return int(line.split()[1]) * 1024
    raise ValueError(f"{field} is missing")


def memory_available() -> int:
    # Read MemAvailable, which accounts for memory the kernel can reclaim.
    return meminfo("MemAvailable")


def memory_total() -> int:
    """The machine's memory, which Iki's database is sized from: the same on every run on
    the same machine, whatever is running."""
    return meminfo("MemTotal")


MIB = 1024**2
#: What the machine keeps for everything but Iki's database (ADR 0360). Ubuntu, k3s and the
#: cluster's own pods (CoreDNS, Traefik, metrics-server, the CloudNativePG operator and
#: cert-manager).
SYSTEM_HEADROOM = 1536 * MIB
#: Iki's own pods: web, tasks, ClamAV with its signatures, and SeaweedFS.
IKI_PODS_HEADROOM = 3072 * MIB
#: The restore test's pods, which run beside Iki: its database at the floor, its object
#: store, and the pod that verifies the copy.
RESTORE_HEADROOM = 2048 * MIB
#: The backend worker, which runs one action at a time (ADR 0402): the memory its pod is
#: limited to, the most a first-party backend action asks for.
BACKEND_WORKER_MEMORY = 2 * GIB
#: The least a database gets, and the restore test's database: what the installer's drills
#: qualified before sizing (ADR 0360).
DATABASE_FLOOR = 2 * GIB
#: The most shared_buffers grows to: past it, the rest of the database's memory is the
#: kernel's cache of its files, which PostgreSQL also relies on.
SHARED_BUFFERS_CAP = 8 * GIB
#: CloudNativePG's and PostgreSQL's default, which Iki keeps: every connection may use
#: work_mem for each sort or hash at once.
MAX_CONNECTIONS = 100
#: PostgreSQL's defaults, the least each setting gets.
WORK_MEM_FLOOR = 4 * MIB
MAINTENANCE_WORK_MEM_FLOOR = 64 * MIB
MAX_WAL_SIZE_FLOOR = GIB
#: The test server's work_mem and max_wal_size, which Iki's performance and scale budgets
#: are measured with (server/tests/conftest.py): the most each setting gets.
WORK_MEM_CAP = 64 * MIB
MAX_WAL_SIZE_CAP = 4 * GIB
#: The most maintenance_work_mem gets: the three autovacuum workers and an index build at
#: once hold 4 GiB, an eighth of a database whose shared_buffers is at its cap.
MAINTENANCE_WORK_MEM_CAP = GIB
#: Limits are whole steps of this, so that a kernel update moving MemTotal by a few MiB
#: rarely changes the database's size.
STEP = 256 * MIB


def mib(size: int) -> str:
    """A size as PostgreSQL reads it, in whole MiB."""
    return f"{size // MIB}MB"


UNITS = {"kB": 1024, "MB": MIB, "GB": GIB, "TB": 1024 * GIB}


def size_bytes(value: str) -> int:
    """A PostgreSQL size, such as 640MB, in bytes."""
    match = re.fullmatch(r"(\d+)\s*(kB|MB|GB|TB)", value.strip())
    if match is None:
        raise ValueError(f"{value!r} isn't a PostgreSQL size")
    return int(match.group(1)) * UNITS[match.group(2)]


@dataclass(frozen=True)
class DatabaseMemory:
    """Iki's PostgreSQL on one machine (ADR 0360): its pod's memory, and the settings
    PostgreSQL's documentation ties to it. One rule for every machine size."""

    limit: int

    @property
    def shared_buffers(self) -> int:
        # 25% of the database's memory, PostgreSQL's starting point on a dedicated server
        # (runtime-config-resource.html#GUC-SHARED-BUFFERS), and CloudNativePG's for a
        # container (resource_management): 512 MiB at the 2 GiB floor.
        return min(self.limit // 4 // MIB * MIB, SHARED_BUFFERS_CAP)

    @property
    def request(self) -> int:
        """What Kubernetes keeps for the database: its buffers, and room for its processes."""
        return self.shared_buffers + 512 * MIB

    @property
    def effective_cache_size(self) -> int:
        # The planner's estimate of shared buffers plus the kernel's cache of PostgreSQL's
        # files (runtime-config-query.html#GUC-EFFECTIVE-CACHE-SIZE). The pod's limit bounds
        # both: three quarters of it leaves the rest for the database's own processes.
        # PostgreSQL's 4 GB default would overstate a small database's cache.
        return self.limit * 3 // 4 // MIB * MIB

    @property
    def work_mem(self) -> int:
        # Allow four shares per connection, enough for two sorts and one hash at
        # hash_mem_multiplier=2 (#GUC-WORK-MEM). This estimates typical use. The
        # 4 MiB floor and plans with more concurrent operations can exceed that budget.
        share = (self.limit - self.shared_buffers) // (4 * MAX_CONNECTIONS) // MIB * MIB
        return max(WORK_MEM_FLOOR, min(share, WORK_MEM_CAP))

    @property
    def maintenance_work_mem(self) -> int:
        # Index builds, as in restoring a dump, and vacuum; each of the three autovacuum
        # workers may use as much (#GUC-MAINTENANCE-WORK-MEM): a sixteenth of the limit.
        share = self.limit // 16 // MIB * MIB
        return max(MAINTENANCE_WORK_MEM_FLOOR, min(share, MAINTENANCE_WORK_MEM_CAP))

    @property
    def max_wal_size(self) -> int:
        # Larger shared_buffers need a larger max_wal_size, so that checkpoints spread their
        # writes (#GUC-SHARED-BUFFERS): twice shared_buffers.
        return max(MAX_WAL_SIZE_FLOOR, min(2 * self.shared_buffers, MAX_WAL_SIZE_CAP))

    def resources(self) -> dict[str, Any]:
        return {
            "requests": {"cpu": "250m", "memory": f"{self.request // MIB}Mi"},
            "limits": {"memory": f"{self.limit // MIB}Mi"},
        }

    def parameters(self) -> dict[str, str]:
        return {
            "shared_buffers": mib(self.shared_buffers),
            "effective_cache_size": mib(self.effective_cache_size),
            "work_mem": mib(self.work_mem),
            "maintenance_work_mem": mib(self.maintenance_work_mem),
            "max_wal_size": mib(self.max_wal_size),
        }

    def describe(self) -> str:
        return (
            f"PostgreSQL gets {self.limit / GIB:.2f} GiB of memory, with shared_buffers "
            f"{self.shared_buffers // MIB} MiB"
        )


#: The restore test's database, whatever the machine: a copy restored and checked once.
RESTORE_DATABASE_MEMORY = DatabaseMemory(DATABASE_FLOOR)
#: Everything but Iki's database.
HEADROOM = SYSTEM_HEADROOM + IKI_PODS_HEADROOM + RESTORE_HEADROOM + BACKEND_WORKER_MEMORY
#: The smallest machine Iki installs on: its headroom and the database's floor.
MIN_MEMORY_TOTAL = HEADROOM + DATABASE_FLOOR


class MachineTooSmallError(ValueError):
    pass


def database_memory(total: int) -> DatabaseMemory:
    """Iki's database on a machine with ``total`` bytes of memory: what's left after the
    system, Iki's own pods and the restore test, in whole steps."""
    if total < MIN_MEMORY_TOTAL:
        raise MachineTooSmallError(
            f"This machine has {total / GIB:.1f} GiB of memory, and Iki needs "
            f"{MIN_MEMORY_TOTAL / GIB:.1f} GiB: {HEADROOM / GIB:.1f} GiB for Ubuntu, k3s, "
            f"Iki's own pods, its restore test and the worker that runs actions, and "
            f"{DATABASE_FLOOR / GIB:.0f} GiB for its PostgreSQL. Add memory, or use a "
            "larger machine."
        )
    return DatabaseMemory((total - HEADROOM) // STEP * STEP)


def memory_check(total: int, available: int, *, bundled: bool = True) -> Check:
    """The machine's memory sizes Iki's database (ADR 0360); what's available now must
    hold what Iki needs, beside whatever else the machine runs."""
    try:
        sized = database_memory(total)
    except MachineTooSmallError as error:
        return Check("memory", False, str(error))
    detail = f"{total / GIB:.1f} GiB of RAM, {available / GIB:.1f} GiB available."
    if available < MIN_MEMORY_GIB * GIB:
        return Check(
            "memory",
            False,
            f"{detail} Need {MIN_MEMORY_GIB} GiB available: stop what else is running, "
            "or add memory.",
        )
    if bundled:
        detail += f" {sized.describe()}."
        planned = sized.request + HEADROOM
        if available < planned:
            detail += (
                f" Warning: the PostgreSQL request ({sized.request / GIB:.2f} GiB) plus "
                f"headroom ({HEADROOM / GIB:.1f} GiB) needs {planned / GIB:.2f} GiB available. "
                "Free memory before installing to leave room for Iki and its restore test."
            )
    return Check("memory", True, detail)


def disk_available(path: Path) -> int:
    # Inspect the nearest existing parent without creating the target directory.
    target = path.resolve()
    while not target.exists():
        target = target.parent
    if not target.is_dir():
        raise ValueError("The data directory or one of its parents is a file")
    return shutil.disk_usage(target).free


def run_readonly(*command: str) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed programs, arguments passed without a shell
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=10,
    ).stdout


#: Ubuntu 24.04 runs both daily units through this script. Its lock is an
#: implementation detail, so check the installed code before relying on it.
DAILY_SCRIPT = "usr/lib/apt/apt.systemd.daily"
UPDATE_WAIT = 15 * 60


def daily_lock(root: Path = Path("/")) -> Path | None:
    """Discover apt's own exclusion protocol without running the job or taking its lock."""
    try:
        verifier = Path(__file__).with_name("apt-lock.sh")
        lock = run_readonly("/bin/sh", str(verifier), str(root / DAILY_SCRIPT)).decode().strip()
        if not Path(lock).is_absolute():
            return None
        return root / lock.lstrip("/")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def updates_message(lock: Path | None) -> str:
    if lock is None:
        return (
            "Automatic updates are not coordinated. The apt daily script or its lock could not be "
            "verified on this machine. Run the installer when Ubuntu is not updating."
        )
    return (
        f"Before changing services, Iki waits up to {UPDATE_WAIT // 60} minutes for Ubuntu's "
        "automatic updates. Updates can continue between service changes."
    )


def tcp_ports(args: argparse.Namespace) -> tuple[int, ...]:
    """The TCP ports the installation listens on: Iki's and its files' on loopback, or
    HTTP and HTTPS on the network; and the cluster's own, which the firewall keeps local."""
    if args.loopback:
        return (args.port, args.port + 1, *CLUSTER_TCP_PORTS)
    return TCP_PORTS


def conflicting_ports(tcp: tuple[int, ...] = TCP_PORTS) -> list[str]:
    conflicts = []
    for flag, protocol, ports in (("-lt", "TCP", tcp), ("-lu", "UDP", UDP_PORTS)):
        for row in run_readonly("ss", "-H", "-n", flag).decode().splitlines():
            local = row.split()[3]
            port = int(local.rsplit(":", 1)[1])
            if port in ports:
                conflicts.append(f"{protocol} {port}")
    return sorted(set(conflicts))


def resolves_to(hostname: str, expected: set[IPAddress]) -> bool:
    addresses = {
        ipaddress.ip_address(result[4][0])
        for result in socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    }
    return addresses == expected


#: Where the installation's time zone comes from, in words: the bootstrap file's
#: ``time_zone``, or else this machine's.
TIME_ZONE_SOURCES = {
    "bootstrap_file": "set in the bootstrap file",
    "tz_variable": "this machine's, from TZ",
    "machine": "this machine's",
    "default": "UTC, as this machine names no zone",
}


def host_time_zone(localtime: Path = Path("/etc/localtime")) -> tuple[str, str]:
    """The IANA zone this machine runs in, and where it was found: what the installation's
    calendar starts with when the bootstrap file sets no ``time_zone``."""
    if zone := os.environ.get("TZ", "").removeprefix(":"):
        return zone, "tz_variable"
    if zone := str(localtime.resolve()).partition("/zoneinfo/")[2]:
        return zone, "machine"
    return "UTC", "default"


def time_zone_line(zone: str, source: str, *, read_file: bool = True) -> str:
    """The zone new projects start in, and where it came from. Preflight hasn't read the
    bootstrap file, which may set another."""
    line = f"Time zone: {zone}, {TIME_ZONE_SOURCES[source]}"
    if source == "bootstrap_file":
        return f"{line}."
    if not read_file:
        return f"{line}, unless the bootstrap file sets time_zone."
    return f"{line}: the bootstrap file sets no time_zone."


def clock_synchronized() -> bool | None:
    """Whether systemd says the clock is synchronized to a time source, or None if it
    can't say."""
    try:
        found = run_readonly("timedatectl", "show", "--property", "NTPSynchronized", "--value")
    except (OSError, subprocess.SubprocessError):
        return None
    return {"yes": True, "no": False}.get(found.decode().strip())


def clock_check(synchronized: bool | None) -> Check:
    """A warning, never a failure: a machine may keep time through a service systemd
    doesn't see, and only the operator can tell that it's trusted (docs/installer.md)."""
    if synchronized:
        return Check("clock", True, "The clock is synchronized to a time source.")
    said = (
        "This machine says its clock isn't synchronized"
        if synchronized is False
        else "Could not read whether the clock is synchronized"
    )
    return Check(
        "clock",
        True,
        f"Warning: {said}. Iki's records take their times from it. Turn on NTP "
        "(sudo timedatectl set-ntp true) or check the time service, then run preflight again.",
    )


def unreadable(paths: list[Path]) -> Path | None:
    """The first of these files this user can't open, without asking OpenSSL."""
    for path in paths:
        try:
            with path.open("rb"):
                pass
        except PermissionError:
            return path
        except OSError:
            continue
    return None


#: How long before Iki's certificate expires the installer warns.
CERTIFICATE_WARNING = timedelta(days=30)
#: What openssl's verification codes say of the certificate, in the operator's words.
CERTIFICATE_ERRORS = (
    ({9}, "The certificate isn't valid yet. Check its dates and this machine's clock."),
    ({10}, "The certificate, or one that signed it, has expired."),
    ({62}, "The certificate isn't for {name}."),
    (
        {2, 18, 19, 20, 21, 27},
        "The certificate's chain doesn't lead to a trusted CA. Include any intermediate "
        "certificates after it in the file, and give an institutional CA with --ca-file.",
    ),
)


def certificate_problem(
    certificate: Path, private_key: Path, ca_file: Path | None, names: list[str]
) -> str | None:
    """Why this certificate can't serve ``names`` over HTTPS, or None: its chain, dates and
    names, and that the key is its own."""
    trust = ["-CAfile", str(ca_file.absolute())] if ca_file else []
    leaf, key = str(certificate.absolute()), str(private_key.absolute())
    files = [path for path in (certificate, private_key, ca_file) if path]
    if denied := unreadable(files):
        return f"This user can't read {denied}. Run preflight with sudo."
    try:
        if any(not path.is_file() for path in files):
            return "The certificate, its key or the CA file can't be read."
        for name in names:
            found = subprocess.run(  # noqa: S603 - a fixed program, without a shell
                ["openssl", "verify", *trust, "-verify_hostname", name, "-purpose", "sslserver",  # noqa: S607
                 "-untrusted", leaf, leaf],
                stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=10,
            )  # fmt: skip
            if found.returncode == 0:
                continue
            text = (found.stdout + found.stderr).decode(errors="replace")
            codes = {int(code) for code in re.findall(r"error (\d+) at", text)}
            for known, message in CERTIFICATE_ERRORS:
                if codes & known:
                    return message.format(name=name)
            return f"The certificate can't serve {name} over HTTPS."
        if run_readonly("openssl", "x509", "-in", leaf, "-pubkey", "-noout") != (
            run_readonly("openssl", "pkey", "-in", key, "-passin", "pass:", "-pubout")
        ):
            return "The private key isn't the certificate's."
    except (OSError, subprocess.SubprocessError):
        return "The certificate or its key can't be read. Give PEM files, and an unencrypted key."
    return None


def certificate_expiry(certificate: Path) -> datetime:
    """When the certificate stops being valid."""
    found = run_readonly(
        "openssl", "x509", "-in", str(certificate.absolute()), "-noout", "-enddate"
    )
    text = found.decode().strip().removeprefix("notAfter=")
    return datetime.strptime(text, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)


def expires_soon(expiry: datetime, now: datetime) -> str:
    """A warning for a certificate about to expire, or nothing."""
    if expiry - now > CERTIFICATE_WARNING:
        return ""
    return (
        f"It expires on {expiry:%Y-%m-%d}: ask for its renewal now, and install the new one "
        "with install.py change-settings."
    )


def inspect_host(args: argparse.Namespace, arch: str | None, k3s: K3s, today: date) -> list[Check]:
    support_end = date.fromisoformat(k3s["support_ends_on"])
    checks = [
        Check(
            "k3s_support",
            today < support_end,
            f"k3s {k3s['version']} support ends on {support_end}. Use a current installer release.",
        )
    ]
    try:
        release = platform.freedesktop_os_release()
        systemd = Path("/proc/1/comm").read_text().strip() == "systemd"
    except OSError:
        release, systemd = {}, False
    supported = (
        release.get("ID") == "ubuntu"
        and release.get("VERSION_ID") == "24.04"
        and systemd
        and arch in k3s["binaries"]
    )
    checks.append(
        Check("platform", supported, "Use Ubuntu Server 24.04 with systemd on amd64 or arm64.")
    )
    if not supported:
        return checks
    checks.append(Check("automatic_updates", True, updates_message(daily_lock())))
    checks.append(clock_check(clock_synchronized()))

    try:
        get_affinity: Callable[[int], set[int]] | None = getattr(os, "sched_getaffinity", None)
        if get_affinity is None:
            raise OSError("CPU affinity is unavailable")
        cpu_count = len(get_affinity(0))
        checks.append(
            Check("cpu", cpu_count >= MIN_CPUS, f"{cpu_count} usable CPUs. Need {MIN_CPUS}.")
        )
    except OSError:
        checks.append(Check("cpu", False, "Could not check usable CPUs."))
    try:
        checks.append(
            memory_check(memory_total(), memory_available(), bundled=args.database == "bundled")
        )
    except (OSError, ValueError):
        checks.append(Check("memory", False, "Could not read available memory."))
    try:
        disk = disk_available(args.data_dir)
        checks.append(
            Check(
                "disk",
                disk >= MIN_DISK_GIB * GIB,
                f"{disk / GIB:.1f} GiB available data space. Need {MIN_DISK_GIB} GiB.",
            )
        )
    except (OSError, RuntimeError, ValueError):
        checks.append(
            Check("disk", False, "Could not check data space. Use an accessible data directory.")
        )
    try:
        ports = conflicting_ports(tcp_ports(args))
        detail = (
            f"Free these ports: {', '.join(ports)}." if ports else "The required ports are free."
        )
        checks.append(Check("ports", not ports, detail))
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        checks.append(Check("ports", False, "Could not inspect listeners. Check that ss can run."))

    if args.loopback:
        # No name to resolve and no certificate: browsers trust http://localhost, and nothing
        # outside this machine reaches it.
        if args.backup_target:
            checks += inspect_backup_target(parse_backup_target(args.backup_target), args.data_dir)
        return checks
    names = [args.hostname, args.object_hostname] if args.object_hostname else [args.hostname]
    expected = set(args.address)
    for name in names:
        try:
            matches = resolves_to(name, expected)
        except (OSError, ValueError):
            matches = False
        checks.append(Check("dns", matches, f"{name} must resolve to the supplied addresses."))
    if args.tls == "acme":
        checks.append(
            Check(
                "tls",
                all(address.is_global and not address.is_multicast for address in expected),
                "HTTP-01 needs public DNS and inbound TCP 80 and 443. Verify external access.",
            )
        )
    else:
        problem = certificate_problem(args.certificate, args.private_key, args.ca_file, names)
        detail = problem or "The HTTPS certificate is trusted, for these names, and has its key."
        if problem is None:
            detail += " " + expires_soon(certificate_expiry(args.certificate), datetime.now(UTC))
        checks.append(Check("tls", problem is None, detail.strip()))
    if args.backup_target:
        checks += inspect_backup_target(parse_backup_target(args.backup_target), args.data_dir)
    return checks


BACKUPS = {
    "disk": "Encrypted recovery points in a directory on this machine",
    "share": "Encrypted recovery points on a mounted share",
    "bucket": "Encrypted recovery points in an S3-compatible bucket",
}
ACCESS = {
    "organization": "Organization sign-in through OIDC or SAML",
    "personal": "One owner with a passkey",
}


TLS_PLAN = {
    "acme": "Traefik with cert-manager and Let's Encrypt",
    "provided": "Traefik with an institution-supplied certificate",
    "none": "None: browsers reach http://localhost on this machine only",
}


def origin(args: argparse.Namespace) -> str:
    return f"http://localhost:{args.port}" if args.loopback else f"https://{args.hostname}"


def listen(args: argparse.Namespace) -> str:
    if not args.loopback:
        return "The network"
    if getattr(args, "managed_guest", None):
        return "This computer only (loopback, through its managed Linux guest)"
    return "This machine only (loopback)"


def object_origin(args: argparse.Namespace) -> str | None:
    if args.loopback:
        return f"http://localhost:{args.port + 1}"
    return f"https://{args.object_hostname}" if args.object_hostname else None


def read_package(package: Path) -> tuple[Release, dict[str, Any]]:
    release = cast("Release", json.loads((package / "release.json").read_text()))
    dependencies = json.loads((package / "dependencies.json").read_text())
    return release, dependencies


#: The signed release manifest and the Sigstore bundle the release signed it with: the
#: package carries both, and the installation keeps both for every release it runs.
RELEASE_MANIFEST = "iki-release-manifest.json"
RELEASE_PROOF = f"{RELEASE_MANIFEST}.sigstore.json"


def proof_signs(manifest: bytes, proof: bytes) -> bool:
    """Whether ``proof`` is a Sigstore bundle with a certificate and a transparency log
    entry whose signature is over exactly these manifest bytes. Checking the signature
    itself needs Sigstore's trusted root and a verifier such as cosign (docs/installer.md):
    the installer, with Python's standard library alone, checks what the bundle names."""
    try:
        bundle = json.loads(proof)
        digest = bundle["messageSignature"]["messageDigest"]
        material = bundle["verificationMaterial"]
        return (
            str(bundle["mediaType"]).startswith("application/vnd.dev.sigstore.bundle")
            and bool(material["certificate"]["rawBytes"])
            and bool(material["tlogEntries"])
            and bool(bundle["messageSignature"]["signature"])
            and digest["algorithm"] == "SHA2_256"
            and base64.b64decode(digest["digest"], validate=True)
            == hashlib.sha256(manifest).digest()
        )
    except (ValueError, KeyError, TypeError):
        return False


def read_release_proof(package: Path) -> tuple[bytes, bytes] | None:
    """The package's release manifest and its bundle, or None unless the bundle signs it."""
    try:
        manifest = (package / RELEASE_MANIFEST).read_bytes()
        proof = (package / RELEASE_PROOF).read_bytes()
    except OSError:
        return None
    return (manifest, proof) if proof_signs(manifest, proof) else None


def build_plan(
    args: argparse.Namespace,
    release: Release,
    dependencies: dict[str, Any],
    arch: str | None,
) -> dict[str, Any]:
    """The proposed installation, as preflight reports it and install records it."""
    k3s = cast("K3s", dependencies["k3s"])
    versions: dict[str, str] = {"Helm": dependencies["helm"]["version"]}
    if args.database == "bundled":
        versions["CloudNativePG"] = dependencies["cloudnative_pg"]["version"]
        versions["PostgreSQL"] = dependencies["cloudnative_pg"]["postgresql_version"]
    if args.object_store == "bundled":
        versions["SeaweedFS"] = dependencies["seaweedfs"]["version"]
    if args.tls == "acme":
        versions["cert-manager"] = dependencies["cert_manager"]["version"]
    return {
        "release": release,
        "component_versions": versions,
        "k3s": {
            "version": k3s["version"],
            "architecture": arch,
            "binary": k3s["binaries"].get(arch) if arch else None,
        },
        "access": ACCESS[args.access],
        "database": "CloudNativePG PostgreSQL"
        if args.database == "bundled"
        else "External PostgreSQL",
        "object_store": "SeaweedFS S3 gateway"
        if args.object_store == "bundled"
        else "External S3 bucket",
        "file_scanning": {
            "scanner": "ClamAV",
            "max_bytes": args.scan_max_bytes,
            "oversize_policy": args.scan_oversize_policy,
        },
        "time_zone": dict(zip(("zone", "source"), host_time_zone(), strict=True)),
        "origin": origin(args),
        "object_origin": object_origin(args),
        "listen": listen(args),
        "managed_guest": getattr(args, "managed_guest", None),
        "tls": TLS_PLAN[args.tls or "none"],
        "data_directory": str(args.data_dir),
        "ports": {"tcp": tcp_ports(args), "udp": UDP_PORTS},
        "backups": BACKUPS[parse_backup_target(args.backup_target).kind]
        if args.backup_target
        else None,
    }


def print_plan(plan: dict[str, Any], title: str) -> None:
    release = plan["release"]
    print(title)
    print(f"  Iki {release['tag']} from {release['chart']}")
    print(f"  Server image {release['server_image']}")
    print(f"  Worker image {release['worker_image']}")
    print(f"  Plugins: every first-party plugin, {len(release['plugins'])} in all")
    arch = plan["k3s"]["architecture"] or "unsupported architecture"
    print(f"  k3s {plan['k3s']['version']} ({arch})")
    for component, version in plan["component_versions"].items():
        print(f"  {component} {version}")
    print(f"  Access: {plan['access']}")
    print(f"  Database: {plan['database']}")
    print(f"  Object storage: {plan['object_store']}")
    scan = plan["file_scanning"]
    print(f"  {scan_summary(scan['max_bytes'], scan['oversize_policy'])}")
    if zone := plan.get("time_zone"):
        print(f"  {time_zone_line(zone['zone'], zone['source'], read_file=False)}")
    print(f"  Listens on: {plan['listen']}")
    print(f"  TLS: {plan['tls']}")
    print(f"  Origin: {plan['origin']}")
    if plan["object_origin"]:
        print(f"  S3 origin: {plan['object_origin']}")
    print(f"  Data directory: {plan['data_directory']}")
    tcp, udp = plan["ports"]["tcp"], plan["ports"]["udp"]
    print(f"  Ports: TCP {', '.join(map(str, tcp))}; UDP {', '.join(map(str, udp))}")
    backups = plan.get("backups") or "Not configured: configure them before relying on Iki"
    print(f"  Backups: {backups}")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    package = Path(__file__).resolve().parent
    try:
        release, dependencies = read_package(package)
        k3s = cast("K3s", dependencies["k3s"])
        arch = ARCHITECTURES.get(platform.machine())
        checks = inspect_host(args, arch, k3s, datetime.now(UTC).date())
        plan = build_plan(args, release, dependencies, arch)
    except (OSError, ValueError, KeyError, TypeError):
        print(
            "Could not read the package metadata. Extract a newly verified installer archive.",
            file=sys.stderr,
        )
        return 2
    passed = all(check.passed for check in checks)
    if args.json:
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "operation": "preflight",
                    "passed": passed,
                    "plan": plan,
                    "checks": [asdict(check) for check in checks],
                },
                indent=2,
            )
        )
    else:
        print_plan(plan, "Proposed Iki installation (read-only preflight)")
        for check in checks:
            result = "PASS" if check.passed else "FAIL"
            print(f"{result} {check.id}: {check.detail}")
        print("Preflight passed." if passed else "Preflight failed. Resolve the failed checks.")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

# ruff: noqa: T201 - the CLI reports its plan and diagnostics on stdout.
"""Read-only preflight for a Linux server installation from a verified Iki package."""

from __future__ import annotations

import argparse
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
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Never, TypedDict, cast

GIB = 1024**3
MIN_CPUS = 4
MIN_MEMORY_GIB = 8
MIN_DISK_GIB = 40
TCP_PORTS = (80, 443, 6443, 10250)
UDP_PORTS = (8472,)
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
    server_image: str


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
    def error(self, message: str) -> Never:
        # argparse error text can include mistakenly pasted credentials.
        super().error("Invalid preflight options. See --help for the accepted inputs.")


def add_plan_arguments(parser: argparse.ArgumentParser) -> None:
    """The explicit choices that preflight checks and install applies."""
    parser.add_argument("--hostname", required=True, help="Iki's HTTPS DNS name")
    parser.add_argument(
        "--address",
        action="append",
        type=ipaddress.ip_address,
        required=True,
        help="expected DNS address, repeat for each address",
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
    parser.add_argument("--tls", required=True, choices=["acme", "provided"])
    parser.add_argument("--certificate", type=Path, help="PEM leaf certificate and intermediates")
    parser.add_argument("--private-key", type=Path, help="path to the unencrypted PEM private key")
    parser.add_argument("--ca-file", type=Path, help="trusted institutional CA bundle")
    parser.add_argument(
        "--backup-target",
        help="where backups go: a directory, nfs://HOST/EXPORT, smb://HOST/SHARE/DIR or "
        "s3://HOST/BUCKET/PREFIX (docs/installer.md)",
    )
    parser.add_argument("--json", action="store_true", help="report the plan and checks as JSON")


def validate_plan(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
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
    if not args.data_dir.is_absolute() or ".." in args.data_dir.parts or args.data_dir == Path("/"):
        parser.error("Provide an absolute data directory.")
    if args.tls == "provided" and not (args.certificate and args.private_key):
        parser.error("A provided certificate needs a certificate and private key.")
    if args.tls == "acme" and (args.certificate or args.private_key or args.ca_file):
        parser.error("Certificate files are for provided TLS.")
    if args.backup_target is not None:
        try:
            parse_backup_target(args.backup_target)
        except ValueError as error:
            parser.error(str(error))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = PreflightParser(description=__doc__)
    parser.add_argument("command", choices=["preflight"])
    add_plan_arguments(parser)
    args = parser.parse_args(argv)
    validate_plan(parser, args)
    return args


def memory_available() -> int:
    # Read MemAvailable, which accounts for memory the kernel can reclaim.
    with Path("/proc/meminfo").open() as meminfo:
        for line in meminfo:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    raise ValueError("MemAvailable is missing")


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


def conflicting_ports() -> list[str]:
    conflicts = []
    for flag, protocol, ports in (("-lt", "TCP", TCP_PORTS), ("-lu", "UDP", UDP_PORTS)):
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


def check_certificate(args: argparse.Namespace, names: list[str]) -> bool:
    certificate, key = str(args.certificate.absolute()), str(args.private_key.absolute())
    trust = ["-CAfile", str(args.ca_file.absolute())] if args.ca_file else []
    try:
        if any(
            not path.is_file()
            for path in (args.certificate, args.private_key, args.ca_file)
            if path is not None
        ):
            return False
        for name in names:
            run_readonly(
                "openssl",
                "verify",
                *trust,
                "-verify_hostname",
                name,
                "-purpose",
                "sslserver",
                "-untrusted",
                certificate,
                certificate,
            )
        return run_readonly("openssl", "x509", "-in", certificate, "-pubkey", "-noout") == (
            run_readonly("openssl", "pkey", "-in", key, "-passin", "pass:", "-pubout")
        )
    except (OSError, subprocess.SubprocessError):
        return False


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
        memory = memory_available()
        checks.append(
            Check(
                "memory",
                memory >= MIN_MEMORY_GIB * GIB,
                f"{memory / GIB:.1f} GiB available RAM. Need {MIN_MEMORY_GIB} GiB.",
            )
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
        ports = conflicting_ports()
        detail = (
            f"Free these ports: {', '.join(ports)}." if ports else "The required ports are free."
        )
        checks.append(Check("ports", not ports, detail))
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        checks.append(Check("ports", False, "Could not inspect listeners. Check that ss can run."))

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
        checks.append(
            Check(
                "tls",
                check_certificate(args, names),
                "Use a trusted HTTPS certificate for the selected names and its matching key.",
            )
        )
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


def read_package(package: Path) -> tuple[Release, dict[str, Any]]:
    release = cast("Release", json.loads((package / "release.json").read_text()))
    dependencies = json.loads((package / "dependencies.json").read_text())
    return release, dependencies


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
        "origin": f"https://{args.hostname}",
        "object_origin": f"https://{args.object_hostname}" if args.object_hostname else None,
        "tls": "Traefik with cert-manager and Let's Encrypt"
        if args.tls == "acme"
        else ("Traefik with an institution-supplied certificate"),
        "data_directory": str(args.data_dir),
        "ports": {"tcp": TCP_PORTS, "udp": UDP_PORTS},
        "backups": BACKUPS[parse_backup_target(args.backup_target).kind]
        if args.backup_target
        else None,
    }


def print_plan(plan: dict[str, Any], title: str) -> None:
    release = plan["release"]
    print(title)
    print(f"  Iki {release['tag']} from {release['chart']}")
    print(f"  Server image {release['server_image']}")
    arch = plan["k3s"]["architecture"] or "unsupported architecture"
    print(f"  k3s {plan['k3s']['version']} ({arch})")
    for component, version in plan["component_versions"].items():
        print(f"  {component} {version}")
    print(f"  Access: {plan['access']}")
    print(f"  Database: {plan['database']}")
    print(f"  Object storage: {plan['object_store']}")
    print(f"  TLS: {plan['tls']}")
    print(f"  Origin: {plan['origin']}")
    if plan["object_origin"]:
        print(f"  S3 origin: {plan['object_origin']}")
    print(f"  Data directory: {plan['data_directory']}")
    print(f"  Ports: TCP {', '.join(map(str, TCP_PORTS))}; UDP {', '.join(map(str, UDP_PORTS))}")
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

# ruff: noqa: T201 - the CLI reports progress and results on stdout.
"""Install Iki on one Ubuntu server from a verified installer package (ADR 0360).

Run as root from the extracted, verified archive. The command runs the read-only
preflight first, then installs a pinned k3s, the production Iki chart and the chosen
database, object storage and TLS, stages the first administrator and checks readiness.
Each completed step is recorded, so running the same command again after an
interruption resumes the same installation. ``install.py upgrade``, run from the next
release's verified package, moves the installation to that release (upgrade.py).
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
import uuid
from base64 import b64decode, b64encode, urlsafe_b64encode
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from importlib.machinery import ModuleSpec
from importlib.util import module_from_spec
from pathlib import Path
from typing import IO, Any, Never

if __name__ == "__main__" and not getattr(__spec__, "parent", None):
    # An isolated script has no package or script directory on sys.path. Register
    # the extracted directory and give sibling modules the same install module.
    _package = ModuleSpec("iki_installer", loader=None, is_package=True)
    _package.submodule_search_locations = [str(Path(__file__).resolve().parent)]
    sys.modules[_package.name] = module_from_spec(_package)
    __spec__ = ModuleSpec(f"{_package.name}.install", loader=None, origin=__file__)
    sys.modules[__spec__.name] = sys.modules[__name__]

from . import preflight, systemd

SCHEMA_VERSION = 1
NAMESPACE = "iki"
RELEASE = "iki"
#: The ConfigMap of the deployments whose bundles Iki imports, and their keys (ADR 0380).
BUNDLE_TRUST = "iki-bundle-trust"
NODE = "iki"
DATABASE_CLUSTER = "iki-db"
OBJECTS = "iki-objects"
BUCKET = "iki"
STORAGE_CLASS = "iki-local"
TLS_SECRET = "iki-tls"  # noqa: S105 - a Secret's name
OBJECTS_TLS_SECRET = "iki-objects-tls"  # noqa: S105 - a Secret's name
ISSUER = "iki-letsencrypt"
LETS_ENCRYPT = "https://acme-v02.api.letsencrypt.org/directory"
POSTGRES_UID = 26
SEAWEEDFS_UID = 1000
#: Traefik's in-cluster HTTPS port: the ports the cluster's network policies see.
TRAEFIK_WEBSECURE = 8443
#: Personal access on this machine only (``--loopback``): Traefik has no host ports. Its
#: Service keeps this fixed cluster address, which systemd's socket proxies on the loopback
#: addresses forward to: Iki on Traefik's web entry point, its files on this one.
TRAEFIK_CLUSTER_IP = "10.43.0.80"
TRAEFIK_FILES = 8002
SOCKET_PROXY = "/usr/lib/systemd/systemd-socket-proxyd"
#: Where the owner's enrolment link opens; the invitation code rides in its fragment,
#: which browsers never send to a server.
ENROLMENT_PATH = "/accounts/passkey/setup/"
SECRET_FILE_LIMIT = 256 * 1024
INSTALLATION_LABEL = "installer.ikisci.org/installation"
#: A login role that can read every table and write none: the upgrade's preflight checks
#: the candidate build against the live database through it (docs/upgrade-preflight.md).
PREFLIGHT_ROLE = "iki_preflight"
PREFLIGHT_SECRET = "iki-db-preflight"  # noqa: S105 - a Secret's name
#: The backend worker's approved registration token, which the installer makes once Iki's
#: database is migrated (ADR 0402), and the CA bundle the worker trusts, if not the public
#: CAs its image has.
WORKER_TOKEN = "iki-worker-registration"  # noqa: S105 - a Secret's name
WORKER_CA = "iki-worker-ca"
IDENTITY_PROVIDER_CA = "iki-identity-provider-ca"
#: The token's label, as Compute settings shows it.
WORKER_LABEL = "This machine's backend worker"
#: What the worker's one job at a time may use: the machine's share of the backend
#: template in the release's compute file (deploy/first-party/compute.yaml).
WORKER_CPU = "1"
WORKER_SCRATCH = "10Gi"
#: With four threads the chart reserves 12 GiB for this bundle limit (ADR 0431).
#: The smallest disk preflight accepts also holds the database and the files.
BUNDLE_MAX = "2Gi"
#: The public CAs Ubuntu trusts, which the worker's bundle carries beside a CA of the
#: institution's when it also reaches a service with a public certificate.
PUBLIC_ROOTS = "etc/ssl/certs/ca-certificates.crt"
#: The worker's pods, which reach Iki's web pods directly on a machine without TLS.
WORKER_PODS = {
    "podSelector": {
        "matchLabels": {"app.kubernetes.io/name": "iki", "app.kubernetes.io/component": "worker"}
    }
}
#: k3s's pod network, which Traefik's pods are in.
POD_NETWORK = "10.42.0.0/16"
TRAEFIK = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}},
}
IKI_PODS = {"matchLabels": {"app.kubernetes.io/name": "iki"}}
#: Ports of cluster services that stay off the network: the API server, the kubelet,
#: kube-proxy's health check, flannel's VXLAN and every NodePort.
FIREWALL = """#!/usr/sbin/nft -f
# Written by the Iki installer. Only the application's HTTP and HTTPS ports and the
# machine's existing administration access are reachable from other machines.
# Nor can a neighbour route to the cluster's pod and service addresses through this
# machine: the packet is dropped before Kubernetes' NAT would deliver it. Replies to the
# machine's own connections pass, whatever port they return to: pods' traffic leaves
# masqueraded to random ports, the cluster's among them.
table inet iki_installer
delete table inet iki_installer
table inet iki_installer {
  chain prerouting {
    type filter hook prerouting priority -150; policy accept;
    iifname { "lo", "cni0", "flannel.1", "flannel-v6.1" } accept
    ip daddr { 10.42.0.0/16, 10.43.0.0/16 } drop
    ct state { established, related } accept
    fib daddr type != local accept
    tcp dport { 6443, 10250, 10256, 30000-32767 } drop
    udp dport { 8472, 30000-32767 } drop
  }
}
"""
#: Iki on one person's machine alone (``--loopback``): its pods never reach a service on
#: this machine but the cluster's own, nor, in a laptop's managed guest, the laptop's. The
#: laptop set holds the laptop's addresses as the guest sees them: iki-host-guard fills it
#: at each boot. DNS is the one service pods may ask of either, as CoreDNS forwards to it.
#: A pod's replies pass: the kubelet's probes and the API server's calls start on the
#: machine, and their answers come back to it. Pods have IPv4 addresses alone, so IPv6
#: is the machine's own.
POD_GUARD = """
table inet iki_installer {
  set laptop {
    type ipv4_addr
  }
  chain pods {
    type filter hook prerouting priority -160; policy accept;
    meta nfproto != ipv4 accept
    ip saddr != 10.42.0.0/16 accept
    ct state { established, related } accept
    meta l4proto { tcp, udp } th dport 53 accept
    fib daddr type local tcp dport { 6443, 10250 } accept
    fib daddr type local drop
    ip daddr @laptop drop
  }
}
"""
#: A managed guest's view of the laptop: its default gateways, which are the laptop's own
#: addresses under Lima and WSL's NAT, and Lima's name for the laptop's loopback.
HOST_GUARD = """#!/bin/sh
# Written by the Iki installer. Iki's pods never reach the laptop this guest runs on: its
# addresses, as this guest sees them, join the firewall's laptop set at each boot.
set -eu
gateways=""
for _ in $(seq 60); do
  gateways=$(ip -4 route show default | awk '{ print $3 }')
  [ -n "$gateways" ] && break
  sleep 1
done
if [ -z "$gateways" ]; then
  echo "No default route: the laptop's address is unknown, so k3s waits." >&2
  exit 1
fi
aliases=$(getent ahostsv4 host.lima.internal | awk '{ print $1 }' || true)
elements=$(printf '%s\n' $gateways $aliases | sort -u | paste -sd, -)
nft flush set inet iki_installer laptop
nft add element inet iki_installer laptop "{ $elements }"
echo "Iki's pods can't reach the laptop at $elements."
"""
HOST_GUARD_UNIT = """[Unit]
Description=Keep Iki's pods off the laptop this guest runs on
Documentation=https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md
After=iki-firewall.service
Requires=iki-firewall.service
PartOf=iki-firewall.service
Before=k3s.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh /etc/iki/host-guard.sh

[Install]
WantedBy=multi-user.target
RequiredBy=k3s.service
"""
FIREWALL_UNIT = """[Unit]
Description=Iki host firewall for the cluster's internal ports
Documentation=https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md
DefaultDependencies=no
Before=network-pre.target k3s.service
Wants=network-pre.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/iki/firewall.nft
ExecStop=/usr/sbin/nft delete table inet iki_installer

[Install]
WantedBy=multi-user.target
"""
# k3s's own unit, as its installer writes it, without environment files: every
# setting is in the recorded configuration file. It never starts without the firewall.
K3S_UNIT = """[Unit]
Description=Lightweight Kubernetes for Iki
Documentation=https://k3s.io
Wants=network-online.target
After=network-online.target iki-firewall.service
Requires=iki-firewall.service

[Install]
WantedBy=multi-user.target

[Service]
Type=notify
KillMode=process
Delegate=yes
User=root
LimitNOFILE=1048576
LimitNPROC=infinity
LimitCORE=infinity
TasksMax=infinity
TimeoutStartSec=0
Restart=always
RestartSec=5s
ExecStartPre=-/sbin/modprobe br_netfilter
ExecStartPre=-/sbin/modprobe overlay
ExecStart=/usr/local/bin/k3s server
"""


class InstallError(Exception):
    """A step failed. The message says what to correct; secrets never appear in it."""

    #: The command's exit status.
    exit_code = 1


#: How long the installer waits before asking a store again that failed or didn't answer.
STORE_RETRY_DELAYS = (2.0, 5.0)


def s3_error_code(body: bytes) -> str:
    """An S3 error's code, such as AccessDenied, from its XML: nothing else of it."""
    found = re.search(rb"<Code>([A-Za-z][A-Za-z0-9.]{0,63})</Code>", body[:4096])
    return found[1].decode() if found else ""


class UnreachableError(InstallError):
    """A request that got no answer. ``transient`` unless TLS refused the server, which
    trying again doesn't change."""

    def __init__(self, message: str, *, transient: bool = True) -> None:
        super().__init__(message)
        self.transient = transient


class InstallParser(argparse.ArgumentParser):
    #: Set while the installer checks the combination of options: its messages name
    #: options only. argparse's own messages can quote a mistakenly pasted credential.
    validating = False

    def error(self, message: str) -> Never:
        if self.validating:
            self.exit(2, f"{self.prog}: {message}\n")
        super().error("Invalid installer options. See --help for the accepted inputs.")


def now() -> datetime:
    return datetime.now(UTC)


def stamp(moment: datetime | None = None) -> str:
    return (moment or now()).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def keep_release_proof(paths: Paths, tag: str, proof: tuple[bytes, bytes]) -> Path:
    """Keep a release's signed manifest and its Sigstore bundle, as the release published
    them, for as long as the installation exists: the proof, offline and years later, that
    the release it ran was the one Iki signed (docs/installer.md)."""
    directory = paths.release_proof(tag)
    manifest, bundle = proof
    write_private(directory / preflight.RELEASE_MANIFEST, manifest, 0o400)
    write_private(directory / preflight.RELEASE_PROOF, bundle, 0o400)
    return directory


# --- Options ------------------------------------------------------------------------------------


def network(value: str) -> str:
    return str(ipaddress.ip_network(value, strict=True))


def mirror(value: str) -> tuple[str, str]:
    registry, sep, endpoint = value.partition("=")
    if not sep or not re.fullmatch(r"[a-z0-9.-]+(:[0-9]+)?", registry):
        raise argparse.ArgumentTypeError("Use REGISTRY=https://mirror.example.org")
    if not re.fullmatch(r"https://[^\s/?#@]+(/[^\s?#@]*)?", endpoint):
        raise argparse.ArgumentTypeError("Use REGISTRY=https://mirror.example.org")
    return registry, endpoint.rstrip("/")


def add_database_options(parser: argparse.ArgumentParser) -> None:
    """An external database's settings, as an install takes them and change-settings
    changes them."""
    database = parser.add_argument_group("external PostgreSQL")
    database.add_argument("--database-app-uri-file", type=Path, help="the app role's URI")
    database.add_argument("--database-migrator-uri-file", type=Path, help="the schema owner's URI")
    database.add_argument(
        "--database-preflight-uri-file",
        type=Path,
        help="URI of a role that reads every table and writes none, for upgrade checks",
    )
    database.add_argument("--database-ca-file", type=Path, help="CA that signs the database")
    database.add_argument(
        "--database-network",
        action="append",
        type=network,
        default=[],
        help="CIDR the database is reached at; repeat for each",
    )


def add_object_options(parser: argparse.ArgumentParser, *, change: bool = False) -> None:
    """An external store's settings. The bucket itself is chosen once, at install: moving
    files to another isn't a change of settings."""
    objects = parser.add_argument_group("external object storage")
    if not change:
        objects.add_argument("--bucket", help="versioned S3 bucket for Iki's files")
    objects.add_argument("--object-endpoint", help="HTTPS endpoint of an S3-compatible store")
    objects.add_argument(
        "--object-region", default=None if change else "us-east-1", help="the bucket's region"
    )
    objects.add_argument(
        "--object-credentials-file",
        type=Path,
        help='private JSON: {"access_key_id": ..., "secret_access_key": ...}',
    )
    objects.add_argument("--object-ca-file", type=Path, help="CA that signs the store")
    objects.add_argument(
        "--object-network",
        action="append",
        type=network,
        default=[],
        help="CIDR the store is reached at, if not a public address; repeat for each",
    )


#: The Secrets of Iki's email: the mail server's URL, with any login, and its CA.
EMAIL_SECRET = "iki-email"  # noqa: S105 - a Secret's name
EMAIL_CA = "iki-email-ca"
EMAIL_PORTS = {"smtp+tls": 587, "smtp+ssl": 465, "smtp": 25}
_LOCAL = r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_DOMAIN = rf"{_LABEL}(?:\.{_LABEL})+"
MAIL_ADDRESS = re.compile(rf"{_LOCAL}@{_DOMAIN}")
#: A sender: an address, or a name and an address in angle brackets. A name with commas or
#: other separators is quoted, so that it can't read as a second address.
MAIL_SENDER = re.compile(
    rf'(?:(?:[^<>"\r\n,;:@\[\]()\\]*[^<>"\r\n,;:@\[\]()\\ ]|"[^"\r\n\\]*") *<{_LOCAL}@{_DOMAIN}>'
    rf"|{_LOCAL}@{_DOMAIN})"
)


@dataclass(frozen=True)
class MailServer:
    """A mail server's URL, read from its private file. ``public`` is it without the login."""

    scheme: str
    host: str
    port: int
    login: bool

    @property
    def public(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"


def mail_server(url: str) -> MailServer:
    """A mail server's URL as Iki takes it. A password never crosses a network in clear text."""
    problem = (
        "The email URL must look like smtp+tls://user:password@smtp.example.org:587, "
        "smtp+ssl://...:465, or smtp://relay.example.org:25 for a relay that takes mail "
        "without a login. Percent-encode special characters in the user and password."
    )
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise InstallError(problem) from None
    if (
        parts.scheme not in EMAIL_PORTS
        or not parts.hostname
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
        or any(c.isspace() for c in url.strip())
    ):
        raise InstallError(problem)
    login = bool(parts.username or parts.password)
    if login and not (parts.username and parts.password):
        raise InstallError("Give the email login as user:password, or neither.")
    if parts.scheme == "smtp" and login:
        raise InstallError(
            "smtp:// would send the email password unencrypted. Use smtp+tls:// or smtp+ssl://, "
            "or a relay inside your network that takes mail from Iki's address without a login."
        )
    return MailServer(parts.scheme, parts.hostname, port or EMAIL_PORTS[parts.scheme], login)


def read_mail_server(path: Path) -> tuple[bytes, MailServer]:
    payload = read_secret_file(path, "email URL")
    return payload.strip(), mail_server(payload.decode(errors="replace"))


def add_email_options(parser: argparse.ArgumentParser, *, change: bool = False) -> None:
    """Iki's email: an install takes it, and change-settings changes it."""
    email = parser.add_argument_group("email")
    email.add_argument(
        "--email-url-file",
        type=Path,
        help="private file with the mail server's URL, with the login if it needs one: "
        "smtp+tls://user:password@smtp.example.org:587 or smtp+ssl://...:465",
    )
    email.add_argument("--email-from", help='the sender, such as "Iki <iki@example.org>"')
    email.add_argument("--email-ca-file", type=Path, help="CA that signs the mail server")
    email.add_argument(
        "--email-network",
        action="append",
        type=network,
        default=[],
        help="CIDR the mail server is reached at, if not a public address; repeat for each",
    )
    email.add_argument(
        "--email-allow-plaintext",
        action="store_true",
        help="with --email-network: an smtp:// relay inside your network, which takes mail "
        "without a login. Mail crosses that network unencrypted",
    )
    email.add_argument(
        "--email-test-to",
        help="an address that a test message goes to before Iki uses these settings",
    )
    if change:
        email.add_argument(
            "--no-email", action="store_true", help="stop sending email: notifications stay in Iki"
        )


def validate_email(
    parser: argparse.ArgumentParser, args: argparse.Namespace, *, change: bool = False
) -> None:
    """The email options, as far as they can be checked before anything connects. The URL
    file is read here, so that ``email_server`` holds it without its login."""
    args.email_server, args.email_login = None, False
    given = [
        args.email_url_file, args.email_from, args.email_ca_file, args.email_network,
        args.email_allow_plaintext, args.email_test_to,
    ]  # fmt: skip
    if getattr(args, "no_email", False):
        if any(given):
            parser.error("Give --no-email alone, without other email options.")
        return
    if not any(given):
        return
    if not args.email_test_to:
        parser.error("Give --email-test-to: an address that the test message goes to.")
    if not MAIL_ADDRESS.fullmatch(args.email_test_to):
        parser.error("Give --email-test-to as one address, such as priya@example.org.")
    if args.email_from is not None and not MAIL_SENDER.fullmatch(args.email_from):
        parser.error(
            'Give --email-from as one address, such as iki@example.org or "Iki <iki@example.org>".'
        )
    if not change and not (args.email_url_file and args.email_from):
        parser.error("Give --email-url-file and --email-from for email.")
    if args.email_url_file:
        try:
            _, server = read_mail_server(args.email_url_file)
        except InstallError as error:
            parser.error(str(error))
        args.email_server, args.email_login = server.public, server.login
        if server.scheme == "smtp" and not args.email_allow_plaintext:
            parser.error(
                "smtp:// sends mail unencrypted. Use smtp+tls:// or smtp+ssl://, or give "
                "--email-allow-plaintext with --email-network for a relay inside your network."
            )
        if server.scheme != "smtp" and args.email_allow_plaintext:
            parser.error("Use --email-allow-plaintext only with an smtp:// URL.")
        if server.scheme == "smtp" and args.email_ca_file:
            parser.error("An smtp:// relay has no certificate: leave out --email-ca-file.")
    elif args.email_allow_plaintext:
        parser.error("Give --email-allow-plaintext with the smtp:// URL it's for.")
    if args.email_allow_plaintext and not change and not args.email_network:
        parser.error("Give --email-network with --email-allow-plaintext: the relay's network.")


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    from . import backup as backups
    from . import change_settings as settings_change

    parser = InstallParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", help="install Iki, or resume an interrupted install")
    preflight.add_plan_arguments(install)
    install.add_argument(
        "--bootstrap-config",
        type=Path,
        required=True,
        help="private JSON for the first administrator (docs/operator-bootstrap.md)",
    )
    install.add_argument(
        "--invitation-out",
        type=Path,
        help="with personal access: a new private file for the owner's enrolment link, "
        "instead of printing it",
    )
    install.add_argument(
        "--samples",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="with personal access: load sample data into a project of its own (asked at a "
        "terminal; off otherwise)",
    )
    add_database_options(install)
    add_object_options(install)
    add_email_options(install)
    provider = install.add_argument_group("organization sign-in")
    provider.add_argument(
        "--identity-provider-network",
        action="append",
        type=network,
        default=[],
        metavar="CIDR",
        help="allow sign-in requests to these networks on the issuer's port (repeatable)",
    )
    provider.add_argument(
        "--identity-provider-ca-file",
        type=Path,
        help="PEM bundle of CAs that sign the identity provider's HTTPS certificates",
    )
    acme = install.add_argument_group("Let's Encrypt")
    acme.add_argument("--acme-email", help="contact address for the ACME account")
    acme.add_argument("--acme-server", default=LETS_ENCRYPT, help="ACME directory URL")
    registries = install.add_argument_group("image registries")
    registries.add_argument(
        "--registry-mirror",
        action="append",
        type=mirror,
        default=[],
        help="pull REGISTRY's images through an HTTPS mirror first: REGISTRY=URL",
    )
    registries.add_argument("--registry-ca", type=Path, help="CA that signs the mirrors")
    backups.add_options(install, install_command=True)
    status = commands.add_parser("status", help="report this machine's installation")
    status.add_argument("--json", action="store_true", help="report as JSON")
    backup = commands.add_parser("backup", help="configure backups, take a recovery point now")
    backup_commands = backup.add_subparsers(dest="backup_command", required=True)
    configure = backup_commands.add_parser(
        "configure", help="choose or change where backups go, then take and test a point"
    )
    backups.add_options(configure, install_command=False)
    backup_commands.add_parser("run", help="take a recovery point now")
    backup_status = backup_commands.add_parser("status", help="report the backups")
    backup_status.add_argument("--json", action="store_true", help="report as JSON")
    commands.add_parser(
        "restart", help="restart k3s and Iki, once a running backup or restore test finishes"
    )
    commands.add_parser(
        "mount-backups", help="mount the Windows backup folder chosen by iki-personal"
    )
    commands.add_parser(
        "stop",
        help="a laptop's managed guest: power it off once a running backup or restore test "
        "finishes (iki-personal stop)",
    )
    commands.add_parser(
        "restore-test",
        help="restore the latest recovery point into an isolated copy and verify it",
    )
    reset = commands.add_parser(
        "owner-reset",
        help="personal access: a new one-time link for the owner to set up or replace their "
        "passkey",
    )
    reset.add_argument(
        "--invitation-out",
        type=Path,
        help="a new private file for the link, instead of printing it",
    )
    samples = commands.add_parser("samples", help="sample data")
    samples_commands = samples.add_subparsers(dest="samples_command", required=True)
    samples_commands.add_parser(
        "load", help="load the sample data into a project of its own; again changes nothing"
    )
    switch = commands.add_parser(
        "switch-to-sso",
        help="personal access: move sign-in to your organization's identity provider",
    )
    switch.add_argument(
        "--bootstrap-config",
        type=Path,
        required=True,
        help="private JSON naming the provider and the owner's subject there "
        "(docs/operator-bootstrap.md)",
    )
    change = commands.add_parser(
        "change-settings",
        help="change how Iki reaches its external PostgreSQL, S3 store or mail server, its own "
        "HTTPS certificate, or how it scans files",
        description="Change the settings of Iki's external services, its HTTPS certificate, or "
        "how it scans files, after installing "
        "(docs/installer.md). Give only what changes; Iki keeps the rest. The new settings "
        "are checked first, and the old ones come back if anything fails. Passwords and keys "
        "are read from private files.",
    )
    settings_change.add_options(change)
    trust = commands.add_parser(
        "trust-bundle-key",
        help="import bundles and moves from another deployment: trust its key (ADR 0380)",
        description="Trust another deployment's bundle key, so Iki imports its bundles and "
        "moves, such as a personal Iki's work moving here; or stop trusting one. Name the "
        "deployment by its ID, which its manifest gives (`iki-server bundle_key --public` "
        "there prints it with the key). Iki restarts to read it.",
    )
    trust.add_argument(
        "binding",
        metavar="DEPLOYMENT=KEY",
        nargs="?",
        help="the deployment's ID or name, and its key: ed25519:...",
    )
    trust.add_argument("--remove", metavar="DEPLOYMENT", help="stop trusting its keys")
    trust.add_argument("--list", action="store_true", help="list the keys trusted now")
    upgrade = commands.add_parser(
        "upgrade",
        help="move this installation to this package's release, from a verified recovery "
        "point; roll back if it fails",
    )
    upgrade.add_argument(
        "--ca-file",
        type=Path,
        help="CA that signs Iki's HTTPS certificate, if the install's isn't kept in /etc/iki",
    )
    external = upgrade.add_argument_group("external PostgreSQL")
    external.add_argument(
        "--rollback-database",
        help="an empty database on the same server, owned by Iki's schema owner, that a "
        "failed upgrade restores its recovery point into",
    )
    external.add_argument(
        "--database-free-gib",
        type=int,
        help="free space on the database server, in GiB, as its operator measured it",
    )
    args = parser.parse_args(argv)
    if args.command == "install":
        install.validating = True
        preflight.validate_plan(install, args)
        validate_install(install, args)
        validate_email(install, args)
        backups.validate_options(install, args)
    elif args.command == "owner-reset" and args.invitation_out:
        reset.validating = True
        if not args.invitation_out.is_absolute():
            reset.error("Provide an absolute path for the owner's enrolment link.")
    elif args.command == "backup" and args.backup_command == "configure":
        configure.validating = True
        backups.validate_options(configure, args)
    elif args.command == "change-settings":
        change.validating = True
        settings_change.validate_options(change, args)
        validate_email(change, args, change=True)
    elif args.command == "trust-bundle-key":
        trust.validating = True
        if sum(map(bool, (args.binding, args.remove, args.list))) != 1:
            trust.error("Give DEPLOYMENT=KEY, --remove DEPLOYMENT or --list.")
        if args.binding and not TRUST_BINDING.fullmatch(args.binding):
            trust.error("Give the deployment and its key as DEPLOYMENT=ed25519:KEY.")
    return args


def endpoint_port(endpoint: str) -> int | None:
    """The port an S3 store's https:// origin names, or None if it isn't one."""
    match = re.fullmatch(r"https://[^\s/?#@]+/?", endpoint)
    if match is None or endpoint.rstrip("/").endswith(":"):
        return None
    try:
        port = urllib.parse.urlsplit(endpoint).port
    except ValueError:
        return None
    return 443 if port is None else port or None


#: A deployment's ID or name, and one of its bundle keys.
TRUST_BINDING = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,99})=(ed25519:[A-Za-z0-9_-]{43})")


def validate_install(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.access != "organization" and (
        args.identity_provider_network or args.identity_provider_ca_file
    ):
        parser.error("Identity provider settings require --access organization.")
    if args.access == "organization" and args.invitation_out:
        parser.error("Use --invitation-out only with personal access.")
    if args.access == "organization" and args.samples:
        parser.error(
            "Sample data comes with personal access. Load it later with install.py samples load."
        )
    if args.invitation_out and not args.invitation_out.is_absolute():
        parser.error("Provide an absolute path for the owner's enrolment link.")
    external_db = (
        args.database_app_uri_file,
        args.database_migrator_uri_file,
        args.database_preflight_uri_file,
        args.database_ca_file,
    )
    if args.database == "external":
        if not all(external_db) or not args.database_network:
            parser.error(
                "Set --database-app-uri-file, --database-migrator-uri-file, "
                "--database-preflight-uri-file, --database-ca-file and --database-network "
                "for external PostgreSQL."
            )
    elif any(external_db) or args.database_network:
        parser.error("Set database files only with --database external.")
    external_objects = (args.bucket, args.object_endpoint, args.object_credentials_file)
    if args.object_store == "external":
        if not all(external_objects):
            parser.error(
                "Set --bucket, --object-endpoint and --object-credentials-file "
                "for external object storage."
            )
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", args.bucket):
            parser.error("Provide an S3 bucket name.")
        validate_store(parser, args)
    elif any(external_objects) or args.object_ca_file or args.object_network:
        parser.error("Set object store options only with --object-store external.")
    if args.tls != "acme" and (args.acme_email or args.acme_server != LETS_ENCRYPT):
        parser.error("Use the ACME options only with --tls acme.")
    if not re.fullmatch(r"https://[^\s?#@]+", args.acme_server):
        parser.error("Provide the ACME directory as an https:// URL.")
    if args.acme_email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", args.acme_email):
        parser.error("Provide an ACME contact email address.")
    if args.registry_ca and not args.registry_mirror:
        parser.error("Use --registry-ca only with --registry-mirror.")
    if len({registry for registry, _ in args.registry_mirror}) != len(args.registry_mirror):
        parser.error("Set one mirror per registry.")


def validate_store(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """How an external store is named, wherever its options are given."""
    if args.object_endpoint is not None and endpoint_port(args.object_endpoint) is None:
        parser.error("Provide the object endpoint as an https:// origin.")
    if args.object_region is not None and not re.fullmatch(r"[a-z0-9-]{1,32}", args.object_region):
        parser.error("Provide an object store region.")


@dataclass(frozen=True)
class Settings:
    """What identifies an installation: resuming needs exactly the same choices."""

    hostname: str
    addresses: tuple[str, ...]
    data_dir: str
    access: str
    database: str
    object_store: str
    object_hostname: str | None
    tls: str
    bucket: str
    object_endpoint: str
    object_region: str
    database_networks: tuple[str, ...]
    object_networks: tuple[str, ...]
    acme_server: str | None
    acme_email: str | None
    registry_mirrors: tuple[tuple[str, str], ...]
    #: Personal access on this machine only: Iki's port on the loopback addresses, and its
    #: files' the next one. None: Iki is on the network at its hostname.
    loopback_port: int | None = None
    #: The laptop's managed Linux guest this machine is, for iki-personal (ADR 0376): lima
    #: or wsl. None on a machine of its own.
    managed_guest: str | None = None
    scan_max_bytes: int = preflight.DEFAULT_SCAN_MAX_BYTES
    scan_oversize_policy: str = "refuse"
    #: The mail server, as scheme://host:port without its login, and the sender. None: Iki
    #: sends no email, and notifications stay in Iki.
    email_server: str | None = None
    email_from: str | None = None
    email_networks: tuple[str, ...] = ()
    identity_provider_networks: tuple[str, ...] = ()
    identity_provider_port: int = 443
    identity_provider_ca: bool = False

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> Settings:
        bundled = args.object_store == "bundled"
        port = args.port if getattr(args, "loopback", False) else None
        if port is not None:
            object_endpoint = f"http://localhost:{port + 1}"
        elif bundled:
            object_endpoint = f"https://{args.object_hostname.lower()}"
        else:
            object_endpoint = args.object_endpoint.rstrip("/")
        return cls(
            hostname="localhost" if port is not None else args.hostname.lower(),
            addresses=tuple(sorted(str(a) for a in args.address)),
            data_dir=str(args.data_dir),
            access=args.access,
            database=args.database,
            object_store=args.object_store,
            object_hostname=args.object_hostname.lower() if bundled and port is None else None,
            tls="none" if port is not None else args.tls,
            bucket=BUCKET if bundled else args.bucket,
            object_endpoint=object_endpoint,
            object_region="us-east-1" if bundled else args.object_region,
            database_networks=tuple(args.database_network),
            identity_provider_networks=tuple(args.identity_provider_network),
            identity_provider_port=getattr(args, "identity_provider_port", 443),
            identity_provider_ca=bool(
                args.identity_provider_ca_file or getattr(args, "identity_provider_ca", False)
            ),
            object_networks=tuple(args.object_network),
            acme_server=args.acme_server if args.tls == "acme" else None,
            acme_email=args.acme_email if args.tls == "acme" else None,
            registry_mirrors=tuple(sorted(args.registry_mirror)),
            loopback_port=port,
            managed_guest=getattr(args, "managed_guest", None) if port is not None else None,
            scan_max_bytes=args.scan_max_bytes,
            scan_oversize_policy=args.scan_oversize_policy,
            email_server=getattr(args, "email_server", None),
            email_from=args.email_from if getattr(args, "email_server", None) else None,
            email_networks=tuple(args.email_network) if getattr(args, "email_server", None) else (),
        )

    def arguments(self, **files: Path | None) -> argparse.Namespace:
        """The install options these settings came from, with the private input files left
        out: an upgrade uses the installer's steps on the installation as it is."""
        found = argparse.Namespace(
            hostname=None if self.loopback else self.hostname,
            address=[ipaddress.ip_address(a) for a in self.addresses],
            loopback=self.loopback,
            managed_guest=self.managed_guest,
            port=self.loopback_port or preflight.LOOPBACK_PORT,
            data_dir=Path(self.data_dir),
            access=self.access,
            database=self.database,
            object_store=self.object_store,
            object_hostname=self.object_hostname,
            tls=None if self.loopback else self.tls,
            certificate=None,
            private_key=None,
            ca_file=None,
            bucket=None if self.object_store == "bundled" else self.bucket,
            object_endpoint=None if self.object_store == "bundled" else self.object_endpoint,
            object_region=self.object_region,
            object_ca_file=None,
            object_credentials_file=None,
            database_network=list(self.database_networks),
            identity_provider_network=list(self.identity_provider_networks),
            identity_provider_port=self.identity_provider_port,
            identity_provider_ca=self.identity_provider_ca,
            identity_provider_ca_file=None,
            object_network=list(self.object_networks),
            scan_max_bytes=self.scan_max_bytes,
            scan_oversize_policy=self.scan_oversize_policy,
            email_server=self.email_server,
            email_login=False,
            email_url_file=None,
            email_from=self.email_from,
            email_ca_file=None,
            email_network=list(self.email_networks),
            email_allow_plaintext=self.email_scheme == "smtp",
            email_test_to=None,
            acme_server=self.acme_server or LETS_ENCRYPT,
            acme_email=self.acme_email,
            registry_mirror=[tuple(m) for m in self.registry_mirrors],
            registry_ca=None,
            backup_target=None,
            json=False,
            invitation_out=None,
            samples=False,
        )
        for name, path in files.items():
            setattr(found, name, path)
        if canonical(asdict(Settings.from_args(found))) != canonical(asdict(self)):
            raise InstallError("The installation record's settings don't read back. Investigate.")
        return found

    @property
    def data(self) -> Path:
        return Path(self.data_dir)

    @property
    def loopback(self) -> bool:
        return self.loopback_port is not None

    @property
    def files_port(self) -> int:
        if self.loopback_port is None:
            raise InstallError("Only an installation on this machine alone has a files port.")
        return self.loopback_port + 1

    @property
    def origin(self) -> str:
        if self.loopback:
            return f"http://localhost:{self.loopback_port}"
        return f"https://{self.hostname}"

    @property
    def environment(self) -> str:
        return "personal" if self.loopback else self.hostname.split(".", 1)[0]

    def record(self) -> dict[str, Any]:
        """Omit defaults added after the first installer so old fingerprints still match."""
        record = asdict(self)
        if self.loopback_port is None:
            del record["loopback_port"]
        if self.managed_guest is None:
            del record["managed_guest"]
        if self.scan_max_bytes == preflight.DEFAULT_SCAN_MAX_BYTES:
            del record["scan_max_bytes"]
        if self.scan_oversize_policy == "refuse":
            del record["scan_oversize_policy"]
        if not self.identity_provider_networks:
            del record["identity_provider_networks"]
        if self.identity_provider_port == 443:
            del record["identity_provider_port"]
        if not self.identity_provider_ca:
            del record["identity_provider_ca"]
        if self.email_server is None:
            for name in ("email_server", "email_from", "email_networks"):
                del record[name]
        return record

    @property
    def email_scheme(self) -> str | None:
        return self.email_server.split("://", 1)[0] if self.email_server else None

    @property
    def email_port(self) -> int | None:
        return urllib.parse.urlsplit(self.email_server).port if self.email_server else None

    @property
    def firewall(self) -> str:
        """The firewall's rules: a personal installation's also keep its pods off this
        machine's services, and a managed guest's off the laptop's."""
        return FIREWALL + POD_GUARD if self.loopback else FIREWALL

    def reach(self, host: str, user: str) -> str:
        """How the owner reaches a loopback Iki from elsewhere: a managed guest's laptop
        already has it at the same address; another machine needs an SSH tunnel."""
        if self.managed_guest:
            return f"open {self.origin} in a browser on this computer"
        return "from another computer: " + self.tunnel(host, user)

    def tunnel(self, host: str, user: str) -> str:
        """The SSH command that brings this machine's Iki to another computer's localhost,
        at the same origin, so the owner's passkey works through it."""
        web, files = self.loopback_port, self.files_port
        return f"ssh -N -L {web}:localhost:{web} -L {files}:localhost:{files} {user}@{host}"


# --- Host side effects --------------------------------------------------------------------------


@dataclass
class Paths:
    """Where the installer writes on the host. Tests root it in a temporary directory."""

    root: Path = Path("/")

    def at(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    @property
    def state_dir(self) -> Path:
        return self.at("/var/lib/iki-installer")

    @property
    def state(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def lock(self) -> Path:
        return self.at("/run/iki-installer.lock")

    @property
    def tools(self) -> Path:
        return self.state_dir / "bin"

    @property
    def downloads(self) -> Path:
        return self.state_dir / "downloads"

    @property
    def receipts(self) -> Path:
        return self.state_dir / "receipts"

    def release_proof(self, tag: str) -> Path:
        """Where the installation keeps a release's signed manifest and its Sigstore bundle,
        for every release it has run."""
        return self.state_dir / "releases" / tag

    @property
    def k3s(self) -> Path:
        return self.at("/usr/local/bin/k3s")

    @property
    def k3s_unit(self) -> Path:
        return self.at("/etc/systemd/system/k3s.service")

    @property
    def k3s_etc(self) -> Path:
        return self.at("/etc/rancher/k3s")

    @property
    def kubeconfig(self) -> Path:
        return self.k3s_etc / "k3s.yaml"

    @property
    def iki_etc(self) -> Path:
        return self.at("/etc/iki")

    @property
    def firewall(self) -> Path:
        return self.iki_etc / "firewall.nft"

    @property
    def firewall_unit(self) -> Path:
        return self.at("/etc/systemd/system/iki-firewall.service")

    @property
    def host_guard(self) -> Path:
        return self.iki_etc / "host-guard.sh"

    @property
    def host_guard_unit(self) -> Path:
        return self.at("/etc/systemd/system/iki-host-guard.service")

    @property
    def units(self) -> Path:
        return self.at("/etc/systemd/system")

    def data(self, settings: Settings) -> Path:
        return self.at(settings.data_dir)


Runner = Callable[..., subprocess.CompletedProcess[bytes]]


def run_command(
    *command: str,
    stdin: bytes | None = None,
    timeout: float = 600,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(  # noqa: S603 - fixed programs; secrets travel on stdin only
            command,
            # Never the operator's terminal: a command waiting on it would hang the install.
            input=stdin if stdin is not None else b"",
            capture_output=True,
            check=check,
            timeout=timeout,
            env={**os.environ, **(env or {})},
        )
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode(errors="replace").strip().splitlines()[-5:]
        raise InstallError(
            f"{Path(command[0]).name} {command[1] if len(command) > 1 else ''} failed: "
            + " ".join(detail)
        ) from None
    except subprocess.TimeoutExpired:
        raise InstallError(f"{Path(command[0]).name} timed out after {int(timeout)} s.") from None


def write_private(path: Path, payload: bytes, mode: int = 0o600) -> None:
    """Write atomically: a crash leaves the old content or the new, never a mix."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError):
        directory = os.open(path.parent, os.O_RDONLY)
        os.fsync(directory)
        os.close(directory)


def read_secret_file(path: Path, what: str, *, limit: int = SECRET_FILE_LIMIT) -> bytes:
    """Read an operator's private input, refusing one that others can read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise InstallError(f"Could not open the {what} file.") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not (info.st_mode & 0o170000 == 0o100000):
            raise InstallError(f"The {what} must be a regular file.")
        if info.st_mode & 0o077:
            raise InstallError(f"Restrict the {what} file to its owner (chmod 600).")
        payload = stream.read(limit + 1)
    if len(payload) > limit or not payload.strip():
        raise InstallError(f"The {what} file is empty or too large.")
    return payload


def read_public_file(path: Path, what: str) -> bytes:
    try:
        payload = path.read_bytes()
    except OSError:
        raise InstallError(f"Could not read the {what} file.") from None
    if not payload.strip() or len(payload) > SECRET_FILE_LIMIT:
        raise InstallError(f"The {what} file is empty or too large.")
    return payload


# The chart's identityProvider policy excludes these networks by default. Loopback and
# link-local services stay outside the installer's sign-in policy even with explicit CIDRs.
LOCAL_NETWORKS = tuple(
    map(ipaddress.ip_network, ("127.0.0.0/8", "169.254.0.0/16", "::1/128", "fe80::/10"))
)
PRIVATE_NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7"),
    )
)


def check_identity_provider(
    config: dict[str, str], networks: tuple[str, ...], ca: bytes | None
) -> int:
    """Check the chart's egress rule and the TLS handshake before installing anything.
    Only the web pod reads metadata. Keep provider settings out of diagnostics."""
    oidc = config["protocol"] == "oidc"
    url = config.get("issuer" if oidc else "metadata_url", "").strip()
    if not oidc and not url and config.get("metadata_xml"):
        if networks or ca:
            raise InstallError("Inline SAML metadata needs no identity provider network or CA.")
        return 443
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        port = parsed.port if parsed.port is not None else 443
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or not port
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
    except ValueError:
        raise InstallError(
            "Give an HTTPS OIDC issuer or SAML metadata URL in --bootstrap-config."
        ) from None
    allowed = [ipaddress.ip_network(n) for n in networks]
    if any(n.overlaps(local) for n in allowed for local in LOCAL_NETWORKS):
        raise InstallError(
            "Keep loopback and link-local addresses out of --identity-provider-network."
        )
    hint = (
        "Give --identity-provider-network for each network serving the identity provider. "
        "Iki uses the port in the issuer or metadata URL. The default is public HTTPS on port 443."
    )
    if port != 443 and not allowed:
        raise InstallError(hint)
    try:
        addresses = [
            ipaddress.ip_address(answer[4][0])
            for answer in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ]
    except (OSError, UnicodeError):
        raise InstallError(
            "Could not resolve the identity provider. Check its name and DNS."
        ) from None
    for address in addresses:
        if (
            any(address in n for n in LOCAL_NETWORKS)
            or address.is_unspecified
            or address.is_multicast
        ):
            raise InstallError("Use a routable address for the identity provider.")
        if allowed:
            if not any(address in n for n in allowed):
                raise InstallError(hint)
        elif any(address in n for n in PRIVATE_NETWORKS):
            raise InstallError(hint)
    try:
        context = ssl.create_default_context(cadata=ca.decode("ascii") if ca else None)
    except (ValueError, ssl.SSLError):
        raise InstallError("Give a PEM CA bundle with --identity-provider-ca-file.") from None
    for address in addresses:
        try:
            with (
                socket.create_connection((str(address), port), timeout=5) as connection,
                context.wrap_socket(connection, server_hostname=host),
            ):
                return port
        except ssl.SSLError:
            raise InstallError(
                "Could not verify the identity provider's TLS certificate. Check its hostname "
                "and chain. For a private CA, give --identity-provider-ca-file."
            ) from None
        except OSError:
            continue
    raise InstallError("Could not connect to the identity provider. Check its port and firewall.")


def read_object_credentials(path: Path) -> dict[str, str]:
    payload = read_secret_file(path, "object store credentials")
    try:
        data = json.loads(payload)
    except ValueError:
        data = None
    if (
        not isinstance(data, dict)
        or set(data) != {"access_key_id", "secret_access_key"}
        or not all(isinstance(v, str) and v for v in data.values())
    ):
        raise InstallError(
            "The object store credentials must be JSON with access_key_id and secret_access_key."
        )
    return data


# --- State --------------------------------------------------------------------------------------


@dataclass
class State:
    installation_id: str
    created_at: str
    fingerprint: str
    settings: dict[str, Any]
    plan: dict[str, Any]
    steps: dict[str, dict[str, Any]] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    completed_at: str | None = None
    receipt: dict[str, str] | None = None
    #: What `backup configure` chose: the target, schedule and retention, never credentials.
    backup: dict[str, Any] | None = None
    #: The pinned dependencies installed now: the install's, then each upgrade's.
    dependencies: dict[str, Any] | None = None
    #: An upgrade in progress (upgrade.py), kept so an interrupted one can be rolled back.
    upgrade: dict[str, Any] | None = None
    #: Each upgrade run: from and to, the result, and its receipt.
    upgrades: list[dict[str, Any]] = field(default_factory=list)
    #: The Secrets that hold external services' settings now, by the name the install gave
    #: them: `change-settings` makes new ones and switches Iki to them (ADR 0393).
    secret_names: dict[str, str] = field(default_factory=dict)
    #: A change of settings in progress (change_settings.py), without its secrets, kept so
    #: an interrupted one can be undone or finished.
    change: dict[str, Any] | None = None
    #: Each change of settings: what changed, the result, and its receipt.
    changes: list[dict[str, Any]] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION
    #: What a later installer recorded that this one doesn't know: kept as it is, so the
    #: previous release's installer, back after a rollback, never drops it.
    later: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> State | None:
        try:
            data = json.loads(path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise InstallError("The installation record is unreadable.") from error
        if data.get("schema_version") != SCHEMA_VERSION:
            raise InstallError("The installation record was written by another installer version.")
        known = {f.name for f in fields(cls)} - {"later"}
        later = {k: v for k, v in data.items() if k not in known}
        return cls(**{k: v for k, v in data.items() if k in known}, later=later)

    def save(self, path: Path) -> None:
        data = asdict(self)
        data |= data.pop("later")
        write_private(path, json.dumps(data, indent=2).encode() + b"\n")

    def refuse_changed_plan(self) -> Never:
        raise InstallError(
            f"This machine holds Iki installation {self.installation_id}, started with "
            "other settings or another release. Run the same command that started it. To "
            "change a finished installation, use install.py change-settings for its external "
            "services, HTTPS certificate and file scanning, or install.py upgrade for a later "
            "release."
        )

    def secret_name(self, name: str) -> str:
        """The Secret that holds these settings now."""
        return self.secret_names.get(name, name)

    def event(self, kind: str, **detail: Any) -> None:  # noqa: ANN401 - JSON values
        self.events.append({"at": stamp(), "event": kind, **detail})


#: The scheduled jobs that hold the installer's lock shared while they run, by their own
#: lock beside it: an installer command waits for them rather than cutting them off.
SCHEDULED = {"iki-backup.lock": "backup", "iki-restore-test.lock": "restore test"}
#: Where a waiting installer command says so, and the jobs that would start meanwhile wait.
PENDING = "iki-installer.pending"
#: How long an installer command waits for a running backup or restore test.
WAIT_FOR_SCHEDULED = 3600


def held(lock: Path) -> bool:
    """Whether a process holds ``lock``. Read from /proc/locks: trying the lock to find out
    would make a job starting at that moment find it taken."""
    try:
        found = lock.stat()
        table = Path("/proc/locks").read_text()
    except FileNotFoundError:
        return False
    device = f"{os.major(found.st_dev):02x}:{os.minor(found.st_dev):02x}:{found.st_ino}"
    return re.search(rf"\s{re.escape(device)}\s", table) is not None


def pending(lock: Path) -> bool:
    """Whether an installer command is waiting for the lock: jobs starting now wait for it."""
    try:
        pid = int((lock.parent / PENDING).read_text().strip())
        os.kill(pid, 0)
    except (FileNotFoundError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    return True


def running_job(lock: Path) -> str | None:
    """The backup or restore test that holds the installer's lock shared, if one does."""
    return next((job for name, job in SCHEDULED.items() if held(lock.parent / name)), None)


@contextlib.contextmanager
def exclusive(
    lock: Path,
    *,
    wait: float = WAIT_FOR_SCHEDULED,
    interval: float = 10,
    out: IO[str] | None = None,
) -> Iterator[None]:
    """Hold the installer's lock alone. A backup or restore test that is running finishes
    first, up to ``wait`` seconds: an install, upgrade or restart never cuts one off, and
    none starts while this command waits or runs."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    marker = lock.parent / PENDING
    job: str | None = None
    deadline = 0.0
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                pass
            if job is None:
                # A job takes the installer's lock a moment before its own: look twice.
                job = running_job(lock)
                if job is None:
                    time.sleep(1)
                    job = running_job(lock)
                if job is None:
                    raise InstallError("Another installer command is running on this machine.")
                write_private(marker, f"{os.getpid()}\n".encode())
                deadline = time.monotonic() + wait
                print(
                    f"Waiting for the {job} that is running to finish, for up to "
                    f"{int(wait // 60)} minutes ...",
                    file=out or sys.stdout,
                    flush=True,
                )
            elif time.monotonic() >= deadline:
                unit = "iki-backup" if job == "backup" else "iki-restore-test"
                raise InstallError(
                    f"The {job} has run for over {int(wait // 60)} minutes. Try again once "
                    f"it finishes: journalctl -u {unit}.service shows it."
                )
            time.sleep(interval)
        yield
    finally:
        if job is not None:
            with contextlib.suppress(FileNotFoundError, ValueError):
                if int(marker.read_text().strip()) == os.getpid():
                    marker.unlink()
        os.close(fd)


# --- Manifests ----------------------------------------------------------------------------------


def image_parts(reference: str) -> tuple[str, str]:
    repository, sep, digest = reference.partition("@")
    if not sep or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise InstallError("The package pins an image without a digest.")
    return repository.rsplit(":", 1)[0] if "/" in repository else repository, digest


def k3s_config(settings: Settings) -> dict[str, Any]:
    data = settings.data
    return {
        "data-dir": str(data / "k3s"),
        "node-name": NODE,
        "write-kubeconfig-mode": "0600",
        # Encrypts Kubernetes Secrets, such as the generated keys, at rest.
        "secrets-encryption": True,
        # Iki's volumes are installer-made local volumes; nothing provisions others. On this
        # machine alone, nothing gets a host port either: no service load balancer.
        "disable": ["local-storage", "servicelb"] if settings.loopback else ["local-storage"],
        "default-local-storage-path": str(data / "volumes"),
    }


def registries(settings: Settings, ca: Path | None) -> dict[str, Any]:
    mirrors = {registry: {"endpoint": [url]} for registry, url in settings.registry_mirrors}
    configs: dict[str, Any] = {}
    if ca is not None:
        for _, url in settings.registry_mirrors:
            host = url.removeprefix("https://").split("/", 1)[0]
            configs[host] = {"tls": {"ca_file": str(ca)}}
    return {"mirrors": mirrors, "configs": configs}


def traefik_config(settings: Settings) -> dict[str, Any]:
    # Traefik's entry points read a request within 60 seconds by default, too short
    # for a large part of a browser's upload on a slow link. Access logs stay off, so
    # signed object URLs never reach a log.
    slow = {"transport": {"respondingTimeouts": {"readTimeout": "900s"}}}
    values: dict[str, Any] = {
        "ports": {"websecure": dict(slow), "web": dict(slow)},
        "logs": {"access": {"enabled": False}},
    }
    if settings.loopback:
        # No load balancer: a fixed cluster address, which only this machine reaches, and an
        # entry point of its own for the file store's port.
        values["service"] = {"type": "ClusterIP", "spec": {"clusterIP": TRAEFIK_CLUSTER_IP}}
        values["ports"]["files"] = {
            "port": TRAEFIK_FILES,
            "exposedPort": TRAEFIK_FILES,
            "expose": {"default": True},
            "protocol": "TCP",
            **slow,
        }
    return {
        "apiVersion": "helm.cattle.io/v1",
        "kind": "HelmChartConfig",
        "metadata": {"name": "traefik", "namespace": "kube-system"},
        "spec": {"valuesContent": json.dumps(values, sort_keys=True)},
    }


def coredns_override(settings: Settings) -> dict[str, Any]:
    """Iki's pods reach Iki and bundled storage at their public names, through Traefik's
    Service, so their requests are checked against the same certificate browsers see: the
    backend worker reaches Iki so (ADR 0402), and Iki's own pods its bundled store."""

    def rule(name: str) -> str:
        return f"rewrite name exact {name} traefik.kube-system.svc.cluster.local answer auto\n"

    data = {"iki-web.override": rule(settings.hostname)}
    if settings.object_store == "bundled" and settings.object_hostname:
        data["iki-objects.override"] = rule(settings.object_hostname)
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "coredns-custom", "namespace": "kube-system"},
        "data": data,
    }


def worker_ca(
    settings: Settings, web_ca: bytes | None, object_ca: bytes | None, public: Callable[[], bytes]
) -> bytes | None:
    """The CA bundle the backend worker trusts (ADR 0402), when the public CAs its image
    has aren't enough: it reaches Iki at its public name and the store at its endpoint,
    each by its own certificate. ``web_ca`` is the CA given for Iki's certificate, and
    ``object_ca`` an external store's; a bundled store has Iki's certificate. ``public``
    gives the public CAs, which the bundle carries too when one service needs them."""
    if settings.loopback:
        return None
    web = web_ca if settings.tls == "provided" else None
    objects = web if settings.object_store == "bundled" else object_ca
    found = list(dict.fromkeys(ca for ca in (web, objects) if ca))
    if not found:
        return None
    if web is None or objects is None:
        found.append(public())
    return b"".join(ca if ca.endswith(b"\n") else ca + b"\n" for ca in found)


LOOPBACK_WEB = "iki-loopback-web"
LOOPBACK_FILES = "iki-loopback-files"
LOOPBACK_SOCKET = """[Unit]
Description=Iki {what} on this machine only (http://localhost:{port})
Documentation=https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md

[Socket]
{listen}
BindIPv6Only=ipv6-only
NoDelay=yes

[Install]
WantedBy=sockets.target
"""
LOOPBACK_SERVICE = """[Unit]
Description=Iki {what} on this machine only: localhost:{port} to the cluster's ingress
Documentation=https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md
Requires={name}.socket
After={name}.socket k3s.service

[Service]
ExecStart={proxy} --connections-max=512 {target}
DynamicUser=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
"""


def loopback_units(settings: Settings, *, ipv6: bool) -> dict[str, str]:
    """systemd sockets on the loopback addresses alone, each handing its connections to a
    sandboxed proxy into Traefik: Iki's port to its web entry point, the next to its files'."""
    units = {}
    for name, what, port, target in (
        (LOOPBACK_WEB, "web", settings.loopback_port, f"{TRAEFIK_CLUSTER_IP}:80"),
        (LOOPBACK_FILES, "files", settings.files_port, f"{TRAEFIK_CLUSTER_IP}:{TRAEFIK_FILES}"),
    ):
        listen = [f"ListenStream=127.0.0.1:{port}"]
        if ipv6:
            listen.append(f"ListenStream=[::1]:{port}")
        units[f"{name}.socket"] = LOOPBACK_SOCKET.format(
            what=what, port=port, listen="\n".join(listen)
        )
        units[f"{name}.service"] = LOOPBACK_SERVICE.format(
            what=what, port=port, name=name, proxy=SOCKET_PROXY, target=target
        )
    return units


def namespace(installation: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": NAMESPACE,
            "labels": {
                INSTALLATION_LABEL: installation,
                "pod-security.kubernetes.io/enforce": "baseline",
                "pod-security.kubernetes.io/warn": "restricted",
            },
        },
    }


def storage_class() -> dict[str, Any]:
    return {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "StorageClass",
        "metadata": {"name": STORAGE_CLASS},
        "provisioner": "kubernetes.io/no-provisioner",
        "reclaimPolicy": "Retain",
        "volumeBindingMode": "WaitForFirstConsumer",
    }


def local_volume(
    name: str, path: Path, capacity: str, claim: str, *, namespace: str = NAMESPACE
) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": {"name": name},
        "spec": {
            "capacity": {"storage": capacity},
            "accessModes": ["ReadWriteOnce"],
            "persistentVolumeReclaimPolicy": "Retain",
            "storageClassName": STORAGE_CLASS,
            "volumeMode": "Filesystem",
            "claimRef": {"namespace": namespace, "name": claim},
            "local": {"path": str(path)},
            "nodeAffinity": {
                "required": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {
                                    "key": "kubernetes.io/hostname",
                                    "operator": "In",
                                    "values": [NODE],
                                }
                            ]
                        }
                    ]
                }
            },
        },
    }


#: The role and database names the installer puts in SQL and in CloudNativePG's specs.
DATABASE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


@dataclass(frozen=True)
class DatabaseURI:
    """A postgres:// URI, read for what the installer needs from it."""

    uri: str
    role: str
    host: str
    database: str
    port: int = 5432

    def to(self, database: str) -> str:
        """The same role and server, another database."""
        parts = urllib.parse.urlsplit(self.uri)
        return urllib.parse.urlunsplit(parts._replace(path="/" + database))

    def checked(self, database: str | None = None) -> str:
        """For the installer's own clients: verify-full TLS against Iki's database CA,
        whatever the URI asks for."""
        parts = urllib.parse.urlsplit(self.to(database or self.database))
        query = [
            (k, v)
            for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            if k not in {"sslmode", "sslrootcert"}
        ]
        query += [("sslmode", "verify-full"), ("sslrootcert", DATABASE_CA_PATH)]
        return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


#: Where the installer's database clients find Iki's database CA.
DATABASE_CA_PATH = "/etc/iki-db-ca/ca.crt"


def database_uri(uri: str, what: str) -> DatabaseURI:
    try:
        parts = urllib.parse.urlsplit(uri)
        port = parts.port
    except ValueError:
        raise InstallError(f"The {what} must be a postgres:// URI.") from None
    database = urllib.parse.unquote(parts.path.removeprefix("/"))
    role = urllib.parse.unquote(parts.username or "")
    if (
        parts.scheme not in {"postgres", "postgresql"}
        or not parts.hostname
        or "," in (parts.netloc)
    ):
        raise InstallError(f"The {what} must be a postgres:// URI naming one server.")
    for name, kind in ((role, "role"), (database, "database")):
        if not DATABASE_NAME.fullmatch(name):
            raise InstallError(
                f"The {what} must name its {kind} in lowercase letters, digits and "
                f"underscores: {name or 'none'} isn't."
            )
    return DatabaseURI(uri, role, f"{parts.hostname}:{port or 5432}", database, port or 5432)


def one_database(uris: dict[str, str]) -> dict[str, DatabaseURI]:
    """Iki's three connections, read: one database on one server, each its own role."""
    parts = {what: database_uri(uri, f"database {what} URI") for what, uri in uris.items()}
    roles = [part.role for part in parts.values()]
    if len(set(roles)) != len(roles):
        raise InstallError(
            "The database app, migrator and preflight URIs must each name a role of its own."
        )
    if len({(part.host, part.database) for part in parts.values()}) != 1:
        raise InstallError(
            "The database app, migrator and preflight URIs must name the same server and database."
        )
    return parts


def database_ports(state: State | None) -> list[int]:
    """The external database's ports, as the install recorded them from its URIs."""
    step = (state.steps if state else {}).get("database") or {}
    return [int(port) for port in step.get("ports", [])]


def postgresql_image(pins: dict[str, Any], major: str) -> str:
    """The pinned PostgreSQL image of a supported major: the bundled database's, or the
    previous major's, for an external server still on it (ADR 0359)."""
    images = {pins["postgresql_version"].split(".")[0]: pins["postgresql_image"]}
    previous = pins.get("previous_postgresql")
    if previous:
        images[previous["version"].split(".")[0]] = previous["image"]
    if major not in images:
        raise InstallError(
            f"The database runs PostgreSQL {major}, and Iki supports PostgreSQL "
            f"{' and '.join(sorted(images))}. Upgrade the database first "
            "(docs/postgresql-versions.md)."
        )
    return str(images[major])


#: PostgreSQL's server log keeps record values out (ADR 0395): no failing statement or its
#: parameters, and no statement logged for its duration. CloudNativePG writes PostgreSQL's
#: CSV log, which keeps an error's DETAIL and CONTEXT (quoting keys, rows and COPY lines)
#: whatever log_error_verbosity says, so this PostgreSQL logs no ERROR or WARNING: from
#: LOG up, which keeps connections, checkpoints, lock waits, FATAL and PANIC. Iki's own log
#: keeps each database error's SQLSTATE. The dev cluster's PostgreSQL has the same
#: settings (deploy/dev/manifests/postgres.yaml).
DATABASE_PARAMETERS = {
    "log_error_verbosity": "terse",
    "log_min_error_statement": "panic",
    "log_min_duration_statement": "-1",
    "log_parameter_max_length": "0",
    "log_parameter_max_length_on_error": "0",
    "log_min_messages": "log",
}


def database_cluster(
    image: str,
    capacity: str,
    settings: dict[str, Any],
    *,
    name: str = DATABASE_CLUSTER,
    namespace: str = NAMESPACE,
    preflight_role: bool = False,
    owner: str = "iki",
    app_role: str = "iki_app",
) -> dict[str, Any]:
    """``settings`` is the pod's resources and PostgreSQL's parameters, as
    ``database_settings`` makes them, or as a running cluster has them
    (``cluster_settings``). ``owner`` and ``app_role`` name the roles: a restore test of an
    external database's point recreates its roles, so the dump's ownership and grants
    restore as they were."""
    roles: list[dict[str, Any]] = [
        {
            "name": app_role,
            "ensure": "present",
            "login": True,
            "inherit": True,
            "passwordSecret": {"name": f"{name}-runtime-role"},
        }
    ]
    if preflight_role:
        roles.append(
            {
                "name": PREFLIGHT_ROLE,
                "ensure": "present",
                "login": True,
                "inherit": True,
                # Reads every table and view, writes none.
                "inRoles": ["pg_read_all_data"],
                "passwordSecret": {"name": f"{name}-preflight-role"},
            }
        )
    return {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Cluster",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "instances": 1,
            "imageName": image,
            "bootstrap": {"initdb": {"database": "iki", "owner": owner, "dataChecksums": True}},
            "managed": {"roles": roles},
            "storage": {"storageClass": STORAGE_CLASS, "size": capacity},
            "postgresql": {"parameters": dict(settings["parameters"])},
            "resources": settings["resources"],
        },
    }


def database_settings(memory: preflight.DatabaseMemory) -> dict[str, Any]:
    """The database's resources and every parameter Iki sets: its log settings and its
    memory's. Each install and upgrade applies these whole (ADR 0360)."""
    return {
        "resources": memory.resources(),
        "parameters": {**DATABASE_PARAMETERS, **memory.parameters()},
    }


#: The parameters sized from the machine's memory: sizes, compared in bytes.
MEMORY_PARAMETERS = tuple(preflight.DatabaseMemory(preflight.DATABASE_FLOOR).parameters())
#: Every parameter the installer sets. A running Cluster's spec holds more: CloudNativePG's
#: defaulting webhook writes its own (archive_mode, wal_level and others) beside them, and
#: they are the operator's to keep. A release that stops setting a parameter keeps its name
#: here, with the value PostgreSQL defaults to, so upgrades still compare it.
INSTALLER_PARAMETERS = frozenset({*DATABASE_PARAMETERS, *MEMORY_PARAMETERS})


def machine_database_memory() -> preflight.DatabaseMemory:
    """The database's share of this machine, recomputed by every install and upgrade."""
    try:
        return preflight.database_memory(preflight.memory_total())
    except preflight.MachineTooSmallError as error:
        raise InstallError(str(error)) from None


#: Kubernetes quantities' suffixes. The API server writes a quantity in its own canonical
#: form: a limit of 2048Mi reads back as 2Gi.
QUANTITY_SUFFIXES = {
    "": 1, "k": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4,
    "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4,
}  # fmt: skip


def quantity(value: str) -> int:
    """A Kubernetes memory quantity, such as 2560Mi or 2Gi, in bytes."""
    match = re.fullmatch(r"(\d+)([kMGT]i?|Ki)?", str(value))
    if match is None:
        raise InstallError(f"{value!r} isn't a memory quantity the installer reads.")
    return int(match.group(1)) * QUANTITY_SUFFIXES[match.group(2) or ""]


def same_parameter(name: str, one: str, other: str) -> bool:
    """Whether two values of a parameter are the same: a size in any of its units."""
    if name in MEMORY_PARAMETERS:
        return preflight.size_bytes(one) == preflight.size_bytes(other)
    return str(one) == str(other)


def same_settings(one: dict[str, Any], other: dict[str, Any]) -> bool:
    """Whether two clusters' settings are the same, whichever way their quantities and
    sizes are written."""

    def memory(resources: dict[str, Any]) -> tuple[Any, ...]:
        return (
            resources.get("requests", {}).get("cpu"),
            quantity(resources["requests"]["memory"]),
            quantity(resources["limits"]["memory"]),
        )

    ones, others = one["parameters"], other["parameters"]
    return (
        memory(one["resources"]) == memory(other["resources"])
        and ones.keys() == others.keys()
        and all(same_parameter(k, ones[k], others[k]) for k in ones)
    )


def describe_settings(settings: dict[str, Any], target: dict[str, Any]) -> str:
    """A cluster's settings as the upgrade's plan shows them beside ``target``'s: "2.00
    GiB, shared_buffers 128 MiB, 6 of 11 settings", or "..., all 11 settings"."""
    size = quantity(settings["resources"]["limits"]["memory"])
    buffers = preflight.size_bytes(settings["parameters"].get("shared_buffers", "128MB"))
    wanted = target["parameters"]
    held = sum(
        1
        for k, v in wanted.items()
        if k in settings["parameters"] and same_parameter(k, settings["parameters"][k], v)
    )
    extra = len(settings["parameters"].keys() - wanted.keys())
    count = (
        f"all {len(wanted)} settings"
        if held == len(wanted) and not extra
        else f"{held} of {len(wanted)} settings"
    )
    return f"{size / preflight.GIB:.2f} GiB, shared_buffers {buffers // preflight.MIB} MiB, {count}"


def cluster_settings(spec: dict[str, Any]) -> dict[str, Any]:
    """A running cluster's settings, as ``database_cluster`` takes them: its resources and
    the parameters the installer sets, without the operator's. An installation from before
    sizing (ADR 0360) has PostgreSQL's memory defaults, and none of these."""
    parameters = spec.get("postgresql", {}).get("parameters", {})
    return {
        "resources": spec["resources"],
        "parameters": {k: v for k, v in parameters.items() if k in INSTALLER_PARAMETERS},
    }


def database_policy() -> dict[str, Any]:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": f"{DATABASE_CLUSTER}-clients", "namespace": NAMESPACE},
        "spec": {
            "podSelector": {"matchLabels": {"cnpg.io/cluster": DATABASE_CLUSTER}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {"from": [{"podSelector": IKI_PODS}], "ports": [{"port": 5432}]},
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {"kubernetes.io/metadata.name": "cnpg-system"}
                            }
                        },
                        {"podSelector": {"matchLabels": {"cnpg.io/cluster": DATABASE_CLUSTER}}},
                    ]
                },
            ],
        },
    }


def objects_manifests(
    settings: Settings,
    image: str,
    capacity: str,
    issuer: str | None,
    tls_secret: str = TLS_SECRET,
) -> list[dict[str, Any]]:
    labels = {"app.kubernetes.io/name": OBJECTS, "app.kubernetes.io/part-of": "iki"}
    args = [
        "server",
        "-dir=/data",
        "-ip=127.0.0.1",
        "-ip.bind=0.0.0.0",
        "-s3",
        "-s3.port=8333",
        "-s3.config=/etc/seaweedfs/s3.json",
        "-s3.autoCreateBucket=false",
        f"-s3.externalUrl={settings.object_endpoint}",
        "-s3.port.iceberg=0",
        "-s3.port.lance=0",
        # Each upload in flight holds chunk buffers: admit 256 MiB at once and answer
        # the rest 503 SlowDown, which S3 clients retry.
        "-s3.concurrentUploadLimitMB=256",
        "-s3.inflightUploadDataTimeout=20s",
        "-master.volumeSizeLimitMB=1024",
        "-volume.max=0",
        "-master.telemetry=false",
    ]
    if issuer:
        tls_secret = OBJECTS_TLS_SECRET
    annotations = {
        "traefik.ingress.kubernetes.io/router.entrypoints": "websecure",
        "traefik.ingress.kubernetes.io/router.tls": "true",
    }
    if issuer:
        annotations["cert-manager.io/cluster-issuer"] = issuer
    host = settings.object_hostname
    tls: list[dict[str, Any]] = [{"hosts": [host], "secretName": tls_secret}]
    # Only Traefik reaches the gateway, at the public name, over TLS.
    clients: list[dict[str, Any]] = [{"from": [TRAEFIK], "ports": [{"port": 8333}]}]
    if settings.loopback:
        # Browsers reach it at http://localhost:<files port>, through Traefik's own entry
        # point; Iki's pods reach it inside the cluster.
        annotations = {"traefik.ingress.kubernetes.io/router.entrypoints": "files"}
        host, tls = "localhost", []
        clients.append({"from": [{"podSelector": IKI_PODS}], "ports": [{"port": 8333}]})
    return [
        {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": OBJECTS, "namespace": NAMESPACE, "labels": labels},
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "storageClassName": STORAGE_CLASS,
                "volumeName": OBJECTS,
                "resources": {"requests": {"storage": capacity}},
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": OBJECTS, "namespace": NAMESPACE, "labels": labels},
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": {"app.kubernetes.io/name": OBJECTS}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": SEAWEEDFS_UID,
                            "runAsGroup": SEAWEEDFS_UID,
                            "fsGroup": SEAWEEDFS_UID,
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "containers": [
                            {
                                "name": "seaweedfs",
                                "image": image,
                                "args": args,
                                "workingDir": "/data",
                                "env": [{"name": "GOMEMLIMIT", "value": "1536MiB"}],
                                "ports": [{"name": "s3", "containerPort": 8333}],
                                "readinessProbe": {
                                    "httpGet": {"path": "/healthz", "port": "s3"},
                                    "periodSeconds": 5,
                                    "failureThreshold": 3,
                                },
                                "startupProbe": {
                                    "httpGet": {"path": "/healthz", "port": "s3"},
                                    "periodSeconds": 5,
                                    "failureThreshold": 120,
                                },
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "512Mi"},
                                    "limits": {"memory": "2Gi"},
                                },
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                                "volumeMounts": [
                                    {"name": "data", "mountPath": "/data"},
                                    {"name": "tmp", "mountPath": "/tmp"},  # noqa: S108 - a volume
                                    {
                                        "name": "s3-config",
                                        "mountPath": "/etc/seaweedfs",
                                        "readOnly": True,
                                    },
                                ],
                            }
                        ],
                        "volumes": [
                            {"name": "data", "persistentVolumeClaim": {"claimName": OBJECTS}},
                            {"name": "tmp", "emptyDir": {"sizeLimit": "256Mi"}},
                            {
                                "name": "s3-config",
                                "secret": {
                                    "secretName": f"{OBJECTS}-s3",
                                    "items": [{"key": "s3.json", "path": "s3.json"}],
                                },
                            },
                        ],
                    },
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": OBJECTS, "namespace": NAMESPACE, "labels": labels},
            "spec": {
                "selector": {"app.kubernetes.io/name": OBJECTS},
                "ports": [{"name": "s3", "port": 8333, "targetPort": "s3"}],
            },
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": OBJECTS, "namespace": NAMESPACE},
            "spec": {
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": OBJECTS}},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": clients,
                "egress": [],
            },
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "Ingress",
            "metadata": {
                "name": OBJECTS,
                "namespace": NAMESPACE,
                "labels": labels,
                "annotations": annotations,
            },
            "spec": {
                "ingressClassName": "traefik",
                **({"tls": tls} if tls else {}),
                "rules": [
                    {
                        "host": host,
                        "http": {
                            "paths": [
                                {
                                    "path": "/",
                                    "pathType": "Prefix",
                                    "backend": {
                                        "service": {"name": OBJECTS, "port": {"name": "s3"}}
                                    },
                                }
                            ]
                        },
                    }
                ],
            },
        },
    ]


def cluster_issuer(settings: Settings) -> dict[str, Any]:
    acme: dict[str, Any] = {
        "server": settings.acme_server,
        "privateKeySecretRef": {"name": f"{ISSUER}-account"},
        "solvers": [{"http01": {"ingress": {"ingressClassName": "traefik"}}}],
    }
    if settings.acme_email:
        acme["email"] = settings.acme_email
    return {
        "apiVersion": "cert-manager.io/v1",
        "kind": "ClusterIssuer",
        "metadata": {"name": ISSUER},
        "spec": {"acme": acme},
    }


def secret(name: str, data: dict[str, bytes], kind: str = "Opaque") -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "type": kind,
        "data": {key: b64encode(value).decode() for key, value in data.items()},
    }


def object_credentials_data(credentials: dict[str, str]) -> dict[str, bytes]:
    return {
        "access-key-id": credentials["access_key_id"].encode(),
        "secret-access-key": credentials["secret_access_key"].encode(),
    }


def secret_fingerprints(secrets_data: dict[str, dict[str, str]]) -> dict[str, str]:
    """Each key Secret's fingerprint, from its base64 data: what a recovery point records."""
    return {
        name: "sha256:" + sha256_bytes(canonical(dict(sorted(data.items()))))
        for name, data in sorted(secrets_data.items())
    }


def architecture() -> str:
    arch = preflight.ARCHITECTURES.get(platform.machine())
    if arch is None:
        raise InstallError("Use an amd64 or arm64 machine.")
    return arch


def capacity_of(path: Path) -> str:
    """A local volume's nominal size: the whole disk it's on."""
    return f"{max(shutil.disk_usage(path).total // preflight.GIB, 1)}Gi"


def fetch_pinned(paths: Paths, url: str, digest: str) -> Path:
    """Download a pinned file once, keeping it only if its SHA-256 matches."""
    target = paths.downloads / digest
    if target.exists() and sha256_file(target) == digest:
        return target
    paths.downloads.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = target.with_suffix(".part")
    hasher = hashlib.sha256()
    try:
        with (
            urllib.request.urlopen(url, timeout=120) as response,  # noqa: S310 - pinned https
            partial.open("wb") as stream,
        ):
            for chunk in iter(lambda: response.read(1 << 20), b""):
                hasher.update(chunk)
                stream.write(chunk)
    except OSError as error:
        partial.unlink(missing_ok=True)
        raise InstallError(f"Could not download {url}: {error}") from None
    if hasher.hexdigest() != digest:
        partial.unlink(missing_ok=True)
        raise InstallError(f"{url} does not match its pinned SHA-256. Nothing was installed.")
    partial.replace(target)
    return target


def iki_values(
    settings: Settings,
    release: preflight.Release,
    file_ca: bool,
    key_versions: dict[str, str] | None = None,
    database_ports: Sequence[int] = (),
    secret_name: Callable[[str], str] = str,
    email_ca: bool = False,
    worker: bool = False,
    worker_ca: bool = False,
) -> dict[str, Any]:
    """``database_ports`` are an external database's, as its URIs name them: Iki's pods
    reach it on those ports alone. ``secret_name`` gives the Secret that holds an external
    service's settings now (State.secret_name). ``email_ca``: the mail server's CA has a
    Secret, which the installer makes exactly when one was given. ``worker``: the backend
    worker's registration token has its Secret, which the installer makes once Iki's
    database is migrated, and the worker runs (ADR 0402); ``worker_ca``, with the CA
    bundle it trusts."""
    repository, digest = image_parts(release["server_image"])
    bundled_db = settings.database == "bundled"
    bundled_objects = settings.object_store == "bundled"
    files: dict[str, Any] = {
        "bucket": settings.bucket,
        "endpoint": settings.object_endpoint,
        "publicEndpoint": settings.object_endpoint,
        "region": settings.object_region,
        "credentials": {
            "existingSecret": secret_name("iki-object-credentials"),
            "accessKeyIdKey": "access-key-id",
            "secretAccessKeyKey": "secret-access-key",
        },
    }
    if settings.scan_max_bytes != preflight.DEFAULT_SCAN_MAX_BYTES or (
        settings.scan_oversize_policy != "refuse"
    ):
        files["scanner"] = {
            "maxBytes": settings.scan_max_bytes,
            "oversizePolicy": settings.scan_oversize_policy,
        }
    if file_ca:
        files["caSecret"] = {"name": secret_name("iki-files-ca"), "key": "ca.crt"}
    ingress: dict[str, Any] = {
        "enabled": True,
        "className": "traefik",
        "tlsSecret": secret_name(TLS_SECRET),
    }
    if settings.tls == "acme":
        ingress["annotations"] = {"cert-manager.io/cluster-issuer": ISSUER}
    if settings.loopback:
        # Browsers sign uploads for http://localhost:<files port>; Iki's pods reach the
        # store inside the cluster, where that name would be the pod itself.
        files["endpoint"] = f"http://{OBJECTS}.{NAMESPACE}.svc:8333"
        ingress = {
            "enabled": True,
            "className": "traefik",
            # An Ingress host has no port; Traefik matches the Host header without one.
            "host": "localhost",
            "annotations": {"traefik.ingress.kubernetes.io/router.entrypoints": "web"},
        }
    if bundled_db:
        database_to: list[dict[str, Any]] = [
            {"podSelector": {"matchLabels": {"cnpg.io/cluster": DATABASE_CLUSTER}}}
        ]
    else:
        database_to = [{"ipBlock": {"cidr": cidr}} for cidr in settings.database_networks]
    egress: dict[str, Any] = {"database": {"to": database_to}}
    if not bundled_db and database_ports:
        egress["database"]["ports"] = sorted(set(database_ports))
    if bundled_objects and settings.loopback:
        egress["objectStorage"] = {
            "ports": [8333],
            "to": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": OBJECTS}}}],
        }
    elif bundled_objects:
        egress["objectStorage"] = {"ports": [TRAEFIK_WEBSECURE], "to": [TRAEFIK]}
    else:
        port = endpoint_port(settings.object_endpoint)
        if settings.object_networks:
            egress["objectStorage"] = {
                "ports": [port],
                "to": [{"ipBlock": {"cidr": cidr}} for cidr in settings.object_networks],
            }
        elif port != 443:
            # The chart's own networks, the public addresses, on the store's port.
            egress["objectStorage"] = {"ports": [port]}
    if settings.identity_provider_networks:
        egress["identityProvider"] = {
            "ports": [settings.identity_provider_port],
            "to": [{"ipBlock": {"cidr": c}} for c in settings.identity_provider_networks],
        }
    email: dict[str, Any] = {}
    if settings.email_server:
        email = {
            "existingSecret": secret_name(EMAIL_SECRET),
            "urlKey": "url",
            "from": settings.email_from,
            "allowPlaintext": settings.email_scheme == "smtp",
        }
        if email_ca and settings.email_scheme != "smtp":
            email["caSecret"] = {"name": secret_name(EMAIL_CA), "key": "ca.crt"}
        # The chart's own networks, the public addresses, unless the relay's are given.
        egress["email"] = {"ports": [settings.email_port]}
        if settings.email_networks:
            egress["email"]["to"] = [{"ipBlock": {"cidr": c}} for c in settings.email_networks]
    values = {
        "image": {"repository": repository, "digest": digest},
        "environment": settings.environment,
        "publicUrl": settings.origin,
        "allowedHosts": [settings.hostname],
        # On this machine alone, browsers reach Iki at http://localhost, which they treat as
        # a secure context; nothing travels over a network.
        "https": not settings.loopback,
        # Only Traefik reaches the web pods, from the pod network. It replaces whatever
        # X-Forwarded-For a client sends with the address the client connected from.
        "forwardedAllowIps": POD_NETWORK,
        "secretKey": {"existingSecret": "iki-secret-key"},
        "encryptionKeys": {"existingSecret": "iki-encryption-keys"},
        # The deployments whose bundles and moves it imports (ADR 0380), which an operator
        # changes with `install.py trust-bundle-key`, outside the release.
        "bundles": {
            "signingKey": {"existingSecret": "iki-bundle-key"},
            "trustedConfigMap": {"name": BUNDLE_TRUST, "key": "trusted"},
            "maxBytes": BUNDLE_MAX,
        },
        "database": {
            "existingSecret": secret_name("iki-db-runtime"),
            "uriKey": "uri",
            "migrator": {
                "existingSecret": "iki-db-app" if bundled_db else secret_name("iki-db-migrator"),
                "uriKey": "uri",
            },
            "sslmode": "verify-full",
            "caSecret": {"name": secret_name("iki-db-ca"), "key": "ca.crt"},
        },
        "files": files,
        "ingress": ingress,
        # One machine: one web replica, and no disruption budget to block draining it.
        "web": {"replicas": 1, "podDisruptionBudget": {"enabled": False}},
        # The installer's backups report to Iki (`install.py backup`): until they're
        # configured, Admin → Backup health says plainly that there are none.
        "backupHealth": {"provider": "installer"},
        "networkPolicy": {"enabled": True, "ingressFrom": [TRAEFIK], "egress": egress},
        # Each recovery point records these, and the restore test verifies a copy against
        # them (docs/disaster-recovery.md): fingerprints of the keys, never the keys.
        "migrate": {"recovery": {"keyVersions": key_versions or {}}},
    }
    if settings.identity_provider_ca:
        values["identityProvider"] = {
            "caSecret": {"name": secret_name(IDENTITY_PROVIDER_CA), "key": "ca.crt"}
        }
    if email:
        values["email"] = email
    if worker:
        backend_workers(values, settings, release, secret_name if worker_ca else None)
    return values


def backend_workers(
    values: dict[str, Any],
    settings: Settings,
    release: preflight.Release,
    ca_secret: Callable[[str], str] | None,
) -> None:
    """One backend worker, which runs the first-party plugins' backend actions one at a
    time (ADR 0402). It reaches Iki at its public name through Traefik, as browsers do, or
    on a machine without TLS, its web pods directly; ``ca_secret`` names the Secret of the
    CA bundle it trusts, if not the public CAs."""
    repository, digest = image_parts(release["worker_image"])
    worker: dict[str, Any] = {
        "enabled": True,
        "image": {"repository": repository, "digest": digest},
        "registrationToken": {"existingSecret": WORKER_TOKEN, "key": "token"},
        "replicas": 1,
        "resources": {
            "requests": {
                "cpu": WORKER_CPU,
                "memory": f"{preflight.BACKEND_WORKER_MEMORY // preflight.GIB}Gi",
            },
            "limits": {"memory": f"{preflight.BACKEND_WORKER_MEMORY // preflight.GIB}Gi"},
        },
        "scratch": {"sizeLimit": WORKER_SCRATCH},
    }
    policy = values["networkPolicy"]
    if settings.loopback:
        # Nothing travels over a network: Iki has no certificate on this machine alone.
        web = f"http://{RELEASE}-web.{NAMESPACE}.svc:8000"
        worker |= {"serverUrl": web, "allowHttp": True}
        values["allowedHosts"] = [*values["allowedHosts"], f"{RELEASE}-web.{NAMESPACE}.svc"]
        # Signed URLs for the worker name the store inside the cluster.
        values["files"]["workerEndpoint"] = values["files"]["endpoint"]
        policy["ingressFrom"] = [*policy["ingressFrom"], WORKER_PODS]
        web_pods = {"app.kubernetes.io/name": "iki", "app.kubernetes.io/component": "web"}
        policy["egress"]["server"] = {
            "ports": [8000],
            "to": [{"podSelector": {"matchLabels": web_pods}}],
        }
    else:
        worker["serverUrl"] = settings.origin
        # Traefik, which ingressFrom names, on the port its pods take HTTPS on.
        policy["egress"]["server"] = {"ports": [TRAEFIK_WEBSECURE]}
        if ca_secret is not None:
            worker["caSecret"] = {"name": ca_secret(WORKER_CA), "key": "ca.crt"}
    values["backendWorkers"] = worker


# --- The installer ------------------------------------------------------------------------------


#: What ``iki-server check_settings`` found of the mail server, by its code: words for the
#: install and change-settings alike. ``{detail}`` is the server's reply code, if any.
#: The stages of a check that doesn't ask the database, such as the mail server's.
SETTINGS_CHECK_MESSAGES = {
    "chart": "Iki couldn't prepare its check of the settings, so they haven't been tested.",
    "start": "Iki couldn't start its check of the settings, so they haven't been tested.",
    "run": "Iki's check of the settings stopped before it finished, so they aren't confirmed.",
    "cleanup": "Iki checked the settings, but couldn't remove its check from the cluster.",
    "also": "Iki also couldn't remove its check from the cluster.",
}

EMAIL_PROBLEMS = {
    "email_off": "The check pod has no email settings. Check the installation.",
    "email_dns": "Iki can't find the mail server {server} from inside the cluster.",
    "email_refused": "The mail server at {server} refused the connection. Check its port.",
    "email_timeout": (
        "Iki can't reach the mail server at {server}: there was no answer. Check that "
        "--email-network includes its address, and that routes and firewalls allow it."
    ),
    "email_closed": "The mail server at {server} closed the connection before the test message.",
    "email_no_tls": (
        "The mail server at {server} doesn't answer over TLS as its URL says. Use smtp+tls:// "
        "for STARTTLS, usually on port 587, or smtp+ssl:// for TLS from the start, on 465."
    ),
    "email_chain": (
        "The mail server's certificate isn't signed by a CA Iki trusts for it. Check "
        "--email-ca-file, and that the server sends any intermediate certificates."
    ),
    "email_dates": "The mail server's certificate has expired or isn't valid yet.",
    "email_name": "The mail server's certificate doesn't include the name in {server}.",
    "email_login": (
        "The mail server refused Iki's login. Check the user and password in the email URL."
    ),
    "email_no_login": (
        "The mail server doesn't take a login. Leave the user and password out of the email URL."
    ),
    "email_sender": (
        "The mail server refused the sender {sender}. Use an address it lets Iki send as."
    ),
    "email_recipient": "The mail server refused the test address {to}.",
    "email_rejected": "The mail server refused the test message (reply {detail}).",
    "email_unexpected": "Sending the test message failed ({detail}).",
}


def email_problems(report: dict[str, Any], settings: Settings, to: str) -> list[str]:
    """The report's email problems in words, which name only what the operator gave."""
    words = {"server": settings.email_server, "sender": settings.email_from, "to": to}
    return [
        EMAIL_PROBLEMS[found["code"]].format(**words, detail=found["detail"] or "unknown")
        for found in report["problems"]
        if found["code"] in EMAIL_PROBLEMS
    ]


def settings_check_pod(
    template: dict[str, Any], env: Sequence[dict[str, Any]] = ()
) -> dict[str, Any]:
    """Iki's web pod with the settings being checked, idle, under the check's own policies.
    ``env`` adds to the web pod's own."""
    pod = idle_pod(
        template["spec"],
        {
            "name": CHECK_RELEASE,
            "namespace": NAMESPACE,
            "labels": template["metadata"]["labels"] | {CHECK_LABEL: CHECK_RELEASE},
        },
        env=[{"name": "IKI_DB_POOL", "value": "false"}, *env],
        seconds=1800,
    )
    pod["spec"] |= {"automountServiceAccountToken": False, "enableServiceLinks": False}
    # The check's name isn't a release: it has no service account of its own.
    pod["spec"].pop("serviceAccountName", None)
    return pod


DATABASE_CHECK_MESSAGES = {
    "refused": (
        "Iki can't reach the database at {host}:{port} from inside the cluster: the "
        "connection was refused. Check that PostgreSQL is listening on that address and "
        "port, and that no firewall rejects connections from this machine. If PostgreSQL "
        "runs in Docker on this machine, see “PostgreSQL in Docker on the same machine” in "
        "docs/installer.md."
    ),
    "timeout": (
        "Iki can't reach the database at {host}:{port} from inside the cluster: there was "
        "no answer. Check that --database-network includes the database's address, and that "
        "routes and firewalls allow connections from this machine."
    ),
    "dns": (
        "Iki can't find {host} from inside the cluster. Check the name, and that the "
        "cluster's DNS can look it up. If you use an IP address instead, the database's "
        "certificate must include it."
    ),
    "chain": (
        "The database's certificate isn't signed by the CA you gave. Check "
        "--database-ca-file, and that the server sends any intermediate certificates."
    ),
    "dates": (
        "The database's certificate has expired or isn't valid yet. Renew it, and check the "
        "clocks on both machines."
    ),
    "name": (
        "The database's certificate doesn't include {host}. Use a name or address it does "
        "include, or have it reissued."
    ),
    "no_tls": (
        "The database doesn't accept TLS connections. Turn on TLS in PostgreSQL: Iki always "
        "connects with it."
    ),
    "auth": (
        "The database refused the role {role}. Check its name and password in {option}, and "
        "that pg_hba.conf lets it connect to {database} from this machine."
    ),
    "behind": (
        "{host}:{port} is a connection pooler that can't sign in to its own database. Check the "
        "passwords it has, and that it can reach PostgreSQL."
    ),
    "no_database": (
        "The server at {host}:{port} has no database {database}, or it doesn't accept connections."
    ),
    "replica": (
        "The database at {host}:{port} is a read-only replica. Give the address of the server "
        "that accepts writes."
    ),
    "version": (
        "The database at {host}:{port} runs PostgreSQL {code}, which this release of Iki "
        "doesn't support. See docs/postgresql-versions.md."
    ),
    "pooler": (
        "{host}:{port} is a connection pooler that doesn't keep one session for each "
        "connection, such as PgBouncer in transaction mode. Iki needs its own sessions for "
        "locks and notifications. Give PostgreSQL's own address, or set the pooler to session "
        "mode and have it accept the startup parameter options."
    ),
    "chart": (
        "Iki couldn't prepare its database connection check, so it hasn't tested the connection."
    ),
    "start": (
        "Iki couldn't start its database connection check, so it hasn't tested the connection."
    ),
    "run": (
        "Iki's database connection check stopped before it finished, so the connection "
        "isn't confirmed."
    ),
    "cleanup": (
        "Iki reached the database, but couldn't remove its connection check from the cluster."
    ),
    "code": (
        "The database connection check failed for a reason Iki doesn't recognize "
        "(PostgreSQL error {code})."
    ),
    "unexpected": ("The database connection check failed for a reason Iki doesn't recognize."),
    "also": ("Iki also couldn't remove its connection check from the cluster."),
}

UPGRADE_CHECK_MESSAGES = {
    "timeout": (
        "Iki can't reach the database at {host}:{port} from inside the cluster: there was no "
        "answer. Check that routes and firewalls allow connections from this machine. If the "
        "database has a new address, run install.py change-settings with it first."
    ),
    "chain": (
        "The database's certificate isn't signed by the CA Iki has. Check that the server sends "
        "any intermediate certificates. If its CA has changed, run install.py change-settings "
        "with the new one first."
    ),
    "auth": (
        "The database refused the role {role}. Check that pg_hba.conf lets it connect to "
        "{database} from this machine. If its password has changed, run install.py "
        "change-settings with the new one first."
    ),
}

CHECK_RELEASE = "iki-db-check"
CHECK_LABEL = "installer.ikisci.org/job"


def database_check_pod(template: dict[str, Any]) -> dict[str, Any]:
    """Keep the web pod's policy selectors, image, runtime Secret reference and CA.
    It needs neither the release's service account nor any other credentials.
    """
    spec = template["spec"]
    web = next(c for c in spec["containers"] if c["name"] == "web")
    container = {k: web[k] for k in ("name", "image", "imagePullPolicy", "securityContext")}
    container.update(
        command=["sleep", "1000"],
        env=[e for e in web["env"] if e["name"] in {"IKI_DATABASE_URL", "IKI_DB_SSLROOTCERT"}],
        volumeMounts=[v for v in web["volumeMounts"] if v["name"] == "db-ca"],
    )
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": CHECK_RELEASE,
            "namespace": NAMESPACE,
            "labels": template["metadata"]["labels"] | {CHECK_LABEL: CHECK_RELEASE},
        },
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "activeDeadlineSeconds": 1000,
            "terminationGracePeriodSeconds": 2,
            "securityContext": spec["securityContext"],
            "containers": [container],
            "volumes": [v for v in spec["volumes"] if v["name"] == "db-ca"],
        },
    }


#: The option each of Iki's connections came from.
URI_OPTIONS = {
    "app": "--database-app-uri-file",
    "migrator": "--database-migrator-uri-file",
    "preflight": "--database-preflight-uri-file",
}


def database_check_error(result: str, uris: dict[str, DatabaseURI], *, upgrade: bool) -> str:
    """The probe's token in words. It names the connection it's about, unless that's the
    app role's: ``migrator auth``."""
    what, _, rest = result.partition(" ")
    if what not in uris or what == "app":
        what, rest = "app", result
    found = uris[what]
    kind, _, code = rest.partition(" ")
    if kind not in {
        "refused",
        "timeout",
        "dns",
        "chain",
        "dates",
        "name",
        "no_tls",
        "auth",
        "behind",
        "no_database",
        "replica",
        "version",
        "pooler",
        "unexpected",
    } or (kind == "version" and not code.isdigit()):
        return DATABASE_CHECK_MESSAGES["run"]
    if kind == "unexpected" and re.fullmatch("[A-Z0-9]{5}", code):
        kind = "code"
    message = DATABASE_CHECK_MESSAGES[kind]
    if upgrade:
        message = UPGRADE_CHECK_MESSAGES.get(kind, message)
    return message.format(
        host=found.host.rsplit(":", 1)[0],
        port=found.port,
        role=found.role,
        database=found.database,
        option=URI_OPTIONS[what],
        code=code,
    )


def idle_pod(
    spec: dict[str, Any],
    metadata: dict[str, Any],
    *,
    env: Sequence[dict[str, Any]] = (),
    drop: Sequence[str] = (),
    seconds: int = 12 * 3600,
) -> dict[str, Any]:
    """A pod for commands, from a web pod's build, environment and volumes: it idles until
    the installer is done with it. ``drop`` names volumes it goes without."""
    spec = copy.deepcopy(spec)
    spec.pop("initContainers", None)
    spec.pop("topologySpreadConstraints", None)
    spec |= {
        "restartPolicy": "Never",
        "terminationGracePeriodSeconds": 5,
        "activeDeadlineSeconds": seconds,
    }
    [container] = [c for c in spec["containers"] if c["name"] == "web"]
    for key in ("ports", "startupProbe", "livenessProbe", "readinessProbe", "lifecycle"):
        container.pop(key, None)
    container["command"], container["args"] = ["sleep"], [str(seconds)]
    spec["volumes"] = [v for v in spec.get("volumes", []) if v["name"] not in drop]
    container["volumeMounts"] = [
        m for m in container.get("volumeMounts", []) if m["name"] not in drop
    ]
    names = {e["name"] for e in env}
    container["env"] = [e for e in container.get("env", []) if e["name"] not in names]
    container["env"] += [e for e in env if e.get("value") != ""]
    spec["containers"] = [container]
    return {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": spec}


class ClusterTools:
    """kubectl and Helm for this machine's cluster, shared by the install and its backups."""

    paths: Paths
    run: Runner

    def kubectl(
        self, *args: str, stdin: bytes | None = None, timeout: float = 300, check: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        return self.run(
            str(self.paths.k3s),
            "kubectl",
            "--kubeconfig",
            str(self.paths.kubeconfig),
            *args,
            stdin=stdin,
            timeout=timeout,
            check=check,
        )

    def helm(
        self, *args: str, timeout: float = 600, check: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        home = self.paths.state_dir / "helm"
        return self.run(
            str(self.paths.tools / "helm"),
            "--kubeconfig",
            str(self.paths.kubeconfig),
            *args,
            timeout=timeout,
            check=check,
            env={
                "HELM_CACHE_HOME": str(home / "cache"),
                "HELM_CONFIG_HOME": str(home / "config"),
                "HELM_DATA_HOME": str(home / "data"),
            },
        )

    def dns_listener(self) -> str:
        """The pinned k3s CoreDNS metrics endpoint. Use the pod IP so a
        service cannot route the control and the check to different pods."""
        pods = self.get("pods", "-n", "kube-system", "-l", "k8s-app=kube-dns")
        for pod in (pods or {}).get("items", []):
            address = pod["status"].get("podIP")
            if address and pod["status"]["phase"] == "Running":
                socket.create_connection((address, 9153), timeout=2).close()
                return str(address)
        raise InstallError(DATABASE_CHECK_MESSAGES["run"])

    def remove_database_check(self) -> None:
        # The installer lock serializes attempts. Remove only our marked resources,
        # including any left by an interrupted attempt, and keep the policy until
        # the pod is gone.
        for kind in ("pod", "networkpolicy"):
            self.kubectl(
                "-n", NAMESPACE, "delete", kind, "--selector",
                f"{CHECK_LABEL}={CHECK_RELEASE},app.kubernetes.io/instance={CHECK_RELEASE}",
                "--ignore-not-found", "--wait", "--timeout=90s", timeout=100,
            )  # fmt: skip

    def check_database(
        self, chart: Path, path: Path, app: DatabaseURI, *, upgrade: bool, resumed: bool = False
    ) -> None:
        problem = self.probe(chart, path, {"app": app}, upgrade=upgrade)
        if not problem:
            return
        if upgrade:
            problem += " The database wasn't changed. Fix this and run the upgrade again."
        else:
            if not resumed:
                problem += " Nothing was installed in the database."
            problem += " Fix this and run the install again."
        raise InstallError(problem)

    def probe(
        self,
        chart: Path,
        path: Path,
        uris: dict[str, DatabaseURI],
        *,
        upgrade: bool = False,
        build: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        inspect: Callable[[], str] | None = None,
    ) -> str:
        """What stops Iki from using the database with these chart values, or nothing: from
        a short-lived pod, under the network policies the values give. ``build`` makes the
        pod from the web pod's template, and ``inspect`` looks further once it connects.
        Without ``uris``, the database isn't asked: ``inspect`` checks what changes."""

        # A separate release name isolates the rendered selectors from a running
        # installation. An upgrade must neither inherit nor extend its old policy.
        def render(file: str) -> bytes:
            return self.helm(
                "template", CHECK_RELEASE, str(chart), "--namespace", NAMESPACE,
                "--values", str(path), "--show-only", f"templates/{file}.yaml",
            ).stdout  # fmt: skip

        stage = "start"
        problem = ""
        # Without the database, the words name the check of the settings.
        words = DATABASE_CHECK_MESSAGES if uris else SETTINGS_CHECK_MESSAGES
        try:
            self.remove_database_check()
            stage = "chart"
            policies = render("networkpolicy")
            expected = self.kubectl(
                "-n", NAMESPACE, "create", "--dry-run=client", "-o", "name", "-f", "-",
                stdin=policies,
            ).stdout.splitlines()  # fmt: skip
            # label --local writes one document per object. Its YAML output
            # lacks separators, so a reader sees only the last policy.
            marked = self.kubectl(
                "label", "--local", "-f", "-", f"{CHECK_LABEL}={CHECK_RELEASE}", "-o", "json",
                stdin=policies,
            ).stdout  # fmt: skip
            web = self.kubectl(
                "create", "--dry-run=client", "-o", "json", "-f", "-",
                stdin=render("web-deployment"),
            ).stdout  # fmt: skip
            pod = (build or database_check_pod)(json.loads(web)["spec"]["template"])
            stage = "start"
            created = self.kubectl(
                "-n", NAMESPACE, "create", "-o", "name", "-f", "-", stdin=marked
            ).stdout.splitlines()
            if not expected or sorted(created) != sorted(expected):
                raise InstallError(DATABASE_CHECK_MESSAGES["start"])
            self.kubectl("create", "-f", "-", stdin=json.dumps(pod).encode())
            self.kubectl(
                "-n", NAMESPACE, "wait", "--for=condition=Ready", f"pod/{CHECK_RELEASE}",
                "--timeout=900s", timeout=960,
            )  # fmt: skip
            stage = "run"
            result = "ok"
            if uris:
                resolver = self.dns_listener()
                command = self.kubectl(
                    "-n", NAMESPACE, "exec", CHECK_RELEASE, "--", "python", "-IB", "-m",
                    "iki_server.database_check", resolver, timeout=100,
                )  # fmt: skip
                result = command.stdout.decode().strip()
                if result == "ok" and self.dns_listener() != resolver:
                    result = "run"
            if result != "ok":
                problem = database_check_error(result, uris, upgrade=upgrade)
            elif inspect is not None:
                problem = inspect()
        except (InstallError, ValueError, KeyError, StopIteration, TypeError, OSError):
            problem = words[stage]
        finally:
            try:
                self.remove_database_check()
            except InstallError:
                if problem:
                    problem += " " + words["also"]
                else:
                    problem = words["cleanup"]
        return problem

    def check_email(self, chart: Path, path: Path, settings: Settings, to: str) -> str:
        """Whether the mail server takes a test message with these chart values, from the
        check's pod under their network policies, or why not."""
        return self.probe(
            chart, path, {}, build=settings_check_pod,
            inspect=lambda: self.email_report(settings, to),
        )  # fmt: skip

    def email_report(self, settings: Settings, to: str) -> str:
        ran = self.kubectl(
            "exec", "-n", NAMESPACE, CHECK_RELEASE, "-c", "web", "--", "iki-server",
            "check_settings", "--email-to", to, "--operator", operator(), timeout=300,
            check=False,
        )  # fmt: skip
        try:
            lines = [line for line in ran.stdout.decode().splitlines() if line.startswith("{")]
            report = json.loads(lines[-1])
        except (IndexError, ValueError):
            return "The check of the email settings stopped before it finished."
        return " ".join(email_problems(report, settings, to))

    def release_values(
        self, state: State, release: preflight.Release, key_versions: dict[str, str]
    ) -> dict[str, Any]:
        """The chart values the installer gives this release with the state's settings."""
        # The installer makes this Secret exactly when Iki's pods trust a CA of its own.
        file_ca = self.get("secret", "-n", NAMESPACE, state.secret_name("iki-files-ca"))
        settings = Settings(**state.settings)
        email_ca = bool(settings.email_server) and (
            self.get("secret", "-n", NAMESPACE, state.secret_name(EMAIL_CA)) is not None
        )
        return iki_values(
            settings,
            release,
            file_ca is not None,
            key_versions,
            database_ports(state),
            state.secret_name,
            email_ca,
            *self.worker_secrets(state),
        )

    def public_roots(self) -> bytes:
        """The public CAs this machine trusts, for the backend worker's bundle."""
        path = self.paths.root / PUBLIC_ROOTS
        try:
            return path.read_bytes()
        except OSError as error:
            raise InstallError(
                f"Iki's worker needs this machine's public CAs, and {path} can't be read: "
                "install Ubuntu's ca-certificates package."
            ) from error

    def worker_secrets(self, state: State) -> tuple[bool, bool]:
        """Whether the backend worker's token and its CA bundle have their Secrets: the
        worker runs once the installer has made its token (ADR 0402)."""
        if self.get("secret", "-n", NAMESPACE, WORKER_TOKEN) is None:
            return False, False
        return True, self.get("secret", "-n", NAMESPACE, state.secret_name(WORKER_CA)) is not None

    def deployed_revision(self, expected: dict[str, Any], before: str) -> int:
        """Iki's Helm revision, deployed as the installer last left it. ``before`` says what
        to investigate for: ``upgrading``."""
        found = self.helm("status", RELEASE, "-n", NAMESPACE, "-o", "json", check=False)
        if found.returncode != 0:
            raise InstallError(f"Iki's Helm release is missing. Investigate before {before}.")
        status = json.loads(found.stdout)
        if status["info"]["status"] != "deployed":
            raise InstallError(
                f"Iki's Helm release is {status['info']['status']}, not deployed. Investigate "
                f"before {before}: helm history shows what happened."
            )
        current = json.loads(
            self.helm("get", "values", RELEASE, "-n", NAMESPACE, "-o", "json").stdout
        )
        migrate = current.get("migrate", {})
        migrate.pop("preflightSecret", None)
        migrate.get("recovery", {}).pop("evidenceSecret", None)
        if canonical(current) != canonical(expected):
            raise InstallError(
                f"Iki's Helm release was changed outside the installer. Investigate before "
                f"{before}: helm get values iki -n iki shows its settings."
            )
        return int(status["version"])

    def apply(self, *objects: dict[str, Any]) -> None:
        document = {"apiVersion": "v1", "kind": "List", "items": list(objects)}
        self.kubectl(
            "apply",
            # A newly booted cluster can take longer to serve its OpenAPI schema.
            "--request-timeout=120s",
            "--server-side",
            "--force-conflicts",
            "--field-manager=iki-installer",
            "-f",
            "-",
            stdin=json.dumps(document).encode(),
        )

    def get(self, *args: str) -> dict[str, Any] | None:
        result = self.kubectl("get", *args, "-o", "json", check=False)
        if result.returncode != 0:
            return None
        return dict(json.loads(result.stdout))

    def wait_until(
        self, what: str, predicate: Callable[[], bool], timeout: float, interval: float = 5
    ) -> None:
        deadline = time.monotonic() + timeout
        while True:
            with contextlib.suppress(InstallError):
                if predicate():
                    return
            if time.monotonic() > deadline:
                raise InstallError(f"Timed out waiting for {what}.")
            time.sleep(interval)


@dataclass
class Step:
    key: str
    title: str
    action: Callable[[], dict[str, Any] | None]


class Installer(ClusterTools):
    def __init__(
        self,
        args: argparse.Namespace,
        *,
        package: Path,
        paths: Paths | None = None,
        runner: Runner = run_command,
        out: IO[str] = sys.stdout,
    ) -> None:
        self.args = args
        self.package = package
        self.paths = paths or Paths()
        self.run = runner
        self.out = out
        self.settings = Settings.from_args(args)
        self.release, self.dependencies = preflight.read_package(package)
        self.manifest = json.loads((package / preflight.RELEASE_MANIFEST).read_bytes())
        self.arch = preflight.ARCHITECTURES.get(platform.machine())
        self.plan = preflight.build_plan(args, self.release, self.dependencies, self.arch)
        self._state: State | None = None
        self._provider_ca: bytes | None = None
        self._link: str | None = None

    @property
    def architecture(self) -> str:
        if self.arch is None:
            raise InstallError("Use an amd64 or arm64 machine.")
        return self.arch

    @property
    def state(self) -> State:
        if self._state is None:
            raise InstallError("The installation record is missing.")
        return self._state

    # -- helpers --

    def say(self, message: str) -> None:
        print(message, file=self.out, flush=True)

    @property
    def data(self) -> Path:
        return self.paths.data(self.settings)

    def owned_file(self, path: Path, payload: bytes, mode: int = 0o644) -> None:
        """Write a file the installer owns, refusing one changed by anyone else."""
        key = str(path)
        if path.exists():
            current = sha256_file(path)
            if current not in {self.state.files.get(key), sha256_bytes(payload)}:
                raise InstallError(
                    f"{path} was changed outside the installer. Restore it or investigate "
                    "before running the installer again."
                )
        self.state.files[key] = sha256_bytes(payload)
        self.save()
        write_private(path, payload, mode)

    def save(self) -> None:
        self.state.save(self.paths.state)

    def fetch(self, url: str, digest: str) -> Path:
        """Download a pinned file once, keeping it only if its SHA-256 matches."""
        return fetch_pinned(self.paths, url, digest)

    # -- the command --

    def steps(self) -> list[Step]:
        steps = [
            Step("machine", "Reserve the machine and data directory", self.reserve),
            Step("firewall", "Keep the cluster's internal ports off the network", self.firewall),
            Step("k3s", f"Install k3s {self.dependencies['k3s']['version']}", self.install_k3s),
        ]
        if self.settings.loopback:
            steps.append(Step("loopback", "Listen on this machine only", self.listen_locally))
        steps += [
            Step("helm", f"Install Helm {self.dependencies['helm']['version']}", self.install_helm),
            Step("namespace", "Prepare Iki's namespace and keys", self.prepare_namespace),
        ]
        if self.settings.tls == "acme":
            steps.append(Step("certificates", "Install cert-manager", self.install_cert_manager))
        if not self.settings.loopback:
            steps.append(Step("tls", "Install the TLS configuration", self.install_tls))
        if self.settings.database == "bundled":
            steps.append(Step("database", "Start PostgreSQL", self.install_database))
        else:
            steps.append(Step("database", "Connect the external database", self.external_database))
        if self.settings.object_store == "bundled":
            steps.append(Step("objects", "Start the S3 object store", self.install_objects))
        else:
            steps.append(Step("objects", "Connect the external bucket", self.external_objects))
        if self.settings.email_server:
            steps.append(
                Step("email", "Connect the mail server and send a test message", self.email)
            )
        steps += [
            Step("iki", f"Install Iki {self.release['tag']}", self.install_iki),
            Step("bucket", "Configure the bucket for Iki", self.configure_bucket),
            Step("readiness", "Check that Iki is ready", self.check_readiness),
            Step("worker", "Start the worker that runs actions", self.start_worker),
            Step("bootstrap", "Stage the first administrator", self.bootstrap),
        ]
        if getattr(self.args, "samples", False):
            steps.append(Step("samples", "Load the sample data", self.load_samples))
        if self.args.backup_target:
            steps.append(
                Step("backups", "Back up Iki and run the restore test", self.configure_backups)
            )
        return steps

    def install(self) -> int:
        if os.geteuid() != 0 and self.paths.root == Path("/"):
            raise InstallError("Run the install as root, for example with sudo.")
        with exclusive(self.paths.lock):
            return self._install()

    def _install(self) -> int:
        state = State.load(self.paths.state)
        self._state = state
        if state is not None and state.completed_at:
            # The operator can discard the bootstrap file once setup is complete.
            self.settings = replace(
                self.settings,
                identity_provider_port=state.settings.get("identity_provider_port", 443),
            )
        else:
            self.check_inputs()
        settings = self.settings.record()
        fingerprint = sha256_bytes(canonical({"settings": settings, "release": self.release}))
        if state is not None and state.fingerprint != fingerprint:
            previous = settings | {"database_networks": state.settings.get("database_networks")}
            if not (
                self.settings.database == "external"
                and not state.completed_at
                and ("database" not in state.steps or state.steps["database"].get("pending"))
                and state.fingerprint
                == sha256_bytes(canonical({"settings": previous, "release": self.release}))
            ):
                state.refuse_changed_plan()
        if state is not None and state.completed_at:
            if self.args.backup_target:
                from . import backup

                chosen = asdict(backup.Configuration.from_args(self.args))
                if (state.backup or {}).get("configuration") != chosen:
                    raise InstallError(
                        "Iki is installed. Configure or change its backups with "
                        "install.py backup configure (docs/installer.md)."
                    )
            self.say(
                f"Iki installation {state.installation_id} is complete. "
                f"Receipt: {(state.receipt or {}).get('path')}"
            )
            return 0
        # The plan, as the record and the receipt keep it, has the zone the file chose.
        zone, source = self.time_zone_choice()
        self.plan["time_zone"] = {"zone": zone, "source": source}
        proof = self.release_proof()
        resuming = state is not None
        checks = self.machine_checks(resuming=resuming)
        if state is None:
            state = State(
                installation_id=str(uuid.uuid4()),
                created_at=stamp(),
                fingerprint=fingerprint,
                settings=settings,
                plan=self.plan,
            )
            self._state = state
            state.event("started", operator=operator(), checks=checks)
            self.save()
        else:
            if self.settings.database == "external":
                self.retry_database(state, settings, fingerprint)
            state.event("resumed", operator=operator(), checks=checks)
            self.save()
        # The release's signed manifest and bundle, kept from the moment the machine first
        # runs it.
        keep_release_proof(self.paths, self.release["tag"], proof)
        self.say(
            f"{'Resuming' if resuming else 'Installing'} Iki {self.release['tag']} at "
            f"{self.settings.origin} (installation {state.installation_id})"
        )
        self.say(
            preflight.scan_summary(self.settings.scan_max_bytes, self.settings.scan_oversize_policy)
        )
        if "bootstrap" not in state.steps:
            self.say(preflight.time_zone_line(zone, source))
        steps = self.steps()
        for number, step in enumerate(steps, 1):
            label = f"[{number:>2}/{len(steps)}] {step.title}"
            if step.key in state.steps:
                self.say(f"{label}: already done")
                continue
            self.say(f"{label} ...")
            started = time.monotonic()
            detail = step.action() or {}
            state.steps[step.key] = {"completed_at": stamp(), **detail}
            self.save()
            self.say(f"{label}: done in {int(time.monotonic() - started)} s")
        receipt = self.write_receipt(checks)
        self.say(f"Iki is ready at {self.settings.origin}")
        self.say(f"Install receipt: {receipt['path']} (SHA-256 {receipt['sha256']})")
        self.say(self.next_steps())
        return 0

    def check_inputs(self) -> None:
        """Read every private input before changing anything, so a typo fails early."""
        config = self.bootstrap_config()
        if self.settings.access == "personal":
            if config.get("profile") != "personal":
                raise InstallError('Personal access needs a bootstrap config with "profile".')
            staged = "bootstrap" in (self._state.steps if self._state else {})
            if self.args.invitation_out:
                check_link_file(self.args.invitation_out, self.paths, staged=staged)
            elif not staged and not self.out.isatty():
                raise InstallError(
                    "The owner's enrolment link is printed only to a terminal. When the output "
                    "goes elsewhere, name a new private file for it with --invitation-out."
                )
            if self.args.samples is None:
                self.args.samples = "samples" not in (
                    self._state.steps if self._state else {}
                ) and ask_samples(self.out)
        elif config.get("protocol") not in {"oidc", "saml"}:
            raise InstallError('Organization access needs "protocol": "oidc" or "saml".')
        else:
            if self.args.identity_provider_ca_file:
                self._provider_ca = read_public_file(
                    self.args.identity_provider_ca_file, "identity provider CA"
                )
            port = check_identity_provider(
                config, self.settings.identity_provider_networks, self._provider_ca
            )
            self.settings = replace(self.settings, identity_provider_port=port)
        if self.settings.tls == "provided":
            read_public_file(self.args.certificate, "certificate")
            read_secret_file(self.args.private_key, "private key")
        if self.settings.database == "external":
            self.external_uris()
            read_public_file(self.args.database_ca_file, "database CA")
        if self.settings.object_store == "external":
            self.object_credentials()
            if self.args.object_ca_file:
                read_public_file(self.args.object_ca_file, "object store CA")
        if self.args.registry_ca:
            read_public_file(self.args.registry_ca, "registry CA")

    def load_samples(self) -> dict[str, Any]:
        """The sample data, in a project and registry of its own (``iki-server load_samples``,
        which the dev cluster runs too). Loading it again changes nothing."""
        lines = (
            self.exec_web("load_samples", "--operator", operator(), "--json", timeout=1800)
            .decode()
            .strip()
        )
        try:
            loaded = json.loads(lines.splitlines()[-1])
        except (ValueError, IndexError):
            raise InstallError("Iki did not report the sample data it loaded.") from None
        project = loaded.get("project", "")
        if loaded.get("archived"):
            self.say(f"  The sample data is already loaded, in {project}, which is archived.")
        elif loaded.get("created"):
            self.say(
                f"  Loaded the sample data into the project {project}, in the registry "
                f"{loaded.get('registry', project)}."
            )
        else:
            self.say(f"  The sample data is already loaded, in the project {project}.")
        if not loaded.get("complete", True) and not loaded.get("archived"):
            self.say("  Its notebook entries are added when the owner first signs in.")
        return {
            key: loaded[key]
            for key in ("sample", "project_id", "registry_id", "created", "archived", "complete")
            if key in loaded
        }

    def bootstrap_config(self) -> dict[str, Any]:
        payload = read_secret_file(self.args.bootstrap_config, "bootstrap configuration")
        try:
            config = json.loads(payload)
        except ValueError:
            raise InstallError("The bootstrap configuration must be a JSON object.") from None
        if not isinstance(config, dict) or not all(isinstance(v, str) for v in config.values()):
            raise InstallError("The bootstrap configuration must be a JSON object of strings.")
        # The file's time zone, or else this machine's (time_zone_choice says which).
        config.setdefault("time_zone", preflight.host_time_zone()[0])
        return config

    def time_zone_choice(self) -> tuple[str, str]:
        """The zone new projects start in, and where it comes from: the bootstrap file's
        time_zone, or this machine's."""
        payload = read_secret_file(self.args.bootstrap_config, "bootstrap configuration")
        zone = json.loads(payload).get("time_zone")
        return (zone, "bootstrap_file") if zone else preflight.host_time_zone()

    def object_credentials(self) -> dict[str, str]:
        return read_object_credentials(self.args.object_credentials_file)

    def machine_checks(self, *, resuming: bool) -> list[dict[str, Any]]:
        """The read-only preflight. A resumed install rechecks what its own services
        don't change: the platform, DNS and the certificate."""
        k3s = self.dependencies["k3s"]
        checks = preflight.inspect_host(self.args, self.arch, k3s, now().date())
        if resuming:
            checks = [
                check
                for check in checks
                if check.id in {"platform", "dns", "tls", "automatic_updates"}
            ]
        failed = [check for check in checks if not check.passed]
        for check in checks:
            self.say(f"{'PASS' if check.passed else 'FAIL'} {check.id}: {check.detail}")
        if failed:
            raise InstallError("Preflight failed. Resolve the failed checks and run it again.")
        return [asdict(check) for check in checks]

    # -- steps --

    def reserve(self) -> dict[str, Any]:
        foreign = [
            path
            for path in (self.paths.k3s, self.paths.k3s_unit, self.paths.firewall_unit)
            if path.exists() and str(path) not in self.state.files
        ]
        if (self.paths.k3s_etc / "config.yaml").exists() and str(
            self.paths.k3s_etc / "config.yaml"
        ) not in self.state.files:
            foreign.append(self.paths.k3s_etc / "config.yaml")
        if foreign:
            raise InstallError(
                "This machine already has k3s or an Iki firewall that this installer did not "
                f"install ({', '.join(map(str, foreign))}). Use a fresh machine."
            )
        data = self.data
        if data.exists() and any(data.iterdir()):
            marker = data / ".iki-installation"
            if not marker.exists() or marker.read_text().strip() != self.state.installation_id:
                raise InstallError(
                    f"{data} already holds data from something else. Choose an empty directory."
                )
        data.mkdir(parents=True, exist_ok=True, mode=0o700)
        data.chmod(0o700)
        write_private(data / ".iki-installation", f"{self.state.installation_id}\n".encode())
        for name, uid in (("postgresql", POSTGRES_UID), ("objects", SEAWEEDFS_UID)):
            directory = data / name
            directory.mkdir(exist_ok=True, mode=0o700)
            if self.paths.root == Path("/"):
                os.chown(directory, uid, uid)
        (data / "k3s").mkdir(exist_ok=True, mode=0o700)
        return {"data_directory": str(data)}

    def firewall(self) -> dict[str, Any]:
        rules = self.settings.firewall.encode()
        with systemd.changes(self.paths, self.run, self.out) as control:
            self.owned_file(self.paths.firewall, rules, 0o600)
            self.owned_file(self.paths.firewall_unit, FIREWALL_UNIT.encode())
            if self.settings.managed_guest:
                self.owned_file(self.paths.host_guard, HOST_GUARD.encode(), 0o700)
                self.owned_file(self.paths.host_guard_unit, HOST_GUARD_UNIT.encode())
            control("daemon-reload")
            control("enable", "--now", "iki-firewall.service")
            control("restart", "iki-firewall.service")
            detail = {"rules_sha256": sha256_bytes(rules), "automatic_updates": control.receipt}
            if self.settings.managed_guest:
                # Before k3s starts: its pods never run without the laptop's addresses blocked.
                control("enable", "--now", "iki-host-guard.service")
                control("restart", "iki-host-guard.service")
                detail["host_guard_sha256"] = sha256_bytes(HOST_GUARD.encode())
        return detail

    def install_k3s(self) -> dict[str, Any]:
        k3s = self.dependencies["k3s"]
        binary = k3s["binaries"][self.architecture]
        images = k3s["images"][self.architecture]
        downloaded = self.fetch(binary["url"], binary["sha256"])
        archive = self.fetch(images["url"], images["sha256"])
        images_dir = self.data / "k3s" / "agent" / "images"
        images_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = images["url"].rsplit("/", 1)[1]
        if not (images_dir / name).exists() or sha256_file(images_dir / name) != images["sha256"]:
            shutil.copyfile(archive, images_dir / f".{name}.tmp")
            (images_dir / f".{name}.tmp").replace(images_dir / name)
        manifests = self.data / "k3s" / "server" / "manifests"
        manifests.mkdir(parents=True, exist_ok=True, mode=0o700)
        traefik = json.dumps(traefik_config(self.settings)).encode()
        self.owned_file(manifests / "iki-traefik.yaml", traefik)
        if not self.settings.loopback:
            override = json.dumps(coredns_override(self.settings)).encode()
            self.owned_file(manifests / "iki-coredns.yaml", override)
        config = k3s_config(self.settings)
        self.paths.k3s_etc.mkdir(parents=True, exist_ok=True, mode=0o755)
        if self.settings.registry_mirrors:
            ca = None
            if self.args.registry_ca:
                ca = self.paths.iki_etc / "registry-ca.pem"
                self.owned_file(ca, read_public_file(self.args.registry_ca, "registry CA"))
            payload = json.dumps(registries(self.settings, ca), indent=2).encode()
            self.owned_file(self.paths.k3s_etc / "registries.yaml", payload, 0o600)
        self.owned_file(
            self.paths.k3s_etc / "config.yaml", json.dumps(config, indent=2).encode(), 0o600
        )
        payload = downloaded.read_bytes()
        with systemd.changes(self.paths, self.run, self.out) as control:
            self.owned_file(self.paths.k3s, payload, 0o755)
            self.owned_file(self.paths.k3s_unit, K3S_UNIT.encode())
            control("daemon-reload")
            control("enable", "--now", "k3s.service", timeout=900)

        def node_ready() -> bool:
            node = self.get("node", NODE)
            conditions = (node or {}).get("status", {}).get("conditions", [])
            return any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)

        self.wait_until("the k3s node", node_ready, timeout=1200)
        self.wait_until(
            "Traefik",
            lambda: (
                self.kubectl(
                    "-n", "kube-system", "rollout", "status", "deploy/traefik", "--timeout=60s"
                ).returncode
                == 0
            ),
            timeout=1800,
        )
        self.kubectl(
            "-n",
            "kube-system",
            "rollout",
            "status",
            "deploy/coredns",
            "--timeout=600s",
            timeout=660,
        )
        return {
            "version": k3s["version"],
            "binary_sha256": binary["sha256"],
            "images_sha256": images["sha256"],
            "unit_sha256": sha256_bytes(K3S_UNIT.encode()),
            "automatic_updates": control.receipt,
        }

    def listen_locally(self) -> dict[str, Any]:
        """Iki's port and its files' on the loopback addresses alone: other machines have
        nothing to connect to. From another computer, the owner uses an SSH tunnel."""
        units = loopback_units(self.settings, ipv6=Path("/proc/net/if_inet6").exists())
        with systemd.changes(self.paths, self.run, self.out) as control:
            for name, text in units.items():
                self.owned_file(self.paths.units / name, text.encode())
            control("daemon-reload")
            sockets = [name for name in units if name.endswith(".socket")]
            control("enable", "--now", *sockets)
        return {
            "origin": self.settings.origin,
            "files": f"http://localhost:{self.settings.files_port}",
            "automatic_updates": control.receipt,
            "units": {name: sha256_bytes(text.encode()) for name, text in sorted(units.items())},
        }

    def install_helm(self) -> dict[str, Any]:
        helm = self.dependencies["helm"]
        pin = helm["archives"][self.architecture]
        archive = self.fetch(pin["url"], pin["sha256"])
        member = f"linux-{self.architecture}/helm"
        with tarfile.open(archive) as tar:
            extracted = tar.extractfile(member)
            if extracted is None:
                raise InstallError("The Helm archive has no helm binary.")
            payload = extracted.read()
        write_private(self.paths.tools / "helm", payload, 0o700)
        return {"version": helm["version"], "archive_sha256": pin["sha256"]}

    def prepare_namespace(self) -> dict[str, Any]:
        existing = self.get("namespace", NAMESPACE)
        if existing is not None:
            labels = existing["metadata"].get("labels", {})
            if labels.get(INSTALLATION_LABEL) != self.state.installation_id:
                raise InstallError("The iki namespace belongs to another installation.")
        self.apply(namespace(self.state.installation_id), storage_class())
        if self._provider_ca:
            payload = secret(IDENTITY_PROVIDER_CA, {"ca.crt": self._provider_ca})
            self.kubectl("apply", "-f", "-", stdin=json.dumps(payload).encode())
        generated = {
            "iki-secret-key": {"secret-key": token(48)},
            # Fernet: URL-safe base64 of 32 random bytes.
            "iki-encryption-keys": {"keys": urlsafe_b64encode(secrets.token_bytes(32))},
            # Bundle signing (ADR 0096): an Ed25519 seed in unpadded base64url.
            "iki-bundle-key": {"key": urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=")},
        }
        created = []
        for name, data in generated.items():
            if self.get("secret", "-n", NAMESPACE, name) is None:
                self.kubectl("create", "-f", "-", stdin=json.dumps(secret(name, data)).encode())
                created.append(name)
        return {"generated_secrets": sorted(generated), "created": created}

    def install_cert_manager(self) -> dict[str, Any]:
        pins = self.dependencies["cert_manager"]
        chart, chart_digest = pins["chart"].split("@", 1)
        reference, version = chart.rsplit(":", 1)
        values: dict[str, Any] = {"crds": {"enabled": True}}
        keys = {
            "controller": None,
            "webhook": "webhook",
            "cainjector": "cainjector",
            "acmesolver": "acmesolver",
            "startupapicheck": "startupapicheck",
        }
        for image_key, section in keys.items():
            repository, digest = image_parts(pins["images"][image_key])
            target = values if section is None else values.setdefault(section, {})
            target["image"] = {"repository": repository, "digest": digest}
        self.helm_install("cert-manager", "cert-manager", reference, version, chart_digest, values)
        self.apply(cluster_issuer(self.settings))
        return {"version": pins["version"], "chart": pins["chart"]}

    def helm_install(
        self,
        release: str,
        namespace_name: str,
        reference: str,
        version: str,
        digest: str,
        values: dict[str, Any],
    ) -> None:
        path = self.paths.state_dir / f"{release}-values.json"
        write_private(path, json.dumps(values, indent=2).encode())
        self.helm(
            "upgrade",
            "--install",
            release,
            f"{reference}@{digest}" if digest else reference,
            *(["--version", version] if version else []),
            "--namespace",
            namespace_name,
            "--create-namespace",
            "--values",
            str(path),
            "--wait",
            "--timeout",
            "20m",
            timeout=1500,
        )

    def install_tls(self) -> dict[str, Any]:
        if self.settings.tls == "acme":
            return {"mode": "acme", "issuer": ISSUER, "server": self.settings.acme_server}
        certificate = read_public_file(self.args.certificate, "certificate")
        key = read_secret_file(self.args.private_key, "private key")
        self.kubectl(
            "apply",
            "-f",
            "-",
            stdin=json.dumps(
                secret(TLS_SECRET, {"tls.crt": certificate, "tls.key": key}, "kubernetes.io/tls")
            ).encode(),
        )
        detail: dict[str, Any] = {
            "mode": "provided",
            "certificate_sha256": sha256_bytes(certificate),
        }
        ca = self.trusted_ca()
        if ca is not None:
            detail["ca_sha256"] = sha256_bytes(ca)
        if self.args.ca_file:
            # Upgrades check Iki's certificate against the same CA, as this install does.
            ca_file = read_public_file(self.args.ca_file, "CA")
            self.owned_file(self.paths.iki_etc / "ca.pem", ca_file)
        return detail

    def trusted_ca(self) -> bytes | None:
        """The CA bundle Iki's pods trust for its object storage, if not the public CAs."""
        if self.settings.object_store == "bundled":
            if self.settings.tls == "provided" and self.args.ca_file:
                return read_public_file(self.args.ca_file, "CA")
            return None
        if self.args.object_ca_file:
            return read_public_file(self.args.object_ca_file, "object store CA")
        return None

    def install_database(self) -> dict[str, Any]:
        pins = self.dependencies["cloudnative_pg"]
        memory = machine_database_memory()
        self.install_database_operator()
        if self.get("secret", "-n", NAMESPACE, "iki-db-runtime") is None:
            password = token(32).decode()
            role = secret(
                "iki-db-runtime-role",
                {"username": b"iki_app", "password": password.encode()},
                "kubernetes.io/basic-auth",
            )
            role["metadata"]["labels"] = {"cnpg.io/reload": "true"}
            uri = f"postgresql://iki_app:{password}@{DATABASE_CLUSTER}-rw.{NAMESPACE}:5432/iki"
            self.kubectl("apply", "-f", "-", stdin=json.dumps(role).encode())
            runtime = secret("iki-db-runtime", {"uri": uri.encode()})
            self.kubectl("create", "-f", "-", stdin=json.dumps(runtime).encode())
        self.preflight_role_secrets()
        capacity = self.capacity()
        self.apply(
            local_volume(
                "iki-postgresql",
                self.data / "postgresql",
                capacity,
                f"{DATABASE_CLUSTER}-1",
            ),
            database_policy(),
        )
        spec = database_settings(memory)
        self.apply(database_cluster(pins["postgresql_image"], capacity, spec, preflight_role=True))
        self.wait_for_database(spec)
        for name in ("iki-db-app", "iki-db-ca"):
            self.wait_until(f"the {name} Secret", self.has_secret(name), timeout=300)
        self.read_only_preflight_role()
        self.say(f"  {memory.describe()} (ADR 0360).")
        return {
            "operator": pins["version"],
            "postgresql": pins["postgresql_version"],
            "image": pins["postgresql_image"],
            "volume": str(self.data / "postgresql"),
            "settings": spec,
        }

    def configure_database(self, settings: dict[str, Any]) -> None:
        """Give the running database these resources and parameters. CloudNativePG reloads
        PostgreSQL for a parameter that needs no restart, and restarts it once for a new
        limit or a parameter that does, with both together, so PostgreSQL never runs with
        buffers sized for a larger pod."""
        cluster = self.get("cluster.postgresql.cnpg.io", "-n", NAMESPACE, DATABASE_CLUSTER)
        if cluster is None:
            raise InstallError("Iki's PostgreSQL cluster is missing. Investigate.")
        spec = cluster["spec"]
        roles = spec.get("managed", {}).get("roles", [])
        self.apply(
            database_cluster(
                spec["imageName"], spec["storage"]["size"], settings,
                preflight_role=any(role["name"] == PREFLIGHT_ROLE for role in roles),
            )
        )  # fmt: skip
        self.wait_for_database(settings)

    def wait_for_database(self, settings: dict[str, Any]) -> None:
        """Until the primary runs with these settings: its pod's limit, and each parameter
        in effect, with none waiting for a restart."""
        limit = settings["resources"]["limits"]["memory"]
        wanted = settings["parameters"]
        if not all(re.fullmatch(r"[a-z_]+", name) for name in wanted):
            raise InstallError("A PostgreSQL parameter's name isn't one the installer sets.")
        names = ", ".join(f"'{name}'" for name in wanted)
        # The installer's own parameter names, checked above, not input.
        query = (
            "SELECT name || ' ' || pending_restart::text || ' ' || current_setting(name) "  # noqa: S608
            f"FROM pg_settings WHERE name IN ({names}) ORDER BY name"
        )

        def running() -> bool:
            cluster = self.get("cluster.postgresql.cnpg.io", "-n", NAMESPACE, DATABASE_CLUSTER)
            status = (cluster or {}).get("status", {})
            if (
                status.get("phase") != "Cluster in healthy state"
                or status.get("readyInstances") != 1
            ):
                return False
            pods = self.get(
                "pods", "-n", NAMESPACE,
                "-l", f"cnpg.io/cluster={DATABASE_CLUSTER},cnpg.io/instanceRole=primary",
            ) or {"items": []}  # fmt: skip
            limits = [
                c.get("resources", {}).get("limits", {}).get("memory")
                for pod in pods["items"]
                if not pod["metadata"].get("deletionTimestamp")
                for c in pod["spec"]["containers"]
                if c["name"] == "postgres"
            ]
            if len(limits) != 1 or not limits[0] or quantity(limits[0]) != quantity(limit):
                return False
            found: dict[str, tuple[str, str]] = {}
            for line in self.database_sql(query).decode().splitlines():
                if line.strip():
                    name, pending, value = line.split(" ", 2)
                    found[name] = (pending, value)
            return found.keys() == wanted.keys() and all(
                pending == "false" and same_parameter(name, value, wanted[name])
                for name, (pending, value) in found.items()
            )

        self.wait_until("PostgreSQL with its settings", running, timeout=1800)

    def database_sql(self, sql: str) -> bytes:
        pod = self.kubectl(
            "-n", NAMESPACE, "get", "pods",
            "-l", f"cnpg.io/cluster={DATABASE_CLUSTER},cnpg.io/instanceRole=primary",
            "-o", "jsonpath={.items[0].metadata.name}",
        ).stdout.decode().strip()  # fmt: skip
        if not pod:
            raise InstallError("PostgreSQL's primary isn't running.")
        return self.kubectl(
            "exec", "-n", NAMESPACE, pod, "-c", "postgres", "--",
            "psql", "-qtAX", "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c", sql,
        ).stdout  # fmt: skip

    def external_uris(self) -> dict[str, str]:
        """The three roles' URIs: one database on one server, each its own role."""
        found = {
            what: read_secret_file(path, f"database {what} URI").decode(errors="replace").strip()
            for what, path in (
                ("app", self.args.database_app_uri_file),
                ("migrator", self.args.database_migrator_uri_file),
                ("preflight", self.args.database_preflight_uri_file),
            )
        }
        one_database(found)
        return found

    def install_database_operator(self) -> dict[str, Any]:
        """CloudNativePG: the bundled database's operator, and the restore test's for both."""
        pins = self.dependencies["cloudnative_pg"]
        chart, chart_digest = pins["chart"].split("@", 1)
        reference, version = chart.rsplit(":", 1)
        repository, digest = image_parts(pins["image"])
        tag = pins["image"].split("@", 1)[0].rsplit(":", 1)[1]
        values = {"image": {"repository": repository, "tag": f"{tag}@{digest}"}}
        self.helm_install("cnpg", "cnpg-system", reference, version, chart_digest, values)
        return {"operator": pins["version"]}

    def external_database_inputs(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Validate the complete set before replacing any of it."""
        uris = self.external_uris()
        ca = read_public_file(self.args.database_ca_file, "database CA")
        objects = [
            secret("iki-db-runtime", {"uri": uris["app"].encode()}),
            secret("iki-db-migrator", {"uri": uris["migrator"].encode()}),
            secret(PREFLIGHT_SECRET, {"uri": uris["preflight"].encode()}),
            secret("iki-db-ca", {"ca.crt": ca}),
        ]
        return objects, {
            "ca_sha256": sha256_bytes(ca),
            "networks": list(self.settings.database_networks),
            "ports": sorted({database_uri(uri, what).port for what, uri in uris.items()}),
        }

    def write_database_secrets(self, objects: list[dict[str, Any]]) -> None:
        for obj in objects:
            self.kubectl("apply", "-f", "-", stdin=json.dumps(obj).encode())

    def external_database(self) -> dict[str, Any]:
        objects, detail = self.external_database_inputs()
        self.write_database_secrets(objects)
        return detail | self.install_database_operator() | {"pending": True}

    def retry_database(self, state: State, settings: dict[str, Any], fingerprint: str) -> None:
        # A retry may repair the whole set until the first Iki Helm attempt.
        # Compare against the Secrets themselves, never store credential hashes.
        step = state.steps.get("database")
        if step is not None:
            objects, detail = self.external_database_inputs()
            if all(step.get(k) == v for k, v in detail.items()) and all(
                (self.get("secret", "-n", NAMESPACE, obj["metadata"]["name"]) or {}).get("data")
                == obj["data"]
                for obj in objects
            ):
                return
            if not step.get("pending"):
                state.refuse_changed_plan()
            self.write_database_secrets(objects)
            step.update(detail)
        elif state.fingerprint == fingerprint:
            return
        state.settings, state.plan, state.fingerprint = settings, self.plan, fingerprint
        state.event("database_settings_replaced")

    def preflight_role_secrets(self) -> None:
        """The read-only role's password, for CloudNativePG, and its connection, for the
        upgrade's preflight pod. Never in a command line: kubectl reads them on stdin."""
        if self.get("secret", "-n", NAMESPACE, PREFLIGHT_SECRET) is not None:
            return
        password = token(32).decode()
        role = secret(
            f"{DATABASE_CLUSTER}-preflight-role",
            {"username": PREFLIGHT_ROLE.encode(), "password": password.encode()},
            "kubernetes.io/basic-auth",
        )
        role["metadata"]["labels"] = {"cnpg.io/reload": "true"}
        self.kubectl("apply", "-f", "-", stdin=json.dumps(role).encode())
        uri = f"postgresql://{PREFLIGHT_ROLE}:{password}@{DATABASE_CLUSTER}-rw.{NAMESPACE}:5432/iki"
        connection = secret(PREFLIGHT_SECRET, {"uri": uri.encode()})
        self.kubectl("create", "-f", "-", stdin=json.dumps(connection).encode())

    def read_only_preflight_role(self) -> None:
        """Every transaction of the preflight role is read-only, whatever its client asks."""

        psql = self.database_sql

        # A fixed role name, not input: nothing here comes from outside the installer.
        exists = f"SELECT count(*) FROM pg_roles WHERE rolname = '{PREFLIGHT_ROLE}'"  # noqa: S608
        self.wait_until(
            f"the {PREFLIGHT_ROLE} role", lambda: psql(exists).strip() == b"1", timeout=300
        )
        psql(f"ALTER ROLE {PREFLIGHT_ROLE} SET default_transaction_read_only = on")

    def install_objects(self) -> dict[str, Any]:
        pins = self.dependencies["seaweedfs"]
        if self.get("secret", "-n", NAMESPACE, "iki-object-credentials") is None:
            access, secret_key = "iki" + token(17).decode(), token(40).decode()
            # Scoped to Iki's bucket alone.
            actions = [f"{action}:{BUCKET}" for action in ("Admin", "Read", "Write", "List")]
            config = {
                "identities": [
                    {
                        "name": "iki",
                        "credentials": [{"accessKey": access, "secretKey": secret_key}],
                        "actions": [*actions, f"Tagging:{BUCKET}"],
                    }
                ]
            }
            self.kubectl(
                "apply",
                "-f",
                "-",
                stdin=json.dumps(
                    secret(f"{OBJECTS}-s3", {"s3.json": json.dumps(config).encode()})
                ).encode(),
            )
            credentials = secret(
                "iki-object-credentials",
                {"access-key-id": access.encode(), "secret-access-key": secret_key.encode()},
            )
            self.kubectl("create", "-f", "-", stdin=json.dumps(credentials).encode())
        self.files_ca()
        capacity = self.capacity()
        issuer = ISSUER if self.settings.tls == "acme" else None
        self.apply(
            local_volume(OBJECTS, self.data / "objects", capacity, OBJECTS),
            *objects_manifests(
                self.settings, pins["image"], capacity, issuer, self.state.secret_name(TLS_SECRET)
            ),
        )
        self.kubectl(
            "-n", NAMESPACE, "rollout", "status", f"deploy/{OBJECTS}", "--timeout=900s", timeout=960
        )
        shell = (
            "exec", "-i", "-n", NAMESPACE, f"deploy/{OBJECTS}", "--",
            "weed", "shell", "-master=127.0.0.1:9333",
        )  # fmt: skip
        listed = self.kubectl(*shell, stdin=b"s3.bucket.list\n", timeout=120).stdout.decode()
        if not re.search(rf"(^|\s){BUCKET}(\s|$)", listed):
            self.kubectl(*shell, stdin=f"s3.bucket.create -name {BUCKET}\n".encode(), timeout=120)
        return {"version": pins["version"], "image": pins["image"], "bucket": BUCKET}

    def files_ca(self) -> None:
        ca = self.trusted_ca()
        if ca is not None:
            name = self.state.secret_name("iki-files-ca")
            payload = json.dumps(secret(name, {"ca.crt": ca})).encode()
            self.kubectl("apply", "-f", "-", stdin=payload)

    def external_objects(self) -> dict[str, Any]:
        credentials = self.object_credentials()
        payload = secret("iki-object-credentials", object_credentials_data(credentials))
        self.kubectl("apply", "-f", "-", stdin=json.dumps(payload).encode())
        self.files_ca()
        return {
            "bucket": self.settings.bucket,
            "endpoint": self.settings.object_endpoint,
            "region": self.settings.object_region,
        }

    def email(self) -> dict[str, Any]:
        """The mail server's Secrets, then a test message through them, before Iki uses them."""
        args = self.args
        payload, server = read_mail_server(args.email_url_file)
        self.kubectl(
            "apply", "-f", "-", stdin=json.dumps(secret(EMAIL_SECRET, {"url": payload})).encode()
        )
        detail: dict[str, Any] = {"server": server.public, "test_to": args.email_test_to}
        if server.scheme == "smtp":
            detail["unencrypted"] = (
                "Email goes to the relay unencrypted, inside the networks given for it."
            )
        if args.email_ca_file:
            ca = read_public_file(args.email_ca_file, "email CA")
            self.kubectl(
                "apply", "-f", "-", stdin=json.dumps(secret(EMAIL_CA, {"ca.crt": ca})).encode()
            )
            detail["ca_sha256"] = sha256_bytes(ca)
        else:
            self.kubectl("-n", NAMESPACE, "delete", "secret", EMAIL_CA, "--ignore-not-found")
        path = self.paths.state_dir / "email-check-values.json"
        write_private(path, json.dumps(self.iki_values(), indent=2).encode())
        problem = self.check_email(self.package / self.release["chart"], path, self.settings,
                                   args.email_test_to)  # fmt: skip
        path.unlink(missing_ok=True)
        if problem:
            raise InstallError(f"{problem} Fix this and run the install again.")
        return detail

    def has_secret(self, name: str) -> Callable[[], bool]:
        return lambda: self.get("secret", "-n", NAMESPACE, name) is not None

    def capacity(self) -> str:
        return capacity_of(self.data)

    def iki_values(self) -> dict[str, Any]:
        # After a change of settings, the CA's Secret has the change's name.
        email_ca = bool(self.settings.email_server) and (
            self.get("secret", "-n", NAMESPACE, self.state.secret_name(EMAIL_CA)) is not None
        )
        return iki_values(
            self.settings,
            self.release,
            self.trusted_ca() is not None,
            self.key_versions(),
            database_ports(self.state),
            self.state.secret_name,
            email_ca,
            *self.worker_secrets(self.state),
        )

    def key_versions(self) -> dict[str, str]:
        """The generated keys' fingerprints, which every recovery point is checked against."""
        found = {}
        for name in ("iki-secret-key", "iki-encryption-keys", "iki-bundle-key"):
            data = self.get("secret", "-n", NAMESPACE, name)
            if data is None:
                raise InstallError(f"The {name} Secret is missing.")
            found[name] = dict(data["data"])
        return secret_fingerprints(found)

    def release_proof(self) -> tuple[bytes, bytes]:
        """The package's signed release manifest and the Sigstore bundle that signs it."""
        found = preflight.read_release_proof(self.package)
        if found is None:
            raise InstallError(
                "This package's release manifest comes without the Sigstore bundle that signs "
                "it. Download and verify the installer archive again (docs/installer.md)."
            )
        return found

    def install_iki(self) -> dict[str, Any]:
        chart = self.package / self.release["chart"]
        if sha256_file(chart) != self.release["chart_sha256"]:
            raise InstallError("The packaged chart does not match the release. Verify the archive.")
        values = self.iki_values()
        path = self.paths.state_dir / "iki-values.json"
        write_private(path, json.dumps(values, indent=2, sort_keys=True).encode())
        status = self.release_status()
        hooks = True
        if status == "deployed":
            current = json.loads(
                self.helm("get", "values", RELEASE, "-n", NAMESPACE, "-o", "json").stdout
            )
            if canonical(current) != canonical(values):
                raise InstallError(
                    "The Iki release on this machine differs from this installation's plan."
                )
            return self.release_detail(values, resumed="deployed")
        if self.settings.database == "external":
            self.say("Checking that Iki can reach the database from inside the cluster…")
            runtime = self.get("secret", "-n", NAMESPACE, "iki-db-runtime")
            if runtime is None:
                raise InstallError("The iki-db-runtime Secret is missing. Check the installation.")
            app = database_uri(b64decode(runtime["data"]["uri"]).decode(), "database app URI")
            self.check_database(
                chart,
                path,
                app,
                upgrade=False,
                resumed=status is not None
                or any(e["event"] == "resumed" for e in self.state.events),
            )
            # Persist the boundary before Helm can run the migration, even if
            # the process is interrupted and Helm never records a release.
            if self.state.steps["database"].pop("pending", False):
                self.save()
        if status is not None:
            hooks = self.recover_release(status)
        self.helm(
            "install",
            RELEASE,
            str(chart),
            "--namespace",
            NAMESPACE,
            "--values",
            str(path),
            *([] if hooks else ["--no-hooks"]),
            "--wait",
            # The first migration and image pulls on a slow machine; an install that still
            # times out resumes from here.
            "--timeout",
            "60m",
            timeout=3700,
        )
        self.state.event("iki_release_deployed", hooks=hooks)
        self.save()
        return self.release_detail(values, resumed=None if status is None else status)

    def release_detail(self, values: dict[str, Any], resumed: str | None) -> dict[str, Any]:
        detail = {
            "tag": self.release["tag"],
            "chart_sha256": self.release["chart_sha256"],
            "server_image": self.release["server_image"],
            "worker_image": self.release["worker_image"],
            "values_sha256": sha256_bytes(canonical(values)),
            "manifest_sha256": sha256_file(self.package / preflight.RELEASE_MANIFEST),
            "manifest_proof_sha256": sha256_file(self.package / preflight.RELEASE_PROOF),
        }
        if resumed:
            detail["resumed_from"] = resumed
        return detail

    def release_status(self) -> str | None:
        result = self.helm("status", RELEASE, "-n", NAMESPACE, "-o", "json", check=False)
        if result.returncode != 0:
            return None
        return str(json.loads(result.stdout)["info"]["status"])

    def recover_release(self, status: str) -> bool:
        """Clear an interrupted first install. Returns whether the next install runs the
        chart's hooks: not when the migration Job already migrated the database to
        this exact build, which the recovery gate would otherwise refuse to repeat."""
        image = self.release["server_image"]
        self.wait_until("the migration Job", lambda: not self.migration_active(), timeout=1800)
        job = self.get("job", "-n", NAMESPACE, f"{RELEASE}-migrate")
        succeeded = bool(job and job.get("status", {}).get("succeeded"))
        ran_image = (
            job["spec"]["template"]["spec"]["containers"][0]["image"] if job is not None else None
        )
        if job is not None and not succeeded:
            if self.settings.database != "bundled":
                raise InstallError(
                    "The first migration failed. See `kubectl -n iki logs job/iki-migrate`, "
                    "restore the external database to empty, then run the installer again."
                )
            self.reset_bundled_database()
        self.say(f"  Clearing the interrupted Iki release ({status})")
        self.helm("uninstall", RELEASE, "-n", NAMESPACE, "--no-hooks", "--wait", timeout=900)
        migrated = succeeded and ran_image == image
        self.state.event("iki_release_cleared", status=status, migrated=migrated)
        self.save()
        return not migrated

    def migration_active(self) -> bool:
        job = self.get("job", "-n", NAMESPACE, f"{RELEASE}-migrate")
        return bool(job and job.get("status", {}).get("active"))

    def reset_bundled_database(self) -> None:
        """A first migration that failed can leave part of the schema. Nobody can have
        used this database: the first administrator is staged only after readiness."""
        if any(e["event"] == "iki_release_deployed" for e in self.state.events):
            raise InstallError("The database was in use. Investigate before retrying.")
        self.say("  Recreating the bundled database after a failed first migration")
        self.kubectl(
            "-n", NAMESPACE, "delete", "cluster.postgresql.cnpg.io", DATABASE_CLUSTER,
            "--ignore-not-found", "--wait", timeout=600,
        )  # fmt: skip
        self.kubectl(
            "-n", NAMESPACE, "delete", "pvc", f"{DATABASE_CLUSTER}-1", "--ignore-not-found",
            "--wait", timeout=600,
        )  # fmt: skip
        self.kubectl("delete", "pv", "iki-postgresql", "--ignore-not-found", "--wait", timeout=600)
        directory = self.data / "postgresql"
        for entry in directory.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        self.state.event("bundled_database_recreated")
        del self.state.steps["database"]
        self.save()
        self.install_database()
        self.state.steps["database"] = {"completed_at": stamp(), "recreated": True}
        self.save()

    def exec_web(self, *args: str, stdin: bytes | None = None, timeout: float = 300) -> bytes:
        return self.kubectl(
            "exec", "-i", "-n", NAMESPACE, f"deploy/{RELEASE}-web", "-c", "web", "--",
            "iki-server", *args, stdin=stdin, timeout=timeout,
        ).stdout  # fmt: skip

    def start_worker(self) -> dict[str, Any]:
        """The backend worker (ADR 0402), once Iki's database is migrated: an approved
        backend-tier registration token, made through ``iki-server`` and kept in a Secret
        that only the installer and the worker's pod read, then the worker itself, which
        every later release of Iki keeps."""
        ca = self.worker_ca()
        if ca is not None:
            payload = secret(self.state.secret_name(WORKER_CA), {"ca.crt": ca})
            self.kubectl("apply", "-f", "-", stdin=json.dumps(payload).encode())
        if self.get("secret", "-n", NAMESPACE, WORKER_TOKEN) is None:
            token = self.exec_web(
                "create_registration_token", "--operator", operator(), "--tier", "backend",
                "--auto-approve", "--label", WORKER_LABEL, timeout=120,
            )  # fmt: skip
            payload = secret(WORKER_TOKEN, {"token": token})
            self.kubectl("apply", "-f", "-", stdin=json.dumps(payload).encode())
        values = self.iki_values()
        path = self.paths.state_dir / "iki-values.json"
        write_private(path, json.dumps(values, indent=2, sort_keys=True).encode())
        # Nothing to migrate: Iki's release only gains the worker. Its image is pulled here,
        # which a slow line takes a while for.
        self.helm(
            "upgrade", RELEASE, str(self.package / self.release["chart"]), "--namespace",
            NAMESPACE, "--values", str(path), "--no-hooks", "--wait", "--timeout", "60m",
            timeout=3700,
        )  # fmt: skip
        self.wait_until("the backend worker to register", self.worker_registered, timeout=600)
        return {
            "image": self.release["worker_image"],
            "values_sha256": sha256_bytes(canonical(values)),
            "ca_sha256": sha256_bytes(ca) if ca else None,
        }

    def worker_ca(self) -> bytes | None:
        """The backend worker's CA bundle, from the CAs this installation keeps: the one
        given for Iki's certificate, and an external store's."""
        kept = self.paths.iki_etc / "ca.pem"
        web = kept.read_bytes() if kept.is_file() else None
        objects = None
        if self.settings.object_store == "external":
            found = self.get("secret", "-n", NAMESPACE, self.state.secret_name("iki-files-ca"))
            objects = b64decode(found["data"]["ca.crt"]) if found else None
        return worker_ca(self.settings, web, objects, self.public_roots)

    def worker_registered(self) -> bool:
        """Whether the worker with this installation's token has reached Iki lately."""
        code = (
            "from datetime import timedelta; from django.utils import timezone; "
            "from iki_server.runs.models import Worker; "
            "print(Worker.objects.filter(tier='backend', "
            f"registration__label={WORKER_LABEL!r}, "
            "last_seen_at__gte=timezone.now() - timedelta(minutes=2)).exists())"
        )
        return self.exec_web("shell", "-c", code).decode().strip().splitlines()[-1] == "True"

    def configure_bucket(self) -> dict[str, Any]:
        bundled = self.settings.object_store == "bundled"
        self.exec_web("setup_storage", *(["--enable-versioning"] if bundled else []))
        self.exec_web("setup_storage", "--check")
        return {"bucket": self.settings.bucket, "versioning": "enabled"}

    def https(self, host: str) -> LoopbackHTTPS | http.client.HTTPSConnection:
        context = ssl.create_default_context()
        if self.settings.tls == "provided" and self.args.ca_file:
            context.load_verify_locations(cafile=str(self.args.ca_file))
        bundled_host = host in {self.settings.hostname, self.settings.object_hostname}
        if not bundled_host:
            # The CA Iki's pods trust: an upgrade has no --object-ca-file to read it from.
            found = self.get("secret", "-n", NAMESPACE, self.state.secret_name("iki-files-ca"))
            ca = b64decode(found["data"]["ca.crt"]).decode("ascii", "ignore") if found else None
            context = ssl.create_default_context(cadata=ca)
            return http.client.HTTPSConnection(host, 443, context=context, timeout=60)
        return LoopbackHTTPS(host, context)

    def request(
        self, url: str, method: str = "GET", body: bytes | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        if self.settings.loopback:
            return self.local_request(url, method, body)
        match = re.fullmatch(r"https://([^/:]+)(?::(\d+))?(/.*)?", url)
        if match is None:
            raise InstallError("Iki signed an unexpected URL.")
        host, port, target = match.group(1), match.group(2), match.group(3) or "/"
        connection = self.https(host)
        if port and port != "443":
            connection.port = int(port)
        try:
            connection.request(method, target, body=body)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        except ssl.SSLError as error:
            raise UnreachableError(
                f"Could not reach {host} over HTTPS: {error}", transient=False
            ) from None
        except (OSError, http.client.HTTPException) as error:
            raise UnreachableError(f"Could not reach {host} over HTTPS: {error}") from None
        finally:
            connection.close()

    def local_request(
        self, url: str, method: str, body: bytes | None
    ) -> tuple[int, dict[str, str], bytes]:
        """HTTP to this machine's loopback ports, as a browser on it sends: Iki's and its
        files' ports only, with the Host header the URL names."""
        settings = self.settings
        match = re.fullmatch(r"http://localhost:(\d+)(/.*)?", url)
        if match is None or int(match.group(1)) not in {
            settings.loopback_port,
            settings.files_port,
        }:
            raise InstallError("Iki signed an unexpected URL.")
        port, target = int(match.group(1)), match.group(2) or "/"
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            connection.request(method, target, body=body, headers={"Host": f"localhost:{port}"})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        except (OSError, http.client.HTTPException) as error:
            raise UnreachableError(f"Could not reach localhost:{port}: {error}") from None
        finally:
            connection.close()

    def check_readiness(self) -> dict[str, Any]:
        self.kubectl(
            "-n", NAMESPACE, "wait", "--for=condition=Available", "deployment", "--all",
            "--timeout=900s", timeout=960,
        )  # fmt: skip

        def ready() -> bool:
            status, _, _ = self.request(f"{self.settings.origin}/healthz/ready")
            return status == 200

        # Certificate issuance and the first requests through Traefik can take minutes.
        self.wait_until(f"{self.settings.origin} to answer", ready, timeout=1200)
        self.exec_web("check", "--deploy", "--database", "default", "--fail-level", "ERROR")
        files = self.check_file_path()
        if self.settings.database == "external":
            self.identify_database()
        return {
            "origin": self.settings.origin,
            "certificate": "none: this machine only"
            if self.settings.loopback
            else "chain and hostname verified",
            "file_path": files,
        }

    def identify_database(self) -> None:
        """What the external database says it is, for when a change of its settings has to
        tell it from a copy (change_settings.py)."""
        code = (
            "import json; from iki_server.core import installer_settings as s; "
            "print(json.dumps(s.identity()))"
        )
        # A release from before that command can't tell, and Iki works without it.
        found = None
        with contextlib.suppress(InstallError, ValueError, IndexError):
            found = json.loads(self.exec_web("shell", "-c", code).decode().strip().splitlines()[-1])
        self.state.steps.setdefault("database", {})["identity"] = found

    def check_file_path(self) -> dict[str, Any]:
        """Two writes to one key through the browsers' signed URLs, then a read of the
        first version: the bucket keeps versions and the ingress keeps the signed host."""
        key = str(uuid.uuid4())

        def signed(version: str = "") -> str:
            operation = (
                f"'get_object', Params={{**p, 'VersionId': {version!r}}}"
                if version
                else "'put_object', Params=p"
            )
            code = (
                "import json; from iki_server.files import storage as s; "
                f"p = {{'Bucket': s.bucket(), 'Key': s.staging_key({key!r})}}; "
                f"print(json.dumps(s.signer().generate_presigned_url({operation}, ExpiresIn=300)))"
            )
            lines = self.exec_web("shell", "-c", code).decode().strip().splitlines()
            return str(json.loads(lines[-1]))

        put = signed()
        versions = []
        for body in (b"Iki installer readiness check 1\n", b"Iki installer readiness check 2\n"):
            headers, _ = self.store_request(put, "PUT", body, "upload")
            lowered = {name.lower(): value for name, value in headers.items()}
            if not lowered.get("x-amz-version-id"):
                raise InstallError(
                    "The object store took Iki's signed upload but kept no version. Turn on "
                    f"versioning for the bucket {self.settings.bucket}."
                )
            versions.append(lowered["x-amz-version-id"])
        _, body = self.store_request(
            signed(versions[0]), "GET", None, "read of the earlier version"
        )
        if body != b"Iki installer readiness check 1\n":
            raise InstallError("The object store did not return the earlier version.")
        return {"signed_upload": "ok", "earlier_version": "ok"}

    def store_request(
        self, url: str, method: str, body: bytes | None, what: str
    ) -> tuple[dict[str, str], bytes]:
        """A request through a URL Iki signed, which the store answers with 200. A store that
        fails or doesn't answer is asked again, as one can blip; one that refuses isn't, as
        its settings decide that. What it says is told by its HTTP status and S3 error code,
        never its words."""
        retried = 0
        while True:
            try:
                status, headers, answer = self.request(url, method, body)
            except UnreachableError as error:
                if not error.transient:
                    raise
                if retried == len(STORE_RETRY_DELAYS):
                    raise InstallError(
                        f"Iki couldn't reach the object store for its signed {what}, also after "
                        f"{retried} retries. {error}. Check that the store is running and that "
                        "this machine can reach it."
                    ) from None
            else:
                if status == 200:
                    return headers, answer
                code = " " + found if (found := s3_error_code(answer)) else ""
                if status < 500:
                    raise InstallError(
                        f"The object store refused Iki's signed {what}: HTTP {status}{code}. "
                        f"Check that the store accepts signed URLs for the bucket "
                        f"{self.settings.bucket} from Iki's credentials, and that its clock is "
                        "right."
                    )
                if retried == len(STORE_RETRY_DELAYS):
                    raise InstallError(
                        f"The object store failed Iki's signed {what}: HTTP {status}{code}, also "
                        f"after {retried} retries. Check the store's health and its logs."
                    )
            time.sleep(STORE_RETRY_DELAYS[retried])
            retried += 1

    def bootstrap(self) -> dict[str, Any]:
        completed = self.exec_web(
            "shell",
            "-c",
            "from iki_server.setup.models import Installation as I; "
            "print(I.objects.filter(setup_completed_at__isnull=False).exists())",
        )
        if completed.decode().strip().splitlines()[-1:] == ["True"]:
            return {"skipped": "setup already complete"}
        config = self.bootstrap_config()
        zone, source = self.time_zone_choice()
        chosen = {"time_zone": zone, "time_zone_source": source}
        if self.settings.access == "organization":
            self.exec_web(
                "operator_bootstrap",
                "--operator",
                operator(),
                "--config",
                "-",
                stdin=json.dumps(config).encode(),
            )
            return {"access": "organization", "protocol": config["protocol"], **chosen}
        code, _ = self.invitation(
            "operator_bootstrap --config -", stdin=json.dumps(config).encode()
        )
        return self.hand_over(code, self.args.invitation_out) | chosen

    def invitation(self, command: str, stdin: bytes = b"") -> tuple[str, str]:
        """An owner's invitation code from ``iki-server`` in the tasks pod, written to a
        private file there and read once: never in a command line, a log or the record.
        Also the command's own message."""
        script = (
            "d=$(mktemp -d); trap 'rm -rf \"$d\"' EXIT; "
            f'iki-server {command} --invitation-out "$d/code" --operator "$1" >&2; '
            'cat "$d/code"'
        )
        pod = self.kubectl(
            "-n", NAMESPACE, "get", "pods", "-l", "app.kubernetes.io/component=tasks",
            "-o", "jsonpath={.items[0].metadata.name}",
        ).stdout.decode()  # fmt: skip
        ran = self.kubectl(
            "exec", "-i", "-n", NAMESPACE, pod, "-c", "tasks", "--", "sh", "-eu", "-c", script,
            "iki-installer", operator(),
            stdin=stdin, timeout=300,
        )  # fmt: skip
        code = ran.stdout.decode(errors="replace").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", code):
            raise InstallError("Iki did not return an invitation code.")
        lines = ran.stderr.decode(errors="replace").strip().splitlines()
        return code, lines[-1] if lines else ""

    def hand_over(self, code: str, target: Path | None) -> dict[str, Any]:
        """The owner's one-time enrolment link: into a new private file, or kept to print to
        the terminal at the end. Its code is in the link's fragment, which a browser never
        sends to a server, and the page takes it off the address bar at once."""
        link = f"{self.settings.origin}{ENROLMENT_PATH}#code={code}"
        expires = now() + timedelta(minutes=30)
        detail: dict[str, Any] = {
            "access": "personal",
            "origin": self.settings.origin,
            "listen": "loopback" if self.settings.loopback else "network",
            "invitation_expires_at": stamp(expires),
        }
        if target is not None:
            target.unlink(missing_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(link + "\n")
            detail["invitation_file"] = str(target)
        else:
            self._link = link
        return detail

    def configure_backups(self) -> dict[str, Any]:
        from . import backup

        backups = backup.Backups(
            package=self.package,
            paths=self.paths,
            runner=self.run,
            out=self.out,
            state=self.state,
            installing=True,
        )
        if backups.configure(self.args) != 0:
            raise InstallError(
                "The first restore test failed (see above). Correct the cause and run the "
                "same command again."
            )
        recorded = self.state.backup or {}
        return {
            "target": recorded["configuration"]["target"]["location"],
            "repository_id": recorded["repository_id"],
            "kit_issued_at": recorded["kit_issued_at"],
            "automatic_updates": recorded["automatic_updates"],
        }

    def write_receipt(self, checks: list[dict[str, Any]]) -> dict[str, str]:
        completed = stamp()
        files = sorted(p for p in self.package.iterdir() if p.is_file())
        receipt = {
            "schema_version": SCHEMA_VERSION,
            "kind": "iki-install-receipt",
            "installation_id": self.state.installation_id,
            "machine": socket.gethostname(),
            "operator": operator(),
            "started_at": self.state.created_at,
            "completed_at": completed,
            "release": self.release,
            "installer_package": {p.name: sha256_file(p) for p in files},
            "dependencies": self.dependencies,
            "settings": self.state.settings,
            "plan": self.plan,
            "preflight": checks,
            "steps": self.state.steps,
            "files": self.state.files,
            "events": self.state.events,
        }
        payload = json.dumps(receipt, indent=2).encode() + b"\n"
        path = self.paths.receipts / f"install-{completed.replace(':', '')}.json"
        write_private(path, payload, 0o400)
        self.state.receipt = {"path": str(path), "sha256": sha256_bytes(payload)}
        self.state.completed_at = completed
        self.state.dependencies = self.dependencies
        self.save()
        return self.state.receipt

    def enrolment_steps(self, detail: dict[str, Any]) -> str:
        expires = detail["invitation_expires_at"]
        if detail.get("invitation_file"):
            how = (
                f"The owner's one-time enrolment link is in {detail['invitation_file']}. Give it "
                f"to the owner privately, then delete the file. It works once, until {expires}."
            )
        elif self._link:
            how = (
                "Open this one-time link to create your passkey. It works once, on this "
                f"Iki only, until {expires}. Don't share it:\n\n    {self._link}\n"
            )
        elif self.settings.managed_guest:
            how = "For a new enrolment link, run: iki-personal owner-reset"
        else:
            how = "For a new enrolment link, run: sudo python3 -IB install.py owner-reset"
        if not self.settings.loopback:
            return how
        if self.settings.managed_guest:
            return (
                f"{how}\nIki listens only on this computer, at {self.settings.origin}. Open the "
                "link in a browser here.\n"
            )
        return (
            f"{how}\nIki listens only on this machine, at {self.settings.origin}. From another "
            "computer, open an SSH tunnel first, then open the link there:\n\n    "
            f"{self.settings.tunnel(socket.getfqdn(), operator())}\n"
        )

    def next_steps(self) -> str:
        detail = self.state.steps.get("bootstrap", {})
        if detail.get("access") == "personal":
            first = f"{self.enrolment_steps(detail)}\n{TEAM_AND_PROJECT}"
        elif detail.get("access") == "organization":
            first = (
                f"The designated administrator signs in at {self.settings.origin} through the "
                "identity provider within 30 minutes. Delete the bootstrap configuration file.\n"
                f"{TEAM_AND_PROJECT}"
            )
        else:
            first = "Initial setup was already complete."
        if zone := detail.get("time_zone"):
            words = preflight.TIME_ZONE_SOURCES[detail["time_zone_source"]]
            first += (
                f"\nNew projects start in the time zone {zone} ({words}). Org Admins can "
                "change that default, and a project's admins the project's own."
            )
        backups = self.state.steps.get("backups")
        if backups:
            return (
                f"{first}\nMove the recovery kit in {self.args.recovery_kit_out} off this machine, "
                "then delete the file: without it the backups can't be read."
            )
        return (
            f"{first}\nIki isn't backed up yet: configure backups with "
            "install.py backup configure before relying on it (docs/installer.md)."
        )


def check_link_file(target: Path, paths: Paths, *, staged: bool = False) -> None:
    """A new private file for the owner's enrolment link, in a root-owned directory only
    root can write to."""
    parent = target.parent
    if not parent.is_dir() or (parent.stat().st_uid != 0 and paths.root == Path("/")):
        raise InstallError("Put the enrolment link's file in an existing root-owned directory.")
    if parent.stat().st_mode & 0o022:
        raise InstallError("Put the enrolment link's file in a directory others cannot write.")
    if target.exists() and not staged:
        raise InstallError("Choose a new path for the enrolment link's file.")


#: Where the person goes once signed in: every project belongs to a team, and a new Iki has
#: none, nor a review flow for notebook entries.
TEAM_AND_PROJECT = (
    "Then create a team and its project, give the team the project on its Members page, and "
    "choose how its notebook entries are signed in Project settings → Starters "
    "(docs/installer.md, “Set up a team and its project”)."
)

SAMPLES_QUESTION = (
    "Load sample data? A published public experiment goes into a project of its own, which "
    "you can archive when you're done. You can also load it later with "
    "install.py samples load. [y/N] "
)


def ask_samples(out: IO[str]) -> bool:
    """Sample data is off unless the person says yes: asked only at a terminal."""
    if not (out.isatty() and sys.stdin.isatty()):
        return False
    print(SAMPLES_QUESTION, end="", file=out, flush=True)
    answer = sys.stdin.readline().strip().lower()
    return answer in {"y", "yes"}


class LoopbackHTTPS(http.client.HTTPSConnection):
    """HTTPS to this machine's own ingress, checked against the public name: the chain
    and hostname browsers see, whatever NAT sits between them and the machine."""

    def __init__(self, host: str, context: ssl.SSLContext) -> None:
        super().__init__(host, 443, context=context, timeout=60)
        self._loopback_context = context

    def connect(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        self.sock = self._loopback_context.wrap_socket(sock, server_hostname=self.host)


def token(size: int) -> bytes:
    """Random letters and digits, safe in URIs and S3 configuration."""
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(size)).encode()


def operator() -> str:
    """Who ran the command, for the records: iki-personal names the laptop's user, whose
    commands reach a managed guest as root."""
    return (
        os.environ.get("IKI_INSTALLER_OPERATOR")
        or os.environ.get("SUDO_USER")
        or os.environ.get("USER")
        or "root"
    )


class Personal:
    """The installed Iki's owner and sample data: ``owner-reset``, ``samples load`` and
    ``switch-to-sso``. Each runs as root, holds the installer's lock and is recorded."""

    def __init__(
        self,
        paths: Paths,
        package: Path,
        runner: Runner = run_command,
        out: IO[str] = sys.stdout,
    ) -> None:
        self.paths, self.package, self.runner, self.out = paths, package, runner, out

    def installer(self, state: State) -> Installer:
        settings = Settings(**state.settings)
        installer = Installer(
            settings.arguments(), package=self.package, paths=self.paths, runner=self.runner,
            out=self.out,
        )  # fmt: skip
        installer._state = state
        return installer

    def run(self, args: argparse.Namespace) -> int:
        if os.geteuid() != 0 and self.paths.root == Path("/"):
            raise InstallError("Run it as root, for example with sudo.")
        with exclusive(self.paths.lock, out=self.out):
            state = State.load(self.paths.state)
            if state is None or not state.completed_at:
                raise InstallError("This machine has no completed Iki installation.")
            installer = self.installer(state)
            if args.command == "samples":
                detail = installer.load_samples()
                state.event("samples_loaded", operator=operator(), **detail)
            elif args.command == "owner-reset":
                self.owner_reset(installer, args.invitation_out)
            else:
                self.switch_to_sso(installer, args.bootstrap_config)
            installer.save()
        return 0

    def owner_reset(self, installer: Installer, target: Path | None) -> None:
        """A new one-time link for the owner: before they've enrolled, it replaces the
        earlier one; after, it lets them replace their passkey (ADR 0358). Only root on this
        machine can ask for one, and Iki's audit log records it."""
        if installer.settings.access != "personal":
            raise InstallError(
                "This Iki's people sign in through your identity provider: it has no owner "
                "passkey to reset."
            )
        if target is not None:
            check_link_file(target, self.paths)
        elif not self.out.isatty():
            raise InstallError(
                "The enrolment link is printed only to a terminal. When the output goes "
                "elsewhere, name a new private file for it with --invitation-out."
            )
        code, message = installer.invitation("owner_link")
        detail = installer.hand_over(code, target)
        installer.state.event(
            "owner_link_issued",
            operator=operator(),
            expires_at=detail["invitation_expires_at"],
            **({"invitation_file": detail["invitation_file"]} if target else {}),
        )
        if message:
            print(message, file=self.out)
        print(installer.enrolment_steps(detail), file=self.out)

    def switch_to_sso(self, installer: Installer, config_file: Path) -> None:
        """Personal sign-in moves to the organization's identity provider: the owner keeps
        their passkey until they first sign in there, which links that identity to their
        account, records and signatures (ADR 0358)."""
        settings = installer.settings
        if settings.access != "personal":
            raise InstallError("This Iki already signs people in through an identity provider.")
        if settings.loopback:
            raise InstallError(
                "This Iki listens only on this machine, so nobody else could sign in to it. "
                "Install Iki for your lab on a server with its own hostname, and move your "
                "work there (docs/installer.md)."
            )
        installer.args.bootstrap_config = config_file
        config = installer.bootstrap_config()
        if config.get("profile", "organization") != "organization" or config.get(
            "protocol"
        ) not in {"oidc", "saml"}:
            raise InstallError('Name your provider with "protocol": "oidc" or "saml".')
        ran = installer.exec_web(
            "operator_bootstrap", "--operator", operator(), "--convert-to-sso", "--config", "-",
            stdin=json.dumps(config).encode(),
        )  # fmt: skip
        installer.state.event(
            "sso_switch_invited", operator=operator(), protocol=config["protocol"]
        )
        lines = ran.decode(errors="replace").strip().splitlines()
        print(lines[-1] if lines else "The owner is invited to switch to SSO.", file=self.out)
        print(
            f"The owner signs in at {settings.origin} through the identity provider within 30 "
            "minutes. Until then, their passkey still works. Delete the bootstrap file.",
            file=self.out,
        )


class Restart(ClusterTools):
    """`install.py restart`: k3s and Iki restarted once no backup or restore test runs."""

    def __init__(
        self, paths: Paths, runner: Runner = run_command, out: IO[str] = sys.stdout
    ) -> None:
        self.paths, self.run, self.out = paths, runner, out

    def restart(self) -> int:
        if os.geteuid() != 0 and self.paths.root == Path("/"):
            raise InstallError("Run the restart as root, for example with sudo.")
        state = State.load(self.paths.state)
        if state is None or not state.completed_at:
            raise InstallError("This machine has no completed Iki installation to restart.")
        with exclusive(self.paths.lock, out=self.out):
            print("Restarting k3s and Iki ...", file=self.out, flush=True)
            with systemd.changes(self.paths, self.run, self.out) as control:
                control("restart", "k3s.service", timeout=900)

            def node_ready() -> bool:
                node = self.get("node", NODE)
                conditions = (node or {}).get("status", {}).get("conditions", [])
                return any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)

            self.wait_until("the k3s node", node_ready, timeout=1200)
            if Settings(**state.settings).database == "bundled":
                self.kubectl(
                    "-n", NAMESPACE, "wait", "--for=condition=Ready", "pod",
                    "-l", f"cnpg.io/cluster={DATABASE_CLUSTER}", "--timeout=1200s",
                    timeout=1260,
                )  # fmt: skip
            self.kubectl(
                "-n", NAMESPACE, "rollout", "status", f"deploy/{RELEASE}-web",
                "--timeout=1200s", timeout=1260,
            )  # fmt: skip
            print("Iki is running again.", file=self.out)
        return 0


class TrustBundleKey(ClusterTools):
    """`install.py trust-bundle-key`: the deployments whose bundles and moves Iki imports,
    kept in a ConfigMap of their keys outside the release; Iki restarts to read it."""

    def __init__(
        self, paths: Paths, runner: Runner = run_command, out: IO[str] = sys.stdout
    ) -> None:
        self.paths, self.run, self.out = paths, runner, out

    def trusted(self) -> list[tuple[str, str]]:
        found = self.get("-n", NAMESPACE, "configmap", BUNDLE_TRUST) or {}
        text = (found.get("data") or {}).get("trusted", "")
        pairs = []
        for item in filter(None, (part.strip() for part in text.split(","))):
            name, _, key = item.partition("=")
            pairs.append((name, key))
        return pairs

    def run_command(self, args: argparse.Namespace) -> int:
        if os.geteuid() != 0 and self.paths.root == Path("/"):
            raise InstallError("Run it as root, for example with sudo.")
        state = State.load(self.paths.state)
        if state is None or not state.completed_at:
            raise InstallError("This machine has no completed Iki installation.")
        if args.list:
            pairs = self.trusted()
            for name, key in pairs:
                print(f"{name}={key}", file=self.out)
            if not pairs:
                print("Iki trusts no other deployment's bundles.", file=self.out)
            return 0
        with exclusive(self.paths.lock, out=self.out):
            pairs = self.trusted()
            if args.remove:
                kept = [(n, k) for n, k in pairs if n != args.remove]
                if kept == pairs:
                    raise InstallError(f"Iki trusts no key of {args.remove}.")
                said = f"Iki no longer trusts {args.remove}'s bundles."
            else:
                name, key = args.binding.split("=", 1)
                if (name, key) in pairs:
                    print(f"Iki trusts {name}'s key {key} already.", file=self.out)
                    return 0
                kept = [*pairs, (name, key)]
                said = f"Iki trusts {name}'s bundles and moves signed by {key}."
            self.apply(
                {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {"name": BUNDLE_TRUST, "namespace": NAMESPACE},
                    "data": {"trusted": ",".join(f"{n}={k}" for n, k in kept)},
                }
            )
            print("Restarting Iki to read it ...", file=self.out, flush=True)
            self.kubectl(
                "-n", NAMESPACE, "rollout", "restart", "deployment",
                "-l", f"app.kubernetes.io/instance={RELEASE}",
            )  # fmt: skip
            for component in ("web", "tasks"):
                self.kubectl(
                    "-n", NAMESPACE, "rollout", "status", f"deploy/{RELEASE}-{component}",
                    "--timeout=1200s", timeout=1260,
                )  # fmt: skip
            print(said, file=self.out)
        return 0


def mount_backups(paths: Paths, runner: Runner = run_command, out: IO[str] = sys.stdout) -> int:
    """Enable the single drvfs mount written by iki-personal on Windows."""
    if os.geteuid() != 0 and paths.root == Path("/"):
        raise InstallError("Run this command as root in Iki's WSL guest.")
    with exclusive(paths.lock, out=out):
        state = State.load(paths.state)
        if not state or not state.completed_at or state.settings.get("managed_guest") != "wsl":
            raise InstallError("Only Iki's installed WSL guest can mount a Windows backup folder.")
        with systemd.changes(paths, runner, out) as control:
            control("daemon-reload")
            control("enable", "--now", "mnt-backups.mount", timeout=180)
        state.event("backup_folder_mounted", operator=operator(), automatic_updates=control.receipt)
        state.save(paths.state)
    return 0


def stop(paths: Paths, runner: Runner = run_command, out: IO[str] = sys.stdout) -> int:
    """`install.py stop`, for iki-personal: a laptop's managed guest powers off once no
    backup or restore test runs. None starts meanwhile, and shutting down stops Iki's
    database cleanly. The guest's next start takes a recovery point ten minutes in."""
    if os.geteuid() != 0 and paths.root == Path("/"):
        raise InstallError("Run the stop as root, for example with sudo.")
    state = State.load(paths.state)
    if state is None or not state.completed_at:
        raise InstallError("This machine has no completed Iki installation to stop.")
    if not Settings(**state.settings).managed_guest:
        raise InstallError(
            "install.py stop powers off a laptop's managed guest. On this machine, restart Iki "
            "with install.py restart, or shut the machine down as usual."
        )
    with exclusive(paths.lock, out=out), systemd.changes(paths, runner, out) as control:
        state.event("stopped", operator=operator(), automatic_updates=control.receipt)
        state.save(paths.state)
        print("Stopping Iki and its guest ...", file=out, flush=True)
        # The lock is held until the guest is down: no backup starts in between.
        control("poweroff", "--no-block")
    return 0


def status(paths: Paths, *, as_json: bool, out: IO[str] = sys.stdout) -> int:
    state = State.load(paths.state)
    if state is None:
        print("No Iki installation on this machine.", file=out)
        return 1
    if as_json:
        print(json.dumps(asdict(state), indent=2), file=out)
        return 0
    print(f"Iki installation {state.installation_id}", file=out)
    print(f"  Started {state.created_at}", file=out)
    print(f"  Origin {state.plan['origin']}", file=out)
    settings = Settings(**state.settings)
    print(f"  Access: {preflight.ACCESS[settings.access]}", file=out)
    if settings.loopback:
        print(
            "  Listens on this machine only: " + settings.reach(socket.getfqdn(), operator()),
            file=out,
        )
    for key, detail in state.steps.items():
        print(f"  {key}: done at {detail['completed_at']}", file=out)
    if state.completed_at:
        print(f"  Completed {state.completed_at}", file=out)
        print(f"  Receipt {(state.receipt or {}).get('path')}", file=out)
        tag = state.plan["release"]["tag"]
        print(f"  Runs Iki {tag}", file=out)
        print(f"  Its signed release manifest and bundle: {paths.release_proof(tag)}", file=out)
        for run in state.upgrades[-5:]:
            print(
                f"  Upgrade {run['source']} to {run['candidate']} {run['finished_at']}: "
                f"{run['result'].replace('_', ' ')}. Receipt {run['receipt']['path']}",
                file=out,
            )
        if state.upgrade:
            print(
                f"  An upgrade to {state.upgrade['candidate']['tag']} didn't finish: run "
                "install.py upgrade to roll it back.",
                file=out,
            )
        for change in state.changes[-5:]:
            print(
                f"  Settings {change['result'].replace('_', ' ')} {change['finished_at']}: "
                f"{', '.join(change['settings'])}. Receipt {change['receipt']['path']}",
                file=out,
            )
        if state.change:
            print(
                "  A change of settings didn't finish: run install.py change-settings to "
                "finish or undo it.",
                file=out,
            )
        if settings.email_server:
            print(f"  Email from {settings.email_from} through {settings.email_server}", file=out)
        else:
            print("  Email is off: notifications stay in Iki", file=out)
        if state.backup:
            target = state.backup["configuration"]["target"]["location"]
            print(f"  Backups to {target}: install.py backup status", file=out)
        else:
            print("  Backups aren't configured: install.py backup configure", file=out)
    else:
        print("  Incomplete: run the same install command again to resume.", file=out)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    package = Path(__file__).resolve().parent
    what = {
        "backup": "Backup",
        "restore-test": "Restore test",
        "restart": "Restart",
        "stop": "Stop",
        "mount-backups": "Mounting the Windows backup folder",
        "upgrade": "Upgrade",
        "owner-reset": "Owner reset",
        "samples": "Loading the sample data",
        "switch-to-sso": "Switching to SSO",
        "trust-bundle-key": "Trusting the bundle key",
        "change-settings": "The change of settings",
    }.get(args.command, "Install")
    try:
        if args.command == "status":
            return status(Paths(), as_json=args.json)
        if args.command == "restart":
            return Restart(Paths()).restart()
        if args.command == "mount-backups":
            return mount_backups(Paths())
        if args.command == "stop":
            return stop(Paths())
        if args.command == "trust-bundle-key":
            return TrustBundleKey(Paths()).run_command(args)
        if args.command in {"backup", "restore-test"}:
            from . import backup

            return backup.main(args, package)
        if args.command == "upgrade":
            from . import upgrade

            return upgrade.main(args, package)
        if args.command == "change-settings":
            from . import change_settings

            return change_settings.main(args, package)
        if args.command in {"owner-reset", "samples", "switch-to-sso"}:
            return Personal(Paths(), package).run(args)
        installer = Installer(args, package=package)
        return installer.install()
    except InstallError as error:
        print(f"{what} stopped: {error}", file=sys.stderr)
        if args.command == "install":
            print(
                "Completed steps are recorded. Correct the cause and run the same command again.",
                file=sys.stderr,
            )
        return error.exit_code
    except (OSError, ValueError, KeyError) as error:
        print(f"{what} stopped: {type(error).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

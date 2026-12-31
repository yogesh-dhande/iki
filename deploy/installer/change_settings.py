"""One command changes how Iki reaches its external services after installing (ADR 0393).

Run ``install.py change-settings`` as root from the installed release's extracted package,
with the install's own options for what changes: an external PostgreSQL's address, logins,
CA and networks; an external S3 store's endpoint, region, credentials, CA and networks; the
mail server; Iki's own HTTPS certificate; and how ClamAV scans Iki's files. It:

1. puts the new settings in new Secrets, beside the ones Iki uses;
2. checks them from a pod of their own, under the network policies they give: connection,
   certificate, logins, what each role may do, and that it's the database Iki uses now;
3. switches Iki to the new Secrets, networks and ports with one Helm upgrade of the same
   chart, and checks that Iki works;
4. records the change in the installation record, a receipt and Iki's audit log, takes a
   recovery point, and last removes the old Secrets.

Until step 4 the old Secrets are as they were, so going back needs only Kubernetes and
Helm, never the old password. The change's progress is recorded before each step, without
its secrets: a run that was interrupted is undone, or finished if Iki already had the new
settings, the next time the command runs. A new service adds its options, what they make of
the settings, and its checks here; the rest is one mechanism.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import copy
import dataclasses
import functools
import http.client
import json
import os
import secrets
import shutil
import socket
import ssl
import sys
import threading
import time
import traceback
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from . import backup, install, preflight, upgrade

InstallError = install.InstallError
NAMESPACE = install.NAMESPACE
RELEASE = install.RELEASE
#: The Secrets of Iki's three database connections, by the URI each holds.
URI_SECRETS = {
    "app": "iki-db-runtime",
    "migrator": "iki-db-migrator",
    "preflight": install.PREFLIGHT_SECRET,
}
DATABASE_CA = "iki-db-ca"
OBJECT_CREDENTIALS = "iki-object-credentials"
FILES_CA = "iki-files-ca"
EMAIL_SECRET, EMAIL_CA = install.EMAIL_SECRET, install.EMAIL_CA
HOLD = "iki-settings-hold"
OLD = " Iki still uses its old settings."
UNENCRYPTED = "Email goes to the relay unencrypted, inside the networks given for it."
#: A login's or key's whole record: whether there is one. Its value is never told.
SET = "set"

#: Each setting in words, for messages.
WORDS = {
    "database.address": "the database's address",
    "database.name": "the database's name",
    "database.app_login": "the app role's login",
    "database.migrator_login": "the schema owner's login",
    "database.preflight_login": "the upgrade check role's login",
    "database.ca": "the database's CA",
    "database.networks": "the database's networks",
    "files.endpoint": "the store's endpoint",
    "files.region": "the store's region",
    "files.credentials": "the store's credentials",
    "files.ca": "the store's CA",
    "files.networks": "the store's networks",
    "https.certificate": "Iki's HTTPS certificate",
    "https.ca": "the CA of Iki's HTTPS certificate",
    "email.server": "the mail server",
    "email.login": "the mail server's login",
    "email.from": "the email sender",
    "email.ca": "the mail server's CA",
    "email.networks": "the mail server's networks",
    "scanning.max_bytes": "the largest file ClamAV scans, in bytes",
    "scanning.oversize_policy": "what happens to larger files",
}

#: What ``iki-server check_settings`` found, by its code. ``{detail}`` is always safe to show.
PROBLEMS = {
    "not_iki": "The database at {address} doesn't hold Iki's data.",
    "schema": "The database at {address} holds the data of another release of Iki.",
    "extension": "The database at {address} lacks the {detail} extension. Ask its operator to "
    "create it.",
    "app_grants": "The role {app} can't read and write Iki's tables. Use the role Iki was "
    "installed with, with the grants it had.",
    "app_role": "The role {app} has more rights than Iki allows: it {detail}.",
    "migrator_owner": "The role {migrator} doesn't own Iki's tables. Use the owner Iki was "
    "installed with.",
    "preflight_reads": "The role {preflight} can't read every table. Grant it pg_read_all_data.",
    "preflight_writes": "The role {preflight} can write to Iki's tables. It must only read them.",
    "database_unexpected": "Checking the database failed (PostgreSQL error {detail}).",
    "store_refused": "Iki can't reach the store at {endpoint}: the connection was refused.",
    "store_timeout": "Iki can't reach the store at {endpoint}: there was no answer. Check that "
    "--object-network includes its address, and that routes and firewalls allow it.",
    "store_dns": "Iki can't find the store's name, {endpoint}, from inside the cluster.",
    "store_chain": "The store's certificate isn't signed by a CA Iki trusts for it. Check "
    "--object-ca-file, and that the store sends any intermediate certificates.",
    "store_dates": "The store's certificate has expired or isn't valid yet.",
    "store_name": "The store's certificate doesn't include the name in {endpoint}.",
    "store_no_tls": "The store at {endpoint} doesn't answer over TLS.",
    "store_login": "The store refused Iki's credentials, or they can't read and write the "
    "bucket {bucket}. Check --object-credentials-file.",
    "store_bucket": "The store at {endpoint} has no bucket {bucket}.",
    "store_versions": "The bucket {bucket} doesn't keep versions. Turn versioning on.",
    "store_setup": "{detail}",
    "store_files": "The store at {endpoint} doesn't hold Iki's files: {detail} aren't there at "
    "the versions Iki recorded. Give the store that holds the bucket Iki uses now.",
    "store_unexpected": "Checking the store failed ({detail}).",
}

#: Why the database Iki uses now can't be asked, by the probe's word. Any other word but a
#: failed connection means that a server answered there, and may yet hold Iki's data.
GONE = {
    "behind": "is a pooler that can't sign in to its own database",
    "no_database": "no longer has the database",
    "replica": "is now a read-only replica",
    "auth": "refuses Iki's logins",
}

MOVE = (
    " If you're moving the database to another server, stop Iki, finish the move, shut the old "
    "server down, then run this again (docs/installer.md, “Move the database to another server”)."
)


class RefusedError(InstallError):
    """The new settings can't be used: Iki wasn't touched."""


class UndoneError(InstallError):
    """The change failed, and Iki has its old settings back."""


class AttentionError(InstallError):
    """The change, or putting the old settings back, didn't finish: run the command again."""

    exit_code = 3


def explained(error: BaseException) -> str:
    """What stopped the change, in words safe to show and record."""
    if isinstance(error, KeyboardInterrupt):
        return "The change was interrupted."
    return upgrade.explained(error)


# --- Options ------------------------------------------------------------------------------------


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--check",
        action="store_true",
        help="only check the settings, and leave Iki as it is; without others, the ones Iki uses",
    )
    install.add_database_options(parser)
    install.add_object_options(parser, change=True)
    preflight.add_certificate_options(parser.add_argument_group("Iki's HTTPS certificate"))
    install.add_email_options(parser, change=True)
    preflight.add_scan_options(parser, change=True)


def given(args: argparse.Namespace) -> set[str]:
    """The services whose settings the command changes."""
    chosen = {name for name, value in vars(args).items() if value}
    return (
        {
            service
            for service, prefix in (("database", "database_"), ("files", "object_"))
            if any(name.startswith(prefix) for name in chosen)
        }
        | ({"https"} if chosen & {"certificate", "private_key", "ca_file"} else set())
        | ({"email"} if any(n.startswith("email_") or n == "no_email" for n in chosen) else set())
        | ({"scanning"} if any(n.startswith("scan_") for n in chosen) else set())
    )


def validate_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    install.validate_store(parser, args)
    preflight.validate_scan(parser, args)
    if bool(args.certificate) != bool(args.private_key):
        parser.error("Give --certificate and --private-key together.")
    if args.ca_file and not args.certificate:
        parser.error("Give --ca-file with the certificate it signs.")


# --- What changes -------------------------------------------------------------------------------


@dataclass
class Current:
    """The settings Iki uses now, read from its Secrets."""

    uris: dict[str, str] = field(default_factory=dict)
    #: Each Secret's data, by the name an install gives it.
    data: dict[str, dict[str, bytes]] = field(default_factory=dict)


@dataclass
class Candidate:
    """The installation as it will be: its record with the new settings, and their Secrets."""

    state: install.State
    #: The Secrets to make, by the name an install gives them.
    data: dict[str, dict[str, bytes]] = field(default_factory=dict)
    changes: list[dict[str, str | None]] = field(default_factory=list)
    uris: dict[str, install.DatabaseURI] = field(default_factory=dict)
    #: The Secrets that go with nothing in their place, by the name an install gives them.
    dropped: list[str] = field(default_factory=list)

    def change(self, setting: str, before: str | None = None, after: str | None = None) -> None:
        self.changes.append({"setting": setting, "before": before, "after": after})

    def changed(self, service: str) -> bool:
        return any(str(c["setting"]).startswith(f"{service}.") for c in self.changes)

    @property
    def settings(self) -> install.Settings:
        return install.Settings(**self.state.settings)


def fingerprint(payload: bytes | None) -> str | None:
    return f"sha256:{install.sha256_bytes(payload)}" if payload else None


def listed(networks: list[str] | tuple[str, ...]) -> str | None:
    """Networks as one value, and none as null, like every setting that is absent."""
    return ", ".join(networks) or None


# --- Whether Iki answers ------------------------------------------------------------------------


class Availability:
    """How long Iki didn't answer while it was switched, sampled every second."""

    interval = 1.0

    def __init__(self, answers: Callable[[], bool]) -> None:
        self.answers = answers
        self.before = False
        self._down = 0.0
        #: Since when Iki hasn't answered, or None while it does.
        self._since: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> Availability:
        self.before = self.answers()
        self._since = None if self.before else time.monotonic()
        self._thread = threading.Thread(target=self._sample, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

    def _sample(self) -> None:
        while not self._stop.wait(self.interval):
            asked, answered = time.monotonic(), self.answers()
            if not answered:
                self._since = self._since or asked
            elif self._since is not None:
                self._down += time.monotonic() - self._since
                self._since = None

    @property
    def seconds(self) -> int:
        """How long Iki hasn't answered until now, in all."""
        since = self._since
        return round(self._down + (time.monotonic() - since if since is not None else 0))


# --- The change ---------------------------------------------------------------------------------


class ChangeSettings(install.ClusterTools):
    def __init__(
        self,
        args: argparse.Namespace,
        *,
        package: Path,
        paths: install.Paths | None = None,
        runner: install.Runner = install.run_command,
        out: IO[str] = sys.stdout,
    ) -> None:
        self.args = args
        self.package = package
        self.paths = paths or install.Paths()
        self.run = runner
        self.terminal = self.out = out
        self.release, self.dependencies = preflight.read_package(package)
        self.faults = upgrade.drill_faults()
        self.state = self.load()
        self.current = Current()
        self.number = 0

    # -- the installation --

    def load(self) -> install.State:
        state = install.State.load(self.paths.state)
        if state is None or not state.completed_at:
            raise RefusedError(
                "This machine has no completed Iki installation. Install with install.py install "
                "(docs/installer.md)."
            )
        return state

    @property
    def settings(self) -> install.Settings:
        return install.Settings(**self.state.settings)

    @property
    def record(self) -> dict[str, Any]:
        """The change in progress."""
        if self.state.change is None:
            raise InstallError("No change of settings is in progress.")
        return self.state.change

    def save(self) -> None:
        self.state.save(self.paths.state)

    def say(self, message: str) -> None:
        print(message, file=self.out, flush=True)

    @property
    def directory(self) -> Path:
        path: Path = self.paths.state_dir / "changes" / str(self.record["id"])
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    def backups(self) -> backup.Backups:
        return backup.Backups(
            package=self.package, paths=self.paths, runner=self.run, out=self.out,
            state=self.state, operator=f"{backup.OPERATOR} settings by {install.operator()}",
        )  # fmt: skip

    def installer(self, state: install.State, ca_file: Path | None) -> install.Installer:
        """The installer's own steps, on the installation as ``state`` has it."""
        found = install.Installer(
            install.Settings(**state.settings).arguments(ca_file=ca_file), package=self.package,
            paths=self.paths, runner=self.run, out=self.out,
        )  # fmt: skip
        found._state = state
        return found

    def answers(self) -> bool:
        """Whether Iki answers on this machine. Its certificate isn't checked here: an
        expired one may be what the change replaces."""
        connection: http.client.HTTPConnection
        if self.settings.loopback_port is not None:
            connection = http.client.HTTPConnection("127.0.0.1", self.settings.loopback_port)
        else:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            connection = install.LoopbackHTTPS(self.settings.hostname, context)
        connection.timeout = 5
        try:
            connection.request("GET", "/healthz/ready")
            return connection.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    # -- the command --

    def run_command(self) -> int:
        if os.geteuid() != 0 and self.paths.root == Path("/"):
            raise RefusedError("Run it as root, for example with sudo.")
        with install.exclusive(self.paths.lock, out=self.terminal):
            self.state = self.load()
            self.refuse_other_work()
            if self.state.change:
                if self.args.check:
                    raise RefusedError(
                        "An earlier change of settings didn't finish. Run install.py "
                        "change-settings without --check first: it finishes or undoes it."
                    )
                with self.logged():
                    self.recover()
                if not given(self.args):
                    return 0
            elif not given(self.args) and not self.args.check:
                raise RefusedError(
                    "Give the settings to change, or --check to check the ones Iki uses: "
                    "install.py change-settings --help lists them."
                )
            return self.change()

    def refuse_other_work(self) -> None:
        if self.state.upgrade:
            raise RefusedError(
                "An upgrade didn't finish. Run install.py upgrade first: it rolls it back."
            )
        installed = self.state.plan["release"]
        if self.release != installed:
            raise RefusedError(
                f"This package is Iki {self.release['tag']}, and this machine runs "
                f"{installed['tag']}. Run this from {installed['tag']}'s installer package "
                "(docs/installer.md)." + OLD
            )
        chart = self.package / self.release["chart"]
        if not chart.is_file() or install.sha256_file(chart) != self.release["chart_sha256"]:
            raise RefusedError(
                "This package's chart doesn't match its release. Download and verify the "
                "installer archive again (docs/installer.md)." + OLD
            )

    @contextlib.contextmanager
    def logged(self) -> Iterator[None]:
        with upgrade.detached(self.terminal, self.directory / "change.log") as out:
            self.out = out
            try:
                yield
            finally:
                self.out = self.terminal

    def step(self, total: int, title: str, typical: str, action: Callable[[], None]) -> None:
        self.number += 1
        label = f"[{self.number}/{total}] {title}"
        self.say(f"{label} ({typical}) ...")
        started = time.monotonic()
        action()
        self.say(f"{label}: done in {upgrade.took(time.monotonic() - started)}")

    def change(self) -> int:
        self.number = 0
        self.current = self.read_current()
        candidate = self.merge()
        self.check_certificate(candidate)
        if not candidate.changes and not self.args.check:
            self.say("Iki already uses these settings. Nothing to change.")
            return 0
        try:
            revision = self.deployed_revision(self.values(self.state), "changing its settings")
        except InstallError as error:
            raise RefusedError(str(error)) from None
        change_id = f"{datetime.now(UTC).strftime('%Y%m%dt%H%M%Sz')}-{secrets.token_hex(3)}"
        names = {name: f"{name}-{change_id}" for name in candidate.data}
        candidate.state.secret_names = {
            name: kept
            for name, kept in (self.state.secret_names | names).items()
            if name not in candidate.dropped
        }
        self.state.change = {
            "id": change_id,
            "operator": f"{install.operator()} with the Iki installer",
            "started_at": install.stamp(),
            "phase": "checking",
            "changes": candidate.changes,
            "secrets": names,
            "retired": [self.state.secret_name(name) for name in [*names, *candidate.dropped]],
            "helm_revision": revision,
            "was_available": None,
        }
        self.save()
        with self.logged():
            return self.steps(candidate)

    def steps(self, candidate: Candidate) -> int:
        for change in candidate.changes:
            self.say(f"  {describe(change)}")
        total = 1 if self.args.check else 6 if self.state.backup else 5
        try:
            self.step(total, "Check the settings", "about a minute",
                      lambda: self.check(candidate))  # fmt: skip
        except (Exception, KeyboardInterrupt) as error:
            self.trace(error)
            self.forget("refused", error)
            raise RefusedError(f"{explained(error)}{OLD}") from None
        if self.args.check:
            self.forget("checked")
            self.say(
                "The new settings work. Nothing was changed: run this again without --check to "
                "use them."
                if candidate.changes
                else "The settings Iki uses work."
            )
            return 0
        with Availability(self.answers) as sampled:
            self.record["was_available"] = sampled.before
            self.record["phase"] = "switching"
            self.save()
            try:
                self.step(total, "Switch Iki to the new settings", "about a minute",
                          lambda: self.switch(candidate.state))  # fmt: skip
                self.step(total, "Check that Iki works with them", "under a minute",
                          lambda: self.check_health(candidate))  # fmt: skip
            except (Exception, KeyboardInterrupt) as error:
                self.go_back(explained(error), sampled)
        self.commit(candidate, sampled)
        self.finish(total)
        return 0

    # -- the settings now, and as they will be --

    def secret_data(self, name: str) -> dict[str, bytes] | None:
        """A Secret's data, by the name an install gives it."""
        found = self.get("secret", "-n", NAMESPACE, self.state.secret_name(name))
        if found is None:
            return None
        return {key: base64.b64decode(value) for key, value in found.get("data", {}).items()}

    def read_current(self) -> Current:
        settings, found = self.settings, Current()
        wanted = [URI_SECRETS["app"], OBJECT_CREDENTIALS]
        if settings.database == "external":
            wanted += [*URI_SECRETS.values(), DATABASE_CA]
        if settings.tls == "provided":
            wanted.append(install.TLS_SECRET)
        if settings.email_server:
            wanted.append(EMAIL_SECRET)
        for name in dict.fromkeys(wanted):
            data = self.secret_data(name)
            if data is None:
                raise RefusedError(
                    f"The {self.state.secret_name(name)} Secret is missing. Check the installation."
                )
            found.data[name] = data
        for name in (FILES_CA, EMAIL_CA, install.WORKER_CA):
            if (ca := self.secret_data(name)) is not None:
                found.data[name] = ca
        for what, name in URI_SECRETS.items():
            if name in found.data:
                found.uris[what] = found.data[name]["uri"].decode().strip()
        return found

    def merge(self) -> Candidate:
        """The settings with what the options change, checked as far as this machine can."""
        candidate = Candidate(copy.deepcopy(self.state))
        candidate.state.change = None
        services = given(self.args)
        settings = self.settings
        if "database" in services and settings.database != "external":
            raise RefusedError(
                "Iki's database is its own on this machine: it has no such settings."
            )
        if "files" in services and settings.object_store != "external":
            raise RefusedError("Iki's files are kept on this machine: they have no such settings.")
        if "https" in services and settings.tls != "provided":
            raise RefusedError(
                "Iki's HTTPS certificate comes from Let's Encrypt, which renews it by itself."
                if settings.tls == "acme"
                else "This Iki is on this machine alone, without a certificate."
            )
        candidate.uris = {
            what: install.database_uri(uri, f"{URI_SECRETS[what]} Secret's URI")
            for what, uri in self.current.uris.items()
        }
        if "database" in services:
            self.merge_database(candidate)
        if "files" in services:
            self.merge_files(candidate)
        if "https" in services:
            self.merge_https(candidate)
        if "email" in services:
            self.merge_email(candidate)
        if "scanning" in services:
            self.merge_scanning(candidate)
        if {"https", "files"} & services:
            self.merge_worker_ca(candidate)
        # A Secret is made only where its content differs.
        candidate.data = {
            name: data
            for name, data in candidate.data.items()
            if data != self.current.data.get(name)
        }
        state = candidate.state
        state.fingerprint = install.sha256_bytes(
            install.canonical({"settings": state.settings, "release": state.plan["release"]})
        )
        return candidate

    def merge_database(self, candidate: Candidate) -> None:
        args, before = self.args, candidate.uris
        uris = dict(self.current.uris)
        for what in URI_SECRETS:
            path = getattr(args, f"database_{what}_uri_file")
            if path:
                payload = install.read_secret_file(path, f"database {what} URI")
                uris[what] = payload.decode(errors="replace").strip()
        after = install.one_database(uris)
        for what, found in after.items():
            if found.role != before[what].role:
                raise RefusedError(
                    f"The database {what} URI names the role {found.role}, and Iki was installed "
                    f"with {before[what].role}. The roles keep their names: change the password."
                )
            candidate.data[URI_SECRETS[what]] = {"uri": uris[what].encode()}
        old, new = before["app"], after["app"]
        if new.host != old.host:
            candidate.change("database.address", old.host, new.host)
        if new.database != old.database:
            candidate.change("database.name", old.database, new.database)
        for what in URI_SECRETS:
            if login(uris[what]) != login(self.current.uris[what]):
                candidate.change(f"database.{what}_login", SET, SET)
        ca = self.current.data[DATABASE_CA]["ca.crt"]
        if args.database_ca_file:
            given_ca = install.read_public_file(args.database_ca_file, "database CA")
            if given_ca != ca:
                candidate.change("database.ca", fingerprint(ca), fingerprint(given_ca))
                candidate.data[DATABASE_CA], ca = {"ca.crt": given_ca}, given_ca
        networks = list(args.database_network) or list(self.settings.database_networks)
        if sorted(networks) != sorted(self.settings.database_networks):
            candidate.change(
                "database.networks", listed(self.settings.database_networks), listed(networks)
            )
            self.replace(candidate, database_networks=networks)
        candidate.uris = after
        candidate.state.steps["database"] = candidate.state.steps.get("database", {}) | {
            "ca_sha256": install.sha256_bytes(ca),
            "networks": networks,
            "ports": sorted({found.port for found in after.values()}),
        }

    def merge_files(self, candidate: Candidate) -> None:
        args, settings = self.args, self.settings
        endpoint = (args.object_endpoint or settings.object_endpoint).rstrip("/")
        region = args.object_region or settings.object_region
        networks = list(args.object_network) or list(settings.object_networks)
        if endpoint != settings.object_endpoint:
            candidate.change("files.endpoint", settings.object_endpoint, endpoint)
        if region != settings.object_region:
            candidate.change("files.region", settings.object_region, region)
        if sorted(networks) != sorted(settings.object_networks):
            candidate.change("files.networks", listed(settings.object_networks), listed(networks))
        if args.object_credentials_file:
            data = install.object_credentials_data(
                install.read_object_credentials(args.object_credentials_file)
            )
            if data != self.current.data[OBJECT_CREDENTIALS]:
                candidate.change("files.credentials", SET, SET)
                candidate.data[OBJECT_CREDENTIALS] = data
        if args.object_ca_file:
            ca = install.read_public_file(args.object_ca_file, "object store CA")
            self.trust(candidate, "files.ca", ca)
        self.replace(
            candidate, object_endpoint=endpoint, object_region=region, object_networks=networks
        )
        candidate.state.steps["objects"] = candidate.state.steps.get("objects", {}) | {
            "endpoint": endpoint,
            "region": region,
        }

    def merge_https(self, candidate: Candidate) -> None:
        certificate = install.read_public_file(self.args.certificate, "certificate")
        key = install.read_secret_file(self.args.private_key, "private key")
        data = {"tls.crt": certificate, "tls.key": key}
        before = self.current.data[install.TLS_SECRET]
        detail: dict[str, Any] = {"certificate_sha256": install.sha256_bytes(certificate)}
        if data != before:
            candidate.change(
                "https.certificate", fingerprint(before["tls.crt"]), fingerprint(certificate)
            )
            candidate.data[install.TLS_SECRET] = data
        if self.args.ca_file:
            ca = install.read_public_file(self.args.ca_file, "CA")
            detail["ca_sha256"] = install.sha256_bytes(ca)
            kept = self.kept_ca()
            old = kept.read_bytes() if kept else None
            if ca != old:
                candidate.change("https.ca", fingerprint(old), fingerprint(ca))
            if self.settings.object_store == "bundled":
                # Iki's pods reach its own store by the same certificate.
                candidate.data[FILES_CA] = {"ca.crt": ca}
        candidate.state.steps["tls"] = candidate.state.steps.get("tls", {}) | detail

    def merge_worker_ca(self, candidate: Candidate) -> None:
        """The backend worker trusts the CAs of the services it reaches (ADR 0402): Iki's
        certificate's, and an external store's, which the changes may replace."""
        if self.get("secret", "-n", NAMESPACE, install.WORKER_TOKEN) is None:
            return
        kept = self.kept_ca()
        web = None
        if self.args.ca_file:
            web = install.read_public_file(self.args.ca_file, "CA")
        elif kept is not None:
            web = kept.read_bytes()
        objects = None
        if self.settings.object_store == "external":
            found = candidate.data.get(FILES_CA) or self.current.data.get(FILES_CA)
            objects = found["ca.crt"] if found else None
        bundle = install.worker_ca(candidate.settings, web, objects, self.public_roots)
        if bundle is not None:
            candidate.data[install.WORKER_CA] = {"ca.crt": bundle}

    def merge_email(self, candidate: Candidate) -> None:
        args, settings = self.args, self.settings
        before_ca = self.current.data.get(EMAIL_CA, {}).get("ca.crt")
        if args.no_email:
            if settings.email_server:
                candidate.change("email.server", settings.email_server, None)
                candidate.dropped += [EMAIL_SECRET, *([EMAIL_CA] if before_ca else [])]
                self.replace(candidate, email_server=None, email_from=None, email_networks=())
                candidate.state.steps.pop("email", None)
            return
        server = args.email_server or settings.email_server
        sender = args.email_from or settings.email_from
        if not server or not sender:
            raise RefusedError(
                "Iki sends no email yet. Give --email-url-file and --email-from to turn it on."
            )
        scheme = server.split("://", 1)[0]
        networks = list(args.email_network) or list(settings.email_networks)
        if scheme == "smtp" and not networks:
            raise RefusedError(
                "Give --email-network with --email-allow-plaintext: the relay's network."
            )
        if scheme == "smtp" and args.email_ca_file:
            raise RefusedError("An smtp:// relay has no certificate: leave out --email-ca-file.")
        if server != settings.email_server:
            candidate.change("email.server", settings.email_server, server)
        if args.email_url_file:
            payload, found = install.read_mail_server(args.email_url_file)
            before = self.current.data.get(EMAIL_SECRET, {}).get("url")
            if payload != before:
                candidate.data[EMAIL_SECRET] = {"url": payload}
                old_login = login(before.decode()) if before else ("", "")
                had, has = bool(old_login[0]), bool(found.login)
                if (has and login(payload.decode()) != old_login) or had != has:
                    candidate.change("email.login", SET if had else None, SET if has else None)
        if sender != settings.email_from:
            candidate.change("email.from", settings.email_from, sender)
        if sorted(networks) != sorted(settings.email_networks):
            candidate.change("email.networks", listed(settings.email_networks), listed(networks))
        ca = before_ca
        if args.email_ca_file:
            ca = install.read_public_file(args.email_ca_file, "email CA")
            self.trust(candidate, "email.ca", ca, EMAIL_CA)
        elif scheme == "smtp" and before_ca:
            # A relay without TLS has no CA: the old one goes.
            candidate.change("email.ca", fingerprint(before_ca), None)
            candidate.dropped.append(EMAIL_CA)
            ca = None
        self.replace(candidate, email_server=server, email_from=sender, email_networks=networks)
        candidate.state.steps["email"] = {
            "completed_at": install.stamp(),
            **candidate.state.steps.get("email", {}),
            "server": server,
            "test_to": args.email_test_to,
            "ca_sha256": install.sha256_bytes(ca) if ca else None,
            "unencrypted": scheme == "smtp",
        }

    def merge_scanning(self, candidate: Candidate) -> None:
        """The scan ceiling and what happens above it: the scanner and Iki's pods take them
        from the chart's values, with no Secret and nothing outside the cluster to check."""
        args, settings = self.args, self.settings
        limit = args.scan_max_bytes or settings.scan_max_bytes
        policy = args.scan_oversize_policy or settings.scan_oversize_policy
        if limit != settings.scan_max_bytes:
            candidate.change("scanning.max_bytes", str(settings.scan_max_bytes), str(limit))
        if policy != settings.scan_oversize_policy:
            candidate.change("scanning.oversize_policy", settings.scan_oversize_policy, policy)
        self.replace(candidate, scan_max_bytes=limit, scan_oversize_policy=policy)
        if "file_scanning" in candidate.state.plan:
            candidate.state.plan["file_scanning"] |= {"max_bytes": limit, "oversize_policy": policy}

    def trust(self, candidate: Candidate, setting: str, ca: bytes, secret: str = FILES_CA) -> None:
        """A service's CA, in the Secret Iki's pods read it from."""
        before = self.current.data.get(secret, {}).get("ca.crt")
        if ca != before:
            candidate.change(setting, fingerprint(before), fingerprint(ca))
            candidate.data[secret] = {"ca.crt": ca}

    @staticmethod
    def replace(candidate: Candidate, **changes: Any) -> None:  # noqa: ANN401 - settings' fields
        found = dataclasses.replace(candidate.settings, **changes)
        candidate.state.settings = json.loads(json.dumps(found.record()))

    # -- checks --

    def kept_ca(self) -> Path | None:
        """The CA an install or an earlier change kept for Iki's HTTPS certificate."""
        path = self.paths.iki_etc / "ca.pem"
        return path if path.is_file() else None

    def check_certificate(self, candidate: Candidate) -> None:
        """Iki's own certificate, before anything is made: its chain, names, dates and key."""
        if not self.args.certificate:
            return
        settings = self.settings
        names = [settings.hostname]
        ca = self.args.ca_file or self.kept_ca()
        if settings.object_hostname:
            names.append(settings.object_hostname)
        problem = preflight.certificate_problem(
            self.args.certificate, self.args.private_key, ca, names
        )
        if problem:
            raise RefusedError(problem + OLD)
        pods = candidate.data.get(FILES_CA) or self.current.data.get(FILES_CA)
        if settings.object_store == "bundled" and pods and not self.signs(pods["ca.crt"]):
            raise RefusedError(
                "Iki's own pods reach its files through this certificate, and don't trust the CA "
                "that signed it. Give that CA with --ca-file." + OLD
            )
        warning = preflight.expires_soon(
            preflight.certificate_expiry(self.args.certificate), datetime.now(UTC)
        )
        if warning:
            self.say(f"  Warning: the new HTTPS certificate is good, but close to its end. "
                     f"{warning}")  # fmt: skip

    def signs(self, ca: bytes) -> bool:
        """Whether this CA alone, without the public ones, vouches for the certificate."""
        path = self.paths.state_dir / f".pods-ca-{os.getpid()}.pem"
        install.write_private(path, ca)
        leaf = str(self.args.certificate.absolute())
        try:
            return (
                self.run(
                    "openssl", "verify", "-no-CApath", "-no-CAstore", "-CAfile", str(path),
                    "-untrusted", leaf, leaf, check=False, timeout=10,
                ).returncode == 0
            )  # fmt: skip
        finally:
            path.unlink(missing_ok=True)

    def values(self, state: install.State) -> dict[str, Any]:
        return self.release_values(state, self.release, self.backups().key_versions())

    def make_secrets(self, candidate: Candidate) -> None:
        for name, data in candidate.data.items():
            kind = "kubernetes.io/tls" if name == install.TLS_SECRET else "Opaque"
            self.create_secret(candidate.state.secret_name(name), data, kind)

    def create_secret(self, name: str, data: dict[str, bytes], kind: str = "Opaque") -> None:
        payload = json.dumps(install.secret(name, data, kind)).encode()
        try:
            self.kubectl("create", "-f", "-", stdin=payload)
        except InstallError:
            # What kubectl says of a Secret can quote it.
            raise InstallError("The new settings couldn't be stored in the cluster.") from None

    def check(self, candidate: Candidate) -> None:
        """The new settings, from a pod that has them and nothing of the old ones'."""
        self.make_secrets(candidate)
        settings = candidate.settings
        everything = not candidate.changes
        database = settings.database == "external" and (everything or candidate.changed("database"))
        files = settings.object_store == "external" and (everything or candidate.changed("files"))
        # A test message goes wherever the operator asked for one, and with every change of
        # the mail server's settings but turning it off.
        email = bool(settings.email_server) and bool(self.args.email_test_to)
        if not database and not files and not email:
            return
        path = self.directory / "values.json"
        install.write_private(path, json.dumps(self.values(candidate.state), indent=2).encode())
        proof = candidate.changed("database")
        with self.held(candidate) if proof else contextlib.nullcontext(None) as held:
            problem = self.probe(
                self.package / self.release["chart"], path,
                candidate.uris if database or files else {},
                build=lambda template: self.check_pod(template, candidate),
                inspect=lambda: self.inspect(
                    candidate, held, database=database, files=files, email=email
                ),
            )  # fmt: skip
        if problem:
            raise InstallError(problem)

    def check_pod(self, template: dict[str, Any], candidate: Candidate) -> dict[str, Any]:
        """Iki's web pod with the new settings, idle, and the other roles' connections."""
        return install.settings_check_pod(template, [
            {
                "name": f"IKI_DATABASE_{what.upper()}_URL",
                "valueFrom": {
                    "secretKeyRef": {
                        "name": candidate.state.secret_name(URI_SECRETS[what]),
                        "key": "uri",
                    }
                },
            }
            for what in candidate.uris
            if what != "app"
        ])  # fmt: skip

    def inspect(
        self,
        candidate: Candidate,
        held: Held | None,
        *,
        database: bool,
        files: bool,
        email: bool = False,
    ) -> str:
        point = self.backups().latest_marker() if held and not held.by else None
        to = self.args.email_test_to
        arguments = [
            *(["--database"] if database else []),
            *(["--files"] if files else []),
            *(["--lock", str(held.key)] if held and held.by else []),
            *(["--marker", point["marker"]] if point else []),
            *(["--email-to", to, "--operator", install.operator()] if email else []),
        ]
        ran = self.kubectl(
            "exec", "-n", NAMESPACE, install.CHECK_RELEASE, "-c", "web", "--",
            "iki-server", "check_settings", *arguments, timeout=900, check=False,
        )  # fmt: skip
        try:
            report = backup.json_line(ran.stdout, "problems", "identity")
        except InstallError:
            return "The check of the new settings stopped before it finished."
        settings, uris = candidate.settings, candidate.uris
        words = {what: found.role for what, found in uris.items()} | {
            "address": uris["app"].host,
            "endpoint": settings.object_endpoint,
            "bucket": settings.bucket,
        }
        problems = [
            PROBLEMS.get(found["code"], "The check failed for a reason Iki doesn't recognize.")
            .format(**words, detail=found["detail"] or "unknown")
            for found in report["problems"]
            if found["code"] not in install.EMAIL_PROBLEMS
        ]  # fmt: skip
        problems += install.email_problems(report, settings, to or "")
        if held and not any(p["code"] in {"not_iki", "database_unexpected"}
                            for p in report["problems"]):  # fmt: skip
            problems += self.same_database(candidate, held, point, report)
        if not problems and database:
            candidate.state.steps["database"]["identity"] = report["identity"]
        return " ".join(problems)

    # -- the same database --

    @contextlib.contextmanager
    def held(self, candidate: Candidate) -> Iterator[Held]:
        """A lock in the database Iki uses now, from a pod with its present connections and
        network policies, for as long as the new ones are checked. Without the old logins,
        the new ones are tried at the old address."""
        key = secrets.randbits(62)
        uris = [self.current.uris[what] for what in URI_SECRETS]
        moved = {"database.address", "database.name"}
        if any(c["setting"] in moved for c in candidate.changes):
            old = urllib.parse.urlsplit(uris[0])
            address = old.netloc.rpartition("@")[2]
            for found in candidate.uris.values():
                parts = urllib.parse.urlsplit(found.uri)
                user = parts.netloc.rpartition("@")[0]
                uris.append(
                    urllib.parse.urlunsplit(
                        parts._replace(netloc=f"{user}@{address}", path=old.path)
                    )
                )
        ca = self.current.data[DATABASE_CA]["ca.crt"]
        new_ca = candidate.data.get(DATABASE_CA, {}).get("ca.crt", b"")
        data = {f"uri-{number}": uri.encode() for number, uri in enumerate(dict.fromkeys(uris))}
        self.release_hold()
        try:
            self.create_secret(HOLD, data | {"ca.crt": ca + b"\n" + new_ca})
            pod = hold_pod(self.state.plan["release"]["server_image"], len(data), key)
            self.kubectl("create", "-f", "-", stdin=json.dumps(pod).encode())
            said: list[str] = []

            def answered() -> bool:
                text = self.kubectl("-n", NAMESPACE, "logs", HOLD).stdout.decode().split()
                if text and text[0] in {"held", "none"}:
                    said[:] = text
                return bool(said)

            self.wait_until("the connection to the database Iki uses now", answered, 600, 1)
            yield Held(key, said[0] == "held", said[1:])
        finally:
            self.release_hold()

    def release_hold(self) -> None:
        for kind in ("pod", "secret"):
            self.kubectl("-n", NAMESPACE, "delete", kind, HOLD, "--ignore-not-found", "--wait",
                         "--timeout=90s", timeout=100)  # fmt: skip

    def same_database(
        self,
        candidate: Candidate,
        held: Held,
        point: dict[str, str] | None,
        report: dict[str, Any],
    ) -> list[str]:
        """Why this may not be the database Iki uses now, or nothing: how it was told is
        recorded with the change.

        While the old one answers, a lock held there decides. Otherwise the latest recovery
        point's marker does: an older copy lacks it. Without a point, PostgreSQL's system
        identifier decides for an unchanged address alone, where Iki's own settings already
        name this server: a copy made from the server's storage has the same identifier."""
        old = install.database_uri(self.current.uris["app"], "database Iki uses now")
        new = candidate.uris["app"]
        if not held.by and set(held.failures) & {"unexpected", "pooler"}:
            return [
                f"Iki couldn't ask the database it uses now, at {old.host}, whether {new.host} is "
                "the same one: it answered with an error. Try again in a few minutes."
            ]
        if held.by:
            if report["lock_seen"]:
                self.record["same_database"] = "lock"
                return []
            return [
                f"{new.host} isn't the database Iki uses now, which still answers at {old.host}: "
                "it's a copy or another database, and Iki would lose what it writes meanwhile."
                + MOVE
            ]
        why = f"{old.host} doesn't answer"
        for word, reason in GONE.items():
            if set(held.failures) <= {"auth", word}:
                why = f"{old.host} {reason}"
        if point is not None:
            if report["marker_found"]:
                self.record["same_database"] = "marker"
                return []
            return [
                f"The database at {new.host} doesn't have Iki's latest recovery point, "
                f"{point['id']}, so it's an older copy or another database. Iki can't ask the "
                f"one it uses now, because {why}. Give the database that holds Iki's latest data."
            ]
        known = (self.state.steps.get("database") or {}).get("identity") or {}
        found = report["identity"]
        same_address = (new.host, new.database) == (old.host, old.database)
        if (
            same_address
            and known.get("system_identifier")
            and known.get("deployment_id")
            and all(known[key] == found.get(key) for key in ("system_identifier", "deployment_id"))
        ):
            self.record["same_database"] = "system_identifier"
            return []
        return [
            f"Iki can't tell whether {new.host} is the database it uses now, because {why} and "
            "there is no recovery point to compare with. Make an old login work again until this "
            "command has finished."
        ]

    # -- the switch --

    def switch(self, state: install.State) -> None:
        settings = install.Settings(**state.settings)
        if settings.object_store == "bundled" and install.TLS_SECRET in self.record["secrets"]:
            self.serve_files(state)
        path = self.directory / "values.json"
        install.write_private(path, json.dumps(self.values(state), indent=2).encode())
        # The chart's hooks migrate the database: a change of settings has nothing to
        # migrate. --force-conflicts takes back what an operator scaled, as an upgrade does.
        self.helm(
            "upgrade", RELEASE, str(self.package / self.release["chart"]), "--namespace",
            NAMESPACE, "--values", str(path), "--no-hooks", "--wait", "--timeout", "15m",
            "--force-conflicts", timeout=1000,
        )  # fmt: skip

    def serve_files(self, state: install.State) -> None:
        """The bundled store's address serves the certificate this state names: its Ingress
        is the installer's own, outside the Helm release."""
        objects = install.objects_manifests(
            install.Settings(**state.settings), "", "", None,
            state.secret_name(install.TLS_SECRET),
        )  # fmt: skip
        self.apply(*(o for o in objects if o["kind"] == "Ingress"))

    def check_health(self, candidate: Candidate) -> None:
        ca = self.args.ca_file if self.args.certificate else None
        installer = self.installer(candidate.state, ca or self.kept_ca())
        if install.TLS_SECRET in self.record["secrets"]:
            leaf = ssl.PEM_cert_to_DER_cert(first_certificate(self.args.certificate))
            names = [n for n in (self.settings.hostname, self.settings.object_hostname) if n]
            for name in names:
                self.wait_until(
                    f"{name} to serve the new certificate",
                    functools.partial(self.serves, name, leaf),
                    timeout=120,
                    interval=2,
                )
        installer.check_readiness()
        if self.faults is not None and (failure := self.faults.at("settings")):
            raise InstallError(failure)

    def serves(self, name: str, leaf: bytes) -> bool:
        """Whether this machine serves this certificate for a name."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        connection = install.LoopbackHTTPS(name, context)
        try:
            connection.connect()
            return bool(connection.sock.getpeercert(binary_form=True) == leaf)
        except OSError:
            return False
        finally:
            connection.close()

    # -- going back --

    def go_back(self, message: str, sampled: Availability) -> None:
        """The old settings, whatever state their logins are in: only Helm and Kubernetes."""
        self.trace(sys.exception())
        self.say(f"The change failed: {message}")
        self.say("Putting the old settings back ...")
        try:
            self.undo(wait=bool(self.record["was_available"]))
        except (Exception, KeyboardInterrupt) as again:
            raise AttentionError(
                f"Putting the old settings back didn't finish: {explained(again)} Run "
                "install.py change-settings again to finish it."
            ) from None
        self.record["unavailable_seconds"] = sampled.seconds
        self.settle("rolled_back", message)

    def trace(self, error: BaseException | None) -> None:
        """An unexpected error's traceback, for support: in the change's log only."""
        if not isinstance(error, InstallError | KeyboardInterrupt | None) and isinstance(
            self.out, upgrade.Tee
        ):
            traceback.print_exception(error, file=self.out.log)

    def undo(self, *, wait: bool) -> None:
        record = self.record
        record["phase"] = "undoing"
        self.save()
        status = json.loads(self.helm("status", RELEASE, "-n", NAMESPACE, "-o", "json").stdout)
        if (int(status["version"]), status["info"]["status"]) != (
            record["helm_revision"], "deployed",
        ):  # fmt: skip
            self.helm(
                "rollback", RELEASE, str(record["helm_revision"]), "--namespace", NAMESPACE,
                "--no-hooks", *(["--wait"] if wait else []), "--timeout", "10m",
                "--force-conflicts", timeout=700,
            )  # fmt: skip
        settings = self.settings
        if settings.object_store == "bundled" and install.TLS_SECRET in record["secrets"]:
            self.serve_files(self.state)
        self.remove_leftovers()
        if wait:
            self.wait_until("Iki to answer", self.answers, timeout=600)

    def remove_leftovers(self) -> None:
        self.remove_database_check()
        self.release_hold()
        self.delete_secrets(list(self.record["secrets"].values()))

    def delete_secrets(self, names: list[str]) -> None:
        if names:
            self.kubectl("-n", NAMESPACE, "delete", "secret", *names, "--ignore-not-found")

    def forget(self, result: str, error: BaseException | None = None) -> None:
        """A change that never reached Iki: what the check made goes, and so does its record."""
        try:
            self.remove_leftovers()
        except InstallError as again:
            raise AttentionError(
                f"{error or 'The settings work.'} The check's Secrets couldn't be removed: "
                f"{again} Run install.py change-settings again to remove them.{OLD}"
            ) from None
        if result == "refused":
            self.state.event(
                "settings_refused", operator=install.operator(),
                settings=[c["setting"] for c in self.record["changes"]],
                message=explained(error or InstallError("")),
            )  # fmt: skip
        else:
            shutil.rmtree(self.directory, ignore_errors=True)
        self.state.change = None
        self.save()

    def settle(self, result: str, message: str) -> None:
        """Iki has its old settings again: say how it is, record it, and stop."""
        answers = self.answers()
        self.record["message"] = message
        recorded = answers and self.tell_iki(result)
        self.close(result, recorded)
        if answers:
            down = self.state.changes[-1]["unavailable_seconds"]
            state = "Iki has its old settings back and works. " + (
                f"It was unavailable for {upgrade.took(down)}." if down else "It stayed available."
            )
        elif self.state.changes[-1].get("was_available"):
            state = "Iki has its old settings back, but doesn't answer. Check that they still work."
        else:
            state = (
                "Iki has its old settings back. They had already stopped working before this "
                "change, so Iki doesn't answer: correct the new settings and run this again."
            )
        raise UndoneError(f"{state} Why the change failed: {message}")

    def recover(self) -> None:
        """A change that was interrupted: finished if Iki had the new settings, else undone.
        With new settings to try next, nothing waits for the old ones to work."""
        record = self.record
        started = upgrade.local_time(record["started_at"])
        if record["phase"] == "finishing":
            self.say(f"A change of settings started {started} wasn't fully recorded. Finishing it.")
            self.finish(4 if self.state.backup else 3)
            return
        self.say(f"A change of settings started {started} didn't finish. Undoing it ...")
        fresh = bool(given(self.args))
        switched = record["phase"] != "checking"
        try:
            self.undo(wait=bool(record["was_available"]) and not fresh)
        except InstallError as error:
            raise AttentionError(
                f"Undoing it didn't finish: {error} If the old settings no longer work, run this "
                "again with ones that do."
            ) from None
        if switched:
            self.record["message"] = "The change was interrupted."
            self.close("rolled_back", self.answers() and self.tell_iki("rolled_back"))
        else:
            self.state.change = None
            self.save()
        if fresh:
            self.say("It's undone.")
        else:
            self.say(
                "It's undone: Iki has its old settings back and works."
                if self.answers()
                else "It's undone: Iki has its old settings back, but doesn't answer. Run this "
                "again with settings that work."
            )

    # -- recording --

    def commit(self, candidate: Candidate, sampled: Availability) -> None:
        """The installation has the new settings, in one write."""
        record = self.record
        record["phase"] = "finishing"
        record["unavailable_seconds"] = sampled.seconds
        if self.args.certificate and self.args.ca_file:
            record["ca_pem"] = install.read_public_file(self.args.ca_file, "CA").decode()
        record["finished_at"] = install.stamp()
        if install.Settings(**candidate.state.settings).email_scheme == "smtp":
            record["email_unencrypted"] = UNENCRYPTED
        state = candidate.state
        state.change = record
        state.event(
            "settings_changed", operator=install.operator(),
            settings=[c["setting"] for c in record["changes"]],
        )  # fmt: skip
        self.state = state
        self.save()

    def finish(self, total: int) -> None:
        record = self.record
        self.step(total, "Record the change", "a few seconds", self.write_records)
        if self.state.backup:
            self.step(total, "Take a recovery point with the new settings",
                      "about a minute, longer with many new files", self.take_point)  # fmt: skip
        self.step(total, "Remove the old settings", "a few seconds", self.remove_old)
        self.close("changed", bool(record.get("told")))
        self.say(summary(record))

    def write_records(self) -> None:
        record = self.record
        if pem := record.pop("ca_pem", None):
            path = self.paths.iki_etc / "ca.pem"
            install.write_private(path, pem.encode(), 0o644)
            self.state.files[str(path)] = install.sha256_bytes(pem.encode())
        if not record.get("told"):
            record["told"] = self.tell_iki("changed")
        self.save()

    def tell_iki(self, result: str) -> bool:
        """Record the change in Iki's audit log. Its receipt keeps it either way."""
        record = self.record
        report = {
            "schema_version": 1,
            "result": result,
            "operator": record["operator"],
            "started_at": record["started_at"],
            "finished_at": record.get("finished_at") or install.stamp(),
            "changes": record["changes"],
            "same_database": record.get("same_database"),
            "unavailable_seconds": record.get("unavailable_seconds"),
            "message": record.get("message"),
        }
        try:
            self.kubectl(
                "exec", "-i", "-n", NAMESPACE, f"deploy/{RELEASE}-web", "-c", "web", "--",
                "iki-server", "record_settings_change", "--report", "-",
                stdin=json.dumps(report).encode(), timeout=300,
            )  # fmt: skip
        except InstallError as error:
            self.say(
                f"  Iki couldn't record the change in its audit log: {error} The installer's "
                "receipt keeps the record; keep it with your change records."
            )
            return False
        return True

    def take_point(self) -> None:
        """A failed point leaves the change in place: the hourly backup tries again."""
        record = self.record
        if record.get("point"):
            return
        manager = self.backups()
        before = manager.latest_marker()
        try:
            point = manager.run_backup()
            record["point"] = {"id": point["id"], "result": "ok"}
        except InstallError as error:
            record["point"] = {"result": "failed", "message": str(error)[:1000]}
            latest = (
                f"The latest one, {before['id']}, was made with the old settings."
                if before
                else "There is none yet."
            )
            self.say(
                f"  Warning: the recovery point failed: {error} {latest} The hourly backup tries "
                "again with the new settings; install.py backup status shows how it goes."
            )
        self.save()

    def remove_old(self) -> None:
        try:
            self.delete_secrets(self.record["retired"])
        except InstallError as error:
            raise AttentionError(
                f"Iki uses the new settings, but the old ones couldn't be removed: {error} Run "
                "install.py change-settings again to remove them."
            ) from None

    def close(self, result: str, recorded: bool) -> None:
        """The change's receipt and its line in the installation record."""
        record = self.record
        finished = record.get("finished_at") or install.stamp()
        path = self.paths.receipts / f"change-{record['id']}.json"
        kept = {k: v for k, v in record.items() if k not in {"phase", "told", "ca_pem"}}
        receipt = {
            "schema_version": install.SCHEMA_VERSION,
            "kind": "iki-settings-receipt",
            "installation_id": self.state.installation_id,
            "machine": socket.gethostname(),
            "result": result,
            "change": kept | {"finished_at": finished, "recorded_in_iki": recorded},
            "release": self.release,
            "settings": self.state.settings,
        }
        payload = json.dumps(receipt, indent=2).encode() + b"\n"
        # An interruption between the receipt and the record writes the same one again.
        install.write_private(path, payload, 0o400)
        self.state.changes.append(
            {
                "id": record["id"],
                "settings": [c["setting"] for c in record["changes"]],
                "result": result,
                "was_available": record["was_available"],
                "unavailable_seconds": record.get("unavailable_seconds"),
                "started_at": record["started_at"],
                "finished_at": finished,
                "receipt": {"path": str(path), "sha256": install.sha256_bytes(payload)},
            }
        )
        self.state.change = None
        self.save()
        self.say(f"Receipt: {path}")


@dataclass(frozen=True)
class Held:
    """The lock in the database Iki uses now, or why no login reached it."""

    key: int
    by: bool
    failures: list[str]


def hold_pod(image: str, connections: int, key: int) -> dict[str, Any]:
    """A pod with the connections Iki has now, under the running release's own policies."""
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": HOLD,
            "namespace": NAMESPACE,
            "labels": {
                "app.kubernetes.io/name": "iki",
                "app.kubernetes.io/instance": RELEASE,
                # The chart's egress policy lets maintenance pods reach the database.
                "app.kubernetes.io/component": "maintenance",
                backup.JOB_LABEL: "settings",
            },
        },
        "spec": {
            "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 2,
            "activeDeadlineSeconds": 1800,
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 10001,
                "runAsGroup": 10001,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "hold",
                    "image": image,
                    "command": ["python", "-IB", "-m", "iki_server.database_check", "hold",
                                str(key)],
                    "env": [
                        {"name": "IKI_DB_SSLROOTCERT", "value": "/etc/iki-hold/ca.crt"},
                        *(
                            {
                                "name": f"IKI_HOLD_URL_{number}",
                                "valueFrom": {
                                    "secretKeyRef": {"name": HOLD, "key": f"uri-{number}"}
                                },
                            }
                            for number in range(connections)
                        ),
                    ],
                    "volumeMounts": [
                        {"name": "ca", "mountPath": "/etc/iki-hold", "readOnly": True}
                    ],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "resources": {
                        "requests": {"cpu": "50m", "memory": "64Mi"},
                        "limits": {"memory": "256Mi"},
                    },
                }
            ],
            "volumes": [
                {
                    "name": "ca",
                    "secret": {
                        "secretName": HOLD,
                        "defaultMode": 0o444,
                        "items": [{"key": "ca.crt", "path": "ca.crt"}],
                    },
                }
            ],
        },
    }  # fmt: skip


def login(uri: str) -> tuple[str, str]:
    """What a URI says besides its address and database: the login, and any options."""
    parts = urllib.parse.urlsplit(uri)
    return parts.netloc.rpartition("@")[0], parts.query


def first_certificate(path: Path) -> str:
    """A PEM file's first certificate: the server's own."""
    end = "-----END CERTIFICATE-----"
    text = path.read_text("ascii", "ignore")
    return text[text.index("-----BEGIN CERTIFICATE-----") : text.index(end) + len(end)] + "\n"


def describe(change: dict[str, Any]) -> str:
    """One change in words, without what is secret."""
    words = WORDS[change["setting"]]
    words = words[0].upper() + words[1:]
    if SET in (change["before"], change["after"]):
        # A login or key: whether there is one, never what it is.
        if change["before"] != change["after"]:
            return f"{words}: {'set' if change['after'] else 'removed'}"
        return f"{words}: replaced"
    none = "off" if change["setting"] == "email.server" else "none"
    return f"{words}: {change['before'] or none} → {change['after'] or none}"


def summary(record: dict[str, Any]) -> str:
    """What changed, and what people noticed."""
    lines = ["Iki uses the new settings:", *(f"  {describe(c)}" for c in record["changes"])]
    if note := record.get("email_unencrypted"):
        lines.append(note)
    down = upgrade.took(record["unavailable_seconds"])
    if not record["was_available"]:
        lines.append(f"Iki wasn't answering when the switch began, and answered after {down}.")
    elif record["unavailable_seconds"]:
        lines.append(f"Iki was unavailable for {down} while it switched.")
    else:
        lines.append("Iki stayed available while it switched.")
    lines.append("Delete the files you gave the new passwords and keys in.")
    return "\n".join(lines)


def main(args: argparse.Namespace, package: Path) -> int:
    return ChangeSettings(args, package=package).run_command()

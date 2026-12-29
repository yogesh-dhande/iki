# ruff: noqa: T201 - the CLI reports progress and results on stdout.
"""One command upgrades an installer-managed Iki to the next release (ADR 0360, slice 4).

Run ``install.py upgrade`` as root from the next release's extracted package, verified as
for an install (docs/installer.md). It:

1. checks the package: its chart and server image are the release manifest's, from the
   same publisher as the installed release, and a later release;
2. asks the candidate build whether the live database can move to it in one hop
   (``deployment_preflight``, ADR 0350), and refuses a longer jump with the release to
   take first. A release of an LTS line moves to the next line's in one hop (ADR 0394),
   by the LTS lines the candidate build lists, which must be its release manifest's;
3. pauses changes in Iki (read-only mode), takes a recovery point and proves it restores
   with the restore test, whose signed evidence is the chart's upgrade gate (ADR 0344);
4. upgrades k3s and the bundled components the release pins anew, if any;
5. upgrades the Helm release, whose migration Job checks the preflight and the evidence
   again before it changes the database, and waits for Iki to be healthy;
6. installs the timers' package, records the upgrade, reopens Iki and takes the first
   point of the new release.

If the upgrade fails once the migration Job may have run, it is rolled back: Iki's services
stop, the database is restored from the point when the migration began, the previous
release starts, its data is checked, and the rollback is recorded with what the failed
attempt wrote. An upgrade interrupted midway is rolled back the next time the command runs.
There is no way around the recovery point here: the chart's emergency override is an
operator's decision with Helm, documented in docs/disaster-recovery.md, not an option.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import sys
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, cast

from . import backup, install, preflight, systemd

InstallError = install.InstallError
NAMESPACE = install.NAMESPACE
RELEASE = install.RELEASE
OPERATOR = backup.OPERATOR
#: The database a rollback restores into, and the name the failed one is kept under until
#: the rollback has checked the restored one.
ROLLBACK_DATABASE = "iki_rollback"
EXPIRE_RESTORED_LEASES = """
UPDATE public.iki_job SET lease_token = NULL, lease_expires_at = statement_timestamp()
WHERE lease_token IS NOT NULL;
UPDATE public.iki_setup_build SET lease_token = NULL, lease_expires_at = statement_timestamp()
WHERE lease_token IS NOT NULL;
"""
FAILED_DATABASE = "iki_failed_upgrade"
PREFLIGHT_POD = "iki-upgrade-preflight"
#: Cron jobs that write: held while the upgrade runs, like the backups.
CRONJOBS = ("iki-maintenance", "iki-backup-health")
#: How many of the failed attempt's audit events its rollback's record keeps.
ATTEMPT_EVENTS = 100
TAG = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)(?:-([0-9A-Za-z.-]+))?")
K3S = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)\+k3s([0-9]+)")

#: The stage an interrupted upgrade was in, from the phase it recorded.
PHASE_STAGES = {
    "checking": "preflight",
    "paused": "pause",
    "point": "point",
    "restore_test": "restore_test",
    "components": "components",
    "stopping": "pause",
    "applying": "iki",
    "health": "health",
}
#: What a stage was doing, for "The upgrade stopped while ...".
STAGES = {
    "check": "checking the new release",
    "preflight": "checking that Iki can move to the new release",
    "pause": "pausing changes in Iki",
    "point": "taking the recovery point",
    "restore_test": "proving the recovery point restores",
    "components": "upgrading k3s and the bundled components",
    "iki": "upgrading Iki",
    "health": "checking that the new release is healthy",
}


class RefusedError(InstallError):
    """The upgrade can't start: nothing on the machine changed."""


class StoppedError(InstallError):
    """The upgrade stopped before it changed Iki, which runs and is open again."""


class RolledBackError(InstallError):
    """The upgrade failed and Iki is back on the release it ran, from the point."""


class AttentionError(InstallError):
    """The rollback didn't finish: Iki stays paused until the command runs again."""

    exit_code = 3


# --- Versions -----------------------------------------------------------------------------------


def precedence(tag: str) -> tuple[Any, ...]:
    """A release tag's order, as semantic versioning gives it: 0.2.0-rc.1 < 0.2.0 < 0.2.1."""
    match = TAG.fullmatch(tag)
    if match is None:
        raise RefusedError(f"{tag} isn't a release version.")
    core = tuple(int(part) for part in match.groups()[:3])
    if match.group(4) is None:
        return (core, 1, ())
    identifiers = tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part) for part in match.group(4).split(".")
    )
    return (core, 0, identifiers)


def k3s_minor(version: str) -> tuple[int, int]:
    match = K3S.fullmatch(version)
    if match is None:
        raise RefusedError(f"{version} isn't a k3s release.")
    return int(match.group(1)), int(match.group(2))


def k3s_step(before: str, after: str) -> None:
    """k3s moves forward, at most one minor at a time: never back, never skipping one."""
    if before == after:
        return
    old, new = K3S.fullmatch(before), K3S.fullmatch(after)
    if old is None or new is None:
        raise RefusedError(f"k3s {before} or {after} isn't a k3s release.")
    if tuple(map(int, new.groups())) < tuple(map(int, old.groups())):
        raise RefusedError(
            f"This release pins k3s {after}, older than the {before} this machine runs. k3s "
            "never moves back: use a release that pins this k3s or a later one."
        )
    (major, minor), (new_major, new_minor) = k3s_minor(before), k3s_minor(after)
    if new_major != major or new_minor > minor + 1:
        raise RefusedError(
            f"This release pins k3s {after}, more than one minor after the {before} this "
            f"machine runs. Upgrade through a release that pins k3s {major}.{minor + 1} first."
        )


def postgres_major(version: str) -> str:
    return version.split(".", 1)[0]


def stamp(moment: datetime | None = None) -> str:
    return install.stamp(moment)


def local_time(value: str) -> str:
    """A recorded UTC time as the machine's clock shows it, for the person reading."""
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
    return moment.strftime("%Y-%m-%d %H:%M %Z")


def took(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole} s" if whole < 60 else f"{whole // 60} min {whole % 60:02d} s"


@dataclass(frozen=True)
class Change:
    """A pinned component the new release changes, in the order they're upgraded."""

    key: str
    component: str
    before: str
    after: str

    def as_json(self) -> dict[str, str]:
        return {"component": self.component, "before": self.before, "after": self.after}

    def stored(self) -> dict[str, str]:
        return {"key": self.key, **self.as_json()}


def changes(
    before: dict[str, Any],
    after: dict[str, Any],
    settings: Any,  # noqa: ANN401 - install.Settings, loaded with the package
    *,
    backups: bool,
) -> list[Change]:
    """What the new release pins anew among what this installation runs."""
    found = []
    k3s_before, k3s_after = before["k3s"]["version"], after["k3s"]["version"]
    k3s_step(k3s_before, k3s_after)
    if k3s_before != k3s_after or before["k3s"]["binaries"] != after["k3s"]["binaries"]:
        found.append(Change("k3s", "k3s", k3s_before, k3s_after))
    if before["helm"]["version"] != after["helm"]["version"]:
        found.append(Change("helm", "Helm", before["helm"]["version"], after["helm"]["version"]))
    if settings.tls == "acme" and before["cert_manager"] != after["cert_manager"]:
        found.append(
            Change(
                "cert_manager",
                "cert-manager",
                before["cert_manager"]["version"],
                after["cert_manager"]["version"],
            )
        )
    old, new = before["cloudnative_pg"], after["cloudnative_pg"]
    if settings.database != "bundled" and old["version"] != new["version"]:
        # The operator runs only the restore tests' clusters, of the external server's major.
        found.append(Change("cloudnative_pg", "CloudNativePG", old["version"], new["version"]))
    if settings.database == "bundled" and old != new:
        if postgres_major(old["postgresql_version"]) != postgres_major(new["postgresql_version"]):
            raise RefusedError(
                f"This release moves PostgreSQL from {old['postgresql_version']} to "
                f"{new['postgresql_version']}, a new major version. Follow "
                "docs/postgresql-versions.md to upgrade the database first."
            )
        found.append(
            Change(
                "cloudnative_pg",
                "CloudNativePG and PostgreSQL",
                f"{old['version']}, PostgreSQL {old['postgresql_version']}",
                f"{new['version']}, PostgreSQL {new['postgresql_version']}",
            )
        )
    if settings.object_store == "bundled" and before["seaweedfs"] != after["seaweedfs"]:
        found.append(
            Change(
                "seaweedfs",
                "SeaweedFS",
                before["seaweedfs"]["version"],
                after["seaweedfs"]["version"],
            )
        )
    if backups and before["restic"] != after["restic"]:
        found.append(
            Change("restic", "restic", before["restic"]["version"], after["restic"]["version"])
        )
    return found


# --- Output -------------------------------------------------------------------------------------


class Tee:
    """The terminal and the upgrade's log. A dropped SSH session leaves the upgrade running:
    the log keeps everything, and the terminal's absence isn't an error."""

    def __init__(self, terminal: IO[str], log: IO[str]) -> None:
        self.terminal, self.log, self.attached = terminal, log, True

    def write(self, text: str) -> int:
        self.log.write(text)
        self.log.flush()
        if self.attached:
            try:
                self.terminal.write(text)
                self.terminal.flush()
            except OSError:
                self.attached = False
        return len(text)

    def flush(self) -> None:
        self.log.flush()


@contextlib.contextmanager
def detached(terminal: IO[str], path: Path) -> Iterator[IO[str]]:
    """Output for a command that carries on if its terminal goes away: to both, and kept in
    the log at ``path``."""
    log = path.open("a", encoding="utf-8")
    path.chmod(0o600)
    hangup = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        yield cast("IO[str]", Tee(terminal, log))
    finally:
        signal.signal(signal.SIGHUP, hangup)
        log.close()


def drill_faults() -> Any:  # noqa: ANN401 - the drill's module, when present
    """The drill's fault injection, only where the drill put it beside this package. Releases
    never ship it (scripts/ci/package_installer.py)."""
    path = Path(__file__).resolve().with_name("drill_faults.py")
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("iki_installer_drill_faults", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def explained(error: BaseException) -> str:
    """What stopped the upgrade, in words safe to show and record: the installer's own
    messages never hold secrets; anything else is named by its kind only."""
    if isinstance(error, InstallError):
        return str(error)[:1000] or "The upgrade stopped."
    if isinstance(error, KeyboardInterrupt):
        return "The upgrade was interrupted."
    return f"The installer met an unexpected {type(error).__name__}: keep the log for support."


def merged(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merged(base[key], value)
        else:
            base[key] = value
    return base


def receipt_record(record: dict[str, Any]) -> dict[str, Any]:
    """The upgrade as its receipt keeps it: the restore test without its one-use evidence,
    and none of the installer's working copies."""
    kept = {
        k: v
        for k, v in record.items()
        if k not in {"backup_report", "candidate_release", "previous_pins", "told"}
    }
    if isinstance(kept.get("restore_test"), dict):
        kept["restore_test"] = {k: v for k, v in kept["restore_test"].items() if k != "evidence"}
    return kept


# --- The upgrade --------------------------------------------------------------------------------


class Upgrade(install.ClusterTools):
    def __init__(
        self,
        args: argparse.Namespace,
        *,
        package: Path,
        paths: install.Paths | None = None,
        runner: install.Runner = install.run_command,
        piper: backup.Piper = backup.run_pipeline,
        out: IO[str] = sys.stdout,
    ) -> None:
        self.args = args
        self.package = package
        self.paths = paths or install.Paths()
        self.run = runner
        self.pipe = piper
        self.terminal = out
        self.out: IO[str] = out
        self.release, self.dependencies = preflight.read_package(package)
        self.manifest = json.loads((package / preflight.RELEASE_MANIFEST).read_bytes())
        self.faults = drill_faults()
        self.state = self.load()
        self.record: dict[str, Any] = {}
        #: The upgrade's record once it's closed.
        self.closed: dict[str, Any] = {}
        self.planned: list[Change] = []
        self.preflight_report: dict[str, Any] = {}
        #: The package's signed manifest and bundle, once the package is checked.
        self.proof: tuple[bytes, bytes] = (b"", b"")
        self._backups: Any = None

    # -- the installation --

    def load(self) -> Any:  # noqa: ANN401 - install.State
        state = install.State.load(self.paths.state)
        if state is None or not state.completed_at:
            raise RefusedError(
                "This machine has no completed Iki installation to upgrade. Install with "
                "install.py install (docs/installer.md)."
            )
        return state

    @property
    def settings(self) -> Any:  # noqa: ANN401 - install.Settings
        return install.Settings(**self.state.settings)

    @property
    def source(self) -> preflight.Release:
        return cast("preflight.Release", self.state.plan["release"])

    @property
    def installed(self) -> dict[str, Any]:
        """The pins the machine runs: the install's, then each component an upgrade moved."""
        if self.state.dependencies:
            return dict(self.state.dependencies)
        receipt = str((self.state.receipt or {}).get("path"))
        try:
            return dict(json.loads(Path(receipt).read_bytes())["dependencies"])
        except (TypeError, OSError, ValueError, KeyError):
            raise RefusedError(
                "The installation record doesn't say which components this machine runs. "
                "Investigate before upgrading."
            ) from None

    @property
    def data(self) -> Path:
        return self.paths.data(self.settings)

    def save(self) -> None:
        self.state.upgrade = self.record or None
        self.state.save(self.paths.state)

    def say(self, message: str) -> None:
        print(message, file=self.out, flush=True)

    def who(self) -> str:
        return f"{install.operator()} with the Iki installer"

    def backups(self, *, installed: bool = True) -> Any:  # noqa: ANN401 - backup.Backups
        """The backups, taking points with the build the machine runs, or the new one."""
        if installed and self._backups is not None:
            self._backups.out = self.out  # The upgrade's log, once it has one.
            return self._backups
        found = backup.Backups(
            package=self.package,
            paths=self.paths,
            runner=self.run,
            piper=self.pipe,
            out=self.out,
            state=self.state,
            installed=(self.source, self.installed) if installed else None,
            operator=f"{OPERATOR} upgrade by {install.operator()}",
        )
        if installed:
            self._backups = found
        return found

    def installer(self, dependencies: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
        """The installer's own steps, on the installation as it is, with these pins."""
        found = install.Installer(
            self.settings.arguments(ca_file=self.ca_file()),
            package=self.package,
            paths=self.paths,
            runner=self.run,
            out=self.out,
        )
        found._state = self.state
        if dependencies is not None:
            found.dependencies = dependencies
        return found

    def ca_file(self) -> Path | None:
        """The CA Iki's certificate is checked against: given, kept by the install, or the
        one bundled storage trusts, which the install took from the same option."""
        if self.args.ca_file:
            return Path(self.args.ca_file)
        kept = self.paths.iki_etc / "ca.pem"
        if kept.is_file():
            return kept
        if self.settings.tls == "provided" and self.settings.object_store == "bundled":
            name = self.state.secret_name("iki-files-ca")
            found = self.get("secret", "-n", NAMESPACE, name)
            if found is not None:
                path = self.directory / "ca.pem"
                install.write_private(path, base64.b64decode(found["data"]["ca.crt"]))
                return path
        return None

    @property
    def directory(self) -> Path:
        """This upgrade's files: its log, the preflight report and the migration's log."""
        path: Path = self.paths.state_dir / "upgrades" / str(self.record["id"])
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    # -- the command --

    def run_command(self) -> int:
        if os.geteuid() != 0 and self.paths.root == Path("/"):
            raise InstallError("Run the upgrade as root, for example with sudo.")
        with install.exclusive(self.paths.lock, out=self.terminal):
            self.state = self.load()
            if self.state.change:
                raise RefusedError(
                    "A change of settings didn't finish. Run install.py change-settings from "
                    f"Iki {self.source['tag']}'s package to finish or undo it, then upgrade."
                )
            if self.state.upgrade:
                self.record = self.state.upgrade
                self.planned = [Change(**c) for c in self.record.get("planned", [])]
                with self.logged():
                    return self.resume()
            return self.upgrade()

    @contextlib.contextmanager
    def logged(self) -> Iterator[None]:
        """Log to the upgrade's directory, and keep going if the terminal goes away."""
        with detached(self.terminal, self.directory / "upgrade.log") as out:
            self.out = out
            try:
                yield
            finally:
                self.out = self.terminal

    def upgrade(self) -> int:
        current = self.check()
        if current:
            return 0
        self.record = {
            "id": f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}",
            "source": {"tag": self.source["tag"], "server_image": self.source["server_image"]},
            "candidate": {"tag": self.release["tag"], "server_image": self.release["server_image"]},
            "operator": self.who(),
            "started_at": stamp(),
            "phase": "checking",
            "planned": [c.stored() for c in self.planned],
            "steps": [],
        }
        # The candidate's signed manifest and bundle, kept from the moment the installation
        # first tries to run it.
        install.keep_release_proof(self.paths, self.release["tag"], self.proof)
        if self.settings.database != "bundled":
            # The external database Iki runs on, and the empty one a rollback restores into.
            self.record["database"] = self.backups().database_uris()["migrator"].database
            self.record["rollback_target"] = self.args.rollback_database
        with self.logged():
            self.say(
                f"Upgrading Iki {self.source['tag']} to {self.release['tag']} at "
                f"{self.settings.origin}. The log is in {self.directory / 'upgrade.log'}; if "
                "this terminal closes, the upgrade carries on there."
            )
            return self.steps()

    def steps(self) -> int:
        tag = self.release["tag"]
        listed = [
            ("preflight", f"Check that Iki can move to {tag} in one step", "about 2 minutes"),
            ("pause", "Pause changes: people can still sign in, read and export", "under a minute"),
            ("point", "Take a recovery point", "a few minutes, longer with many new files"),
            ("restore_test", "Prove the recovery point restores", "5 to 15 minutes, longer "
             "with a large database or many files"),
        ]  # fmt: skip
        if self.planned:
            names = ", ".join(f"{c.component} {c.before} → {c.after}" for c in self.planned)
            listed.append(("components", f"Upgrade {names}", "about 5 minutes"))
        else:
            self.say(
                f"The components this machine runs are current for {tag}: k3s "
                f"{self.installed['k3s']['version']}."
            )
        applying = [
            ("iki", f"Upgrade Iki to {tag}", "5 to 20 minutes: the database migration, then "
             "Iki's restart"),
            ("health", f"Check that Iki {tag} is healthy", "a few minutes"),
            ("reopen", "Record the upgrade and reopen Iki for changes", "under a minute"),
        ]  # fmt: skip
        total = len(listed) + len(applying)
        actions: dict[str, Callable[[], None]] = {
            "preflight": self.preflight,
            "pause": self.pause,
            "point": self.take_point,
            "restore_test": self.prove_point,
            "components": self.upgrade_components,
            "iki": self.apply_release,
            "health": self.check_health,
            "reopen": self.finish,
        }
        number = 0
        stage = "preflight"
        try:
            for stage, title, typical in listed:
                number += 1
                self.step(number, total, title, typical, actions[stage])
        except (Exception, KeyboardInterrupt) as error:
            return self.stop(stage, error)
        try:
            for stage, title, typical in applying[:2]:
                number += 1
                self.step(number, total, title, typical, actions[stage])
        except (Exception, KeyboardInterrupt) as error:
            return self.roll_back(stage, error)
        number += 1
        self.step(number, total, *applying[2][1:], actions["reopen"])
        self.after()
        return 0

    def step(
        self, number: int, total: int, title: str, typical: str, action: Callable[[], None]
    ) -> None:
        label = f"[{number}/{total}] {title}"
        self.say(f"{label} ({typical}) ...")
        started = time.monotonic()
        action()
        seconds = time.monotonic() - started
        self.say(f"{label}: done in {took(seconds)}")
        if self.record:
            self.record["steps"].append({"name": title, "seconds": int(seconds)})
            self.save()

    # -- 1. the package --

    def check(self) -> bool:
        """Refuse what can't be upgraded, before anything changes. True when this package
        is the release already installed."""
        release, source = self.release, self.source
        self.say(f"Checking the Iki {release['tag']} package ...")
        tag = release["tag"]
        version = tag.removeprefix("v")
        # The images it runs are the release's first-party server and worker (ADRs 0400
        # and 0402).
        first_party = self.manifest.get("first_party") or {}
        if (
            self.manifest.get("tag") != tag
            or self.manifest.get("version") != version
            or first_party.get("server_image_digest") != release["server_image"].rsplit("@", 1)[-1]
            or first_party.get("worker_image_digest") != release["worker_image"].rsplit("@", 1)[-1]
            or first_party.get("plugin_lockfile_sha256") != release["plugin_lockfile_sha256"]
        ):
            raise RefusedError(
                "This package's release manifest doesn't match its release. Download and "
                "verify the installer archive again (docs/installer.md). Nothing was changed."
            )
        lines = self.manifest.get("lts_lines")
        if not isinstance(lines, list) or not all(
            isinstance(line, str) and re.fullmatch(r"[0-9]+\.[0-9]+", line) for line in lines
        ):
            raise RefusedError(
                "This package's release manifest doesn't list Iki's LTS lines, so the upgrade "
                "can't check which releases it may skip. Download and verify the installer "
                "archive again (docs/installer.md). Nothing was changed."
            )
        chart = self.package / release["chart"]
        if not chart.is_file() or install.sha256_file(chart) != release["chart_sha256"]:
            raise RefusedError(
                "This package's chart doesn't match its release. Download and verify the "
                "installer archive again (docs/installer.md). Nothing was changed."
            )
        proof = preflight.read_release_proof(self.package)
        if proof is None:
            raise RefusedError(
                "This package's release manifest comes without the Sigstore bundle that signs "
                "it. Download and verify the installer archive again (docs/installer.md). "
                "Nothing was changed."
            )
        self.proof = proof
        new_repository, _ = install.image_parts(release["server_image"])
        old_repository, _ = install.image_parts(source["server_image"])
        if new_repository != old_repository:
            raise RefusedError(
                f"This package installs {new_repository}, and this machine runs "
                f"{old_repository}. An upgrade stays with the publisher it was installed "
                "from. Nothing was changed."
            )
        if release["server_image"] == source["server_image"]:
            if tag != source["tag"]:
                raise RefusedError(f"This package is {source['tag']}'s build under another name.")
            self.ensure_timer_package()
            self.say(
                f"Iki {tag} is already installed at {self.settings.origin}. Nothing to upgrade."
            )
            return True
        if precedence(tag) <= precedence(source["tag"]):
            raise RefusedError(
                f"This package is Iki {tag}, and this machine runs {source['tag']}. Iki never "
                "moves back to an earlier release: to return to one, restore a recovery point "
                "taken before the upgrade (docs/installer.md). Nothing was changed."
            )
        if not self.state.backup:
            raise RefusedError(
                "Backups aren't configured, so the upgrade has no recovery point to start from. "
                "Configure them first: install.py backup configure (docs/installer.md). "
                "Nothing was changed."
            )
        self.planned = changes(
            self.installed, self.dependencies, self.settings, backups=bool(self.state.backup)
        )
        if self.settings.database == "bundled":
            self.plan_database_settings()
        self.check_release()
        self.check_external_database()
        return False

    def plan_database_settings(self) -> None:
        """Every upgrade computes the database's settings again (ADR 0360): its resources,
        sized from the machine, and every parameter this release sets. Settings that differ
        from the running cluster's are a component change, applied once Iki is paused and
        its recovery point proven, and put back if the upgrade stops before Iki changes.
        It comes before CloudNativePG's, whose step applies the same settings, so that
        putting the components back ends with the previous ones."""
        try:
            target = install.database_settings(install.machine_database_memory())
        except InstallError as error:
            raise RefusedError(f"{error} Nothing was changed.") from None
        cluster = self.get("cluster.postgresql.cnpg.io", "-n", NAMESPACE, install.DATABASE_CLUSTER)
        if cluster is None:
            raise RefusedError(
                "Iki's PostgreSQL cluster is missing. Investigate. Nothing was changed."
            )
        current = install.cluster_settings(cluster["spec"])
        if install.same_settings(current, target):
            return
        change = Change(
            "database_settings", "PostgreSQL settings",
            install.describe_settings(current, target), install.describe_settings(target, target),
        )  # fmt: skip
        at = next(
            (i for i, c in enumerate(self.planned) if c.key == "cloudnative_pg"), len(self.planned)
        )
        self.planned.insert(at, change)

    def check_external_database(self) -> None:
        """An external database's operator gives what the installer can't see or make: the
        server's free space, and an empty database a failed upgrade restores into."""
        target = getattr(self.args, "rollback_database", None)
        free = getattr(self.args, "database_free_gib", None)
        if self.settings.database == "bundled":
            if target or free is not None:
                raise RefusedError(
                    "--rollback-database and --database-free-gib are for an external "
                    "PostgreSQL: this installation's database is bundled. Nothing was changed."
                )
            return
        manager = self.backups()
        uris = manager.database_uris()
        owner, app = uris["migrator"].role, uris["app"].role
        current = uris["migrator"].database
        guidance = (
            f"Ask the database's operator for an empty database on the same server, owned by "
            f"{owner}, for example: CREATE DATABASE iki_rollback OWNER {owner}; then run "
            "install.py upgrade --rollback-database iki_rollback --database-free-gib <free GiB "
            "on the server> (docs/installer.md). Nothing was changed."
        )
        if not target or free is None:
            raise RefusedError(
                "This installation uses an external PostgreSQL. If the upgrade fails after its "
                "migration begins, the installer restores the recovery point into another "
                "database on that server, and the preflight needs the server's free space. "
                + guidance
            )
        if not install.DATABASE_NAME.fullmatch(target) or target == current:
            raise RefusedError(
                f"Name an empty database other than Iki's {current} for the rollback, in "
                "lowercase letters, digits and underscores. " + guidance
            )
        if free <= 0:
            raise RefusedError("Give the database server's free space as a number of GiB.")
        sql = (
            "SELECT pg_get_userbyid(datdba) = current_user FROM pg_database "
            "WHERE datname = current_database();\n"
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname <> 'information_schema' AND n.nspname NOT LIKE 'pg\\_%';\n"
            'GRANT CONNECT ON DATABASE :"target" TO :"app";\n'
        )
        try:
            with manager.database(target=target) as database:
                owned, relations = database.script(
                    sql, database="target", target=target, app=app
                ).split()
        except InstallError as error:
            raise RefusedError(
                f"The rollback database {target} can't be used: {explained(error)} " + guidance
            ) from None
        if owned != b"t" or relations != b"0":
            raise RefusedError(
                f"The rollback database {target} must be empty and owned by {owner}. " + guidance
            )
        self.say(f"  A failed upgrade would restore its recovery point into {target}.")
        # Before recording the attempt: stopping a recorded upgrade writes an
        # audit event, even if the upgrade hasn't yet paused the installation.
        self.say("Checking that Iki can reach the database from inside the cluster…")
        path = self.paths.state_dir / "database-check-values.json"
        try:
            install.write_private(path, json.dumps(self.values(self.release)).encode())
            self.check_database(
                self.package / self.release["chart"], path, uris["app"], upgrade=True
            )
        except InstallError as error:
            raise RefusedError(str(error)) from None
        finally:
            path.unlink(missing_ok=True)

    def check_release(self) -> None:
        """Iki's Helm release is deployed, as the installer last left it."""
        try:
            self.deployed_revision(self.values(self.source), "upgrading")
        except InstallError as error:
            raise RefusedError(str(error)) from None

    def values(
        self,
        release: preflight.Release,
        *,
        report: str | None = None,
        evidence: str | None = None,
    ) -> dict[str, Any]:
        """The chart values the installer gives this release, as the install gave its own."""
        values = self.release_values(self.state, release, self.backups().key_versions())
        if report:
            values["migrate"]["preflightSecret"] = report
        if evidence:
            values["migrate"]["recovery"]["evidenceSecret"] = evidence
        return values

    # -- 2. preflight --

    def preflight(self) -> None:
        self.prepare_preflight_role()
        request = {
            "source": self.observe_source(),
            "candidate_image_digest": self.release["server_image"].rsplit("@", 1)[1],
            # The lock the candidate image carries, which its signed manifest gives.
            "candidate_plugin_lockfile_sha256": self.release["plugin_lockfile_sha256"],
            "capacity": self.capacity(),
        }
        pod = self.candidate_pod()
        self.kubectl("-n", NAMESPACE, "delete", "pod", PREFLIGHT_POD, "--ignore-not-found",
                     "--wait", timeout=120)  # fmt: skip
        try:
            self.kubectl("create", "-f", "-", stdin=json.dumps(pod).encode())
            self.kubectl(
                "-n", NAMESPACE, "wait", "--for=condition=Ready", f"pod/{PREFLIGHT_POD}",
                "--timeout=900s", timeout=960,
            )  # fmt: skip
            found = self.kubectl(
                "exec", "-i", "-n", NAMESPACE, PREFLIGHT_POD, "-c", "migrate", "--",
                "iki-server", "deployment_preflight", "--request", "/dev/stdin",
                stdin=json.dumps(request).encode(), timeout=600, check=False,
            )  # fmt: skip
        finally:
            self.kubectl("-n", NAMESPACE, "delete", "pod", PREFLIGHT_POD, "--ignore-not-found",
                         "--wait=false", check=False)  # fmt: skip
        try:
            report = backup.json_line(found.stdout, "verdict", "schema_version")
        except InstallError:
            detail = backup.reason(found.stderr.decode(errors="replace"))
            raise RefusedError(
                f"The new release couldn't check this installation: {detail} Nothing was changed."
            ) from None
        install.write_private(self.directory / "preflight.json", json.dumps(report).encode())
        physical = report.get("physical_plan", [])
        self.record["preflight"] = {
            "verdict": report["verdict"],
            "approval": report.get("approval"),
            "steps": len(report.get("migration_plan", [])),
            "physical_steps": len(physical),
        }
        self.judge(report)
        self.preflight_report = report
        plan = report.get("migration_plan", [])
        migrations = sum(1 for step in plan if step.get("migration"))
        self.say(
            f"  Iki can move from {self.source['tag']} to {self.release['tag']} in one step, "
            f"with {migrations} database migration{'' if migrations == 1 else 's'}."
        )

        for step in physical:
            blocks = {
                "blocks_reads_and_writes": "can block reads and writes",
                "blocks_writes": "can block writes",
                "no_data_lock": "allows reads and writes",
            }[step["lock"]]
            self.say(
                f"  {step['action'].capitalize()} word index {step['name']} "
                f"on {step['table']}.{step['column']} "
                f"({blocks}, up to {step['lock_timeout_ms'] / 1000:g} s waiting for a lock "
                f"and {step['statement_timeout_ms'] / 1000:g} s per statement)."
            )

        for warning in report.get("warnings", []):
            self.say(f"  Warning: {warning['message']}")

    def judge(self, report: dict[str, Any]) -> None:
        verdict = report["verdict"]
        source, tag = self.source["tag"], self.release["tag"]
        # The path rests on the LTS lines the candidate build lists. They must be the ones
        # its signed release manifest records, or the package isn't what was released.
        if (
            verdict in ("approved", "intermediates_required")
            and report.get("version_path", {}).get("lts_lines") != self.manifest["lts_lines"]
        ):
            raise RefusedError(
                f"The Iki {tag} build and its release manifest list different LTS lines. "
                "Download and verify the installer archive again (docs/installer.md). "
                "Nothing was changed."
            )
        if verdict == "approved" and report.get("approval"):
            return
        reasons = " ".join(reason["message"] for reason in report.get("reasons", []))
        if verdict == "intermediates_required":
            first = report["version_path"]["intermediates"][0]
            line = ".".join(first.split(".")[:2])
            raise RefusedError(
                f"Iki {tag} can't be installed over {source} in one step. Upgrade to Iki {first} "
                f"or a later {line} release first, with that release's installer, then to "
                f"{tag}. Nothing was changed."
            )
        if verdict == "refused":
            raise RefusedError(
                f"Iki {tag} can't be installed over this installation: {reasons} "
                "Nothing was changed."
            )
        raise RefusedError(
            f"The upgrade check couldn't finish: {reasons} Nothing was changed: run the upgrade "
            "again, and if it keeps happening, keep the log for support."
        )

    def prepare_preflight_role(self) -> None:
        """The read-only role the check connects as, made by installs since this release; an
        external database's operator made it, and the install kept its URI."""
        if self.settings.database != "bundled":
            name = self.state.secret_name(install.PREFLIGHT_SECRET)
            if self.get("secret", "-n", NAMESPACE, name) is None:
                raise RefusedError(
                    f"The {name} Secret, the read-only connection the "
                    "upgrade check uses, is missing. Check the installation. Nothing was changed."
                )
            return
        installer = self.installer()
        installer.preflight_role_secrets()
        cluster = self.get("cluster.postgresql.cnpg.io", "-n", NAMESPACE, install.DATABASE_CLUSTER)
        if cluster is None:
            raise InstallError("Iki's PostgreSQL cluster is missing. Investigate.")
        roles = cluster["spec"].get("managed", {}).get("roles", [])
        if not any(role["name"] == install.PREFLIGHT_ROLE for role in roles):
            spec = cluster["spec"]
            self.apply(
                install.database_cluster(
                    spec["imageName"],
                    spec["storage"]["size"],
                    install.cluster_settings(spec),
                    preflight_role=True,
                )
            )
        installer.read_only_preflight_role()

    def observe_source(self) -> dict[str, Any]:
        """The build serving Iki, as preflight needs it: every web pod runs the installed
        image, and the build says its version, revision and plugin lock."""
        image = self.source["server_image"]
        pods = self.get(
            "pods", "-n", NAMESPACE, "-l",
            f"app.kubernetes.io/instance={RELEASE},app.kubernetes.io/component=web",
        ) or {"items": []}  # fmt: skip
        images = {
            container["image"]
            for pod in pods["items"]
            for container in pod["spec"]["containers"]
            if container["name"] == "web"
        }
        if images != {image}:
            raise RefusedError(
                f"Iki's web pods run {', '.join(sorted(images)) or 'nothing'}, not the installed "
                f"{image}. Wait for Iki to settle, or investigate, then run the upgrade again."
            )
        code = (
            "import json; from django.conf import settings as s; from iki_server import "
            "__version__ as v; from iki_server.entities import registry as r; "
            "i = r.installed() or {}; print(json.dumps({'version': v, 'revision': "
            "s.IKI_BUILD_REVISION, 'lock': i.get('lockfile_sha256'), 'image': "
            "s.IKI_DEPLOYMENT_IMAGE}))"
        )
        found = backup.json_line(self.exec_web("shell", "-c", code), "version", "revision")
        if found["image"] != image or not found["lock"]:
            raise RefusedError("Iki's running build doesn't identify itself as the installed one.")
        return {
            "version": found["version"],
            "image_digest": image.rsplit("@", 1)[1],
            "build_revision": found["revision"],
            "plugin_lockfile_sha256": found["lock"],
        }

    def capacity(self) -> dict[str, Any]:
        """Free space where the database lives, and one more database's worth of room for
        the migration's own growth: a one-machine installation has no rehearsal to measure.
        An external server's free space is its operator's figure."""
        size = int(self.psql("SELECT pg_database_size(current_database())").strip())
        growth = "one database size allowed for the migration's growth, without a rehearsal."
        if self.settings.database != "bundled":
            free_gib = int(self.args.database_free_gib)
            return {
                "available_bytes": free_gib * preflight.GIB,
                "extra_required_bytes": size,
                "evidence": f"{free_gib} GiB free on the database server, as {self.who()} "
                f"gave it at {stamp()}; {growth}",
            }
        free = shutil.disk_usage(self.data).free
        return {
            "available_bytes": free,
            "extra_required_bytes": size,
            "evidence": f"Free space in {self.settings.data_dir} measured by the installer at "
            f"{stamp()}; {growth}",
        }

    def candidate_pod(self) -> dict[str, Any]:
        """The new release's migration Job, rendered by its chart, as a pod that runs the
        check with the read-only role instead of migrating."""
        path = self.directory / "preflight-values.json"
        values = self.values(self.release)
        install.write_private(path, json.dumps(values).encode())
        rendered = self.helm(
            "template", RELEASE, str(self.package / self.release["chart"]), "--namespace",
            NAMESPACE, "--values", str(path), "--show-only", "templates/migrate-job.yaml",
        ).stdout  # fmt: skip
        job = json.loads(
            self.kubectl(
                "create", "--dry-run=client", "-o", "json", "-f", "-", stdin=rendered
            ).stdout
        )
        spec = job["spec"]["template"]["spec"]
        spec.pop("initContainers", None)
        spec["restartPolicy"] = "Never"
        spec["activeDeadlineSeconds"] = 3600
        [container] = [c for c in spec["containers"] if c["name"] == "migrate"]
        container["command"], container["args"] = ["sleep"], ["3600"]
        env = [e for e in container["env"] if e["name"] != "IKI_APP_DATABASE_URL"]
        for entry in env:
            if entry["name"] == "IKI_DATABASE_URL":
                entry["valueFrom"] = {
                    "secretKeyRef": {
                        "name": self.state.secret_name(install.PREFLIGHT_SECRET),
                        "key": "uri",
                    }
                }
        container["env"] = env
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": PREFLIGHT_POD,
                "namespace": NAMESPACE,
                "labels": job["spec"]["template"]["metadata"]["labels"],
            },
            "spec": spec,
        }

    # -- 3. pause, point and restore test --

    def pause(self) -> None:
        code = (
            "import json; from iki_server.core import read_only; "
            "print(json.dumps({'read_only': read_only.reason()}))"
        )
        before = backup.json_line(self.exec_web("shell", "-c", code), "read_only")["read_only"]
        # Read-only mode someone turned on before the upgrade stays on after it.
        self.record["read_only_before"] = before or ""
        self.record["phase"] = "paused"
        self.save()
        self.exec_web(
            "read_only_mode", "enable", "--operator", self.who(), "--reason",
            f"Upgrading Iki from {self.source['tag']} to {self.release['tag']}",
        )  # fmt: skip
        self.hold_cronjobs(suspend=True)

    def hold_cronjobs(self, *, suspend: bool) -> None:
        for name in CRONJOBS:
            if self.get("cronjob", "-n", NAMESPACE, name) is not None:
                patch = json.dumps({"spec": {"suspend": suspend}})
                self.kubectl("-n", NAMESPACE, "patch", "cronjob", name, "--type=merge", "-p",
                             patch)  # fmt: skip

    def take_point(self) -> None:
        self.record["phase"] = "point"
        self.save()
        manager = self.backups()
        point = manager.run_backup(upgrade=True)
        self.record["point"] = {
            "id": point["id"],
            "taken_at": point["taken_at"],
            "restorable_at": point["restorable_at"],
            "marker": point["marker"],
            "marker_at": point["marker_at"],
            "database": point["database"],
        }
        self.record["backup_report"] = manager.last_run
        self.save()

    def prove_point(self) -> None:
        self.record["phase"] = "restore_test"
        self.save()
        report = self.backups().restore_test()
        if report["result"] != "passed":
            stage = backup.STAGES.get(report.get("stage", ""), report.get("stage"))
            raise InstallError(
                f"The restore test failed while {stage}: {report.get('message')} Admin → "
                "Backup health shows it too."
            )
        if report["point"]["id"] != self.record["point"]["id"]:
            raise InstallError("The restore test tested another recovery point than this one.")
        self.record["restore_test"] = report
        self.save()

    # -- 4. k3s and the components --

    def upgrade_components(self) -> None:
        self.record["previous_pins"] = self.installed
        self.record["phase"] = "components"
        self.save()
        if any(c.key == "database_settings" for c in self.planned):
            cluster = self.get(
                "cluster.postgresql.cnpg.io", "-n", NAMESPACE, install.DATABASE_CLUSTER
            )
            if cluster is None:
                raise InstallError("Iki's PostgreSQL cluster is missing. Investigate.")
            self.record.setdefault("database_settings", install.cluster_settings(cluster["spec"]))
            self.save()
        for change in self.planned:
            self.say(f"  {change.component} {change.before} → {change.after} ...")
            self.record.setdefault("started_components", []).append(change.key)
            self.save()
            self.put(change, self.dependencies)
            self.pinned(change.key, self.dependencies)
        # The approval names the database server it checked: a restarted one is checked again.
        self.say(f"  Checking again that Iki can move to {self.release['tag']} ...")
        self.preflight()

    def pinned(self, key: str, pins: dict[str, Any]) -> None:
        if key not in pins:
            return  # The database's settings: the machine's and the release's, not a pin.
        current = dict(self.state.dependencies or self.installed)
        current[key] = pins[key]
        self.state.dependencies = current
        self.save()

    def revert_components(self) -> None:
        """Every component this upgrade started on goes back to the pins it had, last first:
        Iki's release, which still runs, expects them."""
        previous = self.record.get("previous_pins")
        started = self.record.get("started_components", [])
        if not previous or not started:
            return
        by_key = {c.key: c for c in self.planned}
        for key in reversed(started):
            change = by_key[key]
            self.say(f"  Putting {change.component} {change.before} back ...")
            self.put(change, previous, back=True)
            self.pinned(key, previous)
            started.remove(key)
            self.save()

    def put(self, change: Change, pins: dict[str, Any], *, back: bool = False) -> None:
        """Install the component with these pins, through the installer's own step."""
        installer = self.installer(pins)
        if change.key == "helm":
            installer.install_helm()
        elif change.key == "k3s":
            if back:
                self.k3s_back(installer, pins["k3s"])
            else:
                self.put_k3s(installer, pins["k3s"])
        elif change.key == "cert_manager":
            installer.install_cert_manager()
        elif change.key == "database_settings":
            settings = (
                self.record["database_settings"]
                if back
                else install.database_settings(install.machine_database_memory())
            )
            installer.configure_database(settings)
            self.state.steps.setdefault("database", {})["settings"] = settings
            self.save()
        elif change.key == "cloudnative_pg" and self.settings.database != "bundled":
            installer.install_database_operator()
        elif change.key == "cloudnative_pg":
            installer.install_database()
        elif change.key == "seaweedfs":
            installer.install_objects()
        elif change.key == "restic":
            manager = backup.Backups(
                package=self.package, paths=self.paths, runner=self.run, out=self.out,
                state=self.state, installed=(self.source, pins),
            )  # fmt: skip
            manager.install_restic()
        self.backups().wait_for_iki()

    @property
    def k3s_datastore(self) -> Path:
        return self.data / "k3s" / "server" / "db"

    @property
    def k3s_saved(self) -> Path:
        return self.directory / "k3s-datastore"

    def put_k3s(self, installer: Any, pins: dict[str, Any]) -> None:  # noqa: ANN401
        """The pinned k3s binary and system images, then a restart. Stopping k3s leaves Iki's
        containers running; its datastore is copied meanwhile, so the old k3s can come back
        with the cluster as it was. Iki's data isn't in it, and stays where it is."""
        arch = install.architecture()
        binary = installer.fetch(pins["binaries"][arch]["url"], pins["binaries"][arch]["sha256"])
        images = installer.fetch(pins["images"][arch]["url"], pins["images"][arch]["sha256"])
        with systemd.changes(self.paths, self.run, self.out) as control:
            self.record.setdefault("automatic_updates", []).append(
                {"k3s": "upgrade", **control.receipt}
            )
            if not self.k3s_saved.exists():
                control("stop", "k3s.service", timeout=900)
                partial = self.k3s_saved.with_name("k3s-datastore.partial")
                shutil.rmtree(partial, ignore_errors=True)
                shutil.copytree(self.k3s_datastore, partial, symlinks=True)
                partial.replace(self.k3s_saved)
            self.place_k3s(installer, pins, binary, images, control)
        self.wait_for_k3s(pins)
        self.say(f"  k3s {pins['version']} is running; its previous datastore is in "
                 f"{self.k3s_saved} until the upgrade finishes.")  # fmt: skip

    def place_k3s(
        self,
        installer: Any,  # noqa: ANN401 - install.Installer
        pins: dict[str, Any],
        binary: Path,
        images: Path,
        control: systemd.Controller,
    ) -> None:
        arch = install.architecture()
        directory = self.data / "k3s" / "agent" / "images"
        name = pins["images"][arch]["url"].rsplit("/", 1)[1]
        shutil.copyfile(images, directory / f".{name}.tmp")
        (directory / f".{name}.tmp").replace(directory / name)
        # k3s imports every archive there at start: only this release's stays.
        for other in directory.glob("k3s-airgap-images-*"):
            if other.name != name:
                other.unlink()
        installer.owned_file(self.paths.k3s, binary.read_bytes(), 0o755)
        control("restart", "k3s.service", timeout=900)

    def wait_for_k3s(self, pins: dict[str, Any]) -> None:
        arch = install.architecture()

        def ready() -> bool:
            node = self.get("node", install.NODE) or {}
            conditions = node.get("status", {}).get("conditions", [])
            running = node.get("status", {}).get("nodeInfo", {}).get("kubeletVersion")
            return running == pins["version"] and any(
                c["type"] == "Ready" and c["status"] == "True" for c in conditions
            )

        self.wait_until(f"k3s {pins['version']}", ready, timeout=1200)
        for name in ("traefik", "coredns"):
            self.kubectl("-n", "kube-system", "rollout", "status", f"deploy/{name}",
                         "--timeout=900s", timeout=960)  # fmt: skip
        self.state.steps["k3s"] = {
            **self.state.steps.get("k3s", {}),
            "version": pins["version"],
            "binary_sha256": pins["binaries"][arch]["sha256"],
            "images_sha256": pins["images"][arch]["sha256"],
            "upgraded_at": stamp(),
        }
        self.save()

    def k3s_back(self, installer: Any, pins: dict[str, Any]) -> None:  # noqa: ANN401
        """The previous k3s with the datastore it left, as k3s documents its rollback."""
        arch = install.architecture()
        binary = installer.fetch(pins["binaries"][arch]["url"], pins["binaries"][arch]["sha256"])
        images = installer.fetch(pins["images"][arch]["url"], pins["images"][arch]["sha256"])
        with systemd.changes(self.paths, self.run, self.out) as control:
            self.record.setdefault("automatic_updates", []).append(
                {"k3s": "rollback", **control.receipt}
            )
            if self.k3s_saved.exists():
                control("stop", "k3s.service", timeout=900)
                failed = self.k3s_datastore.with_name("db.upgrade-failed")
                shutil.rmtree(failed, ignore_errors=True)
                if self.k3s_datastore.exists():
                    self.k3s_datastore.replace(failed)
                shutil.copytree(self.k3s_saved, self.k3s_datastore, symlinks=True)
                shutil.rmtree(failed, ignore_errors=True)
            self.place_k3s(installer, pins, binary, images, control)
        self.wait_for_k3s(pins)

    # -- 5. Iki --

    def apply_release(self) -> None:
        status = json.loads(self.helm("status", RELEASE, "-n", NAMESPACE, "-o", "json").stdout)
        self.record["helm_revision"] = int(status["version"])
        self.record["phase"] = "applying"
        self.save()
        report = f"iki-upgrade-{self.record['id'].lower()}-preflight"
        evidence = f"iki-upgrade-{self.record['id'].lower()}-recovery"
        self.record["secrets"] = [report, evidence]
        self.save()
        for name, key, payload in (
            (report, "report.json", self.preflight_report),
            (evidence, "evidence.json", self.record["restore_test"]["evidence"]),
        ):
            made = install.secret(name, {key: json.dumps(payload).encode()})
            made["immutable"] = True
            self.kubectl("create", "-f", "-", stdin=json.dumps(made).encode())
        values = self.values(self.release, report=report, evidence=evidence)
        if self.faults is not None:
            merged(values, self.faults.values())
        path = self.directory / "values.json"
        install.write_private(path, json.dumps(values, indent=2, sort_keys=True).encode())
        try:
            # The chart sets the cron jobs' `suspend` only in recovery mode, so the upgrade
            # leaves the installer's pause in place: they run again when Iki reopens.
            # --force-conflicts takes back what else the installer changed, such as replicas.
            self.helm(
                "upgrade", RELEASE, str(self.package / self.release["chart"]),
                "--namespace", NAMESPACE, "--values", str(path), "--wait", "--timeout", "40m",
                "--force-conflicts", timeout=2500,
            )  # fmt: skip
        except InstallError as error:
            raise InstallError(self.explain(error)) from None

    def explain(self, error: InstallError) -> str:
        """Why Helm stopped, in a lab admin's words: the migration Job's own reason first."""
        job = self.get("job", "-n", NAMESPACE, f"{RELEASE}-migrate")
        log = self.migration_log()
        if job is not None and job.get("status", {}).get("failed"):
            last = [line for line in log.splitlines() if line.strip()][-1:] or ["no output"]
            return (
                f"The database migration to {self.release['tag']} failed: {last[0][:500]} "
                f"Its log is in {self.directory / 'migration.log'}."
            )
        return f"Helm couldn't finish the upgrade: {error}"

    def migration_log(self) -> str:
        found = self.kubectl(
            "-n", NAMESPACE, "logs", f"job/{RELEASE}-migrate", "-c", "migrate", "--tail=500",
            check=False,
        ).stdout  # fmt: skip
        if found:
            install.write_private(self.directory / "migration.log", found)
        return found.decode(errors="replace")

    def check_health(self) -> None:
        self.record["phase"] = "health"
        self.save()
        installer = self.installer()
        installer.check_readiness()
        self.serving(self.release["server_image"])
        if self.faults is not None and (failure := self.faults.at("health")):
            raise InstallError(failure)

    def serving(self, image: str) -> None:
        pods = self.get(
            "pods", "-n", NAMESPACE, "-l",
            f"app.kubernetes.io/instance={RELEASE},app.kubernetes.io/component=web",
        ) or {"items": []}  # fmt: skip
        found = {
            c["image"]
            for pod in pods["items"]
            if not pod["metadata"].get("deletionTimestamp")
            for c in pod["spec"]["containers"]
            if c["name"] == "web"
        }
        if found != {image}:
            raise InstallError(f"Iki's web pods run {', '.join(sorted(found))}, not {image}.")

    # -- 6. reopen and record --

    def finish(self) -> None:
        self.record["phase"] = "finishing"
        self.record["candidate_release"] = self.release
        self.save()
        self.ensure_timer_package()
        recorded = self.tell_iki("upgraded")
        self.reopen(f"Upgraded Iki to {self.release['tag']}")
        self.cleanup()
        self.close("upgraded", recorded)

    def ensure_timer_package(self) -> None:
        """Publish the timers' files and pins before recording success, also on a rerun."""
        if not self.state.backup:
            return
        manager = self.backups(installed=False)
        try:
            expected = install.sha256_file(self.package / "release.json")
            if (
                manager.package_matches()
                and self.state.backup["package"]["release.json"] == expected
            ):
                return
            self.state.backup["package"] = manager.install_package()
            self.state.save(self.paths.state)
        except OSError as error:
            raise InstallError(
                "Iki couldn't finish setting up the backup and restore-test timers "
                f"({error.strerror or type(error).__name__}). Correct the cause and run "
                "the same upgrade command again."
            ) from error
        self.say("Installed the package for the backup and restore-test timers.")

    def after(self) -> None:
        """Take the first point of the new release."""
        manager = self.backups(installed=False)
        self.say(
            f"Taking the first recovery point of Iki {self.release['tag']} (a few minutes) ..."
        )
        try:
            manager.run_backup()
        except InstallError as error:
            self.say(
                f"The first recovery point of {self.release['tag']} failed: {error} The hourly "
                "backup tries again; Admin → Backup health shows how it goes."
            )
        self.say(
            f"Iki {self.release['tag']} is running at {self.settings.origin} and open for "
            f"changes. The recovery point {self.closed['point']['id']} from before the upgrade "
            "stays in the backups."
        )

    def first_point_of(self, database: str) -> None:
        """Iki's recovery points and restore tests name the database they were taken from,
        so the one Iki moved to gets a point of its own, which the restore tests then test."""
        self.say(f"Taking the first recovery point of {database} (a few minutes) ...")
        try:
            self.backups().run_backup()
        except InstallError as error:
            self.say(
                f"The first recovery point of {database} failed: {error} The hourly backup "
                "tries again; Admin → Backup health shows how it goes."
            )

    def report(self, result: str, **extra: Any) -> dict[str, Any]:  # noqa: ANN401 - JSON
        point = self.record.get("point")
        found: dict[str, Any] = {
            "schema_version": 1,
            "result": result,
            "operator": self.record["operator"],
            "started_at": self.record["started_at"],
            "finished_at": stamp(),
            "source": self.record["source"],
            "candidate": self.record["candidate"],
            "changes": [Change(**c).as_json() for c in self.record.get("planned", [])],
            "steps": self.record["steps"],
        }
        if point:
            found["point"] = {k: point[k] for k in ("id", "taken_at", "restorable_at", "marker")}
        return found | extra

    def tell_iki(self, result: str, **extra: Any) -> bool:  # noqa: ANN401 - JSON
        """Record the upgrade in Iki's audit log, once. Iki checks it against the database."""
        if self.record.get("told") == result:
            return True
        report = self.report(result, **extra)
        self.record["report"] = report
        self.save()
        try:
            self.exec_web("record_upgrade", "--report", "-", stdin=json.dumps(report).encode())
            self.record["told"] = result
            self.save()
        except InstallError as error:
            self.say(
                f"Iki couldn't record the upgrade in its audit log: {error} The installer's "
                f"receipt keeps the record; keep it with your change records."
            )
            return False
        return True

    def reopen(self, reason: str) -> None:
        before = self.record.get("read_only_before")
        if before:
            self.exec_web("read_only_mode", "enable", "--operator", self.who(), "--reason", before)
            self.say(f"  Iki stays read-only, as it was before the upgrade: {before}")
        else:
            self.exec_web("read_only_mode", "disable", "--operator", self.who(), "--reason", reason)
        self.hold_cronjobs(suspend=False)

    def cleanup(self) -> None:
        for name in self.record.get("secrets", []):
            self.kubectl("-n", NAMESPACE, "delete", "secret", name, "--ignore-not-found",
                         check=False)  # fmt: skip
        if self.record.get("id"):
            shutil.rmtree(self.k3s_saved, ignore_errors=True)

    def close(self, result: str, recorded: bool) -> None:
        """The installation record and a receipt for the upgrade, whatever its result."""
        record = self.record
        record["phase"] = result
        record["finished_at"] = stamp()
        record["recorded_in_iki"] = recorded
        if result == "upgraded":
            self.state.plan = self.upgraded_plan()
            self.state.fingerprint = install.sha256_bytes(
                install.canonical({"settings": self.state.settings, "release": self.release})
            )
            self.state.dependencies = self.dependencies
            self.state.steps["iki"] = {
                **self.state.steps.get("iki", {}),
                "tag": self.release["tag"],
                "chart_sha256": self.release["chart_sha256"],
                "server_image": self.release["server_image"],
                "worker_image": self.release["worker_image"],
                "manifest_sha256": install.sha256_file(self.package / preflight.RELEASE_MANIFEST),
                "manifest_proof_sha256": install.sha256_file(
                    self.paths.release_proof(self.release["tag"]) / preflight.RELEASE_PROOF
                ),
                "upgraded_at": record["finished_at"],
            }
        files = sorted(p for p in self.package.iterdir() if p.is_file())
        receipt = {
            "schema_version": install.SCHEMA_VERSION,
            "kind": "iki-upgrade-receipt",
            "installation_id": self.state.installation_id,
            "machine": socket.gethostname(),
            "upgrade": receipt_record(record),
            "installer_package": {p.name: install.sha256_file(p) for p in files},
            "dependencies": self.state.dependencies,
        }
        payload = json.dumps(receipt, indent=2).encode() + b"\n"
        path = self.paths.receipts / f"upgrade-{record['id']}.json"
        install.write_private(path, payload, 0o400)
        self.state.upgrades.append(
            {
                "id": record["id"],
                "source": record["source"]["tag"],
                "candidate": record["candidate"]["tag"],
                "result": result,
                "started_at": record["started_at"],
                "finished_at": record["finished_at"],
                "receipt": {"path": str(path), "sha256": install.sha256_bytes(payload)},
            }
        )
        self.closed, self.record = record, {}
        self.save()
        self.say(f"Upgrade receipt: {path}")

    def upgraded_plan(self) -> dict[str, Any]:
        plan: dict[str, Any] = json.loads(json.dumps(self.state.plan))
        plan["release"] = self.release
        k3s = self.dependencies["k3s"]
        arch = plan["k3s"].get("architecture")
        plan["k3s"] |= {"version": k3s["version"], "binary": k3s["binaries"].get(arch)}
        versions = plan.get("component_versions", {})
        for name, value in (
            ("Helm", self.dependencies["helm"]["version"]),
            ("CloudNativePG", self.dependencies["cloudnative_pg"]["version"]),
            ("PostgreSQL", self.dependencies["cloudnative_pg"]["postgresql_version"]),
            ("SeaweedFS", self.dependencies["seaweedfs"]["version"]),
            ("cert-manager", self.dependencies["cert_manager"]["version"]),
        ):
            if name in versions:
                versions[name] = value
        return plan

    # -- stopping before Iki changed --

    def trace(self, error: BaseException) -> None:
        """An unexpected error's traceback, for support: in the upgrade's log only."""
        if not isinstance(error, InstallError | KeyboardInterrupt) and isinstance(self.out, Tee):
            traceback.print_exception(error, file=self.out.log)

    def stop(self, stage: str, error: BaseException) -> int:
        self.trace(error)
        message = explained(error)
        tag = self.record["candidate"]["tag"]
        if isinstance(error, RefusedError):
            self.say(f"The upgrade to {tag} was refused: {message}")
        else:
            self.say(f"The upgrade stopped while {STAGES[stage]}: {message}")
        self.record["failure"] = {"stage": stage, "message": message}
        self.record["phase"] = "stopping"
        self.save()
        try:
            self.revert_components()
            if self.record.get("read_only_before") is not None:
                self.say("Reopening Iki for changes ...")
                self.backups().wait_for_iki()
                self.reopen(f"Upgrade to {tag} stopped")
            recorded = self.tell_iki("stopped", stage=stage, message=message)
            self.cleanup()
        except (Exception, KeyboardInterrupt) as again:
            self.trace(again)
            raise AttentionError(
                f"The upgrade stopped, and putting things back didn't finish: {explained(again)} "
                f"Iki still runs {self.record['source']['tag']}, and may be paused. Run "
                f"install.py upgrade again to finish; if it stops again, keep {self.directory} "
                "for support."
            ) from None
        self.close("stopped", recorded)
        if isinstance(error, RefusedError):
            raise RefusedError(message)
        raise StoppedError(
            f"Iki wasn't changed: it runs {self.source['tag']} as before and is open for "
            "changes again. Correct the cause above, then run the upgrade again."
        )

    # -- rolling back --

    def roll_back(self, stage: str, error: BaseException) -> int:
        self.trace(error)
        message = explained(error)
        self.say(f"The upgrade stopped while {STAGES[stage]}: {message}")
        self.record["failure"] = {"stage": stage, "message": message}
        self.record["phase"] = "rolling_back"
        self.save()
        return self.rolling_back()

    def resume(self) -> int:
        """An upgrade that didn't finish: stopped where Iki hadn't changed, else rolled back,
        whatever package runs this."""
        phase = self.record.get("phase")
        tag = self.record["candidate"]["tag"]
        started = local_time(self.record["started_at"])
        self.say(f"An upgrade to Iki {tag} started {started} and didn't finish.")
        if phase == "finishing":
            # The new build is healthy. Finish its timers, record and reopening.
            if self.release != self.record["candidate_release"]:
                raise AttentionError(
                    f"Iki {tag} is running, and its upgrade didn't record its end. Run "
                    f"install.py upgrade from Iki {tag}'s package to finish it."
                )
            self.finish()
            self.after()
            return 0
        failure = self.record.get("failure") or {
            "stage": PHASE_STAGES.get(str(phase), "iki"),
            "message": "The upgrade was interrupted.",
        }
        if phase in {"rolling_back", "applying", "health"}:
            self.record["failure"] = failure
            self.record["phase"] = "rolling_back"
            self.save()
            return self.rolling_back()
        return self.stop(failure["stage"], InstallError(failure["message"]))

    def rolling_back(self) -> int:
        source, point = self.record["source"], self.record["point"]
        self.say(
            f"Rolling Iki back to {source['tag']} from recovery point {point['id']}, taken "
            f"{local_time(point['taken_at'])} (about 10 minutes) ..."
        )
        steps: list[tuple[str, str, Callable[[], None]]] = [
            ("Stop Iki's services", "about a minute", self.stop_services),
            ("Keep the failed attempt's record", "a few seconds", self.keep_attempt),
            (f"Restore the database from recovery point {point['id']}",
             "a few minutes, longer for a large database", self.restore_database),
            (f"Start Iki {source['tag']} again", "a few minutes", self.start_previous),
            (f"Check Iki {source['tag']} and its data before reopening", "a few minutes",
             self.check_previous),
            ("Record the rollback and reopen Iki for changes", "under a minute",
             self.reopen_previous),
        ]  # fmt: skip
        try:
            for number, (title, typical, action) in enumerate(steps, 1):
                self.step(number, len(steps), title, typical, action)
        except (Exception, KeyboardInterrupt) as again:
            self.trace(again)
            raise AttentionError(
                f"The rollback stopped: {explained(again)} Iki stays paused, with no changes "
                "accepted. Run install.py upgrade again to finish the rollback; if it stops "
                f"again, keep {self.directory} for support. The recovery point {point['id']} "
                "is in the backups (docs/installer.md)."
            ) from None
        failure = self.record["failure"]
        candidate = self.record["candidate"]["tag"]
        restored = self.record["rollback"]["database"] == "restored"
        moved, failed_database = (self.record["rollback"].get(k) for k in ("into", "failed"))
        self.close("rolled_back", self.record.get("recorded_in_iki", False))
        if restored and moved:
            self.first_point_of(moved)
        data = (
            f"with its data as it was at {local_time(point['restorable_at'])}: nothing was "
            "lost, because Iki accepted no changes from the start of the upgrade."
            if restored
            else "with its data unchanged: the migration never began."
        )
        if restored and moved:
            data += (
                f" Iki now uses the database {moved}. {failed_database} is as "
                "the attempt left it: keep it as long as your records need it, then have it "
                "dropped. The next upgrade needs an empty database for its rollback again."
            )
        raise RolledBackError(
            f"The upgrade to {candidate} failed and was rolled back. Iki {source['tag']} is "
            f"running at {self.settings.origin} and open for changes, {data} Why it failed: "
            f"{failure['message']} The attempt is in Iki's audit log and in the upgrade "
            "receipt. Correct the cause, or send the receipt to whoever supports this "
            "installation, then run the upgrade again: it takes a new recovery point."
        )

    def stop_services(self) -> None:
        """Nothing writes to the database while it's restored: Iki's pods and jobs stop."""
        self.hold_cronjobs(suspend=True)
        self.migration_log()
        selector = f"app.kubernetes.io/instance={RELEASE}"
        self.kubectl("-n", NAMESPACE, "scale", "deployment", "-l", selector, "--replicas=0")
        self.kubectl("-n", NAMESPACE, "delete", "job", "-l", selector, "--ignore-not-found",
                     "--wait", "--cascade=foreground", timeout=600)  # fmt: skip
        self.kubectl("-n", NAMESPACE, "delete", "pod", PREFLIGHT_POD, "--ignore-not-found",
                     "--wait", timeout=300)  # fmt: skip
        # The installer's own pods, a backup's or a database client's an interruption left.
        self.kubectl("-n", NAMESPACE, "delete", "pod", "-l", backup.JOB_LABEL,
                     "--ignore-not-found", "--wait", timeout=300)  # fmt: skip

        def stopped() -> bool:
            return not (self.get("pods", "-n", NAMESPACE, "-l", selector) or {}).get("items")

        self.wait_until("Iki's pods to stop", stopped, timeout=600)

    def keep_attempt(self) -> None:
        """What the attempt wrote to the audit log, read before a restore removes it."""
        if "attempt_events" in self.record:
            return
        since = self.record["point"]["marker_at"]
        datetime.fromisoformat(since)  # A time Iki printed, checked before it goes in SQL.
        sql = (
            "SELECT coalesce(json_agg(e ORDER BY e.occurred_at), '[]') FROM ("
            "SELECT id::text AS id, occurred_at, action, actor_label, data "
            "FROM iki_audit_event WHERE occurred_at > :'since' ORDER BY occurred_at "
            "LIMIT :limit) e;\n"
        )
        found = self.psql_script(sql, since=since, limit=str(ATTEMPT_EVENTS))
        events = json.loads(found or b"[]")
        self.record["attempt_events"] = events
        self.record["migration_began"] = any(
            e["action"] in {"deployment.migration_started", "deployment.recovery_overridden"}
            for e in events
        )
        self.save()
        install.write_private(self.directory / "attempt-events.json", json.dumps(events).encode())
        self.say(f"  The attempt wrote {len(events)} audit event{'' if len(events) == 1 else 's'}.")

    def restore_database(self) -> None:
        """Into a new database, then swapped in: a restore that fails leaves the failed one."""
        rollback = self.record.setdefault("rollback", {})
        if rollback.get("database"):
            return
        if not self.record.get("migration_began"):
            self.say("  The migration never began, so the database is as it was.")
            rollback["database"] = "unchanged"
            self.save()
            return
        if self.settings.database != "bundled":
            self.restore_external_database()
            return
        databases = set(self.psql("SELECT datname FROM pg_database", database="postgres").split())
        if FAILED_DATABASE.encode() in databases:
            self.say("  The database was restored before the rollback was interrupted.")
            if ROLLBACK_DATABASE.encode() in databases and b"iki" not in databases:
                self.psql(f"ALTER DATABASE {ROLLBACK_DATABASE} RENAME TO iki", database="postgres")
        else:
            if b"iki" in databases:
                self.psql(f"DROP DATABASE IF EXISTS {ROLLBACK_DATABASE}", database="postgres")
                self.psql(f"CREATE DATABASE {ROLLBACK_DATABASE} OWNER iki", database="postgres")
                manager = self.backups()
                configuration = manager.configuration
                pod = manager.database_pod()
                consumer = manager.kubectl_command(
                    "exec", "-i", "-n", NAMESPACE, pod, "-c", "postgres", "--",
                    "pg_restore", "--exit-on-error", f"--dbname={ROLLBACK_DATABASE}",
                )  # fmt: skip
                self.pipe(
                    manager.restic_command(
                        configuration, "dump", self.record["point"]["database"]["snapshot"],
                        "/database.dump",
                    ),
                    consumer,
                    producer_env=manager.restic_env(configuration),
                )  # fmt: skip
                self.psql("ALTER DATABASE iki WITH ALLOW_CONNECTIONS false", database="postgres")
                self.psql(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = 'iki' AND pid <> pg_backend_pid()",
                    database="postgres",
                )
                self.psql(f"ALTER DATABASE iki RENAME TO {FAILED_DATABASE}", database="postgres")
            self.psql(f"ALTER DATABASE {ROLLBACK_DATABASE} RENAME TO iki", database="postgres")
        # A dump carries no database-level grants: Iki's runtime role's, as its migrations give it.
        self.psql("GRANT CONNECT ON DATABASE iki TO iki_app", database="postgres")
        rollback["database"] = "restored"
        self.save()

    def restore_external_database(self) -> None:
        """Into the operator's empty database, in one transaction, then Iki's connections
        are moved to it: the failed one stays as it is, for its operator."""
        rollback = self.record["rollback"]
        target = self.record["rollback_target"]
        manager = self.backups()
        uris = manager.database_uris()
        failed = uris["migrator"].database
        point = self.record["point"]
        if failed != target:
            marker = (
                "SELECT count(*) FROM pg_class WHERE relname = 'iki_audit_event' "
                "AND relkind IN ('r', 'p');\n"
            )
            found = (
                "SELECT count(*) FROM iki_audit_event WHERE id = :'marker' "
                "AND action = 'recovery.point_prepared';\n"
            )
            # Iki is stopped: the point's major chooses the client, not Iki.
            with self.database(target=target) as database:
                restored = b"0"
                if database.script(marker, database="target").strip() == b"1":
                    restored = database.script(found, database="target", marker=point["marker"])
                if restored.strip() == b"1":
                    self.say(f"  {target} already holds the recovery point.")
                else:
                    consumer = database.command(
                        "pg_restore", "--exit-on-error", "--single-transaction",
                        database="target", stdin=True,
                    )  # fmt: skip
                    configuration = manager.configuration
                    self.pipe(
                        manager.restic_command(
                            configuration, "dump", point["database"]["snapshot"],
                            "/database.dump",
                        ),
                        consumer,
                        producer_env=manager.restic_env(configuration),
                    )  # fmt: skip
            # Iki connects to the restored database from now on: the Secrets name it.
            for name, uri in (
                ("iki-db-runtime", uris["app"].to(target)),
                ("iki-db-migrator", uris["migrator"].to(target)),
                (install.PREFLIGHT_SECRET, self.preflight_uri().to(target)),
            ):
                moved = install.secret(self.state.secret_name(name), {"uri": uri.encode()})
                self.kubectl("apply", "-f", "-", stdin=json.dumps(moved).encode())
        rollback |= {"database": "restored", "into": target, "failed": self.record["database"]}
        self.save()
        self.say(f"  Iki's connections now name {target}; {rollback['failed']} is as the attempt "
                 "left it.")  # fmt: skip

    def preflight_uri(self) -> Any:  # noqa: ANN401 - install.DatabaseURI
        name = self.state.secret_name(install.PREFLIGHT_SECRET)
        found = self.get("secret", "-n", NAMESPACE, name)
        if found is None:
            raise InstallError(f"The {name} Secret is missing.")
        uri = base64.b64decode(found["data"]["uri"]).decode().strip()
        return install.database_uri(uri, f"{name} Secret's URI")

    def start_previous(self) -> None:
        revision = self.record.get("helm_revision")
        if revision is None:
            raise InstallError("The upgrade didn't record Iki's previous Helm release.")
        if self.record["rollback"]["database"] == "restored":
            # Repeated on resume, even after the swap. Only the restored database
            # loses its tokens. Leave the attempts for the usual expiry sweep.
            target = self.record["rollback"].get("into")
            with self.database(target=target) as database:
                database.sql(EXPIRE_RESTORED_LEASES, database="target" if target else None)
        self.helm(
            "rollback", RELEASE, str(revision), "--namespace", NAMESPACE, "--no-hooks", "--wait",
            "--timeout", "20m", "--force-conflicts", timeout=1300,
        )  # fmt: skip
        self.backups().wait_for_iki()

    def check_previous(self) -> None:
        """The previous build answers over HTTPS, and finds the restored data whole, before
        anyone can change it again."""
        self.installer().check_readiness()
        self.serving(self.record["source"]["server_image"])
        found = self.kubectl(
            "exec", "-i", "-n", NAMESPACE, f"deploy/{RELEASE}-web", "-c", "web", "--",
            "iki-server", "check_restore", "--json", "--sample", "20",
            timeout=3600, check=False,
        )  # fmt: skip
        report = backup.json_line(found.stdout, "checks", "ok")
        if not report["ok"]:
            failed = ", ".join(c["name"] for c in report["checks"] if not c["ok"])
            raise InstallError(f"Iki {self.record['source']['tag']} found the data isn't whole: "
                               f"{failed}.")  # fmt: skip
        self.say(f"  The data reaches {report['data_until']}, as the recovery point holds it.")

    def reopen_previous(self) -> None:
        rollback = self.record["rollback"]
        if rollback["database"] == "restored" and not self.record.get("replayed"):
            # The restore removed the point's own reports: Iki is told them again. A restore
            # test's evidence names the database it was taken from, so it isn't told to a
            # database Iki moved to: that one gets a point of its own (rolling_back).
            for command, key in (
                ("record_backup", "backup_report"),
                ("record_restore_test", "restore_test"),
            ):
                if command == "record_restore_test" and rollback.get("into"):
                    continue
                if self.record.get(key):
                    self.exec_web(command, "--report", "-",
                                  stdin=json.dumps(self.record[key]).encode())  # fmt: skip
            self.record["replayed"] = True
            self.save()
        failure = self.record["failure"]
        self.record["recorded_in_iki"] = self.tell_iki(
            "rolled_back",
            stage=failure["stage"],
            message=failure["message"],
            database_restored=self.record["rollback"]["database"] == "restored",
            attempt_events=self.record.get("attempt_events", [])[:ATTEMPT_EVENTS],
        )
        self.reopen(f"Upgrade to {self.record['candidate']['tag']} rolled back")
        self.cleanup()
        bundled = self.settings.database == "bundled"
        if self.record["rollback"]["database"] == "restored" and bundled:
            self.psql(f"DROP DATABASE IF EXISTS {FAILED_DATABASE}", database="postgres")

    # -- the database --

    def database(self, target: str | None = None) -> contextlib.AbstractContextManager[Any]:
        """Iki's database (backup.Database): an external one's client is of the point's
        major once there is a point, as Iki may not be running to say it."""
        major = ((self.record.get("point") or {}).get("database") or {}).get("major")
        found: contextlib.AbstractContextManager[Any] = self.backups().database(
            major=major, target=target
        )
        return found

    def psql(self, sql: str, *, database: str = "iki") -> bytes:
        with self.database() as found:
            return bytes(found.sql(sql, database=None if database == "iki" else database))

    def psql_script(self, sql: str, **variables: str) -> bytes:
        """SQL on stdin, with values as psql variables: quoted by psql, never by us."""
        with self.database() as found:
            return bytes(found.script(sql, **variables))

    def exec_web(self, *args: str, stdin: bytes | None = None, timeout: float = 600) -> bytes:
        result = self.kubectl(
            "exec", "-i", "-n", NAMESPACE, f"deploy/{RELEASE}-web", "-c", "web", "--",
            "iki-server", *args, stdin=stdin, timeout=timeout,
        )  # fmt: skip
        if args[:2] == ("read_only_mode", "enable"):
            for line in result.stderr.decode(errors="replace").splitlines():
                if re.match(r"Warning: [0-9]+ running jobs?\.", line):
                    self.say(line)
        return result.stdout


def main(args: argparse.Namespace, package: Path) -> int:
    try:
        return Upgrade(args, package=package).run_command()
    except (StoppedError, RolledBackError) as error:
        print(str(error), file=sys.stderr)
        return error.exit_code

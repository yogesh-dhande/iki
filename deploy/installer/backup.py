"""Backups and the restore test for an installer-managed Iki (ADR 0360, slice 3).

A recovery point holds the database, the files bucket's object versions and the keys
needed to read them back, written encrypted by restic to a directory on this machine, a
mounted NFS or SMB share, or an S3-compatible bucket. Each point carries a recovery marker
(``iki-server prepare_recovery_point``), so the restore test can verify it with Iki's own
commands: it restores the latest point into an isolated namespace on this machine, checks
the schema, the keys and the bytes of every file the records name
(``verify_recovery_point``), records the result where Admin → Backup health shows it, and
removes everything it made. A failed test is told to Org Admins, not just logged.
"""

from __future__ import annotations

import argparse
import base64
import bz2
import contextlib
import ctypes
import fcntl
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import IO, Any

from . import install, preflight, systemd

InstallError = install.InstallError

NAMESPACE = install.NAMESPACE
RESTORE_NAMESPACE = "iki-restore-test"
RESTORE_DATABASE = "iki-restore-db"
RESTORE_OBJECTS = "iki-restore-objects"
RESTORE_LABEL = "installer.ikisci.org/restore-role"
JOB_LABEL = "installer.ikisci.org/job"
MOUNTPOINT = Path("/mnt/iki-backup")
#: The Secrets that read the data back: Django's key, the Fernet keys that encrypt values in
#: the database, and the bundle signing key. Each point carries them, encrypted with the rest.
KEYS = ("iki-secret-key", "iki-encryption-keys", "iki-bundle-key")
#: Where each point's small files are gathered, in memory, before restic stores them.
POINT_DIR = "/run/iki-backup/point"
EVIDENCE_DIR = "/run/iki-backup/evidence"
#: k3s's pod and service networks: the restore test's verifier never reaches them.
CLUSTER_NETWORKS = ("10.42.0.0/16", "10.43.0.0/16")
OPERATOR = "iki-installer"
CNPG_NAMESPACE = "kubernetes.io/metadata.name"
#: How often a recovery point is taken, as systemd says it. The default is hourly.
EVERY = {
    "15m": (15, "*-*-* *:00/15:00"),
    "30m": (30, "*-*-* *:00/30:00"),
    "1h": (60, "*-*-* *:00:00"),
    "2h": (120, "*-*-* 00/2:00:00"),
    "4h": (240, "*-*-* 00/4:00:00"),
    "6h": (360, "*-*-* 00/6:00:00"),
    "12h": (720, "*-*-* 00/12:00:00"),
    "24h": (1440, "*-*-* 01:00:00"),
}
#: How often the restore test runs: at night, after that hour's recovery point.
RESTORE_TEST = {
    "daily": (1, "*-*-* 03:30:00"),
    "weekly": (7, "Sun *-*-* 03:30:00"),
    "monthly": (31, "*-*-01 03:30:00"),
}
RETENTION = {"hourly": 48, "daily": 35, "weekly": 26, "monthly": 24}
#: The tag of a point an upgrade started from. Retention keeps the newest few past the
#: schedule's thinning, so each recent release can be returned to from its last point.
UPGRADE_TAG = "iki-keep=upgrade"
UPGRADE_POINTS_KEPT = 3
#: The complete installer subset run by both timers.
PACKAGE_FILES = (
    "install.py", "preflight.py", "systemd.py", "apt-lock.sh", "backup.py", "backup_pod.py",
    "upgrade.py", "change_settings.py", "release.json", "dependencies.json",
    preflight.RELEASE_MANIFEST, preflight.RELEASE_PROOF,
)  # fmt: skip
#: The timers on the schedule; restarting one applies a changed schedule.
TIMERS = ("iki-backup.timer", "iki-restore-test.timer")
#: A point soon after the machine starts, in case a shutdown cut the last one off. Never
#: started by hand: a timer started after its OnBootSec= has passed elapses at once.
AFTER_BOOT = "iki-backup-after-boot.timer"
UNITS = ("iki-backup.service", "iki-restore-test.service", *TIMERS, AFTER_BOOT)
#: Head room on the target beyond the estimated first recovery point.
ROOM_FACTOR = 1.2
RUNS_KEPT = 200
#: restic's exit code when another command holds the repository's lock.
LOCKED = 11


def gib(size: float) -> str:
    """A size as people read it: GiB from one GiB, MiB below."""
    if size >= preflight.GIB:
        return f"{size / preflight.GIB:.1f} GiB"
    return f"{max(size / (1 << 20), 0.1):.1f} MiB"


def file_versions(count: int) -> str:
    return f"{count} file version{'' if count == 1 else 's'}"


# --- Options ------------------------------------------------------------------------------------


def add_options(parser: argparse.ArgumentParser, *, install_command: bool) -> None:
    """The backup choices: on `install`, optional; on `backup configure`, the target is needed."""
    group = parser.add_argument_group("backups")
    if not install_command:
        group.add_argument(
            "--backup-target",
            required=True,
            help="a directory (/srv/iki-backup), nfs://HOST/EXPORT, smb://HOST/SHARE/DIR or "
            "s3://HOST/BUCKET/PREFIX",
        )
    group.add_argument(
        "--backup-credentials-file",
        type=Path,
        help='private JSON: an SMB share\'s {"username", "password", "domain"} or a bucket\'s '
        '{"access_key_id", "secret_access_key"}',
    )
    group.add_argument("--backup-ca-file", type=Path, help="CA that signs the bucket's endpoint")
    group.add_argument("--backup-region", default="us-east-1", help="the bucket's region")
    group.add_argument(
        "--backup-every", choices=list(EVERY), default="1h", help="how often to take a point"
    )
    for name, default in RETENTION.items():
        group.add_argument(
            f"--keep-{name}",
            type=int,
            default=default,
            metavar="N",
            help=f"{name} points to keep (default {default})",
        )
    group.add_argument(
        "--restore-test-every",
        choices=list(RESTORE_TEST),
        default="weekly",
        help="how often the restore test runs (default weekly)",
    )
    group.add_argument(
        "--recovery-kit-out",
        type=Path,
        help="a new private file for the recovery kit: the key that reads the backups",
    )


def validate_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    target = getattr(args, "backup_target", None)
    if target is None:
        if args.backup_credentials_file or args.backup_ca_file or args.recovery_kit_out:
            parser.error("Set backup options only with --backup-target.")
        return
    try:
        parsed = preflight.parse_backup_target(target)
    except ValueError as error:
        parser.error(str(error))
    if not args.recovery_kit_out or not args.recovery_kit_out.is_absolute():
        parser.error("Backups need --recovery-kit-out, an absolute path for the recovery kit.")
    needs_credentials = parsed.kind == "bucket" or parsed.protocol == "smb"
    if needs_credentials and not args.backup_credentials_file:
        parser.error("This backup target needs --backup-credentials-file.")
    if not needs_credentials and args.backup_credentials_file:
        parser.error("Use --backup-credentials-file only for an SMB share or a bucket.")
    if args.backup_ca_file and parsed.kind != "bucket":
        parser.error("Use --backup-ca-file only for a bucket.")
    if not re.fullmatch(r"[a-z0-9-]{1,32}", args.backup_region):
        parser.error("Provide the bucket's region.")
    keep = [getattr(args, f"keep_{name}") for name in RETENTION]
    if any(n < 0 or n > 10000 for n in keep) or not any(keep):
        parser.error("Keep between 0 and 10000 points of each kind, and some points.")


@dataclass(frozen=True)
class Configuration:
    """What `backup configure` chose. Nothing secret: credentials stay in their files."""

    target: dict[str, Any]
    every: str
    retention: dict[str, int]
    restore_test: str

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> Configuration:
        target = preflight.parse_backup_target(args.backup_target)
        described = asdict(target)
        if target.kind == "bucket":
            described["region"] = args.backup_region
        return cls(
            target=described,
            every=args.backup_every,
            retention={name: getattr(args, f"keep_{name}") for name in RETENTION},
            restore_test=args.restore_test_every,
        )

    @property
    def parsed(self) -> preflight.BackupTarget:
        fields = {k: v for k, v in self.target.items() if k != "region"}
        return preflight.BackupTarget(**fields)

    def described(self, *, on_this_machine: bool, kit_issued_at: str | None) -> dict[str, Any]:
        """As Iki shows it: where, how often, how long, how often tested."""
        return {
            "target": {
                "kind": self.target["kind"],
                "location": self.target["location"],
                "on_this_machine": on_this_machine,
            },
            "every_minutes": EVERY[self.every][0],
            "retention": self.retention,
            "restore_test": {"every_days": RESTORE_TEST[self.restore_test][0]},
            "kit_issued_at": kit_issued_at,
        }


# --- Files the installer writes -----------------------------------------------------------------


def systemd_escape(path: Path) -> str:
    """systemd's name for a mount unit at ``path``: /mnt/iki-backup is mnt-iki\\x2dbackup."""
    parts = [
        "".join(c if c.isalnum() or c in "_." else f"\\x{ord(c):02x}" for c in part)
        for part in path.parts[1:]
    ]
    return "-".join(parts)


def mount_unit(target: preflight.BackupTarget, credentials: Path | None) -> str:
    if target.protocol == "smb":
        kind, what = "cifs", f"//{target.host}/{target.path.lstrip('/')}"
        options = [
            f"credentials={credentials}",
            # SMB 3 or later, encrypted on the wire; files only root can read.
            "vers=3",
            "seal",
            "uid=0",
            "gid=0",
            "file_mode=0600",
            "dir_mode=0700",
        ]
    else:
        kind, what = "nfs", f"{target.host}:{target.path}"
        options = ["vers=4", "hard", "timeo=600"]
    options += ["nosuid", "nodev", "noexec", "_netdev"]
    return (
        "[Unit]\n"
        "Description=Iki backup share\n"
        "Documentation=https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md\n"
        "Wants=network-online.target\n"
        "After=network-online.target\n\n"
        "[Mount]\n"
        f"What={what}\n"
        f"Where={MOUNTPOINT}\n"
        f"Type={kind}\n"
        f"Options={','.join(options)}\n"
        "TimeoutSec=90\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def service_unit(
    description: str, command: str, timeout: str, mount: str | None, retry: bool = False
) -> str:
    requires = f"RequiresMountsFor={MOUNTPOINT}\n" if mount else ""
    # A run that fails after a good one exits RETRY, or one killed (out of memory, say) ends
    # on a signal: systemd runs it again shortly. A stop or shutdown never restarts it.
    again = (
        f"Restart=on-failure\nRestartPreventExitStatus=1 2\nRestartSec={RETRY_AFTER}\n"
        if retry
        else ""
    )
    return (
        "[Unit]\n"
        f"Description={description}\n"
        "Documentation=https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md\n"
        "Wants=network-online.target\n"
        "After=network-online.target k3s.service\n"
        f"{requires}\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart=/usr/bin/python3 -IB {command}\n"
        "Nice=10\n"
        "IOSchedulingClass=best-effort\n"
        "IOSchedulingPriority=7\n"
        f"TimeoutStartSec={timeout}\n"
        "PrivateTmp=yes\n"
        "UMask=0077\n"
        f"{again}"
    )


def timer_unit(description: str, calendar: str, delay: str) -> str:
    return (
        "[Unit]\n"
        f"Description={description}\n\n"
        "[Timer]\n"
        f"OnCalendar={calendar}\n"
        # A machine that was off takes its missed point when it starts.
        "Persistent=true\n"
        f"RandomizedDelaySec={delay}\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def after_boot_timer() -> str:
    return (
        "[Unit]\n"
        "Description=Take an Iki recovery point after the machine starts\n\n"
        "[Timer]\n"
        "OnBootSec=10min\n"
        "Unit=iki-backup.service\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def recovery_kit(*, installation: str, origin: str, location: str, key: str, issued: str) -> bytes:
    return (
        "Iki backup recovery kit\n"
        "=======================\n\n"
        f"Installation:   {installation} ({origin})\n"
        f"Backups:        {location} (a restic repository)\n"
        f"Issued:         {issued}\n\n"
        f"Repository key: {key}\n\n"
        "Keep this kit off this machine, in your organization's password manager or safe,\n"
        "and delete this file. The backups are encrypted with this key: without it nobody\n"
        "can read them, including you, and anyone with it and access to the backups can.\n"
        "To read the backups on another machine, follow 'Read the backups on another\n"
        "machine' in docs/installer.md. The share's or bucket's credentials aren't in it.\n"
    ).encode()


class Rollback:
    """The files `backup configure` replaces, put back if it stops before recording the new
    choice: a failed change of target leaves the backups that worked before running."""

    def __init__(self, files: Sequence[Path], directories: Sequence[Path]) -> None:
        self.directories = list(directories)
        self.saved: dict[Path, tuple[bytes, int] | None] = {}
        for directory in directories:
            for path in directory.iterdir() if directory.is_dir() else ():
                if path.is_file() and not path.is_symlink():
                    self.saved[path] = (path.read_bytes(), path.stat().st_mode & 0o777)
        for path in files:
            self.saved[path] = (
                (path.read_bytes(), path.stat().st_mode & 0o777) if path.is_file() else None
            )
        self.created: list[Path] = []

    def restore(self) -> None:
        for path in self.created:
            path.unlink(missing_ok=True)
        for directory in self.directories:
            for path in directory.iterdir() if directory.is_dir() else ():
                if path.is_file() and path not in self.saved:
                    path.unlink()
        for path, saved in self.saved.items():
            if saved is None:
                path.unlink(missing_ok=True)
            else:
                install.write_private(path, *saved)


def iso(moment: datetime) -> str:
    return install.stamp(moment)


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# --- Running restic and pipelines ---------------------------------------------------------------

Piper = Callable[..., bytes]


def reason(stderr: str) -> str:
    """A failed command's reason: restic's last fatal error, which its retries repeat above,
    or the last lines it wrote."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    fatal = [line.removeprefix("Fatal: ") for line in lines if line.startswith("Fatal: ")]
    return fatal[-1] if fatal else " ".join(lines[-3:])


def run_pipeline(
    producer: Sequence[str],
    consumer: Sequence[str],
    *,
    producer_env: dict[str, str] | None = None,
    consumer_env: dict[str, str] | None = None,
    timeout: float = 6 * 3600,
) -> bytes:
    """``producer | consumer``, both checked: a restore never passes on half a stream."""
    with tempfile.TemporaryFile() as first_err, tempfile.TemporaryFile() as second_err:
        first = subprocess.Popen(  # noqa: S603 - fixed programs; secrets travel in the environment
            producer,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=first_err,
            env={**os.environ, **(producer_env or {})},
        )
        assert first.stdout is not None  # noqa: S101 - set by stdout=PIPE
        second = subprocess.Popen(  # noqa: S603 - fixed programs
            consumer,
            stdin=first.stdout,
            stdout=subprocess.PIPE,
            stderr=second_err,
            env={**os.environ, **(consumer_env or {})},
        )
        first.stdout.close()
        try:
            out, _ = second.communicate(timeout=timeout)
            first.wait(timeout=120)
        except subprocess.TimeoutExpired:
            first.kill()
            second.kill()
            raise InstallError(f"{Path(producer[0]).name} timed out.") from None
        for process, err, command in ((first, first_err, producer), (second, second_err, consumer)):
            if process.returncode:
                err.seek(0)
                detail = reason(err.read().decode(errors="replace"))
                raise InstallError(f"{Path(command[0]).name} failed: {detail}")
    return out


def summary(output: bytes) -> dict[str, Any]:
    """restic's JSON summary line, among its status lines."""
    for line in reversed(output.decode(errors="replace").splitlines()):
        with contextlib.suppress(ValueError):
            found = json.loads(line)
            if isinstance(found, dict) and found.get("message_type") == "summary":
                return found
    raise InstallError("restic reported no summary.")


def json_line(output: bytes, *keys: str) -> dict[str, Any]:
    """The JSON object with these keys among a command's output lines (Iki logs to stdout)."""
    for line in reversed(output.decode(errors="replace").splitlines()):
        if line.startswith("{"):
            with contextlib.suppress(ValueError):
                found = json.loads(line)
                if isinstance(found, dict) and all(key in found for key in keys):
                    return found
    raise InstallError(f"Expected a report with {', '.join(keys)}.")


@contextlib.contextmanager
def locked(
    lock: Path, *, shared: bool = False, busy: str, wait: float = 0, interval: float = 10
) -> Iterator[int]:
    """Hold ``lock``, waiting up to ``wait`` seconds for whoever holds it. Shared, it also
    waits while an installer command waits for it, so jobs can't keep that command out."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                if shared and install.pending(lock):
                    raise BlockingIOError
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise InstallError(busy) from None
                time.sleep(interval)
        yield fd
    finally:
        os.close(fd)


#: How long a scheduled point or test waits for an install, upgrade or configure to finish.
WAIT_FOR_INSTALLER = 3600
#: The exit status that has systemd run a failed backup again after RETRY_AFTER: EX_TEMPFAIL.
RETRY = 75
RETRY_AFTER = "5min"
#: How long a backup waits for Iki and its database to be ready, as after a restart.
WAIT_FOR_IKI = 1200
#: Reports Iki couldn't take yet, kept to send with the next.
UNSENT_KEPT = 50


class RetrySoonError(InstallError):
    """The run failed after a good one: systemd tries again after RETRY_AFTER."""

    exit_code = RETRY


class StoppedError(InstallError):
    """The run was stopped from outside: the machine shutting down, or its service stopping."""


class StageError(InstallError):
    """A step failed: ``stage`` says which, for the record Iki keeps."""

    def __init__(self, stage: str, message: str) -> None:
        super().__init__(message)
        self.stage = stage


@contextlib.contextmanager
def stage(name: str) -> Iterator[None]:
    try:
        yield
    except StageError:
        raise
    except InstallError as error:
        raise StageError(name, str(error)) from None
    except Exception as error:
        raise StageError(name, f"{type(error).__name__}: {error}") from None


# --- The manager --------------------------------------------------------------------------------


#: The mail server's settings, which a restore test's copy of Iki goes without.
RESTORE_WITHOUT_EMAIL = (
    "IKI_EMAIL_URL",
    "IKI_EMAIL_FROM",
    "IKI_EMAIL_ALLOW_PLAINTEXT",
    "IKI_EMAIL_CA_FILE",
)


def _activate(staged: Path, target: Path) -> None:
    """Publish a complete directory in one rename on the installer's Ubuntu host."""
    directory = os.open(staged, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    parent = os.open(target.parent, os.O_DIRECTORY)
    try:
        if target.exists() or target.is_symlink():
            # os.replace cannot replace a populated directory. Linux RENAME_EXCHANGE
            # leaves the previous copy at the staging name for cleanup.
            exchange = ctypes.CDLL(None, use_errno=True).renameat2
            exchange.argtypes = [
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_uint,
            ]
            rename_exchange = 2
            if exchange(
                parent, os.fsencode(staged.name), parent, os.fsencode(target.name), rename_exchange
            ):
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error), target)
        else:
            staged.replace(target)
        os.fsync(parent)
    finally:
        os.close(parent)


def _discard_stage(path: Path) -> None:
    if not path.is_symlink() and path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


class Backups(install.ClusterTools):
    """Configure, take and test recovery points for this machine's installation."""

    def __init__(
        self,
        *,
        package: Path,
        paths: install.Paths | None = None,
        runner: install.Runner = install.run_command,
        piper: Piper = run_pipeline,
        out: IO[str] = sys.stdout,
        state: install.State | None = None,
        installing: bool = False,
        installed: tuple[preflight.Release, dict[str, Any]] | None = None,
        operator: str = f"{OPERATOR} backup",
    ) -> None:
        """``installed`` is the release and pins the machine runs, when this package is
        another's: an upgrade takes and tests its point with the build it upgrades from.
        ``operator`` is who each point's recovery marker names."""
        self.package = package
        self.paths = paths or install.Paths()
        self.run = runner
        self.pipe = piper
        self.out = out
        self.release, self.dependencies = installed or preflight.read_package(package)
        self.operator = operator
        #: The report of the latest run, as Iki was told it.
        self.last_run: dict[str, Any] | None = None
        loaded = state or install.State.load(self.paths.state)
        if loaded is None or not (loaded.completed_at or installing):
            raise InstallError(
                "No completed Iki installation on this machine. Finish the install first."
            )
        self.state = loaded
        self.settings = install.Settings(**loaded.settings)

    # -- paths --

    def at(self, path: str) -> Path:
        return self.paths.at(path)

    @property
    def etc(self) -> Path:
        return self.at("/etc/iki/backup")

    @property
    def key_file(self) -> Path:
        return self.etc / "repository.key"

    @property
    def work(self) -> Path:
        return self.paths.state_dir / "backup"

    @property
    def copy(self) -> Path:
        """The installer the timers run: a verified copy of this package."""
        return self.paths.state_dir / "installer"

    @property
    def data(self) -> Path:
        return self.paths.data(self.settings)

    @property
    def configuration(self) -> Configuration:
        stored = self.state.backup
        if not stored:
            raise InstallError(
                "Backups aren't configured. Run install.py backup configure (docs/installer.md)."
            )
        return Configuration(**stored["configuration"])

    @property
    def repository_id(self) -> str:
        return str((self.state.backup or {}).get("repository_id", ""))

    def say(self, message: str) -> None:
        print(message, file=self.out, flush=True)

    # -- restic --

    def repository(self, configuration: Configuration) -> str:
        target = configuration.parsed
        if target.kind == "disk":
            return str(self.at(target.path))
        if target.kind == "share":
            return str(self.at(str(MOUNTPOINT)))
        return f"s3:{target.endpoint}/{target.bucket}{'/' + target.prefix if target.prefix else ''}"

    def restic_env(self, configuration: Configuration) -> dict[str, str]:
        env = {
            "RESTIC_REPOSITORY": self.repository(configuration),
            "RESTIC_PASSWORD_FILE": str(self.key_file),
            "RESTIC_CACHE_DIR": str(self.work / "cache"),
            "RESTIC_PROGRESS_FPS": "0.016",
        }
        if configuration.target["kind"] == "bucket":
            credentials = json.loads(
                install.read_secret_file(self.etc / "bucket.json", "backup bucket credentials")
            )
            env |= {
                "AWS_ACCESS_KEY_ID": credentials["access_key_id"],
                "AWS_SECRET_ACCESS_KEY": credentials["secret_access_key"],
                "AWS_DEFAULT_REGION": configuration.target["region"],
            }
        return env

    def restic_command(self, configuration: Configuration, *args: str) -> list[str]:
        flags = ["--retry-lock", "30m"]
        if (self.etc / "target-ca.pem").exists():
            flags += ["--cacert", str(self.etc / "target-ca.pem")]
        return [str(self.paths.tools / "restic"), *flags, *args]

    def restic(
        self,
        configuration: Configuration,
        *args: str,
        timeout: float = 3600,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        return self.run(
            *self.restic_command(configuration, *args),
            timeout=timeout,
            check=check,
            env=self.restic_env(configuration),
        )

    def snapshots(self, configuration: Configuration, part: str) -> list[dict[str, Any]]:
        output = self.restic(
            configuration, "snapshots", "--json", "--tag", f"iki-part={part}"
        ).stdout
        found = json.loads(output or b"[]")
        return sorted(found, key=lambda snapshot: snapshot["time"])

    def dump(self, configuration: Configuration, snapshot: str, path: str) -> bytes:
        return self.restic(configuration, "dump", snapshot, path).stdout

    # -- cluster helpers --

    def exec_web(self, *args: str, stdin: bytes | None = None, timeout: float = 600) -> bytes:
        return self.kubectl(
            "exec", "-i", "-n", NAMESPACE, f"deploy/{install.RELEASE}-web", "-c", "web", "--",
            "iki-server", *args, stdin=stdin, timeout=timeout,
        ).stdout  # fmt: skip

    def kubectl_command(self, *args: str) -> list[str]:
        return [str(self.paths.k3s), "kubectl", "--kubeconfig", str(self.paths.kubeconfig), *args]

    def pod_script(self) -> str:
        return (self.package / "backup_pod.py").read_text("utf-8")

    def ops_pod(
        self,
        name: str,
        namespace: str,
        labels: dict[str, str],
        *,
        env: dict[str, str] | None = None,
        drop: Sequence[str] = (),
    ) -> dict[str, Any]:
        """A pod for commands, from the web Deployment's build, environment and volumes: it
        idles until the installer is done with it. ``drop`` names volumes it goes without."""
        web = self.get("deployment", "-n", NAMESPACE, f"{install.RELEASE}-web")
        if web is None:
            raise InstallError("Iki's web Deployment is missing. Check the installation.")
        pod = install.idle_pod(
            web["spec"]["template"]["spec"],
            {"name": name, "namespace": namespace, "labels": labels},
            env=[{"name": k, "value": v} for k, v in (env or {}).items()],
            drop=drop,
        )
        pod["spec"]["volumes"].append({"name": "work", "emptyDir": {"sizeLimit": "4Gi"}})
        [container] = pod["spec"]["containers"]
        container["volumeMounts"].append({"name": "work", "mountPath": "/work"})
        return pod

    def start_pod(self, pod: dict[str, Any]) -> None:
        self.kubectl("create", "-f", "-", stdin=json.dumps(pod).encode())
        namespace, name = pod["metadata"]["namespace"], pod["metadata"]["name"]
        self.kubectl(
            "-n", namespace, "wait", "--for=condition=Ready", f"pod/{name}", "--timeout=600s",
            timeout=660,
        )  # fmt: skip

    def in_pod(
        self,
        namespace: str,
        pod: str,
        *command: str,
        stdin: bytes | None = None,
        timeout: float = 3600,
    ) -> bytes:
        return self.kubectl(
            "exec", "-i", "-n", namespace, pod, "-c", "web", "--", *command,
            stdin=stdin, timeout=timeout,
        ).stdout  # fmt: skip

    def pod_python(self, namespace: str, pod: str, *args: str, timeout: float = 3600) -> bytes:
        return self.in_pod(
            namespace, pod, "python", "-c", self.pod_script(), *args, timeout=timeout
        )

    def database_pod(
        self, namespace: str = NAMESPACE, cluster: str = install.DATABASE_CLUSTER
    ) -> str:
        pod = self.kubectl(
            "-n", namespace, "get", "pods",
            "-l", f"cnpg.io/cluster={cluster},cnpg.io/instanceRole=primary",
            "-o", "jsonpath={.items[0].metadata.name}",
        ).stdout.decode().strip()  # fmt: skip
        if not pod:
            raise InstallError("PostgreSQL's primary isn't running.")
        return pod

    def key_versions(self) -> dict[str, str]:
        return install.secret_fingerprints(self.secret_values())

    # -- the database --

    @property
    def external(self) -> bool:
        return bool(self.settings.database != "bundled")

    def database_uris(self) -> dict[str, install.DatabaseURI]:
        """The external database's schema owner and app role, as Iki connects as them."""
        found = {}
        for what, installed in (("migrator", "iki-db-migrator"), ("app", "iki-db-runtime")):
            name = self.state.secret_name(installed)
            data = (self.get("secret", "-n", NAMESPACE, name) or {}).get("data", {})
            if "uri" not in data:
                raise InstallError(f"The {name} Secret is missing. Check the installation.")
            uri = base64.b64decode(data["uri"]).decode().strip()
            found[what] = install.database_uri(uri, f"{name} Secret's URI")
        return found

    def database_roles(self) -> dict[str, str]:
        """Who owns Iki's schema and who Iki runs as: a point restores with them."""
        if not self.external:
            return {"owner": "iki", "app": "iki_app"}
        uris = self.database_uris()
        return {"owner": uris["migrator"].role, "app": uris["app"].role}

    def server_major(self) -> str:
        """The PostgreSQL major the database runs, as Iki finds it."""
        if not self.external:
            return str(self.dependencies["cloudnative_pg"]["postgresql_version"].split(".")[0])
        code = (
            "from django.db import connection; connection.ensure_connection(); "
            "print(connection.pg_version // 10000)"
        )
        found = self.exec_web("shell", "-c", code).decode().split()
        if not found or not found[-1].isdigit():
            raise InstallError("Iki didn't report its database's PostgreSQL version.")
        return found[-1]

    @contextlib.contextmanager
    def database(
        self, *, major: str | None = None, target: str | None = None
    ) -> Iterator[Database]:
        """Iki's database: the bundled cluster's primary, or the external server through a
        client pod of its major, as Iki's schema owner over verified TLS. ``target`` names
        an external database a rollback restores into."""
        if not self.external:
            yield Database(self, self.database_pod(), "postgres", external=False)
            return
        migrator = self.database_uris()["migrator"]
        image = install.postgresql_image(
            self.dependencies["cloudnative_pg"], major or self.server_major()
        )
        name = f"iki-db-client-{secrets.token_hex(4)}"
        uris = {"source": migrator.checked().encode()}
        if target:
            uris["target"] = migrator.checked(target).encode()
        labels = {
            "app.kubernetes.io/name": "iki",
            "app.kubernetes.io/instance": install.RELEASE,
            # The chart's egress policy lets maintenance pods reach the database.
            "app.kubernetes.io/component": "maintenance",
            JOB_LABEL: "database",
        }
        self.kubectl("create", "-f", "-", stdin=json.dumps(install.secret(name, uris)).encode())
        try:
            ca = self.state.secret_name("iki-db-ca")
            self.start_pod(database_client(name, image, labels, ca))
            yield Database(self, name, "postgres", external=True)
        finally:
            self.kubectl("-n", NAMESPACE, "delete", "pod", name, "--ignore-not-found",
                         "--wait=false", check=False)  # fmt: skip
            self.kubectl("-n", NAMESPACE, "delete", "secret", name, "--ignore-not-found",
                         check=False)  # fmt: skip

    def secret_values(self, namespace: str = NAMESPACE) -> dict[str, dict[str, str]]:
        """The key Secrets' data, base64 as Kubernetes keeps it."""
        found = {}
        for name in KEYS:
            secret = self.get("secret", "-n", namespace, name)
            if secret is None:
                raise InstallError(f"The {name} Secret is missing.")
            found[name] = dict(secret["data"])
        return found

    # -- configure --

    def configure(self, args: argparse.Namespace) -> int:
        """Set up the target, the repository, the recovery kit and the timers, then take the
        first point and test it. Running it again with the same target keeps the repository
        and its key; a new target gets a new repository, key and kit. If it stops before the
        new choice is recorded, the backups configured before keep running unchanged."""
        configuration = Configuration.from_args(args)
        target = configuration.parsed
        previous = self.state.backup or {}
        same = previous.get("configuration", {}).get("target") == configuration.target
        self.say(f"Backups to {target.location}")
        credentials = self.check_credentials(args, target)
        reissue = not (same and args.recovery_kit_out.exists())
        if reissue:
            self.check_kit_path(args.recovery_kit_out)
        mount_file = self.at(f"/etc/systemd/system/{systemd_escape(MOUNTPOINT)}.mount")
        rollback = Rollback(
            [mount_file, *(self.at(f"/etc/systemd/system/{u}") for u in UNITS)],
            [self.etc, self.copy],
        )
        self.install_restic()
        mount = None
        changed = False
        try:
            with systemd.changes(self.paths, self.run, self.out) as control:
                changed = True
                hashes = self.install_package()
                mount = self.prepare_target(
                    configuration, credentials, args.backup_ca_file, control
                )
                self.check_target(configuration)
                self.install_units(configuration, mount, control)
            fresh = not (same and self.key_file.exists())
            if fresh:
                install.write_private(self.key_file, install.token(64) + b"\n", 0o400)
            issued = install.stamp() if reissue else previous["kit_issued_at"]
            if reissue:
                # Before the repository exists: nothing is ever written that the kit can't read.
                rollback.created.append(args.recovery_kit_out)
                self.write_kit(
                    args.recovery_kit_out,
                    recovery_kit(
                        installation=self.state.installation_id,
                        origin=self.settings.origin,
                        location=target.location,
                        key=install.read_secret_file(self.key_file, "repository key")
                        .decode()
                        .strip(),
                        issued=issued,
                    ),
                )
            repository_id = self.init_repository(configuration, fresh=fresh)
            self.state.backup = {
                "configuration": asdict(configuration),
                "repository_id": repository_id,
                "configured_at": install.stamp(),
                "automatic_updates": control.receipt,
                "kit_issued_at": issued,
                "mount": mount,
                "package": hashes,
            }
            self.state.event(
                "backups_configured", target=target.location, operator=install.operator()
            )
            self.state.save(self.paths.state)
        except BaseException:
            self.state.backup = previous or None
            if changed:
                self.undo(rollback, mount, previous.get("mount"))
            raise
        if reissue:
            self.say(
                f"Recovery kit written to {args.recovery_kit_out}. Move it off this machine, "
                "then delete the file: without it the backups can't be read."
            )
        self.say("Taking the first recovery point ...")
        self.run_backup()
        self.say("Running the restore test ...")
        result = self.restore_test()
        return 0 if result["result"] == "passed" else 1

    def undo(self, rollback: Rollback, mount: str | None, previous: str | None) -> None:
        # Even if waiting for apt or stopping a mount fails, put the files and keys back.
        with contextlib.ExitStack() as files:
            files.callback(rollback.restore)
            with systemd.changes(self.paths, self.run, self.out) as control:
                if mount:
                    control("disable", "--now", mount, check=False)
                files.close()
                control("daemon-reload", check=False)
                if previous:
                    control("enable", "--now", previous, check=False, timeout=180)
                if (self.state.backup or {}).get("configuration"):
                    control("restart", *TIMERS, check=False)
                else:
                    control("disable", "--now", *TIMERS, AFTER_BOOT, check=False)

    def check_credentials(
        self, args: argparse.Namespace, target: preflight.BackupTarget
    ) -> dict[str, str] | None:
        if args.backup_credentials_file is None:
            return None
        payload = install.read_secret_file(args.backup_credentials_file, "backup credentials")
        try:
            data = json.loads(payload)
        except ValueError:
            data = None
        if target.kind == "bucket":
            expected, optional = {"access_key_id", "secret_access_key"}, set()
        else:
            expected, optional = {"username", "password"}, {"domain"}
        if (
            not isinstance(data, dict)
            or not expected <= set(data) <= expected | optional
            or not all(isinstance(v, str) and v and "\n" not in v for v in data.values())
        ):
            names = " and ".join(sorted(expected))
            raise InstallError(f"The backup credentials must be JSON with {names}.")
        return data

    def check_kit_path(self, target: Path) -> None:
        parent = target.parent
        if not parent.is_dir() or (parent.stat().st_uid != 0 and self.paths.root == Path("/")):
            raise InstallError("Put the recovery kit in an existing root-owned directory.")
        if parent.stat().st_mode & 0o022:
            raise InstallError("Put the recovery kit in a directory others cannot write.")
        if target.exists():
            raise InstallError("Choose a new path for the recovery kit.")

    def write_kit(self, target: Path, kit: bytes) -> None:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(kit)

    def install_restic(self) -> None:
        pin = self.dependencies["restic"]["binaries"][install.architecture()]
        archive = install.fetch_pinned(self.paths, pin["url"], pin["sha256"])
        binary = bz2.decompress(archive.read_bytes())
        install.write_private(self.paths.tools / "restic", binary, 0o700)
        version = self.run(str(self.paths.tools / "restic"), "version").stdout.decode()
        if self.dependencies["restic"]["version"].lstrip("v") not in version:
            raise InstallError("The restic binary isn't the pinned version.")

    def install_package(self) -> dict[str, str]:
        """Stage and verify the timer files under the installer lock, then publish together."""
        staged = self.copy.with_name(".installer-staging")
        # A stopped process can leave a partial stage or the previous complete copy.
        _discard_stage(staged)
        staged.mkdir(parents=True, mode=0o700)
        hashes = {}
        try:
            for name in PACKAGE_FILES:
                payload = (self.package / name).read_bytes()
                path = staged / name
                install.write_private(path, payload)
                hashes[name] = install.sha256_file(path)
                if hashes[name] != install.sha256_bytes(payload):
                    raise InstallError(f"The staged copy of {name} differs from the package.")
            _activate(staged, self.copy)
            return hashes
        finally:
            _discard_stage(staged)

    def package_matches(self) -> bool:
        """Check the timers' own copy even when running from an extracted release."""
        expected = (self.state.backup or {}).get("package")
        if not isinstance(expected, dict) or self.copy.is_symlink() or not self.copy.is_dir():
            return False
        files = list(self.copy.iterdir())
        if any(p.is_symlink() or not p.is_file() for p in files):
            return False
        return set(expected) == set(PACKAGE_FILES) and expected == {
            p.name: install.sha256_file(p) for p in files
        }

    def verify_package(self) -> None:
        """The timers' copy is the one configure wrote: refuse one changed since."""
        if self.package.resolve() == self.copy.resolve() and not self.package_matches():
            raise InstallError(
                f"{self.copy} was changed outside the installer. Run backup configure again."
            )

    def prepare_target(
        self,
        configuration: Configuration,
        credentials: dict[str, str] | None,
        ca_file: Path | None,
        control: systemd.Controller,
    ) -> str | None:
        """Store the target's credentials privately and mount a share; returns the mount
        unit's name, if any."""
        target = configuration.parsed
        self.etc.mkdir(parents=True, exist_ok=True, mode=0o700)
        for stale in ("smb-credentials", "bucket.json", "target-ca.pem"):
            (self.etc / stale).unlink(missing_ok=True)
        previous = (self.state.backup or {}).get("mount")
        if previous:
            control("disable", "--now", previous, check=False)
        if target.kind == "bucket":
            install.write_private(self.etc / "bucket.json", json.dumps(credentials).encode())
            if ca_file:
                ca = install.read_public_file(ca_file, "backup CA")
                install.write_private(self.etc / "target-ca.pem", ca, 0o644)
            return None
        if target.kind == "disk":
            return None
        helper = {"nfs": "mount.nfs", "smb": "mount.cifs"}[target.protocol or ""]
        if not any(self.at(f"{d}/{helper}").exists() for d in ("/usr/sbin", "/sbin")):
            package = "nfs-common" if target.protocol == "nfs" else "cifs-utils"
            raise InstallError(f"Mounting the share needs {helper}: sudo apt install {package}")
        secret_path = None
        if target.protocol == "smb" and credentials:
            secret_path = self.etc / "smb-credentials"
            body = "".join(f"{key}={value}\n" for key, value in sorted(credentials.items()))
            install.write_private(secret_path, body.encode())
        unit = f"{systemd_escape(MOUNTPOINT)}.mount"
        self.at(str(MOUNTPOINT)).mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = mount_unit(target, secret_path).encode()
        install.write_private(self.at(f"/etc/systemd/system/{unit}"), payload, 0o644)
        control("daemon-reload")
        try:
            control("enable", "--now", unit, timeout=180)
        except InstallError:
            raise InstallError(
                f"Could not mount {target.location}. Check the address, that this machine may "
                "mount it, and the credentials: journalctl -u " + unit
            ) from None
        return unit

    def target_path(self, configuration: Configuration) -> Path | None:
        target = configuration.parsed
        if target.kind == "disk":
            return self.at(target.path)
        if target.kind == "share":
            return self.at(str(MOUNTPOINT))
        return None

    def check_target(self, configuration: Configuration) -> list[preflight.Check]:
        """Writable, and room for the first point: in plain words, before anything is stored."""
        path = self.target_path(configuration)
        checks: list[preflight.Check] = []
        if path is None:
            checks.append(
                preflight.Check(
                    "backup_room",
                    True,
                    "The bucket's capacity is its provider's: Iki can't check it. The first "
                    "backup proves that it can be written.",
                )
            )
        else:
            data = self.data.resolve()
            resolved = path.resolve()
            if resolved == data or data in resolved.parents or resolved in data.parents:
                raise InstallError("Keep backups outside Iki's data directory.")
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            probe = path / f".iki-write-check-{uuid.uuid4().hex}"
            sample = secrets.token_bytes(1 << 20)
            try:
                install.write_private(probe, sample)
                written = probe.read_bytes() == sample
            except OSError:
                written = False
            finally:
                with contextlib.suppress(OSError):
                    probe.unlink()
            checks.append(
                preflight.Check(
                    "backup_writable",
                    written,
                    f"Wrote and read back a test file in {configuration.target['location']}."
                    if written
                    else f"Could not write a test file in {configuration.target['location']}. "
                    "Give root write access there (on an NFS share, a directory root can write "
                    "despite root squashing).",
                )
            )
            need = int(self.estimate() * ROOM_FACTOR) + preflight.GIB
            free = shutil.disk_usage(path).free
            checks.append(
                preflight.Check(
                    "backup_room",
                    free >= need,
                    f"The backup target has {gib(free)} free. The first recovery point needs "
                    f"about {gib(need)}"
                    + (
                        ", so there's room."
                        if free >= need
                        else ": free space or choose a larger target."
                    ),
                )
            )
        for check in checks:
            self.say(f"{'PASS' if check.passed else 'FAIL'} {check.id}: {check.detail}")
        if not all(check.passed for check in checks):
            raise InstallError("The backup target failed its checks. Correct them and run again.")
        return checks

    def estimate(self) -> int:
        """The database and the files, as they take space on this machine now."""
        total = 0
        for name in ("postgresql", "objects"):
            for root, _, files in os.walk(self.data / name):
                for file in files:
                    with contextlib.suppress(OSError):
                        total += (Path(root) / file).lstat().st_blocks * 512
        return total

    def init_repository(self, configuration: Configuration, *, fresh: bool) -> str:
        found = self.restic(configuration, "cat", "config", check=False)
        if found.returncode == 12:
            raise InstallError(
                "The backup target holds a restic repository with another key. Choose an "
                "empty location, or restore this machine's earlier configuration."
            )
        if found.returncode == 0:
            if fresh:
                raise InstallError(
                    "The backup target already holds a repository. Choose an empty location."
                )
        elif found.returncode == 10:
            path = self.target_path(configuration)
            if path is not None and any(
                p for p in path.iterdir() if p.name != "lost+found" and not p.name.startswith(".")
            ):
                raise InstallError("The backup target holds other files. Choose an empty one.")
            self.restic(configuration, "init", timeout=600)
            found = self.restic(configuration, "cat", "config")
        else:
            raise InstallError(
                "Could not open the backup target with restic: "
                + found.stderr.decode(errors="replace").strip()[-300:]
            )
        return str(json.loads(found.stdout)["id"])

    def install_units(
        self, configuration: Configuration, mount: str | None, control: systemd.Controller
    ) -> None:
        command = f"{self.copy / 'install.py'}"
        units = {
            "iki-backup.service": service_unit(
                "Iki recovery point", f"{command} backup run", "6h", mount, retry=True
            ),
            "iki-backup.timer": timer_unit(
                "Take Iki recovery points", EVERY[configuration.every][1], "120"
            ),
            "iki-restore-test.service": service_unit(
                "Iki restore test", f"{command} restore-test", "12h", mount
            ),
            "iki-restore-test.timer": timer_unit(
                "Run Iki's restore test", RESTORE_TEST[configuration.restore_test][1], "1800"
            ),
            AFTER_BOOT: after_boot_timer(),
        }
        for name, text in units.items():
            install.write_private(self.at(f"/etc/systemd/system/{name}"), text.encode(), 0o644)
        control("daemon-reload")
        control("enable", *TIMERS, AFTER_BOOT)
        control("restart", *TIMERS)

    # -- a recovery point --

    def take(self) -> int:
        """Take a point under the scheduled job's locks and record its outcome."""
        self.verify_package()

        def stop(signum: int, frame: object) -> None:
            raise StoppedError(
                "The backup was stopped before it finished, by the machine shutting down "
                "or its service stopping."
            )

        previous = signal.signal(signal.SIGTERM, stop)
        try:
            self.run_backup()
        except StageError as error:
            if self.retry_soon():
                raise RetrySoonError(f"{error} Trying again in five minutes.") from None
            raise
        finally:
            signal.signal(signal.SIGTERM, previous)
        return 0

    def retry_soon(self) -> bool:
        """Whether systemd runs this failed backup again shortly: only under systemd, and
        only after a run that worked, so a lasting fault is one failure per point."""
        runs: list[dict[str, Any]] = []
        with contextlib.suppress(FileNotFoundError, ValueError):
            runs = json.loads((self.work / "runs.json").read_bytes())
        before = runs[-2] if len(runs) > 1 else None
        return bool(os.environ.get("INVOCATION_ID")) and (before or {}).get("result") != "failed"

    def run_backup(self, *, upgrade: bool = False) -> dict[str, Any]:
        """Take a point and apply retention. An ``upgrade``'s point is the one its rollback
        restores, and is kept past retention for the next few upgrades."""
        configuration = self.configuration
        started = install.now()
        try:
            point = self.backup_point(configuration, upgrade=upgrade)
            with stage("retention"):
                points = self.apply_retention(configuration)
        except StageError as error:
            self.record_run(
                configuration, {"result": "failed", "stage": error.stage, "message": str(error)}
            )
            raise
        self.record_run(configuration, {"result": "ok", "point": point, "repository": points})
        self.say(
            f"Recovery point {point['id']}: database {gib(point['database']['bytes'])}, "
            f"{file_versions(point['files']['versions'])} ({point['files']['new_versions']} new), "
            f"in {int((install.now() - started).total_seconds())} s"
        )
        return point

    def wait_for_iki(self) -> None:
        """Iki and its database ready, as they are again a few minutes after a restart: an
        external database is its operator's to keep running."""
        wait = f"--timeout={WAIT_FOR_IKI}s"
        self.kubectl(
            "-n", NAMESPACE, "wait", "--for=condition=Available",
            f"deploy/{install.RELEASE}-web", wait, timeout=WAIT_FOR_IKI + 60,
        )  # fmt: skip
        if self.external:
            return
        self.kubectl(
            "-n", NAMESPACE, "wait", "--for=condition=Ready", "pod",
            "-l", f"cnpg.io/cluster={install.DATABASE_CLUSTER},cnpg.io/instanceRole=primary",
            wait, timeout=WAIT_FOR_IKI + 60,
        )  # fmt: skip

    def backup_point(
        self, configuration: Configuration, *, upgrade: bool = False
    ) -> dict[str, Any]:
        point_id = f"{install.now().strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(2)}"
        tags = ["--tag", f"iki-point={point_id}", "--host", self.state.installation_id]
        if upgrade:
            tags += ["--tag", UPGRADE_TAG]
        with stage("target"):
            self.restic(configuration, "cat", "config")
        with stage("database"):
            self.wait_for_iki()
            prepared = self.exec_web(
                "prepare_recovery_point", "--image", self.release["server_image"],
                "--operator", self.operator,
            ).decode()  # fmt: skip
            found = re.findall(r"^([0-9a-f-]{36}) (\S+)$", prepared, re.MULTILINE)
            if not found:
                raise InstallError("Iki wrote no recovery marker.")
            marker, marker_at = found[-1]
            restorable_at = install.now()
            major = self.server_major()
            roles = self.database_roles()
            with self.database(major=major) as source:
                size = int(source.sql("SELECT pg_database_size(current_database())").strip())
                dump = source.command("pg_dump", "--format=custom", "--compress=0")
                database = summary(
                    self.restic(
                        configuration, "backup", "--json", "--stdin-filename", "database.dump",
                        "--tag", "iki-part=database", *tags, "--stdin-from-command", "--",
                        *dump, timeout=6 * 3600,
                    ).stdout
                )  # fmt: skip
        with stage("files"):
            files = self.backup_files(configuration, tags)
        with stage("keys"):
            keys = self.secret_values()
            versions = install.secret_fingerprints(keys)
        point = {
            "schema_version": 1,
            "id": point_id,
            "installation_id": self.state.installation_id,
            "taken_at": install.stamp(),
            # To the microsecond, as the marker's time is: cut to the second, a point taken
            # in the marker's second would read as older than its marker, and fail its check.
            "restorable_at": restorable_at.isoformat().replace("+00:00", "Z"),
            "files_listed_at": files["listed_at"],
            "marker": marker,
            "marker_at": marker_at,
            "release": self.release,
            "database": {
                "snapshot": database["snapshot_id"],
                "bytes": int(database.get("total_bytes_processed", 0)),
                "size": size,
                # What its restore needs: a server of this major, and these roles.
                "major": major,
                "roles": roles,
            },
            "files": {k: v for k, v in files.items() if k not in {"listed_at", "objects"}},
            "keys": {"names": list(KEYS), "versions": versions},
        }
        with stage("keys"):
            self.write_point(configuration, point, keys, files["objects"], tags)
        # Only now, with the point complete, do later points rely on its file archive: a
        # run that failed before this leaves an archive no point names, which retention drops.
        self.save_index(
            configuration, {f"{row['k']}\0{row['v']}": row["f"] for row in files["objects"]}
        )
        return point

    def backup_files(self, configuration: Configuration, tags: list[str]) -> dict[str, Any]:
        """New object versions since the last point, as one tar; every version the point
        needs is listed, with the snapshot that holds it."""
        index = self.load_index(configuration)
        pod = f"iki-backup-{secrets.token_hex(4)}"
        labels = {
            "app.kubernetes.io/name": "iki",
            "app.kubernetes.io/instance": install.RELEASE,
            # The chart's egress policies let maintenance pods reach the database and files.
            "app.kubernetes.io/component": "maintenance",
            JOB_LABEL: "backup",
        }
        self.start_pod(self.ops_pod(pod, NAMESPACE, labels))
        try:
            listing = self.pod_python(NAMESPACE, pod, "list")
            listed_at = install.stamp()
            objects = [json.loads(line) for line in listing.decode().splitlines() if line.strip()]
            delta = [row for row in objects if f"{row['k']}\0{row['v']}" not in index]
            snapshot = None
            if delta:
                payload = "".join(
                    json.dumps({"k": r["k"], "v": r["v"], "m": r["m"]}) + "\n" for r in delta
                ).encode()
                self.in_pod(NAMESPACE, pod, "sh", "-c", "cat > /work/delta.jsonl", stdin=payload)
                producer = self.kubectl_command(
                    "exec", "-n", NAMESPACE, pod, "-c", "web", "--",
                    "python", "-c", self.pod_script(), "tar", "/work/delta.jsonl",
                )  # fmt: skip
                snapshot = summary(
                    self.restic(
                        configuration, "backup", "--json", "--stdin-filename", "files.tar",
                        "--tag", "iki-part=files", *tags, "--stdin-from-command", "--", *producer,
                        timeout=6 * 3600,
                    ).stdout
                )["snapshot_id"]  # fmt: skip
        finally:
            self.kubectl("-n", NAMESPACE, "delete", "pod", pod, "--wait=false", check=False)
        for row in delta:
            index[f"{row['k']}\0{row['v']}"] = snapshot
        for row in objects:
            row["f"] = index[f"{row['k']}\0{row['v']}"]
        return {
            "listed_at": listed_at,
            "objects": objects,
            "versions": len(objects),
            "new_versions": len(delta),
            "bytes": sum(int(r["s"]) for r in objects),
            "new_bytes": sum(int(r["s"]) for r in delta),
            "snapshots": sorted({r["f"] for r in objects}),
        }

    def write_point(
        self,
        configuration: Configuration,
        point: dict[str, Any],
        keys: dict[str, dict[str, str]],
        objects: list[dict[str, Any]],
        tags: list[str],
    ) -> None:
        """The point's own files, last: its snapshot is what makes the point complete."""
        directory = self.at(POINT_DIR)
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True, mode=0o700)
        try:
            install.write_private(directory / "point.json", json.dumps(point, indent=2).encode())
            install.write_private(directory / "keys.json", json.dumps(keys).encode())
            install.write_private(
                directory / "objects.jsonl",
                "".join(json.dumps(r, sort_keys=True) + "\n" for r in objects).encode(),
            )
            # The signed manifest and bundle of the release that took the point, so a point
            # read back years later still proves which release wrote it.
            kept = self.paths.release_proof(self.release["tag"])
            for name in (preflight.RELEASE_MANIFEST, preflight.RELEASE_PROOF):
                try:
                    payload = (kept / name).read_bytes()
                except OSError:
                    raise InstallError(
                        f"{kept} is missing {name}, the proof of the release this machine runs. "
                        f"Copy it there from Iki {self.release['tag']}'s verified installer "
                        "archive."
                    ) from None
                install.write_private(directory / name, payload)
            install.write_private(
                directory / "installation.json",
                json.dumps(
                    {
                        "installation_id": self.state.installation_id,
                        "settings": self.state.settings,
                        "plan": self.state.plan,
                        "receipt": self.state.receipt,
                    }
                ).encode(),
            )
            found = summary(
                self.restic(
                    configuration, "backup", "--json", "--tag", "iki-part=point", *tags,
                    str(directory), timeout=3600,
                ).stdout
            )  # fmt: skip
            point["snapshot"] = found["snapshot_id"]
            self.remember_point(configuration, point)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    # -- the local caches: rebuilt from the repository when they don't match it --

    def cache(self, configuration: Configuration, name: str) -> Path:
        repository = (self.state.backup or {}).get("repository_id", "none")
        return self.work / f"{repository}-{name}"

    def load_index(self, configuration: Configuration) -> dict[str, str | None]:
        path = self.cache(configuration, "index.json")
        with contextlib.suppress(FileNotFoundError, ValueError):
            return dict(json.loads(path.read_bytes()))
        latest = self.latest_point(configuration)
        if latest is None:
            return {}
        objects = self.dump(configuration, latest["snapshot"], f"{POINT_DIR}/objects.jsonl")
        return {
            f"{row['k']}\0{row['v']}": row["f"]
            for row in (json.loads(line) for line in objects.decode().splitlines() if line)
        }

    def save_index(self, configuration: Configuration, index: dict[str, str | None]) -> None:
        install.write_private(self.cache(configuration, "index.json"), json.dumps(index).encode())

    def points(self, configuration: Configuration) -> dict[str, dict[str, Any]]:
        """Each point the repository holds: its snapshots, from the cache or the points."""
        path = self.cache(configuration, "points.json")
        known: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(FileNotFoundError, ValueError):
            known = dict(json.loads(path.read_bytes()))
        current = {}
        for snapshot in self.snapshots(configuration, "point"):
            point = next((p for p in known.values() if p["snapshot"] == snapshot["id"]), None)
            if point is None:
                point = self.read_point(configuration, snapshot["id"])
            current[point["id"]] = point
        install.write_private(path, json.dumps(current).encode())
        return current

    def read_point(self, configuration: Configuration, snapshot: str) -> dict[str, Any]:
        point = json.loads(self.dump(configuration, snapshot, f"{POINT_DIR}/point.json"))
        return {**summary_of(point), "snapshot": snapshot}

    def remember_point(self, configuration: Configuration, point: dict[str, Any]) -> None:
        path = self.cache(configuration, "points.json")
        known: dict[str, Any] = {}
        with contextlib.suppress(FileNotFoundError, ValueError):
            known = dict(json.loads(path.read_bytes()))
        known[point["id"]] = summary_of(point) | {"snapshot": point["snapshot"]}
        install.write_private(path, json.dumps(known).encode())

    def known_points(self, configuration: Configuration) -> dict[str, Any]:
        """The points the last run saw, without asking the target, which may be what failed."""
        known: dict[str, Any] = {}
        with contextlib.suppress(FileNotFoundError, ValueError):
            known = dict(json.loads(self.cache(configuration, "points.json").read_bytes()))
        taken = sorted(p["taken_at"] for p in known.values())
        return {"points": len(known), "oldest_point_at": taken[0] if taken else None}

    def latest_marker(self) -> dict[str, str] | None:
        """The latest point's ID, time and recovery marker, as the last run recorded them,
        or as the target holds them. None without backups, or when neither can be read."""
        if not self.state.backup:
            return None
        configuration = self.configuration
        known: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(FileNotFoundError, ValueError):
            known = dict(json.loads(self.cache(configuration, "points.json").read_bytes()))
        latest = max(known.values(), key=lambda p: str(p["taken_at"]), default=None)
        if latest is None or "marker" not in latest:
            latest = None
            with contextlib.suppress(install.InstallError, OSError, ValueError, KeyError):
                latest = self.latest_point(configuration)
        return {k: str(latest[k]) for k in ("id", "taken_at", "marker")} if latest else None

    def latest_point(self, configuration: Configuration) -> dict[str, Any] | None:
        found = self.snapshots(configuration, "point")
        if not found:
            return None
        return self.read_point(configuration, found[-1]["id"])

    # -- retention --

    @contextlib.contextmanager
    def retention_lock(self) -> Iterator[None]:
        """After installer and job locks, serialize selection with planning and forgetting.
        Never wait for a running restore here. Its point lock is only inspected."""
        path = self.at("/run/iki-retention.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), "rb+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @property
    def restore_point_lock(self) -> Path:
        # Only one restore test runs at a time. The ID is valid only while locked.
        return self.at("/run/iki-restore-point.lock")

    def apply_retention(self, configuration: Configuration) -> dict[str, Any]:
        """Forget points past the retention, then the database dumps, file archives and
        evidence no remaining point needs; prune the repository once a day."""
        with self.retention_lock():
            stale = self.forget_expired(configuration)
        marker = self.cache(configuration, "pruned")
        last = marker.stat().st_mtime if marker.exists() else 0
        if stale and time.time() - last > 24 * 3600:
            pruned = self.restic(
                configuration, "prune", "--max-unused", "5%", timeout=6 * 3600, check=False
            )
            if pruned.returncode == 0:
                install.write_private(marker, install.stamp().encode())
            elif pruned.returncode != LOCKED:
                raise InstallError(
                    "restic couldn't free the space of forgotten points: "
                    + pruned.stderr.decode(errors="replace").strip()[-300:]
                )
        return self.known_points(configuration)

    def forget_expired(self, configuration: Configuration) -> bool:
        """With the retention lock held, return whether there is space to reclaim."""
        keep = [
            arg
            for name, count in configuration.retention.items()
            if count
            for arg in (f"--keep-{name}", str(count))
        ]
        # The schedule's choice first, then forget all it drops but the newest few points
        # upgrades started from: the schedule alone keeps one point an hour, and the
        # upgrade's own first point would otherwise drop the one it started from.
        planned = self.restic(
            configuration, "forget", "--dry-run", "--json", "--tag", "iki-part=point",
            "--group-by", "host", "--keep-last", "1", *keep, timeout=3600, check=False,
        )  # fmt: skip
        if planned.returncode == 0:
            upgrades = [
                s["id"]
                for s in self.snapshots(configuration, "point")
                if UPGRADE_TAG in s.get("tags", [])
            ]
            kept = set(upgrades[-UPGRADE_POINTS_KEPT:])
            if install.held(self.restore_point_lock):
                kept.add(self.restore_point_lock.read_text())
            dropped = [
                snapshot["id"]
                for group in json.loads(planned.stdout or b"[]")
                for snapshot in group.get("remove") or []
                if snapshot["id"] not in kept
            ]
            if dropped:
                planned = self.restic(configuration, "forget", *dropped, timeout=3600, check=False)
        if not self.retention_succeeded(planned):
            return False
        points = self.points(configuration)
        needed = {s for p in points.values() for s in (p["database"], *p["files"]) if s}
        ids = {p["id"] for p in points.values()}
        stale = [
            snapshot["id"]
            for part in ("database", "files", "evidence")
            for snapshot in self.snapshots(configuration, part)
            if snapshot["id"] not in needed
            and (part != "evidence" or point_tag(snapshot) not in ids)
        ]
        if not stale:
            return False
        return self.retention_succeeded(
            self.restic(configuration, "forget", *stale, timeout=3600, check=False)
        )

    def retention_succeeded(self, result: subprocess.CompletedProcess[bytes]) -> bool:
        if result.returncode == LOCKED:
            # A long restore test is reading the repository: the next point applies retention.
            self.say("Retention waits for the restore test reading the backups.")
            return False
        if result.returncode:
            raise InstallError(
                "restic couldn't apply retention: "
                + result.stderr.decode(errors="replace").strip()[-300:]
            )
        return True

    # -- telling Iki --

    def record_run(self, configuration: Configuration, result: dict[str, Any]) -> None:
        backup = self.state.backup or {}
        on_machine = configuration.target["kind"] == "disk"
        report = {
            "schema_version": 1,
            "result": result["result"],
            "at": install.stamp(),
            "operator": OPERATOR,
            "configuration": configuration.described(
                on_this_machine=on_machine, kit_issued_at=backup.get("kit_issued_at")
            ),
        }
        if result["result"] == "ok":
            point = result["point"]
            report["point"] = {
                "id": point["id"],
                "taken_at": point["taken_at"],
                "restorable_at": point["restorable_at"],
                "marker": point["marker"],
                "database": {"bytes": point["database"]["bytes"]},
                "files": {
                    k: point["files"][k] for k in ("versions", "new_versions", "bytes", "new_bytes")
                },
                "keys": point["keys"],
            }
            report["repository"] = result["repository"]
        else:
            report["stage"], report["message"] = result["stage"], result["message"][:1000]
            report["repository"] = self.known_points(configuration)
        self.append(self.work / "runs.json", {k: report[k] for k in report if k != "configuration"})
        self.last_run = report
        self.deliver(report)

    def deliver(self, report: dict[str, Any]) -> None:
        """Send Iki this run's report, after any it couldn't take before: Iki may be what was
        down, and every failed run still counts in Backup health."""
        queue = self.work / "unsent.json"
        reports: list[dict[str, Any]] = []
        with contextlib.suppress(FileNotFoundError, ValueError):
            reports = list(json.loads(queue.read_bytes()))
        reports.append(report)
        while reports:
            try:
                self.exec_web(
                    "record_backup", "--report", "-", stdin=json.dumps(reports[0]).encode()
                )
            except InstallError as error:
                # Backup health fails its recovery point check meanwhile, once it's late.
                install.write_private(queue, json.dumps(reports[-UNSENT_KEPT:]).encode())
                self.say(f"Could not record the backup in Iki yet, so the next run will: {error}")
                return
            reports.pop(0)
        queue.unlink(missing_ok=True)

    def append(self, path: Path, entry: dict[str, Any]) -> None:
        entries: list[dict[str, Any]] = []
        with contextlib.suppress(FileNotFoundError, ValueError):
            entries = list(json.loads(path.read_bytes()))
        entries = [*entries, entry][-RUNS_KEPT:]
        install.write_private(path, json.dumps(entries, indent=1).encode())

    # -- the restore test --

    def restore_test(self) -> dict[str, Any]:
        with contextlib.ExitStack() as lifetime:
            return self.run_restore_test(lifetime)

    def run_restore_test(self, lifetime: contextlib.ExitStack) -> dict[str, Any]:
        configuration = self.configuration
        started, clock = install.now(), time.monotonic()
        versions = b""
        report: dict[str, Any] = {
            "schema_version": 1,
            "operator": OPERATOR,
            "point": None,
            "started_at": iso(started),
            "data_until": None,
            "files_checked": None,
        }
        try:
            with stage("choose"):
                with self.retention_lock():
                    latest = self.snapshots(configuration, "point")
                    if not latest:
                        raise InstallError("There is no recovery point to restore yet.")
                    snapshot = latest[-1]["id"]
                    fd = lifetime.enter_context(
                        locked(self.restore_point_lock, busy="A restore test is already running.")
                    )
                    os.ftruncate(fd, 0)
                    with os.fdopen(fd, "w", closefd=False) as pin:
                        pin.write(snapshot)
                point = json.loads(self.dump(configuration, snapshot, f"{POINT_DIR}/point.json"))
                report["point"] = {
                    "id": point["id"],
                    "taken_at": point["taken_at"],
                    "restorable_at": point["restorable_at"],
                }
                self.say(f"Restoring recovery point {point['id']} taken {point['taken_at']}")
            with stage("cleanup"):
                self.remove_restore()
            with stage("room"):
                self.check_room(point)
            evidence, checked = self.restore_and_verify(configuration, snapshot, point)
            versions = checked.pop("versions")
            report |= checked
            report["evidence"] = evidence
            report["result"] = "passed"
        except StageError as error:
            report |= {"result": "failed", "stage": error.stage, "message": str(error)[:1000]}
        finally:
            try:
                self.remove_restore()
            except Exception as error:
                if report.get("result") == "passed":
                    report |= {"result": "failed", "stage": "cleanup", "message": str(error)[:1000]}
                    report.pop("evidence", None)
        report["finished_at"] = install.stamp()
        report["duration_seconds"] = int(time.monotonic() - clock)
        if report["result"] == "passed":
            self.archive_evidence(configuration, report, versions)
        self.record_test(report)
        if report["result"] == "passed":
            self.say(
                f"Restore test passed in {report['duration_seconds']} s: recovery point "
                f"{report['point']['id']} restored, {file_versions(report['files_checked'])} "
                f"verified, data until {report['data_until']}."
            )
        else:
            self.say(
                f"Restore test FAILED while {STAGES.get(report['stage'], report['stage'])}: "
                f"{report['message']}"
            )
        return report

    def check_room(self, point: dict[str, Any]) -> None:
        need = int((point["database"]["size"] + point["files"]["bytes"]) * 1.25) + preflight.GIB
        free = shutil.disk_usage(self.data).free
        if free < need:
            raise InstallError(
                f"The restore test needs about {gib(need)} free in {self.data}, and "
                f"{gib(free)} is free. Free space there for the test."
            )

    def restore_and_verify(
        self, configuration: Configuration, snapshot: str, point: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        capacity = install.capacity_of(self.data)
        with stage("keys"):
            keys = json.loads(self.dump(configuration, snapshot, f"{POINT_DIR}/keys.json"))
            if install.secret_fingerprints(keys) != point["keys"]["versions"]:
                raise InstallError("The keys in the recovery point don't match its record.")
        with stage("database"):
            self.create_restore_namespace(capacity, keys, point)
            self.restore_database(configuration, point)
        pod = "iki-restore-verify"
        with stage("files"):
            self.start_pod(self.restore_pod(pod, point["keys"]["versions"]))
            self.restore_bucket()
            objects = self.dump(configuration, snapshot, f"{POINT_DIR}/objects.jsonl")
            self.in_pod(
                RESTORE_NAMESPACE, pod, "sh", "-c", "cat > /work/objects.jsonl", stdin=objects
            )
            chosen = json_line(
                self.pod_python(
                    RESTORE_NAMESPACE, pod, "select", "/work/objects.jsonl",
                    point["files_listed_at"], "/work/selected.jsonl",
                ),
                "selected",
            )  # fmt: skip
            restored = 0
            for files in chosen["snapshots"]:
                consumer = self.kubectl_command(
                    "exec", "-i", "-n", RESTORE_NAMESPACE, pod, "-c", "web", "--",
                    "python", "-c", self.pod_script(), "restore", "/work/selected.jsonl",
                )  # fmt: skip
                restored += json_line(
                    self.pipe(
                        self.restic_command(configuration, "dump", files, "/files.tar"),
                        consumer,
                        producer_env=self.restic_env(configuration),
                    ),
                    "restored",
                )["restored"]
            if restored != chosen["selected"]:
                raise InstallError(
                    f"Restored {restored} of the {chosen['selected']} file versions the point "
                    "needs."
                )
        with stage("verify"):
            verified = self.in_pod(
                RESTORE_NAMESPACE, pod, "sh", "-ceu",
                'iki-server verify_recovery_point --marker "$1" --image "$2" '
                '--restorable-at "$3" --backup "$4" --manifest "$5" '
                "--manifest-output /work/versions.jsonl --evidence-output /work/evidence.json >&2; "
                "cat /work/evidence.json",
                "sh", point["marker"], self.release["server_image"], point["restorable_at"],
                f"restic:{self.repository_id}:{snapshot}",
                f"restic:{self.repository_id}:iki-part=evidence,iki-point={point['id']}:"
                f"{EVIDENCE_DIR}/versions.jsonl",
                timeout=6 * 3600,
            )  # fmt: skip
            evidence = json_line(verified, "marker", "signature")
            report = self.in_pod(
                RESTORE_NAMESPACE, pod, "sh", "-c",
                "iki-server check_restore --json --sample 5 || true",
            )  # fmt: skip
            whole = json_line(report, "checks", "data_until")
            versions = self.in_pod(RESTORE_NAMESPACE, pod, "cat", "/work/versions.jsonl")
        return evidence, {
            "data_until": whole["data_until"],
            "files_checked": evidence["files_checked"],
            "versions": versions,
        }

    def point_database(self, point: dict[str, Any]) -> tuple[str, dict[str, str]]:
        """The PostgreSQL major and roles a point's database restores with."""
        database = point["database"]
        bundled = self.dependencies["cloudnative_pg"]["postgresql_version"].split(".")[0]
        roles = database.get("roles") or {"owner": "iki", "app": "iki_app"}
        return str(database.get("major") or bundled), roles

    def create_restore_namespace(
        self, capacity: str, keys: dict[str, dict[str, str]], point: dict[str, Any]
    ) -> None:
        """An isolated copy of Iki's data: its own PostgreSQL, of the point's major and with
        its roles, and object store on throwaway volumes, the point's keys, and policies that
        keep it from production and the network."""
        pins = self.dependencies
        major, roles = self.point_database(point)
        base = self.data / "restore-test"
        for name, uid in (("postgresql", install.POSTGRES_UID), ("objects", install.SEAWEEDFS_UID)):
            directory = base / name
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.paths.root == Path("/"):
                os.chown(directory, uid, uid)
        self.apply(restore_namespace(self.state.installation_id))
        self.apply(*restore_policies(self.node_addresses()))
        for name, data in keys.items():
            secret = install.secret(name, {k: base64.b64decode(v) for k, v in data.items()})
            secret["metadata"]["namespace"] = RESTORE_NAMESPACE
            self.kubectl("create", "-f", "-", stdin=json.dumps(secret).encode())
        password = install.token(32).decode()
        app = roles["app"]
        role = install.secret(
            f"{RESTORE_DATABASE}-runtime-role",
            {"username": app.encode(), "password": password.encode()},
            "kubernetes.io/basic-auth",
        )
        uri = f"postgresql://{app}:{password}@{RESTORE_DATABASE}-rw.{RESTORE_NAMESPACE}:5432/iki"
        access, secret_key = "iki" + install.token(17).decode(), install.token(40).decode()
        config = {
            "identities": [
                {
                    "name": "iki",
                    "credentials": [{"accessKey": access, "secretKey": secret_key}],
                    "actions": [
                        f"{a}:{self.settings.bucket}"
                        for a in ("Admin", "Read", "Write", "List", "Tagging")
                    ],
                }
            ]
        }
        for secret in (
            role,
            install.secret("iki-db-runtime", {"uri": uri.encode()}),
            install.secret(
                "iki-object-credentials",
                {"access-key-id": access.encode(), "secret-access-key": secret_key.encode()},
            ),
            install.secret(f"{RESTORE_OBJECTS}-s3", {"s3.json": json.dumps(config).encode()}),
        ):
            secret["metadata"]["namespace"] = RESTORE_NAMESPACE
            self.kubectl("create", "-f", "-", stdin=json.dumps(secret).encode())
        for mounted in self.config_maps():
            mounted["metadata"] = {
                "name": mounted["metadata"]["name"],
                "namespace": RESTORE_NAMESPACE,
            }
            self.kubectl("create", "-f", "-", stdin=json.dumps(mounted).encode())
        self.apply(
            install.local_volume(
                "iki-restore-test-db", base / "postgresql", capacity, f"{RESTORE_DATABASE}-1",
                namespace=RESTORE_NAMESPACE,
            ),
            install.local_volume(
                "iki-restore-test-objects", base / "objects", capacity, RESTORE_OBJECTS,
                namespace=RESTORE_NAMESPACE,
            ),
        )  # fmt: skip
        cluster = install.database_cluster(
            install.postgresql_image(pins["cloudnative_pg"], major), capacity,
            install.database_settings(preflight.RESTORE_DATABASE_MEMORY),
            name=RESTORE_DATABASE, namespace=RESTORE_NAMESPACE, owner=roles["owner"],
            app_role=app,
        )  # fmt: skip
        self.apply(
            cluster, *restore_objects(pins["seaweedfs"]["image"], capacity, self.settings.bucket)
        )

        def healthy() -> bool:
            found = self.get(
                "cluster.postgresql.cnpg.io", "-n", RESTORE_NAMESPACE, RESTORE_DATABASE
            )
            status = (found or {}).get("status", {})
            return bool(
                status.get("phase") == "Cluster in healthy state"
                and status.get("readyInstances") == 1
            )

        self.wait_until("the restore test's PostgreSQL", healthy, timeout=1800)
        self.wait_until(
            "the restore test's database CA",
            lambda: (
                self.get("secret", "-n", RESTORE_NAMESPACE, f"{RESTORE_DATABASE}-ca") is not None
            ),
            timeout=300,
        )
        ca = self.get("secret", "-n", RESTORE_NAMESPACE, f"{RESTORE_DATABASE}-ca")
        assert ca is not None  # noqa: S101 - waited for above
        db_ca = install.secret("iki-db-ca", {"ca.crt": base64.b64decode(ca["data"]["ca.crt"])})
        db_ca["metadata"]["namespace"] = RESTORE_NAMESPACE
        self.kubectl("create", "-f", "-", stdin=json.dumps(db_ca).encode())
        self.kubectl(
            "-n", RESTORE_NAMESPACE, "rollout", "status", f"deploy/{RESTORE_OBJECTS}",
            "--timeout=900s", timeout=960,
        )  # fmt: skip

    def config_maps(self) -> list[dict[str, Any]]:
        """The ConfigMaps Iki's web pod mounts as volumes, for the restore test's copy."""
        web = self.get("deployment", "-n", NAMESPACE, f"{install.RELEASE}-web")
        volumes = (web or {}).get("spec", {}).get("template", {}).get("spec", {}).get("volumes", [])
        found = []
        for name in sorted({v["configMap"]["name"] for v in volumes if "configMap" in v}):
            config = self.get("configmap", "-n", NAMESPACE, name)
            if config is None:
                raise InstallError(f"The {name} ConfigMap is missing.")
            found.append(config)
        return found

    def node_addresses(self) -> list[str]:
        node = self.get("node", install.NODE) or {}
        found = {
            a["address"]
            for a in node.get("status", {}).get("addresses", [])
            if a["type"] in {"InternalIP", "ExternalIP"}
        }
        return sorted(found | set(self.settings.addresses))

    def restore_database(self, configuration: Configuration, point: dict[str, Any]) -> None:
        """The point's dump, restored as its schema owner, as a rollback restores it: what
        the owner can't recreate fails the test."""
        pod = self.database_pod(RESTORE_NAMESPACE, RESTORE_DATABASE)
        _, roles = self.point_database(point)

        def role_ready() -> bool:
            # The dump grants to Iki's runtime role, which the operator creates after start.
            found = self.kubectl(
                "exec", "-i", "-n", RESTORE_NAMESPACE, pod, "-c", "postgres", "--",
                "psql", "-qtAX", "-v", f"role={roles['app']}", "-d", "iki", "-f", "-",
                stdin=b"SELECT count(*) FROM pg_roles WHERE rolname = :'role';\n",
            ).stdout  # fmt: skip
            return found.strip() == b"1"

        self.wait_until("the restore test's database role", role_ready, timeout=300)
        consumer = self.kubectl_command(
            "exec", "-i", "-n", RESTORE_NAMESPACE, pod, "-c", "postgres", "--",
            "pg_restore", "--exit-on-error", f"--role={roles['owner']}", "--dbname=iki",
        )  # fmt: skip
        self.pipe(
            self.restic_command(
                configuration, "dump", point["database"]["snapshot"], "/database.dump"
            ),
            consumer,
            producer_env=self.restic_env(configuration),
        )

    def restore_pod(self, name: str, key_versions: dict[str, str]) -> dict[str, Any]:
        endpoint = f"http://{RESTORE_OBJECTS}.{RESTORE_NAMESPACE}.svc:8333"
        pod = self.ops_pod(
            name,
            RESTORE_NAMESPACE,
            {RESTORE_LABEL: "verify"},
            # The isolated store answers plain HTTP inside the namespace, and nothing here
            # serves people: the verifier connects to nothing else of Iki's.
            env={
                "IKI_FILES_ENDPOINT_URL": endpoint,
                "IKI_FILES_PUBLIC_ENDPOINT_URL": endpoint,
                "IKI_FILES_WORKER_ENDPOINT_URL": "",
                "IKI_FILES_CA_BUNDLE": "",
                "IKI_IDENTITY_PROVIDER_CA_FILE": "",
                "IKI_HTTPS": "false",
                # The point's keys, as its marker recorded them: a point from before a key
                # rotation is checked against the keys it was taken with.
                "IKI_RECOVERY_KEY_VERSIONS": json.dumps(key_versions, sort_keys=True),
                # The copy sends no email: its notifications stay in the copy.
                **dict.fromkeys(RESTORE_WITHOUT_EMAIL, ""),
            },
            drop=("files-ca", "email-ca", "identity-provider-ca"),
        )
        container = pod["spec"]["containers"][0]
        pod["spec"]["serviceAccountName"] = "default"
        services = ("iki-db-runtime", "iki-db-ca", "iki-object-credentials")
        # The copy's own database and store are in Secrets of the names an install gives.
        installed = {self.state.secret_name(service): service for service in services}
        refs = set()
        for holder, key in [
            *((e["valueFrom"]["secretKeyRef"], "name") for e in container["env"]
              if "secretKeyRef" in e.get("valueFrom", {})),
            *((v["secret"], "secretName") for v in pod["spec"]["volumes"] if "secret" in v),
        ]:  # fmt: skip
            holder[key] = installed.get(holder[key], holder[key])
            refs.add(holder[key])
        allowed = {*KEYS, *services}
        if refs - allowed:
            raise InstallError(
                "Iki's web pod reads Secrets the restore test doesn't know: "
                + ", ".join(sorted(refs - allowed))
            )
        return pod

    def restore_bucket(self) -> None:
        shell = (
            "exec", "-i", "-n", RESTORE_NAMESPACE, f"deploy/{RESTORE_OBJECTS}", "--",
            "weed", "shell", "-master=127.0.0.1:9333",
        )  # fmt: skip
        self.kubectl(
            *shell, stdin=f"s3.bucket.create -name {self.settings.bucket}\n".encode(), timeout=120
        )
        self.in_pod(
            RESTORE_NAMESPACE,
            "iki-restore-verify",
            "iki-server",
            "setup_storage",
            "--enable-versioning",
        )

    def remove_restore(self) -> None:
        """Remove everything a restore test made, also after an interrupted one."""
        if self.get("namespace", RESTORE_NAMESPACE) is not None:
            namespace = self.get("namespace", RESTORE_NAMESPACE) or {}
            labels = namespace.get("metadata", {}).get("labels", {})
            if labels.get(install.INSTALLATION_LABEL) != self.state.installation_id:
                raise InstallError(f"The {RESTORE_NAMESPACE} namespace isn't this installation's.")
            self.kubectl(
                "delete", "namespace", RESTORE_NAMESPACE, "--wait", "--timeout=900s", timeout=960
            )
        for volume in ("iki-restore-test-db", "iki-restore-test-objects"):
            self.kubectl("delete", "pv", volume, "--ignore-not-found", "--wait", timeout=300)
        base = self.data / "restore-test"
        if base.exists():
            shutil.rmtree(base)

    def archive_evidence(
        self, configuration: Configuration, report: dict[str, Any], versions: bytes
    ) -> None:
        """Keep the evidence and the verified file manifest with the backup."""
        directory = self.at(EVIDENCE_DIR)
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True, mode=0o700)
        try:
            install.write_private(
                directory / "evidence.json", json.dumps(report["evidence"]).encode()
            )
            install.write_private(directory / "versions.jsonl", versions)
            install.write_private(
                directory / "report.json",
                json.dumps({k: v for k, v in report.items() if k != "evidence"}).encode(),
            )
            self.restic(
                configuration, "backup", "--json", "--tag", "iki-part=evidence",
                "--tag", f"iki-point={report['point']['id']}", "--host", self.state.installation_id,
                str(directory),
            )  # fmt: skip
        except InstallError as error:
            report |= {
                "result": "failed",
                "stage": "record",
                "message": f"Could not archive the evidence: {error}",
            }
            report.pop("evidence", None)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def record_test(self, report: dict[str, Any]) -> None:
        self.append(
            self.work / "restore-tests.json", {k: v for k, v in report.items() if k != "evidence"}
        )
        try:
            self.exec_web("record_restore_test", "--report", "-", stdin=json.dumps(report).encode())
        except InstallError as error:
            if report["result"] == "passed":
                # Recording it is part of passing: the evidence must reach the deployment.
                report |= {"result": "failed", "stage": "record", "message": str(error)[:1000]}
                report.pop("evidence", None)
                with contextlib.suppress(InstallError):
                    self.exec_web(
                        "record_restore_test", "--report", "-", stdin=json.dumps(report).encode()
                    )
            self.say(f"Could not record the restore test in Iki: {error}")

    # -- status --

    def status(self, *, as_json: bool) -> int:
        backup = self.state.backup
        runs: list[dict[str, Any]] = []
        tests: list[dict[str, Any]] = []
        with contextlib.suppress(FileNotFoundError, ValueError):
            runs = json.loads((self.work / "runs.json").read_bytes())
        with contextlib.suppress(FileNotFoundError, ValueError):
            tests = json.loads((self.work / "restore-tests.json").read_bytes())
        if as_json:
            print(
                json.dumps(
                    {"backup": backup, "runs": runs[-20:], "restore_tests": tests[-5:]}, indent=2
                ),
                file=self.out,
            )
            return 0
        if not backup:
            print("Backups aren't configured. Run install.py backup configure.", file=self.out)
            return 1
        configuration = Configuration(**backup["configuration"])
        print(f"Backups to {configuration.target['location']}", file=self.out)
        print(
            f"  A recovery point every {configuration.every}; "
            f"restore test {configuration.restore_test}",
            file=self.out,
        )
        kept = ", ".join(f"{n} {k}" for k, n in configuration.retention.items() if n)
        print(f"  Keeps {kept} points", file=self.out)
        print(f"  Recovery kit issued {backup['kit_issued_at']}", file=self.out)
        if runs:
            last = runs[-1]
            text = (
                f"point {last['point']['id']}"
                if last["result"] == "ok"
                else f"failed: {last['message']}"
            )
            print(f"  Last backup {last['at']}: {text}", file=self.out)
        if tests:
            last = tests[-1]
            text = "passed" if last["result"] == "passed" else f"failed: {last['message']}"
            print(f"  Last restore test {last['finished_at']}: {text}", file=self.out)
        return 0


STAGES = {
    "choose": "choosing the recovery point",
    "room": "checking for room",
    "database": "restoring the database",
    "files": "restoring the files",
    "verify": "verifying the restored copy",
    "record": "recording the result",
    "cleanup": "removing the test copy",
}


class Database:
    """Iki's database as the installer reaches it: the bundled cluster's primary, as
    PostgreSQL's superuser over its socket, or the external server from a client pod, as Iki's
    schema owner, whose connections the pod's environment holds."""

    def __init__(self, backups: Backups, pod: str, container: str, *, external: bool) -> None:
        self.backups = backups
        self.pod = pod
        self.container = container
        self.external = external

    def command(
        self, program: str, *args: str, database: str | None = None, stdin: bool = False
    ) -> list[str]:
        """kubectl's command line for a PostgreSQL program on Iki's database, or with
        ``database="target"``, an external rollback's: never a password in it."""
        exec_ = ["exec", *(["-i"] if stdin else []), "-n", NAMESPACE, self.pod,
                 "-c", self.container, "--"]  # fmt: skip
        if not self.external:
            return self.backups.kubectl_command(
                *exec_, program, *args, f"--dbname={database or 'iki'}"
            )
        if database not in {None, "target"}:
            raise InstallError("The installer reaches an external database's other databases "
                               "only as a rollback's target.")  # fmt: skip
        variable = "IKI_DB_TARGET" if database else "IKI_DB_SOURCE"
        return self.backups.kubectl_command(
            *exec_, "sh", "-c", f'exec "$@" --dbname="${variable}"', "sh", program, *args
        )

    def sql(self, sql: str, *, database: str | None = None) -> bytes:
        argv = self.command("psql", "-qtAX", "-v", "ON_ERROR_STOP=1", "-c", sql,
                            database=database)  # fmt: skip
        return self.backups.run(*argv).stdout

    def script(self, sql: str, *, database: str | None = None, **variables: str) -> bytes:
        """SQL on stdin, with values as psql variables: quoted by psql, never by us."""
        names = [arg for name, value in variables.items() for arg in ("-v", f"{name}={value}")]
        argv = self.command("psql", "-qtAX", "-v", "ON_ERROR_STOP=1", *names, "-f", "-",
                            database=database, stdin=True)  # fmt: skip
        return self.backups.run(*argv, stdin=sql.encode()).stdout


#: The client pod's only writable directory: an emptyDir, its own.
HOME = "/tmp"  # noqa: S108 - the pod's own emptyDir, mounted there


def database_client(
    name: str, image: str, labels: dict[str, str], ca_secret: str
) -> dict[str, Any]:
    """A pod with PostgreSQL's own client programs, of the database's major, connecting as
    Iki's schema owner with the URIs in its Secret; it idles until the installer is done."""
    ca_directory = str(Path(install.DATABASE_CA_PATH).parent)
    environment = [
        {"name": f"IKI_DB_{key.upper()}",
         "valueFrom": {"secretKeyRef": {"name": name, "key": key, "optional": key == "target"}}}
        for key in ("source", "target")
    ]  # fmt: skip
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
        "spec": {
            "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 5,
            "activeDeadlineSeconds": 12 * 3600,
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": install.POSTGRES_UID,
                "runAsGroup": install.POSTGRES_UID,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "postgres",
                    "image": image,
                    "command": ["sleep", "43200"],
                    "env": [
                        *environment,
                        {"name": "PGCONNECT_TIMEOUT", "value": "30"},
                        {"name": "HOME", "value": HOME},
                    ],
                    "volumeMounts": [
                        {"name": "ca", "mountPath": ca_directory, "readOnly": True},
                        {"name": "home", "mountPath": HOME},
                    ],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "resources": {
                        "requests": {"cpu": "100m", "memory": "128Mi"},
                        "limits": {"memory": "1Gi"},
                    },
                }
            ],
            "volumes": [
                {"name": "ca", "secret": {"secretName": ca_secret, "defaultMode": 0o444}},
                {"name": "home", "emptyDir": {"sizeLimit": "64Mi"}},
            ],
        },
    }


def summary_of(point: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": point["id"],
        "taken_at": point["taken_at"],
        # Iki wrote it in its database as the point began: a database without it is an
        # older copy, or another one (change_settings.py).
        "marker": point["marker"],
        "database": point["database"]["snapshot"],
        "files": point["files"].get("snapshots", []),
    }


def point_tag(snapshot: dict[str, Any]) -> str | None:
    return next(
        (
            t.removeprefix("iki-point=")
            for t in snapshot.get("tags", [])
            if t.startswith("iki-point=")
        ),
        None,
    )


# --- The restore test's manifests ---------------------------------------------------------------


def restore_namespace(installation: str) -> dict[str, Any]:
    found = install.namespace(installation)
    found["metadata"]["name"] = RESTORE_NAMESPACE
    found["metadata"]["labels"][JOB_LABEL] = "restore-test"
    return found


def restore_policies(node_addresses: Sequence[str]) -> list[dict[str, Any]]:
    """The verifier reaches the copy's database and store, DNS, and HTTPS outside this
    machine (files registered from an instrument's bucket); never production or the cluster."""
    ipv4 = [a for a in node_addresses if ipaddress.ip_address(a).version == 4]
    ipv6 = [a for a in node_addresses if ipaddress.ip_address(a).version == 6]
    meta = {"namespace": RESTORE_NAMESPACE}

    def policy(name: str, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": name, **meta},
            "spec": spec,
        }

    def role(name: str) -> dict[str, Any]:
        return {"matchLabels": {RESTORE_LABEL: name}}

    database = {"matchLabels": {"cnpg.io/cluster": RESTORE_DATABASE}}
    outside = [
        {
            "ipBlock": {
                "cidr": "0.0.0.0/0",
                "except": [*CLUSTER_NETWORKS, *(f"{a}/32" for a in ipv4)],
            }
        },
        {"ipBlock": {"cidr": "::/0", "except": [f"{a}/128" for a in ipv6]}}
        if ipv6
        else {"ipBlock": {"cidr": "::/0"}},
    ]
    dns = {
        "to": [
            {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                },
                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
            }
        ],
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
    }
    return [
        policy("verify", {
            "podSelector": role("verify"),
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [],
            "egress": [
                dns,
                {"to": [{"podSelector": database}], "ports": [{"port": 5432}]},
                {"to": [{"podSelector": role("objects")}], "ports": [{"port": 8333}]},
                {"to": outside, "ports": [{"protocol": "TCP", "port": 443}]},
            ],
        }),
        policy("objects", {
            "podSelector": role("objects"),
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [{"from": [{"podSelector": role("verify")}], "ports": [{"port": 8333}]}],
            "egress": [],
        }),
        policy("database", {
            "podSelector": database,
            "policyTypes": ["Ingress"],
            "ingress": [
                {"from": [{"podSelector": role("verify")}], "ports": [{"port": 5432}]},
                {"from": [
                    {"namespaceSelector": {"matchLabels": {CNPG_NAMESPACE: "cnpg-system"}}},
                    {"podSelector": database},
                ]},
            ],
        }),
    ]  # fmt: skip


def restore_objects(image: str, capacity: str, bucket: str) -> list[dict[str, Any]]:
    """The isolated S3 store the point's files are restored into: plain HTTP, reached only
    by the verifier, with no ingress."""
    labels = {"app.kubernetes.io/name": RESTORE_OBJECTS, RESTORE_LABEL: "objects"}
    args = [
        "server", "-dir=/data", "-ip=127.0.0.1", "-ip.bind=0.0.0.0", "-s3", "-s3.port=8333",
        "-s3.config=/etc/seaweedfs/s3.json", "-s3.autoCreateBucket=false",
        "-s3.port.iceberg=0", "-s3.port.lance=0", "-master.volumeSizeLimitMB=1024",
        "-volume.max=0", "-master.telemetry=false",
    ]  # fmt: skip
    del bucket  # the bucket is created through the store's shell, by name
    return [
        {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": RESTORE_OBJECTS, "namespace": RESTORE_NAMESPACE, "labels": labels},
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "storageClassName": install.STORAGE_CLASS,
                "volumeName": "iki-restore-test-objects",
                "resources": {"requests": {"storage": capacity}},
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": RESTORE_OBJECTS, "namespace": RESTORE_NAMESPACE, "labels": labels},
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": {"app.kubernetes.io/name": RESTORE_OBJECTS}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": install.SEAWEEDFS_UID,
                            "runAsGroup": install.SEAWEEDFS_UID,
                            "fsGroup": install.SEAWEEDFS_UID,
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
                                },
                                "startupProbe": {
                                    "httpGet": {"path": "/healthz", "port": "s3"},
                                    "periodSeconds": 5,
                                    "failureThreshold": 120,
                                },
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "256Mi"},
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
                            {
                                "name": "data",
                                "persistentVolumeClaim": {"claimName": RESTORE_OBJECTS},
                            },
                            {"name": "tmp", "emptyDir": {"sizeLimit": "256Mi"}},
                            {
                                "name": "s3-config",
                                "secret": {
                                    "secretName": f"{RESTORE_OBJECTS}-s3",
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
            "metadata": {"name": RESTORE_OBJECTS, "namespace": RESTORE_NAMESPACE, "labels": labels},
            "spec": {
                "selector": {"app.kubernetes.io/name": RESTORE_OBJECTS},
                "ports": [{"name": "s3", "port": 8333, "targetPort": "s3"}],
            },
        },
    ]


# --- Commands -----------------------------------------------------------------------------------


def scheduled(package: Path, paths: install.Paths, *, restore: bool) -> int:
    name = "iki-restore-test" if restore else "iki-backup"
    busy = "A restore test is already running." if restore else "A backup is already running."
    with (
        locked(
            paths.lock,
            shared=True,
            busy="An installer command has been running for an hour. Try again after it.",
            wait=WAIT_FOR_INSTALLER,
        ),
        locked(paths.at(f"/run/{name}.lock"), busy=busy),
    ):
        # A configure or upgrade may replace the repository or installer while this waits.
        job = Backups(package=package, paths=paths)
        if restore:
            job.verify_package()
            return 0 if job.restore_test()["result"] == "passed" else 1
        return job.take()


def main(args: argparse.Namespace, package: Path) -> int:
    if os.geteuid() != 0:
        raise InstallError("Run backup commands as root, for example with sudo.")
    paths = install.Paths()
    if args.command == "restore-test":
        return scheduled(package, paths, restore=True)
    if args.backup_command == "configure":
        # A running backup or restore test holds the installer's lock shared until it ends.
        with (
            install.exclusive(paths.lock),
            locked(paths.at("/run/iki-backup.lock"), busy="A backup is running."),
            locked(paths.at("/run/iki-restore-test.lock"), busy="A restore test is running."),
        ):
            return Backups(package=package).configure(args)
    if args.backup_command == "run":
        return scheduled(package, paths, restore=False)
    return Backups(package=package).status(as_json=args.json)

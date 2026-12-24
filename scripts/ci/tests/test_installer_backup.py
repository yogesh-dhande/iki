"""The installer's backups and restore test, without root or a cluster: target choices, the
files it writes, what a recovery point holds, retention, and what Iki is told. The VM drill
(scripts/ci/test-installer-vm.sh) takes and restores real points."""

from __future__ import annotations

import argparse
import base64
import bz2
import fcntl
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from deploy.installer import backup, install, preflight
from this_thread import replace_sleep

INSTALLER = Path(install.__file__).resolve().parent
DIGEST = "sha256:" + "b" * 64
RELEASE = {
    "tag": "v0.1.0",
    "chart": "iki-0.1.0.tgz",
    "chart_sha256": "a" * 64,
    "server_image": f"ghcr.io/yogesh-dhande/iki-server@{DIGEST}",
}
MARKER = "7d1f0c56-3b8e-4f7a-9a51-2f4c8e6b9d10"
KEYS = {
    "iki-secret-key": {"secret-key": "c2VjcmV0LWtleQ=="},
    "iki-encryption-keys": {"keys": "ZmVybmV0LWtleQ=="},
    "iki-bundle-key": {"key": "YnVuZGxlLWtleQ=="},
}


def private(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o600)
    return path


def install_options(tmp_path: Path, *extra: str) -> list[str]:
    bootstrap = private(
        tmp_path / "bootstrap.json",
        json.dumps({"profile": "personal", "organization_name": "Kinase Lab", "admin_name": "Ada",
                    "admin_email": "ada@kinase-lab.example.org"}),
    )  # fmt: skip
    return [
        "install", "--hostname", "iki.kinase-lab.example.org", "--address", "192.0.2.10",
        "--data-dir", "/var/lib/iki", "--access", "personal", "--database", "bundled",
        "--object-store", "bundled", "--object-hostname", "files.kinase-lab.example.org",
        "--tls", "acme", "--bootstrap-config", str(bootstrap),
        "--invitation-out", str(tmp_path / "invite" / "code"), *extra,
    ]  # fmt: skip


def configure_options(tmp_path: Path, target: str, *extra: str) -> argparse.Namespace:
    kit = tmp_path / "kits"
    kit.mkdir(exist_ok=True, mode=0o700)
    return install.parse_args(
        ["backup", "configure", "--backup-target", target,
         "--recovery-kit-out", str(kit / f"kit-{len(list(kit.iterdir()))}.txt"), *extra]
    )  # fmt: skip


# --- Choosing a target ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kind", "location"),
    [
        ("/srv/iki-backup", "disk", "/srv/iki-backup"),
        ("nfs://NAS.lab.example.org/volume1/iki", "share", "nfs://nas.lab.example.org/volume1/iki"),
        ("smb://files.lab.example.org/Backups/iki/", "share", "smb://files.lab.example.org/Backups/iki"),
        ("s3://s3.eu-central-1.example.org/lab-backups/iki", "bucket",
         "s3://s3.eu-central-1.example.org/lab-backups/iki"),
        ("s3://minio.lab.example.org:9000/iki-backups", "bucket",
         "s3://minio.lab.example.org:9000/iki-backups"),
    ],
)  # fmt: skip
def test_targets_are_a_directory_a_share_or_a_bucket(value: str, kind: str, location: str) -> None:
    target = preflight.parse_backup_target(value)
    assert (target.kind, target.location) == (kind, location)
    if kind == "bucket":
        assert target.endpoint is not None and target.endpoint.startswith("https://")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("backups", "Provide the backup target"),
        ("/srv/../etc", "absolute path"),
        ("/", "absolute path"),
        ("smb://files.lab.example.org/", "Provide the backup target"),
        ("s3://ada:hunter2@s3.example.org/lab", "Keep credentials out"),
        ("smb://ada:hunter2@files.lab.example.org/Backups", "Keep credentials out"),
        ("ftp://files.lab.example.org/iki", "Provide the backup target"),
    ],
)
def test_a_target_never_carries_credentials(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        preflight.parse_backup_target(value)


def test_install_and_configure_need_a_recovery_kit_and_the_targets_credentials(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "invite").mkdir(mode=0o700)
    args = install.parse_args(install_options(tmp_path))
    assert args.backup_target is None
    cases = [
        (("--backup-target", "/srv/iki-backup"), "--recovery-kit-out"),
        (("--backup-target", "s3://s3.example.org/lab", "--recovery-kit-out", "/root/kit"),
         "needs --backup-credentials-file"),
        (("--backup-target", "/srv/iki-backup", "--recovery-kit-out", "/root/kit",
          "--backup-credentials-file", "/root/c.json"), "only for an SMB share or a bucket"),
        (("--backup-target", "/srv/iki-backup", "--recovery-kit-out", "/root/kit",
          "--keep-hourly", "0", "--keep-daily", "0", "--keep-weekly", "0", "--keep-monthly", "0"),
         "some points"),
        (("--recovery-kit-out", "/root/kit"), "only with --backup-target"),
    ]  # fmt: skip
    for extra, message in cases:
        with pytest.raises(SystemExit):
            install.parse_args(install_options(tmp_path, *extra))
        assert message in capsys.readouterr().err
    chosen = install.parse_args(
        install_options(tmp_path, "--backup-target", "/srv/iki-backup", "--recovery-kit-out",
                        "/root/kit", "--backup-every", "30m", "--restore-test-every", "daily")
    )  # fmt: skip
    configuration = backup.Configuration.from_args(chosen)
    assert configuration.every == "30m" and configuration.restore_test == "daily"
    assert configuration.retention == {"hourly": 48, "daily": 35, "weekly": 26, "monthly": 24}


def test_an_installation_on_an_external_database_takes_backups_too(tmp_path: Path) -> None:
    options = install_options(
        tmp_path, "--backup-target", "/srv/b", "--recovery-kit-out", "/r/k",
        "--database-app-uri-file", "/r/app", "--database-migrator-uri-file", "/r/migrator",
        "--database-preflight-uri-file", "/r/preflight", "--database-ca-file", "/r/ca.pem",
        "--database-network", "10.20.0.0/24",
    )  # fmt: skip
    options[options.index("--database") + 1] = "external"
    assert install.parse_args(options).backup_target == "/srv/b"


def test_preflight_looks_at_a_target_without_writing_to_it(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    inside = preflight.parse_backup_target(str(data / "backups"))
    assert preflight.inspect_backup_target(inside, data)[0].passed is False
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / "thesis.docx").write_text("draft")
    [check] = preflight.inspect_backup_target(preflight.parse_backup_target(str(taken)), data)
    assert not check.passed and "holds other files" in check.detail
    fresh = tmp_path / "usb" / "iki"
    [check] = preflight.inspect_backup_target(preflight.parse_backup_target(str(fresh)), data)
    assert check.passed and "same disk as Iki's data" in check.detail
    assert not fresh.exists()
    share = preflight.parse_backup_target("nfs://nas.invalid/volume1/iki")
    detail = " ".join(c.detail for c in preflight.inspect_backup_target(share, data))
    assert "nas.invalid doesn't resolve" in detail


# --- The files configure writes ---------------------------------------------------------------


def test_shares_mount_encrypted_and_without_programs_or_devices() -> None:
    assert backup.systemd_escape(Path("/mnt/iki-backup")) == "mnt-iki\\x2dbackup"
    smb = preflight.parse_backup_target("smb://files.lab.example.org/Backups/iki")
    unit = backup.mount_unit(smb, Path("/etc/iki/backup/smb-credentials"))
    assert "What=//files.lab.example.org/Backups/iki" in unit
    options = re.search(r"^Options=(.*)$", unit, re.MULTILINE)
    assert options is not None
    chosen = options.group(1).split(",")
    for option in ("vers=3", "seal", "nosuid", "nodev", "noexec", "file_mode=0600"):
        assert option in chosen
    assert "credentials=/etc/iki/backup/smb-credentials" in chosen
    assert "password" not in unit
    nfs = backup.mount_unit(preflight.parse_backup_target("nfs://nas.lab/volume1/iki"), None)
    assert "What=nas.lab:/volume1/iki" in nfs and "Type=nfs" in nfs and "hard" in nfs


def test_timers_catch_up_after_the_machine_was_off_and_a_failed_backup_runs_again_soon() -> None:
    timer = backup.timer_unit("Take Iki recovery points", backup.EVERY["1h"][1], "120")
    assert "OnCalendar=*-*-* *:00:00" in timer and "Persistent=true" in timer
    # A point a shutdown cut off is taken again soon after the machine starts, by a timer of
    # its own: a schedule's timer with OnBootSec= would take one each time it's restarted.
    assert "OnBootSec" not in timer
    after_boot = backup.after_boot_timer()
    assert "OnBootSec=10min" in after_boot and "Unit=iki-backup.service" in after_boot
    service = backup.service_unit(
        "Iki recovery point", "/x/install.py backup run", "6h", "m.mount", retry=True
    )
    assert "RequiresMountsFor=/mnt/iki-backup" in service
    assert "ExecStart=/usr/bin/python3 -IB /x/install.py backup run" in service
    assert "Restart=on-failure\nRestartPreventExitStatus=1 2\nRestartSec=5min\n" in service
    test = backup.service_unit("Iki restore test", "/x/install.py restore-test", "12h", None)
    assert "Restart" not in test


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="needs systemd-analyze")
@pytest.mark.parametrize("target", ["/srv/iki-backup", "nfs://nas.lab/volume1/iki",
                                    "smb://files.lab/Backups/iki"])  # fmt: skip
def test_systemd_accepts_the_units(tmp_path: Path, target: str) -> None:
    units = {
        "iki-backup.service": backup.service_unit(
            "Iki recovery point", "/usr/bin/true backup run", "6h", "x", retry=True
        ),
        "iki-backup.timer": backup.timer_unit("Take Iki recovery points", "hourly", "120"),
        "iki-restore-test.service": backup.service_unit(
            "Iki restore test", "/usr/bin/true restore-test", "12h", None
        ),
        "iki-restore-test.timer": backup.timer_unit("Run Iki's restore test", "weekly", "1800"),
        backup.AFTER_BOOT: backup.after_boot_timer(),
    }
    parsed = preflight.parse_backup_target(target)
    if parsed.kind == "share":
        name = f"{backup.systemd_escape(backup.MOUNTPOINT)}.mount"
        units[name] = backup.mount_unit(parsed, tmp_path / "credentials")
    for name, text in units.items():
        (tmp_path / name).write_text(text)
    checked = subprocess.run(  # noqa: S603 - a fixed program on files this test wrote
        ["systemd-analyze", "verify", *(str(tmp_path / name) for name in units)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    complaints = [
        line for line in checked.stderr.splitlines() if str(tmp_path) in line or "Refusing" in line
    ]
    assert checked.returncode == 0 and not complaints, checked.stderr


Reply = Any


class Host:
    """The machine's commands, answered by rules: (words in the command, reply)."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], dict[str, str] | None, bytes | None]] = []
        self.rules: list[tuple[tuple[str, ...], Any]] = []

    def on(self, *words: str) -> Callable[[Reply], Reply]:
        def register(reply: Reply) -> Reply:
            self.rules.insert(0, (words, reply))
            return reply

        return register

    def __call__(
        self,
        *command: str,
        stdin: bytes | None = None,
        timeout: float = 600,
        check: bool = True,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        del timeout
        self.calls.append((command, env, stdin))
        for words, reply in self.rules:
            if all(word in command for word in words):
                found = reply(command, stdin) if callable(reply) else reply
                code, out = found if isinstance(found, tuple) else (0, found)
                out = out if isinstance(out, bytes) else str(out).encode()
                if code and check:
                    raise install.InstallError(f"{command[0]} failed ({code})")
                return subprocess.CompletedProcess(command, code, out, b"stderr text")
        if "get" in command:  # kubectl get of something that isn't there
            return subprocess.CompletedProcess(command, 1, b"", b"NotFound")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def ran(self, *words: str) -> list[tuple[str, ...]]:
        return [c for c, _, _ in self.calls if all(w in c for w in words)]


def package(tmp_path: Path) -> Path:
    directory = tmp_path / "package"
    directory.mkdir(exist_ok=True)
    (directory / "release.json").write_text(json.dumps(RELEASE))
    for name in (
        "dependencies.json", "install.py", "preflight.py", "systemd.py", "apt-lock.sh", "backup.py",
        "audit_file.py", "backup_pod.py", "upgrade.py", "change_settings.py",
    ):  # fmt: skip
        (directory / name).write_bytes((INSTALLER / name).read_bytes())
    (directory / "iki-release-manifest.json").write_text(json.dumps({"commit": "c" * 40}))
    return directory


def state(tmp_path: Path) -> install.State:
    (tmp_path / "invite").mkdir(exist_ok=True, mode=0o700)
    settings = install.Settings.from_args(install.parse_args(install_options(tmp_path)))
    return install.State(
        "2f9e6c1a-iki", "2026-12-01T09:00:00Z", "f", asdict(settings), {},
        completed_at="2026-12-01T09:30:00Z",
    )  # fmt: skip


def manager(tmp_path: Path, host: Host, found: install.State | None = None) -> backup.Backups:
    subject = backup.Backups(
        package=package(tmp_path),
        paths=install.Paths(tmp_path / "root"),
        runner=host,
        out=io.StringIO(),
        state=found or state(tmp_path),
    )
    (tmp_path / "root" / "var/lib/iki").mkdir(parents=True, exist_ok=True)
    return subject


def collect(into: list[dict[str, Any]]) -> Reply:
    def reply(command: tuple[str, ...], stdin: bytes | None) -> str:
        into.append(json.loads(stdin or b""))
        return "Recorded."

    return reply


def passed(ran: list[str]) -> dict[str, str]:
    ran.append("test")
    return {"result": "passed"}


def output(subject: backup.Backups) -> str:
    shown = subject.out
    assert isinstance(shown, io.StringIO)
    return shown.getvalue()


@pytest.fixture(autouse=True)
def roomy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A large disk, whatever the test machine has."""
    usage = shutil.disk_usage("/")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: type(usage)(10 << 40, 1 << 40, 9 << 40))


@pytest.fixture
def restic(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The pinned restic download, without the network."""
    archive = tmp_path / "restic.bz2"
    archive.write_bytes(bz2.compress(b"#!/bin/sh\n"))
    monkeypatch.setattr(install, "fetch_pinned", lambda paths, url, digest: archive)
    monkeypatch.setattr(install, "architecture", lambda: "amd64")


def repository_host() -> Host:
    host = Host()
    repositories: dict[str, tuple[str, str]] = {}
    host.on("version")("restic 0.20.0 compiled with go1.25 on linux/amd64")

    @host.on("cat", "config")
    def config(command: tuple[str, ...], stdin: bytes | None) -> Any:
        env = host.calls[-1][1] or {}
        found = repositories.get(env["RESTIC_REPOSITORY"])
        if found is None:
            return 10, ""
        key = Path(env["RESTIC_PASSWORD_FILE"]).read_text().strip()
        return (0, json.dumps({"id": found[1]})) if key == found[0] else (12, "")

    @host.on("init")
    def init(command: tuple[str, ...], stdin: bytes | None) -> str:
        env = host.calls[-1][1] or {}
        key = Path(env["RESTIC_PASSWORD_FILE"]).read_text().strip()
        repositories[env["RESTIC_REPOSITORY"]] = (key, f"5d0a6c{len(repositories)}")
        return ""

    return host


@pytest.mark.usefixtures("restic")
def test_configure_keeps_the_key_private_and_writes_the_kit_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = repository_host()
    subject = manager(tmp_path, host)
    ran: list[str] = []
    monkeypatch.setattr(backup.Backups, "run_backup", lambda self: ran.append("backup"))
    monkeypatch.setattr(backup.Backups, "restore_test", lambda self: passed(ran))
    args = configure_options(tmp_path, "/srv/iki-backup", "--backup-every", "4h")
    assert subject.configure(args) == 0
    assert ran == ["backup", "test"]
    key_file = subject.key_file
    key = key_file.read_text().strip()
    assert len(key) == 64 and key_file.stat().st_mode & 0o777 == 0o400
    kit = args.recovery_kit_out
    assert kit.stat().st_mode & 0o777 == 0o600 and key in kit.read_text()
    # The key is never shown, put in a command line, or written to the installation record.
    assert key not in output(subject)
    assert not any(key in " ".join(c) for c, _, _ in host.calls)
    assert key not in subject.paths.state.read_text()
    recorded = install.State.load(subject.paths.state)
    assert recorded is not None and recorded.backup is not None
    assert recorded.backup["configuration"]["target"]["location"] == "/srv/iki-backup"
    assert recorded.backup["repository_id"] == "5d0a6c0"
    assert recorded.backup["automatic_updates"] == {"status": "not coordinated"}
    assert set(recorded.backup["package"]) >= {"install.py", "backup.py", "backup_pod.py"}
    timer = subject.at("/etc/systemd/system/iki-backup.timer").read_text()
    assert "OnCalendar=*-*-* 00/4:00:00" in timer
    service = subject.at("/etc/systemd/system/iki-backup.service").read_text()
    assert f"{subject.copy / 'install.py'} backup run" in service
    assert host.ran("systemctl", "enable", "iki-backup.timer", "iki-restore-test.timer",
                    backup.AFTER_BOOT)  # fmt: skip
    # The after-boot timer starts at the next boot: started now, it would elapse at once.
    assert not host.ran("systemctl", "restart", backup.AFTER_BOOT)
    assert "PASS backup_writable" in output(subject) and "PASS backup_room" in output(subject)

    # The same target again keeps the repository and its key; the kit isn't written again
    # while it's still there.
    again = manager(tmp_path, host, subject.state)
    args.backup_every = "1h"
    assert again.configure(args) == 0
    assert key_file.read_text().strip() == key
    assert "Recovery kit written" not in output(again)


@pytest.mark.usefixtures("restic")
def test_a_failed_change_of_target_leaves_the_working_backups_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = repository_host()
    subject = manager(tmp_path, host)
    monkeypatch.setattr(backup.Backups, "run_backup", lambda self: None)
    monkeypatch.setattr(backup.Backups, "restore_test", lambda self: {"result": "passed"})
    assert subject.configure(configure_options(tmp_path, "/srv/iki-backup")) == 0
    before = install.State.load(subject.paths.state)
    key = subject.key_file.read_bytes()
    service = subject.at("/etc/systemd/system/iki-backup.service").read_bytes()
    lock = tmp_path / "daily_lock"
    monkeypatch.setattr(preflight, "daily_lock", lambda root: lock)

    def fail_init(command: tuple[str, ...], stdin: bytes | None) -> str:
        with lock.open() as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raise install.InstallError("Repository unavailable")

    host.on("init")(fail_init)
    args = configure_options(tmp_path, "/mnt/usb-backup")
    with pytest.raises(install.InstallError):
        subject.configure(args)
    assert subject.key_file.read_bytes() == key
    assert subject.at("/etc/systemd/system/iki-backup.service").read_bytes() == service
    assert install.State.load(subject.paths.state) == before
    assert not args.recovery_kit_out.exists()
    assert host.ran("systemctl", "restart", "iki-backup.timer", "iki-restore-test.timer")


@pytest.mark.usefixtures("restic")
def test_a_target_holding_someone_elses_files_or_repository_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = repository_host()
    subject = manager(tmp_path, host)
    target = subject.at("/srv/shared")
    target.mkdir(parents=True)
    (target / "plate-reader-export.csv").write_text("well,od600\n")
    with pytest.raises(install.InstallError, match="holds other files"):
        subject.configure(configure_options(tmp_path, "/srv/shared"))
    host.on("cat", "config")((12, ""))
    with pytest.raises(install.InstallError, match="repository with another key"):
        subject.configure(configure_options(tmp_path, "/srv/elsewhere"))
    assert subject.state.backup is None


@pytest.mark.usefixtures("restic")
def test_bucket_credentials_stay_in_a_root_only_file_and_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = repository_host()
    subject = manager(tmp_path, host)
    monkeypatch.setattr(backup.Backups, "run_backup", lambda self: None)
    monkeypatch.setattr(backup.Backups, "restore_test", lambda self: {"result": "passed"})
    secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    credentials = private(
        tmp_path / "bucket.json",
        json.dumps({"access_key_id": "AKIAIOSFODNN7EXAMPLE", "secret_access_key": secret}),
    )
    args = configure_options(
        tmp_path, "s3://s3.eu-central-1.example.org/lab-backups/iki",
        "--backup-credentials-file", str(credentials), "--backup-region", "eu-central-1",
    )  # fmt: skip
    assert subject.configure(args) == 0
    stored = subject.etc / "bucket.json"
    assert stored.stat().st_mode & 0o777 == 0o600
    assert "PASS backup_room: The bucket's capacity is its provider's" in output(subject)
    restic = [(c, e) for c, e, _ in host.calls if c[0].endswith("restic") and "version" not in c]
    assert restic and all(secret not in " ".join(c) for c, _ in restic)
    env = restic[-1][1] or {}
    assert env["AWS_SECRET_ACCESS_KEY"] == secret and env["AWS_DEFAULT_REGION"] == "eu-central-1"
    assert env["RESTIC_REPOSITORY"] == "s3:https://s3.eu-central-1.example.org/lab-backups/iki"
    assert secret not in subject.paths.state.read_text() and secret not in output(subject)
    loose = private(tmp_path / "loose.json", json.dumps({"access_key_id": "AKIA"}))
    loose.chmod(0o644)
    args.backup_credentials_file = loose
    with pytest.raises(install.InstallError, match="chmod 600"):
        subject.configure(args)


def test_a_share_needs_its_mount_helper(tmp_path: Path, restic: None) -> None:
    subject = manager(tmp_path, repository_host())
    with pytest.raises(install.InstallError, match="sudo apt install nfs-common"):
        subject.configure(configure_options(tmp_path, "nfs://nas.lab.example.org/volume1/iki"))


# --- A recovery point -------------------------------------------------------------------------


def web_deployment(*secret_names: str) -> dict[str, Any]:
    env: list[dict[str, Any]] = [{"name": "IKI_HTTPS", "value": "true"},
           {"name": "IKI_FILES_ENDPOINT_URL", "value": "https://files.kinase-lab.example.org"},
           {"name": "IKI_FILES_CA_BUNDLE", "value": "/etc/iki/files-ca/ca.crt"},
           {"name": "IKI_RECOVERY_KEY_VERSIONS", "value": "{}"}]  # fmt: skip
    env += [
        {"name": f"S_{i}", "valueFrom": {"secretKeyRef": {"name": name, "key": "k"}}}
        for i, name in enumerate(secret_names)
    ]
    return {
        "spec": {
            "template": {
                "spec": {
                    "serviceAccountName": "iki-web",
                    "initContainers": [{"name": "wait-for-db"}],
                    "containers": [
                        {
                            "name": "web",
                            "image": RELEASE["server_image"],
                            "env": env,
                            "ports": [{"containerPort": 8000}],
                            "readinessProbe": {"httpGet": {"path": "/healthz"}},
                            "volumeMounts": [
                                {"name": "db-ca", "mountPath": "/etc/iki/db-ca"},
                                {"name": "files-ca", "mountPath": "/etc/iki/files-ca"},
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "db-ca", "secret": {"secretName": "iki-db-ca"}},
                        {"name": "files-ca", "secret": {"secretName": "iki-files-ca"}},
                        {"name": "stock-lock", "configMap": {"name": "iki-stock-lock-bbbb"}},
                    ],
                }
            }
        }
    }


def summary(snapshot: str, size: int = 4096) -> str:
    lines = [
        {"message_type": "status", "percent_done": 0.5},
        {"message_type": "summary", "snapshot_id": snapshot, "total_bytes_processed": size},
    ]
    return "\n".join(json.dumps(line) for line in lines)


class Cluster(Host):
    """Iki on k3s and a restic repository, as far as a backup run sees them."""

    def __init__(self, listing: list[dict[str, Any]]) -> None:
        super().__init__()
        self.listing = listing
        self.snapshots: dict[str, list[dict[str, Any]]] = {
            p: [] for p in ("point", "database", "files", "evidence")
        }
        self.stored: dict[str, dict[str, bytes]] = {}
        self.reports: list[dict[str, Any]] = []
        self.tarred: list[list[dict[str, Any]]] = []
        self.forgotten: list[str] = []
        self.count = 0
        self.on("prepare_recovery_point")(
            '{"event": "recovery.point_prepared"}\n' + f"{MARKER} 2026-12-06T09:00:00.120000+00:00"
        )
        self.on("get", "pods", "-l")("iki-db-1")
        self.on("SELECT pg_database_size(current_database())")("73400320")
        self.on("get", "deployment")(json.dumps(web_deployment(*backup.KEYS, "iki-db-runtime")))
        for name, data in KEYS.items():
            self.on("get", "secret", name)(json.dumps({"data": data}))
        self.on("python", "list")(lambda c, s: "".join(json.dumps(r) + "\n" for r in self.listing))
        self.on("sh", "cat > /work/delta.jsonl")(self.delta)
        self.on("backup", "--json")(self.backup)
        self.on("snapshots", "--json")(self.list_snapshots)
        self.on("forget")(self.forget)
        self.on("record_backup")(self.record)
        self.on("dump")(self.dump)

    def delta(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        assert stdin is not None
        self.tarred.append([json.loads(line) for line in stdin.decode().splitlines()])
        return ""

    def backup(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        part = next(t for t in command if t.startswith("iki-part=")).split("=")[1]
        point = next(t for t in command if t.startswith("iki-point=")).split("=")[1]
        self.count += 1
        snapshot = f"{part}{self.count}"
        tags = [f"iki-part={part}", f"iki-point={point}"]
        tags += [backup.UPGRADE_TAG] if backup.UPGRADE_TAG in command else []
        self.snapshots[part].append({"id": snapshot, "time": f"2026-12-06T09:{self.count:02}:00Z",
                                     "tags": tags})  # fmt: skip
        if part in {"point", "evidence"}:
            directory = Path(command[-1])
            self.stored[snapshot] = {p.name: p.read_bytes() for p in directory.iterdir()}
            if part == "point":
                archive = Path(command[-2])
                assert archive.stat().st_mode & 0o077 == 0
                self.stored[snapshot]["audit.jsonl"] = archive.read_bytes()
            assert all(p.stat().st_mode & 0o077 == 0 for p in directory.iterdir())
        return summary(snapshot)

    def list_snapshots(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        part = command[command.index("--tag") + 1].split("=")[1]
        return json.dumps(self.snapshots[part])

    def forget(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        if "--keep-last" in command:
            return "[]"
        stale = [c for c in command[command.index("forget") + 1 :] if not c.startswith("-")]
        self.forgotten += stale
        for part, found in self.snapshots.items():
            self.snapshots[part] = [s for s in found if s["id"] not in stale]
        return ""

    def record(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        assert stdin is not None
        self.reports.append(json.loads(stdin))
        return "Recorded the backup run."

    def dump(self, command: tuple[str, ...], stdin: bytes | None) -> bytes:
        snapshot, path = command[-2], command[-1]
        return self.stored[snapshot][Path(path).name]


def configured(subject: backup.Backups, location: str = "/srv/iki-backup") -> None:
    source = subject.paths.at("/var/log/pods/iki_iki-tasks_id/tasks/0.log")
    source.parent.mkdir(parents=True, exist_ok=True)
    common = {"logger": "iki.audit", "deployment": "local", "window_id": "example", "window": 1}
    source.write_text(
        "".join(
            "now stdout F " + json.dumps({**common, **item}) + "\n"
            for item in (
                {"event": "recovery.point_prepared", "audit_id": MARKER},
                {"event": "stream.checkpoint"},
            )
        )
    )
    args = argparse.Namespace(
        backup_target=location, backup_region="us-east-1", backup_every="1h",
        restore_test_every="weekly", **{f"keep_{k}": v for k, v in backup.RETENTION.items()},
    )  # fmt: skip
    subject.state.backup = {
        "configuration": asdict(backup.Configuration.from_args(args)),
        "repository_id": "5d0a6c",
        "kit_issued_at": "2026-12-01T09:40:00Z",
        "mount": None,
        "package": {},
    }
    subject.key_file.parent.mkdir(parents=True, exist_ok=True)
    install.write_private(subject.key_file, b"k" * 64 + b"\n", 0o400)


def version(key: str, version_id: str, modified: str, size: int = 2048) -> dict[str, Any]:
    return {"k": key, "v": version_id, "m": modified, "s": size}


def test_a_point_taken_in_its_markers_second_is_not_older_than_its_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restore check needs the marker at or before the point's time, to the microsecond."""
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    # The marker is at 09:00:00.12; the installer reads its clock later in the same second.
    monkeypatch.setattr(install, "now", lambda: datetime(2026, 12, 6, 9, 0, 0, 500000, UTC))
    point = subject.run_backup()
    assert point["restorable_at"] == "2026-12-06T09:00:00.500000Z"
    assert backup.parse_time(point["marker_at"]) <= backup.parse_time(point["restorable_at"])


def test_a_point_holds_the_database_new_file_versions_and_the_keys(tmp_path: Path) -> None:
    gel = version("lab/blobs/aa/gel-2026-12-05.tif", "v1", "2026-12-05T16:20:00+00:00", 3 << 20)
    plate = version("lab/blobs/bb/plate-0412.csv", "v1", "2026-12-06T08:10:00+00:00")
    cluster = Cluster([gel, plate])
    subject = manager(tmp_path, cluster)
    configured(subject)
    first = subject.run_backup()
    assert first["marker"] == MARKER and first["database"]["size"] == 73400320
    assert first["restorable_at"] <= first["files_listed_at"] <= first["taken_at"]
    assert cluster.tarred == [[{k: r[k] for k in "kvm"} for r in (gel, plate)]]
    dump = cluster.ran("--stdin-from-command", "iki-part=database")[0]
    assert dump[dump.index("--") + 1 :][-3:] == ("--format=custom", "--compress=0", "--dbname=iki")
    [point] = cluster.snapshots["point"]
    stored = cluster.stored[point["id"]]
    assert json.loads(stored["keys.json"]) == KEYS
    assert MARKER.encode() in stored["audit.jsonl"]
    assert first["audit"]["bytes"] == len(stored["audit.jsonl"])
    assert first["audit"]["sha256"] == install.sha256_bytes(stored["audit.jsonl"])
    assert json.loads(stored["point.json"])["keys"]["versions"] == install.secret_fingerprints(KEYS)
    assert [json.loads(line)["f"] for line in stored["objects.jsonl"].splitlines()] == [
        "files2", "files2",
    ]  # fmt: skip
    # The keys travel inside the encrypted repository only: never in Iki's report.
    [report] = cluster.reports
    assert report["result"] == "ok" and report["point"]["marker"] == MARKER
    assert "c2VjcmV0LWtleQ" not in json.dumps(report)
    assert report["configuration"]["target"] == {
        "kind": "disk", "location": "/srv/iki-backup", "on_this_machine": True,
    }  # fmt: skip
    assert report["configuration"]["every_minutes"] == 60
    assert report["repository"] == {"points": 1, "oldest_point_at": first["taken_at"]}
    assert not subject.at(backup.POINT_DIR).exists()

    # The next point archives only the versions written since; it still names every one.
    plate2 = version("lab/blobs/bb/plate-0412.csv", "v2", "2026-12-06T09:30:00+00:00")
    cluster.listing = [gel, plate, plate2]
    second = subject.run_backup()
    assert cluster.tarred[-1] == [{k: plate2[k] for k in "kvm"}]
    assert second["files"]["new_versions"] == 1 and second["files"]["versions"] == 3
    assert second["files"]["snapshots"] == ["files2", "files5"]


OWNER_URI = "postgresql://iki_owner:s3cret@pg.kinase-lab.example.org:5432/iki_kinase"
APP_URI = "postgresql://iki_runtime:s3cret@pg.kinase-lab.example.org:5432/iki_kinase"


def external(tmp_path: Path, cluster: Cluster, major: str) -> backup.Backups:
    """An installation on the institute's PostgreSQL, of this major."""
    options = install_options(
        tmp_path, "--database-app-uri-file", "/r/app", "--database-migrator-uri-file", "/r/o",
        "--database-preflight-uri-file", "/r/p", "--database-ca-file", "/r/ca.pem",
        "--database-network", "10.20.0.5/32",
    )  # fmt: skip
    options[options.index("--database") + 1] = "external"
    settings = install.Settings.from_args(install.parse_args(options))
    found = install.State("2f9e6c1a-iki", "2026-12-01T09:00:00Z", "f", asdict(settings), {},
                          completed_at="2026-12-01T09:30:00Z")  # fmt: skip
    for name, uri in (("iki-db-migrator", OWNER_URI), ("iki-db-runtime", APP_URI)):
        cluster.on("get", "secret", name)(json.dumps({"data": {"uri": b64(uri)}}))
    cluster.on("shell")(f"{major}\n")
    subject = manager(tmp_path, cluster, found)
    configured(subject)
    return subject


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize("major", ["17", "18"])
def test_an_external_databases_point_is_dumped_by_its_own_major_as_iki_schema_owner(
    tmp_path: Path, major: str
) -> None:
    cluster = Cluster([])
    created: list[dict[str, Any]] = []
    cluster.on("create", "-f", "-")(collect(created))
    subject = external(tmp_path, cluster, major)
    point = subject.run_backup()
    assert point["database"]["major"] == major
    assert point["database"]["roles"] == {"owner": "iki_owner", "app": "iki_runtime"}
    secret, pod = (c for c in created if c["metadata"]["name"].startswith("iki-db-client-"))
    pins = json.loads((INSTALLER / "dependencies.json").read_bytes())["cloudnative_pg"]
    [container] = pod["spec"]["containers"]
    assert container["image"] == install.postgresql_image(pins, major)
    assert f":{major}." in container["image"]
    # Labelled for the chart's egress to the database; no token, no root, no writable root.
    labels = pod["metadata"]["labels"]
    assert labels["app.kubernetes.io/component"] == "maintenance"
    assert pod["spec"]["automountServiceAccountToken"] is False
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    # The owner's URI reaches the pod through its Secret, verifying the server.
    source = base64.b64decode(secret["data"]["source"]).decode()
    assert source.startswith(OWNER_URI) and "sslmode=verify-full" in source
    assert "target" not in secret["data"]
    dump = cluster.ran("--stdin-from-command", "iki-part=database")[0]
    assert "s3cret" not in " ".join(dump)
    assert dump[-7:] == ("sh", "-c", 'exec "$@" --dbname="$IKI_DB_SOURCE"', "sh", "pg_dump",
                         "--format=custom", "--compress=0")  # fmt: skip
    name = pod["metadata"]["name"]
    assert cluster.ran("delete", "pod", name) and cluster.ran("delete", "secret", name)


def test_waiting_for_iki_doesnt_wait_for_a_bundled_database_it_hasnt(tmp_path: Path) -> None:
    cluster = Cluster([])
    external(tmp_path, cluster, "17").wait_for_iki()
    assert cluster.ran("wait", "deploy/iki-web")
    assert not [c for c in cluster.ran("wait") if any("cnpg.io/cluster" in w for w in c)]


def test_an_external_databases_point_restores_with_its_major_and_roles(tmp_path: Path) -> None:
    cluster = Cluster([])
    subject = external(tmp_path, cluster, "17")
    point = {"database": {"snapshot": "db1", "major": "17",
                          "roles": {"owner": "iki_owner", "app": "iki_runtime"}}}  # fmt: skip
    cluster.on("psql", "role=iki_runtime")("1\n")
    piped: list[list[str]] = []

    def pipe(producer: list[str], consumer: list[str], **_: Any) -> bytes:
        piped.append(consumer)
        return b""

    subject.pipe = pipe
    subject.restore_database(subject.configuration, point)
    assert piped[0][-3:] == ["--exit-on-error", "--role=iki_owner", "--dbname=iki"]
    # A point from before points recorded these restores as the bundled database's.
    assert subject.point_database({"database": {}}) == (
        "18", {"owner": "iki", "app": "iki_app"}
    )  # fmt: skip


def test_a_failed_run_is_recorded_with_its_stage_and_no_archive_is_relied_on(
    tmp_path: Path,
) -> None:
    gel = version("lab/blobs/aa/gel.tif", "v1", "2026-12-05T16:20:00+00:00")
    cluster = Cluster([gel])
    subject = manager(tmp_path, cluster)
    configured(subject)
    real = cluster.backup

    def failing(command: tuple[str, ...], stdin: bytes | None) -> Any:
        if "iki-part=point" in command:
            return 1, ""
        return real(command, stdin)

    cluster.on("backup", "--json")(failing)
    with pytest.raises(backup.StageError) as failed:
        subject.run_backup()
    assert failed.value.stage == "keys"
    [report] = cluster.reports
    assert report["result"] == "failed" and report["stage"] == "keys"
    assert report["repository"] == {"points": 0, "oldest_point_at": None}
    assert "point" not in report
    # The archive that run made isn't in the index: the next run archives the version again.
    cluster.on("backup", "--json")(real)
    subject.run_backup()
    assert cluster.tarred == [[{k: gel[k] for k in "kvm"}], [{k: gel[k] for k in "kvm"}]]
    runs = json.loads((subject.work / "runs.json").read_text())
    assert [r["result"] for r in runs] == ["failed", "ok"]


def test_retention_drops_points_and_whatever_only_they_needed(tmp_path: Path) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    for part, ids in {"point": ["p1"], "database": ["db0", "db1"],
                      "files": ["files0", "files1"], "evidence": ["e0", "e1"]}.items():  # fmt: skip
        cluster.snapshots[part] = [
            {"id": i, "time": f"2026-12-0{n + 1}T00:00:00Z",
             "tags": [f"iki-part={part}", f"iki-point={'old' if i.endswith('0') else 'P1'}"]}
            for n, i in enumerate(ids)
        ]  # fmt: skip
    subject.remember_point(
        subject.configuration,
        {"id": "P1", "taken_at": "2026-12-02T00:00:00Z", "snapshot": "p1",
         "marker": "0193a2b4-7c1d-7e2f-9a3b-4c5d6e7f8091",
         "database": {"snapshot": "db1"}, "files": {"snapshots": ["files1"]}},
    )  # fmt: skip
    assert subject.apply_retention(subject.configuration) == {
        "points": 1, "oldest_point_at": "2026-12-02T00:00:00Z",
    }  # fmt: skip
    assert sorted(cluster.forgotten) == ["db0", "e0", "files0"]
    assert cluster.ran("prune", "--max-unused", "5%")
    forget = cluster.ran("forget", "--keep-last")[0]
    assert forget[forget.index("--keep-hourly") + 1] == "48"
    assert forget[forget.index("--group-by") + 1] == "host"


def test_retention_keeps_the_points_the_last_upgrades_started_from(tmp_path: Path) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    for upgrade in (True, False, True, True, True, False):
        subject.run_backup(upgrade=upgrade)
    points = cluster.snapshots["point"]
    upgrades = [p["id"] for p in points if backup.UPGRADE_TAG in p["tags"]]
    assert len(upgrades) == 4
    forgotten = list(cluster.forgotten)

    # The schedule keeps only the newest point; the newest three upgrades' points stay too.
    def schedule(command: tuple[str, ...], stdin: bytes | None) -> str:
        assert "--dry-run" in command
        return json.dumps([{"keep": points[-1:], "remove": points[:-1]}])

    cluster.on("forget", "--dry-run")(schedule)
    subject.apply_retention(subject.configuration)
    dropped = set(cluster.forgotten) - set(forgotten)
    assert {p["id"] for p in cluster.snapshots["point"]} == {*upgrades[1:], points[-1]["id"]}
    assert {upgrades[0], points[1]["id"]} <= dropped
    # Each forgotten point's database dump goes with it; the kept points keep theirs.
    kept = {backup.point_tag(p) for p in cluster.snapshots["point"]}
    assert {backup.point_tag(d) for d in cluster.snapshots["database"]} == kept


def keep_latest(cluster: Cluster) -> None:
    def plan(command: tuple[str, ...], stdin: bytes | None) -> str:
        points = cluster.snapshots["point"]
        return json.dumps([{"keep": points[-1:], "remove": points[:-1]}])

    cluster.on("forget", "--dry-run")(plan)


def test_ordinary_backups_do_not_displace_the_rollback_point(tmp_path: Path) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    keep_latest(cluster)
    rollback = subject.run_backup(upgrade=True)
    for _ in range(4):
        latest = subject.run_backup()
        assert [s["id"] for s in cluster.snapshots["point"]] == [
            rollback["snapshot"],
            latest["snapshot"],
        ]
        assert rollback["database"]["snapshot"] not in cluster.forgotten


def test_a_backup_finishes_between_restore_reads_without_forgetting_the_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster([version("gel", "v1", "2026-12-05T16:20:00+00:00")])
    subject = manager(tmp_path, cluster)
    configured(subject)
    keep_latest(cluster)
    point = subject.run_backup()
    cluster.listing.clear()
    cluster.snapshots["evidence"].append(
        {"id": "prior", "time": "2026-12-06T09:06:00Z", "tags": [f"iki-point={point['id']}"]}
    )
    protected = {
        point["snapshot"],
        point["database"]["snapshot"],
        *point["files"]["snapshots"],
        "prior",
    }
    assert point["files"]["snapshots"]

    def verify(
        configuration: backup.Configuration, snapshot: str, selected: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        assert selected["id"] == point["id"]
        other = subject.run_backup()
        subject.run_backup()
        assert other["snapshot"] in cluster.forgotten
        assert protected.isdisjoint(cluster.forgotten)
        return EVIDENCE, {
            "data_until": selected["taken_at"],
            "files_checked": 1,
            "versions": b"{}\n",
        }

    monkeypatch.setattr(subject, "remove_restore", lambda: None)
    monkeypatch.setattr(subject, "restore_and_verify", verify)
    report = subject.restore_test()
    assert report["result"] == "passed", report.get("message")
    assert protected.isdisjoint(cluster.forgotten)
    subject.run_backup()
    assert protected <= set(cluster.forgotten)
    assert not cluster.snapshots["evidence"]


def test_a_crashed_reader_leaves_no_protection(tmp_path: Path) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    keep_latest(cluster)
    old = subject.run_backup()
    # Die without running any cleanup. The ID remains, but the kernel releases the lock.
    ran = subprocess.run(  # noqa: S603 - fixed Python program
        [
            sys.executable,
            "-c",
            "import fcntl, os, sys; f = open(sys.argv[1], 'w'); "
            "fcntl.flock(f, fcntl.LOCK_EX); f.write(sys.argv[2]); f.flush(); os._exit(17)",
            str(subject.restore_point_lock),
            old["snapshot"],
        ],
        check=False,
    )
    assert ran.returncode == 17
    assert subject.restore_point_lock.read_text() == old["snapshot"]
    subject.run_backup()
    assert old["snapshot"] in cluster.forgotten


def test_selection_waits_for_the_plan_and_all_its_forgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    old = subject.run_backup()
    latest = subject.run_backup()
    keep_latest(cluster)
    waiting = threading.Event()
    order: list[str] = []
    original = fcntl.flock

    def observe(fd: int, operation: int) -> None:
        if threading.current_thread() is reader and operation == fcntl.LOCK_EX:
            try:
                original(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                waiting.set()
            else:
                raise AssertionError("Selection could enter during retention")
        original(fd, operation)

    def forget(command: tuple[str, ...], stdin: bytes | None) -> str:
        if old["snapshot"] in command:
            reader.start()
            assert waiting.wait(timeout=5)
            order.append("point")
        else:
            order.append("dump")
        return cluster.forget(command, stdin)

    def stop_after_selection() -> None:
        order.append("selected")
        raise install.InstallError("stop here")

    reports: list[dict[str, Any]] = []
    reader = threading.Thread(target=lambda: reports.append(subject.restore_test()))
    monkeypatch.setattr(fcntl, "flock", observe)
    monkeypatch.setattr(subject, "remove_restore", stop_after_selection)
    cluster.on("forget", old["snapshot"])(forget)
    cluster.on("forget", old["database"]["snapshot"])(forget)
    subject.apply_retention(subject.configuration)
    reader.join(timeout=5)
    assert order[:3] == ["point", "dump", "selected"]
    assert reports[0]["point"]["id"] == latest["id"]


@pytest.mark.parametrize("status", [backup.LOCKED, 1])
def test_retention_defers_only_a_locked_cleanup(tmp_path: Path, status: int) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    cluster.snapshots["files"] = [{"id": "unused", "time": "2026-12-06T09:06:00Z"}]
    cluster.on("forget", "unused")((status, ""))
    if status == backup.LOCKED:
        subject.run_backup()
        assert cluster.reports[-1]["result"] == "ok"
        assert "waits for the restore test" in output(subject)
    else:
        with pytest.raises(backup.StageError, match="retention"):
            subject.run_backup()
        assert cluster.reports[-1]["result"] == "failed"
    assert not cluster.ran("prune")
    cluster.on("forget", "unused")(cluster.forget)
    subject.run_backup()
    assert "unused" in cluster.forgotten


def test_retention_waits_for_a_restore_test_holding_the_repository(tmp_path: Path) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    cluster.on("forget", "--keep-last")((backup.LOCKED, ""))
    assert subject.apply_retention(subject.configuration)["points"] == 0
    assert "waits for the restore test" in output(subject)
    assert not cluster.ran("prune")


# --- The restore test -------------------------------------------------------------------------


def point_snapshot(cluster: Cluster) -> dict[str, Any]:
    point = {
        "id": "20261206T090000Z-3fa1",
        "taken_at": "2026-12-06T09:02:00Z",
        "restorable_at": "2026-12-06T09:00:01Z",
        "files_listed_at": "2026-12-06T09:01:00Z",
        "marker": MARKER,
        "database": {"snapshot": "db1", "size": 1 << 20, "bytes": 1 << 20},
        "files": {"bytes": 4096, "snapshots": ["files2"]},
        "keys": {"names": list(KEYS), "versions": install.secret_fingerprints(KEYS)},
    }
    cluster.snapshots["point"] = [{"id": "p3", "time": "2026-12-06T09:02:00Z", "tags": []}]
    cluster.stored["p3"] = {
        "point.json": json.dumps(point).encode(),
        "keys.json": json.dumps(KEYS).encode(),
        "objects.jsonl": b"",
    }
    return point


EVIDENCE = {"marker": MARKER, "restorable_at": "2026-12-06T09:00:01Z",
            "verified_at": "2026-12-06T09:40:00Z", "backup": "restic:5d0a6c:p3",
            "manifest": "restic:5d0a6c:iki-part=evidence", "manifest_sha256": "d" * 64,
            "files_checked": 412, "signature": "e" * 64}  # fmt: skip


def test_a_passing_restore_test_keeps_its_evidence_and_tells_iki(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    point_snapshot(cluster)
    cleaned: list[str] = []
    monkeypatch.setattr(backup.Backups, "remove_restore", lambda self: cleaned.append("x"))
    monkeypatch.setattr(
        backup.Backups,
        "restore_and_verify",
        lambda self, c, s, p: (
            EVIDENCE,
            {"data_until": "2026-12-06T08:58:40+00:00", "files_checked": 412, "versions": b"{}\n"},
        ),
    )
    tests: list[dict[str, Any]] = []
    cluster.on("record_restore_test")(collect(tests))
    report = subject.restore_test()
    assert report["result"] == "passed" and cleaned == ["x", "x"]
    [sent] = tests
    assert sent["evidence"] == EVIDENCE and sent["point"]["id"] == "20261206T090000Z-3fa1"
    assert sent["files_checked"] == 412 and sent["duration_seconds"] >= 0
    [archived] = cluster.snapshots["evidence"]
    assert "iki-point=20261206T090000Z-3fa1" in archived["tags"]
    assert json.loads(cluster.stored[archived["id"]]["evidence.json"]) == EVIDENCE
    assert "Restore test passed" in output(subject)


def test_a_failed_restore_test_is_recorded_as_one_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    point_snapshot(cluster)
    cleaned: list[str] = []
    monkeypatch.setattr(backup.Backups, "remove_restore", lambda self: cleaned.append("x"))

    def broken(self: backup.Backups, *args: Any) -> Any:
        with backup.stage("files"):
            raise install.InstallError("Restored 411 of the 412 file versions the point needs.")

    monkeypatch.setattr(backup.Backups, "restore_and_verify", broken)
    tests: list[dict[str, Any]] = []
    cluster.on("record_restore_test")(collect(tests))
    report = subject.restore_test()
    assert report["result"] == "failed" and cleaned == ["x", "x"]
    [sent] = tests
    assert sent["stage"] == "files" and "411 of the 412" in sent["message"]
    assert "evidence" not in sent and not cluster.snapshots["evidence"]
    assert "Restore test FAILED while restoring the files" in output(subject)


def test_a_pass_iki_refuses_to_record_becomes_a_recorded_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    point_snapshot(cluster)
    monkeypatch.setattr(backup.Backups, "remove_restore", lambda self: None)
    monkeypatch.setattr(
        backup.Backups,
        "restore_and_verify",
        lambda self, c, s, p: (EVIDENCE, {"data_until": None, "files_checked": 412,
                                          "versions": b""}),
    )  # fmt: skip
    tests: list[dict[str, Any]] = []

    def record(command: tuple[str, ...], stdin: bytes | None) -> Any:
        sent = json.loads(stdin or b"")
        tests.append(sent)
        return (1, "") if sent["result"] == "passed" else (0, "ok")

    cluster.on("record_restore_test")(record)
    assert subject.restore_test()["result"] == "failed"
    assert [t["result"] for t in tests] == ["passed", "failed"]
    assert tests[1]["stage"] == "record" and "evidence" not in tests[1]


def test_no_point_yet_is_a_failed_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    monkeypatch.setattr(backup.Backups, "remove_restore", lambda self: None)
    report = subject.restore_test()
    assert report["stage"] == "choose" and report["point"] is None


def test_the_verifier_reaches_only_the_copy_and_outside_files(tmp_path: Path) -> None:
    policies = {p["metadata"]["name"]: p["spec"] for p in backup.restore_policies(["192.0.2.10"])}
    egress = policies["verify"]["egress"]
    outside = next(rule for rule in egress if rule["ports"] == [{"protocol": "TCP", "port": 443}])
    blocked = outside["to"][0]["ipBlock"]["except"]
    assert {"10.42.0.0/16", "10.43.0.0/16", "192.0.2.10/32"} <= set(blocked)
    assert policies["objects"]["egress"] == [] and policies["verify"]["ingress"] == []
    assert policies["objects"]["ingress"][0]["from"] == [
        {"podSelector": {"matchLabels": {backup.RESTORE_LABEL: "verify"}}}
    ]


def test_the_verifier_runs_the_same_build_against_the_copy(tmp_path: Path) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    versions = install.secret_fingerprints(KEYS)
    pod = subject.restore_pod("iki-restore-verify", versions)
    [container] = pod["spec"]["containers"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert container["image"] == RELEASE["server_image"]
    assert env["IKI_HTTPS"] == "false" and "IKI_FILES_CA_BUNDLE" not in env
    assert env["IKI_FILES_ENDPOINT_URL"] == "http://iki-restore-objects.iki-restore-test.svc:8333"
    assert json.loads(env["IKI_RECOVERY_KEY_VERSIONS"]) == versions
    assert container["command"] == ["sleep"] and "readinessProbe" not in container
    assert "initContainers" not in pod["spec"]
    assert pod["spec"]["serviceAccountName"] == "default"
    assert [v["name"] for v in pod["spec"]["volumes"]] == ["db-ca", "stock-lock", "work"]
    cluster.on("get", "deployment")(json.dumps(web_deployment("iki-oidc-client")))
    with pytest.raises(install.InstallError, match="iki-oidc-client"):
        subject.restore_pod("iki-restore-verify", versions)


def test_the_copy_sends_no_email_with_the_installations_mail_server(tmp_path: Path) -> None:
    from test_installer_install import RELEASE as INSTALLED
    from test_installer_install import helm_template

    chosen = install.Settings(**state(tmp_path).settings)
    values = install.iki_values(chosen, INSTALLED, "iki-stock-lock-bbbb", file_ca=False)
    values["email"] = {
        "existingSecret": "iki-email",
        "from": "Iki <iki@kinase-lab.example.org>",
        "caSecret": {"name": "iki-email-ca", "key": "ca.crt"},
    }
    [web] = [
        doc
        for doc in helm_template(values, tmp_path)
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "iki-web"
    ]
    assert "iki-email" in json.dumps(web) and "iki-email-ca" in json.dumps(web)
    cluster = Cluster([])
    cluster.on("get", "deployment")(json.dumps(web))
    pod = manager(tmp_path, cluster).restore_pod("iki-restore-verify", {})
    assert "email" not in json.dumps(pod).lower()


def test_a_restore_test_after_a_change_of_settings_uses_the_copys_own(tmp_path: Path) -> None:
    """Iki's Secrets have the change's names, and the copy's have the ones they always had."""
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    changed = "iki-db-runtime-20261214t081500z-41c0de"
    subject.state.secret_names = {"iki-db-runtime": changed}
    deployment = web_deployment("iki-db-runtime")
    cluster.on("get", "deployment")(json.dumps(deployment).replace("iki-db-runtime", changed))
    pod = subject.restore_pod("iki-restore-verify", {})
    assert changed not in json.dumps(pod) and '"iki-db-runtime"' in json.dumps(pod)


def test_the_copy_runs_on_its_own_database_and_store(tmp_path: Path) -> None:
    manifests = backup.restore_objects("seaweedfs@sha256:" + "c" * 64, "100Gi", "iki")
    deployment = next(m for m in manifests if m["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert all(m["metadata"]["namespace"] == backup.RESTORE_NAMESPACE for m in manifests)
    cluster = install.database_cluster(
        "postgresql@sha256:" + "d" * 64, "100Gi", name=backup.RESTORE_DATABASE,
        namespace=backup.RESTORE_NAMESPACE,
    )  # fmt: skip
    role = cluster["spec"]["managed"]["roles"][0]["passwordSecret"]["name"]
    assert role == "iki-restore-db-runtime-role"
    volume = install.local_volume(
        "iki-restore-test-db", Path("/var/lib/iki/restore-test/postgresql"), "100Gi",
        "iki-restore-db-1", namespace=backup.RESTORE_NAMESPACE,
    )  # fmt: skip
    assert volume["spec"]["claimRef"] == {
        "namespace": "iki-restore-test",
        "name": "iki-restore-db-1",
    }


def test_pipelines_fail_when_either_side_does() -> None:
    assert backup.run_pipeline(["sh", "-c", "printf gel"], ["sh", "-c", "cat; printf ok"]) == (
        b"gelok"
    )
    with pytest.raises(install.InstallError, match="sh failed: dump broke"):
        backup.run_pipeline(["sh", "-c", "echo dump broke >&2; exit 3"], ["cat"])
    with pytest.raises(install.InstallError, match="restore broke"):
        backup.run_pipeline(
            ["printf", "x"], ["sh", "-c", "cat >/dev/null; echo restore broke >&2; exit 1"]
        )
    # restic repeats a missing pack's error as it retries: the reason is its fatal line.
    missing = "Load(<data/4b0dcd8217>, 73464, 0) failed: open /srv/iki-backup/data/4b/4b0d: ENOENT"
    stderr = f"{missing}\n{missing}\nFatal: cannot dump file: ReadFull(<data/4b0dcd8217>): ENOENT\n"
    assert backup.reason(stderr) == "cannot dump file: ReadFull(<data/4b0dcd8217>): ENOENT"
    assert backup.reason("one\ntwo\n\nthree\nfour\n") == "two three four"


def test_status_reports_without_secrets(tmp_path: Path) -> None:
    subject = manager(tmp_path, Host())
    configured(subject)
    subject.append(
        subject.work / "runs.json",
        {"result": "ok", "at": "2026-12-06T09:02:00Z", "point": {"id": "20261206T090000Z-3fa1"}},
    )
    assert subject.status(as_json=False) == 0
    shown = output(subject)
    assert "Backups to /srv/iki-backup" in shown and "point 20261206T090000Z-3fa1" in shown
    assert "k" * 64 not in shown


def test_the_installers_values_carry_key_fingerprints_not_keys() -> None:
    versions = install.secret_fingerprints(KEYS)
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", v) for v in versions.values())
    assert "c2VjcmV0LWtleQ==" not in json.dumps(versions)
    rotated = {**KEYS, "iki-encryption-keys": {"keys": "bmV3LWtleQ=="}}
    assert (
        install.secret_fingerprints(rotated)["iki-encryption-keys"]
        != versions["iki-encryption-keys"]
    )


def test_sizes_and_counts_read_as_people_write_them() -> None:
    assert backup.gib(3 << 30) == "3.0 GiB"
    assert backup.gib(73_400_320) == "70.0 MiB"
    assert backup.gib(512) == "0.1 MiB"
    assert backup.file_versions(1) == "1 file version"
    assert backup.file_versions(412) == "412 file versions"


# --- Restarts, and runs that are cut off ------------------------------------------------------


def hold(lock: Path, *, shared: bool = False) -> int:
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
    return fd


def running_backup(run: Path, job: str = "iki-backup.lock") -> list[int]:
    """A backup or restore test as the timers run one: the installer's lock shared, its own
    alone."""
    return [hold(run / "iki-installer.lock", shared=True), hold(run / job)]


def finish_later(fds: list[int], order: list[str], lock: Path) -> threading.Thread:
    def finish() -> None:
        time.sleep(0.3)
        # The timer starts the next backup meanwhile: it waits for the installer command.
        try:
            with backup.locked(lock, shared=True, busy="waits"):
                order.append("another backup started")
        except install.InstallError:
            order.append("another backup waited")
        order.append("backup finished")
        for fd in fds:
            os.close(fd)

    thread = threading.Thread(target=finish)
    thread.start()
    return thread


def test_an_installer_command_waits_for_the_running_backup_and_none_starts_meanwhile(
    tmp_path: Path,
) -> None:
    run = tmp_path / "run"
    lock = run / "iki-installer.lock"
    order: list[str] = []
    thread = finish_later(running_backup(run), order, lock)
    shown = io.StringIO()
    with install.exclusive(lock, interval=0.05, out=shown):
        order.append("upgrade")
    thread.join()
    assert order == ["another backup waited", "backup finished", "upgrade"]
    assert "Waiting for the backup that is running to finish, for up to 60 minutes" in (
        shown.getvalue()
    )
    assert not (run / install.PENDING).exists()
    # With no command waiting, the next backup starts.
    with backup.locked(lock, shared=True, busy="waits"):
        pass


def test_a_job_running_too_long_is_named_and_another_installer_command_refused_at_once(
    tmp_path: Path,
) -> None:
    run = tmp_path / "run"
    lock = run / "iki-installer.lock"
    test = running_backup(run, "iki-restore-test.lock")
    with (
        pytest.raises(install.InstallError) as late,
        install.exclusive(lock, wait=0.2, interval=0.05, out=io.StringIO()),
    ):
        pass
    assert "The restore test has run for over" in str(late.value)
    assert "journalctl -u iki-restore-test.service" in str(late.value)
    assert not (run / install.PENDING).exists()
    for fd in test:
        os.close(fd)
    other = hold(lock)
    started = time.monotonic()
    with (
        pytest.raises(install.InstallError, match="Another installer command is running"),
        install.exclusive(lock, interval=0.05),
    ):
        pass
    assert time.monotonic() - started < 3
    os.close(other)


def test_restart_waits_for_the_backup_then_restarts_k3s_and_waits_for_iki(tmp_path: Path) -> None:
    host = Host()
    order: list[str] = []

    def restarted(command: tuple[str, ...], stdin: bytes | None) -> str:
        order.append("restart")
        return ""

    host.on("systemctl", "restart", "k3s.service")(restarted)
    host.on("get", "node")(
        json.dumps({"status": {"conditions": [{"type": "Ready", "status": "True"}]}})
    )
    paths = install.Paths(tmp_path / "root")
    state(tmp_path).save(paths.state)
    run = paths.lock.parent
    thread = finish_later(running_backup(run), order, paths.lock)
    shown = io.StringIO()
    assert install.Restart(paths, host, shown).restart() == 0
    thread.join()
    assert order == ["another backup waited", "backup finished", "restart"]
    assert host.ran("wait", "--for=condition=Ready", "cnpg.io/cluster=iki-db")
    assert host.ran("rollout", "status", "deploy/iki-web")
    assert shown.getvalue().splitlines()[-1] == "Iki is running again."


def test_restart_needs_a_completed_installation(tmp_path: Path) -> None:
    with pytest.raises(install.InstallError, match="no completed Iki installation"):
        install.Restart(install.Paths(tmp_path / "root"), Host()).restart()


@pytest.mark.parametrize("command", ["backup", "restore-test"])
def test_a_scheduled_job_uses_the_repository_chosen_while_it_waited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    subject = manager(tmp_path, Host())
    paths = subject.paths
    configured(subject)
    subject.state.save(paths.state)
    fd = hold(paths.lock)

    def finish_configure(_seconds: float) -> None:
        nonlocal fd
        configured(subject, "/srv/replacement")
        subject.state.save(paths.state)
        os.close(fd)
        fd = -1

    def read_target(job: backup.Backups) -> dict[str, str]:
        assert job.configuration.parsed.location == "/srv/replacement"
        return {"result": "passed"}

    replace_sleep(monkeypatch, finish_configure)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(install, "Paths", lambda: paths)
    monkeypatch.setattr(backup.Backups, "verify_package", lambda self: None)
    monkeypatch.setattr(backup.Backups, "run_backup", read_target)
    monkeypatch.setattr(backup.Backups, "restore_test", read_target)
    try:
        assert (
            backup.main(argparse.Namespace(command=command, backup_command="run"), subject.package)
            == 0
        )
        assert fd == -1
    finally:
        if fd != -1:
            os.close(fd)


def unattended(subject: backup.Backups, monkeypatch: pytest.MonkeyPatch) -> None:
    """``backup run`` as the timer runs it."""
    monkeypatch.setattr(subject, "verify_package", lambda: None)
    monkeypatch.setenv("INVOCATION_ID", "0f3c9a")


def test_a_backup_that_fails_after_a_good_one_runs_again_soon_and_both_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    unattended(subject, monkeypatch)
    assert subject.take() == 0
    working = cluster.rules[[w for w, _ in cluster.rules].index(("prepare_recovery_point",))][1]
    cluster.on("prepare_recovery_point")((1, ""))
    with pytest.raises(backup.RetrySoonError) as first:
        subject.take()
    assert first.value.exit_code == backup.RETRY == 75
    assert "Trying again in five minutes" in str(first.value)
    # A lasting fault is one failure a point, not a retry loop.
    with pytest.raises(backup.StageError):
        subject.take()
    cluster.on("prepare_recovery_point")(working)
    assert subject.take() == 0
    # Run by hand, a failure is the operator's to act on.
    monkeypatch.delenv("INVOCATION_ID")
    cluster.on("prepare_recovery_point")((1, ""))
    with pytest.raises(backup.StageError) as by_hand:
        subject.take()
    assert not isinstance(by_hand.value, backup.RetrySoonError)
    assert [r["result"] for r in cluster.reports] == ["ok", "failed", "failed", "ok", "failed"]
    # Before each point, Iki and its database are ready, as after a restart.
    assert cluster.ran("wait", "--for=condition=Available", "deploy/iki-web")


def test_a_backup_a_shutdown_cuts_off_is_reported_once_iki_is_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    unattended(subject, monkeypatch)
    before = signal.getsignal(signal.SIGTERM)

    def shutdown(command: tuple[str, ...], stdin: bytes | None) -> str:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)
        return "73400320"

    cluster.on("SELECT pg_database_size(current_database())")(shutdown)
    cluster.on("record_backup")((1, ""))  # Iki is going down too.
    with pytest.raises(install.InstallError, match="stopped before it finished"):
        subject.take()
    assert signal.getsignal(signal.SIGTERM) is before
    assert "Could not record the backup in Iki yet, so the next run will" in output(subject)
    assert (subject.work / "unsent.json").exists()

    cluster.on("SELECT pg_database_size(current_database())")("73400320")
    cluster.on("record_backup")(cluster.record)
    assert subject.take() == 0
    assert [(r["result"], r.get("stage")) for r in cluster.reports] == [
        ("failed", "database"), ("ok", None),
    ]  # fmt: skip
    assert "machine shutting down" in cluster.reports[0]["message"]
    assert not (subject.work / "unsent.json").exists()


def test_collector_keeps_whole_lines_through_rotation_and_restarts(tmp_path: Path) -> None:
    import gzip

    from deploy.installer import audit_file

    cluster = Cluster([])
    subject = manager(tmp_path, cluster)
    configured(subject)
    root = subject.paths.root
    logs = subject.paths.at("/var/log/pods/iki_iki-tasks_id/tasks/0.log")
    other = subject.paths.at("/var/log/pods/iki-runs_worker_id/tasks/0.log")
    other.parent.mkdir(parents=True)
    other.write_bytes(logs.read_bytes().replace(b"now", b"other"))
    sealed = audit_file.collect(root)
    archive = subject.paths.state_dir / "audit/audit.jsonl"
    first = archive.read_bytes()
    assert first.count(b"\n") == 2 and sealed == len(first)
    assert archive.stat().st_mode & 0o077 == 0
    # The writer died after appending, before it could advance the offsets.
    with archive.open("ab") as stream:
        stream.write(b'{"partial"')
    logs.with_suffix(".log.old.gz").write_bytes(gzip.compress(logs.read_bytes()))
    logs.write_bytes(b'later stderr F {}\nlater stdout F {"logger":"iki.audit"')
    assert audit_file.collect(root) == sealed
    assert archive.read_bytes() == first
    with logs.open("ab") as stream:
        stream.write(b',"event":"stream.checkpoint"}\n')
    assert audit_file.collect(root) > sealed
    assert archive.read_bytes().count(b"\n") == 3
    with pytest.raises(OSError, match="marker"):
        audit_file.snapshot(root, tmp_path / "missing", "not-a-marker", timeout=0)
    archive.write_bytes(b"")
    with pytest.raises(OSError, match="shorter"):
        audit_file.collect(root)


def test_restore_verifies_the_audit_file_separately(tmp_path: Path) -> None:
    subject = manager(tmp_path, Cluster([]))
    configured(subject)
    digest = install.sha256_bytes(b"retained\n")

    def verify(producer: list[str], consumer: list[str], **kwargs: Any) -> bytes:
        assert producer[-2:] == ["p1", backup.AUDIT_FILE]
        assert consumer == ["/usr/bin/sha256sum"]
        return digest.encode() + b"  -\n"

    subject.pipe = verify
    subject.verify_audit(subject.configuration, "p1", {"audit": {"sha256": digest}})
    with pytest.raises(install.InstallError, match="audit archive"):
        subject.verify_audit(subject.configuration, "p1", {"audit": {"sha256": "0" * 64}})

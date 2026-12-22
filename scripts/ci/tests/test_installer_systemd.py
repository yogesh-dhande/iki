"""Ubuntu's daily update protocol and recovery from a lost systemctl reply."""

from __future__ import annotations

import ast
import fcntl
import io
import os
import subprocess
from pathlib import Path

import pytest
from deploy.installer import install, preflight, systemd
from this_thread import replace_sleep

# Ubuntu 24.04, apt 2.8.4ubuntu0.1, /usr/lib/apt/apt.systemd.daily (comments omitted).
DAILY = (Path(__file__).parent / "fixtures/apt-2.8-daily.txt").read_text()


def test_only_the_controller_calls_systemctl() -> None:
    sites = [
        source
        for source in Path(install.__file__).parent.rglob("*.py")
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.rsplit("/", 1)[-1] == "systemctl"
    ]
    assert sites == [Path(systemd.__file__)] * 2
    for script in Path(install.__file__).parent.rglob("*.sh"):
        assert "systemctl" not in script.read_text()
    # The only direct probe is read-only and precedes installation of the guest package.
    laptop = Path(install.__file__).parents[2] / "worker/crates/iki-personal/src"
    probes = [
        (source.name, line.strip())
        for source in laptop.rglob("*")
        if source.suffix in {".rs", ".sh"}
        for line in source.read_text().splitlines()
        if "systemctl" in line
    ]
    assert probes == [("guest.rs", '&["systemctl", "is-system-running", "--wait"],')]


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> install.Paths:
    paths = install.Paths(tmp_path)
    script = paths.at(preflight.DAILY_SCRIPT)
    script.parent.mkdir(parents=True)
    script.write_text(DAILY)
    paths.at("custom").mkdir()

    config = tmp_path / "apt-config"
    config.write_text(
        "#!/bin/sh\n"
        '[ "$*" = "shell StateDir Dir::State/d" ] || exit 1\n'
        """echo "StateDir='/custom/'"\n"""
    )
    config.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    return paths


@pytest.mark.parametrize("change", ["missing", "daily_lock", "flock", "exit 1", "3>&-"])
def test_a_missing_or_different_protocol_is_reported(host: install.Paths, change: str) -> None:
    script = host.at(preflight.DAILY_SCRIPT)
    if change == "missing":
        script.unlink()
    else:
        script.write_text(DAILY.replace(change, "changed"))
    assert "not coordinated" in preflight.updates_message(preflight.daily_lock(host.root))
    out = io.StringIO()
    with systemd.changes(host, install.run_command, out) as control:
        assert control.receipt == {"status": "not coordinated"}
    assert "not coordinated" in out.getvalue()
    assert not host.at("custom/daily_lock").exists()


def test_preflight_only_reads_and_the_group_releases_on_interruption(
    host: install.Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = host.at("custom/daily_lock")
    assert preflight.daily_lock(host.root) == lock
    assert "15 minutes" in preflight.updates_message(lock)
    assert not lock.exists()
    out = io.StringIO()
    with lock.open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        replace_sleep(monkeypatch, lambda _: fcntl.flock(other, fcntl.LOCK_UN))
        discover = preflight.daily_lock

        def slow_discovery(root: Path) -> Path | None:
            # A child that closes its output before it exits, as apt-config can on a busy host:
            # subprocess then polls for its exit with time.sleep.
            subprocess.run(["/bin/sh", "-c", "exec >&-; sleep 0.05"], check=True, timeout=5)
            return discover(root)

        monkeypatch.setattr(preflight, "daily_lock", slow_discovery)
        with pytest.raises(KeyboardInterrupt), systemd.changes(host, install.run_command, out) as c:
            assert c.receipt["status"] == "coordinated"
            assert "Waiting" in out.getvalue()
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise KeyboardInterrupt
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_timeout_names_the_daily_job_and_gives_a_retry(
    host: install.Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = host.at("custom/daily_lock")
    # Like apt, a shell keeps fd 3 open after the flock command exits.
    with subprocess.Popen(  # noqa: S603
        ["/bin/sh", "-c", 'exec 3>"$1"; flock 3 && echo ready; exec sleep 30', "daily", str(lock)],
        stdout=subprocess.PIPE,
    ) as job:
        try:
            assert job.stdout and job.stdout.readline() == b"ready\n"
            monkeypatch.setattr(preflight, "UPDATE_WAIT", 0)
            with (
                pytest.raises(install.InstallError, match=f"PID {job.pid}.*same command again"),
                systemd.changes(host, install.run_command, io.StringIO()),
            ):
                pytest.fail("changed services while the daily job was running")
        finally:
            job.kill()
    with systemd.changes(host, install.run_command, io.StringIO()):
        pass


class Bus:
    """The change loses its reply. Even the first read fails before the bus recovers."""

    def __init__(self, state: str) -> None:
        self.state = state
        self.calls: list[tuple[str, ...]] = []
        self.seconds = 1.0

    def sleep(self, seconds: float) -> None:
        self.seconds += seconds

    def monotonic(self) -> float:
        return self.seconds

    def monotonic_ns(self) -> int:
        return int(self.seconds * 1_000_000_000)

    def run(self, *cmd: str, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert cmd[0] == "systemctl" and kwargs["check"] is False
        self.calls.append(cmd)
        if len(self.calls) == 1:
            error = b"Failed to wait for response: Connection reset by peer"
            return subprocess.CompletedProcess(cmd, 1, b"", error)
        assert cmd[1] == "show"
        if len(self.calls) == 2:
            raise install.InstallError("systemctl timed out")
        return subprocess.CompletedProcess(cmd, 0, self.state.encode(), b"")


@pytest.mark.parametrize(
    ("command", "state"),
    [
        (("restart", "k3s.service"), "active running"),
        (("enable", "--now", "iki-firewall.service"), "active exited"),
        (("enable", "--now", "mnt-iki.mount"), "active mounted"),
        (("enable", "--now", "iki.socket"), "active listening"),
        (("restart", "one.timer", "two.timer"), "active waiting"),
        (("stop", "k3s.service"), "inactive dead"),
        (("start", "iki-backup.service"), "inactive dead"),
        (("daemon-reload",), "active running"),
        (("enable", "iki.timer"), "inactive dead"),
    ],
)
def test_a_fresh_transition_proves_the_change_without_replay(
    monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...], state: str
) -> None:
    active, sub = state.split()
    bus = Bus(
        f"ActiveState={active}\nSubState={sub}\nResult=success\nUnitFileState=enabled\n"
        "UnitsLoadFinishTimestampMonotonic=1100000\nExecMainStartTimestampMonotonic=1100000\n"
        "ActiveEnterTimestampMonotonic=1200000\nInactiveEnterTimestampMonotonic=1250000\n"
    )
    monkeypatch.setattr(systemd, "time", bus)
    systemd.Controller(bus.run, {})(*command)
    assert bus.seconds == 2
    assert bus.calls[-1][-1] == (
        command[-1] if len(command) > 1 else "UnitsLoadFinishTimestampMonotonic"
    )


@pytest.mark.parametrize(
    "detail",
    [
        "Result=success\nExecMainStartTimestampMonotonic=999999",
        "Result=exit-code\nExecMainStartTimestampMonotonic=1000001",
        "Result=success",
    ],
)
def test_an_old_or_failed_backup_never_counts_even_during_undo(
    monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    bus = Bus(
        "ActiveState=inactive\nSubState=dead\nInactiveEnterTimestampMonotonic=1100000\n" + detail
    )
    monkeypatch.setattr(systemd, "time", bus)
    with pytest.raises(install.InstallError, match=r"iki-backup\.service"):
        systemd.Controller(bus.run, {})("start", "iki-backup.service", check=False)
    assert bus.seconds == 1 + systemd.VERIFY_SECONDS


def test_an_ordinary_failure_is_reported_without_polling() -> None:
    def failed(*cmd: str, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert cmd[1] == "restart"
        return subprocess.CompletedProcess(cmd, 1, b"", b"Unit failed")

    with pytest.raises(install.InstallError, match=r"k3s\.service.*Unit failed"):
        systemd.Controller(failed, {})("restart", "k3s.service")

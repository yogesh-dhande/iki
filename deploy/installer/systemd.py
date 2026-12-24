"""Coordinate a group of service changes with Ubuntu's daily jobs (ADR 0360)."""

from __future__ import annotations

import contextlib
import fcntl
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from . import install, preflight

VERIFY_SECONDS = 90
_BUS_ERRORS = (
    b"Connection reset by peer",
    b"Transport endpoint is not connected",
    b"Connection terminated",
    b"Connection closed",
    b"org.freedesktop.DBus.Error.Disconnected",
    b"Message recipient disconnected",
    b"Disconnected from bus",
    b"Broken pipe",
    b"No reply received",
    b"org.freedesktop.DBus.Error.NoReply",
)
_PROPERTIES = (
    "ActiveState,SubState,Result,UnitFileState,ActiveEnterTimestampMonotonic,"
    "InactiveEnterTimestampMonotonic,ExecMainStartTimestampMonotonic"
)


def _holder(lock: Path) -> str:
    """apt's shell keeps fd 3 open. The flock program that took the lock may have exited."""
    for info in Path("/proc").glob("[0-9]*/fdinfo/3"):
        process = info.parents[1]
        try:
            if not (process / "fd/3").samefile(lock):
                continue
            if not any(
                line.startswith("lock:") and "FLOCK" in line and "WRITE" in line
                for line in info.read_text().splitlines()
            ):
                continue
            owner = f"PID {process.name}"
            with contextlib.suppress(OSError):
                for line in (process / "cgroup").read_text().splitlines():
                    unit = line.rsplit("/", 1)[-1]
                    if unit.endswith(".service"):
                        owner += f", {unit}"
                        break
            return f" ({owner})"
        except OSError:
            continue  # The process may already have finished.
    return ""


@contextlib.contextmanager
def changes(paths: install.Paths, run: install.Runner, out: IO[str]) -> Iterator[Controller]:
    """Take apt's advisory lock after Iki's own lock, only while changing services."""
    lock = preflight.daily_lock(paths.root)
    if lock is None:
        print(preflight.updates_message(None), file=out, flush=True)
        yield Controller(run, {"status": "not coordinated"})
        return
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    except OSError:
        raise install.InstallError(
            f"Cannot open Ubuntu's daily update lock at {lock}. Check permissions and try again."
        ) from None
    try:
        started = time.monotonic()
        waiting = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not waiting:
                    print(
                        f"Waiting up to {preflight.UPDATE_WAIT // 60} minutes for Ubuntu's "
                        "automatic updates to finish ...",
                        file=out,
                        flush=True,
                    )
                    waiting = True
                left = preflight.UPDATE_WAIT - (time.monotonic() - started)
                if left <= 0:
                    raise install.InstallError(
                        f"Ubuntu's daily update lock {lock} is still held{_holder(lock)}. "
                        "Wait for the update to finish, then run the same command again."
                    ) from None
                time.sleep(min(2, left))
        # apt-config or even apt itself could have changed while we waited.
        if (
            not os.path.samestat(lock.stat(), os.fstat(fd))
            or preflight.daily_lock(paths.root) != lock
        ):
            raise install.InstallError("Ubuntu's update lock changed. Run the same command again.")
        yield Controller(
            run, {"status": "coordinated", "wait_seconds": round(time.monotonic() - started, 3)}
        )
    finally:
        os.close(fd)


def _fresh(state: dict[str, str], name: str, since: int) -> bool:
    value = state.get(name + "TimestampMonotonic", "")
    return value.isdecimal() and int(value) >= since


def _reached(verb: str, unit: str, state: dict[str, str], since: int) -> bool:
    """A previous success can have the right state and still predate this call."""
    if verb in {"enable", "disable"} and state.get("UnitFileState") != (
        "enabled" if verb == "enable" else "disabled"
    ):
        return False
    active = state.get("ActiveState")
    sub = state.get("SubState")
    if unit.endswith(".target"):
        return active == "active" and sub == "active" and _fresh(state, "ActiveEnter", since)
    if state.get("Result") != "success":
        return False
    if verb in {"stop", "disable"}:
        return active == "inactive" and sub == "dead" and _fresh(state, "InactiveEnter", since)
    if unit.endswith(".service"):
        if not _fresh(state, "ExecMainStart", since):
            return False
        if unit in {"iki-backup.service", "iki-restore-test.service"}:
            return active == "inactive" and sub == "dead" and _fresh(state, "InactiveEnter", since)
        expected = {"running"} if unit in {"k3s.service", "iki-audit.service"} else {"exited"}
    elif unit.endswith(".mount"):
        expected = {"mounted"}
    elif unit.endswith(".timer"):
        expected = {"waiting", "running"}
    else:
        expected = {"listening", "running"}
    return active == "active" and sub in expected and _fresh(state, "ActiveEnter", since)


@dataclass
class Controller:
    run: install.Runner
    receipt: dict[str, str | float]

    def __call__(self, verb: str, *args: str, timeout: float = 600, check: bool = True) -> None:
        """Issue each change once. A lost reply allows only read-only checks."""
        since = time.monotonic_ns() // 1000
        result = self.run(
            "systemctl", verb, *args, timeout=timeout, check=False, env={"LC_ALL": "C"}
        )
        units = [arg for arg in args if not arg.startswith("-")]
        if verb == "poweroff":
            units = ["poweroff.target"]
        if not any(error in result.stderr for error in _BUS_ERRORS):
            if result.returncode and check:
                detail = " ".join(result.stderr.decode(errors="replace").splitlines()[-5:])
                raise install.InstallError(f"systemctl {verb} {' '.join(units)} failed: {detail}")
            return
        deadline = time.monotonic() + VERIFY_SECONDS
        while time.monotonic() < deadline:
            if self.verified(verb, args, units, since, deadline):
                return
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        raise install.InstallError(
            f"Lost the reply to systemctl {verb} {' '.join(units)}. "
            "Could not confirm the change. Check the service status and journal before retrying."
        )

    def show(self, properties: str, deadline: float, *units: str) -> dict[str, str]:
        left = deadline - time.monotonic()
        if left <= 0:
            return {}
        try:
            reply = self.run(
                "systemctl", "show", "-p", properties, *units, timeout=min(left, 5), check=False
            )
        except install.InstallError:
            return {}
        if reply.returncode:
            return {}
        return dict(
            line.split("=", 1)
            for line in reply.stdout.decode(errors="replace").splitlines()
            if "=" in line
        )

    def verified(
        self, verb: str, args: tuple[str, ...], units: list[str], since: int, deadline: float
    ) -> bool:
        # enable without --now installs links and reloads the manager without starting units.
        if verb == "daemon-reload" or (verb == "enable" and "--now" not in args):
            manager = self.show("UnitsLoadFinishTimestampMonotonic", deadline)
            if not _fresh(manager, "UnitsLoadFinish", since):
                return False
            return all(
                self.show("UnitFileState", deadline, unit).get("UnitFileState") == "enabled"
                for unit in units
            )
        return bool(units) and all(
            _reached(verb, unit, self.show(_PROPERTIES, deadline, unit), since) for unit in units
        )

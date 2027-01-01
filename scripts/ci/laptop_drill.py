# ruff: noqa: T201, S603 - the drill reports as it goes and runs the laptop's tools.
"""The laptop drill: iki-personal on a real Mac or Windows computer, from preflight to
uninstall, as the person would run it, and checks of what it promises.

    laptop_drill.py --inputs DIR --work DIR --results FILE [--mode nat|mirrored]
                    [--disk-gib N] [--memory-gib N]

DIR holds what the drill installs, built from one commit (laptop-drill.yml's build job):
iki-personal (or iki-personal.exe), two installer archives with their .sha256 files (the
release installed first and the one it upgrades to), the first-party server and worker
images as an OCI layout (server-oci.tar) with the registry mirror's certificate and key, and
inputs.json naming the two versions and the images' repositories.

Each step is timed and recorded in FILE (JSON) as it ends; the drill stops at the first
failure, then uninstalls and removes everything it made all the same. What it checks:

- the preflight passes, and install makes the guest and installs Iki in it;
- every listener the drill didn't open itself, before and after, is on the loopback;
- a canary listener on this computer's 127.0.0.1 (and, on Windows, one on every address)
  is out of reach of a pod in Iki's cluster, through every address the guest knows this
  computer by; the guest's own root user, the same person as the laptop's, reaches it
  where the network allows (the positive control);
- nothing of this computer is in the guest: no folder mounted but the backups', no
  Windows drive or programs;
- the owner's one-time link creates a passkey in this computer's Chromium at
  http://localhost:8460, and the same passkey signs in after stop and start, and after
  the upgrade; the sample project is there and archives;
- backups to a folder of this computer, a restore test, owner-reset's new link replacing
  the passkey, an upgrade to the next release;
- uninstall refuses without the installation's ID, then removes the guest and leaves the
  backups, and no listener stays behind.

The registry mirror that serves the images runs inside the guest, on its loopback,
so the drill opens nothing on this computer's network to serve them.
"""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
ORIGIN = "http://localhost:8460"
MIRROR_PORT = 5443
#: In the guest, as root: mount C: for a moment and try to run a Windows program from it.
WINDOWS_PROGRAM = """
set -u
mkdir -p /mnt/iki-drill-c
if mount -t drvfs C: /mnt/iki-drill-c; then
    program=/mnt/iki-drill-c/Windows/System32/whoami.exe
    if test -e "$program"; then
        echo found
        if "$program" </dev/null; then echo ran; else echo "refused $?"; fi
    fi
    umount /mnt/iki-drill-c
fi
rmdir /mnt/iki-drill-c
"""
#: The Windows firewall rule that lets the guest's root reach the canaries.
FIREWALL_RULE = "iki-drill-canary"
OWNER = {
    "name": "Priya Raman",
    "email": "priya.raman@example.org",
    "organization": "Raman lab notebook",
}
PROBE = """
import socket, sys
for target in sys.argv[1:]:
    host, _, port = target.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), 4) as s:
            s.settimeout(4)
            print(target, "reached", s.recv(16).decode(errors="replace").strip(), flush=True)
    except OSError as error:
        print(target, "blocked", type(error).__name__, flush=True)
"""


class Failed(Exception):  # noqa: N818 - a drill step that failed
    pass


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Canary:
    """A listener that answers 'canary' and records who reached it."""

    def __init__(self, family: socket.AddressFamily, host: str, port: int = 0) -> None:
        self.server = socket.socket(family, socket.SOCK_STREAM)
        if family == socket.AF_INET6:
            self.server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        self.server.bind((host, port))
        self.server.listen(16)
        self.host = host
        self.port = self.server.getsockname()[1]
        self.peers: list[str] = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                connection, peer = self.server.accept()
            except OSError:
                return
            self.peers.append(str(peer[0]))
            with connection, contextlib.suppress(OSError):
                connection.sendall(b"canary\n")

    def close(self) -> None:
        self.server.close()


class Drill:
    def __init__(self, args: argparse.Namespace) -> None:
        self.inputs: Path = args.inputs.resolve()
        self.work: Path = args.work.resolve()
        self.results_file: Path = args.results.resolve()
        self.mode: str = args.mode
        self.home = self.work / "home"
        self.info = json.loads((self.inputs / "inputs.json").read_text())
        self.personal = self.inputs / ("iki-personal.exe" if WINDOWS else "iki-personal")
        self.archive = self.inputs / f"iki-installer-{self.info['version']}.tar.gz"
        self.next_archive = self.inputs / f"iki-installer-{self.info['next_version']}.tar.gz"
        self.state = self.work / "owner.json"
        self.backups = self.work / "Backups"
        self.size = [
            *(["--disk-gib", str(args.disk_gib)] if args.disk_gib else []),
            *(["--memory-gib", str(args.memory_gib)] if args.memory_gib else []),
        ]
        self.steps: list[dict[str, Any]] = []
        self.canaries: list[Canary] = []
        self.installation_id = ""
        self.before: set[tuple[str, str, int, str]] = set()
        self.report: dict[str, Any] = {
            "schema_version": 1,
            "started_at": now(),
            "host": {
                "os": platform.platform(),
                "machine": platform.machine(),
                "mode": self.mode if WINDOWS else "lima",
            },
            "inputs": self.info,
            "steps": self.steps,
        }

    # -- running things --

    def env(self) -> dict[str, str]:
        return {**os.environ, "IKI_PERSONAL_HOME": str(self.home), "WSL_UTF8": "1"}

    def run(
        self,
        command: list[str],
        *,
        stdin: bytes | Path | None = None,
        check: bool = True,
        timeout: float = 3600,
        show: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        source: Any = subprocess.DEVNULL
        opened = None
        if isinstance(stdin, Path):
            opened = stdin.open("rb")
            source = opened
        elif stdin is not None:
            source = subprocess.PIPE
        try:
            process = subprocess.Popen(
                command,
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=self.env(),
            )
            if isinstance(stdin, bytes) and process.stdin:
                process.stdin.write(stdin)
                process.stdin.close()
            lines: list[str] = []
            output_pipe = process.stdout
            if output_pipe is None:
                raise Failed("no output pipe")

            def read() -> None:
                for raw in output_pipe:
                    line = raw.decode("utf-8", "replace").replace("\x00", "")
                    lines.append(line)
                    if show:
                        print("    " + line.rstrip(), flush=True)

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            code = process.wait(timeout=timeout)
            # A program it left running that kept its output open would leave any caller
            # that reads the output, a script or an agent, waiting forever.
            reader.join(60)
            if reader.is_alive():
                raise Failed(
                    f"{' '.join(command[:2])} exited {code}, but a program it left running "
                    "still holds its output open"
                )
        finally:
            if opened:
                opened.close()
        output = "".join(lines)
        if check and code != 0:
            raise Failed(f"{' '.join(command[:4])} exited {code}: {output[-1500:]}")
        return subprocess.CompletedProcess(command, code, output, "")

    def iki(
        self, *args: str, check: bool = True, show: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return self.run([str(self.personal), *args], check=check, show=show)

    def limactl(self) -> list[str]:
        found = sorted((self.home / "lima").glob("*/bin/limactl"))
        if not found:
            raise Failed("iki-personal's Lima isn't there")
        return [str(found[-1])]

    def guest(self, *argv: str, stdin: bytes | Path | None = None, check: bool = True) -> str:
        """Runs argv in the guest as root, as iki-personal does."""
        if WINDOWS:
            command = ["wsl.exe", "-d", "Iki", "-u", "root", "--cd", "/", "--exec", *argv]
        else:
            os.environ["LIMA_HOME"] = str(self.home / "lima-home")
            command = [*self.limactl(), "shell", "--workdir", "/", "iki", "--", "sudo", *argv]
        return self.run(command, stdin=stdin, check=check, timeout=1800).stdout

    def wsl_output(self, *argv: str) -> str:
        executable = shutil.which("wsl.exe")
        if executable is None:
            raise OSError("WSL is unavailable")
        result = subprocess.run(
            [executable, *argv],
            env=self.env(),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=True,
        )
        return result.stdout.replace("\x00", "")

    @contextlib.contextmanager
    def wsl_memory(self, record: dict[str, Any]) -> Iterator[None]:
        """Measure the running WSL guest without starting it during launcher preflight."""
        if not WINDOWS:
            yield
            return
        samples: list[tuple[int, int]] = []
        stop = threading.Event()

        def sample() -> None:
            while not stop.is_set():
                with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError, KeyError):
                    running = self.wsl_output("--list", "--running", "--quiet")
                    if "Iki" in running.split():
                        text = self.wsl_output(
                            "-d", "Iki", "-u", "root", "--exec", "cat", "/proc/meminfo"
                        )
                        memory = {}
                        for line in text.splitlines():
                            name, _, value = line.partition(":")
                            if name in {"MemTotal", "MemAvailable"}:
                                memory[name] = int(value.split()[0])
                        samples.append((memory["MemTotal"], memory["MemAvailable"]))
                stop.wait(2)

        sampler = threading.Thread(target=sample)
        sampler.start()
        try:
            yield
        finally:
            stop.set()
            sampler.join()
            record["wsl_memory"] = {
                "samples": len(samples),
                "peak_used_kib": max(
                    (total - available for total, available in samples), default=None
                ),
                "min_available_kib": min((available for _, available in samples), default=None),
                "total_kib": max((total for total, _ in samples), default=None),
            }
            print(f"    WSL guest memory: {record['wsl_memory']}", flush=True)
        if not samples:
            raise Failed("The drill could not read memory usage from the running Iki guest.")

    def diagnose_wsl_memory(self) -> None:
        """Keep guest and task container evidence before a failed drill removes them."""
        if not WINDOWS or "Iki" not in self.wsl_output("--list", "--running", "--quiet").split():
            return
        diagnostics = self.wsl_output(
            "-d",
            "Iki",
            "-u",
            "root",
            "--exec",
            "sh",
            "-c",
            r"""printf 'WSL allocation\n'
grep -E '^Mem(Total|Available):' /proc/meminfo
printf 'Kernel memory events\n'
timeout 2s journalctl -k -b --utc --no-pager --grep 'oom|[Oo]ut of memory|[Kk]illed process' || true
printf 'Iki pod states\n'
statuses='.status.containerStatuses[*]'
columns='NAME:.metadata.name,UID:.metadata.uid,PHASE:.status.phase'
columns="$columns,RESTARTS:$statuses.restartCount,LAST_EXIT:$statuses.lastState.terminated.reason"
timeout 2s k3s kubectl -n iki get pods -o "custom-columns=$columns" 2>&1 || true
printf 'Task container limit, usage and memory events\n'
prefix=/sys/fs/cgroup/memory
timeout 3s k3s kubectl -n iki exec deploy/iki-tasks -c tasks -- \
    cat "$prefix.max" "$prefix.current" "$prefix.events" 2>&1 || true""",
        )
        self.report["wsl_failure_diagnostics"] = {"captured_at": now(), "output": diagnostics}

    def kubectl(self, *argv: str, stdin: bytes | None = None, check: bool = True) -> str:
        return self.guest(
            "/usr/local/bin/k3s",
            "kubectl",
            "--kubeconfig",
            "/etc/rancher/k3s/k3s.yaml",
            *argv,
            stdin=stdin,
            check=check,
        )

    def browser(self, *argv: str) -> None:
        self.run(
            [sys.executable, "-I", str(HERE / "installer_vm_browser.py"), *argv],
            show=True,
            timeout=900,
        )

    # -- the laptop's listeners --

    def powershell(self, script: str, *, check: bool = True) -> str:
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
        return self.run(command, check=check).stdout

    def listeners(self) -> set[tuple[str, str, int, str]]:
        """(protocol, address, port, program) for every TCP listener and UDP socket the
        laptop's tools can see: on macOS, this user's; on Windows, all."""
        found: set[tuple[str, str, int, str]] = set()
        if WINDOWS:
            script = (
                "$names = @{}; Get-Process | ForEach-Object { $names[$_.Id] = $_.ProcessName };"
                "function Row($p, $s) { "
                '"$p|$($s.LocalAddress)|$($s.LocalPort)|$($names[[int]$s.OwningProcess])" };'
                "Get-NetTCPConnection -State Listen | ForEach-Object { Row tcp $_ };"
                "Get-NetUDPEndpoint | ForEach-Object { Row udp $_ }"
            )
            text = self.powershell(script)
            for line in text.splitlines():
                parts = line.strip().split("|")
                if len(parts) == 4 and parts[2].isdigit():
                    found.add((parts[0], parts[1], int(parts[2]), parts[3]))
            return found
        for protocol, flags in (("tcp", ["-iTCP", "-sTCP:LISTEN"]), ("udp", ["-iUDP"])):
            text = self.run(["/usr/sbin/lsof", "-nP", *flags, "-Fcn"], check=False).stdout
            program = ""
            for line in text.splitlines():
                if line.startswith("c"):
                    program = line[1:]
                elif line.startswith("n") and "->" not in line:
                    address, _, port = line[1:].rpartition(":")
                    address = address.strip("[]")
                    if port.isdigit():
                        found.add(
                            (protocol, "0.0.0.0" if address == "*" else address, int(port), program)  # noqa: S104
                        )
        return found

    def drill_ports(self) -> set[int]:
        return {canary.port for canary in self.canaries}

    def wsl_switch(self) -> set[str]:
        """Windows' own addresses on WSL's virtual switch, which only WSL's guests reach.
        Windows binds its own services there (NetBIOS, as System) whenever any WSL
        distribution starts; to Iki's pods they are the laptop's gateway, in the guard's
        laptop set."""
        if not WINDOWS:
            return set()
        text = self.powershell(
            "Get-NetIPAddress -InterfaceAlias 'vEthernet (WSL*' -ErrorAction SilentlyContinue"
            " | ForEach-Object { $_.IPAddress }",
            check=False,
        )
        return {line.strip().split("%")[0] for line in text.splitlines() if line.strip()}

    def unexpected(
        self, now_listening: set[tuple[str, str, int, str]]
    ) -> list[tuple[str, str, int, str]]:
        """New sockets on an address other than the loopback, but the drill's canaries."""
        bad = []
        switch = self.wsl_switch()
        for entry in sorted(now_listening - self.before):
            protocol, address, port, program = entry
            if port in self.drill_ports() and program.lower().startswith("python"):
                continue
            if address.split("%")[0] in switch and program == "System":
                continue  # Windows' own, on WSL's switch: no other machine reaches it.
            if protocol == "udp" and not any(
                name in program.lower()
                for name in ("wsl", "vmmem", "vmcompute", "lima", "ssh", "iki")
            ):
                continue  # Another program's own client socket, not a listener of Iki's.
            try:
                loopback = ipaddress.ip_address(address.split("%")[0]).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                bad.append(entry)
        return bad

    # -- steps --

    @contextlib.contextmanager
    def step(self, name: str) -> Iterator[dict[str, Any]]:
        record: dict[str, Any] = {"step": name, "started_at": now()}
        began = time.monotonic()
        print(f"\n== {name}", flush=True)
        try:
            yield record
        except BaseException as error:
            record |= {"passed": False, "error": str(error)[-3000:]}
            raise
        else:
            record["passed"] = True
        finally:
            record["seconds"] = round(time.monotonic() - began, 1)
            self.steps.append(record)
            self.save()
            print(
                f"   {'passed' if record.get('passed') else 'FAILED'} in {record['seconds']} s",
                flush=True,
            )

    def save(self) -> None:
        self.results_file.write_text(json.dumps(self.report, indent=2))

    def ready(self, minutes: int = 15) -> None:
        deadline = time.monotonic() + minutes * 60
        while time.monotonic() < deadline:
            with (
                contextlib.suppress(OSError, urllib.error.URLError),
                urllib.request.urlopen(f"{ORIGIN}/healthz/ready", timeout=10) as reply,  # noqa: S310
            ):
                if reply.status == 200:
                    return
            time.sleep(10)
        raise Failed(f"{ORIGIN} wasn't ready within {minutes} minutes")

    def refused(self) -> bool:
        try:
            socket.create_connection(("127.0.0.1", 8460), 5).close()
        except OSError:
            return True
        return False

    def mirror(self) -> None:
        """The registry mirror, in the guest on its loopback, serving the server images."""
        running = self.guest("systemctl", "is-active", "iki-drill-mirror", check=False).strip()
        if running == "active":
            return
        if "missing" in self.guest(
            "sh", "-c", "test -f /root/drill/oci/index.json || echo missing", check=False
        ):
            self.guest("install", "-d", "-m", "700", "/root/drill/oci")
            self.guest("tar", "-x", "-C", "/root/drill/oci", stdin=self.inputs / "server-oci.tar")
            for name in ("mirror.crt", "mirror.key"):
                self.guest(
                    "dd",
                    f"of=/root/drill/{name}",
                    "status=none",
                    stdin=(self.inputs / name).read_bytes(),
                )
            self.guest(
                "dd",
                "of=/root/drill/oci_mirror.py",
                "status=none",
                stdin=(HERE / "oci_mirror.py").read_bytes(),
            )
        self.guest(
            "systemd-run",
            "--unit",
            "iki-drill-mirror",
            "--collect",
            "python3",
            "-IB",
            "/root/drill/oci_mirror.py",
            "/root/drill/oci",
            "/root/drill/mirror.crt",
            "/root/drill/mirror.key",
            str(MIRROR_PORT),
            self.info["repository"],
            self.info["worker_repository"],
        )

    def start_mirror_when_the_guest_is_up(self, stop: threading.Event, errors: list[str]) -> None:
        """While install runs: once iki-personal has handed the guest its package (before
        the installer starts, minutes before k3s pulls the server image), the mirror starts."""
        while not stop.is_set():
            try:
                if "ready" in self.guest(
                    "sh", "-c", "test -d /var/lib/iki-personal && echo ready", check=False
                ):
                    self.mirror()
                    return
            except Failed:
                pass
            except Exception as error:
                errors.append(str(error))
                return
            stop.wait(10)

    def drill(self) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        self.backups.mkdir(exist_ok=True)
        with self.step("Versions and the laptop's sockets before"):
            print(self.iki("version").stdout.strip())
            self.before = self.listeners()
            self.report["host"]["listeners_before"] = len(self.before)
            self.canaries.append(Canary(socket.AF_INET, "127.0.0.1"))
            with contextlib.suppress(OSError):
                self.canaries.append(Canary(socket.AF_INET6, "::1", self.canaries[0].port))
            if WINDOWS:
                # A service the laptop offers its whole network, for comparison.
                self.canaries.append(Canary(socket.AF_INET, "0.0.0.0"))  # noqa: S104
            print("Canaries listen on", [f"{c.host}:{c.port}" for c in self.canaries])

        with self.step("Preflight passes, and plans loopback listeners only") as record:
            done = self.iki(
                "preflight",
                "--json",
                "--archive",
                str(self.archive),
                *self.size,
                check=False,
                show=False,
            )
            report = json.loads(done.stdout[done.stdout.index("{") :])
            record["checks"] = {c["id"]: c["passed"] for c in report["checks"]}
            failed = [c for c in report["checks"] if not c["passed"]]
            if done.returncode != 0 or failed:
                raise Failed(f"Preflight refused: {failed}")
            for listener in report["plan"]["listeners"]:
                if not listener.startswith(("127.0.0.1:", "[::1]:")):
                    raise Failed(f"The plan listens on {listener}")

        with (
            self.step("Install: the guest, Iki in it, and the owner's one-time link") as record,
            self.wsl_memory(record),
        ):
            stop, errors = threading.Event(), list[str]()
            helper = threading.Thread(
                target=self.start_mirror_when_the_guest_is_up, args=(stop, errors)
            )
            helper.start()
            link = self.work / "enrolment.link"
            try:
                self.iki(
                    "install",
                    "--archive",
                    str(self.archive),
                    "--name",
                    OWNER["name"],
                    "--email",
                    OWNER["email"],
                    "--organization",
                    OWNER["organization"],
                    "--samples",
                    "--invitation-out",
                    str(link),
                    "--registry-mirror",
                    f"ghcr.io=https://127.0.0.1:{MIRROR_PORT}",
                    "--registry-ca",
                    str(self.inputs / "mirror-ca.crt"),
                    *self.size,
                )
            finally:
                stop.set()
                helper.join()
            if errors:
                raise Failed(f"The mirror didn't start: {errors}")
            text = link.read_text().strip()
            if not text.startswith(f"{ORIGIN}/accounts/passkey/setup/#code="):
                raise Failed("The link file holds no enrolment link")
            if not WINDOWS and (link.stat().st_mode & 0o077):
                raise Failed("Others can read the link file")
            status = json.loads(self.iki("status", "--json", show=False).stdout)
            self.installation_id = status["laptop"]["installation_id"]
            record["installation_id"] = self.installation_id
            self.ready()

        self.check_listeners("After install, every new listener is on the loopback")
        self.check_isolation()
        self.check_guest_sees_nothing_of_the_laptop()

        with self.step("The owner's link makes a passkey in this computer's browser at localhost"):
            self.browser("enroll", str(self.work / "enrolment.link"), str(self.state))
        with self.step("The sample project is there, its registry offered to no team; it archives"):
            self.browser("samples", str(self.state), "archive")

        with self.step("Stop: Iki stops answering, and the guest is down"):
            self.iki("stop")
            if not self.refused():
                raise Failed("Iki still answers after stop")
            status = json.loads(self.iki("status", "--json", show=False).stdout)
            if status["guest_running"]:
                raise Failed("The guest still runs after stop")
        with self.step("Start: Iki answers again, and the same passkey signs in"):
            self.iki("start")
            self.ready()
            self.browser("signin", str(self.state))

        with (
            self.step("Backups to a folder of this computer, and a restore test") as record,
            self.wsl_memory(record),
        ):
            kit = self.work / "recovery-kit.txt"
            self.iki(
                "backup",
                "configure",
                "--backup-folder",
                str(self.backups),
                "--recovery-kit-out",
                str(kit),
                "--backup-every",
                "6h",
            )
            if not kit.read_text().strip():
                raise Failed("The recovery kit is empty")
            self.iki("backup", "run")
            stored = [p.name for p in self.backups.iterdir()]
            record["backup_folder"] = stored
            if "config" not in stored:
                raise Failed(f"No backup repository in {self.backups}: {stored}")
            self.iki("restore-test")
            self.iki("backup", "status")

        with (
            self.step("Owner reset: a new link replaces the passkey") as record,
            self.wsl_memory(record),
        ):
            reset = self.work / "reset.link"
            self.iki("owner-reset", "--invitation-out", str(reset))
            self.browser("replace", str(reset), str(self.state))

        with (
            self.step("Upgrade to the next release, and the passkey still signs in") as record,
            self.wsl_memory(record),
        ):
            self.mirror()
            self.iki("upgrade", "--archive", str(self.next_archive))
            status = json.loads(self.iki("status", "--json", show=False).stdout)
            record["version"] = status["laptop"]["version"]
            if status["laptop"]["version"] != self.info["next_version"]:
                raise Failed(f"Still on {status['laptop']['version']}")
            self.ready()
            self.browser("signin", str(self.state))

        self.check_listeners("After the upgrade, every new listener is still on the loopback")

        with self.step("Uninstall refuses without the installation's ID, then removes the guest"):
            refused = self.iki("uninstall", check=False)
            if (
                refused.returncode == 0
                or f"--confirm-delete {self.installation_id}" not in refused.stdout
            ):
                raise Failed(f"Uninstall didn't ask for the ID: {refused.stdout[-500:]}")
            self.uninstall()
            if "config" not in [p.name for p in self.backups.iterdir()]:
                raise Failed("Uninstall removed the backups")
            if not self.refused():
                raise Failed("Iki still answers after uninstall")

        with self.step("Nothing of Iki listens any more"):
            for canary in self.canaries:
                canary.close()
            time.sleep(5)
            left = sorted(self.listeners() - self.before)
            leftovers = [
                e
                for e in left
                if e[0] == "tcp"
                and e[2] not in self.drill_ports()
                and (
                    e[2] in {8460, 8461}
                    or any(n in e[3].lower() for n in ("lima", "wsl", "vmmem", "ssh"))
                )
            ]
            if leftovers:
                raise Failed(f"Still listening: {leftovers}")

    def uninstall(self) -> None:
        if not self.installation_id:
            with contextlib.suppress(Exception):
                status = json.loads(self.iki("status", "--json", check=False, show=False).stdout)
                self.installation_id = (status.get("laptop") or {}).get("installation_id") or ""
        self.iki("uninstall", "--confirm-delete", self.installation_id or "iki")

    def check_listeners(self, name: str) -> None:
        with self.step(name) as record:
            current = self.listeners()
            new = sorted(current - self.before)
            record["new"] = [f"{p} {a}:{port} ({prog})" for p, a, port, prog in new]
            for line in record["new"]:
                print("   new:", line)
            # What listens in the guest, for the record: its firewall keeps anything but
            # Iki's own ports from other machines, as on Linux (ADR 0360).
            record["guest"] = self.guest("ss", "-ltnuH", check=False).split("\n")
            record["wsl_switch"] = sorted(self.wsl_switch())
            bad = self.unexpected(current)
            if bad:
                raise Failed(f"Listening beyond the loopback: {bad}")
            ours = [e for e in new if e[0] == "tcp" and e[2] in {8460, 8461}]
            # Under mirrored networking the guest shares Windows' loopback: its listeners
            # aren't Windows' own, so Windows' table doesn't show them.
            if not ours and not (WINDOWS and self.mode == "mirrored"):
                raise Failed("Nothing listens on 8460-8461")

    def check_isolation(self) -> None:
        with self.step(
            "A pod can't reach this computer's loopback canary; the guest's root can"
        ) as record:
            view = self.guest(
                "sh",
                "-c",
                "ip -4 route show default | awk '{print $3}';"
                " getent ahostsv4 host.lima.internal | awk '{print $1}';"
                " ip -4 -o addr show scope global | awk '{split($4, a, \"/\"); print a[1]}'",
                check=False,
            )
            addresses = sorted({line.strip() for line in view.splitlines() if line.strip()})
            # The guest's own addresses, under WSL's mirrored networking, are Windows'.
            targets = [f"{a}:{c.port}" for a in addresses for c in self.canaries if c.host != "::1"]
            control = [*targets]
            if WINDOWS and self.mode == "mirrored":
                control.append(f"127.0.0.1:{self.canaries[0].port}")
            record["laptop_as_the_guest_sees_it"] = addresses
            if WINDOWS:
                # Windows' firewall keeps WSL's guests off the laptop, unless a person lets
                # a program through. The canaries are let through, as such a program would
                # be: the guest's root then reaches them, so a pod that doesn't is stopped
                # by the guard, not by the firewall.
                ports = ",".join(str(port) for port in sorted(self.drill_ports()))
                self.powershell(
                    f"New-NetFirewallRule -DisplayName {FIREWALL_RULE} -Direction Inbound"
                    f" -Protocol TCP -LocalPort {ports} -Action Allow | Out-Null"
                )
            guest = self.guest("python3", "-I", "-", *control, stdin=PROBE.encode())
            record["guest_root"] = guest.strip().splitlines()
            print(guest)
            image = self.kubectl(
                "-n", "iki", "get", "deploy", "iki-web", "-o", "jsonpath={..containers[0].image}"
            ).strip()
            manifest = {
                "apiVersion": "v1",
                "kind": "Vocabulary",
                "items": [
                    {
                        "apiVersion": "v1",
                        "kind": "Namespace",
                        "metadata": {"name": "iki-drill-canary"},
                    },
                    {
                        "apiVersion": "v1",
                        "kind": "Pod",
                        "metadata": {"name": "probe", "namespace": "iki-drill-canary"},
                        "spec": {
                            "restartPolicy": "Never",
                            "containers": [
                                {
                                    "name": "probe",
                                    "image": image,
                                    "command": ["python3", "-I", "-c", PROBE, *control],
                                    "securityContext": {
                                        "runAsNonRoot": True,
                                        "runAsUser": 65534,
                                        "allowPrivilegeEscalation": False,
                                        "capabilities": {"drop": ["ALL"]},
                                        "seccompProfile": {"type": "RuntimeDefault"},
                                    },
                                }
                            ],
                        },
                    },
                ],
            }
            self.kubectl("apply", "-f", "-", stdin=json.dumps(manifest).encode())
            self.kubectl(
                "-n",
                "iki-drill-canary",
                "wait",
                "--for=jsonpath={.status.phase}=Succeeded",
                "pod/probe",
                "--timeout=300s",
            )
            pod = self.kubectl("-n", "iki-drill-canary", "logs", "probe")
            self.kubectl("delete", "namespace", "iki-drill-canary", "--wait=false")
            record["pod"] = pod.strip().splitlines()
            print(pod)
            reached = [line for line in record["pod"] if " reached " in line]
            if reached:
                raise Failed(f"A pod reached this computer: {reached}")
            peers = sorted({p for c in self.canaries for p in c.peers})
            record["canary_peers"] = peers
            loopback = self.canaries[0]
            record["loopback_canary_reached_by_guest_root"] = any(
                " reached " in line and line.split()[0].endswith(f":{loopback.port}")
                for line in record["guest_root"]
            )
            if not any(" reached " in line for line in record["guest_root"]):
                raise Failed("The guest's root reached no canary: the check proves nothing")

    def check_guest_sees_nothing_of_the_laptop(self) -> None:
        with self.step("Nothing of this computer is in the guest") as record:
            mounts = self.guest("findmnt", "-rn", "-o", "TARGET,FSTYPE")
            shared = [
                line
                for line in mounts.splitlines()
                if line.split()[-1] in {"9p", "virtiofs", "drvfs", "fuse.sshfs"}
            ]
            record["shared_mounts"] = shared
            if shared:
                raise Failed(f"The guest mounts this computer's files: {shared}")
            if WINDOWS:
                if self.guest("sh", "-c", "test -e /mnt/c/Windows && echo yes || true").strip():
                    raise Failed("The guest sees C:")
                # WSL registers its binfmt entry for Windows programs whatever wsl.conf
                # says, so the entry proves nothing. What matters is that none runs: the
                # drill reaches C: itself, as root could, and tries one.
                record["binfmt"] = self.guest(
                    "sh", "-c", "ls /proc/sys/fs/binfmt_misc/ | grep -i wsl || true"
                ).split()
                tried = self.guest("sh", "-s", stdin=WINDOWS_PROGRAM.encode(), check=False)
                record["windows_program"] = tried.strip().splitlines()
                if "found" not in record["windows_program"]:
                    raise Failed(f"The drill couldn't reach whoami.exe to try it: {tried}")
                if "ran" in record["windows_program"]:
                    raise Failed(f"A Windows program ran from the guest: {tried}")

    def main(self) -> int:
        try:
            self.drill()
            self.report["passed"] = True
        except BaseException as error:
            self.report["passed"] = False
            self.report["failure"] = str(error)[-3000:]
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                self.diagnose_wsl_memory()
            with contextlib.suppress(BaseException):
                self.iki("status", check=False)
            with contextlib.suppress(BaseException):
                self.uninstall()
        finally:
            for canary in self.canaries:
                canary.close()
            if WINDOWS:
                with contextlib.suppress(BaseException):
                    self.powershell(
                        f"Remove-NetFirewallRule -DisplayName {FIREWALL_RULE}"
                        " -ErrorAction SilentlyContinue"
                    )
            self.report["finished_at"] = now()
            self.save()
            shutil.rmtree(self.home, ignore_errors=True)
        print("\nLaptop drill:", "PASSED" if self.report["passed"] else "FAILED")
        for record in self.steps:
            mark = "ok  " if record.get("passed") else "FAIL"
            print(f"  {mark} {record['step']} ({record['seconds']} s)")
        if not self.report["passed"]:
            print("  ", self.report.get("failure", "")[:800])
        print("Results:", self.results_file)
        return 0 if self.report["passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--mode", choices=["nat", "mirrored"], default="nat")
    parser.add_argument(
        "--disk-gib", type=int, help="the guest's disk, on a Mac (iki-personal's own)"
    )
    parser.add_argument("--memory-gib", type=int, help="the guest's memory, on a Mac")
    args = parser.parse_args()
    return Drill(args).main()


if __name__ == "__main__":
    sys.exit(main())

"""``install.py upgrade`` without root or a cluster: what it refuses before changing anything,
the order it works in, what Iki is told, and how a failed upgrade is rolled back. The VM
drill (scripts/ci/test-installer-vm.sh) upgrades a real installation, and rolls one back.

The installation is a structural-biology lab's server, ``iki.kinase-lab.example.org``,
moving from Iki 0.4.2 to 0.5.0.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import errno
import fcntl
import io
import json
import shutil
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
import yaml
from deploy.installer import backup, install, preflight, upgrade
from fake_sigstore import sign_release

INSTALLER = Path(install.__file__).resolve().parent
CHART = INSTALLER.parent / "helm" / "iki"
PLUGINS = ["iki/dna", "iki/oligo", "iki/plasmid", "iki/samples"]
SOURCE: preflight.Release = {
    "tag": "v0.4.2",
    "chart": "iki-0.4.2.tgz",
    "chart_sha256": "4" * 64,
    "server_image": "ghcr.io/yogesh-dhande/iki-server-first-party@sha256:" + "a" * 64,
    "worker_image": "ghcr.io/yogesh-dhande/iki-worker-first-party@sha256:" + "5" * 64,
    "plugin_lockfile_sha256": "2" * 64,
    "plugins": PLUGINS,
}
CANDIDATE_IMAGE = "ghcr.io/yogesh-dhande/iki-server-first-party@sha256:" + "c" * 64
CANDIDATE_WORKER = "ghcr.io/yogesh-dhande/iki-worker-first-party@sha256:" + "6" * 64
#: The candidate's plugins, each pinned to its own release commit: a lockfile of its own.
CANDIDATE_LOCK = "3" * 64
MARKER = "0193a2b4-7c1d-7e2f-9a3b-4c5d6e7f8091"
POINT: dict[str, Any] = {
    "id": "20261206T221500Z-4be1",
    "taken_at": "2026-12-06T22:15:00Z",
    "restorable_at": "2026-12-06T22:15:04Z",
    "marker": MARKER,
    "marker_at": "2026-12-06T22:15:01.204+00:00",
    "database": {"snapshot": "5d0a6c0e", "bytes": 41_000_000, "major": "17"},
}
EVIDENCE = {"marker": MARKER, "signature": "e" * 64}
OWNER_URI = "postgresql://iki_owner:s3cret@pg.kinase-lab.example.org:5432/iki_kinase"
APP_URI = "postgresql://iki_runtime:s3cret@pg.kinase-lab.example.org:5432/iki_kinase"
OPERATOR = "priya"


def private(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o600)
    return path


def candidate_package(tmp_path: Path, tag: str = "v0.5.0", **manifest: Any) -> Path:
    """The next release's extracted installer package."""
    directory = tmp_path / f"iki-installer-{tag}"
    directory.mkdir(parents=True, exist_ok=True)
    chart = directory / f"iki-{tag[1:]}.tgz"
    chart.write_bytes(b"the packaged chart " + tag.encode())
    image = SOURCE["server_image"] if tag == SOURCE["tag"] else CANDIDATE_IMAGE
    worker = SOURCE["worker_image"] if tag == SOURCE["tag"] else CANDIDATE_WORKER
    lock = SOURCE["plugin_lockfile_sha256"] if tag == SOURCE["tag"] else CANDIDATE_LOCK
    release = {
        "tag": tag,
        "chart": chart.name,
        "chart_sha256": install.sha256_file(chart),
        "server_image": image,
        "worker_image": worker,
        "plugin_lockfile_sha256": lock,
        "plugins": PLUGINS,
    }
    (directory / "release.json").write_text(json.dumps(release))
    for name in ("dependencies.json", "install.py", "preflight.py", "systemd.py", "apt-lock.sh",
                 "backup.py", "backup_pod.py", "upgrade.py", "change_settings.py"):  # fmt: skip
        (directory / name).write_bytes((INSTALLER / name).read_bytes())
    found = {
        "tag": tag,
        "version": tag[1:],
        "commit": "5" * 40,
        "migration_anchor": {"server_image_digest": "sha256:" + "b" * 64},
        "first_party": {
            "server_image_digest": image.rsplit("@", 1)[1],
            "worker_image_digest": worker.rsplit("@", 1)[1],
            "plugin_lockfile_sha256": lock,
            "plugins": PLUGINS,
        },
        "lts_lines": ["0.4"],
    } | manifest
    (directory / "iki-release-manifest.json").write_text(json.dumps(found))
    sign_release(directory / "iki-release-manifest.json")
    return directory


def installation(tmp_path: Path, *extra: str, backups: bool = True) -> install.Paths:
    """A completed installation of 0.4.2, with backups to the lab's NAS share."""
    (tmp_path / "invite").mkdir(exist_ok=True, mode=0o700)
    bootstrap = private(tmp_path / "bootstrap.json", json.dumps({"profile": "personal"}))
    objects = ["--object-store", "bundled", "--object-hostname", "files.kinase-lab.example.org"]
    if "--object-store" in extra:
        objects = []
    args = install.parse_args(
        ["install", "--hostname", "iki.kinase-lab.example.org", "--address", "192.0.2.10",
         "--data-dir", "/var/lib/iki", "--access", "personal", "--database", "bundled",
         *objects, "--tls", "acme", "--bootstrap-config", str(bootstrap),
         "--invitation-out", str(tmp_path / "invite" / "code"), *extra]
    )  # fmt: skip
    settings = install.Settings.from_args(args)
    dependencies = json.loads((INSTALLER / "dependencies.json").read_bytes())
    plan = preflight.build_plan(args, SOURCE, dependencies, "amd64")
    state = install.State(
        "2f9e6c1a-iki", "2026-11-02T09:00:00Z", "f", asdict(settings), plan,
        completed_at="2026-11-02T09:31:00Z", dependencies=dependencies,
        backup={"configuration": {"target": {"kind": "share"}}, "package": {}} if backups else None,
    )  # fmt: skip
    paths = install.Paths(tmp_path / "root")
    paths.data(settings).mkdir(parents=True, exist_ok=True)
    state.save(paths.state)
    # The proof of the release it runs, as the install kept it.
    proof = preflight.read_release_proof(candidate_package(tmp_path / "installed", SOURCE["tag"]))
    assert proof is not None
    install.keep_release_proof(paths, SOURCE["tag"], proof)
    return paths


Reply = Any


def matches(words: tuple[str, ...], command: tuple[str, ...], stdin: bytes | None) -> bool:
    """Each word is an argument, a program's name, or part of a selector, code or SQL the
    command carries; ``stdin:`` words are found in what it reads on stdin."""
    text = (stdin or b"").decode(errors="replace")

    def found(word: str) -> bool:
        if word.startswith("stdin:"):
            return word.removeprefix("stdin:") in text
        return any(
            part == word
            or part.endswith(f"/{word}")
            or ((" " in part or "=" in part) and word in part)
            for part in command
        )

    return all(found(word) for word in words)


class Host:
    """The machine's commands, answered by rules: (words in the command, reply)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.stdin: list[bytes | None] = []
        self.rules: list[tuple[tuple[str, ...], Any]] = []
        self.pause_warnings = b""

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
        del timeout, env
        self.calls.append(command)
        self.stdin.append(stdin)
        for words, reply in self.rules:
            if matches(words, command, stdin):
                found = reply(command, stdin) if callable(reply) else reply
                code, out = found if isinstance(found, tuple) else (0, found)
                out = out if isinstance(out, bytes) else str(out).encode()
                if code and check:
                    raise install.InstallError(f"{Path(command[0]).name} failed: {out.decode()}")
                return subprocess.CompletedProcess(command, code, out, b"")
        if "read_only_mode" in command and "enable" in command:
            return subprocess.CompletedProcess(command, 0, b"", self.pause_warnings)
        if "get" in command:  # kubectl get of something that isn't there
            return subprocess.CompletedProcess(command, 1, b"", b"NotFound")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def ran(self, *words: str) -> list[tuple[str, ...]]:
        return [c for c, s in zip(self.calls, self.stdin, strict=True) if matches(words, c, s)]

    def index(self, *words: str) -> int:
        return next(
            i
            for i, (c, s) in enumerate(zip(self.calls, self.stdin, strict=True))
            if matches(words, c, s)
        )


class Points:
    """The backups, as the upgrade uses them: points and restore tests that pass."""

    def __init__(self) -> None:
        self.taken: list[str] = []
        #: Whether each point was an upgrade's, which retention keeps.
        self.kept: list[bool] = []
        self.tested = 0
        self.test_result = "passed"
        #: The database clients each step asked for: its major and rollback target.
        self.clients: list[dict[str, str | None]] = []
        self.last_run = {"result": "ok", "point": {"id": POINT["id"]}}

    def run_backup(self, *, upgrade: bool = False) -> dict[str, Any]:
        self.kept.append(upgrade)
        self.taken.append(POINT["id"])
        return dict(POINT)

    def restore_test(self) -> dict[str, Any]:
        self.tested += 1
        if self.test_result != "passed":
            return {"result": "failed", "stage": "files", "message": "3 file versions are missing."}
        return {"result": "passed", "point": {"id": POINT["id"]}, "evidence": EVIDENCE}

    def key_versions(self) -> dict[str, str]:
        return {"iki-secret-key": "sha256:" + "1" * 64}

    def wait_for_iki(self) -> None:
        pass

    def database_pod(self) -> str:
        return "iki-db-1"

    #: The machine's commands, which the database's run through.
    run: Any = None
    external = False

    @contextlib.contextmanager
    def database(self, **chosen: str | None) -> Iterator[backup.Database]:
        self.clients.append(chosen)
        yield backup.Database(self, "iki-db-1", "postgres", external=self.external)  # type: ignore[arg-type]

    def database_uris(self) -> dict[str, install.DatabaseURI]:
        return {
            what: install.database_uri(uri, what)
            for what, uri in (("migrator", OWNER_URI), ("app", APP_URI))
        }

    configuration = object()

    def restic_command(self, configuration: object, *args: str) -> list[str]:
        return ["restic", *args]

    def restic_env(self, configuration: object) -> dict[str, str]:
        return {"RESTIC_PASSWORD_FILE": "/etc/iki/backup/key"}

    def kubectl_command(self, *args: str) -> list[str]:
        return ["kubectl", *args]


class Machine:
    """An installed Iki 0.4.2 that answers the upgrade like the real one, with its record
    of what Iki was told."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.paths = installation(tmp_path)
        self.package = candidate_package(tmp_path)
        self.host = Host()
        self.points = Points()
        self.piped: list[tuple[list[str], list[str]]] = []
        self.told: list[dict[str, Any]] = []
        self.verdict: dict[str, Any] = {
            "schema_version": 1,
            "verdict": "approved",
            "approval": "f" * 64,
            "version_path": {"status": "direct", "intermediates": [], "lts_lines": ["0.4"]},
            "migration_plan": [{"migration": "iki_core.0412_assay_plate_layout"}],
        }
        self.events: list[dict[str, Any]] = [
            {"id": "0193a2c0-1111-7e2f-9a3b-4c5d6e7f8091", "action": "deployment.migration_started",
             "occurred_at": "2026-12-06T22:31:00+00:00", "actor_label": "", "data": {}},
        ]  # fmt: skip
        self.readiness: list[str] = []
        self.points.run = self.host
        original = upgrade.Upgrade.backups

        def backups(subject: upgrade.Upgrade, *, installed: bool = True) -> Any:
            if installed:
                return self.points
            # Use the actual timer package, including the release's tool pins.
            manager = original(subject, installed=False)
            monkeypatch.setattr(manager, "run_backup", self.points.run_backup)
            return manager

        monkeypatch.setattr(upgrade.Upgrade, "backups", backups)
        monkeypatch.setattr(upgrade.Upgrade, "installer", lambda subject, *_: self.installer())
        monkeypatch.setenv("SUDO_USER", OPERATOR)
        monkeypatch.delenv("IKI_INSTALLER_DRILL_FAULT", raising=False)
        # A 16 GiB server, whose database the installer sized when it installed Iki.
        monkeypatch.setattr(preflight, "memory_total", lambda: 16 * preflight.GIB)
        self.memory = install.database_settings(install.machine_database_memory())
        self.sized: list[dict[str, Any]] = []
        self.answer()

    def installer(self) -> Any:
        machine = self

        class Steps:
            def check_readiness(self) -> None:
                machine.readiness.append(machine.running)

            def preflight_role_secrets(self) -> None:
                pass

            def read_only_preflight_role(self) -> None:
                pass

            def configure_database(self, memory: dict[str, Any]) -> None:
                machine.sized.append(memory)
                machine.memory = memory

        return Steps()

    running = SOURCE["server_image"]

    @property
    def web_pods(self) -> dict[str, Any]:
        container = {"name": "web", "image": self.running}
        return {"items": [{"metadata": {}, "spec": {"containers": [container]}}]}

    def answer(self) -> None:
        host = self.host
        host.on("helm", "status")(
            lambda *_: json.dumps({"info": {"status": "deployed"}, "version": 3})
        )
        host.on("helm", "get", "values")(lambda *_: json.dumps(self.values))
        host.on("get", "cluster.postgresql.cnpg.io")(lambda *_: json.dumps({"spec": {
            "imageName": "postgres", "storage": {"size": "100Gi"},
            "managed": {"roles": [{"name": install.PREFLIGHT_ROLE}]},
            "resources": self.memory["resources"],
            "postgresql": {
                "parameters": {**CNPG_DEFAULTS, **self.memory["parameters"]}}}}))  # fmt: skip
        host.on("get", "pods", "component=web")(lambda *_: json.dumps(self.web_pods))
        host.on("shell", "IKI_BUILD_REVISION")(json.dumps({
            "version": "0.4.2", "revision": "4" * 40, "lock": "2" * 64,
            "image": SOURCE["server_image"]}))  # fmt: skip
        host.on("shell", "read_only.reason")(json.dumps({"read_only": None}))
        host.on("psql", "pg_database_size")("41000000\n")
        host.on("helm", "template")(self.render)
        host.on("exec", "iki_server.database_check")("ok")
        host.on("create", "--dry-run=client")(
            lambda _, stdin: json.dumps(next(d for d in yaml.safe_load_all(stdin) if d))
        )
        host.on("create", "-o", "name")("networkpolicy/iki-db-check-egress")
        host.on("deployment_preflight")(lambda *_: json.dumps(self.verdict))
        host.on("record_upgrade")(self.tell)
        host.on("helm", "upgrade")(self.helm_upgrade)
        host.on("stdin:iki_audit_event")(lambda *_: json.dumps(self.events))
        host.on("datname", "pg_database")("postgres\niki\ntemplate0\ntemplate1\n")
        host.on("check_restore")(json.dumps({"ok": True, "data_until": POINT["restorable_at"],
                                             "checks": []}))  # fmt: skip
        host.on("helm", "rollback")(self.helm_rollback)

    @property
    def values(self) -> dict[str, Any]:
        settings = install.Settings(**install.State.load(self.paths.state).settings)  # type: ignore[union-attr]
        state = self.state()
        return install.iki_values(settings, SOURCE, False, self.points.key_versions(),
                                  install.database_ports(state), state.secret_name)  # fmt: skip

    def render(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        """The production chart, rendered from these values."""
        values = command[command.index("--values") + 1]
        helm = shutil.which("helm")
        assert helm, "helm is required for chart tests"
        return subprocess.run(  # noqa: S603 - fixed argv
            [helm, "template", command[command.index("template") + 1], str(CHART),
             "-n", "iki", "-f", values,
             "--show-only", command[command.index("--show-only") + 1]],
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout  # fmt: skip

    def tell(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        self.told.append(json.loads(stdin or b""))
        return "Recorded the upgrade."

    def helm_upgrade(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        self.running = CANDIDATE_IMAGE
        self.upgrade_values = json.loads(Path(command[command.index("--values") + 1]).read_bytes())
        return "Release iki upgraded."

    def helm_rollback(self, command: tuple[str, ...], stdin: bytes | None) -> str:
        self.running = SOURCE["server_image"]
        return "Rollback was a success."

    def pipe(self, producer: list[str], consumer: list[str], **_: Any) -> bytes:
        self.piped.append((list(producer), list(consumer)))
        return b""

    def subject(self, out: io.StringIO | None = None, **options: Any) -> upgrade.Upgrade:
        return upgrade.Upgrade(
            argparse.Namespace(ca_file=None, **options),
            package=self.package,
            paths=self.paths,
            runner=self.host,
            piper=self.pipe,
            out=out or io.StringIO(),
        )

    def state(self) -> install.State:
        found = install.State.load(self.paths.state)
        assert found is not None
        return found


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    return Machine(tmp_path, monkeypatch)


# --- Versions ---------------------------------------------------------------------------------


def test_releases_are_ordered_as_semantic_versions() -> None:
    ordered = ["v0.4.2", "v0.5.0-rc.1", "v0.5.0-rc.2", "v0.5.0-rc.10", "v0.5.0", "v0.5.1"]
    assert sorted(ordered, key=upgrade.precedence) == ordered
    assert upgrade.precedence("v0.0.0-dryrun.1") < upgrade.precedence("v0.0.0-dryrun.2")
    with pytest.raises(upgrade.RefusedError, match="isn't a release version"):
        upgrade.precedence("latest")


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("v1.36.6+k3s1", "v1.36.6+k3s1", None),
        ("v1.36.6+k3s1", "v1.36.7+k3s1", None),
        ("v1.36.6+k3s1", "v1.37.1+k3s1", None),
        ("v1.36.6+k3s1", "v1.38.0+k3s1", "Upgrade through a release that pins k3s 1.37 first"),
        ("v1.36.6+k3s1", "v1.36.5+k3s1", "k3s never moves back"),
        ("v1.36.6+k3s2", "v1.36.6+k3s1", "k3s never moves back"),
    ],
)
def test_k3s_moves_forward_one_minor_at_a_time(
    before: str, after: str, message: str | None
) -> None:
    if message is None:
        upgrade.k3s_step(before, after)
    else:
        with pytest.raises(upgrade.RefusedError, match=message):
            upgrade.k3s_step(before, after)


def test_only_what_the_release_pins_anew_is_upgraded(tmp_path: Path) -> None:
    pins = json.loads((INSTALLER / "dependencies.json").read_bytes())
    paths = installation(tmp_path)
    settings = install.Settings(**install.State.load(paths.state).settings)  # type: ignore[union-attr]
    assert upgrade.changes(pins, pins, settings, backups=True) == []
    newer = json.loads(json.dumps(pins))
    newer["k3s"]["version"] = "v1.36.7+k3s1"
    newer["restic"]["version"] = "0.99.0"
    newer["cert_manager"]["version"] = "v9.9.9"
    found = upgrade.changes(pins, newer, settings, backups=True)
    # k3s first; cert-manager because this machine gets certificates from ACME.
    assert [c.key for c in found] == ["k3s", "cert_manager", "restic"]
    assert found[0].as_json() == {
        "component": "k3s", "before": pins["k3s"]["version"], "after": "v1.36.7+k3s1"
    }  # fmt: skip
    assert [c.key for c in upgrade.changes(pins, newer, settings, backups=False)] == [
        "k3s", "cert_manager"
    ]  # fmt: skip
    major = json.loads(json.dumps(pins))
    major["cloudnative_pg"]["postgresql_version"] = "99.1"
    with pytest.raises(upgrade.RefusedError, match="new major version"):
        upgrade.changes(pins, major, settings, backups=True)


# --- Refused before anything changes ----------------------------------------------------------


def refused(machine: Machine, message: str) -> None:
    with pytest.raises(upgrade.RefusedError, match=message):
        machine.subject().run_command()
    assert not machine.host.ran("read_only_mode") and not machine.host.ran("helm", "upgrade")
    assert not machine.points.taken and machine.state().upgrade is None


def test_a_package_whose_chart_or_manifest_doesnt_match_its_release_is_refused(
    machine: Machine,
) -> None:
    chart = machine.package / "iki-0.5.0.tgz"
    chart.write_bytes(b"a chart someone changed")
    refused(machine, "chart doesn't match its release")
    machine.package = candidate_package(chart.parent.parent, "v0.5.0", commit="6" * 40)
    manifest = json.loads((machine.package / "iki-release-manifest.json").read_bytes())
    manifest["first_party"]["server_image_digest"] = "sha256:" + "d" * 64
    (machine.package / "iki-release-manifest.json").write_text(json.dumps(manifest))
    refused(machine, "release manifest doesn't match")
    # Nor may the plugin lock it names differ from the one the package's release gives.
    manifest = json.loads((machine.package / "iki-release-manifest.json").read_bytes())
    manifest["first_party"]["server_image_digest"] = CANDIDATE_IMAGE.rsplit("@", 1)[1]
    manifest["first_party"]["plugin_lockfile_sha256"] = "9" * 64
    (machine.package / "iki-release-manifest.json").write_text(json.dumps(manifest))
    refused(machine, "release manifest doesn't match")
    # Nor its worker image (ADR 0402).
    manifest["first_party"]["plugin_lockfile_sha256"] = CANDIDATE_LOCK
    manifest["first_party"]["worker_image_digest"] = "sha256:" + "d" * 64
    (machine.package / "iki-release-manifest.json").write_text(json.dumps(manifest))
    refused(machine, "release manifest doesn't match")


@pytest.mark.parametrize("bundle", ["missing", "another manifest's"])
def test_a_package_without_the_bundle_that_signs_its_manifest_is_refused(
    machine: Machine, bundle: str
) -> None:
    proof = machine.package / preflight.RELEASE_PROOF
    if bundle == "missing":
        proof.unlink()
    else:
        other = candidate_package(
            machine.package.parent.parent / "other", "v0.5.0", commit="6" * 40
        )
        proof.write_bytes((other / preflight.RELEASE_PROOF).read_bytes())
    refused(machine, "without the Sigstore bundle that signs it")
    assert not machine.paths.release_proof("v0.5.0").exists()


@pytest.mark.parametrize("lines", [None, "0.4", [4], ["v0.4"]])
def test_a_manifest_that_doesnt_list_the_lts_lines_is_refused(
    machine: Machine, lines: object
) -> None:
    manifest = json.loads((machine.package / "iki-release-manifest.json").read_bytes())
    if lines is None:
        del manifest["lts_lines"]
    else:
        manifest["lts_lines"] = lines
    (machine.package / "iki-release-manifest.json").write_text(json.dumps(manifest))
    refused(machine, "release manifest doesn't list Iki's LTS lines")


@pytest.mark.parametrize("lines", [[], ["0.4", "0.5"], None])
def test_a_build_whose_lts_lines_arent_its_manifests_is_refused(
    machine: Machine, lines: list[str] | None
) -> None:
    """The hop rests on the build's LTS lines, so they must be the signed manifest's."""
    machine.verdict["version_path"]["lts_lines"] = lines
    with pytest.raises(upgrade.RefusedError, match="build and its release manifest list different"):
        machine.subject().run_command()
    assert not machine.host.ran("read_only_mode") and not machine.points.taken
    assert machine.state().upgrade is None and machine.state().upgrades[-1]["result"] == "stopped"


def test_a_release_of_an_lts_line_upgrades_to_the_next_line_in_one_step(
    machine: Machine,
) -> None:
    """The installer follows the candidate build's path once its LTS lines are the
    manifest's: here 0.4.2's line to the next, 0.5."""
    machine.package = candidate_package(machine.package.parent, "v0.5.0", lts_lines=["0.4", "0.5"])
    machine.verdict["version_path"]["lts_lines"] = ["0.4", "0.5"]
    assert machine.subject().run_command() == 0
    assert machine.host.ran("helm", "upgrade")


def test_another_publishers_build_is_refused(machine: Machine) -> None:
    release = json.loads((machine.package / "release.json").read_bytes())
    release["server_image"] = "registry.example.org/another-lab/iki-server@sha256:" + "c" * 64
    (machine.package / "release.json").write_text(json.dumps(release))
    manifest = json.loads((machine.package / "iki-release-manifest.json").read_bytes())
    (machine.package / "iki-release-manifest.json").write_text(json.dumps(manifest))
    refused(machine, "stays with the publisher it was installed from")


def test_the_installed_release_is_already_current_and_an_earlier_one_is_refused(
    machine: Machine, tmp_path: Path
) -> None:
    machine.package = candidate_package(tmp_path, "v0.4.2")
    out = io.StringIO()
    assert machine.subject(out).run_command() == 0
    assert "Iki v0.4.2 is already installed" in out.getvalue() and not machine.host.calls
    release = json.loads((candidate_package(tmp_path, "v0.4.1") / "release.json").read_bytes())
    assert release["server_image"] == CANDIDATE_IMAGE
    machine.package = tmp_path / "iki-installer-v0.4.1"
    refused(machine, "Iki never moves back to an earlier release: to return to one, restore")


def test_missing_backups_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machine = Machine(tmp_path, monkeypatch)
    state = machine.state()
    state.backup = None
    state.save(machine.paths.state)
    refused(machine, "Backups aren't configured, so the upgrade has no recovery point")


# --- An external PostgreSQL -------------------------------------------------------------------

PREFLIGHT_URI = "postgresql://iki_check:s3cret@pg.kinase-lab.example.org:5432/iki_kinase"
TARGET: dict[str, Any] = {"rollback_database": "iki_rollback", "database_free_gib": 120}


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


#: What ``install.py change-settings`` leaves behind: its Secrets, and a new network and port.
CHANGED = {
    name: f"{name}-20261214t081500z-41c0de"
    for name in ("iki-db-runtime", "iki-db-migrator", install.PREFLIGHT_SECRET, "iki-db-ca")
}
settings_changed = pytest.mark.parametrize(
    "names", [pytest.param({}, id="installed"), pytest.param(CHANGED, id="changed")]
)


def external_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: dict[str, str] | None = None
) -> Machine:
    """The same lab's Iki on the institute's PostgreSQL, whose operator made an empty
    iki_rollback beside Iki's iki_kinase."""
    machine = Machine(tmp_path, monkeypatch)
    state = machine.state()
    state.settings["database"] = "external"
    if names:
        state.secret_names = dict(names)
        state.settings["database_networks"] = ["192.0.2.48/28"]
        state.steps["database"] = {"ports": [6543]}
    state.save(machine.paths.state)
    machine.points.external = True
    monkeypatch.setattr(upgrade.Upgrade, "dns_listener", lambda _: "10.42.0.2")
    host = machine.host
    host.on("get", "secret", state.secret_name(install.PREFLIGHT_SECRET))(
        json.dumps({"data": {"uri": b64(PREFLIGHT_URI)}})
    )
    host.on("stdin:pg_get_userbyid")("t\n0\n")
    host.on("stdin:relname = 'iki_audit_event'")("0\n")
    return machine


def external_refused(machine: Machine, message: str, **options: Any) -> None:
    with pytest.raises(upgrade.RefusedError, match=message):
        machine.subject(**options).run_command()
    assert not machine.host.ran("read_only_mode") and not machine.host.ran("helm", "upgrade")
    assert not machine.points.taken and machine.state().upgrade is None


def test_an_external_database_needs_an_empty_rollback_database_and_its_free_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = external_machine(tmp_path, monkeypatch)
    for options in ({}, {"rollback_database": "iki_rollback"}, {"database_free_gib": 120}):
        external_refused(machine, "CREATE DATABASE iki_rollback OWNER iki_owner", **options)
    external_refused(machine, "other than Iki's iki_kinase",
                     **TARGET | {"rollback_database": "iki_kinase"})  # fmt: skip
    external_refused(machine, "other than Iki's", **TARGET | {"rollback_database": "Iki-Back"})
    machine.host.on("stdin:pg_get_userbyid")("t\n12\n")
    external_refused(machine, "must be empty and owned by iki_owner", **TARGET)
    machine.host.on("stdin:pg_get_userbyid")("f\n0\n")
    external_refused(machine, "must be empty and owned by iki_owner", **TARGET)
    machine.host.on("stdin:pg_get_userbyid")((2, 'database "iki_rollback" does not exist'))
    external_refused(machine, "The rollback database iki_rollback can.t be used", **TARGET)
    # The check reached the operator's database as Iki's schema owner, and let Iki's app
    # role connect to it.
    check = machine.host.ran("stdin:pg_get_userbyid")[0]
    assert 'exec "$@" --dbname="$IKI_DB_TARGET"' in check
    assert {"target=iki_rollback", "app=iki_runtime"} <= set(check)
    assert {"target": "iki_rollback"} in machine.points.clients


def test_a_bundled_database_takes_no_external_options(machine: Machine) -> None:
    for name, value in TARGET.items():
        external_refused(machine, "are for an external PostgreSQL", **{name: value})


def test_preflight_shows_when_release_word_indexes_can_block(machine: Machine) -> None:
    step = {
        "action": "replace",
        "table": "iki__requests_request",
        "column": "instructions",
        "name": "instructio_fts_123",
        "lock": "blocks_reads_and_writes",
        "lock_timeout_ms": 5_000,
        "statement_timeout_ms": 60_000,
    }
    machine.verdict["physical_plan"] = [step]
    machine.verdict["warnings"] = [
        {"code": "word_index_build_timeout", "message": "Large word indexes can time out."}
    ]
    out = io.StringIO()
    assert machine.subject(out).run_command() == 0
    assert (
        "Replace word index instructio_fts_123 on iki__requests_request.instructions "
        "(can block reads and writes, up to 5 s waiting for a lock and 60 s per statement)."
    ) in out.getvalue()
    (report,) = machine.paths.state_dir.glob("upgrades/*/preflight.json")
    assert json.loads(report.read_text())["physical_plan"] == [step]
    assert "Warning: Large word indexes can time out." in out.getvalue()


@settings_changed
def test_an_external_upgrade_checks_with_the_operators_read_only_role_and_free_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: dict[str, str]
) -> None:
    machine = external_machine(tmp_path, monkeypatch, names)
    assert machine.subject(**TARGET).run_command() == 0
    request = json.loads(machine.host.stdin[machine.host.index("deployment_preflight")] or b"")
    assert request["capacity"]["available_bytes"] == 120 * preflight.GIB
    assert request["capacity"]["extra_required_bytes"] == 41_000_000
    assert "120 GiB free on the database server, as" in request["capacity"]["evidence"]
    # The installer makes no role on the institute's server: the operator's is used.
    assert not machine.host.ran("ALTER ROLE") and not machine.host.ran("cluster.postgresql.cnpg.io")
    record = machine.state().upgrades[-1]
    assert record["result"] == "upgraded"
    assert not machine.host.ran("apply", "iki-db-runtime")
    # The new release and its check get the settings as they were changed last.
    values = json.dumps(machine.upgrade_values)
    for name, current in names.items():
        if name == install.PREFLIGHT_SECRET:
            continue  # Only the upgrade's check connects as this role.
        assert f'"{current}"' in values and f'"{name}"' not in values
    if names:
        reader = names[install.PREFLIGHT_SECRET]
        assert machine.host.ran("create", f'stdin:"secretKeyRef": {{"name": "{reader}"')
        assert "192.0.2.48/28" in values and "6543" in values


@settings_changed
def test_a_failed_external_upgrade_restores_into_the_operators_database_and_moves_iki_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: dict[str, str]
) -> None:
    machine = external_machine(tmp_path, monkeypatch, names)
    machine.host.on("helm", "upgrade")((1, "pre-upgrade hooks failed: job iki-migrate failed"))
    out = io.StringIO()
    with pytest.raises(upgrade.RolledBackError) as rolled:
        machine.subject(out, **TARGET).run_command()
    host = machine.host
    [(producer, consumer)] = machine.piped
    assert producer[:3] == ["restic", "dump", "5d0a6c0e"]
    assert consumer[-5:] == ['exec "$@" --dbname="$IKI_DB_TARGET"', "sh", "pg_restore",
                             "--exit-on-error", "--single-transaction"]  # fmt: skip
    moved = {
        found["metadata"]["name"]: base64.b64decode(found["data"]["uri"]).decode()
        for found in (
            json.loads(stdin or b"")
            for command, stdin in zip(host.calls, host.stdin, strict=True)
            if "apply" in command
        )
    }
    assert moved == {
        names.get("iki-db-runtime", "iki-db-runtime"): APP_URI.replace(
            "/iki_kinase", "/iki_rollback"
        ),
        names.get("iki-db-migrator", "iki-db-migrator"): OWNER_URI.replace(
            "/iki_kinase", "/iki_rollback"
        ),
        names.get(install.PREFLIGHT_SECRET, install.PREFLIGHT_SECRET): PREFLIGHT_URI.replace(
            "/iki_kinase", "/iki_rollback"
        ),
    }
    order = [
        host.index("scale", "--replicas=0"),
        host.index("stdin:iki_audit_event"),
        host.index("apply"),
        host.index(upgrade.EXPIRE_RESTORED_LEASES),
        host.index("helm", "rollback"),
        host.index("check_restore"),
    ]
    assert order == sorted(order)
    # Nothing on the institute's server is renamed or dropped: the failed database stays.
    assert not host.ran("RENAME") and not host.ran("DROP DATABASE")
    message = str(rolled.value)
    assert "Iki now uses the database iki_rollback. iki_kinase is as the attempt left it" in message
    receipt = json.loads(Path(machine.state().upgrades[-1]["receipt"]["path"]).read_bytes())
    assert receipt["upgrade"]["rollback"] == {
        "database": "restored", "into": "iki_rollback", "failed": "iki_kinase"
    }  # fmt: skip
    # Iki was down by then: the point's major chose the clients, the restore's too.
    assert {"major": "17", "target": None} in machine.points.clients
    assert {"major": "17", "target": "iki_rollback"} in machine.points.clients
    # The point's restore test names iki_kinase, so it isn't told to iki_rollback: that
    # database gets a point of its own, once Iki is open again, for the restore tests.
    assert host.ran("record_backup") and not host.ran("record_restore_test")
    assert machine.points.kept == [True, False]
    assert "Taking the first recovery point of iki_rollback" in out.getvalue()


def test_a_rollback_interrupted_after_its_restore_committed_doesnt_restore_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = external_machine(tmp_path, monkeypatch)
    machine.host.on("stdin:relname = 'iki_audit_event'")("1\n")
    machine.host.on("stdin:recovery.point_prepared")("1\n")
    machine.host.on("helm", "upgrade")((1, "pre-upgrade hooks failed"))
    with pytest.raises(upgrade.RolledBackError):
        machine.subject(**TARGET).run_command()
    assert not machine.piped
    assert len([c for c in machine.host.calls if "apply" in c]) == 3


def test_an_unfinished_change_of_settings_comes_before_an_upgrade(machine: Machine) -> None:
    state = machine.state()
    state.change = {"id": "20261214t081500z-41c0de", "phase": "switching"}
    state.save(machine.paths.state)
    refused(machine, "A change of settings didn't finish. Run install.py change-settings from "
                     "Iki v0.4.2's package")  # fmt: skip


def test_a_release_changed_outside_the_installer_is_refused(machine: Machine) -> None:
    changed = machine.values | {"web": {"replicas": 3}}
    machine.host.on("helm", "get", "values")(json.dumps(changed))
    refused(machine, "changed outside the installer")
    machine.host.on("helm", "status")(json.dumps({"info": {"status": "pending-upgrade"}}))
    refused(machine, "pending-upgrade, not deployed")


def test_a_skip_of_more_than_one_hop_is_refused_naming_the_release_to_take_first(
    machine: Machine,
) -> None:
    machine.verdict = {
        "schema_version": 1,
        "verdict": "intermediates_required",
        "version_path": {"intermediates": ["0.4.5", "0.4.9"], "lts_lines": ["0.4"]},
        "reasons": [{"code": "intermediates", "message": "Preflight and apply 0.4.5 first."}],
    }
    with pytest.raises(upgrade.RefusedError) as stopped:
        machine.subject().run_command()
    assert str(stopped.value) == (
        "Iki v0.5.0 can't be installed over v0.4.2 in one step. Upgrade to Iki 0.4.5 or a "
        "later 0.4 release first, with that release's installer, then to v0.5.0. "
        "Nothing was changed."
    )
    assert not machine.host.ran("read_only_mode") and not machine.points.taken
    # The refusal is on Iki's audit log, and nothing waits to be finished.
    [told] = machine.told
    assert told["result"] == "stopped" and told["stage"] == "preflight" and "point" not in told
    assert machine.state().upgrade is None and machine.state().upgrades[-1]["result"] == "stopped"


def test_the_preflight_runs_the_candidate_build_read_only_against_the_live_database(
    machine: Machine,
) -> None:
    reasons = [{"message": "The source build's revision is unknown."}]
    machine.verdict = {"schema_version": 1, "verdict": "incomplete", "reasons": reasons}
    with pytest.raises(upgrade.RefusedError, match="couldn't finish: The source build's revision"):
        machine.subject().run_command()
    [created] = [s for c, s in zip(machine.host.calls, machine.host.stdin, strict=True)
                 if "create" in c and s and b'"Pod"' in s]  # fmt: skip
    pod = json.loads(created)
    [container] = pod["spec"]["containers"]
    assert container["image"] == CANDIDATE_IMAGE and container["command"] == ["sleep"]
    assert "initContainers" not in pod["spec"]
    env = {e["name"]: e for e in container["env"]}
    assert env["IKI_DATABASE_URL"]["valueFrom"]["secretKeyRef"]["name"] == "iki-db-preflight"
    assert "IKI_APP_DATABASE_URL" not in env
    assert env["IKI_DEPLOYMENT_IMAGE"]["value"] == CANDIDATE_IMAGE
    [ran] = machine.host.ran("deployment_preflight")
    request = json.loads(machine.host.stdin[machine.host.calls.index(ran)] or b"")
    assert request["source"] == {
        "version": "0.4.2", "image_digest": "sha256:" + "a" * 64, "build_revision": "4" * 40,
        "plugin_lockfile_sha256": "2" * 64,
    }  # fmt: skip
    assert request["candidate_image_digest"] == "sha256:" + "c" * 64
    # The candidate image's plugin lock, as its signed manifest gives it (ADR 0400).
    assert request["candidate_plugin_lockfile_sha256"] == CANDIDATE_LOCK
    assert request["capacity"]["extra_required_bytes"] == 41_000_000
    assert machine.host.ran("delete", "pod", upgrade.PREFLIGHT_POD)


def test_the_preflight_role_reads_and_never_writes() -> None:
    memory = install.database_settings(preflight.RESTORE_DATABASE_MEMORY)
    cluster = install.database_cluster("postgres", "100Gi", memory, preflight_role=True)
    [_, role] = cluster["spec"]["managed"]["roles"]
    assert role["name"] == "iki_preflight" and role["inRoles"] == ["pg_read_all_data"]
    assert role["passwordSecret"] == {"name": "iki-db-preflight-role"}
    roles = install.database_cluster("postgres", "100Gi", memory)["spec"]["managed"]["roles"]
    assert len(roles) == 1


# --- An upgrade --------------------------------------------------------------------------------


def _timer(machine: Machine, package: Path) -> None:
    timer = backup.Backups(package=machine.paths.state_dir / "installer", paths=machine.paths)
    timer.verify_package()
    assert timer.state.backup is not None
    assert timer.state.backup["package"] == {
        name: install.sha256_file(package / name) for name in backup.PACKAGE_FILES
    }
    assert timer.dependencies == json.loads((INSTALLER / "dependencies.json").read_bytes())


@pytest.mark.parametrize("cut", [*backup.PACKAGE_FILES, "record hashes"])
def test_timer_package_resumes_at_each_write(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    previous = candidate_package(tmp_path, SOURCE["tag"])
    old = backup.Backups(package=previous, paths=machine.paths)
    hashes = old.install_package()
    assert old.state.backup is not None
    old.state.backup["package"] = hashes
    old.state.save(machine.paths.state)
    write = install.write_private

    def interrupt(path: Path, payload: bytes, mode: int = 0o600) -> None:
        if path.parent.parent == old.copy.parent and path.name == cut:
            _timer(machine, previous)
            raise OSError(errno.ENOSPC, "Volume full")
        if (
            cut == "record hashes"
            and path == machine.paths.state
            and json.loads(payload)["backup"]["package"] != hashes
        ):
            raise OSError(errno.ENOSPC, "Volume full")
        write(path, payload, mode)

    with monkeypatch.context() as patch:
        patch.setattr(install, "write_private", interrupt)
        with pytest.raises(install.InstallError, match=r"timers .*Volume full"):
            machine.subject().run_command()
    stopped = machine.state()
    assert stopped.upgrade and stopped.upgrade["phase"] == "finishing"
    assert not stopped.upgrades and not machine.told
    if cut == "record hashes":
        # The swap completed, but the record still names the previous package.
        for name in backup.PACKAGE_FILES:
            assert (old.copy / name).read_bytes() == (machine.package / name).read_bytes()
    else:
        _timer(machine, previous)

    assert machine.subject().run_command() == 0
    _timer(machine, machine.package)
    assert len(machine.host.ran("helm", "upgrade")) == 1
    assert [event["result"] for event in machine.told] == ["upgraded"]
    assert machine.points.kept == [True, False]


def test_timer_package_checks_the_staged_bytes(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert machine.subject().run_command() == 0
    manager = backup.Backups(package=machine.package, paths=machine.paths)
    write = install.write_private

    def corrupt(path: Path, payload: bytes, mode: int = 0o600) -> None:
        write(path, payload[:-1] if path.name == "backup.py" else payload, mode)

    monkeypatch.setattr(install, "write_private", corrupt)
    with pytest.raises(install.InstallError, match=r"staged copy of backup\.py"):
        manager.install_package()
    _timer(machine, machine.package)


@pytest.mark.parametrize("damage", ["directory", "file", "contents", "record"])
def test_same_release_repairs_the_timer_package(machine: Machine, damage: str) -> None:
    assert machine.subject().run_command() == 0
    directory = machine.paths.state_dir / "installer"
    if damage == "directory":
        shutil.rmtree(directory)
    elif damage == "file":
        (directory / "backup.py").unlink()
    elif damage == "contents":
        (directory / "dependencies.json").write_bytes(b"{}")
    else:
        state = machine.state()
        assert state.backup is not None
        state.backup["package"] = {}
        state.save(machine.paths.state)

    before = machine.state()
    assert machine.subject().run_command() == 0
    _timer(machine, machine.package)
    assert machine.state().upgrades == before.upgrades
    assert len(machine.host.ran("helm", "upgrade")) == 1
    # Another run leaves the repaired copy in place.
    inode = directory.stat().st_ino
    assert machine.subject().run_command() == 0
    assert directory.stat().st_ino == inode


def test_an_upgrade_pauses_iki_proves_its_point_then_migrates_from_it(machine: Machine) -> None:
    out = io.StringIO()
    machine.host.pause_warnings = b"Other stderr output.\nWarning: 2 running jobs. Workers retry.\n"
    assert machine.subject(out).run_command() == 0
    assert "Warning: 2 running jobs. Workers retry." in out.getvalue()
    assert "Other stderr output." not in out.getvalue()
    host = machine.host
    # Writes pause before the point is taken; the point's test passes before Iki changes.
    assert host.index("read_only_mode", "enable") < host.index("helm", "upgrade")
    assert machine.points.taken == [POINT["id"], POINT["id"]] and machine.points.tested == 1
    # The point the upgrade started from is kept past retention; the new release's first isn't.
    assert machine.points.kept == [True, False]
    for name in ("iki-maintenance", "iki-backup-health"):
        assert not host.ran("patch", name)  # neither exists on this machine
    # The migration Job gets the approved report and the point's signed evidence, nothing else.
    migrate = machine.upgrade_values["migrate"]
    assert migrate["preflightSecret"].endswith("-preflight")
    assert migrate["recovery"]["evidenceSecret"].endswith("-recovery")
    assert "overrideReason" not in migrate["recovery"] and "acknowledgePreflight" not in migrate
    # Helm takes back what the installer changed; the cron jobs' pause stays until Iki reopens.
    assert "--force-conflicts" in host.ran("helm", "upgrade")[0]
    secrets = [json.loads(s or b"") for c, s in zip(host.calls, host.stdin, strict=True)
               if "create" in c and s and b'"Secret"' in s]  # fmt: skip
    assert all(s["immutable"] for s in secrets)
    assert (
        json.loads(__import__("base64").b64decode(secrets[1]["data"]["evidence.json"])) == EVIDENCE
    )
    assert machine.readiness == [CANDIDATE_IMAGE]
    assert host.index("record_upgrade") < host.index("read_only_mode", "disable")
    assert host.ran("delete", "secret", migrate["preflightSecret"])
    [told] = machine.told
    assert told["result"] == "upgraded" and told["operator"] == "priya with the Iki installer"
    assert told["point"] == {k: POINT[k] for k in ("id", "taken_at", "restorable_at", "marker")}
    assert [s["name"] for s in told["steps"]][-2:] == [
        "Upgrade Iki to v0.5.0", "Check that Iki v0.5.0 is healthy"
    ]  # fmt: skip
    state = machine.state()
    assert state.plan["release"]["tag"] == "v0.5.0" and state.upgrade is None
    assert state.steps["iki"]["server_image"] == CANDIDATE_IMAGE
    # The installation keeps each release's signed manifest and bundle, as published.
    for tag in ("v0.4.2", "v0.5.0"):
        assert (machine.paths.release_proof(tag) / preflight.RELEASE_PROOF).is_file()
    kept = machine.paths.release_proof("v0.5.0")
    for name in (preflight.RELEASE_MANIFEST, preflight.RELEASE_PROOF):
        assert (kept / name).read_bytes() == (machine.package / name).read_bytes()
    assert state.steps["iki"]["manifest_proof_sha256"] == install.sha256_file(
        kept / preflight.RELEASE_PROOF
    )
    [run] = state.upgrades
    assert (run["source"], run["candidate"], run["result"]) == ("v0.4.2", "v0.5.0", "upgraded")
    receipt = json.loads(Path(run["receipt"]["path"]).read_bytes())
    assert receipt["kind"] == "iki-upgrade-receipt"
    assert "evidence" not in receipt["upgrade"]["restore_test"]
    said = out.getvalue()
    assert "[1/7] Check that Iki can move to v0.5.0 in one step (about 2 minutes) ..." in said
    assert "[4/7] Prove the recovery point restores (5 to 15 minutes" in said
    assert "[7/7] Record the upgrade and reopen Iki for changes: done in" in said
    log = machine.paths.state_dir / "upgrades"
    assert said.splitlines()[1] in next(log.glob("*/upgrade.log")).read_text()


#: Parameters CloudNativePG's defaulting webhook writes into every Cluster's spec beside
#: those the installer applies: a drill's second upgrade planned a change for them.
CNPG_DEFAULTS = {
    "archive_mode": "on", "archive_timeout": "5min", "dynamic_shared_memory_type": "posix",
    "full_page_writes": "on", "logging_collector": "on", "max_replication_slots": "32",
    "shared_memory_type": "mmap", "wal_keep_size": "512MB", "wal_level": "logical",
}  # fmt: skip


#: A database as installers before sizing (ADR 0360) and its log settings (ADR 0395) left
#: it: PostgreSQL's defaults.
UNSIZED = {
    "resources": {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"memory": "2Gi"}},
    "parameters": {},
}


def test_an_upgrade_sizes_the_database_once_iki_is_paused_and_its_point_proven(
    machine: Machine,
) -> None:
    sized = machine.memory
    machine.memory = UNSIZED
    out = io.StringIO()
    assert machine.subject(out).run_command() == 0
    assert machine.sized == [sized]
    said = out.getvalue()
    change = (
        "PostgreSQL settings 2.00 GiB, shared_buffers 128 MiB, 0 of 11 settings"
        " → 7.50 GiB, shared_buffers 1920 MiB, all 11 settings"
    )
    assert f"Upgrade {change} (about 5 minutes)" in said
    # The restart comes after the restore test, while Iki accepts no changes.
    assert said.index("Prove the recovery point restores: done") < said.index(f"  {change}")
    assert said.index(f"  {change}") < said.index("Upgrade Iki to v0.5.0 (")
    assert machine.host.index("read_only_mode", "enable") < machine.host.index("helm", "upgrade")
    # Iki records the change in the installer's own words.
    from iki_server.core.installer_upgrades import Change as Recorded

    [told] = machine.told
    assert [Recorded(**c).model_dump() for c in told["changes"]] == told["changes"]
    assert told["changes"][0]["after"] == "7.50 GiB, shared_buffers 1920 MiB, all 11 settings"
    [run] = machine.state().upgrades
    assert {"key": "database_settings", "component": "PostgreSQL settings"}.items() <= (
        json.loads(Path(run["receipt"]["path"]).read_bytes())["upgrade"]["planned"][0].items()
    )


def test_the_same_machine_keeps_its_database_through_an_upgrade(machine: Machine) -> None:
    out = io.StringIO()
    assert machine.subject(out).run_command() == 0
    assert machine.sized == [] and "PostgreSQL settings" not in out.getvalue()


def test_an_upgrade_on_the_same_machine_applies_a_parameter_this_release_changed(
    machine: Machine,
) -> None:
    # Installed by a release whose log settings differed: one parameter had another value,
    # and one wasn't set. The machine's memory is the same.
    sized = machine.memory
    earlier = {**sized["parameters"], "log_min_messages": "warning"}
    del earlier["log_parameter_max_length_on_error"]
    machine.memory = {**sized, "parameters": earlier}
    out = io.StringIO()
    assert machine.subject(out).run_command() == 0
    assert machine.sized == [sized]
    assert (
        "PostgreSQL settings 7.50 GiB, shared_buffers 1920 MiB, 9 of 11 settings"
        " → 7.50 GiB, shared_buffers 1920 MiB, all 11 settings"
    ) in out.getvalue()
    assert machine.state().steps["database"]["settings"] == sized


def test_the_api_servers_units_are_the_same_settings(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preflight, "memory_total", lambda: preflight.MIN_MEMORY_TOTAL)
    sized = install.database_settings(install.machine_database_memory())
    assert sized["resources"]["limits"] == {"memory": "2048Mi"}
    # The cluster as read back: 1024Mi and 2048Mi in canonical form.
    machine.memory = {**sized, "resources": {"requests": {"cpu": "250m", "memory": "1Gi"},
                                             "limits": {"memory": "2Gi"}}}  # fmt: skip
    out = io.StringIO()
    assert machine.subject(out).run_command() == 0
    assert machine.sized == [] and "PostgreSQL settings" not in out.getvalue()


def test_a_stopped_upgrade_puts_the_databases_settings_back(machine: Machine) -> None:
    sized, machine.memory = machine.memory, UNSIZED
    installer = machine.installer

    def refused_after_the_restart() -> Any:
        steps = installer()
        resize = steps.configure_database

        def configure_database(memory: dict[str, Any]) -> None:
            resize(memory)
            # The database restarted: the upgrade checks it again, and this time it refuses.
            refusal = {"message": "Plasmid 41 fails its new check."}
            machine.verdict = {"schema_version": 1, "verdict": "refused", "reasons": [refusal]}

        steps.configure_database = configure_database
        return steps

    machine.installer = refused_after_the_restart  # type: ignore[method-assign]
    with pytest.raises(upgrade.RefusedError, match="Plasmid 41 fails its new check"):
        machine.subject().run_command()
    assert machine.sized == [sized, UNSIZED] and not machine.host.ran("helm", "upgrade")


def test_an_upgrade_refuses_a_machine_now_too_small_for_iki(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preflight, "memory_total", lambda: 6 * preflight.GIB)
    with pytest.raises(upgrade.RefusedError, match=r"6\.0 GiB of memory, and Iki needs .* Nothing"):
        machine.subject().run_command()
    assert machine.sized == [] and not machine.host.ran("read_only_mode", "enable")


def test_read_only_mode_turned_on_before_the_upgrade_stays_on(machine: Machine) -> None:
    machine.host.on("shell", "read_only.reason")(
        json.dumps({"read_only": "Moving the freezer inventory to the new building."})
    )
    assert machine.subject().run_command() == 0
    assert not machine.host.ran("read_only_mode", "disable")
    last = machine.host.ran("read_only_mode", "enable")[-1]
    assert "Moving the freezer inventory to the new building." in last


def test_a_failed_restore_test_stops_the_upgrade_before_iki_changes(machine: Machine) -> None:
    machine.points.test_result = "failed"
    with pytest.raises(upgrade.StoppedError, match=r"Iki wasn't changed: it runs v0\.4\.2"):
        machine.subject().run_command()
    assert not machine.host.ran("helm", "upgrade") and not machine.host.ran("pg_restore")
    assert machine.host.ran("read_only_mode", "disable")
    [told] = machine.told
    assert told["result"] == "stopped" and told["stage"] == "restore_test"
    assert "3 file versions are missing" in told["message"] and told["point"]["id"] == POINT["id"]
    assert machine.state().upgrade is None


# --- Rolling back -----------------------------------------------------------------------------


def test_a_failed_upgrade_rolls_back_to_its_point_and_keeps_the_attempt_on_record(
    machine: Machine,
) -> None:
    original = machine.installer

    def failing() -> Any:
        steps = original()

        def check_readiness() -> None:
            machine.readiness.append(machine.running)
            if machine.running == CANDIDATE_IMAGE:
                raise install.InstallError(
                    "Timed out waiting for https://iki.kinase-lab.example.org to answer over HTTPS."
                )

        steps.check_readiness = check_readiness
        return steps

    machine.installer = failing  # type: ignore[method-assign]
    out = io.StringIO()
    with pytest.raises(upgrade.RolledBackError) as rolled:
        machine.subject(out).run_command()
    host = machine.host
    # Iki stops, the attempt's events are read, the database is restored, then 0.4.2 starts.
    order = [
        host.index("scale", "--replicas=0"),
        host.index("stdin:iki_audit_event"),
        host.index("ALLOW_CONNECTIONS false"),
        host.index(upgrade.EXPIRE_RESTORED_LEASES),
        host.index("helm", "rollback"),
        host.index("check_restore"),
        host.index("record_upgrade"),
        host.index("read_only_mode", "disable"),
    ]
    assert order == sorted(order)
    [(producer, consumer)] = machine.piped
    assert producer[:3] == ["restic", "dump", "5d0a6c0e"]
    assert "pg_restore" in consumer and "--dbname=iki_rollback" in consumer
    [rollback] = host.ran("helm", "rollback")
    assert {"--no-hooks", "3", "--force-conflicts"} <= set(rollback)
    assert host.ran(f"RENAME TO {upgrade.FAILED_DATABASE}")
    assert host.ran(f"DROP DATABASE IF EXISTS {upgrade.FAILED_DATABASE}")
    # The point's own reports are told again: the restore removed them.
    assert host.ran("record_backup") and host.ran("record_restore_test")
    [told] = machine.told
    assert told["result"] == "rolled_back" and told["stage"] == "health"
    assert told["database_restored"] is True
    assert [e["action"] for e in told["attempt_events"]] == ["deployment.migration_started"]
    assert machine.readiness == [CANDIDATE_IMAGE, SOURCE["server_image"]]
    message = str(rolled.value)
    assert message.startswith("The upgrade to v0.5.0 failed and was rolled back. Iki v0.4.2 is")
    assert "nothing was lost, because Iki accepted no changes" in message
    assert "Timed out waiting for https://iki.kinase-lab.example.org" in message
    state = machine.state()
    assert state.upgrade is None and state.plan["release"]["tag"] == "v0.4.2"
    assert state.upgrades[-1]["result"] == "rolled_back"


def test_a_migration_that_never_began_leaves_the_database_as_it_was(machine: Machine) -> None:
    machine.events = [{"id": "0193a2c0-3333-7e2f-9a3b-4c5d6e7f8091",
                       "action": "backups.restore_test_passed", "actor_label": "",
                       "occurred_at": "2026-12-06T22:20:00+00:00", "data": {}}]  # fmt: skip
    machine.host.on("helm", "upgrade")((1, "pre-upgrade hooks failed: job iki-migrate failed"))
    with pytest.raises(upgrade.RolledBackError, match="its data unchanged: the migration never"):
        machine.subject().run_command()
    assert not machine.piped and not machine.host.ran("RENAME TO")
    assert not machine.host.ran(upgrade.EXPIRE_RESTORED_LEASES)
    assert not machine.host.ran("record_backup")
    [told] = machine.told
    assert told["stage"] == "iki" and told["database_restored"] is False


def test_an_interrupted_upgrade_is_rolled_back_by_the_next_run(machine: Machine) -> None:
    def interrupted(command: tuple[str, ...], stdin: bytes | None) -> str:
        machine.running = CANDIDATE_IMAGE
        raise KeyboardInterrupt

    machine.host.on("helm", "upgrade")(interrupted)
    # The person's Ctrl-C reaches the installer while Helm runs: it rolls back at once.
    with pytest.raises(upgrade.RolledBackError, match="The upgrade was interrupted"):
        machine.subject().run_command()
    assert machine.told[-1]["result"] == "rolled_back"
    # A machine that lost power midway records its phase; the next run rolls it back.
    state = machine.state()
    state.upgrade = {
        "id": "20261206T223000Z-0a1b2c", "phase": "applying", "helm_revision": 3,
        "source": {"tag": "v0.4.2", "server_image": SOURCE["server_image"]},
        "candidate": {"tag": "v0.5.0", "server_image": CANDIDATE_IMAGE},
        "operator": "priya with the Iki installer", "started_at": "2026-12-06T22:30:00Z",
        "planned": [], "steps": [], "point": POINT, "read_only_before": "",
    }  # fmt: skip
    state.save(machine.paths.state)
    machine.running = CANDIDATE_IMAGE
    out = io.StringIO()
    with pytest.raises(upgrade.RolledBackError):
        machine.subject(out).run_command()
    assert "An upgrade to Iki v0.5.0 started" in out.getvalue()
    assert machine.told[-1]["result"] == "rolled_back" and machine.state().upgrade is None


@pytest.mark.parametrize("external", [False, True])
def test_a_rollback_that_stops_keeps_iki_paused_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, external: bool
) -> None:
    machine = (
        external_machine(tmp_path, monkeypatch) if external else Machine(tmp_path, monkeypatch)
    )
    options = TARGET if external else {}
    machine.host.on("helm", "upgrade")((1, "pre-upgrade hooks failed"))
    expiry = upgrade.EXPIRE_RESTORED_LEASES
    destination = "$IKI_DB_TARGET" if external else "--dbname=iki"
    machine.host.on(expiry)((1, "the database is unavailable"))
    with pytest.raises(upgrade.AttentionError, match="Iki stays paused"):
        machine.subject(**options).run_command()
    assert not machine.host.ran("helm", "rollback")
    machine.host.on(expiry)("")
    machine.host.on("helm", "rollback")((1, "the cluster is unreachable"))
    with pytest.raises(upgrade.AttentionError, match="Iki stays paused") as stopped:
        machine.subject(**options).run_command()
    assert stopped.value.exit_code == 3
    assert not machine.host.ran("read_only_mode", "disable")
    assert machine.state().upgrade["phase"] == "rolling_back"  # type: ignore[index]
    machine.host.on("helm", "rollback")(machine.helm_rollback)
    with pytest.raises(upgrade.RolledBackError):
        machine.subject(**options).run_command()
    assert len(machine.piped) == 1
    assert len(machine.host.ran(expiry, destination)) == 3
    assert machine.host.ran("read_only_mode", "disable")


def test_an_interrupted_database_swap_finishes_without_restoring_twice(machine: Machine) -> None:
    subject = machine.subject()
    subject.record = {"id": "x", "point": POINT, "migration_began": True}
    machine.host.on("datname", "pg_database")(
        f"postgres\n{upgrade.FAILED_DATABASE}\n{upgrade.ROLLBACK_DATABASE}\n"
    )
    subject.restore_database()
    assert not machine.piped
    assert machine.host.ran(f"ALTER DATABASE {upgrade.ROLLBACK_DATABASE} RENAME TO iki")
    assert subject.record["rollback"] == {"database": "restored"}


# --- The drill's faults never ship --------------------------------------------------------------


def test_the_drills_faults_load_only_beside_the_installer_and_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (INSTALLER / "drill_faults.py").is_file()
    faults = upgrade.drill_faults()
    monkeypatch.delenv("IKI_INSTALLER_DRILL_FAULT", raising=False)
    assert faults.values() == {} and faults.at("health") is None
    monkeypatch.setenv("IKI_INSTALLER_DRILL_FAULT", "health")
    assert faults.at("health") and faults.at("iki") is None
    monkeypatch.setenv("IKI_INSTALLER_DRILL_FAULT", "migration")
    assert faults.values() == {"migrate": {"activeDeadlineSeconds": 1}}
    monkeypatch.setenv("IKI_INSTALLER_DRILL_FAULT", "anything")
    with pytest.raises(SystemExit):
        faults.chosen()
    # A release's package has no such file: the upgrade finds nothing to load.
    package = candidate_package(tmp_path)
    monkeypatch.setattr(upgrade, "__file__", str(package / "upgrade.py"))
    assert upgrade.drill_faults() is None


def test_the_upgrade_offers_no_way_around_the_recovery_point(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        install.parse_args(["upgrade", "--help"])
    shown = capsys.readouterr().out
    for word in ("override", "skip", "force", "acknowledge", "evidence", "no-backup"):
        assert word not in shown


def test_the_installation_record_keeps_what_a_later_installer_wrote(tmp_path: Path) -> None:
    paths = installation(tmp_path)
    data = json.loads(paths.state.read_bytes())
    data["moves"] = [{"to": "a new server"}]
    paths.state.write_text(json.dumps(data))
    state = install.State.load(paths.state)
    assert state is not None and state.later == {"moves": [{"to": "a new server"}]}
    state.save(paths.state)
    assert json.loads(paths.state.read_bytes())["moves"] == [{"to": "a new server"}]


def test_backups_take_the_upgrades_point_with_the_installed_build(tmp_path: Path) -> None:
    paths = installation(tmp_path)
    package = candidate_package(tmp_path)
    state = install.State.load(paths.state)
    pins = json.loads((INSTALLER / "dependencies.json").read_bytes())
    manager = backup.Backups(
        package=package, paths=paths, state=state, installed=(SOURCE, pins),
        operator="iki-installer upgrade by priya",
    )  # fmt: skip
    assert manager.release == SOURCE and manager.operator == "iki-installer upgrade by priya"
    assert backup.Backups(package=package, paths=paths, state=state).release["tag"] == "v0.5.0"


# --- k3s and the components ---------------------------------------------------------------------


def test_a_failed_component_upgrade_puts_k3s_and_the_component_back(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release pins a k3s patch and a cert-manager release; cert-manager fails, so both
    go back, k3s with the datastore it had, and Iki was never changed."""
    pins = json.loads((machine.package / "dependencies.json").read_bytes())
    old_k3s = pins["k3s"]["version"]
    arch = install.architecture()
    pins["k3s"]["version"] = "v1.36.7+k3s1"
    pins["k3s"]["binaries"][arch] = {"url": "https://example.org/k3s-new", "sha256": "9" * 64}
    pins["cert_manager"]["version"] = "v1.99.0"
    (machine.package / "dependencies.json").write_text(json.dumps(pins))
    settings = install.Settings(**machine.state().settings)
    data = machine.paths.data(settings)
    (data / "k3s" / "server" / "db").mkdir(parents=True)
    (data / "k3s" / "server" / "db" / "state.db").write_text("the cluster as it was")
    (data / "k3s" / "agent" / "images").mkdir(parents=True)
    machine.paths.k3s.parent.mkdir(parents=True, exist_ok=True)
    machine.paths.k3s.write_text(old_k3s)
    running = {"k3s": old_k3s}
    attempts: list[str] = []

    class Steps:
        def preflight_role_secrets(self) -> None:
            pass

        def read_only_preflight_role(self) -> None:
            pass

        def fetch(self, url: str, digest: str) -> Path:
            path = tmp_path / "downloads" / digest
            path.parent.mkdir(exist_ok=True)
            path.write_text("v1.36.7+k3s1" if url.endswith("k3s-new") else old_k3s)
            return path

        def owned_file(self, path: Path, payload: bytes, mode: int = 0o644) -> None:
            path.write_bytes(payload)

        def install_cert_manager(self) -> None:
            attempts.append("cert-manager")
            if len(attempts) == 1:
                raise install.InstallError("cert-manager's webhook never became ready.")

    machine.installer = lambda: Steps()  # type: ignore[method-assign]

    lock = tmp_path / "daily_lock"
    monkeypatch.setattr(preflight, "daily_lock", lambda root: lock)

    def restart(command: tuple[str, ...], stdin: bytes | None) -> str:
        with lock.open() as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        running["k3s"] = machine.paths.k3s.read_text()
        (data / "k3s" / "server" / "db" / "state.db").write_text(f"written by {running['k3s']}")
        return ""

    machine.host.on("systemctl", "restart", "k3s.service")(restart)
    machine.host.on("get", "node")(
        lambda *_: json.dumps(
            {
                "status": {
                    "nodeInfo": {"kubeletVersion": running["k3s"]},
                    "conditions": [{"type": "Ready", "status": "True"}],
                }
            }
        )
    )
    out = io.StringIO()
    with pytest.raises(upgrade.StoppedError):
        machine.subject(out).run_command()
    said = out.getvalue()
    assert f"Upgrade k3s {old_k3s} → v1.36.7+k3s1, cert-manager" in said
    assert "Putting cert-manager" in said and f"Putting k3s {old_k3s} back" in said
    assert running["k3s"] == old_k3s and attempts == ["cert-manager", "cert-manager"]
    assert (data / "k3s" / "server" / "db" / "state.db").read_text() == f"written by {old_k3s}"
    assert machine.host.ran("systemctl", "stop", "k3s.service")
    assert not machine.host.ran("helm", "upgrade")
    state = machine.state()
    assert state.dependencies["k3s"]["version"] == old_k3s  # type: ignore[index]
    assert state.dependencies["cert_manager"]["version"] != "v1.99.0"  # type: ignore[index]
    [told] = machine.told
    assert told["stage"] == "components" and "webhook never became ready" in told["message"]
    assert [c["component"] for c in told["changes"]] == ["k3s", "cert-manager"]


def state_settings(subject: upgrade.Upgrade) -> dict[str, Any]:
    return dict(subject.state.settings)


def test_the_installers_own_steps_run_on_the_installation_as_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upgrade reuses the install's steps, built from the installation record: the
    settings read back as they were, and the CA the install kept checks Iki's certificate."""
    paths = installation(
        tmp_path, "--registry-mirror", "ghcr.io=https://mirror.kinase-lab.example.org"
    )
    subject = upgrade.Upgrade(
        argparse.Namespace(ca_file=None),
        package=candidate_package(tmp_path),
        paths=paths,
        runner=Host(),
        out=io.StringIO(),
    )
    (paths.iki_etc).mkdir(parents=True, exist_ok=True)
    (paths.iki_etc / "ca.pem").write_text("the institution's CA")
    steps = subject.installer()
    assert install.canonical(asdict(steps.settings)) == install.canonical(state_settings(subject))
    assert steps.state is subject.state
    assert steps.args.ca_file == paths.iki_etc / "ca.pem" and steps.args.certificate is None
    assert steps.release["tag"] == "v0.5.0"
    state = subject.state
    state.settings["hostname"] = "Iki.Kinase-Lab.example.org"
    with pytest.raises(install.InstallError, match="don't read back"):
        install.Settings(**state.settings).arguments()


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (
            "refused",
            "pg.kinase-lab.example.org:5432 from inside the cluster: the connection was refused",
        ),
        ("timeout", "a new address, run install.py change-settings with it first"),
        ("dns", "can't find pg.kinase-lab.example.org"),
        ("chain", "If its CA has changed, run install.py change-settings"),
        ("dates", "has expired"),
        ("name", "doesn't include pg.kinase-lab.example.org"),
        ("no_tls", "doesn't accept TLS"),
        ("auth", "If its password has changed, run install.py change-settings"),
        ("unexpected 3D000", "PostgreSQL error 3D000"),
        ("unexpected s3cret", "doesn't recognize."),
    ],
)
def test_candidate_database_connection_failure_precedes_all_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: str, message: str
) -> None:
    machine = external_machine(tmp_path, monkeypatch)
    host = machine.host
    host.on("exec", "iki_server.database_check")(result)
    with pytest.raises(upgrade.RefusedError) as caught:
        machine.subject(**TARGET).run_command()
    assert message in str(caught.value)
    assert str(caught.value).endswith(
        "The database wasn't changed. Fix this and run the upgrade again."
    )
    assert not machine.told and not host.ran("helm", "upgrade")
    assert not host.ran("deployment_preflight")
    assert not machine.state().upgrade
    assert "s3cret" not in str(caught.value)
    pod = json.loads(host.stdin[host.index("create", 'stdin:"kind": "Pod"')] or b"")
    assert pod["metadata"]["labels"]["app.kubernetes.io/instance"] == install.CHECK_RELEASE
    [container] = pod["spec"]["containers"]
    assert container["image"] == CANDIDATE_IMAGE
    assert "s3cret" not in json.dumps(pod)
    assert {e["name"] for e in container["env"]} == {"IKI_DATABASE_URL", "IKI_DB_SSLROOTCERT"}
    assert len(host.ran("delete", "networkpolicy")) == 2
    assert len(host.ran("delete", "pod")) == 2


@pytest.mark.parametrize(
    ("stage", "message"),
    [
        ("templates/networkpolicy.yaml", "couldn't prepare"),
        ("wait", "couldn't start"),
        ("iki_server.database_check", "stopped before it finished"),
    ],
)
def test_database_probe_setup_and_exec_errors_are_sanitized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, message: str
) -> None:
    machine = external_machine(tmp_path, monkeypatch)
    machine.host.on(stage)((1, APP_URI))
    with pytest.raises(upgrade.RefusedError) as caught:
        machine.subject(**TARGET).run_command()
    assert "s3cret" not in str(caught.value)
    assert message in str(caught.value)
    assert len(machine.host.ran("delete", "networkpolicy")) == 2


@pytest.mark.parametrize("result", ["ok", "refused"])
def test_database_probe_cleanup_failure_stops_even_a_successful_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    machine = external_machine(tmp_path, monkeypatch)
    host = machine.host
    host.on("exec", "iki_server.database_check")(result)
    host.on("delete", "networkpolicy")(
        lambda *_: (1, APP_URI) if host.ran("exec", "iki_server.database_check") else ""
    )
    with pytest.raises(upgrade.RefusedError) as caught:
        machine.subject(**TARGET).run_command()
    text = str(caught.value)
    assert "couldn't remove" in text and "s3cret" not in text
    assert ("connection was refused" in text) == (result == "refused")
    assert ("reached the database" in text) == (result == "ok")
    assert not host.ran("helm", "upgrade")


def test_database_probe_requires_every_rendered_policy_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = external_machine(tmp_path, monkeypatch)
    host = machine.host
    names: list[str] = []

    @host.on("create", "--dry-run=client", "-o", "name")
    def rendered(command: tuple[str, ...], stdin: bytes | None) -> str:
        names.extend(
            f"networkpolicy/{doc['metadata']['name']}"
            for doc in yaml.safe_load_all(stdin or b"")
            if doc
        )
        return "\n".join(names)

    @host.on("label", "--local")
    def marked(command: tuple[str, ...], stdin: bytes | None) -> str:
        assert command[command.index("-o") + 1] == "json"
        return "marked"

    # A second name in place of the first is still the same object count.
    host.on("create", "stdin:marked")(lambda *_: "\n".join([names[-1], *names[1:]]))
    external_refused(machine, "couldn't start", **TARGET)
    assert "networkpolicy/iki-db-check-default-deny" in names
    assert "networkpolicy/iki-db-check-egress" in names
    assert not host.ran("exec", "iki_server.database_check")

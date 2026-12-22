"""``install.py change-settings`` against a small model of the machine and the lab's services:
Secrets, Helm revisions, PostgreSQL servers with their passwords, and an S3 store. Iki works
in the model when the settings Helm last gave it do. The model can be cut off at any command
or write, which is how an interrupted change is tested at every point it can stop. The VM
drill (scripts/ci/test-installer-vm.sh) does the same to a real installation.

The installation is a kinase lab's server on the institute's PostgreSQL and storage.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import io
import json
import re
import ssl
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from deploy.installer import change_settings, install, preflight
from test_installer_external_objects import authority, pem
from test_installer_upgrade import Host, Points, candidate_package, installation, private

HOST = "iki.kinase-lab.example.org"
FILES = "files.kinase-lab.example.org"
OLD, NEW = "pg.institute.example.org", "pg2.institute.example.org"
STORE = "https://s3.institute.example.org"
ROLES = {"app": "iki_runtime", "migrator": "iki_owner", "preflight": "iki_reader"}
DEPLOYMENT = "0193a2b4-0000-7e2f-9a3b-4c5d6e7f8091"
MARKER = "0193a2b4-7c1d-7e2f-9a3b-4c5d6e7f8091"
POINT = {"id": "20261220T080000Z-9f2c", "taken_at": "2026-12-20T08:00:00Z", "marker": MARKER}
SECRETS = (
    *change_settings.URI_SECRETS.values(),
    "iki-db-ca",
    "iki-object-credentials",
    "iki-files-ca",
    "iki-tls",
)
#: Every secret a test uses starts with this, so that nothing the installer keeps or says can
#: hold one unnoticed.
SECRET = "do-not-show-"


class CutError(BaseException):
    """The machine lost power: nothing after this runs."""


@dataclass
class Server:
    """A PostgreSQL server with Iki's database, or a copy of it."""

    password: str
    system: str = "7401"
    deployment: str = DEPLOYMENT
    markers: set[str] = field(default_factory=lambda: {MARKER})
    #: The probe's word when it isn't Iki's logins it checks: ``refused``, ``replica``.
    answer: str = ""
    locks: set[int] = field(default_factory=set)
    #: What the probe finds, when it isn't a fine primary: ``replica``, ``pooler``.
    problem: str = ""
    problems: list[dict[str, str]] = field(default_factory=list)


def uri(what: str, password: str, host: str = OLD) -> str:
    return f"postgresql://{ROLES[what]}:{password}@{host}:5432/iki_kinase"


def signed(name: str, ca: Any, *, days: int = 200, host: tuple[str, ...] = (HOST, FILES)) -> Any:
    """A certificate for Iki's names, and its key."""
    certificate, ca_key = ca
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(certificate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=400))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in host]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return pem(leaf), key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


class Backups(Points):
    """The lab's recovery points: the latest one's marker, and new ones taken on request."""

    def __init__(self) -> None:
        super().__init__()
        self.marker: dict[str, str] | None = dict(POINT)
        self.error: str | None = None

    def latest_marker(self) -> dict[str, str] | None:
        return self.marker

    def run_backup(self, *, upgrade: bool = False) -> dict[str, Any]:
        if self.error:
            raise install.InstallError(self.error)
        return super().run_backup(upgrade=upgrade)


class Lab:
    """The machine, its cluster and the institute's services."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp_path
        self.package = candidate_package(tmp_path, "v0.4.2")
        self.servers = {OLD: Server(SECRET + "old")}
        self.keys = {SECRET + "key-old"}
        self.ca = authority("Kinase lab CA")
        self.points = Backups()
        self.host = Host()
        self.told: list[dict[str, Any]] = []
        self.health: str | None = None
        self.output = ""
        #: How many more commands and writes run before the machine loses power.
        self.left: int | None = None
        certificate, key = signed("old", self.ca)
        self.certificate = certificate
        self.paths = self.installed(certificate, key)
        self.objects_ingress: str = "iki-tls"
        state = self.state()
        self.values = [self.render_values(state)]
        self.revision, self.status = 1, "deployed"
        self.patch(monkeypatch)
        self.answer()

    # -- the installation --

    def installed(self, certificate: bytes, key: bytes) -> install.Paths:
        tmp = self.tmp
        files = {
            what: private(tmp / f"{what}.uri", uri(what, SECRET + "old")) for what in ROLES
        }  # fmt: skip
        ca = private(tmp / "db-ca.pem", "the institute's CA")
        credentials = private(tmp / "s3.json", self.credentials("key-old"))
        paths = installation(
            tmp, "--object-store", "external", "--bucket", "kinase-lab-iki",
            "--object-endpoint", STORE, "--object-credentials-file", str(credentials),
            "--object-network", "192.0.2.64/28",
            "--database", "external", "--database-ca-file", str(ca),
            "--database-network", "192.0.2.32/28",
            *(a for what in ROLES
              for a in (f"--database-{what}-uri-file", str(files[what]))),
            "--tls", "provided", "--certificate", str(self.write("old.crt", certificate)),
            "--private-key", str(self.write("old.key", key)),
        )  # fmt: skip
        state = install.State.load(paths.state)
        assert state is not None
        release, _ = preflight.read_package(self.package)
        state.plan["release"] = release
        state.steps["database"] = {
            "ports": [5432],
            "identity": {"deployment_id": DEPLOYMENT, "system_identifier": "7401"},
        }
        state.save(paths.state)
        install.write_private(paths.iki_etc / "ca.pem", pem(self.ca[0]), 0o644)
        self.secrets = {
            "iki-db-runtime": {"uri": uri("app", SECRET + "old").encode()},
            "iki-db-migrator": {"uri": uri("migrator", SECRET + "old").encode()},
            install.PREFLIGHT_SECRET: {"uri": uri("preflight", SECRET + "old").encode()},
            "iki-db-ca": {"ca.crt": b"the institute's CA"},
            "iki-object-credentials": install.object_credentials_data(
                json.loads(self.credentials("key-old"))
            ),
            "iki-tls": {"tls.crt": certificate, "tls.key": key},
        }
        return paths

    def bundled_store(self) -> None:
        """The same installation, with its files on the machine."""
        state = self.state()
        state.settings |= {
            "object_store": "bundled",
            "object_hostname": FILES,
            "bucket": "iki",
            "object_endpoint": f"https://{FILES}",
            "object_networks": [],
        }
        state.save(self.paths.state)
        self.secrets["iki-files-ca"] = {"ca.crt": pem(self.ca[0])}
        self.values = [self.render_values(state)]

    @staticmethod
    def credentials(name: str) -> str:
        return json.dumps({"access_key_id": "IKIKINASE", "secret_access_key": SECRET + name})

    def state(self) -> install.State:
        found = install.State.load(self.paths.state)
        assert found is not None
        return found

    def write(self, name: str, payload: bytes | str) -> Path:
        path = self.tmp / name
        path.write_bytes(payload if isinstance(payload, bytes) else payload.encode())
        path.chmod(0o600)
        return path

    def render_values(self, state: install.State) -> dict[str, Any]:
        release: Any = state.plan["release"]
        return install.iki_values(
            install.Settings(**state.settings), release,
            install.stock_lock_name(release["server_image"]),
            state.secret_name("iki-files-ca") in self.secrets,
            self.points.key_versions(), install.database_ports(state), state.secret_name,
        )  # fmt: skip

    # -- what works --

    def signs_in(self, found: str) -> str:
        """The probe's word for one connection."""
        parts = urlsplit(found)
        server = self.servers.get(parts.hostname or "")
        if server is None:
            return "dns"
        if server.answer:
            return server.answer
        return "ok" if parts.password == server.password else "auth"

    def secret_names(self, values: dict[str, Any]) -> set[str]:
        """The Secrets of this installation that the chart's values name."""
        text = json.dumps(values)
        named = re.findall(r'"(iki-[a-z0-9-]+)"', text)
        return {n for n in named if n.startswith(SECRETS)}

    def data(self, values: dict[str, Any], base: str) -> dict[str, bytes]:
        (name,) = (n for n in self.secret_names(values) if n.startswith(base))
        return self.secrets[name]

    def works(self) -> bool:
        """Whether Iki answers with the settings Helm gave it last."""
        values = self.values[-1]
        if not self.secret_names(values) <= set(self.secrets):
            return False
        app = self.data(values, "iki-db-runtime")["uri"].decode()
        if self.signs_in(app) != "ok":
            return False
        key = self.data(values, "iki-object-credentials")["secret-access-key"].decode()
        return key in self.keys or "bundled" in str(self.state().settings["object_store"])

    # -- the machine's commands --

    def tick(self) -> None:
        if self.left is not None:
            if self.left <= 0:
                raise CutError
            self.left -= 1

    def patch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        lab = self

        class Steps:
            def __init__(self, state: install.State, ca: Path | None) -> None:
                self.state, self.ca = state, ca

            def check_readiness(self) -> None:
                assert self.ca is not None and self.ca.is_file()
                if lab.health:
                    raise install.InstallError(lab.health)
                if not lab.works():
                    raise install.InstallError("Iki isn't ready.")

        def serves(_: object, name: str, leaf: bytes) -> bool:
            served = lab.data(lab.values[-1], "iki-tls")["tls.crt"]
            if name == FILES:
                served = lab.secrets[lab.objects_ingress]["tls.crt"]
            text = served.decode().strip()
            return bool(leaf == ssl.PEM_cert_to_DER_cert(text))

        save = install.State.save

        def cut_save(state: install.State, path: Path) -> None:
            lab.tick()
            save(state, path)

        subject = change_settings.ChangeSettings
        monkeypatch.setattr(subject, "backups", lambda *_: self.points)
        monkeypatch.setattr(subject, "installer", lambda _, state, ca: Steps(state, ca))
        monkeypatch.setattr(subject, "answers", lambda _: lab.works())
        monkeypatch.setattr(subject, "serves", serves)
        monkeypatch.setattr(subject, "dns_listener", lambda _: "10.42.0.2")
        monkeypatch.setattr(install.State, "save", cut_save)
        monkeypatch.setattr(change_settings.Availability, "interval", 0.001)
        monkeypatch.setenv("SUDO_USER", "priya")
        monkeypatch.delenv("IKI_INSTALLER_DRILL_FAULT", raising=False)

    def run(self, *command: str, **options: Any) -> Any:
        text = " ".join(command) + str(options.get("env") or "")
        assert SECRET not in text, "a secret on a command line"
        self.tick()
        return self.host(*command, **options)

    def answer(self) -> None:
        host = self.host
        host.on("get", "secret")(self.get_secret)
        host.on("create", "stdin:kind")(self.create)
        host.on("delete", "secret")(self.delete)
        host.on("delete", "pod", "secret")(self.delete)
        host.on("logs", change_settings.HOLD)(lambda *_: self.held)
        host.on("helm", "status")(
            lambda *_: json.dumps({"info": {"status": self.status}, "version": self.revision})
        )
        host.on("helm", "get", "values")(lambda *_: json.dumps(self.values[-1]))
        host.on("helm", "template")(self.template)
        host.on("create", "--dry-run=client", "json")(json.dumps({"spec": {"template": {
            "metadata": {"labels": {"app.kubernetes.io/component": "web"}},
            "spec": {"serviceAccountName": "iki-db-check-web", "volumes": [],
                     "containers": [{"name": "web", "image": "iki", "env": []}]}}}}))  # fmt: skip
        host.on("create", "name")("networkpolicy/iki-db-check-egress")
        host.on("exec", "iki_server.database_check")(self.probe)
        host.on("exec", "check_settings")(self.inspect)
        host.on("record_settings_change")(self.tell)
        host.on("helm", "upgrade")(self.helm_upgrade)
        host.on("helm", "rollback")(self.helm_rollback)
        host.on("apply", "stdin:Ingress")(self.apply_ingress)

    def get_secret(self, command: tuple[str, ...], _: bytes | None) -> Any:
        data = self.secrets.get(command[command.index("-n") + 2])
        if data is None:
            return 1, "NotFound"
        return json.dumps({"data": {k: base64.b64encode(v).decode() for k, v in data.items()}})

    def create(self, command: tuple[str, ...], stdin: bytes | None) -> Any:
        document = json.loads(stdin or b"{}")
        if document.get("kind") == "Secret":
            name = document["metadata"]["name"]
            assert name not in self.secrets, "Secrets are made once"
            data = {k: base64.b64decode(v) for k, v in document["data"].items()}
            if name == change_settings.HOLD:
                self.hold_data = data
            else:
                self.secrets[name] = data
        elif document.get("kind") == "Pod" and document["metadata"]["name"] == change_settings.HOLD:
            assert SECRET not in (stdin or b"").decode()
            self.hold(document)
        elif document.get("kind") == "Pod":
            self.checked_uris = {
                e["name"]: e["valueFrom"]["secretKeyRef"]["name"]
                for e in document["spec"]["containers"][0]["env"]
                if "valueFrom" in e
            }
        return ""

    def hold(self, pod: dict[str, Any]) -> None:
        key = int(pod["spec"]["containers"][0]["command"][-1])
        failures = []
        for number in range(len(self.hold_data) - 1):
            found = self.hold_data[f"uri-{number}"].decode()
            word = self.signs_in(found)
            if word == "ok":
                self.servers[urlsplit(found).hostname or ""].locks.add(key)
                self.held = f"held {number}\n"
                return
            failures.append(word)
        self.held = "none " + " ".join(failures)

    def delete(self, command: tuple[str, ...], _: bytes | None) -> str:
        for name in command:
            self.secrets.pop(name, None)
        if change_settings.HOLD in command:
            for server in self.servers.values():
                server.locks.clear()
        return ""

    def template(self, command: tuple[str, ...], _: bytes | None) -> str:
        self.checked = json.loads(Path(command[command.index("--values") + 1]).read_bytes())
        return "kind: rendered"

    def probe(self, *_: object) -> str:
        """The new connections, by the Secrets the check's own values name."""
        app = self.data(self.checked, "iki-db-runtime")["uri"]
        others = {
            what: self.secrets[self.checked_uris[f"IKI_DATABASE_{what.upper()}_URL"]]["uri"]
            for what in ("migrator", "preflight")
        }
        for what, found in ({"app": app} | others).items():
            word = self.signs_in(found.decode())
            if word != "ok":
                return word if what == "app" else f"{what} {word}"
        host = urlsplit(app.decode()).hostname
        return self.servers[host or ""].problem or "ok"

    def inspect(self, command: tuple[str, ...], _: bytes | None) -> str:
        host = urlsplit(self.data(self.checked, "iki-db-runtime")["uri"].decode()).hostname
        server = self.servers[host or ""]
        problems = list(server.problems)
        if "--files" in command:
            key = self.data(self.checked, "iki-object-credentials")["secret-access-key"]
            if key.decode() not in self.keys:
                problems.append({"code": "store_login", "detail": ""})
        lock = marker = None
        if "--lock" in command:
            lock = int(command[command.index("--lock") + 1]) in server.locks
        if "--marker" in command:
            marker = command[command.index("--marker") + 1] in server.markers
        return json.dumps({
            "schema_version": 1, "problems": problems, "lock_seen": lock, "marker_found": marker,
            "identity": {"deployment_id": server.deployment, "system_identifier": server.system},
        })  # fmt: skip

    def tell(self, _: tuple[str, ...], stdin: bytes | None) -> Any:
        if not self.works():
            return 1, "no pod answers"
        self.told.append(json.loads(stdin or b"{}"))
        return ""

    def helm_upgrade(self, command: tuple[str, ...], _: bytes | None) -> Any:
        assert "--no-hooks" in command
        self.values.append(
            json.loads(Path(command[command.index("--values") + 1]).read_bytes())
        )  # fmt: skip
        self.revision += 1
        return (0, "") if self.works() else (1, "timed out waiting for the condition")

    def helm_rollback(self, command: tuple[str, ...], _: bytes | None) -> Any:
        assert "--no-hooks" in command
        self.values.append(self.values[int(command[command.index("rollback") + 2]) - 1])
        self.revision += 1
        ready = self.works() or "--wait" not in command
        return (0, "") if ready else (1, "timed out waiting for the condition")

    def apply_ingress(self, _: tuple[str, ...], stdin: bytes | None) -> str:
        (ingress,) = json.loads(stdin or b"{}")["items"]
        self.objects_ingress = ingress["spec"]["tls"][0]["secretName"]
        return ""

    # -- the command --

    def change(self, *options: str, cut: int | None = None) -> int:
        args = install.parse_args(["change-settings", *options])
        out = io.StringIO()
        self.left = cut
        try:
            return change_settings.ChangeSettings(
                args, package=self.package, paths=self.paths, runner=self.run, out=out
            ).run_command()
        finally:
            self.left = None
            self.output = out.getvalue()
            self.host.calls, self.host.stdin = self.host.calls[-400:], self.host.stdin[-400:]

    def passwords(self, name: str, host: str = OLD) -> list[str]:
        """The options for new URI files with this password."""
        return [
            word
            for what in ROLES
            for word in (
                f"--database-{what}-uri-file",
                str(self.write(f"{what}-{name}.uri", uri(what, SECRET + name, host))),
            )
        ]

    def settled(self) -> None:
        """Iki works, with one set of Secrets, and nothing kept or said holds a secret."""
        assert self.works()
        state = self.state()
        assert state.change is None
        assert self.secret_names(self.values[-1]) <= set(self.secrets)
        bases = [re.sub(r"-\d{8}t\d{6}z-[0-9a-f]{6}$", "", name) for name in self.secrets]
        assert len(bases) == len(set(bases)), "an old Secret was left behind"
        # What an upgrade and a backup take from the record is what Iki runs on.
        assert self.render_values(state) == self.values[-1]
        self.no_secret()

    def no_secret(self) -> None:
        kept = [p for p in self.paths.root.rglob("*") if p.is_file()]
        assert kept
        for path in kept:
            assert SECRET.encode() not in path.read_bytes(), path
        assert SECRET not in self.output
        assert SECRET not in json.dumps(self.told)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return Lab(tmp_path, monkeypatch)


def refused(lab: Lab, message: str, *options: str) -> None:
    before = (lab.values[-1], dict(lab.secrets), lab.revision, lab.state().settings)
    with pytest.raises(change_settings.RefusedError, match=message):
        lab.change(*options)
    assert (lab.values[-1], dict(lab.secrets), lab.revision, lab.state().settings) == before
    assert lab.state().change is None and not lab.told
    lab.no_secret()


# --- A change that works ------------------------------------------------------------------------


def test_a_rotated_password_whose_old_one_is_dead_is_taken_up(lab: Lab) -> None:
    lab.servers[OLD].password = SECRET + "new"
    assert not lab.works()
    assert lab.change(*lab.passwords("new")) == 0
    lab.settled()
    state = lab.state()
    assert set(state.secret_names) == {"iki-db-runtime", "iki-db-migrator",
                                       install.PREFLIGHT_SECRET}  # fmt: skip
    (change,) = state.changes
    assert change["result"] == "changed" and change["was_available"] is False
    receipt = json.loads(Path(change["receipt"]["path"]).read_text())
    assert receipt["change"]["same_database"] == "marker"
    assert receipt["change"]["recorded_in_iki"] is True
    (told,) = lab.told
    assert told["result"] == "changed" and told["operator"].startswith("priya")
    assert {"setting": "database.app_login", "before": None, "after": None} in told["changes"]
    assert "Iki wasn't answering when the switch began" in lab.output
    assert "The app role's login: replaced" in lab.output
    assert len(lab.points.taken) == 1


def test_a_change_while_the_old_settings_work_is_proven_by_a_lock(lab: Lab) -> None:
    lab.servers[NEW] = lab.servers[OLD]
    assert lab.change(*lab.passwords("old", NEW), "--database-network", "192.0.2.48/28") == 0
    lab.settled()
    assert lab.told[0]["same_database"] == "lock"
    assert {"setting": "database.address", "before": f"{OLD}:5432", "after": f"{NEW}:5432"} in (
        lab.told[0]["changes"]
    )
    assert "192.0.2.48/28" in json.dumps(lab.values[-1])
    assert "192.0.2.32/28" not in json.dumps(lab.values[-1])
    # Both ways can answer for a while: nobody noticed the switch.
    assert "Iki stayed available while it switched." in lab.output


def test_store_keys_and_endpoint_change_together(lab: Lab) -> None:
    lab.keys.add(SECRET + "key-new")
    credentials = lab.write("new.json", lab.credentials("key-new"))
    moved = "https://s3b.institute.example.org:9443"
    assert lab.change("--object-credentials-file", str(credentials), "--object-endpoint", moved,
                      "--object-ca-file", str(lab.write("s3-ca.pem", "a new CA"))) == 0  # fmt: skip
    lab.settled()
    assert lab.secrets[lab.state().secret_name("iki-files-ca")] == {"ca.crt": b"a new CA"}
    assert lab.state().settings["object_endpoint"] == moved
    # The database's settings stayed: nothing asked the old one for a lock.
    assert not lab.host.ran("logs", change_settings.HOLD)


def test_nothing_to_change_changes_nothing(lab: Lab) -> None:
    before = lab.revision
    assert lab.change(*lab.passwords("old")) == 0
    assert "already uses these settings" in lab.output
    assert lab.revision == before and not lab.state().changes


def test_check_leaves_iki_as_it_is(lab: Lab) -> None:
    lab.keys.add(SECRET + "key-new")
    before = (lab.revision, dict(lab.secrets), lab.state())
    credentials = str(lab.write("new.json", lab.credentials("key-new")))
    assert lab.change("--check", "--object-credentials-file", credentials) == 0
    assert "Nothing was changed: run this again without --check" in lab.output
    assert lab.change("--check") == 0
    assert "The settings Iki uses work." in lab.output
    assert (lab.revision, dict(lab.secrets), lab.state()) == before
    lab.no_secret()


def test_a_failed_recovery_point_warns_and_says_whose_settings_the_last_one_has(lab: Lab) -> None:
    lab.points.error = "The share isn't mounted."
    lab.keys.add(SECRET + "key-new")
    credentials = str(lab.write("new.json", lab.credentials("key-new")))
    assert lab.change("--object-credentials-file", credentials) == 0
    lab.settled()
    assert f"The latest one, {POINT['id']}, was made with the old settings." in lab.output
    # The old Secrets go only once the point was tried.
    assert lab.output.index("Warning") < lab.output.index("Remove the old settings (")


def test_the_install_records_which_database_it_reached(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = install.Settings(**lab.state().settings).arguments()
    subject = install.Installer(args, package=lab.package, paths=lab.paths, runner=lab.host)
    subject._state = lab.state()
    identity = {"deployment_id": DEPLOYMENT, "system_identifier": "7401"}
    said = f"a log line\n{json.dumps(identity)}\n".encode()
    monkeypatch.setattr(install.Installer, "exec_web", lambda *_, **__: said)
    subject.identify_database()
    assert subject.state.steps["database"]["identity"] == identity

    def fails(*_: Any, **__: Any) -> bytes:
        raise install.InstallError("No module named iki_server.core.installer_settings")

    # A release from before this command has nothing to say, and is left to run.
    monkeypatch.setattr(install.Installer, "exec_web", fails)
    subject.identify_database()
    assert subject.state.steps["database"]["identity"] is None


# --- What is refused ----------------------------------------------------------------------------


def test_a_copy_is_refused_while_the_old_database_answers(lab: Lab) -> None:
    lab.servers[NEW] = Server(SECRET + "old")
    refused(lab, "still answers at .*stop Iki, finish the move, shut the old server down",
            *lab.passwords("old", NEW))  # fmt: skip


@pytest.mark.parametrize("answer", ["refused", "timeout", "behind", "no_database", "replica"])
def test_a_finished_move_with_the_old_server_shut_down_is_accepted(lab: Lab, answer: str) -> None:
    """A dump restored on a new server has its own system identifier, and the marker."""
    lab.servers[OLD].answer = answer
    lab.servers[NEW] = Server(SECRET + "new", system="9902")
    assert lab.change(*lab.passwords("new", NEW)) == 0
    lab.settled()
    assert lab.told[0]["same_database"] == "marker"
    assert lab.state().steps["database"]["identity"]["system_identifier"] == "9902"


def test_new_logins_find_the_old_database_when_its_own_are_dead(lab: Lab) -> None:
    """The passwords are rotated and a copy is offered: the old database still answers."""
    lab.servers[OLD].password = SECRET + "new"
    lab.servers[NEW] = Server(SECRET + "new")
    refused(lab, "still answers at", *lab.passwords("new", NEW))


def test_an_old_server_that_answers_with_an_error_is_asked_again_later(lab: Lab) -> None:
    lab.servers[OLD].answer = "unexpected"
    lab.servers[NEW] = Server(SECRET + "old")
    refused(lab, "it answered with an error. Try again", *lab.passwords("old", NEW))


@pytest.mark.parametrize("system", ["7401", "9902"])
def test_a_copy_older_than_the_latest_point_is_refused(lab: Lab, system: str) -> None:
    lab.servers[OLD].answer = "refused"
    lab.servers[NEW] = Server(SECRET + "old", system=system, markers=set())
    refused(lab, "doesn't have Iki's latest recovery point", *lab.passwords("old", NEW))


def test_without_a_point_only_the_same_server_at_the_same_address_is_accepted(lab: Lab) -> None:
    lab.points.marker = None
    lab.servers[OLD].password = SECRET + "new"
    assert lab.change(*lab.passwords("new")) == 0
    assert lab.told[0]["same_database"] == "system_identifier"
    # A clone of the server's storage has its identifier too.
    lab.servers[OLD].answer = "refused"
    lab.servers[NEW] = Server(SECRET + "new")
    lab.told.clear()
    refused(lab, "can't tell whether", *lab.passwords("new", NEW))


@pytest.mark.parametrize("known", [None, {"deployment_id": DEPLOYMENT, "system_identifier": None}])
def test_the_deployment_id_alone_never_proves_it(lab: Lab, known: dict[str, Any] | None) -> None:
    lab.points.marker = None
    state = lab.state()
    state.steps["database"]["identity"] = known
    state.save(lab.paths.state)
    lab.servers[OLD].password = SECRET + "new"
    refused(lab, "can't tell whether", *lab.passwords("new"))


@pytest.mark.parametrize(
    ("problem", "message"),
    [("replica", "read-only|replica"), ("pooler", "pool")],
)
def test_a_server_iki_cant_run_on_is_refused(lab: Lab, problem: str, message: str) -> None:
    lab.servers[NEW] = Server(SECRET + "old", problem=problem)
    refused(lab, message, *lab.passwords("old", NEW))


def test_wrong_passwords_are_refused_before_iki_changes(lab: Lab) -> None:
    refused(lab, "--database-app-uri-file.*Iki still uses its old settings",
            *lab.passwords("mistyped"))  # fmt: skip
    path = lab.write("reader.uri", uri("preflight", SECRET + "mistyped"))
    refused(lab, "--database-preflight-uri-file", "--database-preflight-uri-file", str(path))


def test_what_the_checks_find_is_told_in_words(lab: Lab) -> None:
    lab.servers[NEW] = Server(SECRET + "old", problems=[
        {"code": "extension", "detail": "pg_trgm"}, {"code": "preflight_writes", "detail": ""},
    ])  # fmt: skip
    refused(lab, "lacks the pg_trgm extension.*iki_reader can write", *lab.passwords("old", NEW))
    credentials = str(lab.write("new.json", lab.credentials("mistyped")))
    refused(lab, "store refused Iki's credentials", "--object-credentials-file", credentials)


def test_every_code_the_server_reports_has_words() -> None:
    source = Path(change_settings.__file__).parents[2] / "server/src/iki_server/core"
    text = (source / "installer_settings.py").read_text()
    codes = set(re.findall(r'problem\("([a-z_]+)"', text))
    stores = {"dns", "refused", "timeout", "no_tls", "dates", "name", "chain", "unexpected"}
    assert codes | {f"store_{word}" for word in stores} == set(change_settings.PROBLEMS)
    settings = set(re.findall(r'"((?:database|files|https)\.[a-z_]+)"', text))
    assert settings == set(change_settings.WORDS)


def test_roles_and_other_releases_are_refused(lab: Lab) -> None:
    other = lab.write("other.uri", uri("app", SECRET + "old").replace("iki_runtime", "iki_app2"))
    refused(lab, "The roles keep their names", "--database-app-uri-file", str(other))
    package, lab.package = lab.package, candidate_package(lab.tmp)
    refused(lab, "This package is Iki v0.5.0, and this machine runs v0.4.2", "--check")
    lab.package = package
    lab.values.append(lab.values[-1] | {"web": {"replicas": 3}})
    refused(lab, "changed outside the installer", *lab.passwords("old", NEW))


def test_services_the_installer_runs_have_no_such_settings(lab: Lab) -> None:
    lab.bundled_store()
    state = lab.state()
    state.settings |= {"database": "bundled", "tls": "acme"}
    state.save(lab.paths.state)
    network = ("--database-network", "192.0.2.0/24")
    refused(lab, "Iki's database is its own on this machine", *network)
    refused(lab, "files are kept on this machine", "--object-region", "eu-west-1")
    certificate, key = signed("new", lab.ca)
    refused(lab, "Let's Encrypt, which renews it by itself",
            "--certificate", str(lab.write("n.crt", certificate)),
            "--private-key", str(lab.write("n.key", key)))  # fmt: skip


@pytest.mark.parametrize(
    "options",
    [["--certificate", "x"], ["--ca-file", "x"], ["--bucket", "other"],
     ["--object-endpoint", "s3.example.org"]],
)  # fmt: skip
def test_options_that_dont_make_sense_are_refused(options: list[str]) -> None:
    with pytest.raises(SystemExit):
        install.parse_args(["change-settings", *options])


# --- Iki's own certificate ----------------------------------------------------------------------


def certificate_options(lab: Lab, certificate: bytes, key: bytes, *extra: str) -> list[str]:
    return ["--certificate", str(lab.write("new.crt", certificate)),
            "--private-key", str(lab.write("new.key", key)), *extra]  # fmt: skip


@pytest.mark.parametrize("bundled", [False, True])
def test_a_renewed_certificate_is_served_for_every_name(lab: Lab, bundled: bool) -> None:
    if bundled:
        lab.bundled_store()
    certificate, key = signed("new", lab.ca)
    assert lab.change(*certificate_options(lab, certificate, key)) == 0
    lab.settled()
    name = lab.state().secret_name("iki-tls")
    assert lab.secrets[name]["tls.crt"] == certificate
    assert (lab.objects_ingress == name) is bundled
    assert "Warning" not in lab.output


def test_a_certificate_from_another_ca_replaces_the_ca_everywhere(lab: Lab) -> None:
    lab.bundled_store()
    other = authority("The institute's new CA")
    certificate, key = signed("new", other)
    options = certificate_options(lab, certificate, key)
    refused(lab, "--ca-file|isn't signed", *options)
    ca = lab.write("new-ca.pem", pem(other[0]))
    assert lab.change(*options, "--ca-file", str(ca)) == 0
    lab.settled()
    assert (lab.paths.iki_etc / "ca.pem").read_bytes() == pem(other[0])
    assert lab.secrets[lab.state().secret_name("iki-files-ca")] == {"ca.crt": pem(other[0])}


def test_a_certificate_close_to_its_end_is_taken_with_a_warning(lab: Lab) -> None:
    certificate, key = signed("new", lab.ca, days=9)
    assert lab.change(*certificate_options(lab, certificate, key)) == 0
    assert "Warning: the new HTTPS certificate is good, but close to its end." in lab.output


@pytest.mark.parametrize(
    ("made", "message"),
    [
        ({"days": -1}, "expired"),
        ({"host": ("other.example.org",)}, HOST),
        ({"key": True}, "key"),
    ],
)
def test_a_certificate_that_wouldnt_work_is_refused(
    lab: Lab, made: dict[str, Any], message: str
) -> None:
    swapped = made.pop("key", False)
    certificate, key = signed("new", lab.ca, **made)
    if swapped:
        key = signed("another", lab.ca)[1]
    refused(lab, message, *certificate_options(lab, certificate, key))


# --- Failures and interruptions -----------------------------------------------------------------


def test_a_failed_health_check_puts_the_old_settings_back(lab: Lab) -> None:
    lab.servers[NEW] = lab.servers[OLD]
    before = dict(lab.secrets)
    lab.health = "The background task runner isn't answering."
    with pytest.raises(change_settings.UndoneError, match="has its old settings back and works"):
        lab.change(*lab.passwords("old", NEW))
    lab.health = None
    lab.settled()
    assert lab.secrets == before and not lab.state().secret_names
    (told,) = lab.told
    assert told["result"] == "rolled_back" and "task runner" in told["message"]
    assert told["unavailable_seconds"] == 0
    assert lab.state().changes[0]["result"] == "rolled_back"


def test_going_back_to_settings_that_were_already_dead_is_said_plainly(lab: Lab) -> None:
    lab.servers[OLD].password = SECRET + "new"
    lab.health = "The background task runner isn't answering."
    with pytest.raises(change_settings.UndoneError, match="had already stopped working before"):
        lab.change(*lab.passwords("new"))
    assert not lab.host.ran("helm", "rollback", "--wait")
    lab.no_secret()
    lab.health = None
    assert lab.change(*lab.passwords("new")) == 0
    lab.settled()


def cuts(lab: Lab, change: Callable[[int], int]) -> Iterator[int]:
    """Each moment the change can lose power at, from the installation as it was."""
    fields = ("servers", "secrets", "values", "revision", "status", "objects_ingress", "told")
    start = {name: copy.deepcopy(getattr(lab, name)) for name in fields}
    kept = {p: p.read_bytes() for p in (lab.paths.state, lab.paths.iki_etc / "ca.pem")}
    for moment in range(500):
        for name, value in start.items():
            setattr(lab, name, copy.deepcopy(value))
        for path, payload in kept.items():
            install.write_private(path, payload)
        try:
            assert change(moment) == 0
        except CutError:
            yield moment
        else:
            assert moment > 25, "the model isn't cutting anything"
            return
    raise AssertionError("the change never finished")


def test_an_interrupted_change_finishes_when_its_run_again(lab: Lab) -> None:
    """At every command and write: the same command afterwards leaves the new settings."""
    lab.servers[OLD].password = SECRET + "new"
    lab.keys.add(SECRET + "key-new")
    credentials = str(lab.write("new.json", lab.credentials("key-new")))
    certificate, key = signed("new", lab.ca)
    options = [*lab.passwords("new"), "--object-credentials-file", credentials,
               *certificate_options(lab, certificate, key)]  # fmt: skip
    for _ in cuts(lab, lambda moment: lab.change(*options, cut=moment)):
        lab.no_secret()
        assert lab.change(*options) == 0
        lab.settled()
        assert lab.told[-1]["result"] == "changed"
        assert len(lab.state().changes) <= 2
    lab.settled()


def test_an_interrupted_change_is_undone_or_finished_by_the_command_alone(lab: Lab) -> None:
    lab.keys.add(SECRET + "key-new")
    options = ["--object-credentials-file",
               str(lab.write("new.json", lab.credentials("key-new")))]  # fmt: skip
    results = set()
    for _ in cuts(lab, lambda moment: lab.change(*options, cut=moment)):
        if lab.state().change is None:
            continue
        assert lab.change() == 0
        lab.settled()
        results.add(lab.state().changes[-1]["result"] if lab.state().changes else "refused")
    assert results == {"refused", "rolled_back", "changed"}


def test_settings_that_died_during_an_interrupted_change_dont_stop_the_next(lab: Lab) -> None:
    """Interrupted, then the passwords are rotated again: neither the settings Iki had nor
    the ones it was getting work any more, and the third ones do."""
    lab.servers[OLD].password = SECRET + "second"
    seconds, thirds = lab.passwords("second"), lab.passwords("third")
    for _ in cuts(lab, lambda moment: lab.change(*seconds, cut=moment)):
        lab.servers[OLD].password = SECRET + "third"
        if lab.state().change:
            with contextlib.suppress(change_settings.AttentionError):
                lab.change()
        assert lab.change(*thirds) == 0
        lab.settled()


def test_check_leaves_an_unfinished_change_to_the_command_itself(lab: Lab) -> None:
    with pytest.raises(CutError):
        lab.change(*lab.passwords("old", NEW), cut=12)
    assert lab.state().change
    with pytest.raises(change_settings.RefusedError, match="earlier change of settings"):
        lab.change("--check")


def test_old_secrets_that_cant_be_removed_are_removed_by_the_next_run(lab: Lab) -> None:
    lab.keys.add(SECRET + "key-new")
    options = ["--object-credentials-file",
               str(lab.write("new.json", lab.credentials("key-new")))]  # fmt: skip
    lab.host.on("delete", "secret", "iki-object-credentials")((1, "the server is busy"))
    with pytest.raises(change_settings.AttentionError, match="the old ones couldn't be removed"):
        lab.change(*options)
    assert lab.works()
    lab.host.rules.pop(0)
    assert lab.change() == 0
    lab.settled()
    assert len(lab.points.taken) == 1 and len(lab.told) == 1

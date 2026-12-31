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
import dataclasses
import io
import json
import re
import ssl
import subprocess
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
    install.EMAIL_SECRET,
    install.WORKER_CA,
)
SMTP = "smtp.institute.example.org"
PUBLIC_ROOTS = b"-----BEGIN CERTIFICATE-----\nthe public CAs\n-----END CERTIFICATE-----\n"
SENDER = "Iki <iki@kinase-lab.example.org>"
TO = "priya@kinase-lab.example.org"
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


@dataclass
class Mail:
    """The institute's mail server: its password, the senders it takes, what it sent."""

    password: str
    senders: set[str] = field(default_factory=lambda: {"iki@kinase-lab.example.org"})
    #: A code for what stops a connection, such as ``email_timeout``.
    answer: str = ""
    sent: list[str] = field(default_factory=list)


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
        self.mail = Mail(SECRET + "mail-old")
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
            state.secret_name("iki-files-ca") in self.secrets,
            self.points.key_versions(), install.database_ports(state), state.secret_name,
            state.secret_name(install.EMAIL_CA) in self.secrets,
            install.WORKER_TOKEN in self.secrets,
            state.secret_name(install.WORKER_CA) in self.secrets,
        )  # fmt: skip

    def worker_on(self) -> None:
        """The same installation, with its backend worker (ADR 0402): it trusts the CA of
        Iki's certificate, and the public CAs this machine has for the external store."""
        roots = self.paths.root / install.PUBLIC_ROOTS
        roots.parent.mkdir(parents=True, exist_ok=True)
        roots.write_bytes(PUBLIC_ROOTS)
        self.secrets[install.WORKER_TOKEN] = {"token": b"iki_wreg_kinase"}
        self.secrets[install.WORKER_CA] = {"ca.crt": pem(self.ca[0]) + PUBLIC_ROOTS}
        self.values = [self.render_values(self.state())]

    def email_on(self, *, ca: bool = False) -> None:
        """The same installation, sending email through the institute's mail server."""
        state = self.state()
        state.settings |= {
            "email_server": f"smtp+tls://{SMTP}:587",
            "email_from": SENDER,
            "email_networks": ["192.0.2.96/29"],
        }
        state.steps["email"] = {"completed_at": "2026-11-02T09:20:00Z"}
        state.save(self.paths.state)
        self.secrets[install.EMAIL_SECRET] = {"url": self.mail_url(self.mail.password).encode()}
        if ca:
            self.secrets[install.EMAIL_CA] = {"ca.crt": b"the institute's mail CA"}
        self.values = [self.render_values(state)]

    @staticmethod
    def mail_url(password: str, *, host: str = SMTP, scheme: str = "smtp+tls") -> str:
        login = f"iki-mailer:{password}@" if password else ""
        port = {"smtp+tls": 587, "smtp+ssl": 465, "smtp": 25}[scheme]
        return f"{scheme}://{login}{host}:{port}"

    def email(self, password: str, *extra: str, **url: str) -> list[str]:
        """The options for a new email URL file, and the test message's address."""
        path = self.write(f"mail-{password or 'none'}.url", self.mail_url(password, **url))
        return ["--email-url-file", str(path), "--email-test-to", TO, *extra]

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
        if "--email-to" in command:
            problems += self.send(command[command.index("--email-to") + 1])
        lock = marker = None
        if "--lock" in command:
            lock = int(command[command.index("--lock") + 1]) in server.locks
        if "--marker" in command:
            marker = command[command.index("--marker") + 1] in server.markers
        return json.dumps({
            "schema_version": 1, "problems": problems, "lock_seen": lock, "marker_found": marker,
            "identity": {"deployment_id": server.deployment, "system_identifier": server.system},
        })  # fmt: skip

    def send(self, to: str) -> list[dict[str, str]]:
        """The test message, through the mail server the check's own values name."""
        email = self.checked["email"]
        url = urlsplit(self.secrets[email["existingSecret"]]["url"].decode())
        sender = email["from"].rpartition("<")[2].rstrip(">")
        if self.mail.answer:
            return [{"code": self.mail.answer, "detail": ""}]
        if url.password and url.password != self.mail.password:
            return [{"code": "email_login", "detail": "535"}]
        if sender not in self.mail.senders:
            return [{"code": "email_sender", "detail": "553"}]
        self.mail.sent.append(to)
        return []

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
    assert {"setting": "database.app_login", "before": "set", "after": "set"} in told["changes"]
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


def test_the_install_run_again_plans_the_mail_server_a_change_left(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.email_on(ca=True)
    ca = lab.write("mail-ca.pem", "the institute's new mail CA")
    assert lab.change("--email-ca-file", str(ca), "--email-test-to", TO) == 0
    lab.settled()
    assert lab.values[-1]["email"]["caSecret"]["name"] != install.EMAIL_CA
    args = install.Settings(**lab.state().settings).arguments()
    subject = install.Installer(args, package=lab.package, paths=lab.paths, runner=lab.host)
    subject._state = lab.state()
    monkeypatch.setattr(subject, "key_versions", dict)
    # A rerun compares its plan with the release: the same mail server and CA.
    assert subject.iki_values()["email"] == lab.values[-1]["email"]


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
    codes |= set(re.findall(r'"(email_[a-z_]+)"', text))
    stores = {"dns", "refused", "timeout", "no_tls", "dates", "name", "chain", "unexpected"}
    certificates = {"dates", "name", "chain", "unexpected"}
    assert codes | {f"store_{word}" for word in stores} | {
        f"email_{word}" for word in certificates
    } == set(change_settings.PROBLEMS) | set(install.EMAIL_PROBLEMS)
    settings = set(re.findall(r'"((?:database|files|https|email|scanning)\.[a-z_]+)"', text))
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


# --- File scanning ------------------------------------------------------------------------------


def test_the_scan_ceiling_and_what_happens_above_it_change_together(lab: Lab) -> None:
    # A lab whose BAM files outgrew the default 100 MiB ceiling.
    assert "scanner" not in lab.values[-1]["files"]
    assert lab.change("--scan-max-bytes", "536870912", "--scan-oversize-policy", "allow") == 0
    lab.settled()
    assert lab.values[-1]["files"]["scanner"] == {"maxBytes": 536870912, "oversizePolicy": "allow"}
    state = lab.state()
    assert (state.settings["scan_max_bytes"], state.settings["scan_oversize_policy"]) == (
        536870912, "allow",
    )  # fmt: skip
    assert state.plan["file_scanning"] == {
        "scanner": "ClamAV", "max_bytes": 536870912, "oversize_policy": "allow",
    }  # fmt: skip
    (told,) = lab.told
    assert told["changes"] == [
        {"setting": "scanning.max_bytes", "before": "104857600", "after": "536870912"},
        {"setting": "scanning.oversize_policy", "before": "refuse", "after": "allow"},
    ]
    assert "The largest file ClamAV scans, in bytes: 104857600 → 536870912" in lab.output
    assert "What happens to larger files: refuse → allow" in lab.output
    # Nothing outside the cluster is asked: no settings pod, no lock in the database.
    assert not lab.host.ran("exec", "check_settings")
    assert not lab.host.ran("logs", change_settings.HOLD)
    # A value Iki already uses changes nothing.
    assert lab.change("--scan-max-bytes", "536870912") == 0
    assert "already uses these settings" in lab.output
    assert lab.change("--scan-oversize-policy", "refuse") == 0
    lab.settled()
    assert lab.values[-1]["files"]["scanner"] == {"maxBytes": 536870912, "oversizePolicy": "refuse"}


def test_a_scan_change_that_iki_doesnt_come_up_with_is_undone(lab: Lab) -> None:
    lab.health = "Iki isn't ready."
    with pytest.raises(change_settings.UndoneError):
        lab.change("--scan-max-bytes", "268435456")
    assert "scanner" not in lab.values[-1]["files"]
    settings = install.Settings(**lab.state().settings)
    assert settings.scan_max_bytes == preflight.DEFAULT_SCAN_MAX_BYTES
    assert lab.state().change is None


def test_iki_on_this_machine_alone_is_asked_at_its_own_port(tmp_path: Path) -> None:
    """A personal Iki at http://localhost:PORT, where a change of its scanning is told
    whether it stayed available."""
    import http.server
    import threading
    from types import SimpleNamespace

    class Ready(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/healthz/ready" else 404)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ready) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        state = install.State.load(installation(tmp_path).state)
        assert state is not None
        settings = dataclasses.replace(
            install.Settings(**state.settings), loopback_port=server.server_address[1]
        )
        try:
            assert change_settings.ChangeSettings.answers(SimpleNamespace(settings=settings))  # type: ignore[arg-type]
        finally:
            server.shutdown()


@pytest.mark.parametrize("ceiling", ["0", "2147483648"])
def test_a_scan_ceiling_clamav_cant_take_is_refused(ceiling: str) -> None:
    with pytest.raises(SystemExit):
        install.parse_args(["change-settings", "--scan-max-bytes", ceiling])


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


@pytest.mark.parametrize("bundled", [False, True])
def test_the_worker_trusts_the_new_ca_and_restarts_with_it(lab: Lab, bundled: bool) -> None:
    if bundled:
        lab.bundled_store()
    lab.worker_on()
    other = authority("The institute's new CA")
    certificate, key = signed("new", other)
    ca = lab.write("new-ca.pem", pem(other[0]))
    assert lab.change(*certificate_options(lab, certificate, key), "--ca-file", str(ca)) == 0
    lab.settled()
    name = lab.state().secret_name(install.WORKER_CA)
    # A Secret of its own name, so the worker's pod starts again with it.
    assert name != install.WORKER_CA
    assert lab.values[-1]["backendWorkers"]["caSecret"]["name"] == name
    # The bundled store has Iki's certificate; an external one is on the public CAs.
    expected = pem(other[0]) + (b"" if bundled else PUBLIC_ROOTS)
    assert lab.secrets[name] == {"ca.crt": expected}


def test_a_renewed_certificate_from_the_same_ca_keeps_the_workers_trust(lab: Lab) -> None:
    lab.worker_on()
    certificate, key = signed("new", lab.ca)
    assert lab.change(*certificate_options(lab, certificate, key)) == 0
    lab.settled()
    assert lab.state().secret_name(install.WORKER_CA) == install.WORKER_CA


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
        lab.change(*lab.passwords("old", NEW), cut=14)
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


# --- Email --------------------------------------------------------------------------------------


def test_email_is_turned_on_once_a_test_message_went_through(lab: Lab) -> None:
    assert lab.change(*lab.email(lab.mail.password, "--email-from", SENDER,
                                 "--email-network", "192.0.2.96/29")) == 0  # fmt: skip
    lab.settled()
    assert lab.mail.sent == [TO]
    email = lab.values[-1]["email"]
    assert email["from"] == SENDER and email["allowPlaintext"] is False
    assert lab.secrets[email["existingSecret"]]["url"].decode().startswith("smtp+tls://iki-mailer")
    assert lab.values[-1]["networkPolicy"]["egress"]["email"] == {
        "ports": [587],
        "to": [{"ipBlock": {"cidr": "192.0.2.96/29"}}],
    }
    settings = lab.state().settings
    assert settings["email_server"] == f"smtp+tls://{SMTP}:587"
    (told,) = lab.told
    assert {"setting": "email.server", "before": None, "after": f"smtp+tls://{SMTP}:587"} in (
        told["changes"]
    )
    # A login where there was none, and networks where there were none: absent is null.
    assert {"setting": "email.login", "before": None, "after": "set"} in told["changes"]
    assert {"setting": "email.networks", "before": None, "after": "192.0.2.96/29"} in (
        told["changes"]
    )
    assert "The mail server: off → smtp+tls://smtp.institute.example.org:587" in lab.output
    assert "The mail server's login: set" in lab.output
    assert "The mail server's networks: none → 192.0.2.96/29" in lab.output
    # Nothing asked the database for a lock: its settings stayed.
    assert not lab.host.ran("logs", change_settings.HOLD)


@pytest.mark.parametrize(
    ("trouble", "message"),
    [
        ("password", "refused Iki's login"),
        ("sender", "refused the sender Iki <iki@kinase-lab.example.org>"),
        ("email_timeout", "there was no answer"),
        ("email_chain", "--email-ca-file"),
    ],
)
def test_a_mail_server_that_wouldnt_send_is_refused_before_iki_changes(
    lab: Lab, trouble: str, message: str
) -> None:
    if trouble == "password":
        lab.mail.password = SECRET + "mail-new"
    elif trouble == "sender":
        lab.mail.senders = {"noreply@institute.example.org"}
    else:
        lab.mail.answer = trouble
    refused(lab, message, *lab.email(SECRET + "mail-old", "--email-from", SENDER))
    assert not lab.mail.sent


def test_a_new_email_password_is_only_said_to_be_replaced(lab: Lab) -> None:
    lab.email_on()
    lab.mail.password = SECRET + "mail-new"
    assert lab.change(*lab.email(SECRET + "mail-new")) == 0
    lab.settled()
    (told,) = lab.told
    assert told["changes"] == [{"setting": "email.login", "before": "set", "after": "set"}]
    assert "The mail server's login: replaced" in lab.output
    assert lab.mail.sent == [TO]


def test_the_email_settings_in_use_can_be_checked_with_a_test_message(lab: Lab) -> None:
    lab.email_on()
    before = (lab.revision, dict(lab.secrets), lab.state())
    assert lab.change("--check", "--email-test-to", TO) == 0
    assert lab.mail.sent == [TO]
    assert "The settings Iki uses work." in lab.output
    assert (lab.revision, dict(lab.secrets), lab.state()) == before


def test_other_changes_keep_the_mail_server_as_it_is(lab: Lab) -> None:
    lab.email_on(ca=True)
    email = lab.values[-1]["email"]
    assert email["caSecret"]["name"] == install.EMAIL_CA
    kept = {name: lab.secrets[name] for name in (install.EMAIL_SECRET, install.EMAIL_CA)}
    lab.servers[OLD].password = SECRET + "new"
    assert lab.change(*lab.passwords("new")) == 0
    lab.settled()
    lab.keys.add(SECRET + "key-new")
    credentials = lab.write("new.json", lab.credentials("key-new"))
    assert lab.change("--object-credentials-file", str(credentials)) == 0
    lab.settled()
    # The same mail server, from the same Secrets, and no test message nobody asked for.
    assert lab.values[-1]["email"] == email
    assert {name: lab.secrets[name] for name in kept} == kept
    assert lab.mail.sent == []
    assert not any(c["setting"].startswith("email.") for t in lab.told for c in t["changes"])


def test_turning_email_off_removes_its_secrets_last(lab: Lab) -> None:
    lab.email_on(ca=True)
    assert lab.change("--no-email") == 0
    lab.settled()
    assert "email" not in lab.values[-1]
    assert "email" not in lab.values[-1]["networkPolicy"]["egress"]
    assert not {install.EMAIL_SECRET, install.EMAIL_CA} & set(lab.secrets)
    assert lab.state().settings.get("email_server") is None
    assert "email" not in lab.state().steps
    (told,) = lab.told
    assert told["changes"] == [
        {"setting": "email.server", "before": f"smtp+tls://{SMTP}:587", "after": None}
    ]
    assert "The mail server: smtp+tls://smtp.institute.example.org:587 → off" in lab.output
    # No test message: there is nothing left to send with.
    assert not lab.mail.sent
    assert lab.change("--no-email") == 0
    assert "already uses these settings" in lab.output


def test_a_relay_inside_the_network_takes_mail_unencrypted_and_says_so(lab: Lab) -> None:
    lab.email_on(ca=True)
    options = lab.email("", "--email-allow-plaintext", "--email-network", "192.0.2.80/29",
                        host="relay.institute.example.org", scheme="smtp")  # fmt: skip
    assert lab.change(*options) == 0
    lab.settled()
    email = lab.values[-1]["email"]
    assert email["allowPlaintext"] is True and "caSecret" not in email
    assert install.EMAIL_CA not in lab.secrets
    assert lab.values[-1]["networkPolicy"]["egress"]["email"]["ports"] == [25]
    assert change_settings.UNENCRYPTED in lab.output
    receipt = json.loads(Path(lab.state().changes[-1]["receipt"]["path"]).read_text())
    assert receipt["change"]["email_unencrypted"] == change_settings.UNENCRYPTED
    told = {c["setting"]: c for c in lab.told[0]["changes"]}
    assert told.keys() == {"email.server", "email.login", "email.ca", "email.networks"}
    assert told["email.login"] == {"setting": "email.login", "before": "set", "after": None}
    assert "The mail server's login: removed" in lab.output


@pytest.mark.parametrize(
    ("before", "after", "word"),
    [("", "mail-new", "set"), ("mail-old", "mail-new", "replaced"), ("mail-old", "", "removed")],
)
def test_a_mail_login_is_told_only_as_there_or_not(
    lab: Lab, before: str, after: str, word: str
) -> None:
    """Whatever the login does, the output, the receipt, the record and the audit event say
    whether there is one, and never what it is."""
    relay = {"host": "relay.institute.example.org", "scheme": "smtp"}
    plain = ["--email-allow-plaintext", "--email-network", "192.0.2.80/29"]

    def options(password: str) -> list[str]:
        if password:
            return lab.email(SECRET + password, "--email-from", SENDER)
        return lab.email("", "--email-from", SENDER, *plain, **relay)

    lab.mail.password = SECRET + before if before else ""
    assert lab.change(*options(before)) == 0
    lab.settled()
    lab.told.clear()
    lab.mail.password = SECRET + after if after else ""
    assert lab.change(*options(after)) == 0
    lab.settled()
    (told,) = lab.told
    (entry,) = [c for c in told["changes"] if c["setting"] == "email.login"]
    assert entry["before"] == ("set" if before else None)
    assert entry["after"] == ("set" if after else None)
    assert f"The mail server's login: {word}" in lab.output
    state = lab.state()
    receipt = Path(state.changes[-1]["receipt"]["path"]).read_text()
    record = lab.paths.state.read_text()
    for shown in (lab.output, receipt, record, json.dumps(lab.told)):
        assert SECRET not in shown and "iki-mailer" not in shown


def test_the_mail_servers_ca_is_kept_like_the_stores(lab: Lab) -> None:
    lab.email_on()
    ca = lab.write("mail-ca.pem", "the institute's new mail CA")
    assert lab.change("--email-ca-file", str(ca), "--email-test-to", TO) == 0
    lab.settled()
    email = lab.values[-1]["email"]
    assert lab.secrets[email["caSecret"]["name"]] == {"ca.crt": b"the institute's new mail CA"}
    (told,) = lab.told
    fingerprint = change_settings.fingerprint(b"the institute's new mail CA")
    assert told["changes"] == [{"setting": "email.ca", "before": None, "after": fingerprint}]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--email-from", SENDER], "--email-test-to"),
        (["--email-test-to", "priya@kinase-lab.example.org, ada@kinase-lab.example.org"],
         "one address"),
        (["--email-from", "iki@kinase-lab.example.org, ada@x.org", "--email-test-to", TO],
         "--email-from as one address"),
        (["--email-from", "Iki\r\nBcc: x@y.org <iki@x.org>", "--email-test-to", TO],
         "--email-from as one address"),
        (["--no-email", "--email-test-to", TO], "--no-email alone"),
        (["--email-allow-plaintext", "--email-test-to", TO], "smtp:// URL"),
    ],
)  # fmt: skip
def test_email_options_that_dont_hold_are_refused(
    capsys: pytest.CaptureFixture[str], options: list[str], message: str
) -> None:
    with pytest.raises(SystemExit):
        install.parse_args(["change-settings", *options])
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    ("url", "extra", "message"),
    [
        ("smtp://iki-mailer:do-not-show-x@relay.institute.example.org:25",
         ["--email-allow-plaintext"], "unencrypted"),
        ("smtp://relay.institute.example.org:25", [], "--email-allow-plaintext"),
        ("smtp+tls://smtp.institute.example.org:587", ["--email-allow-plaintext"],
         "only with an smtp:// URL"),
        ("smtps://smtp.institute.example.org", [], "must look like"),
        ("smtp+tls://iki-mailer@smtp.institute.example.org:587", [], "user:password"),
    ],
)  # fmt: skip
def test_a_mail_servers_url_that_would_leak_or_wouldnt_work_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    url: str,
    extra: list[str],
    message: str,
) -> None:
    path = private(tmp_path / "mail.url", url)
    with pytest.raises(SystemExit):
        install.parse_args(
            ["change-settings", "--email-url-file", str(path), "--email-test-to", TO, *extra]
        )
    err = capsys.readouterr().err
    assert message in err and "do-not-show" not in err


def test_a_plain_relay_needs_the_networks_it_is_in(lab: Lab) -> None:
    refused(lab, "Give --email-network",
            *lab.email("", "--email-from", SENDER, "--email-allow-plaintext",
                       host="relay.institute.example.org", scheme="smtp"))  # fmt: skip


def test_an_interrupted_email_change_finishes_when_its_run_again(lab: Lab) -> None:
    lab.email_on()
    lab.mail.password = SECRET + "mail-new"
    options = lab.email(SECRET + "mail-new", "--email-from", "iki-lab@kinase-lab.example.org")
    lab.mail.senders.add("iki-lab@kinase-lab.example.org")
    for _ in cuts(lab, lambda moment: lab.change(*options, cut=moment)):
        lab.no_secret()
        assert lab.change(*options) == 0
        lab.settled()
        assert lab.state().settings["email_from"] == "iki-lab@kinase-lab.example.org"
    lab.settled()


DRILL = Path(__file__).resolve().parents[1] / "installer-vm-settings.sh"


@pytest.mark.parametrize(
    ("count", "subject", "passes"),
    [(2, "Test email from", True), (3, "Test email from", False), (2, "[Iki] Email", False)],
)
def test_the_drill_counts_its_own_messages_whatever_iki_notifies(
    count: int, subject: str, passes: bool
) -> None:
    """Iki emails the owner its notifications, such as about its backups, at any time."""
    helpers = drill_functions("ours", "received")
    inbox = "\n".join([
        "owner@example.org\t[Iki] Email settings check",
        "owner@example.org\t[Kinase lab] Backups are on this machine's own disks",
        "owner@example.org\tTest email from iki-tasks-5c8fd on Tue, 22 Dec 2026",
    ])  # fmt: skip
    ran = subprocess.run(  # noqa: S603 - fixed argv
        ["/bin/bash", "-c", f"set -eu\nmail() {{ printf '%s\\n' \"$INBOX\"; }}\n{helpers}\n"
         'received tls "$1" "$2"', "drill", str(count), subject],
        env={"INBOX": inbox, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True,
        timeout=30, check=False,
    )  # fmt: skip
    assert (ran.returncode == 0) is passes, ran.stdout + ran.stderr
    assert "Iki's own notifications at the tls server: 1" in ran.stdout


def drill_functions(*names: str) -> str:
    script = DRILL.read_text()
    return "\n".join(
        re.search(rf"^{name}\(\) {{\n.*?^}}$", script, re.S | re.M).group(0)  # type: ignore[union-attr]
        for name in names
    )


def test_each_email_step_of_the_drill_is_told_and_the_drill_goes_on() -> None:
    """A failed step stops at its first failing command, the next steps still run, a step
    after one it builds on is marked as a possible knock-on, and the drill fails at the end."""
    program = "\n".join([
        "set -euo pipefail",
        "started=$SECONDS",
        "step() { echo \"== $*\"; }",
        "diagnose() { trap - ERR; echo diagnosed; }",
        "trap diagnose ERR",
        "email_results=()", "email_failed=0", "declare -A email_step_failed=()",
        drill_functions("email_step", "email_report"),
        "works() { echo works; }",
        "breaks() { false; echo 'not reached'; }",
        "email_step 1 '' 'Sends' works",
        "email_step 2 '' 'Refuses' breaks",
        "email_step 3 '2' 'Relays' breaks",
        "email_step 4 '' 'Turns off' works",
        "echo carried on",
        "if ! email_report; then echo 'drill failed'; exit 1; fi",
    ])  # fmt: skip
    ran = subprocess.run(  # noqa: S603 - fixed argv
        ["/bin/bash", "-c", program], env={"PATH": "/usr/bin:/bin"},
        capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    out = ran.stdout
    assert ran.returncode == 1, out + ran.stderr
    assert "not reached" not in out and "diagnosed" in out and "carried on" in out
    assert "  1 passed: Sends\n" in out and "  4 passed: Turns off\n" in out
    assert "  2 FAILED: Refuses\n" in out
    assert "  3 FAILED, maybe a knock-on of step 2: Relays\n" in out
    assert out.rstrip().endswith("drill failed")

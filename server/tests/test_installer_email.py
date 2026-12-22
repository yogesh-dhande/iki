"""The mail server check the single-machine installer asks Iki for (ADR 0393).

A kinase lab turns on email through the institute's mail server, which signs its certificate
with the institute's own CA and takes a login, and later through a relay inside its network
that takes mail from Iki's address without one. ``check_settings --email-to`` sends a test
message through Iki's own mail backend before Iki uses the settings; its report holds codes
and reply codes only, never the server's words or the login. The servers here are real:
Mailpit, with STARTTLS, TLS from the start, and plain SMTP.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command

from iki_server.core import installer_settings
from iki_server.notifications import mail

MAILPIT = (
    "axllent/mailpit:v1.35.1"
    "@sha256:1f1a10999bb1ff72519f4d2693b1e08d878dd90f3beeb6abb5ecf1889f960721"
)
SENDER = "Iki <iki@kinase-lab.example.org>"
TO = "priya@kinase-lab.example.org"
LOGIN = "iki-mailer"
#: Nothing the check reports or sends may hold this.
PASSWORD = "do-not-show-" + secrets.token_hex(8)


@dataclass
class Server:
    """A Mailpit container: its SMTP port on 127.0.0.1, and its API."""

    smtp: int
    api: str

    def messages(self) -> list[dict[str, Any]]:
        with urllib.request.urlopen(f"{self.api}/api/v1/messages", timeout=10) as response:  # noqa: S310 - the test's own container
            listed = json.load(response)["messages"]
        found = []
        for summary in listed:
            url = f"{self.api}/api/v1/message/{summary['ID']}"
            with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310
                found.append(json.load(response))
        return found

    def request(self, method: str, path: str, body: object = None) -> None:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(  # noqa: S310
            f"{self.api}{path}", data=data, method=method,
            headers={"Content-Type": "application/json"},
        )  # fmt: skip
        with urllib.request.urlopen(request, timeout=10):  # noqa: S310
            pass

    def clear(self) -> None:
        self.request("DELETE", "/api/v1/messages")


@dataclass
class Servers:
    ca: Path
    other_ca: Path
    starttls: Server
    tls: Server
    plain: Server


@pytest.fixture(scope="module")
def servers(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Servers]:
    from host_containers import HostContainer, free_ports

    fixture = tmp_path_factory.mktemp("mail")

    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], check=True, capture_output=True)  # noqa: S603, S607 - fixed argv

    for name in ("ca", "other-ca"):
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                "-nodes", "-days", "2", "-subj", f"/CN=Institute {name}",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                "-keyout", str(fixture / f"{name}.key"),
                "-out", str(fixture / f"{name}.crt"))  # fmt: skip
    openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
            "-subj", "/CN=localhost", "-keyout", str(fixture / "server.key"),
            "-out", str(fixture / "server.csr"))  # fmt: skip
    (fixture / "san.ext").write_text(
        "subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\n"
        "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
        "authorityKeyIdentifier=keyid,issuer\nsubjectKeyIdentifier=hash\n"
    )
    openssl("x509", "-req", "-in", str(fixture / "server.csr"), "-CA", str(fixture / "ca.crt"),
            "-CAkey", str(fixture / "ca.key"), "-CAcreateserial", "-days", "2",
            "-extfile", str(fixture / "san.ext"), "-out", str(fixture / "server.crt"))  # fmt: skip
    hashed = subprocess.run(  # noqa: S603 - fixed argv
        ["openssl", "passwd", "-apr1", PASSWORD],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (fixture / "auth").write_text(f"{LOGIN}:{hashed}\n")
    for path in (fixture, *fixture.iterdir()):
        path.chmod(0o755 if path.is_dir() else 0o644)
    tls = ["--smtp-tls-cert", "/mail/server.crt", "--smtp-tls-key", "/mail/server.key"]
    # Only the lab's own addresses take mail, as an institute's relay would.
    common = ["--smtp-allowed-recipients", r"@kinase-lab\.example\.org$", "--enable-chaos"]
    options = {
        "starttls": [*tls, "--smtp-require-starttls", "--smtp-auth-file", "/mail/auth", *common],
        "tls": [*tls, "--smtp-require-tls", "--smtp-auth-file", "/mail/auth", *common],
        "plain": common,
    }
    picked = iter(free_ports(len(options) * 2))
    ports = {name: (next(picked), next(picked)) for name in options}
    containers = [
        HostContainer(MAILPIT)
        .with_volume_mapping(str(fixture), "/mail", "ro")
        .with_command(
            ["--smtp", f"127.0.0.1:{smtp}", "--listen", f"127.0.0.1:{api}", *options[name]]
        )
        for name, (smtp, api) in ports.items()
    ]
    found = {name: Server(smtp, f"http://127.0.0.1:{api}") for name, (smtp, api) in ports.items()}
    for container in containers:
        container.start()
    try:
        deadline = time.monotonic() + 60
        for server in found.values():
            while True:
                try:
                    server.messages()
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.5)
        yield Servers(fixture / "ca.crt", fixture / "other-ca.crt", **found)
    finally:
        for container in containers:
            container.stop()


@pytest.fixture
def mailer(settings: Any, servers: Servers) -> Callable[..., Server]:
    """Iki's email settings, as the chart gives them a pod, for one of the servers."""

    def use(
        name: str,
        *,
        scheme: str = "smtp+tls",
        password: str = PASSWORD,
        ca: Path | None = None,
        login: bool = True,
        port: int | None = None,
    ) -> Server:
        server: Server = getattr(servers, name)
        settings.IKI_EMAIL_ENABLED = True
        settings.IKI_EMAIL_CA_FILE = str(servers.ca if ca is None else ca)
        settings.DEFAULT_FROM_EMAIL = SENDER
        settings.IKI_PUBLIC_URL = "https://iki.kinase-lab.example.org"
        settings.MAILERS = {
            "default": {
                "BACKEND": "iki_server.notifications.mail.EmailBackend",
                "OPTIONS": {
                    "host": "localhost",
                    "port": port or server.smtp,
                    "username": LOGIN if login else "",
                    "password": password if login else "",
                    "use_tls": scheme == "smtp+tls",
                    "use_ssl": scheme == "smtp+ssl",
                    "timeout": 5,
                },
            }
        }
        server.clear()
        server.request("PUT", "/api/v1/chaos", {})
        return server

    return use


def check(*options: str) -> dict[str, Any]:
    out = StringIO()
    call_command("check_settings", *options, stdout=out)
    report = json.loads(out.getvalue())
    assert report["schema_version"] == 1
    assert PASSWORD not in out.getvalue()
    return dict(report)


def codes(*options: str) -> list[str]:
    return [f"{found['code']}:{found['detail']}" for found in check(*options)["problems"]]


@pytest.mark.django_db
@pytest.mark.parametrize("scheme", ["smtp+tls", "smtp+ssl"])
def test_a_test_message_goes_through_the_institutes_mail_server_with_its_own_ca(
    mailer: Callable[..., Server], scheme: str, django_assert_num_queries: Any
) -> None:
    server = mailer("starttls" if scheme == "smtp+tls" else "tls", scheme=scheme)
    # Email alone asks the database nothing: an install checks it before Iki's tables exist.
    with django_assert_num_queries(0):
        assert codes("--email-to", TO, "--operator", "priya") == []
    (message,) = server.messages()
    assert message["Subject"] == "[Iki] Email settings check"
    assert message["From"]["Address"] == "iki@kinase-lab.example.org"
    assert [found["Address"] for found in message["To"]] == [TO]
    text = message["Text"]
    assert "https://iki.kinase-lab.example.org" in text and "priya" in text
    assert "installer" in text
    # Nothing about the server or the login.
    for word in ("localhost", "127.0.0.1", str(server.smtp), LOGIN, PASSWORD, "smtp"):
        assert word not in text


def test_a_relay_inside_the_network_takes_mail_without_a_login(
    mailer: Callable[..., Server],
) -> None:
    server = mailer("plain", scheme="smtp", login=False)
    assert codes("--email-to", TO, "--operator", "priya") == []
    assert len(server.messages()) == 1


@pytest.mark.parametrize(
    ("name", "use"),
    [
        ("starttls", {}),
        ("tls", {"scheme": "smtp+ssl"}),
        ("plain", {"scheme": "smtp", "login": False}),
    ],
)
def test_iki_sends_its_own_mail_the_way_the_check_sent_its_test_message(
    mailer: Callable[..., Server], name: str, use: dict[str, Any]
) -> None:
    # What an operator runs once the settings are in use, and how notifications are sent.
    server = mailer(name, **use)
    call_command("sendtestemail", TO, stdout=StringIO())
    (message,) = server.messages()
    assert [found["Address"] for found in message["To"]] == [TO]
    assert message["From"]["Address"] == "iki@kinase-lab.example.org"


@pytest.mark.parametrize(
    ("use", "expected"),
    [
        ({"password": "do-not-show-wrong"}, "email_login"),
        ({"ca": None, "public": True}, "email_chain"),
        ({"other_ca": True}, "email_chain"),
        ({"scheme": "smtp+ssl"}, "email_no_tls"),
        ({"name": "plain"}, "email_no_tls"),
        ({"name": "plain", "scheme": "smtp"}, "email_no_login"),
    ],
)
def test_what_stops_the_test_message_has_its_own_code(
    mailer: Callable[..., Server], servers: Servers, use: dict[str, Any], expected: str
) -> None:
    name = use.pop("name", "starttls")
    if use.pop("public", False):
        use["ca"] = Path("/etc/ssl/certs/ca-certificates.crt")
    if use.pop("other_ca", False):
        use["ca"] = servers.other_ca
    server = mailer(name, **use)
    (found,) = codes("--email-to", TO, "--operator", "priya")
    assert found.split(":")[0] == expected
    assert not server.messages()


def test_a_refused_sender_recipient_or_message_is_told_by_its_reply_code(
    mailer: Callable[..., Server],
) -> None:
    server = mailer("starttls")
    assert codes("--email-to", "someone@elsewhere.example.com") == ["email_recipient:550"]
    server.request("PUT", "/api/v1/chaos", {"Sender": {"ErrorCode": 553, "Probability": 100}})
    assert codes("--email-to", TO) == ["email_sender:553"]
    assert not server.messages()


def test_a_server_that_isnt_there_is_told_apart(
    mailer: Callable[..., Server], servers: Servers
) -> None:
    import socket

    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    mailer("starttls", port=port)
    assert codes("--email-to", TO) == ["email_refused:"]


def test_without_email_settings_the_check_says_so(settings: Any) -> None:
    settings.IKI_EMAIL_ENABLED = False
    assert codes("--email-to", TO) == ["email_off:"]


def test_iki_trusts_the_mail_servers_ca_instead_of_the_public_ones(
    settings: Any, servers: Servers
) -> None:
    settings.IKI_EMAIL_CA_FILE = str(servers.ca)
    context = mail.tls_context()
    subjects = [found["subject"] for found in context.get_ca_certs()]
    assert subjects == [((("commonName", "Institute ca"),),)]


def test_the_test_message_says_whose_iki_and_who_set_it(settings: Any) -> None:
    settings.IKI_PUBLIC_URL = "https://iki.kinase-lab.example.org/"
    message = installer_settings.test_message(TO, "priya")
    assert message.to == [TO]
    assert "Iki at https://iki.kinase-lab.example.org, while priya set them" in message.body

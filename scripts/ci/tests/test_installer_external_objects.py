"""An institution's S3 store behind the installer: its own CA and port, at install and at
upgrade. The store here is a small TLS server that keeps versions, which is all the
installer's readiness check asks of one."""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import ssl
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from deploy.installer import backup, install, upgrade
from test_installer_install import RELEASE, helm_template
from test_installer_upgrade import Host, candidate_package, installation, private


def authority(name: str) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, crl_sign=True,
                content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )  # fmt: skip
    return certificate, key


def pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


class Store:
    """An S3 store's signed PUT and GET of one key, with versions."""

    def __init__(self, directory: Path) -> None:
        self.ca, ca_key = authority("Kinase lab storage CA")
        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(UTC)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
            .issuer_name(self.ca.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        chain = directory / "store.pem"
        chain.write_bytes(
            pem(certificate)
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        versions: list[bytes] = []
        #: What the store answers the next PUTs instead: a status and body, "no version" for
        #: a 200 without a version, or "drop" to close the connection without an answer.
        self.replies: list[tuple[int, bytes] | str] = []
        self.puts = 0
        store = self

        class Handler(BaseHTTPRequestHandler):
            def do_PUT(self) -> None:
                store.puts += 1
                received = self.rfile.read(int(self.headers["Content-Length"]))
                reply = store.replies.pop(0) if store.replies else None
                if reply == "drop":
                    self.close_connection = True
                    return
                if isinstance(reply, tuple):
                    self.send_response(reply[0])
                    self.send_header("Content-Length", str(len(reply[1])))
                    self.end_headers()
                    self.wfile.write(reply[1])
                    return
                versions.append(received)
                self.send_response(200)
                if reply == "no version":
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_header("x-amz-version-id", str(len(versions)))
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                body = versions[int(self.path.rsplit("=", 1)[1]) - 1]
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_: Any) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.endpoint = f"https://localhost:{self.server.server_port}"

    def signed(self, command: tuple[str, ...], _: bytes | None) -> str:
        """What Iki's web pod signs for the readiness check."""
        version = re.search(r"'VersionId': '(\d+)'", command[-1])
        query = f"?versionId={version[1]}" if version else ""
        return json.dumps(f"{self.endpoint}/lab-iki-files/staging{query}")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    found = Store(tmp_path)
    thread = threading.Thread(target=found.server.serve_forever, daemon=True)
    thread.start()
    yield found
    found.server.shutdown()
    thread.join()
    found.server.server_close()


def external_objects(tmp_path: Path, endpoint: str, *extra: str) -> install.Paths:
    credentials = private(tmp_path / "s3.json", "{}")
    return installation(
        tmp_path, "--object-store", "external", "--bucket", "lab-iki-files",
        "--object-endpoint", endpoint, "--object-credentials-file", str(credentials), *extra,
    )  # fmt: skip


def upgrading(tmp_path: Path, paths: install.Paths, host: Host) -> upgrade.Upgrade:
    return upgrade.Upgrade(
        argparse.Namespace(ca_file=None),
        package=candidate_package(tmp_path),
        paths=paths,
        runner=host,
        out=io.StringIO(),
    )


def test_an_upgrade_checks_files_with_the_stores_own_ca(tmp_path: Path, store: Store) -> None:
    """The install's CA file may be long gone: the upgrade trusts the CA Iki's pods do."""
    host = Host()
    host.on("generate_presigned_url")(store.signed)
    trusted = base64.b64encode("# Clé de l'institut\n".encode() + pem(store.ca)).decode()
    host.on("get", "secret", "iki-files-ca")(json.dumps({"data": {"ca.crt": trusted}}))
    steps = upgrading(tmp_path, external_objects(tmp_path, store.endpoint), host).installer()
    assert steps.check_file_path() == {"signed_upload": "ok", "earlier_version": "ok"}


def s3_error(code: str) -> bytes:
    return (
        f"<?xml version='1.0'?><Error><Code>{code}</Code><Message>The key iki-secret-words "
        "was wrong</Message></Error>"
    ).encode()


@pytest.mark.parametrize(
    ("replies", "message", "puts"),
    [
        ([(403, s3_error("SignatureDoesNotMatch"))],
         "refused Iki's signed upload: HTTP 403 SignatureDoesNotMatch. Check that the store "
         "accepts signed URLs for the bucket lab-iki-files", 1),
        (["no version"], "kept no version. Turn on versioning for the bucket lab-iki-files", 1),
        ([(503, s3_error("SlowDown"))] * 3,
         "failed Iki's signed upload: HTTP 503 SlowDown, also after 2 retries. Check the "
         "store's health", 3),
        ([(502, b"<html>bad gateway</html>")] * 3, "upload: HTTP 502, also after 2 retries", 3),
        (["drop"] * 3, "couldn't reach the object store for its signed upload, also after 2 "
         "retries. Could not reach localhost over HTTPS", 3),
    ],
)  # fmt: skip
def test_what_stops_the_signed_upload_is_told_apart(
    tmp_path: Path, store: Store, monkeypatch: pytest.MonkeyPatch,
    replies: list[Any], message: str, puts: int,
) -> None:  # fmt: skip
    waits: list[float] = []
    monkeypatch.setattr("deploy.installer.install.time.sleep", waits.append)
    store.replies = list(replies)
    host = Host()
    host.on("generate_presigned_url")(store.signed)
    trusted = base64.b64encode(pem(store.ca)).decode()
    host.on("get", "secret", "iki-files-ca")(json.dumps({"data": {"ca.crt": trusted}}))
    steps = upgrading(tmp_path, external_objects(tmp_path, store.endpoint), host).installer()
    with pytest.raises(install.InstallError) as raised:
        steps.check_file_path()
    assert message in str(raised.value)
    # The store's own words never reach the operator; a refusal isn't asked again.
    assert "iki-secret-words" not in str(raised.value) and "bad gateway" not in str(raised.value)
    assert store.puts == puts
    assert waits == list(install.STORE_RETRY_DELAYS)[: puts - 1]


@pytest.mark.parametrize("blip", ["drop", (503, s3_error("ServiceUnavailable"))])
def test_a_store_that_blips_is_asked_again(
    tmp_path: Path, store: Store, monkeypatch: pytest.MonkeyPatch, blip: Any
) -> None:
    waits: list[float] = []
    monkeypatch.setattr("deploy.installer.install.time.sleep", waits.append)
    store.replies = [blip, blip]
    host = Host()
    host.on("generate_presigned_url")(store.signed)
    trusted = base64.b64encode(pem(store.ca)).decode()
    host.on("get", "secret", "iki-files-ca")(json.dumps({"data": {"ca.crt": trusted}}))
    steps = upgrading(tmp_path, external_objects(tmp_path, store.endpoint), host).installer()
    assert steps.check_file_path() == {"signed_upload": "ok", "earlier_version": "ok"}
    assert store.puts == 4 and waits == list(install.STORE_RETRY_DELAYS)


def test_a_store_whose_ca_iki_doesnt_trust_is_refused(
    tmp_path: Path, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, _ = authority("Another CA")
    host = Host()
    host.on("generate_presigned_url")(store.signed)
    trusted = base64.b64encode(pem(other)).decode()
    host.on("get", "secret", "iki-files-ca")(json.dumps({"data": {"ca.crt": trusted}}))
    paths = external_objects(tmp_path, store.endpoint)
    waits: list[float] = []
    monkeypatch.setattr("deploy.installer.install.time.sleep", waits.append)
    with pytest.raises(install.InstallError, match="CERTIFICATE_VERIFY_FAILED"):
        upgrading(tmp_path, paths, host).installer().check_file_path()
    # Trying again doesn't change a certificate.
    assert waits == []
    # Without a CA of its own, a store needs a public one's certificate.
    host.on("get", "secret", "iki-files-ca")((1, "NotFound"))
    with pytest.raises(install.InstallError, match="CERTIFICATE_VERIFY_FAILED"):
        upgrading(tmp_path, paths, host).installer().check_file_path()


@pytest.mark.parametrize(
    ("endpoint", "networks", "port"),
    [
        ("https://s3.kinase-lab.example.org:9000", ("10.30.0.5/32",), 9000),
        ("https://s3.kinase-lab.example.org:9000", (), 9000),
        ("https://s3.kinase-lab.example.org", ("10.30.0.5/32",), 443),
        ("https://s3.kinase-lab.example.org", (), 443),
    ],
)
def test_ikis_pods_reach_the_store_on_its_endpoints_port(
    tmp_path: Path, endpoint: str, networks: tuple[str, ...], port: int
) -> None:
    options = [part for cidr in networks for part in ("--object-network", cidr)]
    state = install.State.load(external_objects(tmp_path, endpoint, *options).state)
    assert state is not None
    values = install.iki_values(install.Settings(**state.settings), RELEASE, "lock", file_ca=False)
    [policy] = [
        doc
        for doc in helm_template(values, tmp_path)
        if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == "iki-object-storage"
    ]
    [rule] = policy["spec"]["egress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": port}]
    blocks = [peer["ipBlock"]["cidr"] for peer in rule["to"]]
    # Without networks of its own, the store is at a public address.
    assert blocks == (list(networks) or ["0.0.0.0/0", "::/0"])


@pytest.mark.parametrize("port", ["", "0", "65536", "s3"])
def test_an_endpoint_whose_port_isnt_one_is_refused(
    tmp_path: Path, port: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        external_objects(tmp_path, f"https://s3.kinase-lab.example.org:{port}")
    assert "Provide the object endpoint as an https:// origin." in capsys.readouterr().err


def test_the_drills_store_sizes_its_volumes_as_ikis_own_do() -> None:
    """SeaweedFS fits as many volumes as the free disk holds: with its 30 GB default, a
    drill host with little room had none left for the bucket, and every upload failed."""
    services = (Path(__file__).resolve().parents[1] / "installer-drill-services.sh").read_text()
    drill = set(re.findall(r"-(?:master\.volumeSizeLimitMB|volume\.max)=\d+", services))
    args = next(
        c["args"] for m in backup.restore_objects("seaweedfs@sha256:" + "c" * 64, "1Gi", "x")
        if m["kind"] == "Deployment" for c in m["spec"]["template"]["spec"]["containers"]
    )  # fmt: skip
    ours = {a for a in args if re.fullmatch(r"-(?:master\.volumeSizeLimitMB|volume\.max)=\d+", a)}
    assert drill == ours == {"-master.volumeSizeLimitMB=1024", "-volume.max=0"}

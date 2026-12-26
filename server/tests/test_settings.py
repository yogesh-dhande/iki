import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from iki_server import __version__

PROD_ENV = {
    "IKI_SECRET_KEY": "k" * 64 + "-not-a-real-secret-but-long-and-varied-0123456789",
    "IKI_ALLOWED_HOSTS": "iki.example.com",
    "IKI_ENVIRONMENT": "prod",
    "IKI_DATABASE_URL": "postgres://iki:pw@db.example.com:5432/iki",
    "IKI_ENCRYPTION_KEYS": "ZXhhbXBsZS1rZXktZm9yLXNldHRpbmdzLXRlc3RzLTE=",
    "DJANGO_SETTINGS_MODULE": "iki_server.settings",
}


def run_manage(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("IKI_", "DJANGO_"))}
    return subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "iki_server.manage", *args],
        env={**clean, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_production_settings_pass_djangos_deployment_checks() -> None:
    result = run_manage("check", "--deploy", "--fail-level", "WARNING", env=PROD_ENV)
    assert result.returncode == 0, result.stderr + result.stdout


@pytest.mark.parametrize(
    "missing", ["IKI_SECRET_KEY", "IKI_ALLOWED_HOSTS", "IKI_DATABASE_URL", "IKI_ENCRYPTION_KEYS"]
)
def test_required_settings_fail_fast(missing: str) -> None:
    env = {k: v for k, v in PROD_ENV.items() if k != missing}
    result = run_manage("check", env=env)
    assert result.returncode != 0
    assert missing in result.stderr


def test_invalid_encryption_keys_are_rejected() -> None:
    result = run_manage("check", env={**PROD_ENV, "IKI_ENCRYPTION_KEYS": "not-a-fernet-key"})
    assert result.returncode != 0
    assert "IKI_ENCRYPTION_KEYS: key 1 is not a Fernet key" in result.stderr


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"IKI_BUNDLE_SIGNING_KEY": "c2hvcnQ"}, "Bundle keys: The signing key is 5 bytes"),
        ({"IKI_BUNDLE_TRUSTED_KEYS": "staging=rsa:abc"}, "Bundle keys: A public key starts with"),
    ],
)
def test_invalid_bundle_keys_are_rejected(env: dict[str, str], expected: str) -> None:
    result = run_manage("check", env={**PROD_ENV, **env})
    assert result.returncode != 0
    assert expected in result.stderr


def test_the_public_hosts_length_is_one_a_signed_file_can_name() -> None:
    from org_world import LONGEST_HOST

    longest = run_manage("check", env={**PROD_ENV, "IKI_PUBLIC_URL": f"https://{LONGEST_HOST}/"})
    assert longest.returncode == 0, longest.stderr
    for host in ("a" + LONGEST_HOST, "admin:secret@iki.example.com", "iki.example.com:65536"):
        result = run_manage("check", env={**PROD_ENV, "IKI_PUBLIC_URL": f"https://{host}"})
        assert result.returncode != 0
        assert "IKI_PUBLIC_URL's host is at most 253 characters" in result.stderr


def test_cookies_use_host_prefixes_over_https() -> None:
    from django.conf import settings

    assert settings.SESSION_COOKIE_NAME == "__Host-iki_session"
    assert settings.CSRF_COOKIE_NAME == "__Host-iki_csrf"


def test_non_postgres_database_is_rejected() -> None:
    result = run_manage("check", env={**PROD_ENV, "IKI_DATABASE_URL": "sqlite:///db.sqlite3"})
    assert result.returncode != 0
    assert "must point at PostgreSQL" in result.stderr


def test_debug_is_off_and_https_on_by_default() -> None:
    from django.conf import settings

    assert settings.DEBUG is False
    assert settings.SECURE_SSL_REDIRECT is True
    assert settings.SESSION_COOKIE_SECURE is True
    assert settings.DATABASES["default"]["CONN_MAX_AGE"] == 0


def test_production_uses_the_connection_pool_and_verified_tls() -> None:
    code = (
        "from django.conf import settings as s; o = s.DATABASES['default']['OPTIONS'];"
        "assert o['pool'] and o['pool']['max_size'] == 10, o;"
        "assert o['sslmode'] == 'verify-full', o"
    )
    result = run_manage("shell", "-c", code, env=PROD_ENV)
    assert result.returncode == 0, result.stderr


@pytest.mark.django_db
def test_connections_never_jit_compile_their_plans() -> None:
    """A large project's permission filters make Postgres estimate a few-row query's cost
    in the millions, and it spent 3 s compiling the unread count that every page asks for
    (ADR 0381). Each pooled connection that compiled plans also kept growing, until the dev
    cluster's database ran out of memory."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SHOW jit")
        assert cursor.fetchone() == ("off",)


def test_the_web_app_dev_server_is_refused_over_https() -> None:
    result = run_manage("check", env={**PROD_ENV, "IKI_WEB_DEV_SERVER": "true"})
    assert result.returncode != 0
    assert "IKI_WEB_DEV_SERVER is for local development" in result.stderr
    local = {**PROD_ENV, "IKI_WEB_DEV_SERVER": "true", "IKI_HTTPS": "false"}
    assert run_manage("check", env=local).returncode == 0


def _email_settings(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return run_manage(
        "shell",
        "-c",
        "from django.conf import settings as s; "
        "o = s.MAILERS.get('default', {}).get('OPTIONS', {}); "
        "print(s.IKI_EMAIL_ENABLED, *(o.get(k) for k in ('host', 'port', 'use_tls', 'use_ssl', "
        "'username', 'password')), s.DEFAULT_FROM_EMAIL)",
        env={**PROD_ENV, **env},
    )


def test_email_is_off_until_configured() -> None:
    result = _email_settings({})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1].split()[0] == "False"
    assert "MAILERS" not in result.stderr


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "smtp+tls://AKIA%2Fx:p%40ss@email-smtp.eu-west-1.amazonaws.com",
            "True email-smtp.eu-west-1.amazonaws.com 587 True False AKIA/x p@ss "
            "Iki <iki@example.com>",
        ),
        (
            "smtp+ssl://u:p@smtp.example.com",
            "True smtp.example.com 465 False True u p Iki <iki@example.com>",
        ),
    ],
)
def test_email_needs_encryption_and_a_sender(url: str, expected: str) -> None:
    result = _email_settings({"IKI_EMAIL_URL": url, "IKI_EMAIL_FROM": "Iki <iki@example.com>"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == expected

    no_sender = _email_settings({"IKI_EMAIL_URL": url})
    assert no_sender.returncode != 0
    assert "IKI_EMAIL_FROM" in no_sender.stderr


def test_unencrypted_email_needs_an_explicit_choice() -> None:
    plain = {"IKI_EMAIL_URL": "smtp://relay.corp.example:25", "IKI_EMAIL_FROM": "iki@corp.example"}
    refused = _email_settings(plain)
    assert refused.returncode != 0
    assert "sends mail without encryption" in refused.stderr
    assert _email_settings({**plain, "IKI_EMAIL_ALLOW_PLAINTEXT": "true"}).returncode == 0
    assert _email_settings({**plain, "IKI_HTTPS": "false"}).returncode == 0
    # smtps:// means different things to different tools, so it's refused.
    ambiguous = _email_settings({**plain, "IKI_EMAIL_URL": "smtps://u:p@smtp.example.com"})
    assert ambiguous.returncode != 0
    assert "smtp+tls://" in ambiguous.stderr


def test_a_relay_that_trusts_by_address_needs_no_login_and_its_ca_is_a_file(
    tmp_path: Path,
) -> None:
    ca = tmp_path / "mail-ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    relay = {"IKI_EMAIL_URL": "smtp+tls://relay.corp.example", "IKI_EMAIL_FROM": "iki@corp.example"}
    result = _email_settings({**relay, "IKI_EMAIL_CA_FILE": str(ca)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1].split()[:5] == [
        "True", "relay.corp.example", "587", "True", "False"
    ]  # fmt: skip
    missing = _email_settings({**relay, "IKI_EMAIL_CA_FILE": str(tmp_path / "none.pem")})
    assert missing.returncode != 0
    assert "IKI_EMAIL_CA_FILE" in missing.stderr


def _plugins(tmp_path: Path, body: str) -> dict[str, str]:
    package = tmp_path / "iki_installed_plugins"
    package.mkdir()
    (package / "__init__.py").write_text(body + "APPS = []\n")
    return {**PROD_ENV, "PYTHONPATH": str(package.parent)}


def test_plugins_built_by_another_iki_are_refused(tmp_path: Path) -> None:
    env = _plugins(tmp_path, "IKI_VERSION = '0.0.9'\nLOCAL = False\n")
    result = run_manage("check", env=env)
    assert result.returncode != 0
    assert f"The plugins were built by Iki 0.0.9, but this is Iki {__version__}." in result.stderr


def test_plugins_built_by_this_iki_are_installed(tmp_path: Path) -> None:
    env = _plugins(tmp_path, f"IKI_VERSION = {__version__!r}\nLOCAL = False\n")
    result = run_manage("check", env=env)
    assert result.returncode == 0, result.stderr


def test_local_plugins_need_a_development_server(tmp_path: Path) -> None:
    env = _plugins(tmp_path, f"IKI_VERSION = {__version__!r}\nLOCAL = True\n")
    result = run_manage("check", env=env)
    assert result.returncode != 0
    assert "only for development" in result.stderr
    result = run_manage("check", env={**env, "IKI_ALLOW_LOCAL_PLUGINS": "true"})
    assert result.returncode == 0, result.stderr


def test_plugins_from_a_mirror_the_deployment_doesnt_name_are_refused(tmp_path: Path) -> None:
    mirror = "https://git.acme.example:8443/Mirrors/iki.git"
    env = _plugins(
        tmp_path, f"IKI_VERSION = {__version__!r}\nLOCAL = False\nMIRRORS = [{mirror!r}]\n"
    )
    result = run_manage("check", env=env)
    assert result.returncode != 0
    assert (
        f"The plugins were fetched from {mirror}, which this deployment doesn't name as a "
        "mirror of Iki's repository."
    ) in result.stderr
    for other in (
        "https://git.acme.example/8443/Mirrors/iki.git",
        "https://git.acme.example:8443/mirrors/iki.git",
        "ssh://git@git.acme.example:8443/Mirrors/iki.git",
    ):
        result = run_manage("check", env={**env, "IKI_PLUGIN_MIRRORS": other})
        assert result.returncode != 0
        assert f"The plugins were fetched from {mirror}" in result.stderr
    for named in (mirror, "https://GIT.acme.example:8443/Mirrors/iki/"):
        result = run_manage(
            "check", env={**env, "IKI_PLUGIN_MIRRORS": f"https://git.example/other,{named}"}
        )
        assert result.returncode == 0, (named, result.stderr)


def _located(location: dict[str, Any]) -> dict[str, str]:
    """The environment approving one location to register files from."""
    return {"IKI_FILES_REGISTER_LOCATIONS": json.dumps([{"teams": ["chemistry"], **location}])}


def _files_settings(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return run_manage(
        "shell",
        "-c",
        "from django.conf import settings as s; "
        "print(s.IKI_FILES_BUCKET or '-', s.IKI_FILES_MAX_UPLOAD_BYTES, "
        "' '.join(s.SECURE_CSP['connect-src']))",
        env={**PROD_ENV, **env},
    )


def test_pages_may_connect_to_the_file_store_and_nowhere_else() -> None:
    off = _files_settings({})
    assert off.returncode == 0, off.stderr
    assert off.stdout.splitlines()[-1] == f"- {100 * 1024**3} 'self'"
    aws = _files_settings({"IKI_FILES_BUCKET": "acme-iki", "IKI_FILES_REGION": "eu-west-1"})
    assert aws.stdout.splitlines()[-1].endswith(
        "'self' https://acme-iki.s3.eu-west-1.amazonaws.com"
    )
    compatible = _files_settings(
        {
            "IKI_FILES_BUCKET": "iki",
            "IKI_FILES_ENDPOINT_URL": "https://s3.internal:9000",
            "IKI_FILES_PUBLIC_ENDPOINT_URL": "https://files.example.com/s3",
            "IKI_FILES_MAX_UPLOAD_SIZE": "2GiB",
        }
    )
    assert (
        compatible.stdout.splitlines()[-1] == f"iki {2 * 1024**3} 'self' https://files.example.com"
    )


def test_register_locations_name_folders_and_whom_each_serves() -> None:
    given = [
        {"uri": "s3://lab-data/runs", "teams": ["chemistry", "biology", "chemistry"]},
        {"uri": "s3://archive", "projects": ["kinase-atlas"]},
    ]
    result = run_manage(
        "shell",
        "-c",
        "import json; from django.conf import settings as s; "
        "print(json.dumps(s.IKI_FILES_REGISTER_LOCATIONS))",
        env={**PROD_ENV, "IKI_FILES_REGISTER_LOCATIONS": json.dumps(given)},
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == [
        {"uri": "s3://lab-data/runs/", "teams": ["biology", "chemistry"], "projects": []},
        {"uri": "s3://archive/", "teams": [], "projects": ["kinase-atlas"]},
    ]


def test_bucket_aliases_name_where_each_buckets_objects_are_now() -> None:
    result = run_manage(
        "shell",
        "-c",
        "from django.conf import settings as s; print(s.IKI_FILES_BUCKET_ALIASES)",
        env={
            **PROD_ENV,
            "IKI_FILES_BUCKET_ALIASES": "iki-files-use1=iki-files-usw2, lab-data=lab-data-dr",
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == (
        "{'iki-files-use1': 'iki-files-usw2', 'lab-data': 'lab-data-dr'}"
    )


def test_image_registry_aliases_name_where_each_repositorys_images_are_now() -> None:
    src = "us-central1-docker.pkg.dev/lost-project/iki-prod-plugins"
    mirror = "us-central1-docker.pkg.dev/recovery-project/iki-prod-recovery-images"
    result = run_manage(
        "shell",
        "-c",
        "from django.conf import settings as s; print(s.IKI_IMAGE_REGISTRY_ALIASES)",
        env={
            **PROD_ENV,
            "IKI_IMAGE_REGISTRY_ALIASES": (
                f"{src}={mirror}, localhost:5000/lab=registry.lab.example"
            ),
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == str(
        {src: mirror, "localhost:5000/lab": "registry.lab.example"}
    )


@pytest.mark.parametrize(
    ("aliases", "message"),
    [
        ("ghcr.io/acme", "isn't two repository prefixes"),
        ("ghcr.io/acme=ghcr.io/acme", "isn't two repository prefixes"),
        # A whole reference, a tag or a digest, isn't a prefix.
        ("ghcr.io/acme/tools:1.0=mirror.example/acme", "isn't two repository prefixes"),
        (f"ghcr.io/acme@sha256:{'a' * 64}=mirror.example/acme", "isn't two repository prefixes"),
        # Docker reads a first component without a dot as a path on Docker Hub.
        ("acme/tools=mirror.example/acme", "isn't two repository prefixes"),
        ("https://ghcr.io/acme=mirror.example/acme", "isn't two repository prefixes"),
        ("GHCR.io/acme=mirror.example/acme", "isn't two repository prefixes"),
        (
            "ghcr.io/acme=mirror.example/a, ghcr.io/acme=mirror.example/b",
            "names ghcr.io/acme twice",
        ),
    ],
)
def test_image_registry_aliases_are_checked(aliases: str, message: str) -> None:
    result = run_manage(
        "shell",
        "-c",
        "from django.conf import settings as s; print(s.IKI_IMAGE_REGISTRY_ALIASES)",
        env={**PROD_ENV, "IKI_IMAGE_REGISTRY_ALIASES": aliases},
    )
    assert result.returncode != 0
    assert message in result.stderr


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"IKI_FILES_ENDPOINT_URL": "http://s3.internal:9000"}, "files would travel unencrypted"),
        ({"IKI_FILES_ENDPOINT_URL": "s3.internal:9000"}, "must be a URL"),
        (
            {"IKI_FILES_WORKER_ENDPOINT_URL": "http://seaweedfs:8333"},
            "IKI_FILES_WORKER_ENDPOINT_URL is plain HTTP",
        ),
        ({"IKI_FILES_MAX_UPLOAD_SIZE": "lots"}, "IKI_FILES_MAX_UPLOAD_SIZE must be a size"),
        ({"IKI_FILES_SCAN_MAX_SIZE": "-10"}, "IKI_FILES_SCAN_MAX_SIZE must be a size"),
        ({"IKI_FILES_SCAN_MAX_SIZE": "2GiB"}, "must be below 2 GiB with clamd"),
        ({"IKI_FILES_SCAN_OVERSIZE_POLICY": "ignore"}, "IKI_FILES_SCAN_OVERSIZE_POLICY must be"),
        ({"IKI_FILES_SCANNER": ""}, "IKI_FILES_SCANNER must be a dotted path"),
        ({"IKI_CLAMD_PORT": "70000"}, "IKI_CLAMD_PORT must name a TCP endpoint"),
        ({"IKI_CLAMD_TIMEOUT_SECONDS": "0"}, "IKI_CLAMD_TIMEOUT_SECONDS must be positive"),
        ({"IKI_FILES_REGISTER_LOCATIONS": "s3://lab-data/runs/"}, "must be a JSON list"),
        ({"IKI_FILES_REGISTER_LOCATIONS": '["s3://lab-data/runs/"]'}, "must be a JSON list"),
        (_located({"uri": "lab-data/runs"}), "isn't a location such as"),
        (_located({"uri": "s3://Lab_Data/"}), "isn't a location such as"),
        (_located({"uri": "s3://lab/runs/../"}), "can't contain `..`"),
        (_located({"uri": "s3://lab/runs/", "team": ["chemistry"]}), "isn't a location such as"),
        (_located({"uri": "s3://lab/runs/", "teams": "chemistry"}), "teams must be a list"),
        (_located({"uri": "s3://lab/runs/", "projects": ["Kinase Atlas"]}), "projects must be"),
        (_located({"uri": "s3://lab/runs/", "teams": []}), "serves no one"),
        # Iki's own files, under their name or an alias's, are never registered in place.
        (_located({"uri": "s3://iki/runs/", "teams": ["chemistry"]}), "Iki's own files bucket"),
        (
            {
                "IKI_FILES_BUCKET_ALIASES": "iki-files-use1=iki",
                **_located({"uri": "s3://iki-files-use1/", "teams": ["chemistry"]}),
            },
            "Iki's own files bucket",
        ),
        ({"IKI_FILES_BUCKET_ALIASES": "iki-files-use1"}, "isn't two buckets"),
        ({"IKI_FILES_BUCKET_ALIASES": "iki-files=iki-files"}, "isn't two buckets"),
        ({"IKI_FILES_BUCKET_ALIASES": "s3://old=new-bucket"}, "isn't two buckets"),
    ],
)
def test_file_storage_settings_are_checked(env: dict[str, str], message: str) -> None:
    result = _files_settings({"IKI_FILES_BUCKET": "iki", **env})
    assert result.returncode != 0
    assert message in result.stderr


def _ca() -> tuple[str, str]:
    """A deployment's own CA, as `openssl req -x509` makes one: its certificate and its
    private key, each in PEM."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Acme internal CA")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return (
        certificate.public_bytes(serialization.Encoding.PEM).decode(),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    )


CA_PEM, CA_KEY = _ca()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (None, "IKI_RUNS_VM_CA_FILE: no file at"),
        ("not a certificate", "holds no PEM certificate"),
        (CA_PEM * 20, "holds more than 8 KiB: give the deployment's own CA certificates"),
        # A certificate and its key in one file, as a load balancer takes them.
        (CA_PEM + CA_KEY, "holds PRIVATE KEY besides certificates: give the CA's certificates"),
        (CA_KEY.replace("PRIVATE KEY", "EC PRIVATE KEY") + CA_PEM, "holds EC PRIVATE KEY"),
        (CA_PEM + CA_KEY.split("-----END")[0], "holds a PEM block that isn't whole"),
        (
            "-----BEGIN CERTIFICATE-----\nMIIBdeployment\n-----END CERTIFICATE-----\n",
            "certificate 1 can't be read",
        ),
    ],
)
def test_the_vm_tiers_ca_is_a_few_pem_certificates(
    tmp_path: Path, text: str | None, message: str
) -> None:
    ca = tmp_path / "ca.crt"
    if text is not None:
        ca.write_text(text)
    result = run_manage("check", env={**PROD_ENV, "IKI_RUNS_VM_CA_FILE": str(ca)})
    assert result.returncode != 0
    assert message in result.stderr
    # Nothing of the key is ever said.
    body = "".join(CA_KEY.splitlines()[1:-1])
    assert body[:40] not in result.stderr


def test_the_vm_tiers_ca_is_taken(tmp_path: Path) -> None:
    ca = tmp_path / "ca.crt"
    ca.write_text(CA_PEM)
    result = run_manage("check", env={**PROD_ENV, "IKI_RUNS_VM_CA_FILE": str(ca)})
    assert result.returncode == 0, result.stderr

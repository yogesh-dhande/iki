"""Transport policy for recovery-owned PostgreSQL connections."""

from __future__ import annotations

import base64
import binascii
from hashlib import sha256
from ipaddress import ip_address, ip_network
from pathlib import Path, PurePosixPath
from socket import getaddrinfo
from typing import TYPE_CHECKING

import psycopg
from django.db import connections
from psycopg.conninfo import conninfo_to_dict, make_conninfo

if TYPE_CHECKING:
    from psycopg import Connection

_PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_CLOUD_PASSWORD_FLAGS = {
    "aws": ("rds.accepted_password_auth_method", frozenset({"scram"})),
    "gcp": ("cloudsql.allow_passwordless_local_connections", frozenset({"off"})),
}


def check_password(password: str) -> None:
    """Require the unpadded URL-safe encoding used for generated publisher credentials."""
    try:
        clear = base64.b64decode(
            password + "=" * (-len(password) % 4), altchars=b"-_", validate=True
        )
    except (ValueError, binascii.Error):
        clear = b""
    if len(clear) < 32 or base64.urlsafe_b64encode(clear).decode().rstrip("=") != password:
        raise ValueError("Use a generated publisher password of at least 32 random bytes.")


def pinned_ca(path: str, expected: str) -> None:
    if not PurePosixPath(path).is_absolute() or len(expected) != 64:
        raise ValueError("Supply the absolute server CA path and its pinned SHA-256.")
    try:
        matches = sha256(Path(path).read_bytes()).hexdigest() == expected
    except OSError:
        matches = False
    if not matches:
        raise ValueError("The PostgreSQL server CA file does not match its pinned SHA-256.")


def require_operator(using: str) -> None:
    """Check the live Iki connection and its artifact pin before using recovery controls."""
    wrapper = connections[using]
    options = wrapper.get_connection_params()
    if options.get("sslmode") != "verify-full" or options.get("channel_binding") != "require":
        raise ValueError(
            "Recovery commands need hostname verification and required channel binding."
        )
    pinned_ca(
        str(options.get("sslrootcert") or ""),
        wrapper.settings_dict.get("IKI_SSLROOTCERT_SHA256", ""),
    )
    wrapper.ensure_connection()


def publisher_options(conninfo: str) -> dict[str, str | int | None]:
    try:
        options = conninfo_to_dict(conninfo)
    except psycopg.Error:
        raise ValueError("Supply a valid publisher connection string.") from None
    rootcert = options.get("sslrootcert")
    if (
        options.get("sslmode") != "verify-full"
        or options.get("channel_binding") != "require"
        or options.get("require_auth") != "scram-sha-256"
        or not isinstance(rootcert, str)
        or not PurePosixPath(rootcert).is_absolute()
    ):
        raise ValueError(
            "The publisher connection needs hostname verification, a pinned CA file, "
            "required channel binding and SCRAM-SHA-256."
        )
    return options


def private_publisher(host: str, hostaddr: str = "") -> None:
    if not host or "," in host or "," in hostaddr:
        raise ValueError("Supply one private publisher endpoint.")
    try:
        addresses = {hostaddr} if hostaddr else {info[4][0] for info in getaddrinfo(host, None)}
        if addresses and all(
            any(ip_address(address) in net for net in _PRIVATE) for address in addresses
        ):
            return
    except (OSError, ValueError):
        pass
    raise ValueError("The publisher endpoint must resolve only to private VPC or PSC addresses.")


def check_source(connection: Connection, provider: str | None) -> None:
    """Check server policy after libpq has required a successful SCRAM-PLUS exchange."""
    flag, allowed = _CLOUD_PASSWORD_FLAGS.get(
        provider or "", ("password_encryption", frozenset({"scram-sha-256"}))
    )
    result = connection.execute(
        "SELECT current_setting('password_encryption'), current_setting(%s, true)", (flag,)
    ).fetchone()
    if result is None or result[0] != "scram-sha-256" or result[1] not in allowed:
        raise ValueError("The publisher database must enforce its SCRAM password settings.")


def check_publisher(conninfo: str, *, ca_sha256: str, provider: str | None) -> None:
    """Prove the exact publisher credential over the pinned management connection."""
    options = publisher_options(conninfo)
    pinned_ca(str(options["sslrootcert"]), ca_sha256)
    password = options.get("password")
    if not isinstance(password, str):
        raise ValueError("Supply the dedicated publisher password.")
    check_password(password)
    if provider:
        private_publisher(str(options.get("host") or ""), str(options.get("hostaddr") or ""))
    try:
        secured = make_conninfo(conninfo, connect_timeout=5, gssencmode="disable")
        with psycopg.connect(secured, autocommit=True) as conn:
            check_source(conn, provider)
    except psycopg.Error:
        raise ValueError("The publisher did not accept the verified SCRAM connection.") from None

"""Installer probe, executed inside a short-lived web pod before migration.

Return only a fixed result or SQLSTATE. Even the exception text can contain
credentials. A connection is enough: no schema or privileges on tables yet.
"""

from __future__ import annotations

import os
import socket
import ssl
import sys
import time
from urllib.parse import urlsplit

import psycopg


def certificate_failure(uri: str, ca: str) -> str:
    """libpq can report only 'certificate verify failed'. Repeat the TLS
    handshake without credentials to get OpenSSL's specific verification code.
    """
    parts = urlsplit(uri)
    context = ssl.create_default_context(cafile=ca)
    if not parts.hostname:
        return "unexpected"
    try:
        with socket.create_connection((parts.hostname, parts.port or 5432), timeout=5) as sock:
            sock.sendall(bytes.fromhex("00000008 04d2162f"))  # PostgreSQL SSLRequest
            if sock.recv(1) == b"S":
                context.wrap_socket(sock, server_hostname=parts.hostname).close()
    except ssl.SSLCertVerificationError as error:
        if error.verify_code in {9, 10}:
            return "dates"
        if error.verify_code in {62, 64}:
            return "name"
        if error.verify_code in {2, 18, 19, 20, 21, 27}:
            return "chain"
    except OSError:
        pass
    return "unexpected"


def failure(error: psycopg.Error, uri: str, ca: str) -> str:
    # libpq often has no SQLSTATE when establishing a connection.
    message = str(error).lower()
    code = error.sqlstate or ""
    if code.startswith("28") or any(
        phrase in message
        for phrase in ("password authentication failed", "no password supplied", "pg_hba.conf")
    ):
        return "auth"
    if code:
        return "unexpected " + code
    if "could not translate host name" in message or "failed to resolve host" in message:
        return "dns"
    if "server does not support ssl" in message:
        return "no_tls"
    if "does not match host name" in message:
        return "name"
    if "certificate verify failed" in message:
        return certificate_failure(uri, ca)
    if "connection refused" in message:
        return "refused"
    if any(s in message for s in ("timeout", "timed out", "no route", "network is unreachable")):
        return "timeout"
    return "unexpected"


def wait_for_policy(resolver: str) -> None:
    """Pod readiness can precede the k3s rules. Require DNS over TCP to work
    and the same resolver's metrics listener to be blocked. The host checks
    that the listener is live on either side of this test.
    """
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            socket.create_connection((resolver, 53), timeout=1).close()
        except OSError:
            pass
        else:
            try:
                socket.create_connection((resolver, 9153), timeout=1).close()
            except (ConnectionRefusedError, TimeoutError):
                return
        time.sleep(0.25)
    raise TimeoutError


def check(resolver: str) -> str:
    wait_for_policy(resolver)
    uri = os.environ["IKI_DATABASE_URL"]
    ca = os.environ["IKI_DB_SSLROOTCERT"]
    try:
        psycopg.connect(
            uri, connect_timeout=5, sslmode="verify-full", sslrootcert=ca, gssencmode="disable"
        ).close()
    except psycopg.Error as error:
        return failure(error, uri, ca)
    return "ok"


if __name__ == "__main__":
    try:
        print(check(sys.argv[1]))  # noqa: T201 - the installer reads this single token
    except Exception:
        raise SystemExit(1) from None

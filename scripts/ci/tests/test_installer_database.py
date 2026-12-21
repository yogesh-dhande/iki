"""The installer sees only a result token, never a libpq diagnostic."""

from __future__ import annotations

import socket
import ssl
from unittest.mock import MagicMock

import psycopg
import pytest

from iki_server import database_check

URI = "postgresql://runtime:secret@pg.test/lab?sslmode=disable"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("Connection refused", "refused"),
        ("connection timeout expired", "timeout"),
        ("No route to host", "timeout"),
        ("failed to resolve host 'pg.test'", "dns"),
        ("could not translate host name", "dns"),
        ('server certificate for "other" does not match host name "pg.test"', "name"),
        ("server does not support SSL, but SSL was required", "no_tls"),
        ("password authentication failed for user", "auth"),
        ("no pg_hba.conf entry for host", "auth"),
        ("something else", "unexpected"),
    ],
)
def test_only_the_failure_category_leaves_the_pod(
    monkeypatch: pytest.MonkeyPatch, error: str, expected: str
) -> None:
    monkeypatch.setenv("IKI_DATABASE_URL", URI)
    monkeypatch.setenv("IKI_DB_SSLROOTCERT", "/ca")
    connect = MagicMock(side_effect=psycopg.OperationalError(f"{error}: {URI}"))
    monkeypatch.setattr(psycopg, "connect", connect)
    assert database_check.check() == expected
    connect.assert_called_once_with(
        URI, sslmode="verify-full", sslrootcert="/ca", connect_timeout=5, gssencmode="disable"
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [(20, "chain"), (9, "dates"), (10, "dates"), (62, "name"), (99, "unexpected")],
)
def test_certificate_failures_use_openssls_verification_result(
    monkeypatch: pytest.MonkeyPatch, code: int, expected: str
) -> None:
    context = MagicMock()
    error = ssl.SSLCertVerificationError()
    error.verify_code = code
    context.wrap_socket.side_effect = error
    sock = MagicMock()
    sock.recv.return_value = b"S"
    monkeypatch.setattr(ssl, "create_default_context", lambda **_: context)
    connection = MagicMock()
    connection.__enter__.return_value = sock
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: connection)
    failure = psycopg.OperationalError("SSL error: certificate verify failed")
    assert database_check.failure(failure, URI, "/ca") == expected
    sock.sendall.assert_called_once_with(bytes.fromhex("0000000804d2162f"))

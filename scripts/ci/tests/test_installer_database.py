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
    monkeypatch.setattr(database_check, "wait_for_policy", lambda _: None)
    monkeypatch.setenv("IKI_DATABASE_URL", URI)
    monkeypatch.setenv("IKI_DB_SSLROOTCERT", "/ca")
    connect = MagicMock(side_effect=psycopg.OperationalError(f"{error}: {URI}"))
    monkeypatch.setattr(psycopg, "connect", connect)
    assert database_check.check("10.42.0.2") == expected
    connect.assert_called_once_with(
        URI, sslmode="verify-full", sslrootcert="/ca", connect_timeout=5, gssencmode="disable",
        options="-c jit=off", autocommit=True,
    )  # fmt: skip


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


def test_probe_waits_until_only_dns_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = MagicMock(
        side_effect=[MagicMock(), MagicMock(), MagicMock(), ConnectionRefusedError()]
    )
    monkeypatch.setattr(socket, "create_connection", attempts)
    database_check.wait_for_policy("10.42.0.2")
    assert [call.args[0][1] for call in attempts.call_args_list] == [53, 9153, 53, 9153]


def test_probe_never_connects_if_egress_remains_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "create_connection", MagicMock())
    monkeypatch.setattr("time.monotonic", MagicMock(side_effect=[0, 1, 61]))
    connect = MagicMock()
    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(TimeoutError):
        database_check.check("10.42.0.2")
    connect.assert_not_called()

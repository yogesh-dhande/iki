"""Installer probe, executed inside a short-lived web pod before migration.

Return only a fixed result or SQLSTATE. Even the exception text can contain
credentials. The database may still be empty: check the connections and the server,
not the schema or privileges on tables.

``hold KEY`` is the other half of a change of address (ADR 0393): a pod with Iki's present
connections takes a lock in the database Iki uses now and keeps it, so that a pod with the
new ones can tell whether it reached the same database.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import secrets
import signal
import socket
import ssl
import sys
import time
from collections.abc import Iterator
from typing import Any, LiteralString
from urllib.parse import urlsplit

import psycopg

from iki_server.core.postgresql.version import SUPPORTED_POSTGRES_MAJORS

#: What Iki's own connections ask the server for (settings.DATABASES).
STARTUP_OPTIONS = "-c jit=off"
#: The connections a check can be given besides the app role's, by what they are.
OTHER_ROLES = {
    "migrator": "IKI_DATABASE_MIGRATOR_URL",
    "preflight": "IKI_DATABASE_PREFLIGHT_URL",
}
#: How long ``hold`` keeps its lock if nobody removes its pod.
HOLD_SECONDS = 1800
HOLD_ATTEMPTS = 3


def connect(uri: str, ca: str) -> psycopg.Connection[tuple[Any, ...]]:
    return psycopg.connect(
        uri,
        connect_timeout=5,
        sslmode="verify-full",
        sslrootcert=ca,
        gssencmode="disable",
        options=STARTUP_OPTIONS,
        autocommit=True,
    )


def verification_failure(error: ssl.SSLCertVerificationError) -> str:
    if error.verify_code in {9, 10}:
        return "dates"
    if error.verify_code in {62, 64}:
        return "name"
    if error.verify_code in {2, 18, 19, 20, 21, 27}:
        return "chain"
    return "unexpected"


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
        return verification_failure(error)
    except OSError:
        pass
    return "unexpected"


def failure(error: psycopg.Error, uri: str, ca: str) -> str:
    # libpq often has no SQLSTATE when establishing a connection.
    message = str(error).lower()
    code = error.sqlstate or ""
    if any(phrase in message for phrase in ("unsupported startup parameter", "statement pooling")):
        return "pooler"
    if "server login" in message:  # A pooler's, about its own connections.
        return "behind"
    if code.startswith("28") or any(
        phrase in message
        for phrase in ("password authentication failed", "no password supplied", "pg_hba.conf")
    ):
        return "auth"
    # Dropped, renamed, or closed to connections by its operator.
    if (
        code in {"3D000", "55000"}
        or "not currently accepting connections" in message
        or ("database" in message and ("does not exist" in message or "no such" in message))
    ):
        return "no_database"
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


def one(connection: psycopg.Connection[tuple[Any, ...]], sql: LiteralString, *values: Any) -> Any:  # noqa: ANN401
    row = connection.execute(sql, values).fetchone()
    return row[0] if row else None


@contextlib.contextmanager
def deadline(seconds: int) -> Iterator[None]:
    """PostgreSQL's own timeouts don't count time spent waiting for a pooler's session."""

    def stop(signum: int, frame: object) -> None:
        raise TimeoutError

    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def keeps_sessions(uri: str, ca: str) -> bool:
    """Whether each connection keeps one session of the server's, as LISTEN and Iki's
    session locks need. A pooler in transaction mode lends a connection any session, for one
    transaction at a time: with the first connection's session lent to a second, the first
    comes back on another, without the lock it took."""
    key = secrets.randbits(62)
    # Closed, not committed: a connection the deadline interrupted still has its statement.
    with (
        contextlib.closing(connect(uri, ca)) as first,
        contextlib.closing(connect(uri, ca)) as second,
    ):
        try:
            with deadline(20):
                sessions = {
                    one(first, "SELECT pg_backend_pid()"),
                    one(first, "SELECT pg_backend_pid() FROM pg_advisory_lock(%s)", key),
                }
                with second.transaction():
                    second.execute("SELECT 1")
                    sessions.add(one(first, "SELECT pg_backend_pid()"))
                    released = one(first, "SELECT pg_advisory_unlock(%s)", key)
            return len(sessions) == 1 and bool(released)
        except TimeoutError:
            # A pooler with one session to lend, which the second connection has.
            return False
        finally:
            # A pooler keeps the session the lock is on, whichever connection has it now.
            for connection in (first, second):
                with contextlib.suppress(psycopg.Error):
                    connection.execute("SELECT pg_advisory_unlock_all()")


def server_problem(uri: str, ca: str) -> str:
    """Why Iki can't run on the server it reached, or nothing."""
    with connect(uri, ca) as connection:
        major = connection.info.server_version // 10000
        if major not in SUPPORTED_POSTGRES_MAJORS:
            return f"version {major}"
        if one(connection, "SELECT pg_is_in_recovery()"):
            return "replica"
    return "" if keeps_sessions(uri, ca) else "pooler"


def check(resolver: str) -> str:
    wait_for_policy(resolver)
    uri = os.environ["IKI_DATABASE_URL"]
    ca = os.environ["IKI_DB_SSLROOTCERT"]
    try:
        problem = server_problem(uri, ca)
    except psycopg.Error as error:
        problem = failure(error, uri, ca)
    if problem:
        return problem
    for role, variable in OTHER_ROLES.items():
        other = os.environ.get(variable)
        if not other:
            continue
        try:
            connect(other, ca).close()
        except psycopg.Error as error:
            return f"{role} {failure(error, other, ca)}"
    return "ok"


def hold(key: int) -> None:
    """Take the lock with the first of ``IKI_HOLD_URL_0``, ``_1``, ... that connects, in a
    transaction left open, so that it stays on one session behind any pooler. Says ``held``
    with which, or why none of them reaches a database Iki could be writing to."""
    ca = os.environ["IKI_DB_SSLROOTCERT"]
    numbers = itertools.takewhile(lambda n: f"IKI_HOLD_URL_{n}" in os.environ, itertools.count())
    uris = [os.environ[f"IKI_HOLD_URL_{number}"] for number in numbers]
    failures: list[str] = []
    for attempt in range(HOLD_ATTEMPTS):
        if attempt:
            time.sleep(5)
        failures = hold_first(uris, ca, key)
        # A pod's first seconds can come before its network does. A refused login is final.
        if not failures or not set(failures) - {"auth", "behind", "no_database", "replica"}:
            break
    if failures:
        print("none " + " ".join(failures), flush=True)  # noqa: T201


def hold_first(uris: list[str], ca: str, key: int) -> list[str]:
    """Hold the lock with the first that connects, or say why none does."""
    failures = []
    for number, uri in enumerate(uris):
        try:
            with connect(uri, ca) as connection, connection.transaction():
                # A pooler can take a login that its server refuses, and keep us waiting.
                with deadline(20):
                    if one(connection, "SELECT pg_is_in_recovery()"):
                        failures.append("replica")  # What Iki writes no longer goes here.
                        continue
                    connection.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
                print(f"held {number}", flush=True)  # noqa: T201 - the installer reads it
                time.sleep(HOLD_SECONDS)
                return []
        except psycopg.Error as error:
            failures.append(failure(error, uri, ca).split()[0])
        except TimeoutError:
            failures.append("timeout")
    return failures


if __name__ == "__main__":
    try:
        if sys.argv[1] == "hold":
            hold(int(sys.argv[2]))
        else:
            print(check(sys.argv[1]))  # noqa: T201 - the installer reads this single token
    except Exception:
        raise SystemExit(1) from None

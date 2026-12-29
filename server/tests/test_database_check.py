"""The installer's database probe against real servers (ADR 0393): a primary, its physical
replica, a server started from a copy of its storage, and PgBouncer in front of it in each
of the modes a lab may run it in. A fake of any of these would only repeat our own idea of
what a session is."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import Mock, patch

import psycopg
import pytest
from conftest import POSTGRES_IMAGE
from host_containers import HostContainer, free_ports

from iki_server import database_check

PGBOUNCER_IMAGE = (
    "ghcr.io/cloudnative-pg/pgbouncer:1.26.2-trixie"
    "@sha256:8de393efefa500815547af9008474a8af5ae7b1d50ef2197a027443c345d7b28"
)
#: The servers, which listen on ports picked free when they start.
PRIMARY, REPLICA, COPY = "primary", "replica", "copy"
#: PgBouncer, by the mode it runs in; ``plain`` refuses the options Iki sends.
POOLERS = {
    mode: f"{mode}-pooler" for mode in ("session", "transaction", "statement", "one", "plain")
}

SERVERS = """
set -eu
install -d -o postgres /servers /tls
install -o postgres -m 600 /fixture/server.key /fixture/server.crt /tls/
bin=$(pg_config --bindir)
run() { gosu postgres "$@"; }
tls="-c ssl=on -c ssl_cert_file=/tls/server.crt -c ssl_key_file=/tls/server.key"
printf %s "$PASSWORD" > /tls/password && chown postgres /tls/password
run "$bin/initdb" -D /servers/primary -U dba --pwfile=/tls/password -A scram-sha-256 >/dev/null
echo "host all all all scram-sha-256" >> /servers/primary/pg_hba.conf
echo "host replication all all scram-sha-256" >> /servers/primary/pg_hba.conf
run "$bin/pg_ctl" -w -D /servers/primary -o "-p $PRIMARY -c listen_addresses=127.0.0.1 $tls" start
export PGPASSWORD=$PASSWORD
run "$bin/psql" -q -h 127.0.0.1 -p "$PRIMARY" -U dba postgres -v ON_ERROR_STOP=1 \
  -c "CREATE ROLE iki_runtime LOGIN PASSWORD '$PASSWORD'" \
  -c "CREATE ROLE iki_rotated LOGIN PASSWORD '$PASSWORD'" -c "CREATE DATABASE iki_lab"
from="host=127.0.0.1 port=$PRIMARY user=dba password=$PASSWORD"
run "$bin/pg_basebackup" -d "$from" -D /servers/replica -c fast -R -X stream
run "$bin/pg_basebackup" -d "$from" -D /servers/copy -c fast -X stream
run "$bin/pg_ctl" -w -D /servers/replica -o "-p $REPLICA -c listen_addresses=127.0.0.1 $tls" start
run "$bin/pg_ctl" -w -D /servers/copy -o "-p $COPY -c listen_addresses=127.0.0.1 $tls" start
echo "The servers are ready"
sleep infinity
"""

POOLER = """
set -eu
for mode in $POOLERS; do
  name=${mode%:*} size=5 pool=${mode%:*} ignored=options
  if [ "$name" = one ]; then size=1 pool=transaction; fi
  if [ "$name" = plain ]; then pool=session ignored=extra_float_digits; fi
  cat > "/tmp/$name.ini" <<INI
[databases]
* = host=127.0.0.1 port=$PRIMARY
[pgbouncer]
listen_addr = 127.0.0.1
listen_port = ${mode#*:}
unix_socket_dir =
pool_mode = $pool
default_pool_size = $size
auth_type = plain
auth_file = /fixture/users.txt
ignore_startup_parameters = $ignored
client_tls_sslmode = require
client_tls_cert_file = /fixture/server.crt
client_tls_key_file = /fixture/server.key
INI
  pgbouncer "/tmp/$name.ini" &
done
wait
"""


@dataclass(frozen=True)
class Servers:
    ca: Path
    password: str = field(repr=False)
    ports: dict[str, int]

    def uri(self, server: str, role: str = "iki_runtime", password: str | None = None) -> str:
        login = f"{role}:{password or self.password}"
        return f"postgresql://{login}@localhost:{self.ports[server]}/iki_lab"


@pytest.fixture(scope="module")
def servers(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Servers]:
    fixture = tmp_path_factory.mktemp("servers")
    password = secrets.token_hex(16)
    subprocess.run(  # noqa: S603 - fixed argv
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",  # noqa: S607
         "-nodes", "-days", "2", "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
         "-keyout", str(fixture / "server.key"), "-out", str(fixture / "server.crt")],
        check=True, capture_output=True,
    )  # fmt: skip
    (fixture / "users.txt").write_text(f'"iki_runtime" "{password}"\n"iki_rotated" "{password}"\n')
    for path in (fixture, *fixture.iterdir()):
        path.chmod(0o755 if path.is_dir() else 0o644)
    names = (PRIMARY, REPLICA, COPY, *POOLERS.values())
    # A worker can claim a port between free_ports and pg_ctl, particularly while
    # two base backups run before the copy binds. Only retry a confirmed collision.
    for attempt in range(3):
        found = Servers(
            fixture / "server.crt", password, dict(zip(names, free_ports(len(names)), strict=True))
        )
        postgres = (
            HostContainer(POSTGRES_IMAGE)
            .with_env("PASSWORD", password)
            .with_envs(
                **{name.upper(): str(found.ports[name]) for name in (PRIMARY, REPLICA, COPY)}
            )
            .with_volume_mapping(str(fixture), "/fixture", "ro")
            .with_kwargs(entrypoint=["bash", "-c", SERVERS])
        )
        pooler = (
            HostContainer(PGBOUNCER_IMAGE)
            .with_env("PRIMARY", str(found.ports[PRIMARY]))
            .with_env("POOLERS", " ".join(f"{m}:{found.ports[n]}" for m, n in POOLERS.items()))
            .with_volume_mapping(str(fixture), "/fixture", "ro")
            .with_kwargs(entrypoint=["sh", "-c", POOLER])
        )
        with postgres, pooler:
            try:
                wait_until_ready(found, postgres, pooler)
            except PortInUseError:
                if attempt == 2:
                    raise
                continue
            yield found
            return


class PortInUseError(RuntimeError):
    """Another listener took a selected port before the server could bind."""


def startup_log(container: HostContainer, password: str) -> str:
    try:
        text = b"\n".join(container.get_logs()).decode(errors="replace")
    except Exception as error:
        text = f"Could not read logs: {error}"
    return f"{container.image} ({container.status})\n{text.replace(password, '[redacted]')}"


def wait_until_ready(servers: Servers, *containers: HostContainer, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    # The copy starts last. Check every pooler's listener with a plain TLS login,
    # including the one whose job is to refuse Iki's startup options.
    for server in (COPY, *POOLERS.values()):
        while True:
            try:
                psycopg.connect(
                    servers.uri(server),
                    sslmode="verify-full",
                    sslrootcert=str(servers.ca),
                    connect_timeout=5,
                ).close()
                break
            except psycopg.Error as error:
                for container in containers:
                    container.reload()
                if time.monotonic() > deadline or any(c.status == "exited" for c in containers):
                    where = f"Waiting for {server} on port {servers.ports[server]}"
                    error.add_note(where)
                    logs = [startup_log(c, servers.password) for c in containers]
                    for log in logs:
                        error.add_note(log)
                    if any("address already in use" in log.lower() for log in logs):
                        raise PortInUseError(where) from error
                    raise
                time.sleep(0.5)


def test_startup_failure_names_the_server_and_includes_both_logs(tmp_path: Path) -> None:
    found = Servers(tmp_path, "fixture-secret", {COPY: 5432})
    postgres = Mock(image="postgres", status="running")
    postgres.get_logs.return_value = (b"starting", b"copy stalled fixture-secret")
    pooler = Mock(image="pgbouncer", status="running")
    pooler.get_logs.return_value = (b"pool ready", b"")
    with patch.object(psycopg, "connect", side_effect=psycopg.OperationalError):
        with pytest.raises(psycopg.OperationalError) as timeout:
            wait_until_ready(found, postgres, pooler, timeout=0)
        notes = "\n".join(timeout.value.__notes__)
        assert "copy on port 5432" in notes
        assert "copy stalled" in notes and "pool ready" in notes
        assert found.password not in notes

        postgres.status = "exited"
        postgres.get_logs.return_value = (
            b"",
            b"could not bind IPv4 address: Address already in use",
        )
        with pytest.raises(PortInUseError):
            wait_until_ready(found, postgres, pooler)


@pytest.fixture
def probe(servers: Servers, monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    monkeypatch.setattr(database_check, "wait_for_policy", lambda _: None)
    monkeypatch.setenv("IKI_DB_SSLROOTCERT", str(servers.ca))

    def run(server: str, **others: str) -> str:
        monkeypatch.setenv("IKI_DATABASE_URL", servers.uri(server))
        for variable, uri in others.items():
            monkeypatch.setenv(variable, uri)
        return database_check.check("10.42.0.2")

    return run


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        pytest.param(PRIMARY, "ok", id="primary"),
        pytest.param(REPLICA, "replica", id="physical-replica"),
        # Whether it's Iki's own database is for the lock and the marker to tell.
        pytest.param(COPY, "ok", id="copy-of-the-storage"),
        pytest.param(POOLERS["session"], "ok", id="session-pooler"),
        pytest.param(POOLERS["transaction"], "pooler", id="transaction-pooler"),
        pytest.param(POOLERS["statement"], "pooler", id="statement-pooler"),
        pytest.param(POOLERS["plain"], "pooler", id="pooler-that-refuses-options"),
    ],
)
def test_iki_needs_a_writable_server_and_its_own_sessions(
    probe: Callable[..., str], server: str, expected: str
) -> None:
    assert probe(server) == expected


def test_a_transaction_pooler_with_one_session_doesnt_hang_the_check(
    probe: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    deadline = database_check.deadline
    monkeypatch.setattr(database_check, "deadline", lambda _: deadline(2))
    assert probe(POOLERS["one"]) == "pooler"


def test_a_checked_pooler_is_left_without_the_checks_locks(
    probe: Callable[..., str], servers: Servers
) -> None:
    probe(POOLERS["transaction"])
    with database_check.connect(servers.uri(PRIMARY), str(servers.ca)) as connection:
        held = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
        assert database_check.one(connection, held) == 0


def test_each_role_is_tried_and_named(probe: Callable[..., str], servers: Servers) -> None:
    good = servers.uri(PRIMARY)
    wrong = servers.uri(PRIMARY, "iki_owner", "not-the-password")
    assert probe(PRIMARY, IKI_DATABASE_MIGRATOR_URL=good, IKI_DATABASE_PREFLIGHT_URL=good) == "ok"
    assert probe(PRIMARY, IKI_DATABASE_MIGRATOR_URL=wrong) == "migrator auth"


@pytest.fixture
def hold(servers: Servers) -> Iterator[Callable[..., tuple[str, int]]]:
    running = []

    def start(*uris: str) -> tuple[str, int]:
        key = secrets.randbits(62)
        environment = {f"IKI_HOLD_URL_{n}": uri for n, uri in enumerate(uris)}
        process = subprocess.Popen(  # noqa: S603 - fixed argv
            [sys.executable, "-m", "iki_server.database_check", "hold", str(key)],
            env=os.environ | environment | {"IKI_DB_SSLROOTCERT": str(servers.ca)},
            stdout=subprocess.PIPE, text=True,
        )  # fmt: skip
        running.append(process)
        assert process.stdout is not None
        return process.stdout.readline().strip(), key

    yield start
    for process in running:
        process.kill()
        process.communicate()


def free(servers: Servers, server: str, key: int) -> bool:
    """Whether nobody holds the lock on this server, or the one this pooler leads to."""
    with (
        database_check.connect(servers.uri(server), str(servers.ca)) as connection,
        connection.transaction(),
    ):
        return bool(database_check.one(connection, "SELECT pg_try_advisory_xact_lock(%s)", key))


def test_a_held_lock_shows_in_the_same_database_and_in_no_copy(
    servers: Servers, hold: Callable[..., tuple[str, int]]
) -> None:
    said, key = hold(servers.uri(PRIMARY))
    assert said == "held 0"
    assert not free(servers, PRIMARY, key)
    # Another way to the same server: a new name for it, or a pooler in front of it.
    assert not free(servers, POOLERS["session"], key)
    # The copy's system identifier is the same, as its storage was.
    identifiers = set()
    for server in (PRIMARY, COPY):
        with database_check.connect(servers.uri(server), str(servers.ca)) as connection:
            identifiers.add(
                database_check.one(
                    connection, "SELECT system_identifier::text FROM pg_control_system()"
                )
            )
    assert len(identifiers) == 1
    assert free(servers, COPY, key)


def test_a_lock_held_through_a_transaction_pooler_stays_held(
    servers: Servers, hold: Callable[..., tuple[str, int]]
) -> None:
    said, key = hold(servers.uri(POOLERS["transaction"]))
    assert said == "held 0"
    for _ in range(5):
        assert free(servers, POOLERS["transaction"], secrets.randbits(62))
    assert not free(servers, PRIMARY, key)


def test_the_first_login_that_still_works_holds_the_lock(
    servers: Servers, hold: Callable[..., tuple[str, int]]
) -> None:
    expired = servers.uri(PRIMARY, password="last-quarters-password")
    said, key = hold(expired, servers.uri(PRIMARY))
    assert said == "held 1"
    assert not free(servers, PRIMARY, key)
    dropped = servers.uri(PRIMARY).replace("/iki_lab", "/iki_dropped")
    said, _ = hold(expired, dropped, servers.uri(REPLICA))
    assert said == "none auth no_database replica"


def test_a_pooler_left_with_a_dead_password_is_told_apart(
    probe: Callable[..., str], servers: Servers, hold: Callable[..., tuple[str, int]]
) -> None:
    """The password was rotated on the server: the pooler, which has signed in before, still
    takes the old one, and says at the first statement that it can't sign in itself."""
    pooled = servers.uri(POOLERS["session"], "iki_rotated")
    with database_check.connect(pooled, str(servers.ca)) as before:
        assert database_check.one(before, "SELECT 1") == 1
    with database_check.connect(servers.uri(PRIMARY, "dba"), str(servers.ca)) as dba:
        dba.execute("ALTER ROLE iki_rotated PASSWORD 'this-quarters-password'")
        dba.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'iki_rotated'"
        )
    said = {hold(pooled)[0] for _ in range(3)}
    assert said <= {"none auth", "none behind"} and "none behind" in said


def test_a_database_that_isnt_there_is_told_apart(
    probe: Callable[..., str], servers: Servers
) -> None:
    dropped = servers.uri(PRIMARY).replace("/iki_lab", "/iki_dropped")
    assert probe(PRIMARY, IKI_DATABASE_MIGRATOR_URL=dropped) == "migrator no_database"

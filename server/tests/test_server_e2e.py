"""Boots the real ASGI server in a subprocess and checks it end to end:
probes over HTTP, JSON logs on stdout, and traces exported over OTLP.
"""

import http.server
import json
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import real_server
from asgiref.sync import async_to_sync
from real_server import answer, app_role, free_port, manage, run_tasks, serve, server_env

from iki_spec import wasm

pytestmark = pytest.mark.django_db(transaction=True)


@dataclass
class FakeCollector:
    """A minimal OTLP/HTTP endpoint that records which signal paths were posted to."""

    port: int
    paths: list[str] = field(default_factory=list)


@pytest.fixture
def collector() -> Iterator[FakeCollector]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            fake.paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake = FakeCollector(port=server.server_port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()
    thread.join()


def get(url: str, host: str | None = None) -> tuple[int, dict[str, object]]:
    request = urllib.request.Request(url, headers={"Host": host} if host else {})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:  # noqa: S310 - local test URL
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        with err:
            return err.code, {}


@pytest.fixture
def role() -> Iterator[tuple[str, str]]:
    with app_role() as created:
        yield created


def test_server_does_not_start_without_its_rule_module(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from iki_server.asgi import application

    missing = tmp_path / "iki_wasm.wasm"
    monkeypatch.setattr(wasm, "WASM", missing)
    monkeypatch.setattr(wasm, "_compiled", None)
    messages = iter(("lifespan.startup", "lifespan.shutdown"))
    sent: list[dict[str, str]] = []

    async def receive() -> dict[str, str]:
        return {"type": next(messages)}

    async def send(message: dict[str, str]) -> None:
        sent.append(message)

    async_to_sync(application)({"type": "lifespan"}, receive, send)

    assert [message["type"] for message in sent] == ["lifespan.startup.failed"]
    assert str(missing) in sent[0]["message"]


#: Starts the web process's application, answers a request and prints what the garbage
#: collector holds. It has a process of its own: a freeze in this one would hide other
#: tests' leaks.
STARTUP_OBJECTS = """
import asyncio, gc, json, sys
from contextlib import nullcontext
from unittest.mock import patch

thresholds = gc.get_threshold()

from asgiref.testing import ApplicationCommunicator
from iki_server.asgi import application
from iki_server.entities import registry

READY = {
    "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
    "scheme": "http", "path": "/healthz/ready", "raw_path": b"/healthz/ready",
    "query_string": b"", "headers": [(b"host", b"127.0.0.1")],
}

async def main():
    lifespan = ApplicationCommunicator(application, {"type": "lifespan"})
    warm = []
    freeze = gc.freeze

    def observe_freeze():
        warm.extend(f.cache_info().currsize for f in (registry.types, registry._effective))
        freeze()

    broken = patch.object(registry, "plugin_from_dict", side_effect=ValueError("private type"))
    plugin = broken if sys.argv[1] == "broken" else nullcontext()
    with plugin, patch.object(gc, "freeze", observe_freeze):
        await lifespan.send_input({"type": "lifespan.startup"})
        started = await lifespan.receive_output(60)
    frozen, tracked = gc.get_freeze_count(), len(gc.get_objects())
    request = ApplicationCommunicator(application, READY)
    await request.send_input({"type": "http.request", "body": b""})
    answer = await request.receive_output(60)
    loaded = bool(registry.types())
    await lifespan.send_input({"type": "lifespan.shutdown"})
    await lifespan.receive_output(60)
    print(json.dumps({
        "warm": warm, "loaded": loaded,
        "started": started["type"], "frozen": frozen, "tracked": tracked,
        "status": answer["status"], "collecting": gc.isenabled(),
        "default_thresholds": gc.get_threshold() == thresholds,
    }))

asyncio.run(main())
"""


@pytest.mark.parametrize("plugin", ["normal", "broken"])
def test_startup_objects_are_left_out_of_garbage_collections(
    role: tuple[str, str], tmp_path: Path, plugin: str
) -> None:
    """Counts objects rather than timing the pauses they caused, which vary by machine."""
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", STARTUP_OBJECTS, plugin],
        env=server_env(role, tmp_path / "static"),
        capture_output=True,
        text=True,
        check=False,
        timeout=real_server.STARTUP,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    process = json.loads(done.stdout.splitlines()[-1])

    assert process["started"] == "lifespan.startup.complete", done.stdout
    assert process["loaded"], process
    if plugin == "broken":
        assert process["warm"] == [0, 0]
        assert "record_type_warmup_failed" in done.stdout
        assert "private type" not in done.stdout + done.stderr
    else:
        assert process["warm"] == [1, 1]
    # Startup loads hundreds of thousands of objects. Only what sends the answer is left.
    assert process["frozen"] > 100_000, process
    assert process["tracked"] < process["frozen"] / 10, process
    # What requests make is still collected, as often as Python would.
    assert process["collecting"], process
    assert process["default_thresholds"], process
    assert process["status"] == 200, process


def test_server_serves_probes_logs_json_and_exports_traces(
    collector: FakeCollector, role: tuple[str, str], tmp_path: Path
) -> None:
    env = server_env(
        role,
        tmp_path / "static",
        OTEL_SDK_DISABLED="false",
        OTEL_EXPORTER_OTLP_ENDPOINT=f"http://127.0.0.1:{collector.port}",
        OTEL_BSP_SCHEDULE_DELAY="100",
        OTEL_METRIC_EXPORT_INTERVAL="100000",
    )
    # Static files are collected at image build time; do the same here.
    manage("collectstatic", "--noinput", env=env)
    with serve(env) as server:
        port = server.env["IKI_PORT"]
        status, _ = get(f"http://127.0.0.1:{port}/healthz/live")
        assert status == 200

        # Asked until it answers, as kubelet does: its first answer builds the migration
        # graph, which takes seconds while other checks load the machine.
        status, ready = answer(f"http://127.0.0.1:{port}/healthz/ready")
        assert (status, json.loads(ready)) == (
            200,
            {
                "status": "ok",
                # The production readiness check passes only because the role is least-privileged.
                "checks": {"database": "ok", "migrations": "ok", "database_role": "ok"},
            },
        )

        # Kubelet probes send the pod IP and port as Host, which isn't in ALLOWED_HOSTS.
        for path in ("/healthz/live", "/healthz/ready"):
            status, _ = get(f"http://127.0.0.1:{port}{path}", host="10.244.0.13:8000")
            assert status == 200, path

        status, _ = get(f"http://127.0.0.1:{port}/missing?token=secret")
        assert status == 404

        # Pages render and link to content-hashed static files with long-lived caching.
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/setup/", timeout=5) as resp:
            page = resp.read().decode()
            assert "Content-Security-Policy" in resp.headers
        css = re.search(r'href="(/static/iki/iki\.[0-9a-f]{12}\.css)"', page)
        assert css, page
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{css.group(1)}", timeout=5) as resp:
            assert resp.status == 200
            assert "immutable" in resp.headers["Cache-Control"]

        deadline = time.monotonic() + 10
        while "/v1/traces" not in collector.paths and time.monotonic() < deadline:
            time.sleep(0.1)
        assert "/v1/traces" in collector.paths

    # uvicorn shuts down gracefully, then re-raises SIGTERM so the exit status reflects it.
    output = server.text
    assert server.process.returncode in (0, -signal.SIGTERM), output
    assert "Finished server process" in output
    lines = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert lines, output
    assert all(line.startswith("{") for line in output.splitlines() if line.strip()), output
    request = next(line for line in lines if line["event"] == "request")
    assert request["path"] == "/missing"
    assert request["status"] == 404
    assert len(str(request["trace_id"])) == 32
    assert "secret" not in output
    assert "color_message" not in output
    assert any(line["logger"].startswith("uvicorn") for line in lines)
    # The lifespan starts the MCP server's session manager with the server, and stops it.
    events = [line["event"] for line in lines if line["logger"].startswith("mcp.")]
    assert events == [
        "StreamableHTTP session manager started",
        "StreamableHTTP session manager shutting down",
    ], output


def test_server_starts_and_answers_liveness_without_a_database(tmp_path: Path) -> None:
    env = server_env(
        ("unused", "unused"),
        tmp_path / "static",
        IKI_DATABASE_URL=f"postgres://unused:unused@127.0.0.1:{free_port()}/unavailable",
        IKI_DB_POOL="false",
    )
    with serve(env) as server:
        assert get(f"{server.url}/healthz/live") == (200, {"status": "ok", "checks": {}})
        assert get(f"{server.url}/healthz/ready")[0] == 503


def test_a_healthy_server_on_the_requested_port_is_never_ours(
    role: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = server_env(role, tmp_path)
    env["IKI_PUBLIC_URL"] = f"http://localhost:{env['IKI_PORT']}"
    with serve(env) as other:
        env = other.env.copy()
        with serve(env) as web:
            assert web.url != other.url
            assert web.url == f"http://127.0.0.1:{env['IKI_PORT']}"
            assert env["IKI_PUBLIC_URL"] == f"http://localhost:{env['IKI_PORT']}"
            assert get(f"{web.url}/healthz/live")[0] == 200

            # Force the same race for the runner, leaving the web server in use.
            taken = [int(other.env["IKI_PORT"])]
            monkeypatch.setattr(
                real_server, "free_port", lambda: taken.pop() if taken else free_port()
            )
            with run_tasks(env) as runner:
                assert runner.url not in (other.url, web.url)
                assert get(f"{runner.url}/healthz/live") == (200, {"status": "ok"})
                assert web.url == f"http://127.0.0.1:{env['IKI_PORT']}"

"""Boots the real ASGI server in a subprocess and checks it end to end:
probes over HTTP, JSON logs on stdout, and traces exported over OTLP.
"""

import http.server
import json
import re
import signal
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from asgiref.sync import async_to_sync
from real_server import answer, app_role, free_port, manage, serve, server_env

from iki_spec import wasm

pytestmark = pytest.mark.django_db(transaction=True)


@dataclass
class FakeCollector:
    """A minimal OTLP/HTTP endpoint that records which signal paths were posted to."""

    port: int
    paths: list[str] = field(default_factory=list)


@pytest.fixture
def collector() -> Iterator[FakeCollector]:
    fake = FakeCollector(port=free_port())

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            fake.paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", fake.port), Handler)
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
    collected = manage("collectstatic", "--noinput", env=env)
    assert collected.returncode == 0, collected.stdout + collected.stderr
    port = env["IKI_PORT"]
    with serve(env) as server:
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


def test_server_refuses_an_unsupported_postgres_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iki_server.asgi import application
    from iki_server.core.postgresql import version

    monkeypatch.setattr(wasm, "preload", lambda: None)

    def unsupported() -> int:
        raise version.UnsupportedPostgreSQLVersionError(19)

    monkeypatch.setattr(version, "require_supported", unsupported)
    events = iter(("lifespan.startup", "lifespan.shutdown"))
    sent: list[dict[str, str]] = []

    async def receive() -> dict[str, str]:
        return {"type": next(events)}

    async def send(event: dict[str, str]) -> None:
        sent.append(event)

    async_to_sync(application)({"type": "lifespan"}, receive, send)
    assert sent == [
        {
            "type": "lifespan.startup.failed",
            "message": "PostgreSQL 19 is unsupported. Iki supports PostgreSQL 17 and 18.",
        }
    ]

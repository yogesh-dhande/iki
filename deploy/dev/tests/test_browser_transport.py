"""An interrupted port-forward read can be retried without repeating a write."""

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
import requests
from deploy.dev import sso


@pytest.fixture
def interrupted_port_forward(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def interrupt_once(self) -> None:
            seen.append(self.command)
            if len(seen) > 1:
                self.send_response(200)
                self.end_headers()

        do_GET = do_POST = interrupt_once  # noqa: N815 - HTTP method hooks

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr(sso, "IKI", f"http://127.0.0.1:{server.server_port}")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield seen
        finally:
            server.shutdown()
            thread.join()


def test_a_read_retries_when_the_connection_closes(interrupted_port_forward: list[str]) -> None:
    with sso.browser() as session:
        response = session.get(f"{sso.IKI}/api/v1/me", timeout=5)

    assert response.status_code == 200
    assert interrupted_port_forward == ["GET", "GET"]


def test_a_write_is_sent_once(interrupted_port_forward: list[str]) -> None:
    with sso.browser() as session, pytest.raises(requests.ConnectionError):
        session.post(f"{sso.IKI}/api/v1/example", timeout=5)

    assert interrupted_port_forward == ["POST"]

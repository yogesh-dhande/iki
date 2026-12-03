"""Expose just the token-protected dev SCIM surface for one live run."""

import hmac
import http.client
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

import requests

from iki_server.accounts.live_capture import MAX_BYTES, scim_shape

from .config import DEV_URL, LiveIdpError

QUICK_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b")
SCIM_PATH = re.compile(
    r"/scim/v2/(?:Users|Groups)(?:/[0-9a-f-]{36})?|"
    r"/scim/v2/(?:Schemas|ResourceTypes|ServiceProviderConfig)"
)
REQUEST_HEADERS = ("authorization", "accept", "content-type", "user-agent", "if-match", "prefer")


@contextmanager
def _signal_cleanup() -> Iterator[None]:
    def interrupted(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextmanager
def quick_tunnel(token: str, events: list[dict[str, Any]]) -> Iterator[str]:
    """The public route sees SCIM only, and accepts just this run's bearer token."""
    executable = shutil.which("cloudflared")
    if not executable:
        raise LiveIdpError("Install a cloudflared Homebrew release at least three days old.")
    public = ""
    upstream = urlsplit(DEV_URL)

    class Relay(BaseHTTPRequestHandler):
        def proxy(self) -> None:
            at = time.time_ns()
            target = urlsplit(self.path)
            if target.scheme or target.netloc or not SCIM_PATH.fullmatch(target.path):
                self.send_error(404)
                return
            auth = self.headers.get("Authorization", "").encode("utf-8")
            if not hmac.compare_digest(auth, f"Bearer {token}".encode()):
                self.send_error(401)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400)
                return
            if size < 0 or size > MAX_BYTES or "Transfer-Encoding" in self.headers:
                self.send_error(413)
                return
            body = self.rfile.read(size) if size else b""
            headers = {key: self.headers[key] for key in REQUEST_HEADERS if key in self.headers}
            origin = http.client.HTTPConnection(
                upstream.hostname or "localhost", upstream.port, timeout=30
            )
            try:
                origin.request(self.command, self.path, body=body, headers=headers)
                response = origin.getresponse()
                content = response.read(MAX_BYTES + 1)
                status = response.status
                response_headers = dict(response.getheaders())
            except (OSError, http.client.HTTPException):
                self.send_error(502)
                return
            finally:
                origin.close()
            if len(content) > MAX_BYTES:
                self.send_error(502)
                return
            shape = scim_shape(self.command, target.path, target.query, headers, body, status)
            if shape:
                events.append({"at": at, "kind": "scim", "data": shape})
            self.send_response(status)
            for name, value in response_headers.items():
                if name.lower() in {"content-type", "location", "etag", "www-authenticate"}:
                    self.send_header(name, value.replace(DEV_URL, public))
            content = content.replace(DEV_URL.encode(), public.encode())
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = proxy  # noqa: N815

        def log_message(self, format: str, *args: object) -> None:
            pass

    found: queue.Queue[str] = queue.Queue()
    registered = threading.Event()
    with _signal_cleanup(), ThreadingHTTPServer(("127.0.0.1", 0), Relay) as server:
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        local = f"http://127.0.0.1:{server.server_port}"
        _check_relay(local)
        with subprocess.Popen(  # noqa: S603 - resolved executable and fixed loopback service
            [
                executable,
                "tunnel",
                "--config",
                "/dev/null",
                "--no-autoupdate",
                "--protocol",
                "http2",
                "--url",
                local,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            # Never pick up a named tunnel config, token, or account credential.
            env={k: v for k, v in os.environ.items() if not k.startswith("TUNNEL_")},
        ) as process:
            output = process.stdout
            assert output is not None

            def read_url() -> None:
                for line in output:
                    if match := QUICK_URL.search(line):
                        found.put(match.group())
                    if "Registered tunnel connection" in line:
                        registered.set()
                found.put("")

            threading.Thread(target=read_url, daemon=True).start()
            try:
                try:
                    public = found.get(timeout=45)
                except queue.Empty:
                    raise LiveIdpError(
                        "The Cloudflare quick tunnel did not become ready."
                    ) from None
                if not public:
                    raise LiveIdpError("Cloudflare exited before assigning a quick-tunnel address.")
                if not registered.wait(timeout=45):
                    raise LiveIdpError("Cloudflare could not register a quick-tunnel connection.")

                def expire() -> None:
                    process.terminate()
                    os.kill(os.getpid(), signal.SIGTERM)

                timer = threading.Timer(1800, expire)
                timer.daemon = True
                timer.start()
                try:
                    yield public
                finally:
                    timer.cancel()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                server.shutdown()
                serving.join()


def _check_relay(origin: str) -> None:
    with requests.Session() as http:
        http.trust_env = False
        try:
            anonymous = http.get(origin + "/scim/v2/Users", timeout=5, allow_redirects=False)
            other = http.get(origin + "/login/", timeout=5, allow_redirects=False)
        except requests.RequestException:
            raise LiveIdpError("The temporary local SCIM relay could not be checked.") from None
        if (anonymous.status_code, other.status_code) != (401, 404):
            raise LiveIdpError("The local SCIM relay failed its token or route-scope check.")

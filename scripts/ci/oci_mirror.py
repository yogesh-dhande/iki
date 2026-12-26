"""Serve the images of an OCI layout, read-only and over HTTPS, as a registry mirror.

The installer drill builds the first-party server and worker images locally, so no
registry holds their digests. The guest's k3s pulls
``ghcr.io/<owner>/iki-server-first-party@<digest>`` and the worker's through this mirror,
exactly as an institution's registry mirror would serve them, and checks the digests.

    python3 -IB scripts/ci/oci_mirror.py LAYOUT CERT KEY PORT REPOSITORY...
"""

from __future__ import annotations

import json
import re
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PATH = re.compile(r"/v2/(?P<name>.+)/(?P<kind>manifests|blobs)/(?P<digest>sha256:[0-9a-f]{64})")


def handler(layout: Path, repositories: set[str]) -> type[BaseHTTPRequestHandler]:
    index = json.loads((layout / "index.json").read_text())
    media = {entry["digest"]: entry["mediaType"] for entry in index["manifests"]}

    class Mirror(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            sys.stderr.write(f"oci-mirror: {format % args}\n")

        def do_HEAD(self) -> None:
            self.answer(body=False)

        def do_GET(self) -> None:
            self.answer(body=True)

        def answer(self, *, body: bool) -> None:
            path = self.path.split("?", 1)[0]
            if path in {"/v2", "/v2/"}:
                self.send(200, b"{}", "application/json", body=body)
                return
            match = PATH.fullmatch(path)
            blob = (
                layout / "blobs" / "sha256" / match["digest"].removeprefix("sha256:")
                if match and match["name"] in repositories
                else None
            )
            if blob is None or not blob.is_file():
                self.send(404, b'{"errors":[{"code":"NAME_UNKNOWN"}]}', "application/json", body)
                return
            payload = blob.read_bytes()
            kind = "application/octet-stream"
            if match and match["kind"] == "manifests":
                kind = media.get(match["digest"]) or json.loads(payload)["mediaType"]
            self.send(200, payload, kind, body=body, digest=match["digest"] if match else None)

        def send(
            self, code: int, payload: bytes, kind: str, body: bool, digest: str | None = None
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Docker-Distribution-API-Version", "registry/2.0")
            if digest:
                self.send_header("Docker-Content-Digest", digest)
            self.end_headers()
            if body:
                self.wfile.write(payload)

    return Mirror


def main() -> None:
    layout, cert, key, port, *repositories = sys.argv[1:]
    if not repositories:
        raise SystemExit(__doc__)
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), handler(Path(layout), set(repositories)))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

"""Replay the recorded caffeine replies inside the dev fixture cluster."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from ssl import PROTOCOL_TLS_SERVER, SSLContext

PROPERTIES = "/rest/pug/compound/name/property/SMILES,InChI,InChIKey,IUPACName,Title/JSON"
SYNONYMS = "/rest/pug/compound/cid/2519/synonyms/JSON"
FIXTURES = Path(__file__).parent


class PubChem(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if self.path != PROPERTIES or not 0 < length <= 1024:
            self.send_error(404)
            return
        query = self.rfile.read(length)
        if query == b"name=caffeine":
            self.replay("caffeine-properties.json")
        elif query == b"name=fixture-unavailable":
            self.send_error(503)
        else:
            self.send_error(404)

    def do_GET(self) -> None:
        if self.path == SYNONYMS:
            self.replay("caffeine-synonyms.json")
        else:
            self.send_error(404)

    def replay(self, name: str) -> None:
        body = (FIXTURES / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    context = SSLContext(PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/tls/tls.crt", "/tls/tls.key")
    with ThreadingHTTPServer(("", 443), PubChem) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.serve_forever()

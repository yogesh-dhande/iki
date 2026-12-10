"""An AI assistant records a sequence for a scientist over MCP, attributed to both.

Alice connects her lab notebook assistant to Iki. The app registers itself (OAuth dynamic
registration), and her browser opens Iki's consent page; the organisation approves apps
first, so she asks, and Bob, the Org Admin, approves it under Admin → Apps. Alice then
allows it to read and change data in one project only. The assistant, signed in with her
grant (authorization code with PKCE), connects to Iki's MCP server and records the
M13/pUC multiple cloning site as a DNA sequence in that project. Alice sees on the
record's Audit trail that she made it by an AI assistant through that app, and the
project's Recent changes say the app did it for her.
The app cannot write to another project Alice administers. She revokes it from her
Authorized apps, and the same token can no longer use MCP.

The app's side (registering, exchanging the code, calling MCP) is plain HTTP, as an agent
does; the people's side is in their browsers.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k agent_over_mcp
"""

import base64
import hashlib
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import requests
from deploy.dev import sso
from deploy.dev.journeys.lab import IKI, Lab, SignIn, stamp, step
from playwright.sync_api import expect


class Loopback:
    """The app's loopback listener (RFC 8252, 7.3), where Iki sends Alice's browser back
    with the authorization code, as a desktop or command-line app listens for it."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        seen = self.seen

        class Callback(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen.append(self.path)
                body = b"You can close this window."
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Callback)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/callback"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


#: pUC19's multiple cloning site (L09137.2, 396-454): EcoRI to HindIII.
MCS = "GAATTCGAGCTCGGTACCCGGGGATCCTCTAGAGTCGACCTGCAGGCATGCAAGCTT"


class Assistant:
    """The app's own side: an OAuth client, then an MCP client with the token it got."""

    def __init__(self, name: str, redirect: str) -> None:
        self.name = name
        self.redirect = redirect
        registered = requests.post(
            f"{IKI}/oauth/register/",
            json={
                "client_name": name,
                "redirect_uris": [redirect],
                "token_endpoint_auth_method": "none",
            },
            timeout=30,
        )
        assert registered.status_code == 201, registered.text[:300]
        self.client_id: str = registered.json()["client_id"]
        self.verifier = secrets.token_urlsafe(48)
        self.token = ""
        self.session = ""

    def authorize_url(self) -> str:
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect,
            "scope": "read write",
            "state": "journey",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"/oauth/authorize/?{urlencode(query)}"

    def exchange(self, code: str) -> None:
        exchanged = requests.post(
            f"{IKI}/oauth/token/",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect,
                "client_id": self.client_id,
                "code_verifier": self.verifier,
            },
            allow_redirects=False,
            timeout=30,
        )
        assert exchanged.status_code == 200, exchanged.text[:300]
        self.token = exchanged.json()["access_token"]

    def send(self, method: str, params: dict[str, Any]) -> requests.Response:
        return requests.post(
            f"{IKI}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            headers={
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
                "Authorization": f"Bearer {self.token}",
                **({"Mcp-Session-Id": self.session} if self.session else {}),
            },
            allow_redirects=False,
            timeout=60,
        )

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        answer = self.send(method, params)
        assert answer.status_code == 200, (method, answer.status_code, answer.text[:300])
        if method == "initialize":
            self.session = answer.headers["Mcp-Session-Id"]
        found: dict[str, Any] = answer.json()
        assert "error" not in found, found
        result: dict[str, Any] = found["result"]
        return result

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.rpc("tools/call", {"name": tool, "arguments": arguments})
        assert not result.get("isError"), result
        structured: dict[str, Any] = result["structuredContent"]
        return structured


def test_an_assistant_records_a_sequence_for_a_scientist_over_mcp(
    lab: Lab, sign_in: SignIn, request: pytest.FixtureRequest
) -> None:
    project = lab.project("Vector construction")
    other = lab.project("Vector references")
    loopback = Loopback()
    request.addfinalizer(loopback.close)
    assistant = Assistant(f"Lab notebook assistant {stamp()}", loopback.url)
    alice = sign_in("alice", project)
    page = alice.page

    with step("Alice connects the assistant; Iki says the organisation approves apps first"):
        alice.open(assistant.authorize_url())
        heading = page.get_by_role("heading", level=1)
        expect(heading).to_have_text(
            re.compile(
                rf"^({re.escape(assistant.name)} needs approval"
                rf"|Allow {re.escape(assistant.name)} to use Iki for you\?)$"
            )
        )
        needs_approval = "needs approval" in heading.inner_text()
        if needs_approval:
            # The page answers 403 (the app may not sign in yet), which Chromium logs.
            alice.errors[:] = [e for e in alice.errors if "status of 403" not in e]
            page.get_by_role("button", name="Ask an Org Admin to approve it").click()
            page.get_by_text("Approval has been requested.").wait_for()

    if needs_approval:
        with step("Bob, the Org Admin, approves it under Admin → Apps"):
            bob = sign_in("bob", project)
            apps = bob.open("/admin/apps/")
            waiting = apps.locator(
                "section", has=apps.get_by_role("heading", name=re.compile(r"^Waiting for"))
            )
            waiting.get_by_role("link", name=assistant.name, exact=True).click()
            apps.get_by_role("button", name="Approve", exact=True).click()
            apps.get_by_text(f"Approved {assistant.name}.").wait_for()

    with step("Alice allows it to read and change data in her project only"):
        alice.open(assistant.authorize_url())
        expect(page.get_by_role("heading", level=1)).to_have_text(
            f"Allow {assistant.name} to use Iki for you?"
        )
        may = page.get_by_role("group", name="It may")
        expect(
            may.get_by_role("checkbox", name="See your projects and teams, and read project data.")
        ).to_be_checked()
        expect(
            may.get_by_role(
                "checkbox", name="Create projects and change their data, settings and members."
            )
        ).to_be_checked()
        expect(page.get_by_role("radio", name="Only the projects I choose")).to_be_checked()
        page.get_by_role("group", name="Projects").get_by_role(
            "checkbox", name=project["name"], exact=True
        ).check()
        page.get_by_role("button", name="Allow", exact=True).click()
        page.get_by_text("You can close this window.").wait_for()
        query = parse_qs(urlsplit(loopback.seen[-1]).query)
        assert query["state"] == ["journey"], query
        assistant.exchange(query["code"][0])

    with step("The assistant connects over MCP and records the cloning site in her project"):
        assistant.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "lab-notebook-assistant", "version": "1.0"},
            },
        )
        listed = assistant.call("list_projects", {"member": True})["items"]
        assert [p["name"] for p in listed] == [project["name"]], listed
        made = assistant.call(
            "create_entity",
            {
                "type": "iki/dna.DNASequence",
                "project": project["id"],
                "values": {"name": "pUC19 multiple cloning site", "bases": MCS},
                "reason": "Alice asked me to record the vector's cloning site.",
            },
        )
        sequence = made["hrid"]

    with step("Alice sees on its Audit trail that she made it, by the assistant over MCP"):
        page = alice.record(sequence)
        page.get_by_role("navigation", name="Record").get_by_role(
            "link", name=re.compile(r"^Audit trail")
        ).click()
        created = (
            page.get_by_role("listitem")
            .filter(has_text="Revision 1: Created by Alice Scientist")
            .filter(has_text=f"by an AI assistant (MCP), through {assistant.name}")
        )
        expect(created.first).to_be_visible()

    with step("And the project's Recent changes say the assistant did it for her"):
        page = alice.open(f"/projects/{project['slug']}/")
        expect(page.get_by_role("list", name="Recent changes")).to_contain_text(
            f"{assistant.name} for Alice Scientist created {sequence}"
        )

    with step("The assistant cannot record the same sequence in Alice's other project"):
        attempted = "Cloning site for the reference notebook"
        arguments = {
            "type": "iki/dna.DNASequence",
            "project": other["id"],
            "values": {"name": attempted, "bases": MCS},
            "reason": "Record the cloning site in the reference notebook.",
        }
        refused = assistant.rpc("tools/call", {"name": "create_entity", "arguments": arguments})
        assert refused.get("isError") is True, refused
        assert not sso.every(lab.api("alice"), f"/entities?project={other['id']}")

    with step("Alice sees the grant is limited to one project and revokes it"):
        apps = alice.open("/account/apps/")
        grant = apps.get_by_role("listitem").filter(
            has=apps.get_by_text(assistant.name, exact=True)
        )
        expect(grant.get_by_text(project["name"], exact=True)).to_be_visible()
        grant.get_by_role("button", name="Revoke", exact=True).click()
        expect(page.get_by_text(f"Revoked {assistant.name}’s access.")).to_be_visible()
        expect(grant).to_have_count(0)

    with step("The assistant's existing token can no longer use MCP"):
        unauthorized = assistant.send("tools/call", {"name": "list_projects", "arguments": {}})
        assert unauthorized.status_code == 401, unauthorized.text[:300]

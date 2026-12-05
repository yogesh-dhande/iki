# ruff: noqa: T201 - the drill reports on the guest console.
"""In the installer drill's guest: Iki answers over HTTPS, the owner enrolls a passkey
from the installer's invitation, and a notebook entry written through the API reads back.

    python3 -B installer_vm_check.py enroll CA INVITATION STATE
    python3 -B installer_vm_check.py read CA STATE

`enroll` keeps the session and the entry in STATE, so `read` can check them again after
k3s restarts. Runs with Ubuntu's python3-requests and python3-fido2.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import requests
from deploy.dev.virtual_passkey import VirtualPasskey

ORIGIN = "https://iki.example.org"
TITLE = "Plasmid miniprep yields, installer drill"


def check(response: requests.Response, status: int, what: str) -> dict[str, Any]:
    if response.status_code != status:
        raise SystemExit(f"{what}: HTTP {response.status_code} {response.text[:300]}")
    return dict(response.json()) if response.content else {}


def api(session: requests.Session, method: str, path: str, body: Any = None) -> Any:  # noqa: ANN401
    headers = {"Origin": ORIGIN}
    if method != "GET":
        page = session.get(f"{ORIGIN}/projects/", timeout=120)
        token = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.text)
        if token is None:
            raise SystemExit("Pages carry no CSRF token for API calls.")
        headers["X-CSRFToken"] = token.group(1)
    return session.request(
        method, f"{ORIGIN}/api/v1{path}", json=body, headers=headers, timeout=120
    )


def enroll(ca: str, invitation: Path, state: Path) -> None:
    code = invitation.read_text().strip()
    session = requests.Session()
    session.verify = ca
    ready = session.get(f"{ORIGIN}/healthz/ready", timeout=120)
    if ready.status_code != 200:
        raise SystemExit(f"Iki is not ready: HTTP {ready.status_code}")
    page = session.get(f"{ORIGIN}/login/", timeout=120)
    if "Set up your passkey" not in page.text:
        raise SystemExit("The sign-in page does not offer passkey setup.")
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
    if token is None:
        raise SystemExit("The sign-in page has no CSRF token.")
    headers = {"Origin": ORIGIN, "X-CSRFToken": token.group(1)}

    def post(step: str, body: dict[str, Any]) -> dict[str, Any]:
        response = session.post(
            f"{ORIGIN}/accounts/passkey/{step}/", json=body, headers=headers, timeout=120
        )
        return check(response, 200, f"passkey {step}")

    key = VirtualPasskey(ORIGIN)
    registration = post("register", {"code": code})
    if registration["publicKey"]["rp"]["id"] != "iki.example.org":
        raise SystemExit("The passkey is not bound to the installation's hostname.")
    credential = key.register(registration["publicKey"])
    options = post("confirm", {"ceremony": registration["ceremony"], "credential": credential})
    post(
        "enroll",
        {"ceremony": options["ceremony"], "credential": key.assert_key(options["publicKey"])},
    )
    print("The owner enrolled a passkey from the installer's invitation and signed in.")

    me = check(api(session, "GET", "/me"), 200, "who signed in")
    if "org_admin" not in me["org_roles"]:
        raise SystemExit(f"The owner is not an Org Admin: {me['org_roles']}")
    team = check(api(session, "POST", "/teams", {"name": "Installer drill"}), 201, "team")
    check(api(session, "PUT", f"/teams/{team['id']}/members/{me['id']}"), 200, "joining the team")
    project = check(
        api(session, "POST", "/projects", {"team": team["id"], "name": "Plasmid preps"}),
        201,
        "project",
    )
    # The owner chooses how the project's notebook entries are signed, as a project Admin
    # does in Project settings: by the author alone, for a lab of one.
    members = check(api(session, "GET", f"/projects/{project['id']}/members"), 200, "members")
    mine = [m["id"] for m in members["items"] if (m["user"] or {}).get("id") == me["id"]]
    starter = "/starters/iki/core.notebook_review"
    setup = {
        "version": "1.0.0",
        "project": project["id"],
        "flow": "author_signed",
        "role_assignments": {"iki/core.notebook_author": mine},
    }
    plan = check(api(session, "POST", f"{starter}/preview", setup), 200, "starter preview")
    check(
        api(session, "POST", f"{starter}/apply", {**setup, "plan": plan["plan"]}),
        200,
        "starter",
    )
    entry = check(
        api(
            session,
            "POST",
            "/entities",
            {
                "project": project["id"],
                "type": "iki/core.NotebookEntry",
                "values": {"title": TITLE},
            },
        ),
        201,
        "notebook entry",
    )
    state.write_text(
        json.dumps({"cookies": session.cookies.get_dict(), "entry": entry["id"]}), "utf-8"
    )
    read(ca, state)


def read(ca: str, state: Path) -> None:
    saved = json.loads(state.read_text("utf-8"))
    session = requests.Session()
    session.verify = ca
    for name, value in saved["cookies"].items():
        session.cookies.set(name, value, domain="iki.example.org", secure=True)
    entry = check(api(session, "GET", f"/entities/{saved['entry']}"), 200, "reading the entry")
    if entry["values"].get("title") != TITLE:
        raise SystemExit(f"The entry read back differs: {entry['values']}")
    print(f"Read back notebook entry {entry['id']}: {TITLE}")


def main() -> None:
    mode, *args = sys.argv[1:]
    if mode == "enroll":
        enroll(args[0], Path(args[1]), Path(args[2]))
    elif mode == "read":
        read(args[0], Path(args[1]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

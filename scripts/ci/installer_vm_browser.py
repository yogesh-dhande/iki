# ruff: noqa: T201 - the drill reports on the guest console.
"""In the personal drill's guest, as the owner at this machine: Chromium opens the
installer's one-time link, and its virtual authenticator creates the owner's passkey.

    installer_vm_browser.py enroll LINK STATE
    installer_vm_browser.py samples STATE archive|archived
    installer_vm_browser.py replace LINK STATE
    installer_vm_browser.py signin STATE
    installer_vm_browser.py compose STATE

`enroll` signs in and keeps the browser's session in STATE (private), for `samples` to
check the sample project with: it's there, its registry is offered to no team, and it
archives (or was archived). `replace` follows owner-reset's link with a new authenticator:
the new passkey signs in, and the old one no longer does. Both keep the passkey itself
beside STATE (STATE.passkey, private), as a laptop's authenticator keeps it: `signin`
starts a browser with no session, holding only that passkey, and signs in with it, as
the owner does after Iki restarts or upgrades. `compose` records a DNA sequence and runs
the DNA plugin's backend action on it, on the installation's own worker, which reaches Iki
inside the machine (ADR 0401), and reads back what it wrote. Runs with the Playwright that
uv.lock pins, in a virtual environment of its own.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import APIResponse, BrowserContext, Page, expect, sync_playwright

ORIGIN = "http://localhost:8460"
SETUP = f"{ORIGIN}/accounts/passkey/setup/"
TEAM = "Kinase assays"
#: pUC19's multiple cloning site, 57 bp.
VECTOR = "GAATTCGAGCTCGGTACCCGGGGATCCTCTAGAGTCGACCTGCAGGCATGCAAGCTT"
#: The DNA plugin's backend action, in its environment in the worker's image.
COMPOSITION = "iki/dna.compute_composition"


def authenticator(context: BrowserContext, page: Page) -> dict[str, Any]:
    """A platform authenticator with user verification, as a laptop's would be."""
    cdp = context.new_cdp_session(page)
    cdp.send("WebAuthn.enable", {"enableUI": False})
    found = cdp.send(
        "WebAuthn.addVirtualAuthenticator",
        {
            "options": {
                "protocol": "ctap2",
                "transport": "internal",
                "hasResidentKey": True,
                "hasUserVerification": True,
                "isUserVerified": True,
                "automaticPresenceSimulation": True,
            }
        },
    )
    return {"cdp": cdp, "id": found["authenticatorId"]}


def keep_passkey(found: dict[str, Any], state: Path) -> None:
    """The authenticator's one credential, for `signin` to sign in with later."""
    credentials = found["cdp"].send("WebAuthn.getCredentials", {"authenticatorId": found["id"]})
    [credential] = credentials["credentials"]
    path = state.with_name(state.name + ".passkey")
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(credential, stream)


def link_of(path: Path) -> str:
    link = path.read_text().strip()
    if not link.startswith(f"{SETUP}#code="):
        raise SystemExit(f"{path} holds no enrolment link for this Iki.")
    return link


def follow(page: Page, link: str, heading: str) -> None:
    """Open the link, create a passkey and sign in with it, as the page asks."""
    page.goto(link)
    expect(page.get_by_role("heading", name=heading)).to_be_visible()
    # The code leaves the address bar and history as soon as the page has it.
    page.wait_for_function("() => window.location.hash === ''")
    if "#" in page.url or "code=" in page.url:
        raise SystemExit(f"The link's code is still in the address bar: {page.url}")
    expect(page.get_by_label("Invitation code")).to_be_hidden()
    page.get_by_role("button", name="Create a passkey").click()
    expect(page.get_by_text("Passkey created.")).to_be_visible()
    page.get_by_role("button", name="Sign in with your passkey").click()
    error = page.locator("[data-passkey-error]")
    page.wait_for_function(
        "() => !location.pathname.startsWith('/accounts/passkey/')"
        " || document.querySelector('[data-passkey-error]')?.textContent.trim()",
        timeout=60_000,
    )
    if "/accounts/passkey/" in page.url:
        raise SystemExit(f"Signing in with the new passkey failed: {error.inner_text()}")
    page.wait_for_load_state()


def api(page: Page, method: str, path: str, body: Any = None) -> APIResponse:  # noqa: ANN401
    token = page.locator('meta[name="csrf-token"]').get_attribute("content") or ""
    return page.request.fetch(
        f"{ORIGIN}/api/v1{path}",
        method=method,
        data=json.dumps(body) if body is not None else None,
        headers={"Origin": ORIGIN, "X-CSRFToken": token, "Content-Type": "application/json"},
    )


def ok(response: APIResponse, what: str) -> Any:  # noqa: ANN401
    if not response.ok:
        raise SystemExit(f"{what}: HTTP {response.status} {response.text()[:300]}")
    return response.json() if response.body() else {}


def save(context: BrowserContext, state: Path) -> None:
    state.unlink(missing_ok=True)
    fd = os.open(state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(context.storage_state(), stream)


def enroll(link_file: Path, state: Path) -> None:
    link = link_of(link_file)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        found = authenticator(context, page)
        follow(page, link, "Set up your passkey")
        keep_passkey(found, state)
        page.goto(f"{ORIGIN}/projects/")
        me = ok(api(page, "GET", "/me"), "who signed in")
        if "org_admin" not in me["org_roles"]:
            raise SystemExit(f"The owner is not an Org Admin: {me['org_roles']}")
        print(f"{me['name']} created a passkey from the link and signed in as the owner.")
        # The link works once: a second browser gets nowhere with it.
        other = browser.new_context()
        again = other.new_page()
        authenticator(other, again)
        again.goto(link)
        again.get_by_role("button", name="Create a passkey").click()
        expect(again.locator("[data-passkey-error]")).not_to_be_empty()
        print("The used link is refused:", again.locator("[data-passkey-error]").inner_text())
        other.close()
        # Admin shows how people sign in to this Iki: one owner, on this computer only.
        page.goto(f"{ORIGIN}/admin/sign-in/")
        mode = page.get_by_role("region", name="How people sign in")
        expect(mode).to_contain_text("Personal mode.")
        expect(mode).to_contain_text("This computer only.")
        expect(mode).to_contain_text(me["email"])
        save(context, state)
        browser.close()


def samples(state: Path, mode: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(storage_state=str(state))
        page = context.new_page()
        page.goto(f"{ORIGIN}/projects/")
        listed = ok(api(page, "GET", "/projects"), "projects")["items"]
        found = [p for p in listed if p["name"].endswith("(sample)")]
        if len(found) != 1:
            raise SystemExit(f"Expected one sample project, found {[p['name'] for p in found]}")
        [project] = found
        registry_id = project["registry"]["id"]
        print(f"The sample project {project['name']} is there, in its own registry.")
        teams = ok(api(page, "GET", "/teams"), "teams")
        mine = [t for t in teams["items"] if t["name"] == TEAM]
        team = mine[0] if mine else ok(api(page, "POST", "/teams", {"name": TEAM}), "team")
        # Neither the owner's own team nor the sample's is offered it for new projects.
        for offered_to in (team, project["team"]):
            offered = ok(api(page, "GET", f"/registries?team={offered_to['id']}"), "registries")
            ids = [r["id"] for r in offered["items"]]
            if registry_id in ids:
                raise SystemExit(f"The sample registry is offered for new projects: {offered}")
        print("Its registry is offered to no team for new projects.")
        if mode == "archive":
            if project["archived"]:
                raise SystemExit("The sample project was archived before anyone archived it.")
            changed = ok(
                api(page, "PATCH", f"/projects/{project['id']}", {"archived": True}), "archiving"
            )
            if not changed["archived"]:
                raise SystemExit(f"The sample project didn't archive: {changed}")
            print("The owner archived the sample project.")
        elif not project["archived"]:
            raise SystemExit("Loading the samples again restored the archived project.")
        else:
            print("The sample project is still archived, and still the only one.")
        browser.close()


def replace(link_file: Path, state: Path) -> None:
    link = link_of(link_file)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        found = authenticator(context, page)
        follow(page, link, "Replace your passkey")
        keep_passkey(found, state)
        page.goto(f"{ORIGIN}/projects/")
        ok(api(page, "GET", "/me"), "the owner with their new passkey")
        print("The owner replaced their passkey from owner-reset's link and signed in.")
        # The browser signed in before the reset was signed out with the old passkey.
        earlier = browser.new_context(storage_state=str(state))
        old = earlier.new_page()
        old.goto(f"{ORIGIN}/projects/")
        status = old.request.get(f"{ORIGIN}/api/v1/me").status
        if status not in {401, 403}:
            raise SystemExit(f"The session from before the reset still works: HTTP {status}")
        print("The session from before the reset has ended.")
        save(context, state)
        browser.close()


def signin(state: Path) -> None:
    """A browser with no session signs in with the owner's kept passkey alone."""
    credential = json.loads(state.with_name(state.name + ".passkey").read_text())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        found = authenticator(context, page)
        found["cdp"].send(
            "WebAuthn.addCredential", {"authenticatorId": found["id"], "credential": credential}
        )
        page.goto(f"{ORIGIN}/accounts/login/?next=/projects/")
        expect(page.get_by_role("heading", name="Sign in")).to_be_visible()
        page.get_by_role("button", name="Sign in with your passkey").click()
        # The sign-in page is under /accounts/; signed in, the browser goes on to the projects.
        page.wait_for_function(
            "() => !location.pathname.startsWith('/accounts/')"
            " || document.querySelector('[data-passkey-error]')?.textContent.trim()",
            timeout=60_000,
        )
        if "/accounts/" in page.url:
            error = page.locator("[data-passkey-error]").inner_text()
            raise SystemExit(f"Signing in with the kept passkey failed: {error}")
        page.goto(f"{ORIGIN}/projects/")
        me = ok(api(page, "GET", "/me"), "the owner, signed in with the kept passkey")
        print(f"{me['name']} signed in with the same passkey, in a new browser session.")
        browser.close()


def compose(state: Path) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(storage_state=str(state))
        page = context.new_page()
        page.goto(f"{ORIGIN}/projects/")
        me = ok(api(page, "GET", "/me"), "who signed in")
        teams = ok(api(page, "GET", "/teams"), "teams")
        mine = [t for t in teams["items"] if t["name"] == TEAM]
        team = mine[0] if mine else ok(api(page, "POST", "/teams", {"name": TEAM}), "team")
        ok(api(page, "PUT", f"/teams/{team['id']}/members/{me['id']}"), "joining the team")
        project = ok(
            api(page, "POST", "/projects", {"team": team["id"], "name": "Cloning vectors"}),
            "project",
        )
        sequence = ok(
            api(
                page,
                "POST",
                "/entities",
                {
                    "project": project["id"],
                    "type": "iki/dna.DNASequence",
                    "values": {"name": "pUC19 MCS", "bases": VECTOR, "topology": "linear"},
                },
            ),
            "DNA sequence",
        )
        body = {
            "project": project["id"],
            "inputs": {"sequence": sequence["id"]},
            "params": {},
            "reuse": False,
        }
        run = ok(api(page, "POST", f"/actions/{COMPOSITION}/runs", body), COMPOSITION)
        deadline = time.monotonic() + 600
        while run["status"] not in {"succeeded", "failed", "cancelled"}:
            if time.monotonic() > deadline:
                raise SystemExit(f"{run['hrid']} is still {run['status']} after 10 minutes: {run}")
            time.sleep(5)
            run = ok(api(page, "GET", f"/runs/{run['id']}"), "the run")
        if run["status"] != "succeeded" or run.get("reused_from"):
            raise SystemExit(f"{run['hrid']} ({COMPOSITION}) {run['status']}: {run.get('error')}")
        values = ok(api(page, "GET", f"/entities/{sequence['id']}"), "the sequence")["values"]
        gc = round(100 * sum(base in "GC" for base in VECTOR) / len(VECTOR), 2)
        if values.get("length") != len(VECTOR) or values.get("gc_content") != gc:
            raise SystemExit(f"{run['hrid']} wrote {values}, not length {len(VECTOR)} and GC {gc}%")
        print(f"{run['hrid']} ran {COMPOSITION} on the worker: {len(VECTOR)} bp, GC {gc}%")
        browser.close()


def main() -> None:
    mode, *args = sys.argv[1:]
    if mode == "enroll":
        enroll(Path(args[0]), Path(args[1]))
    elif mode == "samples":
        samples(Path(args[0]), args[1])
    elif mode == "replace":
        replace(Path(args[0]), Path(args[1]))
    elif mode == "signin":
        signin(Path(args[0]))
    elif mode == "compose":
        compose(Path(args[0]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

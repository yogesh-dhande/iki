# ruff: noqa: T201 - the drill reports on the guest console.
"""In the installer drill's move scenario (ADR 0380): a postdoc's personal Iki moves its work
to the lab's Iki, each on a guest of its own, through the API as the owner's browser session
calls it. The host passes the move's folder from one guest to the other.

    python3 -B installer_vm_move.py source CA INVITATION STATE FOLDER
    python3 -B installer_vm_move.py target CA INVITATION STATE FOLDER
    python3 -B installer_vm_move.py end CA STATE FOLDER

`source` enrolls the owner, writes the work, starts the move and saves its manifest,
signature and bundles in FOLDER with the key to trust (trust.txt). `target` enrolls that
Iki's owner, imports the move, reviews and applies it, checks what arrived and saves the
receipt in FOLDER. `end`, back where it's from, signs in again and ends the move with it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import requests
from cryptography.hazmat.primitives import serialization
from deploy.dev.virtual_passkey import VirtualPasskey
from fido2.webauthn import AttestedCredentialData

ORIGIN = "https://iki.example.org"
#: The second project of the move, whose entry refers to the first's.
ELISA = "IL-6 ELISA"


def check(response: requests.Response, status: int, what: str) -> Any:  # noqa: ANN401
    if response.status_code != status:
        raise SystemExit(f"{what}: HTTP {response.status_code} {response.text[:500]}")
    return response.json() if response.content else {}


def api(
    session: requests.Session,
    method: str,
    path: str,
    body: Any = None,  # noqa: ANN401
    **extra: str,
) -> requests.Response:
    headers = {"Origin": ORIGIN, **{k.replace("_", "-"): v for k, v in extra.items()}}
    if method != "GET":
        page = session.get(f"{ORIGIN}/projects/", timeout=120)
        token = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.text)
        if token is None:
            raise SystemExit("Pages carry no CSRF token for API calls.")
        headers["X-CSRFToken"] = token.group(1)
    # A download answers with a redirect to signed storage: the caller follows it.
    return session.request(
        method,
        f"{ORIGIN}/api/v1{path}",
        json=body,
        headers=headers,
        timeout=300,
        allow_redirects=False,
    )


def until(what: str, read: Any, done: Any, minutes: float = 30) -> Any:  # noqa: ANN401
    deadline = time.monotonic() + minutes * 60
    while True:
        found = read()
        if done(found):
            return found
        if time.monotonic() > deadline:
            raise SystemExit(f"Timed out waiting for {what}: {json.dumps(found)[:800]}")
        time.sleep(5)


# --- Signing in --------------------------------------------------------------------------------


def _ceremony(session: requests.Session, step: str, body: dict[str, Any], csrf: str) -> Any:  # noqa: ANN401
    url = step if step.startswith("https://") else f"{ORIGIN}/accounts/passkey/{step}/"
    response = session.post(
        url,
        json=body,
        headers={"Origin": ORIGIN, "X-CSRFToken": csrf},
        timeout=120,
    )
    return check(response, 200, f"passkey {step}")


def _csrf(session: requests.Session, url: str) -> str:
    page = session.get(url, timeout=120)
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
    if token is None:
        raise SystemExit(f"{url} has no CSRF token.")
    return token.group(1)


def _kept(key: VirtualPasskey) -> dict[str, Any]:
    pem = key.key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return {
        "pem": pem.decode(),
        "public": base64.b64encode(bytes(key.public)).decode(),
        "handle": key.handle,
        "counter": key.counter,
    }


def _restored(kept: dict[str, Any]) -> VirtualPasskey:
    key = VirtualPasskey(ORIGIN)
    loaded = serialization.load_pem_private_key(kept["pem"].encode(), password=None)
    key.key = loaded  # type: ignore[assignment]
    key.public = AttestedCredentialData(base64.b64decode(kept["public"]))
    key.handle = kept["handle"]
    key.counter = kept["counter"]
    return key


def enroll(ca: str, invitation: Path, state: Path) -> tuple[requests.Session, VirtualPasskey]:
    """The owner sets up a passkey from the installer's one-time link and is signed in."""
    link = invitation.read_text().strip()
    page_url, _, code = link.partition("#code=")
    session = requests.Session()
    session.verify = ca
    until(
        "Iki to answer",
        lambda: session.get(f"{ORIGIN}/healthz/ready", timeout=120).status_code,
        lambda status: status == 200,
    )
    csrf = _csrf(session, page_url)
    key = VirtualPasskey(ORIGIN)
    registration = _ceremony(session, "register", {"code": code}, csrf)
    credential = key.register(registration["publicKey"])
    options = _ceremony(
        session, "confirm", {"ceremony": registration["ceremony"], "credential": credential}, csrf
    )
    _ceremony(
        session,
        "enroll",
        {"ceremony": options["ceremony"], "credential": key.assert_key(options["publicKey"])},
        csrf,
    )
    state.write_text(json.dumps({"passkey": _kept(key)}), "utf-8")
    return session, key


def sign_in(ca: str, state: Path) -> requests.Session:
    """The owner signs in again with their passkey: Iki is read-only, which sign-in isn't."""
    saved = json.loads(state.read_text("utf-8"))
    key = _restored(saved["passkey"])
    session = requests.Session()
    session.verify = ca
    until(
        "Iki to answer",
        lambda: session.get(f"{ORIGIN}/healthz/ready", timeout=120).status_code,
        lambda status: status == 200,
    )
    csrf = _csrf(session, f"{ORIGIN}/login/")
    options = _ceremony(session, "login", {}, csrf)
    _ceremony(
        session,
        "authenticate",
        {"ceremony": options["ceremony"], "credential": key.assert_key(options["publicKey"])},
        csrf,
    )
    saved["passkey"] = _kept(key)
    state.write_text(json.dumps(saved), "utf-8")
    return session


# --- Where it's from ---------------------------------------------------------------------------


def project(session: requests.Session, team: str, name: str) -> dict[str, Any]:
    made: dict[str, Any] = check(
        api(session, "POST", "/projects", {"team": team, "name": name}), 201, name
    )
    return made


def entry(session: requests.Session, project_id: str, title: str) -> tuple[Any, str]:
    body = {"project": project_id, "type": "iki/core.NotebookEntry", "values": {"title": title}}
    made = api(session, "POST", "/entities", body)
    return check(made, 201, title), made.headers.get("ETag", "")


def author_signs(session: requests.Session, project_id: str, me: str) -> None:
    """The owner chooses, in Project settings, that an author alone signs its entries."""
    members = check(api(session, "GET", f"/projects/{project_id}/members"), 200, "members")
    mine = [m["id"] for m in members["items"] if (m["user"] or {}).get("id") == me]
    name = "iki/core.notebook_review"
    installed = check(api(session, "GET", f"/starters?project={project_id}"), 200, "starters")
    [version] = [s["version"] for s in installed["items"] if s["id"] == name]
    setup = {
        "version": version,
        "project": project_id,
        "flow": "author_signed",
        "role_assignments": {"iki/core.notebook_author": mine},
    }
    plan = check(api(session, "POST", f"/starters/{name}/preview", setup), 200, "preview")
    check(
        api(session, "POST", f"/starters/{name}/apply", {**setup, "plan": plan["plan"]}),
        200,
        "flow",
    )


def sign(session: requests.Session, key: VirtualPasskey, entity: str) -> None:
    """The author signs the entry, verifying with their passkey as the sign-in page asks."""
    read = api(session, "GET", f"/entities/{entity}")
    found = check(read, 200, "the entry")
    started = check(
        api(
            session,
            "POST",
            f"/entities/{entity}/signatures",
            {
                "field": "review",
                "state": "signed",
                "entry_revision": (found["entry"] or {}).get("revision"),
                "acknowledge": True,
                "return_to": f"/entities/{entity}",
            },
            If_Match=read.headers["ETag"],
        ),
        201,
        "starting to sign",
    )
    page = f"{ORIGIN}{started['sign_in_url']}"
    csrf = _csrf(session, page)
    options = _ceremony(session, f"{page}passkey/begin/", {}, csrf)
    _ceremony(
        session,
        f"{page}passkey/finish/",
        {"ceremony": options["ceremony"], "credential": key.assert_key(options["publicKey"])},
        csrf,
    )
    signed = check(api(session, "GET", f"/entities/{entity}/signatures"), 200, "signatures")
    if len(signed["signatures"]) != 1:
        raise SystemExit(f"The entry wasn't signed: {signed}")


def source(ca: str, invitation: Path, state: Path, folder: Path) -> None:
    session, key = enroll(ca, invitation, state)
    me = check(api(session, "GET", "/me"), 200, "who signed in")
    team = check(api(session, "POST", "/teams", {"name": "Alex's bench"}), 201, "team")
    check(api(session, "PUT", f"/teams/{team['id']}/members/{me['id']}"), 200, "joining it")
    preps = project(session, team["id"], "Plasmid preps")
    elisa = project(session, team["id"], ELISA)
    for each in (preps, elisa):
        author_signs(session, each["id"], me["id"])
    check(
        api(
            session,
            "POST",
            "/signatures/certification",
            {"submitted_on": "2026-11-30", "reference": "Lab binder, section 1"},
        ),
        200,
        "certifying e-signatures",
    )
    prep, etag = entry(session, preps["id"], "pET28-IL6 miniprep, 2026-12-02")
    check(
        api(
            session,
            "PATCH",
            f"/entities/{prep['id']}",
            {"values": {"title": "pET28-IL6 miniprep, 2026-12-02 (312 ng/uL)"}},
            If_Match=etag,
        ),
        200,
        "editing the prep",
    )
    sign(session, key, prep["id"])
    assay, _ = entry(session, elisa["id"], "IL-6 sandwich ELISA, plate 1")
    check(
        api(
            session,
            "POST",
            f"/entities/{assay['id']}/comment-threads",
            {"body": "Standard curve R2 0.997; repeat the 1:8 dilution.", "revision": 1},
        ),
        201,
        "a comment",
    )
    print("The owner wrote two projects' work: an edit, a signature and a comment.")

    move = check(
        api(session, "POST", "/moves", {"reason": "Joining the Ramirez lab at the institute"}),
        202,
        "starting the move",
    )
    refused = api(
        session, "POST", f"/entities/{prep['id']}/comment-threads", {"body": "x", "revision": 2}
    )
    if refused.status_code != 409 or f"move {move['id']}" not in refused.text:
        raise SystemExit(f"A write during the move wasn't refused: HTTP {refused.status_code}")
    print("Iki is read-only for the move, and says so.")
    move = until(
        "the move's bundles",
        lambda: check(api(session, "GET", f"/moves/{move['id']}"), 200, "the move"),
        lambda m: m["state"] != "exporting",
    )
    if move["state"] != "ready":
        raise SystemExit(f"The move {move['state']}: {move['error']}")
    if {p["name"] for p in move["projects"]} != {"Plasmid preps", ELISA}:
        raise SystemExit(f"The move should take both projects: {move}")
    signed = check(api(session, "GET", f"/moves/{move['id']}/manifest"), 200, "manifest")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "move.json").write_text(signed["manifest"], "utf-8")
    (folder / "move.json.sig").write_text(signed["signature"], "utf-8")
    document = json.loads(signed["manifest"])
    for line in move["projects"]:
        export = line["export"]
        content = api(session, "GET", f"/bundles/{export['id']}/content")
        if content.status_code != 302:
            raise SystemExit(f"Downloading {export['file_name']}: HTTP {content.status_code}")
        data = requests.get(content.headers["Location"], verify=ca, timeout=300).content
        if hashlib.sha256(data).hexdigest() != export["sha256"]:
            raise SystemExit(f"{export['file_name']} arrived damaged.")
        (folder / export["file_name"]).write_bytes(data)
    trust = f"{document['source']['deployment_id']}={document['source']['key']}"
    (folder / "trust.txt").write_text(trust + "\n", "utf-8")
    saved = json.loads(state.read_text("utf-8"))
    # The passkey as it is now: signing counted its uses, and a sign-in that counts fewer is
    # refused as a cloned key's.
    saved.update(move=move["id"], prep=prep["id"], passkey=_kept(key))
    state.write_text(json.dumps(saved), "utf-8")
    print(
        f"Move {move['id']} is ready: {len(move['projects'])} projects, order {document['order']}."
    )


# --- Where it goes -----------------------------------------------------------------------------


def target(ca: str, invitation: Path, state: Path, folder: Path) -> None:
    session, _ = enroll(ca, invitation, state)
    me = check(api(session, "GET", "/me"), 200, "who signed in")
    team = check(api(session, "POST", "/teams", {"name": "Ramirez lab"}), 201, "team")
    check(api(session, "PUT", f"/teams/{team['id']}/members/{me['id']}"), 200, "joining it")
    # The lab has a project of that name already: the moved one is renamed.
    project(session, team["id"], "Plasmid preps")
    manifest = (folder / "move.json").read_text("utf-8")
    document = json.loads(manifest)
    started = check(
        api(
            session,
            "POST",
            "/move-imports",
            {
                "manifest": manifest,
                "signature": (folder / "move.json.sig").read_text("utf-8").strip(),
                "team": team["id"],
                "names": {"plasmid-preps": "Plasmid preps (Alex Rivera)"},
                "people_mapping": {
                    "name": "people.csv",
                    # The personal install's owner typed their address, which nobody
                    # verified: the reviewed mapping says they're the lab's account here.
                    "csv": "source,target\nowner@example.org,owner@example.org\n",
                },
            },
        ),
        201,
        "importing the move",
    )
    files = {p["id"]: p["bundle"]["file"] for p in document["projects"]}
    for upload in started["uploads"]:
        data = (folder / files[upload["source_project"]]).read_bytes()
        size = upload["parts"][0]["size"]
        for part in upload["parts"]:
            chunk = data[(part["number"] - 1) * size :][: part["size"]]
            sent = requests.put(part["url"], data=chunk, verify=ca, timeout=300)
            if sent.status_code != 200:
                raise SystemExit(f"Sending a part: HTTP {sent.status_code}")
        completed = api(session, "POST", f"/imports/{upload['bundle_import']}/complete")
        if completed.status_code not in (200, 202):
            raise SystemExit(f"Completing an upload: HTTP {completed.status_code}")
    move_id = started["id"]

    def read() -> Any:  # noqa: ANN401
        return check(api(session, "GET", f"/move-imports/{move_id}"), 200, "the move")

    move = until("the move's plans", read, lambda m: m["state"] != "importing")
    if move["state"] != "review":
        raise SystemExit(f"The move isn't ready to review: {json.dumps(move)[:1500]}")
    if (move["people_mapping"] or {}).get("name") != "people.csv":
        raise SystemExit(f"The move has no mapping: {move['people_mapping']}")
    for line in move["projects"]:
        plan = line["bundle_import"]["plan"]
        if plan["problems"]:
            raise SystemExit(f"{line['name']} can't be applied: {plan['problems']}")
        # One mapping for the whole move: each project's import has it, and it says who
        # the owner is here.
        made = line["bundle_import"]["id"]
        people = check(api(session, "GET", f"/imports/{made}/people"), 200, "its people")
        owner = [p for p in people["items"] if p["email"] == "owner@example.org"]
        if [(p["matched_by"], (p["user"] or {}).get("id")) for p in owner] != [
            ("mapping", me["id"])
        ]:
            raise SystemExit(f"{line['name']}'s owner isn't mapped to {me['id']}: {owner}")
    print("Each project of the move is planned:", [p["project"]["name"] for p in move["projects"]])
    check(
        api(
            session,
            "POST",
            f"/move-imports/{move_id}/apply",
            {"plan": move["plan"], "reason": "Alex Rivera joins the Ramirez lab"},
        ),
        202,
        "applying the move",
    )
    move = until("the move to apply", read, lambda m: m["state"] not in ("review", "applying"))
    if move["state"] != "complete":
        raise SystemExit(f"The move didn't complete: {json.dumps(move)[:1500]}")

    # What arrived: the prep with its history, imported from the personal Iki.
    found = check(
        api(session, "GET", "/entities?type=iki/core.NotebookEntry&limit=50"), 200, "entries"
    )
    titles = {e["title"]: e for e in found["items"]}
    prep = titles.get("pET28-IL6 miniprep, 2026-12-02 (312 ng/uL)")
    if prep is None:
        raise SystemExit(f"The prep didn't arrive: {sorted(titles)}")
    revisions = check(api(session, "GET", f"/entities/{prep['id']}/revisions"), 200, "history")
    if len(revisions["items"]) < 3:
        raise SystemExit(f"The prep's history didn't arrive: {revisions}")
    origins = check(api(session, "GET", f"/entities/{prep['id']}/bundles"), 200, "origins")
    if not origins["items"] or "Alex Rivera" not in origins["items"][0]["deployment"]:
        raise SystemExit(f"The prep doesn't say where it's from: {origins}")
    signed = check(api(session, "GET", f"/entities/{prep['id']}/signatures"), 200, "signatures")
    if [s["signer_name"] for s in signed["signatures"]] != ["Alex Rivera"]:
        raise SystemExit(f"The prep's signature didn't arrive: {signed}")
    assay = titles.get("IL-6 sandwich ELISA, plate 1")
    if assay is None:
        raise SystemExit("The ELISA didn't arrive.")
    threads = check(
        api(session, "GET", f"/entities/{assay['id']}/comment-threads"), 200, "comments"
    )
    if not threads["items"]:
        raise SystemExit("The ELISA's comment didn't arrive.")
    print("The work arrived with its history, signature, comment and where it's from.")
    receipt = check(api(session, "GET", f"/move-imports/{move_id}/receipt"), 200, "receipt")
    (folder / "receipt.json").write_text(json.dumps(receipt), "utf-8")
    print(f"Move {move_id} is complete; its receipt is saved.")


def end(ca: str, state: Path, folder: Path) -> None:
    session = sign_in(ca, state)
    saved = json.loads(state.read_text("utf-8"))
    receipt = json.loads((folder / "receipt.json").read_text("utf-8"))
    ended = check(
        api(
            session,
            "POST",
            f"/moves/{saved['move']}/end",
            {"reason": "Everything is on the institute's Iki", "receipt": receipt},
        ),
        200,
        "ending the move",
    )
    if ended["state"] != "ended":
        raise SystemExit(f"The move didn't end: {ended}")
    now = check(api(session, "GET", f"/entities/{saved['prep']}"), 200, "the prep")
    check(
        api(
            session,
            "POST",
            f"/entities/{saved['prep']}/comment-threads",
            {"body": "Moved to the institute's Iki.", "revision": now["revision"]},
        ),
        201,
        "a write after the move",
    )
    print(f"Move {saved['move']} ended: this Iki is writable again and kept its work.")


def main() -> None:
    command, *args = sys.argv[1:]
    if command == "source":
        source(args[0], Path(args[1]), Path(args[2]), Path(args[3]))
    elif command == "target":
        target(args[0], Path(args[1]), Path(args[2]), Path(args[3]))
    elif command == "end":
        end(args[0], Path(args[1]), Path(args[2]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

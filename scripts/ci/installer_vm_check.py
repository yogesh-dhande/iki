# ruff: noqa: T201 - the drill reports on the guest console.
"""In the installer drill's guest: Iki answers over HTTPS, the owner enrolls a passkey
from the installer's one-time link, and a notebook entry and a plasmid written through the
API read back: the plasmid's type is a first-party plugin's, which every installation has
(ADR 0400). The DNA plugin's backend action runs on the installation's worker and writes
the plasmid's sequence's composition (ADR 0401). Then the owner adds a file, and Admin →
Backup health shows the installer's backups.

    python3 -B installer_vm_check.py enroll CA INVITATION STATE
    python3 -B installer_vm_check.py overlap
    python3 -B installer_vm_check.py backup|backup-lost-reply
    python3 -B installer_vm_check.py read CA STATE
    python3 -B installer_vm_check.py upload CA STATE
    python3 -B installer_vm_check.py health CA STATE passed|failed LOCATION

`enroll` keeps the session, the entry and the plasmid in STATE, so `read` can check them
again, and run the action again, after k3s restarts and upgrades. Runs with Ubuntu's
python3-requests and python3-fido2.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests
from deploy.dev.virtual_passkey import VirtualPasskey

ORIGIN = "https://iki.example.org"
TITLE = "Plasmid miniprep yields, installer drill"
#: pUC19's multiple cloning site, EcoRI to HindIII, as the drill's small circular vector.
VECTOR = "GAATTCGAGCTCGGTACCCGGGGATCCTCTAGAGTCGACCTGCAGGCATGCAAGCTT"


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
    # The installer's file holds the owner's one-time link, its code in the fragment.
    link = invitation.read_text().strip()
    page_url, _, fragment = link.partition("#code=")
    if page_url != f"{ORIGIN}/accounts/passkey/setup/" or not fragment:
        raise SystemExit("The installer's file holds no enrolment link for this Iki.")
    code = fragment
    session = requests.Session()
    session.verify = ca
    ready = session.get(f"{ORIGIN}/healthz/ready", timeout=120)
    if ready.status_code != 200:
        raise SystemExit(f"Iki is not ready: HTTP {ready.status_code}")
    page = session.get(page_url, timeout=120)
    if "Set up your passkey" not in page.text:
        raise SystemExit("The link's page does not offer passkey setup.")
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
    print("The owner enrolled a passkey from the installer's link and signed in.")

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
    name = "iki/core.notebook_review"
    starter = f"/starters/{name}"
    # The installed starter's version, as Project settings shows it: the preview refuses another.
    installed = check(api(session, "GET", f"/starters?project={project['id']}"), 200, "starters")
    [version] = [s["version"] for s in installed["items"] if s["id"] == name]
    setup = {
        "version": version,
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
    # The plasmid plugin's type: its sequence is the DNA plugin's registry entry.
    sequence = check(
        api(
            session,
            "POST",
            "/entities",
            {
                "project": project["id"],
                "type": "iki/dna.DNASequence",
                "values": {"name": "pUC19 MCS vector", "bases": VECTOR, "topology": "circular"},
            },
        ),
        201,
        "DNA sequence",
    )
    plasmid = check(
        api(
            session,
            "POST",
            "/entities",
            {
                "project": project["id"],
                "type": "iki/plasmid.Plasmid",
                "values": {"sequence": sequence["entry"]["id"]},
            },
        ),
        201,
        "plasmid",
    )
    state.write_text(
        json.dumps(
            {
                "cookies": session.cookies.get_dict(),
                "entry": entry["id"],
                "plasmid": plasmid["id"],
                "project": project["id"],
                "sequence": sequence["id"],
            }
        ),
        "utf-8",
    )
    read(ca, state)


def signed_in(ca: str, state: Path) -> tuple[requests.Session, dict[str, Any]]:
    saved = json.loads(state.read_text("utf-8"))
    session = requests.Session()
    session.verify = ca
    for name, value in saved["cookies"].items():
        session.cookies.set(name, value, domain="iki.example.org", secure=True)
    return session, saved


def read(ca: str, state: Path) -> None:
    session, saved = signed_in(ca, state)
    entry = check(api(session, "GET", f"/entities/{saved['entry']}"), 200, "reading the entry")
    if entry["values"].get("title") != TITLE:
        raise SystemExit(f"The entry read back differs: {entry['values']}")
    print(f"Read back notebook entry {entry['id']}: {TITLE}")
    plasmid = check(
        api(session, "GET", f"/entities/{saved['plasmid']}"), 200, "reading the plasmid"
    )
    if plasmid["type"] != "iki/plasmid.Plasmid" or not plasmid["hrid"].startswith("PLS"):
        raise SystemExit(f"The plasmid read back differs: {plasmid['type']} {plasmid['hrid']}")
    print(f"Read back plasmid {plasmid['hrid']}")
    compose(session, saved)


#: The DNA plugin's backend action, in its environment in the worker's image.
COMPOSITION = "iki/dna.compute_composition"


def compose(session: requests.Session, saved: dict[str, Any]) -> None:
    """The plasmid's sequence's length and GC content, worked out by the installation's
    backend worker and written back to the sequence (ADR 0401)."""
    # Not the results of an earlier read's run: this release's worker runs it again.
    body = {
        "project": saved["project"],
        "inputs": {"sequence": saved["sequence"]},
        "params": {},
        "reuse": False,
    }
    launched = check(api(session, "POST", f"/actions/{COMPOSITION}/runs", body), 201, COMPOSITION)
    # A worker that has just restarted registers again first.
    deadline = time.monotonic() + 600
    while True:
        run = check(api(session, "GET", f"/runs/{launched['id']}"), 200, "the run")
        if run["status"] in {"succeeded", "failed", "cancelled"}:
            break
        if time.monotonic() > deadline:
            raise SystemExit(f"{run['hrid']} is still {run['status']} after 10 minutes: {run}")
        time.sleep(5)
    if run["status"] != "succeeded" or run.get("reused_from"):
        raise SystemExit(f"{run['hrid']} ({COMPOSITION}) {run['status']}: {run.get('error')}")
    values = check(
        api(session, "GET", f"/entities/{saved['sequence']}"), 200, "reading the sequence"
    )["values"]
    gc = round(100 * sum(base in "GC" for base in VECTOR) / len(VECTOR), 2)
    if values.get("length") != len(VECTOR) or values.get("gc_content") != gc:
        raise SystemExit(f"{run['hrid']} wrote {values}, not length {len(VECTOR)} and GC {gc}%")
    print(f"{run['hrid']} ran {COMPOSITION} on the worker: {len(VECTOR)} bp, GC {gc}%")


YIELDS = b"""prep,plasmid,elution_ul,ng_per_ul,a260_280
MP-0412,pUC19-GFP,50,182.4,1.88
MP-0413,pUC19-GFP,50,176.9,1.87
MP-0414,pET28a-Cas9,50,94.2,1.91
"""


def upload(ca: str, state: Path) -> None:
    """A file in the project, as a browser adds one: so a backup holds a file's bytes."""
    session, saved = signed_in(ca, state)
    body = {
        "project": saved["project"],
        "name": "miniprep-yields-2026-12-05.csv",
        "media_type": "text/csv",
        "size": len(YIELDS),
        "sha256": hashlib.sha256(YIELDS).hexdigest(),
    }
    started = check(api(session, "POST", "/uploads", body), 201, "starting the upload")
    for part in started["parts"]:
        start = (part["number"] - 1) * started["part_size"]
        put = session.put(part["url"], data=YIELDS[start : start + part["size"]], timeout=120)
        if put.status_code != 200:
            raise SystemExit(f"Uploading part {part['number']}: HTTP {put.status_code}")
    completed = api(session, "POST", f"/uploads/{started['id']}/complete")
    if completed.status_code not in {200, 202}:
        raise SystemExit(f"Completing the upload: HTTP {completed.status_code} {completed.text}")
    deadline = time.monotonic() + 1200
    while True:
        found = check(api(session, "GET", f"/uploads/{started['id']}"), 200, "the upload")
        if found["state"] == "ready":
            break
        if found["state"] not in {"pending", "checking", "scanning"}:
            raise SystemExit(f"The upload ended {found['state']}: {found['error']}")
        if time.monotonic() > deadline:
            raise SystemExit(f"The upload is still {found['state']} after 20 minutes.")
        time.sleep(10)
    print(f"Added {body['name']} ({len(YIELDS)} bytes) to the project.")


def health(ca: str, state: Path, expected: str, location: str) -> None:
    """Admin → Backup health, as the Org Admin reads it, after the installer's backups."""
    session, _ = signed_in(ca, state)
    found = check(api(session, "GET", "/backup-health"), 200, "backup health")
    backups = found["installer_backups"]
    if found["source"] != "installer" or backups is None:
        raise SystemExit(f"Backup health shows no installer backups: {found}")
    if backups["target"]["location"] != location:
        raise SystemExit(f"Backups go to {backups['target']['location']}, not {location}.")
    checks = {item["key"]: item for item in found["checks"]}
    drill = checks["restore_drill"]
    test = backups["last_restore_test"] or {}
    print(f"Backup health: {drill['label']}: {drill['state']}. {drill['note']}")
    if expected == "passed":
        if test.get("result") != "passed" or drill["state"] != "good":
            raise SystemExit(f"The restore test isn't shown as passed: {drill}, {test}")
        for key in ("database", "backup_keys", "backup_files"):
            if checks[key]["state"] != "good":
                raise SystemExit(f"{checks[key]['label']} is {checks[key]['state']}: {checks[key]}")
        point = backups["latest_point"]
        if point is None or point["files_versions"] < 1 or not test.get("files_checked"):
            raise SystemExit(f"The point holds no file, or the test checked none: {backups}")
        print(
            f"Point {point['id']}: {point['files_versions']} file versions; the restore test "
            f"took {test['duration_seconds']} s and checked {test['files_checked']} files."
        )
    else:
        if test.get("result") != "failed" or drill["alert"] != "restore_test_failed":
            raise SystemExit(f"The failed restore test isn't an alert: {drill}, {test}")
        print(f"The failed restore test is an alert, stage {test['stage']}: {test['message']}")


def start_service(service: str, *, lose_reply: bool = False) -> None:
    """Long-running jobs use the packaged reply check without holding up updates."""
    from deploy.installer import install, systemd

    starts = 0

    def run(
        *command: str, timeout: float, check: bool, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        nonlocal starts
        if command[1] == "start":
            starts += 1
            if starts > 1:
                raise SystemExit("Tried to replay the backup.")
        result = install.run_command(*command, timeout=timeout, check=check, env=env)
        if lose_reply and command[1] == "start" and result.returncode == 0:
            result.returncode = 1
            result.stderr = b"Failed to wait for response: Connection reset by peer"
        return result

    systemd.Controller(run, {})("start", service, timeout=1500)
    if lose_reply:
        print(f"Verified {service} after a lost reply with {starts} start.")


def overlap() -> None:
    """Pause the restore after key retrieval but before its database and file reads."""
    service = "iki-restore-test.service"
    with subprocess.Popen([sys.executable, __file__, "restore"]) as restore:  # noqa: S603
        deadline = time.monotonic() + 300
        while not subprocess.check_output(
            [
                "/usr/local/bin/k3s",
                "kubectl",
                "--kubeconfig",
                "/etc/rancher/k3s/k3s.yaml",
                "get",
                "namespace",
                "iki-restore-test",
                "--ignore-not-found",
                "-o",
                "name",
            ]
        ):
            if restore.poll() is not None or time.monotonic() >= deadline:
                raise SystemExit("The restore test did not reach database recovery.")
            time.sleep(1)
        signal = ["/usr/bin/systemctl", "kill", "--kill-whom=main", service]
        subprocess.run([*signal, "--signal=STOP"], check=True)  # noqa: S603
        try:
            selected = Path("/run/iki-restore-point.lock").read_text()
            start_service("iki-backup.service")
            points = json.loads(
                subprocess.check_output(
                    [
                        "/var/lib/iki-installer/bin/restic",
                        "--no-cache",
                        "-r",
                        "/srv/iki-backup",
                        "--password-file",
                        "/etc/iki/backup/repository.key",
                        "snapshots",
                        "--json",
                        "--tag",
                        "iki-part=point",
                    ]
                )
            )
            latest = max(points, key=lambda p: p["time"])["id"]
            if selected == latest or selected not in {p["id"] for p in points}:
                raise SystemExit("The new backup and the selected point must both be present.")
            print(f"Backup {latest} finished while restoring {selected}", flush=True)
        finally:
            subprocess.run([*signal, "--signal=CONT"], check=True)  # noqa: S603
        if restore.wait():
            raise SystemExit("The overlapping restore test failed.")


def main() -> None:
    mode, *args = sys.argv[1:]
    if mode == "enroll":
        enroll(args[0], Path(args[1]), Path(args[2]))
    elif mode == "read":
        read(args[0], Path(args[1]))
    elif mode == "upload":
        upload(args[0], Path(args[1]))
    elif mode == "restore":
        start_service("iki-restore-test.service")
    elif mode in {"backup", "backup-lost-reply"}:
        start_service("iki-backup.service", lose_reply=mode == "backup-lost-reply")
    elif mode == "overlap":
        overlap()
    elif mode == "health":
        health(args[0], Path(args[1]), args[2], args[3])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

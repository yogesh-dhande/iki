"""What a Compute admin does in Iki to connect the container Slurm cluster (ADR 0133), and
a check that a run goes through it, for ``make dev-slurm`` (deploy/dev/slurm/up.sh).

It calls the API as Iki's pages do, signed in through Keycloak as the dev cluster's admin
(bob, who ``make dev-sso`` or ``make dev-e2e`` made an Org Admin), and as alice.

  connect.py token                   Make a Container token for hpc1 (Compute → Workers),
                                     and print its ID and the token.
  connect.py revoke-token ID         Revoke that token, once its one worker registered.
  connect.py registered WORKER_ID    Exit 0 if that worker is registered and not revoked.
  connect.py online                  Wait until hpc1 has a worker online.
  connect.py check                   Run iki/protein.align_multiple as alice, on Slurm.
"""

from __future__ import annotations

import argparse
import secrets
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import requests
from deploy.dev.sso import (
    HBA,
    HBB,
    MB,
    api_call,
    entry_of,
    every,
    fail,
    followed,
    ok,
    organism,
    route,
    sign_in_as,
)

CLUSTER = "hpc1"
TEMPLATE = "hpc1-batch"
ACTION = "iki/protein.align_multiple"


def admin() -> requests.Session:
    """The dev cluster's admin, signed in as in a browser. An Org Admin manages compute only
    as a Compute Admin too, so bob, the Org Admin, gives himself that role first (Admin →
    People), as a lab's Org Admin connecting its cluster would."""
    session = sign_in_as("bob")
    me = api_call(session, "GET", "/me").json()
    if "compute_admin" not in me["org_roles"]:
        path = f"/users/{me['id']}/org-roles"
        roles = [*me["org_roles"], "compute_admin"]
        if api_call(session, "PUT", path, {"roles": roles}).status_code != 200:
            fail("bob couldn't be made a Compute Admin: is he an Org Admin (make dev-sso)?")
        # On stderr: `token` prints only the token on stdout.
        sys.stderr.write("  bob, an Org Admin, is now a Compute Admin too (Admin → People)\n")
    return session


def cluster(session: requests.Session) -> dict[str, Any] | None:
    """hpc1 as Compute → Slurm shows it, or None if the deployment has no such cluster."""
    got = api_call(session, "GET", "/compute/slurm-clusters?limit=100")
    if got.status_code != 200:
        fail(f"Compute → Slurm answered HTTP {got.status_code}: {got.text[:300]}")
    return next((c for c in got.json()["items"] if c["name"] == CLUSTER), None)


def token() -> None:
    """Compute → Workers → Registration tokens: Tier Container, Slurm cluster hpc1, expiring
    in a day, as an admin connecting one login node would."""
    session = admin()
    if cluster(session) is None:
        fail(f"Compute → Slurm doesn't list {CLUSTER}: the deployment has no Slurm template")
    made = api_call(
        session,
        "POST",
        "/compute/registration-tokens",
        {
            "label": f"{CLUSTER} login node (make dev-slurm)",
            "tier": "container",
            "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            "teams": [],
            "projects": [],
            "labels": [],
            "slurm_cluster": CLUSTER,
            "auto_approve": True,
        },
    )
    if made.status_code != 201:
        fail(f"making a registration token answered HTTP {made.status_code}: {made.text[:300]}")
    body = made.json()
    sys.stdout.write(f"{body['id']} {body['token']}\n")


def revoke_token(token_id: str) -> None:
    """The token did its job: no other machine can register with it. Its worker keeps
    working."""
    got = api_call(
        admin(), "POST", f"/compute/registration-tokens/{token_id}/revoke", {"workers": False}
    )
    if got.status_code != 200:
        fail(f"revoking registration token {token_id} answered HTTP {got.status_code}")


def registered(worker_id: str) -> None:
    workers = every(admin(), "/compute/workers?tier=container")
    if not any(
        w["id"] == worker_id
        and w["slurm_cluster"] == CLUSTER
        and w["status"] in ("online", "offline")
        for w in workers
    ):
        sys.exit(1)


def online(within: int = 120) -> None:
    session = admin()
    deadline = time.monotonic() + within
    while (found := cluster(session)) is None or not found["workers_online"]:
        if time.monotonic() > deadline:
            fail(f"no worker on {CLUSTER} came online within {within} seconds: {found}")
        time.sleep(2)
    ok(f"Compute → Slurm: {CLUSTER} has {found['workers_online']} worker online")


def protein(alice: requests.Session, project: dict[str, Any], name: str, sequence: str) -> str:
    """A globin, as a project would have it registered; a few residues changed, so each
    check aligns proteins of its own and nothing reuses an earlier run's result."""
    residues = list(sequence)
    for _ in range(3):
        at = 1 + secrets.randbelow(len(residues) - 1)
        residues[at] = secrets.choice("ACDEFGHIKLMNPQRSTVWY")
    body = {
        "type": "iki/protein.Protein",
        "project": project["id"],
        "values": {
            "name": name,
            "sequence": "".join(residues),
            "organism": organism(alice, project, 9606, "Homo sapiens"),
        },
    }
    made = api_call(alice, "POST", "/entities", body)
    if made.status_code not in (200, 201):
        fail(f"registering {name} answered HTTP {made.status_code}: {made.text[:300]}")
    return str(made.json()["id"])


def check(within: int) -> None:
    """alice aligns three globins with MAFFT. The deployment binds MAFFT's environment to
    hpc1-batch, so the run waits in Slurm's queue, runs under Apptainer on the cluster's
    node, and its alignment comes back through the login node's worker."""
    alice = sign_in_as("alice")
    mine = api_call(alice, "GET", "/projects?member=true&limit=100").json()["items"]
    if not mine:
        fail("alice is in no project: run make dev-e2e first, which makes one")
    project = mine[0]
    ids = [
        protein(alice, project, name, sequence)
        for name, sequence in (("HBA_HUMAN", HBA), ("HBB_HUMAN", HBB), ("MB_HUMAN", MB))
    ]
    started = time.monotonic()
    launched = api_call(
        alice,
        "POST",
        f"/actions/{ACTION}/runs",
        {
            "project": project["id"],
            "inputs": {"proteins": ids[1:], "reference": ids[0]},
            "params": {},
            "reuse": False,
        },
    )
    if launched.status_code != 201:
        fail(f"launching {ACTION} answered HTTP {launched.status_code}: {launched.text[:300]}")
    run = followed(alice, launched.json(), within=within)
    took = time.monotonic() - started
    if run["status"] != "succeeded":
        fail(f"{run['hrid']} ({ACTION}) {run['status']}: {run['error']}")
    (attempt,) = every(alice, f"/runs/{run['id']}/attempts")
    placed = attempt["slurm"] or {}
    if attempt["template"] != TEMPLATE or placed.get("cluster") != CLUSTER:
        fail(f"{run['hrid']} didn't run on {CLUSTER}'s {TEMPLATE}: {attempt}")
    if placed["state"] != "COMPLETED" or not placed["slurm_id"] or placed["exit_code"] != "0:0":
        fail(f"{run['hrid']}'s Slurm job didn't complete: {placed}")
    created = [e for e in run.get("effects") or [] if e["kind"] == "created"]
    if [e["type"] for e in created] != ["iki/core.Alignment"]:
        fail(f"{run['hrid']} created {created}, not one iki/core.Alignment")
    values = api_call(alice, "GET", f"/entities/{created[0]['entity']}").json()["values"]
    reference = api_call(alice, "GET", f"/entities/{ids[0]}").json()
    if len(values["members"]) != 3 or values["reference"] != entry_of(reference):
        fail(f"{created[0]['hrid']} is {values}")

    def at(field: str) -> datetime:
        return datetime.fromisoformat(placed[field])

    queued = (at("started_at") - at("submitted_at")).total_seconds()
    ran = (at("ended_at") - at("started_at")).total_seconds()
    ok(
        f"{run['hrid']} ran {ACTION} on Slurm: job {placed['slurm_id']} in partition "
        f"{placed['partition']}, account {placed['account']}, on {placed['nodes']}, "
        f"{placed['state']} ({placed['exit_code']}), making {created[0]['hrid']}: "
        f"{values['method']}"
    )
    ok(
        f"launch to result {took:.0f}s; in Slurm's queue {queued:.0f}s, on its node "
        f"{ran:.0f}s; sacct: {placed['usage']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--iki-port", type=int, default=8000)
    parser.add_argument("--keycloak-port", type=int, default=8080)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("token")
    commands.add_parser("revoke-token").add_argument("token_id")
    commands.add_parser("registered").add_argument("worker_id")
    commands.add_parser("online")
    checking = commands.add_parser("check")
    checking.add_argument("--within", type=int, default=1800, help="seconds to wait for it")
    args = parser.parse_args()
    route(args.iki_port, args.keycloak_port)
    match args.command:
        case "token":
            token()
        case "revoke-token":
            revoke_token(args.token_id)
        case "registered":
            registered(args.worker_id)
        case "online":
            online()
        case "check":
            check(args.within)


if __name__ == "__main__":
    main()

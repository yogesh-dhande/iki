"""A signed specification, exported as a collection and verified offline.

Alice is QA for a lab moving its approved specifications to another Iki deployment. In a
new project, the sodium chloride release specification (from the public USP monograph
excerpt) has a draft version; she signs its approval, signing in again at Keycloak with an
authenticator code. From the project's specification versions she saves what the list
shows as a collection, and exports the collection from the project's Settings, saying why.
Once the bundle is ready she downloads it, checks its SHA-256 against the one the page
shows, and runs `iki bundle verify` on it, offline, trusting only the dev deployment's
public bundle key: the bundle is valid, and it carries her signature, valid, with the
record it signed.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k signed_collection_export
"""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from deploy.dev import sso
from deploy.dev.journeys.lab import (
    Lab,
    SignIn,
    give_lab_roles,
    hrid_of,
    pick,
    sign,
    stamp,
    step,
    toast,
)
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[3]
SPECIFICATION = json.loads(
    (ROOT / "plugins/qc/tests/data/sodium-chloride-specification.json").read_text("utf-8")
)
#: Iki's own command line, as the lab installs it: the workspace's.
IKI_CLI = Path(sys.executable).with_name("iki")
#: How long an export may take to be written: a worker writes and signs it.
EXPORT_PATIENCE_MS = 3 * 60_000


def arrange(lab: Lab, project: dict[str, Any]) -> str:
    """Alice's QA role, and the draft specification version she signs."""
    alice = lab.api("alice")
    give_lab_roles(lab, project, "alice", "iki/lab_roles.qa")
    material = sso.created(
        alice,
        project,
        "iki/small_molecule.Compound",
        {
            "name": "Sodium chloride",
            "smiles": "[Na+].[Cl-]",
            "inchikey": "FAPWRFPIFSIZLT-UHFFFAOYSA-M",
            "pubchem_cid": "5234",
        },
    )
    schedule = sso.created(
        alice, project, "iki/qc.SpecificationSchedule", {"material": material["id"]}
    )
    version = sso.created(
        alice,
        project,
        "iki/qc.SpecificationVersion",
        {"schedule": schedule["id"], **SPECIFICATION},
    )
    return str(version["hrid"])


def deployment_key() -> str:
    """The dev deployment's public bundle key, as DEPLOYMENT=KEY: what an importing lab
    lists as trusted, read from the deployment itself."""
    out = sso.kubectl(
        "exec", sso.OPS["target"], "-c", "web", "--", "iki-server", "bundle_key", "--public"
    )
    key = out.strip().splitlines()[-1]
    assert re.fullmatch(r"[\w.-]+=ed25519:\S+", key), out
    return key


def test_export_a_signed_records_collection_and_verify_it_offline(
    lab: Lab, sign_in: SignIn, tmp_path: Path
) -> None:
    project = lab.project("Specification transfer")
    version = arrange(lab, project)
    alice = sign_in("alice", project)
    name = f"Approved specifications {stamp()}"
    why = "Approved release specifications, for the production deployment"

    with step("Alice, as QA, signs the specification version's approval"):
        sign(alice, version, "Approval", "Approval", "Approved for publication")

    with step("Alice saves the project's specification versions as a collection"):
        page = alice.open(f"/projects/{project['slug']}/entities/?type=iki/qc.SpecificationVersion")
        page.get_by_role("table").get_by_role("link", name=version).first.wait_for()
        page.get_by_role("button", name="Save as collection").click()
        dialog = page.get_by_role("alertdialog", name="Save as a collection")
        dialog.get_by_role("textbox", name="Name", exact=True).fill(name)
        dialog.get_by_role("radio", name=re.compile(r"^These entities")).check()
        dialog.get_by_role("button", name="Save collection").click()
        toast(page, re.compile(r"^Saved the collection "))
        collection = hrid_of(page)

    with step("Alice exports the collection from the project's Settings, saying why"):
        page = alice.open(f"/projects/{project['slug']}/settings/")
        export = page.locator("section", has=page.get_by_role("heading", name="Export", exact=True))
        pick(export.get_by_role("combobox", name="Collection"), collection)
        export.get_by_role("textbox", name="Why").fill(why)
        export.get_by_role("button", name="Export", exact=True).click()
        toast(page, re.compile(r"^Exporting .*listed below once it’s written\.$"))

    with step("Alice waits for the bundle to be ready, and downloads it"):
        row = export.get_by_role("row").filter(has_text=why)
        expect(row.get_by_text("Ready", exact=True)).to_be_visible(timeout=EXPORT_PATIENCE_MS)
        shown = row.locator("code").get_attribute("title")
        with page.expect_download() as downloading:
            row.get_by_role("link", name=re.compile(r"^Download")).click()
        bundle = tmp_path / downloading.value.suggested_filename
        downloading.value.save_as(bundle)

    with step("Alice checks the file's SHA-256 against the one the page shows"):
        assert hashlib.sha256(bundle.read_bytes()).hexdigest() == shown

    with step("Alice verifies it offline, trusting the deployment's public key"):
        checked = subprocess.run(  # noqa: S603 - Iki's own CLI, fixed arguments
            [str(IKI_CLI), "bundle", "verify", str(bundle), "--trust", deployment_key(), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert checked.returncode == 0, checked.stdout + checked.stderr
        verdict = json.loads(checked.stdout)
        assert verdict["valid"] and verdict["bundle"]["trusted"], verdict
        assert verdict["bundle"]["sha256"] == shown, verdict["bundle"]
        signed = [s for s in verdict["signatures"] if s["hrid"] == version]
        assert len(signed) == 1, verdict["signatures"]
        assert signed[0]["valid"] and signed[0]["status"] == "carried", signed[0]

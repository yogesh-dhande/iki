"""A bought lot released on its certificate of analysis, against a pinned specification.

Alice runs QC for a lab that buys sodium chloride (PubChem CID 5234). A new lot has
arrived and sits in quarantine. She writes the material's release specification from the
public USP monograph excerpt (Sodium Chloride, official 1 December 2015): a specification
schedule, and its first version with its two criteria, the assay at 99.0 to 100.5 % on the
dried basis and loss on drying at most 0.5 %. As QA she signs its approval, and publishes
it to the schedule. From the lot's QC release tab she opens release testing, which pins
that version; she records the assay (99.9 %) and loss on drying (0.2 %), and prepares the
certificate, which shows both passing. Carol, who did none of it, signs its review; alice
issues the certificate of analysis and carol signs that too. Then carol, as Lot QA,
signs the lot's QA release on it, and the lot is Released. Each signature is given by
signing in again at Keycloak with an authenticator code.

The project follows the Lot release testing starter's Research flow: one independent
reviewer signs each certificate. Regulated QC would also need the deployment's
certificate issuer to be set, which the dev cluster leaves to each lab.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k lot_release
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from deploy.dev import sso
from deploy.dev.journeys.lab import (
    Lab,
    SignIn,
    created,
    give_lab_roles,
    hrid_of,
    new_record,
    pick,
    run_action,
    sign,
    start_run,
    step,
    tab,
    toast,
)
from playwright.sync_api import Page, expect

ROOT = Path(__file__).resolve().parents[3]
#: The public USP excerpt, as iki/qc's own tests hold it.
SPECIFICATION = json.loads(
    (ROOT / "plugins/qc/tests/data/sodium-chloride-specification.json").read_text("utf-8")
)
#: What the lot measured: within both limits.
OBSERVED = {"Sodium chloride assay": "99.9", "Loss on drying": "0.2"}


def arrange(lab: Lab, project: dict[str, Any]) -> str:
    """The roles, the review choice, the compound and the bought lot, in quarantine."""
    alice = lab.api("alice")
    # Alice tests and, as QA, approves the specification; carol reviews and releases.
    give_lab_roles(lab, project, "alice", "iki/lab_roles.analyst", "iki/lab_roles.qa")
    give_lab_roles(lab, project, "carol", "iki/lab_roles.reviewer", "iki/lots.qa")
    # The Lot release testing starter's Research flow, chosen before a case is opened.
    sso.choose_review(alice, project, "iki/qc_release.ReleaseCase")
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
    lot = sso.created(
        alice,
        project,
        "iki/lots.GenericLot",
        {
            "of": material["id"],
            "unit": "mg",
            "lot_number": f"NaCl {datetime.now(UTC):%Y%m%d-%H%M%S}",
            "source": "bought",
        },
    )
    return str(lot["hrid"])


def fill_criterion(page: Page, index: int, criterion: dict[str, str]) -> None:
    """One row of the version's criteria, as the monograph states it."""
    page.get_by_role("button", name="Add a row to Criteria").click()
    row = page.get_by_role("group", name=f"Criteria, row {index}", exact=True)
    row.get_by_role("textbox", name="Test", exact=True).fill(criterion["test"])
    row.get_by_role("textbox", name="Method and revision", exact=True).fill(criterion["method"])
    # A specification's criteria are numeric unless it says otherwise.
    expect(row.get_by_role("combobox", name="Result", exact=True)).to_have_value("numeric")
    row.get_by_role("textbox", name=re.compile(r"^Reporting unit")).fill(criterion["unit"])
    if "lower" in criterion:
        row.get_by_role("textbox", name=re.compile(r"^Inclusive lower limit")).fill(
            criterion["lower"]
        )
    if "upper" in criterion:
        row.get_by_role("textbox", name=re.compile(r"^Inclusive upper limit")).fill(
            criterion["upper"]
        )


def test_release_a_bought_lot_on_its_certificate_against_a_pinned_specification(
    lab: Lab, sign_in: SignIn
) -> None:
    project = lab.project("Reagent QC", members={"carol": "editor"})
    lot = arrange(lab, project)
    alice = sign_in("alice", project)

    with step("Alice starts the sodium chloride release specification's schedule"):
        page = new_record(alice, project, "iki/qc.SpecificationSchedule")
        pick(
            page.get_by_role("combobox", name="Material"),
            "Sodium chloride",
            re.compile(r"^Sodium chloride"),
            here=True,
        )
        page.get_by_role("button", name="Create specification schedule").click()
        toast(page, re.compile(r"^Created SPS-"))
        schedule = hrid_of(page)

    with step("Alice writes its first version from the USP monograph's excerpt"):
        page = new_record(alice, project, "iki/qc.SpecificationVersion")
        pick(page.get_by_role("combobox", name="Schedule"), schedule)
        page.get_by_role("textbox", name="Version", exact=True).fill(SPECIFICATION["version"])
        page.get_by_label("Effective from", exact=True).fill(SPECIFICATION["effective_from"])
        page.get_by_role("textbox", name="Source", exact=True).fill(SPECIFICATION["source"])
        for index, criterion in enumerate(SPECIFICATION["criteria"], start=1):
            fill_criterion(page, index, criterion)
        page.get_by_role("button", name="Create specification version").click()
        toast(page, re.compile(r"^Created SPV-"))
        version = hrid_of(page)

    with step("Alice, as QA, signs the version's approval"):
        sign(alice, version, "Approval", "Approval", "Approved for publication")

    with step("Alice publishes the approved version to its schedule"):
        page = run_action(alice, version, "Publish an approved specification version")
        pick(page.get_by_role("combobox", name="Schedule"), schedule)
        start_run(page)

    with step("Alice opens release testing from the lot's QC release tab"):
        frame = tab(alice, lot, "QC release")
        frame.get_by_role("button", name="Open release testing").click()
        page = alice.page
        page.get_by_role("heading", name="Run an action").wait_for()
        pick(page.get_by_role("combobox", name="Schedule"), schedule)
        page.get_by_label("Testing date", exact=True).fill(datetime.now(UTC).date().isoformat())
        start_run(page)
        [case] = created(page, "QRC")

    tests = []
    for criterion in SPECIFICATION["criteria"]:
        name = criterion["test"]
        with step(f"Alice records the lot's {name.lower()}: {OBSERVED[name]} {criterion['unit']}"):
            frame = tab(alice, case, "Release tests")
            frame.get_by_role("button", name="Record a release test").click()
            page = alice.page
            page.get_by_role("heading", name="Run an action").wait_for()
            page.get_by_role("textbox", name="Test", exact=True).fill(name)
            page.get_by_role("textbox", name="Method", exact=True).fill(criterion["method"])
            page.get_by_role("textbox", name=re.compile(r"^Unit")).fill(criterion["unit"])
            page.get_by_role("textbox", name=re.compile(r"^Observed value")).fill(OBSERVED[name])
            start_run(page)
            [made] = created(page, "QRT")
            tests.append(made)

    with step("Alice sees both tests pass against the pinned version"):
        frame = tab(alice, case, "Release tests")
        for criterion in SPECIFICATION["criteria"]:
            expect(
                frame.get_by_text(
                    f"{OBSERVED[criterion['test']]} {criterion['unit']} · Pass", exact=False
                )
            ).to_be_visible()

    with step("Alice prepares the certificate from both tests"):
        frame.get_by_role("button", name="Prepare a certificate of analysis").click()
        page = alice.page
        page.get_by_role("heading", name="Run an action").wait_for()
        for index, test in enumerate(tests, start=1):
            page.get_by_role("button", name="Add Tests", exact=True).click()
            pick(page.get_by_role("combobox", name=f"Tests, item {index}"), test)
        start_run(page)
        [certificate] = created(page, "QCA")

    with step("Alice reads the certificate record: both pass against the pinned version"):
        frame = tab(alice, certificate, "Certificate")
        expect(frame.get_by_text("Certificate record awaiting signatures")).to_be_visible()
        pinned = rf"^{re.escape(SPECIFICATION['version'])} · {re.escape(version)} · revision \d+$"
        expect(frame.get_by_text(re.compile(pinned))).to_be_visible()
        expect(frame.get_by_text("Pass", exact=True)).to_have_count(2)

    carol = sign_in("carol", project)
    with step("Carol, who recorded none of it, signs the certificate's review"):
        sign(carol, certificate, "Review", "Review", "Signed off")

    with step("Alice issues the certificate of analysis"):
        page = run_action(alice, certificate, "Issue the certificate of analysis")
        start_run(page)
        [issued] = created(page, "COA")

    with step("Carol signs the issued certificate of analysis"):
        sign(carol, issued, "Review", "Review", "Signed off")

    with step("Carol, as Lot QA, releases the lot on it"):
        sign(carol, lot, "QA release", "Disposition", "Released")
        expect(
            carol.page.locator(".record-pills").get_by_text("Locked", exact=True)
        ).to_be_visible()

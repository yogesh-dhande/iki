"""A dose-response result from a plate reader file, released under Regulated QC, and one
a scientist working alone accepts without sign-off.

Alice runs a QC plate assay group. She sets the group's assay results to follow Regulated
QC from its Starters page: she records and submits, bob reviews, carol releases. The plate
is laid out as PubChem deposited the Tox21 firefly luciferase inhibition screen (AID
1224835, public domain): apigenin and daidzein, three replicate rows each, eleven doses.
She attaches the reader's export to the plate, previews how it joins the layout, commits
its 72 wells, and fits apigenin's dose response from the committed read, which matches
the deposited IC50. She signs its submission, bob his independent review, and carol its
QA release, each signing in again at Keycloak with an authenticator code; the result is
then locked, released, and carries the three signatures.

In a project of her own, alice works alone. She chooses Research for its assay results,
with herself as its reviewer, and Iki says why one person can't: Research's reviewer isn't
whoever records the fit. She chooses Accept without sign-off instead, which says an
accepted fit can't be used to release a lot, fits apigenin's dose response from the same
plate, and accepts the fit herself. It's locked, and no one has signed it.

On a dev cluster of your own (make dev-up), run them with

    deploy/dev/journeys.sh -k dose_response
"""

import re
from typing import Any

from deploy.dev import sso
from deploy.dev.journeys.lab import (
    Lab,
    Person,
    SignIn,
    created,
    hrid_of,
    pick,
    run_action,
    set_state,
    sign,
    start_run,
    step,
    tab,
    toast,
)
from examples.dose_response import public_plate
from playwright.sync_api import Page, expect

PLATE_ASSAYS = "iki/plate_assays."


def arrange_plate(lab: Lab, project: dict[str, Any]) -> str:
    """The plate as the group laid it out, without its reader file yet: the deposit's two
    compounds, each in three replicate rows at its eleven doses, and its controls."""
    alice = lab.api("alice")
    compounds = {
        key: sso.created(
            alice, project, "iki/small_molecule.Compound", public_plate.compound_values(key)
        )
        for key in public_plate.SERIES
    }
    plate = sso.created(
        alice,
        project,
        PLATE_ASSAYS + "AssayPlate",
        {
            "name": public_plate.PLATE_NAME,
            "size": "plate_96",
            "assignments": public_plate.assignments({k: c["id"] for k, c in compounds.items()}),
            "procedure": public_plate.ASSAY,
            "procedure_revision": public_plate.SOURCE["procedure_revision"],
        },
    )
    return str(plate["hrid"])


def apply_regulated_qc(page: Page, project: dict[str, Any]) -> None:
    """The project's Admin applies the plate assay's starter with the Regulated QC flow."""
    page.goto(f"{sso.IKI}/projects/{project['slug']}/settings/starters/")
    card = page.get_by_role("region", name="Dose-response plate assay")
    card.get_by_role("group", name="Review flow").get_by_role(
        "radio", name=re.compile(r"^Regulated QC")
    ).check()
    for part, who in (
        ("Analyst", "Alice Scientist"),
        ("Reviewer", "Bob Admin"),
        ("QA", "Carol Quality"),
    ):
        card.get_by_role("group", name=part, exact=True).get_by_role(
            "checkbox", name=who, exact=True
        ).check()
    card.get_by_role("button", name="Preview").click()
    expect(card.get_by_role("status", name="What applying will do")).to_contain_text(
        "follow the Regulated QC flow"
    )
    card.get_by_role("textbox", name="Reason for making it regulated").fill(
        "QA releases these results for lot decisions."
    )
    card.get_by_role("button", name="Apply").click()
    toast(page, "Applied Dose-response plate assay with the Regulated QC flow.")


def fit_apigenin(alice: Person, plate: str) -> str:
    """Alice attaches the reader's export to the plate, previews how its wells join the
    layout, commits them, and fits apigenin's dose response from the committed read: the
    assay result's HRID."""
    with step("Alice attaches the reader's export to the plate, as Iki's plate matrix"):
        page = alice.record(plate)
        page.get_by_role("link", name="Edit", exact=True).click()
        page.get_by_role("combobox", name="Reader file format").select_option("iki_plate_matrix")
        file = page.get_by_role("group", name="Reader file (optional)", exact=True)
        file.get_by_label("Upload a file").set_input_files(public_plate.READER_FILE)
        expect(
            file.get_by_role("button", name=f"Remove {public_plate.READER_FILE.name}")
        ).to_be_visible()
        page.get_by_role("textbox", name=re.compile(r"^Reason")).fill(
            "Attach the reader export of the Tox21 luciferase plate."
        )
        page.get_by_role("button", name="Save changes").click()
        toast(page, re.compile(rf"^Saved revision \d+ of {plate}\.$"))

    with step("Alice previews how the reader's wells join the plate's layout"):
        frame = tab(alice, plate, "Plate map")
        frame.get_by_role("button", name="Preview reader file").click()
        alice.page.get_by_role("heading", name="Run an action").wait_for()
        start_run(alice.page)
        frame = tab(alice, plate, "Plate map")
        expect(
            frame.get_by_text("Read as Iki plate matrix of normalized activity (%), version 1.")
        ).to_be_visible()
        # The header row, and a row for each of the 72 sample wells the reader measured.
        expect(
            frame.get_by_role("table", name="Mapped reader preview").get_by_role("row")
        ).to_have_count(73)
        expect(frame.get_by_role("list", name="Reader preview issues")).to_have_count(0)

    with step("Alice commits the previewed measurements, which fixes the layout"):
        frame.get_by_role("button", name="Commit measurements").click()
        alice.page.get_by_role("heading", name="Run an action").wait_for()
        start_run(alice.page)
        [read] = created(alice.page, "PRD")
        frame = tab(alice, plate, "Plate map")
        expect(frame.get_by_text(re.compile(r"^1 read committed\."))).to_be_visible()

    with step("Alice fits apigenin's dose response from the committed read"):
        page = run_action(alice, read, "Fit a dose-response curve")
        pick(
            page.get_by_role("combobox", name="Sample"),
            "Apigenin",
            re.compile(r"^Apigenin"),
            here=True,
        )
        start_run(page)
        [result] = created(page, "AR")

    return result


def test_fit_a_plate_readers_dose_response_and_release_it_under_regulated_qc(
    lab: Lab, sign_in: SignIn
) -> None:
    project = lab.project("QC plate assays", members={"bob": "editor", "carol": "viewer"})
    plate = arrange_plate(lab, project)
    apigenin = public_plate.SERIES["apigenin"]
    deposited = sum(apigenin["potencies_uM"]) / len(apigenin["potencies_uM"])
    alice = sign_in("alice", project)
    page = alice.page

    with step("Alice sets the group's assay results to follow Regulated QC"):
        apply_regulated_qc(page, project)

    result = fit_apigenin(alice, plate)

    with step("Alice reads the fit: apigenin's IC50 within the tested range, as deposited"):
        curve = tab(alice, result, "Curve").get_by_role("region", name="Dose response")
        expect(curve.get_by_role("heading", name="IC50")).to_be_visible()
        expect(curve.get_by_text("Within tested range")).to_be_visible()
        endpoint = curve.locator("p.endpoint").inner_text()
        value = float(re.sub(r"[^\d.]", "", endpoint.split()[0]))
        assert endpoint.endswith("μmol/L"), endpoint
        assert abs(value - deposited) <= 0.05 * deposited, (endpoint, deposited)
        expect(curve.get_by_text(re.compile(r"^Source measurements \(33\)$"))).to_be_visible()

    with step("Alice signs the result's submission"):
        sign(alice, result, "Authorship", "Review", "Submitted")

    with step("Bob, who didn't make it, signs his independent review"):
        bob = sign_in("bob", project)
        sign(bob, result, "Review", "Review", "Independently reviewed")

    with step("Carol, independent of both, signs its QA release"):
        carol = sign_in("carol", project)
        sign(carol, result, "QA release", "Review", "QA released")

    with step("Carol sees the result released, locked, and carrying three signatures"):
        page = carol.page
        assert hrid_of(page) == result
        pills = page.locator(".record-pills")
        for badge in ("QA released", "Locked", "Signed"):
            expect(pills.get_by_text(badge, exact=True)).to_be_visible()
        states = page.get_by_role("list", name="State fields")
        pinned_procedure = "Reviewed under Result review, Regulated QC (version 1)."
        expect(states.get_by_text(pinned_procedure, exact=True)).to_be_visible()
        expect(
            page.get_by_role("list", name="Signatures given").get_by_role("listitem")
        ).to_have_count(3)


def test_a_scientist_working_alone_accepts_a_fit_without_sign_off(
    lab: Lab, sign_in: SignIn
) -> None:
    # The lab's people are alice, bob and carol: here alice is the project's only member,
    # as a scientist with an install of their own is.
    project = lab.project("Kinase hit follow-up")
    plate = arrange_plate(lab, project)
    alice = sign_in("alice", project)
    page = alice.open(f"/projects/{project['slug']}/settings/starters/")
    card = page.get_by_role("region", name="Dose-response plate assay")
    flows = card.get_by_role("group", name="Review flow")

    with step("Alice chooses Research with herself as its reviewer, and Iki says why not"):
        flows.get_by_role("radio", name=re.compile(r"^Research")).check()
        card.get_by_role("group", name="Reviewer", exact=True).get_by_role(
            "checkbox", name="Alice Scientist", exact=True
        ).check()
        card.get_by_role("button", name="Preview").click()
        expect(card.get_by_role("alert")).to_have_text(
            "In Research, whoever signs as Reviewer must be someone other than the person who "
            "records the work. Choose someone else for Reviewer, or add another project member "
            "with Editor access to record the work. If one person does the work, choose Accept "
            "without sign-off."
        )
        expect(card.get_by_role("status", name="What applying will do")).to_have_count(0)

    with step("Alice chooses Accept without sign-off, which one person can complete"):
        # Described as the plugin describes it: an accepted fit isn't release evidence.
        accept = flows.get_by_role(
            "radio",
            name=re.compile(
                r"^Accept without sign-off: .*an accepted fit can’t be used to release a lot\."
            ),
        )
        accept.check()
        card.get_by_role("group", name="Analyst", exact=True).get_by_role(
            "checkbox", name="Alice Scientist", exact=True
        ).check()
        card.get_by_role("button", name="Preview").click()
        expect(card.get_by_role("status", name="What applying will do")).to_contain_text(
            "follow the Accept without sign-off flow"
        )
        expect(card.get_by_role("alert")).to_have_count(0)
        card.get_by_role("button", name="Apply").click()
        toast(page, "Applied Dose-response plate assay with the Accept without sign-off flow.")
        expect(card.get_by_text("Applied: Accept without sign-off, version 1.1.0")).to_be_visible()

    result = fit_apigenin(alice, plate)

    with step("Alice accepts the fit herself, without a signature"):
        page = alice.record(result)
        states = page.get_by_role("list", name="State fields")
        expect(
            states.get_by_text(
                "Reviewed under Result review, Accept without sign-off (version 1).", exact=True
            )
        ).to_be_visible()
        expect(page.get_by_role("button", name=re.compile(r"^Sign: "))).to_have_count(0)
        page.get_by_role("button", name="Set Review", exact=True).click()
        dialog = page.get_by_role("alertdialog", name=f"Set Review of {result}")
        expect(
            dialog.get_by_role(
                "radio",
                name="Accepted: Locks it: its other values can’t change while it’s in it.",
                exact=True,
            )
        ).to_be_enabled()
        dialog.get_by_role("button", name="Cancel").click()
        set_state(page, result, "Review", "Accepted")

    with step("Alice sees the fit accepted and locked, and signed by no one"):
        assert hrid_of(page) == result
        pills = page.locator(".record-pills")
        for badge in ("Accepted", "Locked"):
            expect(pills.get_by_text(badge, exact=True)).to_be_visible()
        expect(pills.get_by_text("Signed", exact=True)).to_have_count(0)
        expect(
            page.get_by_text(
                "Locked, as its Review is Accepted: its other values can’t change, nor can it "
                "be archived.",
                exact=True,
            )
        ).to_be_visible()
        expect(page.get_by_role("list", name="Signatures given")).to_have_count(0)

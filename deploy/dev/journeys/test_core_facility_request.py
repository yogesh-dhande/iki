"""Samples sent to a core facility as a request, received, and returned with a result each.

Alice's group wants long-read sequencing of a yeast isolate, CEY652 (public ENA run
ERR13376132). She labels two tubes of its genomic DNA with barcodes, writes a request
naming them, and sends it to the team's analytical core. She also works at the core, as
its coordinator and an analyst: there she accepts the request and starts it, and receives
the tubes against it, scanning the first tube's barcode; the second arrived with a cracked
cap, so she marks it damaged, saying what's wrong. She puts the good tube away in the
core's Incoming box and keeps the damaged one in her custody. She returns a deliverable
for each tube with its report: the sequencing run for the first, and an unsuccessful
outcome for the second. Bob, the core's reviewer, who made neither, signs each off,
signing in again at Keycloak with an authenticator code, and sets the request Delivered.
Back in the asking project, the request lists both results, released.

The core reviews its deliverables under the Research flow: one independent reviewer
signs each.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k core_facility_request
"""

import re
from pathlib import Path
from typing import Any

from deploy.dev import sso
from deploy.dev.journeys.lab import (
    Lab,
    Person,
    SignIn,
    give_lab_roles,
    hrid_of,
    new_record,
    pick,
    set_state,
    sign,
    stamp,
    step,
    toast,
    upload,
)
from playwright.sync_api import FilePayload, Page, expect

ROOT = Path(__file__).resolve().parents[3]
TUBES_LABEL = "Tubes and boxes"
EXAMPLE = ROOT / "examples" / "core-facility-requests"
#: The sequencing run's delivery report, for the tube that arrived intact.
DELIVERY = EXAMPLE / "ERR13376132-delivery.txt"


def arrange(lab: Lab) -> tuple[dict[str, Any], dict[str, Any], str]:
    """The asking project and the analytical core, with its people, its intake from the
    asking project, its Research review of deliverables, and its Incoming box."""
    alice = lab.api("alice")
    asking = lab.project("Yeast genomics")
    core = lab.project("Analytical core", members={"bob": "editor", "carol": "editor"})
    give_lab_roles(lab, core, "alice", "iki/lab_roles.coordinator", "iki/lab_roles.analyst")
    give_lab_roles(lab, core, "bob", "iki/lab_roles.reviewer")
    give_lab_roles(lab, core, "carol", "iki/lab_roles.qa")
    intake = sso.api_call(
        alice,
        "PUT",
        f"/projects/{core['id']}/intake",
        {"types": ["iki/requests.Request"], "projects": [asking["id"]]},
    )
    assert intake.status_code == 200, intake.text[:300]
    # A request is pinned to its service's review choice as it arrives (ADR 0305).
    sso.choose_review(alice, core, "iki/requests.Request", "research")
    box = sso.created(
        alice, core, "iki/inventory.Box", {"name": "Incoming", "rows": 9, "columns": 9}
    )
    return asking, core, str(box["hrid"])


def label_a_tube(person: Person, project: dict[str, Any], name: str, barcode: str) -> str:
    """A new tube, named and with its barcode, as its label says."""
    page = new_record(person, project, "iki/inventory.Tube")
    page.get_by_role("textbox", name=re.compile(r"^Name")).fill(name)
    page.get_by_role("textbox", name=re.compile(r"^Barcode")).fill(barcode)
    page.get_by_role("button", name="Create tube").click()
    toast(page, re.compile(r"^Created TUB-"))
    return hrid_of(page)


def outcome(page: Page, hrid: str, name: str) -> None:
    """Chooses a checklist line's outcome: Damaged, Rejected or Missing."""
    line = page.get_by_role("list", name="Checklist").get_by_role("listitem").filter(has_text=hrid)
    line.get_by_role("group", name=re.compile("outcome$")).get_by_role(
        "button", name=name, exact=True
    ).click()


def deliver(
    person: Person,
    core: dict[str, Any],
    request: str,
    tube: str,
    result: str,
    report: Path | FilePayload,
    notes: str,
) -> str:
    """A deliverable for one tube of the request, with its outcome and report."""
    page = new_record(person, core, "iki/requests.Deliverable")
    pick(page.get_by_role("combobox", name="Request"), request)
    page.get_by_role("combobox", name="Outcome").select_option(result)
    upload(page, "Report", report)
    pick(page.get_by_role("combobox", name=re.compile(r"^Material")), tube)
    page.get_by_role("textbox", name=re.compile(r"^Notes")).fill(notes)
    page.get_by_role("button", name="Create deliverable").click()
    toast(page, re.compile(r"^Created DLV-"))
    return hrid_of(page)


def test_send_samples_to_a_core_receive_them_and_return_a_result_for_each(
    lab: Lab, sign_in: SignIn
) -> None:
    asking, core, incoming = arrange(lab)
    alice = sign_in("alice")
    run = stamp()
    barcodes = (f"CEY652-A-{run}", f"CEY652-B-{run}")

    with step("Alice labels two tubes of CEY652 genomic DNA with their barcodes"):
        tubes = [
            label_a_tube(alice, asking, f"CEY652 gDNA {i}", code)
            for i, code in enumerate(barcodes, start=1)
        ]

    with step("Alice writes a request for long-read sequencing of both tubes"):
        page = new_record(alice, asking, "iki/requests.Request")
        page.get_by_role("textbox", name="Title", exact=True).fill(
            "Long-read sequencing of yeast isolate CEY652"
        )
        for index, tube in enumerate(tubes, start=1):
            page.get_by_role("button", name=f"Add {TUBES_LABEL}", exact=True).click()
            pick(
                page.get_by_role("combobox", name=f"{TUBES_LABEL}, item {index}", exact=True), tube
            )
        page.get_by_role("textbox", name=re.compile(r"^Instructions")).fill(
            "Genomic DNA in TE, about 50 ng/µL. One library per tube."
        )
        page.get_by_role("button", name="Create request").click()
        toast(page, re.compile(r"^Created REQ-"))
        request = hrid_of(page)

    with step("Alice sends it to the analytical core"):
        page.get_by_role("button", name="Send to a service…").click()
        dialog = page.get_by_role("alertdialog", name=f"Send {request} to a service")
        dialog.get_by_role("radio", name=re.compile(rf"^{re.escape(core['name'])}")).check()
        dialog.get_by_role("button", name=f"Send to {core['name']}").click()
        toast(page, f"Sent {request} to {core['name']}.")

    with step("At the core, alice accepts the request and starts it"):
        page = alice.record(request)
        set_state(page, request, "Status", "Accepted")
        set_state(page, request, "Status", "In progress")

    with step("Alice receives the tubes: she scans the first, and marks the second damaged"):
        page.get_by_role("link", name="Receive what it sent").click()
        page.get_by_role("heading", level=2, name="2 items expected").wait_for()
        page.get_by_role("textbox", name=re.compile(r"^Handed over by")).fill(
            "Alice Scientist, by hand from Yeast genomics"
        )
        page.get_by_role("button", name="Start receiving").click()
        scan = page.get_by_role("textbox", name="Scan each tube")
        scan.fill(barcodes[0])
        scan.press("Enter")
        expect(page.get_by_role("status").filter(has_text="matched")).to_be_visible()
        outcome(page, tubes[1], "Damaged")
        damaged = (
            page.get_by_role("list", name="Checklist")
            .get_by_role("listitem")
            .filter(has_text=tubes[1])
        )
        damaged.get_by_role("textbox", name=re.compile("^Note on")).fill(
            "Cap cracked in transit; most of the DNA leaked into the bag."
        )
        damaged.get_by_role("button", name="Mark damaged").click()
        expect(damaged.get_by_role("button", name="Damaged")).to_have_attribute(
            "aria-pressed", "true"
        )

    with step("Alice puts the good tube in the Incoming box and keeps the damaged one"):
        page.get_by_role("textbox", name=re.compile(r"^Box")).fill(incoming)
        page.get_by_role("button", name="Show its free positions").click()
        expect(page.get_by_role("combobox", name=f"Where {tubes[0]} goes")).to_have_value("A1")
        page.get_by_role("combobox", name=f"Where {tubes[1]} goes").select_option(
            label="Keep in my custody"
        )
        page.get_by_role("button", name="Complete receiving").click()
        page.get_by_role("heading", level=2, name="Received").wait_for()

    with step("Alice returns a deliverable for each tube, with its report"):
        returned = [
            deliver(
                alice,
                core,
                request,
                tubes[0],
                "fulfilled",
                DELIVERY,
                "Sequenced on one flow cell; reads deposited as ERR13376132.",
            ),
            deliver(
                alice,
                core,
                request,
                tubes[1],
                "unsuccessful",
                {
                    "name": f"{tubes[1]}-not-sequenced.txt",
                    "mimeType": "text/plain",
                    "buffer": (
                        f"{tubes[1]} ({barcodes[1]}) arrived with a cracked cap and too little "
                        "DNA to make a library. Not sequenced: send another tube.\n"
                    ).encode(),
                },
                "Arrived damaged; too little DNA left for a library.",
            ),
        ]

    bob = sign_in("bob")
    for deliverable in returned:
        with step(f"Bob, the core's reviewer, signs off {deliverable}"):
            sign(bob, deliverable, "Review", "Review", "Signed off")

    with step("Bob sets the request Delivered"):
        page = bob.record(request)
        set_state(page, request, "Status", "Delivered")

    with step("Back in Yeast genomics, alice finds both results released on the request"):
        page = alice.record(request)
        heading = page.get_by_role("heading", name="Request", exact=True)
        card = page.locator("section", has=heading)
        results = card.get_by_role("list", name="Results")
        expect(results.get_by_role("listitem")).to_have_count(2)
        for deliverable in returned:
            line = results.get_by_role("listitem").filter(has_text=deliverable)
            expect(
                line.get_by_role("link", name=re.compile(r"Released at revision \d+"))
            ).to_be_visible()

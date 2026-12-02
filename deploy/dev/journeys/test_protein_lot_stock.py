"""A purified protein's lot: recorded, made available, put away in a tube, and drawn from.

Alice's group purifies yeast alcohol dehydrogenase 1 (UniProt P00330). She registers the
protein from its UniProt FASTA, and records the purification's pooled fractions as a
protein lot, at 2 mg/mL, with the 10 mg it came to. As the group's stock keeper she makes
the lot available for use. She makes a box in Storage for the group's protein stocks,
labels a tube for the lot, transfers 1 mg of the lot into it (500 µL at its concentration),
and puts the tube away in the box. Later she draws 100 µL for an activity assay, scanning
the tube's barcode to confirm it's the one in her hand, and sees what's left: 400 µL in
the tube, its ledger with the transfer and the draw, 9 mg on the lot, and the tube at its
position in the box, with its lot and the 400 µL left in it.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k protein_lot_stock
"""

import re
from pathlib import Path
from typing import Any

from deploy.dev.journeys.lab import (
    Lab,
    Person,
    SignIn,
    give_lab_roles,
    hrid_of,
    new_record,
    pick,
    set_state,
    stamp,
    step,
    toast,
)
from playwright.sync_api import Locator, Page, expect

ROOT = Path(__file__).resolve().parents[3]
#: UniProt's P00330 (ADH1_YEAST), as downloaded.
FASTA = ROOT / "examples" / "core-facility-requests" / "P00330.fasta"


def amount_dialog(page: Page, card: str, button: str, title: str) -> Locator:
    """Opens one of a record's amount card's dialogs: Draw, Transfer or Record."""
    page.get_by_role("region", name=card, exact=True).get_by_role(
        "button", name=button, exact=True
    ).click()
    dialog = page.get_by_role("alertdialog", name=title)
    expect(dialog).to_be_visible()
    return dialog


def register_protein(person: Person, project: dict[str, Any]) -> str:
    """The protein, from its FASTA record: its name, accession and sequence."""
    header, *lines = FASTA.read_text("utf-8").splitlines()
    page = new_record(person, project, "iki/protein.Protein")
    page.get_by_role("textbox", name=re.compile(r"^Name")).fill("Alcohol dehydrogenase 1")
    page.get_by_role("textbox", name=re.compile(r"^UniProt accession")).fill(header.split("|")[1])
    page.get_by_role("textbox", name="Sequence", exact=True).fill("".join(lines))
    page.get_by_role("button", name="Create protein").click()
    # Another project may have registered it already: then this one gets its own record.
    toast(page, re.compile(r"Registered PRT-|PRT-\S+ was registered already"))
    return hrid_of(page)


def test_record_a_protein_lot_put_it_away_in_a_tube_and_draw_from_it(
    lab: Lab, sign_in: SignIn
) -> None:
    project = lab.project("ADH1 purification")
    give_lab_roles(lab, project, "alice", "iki/lots.stock_keeper")
    alice = sign_in("alice", project)
    run = stamp()
    barcode = f"ADH1-{run}"

    with step("Alice registers yeast ADH1 from its UniProt FASTA record"):
        protein = register_protein(alice, project)

    with step("Alice records the purification's lot, at 2 mg/mL"):
        page = new_record(alice, project, "iki/protein.ProteinLot")
        pick(page.get_by_role("combobox", name="Lot of"), protein)
        page.get_by_role("textbox", name=re.compile(r"^Lot number")).fill(f"ADH1-P{run}")
        page.get_by_role("combobox", name=re.compile(r"^Source")).select_option("made")
        page.get_by_role("textbox", name=re.compile(r"^Concentration( \(optional\))?$")).fill("2")
        page.get_by_role("button", name="Create protein lot").click()
        toast(page, re.compile(r"^Created PLOT-"))
        lot = hrid_of(page)

    with step("Alice records the 10 mg the pooled fractions came to"):
        dialog = amount_dialog(page, "Amount", "Record amount", f"Record {lot}’s amount")
        dialog.get_by_role("textbox", name="It has").fill("10")
        expect(dialog.get_by_role("textbox", name="Unit", exact=True)).to_have_value("mg")
        dialog.get_by_role("textbox", name=re.compile(r"^Reason")).fill(
            "Pooled Superdex 200 fractions, by A280"
        )
        dialog.get_by_role("button", name="Record", exact=True).click()
        toast(page, f"{lot} has 10 mg now.")

    with step("Alice, as stock keeper, makes the lot available"):
        set_state(page, lot, "Disposition", "Available")

    with step("Alice makes a box for the group's protein stocks, in Storage"):
        page = alice.open("/storage/")
        page.get_by_role("button", name=re.compile(r"^New place")).click()
        menu = page.get_by_role("menu", name=re.compile(r"^New place"))
        expect(menu).to_be_visible()
        # With several projects to make it in, the menu has a part for each.
        section = menu.locator("section").filter(has_text=f"In {project['name']}")
        scope = section if section.count() else menu
        scope.get_by_role("menuitem", name="Box", exact=True).click()
        page.get_by_role("heading", name=re.compile(r"^New ")).wait_for()
        page.get_by_role("textbox", name="Name", exact=True).fill(f"Protein stocks {run}")
        page.get_by_role("button", name="Create box").click()
        toast(page, re.compile(r"^Created BOX-"))
        box = hrid_of(page)

    with step("Alice labels a tube for the lot"):
        page = new_record(alice, project, "iki/inventory.Tube")
        page.get_by_role("textbox", name=re.compile(r"^Name")).fill("ADH1 2 mg/mL")
        page.get_by_role("textbox", name=re.compile(r"^Barcode")).fill(barcode)
        pick(page.get_by_role("combobox", name=re.compile(r"^Contents")), lot)
        page.get_by_role("button", name="Create tube").click()
        toast(page, re.compile(r"^Created TUB-"))
        tube = hrid_of(page)

    with step("Alice transfers 1 mg of the lot into the tube: 500 µL at 2 mg/mL"):
        page = alice.record(lot)
        dialog = amount_dialog(page, "Amount", "Transfer", f"Transfer from {lot}")
        dialog.get_by_role("textbox", name="To", exact=True).fill(tube)
        dialog.get_by_role("textbox", name="How much").fill("1")
        expect(dialog.get_by_role("textbox", name="Unit", exact=True)).to_have_value("mg")
        dialog.get_by_role("textbox", name=re.compile(r"^Reason")).fill("Working stock")
        dialog.get_by_role("button", name="Transfer", exact=True).click()
        toast(page, f"{lot} has 9 mg now.")
        page = alice.record(tube)
        expect(
            page.get_by_role("region", name="Volume", exact=True).locator(".amount-value")
        ).to_have_text("500 μL")

    with step("Alice puts the tube away in the box"):
        where = page.get_by_role("region", name="Where it is")
        where.get_by_role("button", name="Put away").click()
        move = page.get_by_role("dialog", name=f"Move {tube}")
        move.get_by_role("textbox", name="Container").fill(box)
        move.get_by_role("textbox", name=re.compile(r"^Starting at")).fill("A1")
        move.get_by_role("textbox", name=re.compile(r"^Reason")).fill(
            "Working stock, kept at -80 °C"
        )
        move.get_by_role("button", name="Check where they go").click()
        move.get_by_role("button", name="Move it").click()
        toast(page, f"Moved {tube}.")

    with step("Alice draws 100 µL for an activity assay, scanning the tube's barcode"):
        page = alice.record(tube)
        dialog = amount_dialog(page, "Volume", "Draw", f"Draw from {tube}")
        expect(dialog.get_by_role("combobox", name="Purpose")).to_have_value("routine")
        dialog.get_by_role("textbox", name="How much").fill("100")
        expect(dialog.get_by_role("textbox", name="Unit", exact=True)).to_have_value("uL")
        dialog.get_by_role("textbox", name="Scan its label").fill(barcode)
        dialog.get_by_role("textbox", name=re.compile(r"^Reason")).fill(
            "ADH activity assay, ethanol to acetaldehyde at 340 nm"
        )
        dialog.get_by_role("button", name="Draw", exact=True).click()
        toast(page, f"{tube} has 400 μL now.")

    with step("Alice sees what's left in the tube, and its ledger"):
        card = page.get_by_role("region", name="Volume", exact=True)
        expect(card.locator(".amount-value")).to_have_text("400 μL")
        card.get_by_text("Its ledger").click()
        ledger = card.get_by_role("table", name=f"Changes to {tube}’s volume, newest first")
        drawn = ledger.get_by_role("row").filter(has_text="Routine use")
        expect(drawn).to_contain_text("400")
        expect(drawn).to_contain_text("ADH activity assay")
        expect(ledger.get_by_role("row").filter(has_text=lot)).to_contain_text("500")

    with step("Alice sees the lot's amount: 9 mg left"):
        page = alice.record(lot)
        expect(
            page.get_by_role("region", name="Amount", exact=True).locator(".amount-value")
        ).to_have_text("9 mg")

    with step("Alice finds the tube in the box, in Storage, with its lot and what's left"):
        page = alice.open(f"/storage/{box}/")
        contents = page.get_by_role("table", name=f"What’s in {box}")
        row = contents.get_by_role("row").filter(has_text=tube)
        expect(row.get_by_role("cell", name="A1", exact=True)).to_be_visible()
        expect(row.get_by_role("link", name=tube)).to_be_visible()
        expect(row.get_by_role("link", name=lot)).to_be_visible()
        expect(row).to_contain_text("400 μL")

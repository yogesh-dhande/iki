"""Register a plasmid from its GenBank record, let Iki annotate it, and find it again.

Alice has pUC19's GenBank record from NCBI (L09137.2, server/tests/data/plasmids). She
imports it as a DNA sequence with "Import DNA sequences from a file", which a worker runs,
and registers the sequence as a plasmid. Iki annotates the plasmid from its parts library
on its own: its map then shows the β-lactamase gene (AmpR) and the origin. Later she finds
it among her plasmids by its resistance, and by its name from Search everything.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k plasmid_from_genbank
"""

import re
from pathlib import Path

from deploy.dev.journeys.lab import (
    ROOT,
    RUN_PATIENCE_MS,
    Lab,
    Person,
    SignIn,
    hrid_of,
    new_record,
    pick,
    stamp,
    start_run,
    step,
    toast,
    upload,
)
from playwright.sync_api import FrameLocator, Page, expect

PUC19_GENBANK = ROOT / "server" / "tests" / "data" / "plasmids" / "L09137.2.gb"
AMPR = "AmpR (bla, beta-lactamase)"


def changed(page: Page, prefix: str) -> str:
    """The record with that HRID prefix the run on this page made, or found already
    registered (a lab's earlier import of the same file)."""
    effects = page.get_by_role("list", name="Entities it changed")
    expect(effects).to_be_visible()
    for line in effects.get_by_role("listitem").all_inner_texts():
        found = re.match(rf"(?:Created|Already existed) ({re.escape(prefix)}-\S+)", line.strip())
        if found:
            return found.group(1)
    raise AssertionError(f"the run lists no {prefix}-: {effects.inner_text()}")


def annotated_map(person: Person, hrid: str) -> FrameLocator:
    """The plasmid's Map tab once it is drawn. She opens it as soon as she has registered
    the plasmid, and stays: the page follows the run annotating it, and draws the map once
    that run ends."""
    page = person.record(hrid)
    page.get_by_role("navigation", name="Record").get_by_role(
        "link", name="Map", exact=True
    ).click()
    frame = page.frame_locator('iframe[title="Map"]')
    expect(frame.get_by_role("table", name="Parts found along it")).to_be_visible(
        timeout=RUN_PATIENCE_MS
    )
    return frame


def test_register_a_plasmid_from_genbank_and_find_it_by_its_resistance(
    lab: Lab, sign_in: SignIn
) -> None:
    project = lab.project("Cloning vectors")
    alice = sign_in("alice", project)
    name = f"pUC19 stock {stamp()}"

    with step("Alice imports pUC19's GenBank record, which a worker reads"):
        page = alice.open(f"/projects/{project['slug']}/runs/new/")
        page.get_by_role("heading", name="Run an action").wait_for()
        page.get_by_role("combobox", name="Action").select_option(
            label="Import DNA sequences from a file"
        )
        upload(page, "FASTA, GenBank or SnapGene file", Path(PUC19_GENBANK))
        start_run(page)
        sequence = changed(page, "DNA")

    with step("She registers the sequence as a plasmid, named for her stock"):
        page = new_record(alice, project, "iki/plasmid.Plasmid")
        expect(page.get_by_role("heading", name="New plasmid")).to_be_visible()
        pick(page.get_by_role("combobox", name="Sequence"), sequence)
        page.get_by_role("textbox", name="Name (optional)", exact=True).fill(name)
        page.get_by_role("button", name="Create plasmid").click()
        toast(page, re.compile(r"Registered PLS-|PLS-\S+ was registered already"))
        plasmid = hrid_of(page)

    with step("Iki annotates it from its parts library: the map shows AmpR and the origin"):
        frame = annotated_map(alice, plasmid)
        parts = frame.get_by_role("table", name="Parts found along it")
        ampr = parts.get_by_role("row").filter(has=frame.get_by_role("rowheader", name=AMPR))
        expect(ampr).to_contain_text("1,626–2,486")
        expect(ampr).to_contain_text("reverse")
        expect(ampr).to_contain_text("Bacterial resistance")
        expect(parts.get_by_role("rowheader", name=re.compile(r"^ori\b"))).to_be_visible()

    with step("Later, she finds it among her plasmids by its ampicillin resistance"):
        page = alice.open(f"/projects/{project['slug']}/entities/?type=iki/plasmid.Plasmid")
        page.get_by_role("button", name="Filter", exact=True).click()
        page.get_by_role("menuitem", name=re.compile(r"^Bacterial resistance")).click()
        editor = page.get_by_role("dialog", name="Filter 1: Bacterial resistance")
        editor.get_by_role("combobox", name="Filter 1: condition").select_option("has")
        editor.get_by_role("combobox", name="Filter 1: value").select_option("ampicillin")
        editor.get_by_role("button", name="Done").click()
        # The list follows the filter, and its address keeps it.
        page.wait_for_url(re.compile(r"filters=.*bacterial_resistance.*ampicillin"))
        expect(
            page.get_by_role(
                "button", name=re.compile(r"^Filter 1: Bacterial resistance has Ampicillin")
            )
        ).to_be_visible()
        expect(
            page.get_by_role("row").filter(has=page.get_by_role("link", name=plasmid))
        ).to_be_visible()

    with step("And by its name, from Search everything"):
        page.get_by_role("button", name="Search everything").click()
        palette = page.get_by_role("dialog", name="Search everything")
        palette.get_by_role("combobox", name="Search everything you can read").fill(name)
        palette.get_by_role("option", name=re.compile(re.escape(plasmid))).click()
        page.wait_for_url(re.compile(rf"/entities/{re.escape(plasmid)}/"))
        expect(page.get_by_role("heading", level=1)).to_contain_text(name)

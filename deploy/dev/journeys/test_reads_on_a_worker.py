"""Check a clone's Sanger and short reads against the plasmid it should be, on a worker.

Alice has a pUC19 clone sequenced: a forward Sanger read from the core (an AB1 trace)
that covers the lac region and calls one base differently, and a reverse read on the
other strand across the origin (FASTQ). From pUC19's page she runs "Align reads to a
sequence", uploading both files; a worker runs it while she watches the run's page update
by itself, from queued to its end. The run names the difference, as HGVS does, with the
read and its quality there, and makes an alignment she opens.

The reference, pUC19 as INSDC record L09137.2 gives it, is arranged through the API: it's
what the lab has registered, not part of the job.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k reads_on_a_worker
"""

import re

from deploy.dev import sso
from deploy.dev.journeys.lab import (
    Lab,
    SignIn,
    created,
    run_action,
    start_run,
    step,
)
from playwright.sync_api import FilePayload, Locator, Page, expect

#: Where the forward read starts and the base it calls differently (1-based, on pUC19).
READ_FROM, READ_TO, CHANGED_AT = 201, 700, 451


def reads() -> tuple[list[FilePayload], str]:
    """The clone's two reads, as a sequencer writes them, and the difference they show."""
    plasmid = sso.PUC19
    called = list(plasmid[READ_FROM - 1 : READ_TO])
    at = CHANGED_AT - READ_FROM
    other = "A" if called[at] != "A" else "C"
    called[at] = other
    # Poor ends, which trimming takes off, round 500 good bases (Q40).
    trace = sso._abif("TTTT" + "".join(called) + "GGGG", [4] * 4 + [40] * 500 + [4] * 4, "F1")
    # The last 100 bases and the first 200, read on the other strand.
    across = plasmid[-100:] + plasmid[:200]
    backward = across.translate(str.maketrans("ACGT", "TGCA"))[::-1]
    fastq = f"@clone_R1\n{backward}\n+\n{'I' * len(backward)}\n".encode()
    files: list[FilePayload] = [
        {"name": "clone_F1.ab1", "mimeType": "application/x-abi", "buffer": trace},
        {"name": "clone_R1.fastq", "mimeType": "text/x-fastq", "buffer": fastq},
    ]
    return files, f"o.{CHANGED_AT}{plasmid[CHANGED_AT - 1]}>{other}"


def metric(page: Page, name: str) -> Locator:
    """A run's measure, by its label, under Results."""
    results = page.get_by_role("region", name="Results")
    return results.locator(".value-row", has=page.locator("dt", has_text=re.compile(rf"^{name}$")))


def test_align_a_clones_reads_on_a_worker_and_follow_the_run(lab: Lab, sign_in: SignIn) -> None:
    project = lab.project("pUC19 clone checks")
    alice_api = lab.api("alice")
    made = sso.api_call(
        alice_api,
        "POST",
        "/entities",
        {
            "type": "iki/dna.DNASequence",
            "project": project["id"],
            "values": {"name": "pUC19", "bases": sso.PUC19, "topology": "circular"},
        },
    )
    assert made.status_code in (200, 201), made.text[:300]
    reference = made.json()["hrid"]
    files, difference = reads()
    alice = sign_in("alice", project)

    with step("Alice opens pUC19 and chooses to align her clone's reads to it"):
        page = run_action(alice, reference, "Align reads to a sequence")
        expect(
            page.get_by_role("group", name="Reference").get_by_role("link", name=reference)
        ).to_be_visible()

    with step("She uploads the forward trace and the reverse FASTQ"):
        group = page.get_by_role("group", name="Read files", exact=True)
        group.get_by_label("Or upload several at once").set_input_files(files)
        for read in files:
            expect(group.get_by_role("button", name=f"Remove {read['name']}").first).to_be_visible()

    with step("A worker aligns them while she watches the run's page, to Succeeded"):
        run = start_run(page)
        expect(page.get_by_role("heading", level=1)).to_contain_text(run)

    with step("The run says both reads aligned, and names the difference with its quality"):
        expect(metric(page, "Reads").locator("dd")).to_have_text("2")
        expect(metric(page, "Aligned").locator("dd")).to_have_text("2")
        expect(metric(page, "Differences").locator("dd")).to_have_text("1")
        messages = page.get_by_role("region", name="Messages")
        expect(messages).to_contain_text(
            f"Differences from {reference}: {difference} (clone_F1 Q40)."
        )
        artifacts = page.get_by_role("region", name="Artifacts")
        expect(artifacts.get_by_role("link", name="alignment.fasta", exact=True)).to_be_visible()

    with step("She opens the alignment it made, of her reads on pUC19"):
        (alignment,) = created(page, "ALN")
        page.get_by_role("list", name="Entities it changed").get_by_role(
            "link", name=alignment
        ).click()
        page.wait_for_url(re.compile(rf"/entities/{re.escape(alignment)}/"))
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        expect(page.get_by_role("link", name=reference).first).to_be_visible()

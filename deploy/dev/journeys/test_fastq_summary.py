"""Start a paired FASTQ summary only after its project can review the result."""

from hashlib import sha256

from deploy.dev import sso
from deploy.dev.journeys.lab import ROOT, Lab, SignIn, run_action, start_run, step

SEQUENCING = "iki/sequencing."


def test_fastq_summary_requires_a_review_choice(lab: Lab, sign_in: SignIn) -> None:
    project = lab.project("Yeast read quality")
    author = lab.api("alice")
    accession = "SRR8690267"
    directory = ROOT / "plugins" / "sequencing" / "tests" / "data"

    with step("Alice registers the four public yeast read pairs as one read set"):
        sample = sso.created(
            author, project, "iki/inventory.Tube", {"name": "Saccharomyces cerevisiae SAMN11070697"}
        )
        library = sso.created(
            author,
            project,
            SEQUENCING + "SequencingLibrary",
            {"name": "SAMN11070697 RNA-Seq", "strategy": "RNA-Seq", "sample": sample["id"]},
        )
        sequencing_run = sso.created(
            author,
            project,
            SEQUENCING + "SequencingRun",
            {"name": "Yeast RNA-seq excerpt", "instrument_model": "Illumina HiSeq 2500"},
        )
        files: list[str] = []
        expected = []
        for mate in (1, 2):
            fixture = directory / f"{accession}_{mate}.fastq"
            data = fixture.read_bytes()
            files.append(sso.upload(author, project, fixture.name, data, "text/plain"))
            expected.append((mate, fixture.name, sha256(data).hexdigest(), 4))
        reads = sso.created(
            author,
            project,
            SEQUENCING + "ReadSet",
            {
                "run": sequencing_run["id"],
                "library": library["id"],
                "run_accession": accession,
                "read_1": files[0],
                "read_2": files[1],
            },
        )

    with step("Without a result review choice, her launch is refused before a run exists"):
        refused = sso.api_call(
            author,
            "POST",
            f"/actions/{SEQUENCING}summarize_fastq/runs",
            {"project": project["id"], "inputs": {"reads": reads["id"]}},
        )
        assert refused.status_code == 409, refused.text
        problem = refused.json()
        assert problem["code"] == "output_review_unready"
        assert [item["type"] for item in problem["output_review_blockers"]] == [
            SEQUENCING + "FASTQSummary"
        ]
        assert "FASTQ quality summary" in problem["detail"]
        assert sso.every(author, f"/runs?project={project['id']}") == []

    with step("Alice previews and applies the FASTQ quality summaries starter"):
        starter = SEQUENCING + "quality_review"
        installed = sso.every(author, f"/starters?project={project['id']}")
        version = next(item["version"] for item in installed if item["id"] == starter)
        choice = {
            "version": version,
            "project": project["id"],
            "flow": "record_only",
            "role_assignments": {},
        }
        path = f"/starters/{starter}"
        preview = sso.api_call(author, "POST", path + "/preview", choice)
        assert preview.status_code == 200, preview.text
        applied = sso.api_call(
            author, "POST", path + "/apply", {**choice, "plan": preview.json()["plan"]}
        )
        assert applied.status_code == 200, applied.text

    alice = sign_in("alice", project)
    with step("A worker now summarizes both original files in mate order"):
        page = run_action(alice, reads["hrid"], "Summarize FASTQ quality")
        run = start_run(page)
        [attempt] = sso.every(author, f"/runs/{run}/attempts")
        assert attempt["worker"] and attempt["finished_at"]
        [effect] = sso.api_call(author, "GET", f"/runs/{run}").json()["effects"]
        assert effect["type"] == SEQUENCING + "FASTQSummary"
        summary = sso.record(author, effect["entity"])["values"]
        assert summary["files"] == files
        assert summary["read_set"] == reads["id"]
        assert [
            (row["mate"], row["file"], row["sha256"], row["reads"]) for row in summary["statistics"]
        ] == expected

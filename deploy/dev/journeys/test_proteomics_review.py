"""Keep acquisition bytes and search reports traceable through a MaxQuant import."""

import re
from hashlib import sha256

from deploy.dev import sso
from deploy.dev.journeys.lab import Lab, SignIn, checkpoint_notebook, step
from playwright.sync_api import expect
from scripts.instrument_corpus import repo_file, samples

PROTEOMICS = "iki/proteomics."


def test_a_reviewer_can_trace_a_maxquant_import_to_its_original_files(
    lab: Lab, sign_in: SignIn
) -> None:
    project = lab.project("Proteomics source evidence", members={"carol": "viewer"})
    author, reviewer = lab.api("alice"), lab.api("carol")
    corpus = {sample.name: sample for sample in samples()}
    mzml = corpus["pyteomics-test.mzML"]
    raw = corpus["BSA-FT-HCD.raw"]
    report = corpus["proteinGroups.txt"]
    alice = sign_in("alice", project)

    with step("Alice uploads the public acquisitions, including a RAW with a camera MIME type"):
        mzml_id = sso.upload(
            author, project, mzml.name, repo_file(mzml.path).read_bytes(), "application/x-mzml"
        )
        page = alice.open(f"/projects/{project['slug']}/files/")
        page.get_by_label("Upload files", exact=True).set_input_files(
            {
                "name": raw.name,
                "mimeType": "image/x-panasonic-rw",
                "buffer": repo_file(raw.path).read_bytes(),
            }
        )
        page.get_by_role("button", name="Upload it").click()
        expect(page.get_by_text(f"Added {raw.name}.", exact=True)).to_be_visible(timeout=60_000)
        [stored] = sso.every(author, f"/files?project={project['id']}&q={raw.name}")
        assert stored["media_type"] == "application/x-thermo-raw"
        assert stored["sha256"] == raw.sha256
        raw_id = stored["id"]

    with step("She registers both acquisitions and chooses record-only review for the import"):
        acquisitions = [
            sso.created(author, project, PROTEOMICS + "MSFile", {"name": name, "raw_file": file_id})
            for name, file_id in ((mzml.name, mzml_id), (raw.name, raw_id))
        ]
        registered = [record["id"] for record in acquisitions]
        # These public fixtures exercise acquisition and import independently.
        dataset = sso.created(
            author,
            project,
            PROTEOMICS + "ProteomicsDataset",
            {"name": "Public MaxQuant and acquisition fixtures", "raw_files": registered},
        )
        result_type = PROTEOMICS + "ProteomicsResult"
        sso.choose_review(author, project, result_type, "record_only")
        report_id = sso.upload(
            author, project, report.name, repo_file(report.path).read_bytes(), "text/plain"
        )

    with step("The worker imports MaxQuant protein groups and keeps its identifications"):
        run = sso.launch(
            author,
            project,
            PROTEOMICS + "import_search",
            {"dataset": dataset["id"]},
            {"format": "maxquant_txt", "version": "1.6.17.0", "reports": [report_id]},
            within=360,
        )
        [effect] = [item for item in run["effects"] if item["type"] == result_type]
        [artifact] = sso.every(reviewer, f"/runs/{run['id']}/artifacts")
        assert artifact["name"] == "identifications.jsonl" and artifact["size"] > 0

    with step("Alice checkpoints the imported result and its source files in the notebook"):
        sso.choose_notebook_review(author, project)
        entry = sso.created(
            author,
            project,
            sso.NOTEBOOK_ENTRY,
            {
                "title": "LC-MS and search report evidence",
                "body": [
                    {"kind": "record", "record_id": effect["entity"]},
                    {"kind": "file", "file": mzml_id, "caption": mzml.name},
                    {"kind": "file", "file": raw_id, "caption": raw.name},
                    {"kind": "file", "file": report_id, "caption": report.name},
                ],
            },
        )
        path = f"/notebook-entries/{entry['id']}"
        draft = sso.api_call(author, "GET", path + "/draft").json()
        pinned = checkpoint_notebook(author, path, draft, kind="sign")
        result_revision = pinned["body"][0]["record_revision"]
        assert result_revision is not None

    with step("Carol traces the result through the acquisitions to all three original files"):
        result = sso.record(reviewer, effect["entity"])
        frozen = sso.api_call(
            reviewer, "GET", f"/entities/{result['id']}/revisions/{result_revision}"
        )
        assert frozen.status_code == 200, frozen.text
        values = frozen.json()["values"]
        assert (values["dataset"], values["dataset_revision"]) == (
            dataset["id"],
            dataset["revision"],
        )
        assert values["format"] == "maxquant_txt"
        assert values["raw_files"] == registered
        assert values["reports"] == [report_id]
        original_acquisitions = [
            sso.record(reviewer, ref)["values"]["raw_file"] for ref in registered
        ]
        assert original_acquisitions == [mzml_id, raw_id]
        for file_id, sample in zip(
            [*original_acquisitions, *values["reports"]], (mzml, raw, report), strict=True
        ):
            path = f"/files/{file_id}"
            source = sso.api_call(reviewer, "GET", path).json()
            assert (source["name"], source["sha256"]) == (sample.name, sample.sha256)
            downloaded = sso.api_call(reviewer, "GET", path + "/content")
            assert downloaded.status_code == 200, downloaded.status_code
            assert sha256(downloaded.content).hexdigest() == sample.sha256

        carol = sign_in("carol", project)
        notebook = carol.record(entry["hrid"])
        expect(notebook.get_by_role("link", name=re.compile(result["hrid"])).first).to_be_visible()
        for sample in (mzml, raw, report):
            expect(notebook.get_by_role("link", name=sample.name, exact=True).first).to_be_visible()
        page = carol.open(f"/files/{mzml_id}/")
        expect(page.get_by_role("img", name=re.compile(r"^Spectrum "))).to_be_visible()
        carol.open(f"/runs/{run['hrid']}/")
        expect(page.get_by_role("link", name="identifications.jsonl", exact=True)).to_be_visible()

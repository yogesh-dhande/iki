"""Start an experiment from a notebook template and sign its evidence revision."""

from deploy.dev import sso
from deploy.dev.journeys.lab import Lab, step


def test_an_experiment_witness_reads_the_pinned_notebook_evidence(lab: Lab) -> None:
    project = lab.project("Equipment observations", members={"bob": "viewer"})
    author, reviewer = lab.api("alice"), lab.api("bob")
    with step("Alice configures notebook review and makes the Experiment template available"):
        sso.choose_notebook_review(author, project)
        sso.assign_reviewer(author, reviewer, project, "iki/core.notebook_reviewer")
        template = sso.ensure_experiment_template(author, project)

    with step("Alice starts the experiment and adds the observation record"):
        reading = sso.created(author, project, sso.NOTEBOOK_ENTRY, {"title": "Display reading"})
        started = sso.api_call(
            author,
            "POST",
            f"/notebook-templates/{template['id']}/start-from",
            {"project": project["id"], "title": "Display inspection", "section_date": "2026-12-01"},
        )
        assert started.status_code == 201, started.text
        entry = started.json()
        assert entry["hrid"].startswith("NBK-")
        assert entry["template_start"] == {
            "record_id": template["id"],
            "record_revision": template["approved_revision"],
        }
        url = f"/notebook-entries/{entry['id']}"
        draft = sso.api_call(author, "GET", url + "/draft").json()
        body = [*draft["body"], {"kind": "record", "record_id": reading["id"]}]
        saved = sso.api_call(
            author,
            "PUT",
            url + "/draft",
            {"body": body, "edit": draft["edit"]},
            extra=sso.seen(draft["revision"]),
        )
        assert saved.status_code == 200, saved.text
        saved_draft = saved.json()
        pinned = sso.api_call(
            author,
            "POST",
            url + "/checkpoints",
            {"edit": saved_draft["edit"], "kind": "sign"},
            extra=sso.seen(saved_draft["revision"]),
        )
        assert pinned.status_code == 200, pinned.text
        assert pinned.json()["body"][-1]["record_revision"] == 1

    with step("Bob signs the checkpoint and can open the referenced revision"):
        reviewed = sso.record(reviewer, entry["id"])
        witness = sso.signing(reviewer, reviewed, "witnessed", "bob", field="review")
        assert witness["set"], witness
        listed = sso.every(
            author, f"/projects/{project['id']}/notebook/entries?entry_kind=experiment"
        )
        assert [row["id"] for row in listed] == [entry["id"]]
        [reference] = sso.every(reviewer, url + "/references")
        assert reference["target"]["id"] == reading["id"]
        assert reference["target"]["revision"] == 1 and reference["target"]["pinned"]
        [backlink] = sso.every(reviewer, f"/notebook-references/{reading['id']}/mentioned-in")
        assert backlink["id"] == entry["id"]

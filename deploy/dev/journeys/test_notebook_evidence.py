"""Start an experiment from a notebook template and sign its evidence revision."""

from datetime import UTC, datetime, timedelta

from deploy.dev import sso
from deploy.dev.journeys.lab import Lab, checkpoint_notebook, step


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
        pinned = checkpoint_notebook(author, url, saved.json(), kind="sign")
        assert pinned["body"][-1]["record_revision"] == 1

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


def test_a_named_reviewer_returns_and_approves_corrected_notebook_evidence(lab: Lab) -> None:
    project = lab.project("Regulated balance checks", members={"carol": "editor", "bob": "editor"})
    author, reviewer, member = lab.api("alice"), lab.api("bob"), lab.api("carol")
    original = "The balance reading was stable."
    corrected = "The balance reading was stable at 10.00 g."
    return_reason = "Record the measured mass and unit."
    correction = "Added the mass and unit from the balance display."

    with step("Alice submits the entry with pinned evidence and names Bob as reviewer"):
        sso.choose_review(
            author,
            project,
            sso.NOTEBOOK_ENTRY,
            "regulated_qc",
            procedure=sso.NOTEBOOK_REVIEW,
            binding=sso.NOTEBOOK_ROLES,
        )
        sso.give_lab_roles(author, project, sso.NOTEBOOK_ROLES["author"])
        reviewer_id = sso.assign_reviewer(author, reviewer, project, sso.NOTEBOOK_ROLES["reviewer"])
        observation = sso.created(author, project, sso.NOTEBOOK_ENTRY, {"title": "Balance display"})
        entry = sso.created(
            author,
            project,
            sso.NOTEBOOK_ENTRY,
            {
                "title": "Balance check",
                "entry_kind": "experiment",
                "protocol_id": "BAL-1",
                "protocol_revision": "1",
                "body": [
                    {"kind": "prose", "prose": [{"text": original}]},
                    {"kind": "record", "record_id": observation["id"]},
                ],
            },
        )
        url = f"/notebook-entries/{entry['id']}"
        record_url = f"/entities/{entry['id']}"
        draft = sso.api_call(author, "GET", url + "/draft").json()
        first = checkpoint_notebook(author, url, draft, kind="submit")
        assert first["body"][1]["record_revision"] == observation["revision"]
        assert sso.signing(author, entry, "submitted", "alice", field="review")["set"]

        submitted = sso.record(author, entry["id"])
        assignment = sso.api_call(
            author,
            "PUT",
            record_url + "/review-assignments/reviewed",
            {
                "assignee": reviewer_id,
                "due_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
                "version": None,
            },
            extra=sso.seen(submitted["revision"]),
        )
        assert assignment.status_code == 200, assignment.text
        assert assignment.json()["assignee"]["id"] == reviewer_id

    with step("Bob signs a return for correction and Alice saves and resubmits"):
        returned = sso.signing(
            reviewer, entry, "recorded", "bob", field="review", reason=return_reason
        )
        assert returned["set"], returned
        draft = sso.api_call(author, "GET", url + "/draft").json()
        assert draft["body"][1]["record_revision"] == observation["revision"]
        body = [{**draft["body"][0], "prose": [{"text": corrected}]}, draft["body"][1]]
        saved = sso.api_call(
            author,
            "PUT",
            url + "/draft",
            {"body": body, "edit": draft["edit"], "reason": correction},
            extra=sso.seen(draft["revision"]),
        )
        assert saved.status_code == 200, saved.text
        second = checkpoint_notebook(author, url, saved.json(), kind="submit", reason=correction)
        assert second["body"][1]["record_revision"] == observation["revision"]
        assert sso.signing(author, entry, "submitted", "alice", field="review")["set"]

    with step("Bob signs his review and can read both signed evidence revisions"):
        reviewed = sso.signing(reviewer, entry, "reviewed", "bob", field="review")
        assert reviewed["set"], reviewed
        assert sso.record(reviewer, entry["id"])["values"]["review"] == "reviewed"
        signatures = sso.api_call(reviewer, "GET", record_url + "/signatures?verify=true").json()
        proofs = sorted(signatures["signatures"], key=lambda proof: proof["revision"])
        assert [(proof["meaning"], proof["signer_name"]) for proof in proofs] == [
            ("authorship", "Alice Scientist"),
            ("correction_return", "Bob Admin"),
            ("authorship", "Alice Scientist"),
            ("review", "Bob Admin"),
        ]
        assert all(proof["verification"]["valid"] for proof in proofs)
        assert proofs[1]["reason"] == return_reason
        assert proofs[1]["signer"]["id"] == proofs[3]["signer"]["id"] == reviewer_id
        for proof, text in zip(proofs[::2], (original, corrected), strict=True):
            signed_revision = sso.api_call(
                reviewer, "GET", record_url + f"/revisions/{proof['revision']}"
            ).json()
            prose, reference = signed_revision["values"]["body"]
            assert prose["prose"][0]["text"] == text
            assert reference["record_id"] == observation["id"]
            assert reference["record_revision"] == observation["revision"]

    with step("Carol cannot lift a hold set by Lot QA, and Bob can"):
        qa_role = "iki/lots.qa"
        sso.assign_reviewer(author, reviewer, project, qa_role)
        material = sso.created(author, project, "iki/inventory.Tube", {"name": "Balance standard"})
        lot = sso.created(
            author,
            project,
            "iki/lots.GenericLot",
            {"of": material["id"], "unit": "mg", "lot_number": "BAL-1", "source": "bought"},
            {"value": "10", "unit": "mg"},
        )
        path = f"/entities/{lot['id']}/hold"
        held = sso.api_call(
            reviewer,
            "POST",
            path,
            {"reason": "Check the measured mass.", "role": qa_role},
            extra=sso.seen(lot["revision"]),
        )
        assert held.status_code == 200, held.text
        assert held.json()["hold"]["held_as"] == qa_role
        reason = {"reason": "Verified against the balance display."}
        tag = sso.seen(held.json()["revision"])
        refused = sso.api_call(member, "POST", path + "/lift", reason, extra=tag)
        assert refused.status_code == 403, refused.text
        assert sso.record(member, lot["id"])["hold"]["held_as"] == qa_role
        lifted = sso.api_call(reviewer, "POST", path + "/lift", reason, extra=tag)
        assert lifted.status_code == 200, lifted.text
        assert lifted.json()["hold"] is None

"""Notebook entries use ordinary entity history and the shared electronic signing flow."""

import json
from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from api_client import Api, problem, seen
from browser import Response
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.utils import timezone
from notebook_order import assert_notebook_order
from org_world import World, build_world
from scan_fixtures import clean_blob
from test_signatures import begin, evidence, ready, second_factor_provider, signed
from test_states import roles

from iki_server.audit.models import AuditEvent
from iki_server.entities import notebooks
from iki_server.entities.models import Entity, NotebookEdit, Revision
from iki_server.entities.values import Invalid
from iki_server.files.models import File, FileUse
from iki_server.notifications.models import Notification
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.reviews import choices
from iki_server.signatures import services as signing
from iki_server.signatures.models import Status

pytestmark = pytest.mark.django_db

AUTHOR = "iki/core.notebook_author"
REVIEWER = "iki/core.notebook_reviewer"
QA = "iki/core.notebook_qa"


@pytest.fixture
def world() -> World:
    return notebook_world()


def notebook_world(*, version: int = 5) -> World:
    world = build_world()
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed", version=version)
    return world


def choose(world: World, flow: str, project: Project | None = None, *, version: int = 5) -> None:
    choices.choose(
        world.users["admin"],
        project=project or world.project,
        type_name=notebooks.ENTRY,
        procedure=f"iki/core.notebook_review@{version}",
        flow=flow,
        binding={"author": AUTHOR, "reviewer": REVIEWER, "qa": QA},
    )


def response(given: Response, status: int = 200) -> dict[str, Any]:
    assert given.status_code == status, given.content
    return cast("dict[str, Any]", given.json())


def make(
    world: World,
    *,
    api: Api | None = None,
    type_name: str = notebooks.ENTRY,
    project: Project | None = None,
    **fields: Any,
) -> dict[str, Any]:
    return response(
        (api or Api(world.browser("editor"))).post(
            "/entities",
            {
                "project": str((project or world.project).pk),
                "type": type_name,
                "values": fields,
            },
        ),
        201,
    )


def section(heading: str = "Materials and methods") -> dict[str, Any]:
    return {"kind": "section", "date": "2026-11-30", "heading": heading}


def prose(text: str, **fields: Any) -> dict[str, Any]:
    return {"kind": "prose", "prose": [{"text": text, "marks": ["bold"]}], **fields}


def draft_path(entry: dict[str, Any]) -> str:
    return f"/notebook-entries/{entry['id']}"


def save(
    api: Api,
    url: str,
    draft: dict[str, Any],
    blocks: list[dict[str, Any]],
    **fields: Any,
) -> Response:
    return api.put(
        url + "/draft",
        {"edit": draft["edit"], "body": blocks, **fields},
        headers=seen(draft["revision"]),
    )


def checkpoint(
    api: Api, url: str, draft: dict[str, Any], kind: str = "checkpoint"
) -> dict[str, Any]:
    return response(
        api.post(
            url + "/checkpoints",
            {"edit": draft["edit"], "kind": kind},
            headers=seen(draft["revision"]),
        )
    )


def fixture_file(world: World, kind: str, sha: str) -> File:
    return File.objects.create(
        blob=clean_blob(sha256=sha * 64, size=12, storage_uri=f"s3://iki/{sha}"),
        name=f"Specimen {sha}",
        media_type=kind,
        project=world.project,
    )


def test_autosaves_resume_and_checkpoint_with_attributed_block_history(world: World) -> None:
    image = fixture_file(world, "image/png", "a")
    file = fixture_file(world, "text/plain", "b")
    editor = Api(world.browser("editor"))
    other = Api(world.browser("via_team"))
    entry = make(world, title="Notebook for September", body=[section()])
    assert_notebook_order()
    assert entry["hrid"].startswith("NBK-") and entry["entry"] is None
    url = draft_path(entry)
    initial = response(editor.get(url + "/draft"))
    block_id = initial["body"][0]["block_id"]
    literal = "<script>read as literal text</script> Δ"
    body = [
        initial["body"][0],
        prose(literal),
        {"kind": "checklist", "steps": [{"text": "Inspect fits", "checked": False}]},
        {"kind": "image", "image": str(image.pk), "caption": "Side view"},
        {"kind": "file", "file": str(file.pk), "caption": "Instrument output"},
    ]
    saved = response(save(editor, url, initial, body))
    assert_notebook_order()
    assert saved["pending"] and saved["revision"] == 1
    assert len({b["block_id"] for b in saved["body"]}) == 5
    assert saved["body"][1]["prose"][0]["text"] == literal
    assert response(other.get(url + "/draft")) == saved
    assert Revision.objects.filter(entity_id=entry["id"]).count() == 1
    assert AuditEvent.objects.filter(action="notebook.autosaved").exists()
    historical = response(editor.get(f"/entities/{entry['id']}/revisions/1"))
    assert [b["kind"] for b in historical["values"]["body"]] == ["section"]
    conflict = problem(save(editor, url, initial, body), 409, "stale_notebook_draft")
    assert conflict["edit"] == saved["edit"]
    problem(
        editor.patch(f"/entities/{entry['id']}", {"values": {"body": []}}, headers=seen(1)),
        409,
        "refused",
    )

    revised = saved["body"]
    revised[0]["heading"] = "Calibrating"
    revised[0], revised[1] = revised[1], revised[0]
    updated = response(save(other, url, saved, revised))
    stored = checkpoint(editor, url, updated, "idle")
    assert stored["revision"] == 2 and not stored["pending"]
    assert_notebook_order()
    assert stored["body"][1]["block_id"] == block_id
    assert [
        str(i)
        for i in FileUse.objects.filter(
            entity_id=entry["id"],
            revision=2,
        )
        .order_by("file_id")
        .values_list("file_id", flat=True)
    ] == sorted(map(str, [image.pk, file.pk]))
    assert checkpoint(editor, url, stored) == stored
    problem(save(other, url, updated, revised), 412, "stale")
    edits = editor.every(url + "/edits")
    assert [(e["kind"], e["revision"], e["user_id"]) for e in edits] == [
        ("idle", 2, str(world.users["editor"].pk)),
        ("autosave", None, str(world.users["via_team"].pk)),
        ("autosave", None, str(world.users["editor"].pk)),
        ("checkpoint", 1, str(world.users["editor"].pk)),
    ]
    assert {"block_id": block_id, "kind": "edited"} in edits[1]["changes"]
    assert {"block_id": block_id, "kind": "moved"} in edits[1]["changes"]
    saved_edit = response(editor.get(f"{url}/edits/{edits[2]['sequence']}"))
    assert saved_edit["body"][0]["heading"] == "Materials and methods"
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE iki_notebook_edit SET kind = kind WHERE entity_id = %s", [entry["id"]]
        )
    assert NotebookEdit.objects.filter(entity_id=entry["id"]).count() == 4
    matches = editor.every("/entities", type=notebooks.ENTRY, q="September")
    assert [e["id"] for e in matches] == [entry["id"]]
    body_matches = editor.every("/entities", type=notebooks.ENTRY, q="Calibrating")
    assert [e["id"] for e in body_matches] == [entry["id"]]


def test_autosave_can_return_only_the_blocks_iki_changed(world: World) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Notebook for September", body=[section(), prose("Original")])
    url = draft_path(entry)
    initial = response(editor.get(url + "/draft"))
    body = [initial["body"][0], {**initial["body"][1], "prose": [{"text": "Edited"}]}, prose("New")]

    compact = editor.put(
        url + "/draft?changes_only=true",
        {"edit": initial["edit"], "body": body},
        headers=seen(initial["revision"]),
    )
    receipt = response(compact)
    resumed = editor.get(url + "/draft")
    saved = response(resumed)
    assert compact["ETag"] == resumed["ETag"]
    assert receipt == {
        **{key: value for key, value in saved.items() if key != "body"},
        "block_count": 3,
        "changes": [{"index": 2, "block": saved["body"][2]}],
    }
    assert saved["body"][1]["prose"][0]["text"] == "Edited"
    assert saved["body"][2]["block_id"]

    again = response(
        editor.put(
            url + "/draft?changes_only=true",
            {"edit": saved["edit"], "body": saved["body"]},
            headers=seen(saved["revision"]),
        )
    )
    assert again["edit"] == saved["edit"]
    assert again["changes"] == []


@pytest.mark.parametrize(
    "block",
    [
        {"kind": "section", "date": "2026-11-30"},
        {"kind": "file", "file": str(uuid4()), "caption": "Invisible"},
        {"kind": "prose", "prose": [{"text": "Click", "marks": ["javascript:"]}]},
        {"kind": "prose", "prose": [{"text": "Click", "href": "https://example.com"}]},
        {"kind": "prose", "prose": [{"text": "Null\x00"}]},
        {"kind": "prose", "prose": [{"text": "Click"}], "date": "2026-11-30"},
        {"kind": "checklist", "steps": [{"text": "", "checked": True}]},
        {"kind": "checklist", "steps": [{"text": "Inspect", "checked": 1}]},
        {"kind": "prose", "prose": [], "block_id": str(uuid4())},
    ],
)
def test_invalid_blocks_fail_on_the_generic_entity_path_and_the_draft_path(
    world: World, block: dict[str, Any]
) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Document shape")
    url = draft_path(entry)
    initial = response(editor.get(url + "/draft"))
    problem(save(editor, url, initial, [block]), 422, "validation_failed")
    problem(
        editor.patch(f"/entities/{entry['id']}", {"values": {"body": [block]}}, headers=seen(1)),
        422,
        "validation_failed",
    )
    assert response(editor.get(url + "/draft")) == initial


def test_drafts_and_entry_tree_enforce_permissions(world: World) -> None:
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    outsider = Api(world.browser("outsider"))
    parent = make(world, title="Parent")
    child = make(world, title="Child", part_of=parent["id"])
    url = draft_path(child)
    initial = response(viewer.get(url + "/draft"))
    problem(save(viewer, url, initial, [section()]), 403, "forbidden")
    problem(outsider.get(url + "/draft"), 404, "not_found")
    problem(outsider.get(url + "/edits"), 404, "not_found")
    problem(
        editor.patch(
            f"/entities/{parent['id']}", {"values": {"part_of": child["id"]}}, headers=seen(1)
        ),
        422,
        "validation_failed",
    )

    other = Project.objects.create(team=world.team, name="Other notebook")
    for who, role in (("editor", ProjectRole.EDITOR), ("admin", ProjectRole.ADMIN)):
        ProjectMembership.objects.create(user=world.users[who], project=other, role=role)
    choose(world, "author_signed", other)
    problem(
        editor.post(
            "/entities",
            {
                "project": str(other.pk),
                "type": notebooks.ENTRY,
                "values": {"title": "Cross-project", "part_of": parent["id"]},
            },
        ),
        422,
        "validation_failed",
    )

    response(editor.patch(f"/entities/{parent['id']}", {"archived": True}, headers=seen(1)))
    children = viewer.every(draft_path(parent) + "/children")
    assert [(row["id"], row["revision"], row["signed"]) for row in children] == [
        (child["id"], 1, False)
    ]


def test_start_from_respects_source_project_sharing_policy(world: World) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Confidential entry", body=[section(), prose("Method", method=True)])
    other = Project.objects.create(team=world.team, name="Shared notebook")
    for who, role in (("editor", ProjectRole.EDITOR), ("admin", ProjectRole.ADMIN)):
        ProjectMembership.objects.create(user=world.users[who], project=other, role=role)
    choose(world, "author_signed", other)
    world.project.allow_sharing = False
    world.project.save(update_fields=["allow_sharing"])
    copied = editor.post(
        draft_path(entry) + "/revisions/1/start-from",
        {"project": str(other.pk), "title": "Copy", "section_date": "2026-12-01"},
    )
    problem(copied, 409, "refused")


def test_parent_signature_pins_children_and_file_hashes(world: World) -> None:
    editor = Api(world.browser("editor"))
    file = fixture_file(world, "text/plain", "c")
    parent = make(
        world,
        title="Parent",
        body=[{"kind": "file", "file": str(file.pk), "caption": "Signed data"}],
    )
    child = make(world, title="Child then", part_of=parent["id"])
    url = draft_path(parent)
    checkpoint(editor, url, response(editor.get(url + "/draft")), "sign")
    started = begin(world, "editor", parent["id"], "signed", field="review")
    response(
        editor.patch(
            f"/entities/{child['id']}", {"values": {"title": "Child at signing"}}, headers=seen(1)
        )
    )
    changed = signing.finish(started, evidence(world, "editor"))
    assert changed.status == Status.FAILED
    assert "records it's signed on" in changed.message
    done = signed(world, "editor", parent["id"], "signed", field="review").signature
    assert done is not None
    proofs = json.loads(done.document)["evidence"]["notebook_children"]["records"]
    assert [(pin["id"], pin["revision"]) for pin in proofs] == [(child["id"], 2)]
    assert json.loads(done.content)["files"] == {str(file.pk): file.sha256}
    signed_child = signed(world, "editor", child["id"], "signed", field="review").signature
    assert signed_child is not None
    assert Entity.objects.get(pk=child["id"]).revision == 3
    assert all(check.ok for check in signing.verify(done))
    assert editor.every(draft_path(parent) + "/children")[0]["signed"]
    current = response(editor.get(draft_path(parent) + "/draft"))
    problem(save(editor, draft_path(parent), current, [section()]), 409, "refused")


def test_signing_requires_checkpoint_and_keeps_autosave_author_independence(world: World) -> None:
    choose(world, "research")
    editor = Api(world.browser("editor"))
    reviewer = Api(world.browser("admin"))
    entry = make(world, title="Witness this")
    url = draft_path(entry)
    saved = response(save(reviewer, url, response(reviewer.get(url + "/draft")), [section()]))
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "admin", entry["id"], "witnessed", field="review")
    stored = checkpoint(editor, url, saved, "sign")
    assert stored["revision"] == 2
    with pytest.raises(Refused, match="whoever changed it since it was Draft"):
        begin(world, "admin", entry["id"], "witnessed", field="review")


def test_submission_signs_the_checkpoint_and_credits_its_editor(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    author, reviewer = Api(world.browser("editor")), Api(world.browser("admin"))
    entry = make(world, title="Draft for submission", protocol_id="SOP-7", protocol_revision="2")
    url = draft_path(entry)
    before = response(author.get(url + "/draft"))
    saved = response(save(author, url, before, [prose("Submission content")]))
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "editor", entry["id"], "submitted", field="review")
    stored = checkpoint(reviewer, url, saved, "submit")
    (recorded, *_previous) = reviewer.every(url + "/edits")
    assert recorded["kind"] == "submit" and recorded["revision"] == stored["revision"]
    submitted = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert submitted is not None and submitted.revision == stored["revision"]
    assert json.loads(submitted.content)["values"]["body"][0]["prose"] == stored["body"][0]["prose"]
    # A reviewer who merely checkpointed the author's autosave remains independent.
    reviewed = signed(world, "admin", entry["id"], "reviewed", field="review").signature
    assert reviewed is not None
    released = signed(world, "viewer", entry["id"], "released", field="review").signature
    assert released is not None and all(check.ok for check in signing.verify(released))


def test_a_returned_entry_says_why_and_keeps_each_corrections_reason(world: World) -> None:
    """After review returns an entry (ADR 0120), its draft says who returned it and why, and
    each save and checkpoint needs a reason. The author gives one for the round, which the
    draft gives back to their editor and the entry's history keeps with each save."""
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    author = Api(world.browser("editor"))
    entry = make(world, title="IL-6 ELISA, plate 3", protocol_id="SOP-7", protocol_revision="2")
    url = draft_path(entry)
    first = response(author.get(url + "/draft"))
    assert first["correction"] is None
    saved = response(save(author, url, first, [prose("Plate 3 read 1.92 at 450 nm.")]))
    checkpoint(author, url, saved, "submit")
    signed(world, "editor", entry["id"], "submitted", field="review")
    assert response(author.get(url + "/draft"))["correction"] is None  # locked: no editing
    signed(world, "admin", entry["id"], "recorded", field="review", reason="No positive control")
    returned = response(author.get(url + "/draft"))
    lifted = returned["correction"]["lifted"]
    assert lifted["user"]["id"] == str(world.users["admin"].pk)
    assert lifted["reason"] == "No positive control"
    assert lifted["state_from"] == {"name": "submitted", "label": "Submitted"}
    assert lifted["state_to"] == {"name": "recorded", "label": "Draft"}
    assert lifted["revision"] == returned["revision"]
    assert returned["correction"]["reason"] == ""

    body = [*returned["body"], prose("Lane 3: positive control 1.88.")]
    refused = save(author, url, returned, body, reason="  ")
    failure = problem(refused, 422, "notebook_reason_required")
    assert failure["errors"][0]["pointer"] == "#/reason"
    assert failure["causes"] == [{"cause": "reopened", "block_ids": []}]
    why = "Added the positive control review asked for"
    again = response(save(author, url, returned, body, reason=why))
    # The author's editor reads the reason back, for their next save in this round.
    assert again["correction"]["reason"] == why
    assert response(Api(world.browser("admin")).get(url + "/draft"))["correction"]["reason"] == ""
    blank = author.post(
        url + "/checkpoints",
        {"edit": again["edit"], "kind": "submit", "reason": ""},
        headers=seen(again["revision"]),
    )
    assert problem(blank, 422, "notebook_reason_required")["errors"] == [
        {
            "pointer": "#/reason",
            "detail": "Give a reason for editing this entry after lifting its lock.",
        }
    ]
    stored = response(
        author.post(
            url + "/checkpoints",
            {"edit": again["edit"], "kind": "submit", "reason": why},
            headers=seen(again["revision"]),
        )
    )
    assert Revision.objects.get(entity_id=entry["id"], number=stored["revision"]).reason == why
    (made, autosaved, *_earlier) = author.every(url + "/edits")
    assert (made["kind"], made["reason"]) == ("submit", why)
    assert (autosaved["kind"], autosaved["reason"]) == ("autosave", why)

    # Submitted and returned again: a new round, with a reason of its own.
    signed(world, "editor", entry["id"], "submitted", field="review")
    signed(world, "admin", entry["id"], "recorded", field="review", reason="Wrong plate map")
    assert response(author.get(url + "/draft"))["correction"]["reason"] == ""


def test_qa_returns_reviewed_with_its_own_signature_and_a_fresh_review_cycle(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    author = Api(world.browser("editor"))
    qa = Api(world.browser("viewer"))
    entry = make(
        world,
        title="QA checks the assay",
        protocol_id="SOP-7",
        protocol_revision="2",
        body=[prose("A positive control passed and the reading held.")],
    )
    url = f"/entities/{entry['id']}"
    submitted = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert submitted is not None

    with pytest.raises(PermissionDenied, match="Notebook reviewer"):
        begin(world, "editor", entry["id"], "recorded", field="review", reason="Withdraw")
    roles(world, editor=(AUTHOR, REVIEWER), admin=(REVIEWER, QA), viewer=(QA,))
    with pytest.raises(Refused, match="other than"):
        begin(world, "editor", entry["id"], "recorded", field="review", reason="Withdraw")

    reviewed = signed(world, "admin", entry["id"], "reviewed", field="review").signature
    assert reviewed is not None
    with pytest.raises(Refused, match="other than"):
        begin(world, "admin", entry["id"], "recorded", field="review", reason="Undo review")
    found = response(qa.get(url))
    offered = next(change for change in found["can"]["sign"] if change["to"] == "recorded")
    assert (offered["to_label"], offered["allowed"], offered["reason"]) == (
        "Draft",
        True,
        "required",
    )
    assert [(slot["meaning"], slot["roles"]) for slot in offered["signatures"]] == [
        ("correction_return", [QA])
    ]
    assert next(st for st in found["can"]["states"]["review"] if st["name"] == "recorded")["signed"]
    direct = qa.post(
        url + "/states/review",
        {"state": "recorded", "reason": "Missing calibration"},
        headers=seen(found["revision"]),
    )
    problem(direct, 409, "signatures_required")
    with pytest.raises(Invalid, match="reason"):
        begin(world, "viewer", entry["id"], "recorded", field="review", reason=" ")

    returned = signed(
        world, "viewer", entry["id"], "recorded", field="review", reason="Missing calibration"
    ).signature
    assert returned is not None
    revision = response(author.get(url + f"/revisions/{returned.revision + 1}"))
    assert revision["state"]["from"] == {"name": "reviewed", "label": "Independently reviewed"}
    assert revision["state"]["to"] == {"name": "recorded", "label": "Draft"}
    assert revision["state"]["signatures"][0]["id"] == str(returned.pk)
    assert revision["reason"] == "Missing calibration"
    notice = Notification.objects.get(recipient=world.users["editor"], actor=world.users["viewer"])
    assert notice.kind == "review.returned_for_correction"
    assert "Missing calibration" in notice.body

    signatures = {row["id"]: row for row in response(author.get(url + "/signatures"))["signatures"]}
    assert set(signatures) == {str(s.pk) for s in (submitted, reviewed, returned)}
    assert all(row["status"] == "carried" for row in signatures.values())
    correction = signatures[str(returned.pk)]
    assert correction["signer"]["id"] == str(world.users["viewer"].pk)
    assert correction["label"] == "Returned for correction"
    assert "Meaning: Returned for correction." in correction["manifestation"]
    assert not signing.parsed(returned)["change"].get("reversal")
    assert all(check.ok for s in (submitted, reviewed, returned) for check in signing.verify(s))

    resubmitted = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert resubmitted and resubmitted.revision > returned.revision
    rereviewed = signed(
        world, "admin", entry["id"], "reviewed", field="review", reason="Calibration verified"
    ).signature
    assert rereviewed and rereviewed.revision > resubmitted.revision
    signed(world, "viewer", entry["id"], "released", field="review")
    with pytest.raises(Refused, match="only from"):
        begin(world, "viewer", entry["id"], "recorded", field="review", reason="Reopen release")


def test_notebook_pinned_to_v1_keeps_its_signed_reversal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path

    from iki_server.reviews import sync
    from iki_spec.procedures import read_procedure
    from iki_spec.yamlsource import read_documents

    fixture = Path(__file__).parent / "data" / "notebook_review_v1.yaml"
    documents, errors = read_documents(fixture, fixture.name)
    assert not errors
    older = read_procedure("iki/core", documents[0].data, fixture.name)
    declared = sync.declared()
    ready(world, second_factor_provider())
    with monkeypatch.context() as old:
        old.setattr(sync, "declared", lambda: {**declared, older.qualified_name: older})
        sync.install_procedures()
        choose(world, "regulated_qc", version=1)
        entry = make(world, title="A record under the earlier procedure")

    retired = Api(world.browser("editor")).post(
        "/entities",
        {
            "type": notebooks.ENTRY,
            "project": str(world.project.pk),
            "values": {"title": "New record under a retired flow"},
        },
    )
    assert "retired Regulated QC" in problem(retired, 409, "procedure_not_chosen")["detail"]
    choose(world, "regulated_qc")
    signed(world, "editor", entry["id"], "submitted", field="review")
    with pytest.raises(PermissionDenied, match="Notebook author"):
        begin(world, "admin", entry["id"], "recorded", field="review", reason="Needs a control")
    reversed_ = signed(
        world, "editor", entry["id"], "recorded", field="review", reason="Wrong notebook"
    ).signature
    assert reversed_ and signing.parsed(reversed_)["change"]["reversal"]


def test_start_from_chosen_revision_only_copies_layout_and_method(world: World) -> None:
    editor = Api(world.browser("editor"))
    file = fixture_file(world, "text/plain", "d")
    entry = make(
        world,
        title="Source",
        body=[
            section(),
            prose("Method", method=True),
            prose("Result"),
            {"kind": "checklist", "method": True, "steps": [{"text": "Weigh", "checked": True}]},
            {"kind": "file", "file": str(file.pk), "caption": "Analysis"},
        ],
    )
    updated = response(
        editor.patch(
            f"/entities/{entry['id']}",
            {"values": {"body": [section("A later section")]}},
            headers=seen(1),
        )
    )
    signed(world, "editor", entry["id"], "signed", field="review")
    url = draft_path(entry) + "/revisions/1/start-from"
    data = {"project": str(world.project.pk), "title": "New", "section_date": "2026-12-01"}
    problem(Api(world.browser("viewer")).post(url, data), 403, "forbidden")
    problem(Api(world.browser("outsider")).post(url, data), 404, "not_found")
    prefix = f"/projects/{world.project.pk}"
    folder = response(editor.post(prefix + "/folders", {"name": "Copies"}), 201)
    problem(editor.post(url, {**data, "folder": str(uuid4())}), 404, "not_found")
    duplicate = response(editor.post(url, {**data, "folder": folder["id"]}), 201)
    assert duplicate["revision"] == 1 and "folder" not in duplicate["values"]
    assert [
        item["id"] for item in editor.every(prefix + "/folder-contents", folder=folder["id"])
    ] == [duplicate["id"]]
    body = duplicate["values"]["body"]
    assert [b["kind"] for b in body] == ["section", "prose", "checklist"]
    assert body[0]["date"] == "2026-12-01" and body[0]["heading"] == "Materials and methods"
    assert body[1]["prose"][0]["text"] == "Method"
    assert body[2]["steps"] == [{"text": "Weigh", "checked": False}]
    ids = {b["block_id"] for b in entry["values"]["body"] + updated["values"]["body"]}
    assert not ids.intersection(b["block_id"] for b in body)
    assert duplicate["values"]["started_from"] == [{"entity_id": entry["id"], "entity_revision": 1}]
    assert duplicate["values"]["review"] == "recorded"
    assert duplicate["pinned"][0]["revision"] == 1
    assert response(editor.get(f"/entities/{duplicate['id']}/signatures"))["signatures"] == []
    assert not FileUse.objects.filter(entity_id=duplicate["id"]).exists()


def test_last_edit_uses_the_last_sequence_and_tracks_the_record(world: World) -> None:
    entry = make(world, title="Saved elsewhere", body=[section()])
    edit = NotebookEdit.objects.get(entity_id=entry["id"])
    # A clock change puts the lower sequence later in wall time, and it
    # arrives last. The effective time follows the highest sequence.
    start = timezone.now()
    for number in (3, 2):
        edit.sequence = number
        edit.created_at = start + timedelta(hours=4 - number)
        edit.kind = "autosave"
        edit.revision = None
        notebooks.append([edit])
        assert_notebook_order()
    new_time = start + timedelta(days=1)
    with transaction.atomic():
        Entity.objects.filter(pk=entry["id"]).update(updated_at=new_time)
        assert_notebook_order()
        transaction.set_rollback(True)
    assert_notebook_order()


def test_a_tombstone_leaves_the_notebook_order(world: World) -> None:
    from iki_server.plugins import purge

    make(world, title="Retained")
    entry = make(world, title="To retire")
    target = Entity.objects.filter(pk=entry["id"])
    assert_notebook_order()
    references = purge._references("iki/core", target.values("pk"))
    assert not any("last edit" in item["what"] for item in references)
    target.update(purged_at=timezone.now())
    assert_notebook_order()


def test_cutover_compares_the_notebook_order(world: World) -> None:
    from iki_server.core import cutover_data
    from iki_server.core.models import UsageJournal
    from iki_server.entities.models import NotebookLastEdit

    UsageJournal.objects.get_or_create(pk=1)
    entry = make(world, title="Monday", body=[section()])
    with cutover_data.read_snapshot(60):
        source = cutover_data.capture()
    NotebookLastEdit.objects.filter(pk=entry["id"]).delete()
    with cutover_data.read_snapshot(60):
        copy = cutover_data.capture()
    table = NotebookLastEdit._meta.db_table
    assert source.tables[table].rows == copy.tables[table].rows + 1
    assert source.tables[table].sha256 != copy.tables[table].sha256


def test_existing_entries_get_the_same_order_at_upgrade(world: World) -> None:
    from importlib import import_module

    from django.db.migrations.state import ProjectState

    from iki_server.entities.models import NotebookLastEdit

    make(world, title="Empty")
    entry = make(world, title="Notes", body=[section()])
    url = draft_path(entry)
    editor = Api(world.browser("editor"))
    response(save(editor, url, response(editor.get(url + "/draft")), [section("Analysis")]))
    NotebookLastEdit.objects.all().delete()
    migration = import_module("iki_server.entities.migrations.0072_order_existing_entries")
    with connection.schema_editor() as editor_db:
        migration.Migration("0072", "iki_entities").apply(ProjectState(), editor_db)
    assert_notebook_order()


def test_notebook_text_fills_the_page_across_tied_edits(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("iki_server.api.notebooks._ENTRY_WINDOW", 3)
    viewer = Api(world.browser("viewer"))
    route = f"/projects/{world.project.pk}/notebook/entries"
    oldest = make(world, title="Assay by title")
    body = make(world, title="Observations", body=[section("Assay by heading")])
    make(world, title="Unrelated")
    head = make(world, title="Assay by both", body=[section("Assay")])
    make(world, title="Newer unrelated")
    all_entries = Entity.objects.filter(owner_project=world.project, type=notebooks.ENTRY)
    all_entries.update(updated_at=timezone.now())

    # Only one of the first three candidates matches. Fill the page and
    # look-ahead from older hits, keeping the body hit and the UUID tie-break.
    page = response(viewer.get(route, q="assay", limit=2))
    assert [row["id"] for row in page["items"]] == [head["id"], body["id"]]
    assert page["items"][1]["notebook_matches"]
    assert page["next_cursor"]
    last = response(viewer.get(route, q="assay", limit=2, cursor=page["next_cursor"]))
    assert [row["id"] for row in last["items"]] == [oldest["id"]]
    assert last["next_cursor"] is None


def test_project_notebook_lists_entries_with_their_drafts(world: World) -> None:
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    outsider = Api(world.browser("outsider"))
    base = f"/projects/{world.project.pk}/notebook"
    filed = make(world, title="Plate coating, day 1")
    loose = make(world, title="Weekly meeting notes")
    archived = make(world, title="Abandoned draft")
    response(editor.patch(f"/entities/{archived['id']}", {"archived": True}, headers=seen(1)))
    assert_notebook_order()

    # The other editor's autosave puts the entry first, named as its last save, pending.
    url = draft_path(filed)
    response(
        save(Api(world.browser("via_team")), url, response(editor.get(url + "/draft")), [section()])
    )
    rows = viewer.every(base + "/entries")
    assert [r["hrid"] for r in rows] == [filed["hrid"], loose["hrid"]]
    first, second = rows
    assert first["pending"] and first["edited_by"]["id"] == str(world.users["via_team"].pk)
    assert first["created_by"]["id"] == str(world.users["editor"].pk)
    assert first["revision"] == 1 and "folder" not in first
    assert (first["review"], first["review_label"], first["signed"]) == ("recorded", "Draft", False)
    assert not second["pending"] and second["edited_by"]["id"] == str(world.users["editor"].pk)
    assert first["edited_at"] > second["edited_at"]

    assert [r["hrid"] for r in viewer.every(base + "/entries", q="meeting")] == [loose["hrid"]]
    assert [r["hrid"] for r in viewer.every(base + "/entries", archived=True)] == [archived["hrid"]]
    # A page at a time, newest edit first, with no entry twice.
    paged = response(viewer.get(base + "/entries", limit=1))
    rest = response(viewer.get(base + "/entries", limit=1, cursor=paged["next_cursor"]))
    assert [paged["items"][0]["hrid"], rest["items"][0]["hrid"]] == [filed["hrid"], loose["hrid"]]
    assert rest["next_cursor"] is None

    problem(outsider.get(base + "/entries"), 404, "not_found")

    # Each edit names who saved it, and the children name their review state.
    (latest, *_older) = viewer.every(url + "/edits")
    assert latest["user"]["name"] == world.users["via_team"].name and latest["agent"] is None
    saved = response(viewer.get(f"{url}/edits/{latest['sequence']}"))
    assert saved["user"]["id"] == str(world.users["via_team"].pk)
    child = make(world, title="Plate reading", part_of=filed["id"])
    (row,) = viewer.every(url + "/children")
    assert (row["id"], row["review_label"]) == (child["id"], "Draft")


@pytest.mark.parametrize(
    ("field", "value", "missing", "detail"),
    [
        (
            "protocol_id",
            "SOP-7",
            "protocol_revision",
            "Give the revision of the outside protocol you cite.",
        ),
        (
            "protocol_revision",
            "2",
            "protocol_id",
            "Give the ID or URL of the outside protocol for this revision.",
        ),
        ("eln_id", "A-1", "eln_revision", "Give the revision of the outside ELN entry you cite."),
        (
            "eln_url",
            "https://eln.example.org/1",
            "eln_revision",
            "Give the revision of the outside ELN entry you cite.",
        ),
        (
            "eln_revision",
            "42",
            "eln_id",
            "Give the ID or URL of the outside ELN entry for this revision.",
        ),
    ],
)
def test_a_citation_needs_its_other_half_at_save(
    world: World, field: str, value: str, missing: str, detail: str
) -> None:
    editor = Api(world.browser("editor"))
    refused = editor.post(
        "/entities",
        {
            "project": str(world.project.pk),
            "type": notebooks.ENTRY,
            "values": {"title": "Notes", field: value},
        },
    )
    (error,) = problem(refused, 422, "validation_failed")["errors"]
    assert (error["pointer"], error["detail"]) == (f"#/values/{missing}", detail)
    assert not Entity.objects.filter(type=notebooks.ENTRY).exists()


def test_editing_cannot_split_a_citation(world: World) -> None:
    editor = Api(world.browser("editor"))
    entry = make(
        world,
        title="Readings",
        eln_url="https://eln.example.org/42",
        eln_revision="3",
        protocol_id="SOP-7",
        protocol_revision="2",
    )
    url = f"/entities/{entry['id']}"
    refused = editor.patch(
        url, {"values": {"protocol_revision": None}, "reason": "Edit method"}, headers=seen(1)
    )
    (error,) = problem(refused, 422, "validation_failed")["errors"]
    assert error["pointer"] == "#/values/protocol_revision"
    assert response(editor.get(url))["values"]["protocol_revision"] == "2"


@pytest.mark.parametrize(
    ("fields", "refusal"),
    [
        ({"body": [prose("Recorded reading")]}, "no established method"),
        (
            {"body": [prose("  \t ")], "no_established_method_reason": "Method development"},
            "write it in this entry",
        ),
        (
            {"body": [section("Observations")], "protocol_id": "SOP-7", "protocol_revision": "2"},
            "Record observations",
        ),
    ],
)
def test_regulated_qc_checks_method_and_evidence_on_experiments(
    world: World, fields: dict[str, Any], refusal: str
) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    entry = make(world, title="ABL1 kinase assay, plate 3", entry_kind="experiment", **fields)
    with pytest.raises(Refused, match=refusal):
        begin(world, "editor", entry["id"], "submitted", field="review")


def test_regulated_qc_asks_a_note_for_evidence_and_no_method(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    note = make(
        world,
        title="Plate reader lamp hours check, Dec",
        body=[prose("Lamp at 1,812 hours; the vendor replaces it at 2,000.")],
    )
    assert note["values"]["entry_kind"] == "note"
    submitted = signed(world, "editor", note["id"], "submitted", field="review").signature
    assert submitted is not None
    assert all(check.ok for check in signing.verify(submitted))
    signed(world, "admin", note["id"], "reviewed", field="review")
    signed(world, "viewer", note["id"], "released", field="review")

    # A note still records what it observed before it's submitted.
    empty = make(world, title="Freezer B alarm test", body=[section("Observations")])
    with pytest.raises(Refused, match="Record observations"):
        begin(world, "editor", empty["id"], "submitted", field="review")
    # An experiment is still asked for its method.
    experiment = make(
        world,
        title="ABL1 kinase assay, plate 3",
        entry_kind="experiment",
        body=[prose("Read at 340 nm.")],
    )
    with pytest.raises(Refused, match="no established method"):
        begin(world, "editor", experiment["id"], "submitted", field="review")


def test_a_note_made_under_version_3_keeps_its_method_rule(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc", version=3)
    older = make(
        world, title="Plate reader lamp hours check, Nov", body=[prose("Lamp at 1,640 hours.")]
    )
    # The project moves to version 4; the note keeps the version it was made under.
    choose(world, "regulated_qc")
    newer = make(
        world, title="Plate reader lamp hours check, Dec", body=[prose("Lamp at 1,812 hours.")]
    )
    assert older["values"]["review_procedure"] == "iki/core.notebook_review@3"
    assert newer["values"]["review_procedure"] == "iki/core.notebook_review@5"
    with pytest.raises(Refused, match="no established method"):
        begin(world, "editor", older["id"], "submitted", field="review")
    assert signed(world, "editor", newer["id"], "submitted", field="review").signature


def test_research_witnesses_plain_entries_without_method_or_evidence(world: World) -> None:
    choose(world, "research")
    entry = make(world, title="Research notebook")
    witnessed = signed(world, "admin", entry["id"], "witnessed", field="review").signature
    assert witnessed and all(check.ok for check in signing.verify(witnessed))


def test_regulated_qc_accepts_a_written_method_with_an_explanation(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    entry = make(
        world,
        title="Method development",
        no_established_method_reason="This is a new instrument.",
        body=[prose("Read each display setting and record its repeatability.")],
    )
    submitted = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert submitted is not None
    assert all(check.ok for check in signing.verify(submitted))


def test_regulated_qc_pins_new_evidence_after_a_return(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    author = Api(world.browser("editor"))
    result = make(world, title="Measured value")
    entry = make(
        world,
        title="Inspection",
        protocol_id="SOP-7",
        protocol_revision="2",
        body=[{"kind": "entity", "entity_id": result["id"]}],
    )
    url = draft_path(entry)
    original = checkpoint(author, url, response(author.get(url + "/draft")), "submit")
    submitted = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert submitted is not None and original["body"][0]["entity_revision"] == 1
    signed(
        world, "admin", entry["id"], "recorded", field="review", reason="Use the revised readings"
    )
    response(
        author.patch(
            f"/entities/{result['id']}",
            {"values": {"title": "Revised reading"}, "reason": "Use the revised readings"},
            headers=seen(1),
        )
    )
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "editor", entry["id"], "submitted", field="review")
    returned = response(author.get(url + "/draft"))
    current = response(
        author.post(
            url + "/checkpoints",
            {"edit": returned["edit"], "kind": "submit", "reason": "Reviewed revised readings"},
            headers=seen(returned["revision"]),
        )
    )
    assert current["body"][0]["entity_revision"] == 2
    again = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert again is not None
    assert json.loads(submitted.content)["values"]["body"][0]["record_revision"] == 1
    assert json.loads(again.content)["values"]["body"][0]["record_revision"] == 2
    assert all(check.ok for signature in (submitted, again) for check in signing.verify(signature))


def test_a_returned_entry_with_a_pinned_record_block_saves_each_correction(
    world: World,
) -> None:
    """Returned for correction, an entry's record block is still pinned as it was submitted.
    The first save leaves it unpinned, as any ordinary save does; an editor still holding
    the old pin sends it with the next, and Iki ignores it rather than refusing the save
    (QC3-002). A new submission checkpoint pins it again, with nothing else to save."""
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    author = Api(world.browser("editor"))
    plate = make(world, title="PKA-P3-B plate readings")
    entry = make(
        world,
        title="PKA activity, plate 3",
        protocol_id="SOP-KIN-004",
        protocol_revision="3",
        body=[prose("Read at 30 min."), {"kind": "entity", "entity_id": plate["id"]}],
    )
    url = draft_path(entry)
    submitted = checkpoint(author, url, response(author.get(url + "/draft")), "submit")
    assert submitted["needs_signing_checkpoint"] is False
    signed(world, "editor", entry["id"], "submitted", field="review")
    signed(
        world,
        "admin",
        entry["id"],
        "recorded",
        field="review",
        reason="State the ATP concentration used in the assay.",
    )
    returned = response(author.get(url + "/draft"))
    held = returned["body"][1]
    assert (held["entity_revision"], returned["needs_signing_checkpoint"]) == (1, True)

    why = "Added the ATP concentration"
    first = response(
        save(author, url, returned, [prose("Read at 30 min. ATP 100 µM."), held], reason=why)
    )
    assert first["body"][1]["entity_revision"] is None
    # The editor's copy still says revision 1, as this browser read it after the return.
    second = response(
        save(author, url, first, [prose("Read at 30 min. ATP 100 µM, fresh."), held], reason=why)
    )
    assert second["edit"] == first["edit"] + 1
    assert second["body"][1]["entity_revision"] is None
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "editor", entry["id"], "submitted", field="review")

    again = response(
        author.post(
            url + "/checkpoints",
            {"edit": second["edit"], "kind": "submit", "reason": why},
            headers=seen(second["revision"]),
        )
    )
    assert again["body"][1]["entity_revision"] == 1
    assert again["needs_signing_checkpoint"] is False
    resubmitted = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert resubmitted is not None
    assert json.loads(resubmitted.content)["values"]["body"][0]["prose"][0]["text"] == (
        "Read at 30 min. ATP 100 µM, fresh."
    )


def regulated_run(world: World) -> tuple[dict[str, Any], str]:
    from test_notebook_protocols import (
        APPROVER,
        PUBLISHER,
        approve,
        protocol,
        publish,
        start_with,
        step,
    )

    from iki_server.entities import protocols

    ready(world, second_factor_provider())
    roles(world, editor=(AUTHOR,), admin=(REVIEWER, APPROVER, PUBLISHER), viewer=(QA,))
    choose(world, "regulated_qc")
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    version = protocol(
        world, "1", body=[step("Record the display"), step("Confirm the calibration")]
    )[1]
    approve(world, version)
    response(publish(world, version))
    return response(start_with(world, version), 201), version


def test_regulated_qc_accepts_the_native_method_and_completed_steps(world: World) -> None:
    from test_notebook_protocols import run_url

    entry, version = regulated_run(world)
    author = Api(world.browser("editor"))
    run = response(author.get(run_url(entry)))
    done, remaining = run["steps"]
    assert run["can"]["correction_reason_required"]
    path = f"{run_url(entry)}/steps/{done['block_id']}"
    first = response(author.put(path, {"status": "done"}, headers=seen(run["revision"])))
    assert [s["status"] for s in first["steps"]] == ["done", "pending"]
    finished = response(
        author.post(run_url(entry) + "/finish-steps", {}, headers=seen(first["revision"]))
    )
    assert [s["status"] for s in finished["steps"]] == ["done", "done"]
    assert finished["steps"][0] == first["steps"][0]
    assert finished["steps"][1]["block_id"] == remaining["block_id"]
    skipped = response(
        author.put(
            path,
            {"status": "skipped", "reason": "Display failed"},
            headers=seen(finished["revision"]),
        )
    )
    refused = author.put(path, {"status": "done"}, headers=seen(skipped["revision"]))
    failure = problem(refused, 422, "notebook_reason_required")
    assert failure["errors"][0]["pointer"] == "#/reason"
    assert failure["causes"] == [
        {"cause": "recorded_content", "block_ids": [done["entry_block_id"]]}
    ]
    assert response(author.get(run_url(entry))) == skipped
    why = "Recorded the display after calibration"
    saved = response(
        author.put(path, {"status": "done", "reason": why}, headers=seen(skipped["revision"]))
    )
    assert Revision.objects.get(entity_id=entry["id"], number=saved["revision"]).reason == why
    signed_entry = signed(world, "editor", entry["id"], "submitted", field="review").signature
    assert signed_entry is not None
    values = json.loads(signed_entry.content)["values"]
    assert values["protocol_version"][0]["record_id"] == version
    assert values["protocol_steps"][0]["status"] == "done"


@pytest.mark.parametrize("regulated", [True, False])
def test_notebook_saves_ask_before_a_correction_or_signature_lapse(
    world: World, regulated: bool
) -> None:
    from test_bundle_entry_history import signed as sign_record

    if regulated:
        ready(world, second_factor_provider())
        choose(world, "regulated_qc")
    author = Api(world.browser("editor"))
    entry = make(world, title="Chromatography", body=[section()])
    if not regulated:
        sign_record(Entity.objects.get(pk=entry["id"]), world.users["admin"])
    url = draft_path(entry)
    draft = response(author.get(url + "/draft"))
    can = draft["can"]
    assert can["archive_reason_required"]
    assert "correction_reason_required" not in can
    assert bool(can.get("edit_reason_required")) != regulated
    body = [prose("Updated observation")]
    refused = save(author, url, draft, body, reason=" ")
    failure = problem(refused, 422, "notebook_reason_required")
    assert failure["errors"][0]["pointer"] == "#/reason"
    assert failure["causes"] == [
        {
            "cause": "recorded_content" if regulated else "pending_signature",
            "block_ids": [draft["body"][0]["block_id"]],
        }
    ]
    assert response(author.get(url + "/draft"))["edit"] == draft["edit"]
    why = "Corrected the sample number"
    saved = response(save(author, url, draft, body, reason=why))
    assert saved["can"] == can
    if not regulated:
        blank = author.post(
            url + "/checkpoints", {"edit": saved["edit"]}, headers=seen(saved["revision"])
        )
        assert problem(blank, 422, "notebook_reason_required")["errors"][0]["pointer"] == "#/reason"
    stored = response(
        author.post(
            url + "/checkpoints",
            {"edit": saved["edit"], "reason": "" if regulated else why},
            headers=seen(saved["revision"]),
        )
    )
    assert Revision.objects.get(entity_id=entry["id"], number=stored["revision"]).reason == why
    assert not stored["can"].get("edit_reason_required")


def test_an_editor_checkpoint_cannot_commit_without_its_search_document(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.entities import notebook_search
    from iki_server.entities.models import NotebookSearchDocument

    editor = Api(world.browser("editor"))
    entry = make(world, title="Experiment", body=[section()])
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    pending = response(save(editor, url, draft, [*draft["body"], prose("Observations")]))
    entity = Entity.objects.get(pk=entry["id"])
    monkeypatch.setattr(notebook_search, "index", lambda edit: None)
    with pytest.raises(RuntimeError, match="revision 2 has no search document"):
        notebooks.checkpoint(
            world.users["editor"], entity, "checkpoint", revision=1, edit=pending["edit"], reason=""
        )
    entity.refresh_from_db()
    assert entity.revision == 1
    assert response(editor.get(url + "/draft")) == pending
    assert NotebookSearchDocument.objects.get(entity=entity).revision == 1


@pytest.mark.parametrize(
    "outcome",
    [
        {"status": "skipped", "reason": "The probe was unavailable"},
        {
            "status": "done_with_deviation",
            "reason": "The primary display was offline",
            "performed": "Used the backup display",
        },
    ],
)
def test_a_step_alone_records_its_reason_on_the_revision_in_activity(
    world: World, outcome: dict[str, str]
) -> None:
    from test_notebook_protocols import run_url

    from iki_server.entities import protocols

    entry, _ = regulated_run(world)
    author = Api(world.browser("editor"))
    url = run_url(entry)
    run = response(author.get(url))
    step = run["steps"][0]["block_id"]
    saved = response(author.put(f"{url}/steps/{step}", outcome, headers=seen(run["revision"])))
    assert saved["revision"] == run["revision"] + 1
    revision = Revision.objects.get(entity_id=entry["id"], number=saved["revision"])
    assert revision.changed_fields == [protocols.STEPS]
    assert revision.reason == outcome["reason"]
    page = world.browser("auditor").get("/admin/audit/", {"target": entry["id"]})
    assert page.content.decode().count(revision.reason) == 1
    (change,) = [event for event, *_ in page.context["events"] if event.pk == revision.pk]
    assert change.action == "revision.edited" and change.data["reason"] == revision.reason
    (event,) = [
        row for row, *_ in page.context["events"] if row.action == "notebook.protocol_step_recorded"
    ]
    assert event.data["revision"] == revision.number and "reason" not in event.data

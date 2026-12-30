"""A notebook's record blocks keep the evidence a signature reviewed."""

import json
from uuid import uuid4

import pytest
from api_client import Api, problem, seen
from django.db import connection
from org_world import World, build_world
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    fixture_file,
    make,
    response,
    save,
)
from test_signatures import begin, ready, signed
from test_spreadsheet_imports import proteins
from test_states import roles

from iki_server.files.models import UploadKind
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.runs.models import ActionRun, Job, RunArtifact, RunStatus
from iki_server.signatures import services as signing

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    world = build_world()
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    return world


def ref(kind: str, entity_id: str) -> dict[str, str]:
    return {"kind": kind, "entity_id": entity_id}


def test_the_entry_schema_and_revisions_use_the_draft_names(world: World) -> None:
    author = Api(world.browser("editor"))
    target = make(world, title="Raw data")
    entry = make(world, title="Calculations", body=[ref("entity", target["id"])])
    metadata = response(author.get(f"/entity-types/{entry['type']}"))
    body = next(f for f in metadata["fields"] if f["name"] == "body")
    fields = {f["name"]: f for f in body["row"]["fields"]}
    assert {"entity_id", "entity_revision", "file_entities"} <= fields.keys()
    assert "entity" in fields["kind"]["values"]
    schema = json.dumps(metadata["values_schema"]["properties"]["body"])
    assert '"entity_id"' in schema and '"record_id"' not in schema
    revision = response(author.get(f"/entities/{entry['id']}/revisions/1"))
    draft = response(author.get(draft_path(entry) + "/draft"))
    for doc in (entry["values"], revision["values"], draft):
        block = doc["body"][0]
        assert block["kind"] == "entity"
        assert block["entity_id"] == target["id"] and "record_id" not in block
    assert revision["changes"]["body"]["after"] == revision["values"]["body"]
    for bad in (
        {"kind": "record", "record_id": target["id"]},
        {"kind": "entity", "record_id": target["id"]},
    ):
        problem(
            author.patch(f"/entities/{entry['id']}", {"values": {"body": [bad]}}, headers=seen(1)),
            422,
            "validation_failed",
        )


def test_reference_pages_follow_document_order_and_bind_the_cursor_to_the_document(
    world: World,
) -> None:
    author = Api(world.browser("editor"))
    first = make(world, title="First record")
    second = make(world, title="Second record")
    entry = make(
        world,
        title="Analysis",
        body=[ref("mention", second["hrid"]), ref("entity", first["hrid"])],
    )
    url = draft_path(entry) + "/references"
    page = response(author.get(url, limit=1))
    assert [item["target"]["id"] for item in page["items"]] == [second["id"]]
    cursor = page["next_cursor"]
    assert cursor
    rest = response(author.get(url, limit=1, cursor=cursor))
    assert [item["target"]["id"] for item in rest["items"]] == [first["id"]]
    assert rest["next_cursor"] is None
    problem(author.get(url, draft=True, cursor=cursor), 422, "validation_failed")


def test_record_is_live_until_signing_checkpoint_then_signature_covers_the_pin(
    world: World,
) -> None:
    author = Api(world.browser("editor"))
    file = fixture_file(world, "text/plain", "e")
    target = make(
        world,
        title="Assay run",
        body=[{"kind": "file", "file": str(file.pk), "caption": "Readings"}],
    )
    entry = make(world, title="Analysis", body=[ref("entity", target["id"])])
    url = draft_path(entry)
    target_url = f"/entities/{target['id']}"
    initial = response(author.get(url + "/draft"))
    block = initial["body"][0]
    assert block["entity_revision"] is None
    invalid = author.get(url + "/references", draft=True, revision=1)
    assert problem(invalid, 422, "validation_failed")["errors"] == [
        {"parameter": "revision", "detail": "Omit the revision when requesting the draft."}
    ]
    # Pins are Iki's to set: one a client sends is ignored, never stored.
    forged = response(save(author, url, initial, [{**block, "entity_revision": 1}]))
    assert forged["body"][0]["entity_revision"] is None
    initial = forged
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "editor", entry["id"], "signed", field="review")
    response(author.patch(target_url, {"values": {"title": "Updated assay"}}, headers=seen(1)))
    (live,) = author.every(url + "/references")
    assert live["target"]["title"] == "Updated assay"
    assert live["target"]["revision"] == 2
    assert live["target"]["files"][0]["id"] == str(file.pk)
    assert not live["target"]["pinned"]

    frozen = checkpoint(author, url, initial, "sign")
    assert frozen["revision"] == 2
    assert frozen["body"][0]["entity_revision"] == 2
    assert checkpoint(author, url, frozen, "sign") == frozen
    response(author.patch(target_url, {"values": {"title": "Later assay"}}, headers=seen(2)))
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    assert signature.revision == frozen["revision"]
    evidence = json.loads(signature.content)["values"]["body"]
    assert evidence[0]["record_id"] == target["id"] and evidence[0]["record_revision"] == 2
    assert all(check.ok for check in signing.verify(signature))

    (pinned,) = author.every(url + "/references")
    assert pinned["target"]["title"] == "Updated assay"
    assert pinned["target"]["revision"] == 2
    assert pinned["target"]["pinned"] and pinned["target"]["newer_version_available"]
    (old,) = author.every(url + "/references", revision=1)
    assert old["target"]["title"] == "Later assay" and not old["target"]["pinned"]


def test_a_signing_checkpoint_pins_record_blocks_when_nothing_else_is_pending(
    world: World,
) -> None:
    """The editor's own checkpoint makes the writing a revision without pinning its record
    blocks. The draft then says signing still waits for a signing checkpoint, which goes
    through with nothing pending, and signing is open right after it (QC3-005)."""
    author = Api(world.browser("editor"))
    target = make(world, title="ABL1-A lysate, 1.25 mg/mL")
    entry = make(world, title="Western blot of ABL1", body=[ref("entity", target["id"])])
    url = draft_path(entry)
    first = response(author.get(url + "/draft"))
    assert first["needs_signing_checkpoint"] is True
    saved = response(
        save(
            author,
            url,
            first,
            [*first["body"], {"kind": "prose", "prose": [{"text": "Loaded 20 µg per lane."}]}],
        )
    )
    made = checkpoint(author, url, saved)
    assert made["pending"] is False
    assert made["body"][0]["entity_revision"] is None
    assert made["needs_signing_checkpoint"] is True
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "editor", entry["id"], "signed", field="review")

    pinned = checkpoint(author, url, made, "sign")
    assert pinned["revision"] == made["revision"] + 1
    assert pinned["body"][0]["entity_revision"] == 1
    assert pinned["needs_signing_checkpoint"] is False
    assert response(author.get(url + "/draft"))["needs_signing_checkpoint"] is False
    assert signed(world, "editor", entry["id"], "signed", field="review").signature is not None


def test_an_entry_without_blocks_to_pin_needs_no_signing_checkpoint(world: World) -> None:
    author = Api(world.browser("editor"))
    entry = make(
        world,
        title="Plate reader lamp hours, December",
        body=[{"kind": "prose", "prose": [{"text": "Lamp at 1,412 h."}]}],
    )
    url = draft_path(entry)
    assert response(author.get(url + "/draft"))["needs_signing_checkpoint"] is False
    assert signed(world, "editor", entry["id"], "signed", field="review").signature is not None


def test_a_new_entry_ignores_pins_its_creator_sends(world: World) -> None:
    author = Api(world.browser("editor"))
    target = make(world, title="ABL1-A lysate, 1.25 mg/mL")
    entry = make(
        world,
        title="Western blot of ABL1",
        body=[{**ref("entity", target["id"]), "entity_revision": 1, "entry_revision": 1}],
    )
    (block,) = response(author.get(draft_path(entry) + "/draft"))["body"]
    assert (block["entity_revision"], block.get("entry_revision")) == (None, None)


def test_mentions_require_both_records_and_only_backlink_the_checkpoint(world: World) -> None:
    other = build_world("Private ")
    choose(other, "author_signed")
    target = make(other, title="Private record")
    ProjectMembership.objects.create(
        project=other.project, user=world.users["editor"], role=ProjectRole.VIEWER
    )
    author, reader, target_reader = (
        Api(world.browser("editor")),
        Api(world.browser("viewer")),
        Api(other.browser("editor")),
    )
    entry = make(world, title="Shared notebook")
    url = draft_path(entry)
    backlinks = f"/notebook-references/{target['id']}/mentioned-in"
    initial = response(author.get(url + "/draft"))
    problem(
        save(reader, url, initial, [ref("mention", target["id"])]),
        403,
        "forbidden",
    )
    saved = response(save(author, url, initial, [ref("mention", target["id"])]))
    assert author.every(backlinks) == []
    assert author.every(url + "/references") == []
    (draft,) = author.every(url + "/references", draft=True)
    assert draft["target"]["title"] == "Private record"
    current = checkpoint(author, url, saved)
    (backlink,) = author.every(backlinks)
    assert backlink["id"] == entry["id"]
    (hidden,) = reader.every(url + "/references")
    assert hidden == {
        "block_id": current["body"][0]["block_id"],
        "kind": "mention",
        "entity_id": target["id"],
        "target": None,
    }
    problem(reader.get(backlinks), 404, "not_found")
    assert target_reader.every(backlinks) == []
    prior = response(save(author, url, current, []))
    checkpoint(author, url, prior)
    assert author.every(backlinks) == []


def test_file_record_pins_an_immutable_file_without_granting_access(world: World) -> None:
    other = build_world("Instrument ")
    file = fixture_file(other, "text/plain", "d")
    ProjectMembership.objects.create(
        project=other.project, user=world.users["editor"], role=ProjectRole.VIEWER
    )
    author, reader = Api(world.browser("editor")), Api(world.browser("viewer"))
    entry = make(world, title="File evidence", body=[ref("entity", str(file.pk))])
    url = draft_path(entry)
    pinned = checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    assert pinned["body"][0]["entity_revision"] == 1
    (shown,) = author.every(url + "/references")
    assert shown["target"]["files"][0]["id"] == str(file.pk)
    assert shown["target"]["pinned"] and not shown["target"]["newer_version_available"]
    (hidden,) = reader.every(url + "/references")
    assert hidden["target"] is None
    problem(reader.get(f"/files/{file.pk}"), 404, "not_found")


def test_running_action_can_be_pinned_before_it_finishes(world: World) -> None:
    from test_scan_consumers import received
    from test_workers import queued

    run = queued(world)
    upload = received(world, UploadKind.ARTIFACT)
    artifact = RunArtifact.objects.create(
        run_id=run["id"],
        job=Job.objects.get(run_id=run["id"]),
        upload=upload,
        path="readings.csv",
        expires_at=upload.expires_at,
    )
    author = Api(world.browser("editor"))
    entry = make(world, title="Worker evidence", body=[ref("entity", run["id"])])
    url = draft_path(entry)
    (live,) = author.every(url + "/references")
    assert live["target"]["values"][0]["value"] == RunStatus.QUEUED
    (file,) = live["target"]["files"]
    assert (file["id"], file["name"], file["artifact"]) == (
        str(artifact.pk),
        "readings.csv",
        True,
    )
    pinned = checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    digest = pinned["body"][0]["run_snapshot"]
    ActionRun.objects.filter(pk=run["id"]).update(status=RunStatus.SUCCEEDED)
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    assert json.loads(signature.content)["values"]["body"][0]["run_snapshot"] == digest
    (frozen,) = author.every(url + "/references")
    assert frozen["target"]["newer_version_available"]
    assert frozen["target"]["values"][0]["value"] == RunStatus.QUEUED
    assert frozen["target"]["files"] == [file]


def test_registered_target_pins_both_revisions(world: World) -> None:
    from test_registries import registrar
    from test_runs import protein

    author = Api(world.browser("editor"))
    target = protein(author, world.project)
    notebook = make(world, title="Registry evidence", body=[ref("entity", target["id"])])
    url = draft_path(notebook)
    pinned = checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    block = pinned["body"][0]
    assert (block["entity_revision"], block["entry_revision"]) == (1, 1)

    curator = registrar(world)
    registry = f"/entries/{target['hrid']}"
    response(
        curator.patch(
            registry,
            {"values": {"synonyms": ["Current-annotation"]}, "reason": "Record annotation"},
            headers={"If-Match": curator.get(registry)["ETag"]},
        )
    )
    (resolved,) = author.every(url + "/references")
    assert resolved["target"]["entry_revision"] == 1
    assert resolved["target"]["newer_version_available"]
    again = checkpoint(author, url, pinned, "sign")
    assert again["body"][0]["entity_revision"] == 1
    assert again["body"][0]["entry_revision"] == 2


def test_edit_after_signing_checkpoint_requires_reviewing_a_new_checkpoint(world: World) -> None:
    author = Api(world.browser("editor"))
    target = make(world, title="Reading")
    entry = make(world, title="Assessment", body=[ref("entity", target["id"])])
    url = draft_path(entry)
    pinned = checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    response(
        author.patch(
            f"/entities/{entry['id']}",
            {"values": {"title": "Updated assessment"}},
            headers=seen(pinned["revision"]),
        )
    )
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "editor", entry["id"], "signed", field="review")
    (draft,) = author.every(url + "/references", draft=True)
    assert not draft["target"]["pinned"]
    refreshed = checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    assert refreshed["body"] == pinned["body"]
    saved = response(author.get(f"{url}/edits/{refreshed['edit']}"))
    assert saved["body"] == pinned["body"]
    assert refreshed["revision"] > pinned["revision"]


def test_refreshing_evidence_keeps_the_entrys_pinned_review_flow(world: World) -> None:
    choose(world, "research")
    author = Api(world.browser("editor"))
    target = make(world, title="Inspection reading")
    entry = make(world, title="Inspection", body=[ref("entity", target["id"])])
    url = draft_path(entry)

    choose(world, "author_signed")
    checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    values = response(author.get(f"/entities/{entry['id']}"))["values"]
    assert values["review_flow"] == "research"
    with pytest.raises(Refused):
        begin(world, "editor", entry["id"], "signed", field="review")
    assert signed(world, "admin", entry["id"], "witnessed", field="review").signature is not None


def said(*parts: str | dict[str, str]) -> dict[str, object]:
    """A text block: plain strings, and mentions as {"mention": id}."""
    spans = [{"text": part} if isinstance(part, str) else {"text": "@", **part} for part in parts]
    return {"kind": "prose", "prose": spans}


def test_text_mentions_resolve_in_reading_order_and_backlink_the_checkpoint(
    world: World,
) -> None:
    author = Api(world.browser("editor"))
    lysate = make(world, title="Lysate A")
    buffer = make(world, title="Lysis buffer")
    reading = make(world, title="Plate reading")
    entry = make(
        world,
        title="Lysis",
        body=[
            said("Lysed ", {"mention": lysate["hrid"]}, " in ", {"mention": buffer["id"]}, "."),
            ref("entity", reading["id"]),
            said("Kept ", {"mention": lysate["id"]}, " on ice."),
        ],
    )
    url = draft_path(entry)
    body = response(author.get(url + "/draft"))["body"]
    found = author.every(url + "/references")
    assert [(item["block_id"], item["kind"], item["entity_id"]) for item in found] == [
        (body[0]["block_id"], "mention", lysate["id"]),
        (body[0]["block_id"], "mention", buffer["id"]),
        (body[1]["block_id"], "entity", reading["id"]),
        (body[2]["block_id"], "mention", lysate["id"]),
    ]
    assert [item["target"]["title"] for item in found] == [
        "Lysate A",
        "Lysis buffer",
        "Plate reading",
        "Lysate A",
    ]
    # A mention names its target; only a record block shows its values.
    assert found[0]["target"]["values"] == []

    backlinks = f"/notebook-references/{buffer['id']}/mentioned-in"
    (backlink,) = author.every(backlinks)
    assert backlink["id"] == entry["id"]
    # The record's page reads the first of them with its Overview.
    overview = response(author.get(f"/entities/{buffer['id']}/overview"))
    assert [e["id"] for e in overview["mentioned_in"]["items"]] == [entry["id"]]
    current = response(author.get(url + "/draft"))
    edited = response(save(author, url, current, [body[1], body[2]]))
    checkpoint(author, url, edited)
    assert author.every(backlinks) == []
    assert [e["id"] for e in author.every(f"/notebook-references/{lysate['id']}/mentioned-in")] == [
        entry["id"]
    ]


def test_a_mention_in_text_needs_a_target_its_writer_can_read(world: World) -> None:
    other = build_world("Private ")
    choose(other, "author_signed")
    target = make(other, title="Private plasmid")
    author, reader = Api(world.browser("editor")), Api(world.browser("viewer"))
    entry = make(world, title="Cloning")
    url = draft_path(entry)
    initial = response(author.get(url + "/draft"))
    refused = problem(
        save(author, url, initial, [said("Used ", {"mention": target["id"]})]),
        422,
        "validation_failed",
    )
    assert [e["pointer"] for e in refused["errors"]] == ["#/values/body/0/prose"]

    membership = ProjectMembership.objects.create(
        project=other.project, user=world.users["editor"], role=ProjectRole.VIEWER
    )
    saved = response(save(author, url, initial, [said("Used ", {"mention": target["id"]})]))
    (hidden,) = reader.every(url + "/references", draft=True)
    assert hidden["entity_id"] == target["id"] and hidden["target"] is None

    # Losing access keeps the mention the document already has, wherever its text goes.
    membership.delete()
    kept = response(
        save(
            author,
            url,
            saved,
            [{**saved["body"][0]}, said("Then ", {"mention": target["id"]}, " again.")],
        )
    )
    assert len(kept["body"]) == 2


def test_a_mentions_text_is_an_at_sign_without_marks(world: World) -> None:
    author = Api(world.browser("editor"))
    target = make(world, title="Lysate A")
    entry = make(world, title="Lysis")
    url = draft_path(entry)
    initial = response(author.get(url + "/draft"))
    for span in (
        {"text": "Lysate A", "mention": target["id"]},
        {"text": "@", "mention": target["id"], "marks": ["bold"]},
    ):
        refused = problem(
            save(author, url, initial, [{"kind": "prose", "prose": [span]}]),
            422,
            "validation_failed",
        )
        assert [e["pointer"] for e in refused["errors"]] == ["#/values/body/0/prose/0"]


def test_templates_refuse_mentions_in_text(world: World) -> None:
    roles(world, editor=("iki/core.template_manager",))
    target = make(world, title="Lysate A")
    client = Api(world.browser("editor"))
    refused = client.post(
        "/notebook-templates",
        {
            "project": str(world.project.pk),
            "title": "Lysis template",
            "body": [said("Lyse ", {"mention": target["id"]})],
        },
    )
    assert refused.status_code == 422, refused.content


def test_copying_an_entry_keeps_only_the_mentions_its_new_writer_can_open(world: World) -> None:
    other = build_world("Private ")
    choose(other, "author_signed")
    private = make(other, title="Private plasmid")
    shared = make(world, title="Lysis buffer")
    ProjectMembership.objects.create(
        project=other.project, user=world.users["editor"], role=ProjectRole.VIEWER
    )
    author = Api(world.browser("editor"))
    entry = make(
        world,
        title="Cloning",
        body=[
            {
                **said("Lyse ", {"mention": private["id"]}, " in ", {"mention": shared["id"]}),
                "method": True,
            }
        ],
    )
    copy = f"/notebook-entries/{entry['id']}/revisions/1/copy-preview"
    query = {"project": str(world.project.pk), "section_date": "2026-12-02"}
    (mine,) = response(author.get(copy, **query))["body"]
    assert [span.get("mention") for span in mine["prose"]] == [
        None,
        private["id"],
        None,
        shared["id"],
    ]
    (theirs,) = response(Api(world.browser("admin")).get(copy, **query))["body"]
    assert [{k: v for k, v in span.items() if v is not None} for span in theirs["prose"]] == [
        {"text": "Lyse "},
        {"text": " in "},
        {"text": "@", "mention": shared["id"]},
    ]


def test_the_indexes_of_named_records_hold_each_save_without_a_pending_list() -> None:
    # A GIN index's pending list waits for a vacuum, and every lookup reads all of it.
    names = ["iki_notebook_prose_mentions", "iki_notebook_working_table_records"]
    with connection.cursor() as cursor:
        cursor.execute("SELECT relname, reloptions FROM pg_class WHERE relname = ANY(%s)", [names])
        options = dict(cursor.fetchall())
    assert options == {name: ["fastupdate=off"] for name in names}


def test_a_working_tables_records_resolve_as_its_mentions(world: World) -> None:
    author = Api(world.browser("editor"))
    made = proteins(world)
    first, second = made["ABL1"], made["EGFR"]
    rows = [
        {"id": str(uuid4()), "cells": {"stock": {"entity_id": second["id"]}, "volume": 10}},
        {"id": str(uuid4()), "cells": {"stock": {"entity_id": first["id"]}, "volume": 20}},
        {"id": str(uuid4()), "cells": {"stock": {"entity_id": second["id"]}, "volume": 30}},
    ]
    table = {
        "kind": "working_table",
        "working_table": {
            "columns": [
                {"name": "stock", "label": "Stock"},
                {"name": "volume", "label": "Volume", "unit": "uL"},
            ],
            "rows": rows,
        },
    }
    entry = make(world, title="Dilutions", body=[ref("entity", first["id"]), table])
    body = response(author.get(draft_path(entry) + "/draft"))["body"]
    found = author.every(draft_path(entry) + "/references", draft=True)
    # The record block, then the table's records, once each, in the order its rows name them.
    assert [(item["kind"], item["block_id"], item["entity_id"]) for item in found] == [
        ("entity", body[0]["block_id"], first["id"]),
        ("mention", body[1]["block_id"], second["id"]),
        ("mention", body[1]["block_id"], first["id"]),
    ]
    assert found[1]["target"]["title"] == second["title"]

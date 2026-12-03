"""Notebook file blocks reuse project files, import provenance and signed checksums."""

import json
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

import pytest
from api_client import Api, problem, seen
from org_world import World, build_world
from scan_fixtures import clean_blob
from test_files import add
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    fixture_file,
    make,
    prose,
    response,
)
from test_oauth import bearer
from test_registrations import CSV, lab, put, register, run_tasks
from test_signatures import ready, signed
from test_spreadsheet_imports import proteins
from test_states import roles
from test_token_reach import token_for
from test_workers import queued

from iki_server.audit.models import AuditEvent
from iki_server.entities import notebook_search
from iki_server.files.models import File
from iki_server.org import permissions
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.runs import triggers
from iki_server.runs.models import (
    EffectKind,
    ExternalOrigin,
    FiringState,
    RunEffect,
    TriggerFiring,
)
from iki_server.signatures import services as signing
from iki_spec.model import EventSelector, Trigger

__all__ = ["lab"]

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    world = build_world()
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    return world


def attach(api: Api, url: str, draft: dict[str, Any], file_id: str, **fields: str) -> Any:
    return api.post(
        url + "/file-blocks",
        {"edit": draft["edit"], "file": file_id, **fields},
        headers=seen(draft["revision"]),
    )


def test_document_search_applies_person_and_token_scope_before_matching(world: World) -> None:
    other = build_world("Other ")
    roles(other, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    choose(other, "author_signed")
    terms = ("Bench annotation", "Detector caption", "Instrument filename")
    entries = []
    for project_world, sha in ((world, "a"), (other, "b")):
        file = File.objects.create(
            blob=clean_blob(sha256=sha * 64, size=12, storage_uri=f"s3://iki/{sha}"),
            name=f"{terms[2]} {sha}.txt",
            media_type="text/plain",
            project=project_world.project,
        )
        entries.append(
            make(
                project_world,
                title=f"Notebook {sha}",
                body=[prose(terms[0]), {"kind": "file", "file": str(file.pk), "caption": terms[1]}],
            )["id"]
        )

    person = world.users["editor"]
    for term in terms:
        assert list(notebook_search.matching(person, term).values_list("entity_id", flat=True)) == [
            UUID(entries[0])
        ]

    ProjectMembership.objects.create(project=other.project, user=person, role=ProjectRole.VIEWER)
    permissions.forget(person)
    token = token_for(person, projects=[world.project], scopes=["read"])
    scope = permissions.TokenLimits(
        scopes=frozenset({"read"}), projects=frozenset({world.project.pk})
    )
    permissions.limit_to(person, scope)
    for term in terms:
        assert list(notebook_search.matching(person, term).values_list("entity_id", flat=True)) == [
            UUID(entries[0])
        ]
        url = "/search?" + urlencode({"kind": "entities", "q": term})
        [group] = response(bearer(token, "GET", url))["groups"]
        assert group["total"] == 1
        assert [result["id"] for result in group["results"]] == entries[:1]


def test_uploaded_format_fires_once_attaching_and_replacing_fire_nothing(
    world: World,
    lab: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = Api(world.browser("editor"))
    uri, version = put(lab, "existing.csv", CSV)
    registering = response(register(api, world, uri, version=version), 202)
    run_tasks()
    existing = response(api.get(f"/registrations/{registering['id']}"))["file"]
    assert existing["external"]

    spec = Trigger(
        plugin="acme/protein",
        name="read_new_samples",
        label="Read new sample files",
        when=EventSelector(on=("file_added",)),
        action="acme/protein.import_samples",
        format="iki/core.csv",
        file_param="file",
    )
    monkeypatch.setattr(triggers, "triggers", lambda: {spec.qualified_name: spec})
    triggers.enable(world.users["admin"], world.project, spec.qualified_name)

    url = draft_path(make(world, title="Instrument output"))
    initial = response(api.get(url + "/draft"))
    picked = response(attach(api, url, initial, existing["id"], caption="Instrument trace"))
    assert TriggerFiring.objects.count() == 0
    actions = f"/files/{existing['id']}/actions"
    offered = api.every(actions, project_id=world.project.pk)
    assert {action["name"]: action["params"] for action in offered}[spec.action] == ["file"]
    viewer = Api(world.browser("viewer"))
    assert viewer.every(actions, project_id=world.project.pk) == []

    uploaded = add(api, world, CSV, name="new.csv", media_type="text/csv")["file"]
    firing = TriggerFiring.objects.get()
    assert firing.file_id == UUID(uploaded["id"])
    assert firing.state == FiringState.LAUNCHED and firing.run is not None
    assert firing.run.params == {"file": uploaded["id"]}
    assert triggers.fire(str(firing.pk)) == "already fired"
    updated = response(
        attach(api, url, picked, uploaded["id"], block_id=picked["body"][0]["block_id"])
    )
    assert updated["body"][0]["caption"] == picked["body"][0]["caption"]
    assert updated["body"][0]["block_id"] == picked["body"][0]["block_id"]
    assert TriggerFiring.objects.count() == 1
    assert AuditEvent.objects.filter(action="file.added").count() == 1
    assert File.objects.count() == 2


def test_file_search_history_backlink_and_signature_keep_the_original(world: World) -> None:
    api = Api(world.browser("editor"))
    original = fixture_file(world, "text/plain", "a")
    replacement = fixture_file(world, "text/plain", "b")
    record = proteins(world)["ABL1"]
    run = queued(world)
    RunEffect.objects.create(
        run_id=run["id"], entity_id=record["id"], kind=EffectKind.CREATED, revision=1
    )
    ExternalOrigin.objects.create(
        run_id=run["id"],
        entity_id=record["id"],
        revision=1,
        source="Instrument",
        identifier="1",
        file=original,
    )

    url = draft_path(make(world, title="Bench observation"))
    initial = response(api.get(url + "/draft"))
    with_file = response(attach(api, url, initial, str(original.pk), caption="Raw detector trace"))
    block_id = with_file["body"][0]["block_id"]
    records = url + f"/file-blocks/{block_id}/records"
    result = api.every(records, draft=True)
    assert [row["record_id"] for row in result] == [record["id"]]
    project = str(world.project.pk)
    search = f"/projects/{project}/notebook/entries"
    assert len(api.every(search, q="detector trace")) == 1
    assert len(api.every(search, q=original.name)) == 1
    foreign = build_world("Foreign ")
    denied = Api(foreign.browser("editor"))
    problem(denied.get(records, draft=True), 404, "not_found")
    problem(
        attach(
            Api(world.browser("viewer")), url, with_file, str(replacement.pk), block_id=block_id
        ),
        403,
        "forbidden",
    )

    frozen = checkpoint(api, url, with_file, "submit")
    assert frozen["body"][0]["file_records"][0]["record_revision"] == 1
    assert len(api.every("/entities", project=project, q=original.name)) == 1
    newer = response(attach(api, url, frozen, str(replacement.pk), block_id=block_id))
    assert api.every(records, draft=True) == []
    assert api.every(records, revision=frozen["revision"]) == result
    sources = api.every(f"/entities/{record['id']}/notebook-file-sources")
    assert [(row["file_id"], row["block_id"]) for row in sources] == [(str(original.pk), block_id)]
    assert len(api.every(search, q=replacement.name)) == 1
    assert api.every(search, q=original.name) == []

    restored = response(attach(api, url, newer, str(original.pk), block_id=block_id))
    signed_body = checkpoint(api, url, restored, "sign")
    signature = signed(world, "editor", signed_body["id"], "signed", field="review").signature
    assert signature is not None
    content = json.loads(signature.content)
    assert content["files"] == {str(original.pk): original.sha256}
    assert content["values"]["body"][0]["file_records"][0]["record_id"] == record["id"]
    assert all(check.ok for check in signing.verify(signature))


def test_a_replaced_files_earlier_files_stay_listed_with_the_block(world: World) -> None:
    api = Api(world.browser("editor"))
    first = fixture_file(world, "text/plain", "c")
    second = fixture_file(world, "text/plain", "d")
    url = draft_path(make(world, title="Plate reader export"))
    initial = response(api.get(url + "/draft"))
    held = response(attach(api, url, initial, str(first.pk), caption="Absorbance at 280 nm"))
    block_id = held["body"][0]["block_id"]
    versions = url + f"/file-blocks/{block_id}/versions"
    (only,) = api.every(versions)
    assert only["file_id"] == str(first.pk) and only["revision"] is None
    assert only["file"] == {
        "id": str(first.pk),
        "name": first.name,
        "media_type": "text/plain",
        "size": first.blob.size,
        "sha256": first.blob.sha256,
    }

    kept = checkpoint(api, url, held)
    replaced = response(attach(api, url, kept, str(second.pk), block_id=block_id))
    assert replaced["body"][0]["caption"] == "Absorbance at 280 nm"
    newest, earlier = api.every(versions)
    assert newest["file_id"] == str(second.pk) and newest["revision"] is None
    assert earlier["file_id"] == str(first.pk) and earlier["revision"] == kept["revision"]
    assert newest["edit"] > earlier["edit"]

    # Only readers of the entry's project, and only a file block's.
    problem(Api(build_world("Foreign ").browser("editor")).get(versions), 404, "not_found")
    problem(api.get(url + f"/file-blocks/{uuid4()}/versions"), 404, "not_found")

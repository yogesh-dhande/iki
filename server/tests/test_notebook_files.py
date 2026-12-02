"""Notebook file blocks reuse project files, import provenance and signed checksums."""

import json
from typing import Any
from uuid import UUID

import pytest
from api_client import Api, problem, seen
from org_world import World, build_world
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
    response,
)
from test_registrations import CSV, lab, put, register, run_tasks
from test_signatures import ready, signed
from test_spreadsheet_imports import proteins
from test_states import roles
from test_workers import queued

from iki_server.audit.models import AuditEvent
from iki_server.files.models import File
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
    offered = api.get(actions, project_id=world.project.pk)
    assert offered.status_code == 200
    assert {action["name"]: action["params"] for action in offered.json()}[spec.action] == ["file"]
    viewer = Api(world.browser("viewer"))
    assert viewer.get(actions, project_id=world.project.pk).json() == []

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

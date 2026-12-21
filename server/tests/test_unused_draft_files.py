"""Discarded draft files stay recoverable until maintenance retires them."""

from collections.abc import Iterable
from datetime import timedelta
from io import StringIO
from typing import Any
from unittest import mock
from uuid import UUID

import pytest
from django.core.management import call_command
from django.utils import timezone
from org_world import World
from test_files import PDB, add, api_as, world
from test_notebook_entries import world as notebook_world

from iki_server.audit.models import AuditEvent
from iki_server.files import drafts, storage
from iki_server.files.models import File, Upload
from iki_server.org import holds

pytestmark = pytest.mark.django_db

__all__ = ["notebook_world", "world"]


def test_discarded_draft_ages_out_of_the_files_api(world: World, s3: Any, settings: Any) -> None:
    settings.IKI_FILES_DRAFT_GRACE = 3600
    api = api_as(world)
    draft = add(api, world, PDB, draft=True)
    standalone = add(api, world, PDB, name="Keep this.pdb")
    path = f"/files/{draft['file']['id']}"
    discard = path + "/draft-discard"

    assert api.get(path).json()["unused"] is False
    assert api.put(discard, {"discarded": True}).status_code == 204
    marked = api.get(path).json()
    assert marked["unused"] is True
    assert marked["cleanup_after"] is not None
    assert api.put(discard, {"discarded": True}).status_code == 204
    assert api.get(path).json()["cleanup_after"] == marked["cleanup_after"]
    assert api.put(discard, {"discarded": False}).status_code == 204
    assert api.get(path).json()["unused"] is False
    assert api.put(discard, {"discarded": True}).status_code == 204
    params = f"?project={world.project.pk}&unused=true"
    assert [f["id"] for f in api.get("/files" + params).json()["items"]] == [marked["id"]]
    assert api.get("/files/count" + params).json()["total"] == 1
    assert [f["count"] for f in api.get("/files/formats" + params).json()["items"]] == [1]

    call_command("maintain", stdout=StringIO())
    assert api.get(path).status_code == 200
    assert not AuditEvent.objects.filter(action="file.draft_pruned").exists()

    Upload.objects.filter(pk=draft["id"]).update(discarded_at=timezone.now() - timedelta(hours=2))
    hold = holds.place(world.users["org_admin"], world.project, "Inspection")
    call_command("maintain", stdout=StringIO())
    assert api.get(path).status_code == 200
    assert not AuditEvent.objects.filter(action="file.draft_pruned").exists()
    holds.release(world.users["org_admin"], hold, reason="Inspection completed")

    out = StringIO()
    call_command("maintain", stdout=out)
    assert "removed 1 unused draft file(s)" in out.getvalue()
    assert api.get(path).status_code == 404
    assert api.get(path + "/content-url").status_code == 404
    assert api.get(f"/uploads/{draft['id']}").json()["file"] is None
    assert api.get("/files/count" + params).json()["total"] == 0
    assert api.get(f"/files/{standalone['file']['id']}").status_code == 200

    call_command("maintain", stdout=StringIO())
    event = AuditEvent.objects.get(action="file.draft_pruned")
    assert event.target_id == marked["id"] and event.project_id == world.project.pk
    assert event.actor_id is None and event.data["sha256"] == marked["sha256"]
    assert File.objects.filter(pk=marked["id"]).exists()
    assert storage.exists(storage.blob_key(marked["sha256"]))


def test_revision_and_run_uses_and_registered_files_are_kept(world: World, s3: Any) -> None:
    from test_project_files import add as fixture_file
    from test_project_files import structure
    from test_runs import launch, protein

    from iki_server.entities import services
    from iki_server.files.models import Blob, FileUse
    from iki_server.runs.models import RunFile

    api = api_as(world)
    used_in_revision = add(api, world, PDB, name="Before revision.pdb", draft=True)
    used_in_run = add(api, world, PDB, name="Before run.pdb", draft=True)
    for upload in [used_in_revision, used_in_run]:
        path = f"/files/{upload['file']['id']}"
        assert api.put(path + "/draft-discard", {"discarded": True}).status_code == 204

    # Uses can arrive after a discard, when someone picks the file up during its grace period.
    plain = fixture_file(world.project, "Kept.pdb")
    referenced = File.objects.get(pk=used_in_revision["file"]["id"])
    entity = structure(world, referenced)
    services.update(
        world.users["editor"], entity, {"structure": str(plain.pk)}, expected_revision=1
    )
    assert FileUse.objects.get(file=referenced, entity=entity).revision == 1

    made = protein(api, world.project)
    run = launch(api, world.project, {"protein": made["id"]}, reason="Calculate properties")
    assert run.status_code == 201, run.content
    RunFile.objects.create(run_id=run.json()["id"], file_id=used_in_run["file"]["id"], role="param")

    external_blob = Blob.objects.create(
        sha256=plain.sha256,
        size=12,
        storage_uri="s3://lab-data/kept.pdb",
        registered_external=True,
        object_version="keep",
    )
    external = File.objects.create(
        blob=external_blob,
        project=world.project,
        name="Registered.pdb",
        media_type="chemical/x-pdb",
    )
    for file in [plain, external]:
        assert api.put(f"/files/{file.pk}/draft-discard", {"discarded": True}).status_code == 409

    Upload.objects.filter(discarded_at__isnull=False).update(
        discarded_at=timezone.now() - timedelta(days=31)
    )
    call_command("maintain", stdout=StringIO())
    assert not AuditEvent.objects.filter(action="file.draft_pruned").exists()
    for file_id in [used_in_revision["file"]["id"], used_in_run["file"]["id"], external.pk]:
        result = api.get(f"/files/{file_id}")
        assert result.status_code == 200
        assert result.json()["unused"] is False


def test_notebook_autosave_discards_only_the_last_draft_reference(
    notebook_world: World, s3: Any
) -> None:
    from test_notebook_entries import draft_path, make, response, save, section

    world = notebook_world
    api = api_as(world)
    draft = add(api, world, PDB, draft=True)
    file_id = draft["file"]["id"]
    first, second = [draft_path(make(world, title=f"Entry {n}", body=[section()])) for n in (1, 2)]
    drafts = {}
    for url in [first, second]:
        empty = response(api.get(url + "/draft"))
        with_file = [*empty["body"], {"kind": "file", "file": file_id, "caption": "Trace"}]
        drafts[url] = response(save(api, url, empty, with_file))

    path = f"/files/{file_id}"
    assert api.put(path + "/draft-discard", {"discarded": True}).status_code == 204
    assert api.get(path).json()["unused"] is False
    for url in [first, second]:
        empty_again = response(save(api, url, drafts[url], drafts[url]["body"][:1]))
        assert api.get(path).json()["unused"] is (url == second)

    response(save(api, second, empty_again, [*empty_again["body"], with_file[-1]]))
    assert api.get(path).json()["unused"] is False


def test_a_replaced_file_blocks_earlier_file_is_kept_with_the_block(
    notebook_world: World, s3: Any
) -> None:
    from test_notebook_entries import draft_path, make, response, save, section

    world = notebook_world
    api = api_as(world)
    first = add(api, world, PDB, draft=True)["file"]["id"]
    second = add(api, world, PDB, name="Second.pdb", draft=True)["file"]["id"]
    url = draft_path(make(world, title="Structure", body=[section()]))
    empty = response(api.get(url + "/draft"))
    held = response(
        save(api, url, empty, [*empty["body"], {"kind": "file", "file": first, "caption": "Model"}])
    )
    block = held["body"][-1]
    replaced = response(save(api, url, held, [*held["body"][:-1], {**block, "file": second}]))
    # The block's earlier file is one of its versions: kept, though no revision holds it.
    assert api.get(f"/files/{first}").json()["unused"] is False
    assert api.get(f"/files/{second}").json()["unused"] is False
    # The block taken out: its file is an attachment taken out, as any other.
    response(save(api, url, replaced, replaced["body"][:-1]))
    assert api.get(f"/files/{second}").json()["unused"] is True
    assert api.get(f"/files/{first}").json()["unused"] is False


def test_a_hold_after_selection_preserves_a_discarded_draft(world: World, s3: Any) -> None:
    api = api_as(world)
    draft = add(api, world, PDB, draft=True)
    Upload.objects.filter(pk=draft["id"]).update(
        discarded_at=timezone.now() - drafts.grace() - timedelta(seconds=1)
    )
    lock = holds.lock_projects

    def compete(ids: Iterable[UUID], *, shared: bool) -> None:
        if shared:
            holds.place(world.users["org_admin"], world.project, "Inspection")
        lock(ids, shared=shared)

    with mock.patch.object(holds, "lock_projects", compete):
        assert drafts.prune() == 0
    assert holds.is_held(world.project)
    assert Upload.objects.get(pk=draft["id"]).pruned_at is None

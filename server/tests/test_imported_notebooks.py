"""A notebook written by a run has the same first checkpoint as one written by hand."""

import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
import test_bulk_imports as bulk
import test_bundle_imports as bundles
import test_moves as moves
import test_triggers as firing
from activity_csv import exported_csv
from api_client import Api
from django.db import connection
from django.test.utils import CaptureQueriesContext
from notebook_order import assert_notebook_order
from org_world import World
from test_api_entities import api_as
from test_bundle_imports import world
from test_bundle_notebooks import lab
from test_notebook_entries import prose, section
from test_oauth import bearer, signed_in_token
from test_run_imports import IMPORT, importing, stored
from test_run_results import done, output
from test_runs import protein
from test_signatures import signed
from test_triggers import proxied
from test_workers import keep_connection, worker

from iki_server.entities import notebook_search, notebooks
from iki_server.entities.models import Entity, NotebookEdit, NotebookSearchDocument, Revision
from iki_server.oauth import services
from iki_server.oauth.models import Consent
from iki_server.runs import imports, triggers
from iki_server.runs.models import ActionRun, RunEffect, RunImport
from iki_spec.bundles import offline, reading

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("lab", "proxied")]
__all__ = ["keep_connection", "lab", "proxied", "world"]


def launch(world: World, by: str) -> ActionRun:
    person = world.users["editor"]
    if by == "schedule":
        person = firing.robot(world)
        firing.scheduled_on(world, person)
        at = firing.due(world).next_run_at
        assert at is not None and triggers.tick(at) == 1
        firing.run_tasks()
    elif by == "trigger":
        person = world.users["admin"]
        firing.on(world)
        protein(api_as(world, "editor"), world.project, "kit")
        firing.run_tasks()
    elif by == "agent":
        _, tokens = signed_in_token(world, scope="read write run")
        response = bearer(
            tokens["access_token"],
            "POST",
            f"/actions/{IMPORT}/runs",
            {"project": str(world.project.pk), "inputs": {}, "params": {"file": stored(world)}},
        )
        assert response.status_code == 201, response.content
    else:
        assert importing(world, stored(world)).status_code == 201
    run = ActionRun.objects.get()
    assert run.requested_by == person
    assert (run.agent is not None) == (by == "agent")
    # Declare the same additional output on the test actions, keeping each real launch.
    run.spec.setdefault("creates", []).append(
        {"type": notebooks.ENTRY, "cardinality": "many", "derived_from": []}
    )
    run.save(update_fields=["spec"])
    return run


def uploaded(world: World, by: str, *, extra: int = 0) -> ActionRun:
    run = launch(world, by)
    pod = worker(world)
    job = pod.lease().json()
    if run.agent:
        assert run.agent.grant is not None
        services.revoke_consent(Consent.objects.get(grant=run.agent.grant), by=run.requested_by)
    data = bulk.lines(
        {
            "type": notebooks.ENTRY,
            "values": {"title": "Run notes", "body": [section(), prose("Purified by dialysis")]},
            "origin": {"source": "Lab book", "id": "N1"},
        },
        {
            "type": notebooks.ENTRY,
            "values": {"title": "Unstarted"},
            "origin": {"source": "Lab book", "id": "N2"},
        },
        *(
            {
                "type": notebooks.ENTRY,
                "values": {"title": f"Notes {n}", "body": [prose(f"Fraction {n}")]},
                "origin": {"source": "Lab book", "id": f"F{n}"},
            }
            for n in range(extra)
        ),
    )
    done(pod, job, output(creates_file=bulk.upload(pod, job, data)))
    assert RunImport.objects.get(run=run).job_id == run.jobs.get(worker_id=pod.credential).pk
    return run


def imported(world: World, by: str) -> Entity:
    run = uploaded(world, by)
    result = bulk.finished(world, {"id": str(run.pk)})
    assert result["status"] == "succeeded", result.get("error")
    entry, blank = Entity.objects.filter(type=notebooks.ENTRY).order_by("hrid")
    assert not NotebookEdit.objects.filter(entity=blank).exists()
    assert not NotebookSearchDocument.objects.filter(entity=blank).exists()
    assert_notebook_order()
    effect = RunEffect.objects.get(entity=entry, run=run)
    assert effect.revision == 1
    return entry


@pytest.mark.parametrize("by", ["person", "agent", "trigger", "schedule"])
def test_a_run_writes_a_numbered_searchable_first_checkpoint(world: World, by: str) -> None:
    entry = imported(world, by)
    run = ActionRun.objects.get()
    revision = Revision.objects.get(entity=entry, number=1)
    edit = NotebookEdit.objects.get(entity=entry)
    for saved in (revision, edit):
        assert (saved.user, saved.via, saved.client, saved.agent) == (
            run.requested_by,
            "run",
            run.client,
            run.agent,
        )
    assert (edit.sequence, edit.revision, edit.kind) == (1, 1, "checkpoint")
    assert len(edit.body) == 2
    assert edit.changes == [{"kind": "inserted", "block_id": row["block_id"]} for row in edit.body]
    assert NotebookSearchDocument.objects.filter(entity=entry, sequence=1, revision=1).exists()
    found = Api(world.browser("editor")).every("/entities", type=notebooks.ENTRY, q="dialysis")
    assert [e["id"] for e in found] == [str(entry.pk)]


def test_a_signed_import_carries_the_first_checkpoint(world: World, tmp_path: Path) -> None:
    def made_there() -> list[Any]:
        entry = imported(world, "agent")
        assert signed(world, "editor", str(entry.pk), "signed", field="review").signature
        entry.refresh_from_db()
        return [entry]

    bundles.same_people(world)
    archive = bundles.bundle_of(world, tmp_path, made_there, source=bundles.SOURCE)
    bundle = reading.read(archive, {bundles.SOURCE: (bundles.PUBLIC,)}, limit=1024**3)
    checks = offline.verify(bundle)
    assert checks and all(check.valid for check in checks), [
        c for v in checks for c in v.checks if not c.ok
    ]
    first = next(iter(bundle.lines("edits.ndjson")))
    assert (first["sequence"], first["revision"], first["via"]) == (1, 1, "run")
    assert first["user"] and first["agent"]
    api = Api(world.browser("admin"))
    made = bundles.upload(api, world.project, archive)
    assert made.get("planned_at"), made.get("error")
    assert made["plan"]["applicable"], made["plan"]["problems"]
    finished = bundles.applied(api, made)
    assert finished["state"] == "applied", finished.get("error")
    assert_notebook_order()
    edit = NotebookEdit.objects.get(entity_id=first["entity"], sequence=1)
    assert edit.body == first["body"] and edit.changes == first["changes"]
    assert edit.user == world.users["editor"] and edit.agent
    assert NotebookSearchDocument.objects.filter(entity_id=first["entity"], sequence=1).exists()


def test_a_batch_writes_many_first_checkpoints_with_the_queries_of_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = uploaded(world, "agent", extra=32)
    write = notebooks.write_checkpoints
    batches: list[tuple[int, int]] = []

    def count(entries: Sequence[notebooks.Checkpoint]) -> dict[uuid.UUID, int]:
        with CaptureQueriesContext(connection) as queries:
            published = write(entries)
        batches.append((len(entries), len(queries)))
        return published

    monkeypatch.setattr(notebooks, "write_checkpoints", count)
    assert bulk.finished(world, {"id": str(run.pk)})["status"] == "succeeded"
    (many, first), (one, last) = batches
    assert (many, one) == (32, 1)
    assert_notebook_order()
    assert first == last
    assert (
        NotebookEdit.objects.filter(sequence=1, agent=run.agent, user=run.requested_by).count()
        == 33
    )
    assert NotebookSearchDocument.objects.filter(sequence=1, revision=1).count() == 33
    for entity_id in NotebookEdit.objects.values_list("entity_id", flat=True):
        assert notebook_search.verify(entity_id)


@pytest.mark.parametrize("step", ["numbered edit", "search document"])
def test_skipping_a_checkpoint_step_rolls_back_the_file(
    world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    run = uploaded(world, "person", extra=32)
    target = (
        (notebooks, "write_checkpoints") if step == "numbered edit" else (notebook_search, "index")
    )
    original: Callable[[Sequence[Any]], dict[uuid.UUID, int]] = getattr(*target)

    def skip_last(entries: Sequence[Any]) -> dict[uuid.UUID, int] | None:
        if len(entries) > 1:
            return original(entries)
        return None

    monkeypatch.setattr(*target, skip_last)
    with pytest.raises(RuntimeError, match=f"Notebook .* revision 1 has no {step}"):
        imports._advance(RunImport.objects.get(run=run).pk)
    assert not Entity.objects.filter(type=notebooks.ENTRY).exists()
    assert not NotebookEdit.objects.exists()
    assert not RunEffect.objects.filter(run=run).exists()


def test_the_checkpoint_moves_with_the_project(world: World, tmp_path: Path, settings: Any) -> None:
    bundles.same_people(world)
    moved = moves.moved_from_elsewhere(world, tmp_path, lambda: imported(world, "agent"))
    moves.trust(settings, moved)
    api = Api(world.browser("admin"))
    status = moves.import_move(api, world, moved)
    assert status["state"] == "review", status
    for project in status["projects"]:
        made = project["bundle_import"]
        assert made["state"] == "planned", made.get("error")
        assert made["plan"]["applicable"], made["plan"]["problems"]
    url = f"/move-imports/{status['id']}"
    applied = api.post(url + "/apply", {"plan": status["plan"], "reason": "Moving the lab"})
    assert applied.status_code == 202, applied.content
    moves.run_tasks()
    current = api.get(url).json()
    assert current["state"] == "complete", current.get("error")
    assert_notebook_order()
    edit = NotebookEdit.objects.get(sequence=1, revision=1)
    assert edit.user == world.users["editor"] and edit.agent
    assert NotebookSearchDocument.objects.filter(entity=edit.entity, sequence=1).exists()


def test_the_first_imported_checkpoint_is_recorded_content(
    world: World, caplog: pytest.LogCaptureFixture, django_capture_on_commit_callbacks: Any
) -> None:
    from test_notebook_entries import checkpoint, choose, response, save
    from test_revision_stream import messages
    from test_signatures import ready, second_factor_provider

    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    entry = imported(world, "person")
    api = api_as(world, "editor")
    url = f"/notebook-entries/{entry.pk}"
    draft = response(api.get(url + "/draft"))
    assert draft["edit"] == draft["revision"] == 1
    block = draft["body"][1]
    body = [draft["body"][0], prose("Purified by filtration", block_id=block["block_id"])]
    refused = response(save(api, url, draft, body), 422)
    assert refused["causes"] == [{"cause": "recorded_content", "block_ids": [block["block_id"]]}]
    assert response(api.get(url + "/draft")) == draft
    reason = "Transcription checked against the lab book"
    caplog.clear()
    with django_capture_on_commit_callbacks(execute=True):
        saved = response(save(api, url, draft, body, reason=reason))
        saved = response(save(api, url, saved, [*saved["body"], prose("New note")], reason=reason))
        stored = checkpoint(api, url, saved, "idle")
    assert stored["revision"] == 2 and not stored["pending"]
    assert Revision.objects.get(entity=entry, number=2).reason == reason
    assert NotebookEdit.objects.filter(entity=entry, revision=None, reason=reason).count() == 2
    assert notebook_search.verify(entry.pk)
    logged = [m for m in messages(caplog) if (m.get("data") or {}).get("reason") == reason]
    assert [m["event"] for m in logged] == ["revision.edited"]
    auditor = world.browser("auditor")
    assert (
        auditor.get("/admin/audit/", {"target": str(entry.pk)}).content.decode().count(reason) == 1
    )
    exported = exported_csv(auditor, {"target": str(entry.pk)})
    assert exported.decode().count(reason) == 1

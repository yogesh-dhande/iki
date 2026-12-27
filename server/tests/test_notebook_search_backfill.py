"""The operator rebuilds notebook search from numbered snapshots and capture pins (ADR 0363)."""

from io import StringIO
from typing import Any
from uuid import UUID

import pytest
from api_client import Api
from conftest import allow_test_flush
from django.core.management import CommandError, call_command
from org_world import World
from test_notebook_entries import checkpoint, draft_path, make, prose, response, save, world
from test_notebook_search import (
    cells,
    samples,
    submit_table,
    value_matches,
)

from iki_server.entities import notebook_search
from iki_server.entities.models import (
    Entity,
    NotebookEdit,
    NotebookSearchDocument,
    NotebookSearchState,
    NotebookSearchValue,
)

__all__ = ["world"]
pytestmark = pytest.mark.django_db


def captured(world: World, phrase: str, label: str) -> dict[str, Any]:
    """An entry with a checkpointed passage and a captured result row."""
    editor = Api(world.browser("editor"))
    entry = make(world, title="Stability notebook", body=[prose(phrase)])
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    table = samples(cells(label, 91.5, 400, None, None))
    draft = response(save(editor, url, draft, [*draft["body"], {"kind": "table", "table": table}]))
    submit_table(editor, url, draft, draft["body"][1]["block_id"])
    checkpoint(editor, url, response(editor.get(url + "/draft")))
    return entry


def run(*args: str) -> tuple[str, str]:
    out, err = StringIO(), StringIO()
    call_command("index_notebook_search", *args, stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


def found(world: World, term: str) -> list[str]:
    return [entry for entry, _ in value_matches(Api(world.browser("viewer")), world, term)[1]]


def test_backfill_builds_missing_behind_and_older_projections(
    world: World,
) -> None:
    missing = captured(world, "Thermal cycling sample notes", "Retain M1")
    behind = captured(world, "Freeze thaw sample notes", "Retain B2")
    older = captured(world, "Light exposure sample notes", "Retain O3")
    built = captured(world, "Humidity chamber sample notes", "Retain C4")
    indexed = value_matches(Api(world.browser("viewer")), world, "Thermal cycling")
    NotebookSearchDocument.objects.filter(entity_id=missing["id"]).delete()
    first = NotebookEdit.objects.filter(entity_id=behind["id"], revision__isnull=False).earliest(
        "sequence"
    )
    NotebookSearchValue.objects.filter(document_id=behind["id"]).delete()
    NotebookSearchDocument.objects.filter(entity_id=behind["id"]).update(
        sequence=first.sequence, revision=first.revision
    )
    NotebookSearchDocument.objects.filter(entity_id=older["id"]).update(version=1)
    NotebookSearchValue.objects.filter(document_id=older["id"]).delete()
    ids = [UUID(e["id"]) for e in (missing, behind, older, built)]
    assert notebook_search.awaiting(ids) == sorted(ids[:3])

    assert found(world, "Thermal cycling") == []
    assert found(world, "Retain M1") == [] and found(world, "Retain B2") == []

    out, err = run("--batch-size", "2")
    assert err == ""
    assert "Batch 1 through entry" in out
    assert "Notebook search is built: 1 current, 3 indexed." in out
    for phrase in ("Thermal", "Freeze", "Light", "Retain", "91.5"):
        assert phrase not in out, phrase
    for entry, label in ((missing, "Retain M1"), (behind, "Retain B2"), (older, "Retain O3")):
        assert found(world, label) == [entry["id"]]
    assert value_matches(Api(world.browser("viewer")), world, "Thermal cycling") == indexed
    assert notebook_search.awaiting(ids) == []
    out, _ = run("--verify")
    assert "Verified 4 entries: 0 differ." in out

    # Once backfilled, searches read projections alone: none is missing but by damage,
    # which verification finds and a rebuild repairs.
    NotebookSearchValue.objects.filter(document_id=built["id"]).delete()
    with pytest.raises(CommandError, match="1 entries differ"):
        run("--verify")
    NotebookSearchDocument.objects.filter(entity_id=missing["id"]).delete()
    assert found(world, "Thermal cycling") == []
    out, _ = run("--all")
    assert "Notebook search is built: 4 indexed." in out
    assert found(world, "Thermal cycling") == [missing["id"]]
    assert found(world, "Retain C4") == [built["id"]]


def test_failures_are_reported_by_id_and_an_interrupted_rebuild_resumes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = [captured(world, f"Assay plate {n} notes", f"Plate {n}") for n in range(3)]
    ids = sorted(UUID(e["id"]) for e in entries)
    NotebookSearchDocument.objects.all().delete()
    actual = notebook_search.rebuild_many

    def broken(wanted: list[UUID], **kw: Any) -> notebook_search.Rebuild:
        if ids[1] in wanted:
            raise ValueError("Assay plate 1 notes cannot be read")
        return actual(wanted, **kw)

    # The batch fails, then the entry alone, and the others are built one at a time.
    monkeypatch.setattr(notebook_search, "rebuild_many", broken)
    said, problems = StringIO(), StringIO()
    with pytest.raises(CommandError, match="1 entries failed"):
        call_command("index_notebook_search", stdout=said, stderr=problems)
    assert f"Entry {ids[1]} failed: ValueError." in problems.getvalue()
    assert "Assay plate" not in said.getvalue() + problems.getvalue()
    monkeypatch.setattr(notebook_search, "rebuild_many", actual)
    out, _ = run()
    assert "Notebook search is built: 2 current, 1 indexed." in out

    # A failed entry cannot be skipped by resuming after a subsequent successful batch.
    monkeypatch.setattr(notebook_search, "rebuild_many", broken)
    with pytest.raises(CommandError, match="1 entries failed"):
        run("--all", "--batch-size", "1")
    assert NotebookSearchState.objects.get().rebuild_after == ids[0]

    # A rebuild stopped part way records where it got to, and resumes after it.
    def stopped(wanted: list[UUID], **kw: Any) -> notebook_search.Rebuild:
        if ids[2] in wanted:
            raise KeyboardInterrupt
        return actual(wanted, **kw)

    monkeypatch.setattr(notebook_search, "rebuild_many", stopped)
    with pytest.raises(KeyboardInterrupt):
        run("--all", "--batch-size", "1")
    assert NotebookSearchState.objects.get().rebuild_after == ids[1]
    monkeypatch.setattr(notebook_search, "rebuild_many", actual)
    out, _ = run("--all", "--batch-size", "1")
    assert f"Resuming the rebuild after entry {ids[1]}." in out
    assert "Notebook search is built: 1 indexed." in out
    assert NotebookSearchState.objects.get().rebuild_after is None
    out, _ = run("--all", "--restart")
    assert "Notebook search is built: 3 indexed." in out


def test_rebuild_rechecks_the_snapshot_under_the_entry_lock(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = Api(world.browser("editor"))
    entry = captured(world, "Original stability notes", "Retain R1")
    url = draft_path(entry)
    actual = notebook_search._read_values_many
    landed: list[int] = []

    def checkpoint_meanwhile(*args: Any, **kw: Any) -> dict[UUID, list[Any]]:
        read = actual(*args, **kw)
        if not landed:
            landed.append(0)  # The checkpoint reads values too.
            # A person checkpoints while the rebuild reads the older snapshot.
            draft = response(editor.get(url + "/draft"))
            later = response(save(editor, url, draft, [prose("Revised notes"), *draft["body"]]))
            landed[0] = checkpoint(editor, url, later)["revision"]
        return read

    monkeypatch.setattr(notebook_search, "_read_values_many", checkpoint_meanwhile)
    outcome = notebook_search.rebuild(UUID(entry["id"]), force=True)
    assert outcome is notebook_search.Outcome.SUPERSEDED
    document = NotebookSearchDocument.objects.get(entity_id=entry["id"])
    assert document.revision == landed[0]
    [(_, matches)] = value_matches(Api(world.browser("viewer")), world, "Revised notes")[1]
    assert matches[0]["revision"] == landed[0]
    assert found(world, "Retain R1") == [entry["id"]]

    # A row captured into the numbered document while the rebuild reads is added under
    # the lock, beside the values read before it.
    draft = response(editor.get(url + "/draft"))
    table = samples(cells("Retain R2", 88, 300, None, None))
    draft = response(save(editor, url, draft, [*draft["body"], {"kind": "table", "table": table}]))
    checkpoint(editor, url, draft)

    def capture_meanwhile(*args: Any, **kw: Any) -> dict[UUID, list[Any]]:
        read = actual(*args, **kw)
        if len(landed) == 1:
            landed.append(0)  # The capture reads values too.
            draft = response(editor.get(url + "/draft"))
            submit_table(editor, url, draft, draft["body"][-1]["block_id"])
        return read

    monkeypatch.setattr(notebook_search, "_read_values_many", capture_meanwhile)
    assert notebook_search.rebuild(UUID(entry["id"]), force=True) is (
        notebook_search.Outcome.INDEXED
    )
    assert found(world, "Retain R1") == [entry["id"]]
    assert found(world, "Retain R2") == [entry["id"]]
    monkeypatch.setattr(notebook_search, "_read_values_many", actual)
    assert notebook_search.verify(UUID(entry["id"]))


def test_purged_entries_have_nothing_to_build(world: World) -> None:
    entry = captured(world, "Discarded sample notes", "Retain P1")
    Entity.objects.filter(pk=entry["id"]).update(purged_at="2026-12-01T00:00:00Z")
    assert notebook_search.awaiting([UUID(entry["id"])]) == []
    assert notebook_search.rebuild(UUID(entry["id"]), force=True) is notebook_search.Outcome.GONE
    assert not NotebookSearchDocument.objects.filter(entity_id=entry["id"]).exists()
    out, _ = run("--all")
    assert "no entries" in out


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("release_migration_memory")
def test_deployment_rebuilds_on_upgrade_then_repairs_only_differences(
    world: World, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from django.utils import timezone

    from iki_server.entities.models import NotebookSearchPassage

    entry = captured(world, "Calibration after dilution", "Retain A1")
    pk = UUID(entry["id"])
    make(world, title="Title only")
    # An old deployment may already have recorded the development release anchor.
    # Undo the search migration and its successors together, leaving the anchor
    # and the installed plugins in place, with their test data.
    # Migrating forward again makes the tables it undid, with their guards: the flush after
    # this test needs them as the session left them.
    request.addfinalizer(allow_test_flush)
    executor = MigrationExecutor(connection)
    before = [("iki_entities", "0064_hrid_byte_order")]
    plan = [
        (step, backwards)
        for step, backwards in executor.migration_plan(before)
        if step.app_label == "iki_entities"
    ]
    completed = timezone.now()
    NotebookSearchState.objects.update_or_create(pk=1, defaults={"backfilled_at": completed})
    executor.migrate(before, plan=plan)
    migration = ("iki_entities", "0065_retire_notebook_search_marker")
    assert migration not in executor.recorder.applied_migrations()
    published: list[UUID] = []
    build = notebook_search.rebuild_many

    def publish(ids: list[UUID], *, force: bool) -> notebook_search.Rebuild:
        assert force and not connection.in_atomic_block
        published.extend(ids)
        return build(ids, force=force)

    monkeypatch.setattr(notebook_search, "rebuild_many", publish)

    def migrate() -> None:
        call_command("migrate_deployment", "--operator", "Ada", "--no-grant", stdout=StringIO())

    migrate()
    assert migration in executor.recorder.applied_migrations()
    # A pod that served before the pre-upgrade hook can still read the same timestamp.
    assert NotebookSearchState.objects.get(backfilled_at__isnull=False).backfilled_at == completed
    assert pk in published
    published.clear()
    migrate()
    assert published == []
    # After a restore the migration may be recorded even with an incomplete projection.
    NotebookSearchPassage.objects.filter(document_id=pk).delete()
    migrate()
    assert published == [pk]
    assert notebook_search.verify(pk)


def test_deployment_fails_closed_and_retries_an_unfinished_rebuild(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.plugins import deploy

    entry = make(world, title="Checkpoint", body=[prose("Assay conditions")])
    pk = UUID(entry["id"])
    NotebookSearchDocument.objects.filter(pk=pk).delete()

    def fail(*args: Any, **kwargs: Any) -> None:
        raise ValueError("Assay conditions")

    with monkeypatch.context() as patch:
        patch.setattr(notebook_search, "rebuild_many", fail)
        with pytest.raises(deploy.DeployError, match=str(pk)) as problem:
            deploy._check_notebook_search(rebuild=True)
        assert "Assay conditions" not in str(problem.value)

    with monkeypatch.context() as patch:
        patch.setattr(notebook_search, "rebuild_many", lambda *a, **kw: {})
        with pytest.raises(deploy.DeployError, match="differs from its saved history"):
            deploy._check_notebook_search(rebuild=False)
    deploy._check_notebook_search(rebuild=False)
    assert notebook_search.verify(pk)


def test_verify_is_read_only_even_without_a_rebuild_cursor(world: World) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    make(world, title="Title only")
    captured(world, "Before deployment", "Retain V1")
    NotebookSearchState.objects.all().delete()
    with CaptureQueriesContext(connection) as ran:
        run("--verify")
    assert not any("iki_notebook_search_state" in query["sql"] for query in ran)
    assert not NotebookSearchState.objects.exists()


def test_an_entry_with_content_needs_a_numbered_source(world: World) -> None:
    from iki_server.plugins import deploy

    entry = make(world, title="Source", body=[prose("Retained history")])
    pk = UUID(entry["id"])
    NotebookSearchDocument.objects.filter(pk=pk).delete()
    # Simulate a legacy body whose numbered source is unavailable.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(notebook_search, "_latest", lambda ids: {})
        assert not notebook_search.verify(pk)
        with pytest.raises(deploy.DeployError, match=str(pk)):
            deploy._check_notebook_search(rebuild=True)

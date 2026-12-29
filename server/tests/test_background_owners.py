"""A request keeps one owner until its result is published (ADR 0430)."""

from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import test_bundle_imports as bundles
import test_moves as transfer
import test_spreadsheet_imports as sheets
from api_client import Api
from django.utils import timezone
from org_world import World, build_world
from workbook_files import xlsx

from iki_server.audit.models import AuditEvent
from iki_server.bundles import applying, export, exports, imports, moves
from iki_server.bundles.models import BundleImport, Move, MoveProject
from iki_server.files import storage
from iki_server.org.models import OrgRole, OrgRoleAssignment
from iki_server.org.services import Refused
from iki_server.spreadsheets import services
from iki_server.spreadsheets.models import PreviewCleanup, PreviewRow, SpreadsheetImport
from iki_server.tasks.models import TaskRecord
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db(transaction=True)


class Stopped(BaseException):
    """A worker stops without completing the task."""


@pytest.fixture
def world(s3: Any, settings: Any) -> World:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {
        "test": (bundles.PUBLIC,),
        bundles.SOURCE: (bundles.PUBLIC,),
    }
    made = build_world()
    OrgRoleAssignment.objects.create(user=made.users["admin"], role=OrgRole.ORG_ADMIN)
    return made


def claim(name: str) -> TaskRecord:
    runner = Runner(queues=["default"])
    while task := runner.claim():
        if task.task_path.endswith("." + name):
            return task
        runner.run(task)
    pytest.fail(f"No queued {name}")


def release(task: TaskRecord) -> None:
    past = timezone.now() - timedelta(seconds=1)
    TaskRecord.objects.filter(pk=task.pk).update(lease_expires_at=past)
    assert Runner.recover_expired() == 1
    TaskRecord.objects.filter(pk=task.pk).update(run_after=past)


def exhaust(name: str, limit: int = 3) -> TaskRecord:
    for attempt in range(1, limit + 1):
        task = claim(name)
        assert (task.attempts, task.max_attempts) == (attempt, limit)
        release(task)
    return task


@pytest.mark.parametrize("stage", ["queued", "writing", "uploaded", "ready"])
def test_export_survives_a_stop_at_each_publication_boundary(world: World, stage: str) -> None:
    made = exports.start(world.users["admin"], world.project, reason="Transfer", whole_project=True)
    runner = Runner(queues=["default"])
    task = claim("write_export")
    assert made.task_id == task.pk
    if stage != "queued":
        target = {"writing": export, "uploaded": storage, "ready": runner}[stage]
        call = {"writing": "write", "uploaded": "upload_file", "ready": "_succeeded"}[stage]
        original = getattr(target, call)

        def stop(*args: Any, **kwargs: Any) -> None:
            if stage == "uploaded":
                original(*args, **kwargs)
            raise Stopped

        with patch.object(target, call, stop), pytest.raises(Stopped):
            runner.run(task)
    release(task)
    assert exports.recover() == 0
    runner.run(claim("write_export"))
    made.refresh_from_db()
    assert made.state == "ready"
    assert AuditEvent.objects.filter(action="bundle.exported").count() == 1


def test_late_export_upload_cannot_overwrite_the_replacement(world: World) -> None:
    made = exports.start(world.users["admin"], world.project, reason="Transfer", whole_project=True)
    runner = Runner(queues=["default"])
    old = claim("write_export")
    upload = storage.upload_file

    def late(*args: Any, **kwargs: Any) -> None:
        release(old)
        with patch.object(storage, "upload_file", upload):
            runner.run(claim("write_export"))
        made.refresh_from_db()
        assert made.state == "ready" and made.archive_id != made.pk
        upload(*args, **kwargs)

    with patch.object(storage, "upload_file", late):
        runner.run(old)
    assert AuditEvent.objects.filter(action="bundle.exported").count() == 1
    assert exports.download_url(world.users["admin"], made)


def test_recovery_ends_an_outgoing_move_even_while_read_only(world: World) -> None:
    api = Api(world.browser("admin"))
    result = api.post("/moves", {"reason": "Transfer"})
    assert result.status_code == 202
    first = claim("write_export")
    TaskRecord.objects.filter(pk=first.pk).delete()
    Runner(queues=["default"]).housekeep()
    assert api.get(f"/moves/{result.json()['id']}").json()["state"] == "failed"


@pytest.mark.parametrize("stage", ["planning", "applying", "committed"])
def test_import_recovery_preserves_committed_work(world: World, tmp_path: Path, stage: str) -> None:
    path = bundles.bundle_of(world, tmp_path, lambda: [bundles.protein(world, "MKTAYIAK")])
    api = Api(world.browser("admin"))
    if stage == "planning":
        with patch.object(bundles, "run_tasks", lambda: exhaust("plan_import")):
            result = bundles.upload(api, world.project, path)
        assert imports.recover() == 1
        made = BundleImport.objects.get(pk=result["id"])
        assert made.state == "refused" and "upload" in made.error
        imports.discard(world.users["admin"], made)
        return
    made = BundleImport.objects.get(pk=bundles.upload(api, world.project, path)["id"])
    assert made.planned_at is not None
    applying.apply(world.users["admin"], made, "Transfer", planned_at=made.planned_at)
    with pytest.raises(Refused, match="applying"):
        imports.discard(world.users["admin"], made)
    runner = Runner(queues=["default"])
    if stage == "applying":
        old = exhaust("apply_import")
        assert imports.recover() == 1
        made.refresh_from_db()
        assert made.state == "failed" and made.planned_at is not None
        applying.apply(world.users["admin"], made, "Resume", planned_at=made.planned_at)
        runner.run(old)
        made.refresh_from_db()
        assert made.state == "applying"
    else:
        task = claim("apply_import")
        with patch.object(runner, "_succeeded", side_effect=Stopped), pytest.raises(Stopped):
            runner.run(task)
        release(task)
        assert imports.recover() == 0
    bundles.run_tasks()
    made.refresh_from_db()
    assert made.state == "applied"
    assert AuditEvent.objects.filter(action="bundle.imported").count() == 1


@pytest.mark.parametrize("stage", ["confirmed", "committed", "settled", "completed"])
@pytest.mark.parametrize("last", [False, True])
def test_move_resumes_at_the_first_unapplied_group(
    world: World, tmp_path: Path, settings: Any, stage: str, last: bool
) -> None:
    source = transfer.moved_from_elsewhere(world, tmp_path, lambda: None)
    transfer.trust(settings, source)
    api = Api(world.browser("admin"))
    result = transfer.import_move(api, world, source)
    move = Move.objects.get(pk=result["id"])
    moves.apply(world.users["admin"], move, reason="Transfer", reviewed=result["plan"])
    runner = Runner(queues=["default"])
    if last:
        for _ in range(2):
            release(claim("apply_move"))
            assert moves.recover() == 0
    task = claim("apply_move")
    settle = moves._settle_group

    def stop(found: Move, group: list[MoveProject]) -> None:
        if any(row.source_project == world.archived.pk for row in group):
            if stage == "settled":
                settle(found, group)
            raise Stopped
        settle(found, group)

    if stage == "completed":
        with patch.object(runner, "_succeeded", side_effect=Stopped), pytest.raises(Stopped):
            runner.run(task)
    elif stage != "confirmed":
        with patch.object(moves, "_settle_group", stop), pytest.raises(Stopped):
            runner.run(task)
    release(task)
    assert imports.recover() == 0
    moves.recover()
    transfer.run_tasks()
    move.refresh_from_db()
    if stage != "confirmed":
        row = move.projects.get(source_project=world.archived.pk)
        assert row.state == "applied" and row.project.is_archived
    if moves.state_of(move) == "stopped":
        moves.retry(world.users["admin"], move)
        transfer.run_tasks()
        reviewed = moves.token(move)
        assert reviewed
        moves.apply(world.users["admin"], move, reason="Resume", reviewed=reviewed)
        transfer.run_tasks()
    move.refresh_from_db()
    assert move.completed_at is not None
    assert AuditEvent.objects.filter(action="move.completed").count() == 1
    assert AuditEvent.objects.filter(action="move.project_applied").count() == move.projects.count()
    assert moves.receipt(move)


def test_read_has_one_retry_budget_and_keeps_its_abandonment_date(world: World) -> None:
    file_id = sheets.workbook(world, b"sample,value\nA,11\n", "samples.csv")
    result = sheets.api_as(world).post(
        f"/projects/{world.project.pk}/spreadsheet-imports",
        {"file": file_id, "type": sheets.SAMPLE},
    )
    made = SpreadsheetImport.objects.get(pk=result.json()["id"])
    before = timezone.now() - timedelta(days=15)
    SpreadsheetImport.objects.filter(pk=made.pk).update(updated_at=before)
    assert services.recover() == 0
    old = exhaust("read_workbook")
    assert services.recover() == 1
    Runner(queues=["default"]).run(old)
    assert services.recover() == 0
    made.refresh_from_db()
    assert made.state == "failed" and made.updated_at == before
    assert made.task_id is not None
    assert TaskRecord.objects.filter(pk=made.task_id).get().attempts == 3
    assert services.expire() == 1


def test_retired_preview_stays_due_until_both_stores_are_clear(world: World) -> None:
    sheets.proteins(world)
    checked = sheets.previewed(world, sheets.started(world, xlsx(("Samples", sheets.MANIFEST))))
    assert sheets.committed(world, checked)["state"] == "imported"
    made = SpreadsheetImport.objects.get(pk=checked["id"])
    rows = PreviewRow.objects.filter(spreadsheet_import_id=made.pk)
    SpreadsheetImport.objects.filter(pk=made.pk).update(
        committed_at=timezone.now() - timedelta(days=15)
    )
    services.expire()
    services.expire()
    assert PreviewCleanup.objects.count() == 1 and rows.exists()
    runner = Runner(queues=["default"])
    with patch.object(storage, "delete_for_good", side_effect=OSError("Unavailable")):
        for _ in range(5):
            task = claim("clear_rows")
            runner.run(task)
            TaskRecord.objects.filter(pk=task.pk).update(run_after=timezone.now())
    made.refresh_from_db()
    assert not made.rows_cleared and PreviewCleanup.objects.exists()
    services.expire()
    sheets.settle()
    made.refresh_from_db()
    assert SpreadsheetImport.objects.get(pk=made.pk).rows_cleared and not rows.exists()
    assert not PreviewCleanup.objects.exists()


@pytest.mark.parametrize("stage", ["queued", "prepared", "published"])
def test_spreadsheet_commit_starts_one_run(world: World, stage: str) -> None:
    sheets.proteins(world)
    preview = sheets.previewed(world, sheets.started(world, xlsx(("Samples", sheets.MANIFEST))))
    api = sheets.api_as(world)
    response = api.post(
        f"/spreadsheet-imports/{preview['id']}/commit", {}, headers=sheets.seen(preview)
    )
    assert response.status_code == 202
    runner = Runner(queues=["default"])
    task = claim("commit_import")
    if stage == "prepared":
        from iki_server.runs import imports as bulk

        with patch.object(bulk, "launch", side_effect=Stopped), pytest.raises(Stopped):
            runner.run(task)
        prepared = SpreadsheetImport.objects.get(pk=preview["id"])
        assert prepared.creates_id is not None and prepared.run_id is None
    elif stage == "published":
        with patch.object(runner, "_succeeded", side_effect=Stopped), pytest.raises(Stopped):
            runner.run(task)
    release(task)
    assert services.recover() == 0
    runner.run(claim("commit_import"))
    runner.run(task)
    sheets.settle()
    assert SpreadsheetImport.objects.get(pk=preview["id"]).run_id is not None
    assert AuditEvent.objects.filter(action="spreadsheet.imported").count() == 1


def test_spreadsheet_cleanup_follows_each_superseded_and_discarded_round(world: World) -> None:
    data = sheets.started(world, xlsx(("Samples", sheets.MANIFEST)))
    first = sheets.previewed(world, data)
    api = sheets.api_as(world)
    path = f"/spreadsheet-imports/{first['id']}"
    assert api.post(path + "/preview", headers=sheets.seen(first)).status_code == 202
    task = claim("clear_rows")
    assert PreviewCleanup.objects.filter(task_id=task.pk).exists()
    TaskRecord.objects.filter(pk=task.pk).delete()
    sheets.settle()
    made = SpreadsheetImport.objects.get(pk=data["id"])
    services.discard(world.users["editor"], made, expected_revision=made.revision)
    assert set(PreviewCleanup.objects.values_list("round", flat=True)) == {0, 1, 2}
    services.expire()
    sheets.settle()
    assert not PreviewCleanup.objects.exists()
    assert not PreviewRow.objects.filter(spreadsheet_import_id=made.pk).exists()


def test_sweep_rechecks_the_task_after_locking_the_request(world: World) -> None:
    from iki_server.bundles.models import BundleExport
    from iki_server.core import sweeps

    made = exports.start(world.users["admin"], world.project, reason="Samples", whole_project=True)
    assert made.task_id is not None
    TaskRecord.objects.filter(pk=made.task_id).delete()
    each = sweeps.each

    def replace(*args: Any, **kwargs: Any) -> int:
        replacement = exports.write_export.enqueue(str(made.pk))
        BundleExport.objects.filter(pk=made.pk).update(task_id=replacement.id)
        return each(*args, **kwargs)

    with patch.object(sweeps, "each", replace):
        assert exports.recover() == 0
    bundles.run_tasks()
    made.refresh_from_db()
    assert made.state == "ready"


def test_a_retry_publishes_the_plan_once(world: World, tmp_path: Path) -> None:
    path = bundles.bundle_of(world, tmp_path, lambda: [bundles.protein(world, "MKTAYIAK")])
    api = Api(world.browser("admin"))

    def interrupted() -> None:
        task = claim("plan_import")
        runner = Runner(queues=["default"])
        with patch.object(runner, "_succeeded", side_effect=Stopped), pytest.raises(Stopped):
            runner.run(task)
        release(task)
        runner.run(claim("plan_import"))

    with patch.object(bundles, "run_tasks", interrupted):
        result = bundles.upload(api, world.project, path)
    assert result["state"] == "planned"
    assert AuditEvent.objects.filter(action="bundle.import_planned").count() == 1


def test_a_late_apply_rolls_back_before_publishing(world: World, tmp_path: Path) -> None:
    path = bundles.bundle_of(world, tmp_path, lambda: [bundles.protein(world, "MKTAYIAK")])
    api = Api(world.browser("admin"))
    made = BundleImport.objects.get(pk=bundles.upload(api, world.project, path)["id"])
    assert made.planned_at is not None
    applying.apply(world.users["admin"], made, "Transfer", planned_at=made.planned_at)
    runner = Runner(queues=["default"])
    task = claim("apply_import")
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections

    def expire_on_another_connection() -> None:
        try:
            release(task)
        finally:
            connections.close_all()

    written = applying._written

    def interrupted(locked: BundleImport, result: dict[str, Any]) -> None:
        written(locked, result)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(expire_on_another_connection).result(timeout=15)

    with patch.object(applying, "_written", interrupted):
        runner.run(task)
    assert not AuditEvent.objects.filter(action="bundle.imported").exists()
    assert imports.recover() == 0
    made.refresh_from_db()
    assert made.state == "applying"
    runner.run(claim("apply_import"))
    assert AuditEvent.objects.filter(action="bundle.imported").count() == 1

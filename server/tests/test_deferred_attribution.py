"""ADR 0072 across worker requests, task retries and a change of client at confirmation."""

import ast
from pathlib import Path
from typing import Any

import pytest
import test_bulk_imports as bulk
import test_bundle_imports as bundles
import test_bundle_people as people
import test_moves as moves
import test_spreadsheet_imports as sheets
from org_world import World
from test_api_entities import api_as
from test_oauth import bearer, signed_in_token
from test_run_imports import IMPORT, stored
from test_run_results import done, output, weight
from test_runs import COMPUTE, protein, world
from test_workers import keep_connection, worker
from workbook_files import xlsx

from iki_server.audit import log
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, reading
from iki_server.entities.models import Revision
from iki_server.files.models import File, Upload
from iki_server.org.models import OrgRole, OrgRoleAssignment
from iki_server.runs.models import ActionRun
from iki_server.spreadsheets.models import SpreadsheetImport

__all__ = ["keep_connection", "world"]
pytestmark = pytest.mark.django_db


def test_each_deferred_entry_point_has_an_attribution_decision() -> None:
    # A new task needs a test of its captured principal and agent here, or an explicit
    # decision that it does system work or carries its own source record.
    source = Path(log.__file__).parents[1]
    tasks = {
        (path.relative_to(source).with_suffix("").as_posix(), node.name)
        for path in source.rglob("*.py")
        if "@task" in path.read_text()
        for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        if any(
            isinstance(d, ast.Call) and ast.unparse(d.func) == "task" for d in node.decorator_list
        )
    }
    confirmed = {
        "bundles/applying": "apply_import",
        "bundles/moves": "apply_move",
        "spreadsheets/tasks": "commit_import",
    }
    sourced = {
        "runs/tasks": "import_creates advance_workflow fire_trigger",
        "files/tasks": "check_upload check_registration",
        "bundles/inspection": "write",
        "bundles/exports": "write_export",
        "bundles/imports": "plan_import",
        "entities/record_exports": "write_record_export",
    }
    system = {
        "runs/tasks": "clear_import delete_checkpoints scan_decided",
        "files/tasks": "discard_staging",
        "files/scan_recovery": "scan_existing_blob scan_kept_upload continue_backfill",
        "core/recovery_receipts": "publish",
        "spreadsheets/tasks": "read_workbook preview_import clear_rows",
        "notifications/tasks": "send_email",
        "entities/tasks": "check_people",
        "usage/storage": "collect_opening",
        "webhooks/tasks": "deliver",
    }
    assert tasks == {
        (module, name)
        for group in (confirmed, sourced, system)
        for module, names in group.items()
        for name in names.split()
    }


def test_a_task_cannot_apply_an_unconfirmed_plan(world: World) -> None:
    with pytest.raises(ValueError, match="confirmation"):
        log.confirmed(None, world.users["admin"].pk)


@pytest.mark.parametrize("inline", [True, False])
def test_worker_results_and_uploads_use_the_launcher(world: World, s3: Any, inline: bool) -> None:
    project = world.project
    body: dict[str, Any] = {"project": str(project.pk), "inputs": {}}
    if inline:
        body["inputs"]["protein"] = protein(api_as(world), project, "ACDE")["id"]
    else:
        source = stored(world)
        body["params"] = {"file": source}
    client, tokens = signed_in_token(world, scope="read write run")
    action = COMPUTE if inline else IMPORT
    response = bearer(tokens["access_token"], "POST", f"/actions/{action}/runs", body)
    assert response.status_code == 201, response.content
    ref = response.json()
    run = ActionRun.objects.get(pk=ref["id"])
    assert run.agent and run.agent.grant and run.agent.client_id == client.client_id
    pod = worker(world)
    job = pod.lease().json()
    data = (
        b"{}\n"
        if inline
        else bulk.lines(*(bulk.protein(seq, f"K{i}", source) for i, seq in enumerate(bulk.KINASES)))
    )
    file_id = bulk.upload(pod, job, data)
    person = world.users["editor"]
    for item in (Upload.objects.get(file_id=file_id), File.objects.get(pk=file_id)):
        assert (item.created_by, item.agent) == (person, run.agent)
    added = AuditEvent.objects.get(action="file.added", target_id=file_id)
    assert (added.actor, added.agent, added.oauth_client, added.via) == (
        person,
        run.agent,
        run.client,
        "run",
    )
    if inline:
        assert done(pod, job, output(updates=weight(ref)))["run_status"] == "succeeded"
    else:
        done(pod, job, output(creates_file=file_id))
        assert bulk.finished(world, ref)["status"] == "succeeded"
    revisions = Revision.objects.filter(via="run")
    assert revisions.count() == (1 if inline else 2 * len(bulk.KINASES))
    assert not revisions.exclude(user=person, agent=run.agent, client=run.client).exists()


@pytest.mark.parametrize(("start_app", "commit_app"), [(False, True), (True, False), (True, True)])
def test_spreadsheet_uses_the_confirming_grant(
    world: World, s3: Any, start_app: bool, commit_app: bool
) -> None:
    sheets.proteins(world)
    data = xlsx(("Samples", sheets.MANIFEST))
    if start_app:
        _, tokens = signed_in_token(world, scope="read write")
        response = bearer(
            tokens["access_token"],
            "POST",
            f"/projects/{world.project.pk}/spreadsheet-imports",
            {"file": sheets.workbook(world, data), "type": sheets.SAMPLE},
        )
        assert response.status_code == 201
        sheets.settle()
        sheet = api_as(world).get(f"/spreadsheet-imports/{response.json()['id']}").json()
    else:
        sheet = sheets.started(world, data)
    sheet = sheets.change(world, sheet, {"locale": {"decimal": "point"}}).json()
    sheet = sheets.previewed(world, sheet)
    if commit_app:
        client, tokens = signed_in_token(world, scope="read write")
        response = bearer(
            tokens["access_token"],
            "POST",
            f"/spreadsheet-imports/{sheet['id']}/commit",
            {"reason": "Plate received"},
            sheets.seen(sheet),
        )
        assert response.status_code == 202
        sheets.settle()
    else:
        sheets.committed(world, sheet, reason="Plate received")
    imported = SpreadsheetImport.objects.get(pk=sheet["id"])
    run = imported.run
    assert run and imported.creates
    if commit_app:
        assert run.agent and run.agent.client_id == client.client_id and run.agent.grant
    else:
        assert run.agent is None
    person = world.users["editor"]
    assert (imported.creates.created_by, imported.creates.agent) == (person, run.agent)
    assert (run.requested_by, run.via) == (person, "api" if commit_app else "web")
    for action in ("spreadsheet.confirmed", "spreadsheet.imported", "run.launched", "file.added"):
        event = AuditEvent.objects.filter(action=action).latest("occurred_at")
        assert (event.actor, event.agent, event.via, event.oauth_client) == (
            person,
            run.agent,
            run.via,
            run.client,
        )
    revisions = Revision.objects.filter(entity__type=sheets.SAMPLE)
    assert revisions.count() == 3
    assert not revisions.exclude(user=person, agent=run.agent, client=run.client).exists()


@pytest.mark.parametrize("move", [True, False])
def test_apply_uses_the_confirming_grant_and_keeps_source_authors(
    world: World,
    s3: Any,
    settings: Any,
    tmp_path: Path,
    move: bool,
) -> None:
    admin = world.users["admin"]
    OrgRoleAssignment.objects.create(user=admin, role=OrgRole.ORG_ADMIN)
    api = api_as(world, "admin")
    if move:
        _, make = moves.kinase_and_elisa(world)
        moved = moves.moved_from_elsewhere(world, tmp_path, make)
        moves.trust(settings, moved)
        status = moves.import_move(api, world, moved)
        path = f"/move-imports/{status['id']}/apply"
        body = {"plan": status["plan"]}
        actions = {"move.confirmed", "bundle.imported", "move.project_applied", "move.completed"}
    else:
        settings.IKI_BUNDLE_TRUSTED_KEYS = {bundles.SOURCE: (bundles.PUBLIC,)}
        archive = bundles.bundle_of(
            world,
            tmp_path,
            lambda: [people.made_by(world, world.users["editor"], "Kinase", "MKREASON")],
            source=bundles.SOURCE,
        )
        status = bundles.upload(api, world.project, archive)
        path = f"/imports/{status['id']}/apply"
        body = {"planned_at": status["planned_at"]}
        actions = {"bundle.import_confirmed", "bundle.imported"}
    before = list(Revision.objects.values_list("pk", flat=True))
    client, tokens = signed_in_token(world, "admin", scope="read write admin")
    response = bearer(tokens["access_token"], "POST", path, {**body, "reason": "Reviewed"})
    assert response.status_code == 202, response.content
    bundles.run_tasks()
    events = AuditEvent.objects.filter(action__in=actions)
    assert set(events.values_list("action", flat=True)) == actions
    for event in events:
        assert (event.actor, event.via) == (admin, "api")
        assert event.agent and event.agent.client_id == client.client_id and event.agent.grant
        assert event.oauth_client == event.agent.label()
    confirmation = events.get(action="move.confirmed" if move else "bundle.import_confirmed")
    revisions = list(Revision.objects.exclude(pk__in=before).select_related("bundle_import"))
    assert revisions
    for revision in revisions:
        # The source author owns the edit. Its import identifies who confirmed it here.
        assert revision.agent is None
        imported = revision.bundle_import
        assert imported and imported.confirmation == confirmation and imported.applied_by == admin
        if not move:
            assert str(imported.pk) == status["id"]
            assert revision.user and revision.user.is_placeholder
            assert revision.user.imported_identity["source_id"] == str(world.users["editor"].pk)

    # A project takes its own evidence with it. A move's confirmation covers
    # the whole manifest, so a single project carries only its own outcome.
    project = events.filter(action="bundle.imported").earliest("occurred_at").project
    assert project is not None
    out = tmp_path / "onward.tar.gz"
    export.write(project, None, out, by=admin, reason="Move onward", selection="Whole project")
    carried = {e["action"] for e in reading.read(out, {}, limit=1024**3).lines("audit.ndjson")}
    assert "bundle.imported" in carried
    assert "move.confirmed" not in carried
    assert ("move.project_applied" if move else "bundle.import_confirmed") in carried


@pytest.mark.django_db(transaction=True)
def test_upgrade_returns_in_flight_plans_to_review(world: World) -> None:
    """The reviewed input survives. Only a fresh confirmation can start the work."""
    from django.db import connection, transaction
    from django.db.migrations.executor import MigrationExecutor
    from test_scan_consumers import received

    from iki_server.bundles import applying
    from iki_server.bundles.models import BundleImport
    from iki_server.files.models import Blob, UploadKind
    from iki_server.plugins import sync
    from iki_server.spreadsheets import services

    upload = received(world, UploadKind.BUNDLE)
    admin = world.users["admin"]
    blob = Blob.objects.create(sha256="b" * 64, size=1, storage_uri="s3://test/sheet")
    workbook = File.objects.create(
        blob=blob, project=world.project, name="sheet.csv", media_type="text/csv"
    )
    with transaction.atomic():
        with connection.cursor() as cursor:
            sync.drop_views(cursor)
        before = [
            ("iki_audit", "0006_via_calculation"),
            ("iki_bundles", "0014_moves"),
            ("iki_spreadsheets", "0005_import_headers"),
        ]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        bundle = old.get_model("iki_bundles", "BundleImport").objects.create(
            project_id=world.project.pk,
            requested_by_id=admin.pk,
            applied_by_id=admin.pk,
            via="web",
            upload_id=upload.pk,
            size=upload.size,
            sha256=upload.sha256,
            plan={"applicable": True},
            state="applying",
        )
        sheet = old.get_model("iki_spreadsheets", "SpreadsheetImport").objects.create(
            project_id=world.project.pk,
            requested_by_id=admin.pk,
            file_id=workbook.pk,
            type=sheets.SAMPLE,
            creates_id=workbook.pk,
            via="api",
            client="Importer",
            state="committing",
        )
        # Finish the inserts' foreign key checks before altering the tables.
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        executor = MigrationExecutor(connection)
        executor.migrate(
            [
                ("iki_bundles", "0015_deferred_attribution_02_data"),
                ("iki_spreadsheets", "0006_deferred_attribution_02_data"),
            ]
        )
        assert applying.apply_import.func(str(bundle.pk)) == "planned"
        assert services.committing(str(sheet.pk)) == "done"
        plan = BundleImport.objects.get(pk=bundle.pk)
        assert plan.confirmation_id is None and plan.plan == bundle.plan
        preview = SpreadsheetImport.objects.get(pk=sheet.pk)
        assert preview.state == "previewed" and preview.file_id == workbook.pk
        assert preview.confirmation_id is None and preview.creates_id is None
        transaction.set_rollback(True)

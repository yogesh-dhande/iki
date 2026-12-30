"""Bulk imports when PostgreSQL sees new pages but only old rows (ADR 0056)."""

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from django.db import connection, transaction
from org_world import World
from test_bulk_imports import lines, protein, started
from test_bundle_notebooks import lab
from test_runs import world
from test_scale_import import sequence
from test_workers import keep_connection

from iki_server.entities import referrers, standing
from iki_server.entities.models import Entity
from iki_server.runs import imports
from iki_server.runs.models import EntityMaking, JobState, RunImport

__all__ = ["keep_connection", "lab", "world"]


def _visits(plan: dict[str, Any]) -> int:
    rows = (
        plan["Actual Rows"]
        + plan.get("Rows Removed by Filter", 0)
        + plan.get("Rows Removed by Join Filter", 0)
    )
    return int(rows * plan["Actual Loops"]) + sum(_visits(child) for child in plan.get("Plans", []))


def _four_records(world: World) -> None:
    for i in range(Entity.objects.count(), 4):
        Entity.objects.create(
            type="acme/protein.Batch", hrid=f"BCH-80000{i}", owner_project=world.project
        )
    assert Entity.objects.count() == 4


def _sample(table: str) -> int:
    # A different session can see the new pages but only committed records.
    with contextlib.closing(connection.copy()) as other, other.cursor() as cursor:
        cursor.execute("ANALYZE " + other.ops.quote_name(table))
        cursor.execute(
            "SELECT reltuples FROM pg_class WHERE oid = %s::regclass", [other.ops.quote_name(table)]
        )
        return int(cursor.fetchone()[0])


_EXPLAIN = "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) "


def _plan(cursor: Any) -> dict[str, Any]:
    (plan,) = cursor.fetchone()
    if isinstance(plan, str):
        plan = json.loads(plan)
    return dict(plan[0]["Plan"])


def _measured(cursor: Any) -> int:
    return _visits(_plan(cursor))


def _work(sql: str, params: Any) -> int:
    with connection.cursor() as cursor:
        cursor.execute(_EXPLAIN + sql, params)
        return _measured(cursor)


@pytest.mark.django_db(transaction=True)
def test_rechecking_a_file_when_autoanalyze_sees_only_four_records(
    world: World, s3: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.entities.values import shape

    count = 2000

    software = [{"name": "Fold", "version": "2"}]

    def rows(file: str) -> bytes:
        items: list[dict[str, Any]] = []
        for i in range(count):
            item = protein(sequence(i), f"P{i}", file, ec_number="2.7.10.2")
            item["origin"]["made"] = {"kind": "experimental", "method": "X-RAY DIFFRACTION"}
            # The second occurrence compares its facts with the entry just made.
            items.extend((item, protein(sequence(i), f"P{i} again", file, ec_number="2.7.10.2")))
        return lines(*items)

    _four_records(world)
    run, _ = started(world, rows, software)
    imported = RunImport.objects.get(run_id=run["id"])
    assert Entity.objects.count() == 4
    seen: list[str] = []

    def notice(name: str, records: list[Entity], was: Any) -> None:
        seen.extend(str(e.pk) for e in records)

    monkeypatch.setattr(referrers, "watching", lambda name: name == "acme/protein.Protein")
    monkeypatch.setattr(standing, "noticed_alike", notice)
    visits: list[int] = []
    work: dict[str, int] = {}

    def explain(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        statement = str(sql)
        if statement.startswith("EXPLAIN"):
            return execute(sql, params, many, context)
        step = ""
        if "JOIN iki_entity e ON e.id = r.entry_id" in statement:
            assert _sample("iki_entity") == 4
            step = "entry HRID"
        elif "o.made->>'kind'" in statement:
            _sample("iki_external_origin")
            _sample("iki_entity_making")
            step = "source"
        elif statement.startswith("INSERT INTO iki_import_fills"):
            for part in shape("acme/protein.Protein").parts:
                if part.entry:
                    _sample(part.model._meta.db_table)
            step = "fills"
        if step:
            # EXPLAIN ANALYZE performs the actual insert exactly once.
            result = execute(_EXPLAIN + statement, params, many, context)
            work[step] = _measured(context["cursor"])
            return result
        if statement.startswith("INSERT INTO iki_run_effect") and "guards" not in work:
            assert _sample("iki_entity") == 4
            work["guards"] = 0
        if "guards" in work and statement.startswith("SELECT") and 'FROM "iki_entity"' in statement:
            visits.append(_work(statement, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(explain):
        assert imports._advance(imported.pk)
    imported.refresh_from_db()
    assert imported.job.state == JobState.SUCCEEDED
    assert visits
    work["guards"] = sum(visits)
    assert EntityMaking.objects.filter(run=imported.run, origin__isnull=False).count() == count
    assert work.keys() == {"entry HRID", "source", "fills", "guards"}
    # Count intermediate nodes too. A pairwise join needs millions of
    # visits here, even if the planner keeps the inner scan in memory.
    assert max(work.values()) < count * 24, work
    assert len(seen) == len(set(seen)) == count
    assert sum(visits) < 10 * count, visits


@pytest.mark.django_db
def test_checks_cover_inline_and_file_creations_once_and_leave_reuse_alone(
    world: World, s3: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_api_entities import api_as, create
    from test_bulk_imports import KINASES, finished

    from iki_server.entities import holds
    from iki_server.runs.models import ActionRun, EffectKind

    name = "acme/protein.Protein"
    create(api_as(world, "editor"), world.project, {"sequence": KINASES[2]}, name)
    run, _ = started(
        world,
        lambda file: lines(
            protein(KINASES[0], "Inline again", file),
            protein(KINASES[1], "New", file),
            protein(KINASES[1], "New again", file),
            protein(KINASES[2], "Reused", file),
        ),
        creates=[{"type": name, "values": {"sequence": KINASES[0]}}],
    )
    seen: list[str] = []
    original = holds.hold_imported

    def check(action: ActionRun, batches: Any) -> int:
        chunks = list(batches)
        for kind, records in chunks:
            assert kind == name
            seen.extend(str(e.pk) for e in records)
        return original(action, chunks)

    monkeypatch.setattr(holds, "checks_imported", lambda kind: kind == name)
    monkeypatch.setattr(holds, "hold_imported", check)
    assert finished(world, run)["status"] == "succeeded"
    effects = ActionRun.objects.get(pk=run["id"]).effects
    assert effects.filter(kind=EffectKind.REUSED).count() == 1
    assert len(seen) == 2
    assert set(seen) == {str(e.entity_id) for e in effects.filter(kind=EffectKind.CREATED)}


@pytest.mark.django_db(transaction=True)
def test_history_membership_after_inserting_notebooks(lab: World, s3: Any) -> None:
    from test_bundle_notebooks import entry
    from test_imported_notebooks import uploaded
    from test_notebook_entries import prose

    from iki_plugin_iki__core.models import NotebookEntry_History

    for i in range(4):
        entry(lab, [prose(f"Earlier {i}")])
    count = 500
    run = uploaded(lab, "person", extra=count - 2)
    table = NotebookEntry_History._meta.db_table
    work: list[int] = []

    def explain(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if (
            table in str(sql)
            and "iki_import_resolved" in str(sql)
            and str(sql).startswith("SELECT")
        ):
            assert _sample(table) == 4
            work.append(_work(str(sql), params))
        return execute(sql, params, many, context)

    imp = RunImport.objects.get(run=run)
    with connection.execute_wrapper(explain):
        assert imports._advance(imp.pk)
    imp.refresh_from_db()
    assert imp.job.state == JobState.SUCCEEDED
    assert work and sum(work) < 20 * count, work


@pytest.mark.django_db(transaction=True)
def test_publishing_and_checking_a_late_notebook_batch_reads_only_its_keys(
    lab: World, s3: Any
) -> None:
    from test_bundle_notebooks import entry
    from test_imported_notebooks import uploaded
    from test_notebook_entries import prose

    for i in range(4):
        entry(lab, [prose(f"Earlier {i}")])
    # The first line and every extra line have a body. The second line is title only.
    points = (480, 2048)
    run = uploaded(lab, "person", extra=points[-1] - 1)
    imported = RunImport.objects.get(run=run)
    written = 0
    work: dict[tuple[int, str], int] = {}

    def explain(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        nonlocal written
        statement = str(sql).strip()
        if statement.startswith("INSERT INTO iki_notebook_search_document"):
            # Count the keys PostgreSQL receives, even when the array is bound as text.
            with connection.cursor() as cursor:
                cursor.execute("SELECT cardinality(%s::uuid[])", [params[1]])
                (size,) = cursor.fetchone()
            written += size
            if written in points:
                assert size == 32
                assert _sample("iki_notebook_search_document") == 4
                assert _sample("iki_notebook_edit") == 4
                # Roll the plan's writes back so the actual statement returns its keys.
                with transaction.atomic():
                    work[written, "check"] = _work(statement, params)
                    transaction.set_rollback(True)
        elif written in points and statement.startswith("INSERT INTO iki_notebook_search_passage"):
            # EXPLAIN ANALYZE itself publishes the passages.
            result = execute(_EXPLAIN + statement, params, many, context)
            work[written, "publish"] = _measured(context["cursor"])
            return result
        elif "iki_notebook_search_document" in statement and statement.startswith("SELECT"):
            pytest.fail("Checkpoint checks must use the keys returned by the document write.")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(explain):
        assert imports._advance(imported.pk)
    imported.refresh_from_db()
    assert imported.job.state == JobState.SUCCEEDED
    assert work.keys() == {(at, step) for at in points for step in ("publish", "check")}
    # Include the intermediate rows discarded by a join, even if its input was cached.
    assert max(work.values()) < 20 * 32, work


@pytest.mark.django_db(transaction=True)
def test_verification_reads_its_batch_with_stale_document_statistics(lab: World) -> None:
    from test_bundle_notebooks import entry
    from test_notebook_entries import prose

    from iki_server.entities import notebook_search, notebooks

    earlier = [entry(lab, [prose(f"Earlier {i}")]).pk for i in range(4)]
    visits: list[int] = []

    def explain(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        statement = str(sql).strip()
        if statement.startswith("SELECT") and "iki_notebook_search_document" in statement:
            visits.append(_work(statement, params))
        return execute(sql, params, many, context)

    with transaction.atomic(), connection.cursor() as cursor:
        # Extra documents have no numbered edits. Verify must identify each of them.
        cursor.execute(
            """
            WITH entries AS (
                INSERT INTO iki_entity (id, type, hrid, owner_project_id, revision)
                SELECT gen_random_uuid(), %s, 'NTE-' || (800000 + n), %s, 1
                FROM generate_series(1, 55565) n RETURNING id
            )
            INSERT INTO iki_notebook_search_document (entity_id, sequence, revision, version)
            SELECT id, 1, 1, %s FROM entries
            """,
            [notebooks.ENTRY, lab.project.pk, notebook_search.VERSION],
        )
        assert _sample("iki_notebook_search_document") == 4
        cursor.execute(
            "SELECT entity_id FROM iki_notebook_search_document WHERE NOT entity_id = ANY(%s) "
            "LIMIT 200",
            [earlier],
        )
        ids = [row[0] for row in cursor]
        assert len(ids) == 200
        with connection.execute_wrapper(explain):
            assert notebook_search.differences(ids) == set(ids)
        assert visits and sum(visits) < 10 * len(ids), visits
        transaction.set_rollback(True)


@pytest.mark.django_db(transaction=True)
def test_app_lookup_after_bundle_inserts(
    world: World, s3: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_run_imports import stored

    from iki_server.bundles import applying
    from iki_server.bundles.models import BundleImport, EntityPlan, ImportEntity
    from iki_server.entities import services
    from iki_server.entities.dashboards import APP
    from iki_server.files.models import Upload
    from iki_spec.bundles import reading

    user = world.users["editor"]
    upload = Upload.objects.get(file_id=stored(world))
    made = BundleImport.objects.create(
        project=world.project,
        requested_by=user,
        applied_by=user,
        upload=upload,
        size=0,
        sha256=upload.sha256,
        via="web",
    )
    writer = applying._Writer(made, reading.Bundle(tmp_path, "", 0, {}, None), tmp_path)
    count = 2000
    rows = [
        Entity(type=APP, hrid=f"APP-{i:07d}", owner_project=world.project) for i in range(count)
    ]
    _four_records(world)
    planned = [
        ImportEntity(
            bundle_import=made,
            entity_id=e.pk,
            hrid=e.hrid,
            hrid_here="",
            type=e.type,
            action=EntityPlan.NEW,
            revisions=1,
        )
        for e in rows
    ]
    ImportEntity.objects.bulk_create(planned)

    def values(apps: list[Entity]) -> dict[Any, Any]:
        assert len(apps) == count
        return {a.pk: {} for a in apps}

    monkeypatch.setattr(services, "current_values_of", values)
    visits: list[int] = []

    def explain(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if 'FROM "iki_entity"' in str(sql) and str(sql).startswith("SELECT"):
            visits.append(_work(str(sql), params))
        return execute(sql, params, many, context)

    with transaction.atomic():
        Entity.objects.bulk_create(rows)
        assert _sample("iki_entity") == 4
        with connection.execute_wrapper(explain):
            writer._rename_in_apps()
        assert visits and sum(visits) < 20 * count, visits


@pytest.mark.django_db(transaction=True)
def test_first_import_refreshes_statistics_before_the_next_id_search(
    world: World, s3: Any, subtests: pytest.Subtests
) -> None:
    from iki_server.audit.models import AuditEvent
    from iki_server.entities import access, search

    count = 20_000
    _four_records(world)
    run, _ = started(
        world,
        lambda file: lines(*(protein(sequence(i), f"Protein {i}", file) for i in range(count))),
    )
    imported = RunImport.objects.get(run_id=run["id"])
    sampled = False

    def sample(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        nonlocal sampled
        if not sampled and str(sql).startswith("INSERT INTO iki_run_effect"):
            assert _sample("iki_entity") == 4
            _sample("iki_entity_project")
            sampled = True
        return execute(sql, params, many, context)

    with connection.execute_wrapper(sample):
        while imports._advance(imported.pk) is False:
            pass
    assert sampled
    assert imported.job.state == JobState.SUCCEEDED
    event = AuditEvent.objects.get(action="import.statistics", target_id=run["id"])
    assert event.data["analyzed"] >= 2 and event.data["failed"] == 0
    assert event.data["elapsed_ms"] >= 0
    with connection.cursor() as cursor:
        cursor.execute("SELECT reltuples FROM pg_class WHERE oid = 'iki_entity'::regclass")
        assert cursor.fetchone()[0] >= count
    reader = world.users["viewer"]
    with access.projects_read_now(reader), search.time_limit(ms=1000):
        for typed in (True, False):
            for descending in (False, True):
                with subtests.test(typed=typed, descending=descending):
                    request = search.Search(
                        q="PRT-0",
                        sort="hrid",
                        descending=descending,
                        type="acme/protein.Protein" if typed else None,
                        project=world.project.pk if typed else None,
                    )
                    page, more = search.result_page(reader, request, None, 100)
                    assert more and len(page) == 100
                    ids = [row.hrid for row in page]
                    assert ids == sorted(set(ids), reverse=descending)


@pytest.mark.django_db(transaction=True)
def test_only_a_committed_bulk_load_asks_for_statistics_and_a_failure_leaves_it_committed(
    world: World,
) -> None:
    from test_workers import queued

    from iki_server.audit.models import AuditEvent
    from iki_server.core import import_statistics
    from iki_server.runs.models import ActionRun

    run = ActionRun.objects.get(pk=queued(world)["id"])
    events = AuditEvent.objects.filter(action="import.statistics", target_id=str(run.pk))
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE public.import_threshold (n int)")
        try:
            cursor.execute("INSERT INTO public.import_threshold SELECT generate_series(1,100)")
            cursor.execute("ANALYZE public.import_threshold")
            with transaction.atomic():
                before = import_statistics.before_write()
                cursor.execute("INSERT INTO public.import_threshold SELECT generate_series(1,60)")
                import_statistics.after_commit([run], before)
            assert not events.exists()
            with transaction.atomic():
                before = import_statistics.before_write()
                cursor.execute("INSERT INTO public.import_threshold SELECT generate_series(1,61)")
                import_statistics.after_commit([run], before)
                transaction.set_rollback(True)
            assert not events.exists()
            with transaction.atomic():
                before = import_statistics.before_write()
                cursor.execute("INSERT INTO public.import_threshold SELECT generate_series(1,61)")
                cursor.execute("CREATE TABLE public.import_remaining (n int)")
                cursor.execute("INSERT INTO public.import_remaining SELECT generate_series(1,61)")
                import_statistics.after_commit([run], before)
                assert not events.exists()
                # One relation goes away before maintenance. The next still gets analyzed.
                cursor.execute("DROP TABLE public.import_threshold")
            assert events.get().data["failed"] == events.get().data["analyzed"] == 1
            cursor.execute("SELECT count(*) FROM public.import_remaining")
            assert cursor.fetchone()[0] == 61
        finally:
            cursor.execute("DROP TABLE IF EXISTS public.import_remaining, public.import_threshold")


@pytest.mark.django_db(transaction=True)
def test_two_committed_links_during_a_first_import(world: World, subtests: pytest.Subtests) -> None:
    from dataclasses import replace

    from test_scale_grid import _nodes
    from test_scale_notebook_search import ENTRY, entry_id

    from iki_server.entities import access, search

    def load(lo: int, hi: int) -> None:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                WITH records AS (
                    INSERT INTO iki_entity (id, type, hrid, owner_project_id, revision)
                    SELECT {ENTRY}, 'acme/protein.Protein', 'PRT-' || lpad(n::text, 7, '0'), %s, 1
                    FROM generate_series(%s::bigint, %s::bigint) n RETURNING id
                )
                INSERT INTO iki_entity_project (id, entity_id, project_id)
                SELECT gen_random_uuid(), id, %s FROM records
                """,  # noqa: S608 - fixed UUID expression
                [world.project.pk, lo, hi, world.project.pk],
            )

    work: list[int] = []

    def capture(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if "iki_entity_project" in str(sql) and str(sql).startswith("SELECT"):
            execute(_EXPLAIN + sql, params, many, context)
            plan = _plan(context["cursor"])
            work.append(_visits(plan))
            if "WITH first_keys" in sql:
                # One pass can still fill a hash table with the whole project.
                # This project has one link per key. Only the window may pass.
                for node in _nodes(plan):
                    if node.get("Relation Name") == "iki_entity_project":
                        assert node["Actual Rows"] <= search._NAME_WINDOW, node
        return execute(sql, params, many, context)

    user = world.users["viewer"]
    query = search.Search(type="acme/protein.Protein", project=world.project.pk, sort="hrid")

    def measure(size: int, *, fresh: bool) -> None:
        ids = tuple(entry_id(i) for i in range(size - 199, size + 1))
        with access.projects_read_now(user), search.time_limit():
            with subtests.test(lookup="200 keys", size=size, fresh=fresh):
                found = search._queryset(user, query, by_key=ids).values_list("pk", flat=True)
                assert set(found) == set(ids)
                visits = _work(*found.query.sql_with_params())
                # Each input can be scanned once with stale estimates. Fresh
                # estimates should only need indexed probes for the supplied keys.
                assert visits < (0 if fresh else 2 * size) + 20 * len(ids), visits
            with subtests.test(lookup="page", size=size, fresh=fresh):
                work.clear()
                with connection.execute_wrapper(capture):
                    page, more = search.result_page(user, replace(query, q="PRT-0"), None, 100)
                assert more and [record.pk for record in page] == [
                    entry_id(i) for i in range(1, 101)
                ]
                # Include the link probe, window and all rejected pairs.
                assert work and sum(work) < 20 * size, work

    load(1, 2)
    with transaction.atomic():
        start = 3
        for size in (10_002, 60_002):
            load(start, size)
            start = size + 1
            assert _sample("iki_entity") < 10  # Also includes the registry entries.
            assert _sample("iki_entity_project") == 2
            measure(size, fresh=False)
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE iki_entity, iki_entity_project")
        measure(size, fresh=True)


@pytest.mark.django_db(transaction=True)
def test_notebook_page_reads_only_its_children_and_links_during_and_after_a_load(
    lab: World, subtests: pytest.Subtests
) -> None:
    from uuid import UUID

    from test_notebook_entries import make
    from test_scale_grid import _nodes
    from test_scale_notebook_search import ENTRY, _copy, entry_id

    from iki_server.entities import access, evidence, notebook_search, notebooks, search

    user = lab.users["viewer"]
    parent = UUID(make(lab, title="Parent")["id"])
    child = UUID(make(lab, title="Child", part_of=str(parent))["id"])
    tables = ("iki_entity", "iki_entity_project", "iki__core_notebookentry")
    size = 10_000
    page = {entry_id(i) for i in range(size - 49, size + 1)}
    records = {entry_id(i) for i in range(size - 199, size + 1)}
    plans: list[dict[str, Any]] = []

    def capture(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        execute(_EXPLAIN + sql, params, many, context)
        plans.append(_plan(context["cursor"]))
        return execute(sql, params, many, context)

    with transaction.atomic(), connection.cursor() as cursor:
        _copy(
            "iki_entity",
            "id",
            parent,
            {"id": ENTRY, "hrid": "'NBX-' || lpad(n::text, 7, '0')"},
            1,
            size,
        )
        for table in tables[1:]:
            _copy(table, "entity_id", parent, {"entity_id": ENTRY}, 1, size)
        assert _sample("iki_entity") < 10
        assert _sample("iki_entity_project") == 2
        assert _sample("iki__core_notebookentry") == 2
        for state in ("during", "after"):
            if state == "after":
                for table in tables:
                    cursor.execute("ANALYZE " + connection.ops.quote_name(table))
            with access.projects_read_now(user), search.time_limit():
                plans.clear()
                with connection.execute_wrapper(capture):
                    assert [c.pk for c in notebooks.children(page | {parent})] == [child]
                    assert evidence._readable(user, records) == records
                    for project in (None, lab.project.pk):
                        entries = notebook_search._entries(user, project, page)
                        assert {pk for pk, _ in entries.values_list("pk", "hrid")} == page
                assert len(plans) == 4
                for name, root in zip(
                    ("children", "evidence", "excerpts", "project"), plans, strict=True
                ):
                    with subtests.test(state=state, lookup=name):
                        if name == "children":
                            assert any(
                                "part_of_id" in n.get("Index Cond", "") for n in _nodes(root)
                            )
                            assert _visits(root) < 20 * len(page)
                            continue
                        keys = records if name == "evidence" else page
                        # With two committed links one scan per input can be cheaper.
                        # Include all rows discarded before the key and permission checks.
                        allowance = 0 if state == "after" else 2 * size
                        assert _visits(root) < allowance + 20 * len(keys)
                        for node in _nodes(root):
                            if node.get("Relation Name") == "iki_entity_project":
                                assert node["Actual Rows"] <= len(keys)


@pytest.mark.django_db(transaction=True)
def test_one_notebook_order_write_per_bulk_statement(lab: World) -> None:
    from uuid import UUID

    from notebook_order import assert_notebook_order
    from test_notebook_entries import make, section
    from test_scale_notebook_search import ENTRY, _copy

    def blocks() -> int:
        # Include the trigger's own SQL and its index accesses, which aren't
        # children of the insert in EXPLAIN. Flush at a transaction boundary.
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_stat_force_next_flush()")
            cursor.execute("""
                SELECT sum(heap_blks_hit + heap_blks_read + idx_blks_hit + idx_blks_read)
                FROM pg_statio_user_tables
                WHERE relname IN ('iki_entity', 'iki__core_notebookentry',
                                  'iki_notebook_edit', 'iki_notebook_last_edit')
            """)
            return int(cursor.fetchone()[0])

    calls: dict[str, int] = {}

    def explain(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if not sql.startswith(("INSERT INTO", "UPDATE ")):
            return execute(sql, params, many, context)
        result = execute(_EXPLAIN + sql, params, many, context)
        (plan,) = context["cursor"].fetchone()
        if isinstance(plan, str):
            plan = json.loads(plan)
        for trigger in plan[0]["Triggers"]:
            name = trigger["Trigger Name"]
            if name.startswith("iki_order_"):
                calls[name] = trigger["Calls"]
        return result

    template = UUID(make(lab, title="Batch", body=[section()])["id"])

    def records(lo: int, hi: int) -> None:
        _copy(
            "iki_entity",
            "id",
            template,
            {"id": ENTRY, "hrid": "'NBX-' || lpad(n::text, 7, '0')"},
            lo,
            hi,
        )

    def save(lo: int, hi: int) -> None:
        for table in ("iki__core_notebookentry", "iki_notebook_edit"):
            _copy(table, "entity_id", template, {"entity_id": ENTRY}, lo, hi)

    # Let a prepared plan see a tiny table for its first several executions.
    # Then publish thousands of rows before statistics can catch up.
    for table in ("iki_entity", "iki__core_notebookentry", "iki_notebook_edit"):
        _sample(table)
    with transaction.atomic():
        records(1, 10)
        save(1, 10)
    count = 5_000
    before = blocks()
    with transaction.atomic(), connection.execute_wrapper(explain):
        records(11, count + 10)
        save(11, count + 10)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE iki_entity SET updated_at = now() WHERE hrid LIKE 'NBX-%'")
        # Measure through the last order write. Deferred foreign-key checks
        # run separately at commit and have plans of their own.
        assert_notebook_order()
        transaction.set_rollback(True)
    touched = blocks() - before
    assert calls == {"iki_order_entry": 1, "iki_order_edit": 1, "iki_order_record": 1}
    assert 0 < touched <= 200 * count, touched


@pytest.mark.django_db
def test_project_notebook_seeks_inside_a_tie(lab: World) -> None:
    from uuid import UUID

    from test_notebook_entries import make
    from test_scale_grid import _nodes
    from test_scale_notebook_search import ENTRY, _copy, entry_id

    from iki_server.api.notebooks import NotebookEntryFilters, _entries_in, _recent_keys
    from iki_server.api.pagination import page_by

    template = UUID(make(lab, title="Day one")["id"])
    _copy(
        "iki_entity",
        "id",
        template,
        {"id": ENTRY, "hrid": "'NBX-' || lpad(n::text, 7, '0')"},
        1,
        10_000,
    )
    _copy("iki__core_notebookentry", "entity_id", template, {"entity_id": ENTRY}, 1, 10_000)
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE iki_notebook_last_edit")
        cursor.execute("ANALYZE iki_entity")
    filters = NotebookEntryFilters(limit=1, cursor=None, q="", archived=False, entry_kind=None)
    entries = _entries_in(lab.project, filters)
    # A cursor issued by the list's ordinary (timestamp, UUID) pagination.
    previous = page_by(
        entries.filter(pk__in=[entry_id(5000), entry_id(4999)]), filters, by=("-edited_at", "-pk")
    )
    filters.cursor = previous["next_cursor"]
    plans: list[dict[str, Any]] = []

    def capture(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        execute(_EXPLAIN + sql, params, many, context)
        plans.append(_plan(context["cursor"]))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(capture):
        keys = _recent_keys(lab.project.pk, False, entries, filters, 51)
    assert keys == [entry_id(n) for n in range(4999, 4948, -1)]
    (plan,) = plans
    assert any("uuid_send" in node.get("Index Cond", "") for node in _nodes(plan))
    assert _visits(plan) <= 5 * len(keys)


@pytest.mark.django_db(transaction=True)
def test_word_page_seeks_only_edits_newer_than_the_document(
    lab: World, monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests
) -> None:
    from uuid import UUID

    from api_client import Api
    from test_notebook_entries import make, prose
    from test_scale_grid import _nodes
    from test_scale_notebook_search import ENTRY, _copy, _page_statement

    from iki_server.entities import notebooks, search

    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    entry = UUID(make(lab, title="Solubility", body=[prose("buffer exchange")])["id"])
    viewer = Api(lab.browser("viewer"))
    with transaction.atomic(), connection.cursor() as cursor:
        _copy(
            "iki_entity",
            "id",
            entry,
            {"id": ENTRY, "hrid": "'NBX-' || lpad(n::text, 7, '0')"},
            1,
            10_000,
        )
        _copy("iki_notebook_edit", "entity_id", entry, {"entity_id": ENTRY}, 1, 10_000)
        assert _sample("iki_notebook_edit") == 1
        for fresh in (False, True):
            if fresh:
                cursor.execute("ANALYZE iki_notebook_edit")
            with subtests.test(fresh=fresh), search.time_limit():
                sql = _page_statement(viewer, {"type": notebooks.ENTRY, "q": "buffer exchange"})
                cursor.execute(_EXPLAIN + sql)
                plan = _plan(cursor)
                probes = [
                    n
                    for n in _nodes(plan)
                    if n.get("Relation Name") == "iki_notebook_edit" and n["Actual Loops"]
                ]
                assert probes, plan
                for probe in probes:
                    assert any(
                        "entity_id" in n.get("Index Cond", "") and "sequence" in n["Index Cond"]
                        for n in _nodes(probe)
                    ), probe
                    assert _visits(probe) < 10
        transaction.set_rollback(True)

"""The real grid and word search while the first large publication is still invisible."""

from __future__ import annotations

import os
import re
import statistics
import time
from contextlib import closing
from typing import Any
from unittest.mock import patch

import pytest
from api_client import Api
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from org_world import World, build_world
from test_scale_grid import TYPE, _copies, _insert_copies, _nodes, _sql, entity_id, fill

from iki_server.entities import access, search, services
from iki_server.entities.models import Entity
from iki_server.signatures import services as signatures


def _indexes() -> dict[str, str]:
    # Read the leading column from the actual indexes. A later column in an
    # Index Cond can still mean walking the entire index for each lookup.
    return dict(
        _sql("""
        SELECT i.relname, CASE WHEN am.amname='btree' THEN pg_get_indexdef(i.oid,1,true)
                              ELSE '' END
        FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
        JOIN pg_am am ON am.oid=i.relam
        WHERE x.indrelid IN ('iki_entity'::regclass,'iki__core_sequence'::regclass)
    """)
    )


def _shared(node: dict[str, Any]) -> int:
    return int(node.get("Shared Hit Blocks", 0) + node.get("Shared Read Blocks", 0))


def _near_empty(cursor: Any) -> None:
    for _ in range(30):
        cursor.execute("ANALYZE iki_entity")
        cursor.execute("SELECT reltuples FROM pg_class WHERE oid='iki_entity'::regclass")
        if cursor.fetchone()[0] == 0:
            return
    pytest.fail("Could not reproduce the near-empty estimate")


def _primary_probes(plan: dict[str, Any], keys: int) -> None:
    """One primary-key probe at most per ID, including on a bitmap path."""
    searches = 0
    for node in _nodes(plan):
        if node.get("Relation Name") != "iki_entity" or not node["Actual Loops"]:
            continue
        if node["Node Type"] == "Bitmap Heap Scan":
            scans = [n for n in node["Plans"] if n["Node Type"] == "Bitmap Index Scan"]
            (scan,) = scans
        else:
            scan = node
        if "entry_id =" in scan.get("Index Cond", ""):
            continue  # Holder lookup on entry_id, never a lookup by ID.
        assert scan.get("Index Name") == "iki_entity_pkey", scan
        assert "id = ANY" in scan["Index Cond"], scan
        blocks = _shared(node) - sum(
            _shared(p)
            for p in node.get("Plans", [])
            if p.get("Parent Relationship") in {"SubPlan", "InitPlan"}
        )
        assert blocks <= 8 * keys, (keys, blocks)
        searches += max(scan["Actual Loops"], scan.get("Index Searches", 0))
    assert searches <= keys and bool(searches) == bool(keys), (searches, keys)


def _check_keys(world: World, size: int) -> None:
    from test_scale_grid import ENTRY_ID

    from iki_server.api import entities as entity_api

    ids = [entity_id(i) for i in range(1, size + 1)]
    entries = [row[0] for row in _sql(f"SELECT {ENTRY_ID} FROM generate_series(1, %s) n", [size])]  # noqa: S608
    for missing in (False, True):
        if missing:
            ids[0] = entries[0] = entity_id(0)
        rows = Entity.objects.filter(access.by_ids(ids)).order_by()
        refs = Entity.objects.filter(access.by_ids(entries)).annotate(
            registry_ref=entity_api._registry_ref()
        )
        viewer = world.users["viewer"]
        with access.projects_read_now(viewer):
            visible = access.visible_of(viewer, Entity, by_key=ids).order_by()
        # Only the template has links. The copies must all fail visibility.
        for found in (rows, refs, visible):
            sql, params = found.query.sql_with_params()
            ((data,),) = _sql(
                "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + sql, list(params)
            )
            plan = data[0]["Plan"]
            assert plan["Actual Rows"] == (0 if found is visible else size - int(missing))
            _primary_probes(plan, size)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("rows", "deferred"),
    [(5_000, False), (5_000, True), pytest.param(100_000, False, marks=pytest.mark.scale)],
)
def test_foreign_keys_seek_after_the_first_publication(rows: int, deferred: bool) -> None:
    """Check one project link per record on the session that published the records."""
    from test_scale_grid import HRID, ID, LINK_ID

    project = build_world().project.pk

    def publish(start: int, end: int) -> None:
        _sql(
            f"""
            INSERT INTO iki_entity (id, type, hrid, owner_project_id, revision)
            SELECT {ID}, %s, {HRID}, %s, 1 FROM generate_series(%s::bigint, %s::bigint) n
            """,  # noqa: S608 - the grid fixture's ID expressions
            [TYPE, project, start, end],
        )

    def checks() -> tuple[int, int]:
        ((scanned, probes),) = _sql("""
            SELECT seq_tup_read, idx_scan FROM pg_stat_xact_user_tables
            WHERE relid = 'iki_entity'::regclass
        """)
        return scanned, probes

    def link(start: int, end: int) -> None:
        # Generate the keys independently. Only the foreign key reads the parent.
        _sql(
            f"""
            INSERT INTO iki_entity_project (id, entity_id, project_id)
            SELECT {LINK_ID}, {ID}, %s FROM generate_series(%s::bigint, %s::bigint) n
            """,  # noqa: S608 - the grid fixture's ID expressions
            [project, start, end],
        )

    with transaction.atomic():
        # File imports check constraints at the end of each statement. Keep the
        # load uncommitted so autoanalyze cannot see it between these statements.
        _sql("SET CONSTRAINTS ALL IMMEDIATE")
        publish(1, 15)
        _sql("ANALYZE iki_entity")
        link(1, 15)  # Enough checks for PostgreSQL to choose a reusable plan.
        if deferred:
            # Bundles also write in small batches and check at commit.
            _sql("SET CONSTRAINTS ALL DEFERRED")
            for start in range(16, 16 + rows, 100):
                publish(start, start + 99)
        else:
            publish(16, 15 + rows)
        scanned_before, probes_before = checks()
        link(16, 15 + rows)
        if deferred:
            _sql("SET CONSTRAINTS ALL IMMEDIATE")
        scanned, probes = checks()
        if rows == 100_000:
            print(  # noqa: T201 - Scale reports the work along with its bounds
                f"{rows:,} project links: {scanned - scanned_before:,} sequential row visits, "
                f"{probes - probes_before:,} index scans"
            )
        assert scanned - scanned_before <= rows
        assert probes - probes_before >= rows
        transaction.set_rollback(True)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("fresh", [False, True], ids=["near-empty", "fresh"])
@pytest.mark.parametrize("rows", [10_000, pytest.param(100_000, marks=pytest.mark.scale)])
def test_signature_checks_during_the_first_import(rows: int, fresh: bool) -> None:
    from test_bundle_entry_history import signed
    from test_scale_grid import ID
    from test_scale_notebook_search import _copy

    world = build_world()
    with transaction.atomic():
        made = services.create(
            world.users["admin"], TYPE, world.project, {"sequence": "MLEICLKLVG", "name": "Control"}
        )
        record = Entity.objects.get(pk=made.entity.pk)
        _insert_copies([row for row in _copies(record) if row[0] == "iki_entity"], 1, rows)
        if fresh:
            _sql("ANALYZE iki_entity")
        else:
            # A small sample lets the other session miss the few committed rows
            # even here. The planner prices every Entity index as one page.
            with closing(connection.copy()) as other, other.cursor() as cursor:
                cursor.execute("SET default_statistics_target=1")
                _near_empty(cursor)

        for size in (2, 10_121, 50_000):
            if size <= rows:
                _check_keys(world, size)

        from iki_server.api import entities as entity_api

        with CaptureQueriesContext(connection) as calls:
            refs = entity_api._entries_of(world.users["viewer"], [record])
        (fetch,) = calls.captured_queries
        assert refs[record.entry_id]["registry"] == {
            "id": str(world.project.registry_id),
            "name": world.project.registry.name,
            "slug": world.project.registry.slug,
        }
        ((explain,),) = _sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + fetch["sql"])
        _primary_probes(explain[0]["Plan"], 1)

        def check(given: bool) -> None:
            with CaptureQueriesContext(connection) as ran:
                pending = signatures.pending_targets([record])
            assert pending == ({record.pk, record.entry_id} if given else set())
            (statement,) = ran.captured_queries
            ((result,),) = _sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement["sql"])
            plan = result[0]["Plan"]
            _primary_probes(plan, 2 if given else 0)
            assert _shared(plan) < 64, plan

        check(False)
        signature = signed(record, world.users["admin"])
        check(True)
        _copy("iki_signature", "id", signature.pk, {"entity_id": ID}, 1, rows)
        _sql("ANALYZE iki_signature")
        check(True)
        # The publication is still open. Discard the synthetic rows without
        # running deferred foreign-key checks on the forced zero estimate.
        transaction.set_rollback(True)


@pytest.mark.django_db(transaction=True)
def test_scoped_page_with_four_estimated_links() -> None:
    """The page has the same keys when ANALYZE sees links but misses Entity."""
    world = build_world()
    made = services.create(
        world.users["admin"], TYPE, world.project, {"sequence": "MLEICLKLVG", "name": "Control"}
    )
    copies = _copies(Entity.objects.get(pk=made.entity.pk))
    _insert_copies(copies, 1, 3)
    viewer = Api(world.browser("viewer"))
    grid = {"type": TYPE, "project": str(world.project.pk), "sort": ["hrid"]}
    with CaptureQueriesContext(connection) as calls:
        response = viewer.post("/entities/search", grid)
    assert response.status_code == 200
    assert len(response.json()["items"]) == 4
    (page,) = [call["sql"] for call in calls if "WITH authorized" in call["sql"]]
    with transaction.atomic():
        # Replay the real page from the reader's connection. Only the physical
        # sizes change. The writer's copies remain invisible to this reader.
        tables = {"iki_entity", "iki_entity_project"}
        _insert_copies([c for c in copies if c[0] in tables], 4, 10_003)
        with closing(connection.copy()) as reader, reader.cursor() as cursor:
            cursor.execute("ANALYZE iki_entity_project")
            cursor.execute(
                "SELECT reltuples FROM pg_class WHERE oid='iki_entity_project'::regclass"
            )
            assert cursor.fetchone() == (4,)
            cursor.execute("SET default_statistics_target=1")
            _near_empty(cursor)
            cursor.execute("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + page)
            plan = cursor.fetchone()[0][0]["Plan"]
            assert plan["Actual Rows"] == 4
            _primary_probes(plan, 4)
        transaction.set_rollback(True)


def _check(
    plan: dict[str, Any],
    indexes: dict[str, str],
    *,
    keys: int = 1,
    partial: bool = False,
    batches: int = 1,
) -> None:
    """Allow one linear pass per bound array under a near-empty estimate. Repeated
    probes must seek on a leading key and cost only a few blocks per key."""
    passes = 0

    def visit(node: dict[str, Any], table: str = "") -> None:
        nonlocal passes
        if not node["Actual Loops"]:
            return
        # A bitmap index scan inherits its heap's relation.
        table = node.get("Relation Name", table)
        children = node.get("Plans", [])
        for child in children:
            visit(child, table)
        if table not in {"iki_entity", "iki__core_sequence"}:
            return
        assert node.get("Rows Removed by Index Recheck", 0) <= 1, node
        if node["Node Type"] not in {
            "Index Scan",
            "Index Only Scan",
            "Bitmap Index Scan",
            "Seq Scan",
        }:
            return
        index = node.get("Index Name")
        leading = indexes[index] if index else ""
        assert not index or leading, node  # no trigram point lookups
        cond = node.get("Index Cond", "")
        if table == "iki_entity" and re.search(r"\bid = ANY", cond):
            assert index == "iki_entity_pkey", node
        searches = max(node["Actual Loops"], node.get("Index Searches", 0))
        if leading and re.search(rf"\b{re.escape(leading)} = ", cond):
            # PG18 can report a search for each element of ANY. Exclude
            # subplans such as the separate project membership check.
            blocks = _shared(node) - sum(_shared(child) for child in children)
            assert searches <= keys and blocks <= 8 * keys, (keys, blocks, node)
        else:
            assert not (partial and cond), node
            assert searches <= batches, node
            if table == "iki_entity":
                passes += searches

    visit(plan)
    assert passes <= batches, plan


@pytest.mark.parametrize(
    "index,loops,probes",
    [
        ("iki_entity_hrid_id", 1, 1),
        ("iki_entity_hrid_id", 2, 2),
        ("iki_entity_pkey", 1, 3),
        ("iki_entity_hrid_idx", 1, 1),
        ("name_trgm", 1, 1),
    ],
)
def test_reject_unbounded_point_lookup(index: str, loops: int, probes: int) -> None:
    with pytest.raises(AssertionError):
        _check(
            {
                "Node Type": "Bitmap Heap Scan",
                "Actual Loops": 1,
                "Relation Name": "iki_entity",
                "Plans": [
                    {
                        "Node Type": "Bitmap Index Scan",
                        "Index Name": index,
                        "Actual Loops": loops,
                        "Index Searches": probes,
                        "Index Cond": "(id = ANY (batch.ids))",
                    }
                ],
            },
            {
                "iki_entity_hrid_id": "hrid",
                "iki_entity_pkey": "id",
                "iki_entity_hrid_idx": "",
                "name_trgm": "",
            },
        )


def test_allow_a_bounded_primary_key_probe_per_key() -> None:
    node = {
        "Node Type": "Index Scan",
        "Relation Name": "iki_entity",
        "Index Name": "iki_entity_pkey",
        "Actual Loops": 2,
        "Index Searches": 200,
        "Index Cond": "(id = ANY (batch.ids))",
        "Shared Hit Blocks": 800,
    }
    _check(node, {"iki_entity_pkey": "id"}, keys=200)
    with pytest.raises(AssertionError):
        _check(dict(node, **{"Shared Hit Blocks": 2000}), {"iki_entity_pkey": "id"}, keys=200)


def _blocks(statements: list[str], indexed: bool, *, partial: bool = False) -> int:
    blocks = 0
    indexes = _indexes()
    with search.time_limit(indexed_joins=indexed):
        for sql in statements:
            if not sql.lstrip().startswith(("SELECT", "WITH")) or "set_config(" in sql:
                continue
            ((result,),) = _sql("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + sql)
            plan = result[0]["Plan"]
            if not partial and "WITH authorized" in sql:
                # A sequential scan can move the bound ID list out of Index Cond.
                _primary_probes(plan, 1)
            _check(plan, indexes, keys=1001 if partial else 1, partial=partial)
            blocks += _shared(plan)
    assert blocks
    return blocks


def _measure(viewer: Api, payload: dict[str, Any], expected: str) -> tuple[float, int]:
    seconds = []
    blocks = []
    indexed = search.indexed_page_joins(payload["project"], payload.get("q"))
    for _ in range(3):
        with CaptureQueriesContext(connection) as ran:
            start = time.monotonic()
            answer = viewer.post("/entities/search", payload)
            seconds.append(time.monotonic() - start)
        assert answer.status_code == 200, answer.content[:300]
        data = answer.json()
        assert ([row["id"] for row in data["items"]], data["next_cursor"]) == ([expected], None)
        blocks.append(_blocks([call["sql"] for call in ran], indexed))
    print(payload, seconds, blocks, flush=True)  # noqa: T201 - Scale report
    assert max(seconds) < 15, seconds
    return statistics.median(seconds), int(statistics.median(blocks))


def _partial(viewer: Api, grid: dict[str, Any], collection: str, *, fresh: bool) -> None:
    """A thousand committed records still give selective point lookups.
    Check the embedded search on the same data before and during the import."""
    with CaptureQueriesContext(connection) as ran:
        response = viewer.post("/entities/search", grid | {"q": "aldolase"})
    assert response.status_code == 200
    expected = [item["id"] for item in response.json()["items"]]
    assert len(expected) == 3
    _blocks([call["sql"] for call in ran if " = ANY(" in call["sql"]], True, partial=True)
    # Exercise the wide plan even though only the committed links are visible.
    with patch.object(search, "_LINK_LIMIT", 0), CaptureQueriesContext(connection) as ran:
        found = viewer.post("/entities/search", {"collection": collection})
    assert found.status_code == 200
    assert [item["id"] for item in found.json()["items"]] == expected
    (sql,) = [call["sql"] for call in ran if "WITH title_keys" in call["sql"]]
    with search.time_limit():
        ((result,),) = _sql("EXPLAIN (ANALYZE,TIMING OFF,FORMAT JSON) " + sql)
    # A join back to the parent type rejected millions of pairs for three hits.
    rejected = sum(
        n.get("Rows Removed by Join Filter", 0) * n["Actual Loops"]
        for n in _nodes(result[0]["Plan"])
    )
    assert rejected < 10_000, (fresh, rejected)


def _two_batches(world: World, template: Entity) -> None:
    # The one committed record takes the small-scope path. Exercise the
    # shared continuation lookup with two batches against the same indexes.
    viewer = world.users["viewer"]
    size = search._HIT_BATCH
    ids = [template.pk, *(entity_id(i) for i in range(1, 2 * size))]
    with access.projects_read_now(viewer), search.time_limit():
        projects = access.resolved_projects(viewer)
        assert projects is not None
        scope = access.PageLinks(projects, None)
        rows = search._queryset(viewer, search.Search(type=TYPE), page_links=scope)
        lookup, params = search._batch_sql(rows, "pk", links=scope)
        ((result,),) = _sql(
            "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) SELECT hit.* "  # noqa: S608 - compiled lookup, values bound separately
            "FROM (VALUES (%s::uuid[]), (%s::uuid[])) batch(ids) "
            f"CROSS JOIN LATERAL ({lookup} OFFSET 0) hit",
            [ids[:size], ids[size:], *params],
        )
    plan = result[0]["Plan"]
    assert plan["Actual Rows"] == 1
    # The two batches must also probe by primary key at zero estimates.
    print(  # noqa: T201 - Scale report
        "Continuation probes",
        [
            (n["Index Name"], n.get("Index Searches"), n["Actual Loops"], _shared(n))
            for n in _nodes(plan)
            if "Index Name" in n and n["Actual Loops"]
        ],
        flush=True,
    )
    _check(plan, _indexes(), keys=len(ids), batches=2)


@pytest.mark.django_db(transaction=True)
@pytest.mark.scale
@pytest.mark.timing
@pytest.mark.parametrize("partial", [True, False], ids=["partial", "near-empty"])
def test_search_during_first_publication(partial: bool, subtests: pytest.Subtests) -> None:
    if version := os.environ.get("IKI_SCALE_POSTGRES"):
        assert _sql("SELECT current_setting('server_version_num')::int / 10000") == [
            (int(version),)
        ]
    world = build_world()
    made = services.create(
        world.users["admin"],
        TYPE,
        world.project,
        {"sequence": "MLEICLKLVG", "name": "control protein kinase"},
    )
    template = Entity.objects.get(pk=made.entity.pk)
    copies = _copies(template)
    tables = {table for table, *_ in copies}
    viewer = Api(world.browser("viewer"))
    grid = {"type": TYPE, "project": str(world.project.pk), "limit": 100, "sort": ["hrid"]}
    requests = [grid, grid | {"q": "protein"}]
    committed = 1_000 if partial else 0
    if partial:
        fill(template, committed)
        made_collection = Api(world.browser("admin")).post(
            "/collections",
            {
                "project": str(world.project.pk),
                "name": "Selected records",
                "search": {"type": TYPE, "q": "aldolase"},
                "keep": "search",
            },
        )
        assert made_collection.status_code == 201, made_collection.content[:300]
        ref = made_collection.json()["id"]
        _partial(viewer, grid, ref, fresh=True)
    else:
        for payload in requests:
            response = viewer.post("/entities/search", payload)
            assert response.status_code == 200
            assert [item["id"] for item in response.json()["items"]] == [str(template.pk)]
            assert response.json()["next_cursor"] is None
    for table in tables:
        _sql(f"ANALYZE {table}")
    assert connection.get_autocommit()
    with closing(connection.copy()) as publisher, publisher.cursor() as writer:
        publisher.set_autocommit(False)
        # Keep indexes live and use the same rows as the committed grid fixture.
        # Copy the templates once to avoid reading our own growing tables.
        writer.execute("SET LOCAL session_replication_role=replica")
        writer.execute("SET LOCAL gin_pending_list_limit='64MB'")
        for i, (table, _, key, source) in enumerate(copies):
            writer.execute(
                f'CREATE TEMP TABLE ref{i} AS SELECT * FROM {table} WHERE "{key}"=%s',  # noqa: S608 - fixture metadata
                [source],
            )
        small = []
        for lo in range(1, 10_000_001, 500_000):
            hi = lo + 499_999
            for i, (table, columns, _, _) in enumerate(copies):
                names = ", ".join(f'"{c}"' for c in columns)
                writer.execute(
                    f"INSERT INTO {table} ({names}) SELECT {', '.join(columns.values())} "  # noqa: S608
                    f"FROM ref{i} t, generate_series(%s::bigint,%s::bigint) n",
                    [lo + committed, hi + committed],
                )
                assert writer.rowcount == 500_000
            if hi not in (1_000_000, 10_000_000):
                continue
            # An independent ANALYZE samples the enlarged table but can see
            # only committed records. Force the zero-row cost tie on Entity.
            for table in tables - {"iki_entity"}:
                _sql(f"ANALYZE {table}")
            if partial:
                _sql("ANALYZE iki_entity")
                _partial(viewer, grid, ref, fresh=False)
                break
            with connection.cursor() as cursor:
                _near_empty(cursor)
            samples = [_measure(viewer, p, str(template.pk)) for p in requests]
            with subtests.test("continuation", rows=hi):
                _two_batches(world, template)
            if hi == 1_000_000:
                small = samples
            else:
                for payload, (seconds, blocks), (start, base) in zip(
                    requests, samples, small, strict=True
                ):
                    with subtests.test("tenfold growth", search=payload.get("q", "grid")):
                        print(  # noqa: T201 - Scale report
                            f"{payload.get('q', 'grid')}: {blocks / base:.3f}× shared blocks, "
                            f"{seconds / start:.3f}× wall time",
                            flush=True,
                        )
                        # Shared hits plus reads measure work even when pages are cached.
                        # Runner load can move the wall-time ratio, so use it as a backstop.
                        # _measure also checks every request against the 15-second deadline.
                        assert blocks <= 12.5 * base
                        assert seconds <= 15 * start
        publisher.rollback()

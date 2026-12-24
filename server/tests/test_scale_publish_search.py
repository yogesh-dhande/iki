"""The real grid and word search while the first large publication is still invisible."""

from __future__ import annotations

import os
import statistics
import time
from contextlib import closing
from typing import Any
from unittest.mock import patch

import pytest
from api_client import Api
from django.db import connection
from django.test.utils import CaptureQueriesContext
from org_world import build_world
from test_scale_grid import TYPE, _copies, _nodes, _sql, fill

from iki_server.entities import search, services
from iki_server.entities.models import Entity


def _check(plan: dict[str, Any], *, partial: bool = False) -> None:
    """A nearly empty estimate can tie every index at one page. Allow one pass."""

    def searches(node: dict[str, Any], table: str = "") -> int:
        loops = node["Actual Loops"]
        if not loops:
            return 0
        # A bitmap index scan inherits its heap's relation.
        table = node.get("Relation Name", table)
        total = sum(searches(child, table) for child in node.get("Plans", []))
        if table not in {"iki_entity", "iki__core_sequence"}:
            return total
        assert node.get("Rows Removed by Index Recheck", 0) <= 1, node
        if node["Node Type"] not in {
            "Index Scan",
            "Index Only Scan",
            "Bitmap Index Scan",
            "Seq Scan",
        }:
            return total
        index = node.get("Index Name", "")
        assert "trgm" not in index and index != "iki_entity_hrid_idx", node
        probes = node.get("Index Searches", loops)
        if partial and node.get("Index Cond"):
            # Only the unique key can lead an explicit point lookup on these tables.
            assert "pkey" in index, node
        assert max(loops, probes) <= 1 or "pkey" in index, node
        return total + (max(loops, probes) if table == "iki_entity" else 0)

    probes = searches(plan)
    assert partial or probes <= 1, plan


@pytest.mark.parametrize(
    "index,loops,probes",
    [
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
                    }
                ],
            }
        )


def _blocks(statements: list[str], indexed: bool, *, partial: bool = False) -> int:
    blocks = 0
    with search.time_limit(indexed_joins=indexed):
        for sql in statements:
            if not sql.lstrip().startswith(("SELECT", "WITH")) or "set_config(" in sql:
                continue
            ((result,),) = _sql("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + sql)
            plan = result[0]["Plan"]
            _check(plan, partial=partial)
            blocks += plan["Shared Hit Blocks"] + plan["Shared Read Blocks"]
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
    assert max(seconds) < 15, seconds
    print(payload, seconds, blocks, flush=True)  # noqa: T201 - Scale report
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


@pytest.mark.django_db(transaction=True)
@pytest.mark.scale
@pytest.mark.parametrize("partial", [True, False], ids=["partial", "near-empty"])
def test_search_during_first_publication(partial: bool) -> None:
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
    grid = {"type": TYPE, "project": str(world.project.pk), "limit": 100, "sort": {"field": "hrid"}}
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
            for _ in range(30):
                _sql("ANALYZE iki_entity")
                if _sql("SELECT reltuples FROM pg_class WHERE oid='iki_entity'::regclass") == [
                    (0,)
                ]:
                    break
            else:
                pytest.fail("Could not reproduce the near-empty estimate")
            samples = [_measure(viewer, p, str(template.pk)) for p in requests]
            if hi == 1_000_000:
                small = samples
            else:
                for (seconds, blocks), (start, base) in zip(samples, small, strict=True):
                    assert seconds <= 12.5 * start
                    assert blocks <= 12.5 * base
        publisher.rollback()

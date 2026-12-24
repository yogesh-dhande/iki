"""The tie-break must keep old cursors and seek within a tie on all four indexes."""

from contextlib import closing
from random import Random
from uuid import UUID

import pytest
from django.core import signing
from django.db import connection
from django.test.utils import CaptureQueriesContext
from org_world import build_world
from test_scale_grid import TYPE, _nodes, _sql

from iki_server.api.pagination import PageParams, page_by
from iki_server.entities import page_order, search
from iki_server.entities.models import Entity
from iki_server.plugins import preflight_records, preflight_sql


@pytest.mark.django_db
def test_uuid_send_order_is_uuid_order() -> None:
    rng = Random(449)  # noqa: S311 - repeatable sample
    edges = {0, 2**128 - 1}
    for bit in range(128):
        edges.update((2**bit - 1, 2**bit))
    ids = [UUID(int=n) for n in sorted(edges)] + [
        UUID(int=rng.getrandbits(128)) for _ in range(2048)
    ]
    rng.shuffle(ids)
    native, sent, octets = _sql(
        "SELECT array_agg(k ORDER BY k), array_agg(k ORDER BY uuid_send(k)), "
        "array_agg(uuid_send(k) ORDER BY k) FROM unnest(%s::uuid[]) t(k)",
        [ids],
    )[0]
    assert native == sent == sorted(ids)
    assert [k.bytes for k in native] == octets


def _seek(ran: CaptureQueriesContext, index: str, fresh: bool, *, cursor: bool = True) -> None:
    (sql,) = (q["sql"] for q in ran if "ORDER BY" in q["sql"] and "iki_entity" in q["sql"])
    before, order = sql.rsplit("ORDER BY", 1)
    assert "pg_catalog.uuid_send(" in order, sql
    if cursor:
        assert "pg_catalog.uuid_send(" in before, sql
    [(data,)] = _sql("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + sql)
    plan = data[0]["Plan"]
    (scan,) = [n for n in _nodes(plan) if n.get("Relation Name") == "iki_entity"]
    assert scan["Actual Loops"] == 1, scan
    if not fresh:
        # Only the setup rows are committed. Even a bitmap of the range
        # must remain a single pass, independent of the number of keys.
        assert scan["Actual Rows"] + scan.get("Rows Removed by Filter", 0) <= 25
        assert all(n["Actual Loops"] <= 1 for n in _nodes(scan))
        return
    assert scan.get("Index Name") == index, plan
    assert 0 < scan["Actual Rows"] <= 51, scan
    assert scan.get("Rows Removed by Filter", 0) == 0, scan
    assert scan["Shared Hit Blocks"] + scan["Shared Read Blocks"] <= 80, scan
    if cursor:
        assert "uuid_send(id)" in scan.get("Index Cond", ""), plan


def _zero_estimate() -> None:
    # The deployment can already have a few setup records. Sample from
    # outside the import until ANALYZE misses those committed pages.
    with closing(connection.copy()) as other, other.cursor() as cursor:
        cursor.execute("SET default_statistics_target = 1")
        for _ in range(30):
            cursor.execute("ANALYZE iki_entity")
            cursor.execute("SELECT reltuples FROM pg_class WHERE oid='iki_entity'::regclass")
            if cursor.fetchone()[0] == 0:
                return
    pytest.fail("Could not reproduce the near-empty estimate")


def _resume(field: str, typed: bool, descending: bool, index: str, fresh: bool) -> None:
    query = search.Search(type=TYPE if typed else None, sort=field, descending=descending)
    found = Entity.objects.all()
    reference = found.filter(type=TYPE) if typed else found
    sign = "-" if descending else ""
    # Independently issue yesterday's signed cursor from the native UUID order.
    start = 20_000 if fresh else 1
    native = reference.order_by(sign + field, sign + "pk").values_list(field, "pk")
    expected = list(native[start : start + 52])
    value, key = expected[0]
    if field == "updated_at":
        value = value.isoformat()
    salt = "iki.entities.search.hrid-bytes" if field == "hrid" else "iki.entities.search"
    cursor = signing.Signer(salt=salt).sign_object(
        [field, descending, value, str(key)], compress=True
    )
    with CaptureQueriesContext(connection) as ran:
        page, more = search.page(found, query, cursor, 50)
    assert bool(more) == fresh
    assert [e.pk for e in page] == [k for _, k in expected[1:51]]
    _seek(ran, index, fresh)
    if field == "hrid" and not typed and not descending:
        by = ("hrid", "pk")
        cursor = signing.Signer(salt="iki.api.cursor.hrid-bytes").sign_object(
            [list(by), value, str(key)], compress=True
        )
        with CaptureQueriesContext(connection) as ran:
            items = page_by(found, PageParams(cursor=cursor, limit=50), by=by)
        assert [e.pk for e in items["items"]] == [k for _, k in expected[1:51]]
        _seek(ran, index, fresh)


@pytest.mark.django_db(transaction=True)
def test_record_pages_seek_under_empty_and_fresh_statistics(
    monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests
) -> None:
    # Qualifying the helper's function leaves the plan unchanged but catches
    # callers spelling out either the ordering or the cursor on their own.
    monkeypatch.setattr(page_order, "_BYTES", "pg_catalog.uuid_send")
    monkeypatch.setattr(search, "_NAME_WINDOW", 8)
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    world = build_world()
    insert = """INSERT INTO iki_entity (id, type, hrid, owner_project_id, revision, updated_at)
                SELECT gen_random_uuid(),
                       CASE WHEN n %% 2 = 0 THEN %s ELSE 'acme/protein.Batch' END,
                       'PRT-' || (800000 + n), %s, 1, now()
                FROM generate_series(1,100000) n WHERE (n BETWEEN 4990 AND 5010) = %s"""
    _sql(insert, [TYPE, world.project.pk, True])
    _sql("""INSERT INTO iki_entity_project (id, entity_id, project_id)
            SELECT gen_random_uuid(), id, owner_project_id FROM iki_entity
            WHERE hrid BETWEEN 'PRT-804990' AND 'PRT-805010'""")
    # The reader uses its own connection during publication, then resumes
    # after the same writer commits and the import refreshes statistics.
    with closing(connection.copy()) as writer, writer.cursor() as publishing:
        writer.set_autocommit(False)
        publishing.execute("SET LOCAL session_replication_role = replica")
        publishing.execute(insert, [TYPE, world.project.pk, False])
        _zero_estimate()
        for fresh in (False, True):
            if fresh:
                writer.commit()
                _sql("ANALYZE iki_entity")
            for name, column, typed in (
                ("changed", "updated_at", False),
                ("updated", "updated_at", True),
                ("hrid_id", "hrid", False),
                ("hrid_sorted", "hrid", True),
            ):
                for down in (False, True):
                    with subtests.test(fresh=fresh, name=name, down=down):
                        _resume(column, typed, down, "iki_entity_" + name, fresh)
            for down in (False, True):
                with subtests.test(fresh=fresh, caller="window", down=down):
                    key = Entity.objects.get(hrid="PRT-805000").pk
                    cursor = search._encode(("hrid", down), "PRT-805000", key)
                    query = search.Search(type=TYPE, q="PRT-8", sort="hrid", descending=down)
                    with CaptureQueriesContext(connection) as ran:
                        page, more = search.result_page(world.users["viewer"], query, cursor, 1)
                    assert more and page[0].hrid == ("PRT-804998" if down else "PRT-805002")
                    (sql,) = (q["sql"] for q in ran if "WITH first_keys" in q["sql"])
                    first = sql.split("WITH first_keys", 1)[1].split("LIMIT", 1)[0]
                    where, order = first.split("ORDER BY")
                    assert "pg_catalog.uuid_send(id)" in where
                    assert "pg_catalog.uuid_send(id)" in order
                    [(data,)] = _sql("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + sql)
                    plan = data[0]["Plan"]
                    (window,) = [
                        n for n in _nodes(plan) if n.get("Subplan Name") == "CTE first_keys"
                    ]
                    assert window["Actual Rows"] == 8 and window["Actual Loops"] == 1
                    if not fresh:
                        assert all(n["Actual Loops"] <= 1 for n in _nodes(window))
                        continue
                    (scan,) = window["Plans"]
                    assert scan.get("Index Name") == "iki_entity_hrid_id", window
                    assert "uuid_send(id)" in scan["Index Cond"]
                    assert scan["Actual Rows"] == 8 and scan["Actual Loops"] == 1
            with subtests.test(fresh=fresh, caller="preflight"):
                with CaptureQueriesContext(connection) as ran:
                    records, capped = preflight_records.records(TYPE, {}, 50, fields=())
                assert capped == fresh and len(records) == (50 if fresh else 11)
                _seek(ran, "iki_entity_hrid_sorted", fresh, cursor=False)
            with subtests.test(fresh=fresh, caller="examples"):
                with CaptureQueriesContext(connection) as ran:
                    assert preflight_sql.Scope([TYPE], []).examples()
                _seek(ran, "iki_entity_hrid_sorted", fresh, cursor=False)

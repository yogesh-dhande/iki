"""Load test (ADR 0103): the grid stays responsive at 100M rows.

A project holds ``IKI_SCALE_GRID_ROWS`` proteins (100,000,000 by default): one made
through Iki, then copied in bulk, as a restore loads a database, its indexes and unique
constraints built afterwards. Each copy is an identity of its own (ADR 0115): a registry
entry, with its sequence and identity hash, and the project's record of it, linked to the
project. Then a viewer opens the grid's pages: the first, the next, one deep into the
table, newest first, sorted and filtered by indexed fields, and searched. Each must answer
within the grid's budget. ``make check-scale`` runs it; a thousand rows run with every
check, so the copies are known to load, and the pages to answer as planned, before the
nightly run copies millions and times them.
"""

import datetime as dt
import os
import statistics
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from functools import partial
from typing import Any, cast

import pytest
from api_client import Api, problem
from browser import Response
from django.db import OperationalError, connection, models, transaction
from django.db.models.expressions import RawSQL
from django.test.utils import CaptureQueriesContext
from org_world import World, build_world
from psycopg.errors import QueryCanceled
from test_notebook_entries import AUTHOR, QA, REVIEWER, choose, prose, section
from test_scale_notebook_search import ENTRY, _copy, entry_id
from test_scale_notebook_search import _timed as _timed_call
from test_search_exports import by_header, download
from test_signatures import ready
from test_states import roles

from iki_server.api import entities as entity_api
from iki_server.entities import (
    access,
    collections,
    identity,
    notebooks,
    record_exports,
    registry,
    search,
)
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, ProjectLink
from iki_server.org.models import Project, ProjectMembership, ProjectRole, registry_of
from iki_spec.identity import encode

pytestmark = pytest.mark.django_db(transaction=True)

ROWS = int(os.environ.get("IKI_SCALE_GRID_ROWS", "100000000"))
#: Enough for every page the test opens, few enough for every check.
SMALL = 1_000
CHUNK = 5_000_000
TYPE = "acme/protein.Protein"
#: The grid's page, as the web app asks for it.
LIMIT = 100
#: What a page may take at the server, at the median of a few tries.
BUDGET = 1.0
#: The copies' IDs are UUIDv7s from 2020 on, one a millisecond: older than the one made
#: through Iki, so in ID order they come first.
BASE_MS = 1_577_836_800_000
RESIDUES = str.maketrans("0123456789", "ACDEFGHIKL")


def entity_id(n: int) -> uuid.UUID:
    """The n-th copy's ID, its record's: a UUIDv7, its time, then n."""
    return uuid.UUID(f"{BASE_MS + n:012x}70008000{n:012x}")


def sequence(n: int) -> str:
    """The n-th copy's sequence, as ``SEQUENCE`` writes it."""
    return "M" + f"{n:09d}".translate(RESIDUES)


def _uuid(variant: str) -> str:
    return (
        f"(lpad(to_hex({BASE_MS} + n), 12, '0') || '{variant}' || lpad(to_hex(n), 12, '0'))::uuid"
    )


#: Each copy's three rows of its own: its record, its registry entry, and the record's link
#: to the project. Their IDs differ in the variant's digits.
ID, ENTRY_ID, LINK_ID = _uuid("70008000"), _uuid("70028000"), _uuid("70018000")
HRID = "'PRT-' || lpad(n::text, 9, '0')"
SEQUENCE = "'M' || translate(lpad(n::text, 9, '0'), '0123456789', 'ACDEFGHIKL')"


def _literal(text: str) -> str:
    """``text`` as an SQL string, among the copies' statements' parameters."""
    return "'" + text.replace("'", "''").replace("%", "%%") + "'"


def _identity_hash() -> str:
    """Each copy's identity hash, as Iki would compute it from its sequence: the SHA-256
    of the identity's canonical encoding, which the sequence is spelled in already."""
    owner = registry.identity_owner(registry.types()[TYPE])
    assert owner is not None
    assert owner.identity == ("sequence",), owner.identity
    marker = "MARKER"
    before, after = (
        encode(owner.qualified_name, {"sequence": ("string", marker)}).decode().split(marker)
    )
    return (
        f"encode(sha256(convert_to({_literal(before)} || {SEQUENCE} || {_literal(after)}, "
        "'UTF8')), 'hex')"
    )


#: When each copy changed, a second apart, as records edited over years are: its entry with
#: its record.
UPDATED_AT = "timestamptz '2020-01-01 00:00:00+00' + n * interval '1 second'"
#: What each copy's entry has of its own, by column, with its identity hash; the rest is the
#: template's entry's.
ENTRY_OWN = {"hrid": HRID, "sequence": SEQUENCE, "updated_at": UPDATED_AT}
#: What each copy's record has of its own; the rest is the template's. Its HRID is its
#: entry's, and its identity hash stays the template's, which a record hasn't got.
RECORD_OWN = {
    "hrid": HRID,
    "entry_id": ENTRY_ID,
    # Names match every row, one in a hundred or only three.
    "name": (
        "'P' || n || ' protein' || CASE WHEN n %% 10 = 1 THEN ' globulin' ELSE '' END"
        " || CASE WHEN n %% 100 = 1 THEN ' kinase' ELSE '' END"
        " || CASE WHEN n <= 3 THEN ' aldolase' ELSE '' END"
    ),
    "molecular_weight": "1100 + (n * 7919) %% 100000",
    "lims_id": "'LIMS-' || n",
    "temperature_optimum": "20 + (n * 104729) %% 6000 / 100.0",
    "updated_at": UPDATED_AT,
}


def weight(n: int) -> int:
    """The n-th copy's molecular weight, as ``RECORD_OWN`` writes it."""
    return 1100 + (n * 7919) % 100000


def _columns(model: type[models.Model], key: str, own: dict[str, str]) -> dict[str, str]:
    """Each of the model's own columns, and what a copy puts in it: ``key`` for its primary
    key, what ``own`` says, or the template's."""
    found: dict[str, str] = {}
    pk = str(model._meta.pk.column)
    for field in model._meta.local_concrete_fields:
        if getattr(field, "generated", False):
            continue
        column = str(field.column)
        found[column] = key if column == pk else own.get(column, f't."{column}"')
    return found


def _chain(model: type[models.Model]) -> list[type[models.Model]]:
    """The model's tables, from ``iki_entity`` down to its own."""
    return [*reversed(model._meta.get_parent_list()), model]


def _sql(statement: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall() if cursor.description else []


def _secondary(tables: list[str]) -> tuple[list[str], list[str]]:
    """The tables' indexes and unique constraints, all but primary keys and those another
    table's foreign key refers to (a folder placement's to its record's project link, say),
    which stay, as the key can't be dropped without it: (drop, create). An index comes
    back with its comment, as a word index's says ``sync_plugins`` owns it."""
    drop, create = [], []
    for table, name, definition in _sql(
        "SELECT c.conrelid::regclass::text, c.conname, pg_get_constraintdef(c.oid) "
        "FROM pg_constraint c WHERE c.contype = 'u' AND c.conrelid::regclass::text = ANY(%s) "
        "AND NOT EXISTS (SELECT 1 FROM pg_constraint f "
        "WHERE f.contype = 'f' AND f.conindid = c.conindid)",
        [tables],
    ):
        drop.append(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"')
        create.append(f'ALTER TABLE {table} ADD CONSTRAINT "{name}" {definition}')
    for name, definition, comment in _sql(
        "SELECT i.indexrelid::regclass::text, pg_get_indexdef(i.indexrelid), "
        "'COMMENT ON INDEX ' || i.indexrelid::regclass::text || ' IS ' "
        "|| quote_literal(obj_description(i.indexrelid, 'pg_class')) FROM pg_index i "
        "WHERE i.indrelid::regclass::text = ANY(%s) AND NOT i.indisprimary "
        "AND NOT EXISTS (SELECT 1 FROM pg_constraint c WHERE c.conindid = i.indexrelid)",
        [tables],
    ):
        drop.append(f"DROP INDEX {name}")
        create.append(definition)
        if comment is not None:  # NULL when the index has no comment
            create.append(comment)
    return drop, create


def _copies(template: Entity) -> list[tuple[str, dict[str, str], str, uuid.UUID]]:
    form = search.form_of(TYPE)
    assert form is not None and form.entry_model is not None
    assert template.entry_id is not None, "a protein's record has its registry entry"
    # Each table's copies: its columns', and the column and value that pick the template's
    # row in it. Entries first: records name theirs.
    copies: list[tuple[str, dict[str, str], str, uuid.UUID]] = []
    entry_own = ENTRY_OWN | {"identity_hash": _identity_hash()}
    for each in _chain(form.entry_model):
        columns = _columns(each, ENTRY_ID, entry_own)
        copies.append((each._meta.db_table, columns, str(each._meta.pk.column), template.entry_id))
    for each in _chain(form.model):
        columns = _columns(each, ID, RECORD_OWN)
        copies.append((each._meta.db_table, columns, str(each._meta.pk.column), template.pk))
    link = _columns(ProjectLink, LINK_ID, {"entity_id": ID})
    copies.append((ProjectLink._meta.db_table, link, "entity_id", template.pk))
    return copies


def _insert_copies(
    copies: list[tuple[str, dict[str, str], str, uuid.UUID]], lo: int, hi: int
) -> None:
    for table, columns, key, source in copies:
        names = ", ".join(f'"{c}"' for c in columns)
        _sql(
            f"INSERT INTO {table} ({names}) SELECT {', '.join(columns.values())} "  # noqa: S608
            f"FROM {table} t, generate_series(%s::bigint, %s::bigint) n "
            f'WHERE t."{key}" = %s',
            [lo, hi, source],
        )


def fill(template: Entity, rows: int) -> None:
    """``rows`` copies of ``template``, a project's record of a registry entry: for each, an
    entry of its own, in each of the entry's tables, and the project's record of it, in
    each of the record's tables and its project's.

    One transaction loads them, as a restore can: the database checks the rules
    restoring its indexes and unique constraints, and if any is broken, the copies and
    the dropped indexes are rolled back together."""
    copies = _copies(template)
    tables = list(dict.fromkeys(table for table, _, _, _ in copies))
    with transaction.atomic():
        drop, create = _secondary(tables)
        for statement in drop:
            _sql(statement)
        # Foreign keys and triggers aren't checked while copying: the copies point where
        # the template does, which they're checked against, and records at their entries.
        _sql("SET LOCAL session_replication_role = replica")
        began = time.monotonic()
        for lo in range(1, rows + 1, CHUNK):
            hi = min(lo + CHUNK - 1, rows)
            _insert_copies(copies, lo, hi)
            print(f"copied {hi:,} in {time.monotonic() - began:.0f}s", flush=True)  # noqa: T201
        _sql("SET LOCAL session_replication_role = DEFAULT")
        began = time.monotonic()
        _sql("SET LOCAL max_parallel_maintenance_workers = 4")
        _sql("SET LOCAL maintenance_work_mem = '1GB'")
        for statement in create:
            _sql(statement)
        print(f"indexed in {time.monotonic() - began:.0f}s", flush=True)  # noqa: T201
    began = time.monotonic()
    for table in tables:
        _sql(f"VACUUM (ANALYZE) {table}")
    print(f"vacuumed in {time.monotonic() - began:.0f}s", flush=True)  # noqa: T201
    ((size,),) = _sql("SELECT pg_size_pretty(pg_database_size(current_database()))")
    print(f"the database is {size}", flush=True)  # noqa: T201


@contextmanager
def _explain_timeout(body: dict[str, Any]) -> Iterator[None]:
    """Save the cancelled statement until the API has rolled its transaction back."""
    cancelled: list[tuple[str, Any]] = []

    def capture(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        try:
            return execute(sql, params, many, context)
        except OperationalError as error:
            if isinstance(error.__cause__, QueryCanceled):
                cancelled.append((sql, params))
            raise

    with connection.execute_wrapper(capture):
        yield
    for sql, params in cancelled:
        # Just the plan. ANALYZE would run the timed-out query again.
        with (
            search.time_limit(
                indexed_joins=search.indexed_page_joins(body.get("project"), body.get("q"))
            ),
            connection.cursor() as cursor,
        ):
            cursor.execute("EXPLAIN (SETTINGS) " + sql, params)
            print("\n".join(row[0] for row in cursor.fetchall()), flush=True)  # noqa: T201


@pytest.mark.parametrize(("term", "indexed"), [(None, True), (" prt-00 ", False)])
def test_a_grid_timeout_prints_its_plan_after_rollback(
    capsys: pytest.CaptureFixture[str], term: str | None, indexed: bool
) -> None:
    with (
        _explain_timeout({"project": "one", "q": term}),
        pytest.raises(search.TooSlow),
        search.time_limit(10),
        connection.cursor() as cursor,
    ):
        cursor.execute("SELECT pg_sleep(%s)", [1])
    plan = capsys.readouterr().out
    assert "Result" in plan
    assert ("enable_hashjoin = 'off'" in plan) is indexed
    assert "actual time" not in plan


def _timed(client: Api, body: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    """The median of five tries, after one to warm up; and what it answered."""

    def request() -> Response:
        with _explain_timeout(body):
            answer = client.call("POST", "/entities/search", body)
        assert answer.status_code == 200, (body, answer.content[:300])
        return answer

    answer = request()
    took = []
    for _ in range(5):
        began = time.perf_counter()
        request()
        took.append(time.perf_counter() - began)
    return statistics.median(took), answer.json()


def _plans_of(client: Api, body: dict[str, Any], fragment: str) -> list[dict[str, Any]]:
    """Explain the page's queries containing ``fragment`` in the search's own settings."""
    with _explain_timeout(body), CaptureQueriesContext(connection) as ran:
        answer = client.call("POST", "/entities/search", body)
    assert answer.status_code == 200, answer.content[:300]
    statements = [q["sql"] for q in ran.captured_queries if fragment in q["sql"]]
    assert statements, fragment
    plans = []
    with (
        search.time_limit(
            indexed_joins=search.indexed_page_joins(body.get("project"), body.get("q"))
        ),
        connection.cursor() as cursor,
    ):
        for statement in statements:
            cursor.execute(f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {statement}")
            plans.append(cursor.fetchone()[0][0]["Plan"])
            # And as it ran, for the load test's report.
            cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS) {statement}")
            print("\n".join(row[0] for row in cursor.fetchall()))  # noqa: T201 - the report
    return plans


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _check_copies(world: World, rows: int) -> None:
    """Each copy is an identity of the project's registry, which Iki finds as it would
    one registered through it: a registration of its sequence is the project's record."""
    entity_type = registry.types()[TYPE]
    for n in sorted({1, rows // 2, rows}):
        ((hrid, registry_id, project, record_hash, entry_hash),) = _sql(
            "SELECT r.hrid, e.registry_id, r.owner_project_id, r.identity_hash, "
            "e.identity_hash FROM iki_entity r JOIN iki_entity e ON e.id = r.entry_id "
            "WHERE r.id = %s AND e.hrid = r.hrid AND e.owner_project_id IS NULL",
            [entity_id(n)],
        )
        assert hrid == f"PRT-{n:09d}"
        assert (registry_id, project) == (registry_of(world.project), world.project.pk)
        assert record_hash is None
        assert entry_hash == identity.hash_of({"sequence": sequence(n)}, entity_type)
    again = entities.create(
        world.users["admin"], TYPE, world.project, {"sequence": sequence(rows // 2)}
    )
    assert again.reused
    assert again.entity.pk == entity_id(rows // 2)


def _prefix_pages(client: Api, grid: dict[str, Any]) -> None:
    """Every protein here starts with PRT-0. Compare each page with the same
    ordering without text, following each result’s own cursor."""
    for field in ("hrid", "created_at", "updated_at", "molecular_weight"):
        for descending in (False, True):
            page = grid | {"sort": {"field": field, "descending": descending}}
            prefix = page | {"q": "PRT-0"}
            for _ in range(3):
                reference = client.post("/entities/search", page)
                found = client.post("/entities/search", prefix)
                assert reference.status_code == found.status_code == 200
                expected, actual = reference.json(), found.json()
                assert len(expected["items"]) == LIMIT
                assert [r["id"] for r in actual["items"]] == [r["id"] for r in expected["items"]]
                assert expected["next_cursor"] and actual["next_cursor"]
                page["cursor"] = expected["next_cursor"]
                prefix["cursor"] = actual["next_cursor"]


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(SMALL, id="small"),
        pytest.param(ROWS, id="scale", marks=pytest.mark.scale),
    ],
)
def test_the_grid_stays_responsive(rows: int, subtests: pytest.Subtests) -> None:
    world: World = build_world()
    made = entities.create(
        world.users["admin"],
        TYPE,
        world.project,
        {"sequence": "MLEICLKLVG", "name": "ABL1"},
    )
    template = Entity.objects.get(pk=made.entity.pk)
    fill(template, rows)
    _check_copies(world, rows)
    client = Api(world.browser("viewer"))
    if rows == SMALL:
        # Both sides of the capped count, with one shared selection for
        # displayed keys and the count. Restore the original title afterwards.
        with transaction.atomic():
            for overflow in (False, True):
                if overflow:
                    _sql(
                        "UPDATE iki__core_sequence SET name='extra protein' WHERE entity_id=%s",
                        [template.pk],
                    )
                counted = client.get("/search", q="protein", kind="entities", per_kind=2)
                assert counted.status_code == 200
                [group] = counted.json()["groups"]
                assert (group["total"], group["more_than_total"]) == (1000, overflow)
                assert len(group["results"]) == 2
            transaction.set_rollback(True)
    project = str(world.project.pk)
    grid = {"type": TYPE, "project": project, "limit": LIMIT}

    def cursor_at(n: int) -> str:
        return search._encode((None, False), None, entity_id(n))

    first_took, first = _timed(client, grid)
    assert len(first["items"]) == LIMIT
    pages: dict[str, dict[str, Any]] = {
        "the next page": grid | {"cursor": first["next_cursor"]},
        "a page 90% of the way in": grid | {"cursor": cursor_at(int(rows * 0.9))},
        "newest first": grid | {"sort": {"field": "created_at", "descending": True}},
        "by ID": grid | {"sort": {"field": "hrid"}},
        "by ID, last first": grid | {"sort": {"field": "hrid", "descending": True}},
        "last changed first": grid | {"sort": {"field": "updated_at", "descending": True}},
        "heaviest first": grid | {"sort": {"field": "molecular_weight", "descending": True}},
        "lightest first": grid | {"sort": {"field": "molecular_weight"}},
        "a LIMS ID": grid
        | {"where": {"field": "lims_id", "op": "eq", "value": f"LIMS-{rows // 2}"}},
        "a narrow weight range": grid
        | {
            "where": {
                "all": [
                    {"field": "molecular_weight", "op": "gte", "value": weight(rows // 5)},
                    {"field": "molecular_weight", "op": "lt", "value": weight(rows // 5) + 10},
                ]
            }
        },
        "a word in every name": grid | {"q": "protein"},
        "a word in one name in a hundred": grid | {"q": "kinase"},
        "a rare word across types": {"q": "aldolase", "limit": LIMIT, "sort": {"field": "hrid"}},
        "one in a hundred across types": {"q": "kinase", "limit": LIMIT, "sort": {"field": "hrid"}},
        "an HRID": grid | {"q": f"PRT-{rows // 3:09d}"},
        "names containing": grid
        | {"where": {"field": "name", "op": "contains", "value": f"P{rows // 7}"}},
    }
    took = {"the first page": first_took}
    for name, body in pages.items():
        took[name], answer = _timed(client, body)
        assert answer["items"], name
        # And the page after: a sorted grid's cursor carries the value it stopped at.
        if "sort" in body and answer["next_cursor"]:
            took[f"{name}, the next page"], after = _timed(
                client, body | {"cursor": answer["next_cursor"]}
            )
            assert after["items"], name
    _rare_project_word(client, grid, took, subtests, rows)
    # Test a single hit and ranges spanning almost all, some or none of a
    # page. A late cursor sits inside all three prefixes on the 10M fixture.
    anchor = min(3_333_333, rows // 2)
    exact = f"PRT-{anchor:09d}"
    prefixes = ("PRT-0", "PRT-00", "PRT-003") if rows >= 4_000_000 else ("PRT-0",)
    for q in (*prefixes, exact):
        for descending in (False, True):
            key = search._encode(("hrid", descending), exact, entity_id(anchor))
            request = grid | {"q": q, "sort": {"field": "hrid", "descending": descending}}
            label = f"{q} by ID, {'descending' if descending else 'ascending'}"
            took[label], answer = _timed(client, request)
            assert answer["items"], label
            took[f"{label}, later"], after = _timed(client, request | {"cursor": key})
            if q == exact:
                assert [item["hrid"] for item in answer["items"]] == [exact]
                assert not after["items"]
            else:
                assert len(answer["items"]) == len(after["items"]) == LIMIT
                next_n = anchor - 1 if descending else anchor + 1
                assert after["items"][0]["hrid"] == f"PRT-{next_n:09d}"
    if rows == SMALL:
        _prefix_pages(client, grid)
        selected = grid | {"where": {"field": "lims_id", "op": "eq", "value": f"LIMS-{anchor}"}}
        assert [
            r["hrid"]
            for r in client.post("/entities/search", selected | {"q": "PRT-0"}).json()["items"]
        ] == [exact]
    # One reader has only 400 links, spread across the whole range. Restrict
    # visibility before slicing the page, even with no project in the request.
    sparse = Project.objects.create(team=world.other_team, name="Selected proteins")
    ProjectMembership.objects.create(
        project=sparse, user=world.users["outsider"], role=ProjectRole.EDITOR
    )
    selected_ids = [entity_id(1 + i * rows // 400) for i in range(400)]
    ProjectLink.objects.bulk_create(
        [ProjectLink(project=sparse, entity_id=pk) for pk in selected_ids]
    )
    _sql("ANALYZE iki_entity_project")
    reader = Api(world.browser("outsider"))
    if rows == SMALL:
        _prefix_pages(reader, grid | {"project": str(sparse.pk)})
    for descending in (False, True):
        sparse_page = {
            "type": TYPE,
            "q": "PRT-0",
            "limit": LIMIT,
            "sort": {"field": "hrid", "descending": descending},
        }
        took[f"sparse prefix descending={descending}"], answer = _timed(reader, sparse_page)
        expected = list(reversed(selected_ids)) if descending else selected_ids
        assert [r["id"] for r in answer["items"]] == [str(pk) for pk in expected[:LIMIT]]
    # No type chosen. The project may contain most of the installation or
    # only a few records, and a reader may search every project at once.
    for scope, who, filters in (
        ("one project", client, {"project": project}),
        ("every project", client, {}),
        ("sparse project", reader, {"project": str(sparse.pk)}),
        ("sparse reader", reader, {}),
    ):
        for descending in (False, True):
            query = {
                **filters,
                "q": "PRT-0",
                "limit": LIMIT,
                "sort": {"field": "hrid", "descending": descending},
            }
            case = f"all types, {scope}, descending={descending}"
            took[case], first_page = _timed(who, query)
            assert first_page["next_cursor"]
            took[f"{case}, later"], next_page = _timed(
                who, query | {"cursor": first_page["next_cursor"]}
            )
            ids = [record["hrid"] for page in (first_page, next_page) for record in page["items"]]
            assert len(ids) == 2 * LIMIT and ids == sorted(ids, reverse=descending)
            assert len(set(ids)) == len(ids)
    for name, seconds in took.items():
        print(f"{name}: {seconds * 1000:.0f} ms")  # noqa: T201 - the load test's report
    if rows > SMALL:
        hrid_request = pages["an HRID"]
        q = hrid_request["q"]
        lower = f">= '{q}'"
        hrid_plans = _plans_of(client, hrid_request, lower)
        # In byte order (ADR 0103) what starts with the ID is one range of an ordinary
        # index: each scan that matches it seeks to that range and reads only the entry and
        # its record there, of twenty million rows.
        upper = q[:-1] + chr(ord(q[-1]) + 1)
        seeks = [
            n
            for plan in hrid_plans
            for n in _nodes(plan)
            if lower in n.get("Filter", "") + n.get("Index Cond", "")
        ]
        assert seeks, hrid_plans
        for seek in seeks:
            assert seek["Index Name"] in ("iki_entity_hrid_id", "iki_entity_hrid_sorted"), seek
            assert lower in seek["Index Cond"] and f"< '{upper}'" in seek["Index Cond"]
            assert seek["Actual Rows"] + seek.get("Rows Removed by Filter", 0) <= 4, seek
    # A field without an index: sorting this many by it would take too long, which the
    # grid hears at once, not when its time is up.
    # Timed as the pages are, the median of a few tries after one to warm up; it answers
    # 422 at scale, so not through _timed.
    by_unindexed = grid | {"sort": {"field": "temperature_optimum"}}
    unindexed = client.call("POST", "/entities/search", by_unindexed)
    tries = []
    for _ in range(3):
        began = time.perf_counter()
        client.call("POST", "/entities/search", by_unindexed)
        tries.append(time.perf_counter() - began)
    took["by an unindexed field"] = statistics.median(tries)
    if rows > search.UNINDEXED_SORT_MAX:
        assert unindexed.status_code == 422, unindexed.content[:300]
        said = unindexed.json()
        assert said["code"] == "search_too_slow"
        assert "by Temperature optimum would take too long: it isn't indexed" in said["detail"]
    else:
        assert unindexed.status_code == 200, unindexed.content[:300]
    print(f"by an unindexed field: {took['by an unindexed field'] * 1000:.0f} ms")  # noqa: T201

    # The lists' default order (ADR 0176): every type the reader can read, last changed
    # first. No type is named, so the index on when records changed reads the page, backwards,
    # and nothing is sorted.
    newest = {"limit": LIMIT, "sort": {"field": "updated_at", "descending": True}}
    took["every type's, last changed first"], answer = _timed(client, newest)
    assert answer["items"][0]["hrid"] == template.hrid
    took["every type's, last changed first, the next page"], after = _timed(
        client, newest | {"cursor": answer["next_cursor"]}
    )
    assert len(after["items"]) == LIMIT
    (plan,) = _plans_of(client, newest, 'ORDER BY "iki_entity"."updated_at" DESC')
    used = {n.get("Index Name") for n in _nodes(plan)}
    # Records sorted, that is: a reader's role in each project, picked from its few
    # memberships, is sorted too, and costs nothing.
    sorts = [
        n
        for n in _nodes(plan)
        if n["Node Type"] in ("Sort", "Incremental Sort")
        and any("iki_entity." in key for key in n.get("Sort Key", []))
    ]
    print(  # noqa: T201 - the load test's report
        f"every type's, last changed first, planned as {plan['Node Type']} "
        f"by {sorted(i for i in used if i)}; sorts: {len(sorts)}"
    )
    if rows > SMALL:
        # At a handful of rows, reading them all and sorting is as good.
        assert "iki_entity_changed" in used, plan
        assert not sorts, plan
    # Someone in a small project alone: their few records, newest first, though millions of
    # others changed since. Postgres finds theirs through their project, not by reading
    # everyone's newest first.
    small = Project.objects.create(team=world.other_team, name="Assay Development")
    ProjectMembership.objects.create(
        project=small, user=world.users["team_member"], role=ProjectRole.EDITOR
    )
    theirs = [
        cast(
            "Entity",
            entities.create(
                world.users["team_member"], TYPE, small, {"sequence": f"MKV{s}", "name": f"S{s}"}
            ).entity,
        ).hrid
        for s in ("A", "C", "D", "E", "F")
    ]
    Entity.objects.filter(hrid__in=theirs).update(updated_at=dt.datetime(2019, 1, 1, tzinfo=dt.UTC))
    outsider = Api(world.browser("team_member"))
    took["a small project's, last changed first"], answer = _timed(outsider, newest)
    assert sorted(e["hrid"] for e in answer["items"]) == sorted(theirs)
    for name in ("every type's, last changed first", "a small project's, last changed first"):
        print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201 - the load test's report
    # The reader can also see the large project. A common word should
    # still be checked on just the selected project's records.
    ProjectMembership.objects.create(
        project=sparse, user=world.users["viewer"], role=ProjectRole.VIEWER
    )
    word = grid | {"project": str(sparse.pk), "q": "protein", "sort": {"field": "hrid"}}
    for offset in (0, LIMIT * 3):
        request = word.copy()
        if offset:
            n = 1 + (offset - 1) * rows // len(selected_ids)
            request["cursor"] = search._encode(("hrid", False), f"PRT-{n:09d}", entity_id(n))
        name = f"common word in a small project, after {offset}"
        took[name], answer = _timed(client, request)
        expected = selected_ids[offset : offset + LIMIT]
        assert [row["id"] for row in answer["items"]] == [str(pk) for pk in expected]
        assert bool(answer["next_cursor"]) == (offset + LIMIT < len(selected_ids))
        print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201

    if rows in (10_000_000, 100_000_000):
        # P1 starts many of the earliest names but just one at this end.
        short = grid | {"q": "P1", "sort": {"field": "hrid"}}
        name = "short term, dense end"
        took[name], page = _timed(client, short)
        expected_short = [str(entity_id(n)) for n in range(1, 190) if str(n).startswith("1")]
        assert [item["id"] for item in page["items"]] == expected_short[:LIMIT]
        assert page["next_cursor"]
        print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
        _too_broad(client, short | {"sort": {"field": "hrid", "descending": True}}, "term")
    _notebook_mentions(world, client, rows, took)
    _small_readers(world, rows, took, subtests)
    if rows > SMALL:
        with subtests.test("common word only outside the project"):
            _unrelated_project(rows)
    # The budget is a page's at scale. At a thousand rows a page's time is the request's own
    # work, not the table's, and on a shared CI runner tracing every line for coverage it
    # measures the runner's load, not the grid. The answers and plans above are what this
    # size checks.
    if rows > SMALL:
        slow = {name: f"{s:.2f}s" for name, s in took.items() if s > BUDGET}
        assert not slow, slow


def _rare_project_word(
    client: Api, grid: dict[str, Any], took: dict[str, float], subtests: pytest.Subtests, rows: int
) -> None:
    """A short last page must not walk every link looking for another hit."""
    expected = [str(entity_id(i)) for i in (1, 2, 3)]
    wanted = {"type": TYPE, "project": grid["project"], "q": "aldolase"}
    for field, descending in ((None, False), ("created_at", True), ("hrid", False), ("hrid", True)):
        name = f"rare word in a project, {field or 'UUID'}, descending={descending}"
        with subtests.test(name):
            body = grid | wanted
            if field:
                body["sort"] = {"field": field, "descending": descending}
            took[name], answer = _timed(client, body)
            assert [item["id"] for item in answer["items"]] == (
                expected[::-1] if descending else expected
            )
            assert answer["next_cursor"] is None
            print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
    with subtests.test("rare word as CSV"):
        times = []
        for _ in range(6):
            started = time.perf_counter()
            response, csv_rows = download(client, **wanted, columns=["id"])
            times.append(time.perf_counter() - started)
            assert response.status_code == 200
            assert [row["UUID"] for row in by_header(csv_rows)] == expected
        took["rare word as CSV"] = statistics.median(times[1:])
    with subtests.test("rare word across groups"):
        elapsed, answer = _timed_call(
            partial(client.get, "/search", q="aldolase", kind="entities", per_kind=2)
        )
        [group] = answer["groups"]
        assert (group["total"], group["more_than_total"]) == (3, False)
        assert [item["id"] for item in group["results"]] == expected[::-1][:2]
        print(f"rare word, counted: {elapsed * 1000:.0f} ms")  # noqa: T201
        if rows > SMALL:
            assert elapsed <= 1.5


def _too_broad(client: Api, body: dict[str, Any], hint: str) -> None:
    start = time.perf_counter()
    refusal = problem(client.post("/entities/search", body), 422, "search_too_broad")
    elapsed = time.perf_counter() - start
    print(f"Refused before timeout, narrow by {hint}: {elapsed:.3f}s")  # noqa: T201
    assert refusal["narrow_by"] == hint
    assert elapsed < search.TIME_LIMIT_MS / 2000


def _unrelated_project(rows: int) -> None:
    """Above the 50,000-link limit, avoid collecting every other project's titles."""
    world = build_world("unrelated")
    created = entities.create(
        world.users["admin"], TYPE, world.project, {"sequence": "MELPNVRQGTQLLL", "name": "Other"}
    )
    copies = _copies(Entity.objects.get(pk=created.entity.pk))
    for _, columns, _, _ in copies:
        if "name" in columns:
            columns["name"] = "'Other ' || n"
    with transaction.atomic():
        _sql("SET LOCAL session_replication_role = replica")
        _insert_copies(copies, rows + 1, rows + 59_999)
    for table in dict.fromkeys(table for table, *_ in copies):
        _sql(f"ANALYZE {table}")
    assert ProjectLink.objects.filter(project=world.project).count() == 60_000
    if rows > search._CONTINUATION_HITS:
        _too_broad(Api(world.browser("viewer")), {"type": TYPE, "q": "protein"}, "project")
    seconds, answer = _timed(
        Api(world.browser("viewer")),
        {
            "type": TYPE,
            "project": str(world.project.pk),
            "limit": LIMIT,
            "sort": {"field": "hrid"},
            "q": "protein",
        },
    )
    print(f"60,000 links, hits elsewhere: {seconds * 1000:.0f} ms")  # noqa: T201
    assert answer["items"] == [] and answer["next_cursor"] is None
    assert seconds <= BUDGET


def _small_readers(
    world: World, rows: int, took: dict[str, float], subtests: pytest.Subtests
) -> None:
    """Only shared records. The common word still matches millions outside this scope."""
    # "Measured" appears in every notebook body made in _notebook_mentions.
    for principal, size, notes in (
        ("compute_admin", 25, 1),
        ("auditor", min(rows, 10_121), 3 if rows == SMALL else 121),
    ):
        project = Project.objects.create(team=world.other_team, name=f"{size} shared records")
        role = ProjectRole.EDITOR if principal == "auditor" else ProjectRole.VIEWER
        ProjectMembership.objects.create(project=project, user=world.users[principal], role=role)
        proteins = size - notes
        numbers = [
            1 + i * rows // proteins + i % min(rows // proteins, 100) for i in range(proteins)
        ]
        # Include the three aldolases so both scopes can freeze the same search.
        numbers[:3] = [1, 2, 3]
        entries = [entry_id(i) for i in range(1, notes + 1)]
        links = [entity_id(n) for n in numbers] + entries
        ProjectLink.objects.bulk_create(
            [ProjectLink(project=project, entity_id=pk) for pk in links]
        )
        _sql("ANALYZE iki_entity_project")
        reader = Api(world.browser(principal))
        cases: list[tuple[str, dict[str, Any], list[int]]] = [
            ("UUID", {"q": "protein"}, numbers),
            (
                "record ID",
                {"type": TYPE, "q": "kinase", "sort": {"field": "hrid"}},
                [n for n in numbers if n % 100 == 1],
            ),
            (
                "weight",
                {"type": TYPE, "q": "protein", "sort": {"field": "molecular_weight"}},
                sorted(numbers, key=weight),
            ),
        ]
        for label, query, expected in cases:
            name = f"{size} links, {label}"
            took[name], answer = _timed(reader, query | {"limit": LIMIT})
            assert [r["id"] for r in answer["items"]] == [
                str(entity_id(n)) for n in expected[:LIMIT]
            ], name
            assert bool(answer["next_cursor"]) == (len(expected) > LIMIT)
            print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
        name = f"{size} links, notebook bodies across all types"
        took[name], answer = _timed(reader, {"q": "Measured", "limit": LIMIT})
        assert [item["id"] for item in answer["items"]] == [str(pk) for pk in entries[:LIMIT]]
        assert bool(answer["next_cursor"]) == (notes > LIMIT)
        print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
        name = f"{size} links, count"
        took[name], everything = _timed_call(
            partial(reader.get, "/search", q="protein", kind="entities")
        )
        [group] = everything["groups"]
        assert (group["total"], group["more_than_total"]) == (min(proteins, 1000), proteins > 1000)
        print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201

        if principal == "auditor":
            _other_searches(world, reader, project, numbers, took, subtests, rows)
            _project_words(world, reader, project, numbers, took, subtests, rows)


def _other_searches(
    world: World,
    reader: Api,
    project: Project,
    numbers: list[int],
    took: dict[str, float],
    subtests: pytest.Subtests,
    rows: int,
) -> None:
    """Text outside the grid. The exports and the collection read every match."""
    user = world.users["auditor"]
    wanted = {"type": TYPE, "q": "kinase"}
    expected = [str(entity_id(n)) for n in numbers if n % 100 == 1]

    def measure(name: str, read: Callable[[], list[str]]) -> None:
        assert read() == expected, name
        times = []
        for _ in range(5):
            start = time.perf_counter()
            result = read()
            times.append(time.perf_counter() - start)
            assert result == expected, name
        took[name] = statistics.median(times)
        print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201

    def csv_ids() -> list[str]:
        response, rows = download(reader, **wanted, columns=["id"])
        assert response.status_code == 200
        return [row["UUID"] for row in by_header(rows)]

    def pins() -> list[str]:
        records = record_exports._searched(user, search.Search(type=TYPE, q="kinase"))
        return [str(record.id) for record in records]

    measure("CSV download", csv_ids)
    measure("record export selection", pins)
    measure("collection members", lambda: [str(pk) for pk in collections.found_now(user, wanted)])
    name = "component search"
    took[name], answer = _timed_call(
        partial(reader.post, "/components/acme/protein.board/entities", {"search": wanted})
    )
    ids = [r["id"] for r in answer["items"]]
    assert ids and ids == expected[: len(ids)]
    print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201

    # These records are shared from the large project. Granting the reader
    # access to it crosses 50,000 links at scale without changing the matches.
    query = {"type": TYPE, "q": "aldolase"}
    selected = [entity_id(n) for n in (1, 2, 3)]
    references = (
        Entity.objects.filter(pk__in=selected).order_by("pk").values_list("entry_id", flat=True)
    )
    expected_members = [str(entry) for entry in references]
    frozen = []
    for scope in ("shared", "both"):
        made = reader.post(
            "/collections",
            {"project": str(project.pk), "name": scope, "search": query, "keep": "search"},
        )
        assert made.status_code == 201, made.content
        ref = made.json()["id"]
        name = f"embedded collection, {scope}"
        # Keep testing freeze and all other budgets even when the nested page times out.
        with subtests.test(name):
            took[name], page = _timed(reader, {"collection": ref})
            assert took[name] <= 1.0
            assert [row["id"] for row in page["items"]] == [str(key) for key in selected]
            print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
        began = time.perf_counter()
        response = reader.post(f"/collections/{ref}/freeze", {}, headers={"If-Match": '"1"'})
        assert response.status_code == 200, response.content
        members = response.json()["values"]["members"]
        assert members == expected_members
        elapsed = time.perf_counter() - began
        print(f"freeze, {scope}: {len(members)} members in {elapsed * 1000:.0f} ms")  # noqa: T201
        frozen.append(members)
        if scope == "shared":
            ProjectMembership.objects.create(
                project=world.project, user=user, role=ProjectRole.VIEWER
            )
    assert frozen[0] == frozen[1]


def _project_words(
    world: World,
    reader: Api,
    project: Project,
    numbers: list[int],
    took: dict[str, float],
    subtests: pytest.Subtests,
    rows: int,
) -> None:
    """The same reader can see 10M records, but this project has just 10,121 links."""
    user = world.users["auditor"]
    expected = [entity_id(n) for n in numbers[:LIMIT]]
    # The POST form takes one type or all. Exercise the two-type picker
    # through the same page and rendering calls, with the same planner settings.
    wanted = search.Search(
        types=(TYPE, notebooks.ENTRY), project=project.pk, q="protein", sort="hrid"
    )

    def two_types() -> None:
        with search.time_limit(indexed_joins=True), access.projects_read_now(user):
            page, cursor = search.result_page(user, wanted, None, LIMIT)
            entity_api._search_out(user, page, wanted)
        assert [row.pk for row in page] == expected
        assert bool(cursor) == (len(numbers) > LIMIT)

    for label, budget in (("one type", 0.250), ("two types", 0.600), ("all types", 0.600)):
        name = f"protein by record ID in one project, {label}"
        with subtests.test(name):
            if label == "two types":
                two_types()
                times = []
                for _ in range(5):
                    began = time.perf_counter()
                    two_types()
                    times.append(time.perf_counter() - began)
                took[name] = statistics.median(times)
            else:
                body: dict[str, Any] = {
                    "project": str(project.pk),
                    "q": "protein",
                    "sort": {"field": "hrid"},
                    "limit": LIMIT,
                }
                if label == "one type":
                    body["type"] = TYPE
                took[name], answer = _timed(reader, body)
                assert [item["id"] for item in answer["items"]] == [str(pk) for pk in expected]
                assert bool(answer["next_cursor"]) == (len(numbers) > LIMIT)
            print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
            if rows > SMALL:
                assert took[name] <= budget, name


def _notebook_mentions(world: World, client: Api, rows: int, took: dict[str, float]) -> None:
    """A lab mentions the same record in many notebook titles or passages."""
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    title = f"PRT-{rows // 3:09d}"
    passage = f"PRT-{rows // 3 + 1:09d}"
    made = entities.create(
        world.users["editor"],
        notebooks.ENTRY,
        world.project,
        {"title": f"Review {title}", "body": [section(), prose(f"Measured globulin {passage}")]},
    ).entity
    template = Entity.objects.get(pk=made.pk)
    # Enough mentions for a later page to be expensive if each matching key
    # walks the HRID range from the cursor. As in fill(), copy the related
    # records in one transaction and collect statistics before timing.
    count = 3 if rows == SMALL else 12_000
    tables = (
        ("iki_entity", "id"),
        ("iki__core_notebookentry", "entity_id"),
        ("iki__core_notebookentry__history", "entity_id"),
        ("iki__core_notebookentry__body", "entity_id"),
        ("iki_entity_project", "entity_id"),
        ("iki_revision", "entity_id"),
        ("iki_notebook_edit", "entity_id"),
        ("iki_notebook_search_document", "entity_id"),
        ("iki_notebook_search_passage", "document_id"),
    )
    with transaction.atomic():
        _sql("SET LOCAL session_replication_role = replica")
        for table, key in tables:
            own = {key: ENTRY}
            if table == "iki_entity":
                own["hrid"] = "'NBX-' || lpad(n::text, 7, '0')"
            _copy(table, key, template.pk, own, 1, count)
    for table, _ in tables:
        _sql(f"ANALYZE {table}")
    entries = [(f"NBX-{n:07d}", entry_id(n)) for n in range(1, count + 1)]
    entries.append((template.hrid, template.pk))
    entries.sort()
    # A common word in names and every notebook body. Exercise the name
    # window from both ends, even when the first page is all documents.
    for descending in (False, True):
        name = f"globulin in names and notebook text, descending={descending}"
        mixed = {
            "q": "globulin",
            "limit": LIMIT,
            "sort": {"field": "hrid", "descending": descending},
        }
        took[name], page = _timed(client, mixed)
        if rows > search._LINK_LIMIT:
            (plan,) = _plans_of(client, mixed, "first_keys AS MATERIALIZED")
            (window,) = (n for n in _nodes(plan) if n.get("Subplan Name") == "CTE first_keys")
            # Check what fed the limit too. Sorting a full table and then
            # returning only the window would meet a bound on output alone.
            assert 0 < window["Actual Rows"] * window["Actual Loops"] <= 32_768
            for node in _nodes(window):
                read = node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
                assert read * node["Actual Loops"] <= 32_768, node
        proteins = range(1, rows + 1, 10)
        if descending:
            expected = [str(entity_id(n)) for n in proteins[::-1][:LIMIT]]
            expected.extend(str(pk) for _, pk in entries[::-1][:LIMIT])
        else:
            expected = [str(pk) for _, pk in entries[:LIMIT]]
            expected.extend(str(entity_id(n)) for n in proteins[:LIMIT])
        assert [item["id"] for item in page["items"]] == expected[:LIMIT]
        assert bool(page["next_cursor"]) == (len(proteins) + len(entries) > LIMIT)
        print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
    for where, scope in (
        ("notebooks across projects", {"type": notebooks.ENTRY}),
        ("one project", {"project": str(world.project.pk)}),
        ("all types and projects", {}),
    ):
        for source, term in (("title", title), ("body", passage)):
            name = f"ID in notebook {source}, {where}"
            query = {**scope, "q": term, "sort": {"field": "hrid"}, "limit": LIMIT}
            took[name], page = _timed(client, query)
            expected = [str(key) for _, key in entries[:LIMIT]]
            if "type" not in scope:
                expected.insert(0, str(entity_id(int(term[4:]))))
            assert [item["id"] for item in page["items"]] == expected[:LIMIT]
            print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
            if "type" in scope:
                name += ", descending, later"
                middle = len(entries) // 2
                query["cursor"] = search._encode(("hrid", True), *entries[middle])
                query["sort"] = {"field": "hrid", "descending": True}
                took[name], page = _timed(client, query)
                earlier = entries[middle - 1 :: -1][:LIMIT]
                assert [item["id"] for item in page["items"]] == [str(key) for _, key in earlier]
                print(f"{name}: {took[name] * 1000:.0f} ms")  # noqa: T201
                if rows > SMALL:
                    (plan,) = _plans_of(client, query, "first_keys AS MATERIALIZED")
                    # Check the whole page, including the lateral lookup and final
                    # merge. An unchosen visibility subplan does no work. Each
                    # lookup may probe at most once per matching notebook.
                    scans = [
                        n
                        for n in _nodes(plan)
                        if n.get("Relation Name") == "iki_entity" and n["Actual Loops"]
                    ]
                    assert scans, plan
                    for scan in scans:
                        assert scan["Node Type"] in {"Index Scan", "Index Only Scan"}, scan
                        assert scan["Index Name"] in {
                            "iki_entity_pkey",
                            "iki_entity_hrid_id",
                            "iki_entity_hrid_sorted",
                        }, scan
                        assert scan["Actual Loops"] <= len(entries), scan
                        read = scan["Actual Rows"] + scan.get("Rows Removed by Filter", 0)
                        assert read * scan["Actual Loops"] <= 32_768, scan


@pytest.mark.parametrize(
    "size",
    [
        pytest.param(60_000, id="small"),
        pytest.param(5_000_000, id="scale", marks=pytest.mark.scale),
    ],
)
def test_page_links_start_from_the_keys_even_with_many_projects(
    size: int, subtests: pytest.Subtests
) -> None:
    world = build_world()
    projects = Project.objects.bulk_create(
        [
            Project(
                name=f"Lab {i}",
                slug=f"lab-{i}",
                team=world.team,
                registry_id=world.project.registry_id,
            )
            for i in range(1200)
        ]
    )
    readers = (("outsider", 100), ("team_member", 1000), ("viewer", len(projects)))
    ProjectMembership.objects.bulk_create(
        [
            ProjectMembership(user=world.users[name], project=p, role=ProjectRole.VIEWER)
            for name, number in readers
            for p in projects[:number]
        ]
    )
    # A stride coprime to 1,200 spreads 200 late keys across the projects.
    keys = {
        entity_id(n): projects[n % len(projects)].pk for n in range(size - 199 * 59, size + 1, 59)
    }

    def load(lo: int, hi: int) -> None:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                WITH records AS (
                    INSERT INTO iki_entity (id, type, hrid, owner_project_id, revision)
                    SELECT {ID}, 'acme/protein.Protein', 'PRT-' || lpad(n::text, 7, '0'),
                           (%s::uuid[])[1 + n %% %s], 1
                    FROM generate_series(%s::bigint, %s::bigint) n RETURNING id, owner_project_id
                )
                INSERT INTO iki_entity_project (id, entity_id, project_id)
                SELECT gen_random_uuid(), id, owner_project_id FROM records
                """,  # noqa: S608 - fixed UUID expression
                [[p.pk for p in projects], len(projects), lo, hi],
            )

    load(1, 2)
    with transaction.atomic(), connection.cursor() as cursor:
        # The copies point at existing projects. Avoid queuing millions of FK triggers.
        cursor.execute("SET LOCAL session_replication_role = replica")
        load(3, size)
        cursor.execute("SET LOCAL session_replication_role = DEFAULT")
        with closing(connection.copy()) as other, other.cursor() as sample:
            # Sample every page, including the two committed links, during the load.
            sample.execute("SET default_statistics_target = 2000")
            sample.execute("ANALYZE iki_entity, iki_entity_project")
            sample.execute(
                "SELECT reltuples FROM pg_class WHERE oid='iki_entity_project'::regclass"
            )
            assert sample.fetchone() == (2,)
        for fresh in (False, True):
            if fresh:
                cursor.execute("ANALYZE iki_entity, iki_entity_project")
            for name, number in readers:
                user = world.users[name]
                with subtests.test(fresh=fresh, projects=number), access.projects_read_now(user):
                    readable = set(access.resolved_projects(user) or ())
                    assert len(readable) == (
                        Project.objects.count() if name == "viewer" else number
                    )
                    found = access.visible_of(user, Entity, by_key=tuple(keys))
                    ids = found.values_list("pk", flat=True)
                    assert set(ids) == {pk for pk, project in keys.items() if project in readable}
                    sql, args = ids.query.sql_with_params()
                    cursor.execute(
                        "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + sql, args
                    )
                    scans = [
                        n
                        for n in _nodes(cursor.fetchone()[0][0]["Plan"])
                        if n.get("Relation Name") == "iki_entity_project" and n["Actual Loops"]
                    ]
                    assert len(scans) == 1
                    scan = scans[0]
                    visited = scan["Actual Loops"] * (
                        scan["Actual Rows"] + scan.get("Rows Removed by Filter", 0)
                    )
                    assert visited <= (0 if fresh else size) + 5 * len(keys)
                    if not fresh and scan["Node Type"] == "Seq Scan":
                        assert scan["Actual Loops"] == 1
                        assert scan["Actual Rows"] <= len(keys)
                    else:
                        assert "entity_id" in scan.get("Index Cond", "")
                        assert "project_id" not in scan["Index Cond"]
                        # PostgreSQL 17 reports loops, 18 also counts individual index searches.
                        assert scan.get("Index Searches", scan["Actual Loops"]) <= len(keys)

                    if not fresh and name == "viewer":
                        # Sample while the permission hash is live, at each returned key.
                        # At 5M links this took 17 MiB. Hashing all the links took 676 MiB.
                        memory = RawSQL(
                            "(SELECT sum(total_bytes) FROM pg_backend_memory_contexts "
                            "WHERE iki_entity.id IS NOT NULL)",
                            (),
                        )
                        sizes = found.annotate(allocated=memory).values_list("allocated", flat=True)
                        assert max(sizes) < 96 * 1024**2

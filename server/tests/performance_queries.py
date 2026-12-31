"""Per-request SQL budgets on the same loaded deployment used by browser tests."""

from __future__ import annotations

import asyncio
import csv
import io
import traceback
from dataclasses import dataclass
from functools import partial
from itertools import islice, product
from statistics import median
from time import perf_counter
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from api_client import Api
from django.db import connection, transaction
from django.db.backends.utils import CursorWrapper
from django.test import override_settings
from org_world import World, build_world
from psycopg import sql
from test_mcp import data, token_for, tool

from iki_server.audit import log
from iki_server.entities import notebook_references, notebooks, pipeline, search, services
from iki_server.entities.models import Entity, EntityExport
from iki_server.mcp import runtime
from iki_server.reviews import pins
from iki_server.samples import notebook_writing, performance

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from uuid import UUID


PAGE_SIZE = 100
LARGE_TABLE_ROWS = 10_000


@dataclass(frozen=True)
class Budget:
    queries: int
    milliseconds: int


BUDGETS = {
    "GET /entities": Budget(40, 150),
    "POST /entities/search": Budget(40, 150),
    "GET /entities/{ref}/page": Budget(90, 300),
    "GET /notebook-entries/{ref}/draft": Budget(35, 100),
    "GET /entities/{ref}/request/lines": Budget(35, 100),
    "GET /runs": Budget(35, 100),
    "GET /entities/{ref}/page (assay plate)": Budget(80, 250),
    "GET /admin/audit/": Budget(25, 100),
    "MCP search_entities": Budget(45, 150),
    "MCP list_runs": Budget(40, 100),
    "MCP list_notebook_entries": Budget(45, 150),
}


@dataclass
class Measurement:
    queries: int
    milliseconds: float
    value: Any
    slowest: str


def measure(invoke: Callable[[], Any]) -> Measurement:
    # Intercept Django at the cursor to include the MCP bridge's thread as well as normal
    # request threads. The patch lasts exactly one request, with one request in flight.
    durations: list[tuple[float, str]] = []
    execute = CursorWrapper.execute

    def traced(self: CursorWrapper, statement: Any, params: Any = None) -> Any:
        began = perf_counter()
        try:
            return execute(self, statement, params)
        finally:
            elapsed = (perf_counter() - began) * 1_000
            durations.append((elapsed, str(statement)))

    with patch.object(CursorWrapper, "execute", traced):
        value = invoke()
    slowest = _describe_sql(max(durations, default=(0.0, ""))[1])
    return Measurement(len(durations), sum(ms for ms, _ in durations), value, slowest)


def _describe_sql(query: str) -> str:
    query = " ".join(query.split())
    start = query.upper().find(" FROM ")
    return query[:64] + (" … " + query[start : start + 440] if start != -1 else query[64:440])


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _large_tables() -> dict[str, int]:
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE")
        cursor.execute(
            "SELECT relname, reltuples::bigint FROM pg_class "
            "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'"
        )
        return {table: count for table, count in cursor.fetchall() if count >= LARGE_TABLE_ROWS}


def _scans(invoke: Callable[[], Any], large_tables: dict[str, int]) -> dict[str, str]:
    scans: dict[str, str] = {}
    execute = CursorWrapper.execute

    def explain(cursor: CursorWrapper, statement: Any, params: Any = None) -> Any:
        # Explain within the request's actual transaction and planner settings. Use an
        # ordinary second cursor even when the query itself uses a server-side cursor.
        query = (
            statement.as_string(cursor.db.connection)
            if isinstance(statement, sql.Composable)
            else str(statement)
        )
        if query.startswith("CREATE TEMPORARY TABLE iki_reach ON COMMIT DROP AS "):
            query = query.split(" AS ", 1)[1]
        if query.lstrip().upper().startswith(("SELECT ", "WITH ")):
            with cursor.db.cursor() as plan_cursor:
                execute(plan_cursor, "EXPLAIN (FORMAT JSON) " + query, params)
                for node in _nodes(plan_cursor.fetchone()[0][0]["Plan"]):
                    table = node.get("Relation Name")
                    if node["Node Type"] == "Seq Scan" and table in large_tables:
                        scan = f"{table} ({large_tables[table]:,} rows, alias {node.get('Alias')})"
                        scans.setdefault(scan, node.get("Filter", query))
        return execute(cursor, statement, params)

    with patch.object(CursorWrapper, "execute", explain):
        invoke()
    return scans


@dataclass(frozen=True)
class Targets:
    project: UUID
    tube: UUID
    plate: UUID
    notebook: UUID
    request: UUID


def _targets(project: UUID) -> Targets:
    owned = Entity.objects.filter(owner_project_id=project)
    # The validation anchors have the most wells, edits and lines in their projects.
    return Targets(
        project=project,
        tube=owned.filter(type=performance.TUBE).earliest("created_at").pk,
        plate=owned.filter(type=performance.PLATE, hrid__regex=r"^APL-0").latest("created_at").pk,
        notebook=owned.filter(type=notebooks.ENTRY).latest("revision", "created_at").pk,
        request=owned.filter(type=performance.REQUEST, hrid__regex=r"^REQ-0")
        .earliest("created_at")
        .pk,
    )


def _json(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, (response.status_code, response.content[:1500])
    return dict(response.json())


async def _mcp(token: str, name: str, **arguments: Any) -> dict[str, Any]:
    async with runtime.running():
        return dict(data(await tool(token, name, **arguments)))


def check_idle_runners() -> None:
    """A minute of housekeeping and an idle poll on two staggered four-slot runners."""
    from iki_server.tasks import runner

    runners = [runner.Runner(queues=["idle"]) for _ in range(2)]
    with (
        patch.object(runner, "time") as clock,
        patch.object(runner.Runner, "_sweep") as sweep,
        patch.object(runner.Runner, "claim", return_value=None) as claim,
    ):

        def passes() -> None:
            for tick in range(4):
                for offset, run in enumerate(runners):
                    clock.monotonic.return_value = 60 + tick * 15 + offset * 7
                    run.housekeep()

        # Warm the connection and load the sweep modules as the other budgets do.
        clock.monotonic.return_value = 60
        runner.Runner(queues=["idle"]).housekeep()
        sweep.reset_mock()
        guards = measure(passes)

        def idle_slot(run: runner.Runner, *, long: bool) -> None:
            # One timeout after the initial claim. End at the next wait.
            def wait(timeout: float) -> bool:
                if event.wait.call_count == 1:
                    return False
                run.stopping.set()
                return True

            with patch.object(run._wake, "event") as wake:
                event = wake.return_value
                event.wait.side_effect = wait
                run._work(long=long)
            run.stopping.clear()

        def poll() -> None:
            for run in runners:
                for slot in range(run.concurrency):
                    idle_slot(run, long=slot < run.long_threads)

        polls = measure(poll)
    names = [call.args[0] for call in sweep.call_args_list]
    detail = (
        f"Two idle runners: {claim.call_count} claims including startup, "
        f"{polls.queries} queue queries, {guards.queries} guard queries in eight passes, "
        f"sweeps {names}"
    )
    print(detail, flush=True)  # noqa: T201 - pass/fail gate's diagnostic
    assert claim.call_count == 8, detail
    assert polls.queries == 2, detail
    assert guards.queries == 8, detail
    assert names.count("backup_alerts_sent") == 2, detail
    assert set(names) <= {"backup_alerts_sent", "usage_days_published"}, detail


def check_queries() -> None:
    world = build_world()
    seed = performance.load(world.users["editor"])
    sizes = (performance.PILOT.rows, performance.SCREEN.rows)
    targets = (
        _targets(seed.pilot.pk),
        _targets(seed.screen.pk),
    )
    tables = _large_tables()
    assert {
        "iki_entity",
        "iki_entity_project",
        "iki_action_run",
        "iki_audit_event",
        "iki_request_line",
    } <= tables.keys(), tables
    api = Api(world.browser("editor"))
    admin = world.browser("auditor")
    token = asyncio.run(token_for(world, scope="read"))
    search_name = "Assay aliquot"
    endpoints: dict[str, Callable[[Targets], Any]] = {
        "GET /entities": lambda target: _json(
            api.get("/entities", project=target.project, type=performance.TUBE, limit=PAGE_SIZE)
        ),
        "POST /entities/search": lambda target: _json(
            api.post(
                "/entities/search",
                {
                    "project": str(target.project),
                    "type": performance.TUBE,
                    "q": search_name,
                    "limit": PAGE_SIZE,
                },
            )
        ),
        "GET /entities/{ref}/page": lambda target: _json(api.get(f"/entities/{target.tube}/page")),
        "GET /notebook-entries/{ref}/draft": lambda target: _json(
            api.get(f"/notebook-entries/{target.notebook}/draft")
        ),
        "GET /entities/{ref}/request/lines": lambda target: _json(
            api.get(f"/entities/{target.request}/request/lines", limit=PAGE_SIZE)
        ),
        "GET /runs": lambda target: _json(
            api.get("/runs", project=str(target.project), limit=PAGE_SIZE)
        ),
        "GET /entities/{ref}/page (assay plate)": lambda target: _json(
            api.get(f"/entities/{target.plate}/page")
        ),
        "GET /admin/audit/": lambda target: admin.get(
            "/admin/audit/", {"project": str(target.project), "action": "run.launched"}, secure=True
        ),
        "MCP search_entities": lambda target: asyncio.run(
            _mcp(
                token,
                "search_entities",
                project=str(target.project),
                type=performance.TUBE,
                q=search_name,
                limit=PAGE_SIZE,
            )
        ),
        "MCP list_runs": lambda target: asyncio.run(
            _mcp(token, "list_runs", project=str(target.project), limit=PAGE_SIZE)
        ),
        "MCP list_notebook_entries": lambda target: asyncio.run(
            _mcp(
                token,
                "list_notebook_entries",
                project=str(target.project),
                q="Screen batch",
                limit=PAGE_SIZE,
            )
        ),
    }

    failures = []
    for name, invoke in endpoints.items():
        budget = BUDGETS[name]
        try:
            # Prime process caches and the connection consistently. Only the next request
            # is timed, and it is the same request whose SQL is counted and explained.
            for target in targets:
                invoke(target)
            pilot, screen = (measure(partial(invoke, target)) for target in targets)
            for size, target, sample in zip(sizes, targets, (pilot, screen), strict=True):
                _visible_result(name, size, target, sample.value)
            small_count, large_count = pilot.queries, screen.queries
            print(  # noqa: T201 - pass/fail gate's diagnostic
                f"{name}: {small_count}/{large_count} SQL calls, "
                f"{screen.milliseconds:.2f} ms at 1,000",
                flush=True,
            )
            if (
                small_count == 0
                or max(small_count, large_count) > budget.queries
                or large_count > small_count
            ):
                failures.append(
                    f"{name}: SQL budget ≤ {budget.queries}, growth ≤ 0; "
                    f"measured {small_count} at 10 / {large_count} at 1,000"
                )
            if screen.milliseconds > budget.milliseconds:
                failures.append(
                    f"{name}: DB-time budget ≤ {budget.milliseconds} ms; "
                    f"measured {screen.milliseconds:.2f} ms at 1,000. Slowest: {screen.slowest}"
                )
            scans = _scans(partial(invoke, targets[1]), tables)
            if scans:
                failures.append(
                    f"{name}: Seq Scan budget 0 on tables with ≥ {LARGE_TABLE_ROWS:,} rows; "
                    f"measured {', '.join(sorted(scans))}\n"
                    + "\n".join(
                        f"  {table}: {_describe_sql(query)}"
                        for table, query in sorted(scans.items())
                    )
                )
        except Exception as error:
            detail = "".join(traceback.format_exception(error))
            failures.append(
                f"{name}: budget ≤ {budget.queries} SQL calls and ≤ {budget.milliseconds} ms; "
                f"measured no valid request or plan ({detail})"
            )
    for word in ("kinase", "globulin"):
        try:
            _across_types(api, word)
        except Exception as error:
            failures.append(f"Search across types for {word} failed. {error}")
    try:
        _record_list(api, seed)
    except Exception:
        failures.append(traceback.format_exc())
    try:
        _revision_trails(world, api, seed)
    except Exception:
        failures.append(traceback.format_exc())
    try:
        _queue_plate(world)
    except Exception:
        failures.append(traceback.format_exc())
    try:
        _notebook_backlinks(api, seed, tables)
    except Exception:
        failures.append(traceback.format_exc())
    assert not failures, "\n".join(failures)


def _record_list(api: Api, seed: performance.Loaded) -> None:
    """The record grid's first page mixes types, rows of references and signed states."""
    body = {
        "project": str(seed.archive.pk),
        "archived": False,
        "limit": PAGE_SIZE,
        "sort": ["-updated_at"],
    }

    def first_page() -> list[dict[str, Any]]:
        return list(_json(api.post("/entities/search", body))["items"])

    first_page()
    sample = measure(first_page)
    items = sample.value
    assert len(items) == PAGE_SIZE
    assert {performance.PLATE, performance.TUBE, performance.REQUEST, notebooks.ENTRY} <= {
        item["type"] for item in items
    }
    assert any(item["can"]["sign"] for item in items)
    detail = (
        f"Mixed record list ({PAGE_SIZE} records): {sample.queries} SQL calls, "
        f"{sample.milliseconds:.2f} ms in the database"
    )
    print(detail, flush=True)  # noqa: T201 - performance report
    assert 0 < sample.queries <= 72, f"{detail}, budget ≤ 72"

    # Compare the batch with individual reads of each type, including the plate's rows.
    examples = {item["type"]: item["id"] for item in items}
    examples[performance.PLATE] = next(
        item["id"]
        for item in items
        if item["type"] == performance.PLATE and len(item["refs"]) >= 384
    )
    records = list(Entity.objects.filter(pk__in=examples.values()))
    stored = services.current_values_of(records)
    assert stored == {e.pk: services.current_values(services.specific(e)) for e in records}
    assert pins.pins_of(records, stored=stored) == {e.pk: pins.pin_of(e) for e in records}


def _revision_trails(world: World, api: Api, seed: performance.Loaded) -> None:
    """Two 100-revision requests. One changes its title, one swaps two tubes."""
    editor = world.users["editor"]
    tubes = list(
        Entity.objects.filter(owner_project=seed.pilot, type=performance.TUBE).order_by("pk")[:2]
    )

    def download(record: Entity) -> bytes:
        response = api.get(f"/entities/{record.pk}/revisions.csv")
        assert response.status_code == 200, response.content
        return response.getvalue()

    calls = {}
    times = {}
    for field in ("title", "materials"):
        with log.cli(), pipeline.quietly(), transaction.atomic():
            request = services.create(
                editor,
                performance.REQUEST,
                seed.pilot,
                {"title": "Transfer 0", "materials": [str(tubes[0].pk)]},
            ).entity
            assert isinstance(request, Entity)
            for i in range(1, 100):
                request = services.update(
                    editor,
                    request,
                    {field: [str(tubes[i % 2].pk)] if field == "materials" else f"Transfer {i}"},
                    expected_revision=i,
                    reason="Transfer",
                ).entity
                assert isinstance(request, Entity)
        download(request)
        samples = [measure(partial(download, request)) for _ in range(3)]
        expected = [
            tubes[i % 2].hrid if field == "materials" else f"Transfer {i}" for i in range(100)
        ]
        for sample in samples:
            rows = csv.DictReader(io.StringIO(sample.value.decode()))
            assert [
                r["After"] for r in rows if r["Of"] == "Record" and r["Field"] == field.title()
            ] == expected
        calls[field] = [s.queries for s in samples]
        times[field] = [round(s.milliseconds, 2) for s in samples]
    detail = f"GET revisions.csv (100 revisions): {calls} SQL calls, {times} ms SQL"
    print(detail, flush=True)  # noqa: T201 - pass/fail gate's diagnostic
    assert min(calls["title"]) > 0 and max(calls["materials"]) <= min(calls["title"]) + 10, detail
    assert median(times["materials"]) <= 300, detail


def _notebook_backlinks(api: Api, seed: performance.Loaded, tables: dict[str, int]) -> None:
    """What links back to records from a notebook written as a lab writes one, with many
    autosaves of every entry: the file blocks a record was imported from, and the entries
    that name records. Each reads an index, never every stored document."""
    owned = Entity.objects.filter(owner_project=seed.writing)
    tubes = list(owned.filter(type=performance.TUBE).order_by("created_at", "hrid"))
    imported = tubes[notebook_writing.IMPORTED[0]]
    sources = f"/entities/{imported.pk}/notebook-file-sources"
    # The most mentioned stock and the tubes imported from the plate reader's file.
    named = [tubes[0].pk, *(tube.pk for tube in tubes[1 : notebook_writing.IMPORTED[-1] + 1])]
    reads: dict[str, tuple[Callable[[], Any], Budget]] = {
        "GET /entities/{ref}/notebook-file-sources": (
            lambda: _json(api.get(sources))["items"],
            Budget(12, 100),
        ),
        "Entries naming records": (
            partial(notebook_references.mentioning, named),
            Budget(2, 75),
        ),
    }
    failures = []
    for name, (invoke, budget) in reads.items():
        invoke()
        samples = [measure(invoke) for _ in range(3)]
        calls = [sample.queries for sample in samples]
        took = median(sample.milliseconds for sample in samples)
        scans = _scans(invoke, tables)
        print(  # noqa: T201 - pass/fail gate's diagnostic
            f"{name} ({len(samples[0].value)} found): {calls} SQL calls, median {took:.2f} ms "
            f"SQL of {[round(sample.milliseconds, 2) for sample in samples]}",
            flush=True,
        )
        assert samples[0].value, name
        if max(calls) > budget.queries or took > budget.milliseconds:
            failures.append(
                f"{name}: budget ≤ {budget.queries} SQL calls and ≤ {budget.milliseconds} ms; "
                f"measured {calls} and {took:.2f} ms. Slowest: {samples[0].slowest}"
            )
        if scans:
            failures.append(
                f"{name}: Seq Scan budget 0 on tables with ≥ {LARGE_TABLE_ROWS:,} rows; "
                f"measured {', '.join(sorted(scans))}"
            )
    assert not failures, "\n".join(failures)


@override_settings(IKI_FILES_BUCKET="test-exports")
def _queue_plate(world: World) -> None:
    """Measure accepting a plate of proteins, including permissions and revision pins."""
    tails = product("ACDEFGHIKLMNPQRSTVWY", repeat=3)
    ids = []
    for i, tail in enumerate(islice(tails, 384)):
        protein = services.create(
            world.users["editor"],
            performance.PROTEIN,
            world.project,
            {"name": f"Protein {i}", "sequence": "MA" + "IVG" * 99 + "".join(tail)},
        ).entity
        ids.append(str(protein.pk))

    # Warm the endpoint as the editor, leaving all three waiting places for the viewer.
    # Rotate the selection so each request queues a distinct file.
    viewer = Api(world.browser("viewer"))
    times = []
    calls = []
    for offset in range(4):
        api = viewer if offset else Api(world.browser("editor"))
        selected = ids[offset:] + ids[:offset]
        body = {"format": "protein-fasta", "entities": selected}
        began = perf_counter()
        sample = measure(partial(api.post, "/entity-exports", body))
        elapsed = (perf_counter() - began) * 1_000
        response = sample.value
        assert response.status_code == 202, response.content
        made = EntityExport.objects.get(pk=response.json()["id"])
        assert made.state == "queued"
        assert [row[0] for row in made.entities] == selected
        if offset:
            times.append(round(elapsed, 2))
            calls.append(sample.queries)
    detail = f"POST /entity-exports (384 IDs): {calls} SQL calls, {times} ms wall"
    print(detail, flush=True)  # noqa: T201 - pass/fail gate's diagnostic
    assert min(calls) > 0 and max(calls) <= 50 and median(times) <= 1_000, detail


def _across_types(api: Api, word: str) -> None:
    """One page across the whole seed. Scale checks the full window at 10M rows."""
    body = {"q": word, "limit": PAGE_SIZE, "sort": ["hrid"]}

    def invoke() -> dict[str, Any]:
        return _json(api.post("/entities/search", body))

    # Keep the window small relative to this seed, so a sparse word also
    # needs the indexed tail. The larger deployment uses the real constants.
    assert search._NAME_WINDOW <= 32_768
    with patch.object(search, "_LINK_LIMIT", 0), patch.object(search, "_NAME_WINDOW", 256):
        invoke()
        sample = measure(invoke)
        assert len(sample.value["items"]) == PAGE_SIZE and sample.value["next_cursor"]
        budget = Budget(queries=60, milliseconds=300)
        print(  # noqa: T201
            f"{word} across types: {sample.queries} SQL calls, {sample.milliseconds:.2f} ms"
        )
        assert 0 < sample.queries <= budget.queries, sample.queries
        assert sample.milliseconds <= budget.milliseconds, (sample.milliseconds, sample.slowest)
        _wide_work(word, invoke)


def _wide_work(word: str, invoke: Callable[[], Any]) -> None:
    # With 40,111 links the seed would normally use link-first search.
    # Forcing the wide plan can legitimately scan a small table once.
    # Bound the work, including rescans, under the request's own settings.
    # The 10M Scale grid checks how long the real window takes.
    plans: list[dict[str, Any]] = []
    execute = CursorWrapper.execute

    def explain(cursor: CursorWrapper, statement: Any, params: Any = None) -> Any:
        if "first_keys AS MATERIALIZED" in str(statement):
            with cursor.db.cursor() as other:
                execute(
                    other,
                    "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + statement,
                    params,
                )
                plans.append(other.fetchone()[0][0]["Plan"])
        return execute(cursor, statement, params)

    with patch.object(CursorWrapper, "execute", explain):
        invoke()
    (plan,) = plans
    nodes = list(_nodes(plan))
    (window,) = [node for node in nodes if node.get("Subplan Name") == "CTE first_keys"]
    keys = window["Actual Rows"] * window["Actual Loops"]
    # PostgreSQL reports per-loop averages. Count visits at every node,
    # including intermediate records, rejected pairs and repeated lookups.
    rows = sum(
        (
            node["Actual Rows"]
            + node.get("Rows Removed by Filter", 0)
            + node.get("Rows Removed by Join Filter", 0)
            + node.get("Rows Removed by Index Recheck", 0)
        )
        * node["Actual Loops"]
        for node in nodes
    )
    buffers = sum(
        plan.get(field, 0)
        for field in (
            "Shared Hit Blocks",
            "Shared Read Blocks",
            "Local Hit Blocks",
            "Local Read Blocks",
            "Temp Read Blocks",
            "Temp Written Blocks",
        )
    )
    print(f"{word}: {keys:.0f} keys, {rows:.0f} row visits, {buffers} buffers")  # noqa: T201
    assert 0 < keys <= search._NAME_WINDOW
    # Rounded up from 1.5 times the measured visits and buffers.
    max_rows, max_buffers = {
        "kinase": (166_000, 8_700),  # 110,659 and 5,784
        "globulin": (248_000, 18_000),  # 164,852 and 11,901
    }[word]
    assert rows <= max_rows and buffers <= max_buffers, (rows, buffers, max_rows, max_buffers)


def _visible_result(name: str, size: int, target: Targets, got: Any) -> None:
    if name == "GET /admin/audit/":
        assert got.status_code == 200, (got.status_code, got.content[:1500])
        prefix = f"RUN-900{1 if size == 10 else 2}".encode()
        assert prefix in got.content and b"RUN-9003" not in got.content
    elif name == "GET /notebook-entries/{ref}/draft":
        assert len(got["body"]) == (4 if size == 10 else 200), got.keys()
    elif name == "GET /entities/{ref}/page":
        assert got["entity"]["id"] == str(target.tube), got.keys()
    elif name == "GET /entities/{ref}/page (assay plate)":
        assert len(got["entity"]["values"]["assignments"]) == min(size, 384)
    else:
        assert len(got["items"]) == min(size, PAGE_SIZE), (
            f"expected {min(size, PAGE_SIZE)} items, measured {len(got['items'])}"
        )
        assert bool(got["next_cursor"]) is (size > PAGE_SIZE)
        if name == "GET /entities/{ref}/request/lines":
            assert got["counts"]["expected"] == size

"""The first pages people open, timed in the database in a large deployment.

The shared performance seed with its archive project at ``rows`` records: a large
project, a quiet project of ten records beside it, and the protein the deployment's tubes
hold, which as many records refer to. ``make check-performance`` runs these reads on the
seed's 12,000-record archive, so each is known to answer, and the Scale workflow runs them
on a 100,000-record archive (``make check-scale-first-pages``) and holds each to its budget.
"""

from __future__ import annotations

import asyncio
import statistics
import time
import traceback
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from api_client import Api
from django.db import connection
from org_world import build_world
from performance_queries import PAGE_SIZE, Measurement, Targets, _json, _mcp, _targets, measure
from test_mcp import token_for

from iki_server.entities import counts
from iki_server.entities.models import Entity
from iki_server.samples import performance

if TYPE_CHECKING:
    from collections.abc import Callable
    from uuid import UUID

#: Timed requests per read, after one that warms caches and the connection.
RUNS = 3
#: How many times larger a deployment may grow and still count the quiet project: counting
#: it may plan to read at most this fraction of the most a count may read.
GROWTH = 10


@dataclass(frozen=True)
class Budget:
    """The median database time of a read's timed requests, in milliseconds."""

    milliseconds: int


#: Each read, in the large project, the quiet project, or across the deployment.
BUDGETS = {
    "GET /entities (large project)": Budget(300),
    "GET /entities (quiet project)": Budget(300),
    "POST /entities/search, the name every tube has (large project)": Budget(300),
    "POST /entities/search, the name every tube has (quiet project)": Budget(300),
    "POST /entities/search, a word in 1% of names (large project)": Budget(300),
    "GET /projects/{id}/folder-contents (large project)": Budget(300),
    "GET /projects/{id}/folder-contents (quiet project)": Budget(300),
    "GET /projects/{id}/notebook/entries (large project)": Budget(300),
    "GET /projects/{id}/notebook/entries (quiet project)": Budget(300),
    # The header counts nothing: its tabs' counts are the project's counts, read beside it.
    "GET /projects/{id}/page (large project)": Budget(50),
    "GET /projects/{id}/page (quiet project)": Budget(50),
    "GET /entities/counts (large project)": Budget(300),
    # A quiet project's records are counted, and as quickly, however large the deployment.
    "GET /entities/counts (quiet project)": Budget(100),
    "GET /projects/{id}/overview (large project)": Budget(300),
    "GET /projects/{id}/overview (quiet project)": Budget(100),
    "GET /projects/{id}/entities-page (large project)": Budget(300),
    "GET /projects/{id}/entities-page (quiet project)": Budget(300),
    "GET /entity-types": Budget(300),
    "GET /entities/{ref}/page (large project's tube)": Budget(300),
    "GET /entities/{ref}/page (large project's assay plate)": Budget(300),
    "GET /entities/{ref}/page (the shared protein)": Budget(300),
    "GET /notebook-entries/{ref}/draft (large project)": Budget(300),
    "GET /entities/{ref}/request/lines (large project)": Budget(300),
    "GET /runs (large project)": Budget(300),
    "GET /runs (quiet project)": Budget(300),
    "GET /admin/audit/ (large project)": Budget(300),
    "GET /admin/audit/ (quiet project)": Budget(100),
    "GET /admin/audit/ (quiet project, one person)": Budget(100),
    "GET /search, a common word": Budget(1_000),
    "MCP search_entities (large project)": Budget(300),
    "MCP list_runs (large project)": Budget(300),
    "MCP list_notebook_entries (large project)": Budget(300),
    "MCP list_notebook_entries (large project, title)": Budget(300),
}


@dataclass(frozen=True)
class Result:
    name: str
    budget: Budget
    samples: list[Measurement]

    @property
    def milliseconds(self) -> float:
        return statistics.median(sample.milliseconds for sample in self.samples)

    @property
    def over(self) -> bool:
        return self.milliseconds > self.budget.milliseconds

    def line(self) -> str:
        times = sorted(sample.milliseconds for sample in self.samples)
        queries = sorted({sample.queries for sample in self.samples})
        state = "over" if self.over else "within"
        return (
            f"{self.name}: {self.milliseconds:.1f} ms [{times[0]:.1f}–{times[-1]:.1f}] "
            f"in {'/'.join(map(str, queries))} SQL calls, {state} "
            f"{self.budget.milliseconds} ms"
        )


def check_first_pages(rows: int = performance.ARCHIVE.rows) -> None:
    began = time.perf_counter()

    def stage(message: str) -> None:
        print(f"First pages +{time.perf_counter() - began:.1f}s: {message}", flush=True)  # noqa: T201

    def loading(cohort: performance.Cohort) -> None:
        stage(f"Loading {cohort.label} ({cohort.rows:,})")

    stage("Preparing the lab")
    world = build_world("first-pages-")
    person = world.users["editor"]
    seed = performance.load(person, archive_rows=rows, progress=loading)
    stage("Checking the archive and collecting statistics")
    archive = Entity.objects.filter(owner_project=seed.archive, type=performance.TUBE)
    assert archive.count() == rows, f"The archive has {archive.count():,} tubes, not {rows:,}."
    with connection.cursor() as cursor:
        # As autovacuum leaves a deployment some time after a bulk load.
        cursor.execute("VACUUM (ANALYZE)")
    stage("Preparing first-page requests")
    large, quiet = _targets(seed.archive.pk), _targets(seed.pilot.pk)
    hub = Entity.objects.get(owner_project=seed.archive, type=performance.PROTEIN).pk
    api = Api(world.browser("editor"))
    auditor = world.browser("auditor")
    token = asyncio.run(token_for(world, scope="read"))
    names = {large.project: "Development stock", quiet.project: "Assay aliquot"}

    def answer(path: str, **query: Any) -> Callable[[], Any]:
        return lambda: _json(api.get(path, **query))

    def page(path: str, **query: Any) -> Callable[[], Any]:
        return lambda: _listed(_json(api.get(path, **query)))

    def counted(project: UUID, *, exact: bool) -> Callable[[], Any]:
        def invoke() -> Any:
            found = _json(api.get("/entities/counts", project=project))
            # Left out where counting would be slow (ADR 0176), never for a quiet project.
            assert not exact or found["total"] is not None, found
            return found

        return invoke

    def record(ref: UUID) -> Callable[[], Any]:
        return answer(f"/entities/{ref}/page")

    def search(project: UUID, q: str) -> Callable[[], Any]:
        body = {"project": str(project), "type": performance.TUBE, "q": q, "limit": PAGE_SIZE}
        return lambda: _listed(_json(api.post("/entities/search", body)))

    def audit(target: Targets, **query: str) -> Callable[[], Any]:
        def invoke() -> Any:
            response = auditor.get(
                "/admin/audit/", {"project": str(target.project), **query}, secure=True
            )
            assert response.status_code == 200, (response.status_code, response.content[:1500])
            return response

        return invoke

    def mcp(name: str, **arguments: Any) -> Callable[[], Any]:
        return lambda: _listed(asyncio.run(_mcp(token, name, **arguments)))

    reads: dict[str, Callable[[], Any]] = {}
    for where, target in (("large project", large), ("quiet project", quiet)):
        project = target.project
        reads |= {
            f"GET /entities ({where})": page(
                "/entities", project=project, type=performance.TUBE, limit=PAGE_SIZE
            ),
            f"POST /entities/search, the name every tube has ({where})": search(
                project, names[project]
            ),
            # As the web app asks for them.
            f"GET /projects/{{id}}/folder-contents ({where})": page(
                f"/projects/{project}/folder-contents", limit=50, sort="name"
            ),
            f"GET /projects/{{id}}/notebook/entries ({where})": page(
                f"/projects/{project}/notebook/entries", limit=50
            ),
            f"GET /projects/{{id}}/page ({where})": answer(f"/projects/{project}/page"),
            f"GET /entities/counts ({where})": counted(project, exact=target is quiet),
            f"GET /projects/{{id}}/overview ({where})": answer(f"/projects/{project}/overview"),
            f"GET /projects/{{id}}/entities-page ({where})": answer(
                f"/projects/{project}/entities-page"
            ),
            f"GET /runs ({where})": page("/runs", project=str(project), limit=PAGE_SIZE),
            f"GET /admin/audit/ ({where})": audit(target),
        }
    reads |= {
        "POST /entities/search, a word in 1% of names (large project)": search(
            large.project, "kinase"
        ),
        "GET /entity-types": page("/entity-types", limit=PAGE_SIZE),
        "GET /entities/{ref}/page (large project's tube)": record(large.tube),
        "GET /entities/{ref}/page (large project's assay plate)": record(large.plate),
        "GET /entities/{ref}/page (the shared protein)": record(hub),
        "GET /notebook-entries/{ref}/draft (large project)": answer(
            f"/notebook-entries/{large.notebook}/draft"
        ),
        "GET /entities/{ref}/request/lines (large project)": page(
            f"/entities/{large.request}/request/lines", limit=PAGE_SIZE
        ),
        "GET /admin/audit/ (quiet project, one person)": audit(quiet, person=person.email),
        # In every notebook entry's text, and the name of the smaller projects' tubes.
        "GET /search, a common word": lambda: _capped(_json(api.get("/search", q="aliquot"))),
        "MCP search_entities (large project)": mcp(
            "search_entities",
            project=str(large.project),
            type=performance.TUBE,
            q="kinase",
            limit=PAGE_SIZE,
        ),
        "MCP list_notebook_entries (large project, title)": mcp(
            "list_notebook_entries",
            project=str(large.project),
            q="Development batch",
            limit=PAGE_SIZE,
        ),
        "MCP list_runs (large project)": mcp(
            "list_runs", project=str(large.project), limit=PAGE_SIZE
        ),
        "MCP list_notebook_entries (large project)": mcp(
            "list_notebook_entries", project=str(large.project), limit=PAGE_SIZE
        ),
    }
    assert reads.keys() == BUDGETS.keys(), reads.keys() ^ BUDGETS.keys()

    print(f"First pages with a {rows:,}-record project:", flush=True)  # noqa: T201
    failures = []
    for name, invoke in reads.items():
        budget = BUDGETS[name]
        try:
            invoke()
            result = Result(name, budget, [measure(invoke) for _ in range(RUNS)])
        except Exception as error:
            detail = "".join(traceback.format_exception(error))
            failures.append(f"{name}: no valid answer to time ({detail})")
            continue
        print(result.line(), flush=True)  # noqa: T201
        if result.over:
            slowest = max(result.samples, key=lambda sample: sample.milliseconds).slowest
            failures.append(f"{result.line()}. Slowest: {slowest}")
    # In a deployment ten times this one, the quiet project is still counted, not left out
    # as too slow: a plan that reads every record would read ten times as many there.
    reads_at_most = counts.COUNT_MAX // GROWTH
    estimate = counts.rows_read(person, quiet.project)
    print(f"Counting the quiet project reads at most {estimate:,.0f} rows", flush=True)  # noqa: T201
    if estimate > reads_at_most:
        failures.append(
            f"Counting the quiet project reads {estimate:,.0f} rows by Postgres's estimate, "
            f"past {reads_at_most:,}: in a deployment {GROWTH} times this one, it wouldn't "
            "be counted."
        )
    assert not failures, "\n".join(failures)


def _listed(page: dict[str, Any]) -> dict[str, Any]:
    """A first page with something on it."""
    assert page["items"], page
    return page


def _capped(found: dict[str, Any]) -> dict[str, Any]:
    """Search everything with its records counted to the cap: "1,000+"."""
    (records,) = (group for group in found["groups"] if group["kind"] == "entities")
    assert (records["total"], records["more_than_total"]) == (1000, True), records
    return found

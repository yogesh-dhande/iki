"""Load test (ADR 0363): notebook search at a lab's size, its backfill and its pages.

One entry is made through Iki: ten sections over three numbered revisions, and a result
table whose four rows were captured into samples. ``IKI_SCALE_NOTEBOOK_ENTRIES`` copies of
it (100,000 by default) are loaded in bulk, as a restore loads them, across a hundred
projects: their snapshots, history, capture pins and samples, each copy with words and
values of its own. That is about a million sections and, at three scalar fields a row, 1.2
million captured scalar values.

Nothing indexes the copies as they load. The deployment rebuilds and verifies every projection
while people checkpoint entries beside it, and a sample of the projections is checked
against their snapshots and pins. Then readers search: phrases in one entry, in a hundred
and in all of them; a captured number, a date and a label; values that only unreadable
samples hold; the first page, later pages and a count. Selective and common pages have one
second at scale. A counted common phrase has 1.5 seconds.
``make check-scale-notebook-search`` runs it; a few hundred entries run with every check.
"""

import os
import statistics
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from itertools import cycle
from typing import Any

import pytest
from api_client import Api, seen
from browser import Response
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from org_world import World, build_world
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    make,
    prose,
    response,
    save,
)
from test_notebook_search import cells, samples, submit_table
from test_signatures import ready
from test_states import roles

from iki_server.entities import notebook_search, notebooks, search
from iki_server.entities.models import (
    NotebookCapture,
    NotebookCaptureRow,
    NotebookEdit,
    NotebookSearchDocument,
)
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.plugins import deploy

pytestmark = [pytest.mark.timing, pytest.mark.django_db(transaction=True)]

ENTRIES = int(os.environ.get("IKI_SCALE_NOTEBOOK_ENTRIES", "100000"))
#: Enough for every search the test makes, few enough for every check.
SMALL = 300
PROJECTS = 100
#: Captured rows in each entry's result table, each a sample of its own.
ROWS = 4
#: Run numbers recur every thousand entries: a run's phrase is in a hundred at scale.
RUNS = 1000
CHUNK = 20_000
LIMIT = 50
#: What a selective page may take at the server, at the median of a few tries.
BUDGET = 1.0
BASE_MS = 1_577_836_800_000

#: The template's own words, which each copy writes its own way: NB-000000 is the entry's
#: own reference, RUN-0000 its run's.
SECTIONS = [
    "Buffer exchange into PBS pH 7.4 on a desalting column before the stability pull.",
    "Formulation screen reference NB-000000; aliquots stored at 2-8 °C in glass vials.",
    "SEC-HPLC run RUN-0000 used a 30 minute isocratic method at 0.5 mL/min.",
    "Aggregation stayed below 2% high molecular weight species at every time point.",
    "Visual inspection: clear, colourless and essentially free of visible particles.",
    "Concentration by A280 with an extinction coefficient of 1.45 mL/(mg·cm).",
    "pH drifted by less than 0.1 units across the study.",
    "Sub-visible particles counted by flow imaging; no trend with storage time.",
    "Freeze-thaw arm: five cycles between -80 °C and room temperature.",
    "Next pull scheduled after the three month time point.",
]


def _uuid(variant: str) -> str:
    return (
        f"(lpad(to_hex({BASE_MS} + n), 12, '0') || '{variant}' || lpad(to_hex(n), 12, '0'))::uuid"
    )


ENTRY = _uuid("70a08000")


def entry_id(n: int) -> uuid.UUID:
    return uuid.UUID(f"{BASE_MS + n:012x}70a08000{n:012x}")


def result_expr(r: int) -> str:
    return _uuid(f"70b{r}8000")


def reference(n: int) -> str:
    return f"NB-{n:06d}"


def hundredths(n: int, r: int) -> int:
    """The n-th copy's r-th sample's purity above 50%, in hundredths, as ``fill`` writes it."""
    return (n * 7919 + r * 104729) % 4500


def purity(n: int, r: int) -> str:
    whole, part = divmod(5000 + hundredths(n, r), 100)
    return f"{whole}.{part:02d}".rstrip("0").rstrip(".")


def label(n: int, r: int) -> str:
    return f"QC-HOLD-{n:06d}" if r == ROWS - 1 and n % 10 == 0 else f"S-{n:06d}-{r}"


def _sql(statement: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall() if cursor.description else []


def _template(world: World) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """The entry every copy copies, made through Iki, and its captured samples in row order."""
    editor = Api(world.browser("editor"))
    entry = make(world, title="Formulation screen", body=[prose(t) for t in SECTIONS[:4]])
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    table = samples(
        *[
            cells(f"S-000000-{r}", float(purity(0, r)), 400, "Stability pull", "2024-01-01")
            for r in range(ROWS)
        ]
    )
    blocks = [*draft["body"], *(prose(t) for t in SECTIONS[4:8])]
    draft = response(save(editor, url, draft, [*blocks, {"kind": "table", "table": table}]))
    checkpoint(editor, url, draft)
    draft = response(editor.get(url + "/draft"))
    submit_table(editor, url, draft, draft["body"][-1]["block_id"])
    draft = response(editor.get(url + "/draft"))
    blocks = [*draft["body"], *(prose(t) for t in SECTIONS[8:])]
    checkpoint(editor, url, response(save(editor, url, draft, blocks)))
    rows = NotebookCaptureRow.objects.filter(capture__entity_id=entry["id"])
    order = {row["id"]: i for i, row in enumerate(table["rows"])}
    results = [r.entity_id for r in sorted(rows, key=lambda r: order[str(r.row_id)])]
    return uuid.UUID(entry["id"]), results


def _columns(table: str) -> dict[str, str]:
    """The table's columns that a copy writes, by their data type."""
    return dict(
        _sql(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s AND is_generated = 'NEVER' "
            "AND is_identity = 'NO' AND coalesce(column_default, '') NOT LIKE 'nextval%%' "
            "ORDER BY ordinal_position",
            [table],
        )
    )


def _worded(expr: str, kind: str) -> str:
    """``expr`` with the template's reference and run written as the n-th copy's."""
    text = f"{expr}::text" if kind in ("json", "jsonb") else expr
    worded = (
        f"replace(replace({text}, 'NB-000000', 'NB-' || lpad(n::text, 6, '0')), "
        f"'RUN-0000', 'RUN-' || lpad((n %% {RUNS})::text, 4, '0'))"
    )
    return f"({worded})::{kind}" if kind in ("json", "jsonb") else worded


def _copy(
    table: str,
    key: str,
    template: uuid.UUID,
    own: dict[str, str],
    lo: int,
    hi: int,
    *,
    worded: bool = False,
) -> None:
    """Copies ``n`` from ``lo`` to ``hi`` of the template's rows in ``table`` (those whose
    ``key`` is ``template``): ``own`` says what a copy writes of its own; a row's own UUID
    ``id`` is derived from the template's and n; text is worded as the copy's if asked."""
    columns = _columns(table)
    values = []
    for column, kind in columns.items():
        if column in own:
            values.append(own[column])
        elif column == "id" and kind == "uuid":
            values.append("md5(t.id::text || '/' || n)::uuid")
        elif worded and kind in ("text", "character varying", "json", "jsonb"):
            values.append(_worded(f't."{column}"', kind))
        else:
            values.append(f't."{column}"')
    names = ", ".join(f'"{c}"' for c in columns)
    _sql(
        f"INSERT INTO {table} ({names}) SELECT {', '.join(values)} "  # noqa: S608 - the test's own SQL
        f'FROM {table} t, generate_series(%s::bigint, %s::bigint) n WHERE t."{key}" = %s',
        [lo, hi, template],
    )


def fill(
    template: uuid.UUID,
    results: list[uuid.UUID],
    projects: list[Project],
    hidden: Project,
    entries: int,
) -> None:
    """``entries`` copies of the template entry, the n-th in project n mod 100, with its own
    samples. Every tenth copy's last sample is held in a project its readers can't read."""
    ids = "{" + ",".join(str(p.pk) for p in projects) + "}"
    project = f"('{ids}'::uuid[])[(n %% {len(projects)}) + 1]"
    title = "'Formulation screen ' || n"
    entry_own = {"id": ENTRY, "entity_id": ENTRY, "hrid": "'NBX-' || lpad(n::text, 7, '0')"}
    capture = "md5(t.capture_id::text || '/' || n)::uuid"
    entity = (
        "CASE t.entity_id "
        + " ".join(
            f"WHEN '{result}'::uuid THEN {result_expr(r)}" for r, result in enumerate(results)
        )
        + " END"
    )
    began = time.monotonic()
    with transaction.atomic():
        # Foreign keys and triggers aren't checked while copying, as when restoring: the
        # copies point where the template does, or at copies made in the same transaction.
        _sql("SET LOCAL session_replication_role = replica")
        for lo in range(1, entries + 1, CHUNK):
            hi = min(lo + CHUNK - 1, entries)
            for r, result in enumerate(results):
                on_hold = f"{r} = {ROWS - 1} AND n %% 10 = 0"
                held = f"CASE WHEN {on_hold} THEN '{hidden.pk}'::uuid ELSE {project} END"
                name = (
                    f"CASE WHEN {on_hold} THEN 'QC-HOLD-' || lpad(n::text, 6, '0') "
                    f"ELSE 'S-' || lpad(n::text, 6, '0') || '-{r}' END"
                )
                # The rule's value as Iki keeps it, with the copy's label for the template's.
                unique = f"replace(t.value, 'S-000000-{r}', {name})"
                values = {
                    "entity_id": result_expr(r),
                    "label": name,
                    "purity": f"50 + ((n * 7919 + {r} * 104729) %% 4500) / 100.0",
                    "due_on": "date '2024-01-01' + (n %% 1000)::integer",
                }
                _copy(
                    "iki_entity",
                    "id",
                    result,
                    {
                        "id": result_expr(r),
                        "hrid": f"'SM{r}X-' || lpad(n::text, 7, '0')",
                        "owner_project_id": held,
                    },
                    lo,
                    hi,
                )
                _copy("acme__protein_sample", "entity_id", result, values, lo, hi)
                _copy("acme__protein_sample__history", "entity_id", result, values, lo, hi)
                _copy(
                    "iki_entity_project",
                    "entity_id",
                    result,
                    {"entity_id": result_expr(r), "project_id": held},
                    lo,
                    hi,
                )
                _copy(
                    "iki_unique_value",
                    "entity_id",
                    result,
                    {
                        "entity_id": result_expr(r),
                        "value": unique,
                        "digest": f"sha256(convert_to({unique}, 'UTF8'))",
                        "project_id": held,
                    },
                    lo,
                    hi,
                )
                _copy("iki_revision", "entity_id", result, {"entity_id": result_expr(r)}, lo, hi)
            _copy("iki_entity", "id", template, entry_own | {"owner_project_id": project}, lo, hi)
            _copy(
                "iki__core_notebookentry",
                "entity_id",
                template,
                {"entity_id": ENTRY, "title": title},
                lo,
                hi,
            )
            _copy(
                "iki__core_notebookentry__history",
                "entity_id",
                template,
                {"entity_id": ENTRY, "title": title},
                lo,
                hi,
                worded=True,
            )
            _copy(
                "iki__core_notebookentry__body",
                "entity_id",
                template,
                {"entity_id": ENTRY},
                lo,
                hi,
                worded=True,
            )
            _copy(
                "iki_entity_project",
                "entity_id",
                template,
                {"entity_id": ENTRY, "project_id": project},
                lo,
                hi,
            )
            _copy("iki_revision", "entity_id", template, {"entity_id": ENTRY}, lo, hi)
            _copy(
                "iki_notebook_edit",
                "entity_id",
                template,
                {"entity_id": ENTRY},
                lo,
                hi,
                worded=True,
            )
            # The trigger is off for the copy. The order row travels with the
            # entry and its edit times, just as it does in a database restore.
            _copy(
                "iki_notebook_last_edit",
                "entity_id",
                template,
                {"entity_id": ENTRY, "project_id": project},
                lo,
                hi,
            )
            _copy("iki_notebook_capture", "entity_id", template, {"entity_id": ENTRY}, lo, hi)
            captures = list(
                NotebookCapture.objects.filter(entity_id=template).values_list("id", flat=True)
            )
            for each in captures:
                _copy(
                    "iki_notebook_capture_row",
                    "capture_id",
                    each,
                    {"capture_id": capture, "entity_id": entity},
                    lo,
                    hi,
                )
            print(f"copied {hi:,} entries in {time.monotonic() - began:.0f}s", flush=True)  # noqa: T201
        _sql("SET LOCAL session_replication_role = DEFAULT")
    for table in (
        "iki_entity",
        "iki_entity_project",
        "iki_revision",
        "iki_unique_value",
        "acme__protein_sample",
        "acme__protein_sample__history",
        "iki__core_notebookentry",
        "iki__core_notebookentry__history",
        "iki__core_notebookentry__body",
        "iki_notebook_edit",
        "iki_notebook_last_edit",
        "iki_notebook_capture",
        "iki_notebook_capture_row",
    ):
        _sql(f"VACUUM (ANALYZE) {table}")
    ((size,),) = _sql("SELECT pg_size_pretty(pg_database_size(current_database()))")
    print(f"the database is {size}", flush=True)  # noqa: T201


def _timed(call: Callable[[], Response]) -> tuple[float, Any]:
    """The median of five tries, after one to warm up; and what it answered."""
    answer = call()
    assert answer.status_code == 200, answer.content[:300]
    took = []
    for _ in range(5):
        began = time.perf_counter()
        again = call()
        took.append(time.perf_counter() - began)
        assert again.status_code == 200, again.content[:300]
    return statistics.median(took), answer.json()


def _ids(items: list[dict[str, Any]]) -> list[uuid.UUID]:
    return [uuid.UUID(item["id"]) for item in items]


def _page_statement(client: Api, body: dict[str, Any]) -> str:
    with CaptureQueriesContext(connection) as ran:
        answer = client.call("POST", "/entities/search", body)
    assert answer.status_code == 200, answer.content[:300]
    return next(q["sql"] for q in ran.captured_queries if "value_hits" in q["sql"])


def _explain(client: Api, body: dict[str, Any]) -> None:
    """Prints how the notebook match ran, as the search runs it (ADR 0103's settings)."""
    statement = _page_statement(client, body)
    with search.time_limit(), connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) {statement}")
        print("\n".join(row[0] for row in cursor.fetchall()))  # noqa: T201 - the report


def _check_page_work(client: Api, body: dict[str, Any], remaining: int) -> None:
    """Only hits past the cursor get a lookup, even if the planner expects very few."""
    statement = _page_statement(client, body)
    with search.time_limit(), connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {statement}")
        plan = cursor.fetchone()[0][0]["Plan"]

    def nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
        yield node
        for child in node.get("Plans", []):
            yield from nodes(child)

    # row_number assigns the distinct hits to batches before the visibility
    # lookup. Only the keys after the cursor, in the next entries, should
    # reach that step, even if the planner estimates one match. Earlier
    # hits used to join to all the remaining records and reject their product.
    ranked = [
        node["Actual Rows"] * node["Actual Loops"]
        for node in nodes(plan)
        if node["Node Type"] == "WindowAgg"
    ]
    # The name continuation has its own WindowAgg, idle on this fixture.
    assert [n for n in ranked if n] == [min(remaining, search._DOCUMENT_WINDOW)], ranked

    # The first batch fills the page here. Incremental Sort can request the
    # first row of the next batch to find the end of the first sort group.
    # Neither lookup should run for the rest of the matching documents. The
    # page's window reads the next entries' keys in one ordered scan.
    (window,) = (node for node in nodes(plan) if node.get("Subplan Name") == "CTE scope")
    keys = [node for node in nodes(window) if "Relation Name" in node]
    assert [node["Actual Loops"] for node in keys] == [1], keys
    for table in ("iki_notebook_search_document", "iki_notebook_edit"):
        checks = sum(
            node["Actual Loops"]
            for node in nodes(plan)
            if node.get("Relation Name") == table and all(node is not key for key in keys)
        )
        assert 0 < checks <= min(remaining, 2 * search._HIT_BATCH), (table, checks)


class Writer(threading.Thread):
    """Someone editing and checkpointing entries, one after another, until told to stop."""

    def __init__(self, world: World, entries: list[uuid.UUID]) -> None:
        super().__init__()
        self.api = Api(world.browser("editor"))
        self.entries = entries
        self.stop = threading.Event()
        self.took: list[float] = []
        self.written: list[uuid.UUID] = []
        self.errors: list[str] = []

    def run(self) -> None:
        try:
            for n, entry in enumerate(self.entries):
                if self.stop.is_set():
                    return
                url = f"/notebook-entries/{entry}"
                draft = self.api.get(url + "/draft").json()
                blocks = [*draft["body"], prose(f"Concurrent observation {n}")]
                saved = save(self.api, url, draft, blocks).json()
                began = time.perf_counter()
                done = self.api.post(
                    url + "/checkpoints",
                    {"edit": saved["edit"], "kind": "checkpoint"},
                    headers=seen(saved["revision"]),
                )
                self.took.append(time.perf_counter() - began)
                if done.status_code != 200:
                    self.errors.append(f"{entry}: {done.status_code} {done.content[:200]!r}")
                    return
                self.written.append(entry)
        finally:
            connection.close()


def _checkpoints(world: World, entries: Iterator[uuid.UUID], tries: int) -> float:
    """The median time a checkpoint of an edited entry takes."""
    api = Api(world.browser("editor"))
    took = []
    for _, entry in zip(range(tries), entries, strict=False):
        url = f"/notebook-entries/{entry}"
        draft = response(api.get(url + "/draft"))
        saved = response(save(api, url, draft, [*draft["body"], prose("Timed observation")]))
        began = time.perf_counter()
        checkpoint(api, url, saved)
        took.append(time.perf_counter() - began)
    return statistics.median(took)


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param(SMALL, id="small"),
        pytest.param(ENTRIES, id="scale", marks=pytest.mark.scale),
    ],
)
def test_notebook_search_at_a_labs_size(
    entries: int, monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests
) -> None:
    world: World = build_world()
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    projects = [
        Project.objects.create(team=world.team, name=f"Formulation {p:03d}")
        for p in range(PROJECTS)
    ]
    hidden = Project.objects.create(team=world.other_team, name="QC release holds")
    ProjectMembership.objects.bulk_create(
        [
            ProjectMembership(project=p, user=world.users["viewer"], role=ProjectRole.VIEWER)
            for p in projects
        ]
        + [
            ProjectMembership(project=p, user=world.users[name], role=role)
            for p in projects[:3]
            for name, role in (("editor", ProjectRole.EDITOR), ("admin", ProjectRole.ADMIN))
        ]
        + [
            ProjectMembership(
                project=projects[7], user=world.users["team_member"], role=ProjectRole.VIEWER
            )
        ]
    )
    for p in projects[:3]:
        choose(world, "author_signed", p)
    template, results = _template(world)
    fill(template, results, projects, hidden, entries)
    took: dict[str, float] = {}

    viewer = Api(world.browser("viewer"))
    sparse = entries // 2 + 1

    # The backfill, beside people checkpointing entries in three projects.
    written = [entry_id(n) for n in range(1, entries + 1) if n % PROJECTS < 3][
        :: max(1, entries // 3000)
    ]
    writer = Writer(world, written)
    began = time.monotonic()
    writer.start()
    try:
        deploy._check_notebook_search(rebuild=True)
    finally:
        writer.stop.set()
        writer.join()
    elapsed = time.monotonic() - began
    assert not writer.errors, writer.errors[:3]
    assert NotebookSearchDocument.objects.count() == entries + 1
    rate = (entries + 1) / elapsed
    beside = statistics.median(writer.took or [0]) * 1000
    print(  # noqa: T201 - the report
        f"rebuild and verify: {entries + 1:,} entries in {elapsed:.0f}s ({rate:.0f}/s), beside "
        f"{len(writer.written)} checkpoints taking {beside:.0f} ms at the median"
    )
    ((sections, values, scalars),) = _sql(
        "SELECT (SELECT count(*) FROM iki_notebook_search_passage), count(*), "
        "count(*) FILTER (WHERE scalar) FROM iki_notebook_search_value"
    )
    print(f"indexed {sections:,} sections and {values:,} values, {scalars:,} of them scalar")  # noqa: T201
    assert values >= entries * ROWS * 5
    checked = [entry_id(n) for n in (1, sparse, entries)] + writer.written[:20]
    for each in checked:
        assert notebook_search.verify(each), each

    project = str(projects[sparse % PROJECTS].pk)
    body = {"type": notebooks.ENTRY, "limit": LIMIT}
    selective: dict[str, tuple[dict[str, Any], set[uuid.UUID]]] = {
        "one entry's reference": ({"q": reference(sparse)}, {entry_id(sparse)}),
        "one entry's reference, in its project": (
            {"q": reference(sparse), "project": project},
            {entry_id(sparse)},
        ),
        "a run's phrase, in a hundred entries": (
            {"q": "RUN-0421"},
            {entry_id(n) for n in range(1, entries + 1) if n % RUNS == 421},
        ),
        "a sample's label": ({"q": label(sparse, 1)}, {entry_id(sparse)}),
        "a captured purity": (
            {"q": purity(sparse, 2)},
            {
                entry_id(n)
                for n in range(1, entries + 1)
                for r in range(ROWS)
                if hundredths(n, r) == hundredths(sparse, 2)
            },
        ),
        "a captured date": (
            {"q": "2024-03-15"},
            {entry_id(n) for n in range(1, entries + 1) if n % 1000 == 74},
        ),
        "values only unreadable samples hold": ({"q": "QC-HOLD"}, set()),
    }
    # Each measurement is independent except for walking consecutive pages.
    # Report every failure even when an earlier search times out.
    for name, (query, expected) in selective.items():
        with subtests.test(name):
            took[name], answer = _timed(
                partial(viewer.call, "POST", "/entities/search", body | query)
            )
            found = set(_ids(answer["items"]))
            assert found <= expected and len(found) == min(len(expected), LIMIT), name
            # A small fixture on a shared CI runner measures the runner's load.
            if entries > SMALL:
                assert took[name] <= BUDGET, name

    common = body | {"q": "buffer exchange into PBS"}
    phrase = "a phrase in every entry"
    cursor = None
    for page in range(1, min(10, entries // LIMIT) + 1):
        name = phrase if page == 1 else f"{phrase}, page {page}"
        request = common if page == 1 else common | {"cursor": cursor}
        cursor = None
        with subtests.test(name):
            took[name], answer = _timed(partial(viewer.call, "POST", "/entities/search", request))
            assert len(answer["items"]) == LIMIT
            if page * LIMIT < entries:
                assert answer["next_cursor"]
            cursor = answer["next_cursor"]
            assert took[name] <= 1.0, took[name]
        if not cursor:
            break

    # A synthetic cursor makes this independent of the first ten pages.
    position = entries * 9 // 10
    deep = search._encode((None, False), None, entry_id(position))
    later = common | {"cursor": deep}
    name = f"{phrase}, 90% of the way in"
    with subtests.test(name):
        took[name], answer = _timed(partial(viewer.call, "POST", "/entities/search", later))
        assert _ids(answer["items"])[0] == entry_id(position + 1)
        assert took[name] <= 1.0, took[name]

    with subtests.test("freshness on the opening page"), monkeypatch.context() as wide:
        wide.setattr(search, "_LINK_LIMIT", 0)
        _check_page_work(viewer, common, entries + 1)
    if entries == SMALL:
        # Exercise the wide plan even on the small fixture.
        with subtests.test("work past a deep cursor"), monkeypatch.context() as wide:
            wide.setattr(search, "_LINK_LIMIT", 0)
            _check_page_work(viewer, later, entries + 1 - position)

    name = f"{phrase}, counted"
    with subtests.test(name):
        took[name], everything = _timed(
            lambda: viewer.get("/search", q="buffer exchange into PBS", kind="entities")
        )
        assert took[name] <= 1.5, took[name]
        [group] = everything["groups"]
        total = entries + 1
        assert (group["total"], group["more_than_total"]) == (min(total, 1000), total > 1000)

    name = f"{phrase}, one project's list"
    with subtests.test(name):
        took[name], listed = _timed(
            lambda: viewer.get(
                f"/projects/{project}/notebook/entries", q="buffer exchange into PBS"
            )
        )
        assert listed["items"]

    # Two letters have no trigram to look up: a project's search reads its sections, and a
    # search of every project reads whole values, titles and IDs.
    name = "two letters, in one project"
    with subtests.test(name):
        took[name], answer = _timed(
            partial(viewer.call, "POST", "/entities/search", body | {"q": "pH", "project": project})
        )
        theirs = sum(1 for n in range(1, entries + 1) if n % PROJECTS == sparse % PROJECTS)
        assert len(answer["items"]) == min(theirs, LIMIT)

    name = "two letters, in every project"
    with subtests.test(name):
        took[name], answer = _timed(
            partial(viewer.call, "POST", "/entities/search", body | {"q": "pH"})
        )
        assert answer["items"] == []

    # Someone in one project of the hundred: the other projects' matches are left out.
    member = Api(world.browser("team_member"))
    elsewhere = sparse if sparse % PROJECTS != 7 else sparse + 1
    name = "another project's reference, for someone in one project"
    with subtests.test(name):
        took[name], answer = _timed(
            lambda: member.call("POST", "/entities/search", body | {"q": reference(elsewhere)})
        )
        assert answer["items"] == []

    name = f"{phrase}, for someone in one project"
    with subtests.test(name):
        took[name], answer = _timed(lambda: member.call("POST", "/entities/search", common))
        mine = {entry_id(n) for n in range(7, entries + 1, PROJECTS)}
        assert set(_ids(answer["items"])) <= mine and answer["items"]

    with subtests.test("plan for one entry's reference"):
        _explain(viewer, body | {"q": reference(sparse)})
    with subtests.test("plan for a phrase in every entry"):
        _explain(viewer, common)

    # Time indexing inside each real checkpoint. A checkpoint without its search
    # document is rejected before commit.
    index = notebook_search.index
    indexing: list[float] = []

    def timed_index(edits: Sequence[NotebookEdit]) -> dict[uuid.UUID, int]:
        began = time.perf_counter()
        published = index(edits)
        indexing.append(time.perf_counter() - began)
        return published

    monkeypatch.setattr(notebook_search, "index", timed_index)
    pool = cycle(entry_id(n) for n in range(1, entries + 1) if n % PROJECTS < 3)
    with subtests.test("a checkpoint"):
        took["a checkpoint"] = _checkpoints(world, pool, 7)
        assert len(indexing) == 7
        took["indexing within a checkpoint"] = statistics.median(indexing)

    for name, seconds in took.items():
        print(f"{name}: {seconds * 1000:.0f} ms")  # noqa: T201 - the load test's report

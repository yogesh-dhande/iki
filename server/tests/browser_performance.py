"""The web app's performance on the shared large seed (ADR 0381): a real server over a
deployment of first-party plugins, the seed loaded, and what a page measures of itself.

A page's timings are the browser's own: Event Timing for how soon each interaction is
painted (INP's measure), Long Tasks for what holds the main thread, and the page's own
clock (``performance.now()``, from its navigation's start) for when its content is
painted. Chromium has all three; the other engines run the same flows for correctness.
"""

from __future__ import annotations

import json
import os
import secrets
import statistics
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg
from django.conf import settings
from playwright.sync_api import Error as PlaywrightError
from psycopg import sql

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Frame, Page, Request
    from real_server import Server

#: Budgets (ADR 0381). Responsiveness: each interaction's next paint, INP's "good".
INTERACTION_BUDGET_MS = 200.0
#: Load: a page's main content painted and the main thread free to answer.
LOAD_BUDGET_MS = 1_000.0
#: The pages held to less (ADR 0445): the record list, opened again, asks for its first
#: page as soon as it knows the project and the installed types.
LOAD_BUDGETS_MS = {"Record list (33,000 records)": 660.0}
#: Main thread: no task holds it longer than this while a person works on the page.
LONG_TASK_BUDGET_MS = 200.0
#: The quiet a page's main thread has to keep, after its content is painted, for the page
#: to count as usable (no long task starts within it).
QUIET_MS = 300.0
#: The timed runs of each flow; a budget holds for their median.
RUNS = 3
#: The type catalogue (ADR 0438): what a page opened in a browser that holds the current
#: catalogue receives of it, in bytes on the wire. It revalidates its copy instead.
CATALOGUE_AGAIN_BYTES = 0
#: A first visit to the record list, with nothing cached, over a slow link (ADR 0438):
#: its time to usable.
SLOW_LINK_BUDGET_MS = 2_000.0
#: That link, as a VPN or a site's line to a hosted deployment: 20 Mbit/s down and
#: 10 up, with 40 ms between a request and its response.
SLOW_LINK = {
    "offline": False,
    "latency": 40,
    "downloadThroughput": 20_000_000 / 8,
    "uploadThroughput": 10_000_000 / 8,
}

#: Native median on the test VM for the same fixed work as the notebook check.
NATIVE_CPU_MS = 25.0
#: Observed on the test VM at the original 4× slowdown.
NOTEBOOK_CPU_TARGET_MS = 104.0
#: How far from the target a calibrated CPU may be, as a fraction of it.
CPU_TOLERANCE = 0.1
#: How many slowdowns a calibration tries, and the most it asks Chromium for.
CALIBRATION_TRIES = 8
MAX_CPU_RATE = 20.0
#: How many times the notebook is timed on a CPU that has to match before and after it.
CPU_ATTEMPTS = 6
#: Allowed only on GitHub's hosted runners (scripts/ci/pytest_gate_skips.py).
CPU_UNSTEADY = "This machine's CPU couldn't be held at the notebook check's reference speed"

# Fixed work on the renderer thread with one warm-up and five timed rounds. Return
# the state too, so the optimizer has to keep the work that produced it.
_CPU_BENCHMARK = """() => {
  const table = new Uint32Array(4096);
  let state = 1;
  function work() {
    for (let i = 0; i < 2_500_000; i++) {
      const slot = i & 4095;
      state = (Math.imul(state ^ table[slot], 1664525) + 1013904223) | 0;
      table[slot] = state;
    }
  }
  work();
  const times = Array.from({length: 5}, () => {
    const start = performance.now();
    work();
    return performance.now() - start;
  });
  return [times, state];
}"""


#: The person the seed is loaded for.
EMAIL = "performance.lead@example.org"
#: The first-party plugins the seed's types and the plasmid are from, with what they need.
INSTALLED = ("plate_assays", "protein", "plasmid")
#: A lentiviral vector with its feature table (server/tests/data/plasmids).
VECTOR = Path(__file__).parent / "data" / "plasmids" / "LT009457.1.gb"

#: What each page measures of itself, installed before its own scripts run.
OBSERVE = """(() => {
  if (window.__perf) return;
  const perf = { events: [], longTasks: [], frames: [], ready: null };
  Object.defineProperty(window, "__perf", { value: perf });
  const watch = (type, options, keep) => {
    try {
      new PerformanceObserver((list) => list.getEntries().forEach(keep)).observe({
        type,
        buffered: true,
        ...options,
      });
    } catch {
      // This engine doesn't time this.
    }
  };
  watch("event", { durationThreshold: 16 }, (e) =>
    perf.events.push({
      name: e.name,
      start: e.startTime,
      duration: e.duration,
      interaction: e.interactionId || 0,
    }),
  );
  watch("longtask", {}, (e) => perf.longTasks.push({ start: e.startTime, duration: e.duration }));
  watch("long-animation-frame", {}, (e) =>
    perf.frames.push({
      start: e.startTime,
      duration: e.duration,
      scripts: (e.scripts || [])
        .slice()
        .sort((a, b) => b.duration - a.duration)
        .slice(0, 3)
        .map((s) => {
          const name = s.sourceFunctionName || s.invoker;
          const source = s.sourceURL
            ? ` at ${s.sourceURL.split("/").at(-1)} offset ${s.sourceCharPosition}`
            : "";
          return `${name} (${Math.round(s.duration)} ms)${source}`;
        }),
    }),
  );
})();"""

#: Resolves once every entry the page's last frames made has reached its observers.
SETTLED = """() => new Promise((done) =>
  requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 100))))"""


@dataclass(frozen=True)
class Seeded:
    """The served seed: the server, the person's session, and the records the checks open."""

    server: Server
    session: str
    pages: dict[str, str]


# --- The seed, served ---------------------------------------------------------------------


def vector_features() -> tuple[str, list[dict[str, Any]]]:
    """pLenti6-V5-Puro's bases and its single-span features, as the DNA plugin keeps them."""
    from Bio import SeqIO
    from Bio.SeqFeature import SimpleLocation

    record = SeqIO.read(VECTOR, "genbank")  # type: ignore[no-untyped-call]
    features = []
    for feature in record.features:
        location = feature.location
        if feature.type == "source" or not isinstance(location, SimpleLocation):
            continue
        qualifiers = feature.qualifiers
        name = next(
            (
                qualifiers[key][0]
                for key in ("label", "gene", "product", "note")
                if key in qualifiers
            ),
            feature.type,
        )
        features.append(
            {
                "type": feature.type,
                "name": name[:200],
                "start": int(location.start) + 1,
                "end": int(location.end),
                "strand": {1: "forward", -1: "reverse"}.get(location.strand or 0, "none"),
            }
        )
    return str(record.seq).upper(), features


def seed() -> None:
    """Loads the seed for :data:`EMAIL` with a plasmid of its own, and prints, as JSON, a
    session for them and the paths of the pages the checks open. Run in the deployment's
    own process (``browser_performance.seeded``)."""
    from django.test import Client
    from django.utils import timezone

    from iki_server.accounts.models import User
    from iki_server.entities import notebooks, services
    from iki_server.entities.models import Entity
    from iki_server.samples import performance
    from iki_server.setup.models import Installation

    Installation.objects.update_or_create(
        pk=1,
        defaults={"organization_name": "Example Bio", "setup_completed_at": timezone.now()},
    )
    person = User.objects.create_user(EMAIL, "Performance Lead")
    loaded = performance.load(person)
    screen, archive = loaded.screen, loaded.archive
    bases, features = vector_features()
    created = services.create(
        person,
        "iki/dna.DNASequence",
        screen,
        {
            "name": "pLenti6-V5-Puro",
            "bases": bases,
            "topology": "circular",
            "accession": "LT009457.1",
            "features": features,
        },
    ).entity
    dna = Entity.objects.get(pk=created.pk)
    plasmid = Entity.objects.get(
        pk=services.create(
            person, "iki/plasmid.Plasmid", screen, {"sequence": str(dna.entry_id)}
        ).entity.pk
    )

    def newest(project: Any, type_name: str, **values: Any) -> str:
        """The HRID of the newest record of ``type_name`` with ``values``."""
        records = list(
            Entity.objects.filter(owner_project=project, type=type_name).order_by("-created_at")[:5]
        )
        current = services.current_values_of(records)
        for record in records:
            if all(current[record.pk].get(k) == v for k, v in values.items()):
                return str(record.hrid)
        raise AssertionError(f"No {type_name} in {project.name} has {values}")

    deepest = Entity.objects.filter(owner_project=archive, type=notebooks.ENTRY)
    long_entry = deepest.order_by("-revision").values_list("hrid", flat=True)[0]
    plate = newest(screen, performance.PLATE, name="Assay validation plate")
    request = newest(screen, performance.REQUEST, title="Assay validation shipment")
    client = Client()
    client.force_login(person)
    pages = {
        "records": f"/projects/{archive.slug}/entities/",
        "notebook entry": f"/entities/{long_entry}/",
        "record history": f"/entities/{long_entry}/history/",
        "audit trail": f"/entities/{long_entry}/audit/",
        "plate": f"/entities/{plate}/",
        "request lines": f"/entities/{request}/",
        "runs": f"/projects/{archive.slug}/runs/",
        "plasmid": f"/entities/{plasmid.hrid}/",
        "sequence": f"/entities/{dna.hrid}/",
    }
    print(  # noqa: T201 - the parent reads it
        json.dumps({"session": client.cookies[settings.SESSION_COOKIE_NAME].value, "pages": pages})
    )


@contextmanager
def app_role(database: str, installed: Path) -> Iterator[tuple[str, str]]:
    """A least-privileged role for the server, granted as the migrate Job grants one."""
    from test_plugin_migrations import django

    name, password = f"iki_perf_{secrets.token_hex(4)}", secrets.token_urlsafe(16)
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)
            )
        )
    try:
        granted = django(
            installed,
            database,
            "-m",
            "django",
            "grant_app_privileges",
            "--operator",
            "Ada",
            "--role",
            name,
        )
        assert granted.returncode == 0, granted.stdout + granted.stderr
        yield name, password
    finally:
        with psycopg.connect(database, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
            connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


@contextmanager
def seeded(postgres_url: str, workdir: Path, s3_endpoint: str, s3_bucket: str) -> Iterator[Seeded]:
    """The browser deployment with one web process."""
    from real_server import manage, serve

    with (
        deployment(postgres_url, workdir, s3_endpoint, s3_bucket) as (env, session, pages),
        serve(env) as server,
    ):
        manage("setup_storage", env=env)
        yield Seeded(server, session, pages)


@contextmanager
def deployment(
    postgres_url: str, workdir: Path, s3_endpoint: str, s3_bucket: str
) -> Iterator[tuple[dict[str, str], str, dict[str, str]]]:
    """The browser seed, plugins, static files and least-privileged app environment."""
    # Imported here: the deployment's own process imports this module for `seed`.
    from conftest import S3_ACCESS_KEY, S3_SECRET_KEY
    from first_party_dependencies import PLUGINS, build_order
    from real_server import manage, server_env
    from test_plugin_migrations import django, iki, migrate, private_database, sync

    with private_database(postgres_url) as database:
        installed = workdir / "plugins"
        plugins = build_order(*(PLUGINS / name for name in INSTALLED))
        built = iki("plugin", "build", *plugins, "--output", installed, cwd=PLUGINS)
        assert built.returncode == 0, built.stdout + built.stderr
        migrate(installed, database)
        sync(installed, database)
        loaded = django(
            installed,
            database,
            "-c",
            "import django; django.setup(); from browser_performance import seed; seed()",
        )
        assert loaded.returncode == 0, loaded.stdout + loaded.stderr
        said = json.loads(loaded.stdout.strip().splitlines()[-1])
        # As autovacuum would have by the time a lab works on it.
        with psycopg.connect(database, autocommit=True) as connection:
            connection.execute("ANALYZE")
        with app_role(database, installed) as role:
            user, password = role
            parts = urlsplit(database)
            netloc = f"{quote(user)}:{quote(password)}@{parts.hostname}:{parts.port}"
            path = os.pathsep.join(p for p in (str(installed), os.environ.get("PYTHONPATH")) if p)
            env = server_env(
                role,
                workdir / "static",
                IKI_SECRET_KEY=settings.SECRET_KEY,
                PYTHONPATH=path,
                IKI_FILES_BUCKET=s3_bucket,
                IKI_FILES_PREFIX=f"performance-{secrets.token_hex(4)}",
                IKI_FILES_ENDPOINT_URL=s3_endpoint,
                IKI_COMPUTE_FILE=os.environ["IKI_COMPUTE_FILE"],
                AWS_ACCESS_KEY_ID=S3_ACCESS_KEY,
                AWS_SECRET_ACCESS_KEY=S3_SECRET_KEY,
                IKI_ALLOW_LOCAL_PLUGINS="true",
            )
            env["IKI_DATABASE_URL"] = urlunsplit(parts._replace(netloc=netloc))
            env["IKI_PUBLIC_URL"] = f"http://127.0.0.1:{env['IKI_PORT']}"
            manage("collectstatic", "--noinput", env=env)
            yield env, said["session"], said["pages"]


# --- What a page measures -----------------------------------------------------------------


@dataclass
class Measured:
    """A flow's measurements, each by what a failure would name it."""

    #: Each interaction's slowest next paint, in ms.
    interactions: dict[str, float] = field(default_factory=dict)
    #: Each page's, or new content's, time to usable, in ms.
    loads: dict[str, float] = field(default_factory=dict)
    #: The longest task during each interaction, in ms, with the scripts it ran.
    long_tasks: dict[str, tuple[float, str]] = field(default_factory=dict)
    #: What each bounded list or grid rendered, against its bound.
    rendered: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: The bytes of the type catalogue each page opened received on the wire.
    catalogue: dict[str, int] = field(default_factory=dict)


def lists_types(value: Any) -> bool:
    """Whether a response holds a list of type descriptions: the catalogue, or part of it.
    One type's description, as a record's page has its own, isn't the catalogue."""
    if isinstance(value, list):
        return any(isinstance(v, dict) and "values_schema" in v for v in value) or any(
            lists_types(v) for v in value
        )
    if isinstance(value, dict):
        return any(lists_types(v) for v in value.values())
    return False


CATALOGUE_PATH = "/api/v1/entity-types"


def catalogue_bytes(request: Request) -> int:
    """What ``request`` received of the type catalogue on the wire: its whole body, if
    that lists types. A copy revalidated with 304 Not Modified receives none.

    Read when the request finishes: the browser drops the bodies of a document's
    requests once the next navigation replaces it. A catalogue request whose body is
    gone all the same counts in full, so a lost body can't make a page look cheaper."""
    if request.method != "GET" or not urlsplit(request.url).path.startswith("/api/"):
        return 0
    response = request.response()
    received = request.sizes()["responseBodySize"]
    if response is None or response.status != 200 or received <= 0:
        return 0
    try:
        body = response.body()
    except PlaywrightError:
        return received if urlsplit(request.url).path.startswith(CATALOGUE_PATH) else 0
    if b'"values_schema"' not in body or not lists_types(json.loads(body)):
        return 0
    return received


def quiet_after(ready: float, tasks: list[dict[str, Any]]) -> float:
    """End of the last long task before the first quiet interval after paint."""
    usable = ready
    for task in sorted(tasks, key=lambda t: t["start"]):
        if task["start"] < usable + QUIET_MS and task["start"] + task["duration"] > usable:
            usable = task["start"] + task["duration"]
    return usable


class Watched:
    """A page whose loads and interactions are measured into :class:`Measured`. Times are
    by the page's own clock: ms since its navigation started. With ``catalogue``, what it
    receives of the type catalogue too, by the page it opened."""

    def __init__(self, page: Page, measured: Measured, *, catalogue: bool = False) -> None:
        self.page = page
        self.measured = measured
        self._received: list[int] = []
        self._visit: str | None = None
        if catalogue:
            page.on("requestfinished", lambda r: self._received.append(catalogue_bytes(r)))

    def take(self) -> None:
        """Counts what the requests finished since the last count received of the type
        catalogue, for the page opened last."""
        received = sum(self._received)
        self._received.clear()
        if self._visit is None:
            return
        self.measured.catalogue[self._visit] = (
            self.measured.catalogue.get(self._visit, 0) + received
        )

    def clock(self) -> float:
        value: float = self.page.evaluate("performance.now()")
        return value

    def settle(self) -> None:
        self.page.evaluate(SETTLED)

    def open(self, name: str, path: str, ready: str) -> None:
        """Navigates to ``path``; its load ends when ``ready`` holds and the page is usable."""
        self.take()
        self.page.goto(path, wait_until="commit")
        self._visit = name
        self.measured.loads[name] = self.usable_after(self.painted(ready))
        self.take()

    def act[T](
        self,
        name: str,
        action: Callable[[], T],
        *,
        ready: str | None = None,
        frame: Frame | Callable[[], Frame] | None = None,
        loaded: str | None = None,
    ) -> T:
        """Does ``action`` as a person would and measures its interactions and the longest
        task they caused. With ``ready``, the content it brings (in ``frame``, if it's
        there) is a load named ``loaded``, timed from the action."""
        since = self.clock()
        result = action()
        if ready is not None:
            within = frame() if callable(frame) else frame
            shown = self.painted(ready, within) if within else self.painted(ready)
            self.measured.loads[loaded or name] = self.usable_after(shown) - since
        self.measured.interactions[name] = max(
            self.measured.interactions.get(name, 0.0), self.worst_interaction(since)
        )
        longest = self.longest_task(since)
        if longest[0] >= self.measured.long_tasks.get(name, (0.0, ""))[0]:
            self.measured.long_tasks[name] = longest
        self.take()
        return result

    def count(self, name: str, selector: str, bound: int) -> None:
        """How many of ``selector`` the page has rendered, against ``bound``."""
        self.measured.rendered[name] = (self.page.locator(selector).count(), bound)

    def painted(self, predicate: str, frame: Frame | None = None, timeout: float = 30_000) -> float:
        """Waits for ``predicate`` (a JS function of no arguments) to hold as a frame is
        drawn, and gives this page's clock then: when that content was first painted. In
        a component's ``frame``, its clock is converted to this page's."""
        target = frame or self.page
        handle = target.wait_for_function(
            f"() => ({predicate})() && performance.timeOrigin + performance.now()",
            polling="raf",
            timeout=timeout,
        )
        at: float = handle.json_value()
        origin: float = self.page.evaluate("performance.timeOrigin")
        return at - origin

    def worst_interaction(self, since: float) -> float:
        """The slowest interaction since ``since``: its Event Timing duration, from the
        input to the next paint after its handlers, as INP takes it. An interaction painted
        within 16 ms has no entry."""
        self.settle()
        events: list[dict[str, Any]] = self.page.evaluate("window.__perf.events")
        worst: dict[int, float] = {}
        for event in events:
            if event["interaction"] and event["start"] >= since:
                key = event["interaction"]
                worst[key] = max(worst.get(key, 0.0), event["duration"])
        return max(worst.values(), default=0.0)

    def longest_task(self, since: float) -> tuple[float, str]:
        """The longest task since ``since``, and the scripts its frame spent longest in."""
        self.settle()
        tasks: list[dict[str, Any]] = self.page.evaluate("window.__perf.longTasks")
        frames: list[dict[str, Any]] = self.page.evaluate("window.__perf.frames")
        found = [t for t in tasks if t["start"] + t["duration"] >= since]
        if not found:
            return 0.0, ""
        task = max(found, key=lambda t: t["duration"])
        end = task["start"] + task["duration"]
        scripts = [
            script
            for frame in frames
            if frame["start"] <= end and frame["start"] + frame["duration"] >= task["start"]
            for script in frame["scripts"]
        ]
        return float(task["duration"]), ", ".join(scripts[:3]) or "no script attribution"

    def usable_after(self, ready: float) -> float:
        """When the page could answer a person: once ``ready`` (its content painted), at
        the end of the last long task to start before its main thread is then quiet for
        :data:`QUIET_MS`. Engines without Long Tasks are usable once ready."""
        while True:
            tasks: list[dict[str, Any]] = self.page.evaluate("window.__perf.longTasks")
            usable = quiet_after(ready, tasks)
            wait = usable + QUIET_MS - self.clock()
            if wait > 0:
                self.page.wait_for_timeout(wait + 20)
                continue
            self.settle()
            if len(self.page.evaluate("window.__perf.longTasks")) == len(tasks):
                return usable


@dataclass(frozen=True)
class CPUCalibration:
    baseline_ms: float
    rate: float
    effective_ms: float

    @property
    def slow_enough(self) -> bool:
        """At least as slow as the target, so what's within its budget here is there too."""
        return self.effective_ms >= NOTEBOOK_CPU_TARGET_MS * (1 - CPU_TOLERANCE)

    @property
    def too_slow(self) -> bool:
        """Slower than the target, so what's over its budget here may not be there."""
        return self.effective_ms > NOTEBOOK_CPU_TARGET_MS * (1 + CPU_TOLERANCE)

    def __str__(self) -> str:
        return (
            f"CPU calibration measured a median of {self.baseline_ms:.1f} ms at native speed "
            f"and {self.effective_ms:.1f} ms at {self.rate:.2f}× CDP slowdown "
            f"(target {NOTEBOOK_CPU_TARGET_MS:.1f} ms ± {CPU_TOLERANCE:.0%}, "
            f"5 rounds per sample)."
        )


def measure_cpu(browser: Browser, rate: float) -> float:
    """The benchmark's median on a blank page of its own, slowed ``rate`` times."""
    page = browser.new_page()
    try:
        page.context.new_cdp_session(page).send("Emulation.setCPUThrottlingRate", {"rate": rate})
        times, _checksum = page.evaluate(_CPU_BENCHMARK)
        return median_of(times)
    finally:
        page.close()


def calibrate_cpu(measure: Callable[[float], float]) -> CPUCalibration:
    """The slowdown at which ``measure`` takes the target time, or the last one tried.
    Chromium's rate is nominal: a machine can slow down by less than it says, or by a
    different amount each time, so each rate is measured and corrected until one holds."""
    rate = 1.0
    baseline = measured = measure(rate)
    calibration = CPUCalibration(baseline, rate, measured)
    for _ in range(CALIBRATION_TRIES):
        if calibration.slow_enough and (rate == 1 or not calibration.too_slow):
            break
        rate = min(MAX_CPU_RATE, max(1.0, rate * NOTEBOOK_CPU_TARGET_MS / measured))
        measured = measure(rate)
        calibration = CPUCalibration(baseline, rate, measured)
    return calibration


def median_of(runs: list[float]) -> float:
    return float(statistics.median(runs))


def load_budget_ms(name: str, cpu_ms: float, *, slow_link: bool = False) -> float:
    """A first visit gets the full page budget for CPU work, plus a fixed link allowance."""
    scale = max(1.0, cpu_ms / NATIVE_CPU_MS)
    if slow_link:
        return LOAD_BUDGET_MS * scale + (SLOW_LINK_BUDGET_MS - LOAD_BUDGET_MS)
    return LOAD_BUDGETS_MS.get(name, LOAD_BUDGET_MS) * scale


def over_budget(kind: str, budget: float, runs: dict[str, list[float]]) -> list[str]:
    """Each measurement whose median of its runs is over ``budget``, as a failure says it."""
    return [
        f"{name}: {kind} {median_of(values):.0f} ms is over its {budget:.0f} ms budget "
        f"(median of {', '.join(f'{v:.0f}' for v in values)} ms)"
        for name, values in runs.items()
        if median_of(values) > budget
    ]

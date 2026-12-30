"""A local load test with the chart's production web and task settings.

Two web processes and one runner share the node CPUs. Each signed-in editor
stays on one web process, repeats three first pages in a warm browser and
works at their own pace. Stagger arrivals so a round measures sustained work.
The database, object store and Chromium run outside the pod limits.
"""

import asyncio
import json
import math
import os
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit
from uuid import UUID

import django
import yaml
from asgiref.sync import sync_to_async
from browser_performance import OBSERVE, QUIET_MS, RUNS, SETTLED, quiet_after
from capped_server import capped_server
from django.conf import settings
from django.db import connections
from django.test import Client
from host_containers import HostContainer, free_ports
from playwright.async_api import Browser, Page, Request, Response, async_playwright
from real_server import answer
from ui_flows import FOUND, GRID_READY, NOTEBOOK_READY, RUNS_READY, TUBE

THINK = 6  # seconds reading after each page and its action
VISITS = {"records": GRID_READY, "runs": RUNS_READY, "notebook entry": NOTEBOOK_READY}


@dataclass(frozen=True)
class Reader:
    user: UUID
    session: str = field(repr=False)
    pages: dict[str, str]


def readers(pages: dict[str, str], count: int) -> list[Reader]:
    from iki_server.accounts.models import User
    from iki_server.entities import notebooks, services
    from iki_server.entities.models import Entity
    from iki_server.org.models import Project, ProjectMembership, ProjectRole
    from iki_server.samples import performance

    project = Project.objects.get(pk=performance.ARCHIVE.project_id)
    result = []
    for i in range(count):
        person = User.objects.create_user(f"editor{i}@example.test", f"Editor {i}")
        ProjectMembership.objects.create(
            project=project,
            user=person,
            role=ProjectRole.EDITOR,
            added_by=project.created_by,
        )
        entry = services.create(
            person,
            notebooks.ENTRY,
            project,
            {"title": f"Experiment {i}", "body": performance._body(100)},
        ).entity
        assert isinstance(entry, Entity)
        client = Client()
        client.force_login(person)
        result.append(
            Reader(
                person.pk,
                client.cookies[settings.SESSION_COOKIE_NAME].value,
                {**pages, "notebook entry": f"/entities/{entry.hrid}/"},
            )
        )
    assert len({r.session for r in result}) == len({r.user for r in result}) == count
    return result


@dataclass
class Pod:
    runner: HostContainer
    url: str

    def cpu(self) -> int:
        """Cumulative CPU microseconds for all processes and threads in the pod."""
        rc, data = self.runner.exec(["cat", "/sys/fs/cgroup/cpu.stat"])
        assert rc == 0, data
        return int(dict(line.split() for line in data.splitlines())[b"usage_usec"])


@contextmanager
def node(cores: int) -> Iterator[list[Pod]]:
    """Half the production replicas. CPU requests set weights on the shared CPUs."""
    helm = Path("deploy/helm")
    chart = yaml.safe_load((helm / "iki/values.yaml").read_text())
    prod = yaml.safe_load((helm / "values-production.yaml").read_text())
    assert (prod["web"]["replicas"], prod["tasks"]["replicas"]) == (4, 2)
    available = sorted(os.sched_getaffinity(0))
    assert 1 <= cores < len(available)
    cpus = ",".join(map(str, available[:cores]))
    pods = []
    with ExitStack() as stack:
        for name, port in zip(("web", "web", "tasks"), free_ports(3), strict=True):
            url = f"http://127.0.0.1:{port}"
            env = dict(os.environ, IKI_PORT=str(port), IKI_PUBLIC_URL=url)
            base = chart[name]["resources"]
            overlay = prod[name].get("resources", {})
            limits = base["limits"] | overlay.get("limits", {})
            assert limits == {"memory": "1Gi"}
            requests = base["requests"] | overlay.get("requests", {})
            cpu = str(requests["cpu"])
            millicores = int(cpu[:-1]) if cpu.endswith("m") else 1000 * int(cpu)
            shares = millicores * 1024 // 1000
            command = ["serve"]
            if name == "tasks":
                concurrency = chart["tasks"]["concurrency"]
                env["IKI_DB_POOL_MAX_SIZE"] = str(concurrency + 3)
                command = ["tasks", "--concurrency", str(concurrency), "--health-port", str(port)]
            runner = stack.enter_context(
                capped_server(
                    env,
                    command,
                    limit=1024**3,
                    cpus=cpus,
                    shares=shares,
                    deployment=Path(env["IKI_STATIC_ROOT"]).parent,
                )
            )
            config = runner.get_wrapped_container().attrs["HostConfig"]
            assert config["CpusetCpus"] == cpus and config["CpuShares"] == shares
            assert config["CpuQuota"] == 0
            pods.append(Pod(runner, url))
        try:
            for pod in pods:
                assert answer(pod.url + "/healthz/live")[0] == 200
            print(f"Node CPUs {cpus}, two web pods and one task runner", flush=True)  # noqa: T201
            os.sched_setaffinity(0, available[cores:])
            yield pods
        except BaseException:
            for pod in pods:
                sys.stderr.write(pod.runner.get_logs()[1][-1300:].decode(errors="replace"))
            raise
        finally:
            os.sched_setaffinity(0, available)


@dataclass
class Visit:
    name: str
    ready: float
    calls: int
    seconds: float


@dataclass
class Tab:
    page: Page
    reader: Reader
    visits: list[Visit] = field(default_factory=list)
    calls: int = 0
    pending: set[Request] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)

    def received(self, response: Response) -> None:
        """Count API replies on completion. Conditional reads count, open streams stay separate."""
        path = urlsplit(response.url).path
        if response.status >= 400:
            self.errors.append(f"{response.request.method} {path} {response.status}")
        elif (
            path.startswith("/api/v1/")
            and response.request.resource_type != "eventsource"
            and (response.ok or response.status == 304)
        ):
            self.pending.add(response.request)

    def finished(self, request: Request) -> None:
        if request in self.pending:
            self.calls += 1
            self.pending.remove(request)

    def failed(self, request: Request) -> None:
        self.pending.discard(request)
        if request.resource_type != "eventsource":
            self.errors.append(f"{urlsplit(request.url).path} {request.failure}")

    async def visit(self, index: int) -> None:
        """Time to usable follows ADR 0381. The action and live update add to cycle time."""
        name = list(VISITS)[index % len(VISITS)]
        page = self.page
        before = self.calls
        start = time.monotonic()
        await page.goto(self.reader.pages[name], wait_until="commit")
        paint = await page.wait_for_function(f"() => ({VISITS[name]})() && performance.now()")
        ready = await paint.json_value()
        while True:
            await page.evaluate(SETTLED)
            tasks, now = await page.evaluate("[window.__perf.longTasks, performance.now()]")
            usable = quiet_after(ready, tasks)
            if now >= usable + QUIET_MS:
                break
            await asyncio.sleep((usable + QUIET_MS - now) / 1000)
        assert not self.errors, self.errors
        await page.wait_for_function("() => window.__perf.connected")
        await publish(self.reader.user)
        await page.wait_for_function("() => window.__perf.delivered")
        if name == "records":
            await page.get_by_placeholder("Search by ID or name").fill(TUBE)
            await page.wait_for_function(FOUND)
        if name == "notebook entry":
            block = page.get_by_role("textbox", name="Text").nth(49)
            await block.click()
            assert await block.evaluate("(el) => el === document.activeElement")
            await page.keyboard.press("End")
            async with page.expect_response(
                lambda r: urlsplit(r.url).path.endswith("/draft") and r.request.method == "PUT"
            ) as draft:
                await page.keyboard.type(" Replicates agreed.", delay=35)
            saved = await draft.value
            assert saved.ok and (await saved.json())["block_count"] == 200
        assert not self.errors, self.errors
        self.visits.append(Visit(name, usable, self.calls - before, time.monotonic() - start))

    async def work(self, start: int, offset: float, stop: asyncio.Event) -> None:
        await asyncio.sleep(offset)
        index = start
        while not stop.is_set():
            await self.visit(index)
            index += 1
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=THINK)


@sync_to_async
def publish(user: UUID) -> None:
    from iki_server.realtime.events import publish

    publish(user, "notifications_read")


@sync_to_async
def assignment_check(users: list[str]) -> str:
    from iki_server.entities.tasks import check_people

    return str(check_people.enqueue(users).id)


@sync_to_async
def completed(ids: list[str]) -> int:
    from django.tasks import TaskResultStatus

    from iki_server.tasks.models import TaskRecord

    return TaskRecord.objects.filter(pk__in=ids, status=TaskResultStatus.SUCCESSFUL).count()


# Observe the app's own EventSource, including the initial permission and unread-count checks.
STREAM = """(() => {
  window.EventSource = class extends EventSource {
    constructor(url, options) {
      super(url, options);
      if (new URL(url, location.href).pathname === '/api/v1/events') {
        this.addEventListener('ready', () => {window.__perf.connected = true});
        this.addEventListener('notifications_read', () => {window.__perf.delivered = true});
      }
    }
  };
})()"""


async def tab(browser: Browser, pod: Pod, reader: Reader) -> Tab:
    context = await browser.new_context(base_url=pod.url, viewport={"width": 1440, "height": 900})
    await context.add_cookies([{"name": "iki_session", "value": reader.session, "url": pod.url}])
    await context.add_init_script(OBSERVE + "\n" + STREAM)
    page = await context.new_page()
    opened = Tab(page, reader)
    page.on("response", opened.received)
    page.on("requestfinished", opened.finished)
    page.on("requestfailed", opened.failed)
    page.on("pageerror", lambda exc: opened.errors.append(str(exc)))
    return opened


def p95(values: list[float]) -> int:
    """Nearest rank, in milliseconds."""
    return round(sorted(values)[math.ceil(0.95 * len(values)) - 1])


def requests_per_minute(visits: list[Visit]) -> float:
    """One session's demand, including reading and the measured wait for each action."""
    return 60 * sum(v.calls for v in visits) / sum(v.seconds + THINK for v in visits)


async def background(users: list[str], ids: list[str]) -> None:
    while True:
        ids.append(await assignment_check(users))
        await asyncio.sleep(1)


async def measure(pods: list[Pod], tabs: list[Tab], cores: int, seconds: int) -> None:
    ids: list[str] = []
    latencies = []
    throughput = []
    demand = []
    n = len(tabs) // 2
    async with asyncio.TaskGroup() as group:
        stop = asyncio.Event()
        tasks = group.create_task(background([str(t.reader.user) for t in tabs], ids))
        # Alternate pods, rotating the first action between pairs. Warm every session.
        for i, session in enumerate(tabs):
            group.create_task(session.work(i // 2, i * THINK / len(tabs), stop))
        async with asyncio.timeout(120):
            while not all(len(t.visits) >= len(VISITS) for t in tabs):
                await asyncio.sleep(0.2)
        for r in range(RUNS):
            # Count replies at completion and visits after their action. Include every
            # complete cycle in user demand, even one that started in the prior window.
            cpu = await asyncio.gather(*(asyncio.to_thread(pod.cpu) for pod in pods))
            calls = [sum(t.calls for t in tabs[i::2]) for i in range(2)]
            starts = [len(t.visits) for t in tabs]
            first = len(ids)
            start = time.monotonic()
            await asyncio.sleep(seconds)
            elapsed = time.monotonic() - start
            rates = [(sum(t.calls for t in tabs[i::2]) - calls[i]) / elapsed for i in range(2)]
            visits = [t.visits[a:] for t, a in zip(tabs, starts, strict=True)]
            after = await asyncio.gather(*(asyncio.to_thread(pod.cpu) for pod in pods))
            usage = [
                round((end - begin) / elapsed / 1000) for end, begin in zip(after, cpu, strict=True)
            ]
            # Only the last assignment check may still be in flight at a boundary.
            submitted = ids[first:]
            done = await completed(submitted)
            assert done >= len(submitted) - 1 and done > 0, (done, len(submitted))
            rows = [v for vs in visits for v in vs]
            assert all(visits)
            latency = p95([v.ready for v in rows])
            record = {
                "cores": cores,
                "users": n,
                "trial": r + 1,
                "seconds": round(elapsed, 2),
                "tasks": done,
                "submitted": len(submitted),
                "think_s": THINK,
                "requests_per_user_min": round(requests_per_minute(rows), 2),
                "cpu_m": usage,
                "rps": [round(rate, 2) for rate in rates],
                "visits": len(rows),
                "calls": sum(v.calls for v in rows),
                "action_seconds": round(sum(v.seconds for v in rows), 2),
                "p95_ms": latency,
                "per_pod_ms": [p95([v.ready for vs in visits[i::2] for v in vs]) for i in range(2)],
                "pages": {
                    name: [
                        len(subset),
                        sum(v.calls for v in subset),
                        p95([v.ready for v in subset]),
                    ]
                    for name in VISITS
                    if (subset := [v for v in rows if v.name == name])
                },
            }
            print("MIX", json.dumps(record), flush=True)  # noqa: T201
            latencies.append(latency)
            throughput.append(sum(rates) / 2)
            demand.append(sum(usage[:2]) / 2)
        stop.set()
        tasks.cancel()
    assert not [error for t in tabs for error in t.errors]
    async with asyncio.timeout(10):
        while await completed(ids) != len(ids):
            await asyncio.sleep(0.1)
    print(  # noqa: T201 - the sizing table
        f"{cores} vCPU, {n} users/pod, medians of {RUNS} rounds: "
        f"page-ready p95 {median(latencies)} ms, "
        f"{median(throughput):.2f} successful API requests/s/pod, {median(demand):.0f}m CPU/pod",
        flush=True,
    )


async def exercise(
    pods: list[Pod], people: list[Reader], cores: int, loads: list[int], seconds: int
) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            for count in loads:
                tabs = [
                    await tab(browser, pods[i % 2], person)
                    for i, person in enumerate(people[: 2 * count])
                ]
                try:
                    await measure(pods, tabs, cores, seconds)
                finally:
                    for session in tabs:
                        await session.page.context.close()
        finally:
            # Return the producer's connection on the thread that enqueued the checks.
            await sync_to_async(connections.close_all)()
            await browser.close()


def main() -> None:
    django.setup()
    assert settings.IKI_ENVIRONMENT == "e2e"
    assert settings.DATABASES["default"]["NAME"].startswith("iki_plugins_")
    pages = json.loads(sys.argv[1])
    sizes, loads = [[int(v) for v in arg.split(",")] for arg in sys.argv[2:4]]
    assert min(loads) > 0 and int(sys.argv[4]) > 0
    try:
        people = readers(pages, 2 * max(loads))
    finally:
        connections.close_all()
    for cores in sizes:
        with node(cores) as pods:
            asyncio.run(exercise(pods, people, cores, loads, int(sys.argv[4])))


if __name__ == "__main__":
    main()

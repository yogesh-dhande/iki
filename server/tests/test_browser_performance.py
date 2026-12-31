"""The web app on the shared large seed, against its budgets (ADR 0381): a deployment of
first-party plugins with 33,000 records in one project, a notebook entry of 200 blocks at
its 121st revision, a 384-well plate, a request of 1,000 samples, 12,000 runs, and an
8,835 bp plasmid. Each flow (ui_flows) opens its page and does what a person does there.

On every pull request, what's exact: in Chromium, no task holds the main thread longer
than its budget while a person works, and each paged or virtualised list renders no more
than its bound, however much it holds; Firefox and WebKit run the same flows, which must
work. Nightly (``--performance``), the timings: the median of three runs in Chromium of
each interaction's next paint and each page's time to usable."""

import json
import sys
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from browser_performance import (
    CATALOGUE_AGAIN_BYTES,
    CPU_ATTEMPTS,
    CPU_UNSTEADY,
    INTERACTION_BUDGET_MS,
    LOAD_BUDGETS_MS,
    LONG_TASK_BUDGET_MS,
    NATIVE_CPU_MS,
    OBSERVE,
    RUNS,
    SLOW_LINK,
    CPUCalibration,
    Measured,
    Seeded,
    Watched,
    calibrate_cpu,
    load_budget_ms,
    measure_cpu,
    median_of,
    over_budget,
    seeded,
)
from playwright.sync_api import Browser, BrowserContext, Playwright, sync_playwright
from ui_flows import FLOWS, edit_notebook, first_visit

pytestmark = [pytest.mark.built_web_app, pytest.mark.timing]

ENGINES = ("chromium", "firefox", "webkit")


@pytest.fixture(scope="module")
def seed(
    browser_app_assets: None,
    _postgres_url: str,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Seeded]:
    with seeded(
        _postgres_url, tmp_path_factory.mktemp("performance"), _s3_endpoint, _s3_bucket
    ) as running:
        yield running


@pytest.fixture(scope="module")
def engines() -> Iterator[Playwright]:
    with sync_playwright() as running:
        yield running


def launch(engines: Playwright, name: str) -> Browser:
    browser: Browser = getattr(engines, name).launch()
    return browser


def run(
    browser: Browser,
    seed: Seeded,
    flow: Callable[[Watched, dict[str, str]], None],
    *,
    warm: bool,
    samples: int = 1,
    cpu_rate: float = 1,
    catalogue: bool = False,
    link: dict[str, Any] | None = None,
    before: Callable[[BrowserContext], None] | None = None,
) -> list[Measured]:
    """Open a fresh page for each sample, so each fetches its own data. When warm,
    prime the browser's cache once in the context that all the samples use. With
    ``catalogue``, count what each page receives of the type catalogue; with ``link``,
    emulate that network (Chromium)."""
    url = seed.server.url
    context = browser.new_context(base_url=url, viewport={"width": 1440, "height": 900})

    def play() -> Measured:
        page = context.new_page()
        try:
            if cpu_rate != 1 or link is not None:
                cdp = context.new_cdp_session(page)
                if cpu_rate != 1:
                    cdp.send("Emulation.setCPUThrottlingRate", {"rate": cpu_rate})
                if link is not None:
                    cdp.send("Network.enable")
                    cdp.send("Network.emulateNetworkConditions", link)
            measured = Measured()
            watched = Watched(page, measured, catalogue=catalogue)
            flow(watched, seed.pages)
            watched.take()
            return measured
        finally:
            page.close()

    try:
        context.add_cookies([{"name": "iki_session", "value": seed.session, "url": url}])
        context.add_init_script(OBSERVE)
        if before is not None:
            before(context)
        if warm:
            play()
        return [play() for _ in range(samples)]
    finally:
        context.close()


def catalogue_size(context: BrowserContext) -> int:
    """The type catalogue's bytes, as the web app reads it: every page of a hundred."""
    size, cursor = 0, None
    while True:
        query = f"?limit=100&cursor={cursor}" if cursor else "?limit=100"
        response = context.request.get(f"/api/v1/entity-types{query}")
        assert response.ok, response.status
        body = response.body()
        size += len(body)
        cursor = json.loads(body)["next_cursor"]
        if not cursor:
            return size


def report(title: str, rows: dict[str, Any]) -> None:
    """What was measured, in the test's output: a failure says only what's over budget."""
    sys.stdout.write(f"\n{title}\n")
    for name, value in rows.items():
        sys.stdout.write(f"  {value}  {name}\n")


def long_task_problems(measured: Measured) -> list[str]:
    return [
        f"{name}: a {duration:.0f} ms task held the main thread, over its "
        f"{LONG_TASK_BUDGET_MS:.0f} ms budget (in {scripts})"
        for name, (duration, scripts) in measured.long_tasks.items()
        if duration > LONG_TASK_BUDGET_MS
    ]


def test_the_main_thread_stays_free_and_long_lists_stay_bounded(
    seed: Seeded, engines: Playwright
) -> None:
    measured = Measured()
    chromium = launch(engines, "chromium")
    try:
        for flow in FLOWS.values():
            (result,) = run(chromium, seed, flow, warm=True, catalogue=True)
            measured.long_tasks.update(result.long_tasks)
            measured.rendered.update(result.rendered)
            measured.catalogue.update(result.catalogue)
    finally:
        chromium.close()
    report(
        "Longest task during each interaction (Chromium)",
        {n: f"{t:5.0f} ms" for n, (t, _) in measured.long_tasks.items()},
    )
    report(
        "Rows rendered",
        {n: f"{count:5d} of at most {bound}" for n, (count, bound) in measured.rendered.items()},
    )
    report(
        "Type catalogue received by a page opened again (Chromium)",
        {n: f"{size:9,d} B" for n, size in measured.catalogue.items()},
    )
    problems = (
        long_task_problems(measured)
        + [
            f"{name}: {count} rendered, over its bound of {bound}"
            for name, (count, bound) in measured.rendered.items()
            if count > bound
        ]
        + [
            f"{name}: received {size:,d} bytes of the type catalogue it already had, over its "
            f"budget of {CATALOGUE_AGAIN_BYTES:,d}"
            for name, size in measured.catalogue.items()
            if size > CATALOGUE_AGAIN_BYTES
        ]
    )
    assert not problems, "\n".join(problems)

    # The same flows work in the other engines; what they time isn't held to anything.
    for engine in ENGINES[1:]:
        browser = launch(engines, engine)
        try:
            for flow in FLOWS.values():
                run(browser, seed, flow, warm=False)
        finally:
            browser.close()


def test_editing_a_long_notebook_stays_responsive_on_a_slow_cpu(
    seed: Seeded, engines: Playwright
) -> None:
    """The budget holds at the reference speed, so an edit counts only if the CPU was that
    slow before and after it, and one over its budget only if the CPU wasn't slower still.
    Other work on a shared machine can change its speed in between."""
    checked: list[str] = []
    measured = None
    problems: list[str] = []
    chromium = launch(engines, "chromium")
    try:
        for _ in range(CPU_ATTEMPTS):
            before = calibrate_cpu(lambda rate: measure_cpu(chromium, rate))
            checked.append(f"Before: {before}")
            if not before.slow_enough:
                continue
            (edited,) = run(chromium, seed, edit_notebook, warm=True, cpu_rate=before.rate)
            after = CPUCalibration(
                before.baseline_ms, before.rate, measure_cpu(chromium, before.rate)
            )
            checked.append(f"After: {after}")
            problems = long_task_problems(edited)
            if after.slow_enough and not (problems and (before.too_slow or after.too_slow)):
                measured = edited
                break
    finally:
        chromium.close()
    calibration = "\n".join(checked)
    if measured is None:
        report(CPU_UNSTEADY, dict.fromkeys(checked, ""))
        pytest.skip(CPU_UNSTEADY)
    report(
        f"Longest task while editing a notebook (Chromium)\n{calibration}",
        {name: f"{duration:5.0f} ms" for name, (duration, _) in measured.long_tasks.items()},
    )
    assert not problems, "\n".join([calibration, *problems])


def load_problems(
    samples: list[float], loads: dict[str, list[float]], *, slow_link: bool = False
) -> list[str]:
    """Use the native reading of the notebook benchmark. Pages run at native speed."""
    readings = ", ".join(f"{v:.1f}" for v in samples)
    cpu_ms = median_of(samples)
    budgets = {name: load_budget_ms(name, cpu_ms, slow_link=slow_link) for name in loads}
    report(
        f"Time to usable budgets (Chromium), native CPU {cpu_ms:.1f} ms "
        f"({readings} ms), reference {NATIVE_CPU_MS:.1f} ms",
        {name: f"{budget:5.0f} ms" for name, budget in budgets.items()},
    )
    problems = []
    for name, values in loads.items():
        budget = budgets[name]
        problems.extend(over_budget("time to usable", budget, {name: values}))
    return problems


@pytest.mark.performance
def test_interactions_and_pages_are_within_their_timing_budgets(
    seed: Seeded, engines: Playwright
) -> None:
    interactions: dict[str, list[float]] = {}
    loads: dict[str, list[float]] = {}
    samples: list[float] = []
    tasks: dict[str, list[float]] = {}
    chromium = launch(engines, "chromium")
    try:
        for flow in FLOWS.values():
            samples.append(measure_cpu(chromium, 1))
            for result in run(chromium, seed, flow, warm=True, samples=RUNS):
                for key, value in result.interactions.items():
                    interactions.setdefault(key, []).append(value)
                for key, value in result.loads.items():
                    loads.setdefault(key, []).append(value)
                for key, (value, _) in result.long_tasks.items():
                    tasks.setdefault(key, []).append(value)
        page_problems = load_problems(samples, loads)
    finally:
        chromium.close()
    for title, runs in (
        (f"Next paint after each interaction, median of {RUNS} (Chromium)", interactions),
        (f"Time to usable, median of {RUNS} (Chromium)", loads),
        (f"Longest task during each interaction, median of {RUNS} (Chromium)", tasks),
    ):
        report(
            title,
            {
                name: f"{median_of(values):5.0f} ms ({', '.join(f'{v:.0f}' for v in values)} ms)"
                for name, values in runs.items()
            },
        )
    problems = (
        over_budget("next paint", INTERACTION_BUDGET_MS, interactions)
        + page_problems
        + over_budget("longest task", LONG_TASK_BUDGET_MS, tasks)
    )
    assert LOAD_BUDGETS_MS.keys() <= loads.keys(), LOAD_BUDGETS_MS.keys() - loads.keys()
    assert not problems, "\n".join(problems)


@pytest.mark.performance
def test_a_first_visit_over_a_slow_link_is_within_its_budget(
    seed: Seeded, engines: Playwright
) -> None:
    """The record list opened with nothing cached, over a 20 Mbit/s link with 40 ms of
    latency: each run in a browser of its own, after one that warms the server. The
    catalogue comes once."""
    loads: dict[str, list[float]] = {}
    samples: list[float] = []
    received: list[int] = []
    sizes: list[int] = []

    def size(context: BrowserContext) -> None:
        sizes.append(catalogue_size(context))

    chromium = launch(engines, "chromium")
    try:
        run(chromium, seed, first_visit, warm=False, link=SLOW_LINK)
        for _ in range(RUNS):
            samples.append(measure_cpu(chromium, 1))
            (result,) = run(
                chromium,
                seed,
                first_visit,
                warm=False,
                catalogue=True,
                link=SLOW_LINK,
                before=size,
            )
            for key, value in result.loads.items():
                loads.setdefault(key, []).append(value)
            received.append(sum(result.catalogue.values()))
        page_problems = load_problems(samples, loads, slow_link=True)
    finally:
        chromium.close()
    report(
        f"Time to usable on a first visit over a slow link, median of {RUNS} (Chromium)",
        {
            name: f"{median_of(values):5.0f} ms ({', '.join(f'{v:.0f}' for v in values)} ms)"
            for name, values in loads.items()
        },
    )
    report(
        "Type catalogue received on a first visit",
        {
            f"run {n + 1}": f"{got:9,d} B of a {whole:,d} B catalogue"
            for n, (got, whole) in enumerate(zip(received, sizes, strict=True))
        },
    )
    problems = page_problems + [
        f"A first visit received {got:,d} bytes of the type catalogue: more than the "
        f"{whole:,d} of the catalogue itself, so it came more than once"
        for got, whole in zip(received, sizes, strict=True)
        if got > whole
    ]
    assert not problems, "\n".join(problems)

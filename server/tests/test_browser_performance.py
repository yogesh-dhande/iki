"""The web app on the shared large seed, against its budgets (ADR 0381): a deployment of
first-party plugins with 33,000 records in one project, a notebook entry of 200 blocks at
its 121st revision, a 384-well plate, a request of 1,000 samples, 12,000 runs, and an
8,835 bp plasmid. Each flow (ui_flows) opens its page and does what a person does there.

On every pull request, what's exact: in Chromium, no task holds the main thread longer
than its budget while a person works, and each paged or virtualised list renders no more
than its bound, however much it holds; Firefox and WebKit run the same flows, which must
work. Nightly (``--performance``), the timings: the median of three runs in Chromium of
each interaction's next paint and each page's time to usable."""

import sys
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from browser_performance import (
    CPU_ATTEMPTS,
    CPU_UNSTEADY,
    INTERACTION_BUDGET_MS,
    LOAD_BUDGET_MS,
    LONG_TASK_BUDGET_MS,
    OBSERVE,
    RUNS,
    CPUCalibration,
    Measured,
    Seeded,
    Watched,
    calibrate_cpu,
    measure_cpu,
    median_of,
    over_budget,
    seeded,
)
from playwright.sync_api import Browser, Playwright, sync_playwright
from ui_flows import FLOWS, edit_notebook

pytestmark = [pytest.mark.built_web_app]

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
) -> list[Measured]:
    """Open a fresh page for each sample, so each fetches its own data. When warm,
    prime the static asset cache once in the context that all the samples use."""
    url = seed.server.url
    context = browser.new_context(base_url=url, viewport={"width": 1440, "height": 900})

    def play() -> Measured:
        page = context.new_page()
        try:
            if cpu_rate != 1:
                context.new_cdp_session(page).send(
                    "Emulation.setCPUThrottlingRate", {"rate": cpu_rate}
                )
            measured = Measured()
            flow(Watched(page, measured), seed.pages)
            return measured
        finally:
            page.close()

    try:
        context.add_cookies([{"name": "iki_session", "value": seed.session, "url": url}])
        context.add_init_script(OBSERVE)
        if warm:
            play()
        return [play() for _ in range(samples)]
    finally:
        context.close()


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
            (result,) = run(chromium, seed, flow, warm=True)
            measured.long_tasks.update(result.long_tasks)
            measured.rendered.update(result.rendered)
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
    problems = long_task_problems(measured) + [
        f"{name}: {count} rendered, over its bound of {bound}"
        for name, (count, bound) in measured.rendered.items()
        if count > bound
    ]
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


@pytest.mark.performance
def test_interactions_and_pages_are_within_their_timing_budgets(
    seed: Seeded, engines: Playwright
) -> None:
    interactions: dict[str, list[float]] = {}
    loads: dict[str, list[float]] = {}
    tasks: dict[str, list[float]] = {}
    chromium = launch(engines, "chromium")
    try:
        for flow in FLOWS.values():
            for result in run(chromium, seed, flow, warm=True, samples=RUNS):
                for key, value in result.interactions.items():
                    interactions.setdefault(key, []).append(value)
                for key, value in result.loads.items():
                    loads.setdefault(key, []).append(value)
                for key, (value, _) in result.long_tasks.items():
                    tasks.setdefault(key, []).append(value)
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
        + over_budget("time to usable", LOAD_BUDGET_MS, loads)
        + over_budget("longest task", LONG_TASK_BUDGET_MS, tasks)
    )
    assert not problems, "\n".join(problems)

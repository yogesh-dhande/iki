"""Runs one CI shard of the Python tests: ``pytest -p pytest_shards --shard plain:2/4``.

CI splits the suite into kinds by the setup a test needs, and each kind into shards that
run as jobs side by side:

- ``browser``: use the Playwright or browser fixture, or declare browser assets with
  ``built_web_app`` or ``browser``.
- ``worker``: marked ``worker_e2e``. They run iki-worker, which cargo builds.
- ``plain``: everything else, which needs Python, Postgres, Docker and iki-wasm (which
  every shard builds: saves evaluate plugins' rules with it).

Every shard collects the whole suite, then keeps the tests of its kind and its share of
them, by the seconds each file's tests took when they last ran. Those come from
``--shard-durations FILE``: in CI, the newest that a main run's Python summary job wrote
(``shard_summary.py``), so they follow the suite as it grows; without it, this directory's
``test-durations.json``, a copy of one. A new file uses the per-test rate and whole-file
times of nearby measured files of the same kind.

A file is kept whole where it can be, so its module-scoped fixtures (a server, a browser)
start in one shard. One that would take more than half a shard's share is cut into as few
pieces as get under that, balanced by its tests' recorded seconds. Then files and pieces are
dealt out longest first, each to the shard that would finish soonest with it: a shard takes
its tests' seconds over its workers, or its longest test's, whichever is more. The same
collection and durations give the same split in every shard, and in each of pytest-xdist's
workers.

With ``--shard-report DIR`` the shard writes what it planned and what it ran there;
``shard_summary.py`` checks across the shards that every test ran in exactly one. A
worker's session-scoped fixtures (its test database, migrated with every plugin) set up
once, in whichever test it runs first: that time is recorded as the worker's, not the
test's, so it doesn't make that file look slow in the next plan.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from statistics import median, quantiles
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from shard_summary import FileDuration
    from xdist.workermanage import WorkerController  # type: ignore[import-untyped]

KINDS = ("plain", "worker", "browser")
DURATIONS = Path(__file__).with_name("test-durations.json")
PLAN = "plan.json"
RAN = "ran.json"
#: A file is cut into pieces when it would take more than this share of a shard's time.
PIECE = 0.5
#: Where a worker's report says how long the session's fixtures took to set up in it.
SESSION_SETUP = "shard_session_setup_seconds"

_SHARD = re.compile(r"^(?P<kind>[a-z]+):(?P<index>[0-9]+)/(?P<count>[0-9]+)$")


@dataclass(frozen=True)
class Shard:
    kind: str
    index: int
    count: int

    @classmethod
    def parse(cls, value: str) -> Shard:
        match = _SHARD.match(value)
        if match is None or match["kind"] not in KINDS:
            raise pytest.UsageError(
                f"--shard {value!r}: expected KIND:K/N, KIND one of {', '.join(KINDS)}"
            )
        shard = cls(match["kind"], int(match["index"]), int(match["count"]))
        if not 1 <= shard.index <= shard.count:
            raise pytest.UsageError(f"--shard {value!r}: K must be between 1 and N")
        return shard


def kind_of(markers: Iterable[str], fixtures: Iterable[str] = ()) -> str:
    """The setup a test needs, including through an indirect or aliased fixture."""
    names = set(markers)
    if names & {"built_web_app", "browser"} or {"browser", "playwright"}.intersection(fixtures):
        return "browser"
    if "worker_e2e" in names:
        return "worker"
    return "plain"


def item_kind(item: pytest.Item) -> str:
    fixtures = item.fixturenames if isinstance(item, pytest.Function) else ()
    return kind_of((m.name for m in item.iter_markers()), fixtures)


def file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def _seconds(recording: float | FileDuration) -> float:
    return recording["seconds"] if isinstance(recording, dict) else recording


def file_weights(
    counts: Mapping[str, int], durations: Mapping[str, float | FileDuration]
) -> dict[str, float]:
    """Estimated seconds for the collected files in a single Python version and test kind."""
    weights = {}
    measured_counts = {}
    for f, recording in durations.items():
        if f in counts:
            weights[f] = _seconds(recording)
            # A legacy scalar has no record of the old count: keep its measured seconds.
            measured_counts[f] = recording["tests"] if isinstance(recording, dict) else counts[f]
            if counts[f] < measured_counts[f]:
                # A PR can keep only part of a file's timed browser matrix.
                weights[f] *= counts[f] / measured_counts[f]
                measured_counts[f] = counts[f]
    growing = {
        f: count - measured_counts.get(f, 0)
        for f, count in counts.items()
        if count > measured_counts.get(f, 0)
    }
    if not growing:
        return weights

    # A recorded zero is rounded to the nearest tenth of a second. Keep its weight,
    # but use measurable files to estimate a new file's time.
    peers: dict[Path, list[tuple[float, float]]] = defaultdict(list)
    for f, seconds in weights.items():
        if seconds > 0 and measured_counts[f] > 0:
            for directory in Path(f).parents:
                peers[directory].append((seconds, seconds / measured_counts[f]))

    estimates: dict[Path, tuple[float, float]] = {}
    for directory, samples in peers.items():
        # Three files give a local comparison. Broaden to the parent for a sparse
        # directory (e.g. a new plugin); at the root take whatever the kind has.
        if len(samples) < 3 and directory != Path():
            continue
        times = [seconds for seconds, _ in samples]
        # A one-case workflow can take as long as a whole file. Budget at least the
        # upper-quartile file time; for larger files the median per-case rate can win.
        floor = quantiles(times, method="inclusive")[2] if len(times) > 1 else times[0]
        estimates[directory] = floor, median(rate for _, rate in samples)

    for f, added in growing.items():
        floor, rate = next((estimates[d] for d in Path(f).parents if d in estimates), (0.0, 1.0))
        if f in weights:
            own_rate = weights[f] / measured_counts[f]
            weights[f] += added * max(own_rate, rate)
        else:
            weights[f] = max(floor, rate * added)
    return weights


def case_weights(
    nodeids: list[str], weight: float, recording: float | FileDuration | None
) -> dict[str, float]:
    """Estimated seconds for each of a file's tests: as recorded where the durations name
    them, the rest an equal share of what the file's estimate leaves."""
    cases = recording.get("cases", {}) if isinstance(recording, dict) else {}
    known = {n: cases[n.split("::", 1)[1]] for n in nodeids if n.split("::", 1)[1] in cases}
    unknown = [n for n in nodeids if n not in known]
    if not unknown:
        return known
    left = weight - sum(known.values())
    if left <= 0:
        left = sum(known.values()) / len(known) * len(unknown) if known else 0.0
    return known | dict.fromkeys(unknown, left / len(unknown))


def _least_first(weights: Mapping[str, float], count: int) -> list[list[str]]:
    """Longest first, each to the bin with least so far: ``count`` bins of ``weights``' keys."""
    bins: list[list[str]] = [[] for _ in range(count)]
    loads = [0.0] * count
    for key in sorted(weights, key=lambda k: (-weights[k], k)):
        least = min(range(count), key=lambda i: (loads[i], i))
        bins[least].append(key)
        loads[least] += weights[key]
    return bins


@dataclass(frozen=True)
class Plan:
    #: The shard, 1 to N, of every test of the kind.
    shards: dict[str, int]
    #: The seconds each test is estimated to take.
    seconds: dict[str, float]

    def load(self, shard: int) -> float:
        return sum(s for n, s in self.seconds.items() if self.shards[n] == shard)


def _deal(
    pieces: Mapping[str, list[str]], seconds: Mapping[str, float], count: int, workers: int
) -> dict[str, int]:
    """Longest first, each piece to the shard that would finish soonest with it. A shard
    takes its tests' seconds over its workers, or its longest test's, whichever is more:
    one test runs in one worker, however many the shard has."""
    total = {key: sum(seconds[n] for n in nodeids) for key, nodeids in pieces.items()}
    longest = {
        key: max((seconds[n] for n in nodeids), default=0.0) for key, nodeids in pieces.items()
    }
    sums = [0.0] * count
    longs = [0.0] * count
    shards: dict[str, int] = {}
    for key in sorted(pieces, key=lambda k: (-total[k], k)):
        best = min(
            range(count),
            key=lambda i: (max((sums[i] + total[key]) / workers, longs[i], longest[key]), i),
        )
        sums[best] += total[key]
        longs[best] = max(longs[best], longest[key])
        shards.update(dict.fromkeys(pieces[key], best + 1))
    return shards


def plan(
    kinds: Mapping[str, str],
    kind: str,
    count: int,
    durations: Mapping[str, float | FileDuration],
    workers: int = 1,
) -> Plan:
    """Deals the tests of ``kind`` out to shards 1 to ``count``, each run by ``workers``.

    ``kinds`` maps every collected test to its kind; ``durations`` the seconds a file's
    tests of this kind took when they last ran.
    """
    files: dict[str, list[str]] = defaultdict(list)
    for nodeid, test_kind in kinds.items():
        if test_kind == kind:
            files[file_of(nodeid)].append(nodeid)
    weight = file_weights({f: len(ids) for f, ids in files.items()}, durations)
    limit = PIECE * sum(weight.values()) / count
    seconds: dict[str, float] = {}
    pieces: dict[str, list[str]] = {}
    for f, nodeids in files.items():
        cases = case_weights(nodeids, weight[f], durations.get(f))
        seconds.update(cases)
        if weight[f] <= limit or len(nodeids) == 1:
            pieces[f] = nodeids
            continue
        parts = min(len(nodeids), math.ceil(sum(cases.values()) / limit))
        # A piece is named apart from every file: no file path has "::" in it.
        pieces.update((f"{f}::{i}", piece) for i, piece in enumerate(_least_first(cases, parts)))
    return Plan(_deal(pieces, seconds, count, workers), seconds)


def assign(
    kinds: Mapping[str, str],
    kind: str,
    count: int,
    durations: Mapping[str, float | FileDuration],
    workers: int = 1,
) -> dict[str, int]:
    """The shard of each test of ``kind``: see :func:`plan`."""
    return plan(kinds, kind, count, durations, workers).shards


def start_long_singletons_early(
    nodeids: list[str], workers: int, durations: Mapping[str, float]
) -> list[str]:
    """Start indivisible, measured work early without splitting another module's fixtures."""
    files = Counter(file_of(nodeid) for nodeid in nodeids)
    result = nodeids.copy()
    start = 0
    # WorkStealingScheduling initially sends each worker an equal contiguous slice,
    # dividing the remaining items among the remaining workers (remainder goes last).
    for remaining_workers in range(workers, 0, -1):
        end = start + (len(result) - start) // remaining_workers
        slowest = start
        longest = 0.0
        for i in range(start, end):
            file = file_of(result[i])
            if files[file] == 1 and durations.get(file, 0.0) > longest:
                slowest = i
                longest = durations[file]
        if slowest != start:
            result.insert(start, result.pop(slowest))
        start = end
    return result


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: WorkerController) -> None:
    # xdist resets the worker's local --dist option; the controller knows its scheduler.
    if node.config.getoption("dist") == "worksteal":
        node.workerinput["shard_worksteal_workers"] = node.workerinput["workercount"]


def python_version() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _finite(value: object, where: str) -> float:
    seconds = float(value)  # type: ignore[arg-type]
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"{where} needs finite nonnegative seconds")
    return seconds


def recorded_durations(path: Path, python: str, kind: str) -> dict[str, float | FileDuration]:
    """Read measured times, including legacy scalar seconds with no original test count."""
    try:
        recorded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    result: dict[str, float | FileDuration] = {}
    for f, value in recorded.get(python, {}).get(kind, {}).items():
        if not isinstance(value, dict):
            result[f] = _finite(value, f"{path}: {f}")
            continue
        seconds = _finite(value["seconds"], f"{path}: {f}")
        tests = value["tests"]
        if type(tests) is not int or tests < 1:
            raise ValueError(f"{path}: {f} needs a positive integer test count")
        recording: FileDuration = {"tests": tests, "seconds": seconds}
        if "cases" in value:
            recording["cases"] = {
                str(case): _finite(s, f"{path}: {f}::{case}") for case, s in value["cases"].items()
            }
        result[f] = recording
    return result


_SHARD_KEY = pytest.StashKey[Shard]()


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("shards", "CI shards (scripts/ci/pytest_shards.py)")
    group.addoption(
        "--shard",
        metavar="KIND:K/N",
        help=f"Run shard K of N of the tests of a kind ({', '.join(KINDS)}).",
    )
    group.addoption(
        "--shard-durations",
        metavar="FILE",
        type=Path,
        default=DURATIONS,
        help=(
            "The recorded seconds to balance shards by (default: %(default)s). Give it as"
            " --shard-durations=FILE: pytest finds its ini before this plugin's options."
        ),
    )
    group.addoption(
        "--shard-report",
        metavar="DIR",
        help="Write the shard's plan and the tests it ran to DIR, for shard_summary.py.",
    )


def pytest_configure(config: pytest.Config) -> None:
    value = config.getoption("--shard")
    report = config.getoption("--shard-report")
    if not value:
        if report:
            raise pytest.UsageError("--shard-report needs --shard")
        return
    shard = Shard.parse(value)
    config.stash[_SHARD_KEY] = shard
    if not report:
        return
    # pytest-xdist's controller sees every test's reports; its workers run them. Without
    # xdist, one process does both.
    if not hasattr(config, "workerinput"):
        config.pluginmanager.register(_Recorder(Path(report), shard), "pytest_shards_recorder")
    config.pluginmanager.register(_SessionSetupTimer(), "pytest_shards_session_setup")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    shard = config.stash.get(_SHARD_KEY, None)
    if shard is None:
        return
    kinds = {item.nodeid: item_kind(item) for item in items}
    python = python_version()
    durations = recorded_durations(config.getoption("--shard-durations"), python, shard.kind)
    # Every process plans alike: pytest-xdist's workers each know how many there are, and
    # without it the one process runs every test.
    workercount = getattr(config, "workerinput", {}).get("workercount", 1)
    planned = plan(kinds, shard.kind, shard.count, durations, workercount)
    shards = planned.shards
    keep = [item for item in items if shards.get(item.nodeid) == shard.index]
    workers = getattr(config, "workerinput", {}).get("shard_worksteal_workers")
    if shard.kind == "plain" and workers:
        by_id = {item.nodeid: item for item in keep}
        # Measured files only: an unmeasured one's estimate isn't worth reordering for.
        here: dict[str, float] = defaultdict(float)
        for nodeid in by_id:
            if file_of(nodeid) in durations:
                here[file_of(nodeid)] += planned.seconds[nodeid]
        keep = [by_id[n] for n in start_long_singletons_early(list(by_id), workers, here)]
    drop = [item for item in items if shards.get(item.nodeid) != shard.index]
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep
    report = config.getoption("--shard-report")
    # Every worker plans the same; the first writes it down.
    worker = getattr(config, "workerinput", {}).get("workerid")
    if report and worker in (None, "gw0"):
        loads = {str(k): round(planned.load(k), 1) for k in range(1, shard.count + 1)}
        _write(
            Path(report) / PLAN,
            {**_identity(python, shard), "kinds": kinds, "shards": shards, "planned": loads},
        )


class _SessionSetupTimer:
    """Times the session-scoped fixtures a test sets up, and puts it in the test's report.

    Measured where the test runs, around the outermost session fixture only: one may set
    up another from inside itself."""

    def __init__(self) -> None:
        self.depth = 0
        self.pending = 0.0

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(
        self, fixturedef: pytest.FixtureDef[object]
    ) -> Generator[None, object, object]:
        if fixturedef.scope != "session" or self.depth:
            return (yield)
        self.depth += 1
        start = time.perf_counter()
        try:
            return (yield)
        finally:
            self.pending += time.perf_counter() - start
            self.depth -= 1

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(
        self,
    ) -> Generator[None, pytest.TestReport, pytest.TestReport]:
        report = yield
        if self.pending:
            # A copy: the report shares the item's list with its other phases' reports.
            report.user_properties = [*report.user_properties, (SESSION_SETUP, self.pending)]
            self.pending = 0.0
        return report


class _Recorder:
    """Records each test the shard ran, with the seconds its setup, call and teardown took,
    less the session's fixtures', which are recorded as setting up the worker."""

    def __init__(self, directory: Path, shard: Shard) -> None:
        self.directory = directory
        self.shard = shard
        self.seconds: dict[str, float] = defaultdict(float)
        self.session_setup: dict[str, float] = defaultdict(float)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        session = sum(
            float(v)
            for k, v in report.user_properties
            if k == SESSION_SETUP and isinstance(v, (int, float))
        )
        self.seconds[report.nodeid] += max(report.duration - session, 0.0)
        if session:
            node = getattr(report, "node", None)
            worker = node.gateway.id if node is not None else "main"
            self.session_setup[worker] += session

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        _write(
            self.directory / RAN,
            {
                **_identity(python_version(), self.shard),
                "seconds": dict(self.seconds),
                "session_setup": {w: round(s, 1) for w, s in sorted(self.session_setup.items())},
            },
        )


def _identity(python: str, shard: Shard) -> dict[str, object]:
    return {"python": python, "kind": shard.kind, "shard": shard.index, "count": shard.count}


def _write(path: Path, data: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    temporary.replace(path)

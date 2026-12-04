"""CI's Python shards (pytest_shards.py) and their check (shard_summary.py)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import pytest_shards
import shard_summary
import yaml
from pytest_shards import assign, case_weights, file_weights, kind_of, plan

CI = Path(__file__).parents[1]

SUITE = {
    "pytest.ini": "[pytest]\nmarkers =\n  built_web_app: x\n  wasm: x\n  worker_e2e: x\n",
    # A worker's test database, standing in: set up once, by its first test that needs it.
    "conftest.py": (
        "import time, pytest\n"
        "@pytest.fixture(scope='session')\n"
        "def database():\n"
        "    time.sleep(0.5)\n"
        "@pytest.fixture(scope='session')\n"
        "def migrated(request):\n"
        "    request.getfixturevalue('database')\n"
    ),
    "test_mixed.py": (
        "import pytest\n"
        "@pytest.mark.parametrize('n', range(4))\n"
        "def test_plain(n): pass\n"
        "@pytest.mark.wasm\n"
        "def test_wasm(): pass\n"
    ),
    "test_pages.py": (
        "import pytest\n"
        "pytestmark = pytest.mark.built_web_app\n"
        "def test_one(): pass\n"
        "@pytest.mark.wasm\n"
        "def test_two(): pass\n"
    ),
    "test_worker.py": "import pytest\npytestmark = pytest.mark.worker_e2e\ndef test_runs(): pass\n",
    "test_more.py": "def test_a(migrated): pass\ndef test_b(): pass\n",
    "test_last.py": "import pytest\n@pytest.mark.skip\ndef test_skipped(): pass\n",
}

ALL = {
    "test_mixed.py::test_plain[0]",
    "test_mixed.py::test_plain[1]",
    "test_mixed.py::test_plain[2]",
    "test_mixed.py::test_plain[3]",
    "test_mixed.py::test_wasm",
    "test_pages.py::test_one",
    "test_pages.py::test_two",
    "test_worker.py::test_runs",
    "test_more.py::test_a",
    "test_more.py::test_b",
    "test_last.py::test_skipped",
}


def test_a_test_s_kind_is_the_setup_it_needs() -> None:
    assert kind_of(["django_db"]) == "plain"
    # Every shard builds iki-wasm.
    assert kind_of(["wasm"]) == "plain"
    assert kind_of(["worker_e2e", "django_db"]) == "worker"
    assert kind_of(["browser"]) == "browser"
    assert kind_of(["built_web_app"]) == "browser"
    assert kind_of(["built_web_app", "wasm"]) == "browser"


def test_shards_take_whole_files_longest_first() -> None:
    files = ("a.py", "b.py", "c.py", "d.py", "e.py", "f.py")
    kinds = {f"{f}::test_{i}": "plain" for f in files for i in range(3)}
    kinds["g.py::test_0"] = "browser"
    # 100s in all, 50s a shard: no file is over half of that.
    durations = dict(zip(files, (25.0, 20.0, 20.0, 15.0, 10.0, 10.0), strict=True))

    shards = assign(kinds, "plain", 2, durations)

    assert set(shards) == {n for n, k in kinds.items() if k == "plain"}
    by_file = {n.split("::")[0]: s for n, s in shards.items()}
    for nodeid, shard in shards.items():
        assert by_file[nodeid.split("::")[0]] == shard
    # a, d, e (50) | b, c, f (50): longest first, each to the shard with least so far.
    assert by_file == {"a.py": 1, "b.py": 2, "c.py": 2, "d.py": 1, "e.py": 1, "f.py": 2}


def test_a_file_over_half_a_shards_share_is_cut_into_balanced_pieces() -> None:
    times = (40.0, 30.0, 30.0, 20.0, 20.0, 20.0, 10.0, 10.0, 10.0, 10.0)
    cases = {f"t{i}": seconds for i, seconds in enumerate(times)}
    durations: dict[str, float | shard_summary.FileDuration] = {
        "big.py": {"tests": 10, "seconds": 200.0, "cases": cases},
        **{f"{f}.py": 25.0 for f in "abcd"},
        "one.py": 60.0,
    }
    kinds = {f"big.py::{case}": "plain" for case in cases}
    kinds |= {f"{f}.py::test_{i}": "plain" for f in "abcd" for i in range(2)}
    kinds["one.py::test"] = "plain"

    planned = plan(kinds, "plain", 4, durations)

    # 360s in all, 90s a shard: big.py (200s) goes in as few pieces as are each under half
    # that, 45s, balanced by its tests' times; one test can't be cut, however long.
    assert planned.seconds["big.py::t0"] == 40.0
    assert len({planned.shards[f"big.py::{c}"] for c in cases}) >= 3
    for f in ("a.py", "b.py", "c.py", "d.py"):
        assert planned.shards[f"{f}::test_0"] == planned.shards[f"{f}::test_1"]
    loads = [planned.load(s) for s in range(1, 5)]
    assert sum(loads) == 360.0
    assert max(loads) <= 1.2 * sum(loads) / 4
    assert planned.shards == plan(dict(reversed(kinds.items())), "plain", 4, durations).shards


def test_a_shard_with_a_long_test_takes_others_once_the_rest_would_take_as_long() -> None:
    kinds = {"long.py::test": "plain"} | {f"f{i}.py::test": "plain" for i in range(12)}
    durations: dict[str, float | shard_summary.FileDuration] = {"long.py": 400.0}
    durations |= {f"f{i}.py": 50.0 for i in range(12)}

    # Counted by seconds alone, the long test's shard takes 400s and the other two 300s.
    by_seconds = plan(kinds, "plain", 3, durations, workers=1)
    assert sorted(by_seconds.load(s) for s in (1, 2, 3)) == [300.0, 300.0, 400.0]
    # With 4 workers, the shard with the long test can't finish before 400s however little
    # else it has; the others take 50s files until they'd take as long: 4 x 400s.
    planned = plan(kinds, "plain", 3, durations, workers=4)
    long_shard = planned.shards["long.py::test"]
    assert planned.load(long_shard) == 400.0
    assert sorted(planned.load(s) for s in (1, 2, 3) if s != long_shard) == [300.0, 300.0]
    # Once the others would take longer than it, it takes its share.
    more = kinds | {f"g{i}.py::test": "plain" for i in range(80)}
    durations |= {f"g{i}.py": 50.0 for i in range(80)}
    planned = plan(more, "plain", 3, durations, workers=4)
    loads = sorted(planned.load(s) for s in (1, 2, 3))
    assert planned.load(planned.shards["long.py::test"]) > 400.0
    assert loads[-1] - loads[0] <= 50.0


def test_a_files_tests_are_estimated_as_recorded_and_the_rest_share_what_is_left() -> None:
    recording: shard_summary.FileDuration = {
        "tests": 2,
        "seconds": 60.0,
        "cases": {"a": 40.0, "b": 20.0, "gone": 5.0},
    }
    nodeids = ["f.py::a", "f.py::b", "f.py::c[1]", "f.py::c[2]"]
    assert case_weights(nodeids, 100.0, recording) == {
        "f.py::a": 40.0,
        "f.py::b": 20.0,
        "f.py::c[1]": 20.0,
        "f.py::c[2]": 20.0,
    }
    # Nothing left for the new ones: they take the recorded tests' mean.
    assert case_weights(nodeids, 50.0, recording)["f.py::c[1]"] == 30.0
    # None recorded: an equal share each.
    assert case_weights(nodeids, 100.0, 80.0) == dict.fromkeys(nodeids, 25.0)


def test_a_single_recorded_file_can_supply_the_rate_for_an_unknown_file() -> None:
    kinds = {f"new.py::test_{i}": "plain" for i in range(10)}
    kinds |= {"old.py::test_0": "plain", "old.py::test_1": "plain"}
    # 2 tests in 50s: 25s each, so new.py's 10 count 250s.
    planned = plan(kinds, "plain", 2, {"old.py": 50.0, "gone.py": 999.0})
    assert planned.seconds["new.py::test_0"] == 25.0
    assert planned.load(1) + planned.load(2) == 300.0


def test_a_new_file_uses_nearby_files_for_its_floor_and_test_rate() -> None:
    measured = {
        f"plugins/{plugin}/tests/{seconds}.py": float(seconds)
        for plugin, times in [("first", (10, 20, 30)), ("second", (50, 60, 70))]
        for seconds in times
    }
    measured["server/tests/expensive.py"] = 1_000.0
    counts = dict.fromkeys(measured, 10)
    small, large = "plugins/first/tests/small.py", "plugins/first/tests/large.py"
    new_plugin = "plugins/new/tests/test_workflow.py"
    counts.update({small: 1, large: 20, new_plugin: 2})

    weights = file_weights(counts, {**measured, "plugins/new/tests/deleted.py": 99_999.0})

    # First plugin: the upper-quartile file took 25s, the median rate is 2s/test.
    assert weights[small] == 25
    assert weights[large] == 40
    # A new plugin borrows from the six files in plugins/, whose upper quartile is 57.5s.
    assert weights[new_plugin] == 57.5
    assert {f: weights[f] for f in measured} == measured
    assert set(weights) == set(counts)
    assert weights == file_weights(dict(reversed(counts.items())), dict(reversed(measured.items())))


def test_unmeasured_files_have_positive_weights_when_the_kind_has_no_measurable_times() -> None:
    counts = {"fast.py": 4, "new.py": 8}
    assert file_weights(counts, {}) == {"fast.py": 4.0, "new.py": 8.0}
    assert file_weights(counts, {"fast.py": 0.0}) == {"fast.py": 0.0, "new.py": 8.0}


def test_a_sparse_directory_borrows_from_its_family_before_the_whole_suite() -> None:
    measured = {
        "plugins/a/tests/one.py": 4.0,
        "plugins/a/tests/two.py": 6.0,
        "plugins/b/tests/three.py": 10.0,
        "server/tests/unrelated.py": 100.0,
    }
    new_file = "plugins/a/tests/new.py"
    counts = dict.fromkeys(measured, 10) | {new_file: 1}
    assert file_weights(counts, measured)[new_file] == 8.0


def test_additional_cases_use_the_measured_count_and_rate_or_a_faster_files_peer_rate(
    tmp_path: Path,
) -> None:
    path = tmp_path / "times.json"
    path.write_text(
        json.dumps(
            {
                "3.12": {
                    "plain": {
                        "slow.py": {"tests": 2, "seconds": 20.0},
                        "fast.py": {"tests": 4, "seconds": 0.0},
                        "medium.py": {"tests": 10, "seconds": 20.0},
                        "another.py": {"tests": 10, "seconds": 20.0},
                        "legacy.py": 8.0,
                    }
                }
            }
        )
    )
    recordings = pytest_shards.recorded_durations(path, "3.12", "plain")
    assert "cases" not in recordings["slow.py"]  # type: ignore[operator]
    counts = {"slow.py": 5, "fast.py": 7, "medium.py": 8, "another.py": 10, "legacy.py": 4}

    # Slow's own measured rate is 10s/test. Fast's original cases rounded to zero;
    # its three additional cases use the median measured peer rate of 2s/test.
    assert file_weights(counts, recordings) == {
        "slow.py": 50.0,
        "fast.py": 6.0,
        "medium.py": 16.0,
        "another.py": 20.0,
        "legacy.py": 8.0,
    }
    assert file_weights({"fast.py": 5}, recordings) == {"fast.py": 1.0}


def test_a_smaller_browser_matrix_uses_only_its_share_of_a_files_time() -> None:
    assert file_weights({"browser.py": 4}, {"browser.py": {"tests": 6, "seconds": 90.0}}) == {
        "browser.py": 60.0
    }


def test_recorded_tests_are_read_with_their_file(tmp_path: Path) -> None:
    path = tmp_path / "times.json"
    long = {"tests": 2, "seconds": 9.0, "cases": {"test_a": 5.0, "test_b[x]": 4.0}}
    path.write_text(json.dumps({"3.12": {"plain": {"long.py": long}}}))
    assert pytest_shards.recorded_durations(path, "3.12", "plain") == {"long.py": long}
    long["cases"] = {"test_a": -1.0}
    path.write_text(json.dumps({"3.12": {"plain": {"long.py": long}}}))
    with pytest.raises(ValueError, match=r"long\.py::test_a needs finite nonnegative seconds"):
        pytest_shards.recorded_durations(path, "3.12", "plain")


def test_without_recordings_shards_balance_test_counts() -> None:
    sizes = {"a.py": 6, "b.py": 3, "c.py": 3}
    kinds = {f"{f}::test_{i}": "plain" for f, n in sizes.items() for i in range(n)}
    shards = assign(kinds, "plain", 2, {})
    assert sum(1 for s in shards.values() if s == 1) == 6
    assert sum(1 for s in shards.values() if s == 2) == 6


def test_the_split_does_not_depend_on_collection_order() -> None:
    kinds = {f"{f}.py::test_{i}": "plain" for f in "abcdefg" for i in range(len(f) + 2)}
    backwards = dict(reversed(list(kinds.items())))
    assert assign(kinds, "plain", 3, {}) == assign(backwards, "plain", 3, {})


def test_worksteal_starts_a_measured_single_test_file_in_its_own_worker_slice() -> None:
    # 7 items / 2 workers splits 3 + 4. The large module keeps its existing order;
    # neither the unmeasured file nor tests in another slice change the membership.
    ids = ["big::a", "big::b", "slow::only", "big::c", "new::a", "short::x", "long::y"]
    seconds = {"big": 2000.0, "slow": 600.0, "short": 8.0, "long": 90.0}
    assert pytest_shards.start_long_singletons_early(ids, 2, seconds) == [
        "slow::only",
        "big::a",
        "big::b",
        "long::y",
        "big::c",
        "new::a",
        "short::x",
    ]
    assert pytest_shards.start_long_singletons_early(ids, 2, {}) == ids
    assert pytest_shards.start_long_singletons_early(ids, len(ids) + 2, seconds) == ids


def test_a_shard_is_kind_k_of_n() -> None:
    assert pytest_shards.Shard.parse("browser:2/3") == pytest_shards.Shard("browser", 2, 3)
    for bad in ("plain", "plain:0/2", "plain:3/2", "gpu:1/1", "plain:1/2/3"):
        with pytest.raises(pytest.UsageError):
            pytest_shards.Shard.parse(bad)


def _run_shards(tmp_path: Path, shards: list[str]) -> Path:
    """Runs a small suite in each shard, in parallel workers as CI does."""
    for name, text in SUITE.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    reports = tmp_path / "reports"
    # Not this run's plugins and settings: only the shards' and pytest-xdist's.
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(CI),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    for shard in shards:
        done = subprocess.run(  # noqa: S603 - fixed argv
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-p",
                "xdist.plugin",
                "-p",
                "pytest_shards",
                "-n",
                "2",
                "--dist",
                "worksteal",
                "--shard",
                shard,
                "--shard-report",
                str(reports / shard.replace(":", "-").replace("/", "-")),
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert done.returncode == 0, done.stdout + done.stderr
    return reports


def test_durations_from_outside_the_suite_leave_its_rootdir_and_ini_alone(
    tmp_path: Path,
) -> None:
    suite = tmp_path / "suite"
    suite.mkdir()
    for name, text in SUITE.items():
        (suite / name).write_text(text, encoding="utf-8")
    durations = tmp_path / "durations.json"
    durations.write_text(json.dumps({pytest_shards.python_version(): {"plain": {}}}))
    done = subprocess.run(  # noqa: S603 - fixed argv
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            "pytest_shards",
            "--shard",
            "plain:1/1",
            f"--shard-durations={durations}",
        ],
        cwd=suite,
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(CI),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"rootdir: {suite}" in done.stdout
    assert "configfile: pytest.ini" in done.stdout


def test_every_test_runs_in_exactly_one_shard(tmp_path: Path) -> None:
    reports = _run_shards(tmp_path, ["plain:1/2", "plain:2/2", "worker:1/1", "browser:1/1"])

    loaded, errors = shard_summary.load(reports)
    assert errors == []
    assert shard_summary.check(loaded) == []
    ran = [n for r in loaded for n in r.seconds]
    assert sorted(ran) == sorted(ALL)
    by_shard = {r.label.split(" ", 2)[2]: {n.split("::")[0] for n in r.seconds} for r in loaded}
    assert by_shard["worker 1/1"] == {"test_worker.py"}
    assert by_shard["browser 1/1"] == {"test_pages.py"}
    # Unmeasured, every test counts the same: test_mixed.py has 5 of the 8 plain tests, more
    # than half a shard's share, so it's cut in pieces. The others stay whole.
    assert {"test_mixed.py", "test_more.py", "test_last.py"} == (
        by_shard["plain 1/2"] | by_shard["plain 2/2"]
    )
    assert by_shard["plain 1/2"] & by_shard["plain 2/2"] == {"test_mixed.py"}
    # The session's fixtures set up the worker, not the test that first needed them.
    more = next(r for r in loaded if "test_more.py::test_a" in r.seconds)
    assert more.seconds["test_more.py::test_a"] < 0.5
    assert sum(more.session_setup.values()) >= 0.5
    assert list(more.session_setup) == ["gw0"] or list(more.session_setup) == ["gw1"]
    assert more.planned == {1: 4.0, 2: 4.0}

    out = tmp_path / "durations.json"
    summary = tmp_path / "summary.md"
    workflow = _workflow(
        tmp_path,
        [("plain", 1, 2), ("plain", 2, 2), ("worker", 1, 1), ("browser", 1, 1)],
    )
    args = [
        str(reports),
        "--workflow",
        str(workflow),
        "--durations",
        str(out),
        "--markdown",
        str(summary),
    ]
    assert shard_summary.main(args) == 0
    recorded = json.loads(out.read_text(encoding="utf-8"))
    python = pytest_shards.python_version()
    assert set(recorded[python]) == {"plain", "worker", "browser"}
    assert set(recorded[python]["worker"]) == {"test_worker.py"}
    assert recorded[python]["plain"]["test_mixed.py"]["tests"] == 5
    assert recorded[python]["plain"]["test_mixed.py"]["seconds"] >= 0.0
    assert pytest_shards.recorded_durations(out, python, "worker") == recorded[python]["worker"]
    assert f"Python {python} browser 1/1" in summary.read_text(encoding="utf-8")


def _report(
    python: str, kind: str, shard: int, count: int, seconds: dict[str, float]
) -> shard_summary.Report:
    return shard_summary.Report(
        name=f"{python}-{kind}-{shard}",
        python=python,
        kind=kind,
        shard=shard,
        count=count,
        kinds=dict.fromkeys(seconds, kind),
        shards=dict.fromkeys(seconds, shard),
        seconds=seconds,
        planned={},
        session_setup={},
    )


def test_long_files_with_few_tests_record_each_and_times_are_averaged_with_the_last() -> None:
    long = {f"long.py::test_{i}": 100.0 + i for i in range(4)}
    many = {f"many.py::test_{i}": 2.0 for i in range(300)}
    short = {"short.py::test": 1.0, "short.py::other": 3.0}
    reports = [_report("3.12", "plain", 1, 1, long | many | short)]

    fresh = shard_summary.durations(reports)["3.12"]["plain"]
    assert fresh["long.py"] == {
        "tests": 4,
        "seconds": 406.0,
        "cases": {"test_0": 100.0, "test_1": 101.0, "test_2": 102.0, "test_3": 103.0},
    }
    assert fresh["many.py"] == {"tests": 300, "seconds": 600.0}
    assert fresh["short.py"] == {"tests": 2, "seconds": 4.0}

    previous: shard_summary.Recorded = {
        "3.12": {
            "plain": {
                "long.py": {"tests": 4, "seconds": 206.0, "cases": {"test_0": 50.0}},
                # A different count: the file changed, so only this run's time counts.
                "short.py": {"tests": 3, "seconds": 400.0},
            }
        }
    }
    averaged = shard_summary.durations(reports, previous)["3.12"]["plain"]
    assert averaged["long.py"]["seconds"] == 306.0
    assert averaged["long.py"]["cases"]["test_0"] == 75.0
    assert averaged["long.py"]["cases"]["test_3"] == 103.0
    assert averaged["short.py"] == fresh["short.py"]


def test_a_shard_much_longer_than_its_kinds_mean_is_a_warning() -> None:
    reports = [
        _report("3.12", "plain", 1, 3, {"a.py::t": 130.0}),
        _report("3.12", "plain", 2, 3, {"b.py::t": 90.0}),
        _report("3.12", "plain", 3, 3, {"c.py::t": 80.0}),
        _report("3.14", "plain", 1, 2, {"a.py::t": 110.0}),
        _report("3.14", "plain", 2, 2, {"b.py::t": 90.0}),
    ]
    assert shard_summary.uneven(reports) == [
        "Python 3.12 plain 1/3 took 2.2 min of tests, 30% over the mean of its kind's shards"
    ]


def _workflow(
    tmp_path: Path, shards: list[tuple[str, int, int]], python: str | None = None
) -> Path:
    """A workflow whose job runs these shards on this Python (and, with ``python``, the
    plain ones on that version too), laid out as ci.yml lays its matrix out."""
    version = pytest_shards.python_version()
    entries = [(version, *s) for s in shards]
    if python is not None:
        entries += [(python, *s) for s in shards if s[0] == "plain"]
    lines = [
        "jobs:",
        "  lint:",
        "    strategy:",
        "      matrix:",
        "        include:",
        '          - { python: "9.9", kind: plain, shard: 1, shards: 1 }',
        "  python-tests:",
        "    strategy:",
        "      matrix:",
        "        include:",
        *(
            f'          - {{ python: "{p}", kind: {k}, shard: {n}, shards: {c} }}'
            for p, k, n, c in entries
        ),
        "  python-summary:",
        "    needs: python-tests",
    ]
    path = tmp_path / "ci.yml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_the_shards_expected_are_the_workflows_matrix() -> None:
    """Read each declared version and kind from the post-merge workflow's test job."""
    found = shard_summary.matrix(CI.parents[1] / ".github/workflows/post-merge.yml")
    assert {(p, k) for p, k, _, _ in found} == {
        ("3.14", "plain"),
        ("3.14", "worker"),
        ("3.14", "browser"),
    }
    for python, kind in {(p, k) for p, k, _, _ in found}:
        group = sorted((n, c) for p, k, n, c in found if (p, k) == (python, kind))
        (count,) = {c for _, c in group}
        assert [n for n, _ in group] == list(range(1, count + 1)), (python, kind)


def test_a_version_whose_reports_are_all_missing_fails_the_check(tmp_path: Path) -> None:
    """Every report of one Python version gone: its tests all ran on the other version, so
    only the workflow's matrix says something's missing."""
    reports = _run_shards(tmp_path, ["plain:1/2", "plain:2/2", "worker:1/1", "browser:1/1"])
    loaded, errors = shard_summary.load(reports)
    assert errors == [] and shard_summary.check(loaded) == []
    shards = [("plain", 1, 2), ("plain", 2, 2), ("worker", 1, 1), ("browser", 1, 1)]
    workflow = _workflow(tmp_path, shards, python="3.11")
    found = shard_summary.expected(loaded, shard_summary.matrix(workflow))
    assert found == [
        "Python 3.11 plain 1/2: in the workflow's matrix, but no report",
        "Python 3.11 plain 2/2: in the workflow's matrix, but no report",
    ]
    assert shard_summary.main([str(reports), "--workflow", str(workflow)]) == 1
    # And a report the matrix doesn't run is one too many.
    fewer = _workflow(tmp_path, shards[:3])
    assert shard_summary.expected(loaded, shard_summary.matrix(fewer)) == [
        f"Python {pytest_shards.python_version()} browser 1/1: a report, but not in the "
        "workflow's matrix"
    ]


def test_a_missing_shard_fails_the_check(tmp_path: Path) -> None:
    reports = _run_shards(tmp_path, ["plain:1/2", "worker:1/1", "browser:1/1"])

    loaded, errors = shard_summary.load(reports)
    found = shard_summary.check(loaded)

    assert errors == []
    assert any("expected shards 1 to 2, found [1]" in e for e in found)
    assert any("ran in no plain shard" in e for e in found)
    assert any("ran on no Python version" in e for e in found)


def test_a_kind_no_version_runs_fails_the_check(tmp_path: Path) -> None:
    reports = _run_shards(tmp_path, ["plain:1/1", "worker:1/1"])

    loaded, _ = shard_summary.load(reports)

    assert shard_summary.check(loaded) == [
        "2 tests ran on no Python version: test_pages.py::test_one, test_pages.py::test_two"
    ]


def test_a_shard_run_twice_or_disagreeing_fails_the_check(tmp_path: Path) -> None:
    reports = _run_shards(tmp_path, ["plain:1/1", "worker:1/1", "browser:1/1"])
    loaded, _ = shard_summary.load(reports)
    browser = next(r for r in loaded if r.kind == "browser")
    plain = next(r for r in loaded if r.kind == "plain")
    changed = shard_summary.Report(
        **{**vars(plain), "name": "other", "kinds": {**plain.kinds, "test_new.py::test": "plain"}}
    )

    twice = shard_summary.check([*loaded, browser])
    disagreeing = shard_summary.check([*loaded, changed])

    assert any("expected shards 1 to 1, found [1, 1]" in e for e in twice)
    assert any("2 tests ran in Python" in e and "test_pages.py::test_one" in e for e in twice)
    assert any("collected a different suite" in e for e in disagreeing)


def test_a_shard_without_its_reports_fails_the_check(tmp_path: Path) -> None:
    (tmp_path / "python-3.14-plain-1").mkdir()
    _, errors = shard_summary.load(tmp_path)
    assert errors == ["python-3.14-plain-1: no plan.json"]


def test_timing_caches_only_restore_the_same_migration_selection() -> None:
    workflow = yaml.safe_load((CI.parents[1] / ".github/workflows/post-merge.yml").read_text())
    jobs = workflow["jobs"]
    restore = next(
        step["with"]
        for step in jobs["shard-durations"]["steps"]
        if step.get("uses", "").startswith("actions/cache/restore@")
    )
    save = next(
        step["with"]
        for step in jobs["python-summary"]["steps"]
        if step.get("uses", "").startswith("actions/cache/save@")
    )
    duration_output = jobs["shard-durations"]["outputs"]["migrations"]
    assert duration_output == "${{ steps.diff.outputs.migrations }}"
    prefix = restore["restore-keys"]
    assert prefix == "test-durations-v2-${{ steps.diff.outputs.migrations }}-"
    assert restore["key"] == prefix + "none"
    save_prefix = "test-durations-v2-${{ needs.shard-durations.outputs.migrations }}-"
    assert save["key"].startswith(save_prefix)

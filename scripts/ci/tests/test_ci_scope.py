import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CI = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("suite", ["pr", "pr-with-migrations", "nightly"])
def test_ci_suite_is_selected_before_shard_planning(tmp_path: Path, suite: str) -> None:
    tests = tmp_path / "server/tests"
    tests.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tests / "test_plugin_migrations.py").write_text("def test_migration(): pass\n")
    (tests / "test_selection.py").write_text(
        "import pytest\n"
        "@pytest.fixture(params=['chromium', 'firefox', 'webkit'])\n"
        "def browser(request): return request.param\n"
        "@pytest.mark.parametrize('color_scheme', ['light', 'dark'])\n"
        "def test_page(browser, color_scheme): pass\n"
        "@pytest.mark.parametrize('scheme', ['light', 'dark'])\n"
        "def test_component(browser, scheme): pass\n"
        "@pytest.mark.parametrize('theme', ['light', 'dark'])\n"
        "def test_story(browser, theme): pass\n"
        "def test_plain(): pass\n"
    )
    report = tmp_path / "reports"
    result = subprocess.run(  # noqa: S603 - run the repository pytest plugins on fixtures above
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:django",
            "--collect-only",
            "-q",
            "-p",
            "pytest_ci_scope",
            f"--ci-suite={suite}",
            "-p",
            "pytest_shards",
            "--shard=browser:1/1",
            f"--shard-report={report}",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(CI)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    plan = json.loads((report / "plan.json").read_text())
    files = set(plan["kinds"])
    browser_cases = {f.rsplit("::", 1)[1] for f in plan["shards"]}
    engines = (
        ["firefox-dark", "webkit-dark"]
        if suite == "nightly"
        else ["chromium-light", "chromium-dark", "firefox-light", "webkit-light"]
    )
    assert browser_cases == {
        f"{case}[{engine}]"
        for case in ("test_page", "test_component", "test_story")
        for engine in engines
    }
    assert any(f.endswith("::test_migration") for f in files) == (suite != "pr")
    assert any(f.endswith("::test_plain") for f in files) == (suite != "nightly")

import os
import subprocess
from pathlib import Path

import pytest
from nightly_failures import failed_tests

CI = Path(__file__).resolve().parents[1]
ROOT = CI.parents[1]


def test_nightly_report_lists_and_deduplicates_failing_test_cases(tmp_path: Path) -> None:
    for name in ("plain-1", "plain-2"):
        shard = tmp_path / name
        shard.mkdir()
        (shard / "junit.xml").write_text(
            "<testsuites><testsuite>"
            '<testcase classname="test_browser" name="test_tab[webkit-dark]"><failure/></testcase>'
            '<testcase classname="test_plugin" name="test_rollback"><error/></testcase>'
            '<testcase classname="test_plugin" name="test_apply"/>'
            "</testsuite></testsuites>"
        )
    assert failed_tests(tmp_path) == [
        "test_browser::test_tab[webkit-dark]",
        "test_plugin::test_rollback",
    ]


@pytest.mark.parametrize("found", [True, False], ids=["exact-commit", "no-matching-run"])
def test_release_requires_success_for_the_exact_commit(tmp_path: Path, found: bool) -> None:
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"],  # noqa: S607 - Git on PATH
        cwd=ROOT,
        text=True,
    ).strip()
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" > "$API_ARGS"\n'
        'if [ "$NIGHTLY_FOUND" = yes ]; then echo https://example.org/nightly; fi\n'
    )
    gh.chmod(0o755)
    args = tmp_path / "args"
    result = subprocess.run(  # noqa: S603 - repository's gate with the recording gh above
        [str(CI / "require-nightly.sh"), "example/repo"],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "API_ARGS": str(args),
            "NIGHTLY_FOUND": "yes" if found else "no",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    query = args.read_text().splitlines()
    assert "repos/example/repo/actions/workflows/nightly.yml/runs" in query
    assert {"branch=main", f"head_sha={head}", "status=success"} <= set(query)
    assert result.returncode == (0 if found else 1)
    assert head in (result.stdout if found else result.stderr)


def test_the_nightly_issue_hears_from_every_job() -> None:
    """A job left out of the report's needs could fail every night without anyone told."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "nightly.yml").read_text())["jobs"]
    report = jobs.pop("report")
    assert sorted(report["needs"]) == sorted(jobs)
    result = report["steps"][-1]["env"]["RESULT"]
    for job in jobs:
        assert f"needs.{job}.result == 'success'" in result

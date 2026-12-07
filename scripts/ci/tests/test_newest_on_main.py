"""Only a push whose commit is still main's newest code starts the post-merge suites."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "newest-on-main.sh"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed Git command
        ["git", "-C", str(repo), *args],  # noqa: S607 - Git on PATH
        text=True,
        check=True,
        capture_output=True,
    ).stdout.strip()


def _commit(repo: Path, path: str) -> str:
    dest = repo / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(f"Changed by the CI test: {path}.", encoding="utf-8")
    _git(repo, "add", "--", path)
    _git(repo, "commit", "--quiet", "-m", f"Change {path}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    """GitHub's main (a bare origin, where pushes land) and the run's checkout of it."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(origin))
    upstream = tmp_path / "upstream"
    _git(tmp_path, "clone", "--quiet", str(origin), str(upstream))
    for key, value in [
        ("user.email", "ci@example.com"),
        ("user.name", "CI"),
        ("commit.gpgsign", "false"),
    ]:
        _git(upstream, "config", key, value)
    _git(upstream, "checkout", "--quiet", "-b", "main")
    _commit(upstream, "server/src/app.py")
    _git(upstream, "push", "--quiet", "origin", "main")
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", "--quiet", str(origin), str(checkout))
    return upstream, checkout


def _push(upstream: Path, path: str) -> str:
    sha = _commit(upstream, path)
    _git(upstream, "push", "--quiet", "--force", "origin", "HEAD:main")
    return sha


def _run(
    checkout: Path, sha: str, head: str | None, tmp_path: Path
) -> subprocess.CompletedProcess[str]:
    """Run the script with gh answering `head` for main (None: the API fails)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    if head is None:
        gh.write_text("#!/bin/sh\necho 'HTTP 502' >&2\nexit 1\n")
    else:
        gh.write_text(
            f'#!/bin/sh\n[ "$2" = repos/owner/iki/git/ref/heads/main ] || exit 2\necho {head}\n'
        )
    (bin_dir / "sleep").write_text("#!/bin/sh\n")
    for stub in (gh, bin_dir / "sleep"):
        stub.chmod(0o755)
    output, summary = tmp_path / "output", tmp_path / "summary"
    output.write_text("")
    summary.write_text("")
    return subprocess.run(  # noqa: S603 - the repository's own script
        [str(SCRIPT)],
        cwd=checkout,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "REPO": "owner/iki",
            "SHA": sha,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
        text=True,
        capture_output=True,
        check=False,
    )


def _newest(result: subprocess.CompletedProcess[str], tmp_path: Path) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    lines = (tmp_path / "output").read_text().splitlines()
    assert len(lines) == 1, lines
    assert (tmp_path / "summary").read_text().strip(), "the summary says why"
    return lines[0]


def test_the_head_of_main_runs_its_suites(repos: tuple[Path, Path], tmp_path: Path) -> None:
    _, checkout = repos
    sha = _git(checkout, "rev-parse", "HEAD")
    assert _newest(_run(checkout, sha, sha, tmp_path), tmp_path) == "newest=true"


def test_a_stale_run_skips_its_suites_for_newer_code(
    repos: tuple[Path, Path], tmp_path: Path
) -> None:
    upstream, checkout = repos
    sha = _git(checkout, "rev-parse", "HEAD")
    # Pushed after the run's checkout: the script fetches it.
    head = _push(upstream, "web/app/src/main.tsx")
    result = _run(checkout, sha, head, tmp_path)
    assert _newest(result, tmp_path) == "newest=false"
    assert "skipped its post-merge suites" in (tmp_path / "summary").read_text()


def test_newer_documentation_alone_does_not_make_a_run_stale(
    repos: tuple[Path, Path], tmp_path: Path
) -> None:
    upstream, checkout = repos
    sha = _git(checkout, "rev-parse", "HEAD")
    _push(upstream, "docs/guide.md")
    head = _push(upstream, "README.md")
    assert _newest(_run(checkout, sha, head, tmp_path), tmp_path) == "newest=true"


def test_code_anywhere_after_this_commit_makes_it_stale(
    repos: tuple[Path, Path], tmp_path: Path
) -> None:
    upstream, checkout = repos
    sha = _git(checkout, "rev-parse", "HEAD")
    _push(upstream, "server/src/models.py")
    head = _push(upstream, "docs/guide.md")
    assert _newest(_run(checkout, sha, head, tmp_path), tmp_path) == "newest=false"


def test_a_commit_no_longer_on_main_is_stale(repos: tuple[Path, Path], tmp_path: Path) -> None:
    upstream, checkout = repos
    sha = _git(checkout, "rev-parse", "HEAD")
    _git(upstream, "checkout", "--quiet", "--orphan", "rewritten")
    head = _push(upstream, "docs/guide.md")
    assert _newest(_run(checkout, sha, head, tmp_path), tmp_path) == "newest=false"
    assert "no longer on main" in (tmp_path / "summary").read_text()


def test_fails_rather_than_guess_when_main_cannot_be_read(
    repos: tuple[Path, Path], tmp_path: Path
) -> None:
    _, checkout = repos
    sha = _git(checkout, "rev-parse", "HEAD")
    result = _run(checkout, sha, None, tmp_path)
    assert result.returncode == 1
    assert "Could not read the head of main" in result.stdout
    assert (tmp_path / "output").read_text() == ""

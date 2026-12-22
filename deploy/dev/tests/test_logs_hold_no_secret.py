"""A check that a pod's logs never hold a secret fails whenever it can't say they don't."""

import shutil
import subprocess
from pathlib import Path

import pytest

LIBRARY = Path(__file__).resolve().parents[1] / "recovery-lib.sh"
# token_urlsafe can start with a dash, which a search mustn't take for an option.
SECRET = "-Xq3_publisher-password"
BASH = shutil.which("bash") or "/bin/bash"


def check(logs: str, *, kc: str = "cat", then: str = "") -> int:
    """Runs the check on ``logs``, as ``kc logs`` gives them, after ``then`` (Bash)."""
    result = subprocess.run(  # noqa: S603 - checked-in Bash function against a fixture
        [
            BASH,
            "-ec",
            f'source "$1"; kc() {{ {kc}; }}; {then} logs_hold_no_secret deployment/recovery "$2"',
            "test",
            str(LIBRARY),
            SECRET,
        ],
        input=logs,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode


def test_logs_without_the_secret_pass() -> None:
    assert check("LOG:  statement: CREATE SUBSCRIPTION iki CONNECTION '...'\n") == 0


@pytest.mark.parametrize("where", ["first", "last", "only"])
def test_logs_holding_the_secret_fail(where: str) -> None:
    lines = [f"LOG:  line {n}" for n in range(20_000)]
    leak = f"LOG:  statement: CREATE SUBSCRIPTION iki CONNECTION 'password={SECRET}'"
    logs = {"first": [leak, *lines], "last": [*lines, leak], "only": [leak]}[where]
    assert check("\n".join(logs) + "\n") == 1


def test_logs_it_cant_read_fail() -> None:
    assert check("", kc="return 1") == 1


def test_a_search_that_cant_run_fails() -> None:
    # No grep on PATH: the check can't search, so it can't say the logs are clean.
    assert check("LOG:  nothing to see\n", then="PATH=;") == 1

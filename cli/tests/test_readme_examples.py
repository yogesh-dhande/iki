"""The plugin examples in cli/README.md run as written, in a copy of Iki's checkout.

Each example names the edit it follows, which is made first. A line of the README's output
that is `…` stands for any lines, and `…/` in a line for any path up to there.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "cli" / "README.md").read_text(encoding="utf-8")
CONSOLE = re.compile(r"^```console\n\$ (?P<command>[^\n]+)\n(?P<output>.*?)^```$", re.M | re.S)

pytestmark = pytest.mark.server_tools


def example(prefix: str) -> tuple[list[str], list[str]]:
    """The command whose words start with ``prefix``, and the output the README gives."""
    (found,) = [m for m in CONSOLE.finditer(README) if m["command"].startswith(prefix)]
    return found["command"].split()[1:], found["output"].splitlines()


def matches(expected: list[str], actual: list[str]) -> bool:
    if not expected:
        return not actual
    line, *rest = expected
    if line == "…":
        return any(matches(rest, actual[i:]) for i in range(len(actual) + 1))
    if not actual:
        return False
    pattern = re.escape(line).replace(re.escape("…/"), ".*/")
    return re.fullmatch(pattern, actual[0]) is not None and matches(rest, actual[1:])


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """The plugins and the development cluster's lockfile and settings, where the examples
    run."""
    root = tmp_path / "iki"
    shutil.copytree(ROOT / "plugins", root / "plugins")
    dev = root / "deploy" / "dev"
    shutil.copytree(ROOT / "deploy" / "dev" / "settings", dev / "settings")
    shutil.copy(ROOT / "deploy" / "dev" / "plugins.lock.yaml", dev)
    return root


def run(checkout: Path, args: list[str], answers: str = "") -> tuple[int, list[str]]:
    """Its exit code and what it printed, both streams in the order a terminal shows."""
    done = subprocess.run(  # noqa: S603 - this interpreter, the iki CLI
        [sys.executable, "-m", "iki_cli", *args],
        cwd=checkout,
        input=answers,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
        env={**{k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}, "NO_COLOR": "1"},
    )
    return done.returncode, done.stdout.splitlines()


def edit(file: Path, old: str, new: str) -> None:
    text = file.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    file.write_text(text.replace(old, new), encoding="utf-8")


def test_validate_finds_the_unit_mistake(checkout: Path) -> None:
    args, expected = example("iki plugin validate")
    edit(checkout / "plugins/protein/types/protein.yaml", "    unit: u\n", "    unit: Da\n")
    code, printed = run(checkout, args)
    assert code == 1
    assert matches(expected, [line for line in printed if line]), "\n".join(printed)


def test_makemigrations_asks_about_the_rename(checkout: Path) -> None:
    args, expected = example("iki plugin makemigrations")
    edit(checkout / "plugins/protein/types/protein.yaml", "\n  gene:\n", "\n  gene_symbol:\n")
    code, printed = run(checkout, args, answers="y\n")
    assert code == 0, "\n".join(printed)
    # The answer the README shows is typed, so it isn't in the output.
    printed = "\n".join(printed).replace("[y/N] ", "[y/N] y\n").splitlines()
    assert matches(expected, printed), "\n".join(printed)


def test_build_packages_a_complete_set(checkout: Path) -> None:
    args, expected = example("iki plugin build")
    code, printed = run(checkout, args)
    assert code == 0, "\n".join(printed)
    assert printed == expected
    assert (checkout / "build/plugins/iki_plugin_iki__dna/manifest.json").is_file()

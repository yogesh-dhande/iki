"""The one recipe for running the CLI and worker from a source checkout, and the one for
copying the plugin template: what they run is in this checkout, every page that pins a
release links the recipe, and the template copy, run as written, gives a plugin repository."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLI_README = ROOT / "cli" / "README.md"
TEMPLATE_README = ROOT / "plugin-template" / "README.md"
RECIPE = "cli/README.md#from-a-source-checkout"
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)


def section(path: Path, heading: str) -> str:
    return path.read_text(encoding="utf-8").split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0]


def commands(text: str) -> list[list[str]]:
    """The words of each line in the text's first shell block."""
    body = next(body for language, body in FENCE.findall(text) if language == "sh")
    return [shlex.split(line) for line in body.splitlines() if line.strip()]


def slug(heading: str) -> str:
    """GitHub's anchor for a heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def test_the_source_recipe_runs_what_this_checkout_has() -> None:
    steps = commands(section(CLI_README, "## From a source checkout"))
    assert steps[0][:2] == ["git", "clone"] and steps[1] == ["cd", "iki"]
    assert ["uv", "sync", "--locked"] in steps
    make = [step[1:] for step in steps if step[0] == "make"]
    assert make == [["test-wasm"]]
    targets = re.findall(r"^([a-z][\w-]*):", (ROOT / "Makefile").read_text(), re.M)
    assert "test-wasm" in targets

    [cargo] = [step for step in steps if step[0].startswith("(cd")]
    assert cargo[:2] == ["(cd", "worker"]
    package = cargo[cargo.index("-p") + 1].rstrip(")")
    manifest = ROOT / "worker" / "crates" / package / "Cargo.toml"
    assert f'name = "{package}"' in manifest.read_text()
    assert (manifest.parent / "src" / "main.rs").is_file()
    assert "--release" in cargo

    # The PATH names where uv puts the CLI and where cargo puts a release build.
    [export] = [step for step in steps if step[0] == "export"]
    entries = export[1].removeprefix("PATH=").split(":")
    assert entries == ["$PWD/.venv/bin", "$PWD/worker/target/release", "$PATH"]
    config = ROOT / "worker" / ".cargo" / "config.toml"
    assert "target-dir" not in (config.read_text() if config.exists() else "")
    assert 'iki = "iki_cli.main:main"' in (ROOT / "cli" / "pyproject.toml").read_text()
    assert ["iki", "--version"] in steps and ["iki-worker", "--version"] in steps


def test_each_page_that_pins_a_release_links_the_source_recipe() -> None:
    heading = "From a source checkout"
    assert f"\n## {heading}\n" in CLI_README.read_text()
    assert RECIPE.endswith(slug(heading))
    for page in (
        "README.md",
        "worker/README.md",
        "plugin-template/README.md",
        "plugin-template/.github/workflows/ci.yml",
    ):
        assert RECIPE in (ROOT / page).read_text(), page
    assert "#from-a-source-checkout" in CLI_README.read_text()


def test_the_template_copy_runs_as_written(tmp_path: Path) -> None:
    checkout = tmp_path / "iki"
    checkout.mkdir()
    shutil.copytree(ROOT / "plugin-template", checkout / "plugin-template", symlinks=True)
    steps = commands(section(TEMPLATE_README, "## Copy and test the plugin"))
    assert steps[0][:2] == ["cp", "-R"]
    script = "\n".join(shlex.join(step) for step in steps)
    subprocess.run(  # noqa: S603 - the README's own commands, in a scratch directory
        ["bash", "-euc", script],  # noqa: S607 - bash from the PATH
        cwd=checkout,
        check=True,
        capture_output=True,
    )
    copy = tmp_path / steps[0][-1].removeprefix("../")
    for kept in ("plugin.yaml", ".github/workflows/ci.yml", ".agents/skills", "tests"):
        assert (copy / kept).exists(), kept
    assert (copy / ".git").is_dir()


def test_the_examples_copy_with_the_templates_recipe() -> None:
    index = ROOT / "examples" / "plugins" / "README.md"
    text = index.read_text()
    assert "plugin-template/README.md#" + slug("Copy and test the plugin") in text
    assert "\n## Copy and test the plugin\n" in TEMPLATE_README.read_text()
    assert not [body for language, body in FENCE.findall(text) if "rsync" in body or "cp " in body]

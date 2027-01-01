"""The whole catalogue uses the source schema and round-trips as compiled declarations."""

from __future__ import annotations

from pathlib import Path

import pytest

from iki_spec import validate
from iki_spec.builtin import CORE_DIRECTORY
from iki_spec.first_party_dependencies import dependency_closures
from iki_spec.model import plugin_from_dict, plugin_to_dict

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "plugins"
EXAMPLES = ROOT / "examples" / "plugins"
CATALOGUE = (
    ROOT / "plugin-template",
    *(
        path.parent
        for directory in (PLUGINS, EXAMPLES)
        for path in sorted(directory.glob("*/plugin.yaml"))
    ),
)
pytestmark = pytest.mark.wasm


@pytest.fixture(scope="module")
def closures() -> dict[Path, tuple[Path, ...]]:
    return dependency_closures(PLUGINS, *CATALOGUE)


@pytest.mark.parametrize(
    "directory",
    (*CATALOGUE, CORE_DIRECTORY),
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_catalogue_declarations_round_trip(
    directory: Path, closures: dict[Path, tuple[Path, ...]]
) -> None:
    result = validate.load_plugin(
        directory,
        dependencies=closures.get(directory, ()),
        core=directory == CORE_DIRECTORY,
    )
    assert result.plugin is not None, [(p.code, p.file, p.message) for p in result.problems]
    if directory == ROOT / "plugin-template":
        assert result.notices == []
    stored = plugin_to_dict(result.plugin)
    assert plugin_to_dict(plugin_from_dict(stored)) == stored

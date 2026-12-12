import subprocess
import sys
from pathlib import Path

import pytest

import iki_spec

_SPEC_SOURCE = Path(__file__).resolve().parents[1] / "src"
_MODULES = sorted(
    {
        ".".join(path.relative_to(_SPEC_SOURCE).with_suffix("").parts).removesuffix(".__init__")
        for path in (_SPEC_SOURCE / "iki_spec").rglob("*.py")
    }
)


# These modules receive validation state through the checker context Protocol.
_CHECKERS = {
    "iki_spec.action_helper",
    "iki_spec.actions",
    "iki_spec.apis",
    "iki_spec.calculations",
    "iki_spec.components",
    "iki_spec.launch_checks",
    "iki_spec.notifications",
    "iki_spec.rules",
    "iki_spec.selectors",
    "iki_spec.triggers",
    "iki_spec.workflows",
    "iki_spec.writers.manifest",
}


def test_version_matches_distribution_metadata() -> None:
    assert iki_spec.__version__ == "0.1.0.dev0"
    assert iki_spec.API_VERSION == "iki/v1"


@pytest.mark.parametrize("module", _MODULES)
def test_each_spec_module_can_be_imported_first(module: str) -> None:
    result = subprocess.run(  # noqa: S603 - the current interpreter and checkout modules
        [
            sys.executable,
            "-I",
            "-c",
            "from importlib import import_module\n"
            "import sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import_module(sys.argv[2])\n"
            "if sys.argv[3] == 'checker':\n"
            "    assert 'iki_spec.validate' not in sys.modules",
            str(_SPEC_SOURCE),
            module,
            "checker" if module in _CHECKERS else "",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr

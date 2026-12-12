"""CI runs these tests with pytest alone (`uv run --no-project`), so a docs pull request is
checked without installing Iki. A test that needs one of Iki's packages belongs with that
package's tests, which run where it's installed."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Modules a docs test loads from the checkout by path rather than from an installed package.
FROM_THE_CHECKOUT = {"deploy"}


def imported(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", None) == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            names.add(node.args[0].value.split(".")[0])
    return names


def test_each_docs_test_imports_only_pytest_and_the_standard_library() -> None:
    allowed = set(sys.stdlib_module_names) | {"pytest"} | FROM_THE_CHECKOUT
    found = {
        path.name: sorted(imported(path) - allowed)
        for path in sorted(HERE.glob("*.py"))
        if imported(path) - allowed
    }
    assert found == {}, "Move these checks to the tests of the package they import."

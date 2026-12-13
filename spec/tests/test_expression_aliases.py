"""Check equivalent source spellings across the plugin catalogue."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from iki_spec import validate
from iki_spec.builtin import CORE_DIRECTORY
from iki_spec.first_party_dependencies import dependency_closures
from iki_spec.model import plugin_to_dict
from iki_spec.yamlsource import Document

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


def _spell(
    container: dict[str, Any],
    old: str,
    explicit: str,
    earlier: bool,
    value: Callable[[Any, bool], Any] | None = None,
) -> None:
    source, target = (explicit, old) if earlier else (old, explicit)
    if source in container:
        converted = value(container[source], earlier) if value else container[source]
        if converted is not None:
            container[target] = converted
            del container[source]


def _template(value: str, earlier: bool) -> str | None:
    if earlier:
        return value.replace("[[", "{{").replace("]]", "}}")
    if "[[" in value or "]]" in value:
        # Literal square delimiters in an earlier template retain their source spelling.
        return None
    return value.replace("{{", "[[").replace("}}", "]]")


def _params(values: dict[str, Any], earlier: bool) -> dict[str, Any]:
    def literal(value: object) -> object:
        if earlier and isinstance(value, str) and value.startswith("$"):
            return "$" + value
        if not earlier and isinstance(value, str) and value.startswith("$$"):
            return value[1:]
        return value

    return {name: literal(value) for name, value in values.items()}


def _where(condition: Any, earlier: bool, *, component: bool = False) -> None:
    if isinstance(condition, list):
        for child in condition:
            _where(child, earlier, component=component)
    elif isinstance(condition, dict):
        if "field" in condition and "op" in condition:
            tokens = {"{{ now }}": "now"}
            if component:
                tokens.update({"{{ me }}": "me", "{{ entity }}": "entity"})

            def context(value: object, old: bool) -> str | None:
                if old:
                    return f"{{{{ {value} }}}}"
                return tokens.get(value) if isinstance(value, str) else None

            _spell(condition, "value", "value_from", earlier, context)
        else:
            for key in ("all", "any", "not"):
                _where(condition.get(key), earlier, component=component)


def _component(value: Any, earlier: bool) -> None:
    if isinstance(value, list):
        for child in value:
            _component(child, earlier)
    elif isinstance(value, dict):
        for key, child in value.items():
            if key == "where":
                _where(child, earlier, component=True)
            elif key != "annotations" and not key.startswith("x-"):
                _component(child, earlier)


def _source_variant(document: dict[str, Any], earlier: bool) -> None:
    """Select source positions without consulting the compiler's alias marker walk."""
    kind = document.get("kind")
    if kind == "Trigger":
        _spell(document, "params", "literal_params", earlier, _params)
        _where(document.get("where"), earlier)
    if kind == "Component":
        _component(document, earlier)
    if kind in {"EntityType", "EntityTypeExtension"}:
        _spell(document.get("display", {}), "title", "title_template", earlier, _template)
        _spell(document.get("storage", {}), "label", "label_template", earlier, _template)
        for notification in document.get("notifications", {}).values():
            message = notification.get("message", {})
            _spell(message, "title", "title_template", earlier, _template)
            _spell(message, "body", "body_template", earlier, _template)
            _where(notification.get("where"), earlier)
        for referrers in document.get("referred_by", {}).values():
            _spell(referrers, "where", "where_cel", earlier)
        for field in document.get("fields", {}).values():
            if field.get("type") == "state":
                for state in field["states"].values():
                    for evidence in state.get("evidence", {}).values():
                        _spell(evidence, "where", "where_cel", earlier)


@pytest.mark.parametrize(
    "directory",
    (*CATALOGUE, CORE_DIRECTORY),
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_expression_spellings_compile_to_the_same_declarations(
    directory: Path,
    closures: dict[Path, tuple[Path, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents = validate._documents

    def compiled(earlier: bool) -> dict[str, Any]:
        def source(root: Path, file: Path, checker: validate._Checker) -> list[Document]:
            result = documents(root, file, checker)
            for doc in result:
                if isinstance(doc.data, dict):
                    _source_variant(doc.data, earlier)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(validate, "_documents", source)
            result = validate.load_plugin(
                directory,
                dependencies=closures.get(directory, ()),
                core=directory == CORE_DIRECTORY,
            )
        assert result.plugin is not None, [(p.code, p.file, p.message) for p in result.problems]
        return plugin_to_dict(result.plugin)

    assert compiled(True) == compiled(False)

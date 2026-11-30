"""Row locks take only the rows they name, and entities only as their changes need.

``select_for_update()`` with ``select_related()`` is ``FOR UPDATE`` over the whole join:
it locks the related rows too, such as a run's project, team and launcher, which every
run of theirs shares. Completing a person's runs then waits on each other, one at a
time. Every such lock in the server says which rows it means with ``of=``.

An entity is locked ``FOR NO KEY UPDATE`` (ADR 0334): ``FOR UPDATE`` waits for the
checks of new records' references to it, and they for it, which deadlocks. Every lock of
``Entity.objects``, and of an entity a query joins (``of=("entity",)``), says
``no_key=True``; conftest's guard holds every other statement to it as the tests run.
"""

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src"
PLUGINS = Path(__file__).resolve().parents[2] / "plugins"


def _chain(call: ast.Call) -> list[ast.Call]:
    """The calls of a method chain, outermost first: ``a.b().c()`` → ``[c(), b()]``."""
    calls: list[ast.Call] = []
    node: ast.expr = call
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        calls.append(node)
        node = node.func.value
    return calls


def _unscoped(root: Path = SOURCE) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "select_for_update" not in text:
            continue
        tree = ast.parse(text)
        inner = {
            id(c) for node in ast.walk(tree) if isinstance(node, ast.Call) for c in _chain(node)[1:]
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or id(node) in inner:
                continue
            calls = _chain(node)
            names = [c.func.attr for c in calls if isinstance(c.func, ast.Attribute)]
            if "select_for_update" not in names or "select_related" not in names:
                continue
            lock = calls[names.index("select_for_update")]
            if not any(k.arg == "of" for k in lock.keywords):
                found.append(f"{path.relative_to(root)}:{node.lineno}")
    return found


def test_locks_with_related_rows_name_the_rows_they_lock() -> None:
    assert _unscoped() == []


def test_the_check_finds_one_that_doesnt(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text(
        "Run.objects.select_for_update().select_related('project').get(pk=1)\n"
        "Run.objects.select_for_update(of=('self',)).select_related('project').get(pk=1)\n",
        encoding="utf-8",
    )
    assert _unscoped(tmp_path) == ["bad.py:1"]


def _root(call: ast.Call) -> list[str]:
    """The names a method chain starts with: ``Entity.objects.filter()`` → ``["Entity",
    "objects", "filter"]``."""
    names: list[str] = []
    node: ast.expr = call
    while True:
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
            node = node.value
        else:
            break
    if isinstance(node, ast.Name):
        names.append(node.id)
    return names[::-1]


def _names_entity(of: ast.keyword) -> bool:
    return isinstance(of.value, ast.Tuple) and any(
        isinstance(e, ast.Constant) and e.value == "entity" for e in of.value.elts
    )


def _entity_key_locks(*roots: Path) -> list[str]:
    found: list[tuple[str, int]] = []
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            if "tests" in path.relative_to(root).parts:
                continue
            text = path.read_text(encoding="utf-8")
            if "select_for_update" not in text:
                continue
            for node in ast.walk(ast.parse(text)):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "select_for_update"
                ):
                    continue
                keywords = {k.arg: k for k in node.keywords}
                entity = _root(node)[:2] == ["Entity", "objects"] or (
                    "of" in keywords and _names_entity(keywords["of"])
                )
                no_key = keywords.get("no_key")
                if entity and not (
                    no_key is not None
                    and isinstance(no_key.value, ast.Constant)
                    and no_key.value.value is True
                ):
                    found.append((str(path.relative_to(root.parent)), node.lineno))
    return [f"{path}:{line}" for path, line in sorted(found)]


def test_entity_locks_take_no_key() -> None:
    assert _entity_key_locks(SOURCE, PLUGINS) == []


def test_the_entity_check_finds_one_that_doesnt(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text(
        "Entity.objects.select_for_update().get(pk=1)\n"
        "Entity.objects.filter(pk=1).select_for_update(of=('self',))\n"
        "Request.objects.select_related('entity').select_for_update(of=('entity',))\n"
        "Entity.objects.select_for_update(no_key=True).get(pk=1)\n"
        "Request.objects.select_for_update(of=('self',))\n",
        encoding="utf-8",
    )
    assert _entity_key_locks(tmp_path) == [
        f"{tmp_path.name}/bad.py:1",
        f"{tmp_path.name}/bad.py:2",
        f"{tmp_path.name}/bad.py:3",
    ]

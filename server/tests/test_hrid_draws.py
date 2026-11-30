"""Every HRID is drawn in the transaction that records it (ADR 0096's amendment, #427).

A bundle import keeps the HRIDs records had where they were made, once it has moved each
sequence past the bundle's numbers and waited for every transaction that drew from it
(:func:`iki_server.entities.hrids.settle`). That wait finds the drawers by the drawing
lock :func:`~iki_server.entities.hrids.drawing` takes, so a number drawn without it could
be handed out while an import keeps the same one. This holds the code to it: SQL that
draws an HRID (``iki_hrid_draw``) is only where the lock is taken first, in
``hrids.draw``, and in an import's set-based inserts right after ``drawing(...)``. Only
the migrations' functions draw from a sequence themselves (``nextval``): ``iki_hrid_draw``,
under the sequence's counter lock, and ``iki_hrid_advance``, which only moves a sequence
forward for ``settle``.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: The server's code, and the plugins' and examples' (their migrations included).
SOURCES = [ROOT / "server" / "src", ROOT / "plugins", ROOT / "examples"]

HRIDS = "iki_server/entities/hrids.py"
IMPORTS = "iki_server/runs/imports.py"
DRAW = "iki_server/entities/migrations/0034_hrid_draw.py"
ADVANCES = (
    "iki_server/bundles/migrations/0004_hrid_advance.py",
    "iki_server/bundles/migrations/0008_hrid_advance_counter.py",
)

#: Draws from sequences that aren't HRIDs', and what each is.
OTHER_SEQUENCES = {
    # A plugin migration's history change takes its ID before it's written (ADR 0212).
    "iki_server/plugins/operations.py": "iki_history_change",
}


def _draws(tree: ast.AST) -> list[ast.Constant]:
    """The string literals that draw from a sequence, or draw an HRID."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and ("nextval" in node.value.lower() or "iki_hrid_draw(" in node.value.lower())
        and not node.value.lstrip().upper().startswith("DROP FUNCTION")
    ]


def _direct(sql: str) -> bool:
    """Whether ``sql`` draws from a sequence itself, rather than by ``iki_hrid_draw``."""
    return "nextval" in sql.lower()


def _calls(node: ast.AST, name: str) -> bool:
    """Whether ``node`` is a call of ``name``, as ``name(...)`` or ``module.name(...)``."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == name) or (
        isinstance(func, ast.Attribute) and func.attr == name
    )


def _statements(tree: ast.AST) -> list[list[ast.stmt]]:
    """Every block of statements, in order."""
    blocks = []
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                blocks.append(block)
    return blocks


def _drawn_after_drawing(tree: ast.AST, draw: ast.Constant) -> bool:
    """Whether the statement holding ``draw`` follows, in its own block, a
    ``drawing(sequence_name(...))`` statement whose sequence is the one it draws from."""
    for block in _statements(tree):
        for i, statement in enumerate(block):
            if draw not in ast.walk(statement):
                continue
            if hasattr(statement, "body"):
                continue  # it's in a block of its own, found by itself
            if i == 0:
                return False
            before = block[i - 1]
            if not (isinstance(before, ast.Expr) and _calls(before.value, "drawing")):
                return False
            locked = before.value.args[0] if before.value.args else None  # type: ignore[attr-defined]
            drawn = [
                v
                for d in ast.walk(statement)
                if isinstance(d, ast.Dict)
                for k, v in zip(d.keys, d.values, strict=True)
                if isinstance(k, ast.Constant) and k.value == "sequence"
            ]
            return (
                locked is not None
                and len(drawn) == 1
                and ast.dump(locked) == ast.dump(drawn[0])
                and _calls(locked, "sequence_name")
            )
    return False


def _function_of(tree: ast.AST, node: ast.AST) -> ast.FunctionDef | None:
    for found in ast.walk(tree):
        if isinstance(found, ast.FunctionDef) and node in ast.walk(found):
            return found
    return None


def test_an_hrid_is_drawn_only_under_its_sequences_drawing_lock() -> None:
    misplaced = []
    found = {HRIDS: 0, IMPORTS: 0, DRAW: 0, **dict.fromkeys(ADVANCES, 0)}
    for source in SOURCES:
        for path in sorted(source.rglob("*.py")):
            module = path.relative_to(source).as_posix()
            tree = ast.parse(path.read_text(), filename=str(path))
            for draw in _draws(tree):
                where = f"{module}:{draw.lineno}"
                sql = str(draw.value)
                if module in OTHER_SEQUENCES:
                    if OTHER_SEQUENCES[module] not in sql:
                        misplaced.append(f"{where} draws from a sequence it doesn't name")
                    continue
                if module in found:
                    found[module] += 1
                if module in (HRIDS, IMPORTS) and _direct(sql):
                    misplaced.append(f"{where} draws from the sequence, not by iki_hrid_draw")
                elif module == HRIDS:
                    function = _function_of(tree, draw)
                    if function is None or function.name != "draw":
                        misplaced.append(f"{where}: hrids draws only in draw()")
                    elif not any(
                        isinstance(s, ast.Expr) and _calls(s.value, "drawing")
                        for s in function.body[: function.body.index(_holding(function, draw))]
                    ):
                        misplaced.append(f"{where}: draw() takes the drawing lock first")
                elif module == IMPORTS:
                    if not _drawn_after_drawing(tree, draw):
                        misplaced.append(f"{where}: not right after drawing(sequence_name(...))")
                elif module == DRAW:
                    # It draws only under the sequence's counter lock, shared.
                    if "FUNCTION iki_hrid_draw" not in sql or "pg_advisory_lock_shared" not in sql:
                        misplaced.append(f"{where}: not iki_hrid_draw")
                elif module in ADVANCES:
                    # It refuses any sequence but an HRID's and only ever moves one forward.
                    if "setval" not in sql or "iki_hrid_" not in sql:
                        misplaced.append(f"{where}: not iki_hrid_advance")
                else:
                    misplaced.append(f"{where} draws a number outside hrids.draw")
    assert not misplaced, "\n".join(misplaced)
    # The guard sees what it guards: if one of these moves, it must move with it.
    assert found == {HRIDS: 1, IMPORTS: 2, DRAW: 1, ADVANCES[0]: 1, ADVANCES[1]: 2}, found


def _holding(function: ast.FunctionDef, node: ast.AST) -> ast.stmt:
    """The statement of ``function``'s body that holds ``node``."""
    return next(s for s in function.body if node in ast.walk(s))


def test_the_guard_finds_a_draw_without_the_lock(tmp_path: Path) -> None:
    """A draw that doesn't follow ``drawing`` is found, as is one after another sequence's."""
    unlocked = ast.parse(
        "def f(cursor):\n"
        "    cursor.execute(\n"
        "        'SELECT iki_hrid_draw(%(sequence)s)', {'sequence': sequence_name('A')}\n"
        "    )\n"
    )
    other = ast.parse(
        "def f(cursor):\n"
        "    drawing(sequence_name('A'))\n"
        "    cursor.execute(\n"
        "        'SELECT iki_hrid_draw(%(sequence)s)', {'sequence': sequence_name('B')}\n"
        "    )\n"
    )
    locked = ast.parse(
        "def f(cursor):\n"
        "    drawing(sequence_name(p))\n"
        "    cursor.execute(\n"
        "        'SELECT iki_hrid_draw(%(sequence)s)', {'sequence': sequence_name(p)}\n"
        "    )\n"
    )
    assert not _drawn_after_drawing(unlocked, _draws(unlocked)[0])
    assert not _drawn_after_drawing(other, _draws(other)[0])
    assert _drawn_after_drawing(locked, _draws(locked)[0])

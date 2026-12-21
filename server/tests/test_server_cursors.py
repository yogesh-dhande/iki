"""Server-side cursors have an owner even if the consumer stops after one row."""

import ast
from collections.abc import Generator
from pathlib import Path

import pytest
from django.db import connection
from org_world import build_world

from iki_server.accounts.models import User
from iki_server.api import csvs
from iki_server.core.postgresql import cursors


def test_only_the_cursor_context_opens_django_iterators() -> None:
    """Check unexecuted paths too, without adding a query to every test."""
    root = Path(__file__).resolve().parents[2]
    direct = []
    for source in (root / "server/src", root / "runtime/src"):
        for path in source.rglob("*.py"):
            text = path.read_text()
            if "iterator" not in text and "cursor_iter" not in text:
                continue
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.Attribute) and node.attr in {
                    "iterator",
                    "aiterator",
                    "cursor_iter",
                }:
                    if path == Path(cursors.__file__) and node.attr == "iterator":
                        continue
                elif not (isinstance(node, ast.Name) and node.id == "cursor_iter"):
                    continue
                direct.append(f"{path.relative_to(root)}:{node.lineno}")
    assert not direct, f"Use 'with cursors.rows(query)' to own the cursor in {direct}"


def open_cursors() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM pg_cursors")
        return {name for (name,) in cursor.fetchall()}


@pytest.mark.django_db
def test_stopping_a_csv_closes_the_cursor_even_if_the_rows_are_still_referenced() -> None:
    build_world()

    def rows() -> Generator[list[str]]:
        with cursors.rows(User.objects.order_by("pk"), chunk_size=1) as users:
            for user in users:
                yield [user.email]

    before = open_cursors()
    source = rows()
    download = csvs.chunks(source, size=1)
    assert next(download)
    assert open_cursors() > before
    download.close()
    assert open_cursors() == before

"""What a pass over a bundle must remember about every record, kept on disk (ADR 0401).

A check that a later line needs, such as a signature's of its record's history, or an
amendment's of its source notebook, can't hold every record it has read: a project of any
size can be in a bundle (ADR 0397). So what it keeps goes to a SQLite file in a temporary
folder of its own, which only it reads, and which is deleted when it's done. SQLite's own
cache holds a fixed amount, so the check does too, however many records it remembers.

No Django: ``iki bundle verify`` uses it, and runs anywhere ``iki`` does.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Self

#: The most SQLite's page cache holds, in KiB (its ``cache_size``, when negative).
CACHE_KIB = 16 * 1024


class Spool:
    """A store on disk, deleted once it's closed, or once nothing refers to it."""

    def __init__(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="iki-spool-"))
        self._db = sqlite3.connect(folder / "spool.db", isolation_level=None)
        for pragma in (
            "journal_mode = OFF",
            "synchronous = OFF",
            "temp_store = FILE",
            f"cache_size = -{CACHE_KIB}",
        ):
            self._db.execute(f"PRAGMA {pragma}")
        # Nothing it writes needs to survive a crash: one transaction, never committed.
        self._db.execute("BEGIN")
        self._closed = weakref.finalize(self, _remove, self._db, folder)
        self._maps: dict[str, Map] = {}

    def map(self, name: str) -> Map:
        """The keyed store ``name``, empty the first time it's asked for."""
        if name not in self._maps:
            self._maps[name] = Map(self._db, f"m{len(self._maps)}")
        return self._maps[name]

    def close(self) -> None:
        self._closed()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class Map:
    """Values by key, each also in a group if it's given one, kept in the order they're
    put. Values are anything JSON holds."""

    def __init__(self, db: sqlite3.Connection, table: str) -> None:
        self._db = db
        self._table = table
        db.execute(
            f"CREATE TABLE {table} (seq INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, "
            "grp TEXT, value TEXT NOT NULL)"
        )
        db.execute(f"CREATE INDEX {table}_grp ON {table} (grp, seq)")

    def put(self, key: str, value: Any, group: str | None = None) -> bool:  # noqa: ANN401 - JSON
        """Keeps ``value`` under ``key``, unless ``key`` has one already: whether it did."""
        found = self._db.execute(
            f"INSERT INTO {self._table} (key, grp, value) VALUES (?, ?, ?) "  # noqa: S608 - its own name
            "ON CONFLICT (key) DO NOTHING",
            (key, group, json.dumps(value, ensure_ascii=False, separators=(",", ":"))),
        )
        return found.rowcount == 1

    def replace(self, key: str, value: Any) -> None:  # noqa: ANN401 - JSON
        """Keeps ``value`` under ``key``, in place of the one it has: it must have one."""
        self._db.execute(
            f"UPDATE {self._table} SET value = ? WHERE key = ?",  # noqa: S608 - its own name
            (json.dumps(value, ensure_ascii=False, separators=(",", ":")), key),
        )

    def get(self, key: str, default: Any = None) -> Any:  # noqa: ANN401 - JSON
        row = self._db.execute(
            f"SELECT value FROM {self._table} WHERE key = ?",  # noqa: S608 - its own name
            (key,),
        ).fetchone()
        return default if row is None else json.loads(row[0])

    def __contains__(self, key: object) -> bool:
        return (
            isinstance(key, str)
            and self._db.execute(
                f"SELECT 1 FROM {self._table} WHERE key = ?",  # noqa: S608 - its own name
                (key,),
            ).fetchone()
            is not None
        )

    def __len__(self) -> int:
        (count,) = self._db.execute(f"SELECT count(*) FROM {self._table}").fetchone()  # noqa: S608 - its own name
        return int(count)

    def at(self, index: int) -> tuple[str, Any]:
        """The ``index``-th key put, from 0, and its value."""
        row = self._db.execute(
            f"SELECT key, value FROM {self._table} ORDER BY seq LIMIT 1 OFFSET ?",  # noqa: S608 - its own name
            (index,),
        ).fetchone()
        if row is None:
            raise IndexError(index)
        return row[0], json.loads(row[1])

    def items(self) -> Iterator[tuple[str, Any]]:
        """Each key and its value, in the order they were put, read one at a time. Put
        nothing in this map while reading it: in another, as much as you like."""
        cursor = self._db.execute(f"SELECT key, value FROM {self._table} ORDER BY seq")  # noqa: S608 - its own name
        try:
            for key, value in cursor:
                yield key, json.loads(value)
        finally:
            cursor.close()

    def values(self) -> Iterator[Any]:
        """Each value, in the order they were put: as :meth:`items`."""
        return (value for _, value in self.items())

    def group(self, group: str) -> list[Any]:
        """The values put in ``group``, in the order they were put."""
        return [
            json.loads(value)
            for (value,) in self._db.execute(
                f"SELECT value FROM {self._table} WHERE grp = ? ORDER BY seq",  # noqa: S608 - its own name
                (group,),
            )
        ]


def _remove(db: sqlite3.Connection, folder: Path) -> None:
    db.close()
    shutil.rmtree(folder, ignore_errors=True)

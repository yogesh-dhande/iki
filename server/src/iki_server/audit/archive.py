"""Verify a retained audit stream offline, independently of the restored database."""

import base64
import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from datetime import datetime
from itertools import groupby
from typing import Any
from uuid import UUID

from iki_server.audit import transport
from iki_server.audit.transport import StreamError

type Message = dict[str, Any]


def _id(body: Message) -> UUID:
    return UUID(str(body.get("audit_id") or body.get("revision_id") or body["receipt_id"]))


def _payload(line: str) -> Message | None:
    try:
        value = json.loads(line)
    except ValueError:
        if transport.LOGGER in line:
            raise StreamError("Unreadable audit line.") from None
        return None
    if isinstance(value, dict):
        value = value.get("jsonPayload", value)
        if isinstance(value, dict) and value.get("logger") == transport.LOGGER:
            return value
    return None


def _stage(db: sqlite3.Connection, lines: Iterable[str]) -> None:
    db.executescript("""
        CREATE TABLE lines (source TEXT, n INTEGER, seal TEXT, key TEXT, part INTEGER, body BLOB,
                            PRIMARY KEY(source,n,seal,key,part)) WITHOUT ROWID;
        CREATE TABLE events (id TEXT PRIMARY KEY, body BLOB) WITHOUT ROWID;
        CREATE TABLE members (id TEXT, seal TEXT, PRIMARY KEY(id,seal)) WITHOUT ROWID;
        CREATE TABLE windows (seal TEXT PRIMARY KEY, source TEXT, n INTEGER, parent TEXT,
                              recovery TEXT, at TEXT, superseded TEXT) WITHOUT ROWID;
    """)
    for line in lines:
        item = _payload(line)
        if not item:
            continue
        if "format" not in item:
            if item.get("audit_id"):
                _remember(db, item)
            continue
        if item.pop("format") != transport.VERSION:
            raise StreamError("Unknown audit archive format.")
        del item["logger"]
        source = str(UUID(item.pop("deployment")))
        seal = str(UUID(item.pop("window_id")))
        n = item.pop("window")
        if (
            type(n) is not int
            or n < 0
            or datetime.fromisoformat(item["occurred_at"]).tzinfo is None
        ):
            raise StreamError("Invalid audit window or event time.")
        # Before the queue migration each upgrade attempt has its own bootstrap window.
        if n == 0:
            source += "/" + item["occurred_at"]
        part = 0
        if item["event"] == transport.PART:
            key = str(UUID(item["message_id"]))
            part = item["part"]
            if type(part) is not int or not 1 <= part <= item["parts"]:
                raise StreamError("Invalid audit part number.")
        elif item["event"] == transport.CHECKPOINT:
            key = ""
        else:
            key = str(_id(item))
        args = (source, n, seal, key, part)
        body = transport.encode(item)
        if not db.execute(
            "INSERT OR IGNORE INTO lines VALUES (?,?,?,?,?,?)", (*args, body)
        ).rowcount:
            old = db.execute(
                "SELECT body FROM lines WHERE source=? AND n=? AND seal=? AND key=? AND part=?",
                args,
            ).fetchone()
            if old != (body,):
                raise StreamError(
                    f"Conflicting copies in audit window {n} for {key or 'checkpoint'}."
                )


def _remember(db: sqlite3.Connection, item: Message) -> None:
    key = str(_id(item))
    body = transport.encode(item)
    added = db.execute("INSERT OR IGNORE INTO events VALUES (?,?)", (key, body)).rowcount
    if not added and db.execute("SELECT body FROM events WHERE id=?", (key,)).fetchone() != (body,):
        raise StreamError(f"The audit stream holds two different events with ID {key}.")


def _join(rows: Iterator[tuple[str, int, str, str, int, bytes]]) -> Message:
    raw = bytearray()
    header = None
    for index, (_, _, _, key, part, body) in enumerate(rows, 1):
        item: Message = json.loads(body)
        if part == 0:
            if next(rows, None):
                raise StreamError(f"Conflicting audit encodings for {key}.")
            return item
        content = base64.b64decode(item.pop("content"), validate=True)
        if item.pop("part") != index or (header and header != item):
            raise StreamError(f"Missing or inconsistent audit part for {key}.")
        header = item
        raw.extend(content)
    if (
        not header
        or index != header["parts"]
        or len(raw) != header["length"]
        or hashlib.sha256(raw).hexdigest() != header["sha256"]
    ):
        raise StreamError("Incomplete or damaged audit body.")
    item = json.loads(raw)
    if str(_id(item)) != header["message_id"] or item["occurred_at"] != header["occurred_at"]:
        raise StreamError("Audit body and envelope disagree.")
    return item


def _verify(db: sqlite3.Connection) -> None:
    rows = db.execute("SELECT * FROM lines ORDER BY source,n,seal,key,part")
    for (source, n, seal), window in groupby(rows, lambda r: r[:3]):
        ids = []
        checkpoint = None
        for key, parts in groupby(window, lambda r: r[3]):
            item = _join(parts)
            if key:
                ids.append(_id(item))
                db.execute("INSERT INTO members VALUES (?,?)", (key, seal))
                if len(ids) > transport.WINDOW:
                    raise StreamError(f"Oversized audit window {n}.")
                _remember(db, item)
            else:
                checkpoint = item
        if (
            not checkpoint
            or checkpoint["count"] != len(ids)
            or checkpoint["ids_sha256"] != transport.digest(ids)
        ):
            raise StreamError(f"Missing checkpoint or event in audit window {n}.")

        parent = checkpoint.get("predecessor")
        point = checkpoint.get("recovery_point")
        if bool(parent) != (n > 1):
            raise StreamError(f"Invalid predecessor for audit window {n}.")
        db.execute(
            "INSERT INTO windows VALUES (?,?,?,?,?,?,NULL)",
            (
                seal,
                source,
                n,
                str(UUID(parent)) if parent else None,
                str(UUID(point)) if point else None,
                checkpoint["occurred_at"],
            ),
        )
    _branches(db)


def _branches(db: sqlite3.Connection) -> None:
    """Walk forward from the retention boundary. A declared restore replaces siblings."""
    rows = db.execute("""
        SELECT source,n,parent,seal,recovery FROM windows
        ORDER BY source,n,parent,recovery IS NULL,at DESC,seal DESC
    """)
    first: dict[str, int] = {}
    for (source, n, parent), children in groupby(rows, lambda row: row[:3]):
        boundary = first.setdefault(source, n)
        superseded = None
        if n > boundary:
            previous = db.execute(
                "SELECT superseded FROM windows WHERE seal=? AND source=? AND n=?",
                (parent, source, n - 1),
            ).fetchone()
            if previous is None:
                raise StreamError(f"Missing predecessor of audit window {n}.")
            superseded = previous[0]
        ordinary = False
        for _, _, _, seal, recovery in children:
            if not recovery and ordinary:
                raise StreamError(f"Undeclared fork at audit window {n}.")
            ordinary = not recovery
            if superseded:
                db.execute("UPDATE windows SET superseded=? WHERE seal=?", (superseded, seal))
            superseded = superseded or recovery


def events(
    lines: Iterable[str], *, report: Callable[[str], None] | None = None
) -> Iterator[Message]:
    """Spool interleaved parts on disk. Verify every window before yielding a result."""
    with closing(sqlite3.connect("")) as db:
        try:
            _stage(db, lines)
            _verify(db)
        except StreamError:
            raise
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError,
            sqlite3.IntegrityError,
        ) as error:
            raise StreamError("Malformed audit archive.") from error
        if report:
            for seal, point in db.execute(
                "SELECT seal,superseded FROM windows WHERE superseded IS NOT NULL ORDER BY n"
            ):
                report(f"Audit window {seal} was superseded by recovery {point}.")
        for (body,) in db.execute("""
            SELECT body FROM events e
            WHERE NOT EXISTS (SELECT 1 FROM members m WHERE m.id=e.id)
            OR EXISTS (SELECT 1 FROM members m JOIN windows w USING(seal)
                       WHERE m.id=e.id AND w.superseded IS NULL)
            ORDER BY e.id
        """):
            yield json.loads(body)

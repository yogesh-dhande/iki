"""The bounded JSON lines shared by the audit publisher and recovery (ADR 0025)."""

import base64
import hashlib
import json
import logging
from collections.abc import Iterable, Iterator
from typing import IO, Any, NamedTuple
from uuid import UUID

LOGGER = "iki.audit"
VERSION = "iki.audit/v1"
CHECKPOINT = "stream.checkpoint"
PART = "stream.part"
# Leave 1 KiB under the 16 KiB CRI split. All metadata, escaping and LF count.
MAX_LINE = 15 * 1024
CHUNK = 10_944  # 14,592 base64 bytes, leaving 768 for the envelope and LF.
WINDOW = 256


class StreamError(ValueError):
    """Evidence is missing or contradictory."""


def encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(ids: Iterable[UUID]) -> str:
    return hashlib.sha256(b"".join(key.bytes for key in sorted(ids))).hexdigest()


class Window(NamedTuple):
    deployment: str
    number: int
    id: str


def lines(message: dict[str, Any], window: Window) -> Iterator[str]:
    envelope = {
        "logger": LOGGER,
        "format": VERSION,
        "deployment": window.deployment,
        "window": window.number,
        "window_id": window.id,
    }
    single = encode({**message, **envelope})
    if len(single) + 1 <= MAX_LINE:
        yield single.decode()
        return
    key = message.get("audit_id") or message.get("revision_id") or message["receipt_id"]
    raw = encode(message)
    header = {
        **envelope,
        "event": PART,
        "message_id": key,
        "occurred_at": message["occurred_at"],
        "length": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "parts": (len(raw) + CHUNK - 1) // CHUNK,
    }
    for offset in range(0, len(raw), CHUNK):
        content = base64.b64encode(raw[offset : offset + CHUNK]).decode("ascii")
        line = encode({**header, "part": offset // CHUNK + 1, "content": content})
        if len(line) + 1 > MAX_LINE:
            raise StreamError("An audit part exceeds the transport limit.")
        yield line.decode()


class AuditHandler(logging.Handler):
    """Use a single write per line. A failed write must reach the drainer so it retries."""

    def __init__(self, stream: IO[str]) -> None:
        super().__init__()
        self.stream = stream

    def emit(self, record: logging.LogRecord) -> None:
        line = record.getMessage() + "\n"
        if self.stream.write(line) != len(line):
            raise OSError("Short audit stream write")
        self.stream.flush()


def emit(message: dict[str, Any], window: Window) -> None:
    logger = logging.getLogger(LOGGER)
    if not logger.isEnabledFor(logging.INFO) or not logger.handlers:
        raise StreamError("The independent audit stream has no active handler.")
    for line in lines(message, window):
        logger.info("%s", line)

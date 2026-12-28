"""Compare the writer with a frozen generation without fixing its clock, keys or IDs."""

import json
import tarfile
from pathlib import Path
from typing import Any
from uuid import UUID

FIRST = Path(__file__).parents[2] / "spec/tests/data/archives/first"


def shape(value: Any, field: str = "") -> Any:
    """Keep every field, null and array cardinality, including inside signed JSON strings.

    IDs and timestamps change the order of some lists. Compare their shapes as multisets.
    The order of archive members is checked separately.
    """
    if field == "files" and isinstance(value, dict):
        # Signed content maps file UUIDs to hashes.
        assert all(str(UUID(k)) == k for k in value)
        return ("file map", shape(list(value.values())))
    if isinstance(value, dict):
        return {k: shape(v, k) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return sorted((shape(v) for v in value), key=repr)
    if isinstance(value, str) and field in {"document", "content"} and value.startswith("{"):
        return ("encoded JSON", shape(json.loads(value)))
    if field in {"apiVersion", "kind", "format", "format_version"}:
        return value
    return type(value).__name__


def archive_shape(path: Path) -> list[tuple[str, Any]]:
    members = []
    with tarfile.open(path) as tar:
        for member in tar:
            name = member.name
            stream = tar.extractfile(member)
            assert stream is not None
            value = None
            if name == "bundle.json":
                value = shape(json.load(stream))
            elif name.endswith(".ndjson"):
                value = shape([json.loads(line) for line in stream])
            elif name.endswith(".pdf"):
                assert stream.read(5) == b"%PDF-"
                record = name.removeprefix("copies/").rsplit("-", 2)[0]
                assert str(UUID(record)) == record
                name = name.replace(record, "<id>")
            members.append((name, value))
    return members

"""A bundle's archive taken apart and put together again, signed by this deployment's key: what
only that key's holder could make, for tests of what a reader still refuses (ADR 0397)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any

from django.conf import settings

from iki_server.bundles import keys, reading


def members(path: Path) -> dict[str, bytes]:
    """Each member's bytes, by name, in the order the archive holds them."""
    found: dict[str, bytes] = {}
    with tarfile.open(path, "r:gz") as tar:
        for info in tar:
            stream = tar.extractfile(info)
            assert stream is not None
            found[info.name] = stream.read()
    return found


def lines(found: dict[str, bytes], name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in found.get(name, b"").splitlines() if line.strip()]


def put_lines(found: dict[str, bytes], name: str, rows: list[dict[str, Any]]) -> None:
    found[name] = b"".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode() + b"\n" for row in rows
    )


def records(found: dict[str, bytes], name: str) -> list[dict[str, Any]]:
    """The lines of ``entities.ndjson`` or ``entries.ndjson``, each with its ``revisions``
    and ``history`` from its history member, as :meth:`reading.Bundle.records` gives them."""
    by_record: dict[str, list[dict[str, Any]]] = {}
    for line in lines(found, reading.HISTORY[name]):
        by_record.setdefault(line["record"], []).append(line)
    out = []
    for line in lines(found, name):
        revisions = by_record.get(line["id"], [])
        if revisions:
            line = {
                **line,
                "revisions": [r["revision"] for r in revisions],
                "history": [
                    {
                        "table": t["table"],
                        "revision": r["revision"]["number"],
                        "values": t["values"],
                    }
                    for r in revisions
                    for t in r["tables"]
                ],
            }
        out.append(line)
    return out


def put_records(found: dict[str, bytes], name: str, rows: list[dict[str, Any]]) -> None:
    """:func:`records`, changed, written back as they are, whether a reader takes them or not."""
    history = [
        {
            "record": row["id"],
            "revision": revision,
            "tables": [
                {"table": h["table"], "values": h["values"]}
                for h in row["history"]
                if h["revision"] == revision["number"]
            ],
        }
        for row in rows
        for revision in row.get("revisions", [])
    ]
    put_lines(
        found,
        name,
        [{k: v for k, v in r.items() if k not in ("revisions", "history")} for r in rows],
    )
    put_lines(found, reading.HISTORY[name], history)


def signed(found: dict[str, bytes], out: Path) -> Path:
    """The archive of ``found`` at ``out``, its ``bundle.json`` listing each NDJSON member's
    bytes as they are now, signed again, and its members in the order they were."""
    manifest = json.loads(found["bundle.json"])
    for member in manifest["members"]:
        data = found[member["path"]]
        member["sha256"], member["size"] = hashlib.sha256(data).hexdigest(), len(data)
    found["bundle.json"] = json.dumps(manifest, indent=2, ensure_ascii=False).encode() + b"\n"
    found["bundle.json.sig"] = keys.sign(
        keys.private_key(settings.IKI_BUNDLE_SIGNING_KEY), found["bundle.json"]
    )
    with tarfile.open(out, "w:gz") as tar:
        for name, data in found.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out

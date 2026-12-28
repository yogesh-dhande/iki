"""A lab's copy of the audit log reconciles with a bundle offline, on every Python the CLI
supports (ADR 0423)."""

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    import pytest

from iki_cli.main import main
from iki_spec import __version__
from iki_spec.bundles import keys, reconcile

THROUGH = "2026-12-01T12:00:00+00:00"
BEFORE = "2026-12-01T11:00:00+00:00"
AFTER = "2026-12-01T13:00:00+00:00"


def event(project: str, action: str, minute: int, **data: Any) -> dict[str, Any]:
    """An event as a bundle's ``audit.ndjson`` carries it."""
    return {
        "id": str(uuid4()),
        "occurred_at": f"2026-12-01T10:{minute:02d}:00+00:00",
        "action": action,
        "actor": None,
        "actor_label": "ada@example.org",
        "actor_name": "Ada Lovelace",
        "project_name": "Assays",
        "agent": None,
        "via": "web",
        "target": {"type": "project", "id": project, "label": "Assays"},
        "data": data,
        "request_id": "",
    }


def logged(doc: dict[str, Any], project: str, at: str = BEFORE) -> dict[str, Any]:
    """The ``iki.audit`` stream's line for ``doc``, as the server writes it."""
    return {
        "audit_id": doc["id"],
        "occurred_at": doc["occurred_at"],
        "event": doc["action"],
        "actor_id": doc["actor"],
        "actor": doc["actor_label"] or None,
        "actor_name": doc["actor_name"] or None,
        "via": doc["via"],
        "target_type": doc["target"]["type"] or None,
        "target_id": doc["target"]["id"] or None,
        "target": doc["target"]["label"] or None,
        "project_id": project,
        "project_name": doc["project_name"] or None,
        "team_id": None,
        "data": doc["data"] or None,
        "request_id": doc["request_id"] or None,
        "client_ip": "192.0.2.7",
        "oauth_client": None,
        "agent_id": doc["agent"],
        "agent": None,
        "event_sha256": reconcile.digest(doc),
        "level": "info",
        "logger": "iki.audit",
        "timestamp": at,
    }


def bundle(path: Path, project: str, events: list[dict[str, Any]]) -> str:
    """A signed whole-project bundle carrying ``events``; the key that signed it."""
    secret, public = keys.generate()
    person = {"id": str(uuid4()), "kind": "person", "name": "Ada", "email": "ada@example.org"}
    rows = {
        "people.ndjson": json.dumps(person).encode() + b"\n",
        "audit.ndjson": b"".join(json.dumps(e).encode() + b"\n" for e in events),
        "contents.ndjson": b"",
    }
    manifest = json.dumps(
        {
            "apiVersion": "iki/v1",
            "kind": "Bundle",
            "format": "bundle/v2",
            "id": str(uuid4()),
            "created_at": THROUGH,
            "source": {"deployment": "lab", "url": "", "iki": __version__, "key": public},
            "exported_by": person,
            "reason": "Archive the assays",
            "project": {"id": project, "team": "Lab", "name": "Assays", "slug": "assays"},
            "selection": "The whole project",
            "plugins": [],
            "audit": {"scope": "project", "through": THROUGH, "events": len(events)},
            "counts": {
                "types": 0,
                "entities": 0,
                "revisions": 0,
                "files": 0,
                "outside": 0,
                "audit": len(events),
            },
            "members": [
                {"path": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                for name, data in rows.items()
            ],
        }
    ).encode()
    with tarfile.open(path, "w:gz") as archive:
        for name, content in {
            "bundle.json": manifest,
            "bundle.json.sig": keys.sign(keys.private_key(secret), manifest),
            **rows,
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return public


def copy_of(path: Path, lines: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def test_a_copy_reconciles_with_a_bundle_offline(
    tmp_path: Path, capsys: "pytest.CaptureFixture[str]"
) -> None:
    project = str(uuid4())
    made, renamed, archived = (
        event(project, "project.created", 1),
        event(project, "project.updated", 2, name="Assays"),
        event(project, "project.updated", 3, archived=True),
    )
    lines = [logged(e, project) for e in (made, renamed, archived)]
    path = tmp_path / "assays.tar.gz"
    public = bundle(path, project, [made, renamed, archived])
    trust = ["--trust", f"lab={public}"]

    same = copy_of(
        tmp_path / "audit.ndjson", [*lines, logged(event(project, "x.y", 4), project, AFTER)]
    )
    assert main(["bundle", "reconcile", str(path), str(same), *trust]) == 0
    said = capsys.readouterr().out
    assert "3 events match the bundle; 1 logged after it was read" in said, said
    assert "The copy and it reconcile." in said

    # Unsigned by a key you trust, it doesn't pass, though every event matches.
    assert main(["bundle", "reconcile", str(path), str(same)]) == 1
    assert "you don't trust lab's key" in capsys.readouterr().out

    # An altered line, a line the bundle lacks, and one the copy lacks are each named.
    altered = {**lines[1], "data": {"name": "Assay"}}
    extra = logged(event(project, "project.updated", 5), project)
    tampered = copy_of(tmp_path / "tampered.ndjson", [lines[0], altered, extra])
    assert main(["bundle", "reconcile", str(path), str(tampered), *trust, "--json"]) == 1
    found = json.loads(capsys.readouterr().out)
    assert found["bundle"]["trusted"]
    assert found["scope"] == {"scope": "project", "through": THROUGH, "events": 3}
    assert [m["id"] for m in found["changed"]] == [renamed["id"]]
    assert [m["id"] for m in found["missing"]] == [extra["audit_id"]]
    assert [m["id"] for m in found["not_in_copy"]] == [archived["id"]]
    assert found["matched"] == 1

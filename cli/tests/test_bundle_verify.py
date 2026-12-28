"""An offline bundle can be checked on every Python the CLI supports.

Run this file directly with the installed wheel's Python to exercise its entry point.
"""

import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    import pytest

from iki_cli.main import main
from iki_spec import __version__
from iki_spec.bundles import keys


def signed_bundle(path: Path) -> list[str]:
    secret, public = keys.generate()
    person = {"id": str(uuid4()), "kind": "person", "name": "Ada", "email": "ada@example.org"}
    rows = {
        "people.ndjson": json.dumps(person).encode() + b"\n",
        "contents.ndjson": b"",
    }
    manifest = json.dumps(
        {
            "apiVersion": "iki/v1",
            "kind": "Bundle",
            "format": "bundle/v2",
            "id": str(uuid4()),
            "created_at": "2026-12-01T12:00:00Z",
            "source": {"deployment": "lab", "url": "", "iki": __version__, "key": public},
            "exported_by": person,
            "reason": "Check an offline export",
            "project": {"id": str(uuid4()), "team": "Lab", "name": "Assays", "slug": "assays"},
            "selection": "The whole project",
            "plugins": [],
            "counts": {"types": 0, "entities": 0, "revisions": 0, "files": 0, "outside": 0},
            "members": [
                {"path": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                for name, data in rows.items()
            ],
        }
    ).encode()
    signature = keys.sign(keys.private_key(secret), manifest)
    with tarfile.open(path, "w:gz") as archive:
        for name, content in {
            "bundle.json": manifest,
            "bundle.json.sig": signature,
            **rows,
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return ["bundle", "verify", str(path), "--json", "--trust", f"lab={public}"]


def test_offline_verify(tmp_path: Path, capsys: "pytest.CaptureFixture[str]") -> None:
    args = signed_bundle(tmp_path / "export.tar.gz")
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["bundle"]["trusted"]
    _, other = keys.generate()
    assert main([*args[:-1], f"lab={other}"]) == 1
    assert not json.loads(capsys.readouterr().out)["valid"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        command = Path(sys.executable).with_name("iki")
        subprocess.run([command, *signed_bundle(Path(work) / "export.tar.gz")], check=True)  # noqa: S603

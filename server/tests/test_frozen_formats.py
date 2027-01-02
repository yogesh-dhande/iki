"""A fresh export of the same experiment keeps the published file shapes."""

import io
import json
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.core.management import call_command
from frozen_formats import FIRST, archive_shape, shape
from test_audit_log_reconcile import kept, logged
from test_bundle_entry_history import imatinib
from test_inspection_exports import _file, download, start
from test_notebook_amendment_exports import addendum
from test_notebook_entries import checkpoint, draft_path, make, notebook_world, prose
from test_signatures import signed

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export
from iki_server.org.models import OrgRole, OrgRoleAssignment
from iki_server.signatures import signing_keys
from iki_spec.bundles import keys, reading


@pytest.mark.django_db
def test_archives(settings: Any, tmp_path: Path, s3: Any, caplog: pytest.LogCaptureFixture) -> None:
    # Export the same procedure and its guards as the frozen experiment.
    world = notebook_world(version=4)
    settings.IKI_BUNDLE_SIGNING_KEY, public = keys.generate()
    admin = world.users["admin"]
    OrgRoleAssignment.objects.create(user=admin, role=OrgRole.ORG_ADMIN)
    imatinib(world)
    file = _file(world, s3, b"Absorbance: 0.52\n", "assay.txt", "text/plain")
    entry = make(
        world,
        title="Kinase assay",
        body=[prose("Plate 7"), {"kind": "file", "file": str(file.pk), "caption": "Reading"}],
    )
    editor = Api(world.browser("editor"))
    checkpoint(editor, draft_path(entry), editor.get(draft_path(entry) + "/draft").json(), "sign")
    original = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert original is not None
    signing_keys.rotate()
    correction = addendum(world, entry, original.revision + 1)
    signed(world, "editor", correction["id"], "signed", field="review")
    # The test transaction rolls back, so emit the events as the on-commit hook does.
    caplog.clear()
    for event in AuditEvent.objects.order_by("occurred_at", "id"):
        audit._emit(event)
    stream = logged(caplog)
    project = tmp_path / "project.tar.gz"
    export.write(world.project, None, project, by=admin, reason="QA review", selection="Project")
    bundle = reading.read(project, {}, limit=1024**2)
    ids = {line["id"] for line in bundle.lines("audit.ndjson")}
    assert ids
    kept(tmp_path / "audit-log.ndjson", [line for line in stream if line["audit_id"] in ids])
    pack = tmp_path / "inspection.tar.gz"
    data, _ = download(*start(world, [{"entity": entry["id"]}, {"entity": correction["id"]}]))
    pack.write_bytes(data)

    for archive in (project, pack):
        current = reading.read(archive, {"test": (public,)}, limit=1024**2)
        assert current.trusted_as == "test"
        assert archive_shape(archive) == archive_shape(FIRST / archive.name)
    assert shape(
        [json.loads(line) for line in (tmp_path / "audit-log.ndjson").read_bytes().splitlines()]
    ) == shape(
        [json.loads(line) for line in (FIRST / "audit-log.ndjson").read_bytes().splitlines()]
    )


@pytest.mark.parametrize("name", ["project.tar.gz", "inspection.tar.gz"])
def test_read_the_frozen_archive(name: str, settings: Any) -> None:
    trusted = json.loads((FIRST / "trust.json").read_bytes())
    settings.IKI_BUNDLE_TRUSTED_KEYS = {"test": (trusted["bundle"],)}
    path = FIRST / name
    out = io.StringIO()
    call_command("verify_bundle", str(path), stdout=out)
    assert out.getvalue().count("Signature ok:") == 2
    bundle = reading.read(path, settings.IKI_BUNDLE_TRUSTED_KEYS, limit=1024**2)
    for member in bundle.manifest["members"]:
        # The server registers line schemas for optional project members too.
        list(bundle.lines(member["path"]))

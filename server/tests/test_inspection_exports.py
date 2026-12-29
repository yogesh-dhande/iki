"""Frozen inspection copies and packs through the API and the task runner."""

import hashlib
import io
import json
import re
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import requests
from api_client import Api, problem, seen
from django.conf import settings
from django.utils import timezone
from org_world import World
from PIL import Image
from pypdf import PdfReader
from scan_fixtures import clean_blob
from test_bundle_exports import TRUSTED, run_tasks
from test_notebook_capture import row, submit, table
from test_notebook_capture import world as world
from test_notebook_entries import draft_path, make, prose, response, section
from test_notebook_protocols import approve, publish, run_url, start_with, step
from test_notebook_protocols import protocol as new_protocol
from test_notebook_protocols import world as protocol_world
from test_oauth import bearer, signed_in_token
from test_plugin_purge import deployed, due
from test_problems import answers_as_documented
from test_signatures import signed

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, inspection_evidence
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.files import storage
from iki_server.files.models import File
from iki_server.org.models import Project, ProjectRole
from iki_server.reviews import pins
from iki_spec.bundles import offline, proof, reading

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("s3")]
__all__ = ["deployed", "protocol_world", "world"]


def start(
    world: World,
    records: list[dict[str, Any]],
    kind: str = "pack",
    *,
    linked: bool = False,
    user: str = "admin",
) -> tuple[Api, str]:
    api = Api(world.browser(user))
    started = response(
        api.post(
            f"/projects/{world.project.pk}/inspection-exports",
            {"kind": kind, "entities": records, "reason": "Internal QA", "linked": linked},
        ),
        202,
    )
    assert started["state"] == "queued"
    assert started["result"] is None
    return api, f"/inspection-exports/{started['id']}"


def download(api: Api, url: str) -> tuple[bytes, dict[str, Any]]:
    assert run_tasks() == 1
    ready = response(api.get(url))
    assert ready["state"] == "ready", ready
    link = response(api.get(url + "/content-url"))
    assert link["sha256"] == ready["sha256"]
    archive = requests.get(link["url"], timeout=30).content
    assert hashlib.sha256(archive).hexdigest() == ready["sha256"]
    return archive, ready


def _file(world: World, s3: Any, content: bytes, name: str, media_type: str) -> File:
    sha = hashlib.sha256(content).hexdigest()
    key = storage.blob_key(sha)
    s3.put_object(Bucket=settings.IKI_FILES_BUCKET, Key=key, Body=content)
    blob = clean_blob(sha256=sha, size=len(content), storage_uri=storage.uri(key))
    return File.objects.create(project=world.project, name=name, media_type=media_type, blob=blob)


def _text(pdf: bytes) -> str:
    return " ".join(
        " ".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages).split()
    )


def test_copy_paginates_notebook_content_and_embeds_the_checked_image(
    world: World, s3: Any
) -> None:
    pixels = io.BytesIO()
    Image.new("RGB", (12, 6), "royalblue").save(pixels, "PNG")
    photo = _file(world, s3, pixels.getvalue(), "gel.png", "image/png")
    file = _file(world, s3, b"three replicates", "measurements.txt", "text/plain")
    entry = make(
        world,
        title="Inspection notebook",
        body=[
            section(),
            prose("Visible microscopy notes at 25 °C and 5 µL. " * 150),
            {"kind": "file", "file": str(file.pk), "caption": "Original measurements"},
            {"kind": "image", "image": str(photo.pk), "caption": "Gel image"},
            {"kind": "step", "instruction": "Confirm the run conditions", "required": True},
        ],
    )
    api, url = start(world, [{"entity": entry["id"]}], "copy", user="viewer")
    problem(api.get(url + "/content"), 409, "refused")
    content, ready = download(api, url)
    assert ready["media_type"] == "application/pdf"
    assert "comment_threads_unavailable" not in ready["result"]["omissions"]
    reader = PdfReader(io.BytesIO(content))
    assert len(reader.pages) > 1
    assert sum(len(page.images) for page in reader.pages) == 1
    text = _text(content)
    for value in (
        "Inspection notebook",
        "Materials and methods",
        "gel.png",
        "Gel image",
        "25 °C and 5 µL",
        file.sha256,
        "Original measurements",
        "Audit trail",
        "Confirm the run conditions",
        "Required outcome not recorded.",
        "No comment events are included for this revision.",
    ):
        assert value in text
    assert AuditEvent.objects.filter(action="inspection.downloaded").count() == 1


@pytest.mark.parametrize("filler", [0, 150])
def test_a_copy_keeps_record_text_that_looks_like_a_page_count(world: World, filler: int) -> None:
    """Record text is drawn as stored on every page, and the page count is drawn apart from it."""
    entry = make(
        world,
        title="Lot {nb} release",
        body=[
            section(),
            prose("Lot {nb} control, template {nb}/{nb}."),
            *([prose("Seeded 2e5 cells per well in DMEM. " * filler)] if filler else []),
            prose("Closing note for lot {nb}."),
        ],
    )
    api, url = start(world, [{"entity": entry["id"]}], "copy", user="viewer")
    content, _ = download(api, url)
    pages = PdfReader(io.BytesIO(content)).pages
    assert (len(pages) == 1) is (filler == 0)
    text = _text(content)
    for literal in ("Lot {nb} release", "Lot {nb} control, template {nb}/{nb}.", "lot {nb}."):
        assert literal in text, literal
    for number, page in enumerate(pages, start=1):
        assert f"Page {number} of {len(pages)}" in page.extract_text()


def test_copy_matches_a_protocol_outcome_to_the_instruction(protocol_world: World) -> None:
    world = protocol_world
    source = new_protocol(world, "1", body=[step("Use the primary instrument.")])[1]
    approve(world, source)
    response(publish(world, source))
    entry = response(start_with(world, source), 201)
    author = Api(world.browser("editor"))
    protocol = run_url(entry)
    run = response(author.get(protocol))
    [instruction] = run["steps"]
    response(
        author.put(
            f"{protocol}/steps/{instruction['block_id']}",
            {
                "status": "done_with_deviation",
                "reason": "Primary under maintenance.",
                "performed": "Used backup instrument.",
            },
            headers=seen(run["revision"]),
        )
    )
    api, url = start(world, [{"entity": entry["id"]}], "copy", user="viewer")
    content, _ = download(api, url)
    text = _text(content)
    assert "Use the primary instrument." in text
    # Who a step's outcome names is who they are now, which the copy says.
    assert "Done with deviation · Editor (current name)" in text
    # The run's pin reads as the protocol version it names, at its revision, chosen as the
    # version in effect: never its keys.
    pin = run["protocol"]
    assert f"Protocol version: {pin['hrid']} ({pin['id']}), revision {pin['revision']}" in text
    assert "Selection: Current effective" in text
    assert "record_id" not in text and "current_effective" not in text
    assert "Used backup instrument." in text and "Primary under maintenance." in text
    assert "Required outcome not recorded." not in text


def test_pack_and_pdf_agree_at_the_frozen_signed_revision(
    world: World,
    tmp_path: Path,
    s3: Any,
) -> None:
    author = Api(world.browser("editor"))
    original_bytes = b"Original endpoint data"
    original = _file(world, s3, original_bytes, "endpoint.txt", "text/plain")
    root = make(
        world,
        title="Frozen µL observations",
        body=[
            prose("Observed endpoint"),
            {"kind": "file", "file": str(original.pk), "caption": "Original endpoint data"},
        ],
    )
    entry = make(
        world,
        title="Captured result",
        part_of=root["id"],
        body=[{"kind": "table", "table": table(row(1250, "Original sample", None, 98.5, None))}],
    )
    draft = response(author.get(draft_path(entry) + "/draft"))
    target = f"{draft_path(entry)}/result-tables/{draft['body'][0]['block_id']}"
    capture = response(submit(author, target, draft, str(uuid4())))
    captured = Entity.objects.get(pk=capture["rows"][0]["entity"]["id"])
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    api, url = start(world, [{"entity": root["id"]}], linked=True)
    services.update(world.users["admin"], captured, {"label": "A later edit"}, expected_revision=1)
    make(world, title="Late linked evidence", part_of=root["id"])
    data, ready = download(api, url)
    archive = tmp_path / "inspection.iki-bundle.tar.gz"
    archive.write_bytes(data)
    bundle = reading.read(archive, TRUSTED, limit=1024**3)
    assert bundle.trusted_as == "test"
    result = ready["result"].copy()
    assert result.pop("entities") == 3
    assert bundle.manifest["inspection"] == {"records": 3, **result}
    copies = list(bundle.lines("inspection.ndjson"))
    shown = {c["record"]: c for c in copies}
    assert shown[str(captured.pk)]["revision"] == 1
    assert shown[str(captured.pk)]["content"]["values"]["label"] == "Original sample"
    verification = offline.verify(bundle)
    assert verification and all(v.valid for v in verification)
    with tarfile.open(archive) as tar:
        blob = tar.extractfile(f"blobs/sha256/{original.sha256}")
        assert blob is not None and blob.read() == original_bytes
        for copy in copies:
            stream = tar.extractfile(copy["path"])
            assert stream is not None
            text = _text(stream.read())
            assert f"Revision {copy['revision']}" in text
            assert "A later edit" not in text
            if copy["record"] == root["id"]:
                assert original.sha256 in text
                assert copy["content"]["files"] == {str(original.pk): original.sha256}
            if copy["record"] == entry["id"]:
                assert "Original sample" in text and "ug/mL" in text
                assert proof.manifestation(json.loads(signature.document)) in text
            if copy["record"] == str(captured.pk):
                assert "Original sample" in text
    with pytest.raises(reading.BundleError, match="changed"):
        altered = tmp_path / "altered.tar.gz"
        with tarfile.open(archive) as source, tarfile.open(altered, "w:gz") as modified:
            for member in source:
                stream = source.extractfile(member)
                assert stream is not None
                payload = stream.read()
                if member.name == copies[0]["path"]:
                    payload = b"?" + payload[1:]
                modified.addfile(member, io.BytesIO(payload))
        reading.read(altered, TRUSTED, limit=1024**3)


def test_a_copy_names_what_it_shows_as_the_app_does(world: World) -> None:
    """An inspector reads the words the lab reads: the type, fields, states and pinned flow
    by their labels, a thread by the block it's on, times in UTC saying so. The pack's JSON
    keeps the names."""
    from test_comments import open_thread

    editor = Api(world.browser("editor"))
    entry = make(
        world,
        title="HEK293 transfection, pIKI-12",
        body=[section("Transfection"), prose("Seeded 2e5 cells per well in DMEM.")],
    )
    heading = response(editor.get(draft_path(entry) + "/draft"))["body"][0]
    signed(world, "editor", entry["id"], "signed", field="review")
    signed_revision = {**entry, "revision": 2}
    open_thread(
        editor, signed_revision, anchor="section", block_id=heading["block_id"], body="Which lot?"
    )
    api, url = start(world, [{"entity": entry["id"]}], "copy", user="viewer")
    content, _ = download(api, url)
    text = _text(content)
    # The procedure the entry was made under, whichever version the starter installs now.
    pinned = entry["values"]["review_procedure"]
    procedure = pins.installed(pinned)
    version = pinned.rsplit("@", 1)[1]
    for shown in (
        "Notebook entry · ",
        "Review: Signed by author",
        f"Review procedure: {procedure.label} (version {version})",
        f"Review flow: {procedure.flows['author_signed'].label}",
        "State changed",
        "Review changed from Draft to Signed by author",
        "Fields: Review",
        audit.ACTIONS["signature.signed"],
        "On Section “Transfection”",
        "Which lot?",
    ):
        assert shown in text, shown
    assert re.search(r"Evidence frozen at \d{1,2} \w{3} \d{4}, \d\d:\d\d:\d\d UTC", text)
    for key in (
        "iki/core.NotebookEntry",
        pinned,
        "author_signed",
        "state_changed",
        "signature.signed",
        "review flow:",
        "+00:00",
        "U+2192",
        heading["block_id"],
    ):
        assert key not in text, key


def test_inspection_counts_the_last_byte_of_evidence() -> None:
    evidence = inspection_evidence.Evidence(timezone.now(), withheld=0)
    sizes = {"entities.ndjson": 512 * 1024**2 - 1, "files.ndjson": 1}
    evidence._check_size([], sizes)
    sizes["files.ndjson"] += 1
    with pytest.raises(export.ExportError, match="536,870,913"):
        evidence._check_size([], sizes)


@pytest.mark.parametrize("group", [False, True])
def test_an_oversize_pack_identifies_the_record_with_its_files(
    world: World, s3: Any, monkeypatch: pytest.MonkeyPatch, group: bool
) -> None:
    file = _file(world, s3, b"x" * 100_000, "measurements.txt", "text/plain")
    large = make(
        world,
        title="Raw readings",
        body=[section(), {"kind": "file", "file": str(file.pk), "caption": "Readings"}],
    )
    records = [{"entity": large["id"]}]
    if group:
        records.insert(0, {"entity": make(world, title="Summary")["id"]})
    monkeypatch.setattr(inspection_evidence, "MAX_EVIDENCE_BYTES", 99_999)
    api, url = start(world, records)
    assert run_tasks() == 1
    failed = response(api.get(url))
    assert failed["state"] == "failed", failed
    assert large["hrid"] in failed["error"]
    assert "99,999" in failed["error"]
    assert "smaller selection" not in failed["error"]
    assert failed["result"] is None


def test_withheld_records_and_post_export_permissions(world: World, tmp_path: Path) -> None:
    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Private materials")
    role = other.memberships.create(user=admin, role=ProjectRole.ADMIN)
    private = services.create(
        admin, "acme/protein.Lot", other, {"label": "Sensitive sample"}
    ).entity
    public = make(world, title="Readable anchor")
    api, url = start(world, [{"entity": public["id"]}, {"entity": str(private.pk)}])
    data, ready = download(api, url)
    assert ready["result"]["withheld"] == 1
    assert ready["result"]["entities"] == 1
    path = tmp_path / "pack.tar.gz"
    path.write_bytes(data)
    with tarfile.open(path) as tar:
        for member in tar:
            stream = tar.extractfile(member)
            assert stream is not None
            assert str(private.pk).encode() not in stream.read()
    assert "Sensitive sample" not in str(ready)
    collection = f"/projects/{world.project.pk}/inspection-exports"
    assert [row["id"] for row in api.every(collection)] == [ready["id"]]
    assert not Api(world.browser("viewer")).every(collection)
    problem(Api(world.browser("viewer")).get(url), 404, "not_found")
    editor = world.project.memberships.get(user=world.users["editor"])
    editor.role = ProjectRole.ADMIN
    editor.save(update_fields=["role"])
    other_admin = Api(world.browser("editor"))
    assert not other_admin.every(collection)
    for suffix in ("", "/content", "/content-url"):
        problem(other_admin.get(url + suffix), 404, "not_found")
    problem(api.get(f"/bundles/{ready['id']}"), 404, "not_found")

    related = services.create(
        admin,
        "acme/protein.Protein",
        world.project,
        {"sequence": "MAAA", "source": str(private.pk)},
    ).entity
    api, url = start(world, [{"entity": str(related.pk)}])
    download(api, url)
    role.delete()
    denied = problem(api.get(url + "/content-url"), 409, "refused")
    assert str(private.pk) not in str(denied)
    api, url = start(world, [{"entity": str(related.pk)}, {"entity": public["id"]}])
    _, ready = download(api, url)
    assert ready["result"]["withheld"] == 1 and ready["result"]["entities"] == 1


def test_pack_needs_admin_and_the_background_job_keeps_token_limits(world: World) -> None:
    public = make(world, title="Requester scope")
    path = f"/projects/{world.project.pk}/inspection-exports"
    body = {"kind": "pack", "entities": [{"entity": public["id"]}], "reason": "Internal QA"}
    problem(Api(world.browser("viewer")).post(path, body), 403, "forbidden")
    _, tokens = signed_in_token(world, "admin", scope="read", projects=[world.project])
    problem(bearer(tokens["access_token"], "POST", path, body), 403, "insufficient_scope")
    other = Project.objects.create(team=world.team, name="Other evidence")
    admin = world.users["admin"]
    other.memberships.create(user=admin, role=ProjectRole.ADMIN)
    source = services.create(admin, "acme/protein.Lot", other, {"label": "Private lot"}).entity
    linked = services.create(
        admin,
        "acme/protein.Protein",
        world.project,
        {"sequence": "MAAA", "source": str(source.pk)},
    ).entity
    _, tokens = signed_in_token(world, "admin", scope="read admin", projects=[world.project])
    token = tokens["access_token"]
    body["entities"] = [{"entity": str(linked.pk)}]
    started = response(bearer(token, "POST", path, body), 202)
    assert run_tasks() == 1
    ready = response(bearer(token, "GET", f"/inspection-exports/{started['id']}"))
    assert ready["state"] == "ready"
    assert ready["result"]["entities"] == 0
    assert ready["result"]["withheld"] == 1


def test_pending_inspection_limit_uses_the_documented_retry_response(world: World) -> None:
    record = make(world, title="Inspection quota")
    api = Api(world.browser("viewer"))
    route = "/projects/{project_id}/inspection-exports"
    path = route.format(project_id=world.project.pk)
    body = {"kind": "copy", "entities": [{"entity": record["id"]}], "reason": "For QA"}
    for _ in range(3):
        assert api.post(path, body).status_code == 202
    refused = api.post(path, body)
    problem(refused, 429, "too_many_exports")
    answers_as_documented(refused, "post", route)
    assert refused["Retry-After"] == "60"


def test_discussion_is_frozen_and_hidden_targets_stay_out_of_the_pack(
    world: World, tmp_path: Path
) -> None:
    from test_comments import open_thread

    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    root = make(world, title="Reviewed observations", body=[section(), prose("Measured values")])
    other = Project.objects.create(team=world.team, name="Private data")
    other.memberships.create(user=world.users["editor"], role=ProjectRole.EDITOR)
    hidden = services.create(
        world.users["editor"], "acme/protein.Lot", other, {"label": "Hidden observation"}
    ).entity
    root_path, thread = open_thread(editor, root, body="Frozen first question")
    resolution = editor.patch(root_path, {"resolved": True}, headers=seen(1))
    assert response(resolution)["resolved_at"]
    _, hidden_thread = open_thread(
        editor,
        {"id": str(hidden.pk), "revision": 1},
        body="Discussion on a hidden target",
    )
    api, url = start(world, [{"entity": root["id"]}, {"entity": str(hidden.pk)}])
    problem(viewer.get(url + "/content-url"), 404, "not_found")
    response(editor.patch(root_path, {"resolved": False}, headers=seen(2)))
    response(editor.post(root_path + "/messages", {"body": "Reply after freezing"}), 201)
    data, ready = download(api, url)
    assert ready["result"]["withheld"] == 1
    assert "comment_threads_unavailable" not in ready["result"]["omissions"]
    archive = tmp_path / "discussion.iki-bundle.tar.gz"
    archive.write_bytes(data)
    bundle = reading.read(archive, TRUSTED, limit=1024**3)
    (copy,) = bundle.lines("inspection.ndjson")
    assert copy["record"] == root["id"]
    assert [(event["action"], event["thread"], event["body"]) for event in copy["comments"]] == [
        ("comment.opened", thread["id"], "Frozen first question"),
        ("comment.resolved", thread["id"], None),
    ]
    assert [row["id"] for row in copy["audit"] if row["action"].startswith("comment.")] == [
        row["id"] for row in copy["comments"]
    ]
    assert all(set(row) == set(copy["audit"][0]) for row in copy["audit"])
    assert "body" not in copy["audit"][0]
    with tarfile.open(archive) as tar:
        for member in tar:
            stream = tar.extractfile(member)
            assert stream is not None
            raw = stream.read()
            assert (
                hidden_thread["id"].encode() not in raw
                and b"Discussion on a hidden target" not in raw
            )
            if member.name == copy["path"]:
                text = _text(raw)
                assert "Frozen first question" in text and "Resolved a comment thread" in text
                assert "Reply after freezing" not in text


def test_a_lots_linked_pack_holds_the_entries_naming_it_and_the_revisions_they_pinned(
    world: World, tmp_path: Path
) -> None:
    """Notebook mentions aren't graph edges (ADR 0335), but a linked pack follows them both
    ways: the lot to each entry that mentions it in text, shows it as a record block or
    names it in a working table, and a signed entry to the revisions its checkpoint pinned."""
    from test_notebook_entries import AUTHOR, QA, REVIEWER, checkpoint
    from test_notebook_references import ref, said

    from iki_server.reviews import choices

    author = Api(world.browser("editor"))
    admin = world.users["admin"]
    lot = cast(
        Entity,
        services.create(admin, "acme/protein.Lot", world.project, {"label": "ABL1 lot 7"}).entity,
    )
    plate = make(world, title="Thermal shift plate 3")
    mentioned = make(
        world,
        title="Thaw of ABL1 lot 7",
        body=[said("Thawed ", {"mention": str(lot.pk)}, " on ice for 30 min.")],
    )
    signed_entry = make(
        world,
        title="ABL1 thermal shift",
        body=[ref("entity", str(lot.pk)), ref("entity", plate["id"])],
    )
    url = draft_path(signed_entry)
    checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    signed(world, "editor", signed_entry["id"], "signed", field="review")
    working = make(
        world,
        title="ABL1 dilution series",
        body=[
            {
                "kind": "working_table",
                "working_table": {
                    "columns": [
                        {"name": "lot", "label": "Lot"},
                        {"name": "volume", "label": "Volume", "unit": "uL"},
                    ],
                    "rows": [{"id": str(uuid4()), "cells": {"lot": {"entity_id": str(lot.pk)}}}],
                },
            }
        ],
    )
    unrelated = make(world, title="Buffer prep", body=[said("Made 1 L of PBS.")])
    # The lot and the plate change after the entry pinned them.
    lot = cast(
        Entity,
        services.update(
            admin, lot, {"label": "ABL1 lot 7, requalified"}, expected_revision=1
        ).entity,
    )
    response(
        author.patch(
            f"/entities/{plate['id']}", {"values": {"title": "Plate 3, re-read"}}, headers=seen(1)
        )
    )
    # An entry the exporter can't read names the lot too: it's another record's backlink.
    private = Project.objects.create(team=world.team, name="Private assays")
    private.memberships.create(user=world.users["editor"], role=ProjectRole.ADMIN)
    choices.choose(
        world.users["editor"],
        project=private,
        type_name="iki/core.NotebookEntry",
        procedure="iki/core.notebook_review@3",
        flow="author_signed",
        binding={"author": AUTHOR, "reviewer": REVIEWER, "qa": QA},
    )
    hidden = make(
        world,
        project=private,
        title="Private ABL1 notes",
        body=[said("Compared with ", {"mention": str(lot.pk)}, ".")],
    )

    # Signing set its state: the signed checkpoint is revision 2, its state revision 3.
    signed_now = Entity.objects.get(pk=signed_entry["id"]).revision
    assert signed_now == 3
    api, url = start(world, [{"entity": lot.hrid}], linked=True)
    data, ready = download(api, url)
    assert ready["result"]["withheld"] == 0
    assert [(r["hrid"], r["revision"]) for r in ready["selected"]] == [(lot.hrid, 2)]
    held = {(r["id"], r["revision"]) for r in ready["contents"]}
    assert held == {
        (str(lot.pk), 2),
        (str(lot.pk), 1),
        (mentioned["id"], 1),
        (signed_entry["id"], signed_now),
        (plate["id"], 1),
        (plate["id"], 2),
        (working["id"], 1),
    }
    assert unrelated["id"] not in str(ready) and hidden["id"] not in str(ready)
    assert ready["unreadable"] == 0
    archive = tmp_path / "lot.iki-bundle.tar.gz"
    archive.write_bytes(data)
    bundle = reading.read(archive, TRUSTED, limit=1024**3)
    assert ready["verify_with"] == {
        "deployment": bundle.manifest["source"]["deployment"],
        "key": bundle.manifest["source"]["key"],
    }
    copies = {(c["record"], c["revision"]): c for c in bundle.lines("inspection.ndjson")}
    assert copies.keys() == held
    with tarfile.open(archive) as tar:

        def text(record: str, revision: int) -> str:
            stream = tar.extractfile(copies[record, revision]["path"])
            assert stream is not None
            return _text(stream.read())

        assert f"Thawed @{lot.hrid} on ice for 30 min." in text(mentioned["id"], 1)
        pinned = text(signed_entry["id"], signed_now)
        assert f"Record · {lot.hrid} · pinned at revision 1" in pinned
        assert f"Record · {plate['hrid']} · pinned at revision 1" in pinned
        table_text = text(working["id"], 1)
        assert "Working table" in table_text and "Volume (uL)" in table_text
        assert lot.hrid in table_text
        assert "ABL1 lot 7" in text(str(lot.pk), 1)
        assert "Nothing in this export was withheld or omitted." in text(str(lot.pk), 2)

    # Without links, a pack of the signed entry still holds what its signature pinned.
    api, url = start(world, [{"entity": signed_entry["id"]}])
    _, ready = download(api, url)
    assert {(r["id"], r["revision"]) for r in ready["contents"]} == {
        (signed_entry["id"], signed_now),
        (str(lot.pk), 1),
        (plate["id"], 1),
    }


def test_a_copy_names_mentions_its_exporter_can_open_and_says_which_it_cant(
    world: World,
) -> None:
    from test_notebook_references import said

    editor = world.users["editor"]
    private = Project.objects.create(team=world.team, name="Private materials")
    private.memberships.create(user=editor, role=ProjectRole.EDITOR)
    secret = cast(
        Entity,
        services.create(editor, "acme/protein.Lot", private, {"label": "Unreleased lot"}).entity,
    )
    buffer = cast(
        Entity, services.create(editor, "acme/protein.Lot", world.project, {"label": "PBS"}).entity
    )
    entry = make(
        world,
        title="Dialysis",
        body=[
            said(
                "Dialysed ", {"mention": str(secret.pk)}, " into ", {"mention": str(buffer.pk)}, "."
            )
        ],
    )
    api, url = start(world, [{"entity": entry["id"]}], "copy", user="viewer")
    content, ready = download(api, url)
    assert ready["result"]["withheld"] == 0
    assert ready["result"]["omissions"] == {"mentions_unreadable": 1}
    text = _text(content)
    assert f"Dialysed @[not readable by the exporter] into @{buffer.hrid}." in text
    assert "can't be opened by the exporter" in text
    assert secret.hrid not in text and "Unreleased lot" not in text
    assert ready["verify_with"] is None


def test_any_record_type_has_a_readable_copy_with_its_selection_and_contents(world: World) -> None:
    lot = cast(
        Entity,
        services.create(
            world.users["admin"], "acme/protein.Lot", world.project, {"label": "ABL1 lot 9"}
        ).entity,
    )
    api, url = start(world, [{"entity": lot.hrid, "revision": 1}], "copy", user="viewer")
    started = response(api.get(url))
    assert started["selected"] == [
        {
            "id": str(lot.pk),
            "hrid": lot.hrid,
            "title": started["selected"][0]["title"],
            "type": "acme/protein.Lot",
            "revision": 1,
            "entry_revision": None,
        }
    ]
    assert started["contents"] == [] and started["verify_with"] is None
    content, ready = download(api, url)
    assert [(r["hrid"], r["revision"]) for r in ready["contents"]] == [(lot.hrid, 1)]
    text = _text(content)
    assert f"{lot.hrid} · Revision 1" in text and "ABL1 lot 9" in text
    assert "Nothing in this export was withheld or omitted." in text
    assert len(PdfReader(io.BytesIO(content)).pages) >= 1
    listed = api.every(f"/projects/{world.project.pk}/inspection-exports")
    assert [row["selected"][0]["hrid"] for row in listed] == [lot.hrid]


def test_inspection_resolves_only_the_agents_in_its_evidence(world: World, tmp_path: Path) -> None:
    from test_agents import create

    from iki_server.entities.models import Revision

    client, tokens = signed_in_token(world, "editor")
    made = create(world, tokens["access_token"])
    record = Entity.objects.get(pk=made["id"])
    revision = Revision.objects.get(entity=record)
    assert revision.agent is not None
    with audit.resume(via="mcp", client=revision.client, agent=revision.agent, credential=""):
        event = audit.record(
            "entity.linked", target=record, project=world.project, actor=world.users["editor"]
        )
    _, other = signed_in_token(world, "editor")
    create(world, other["access_token"], "Unrelated")
    api, url = start(world, [{"entity": str(record.pk)}])
    data, _ = download(api, url)
    archive = tmp_path / "agents.iki-bundle.tar.gz"
    archive.write_bytes(data)
    bundle = reading.read(archive, TRUSTED, limit=1024**3)
    (agent,) = bundle.lines("agents.ndjson")
    assert agent["client_id"] == client.client_id and agent["client_name"] == client.display_name()
    (history,) = bundle.records("entities.ndjson")
    (change,) = history["revisions"]
    assert change["agent"] == agent["id"] and change["via"] == "api"
    assert change["user_name"] == world.users["editor"].name
    (person,) = [p for p in bundle.lines("people.ndjson") if p["id"] == change["user"]]
    assert person["current"] is True
    (copy,) = bundle.lines("inspection.ndjson")
    (link,) = [e for e in copy["audit"] if e["id"] == str(event.pk)]
    assert link["actor_id"] == person["id"] and link["actor_name"] == change["user_name"]
    assert link["agent_id"] == agent["id"] and link["via"] == "mcp"


def test_a_copy_names_who_acted_as_they_were_named_then(world: World) -> None:
    """An inspector reads each change by the name its author had then, the agent they
    acted through, what that agent says it is, and the channel. Today's name is marked
    current, the project is named as it was, and Iki's own work reads as System."""
    from test_agents import create

    from iki_server.entities.models import Revision

    editor = world.users["editor"]
    named_then, project_then = editor.name, world.project.name
    client, tokens = signed_in_token(world, "editor")
    made = create(world, tokens["access_token"], **{"Iki-Agent-Model": "claude-opus-5-5"})
    record = Entity.objects.get(pk=made["id"])
    revision = Revision.objects.get(entity=record)
    with audit.resume(via="mcp", client=revision.client, agent=revision.agent, credential=""):
        audit.record("entity.linked", target=record, project=world.project, actor=editor)
    # Iki's own work, outside any request.
    audit.record("entity.linked", target=record, project=world.project)
    editor.name = "Editor Renamed"
    editor.save(update_fields=["name"])
    world.project.name = "Kinase Atlas Renamed"
    world.project.save(update_fields=["name"])

    api, url = start(world, [{"entity": str(record.pk)}], "copy")
    content, _ = download(api, url)
    text = _text(content)
    who = f"{named_then} (current name: Editor Renamed), through {client.display_name()}"
    agent = f"{who} (self-reported: model claude-opus-5-5)"
    assert "Revision 1 · Created · " in text
    assert f"By {agent} · Via API · Project {project_then}" in text
    assert f"{audit.ACTIONS['entity.linked']} By {agent} · Via MCP · Project {project_then}" in (
        text
    )
    assert f"{audit.ACTIONS['entity.linked']} System · Project {project_then}" in text
    assert "Kinase Atlas Renamed" not in text


@pytest.mark.django_db(transaction=True)
def test_only_evidence_committed_in_the_request_snapshot_is_in_the_pack(
    world: World, tmp_path: Path
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime

    from django.db import connection, transaction

    from iki_server.bundles.models import InspectionBatch
    from iki_server.signatures.models import Withdrawal

    entry = make(world, title="Frozen before commit")
    record = Entity.objects.get(pk=entry["id"])
    editor = world.users["editor"]
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    before = audit.record("entity.linked", target=record, project=world.project, actor=editor)

    def request_pack() -> tuple[Api, str]:
        try:
            return start(world, [{"entity": entry["id"]}])
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        late = audit.record("entity.linked", target=record, project=world.project, actor=editor)
        withdrawal = Withdrawal.objects.create(signature=signature, by=editor, reason="Review")
        api, url = pool.submit(request_pack).result(timeout=30)
        requested = AuditEvent.objects.get(action="inspection.export_requested")
        cutoff = datetime.fromisoformat(requested.data["frozen_at"])
        assert late.occurred_at <= cutoff and withdrawal.withdrawn_at <= cutoff
        assert InspectionBatch.objects.filter(kind="signature").exists()
        assert not InspectionBatch.objects.filter(kind="withdrawal").exists()

    for index in range(2):
        client, path = (api, url) if index == 0 else start(world, [{"entity": entry["id"]}])
        data, _ = download(client, path)
        archive = tmp_path / f"frozen-{index}.tar.gz"
        archive.write_bytes(data)
        bundle = reading.read(archive, TRUSTED, limit=1024**3)
        (copy,) = bundle.lines("inspection.ndjson")
        (proof_line,) = bundle.lines("signatures.ndjson")
        events = {row["id"] for row in copy["audit"]}
        assert str(before.pk) in events
        assert (str(late.pk) in events) == bool(index)
        assert (proof_line["withdrawn"] is not None) == bool(index)
    assert not InspectionBatch.objects.exists()


def test_inspection_uses_the_database_clock(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from datetime import datetime, timedelta

    from django.utils import timezone

    from iki_server.bundles import signing
    from iki_server.core.postgresql import clock

    record = Entity.objects.get(pk=make(world, title="Database time")["id"])
    event = audit.record(
        "entity.linked", target=record, project=world.project, actor=world.users["admin"]
    )
    before = clock.now()
    with monkeypatch.context() as patch:
        patch.setattr(timezone, "now", lambda: before - timedelta(minutes=5))
        api, url = start(world, [{"entity": str(record.pk)}])
    requested = AuditEvent.objects.get(action="inspection.export_requested")
    at = requested.data["frozen_at"]
    assert before <= datetime.fromisoformat(at) <= clock.now()
    data, _ = download(api, url)
    assert AuditEvent.objects.get(action="inspection.exported").data["frozen_at"] == at
    path = tmp_path / "clock.tar.gz"
    path.write_bytes(data)
    bundle = reading.read(path, TRUSTED, limit=1024**3)
    # The pack is signed after the evidence is frozen. Both instants use the database.
    created = datetime.fromisoformat(bundle.manifest["created_at"])
    assert datetime.fromisoformat(at) <= created <= clock.now()
    assert signing.history()[-1]["first_signed_at"] <= created
    (copy,) = bundle.lines("inspection.ndjson")
    assert str(event.pk) in {item["id"] for item in copy["audit"]}


def test_losing_access_to_pinned_evidence_is_disclosed_without_identifying_it(world: World) -> None:
    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Private event source")
    role = other.memberships.create(user=admin, role=ProjectRole.ADMIN)
    record = Entity.objects.get(pk=make(world, title="Still readable")["id"])
    audit.record("entity.linked", actor=admin, project=other, target=record)
    api, url = start(world, [{"entity": str(record.pk)}], kind="copy")
    role.delete()
    data, ready = download(api, url)
    assert ready["result"]["omissions"]["evidence_unavailable"] == 1
    text = _text(data)
    assert "Some history or signatures that existed when this copy was requested" in text
    assert other.name not in text and str(other.pk) not in text


def test_the_copy_reports_a_record_purged_after_selection(
    world: World, deployed: Callable[..., None]
) -> None:
    from iki_server.plugins import purge

    records, _ = due(world, deployed)
    record = records[0]
    api, url = start(world, [{"entity": str(record.pk)}], kind="copy")
    assert purge.tombstone_due() > 0
    data, ready = download(api, url)
    assert ready["result"]["withheld"] == 1
    assert ready["result"]["omissions"]["evidence_unavailable"] == 1
    text = _text(data)
    assert "Some history or signatures that existed when this copy was requested" in text
    assert record.hrid not in text and str(record.pk) not in text


def test_maintenance_keeps_retryable_inspections_and_releases_ended_ones(world: World) -> None:
    from django.tasks import TaskResultStatus
    from django.utils import timezone

    from iki_server.bundles import exports
    from iki_server.bundles.models import BundleExport, ExportState, InspectionBatch
    from iki_server.tasks.models import TaskRecord

    record = Entity.objects.get(pk=make(world, title="Cleanup")["id"])
    audit.record("entity.linked", actor=world.users["admin"], project=world.project, target=record)
    _, url = start(world, [{"entity": str(record.pk)}])
    made = BundleExport.objects.get(pk=url.rsplit("/", 1)[1])
    task = TaskRecord.objects.get(pk=made.inspection_plan()["task"])
    batches = InspectionBatch.objects.filter(export=made)
    made.state = ExportState.WRITING
    made.save(update_fields=["state"])
    task.attempts = 1
    task.errors = [{"exception_class_path": "builtins.OSError", "traceback": "retry"}]
    task.save(update_fields=["attempts", "errors"])
    exports.expire()
    assert batches.exists()
    task.status = TaskResultStatus.FAILED
    task.attempts = task.max_attempts
    task.finished_at = timezone.now()
    task.save(update_fields=["attempts", "status", "finished_at"])
    exports.expire()
    made.refresh_from_db()
    assert made.state == ExportState.FAILED
    assert not batches.exists()


def test_the_request_holds_only_its_selected_records_in_bounded_batches(world: World) -> None:
    from django.db import connection

    from iki_server.bundles import exports
    from iki_server.bundles.models import EVIDENCE_BATCH, BundleExport, InspectionBatch
    from iki_server.core import standby_publisher

    record = Entity.objects.get(pk=make(world, title="Pinned")["id"])
    other = Entity.objects.get(pk=make(world, title="Outside")["id"])
    audit.record("entity.linked", actor=world.users["admin"], project=world.project, target=other)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO iki_audit_event (id, action, actor_label, via, target_type, target_id, "
            "target_label, data, request_id) SELECT public.iki_uuidv7(), 'entity.linked', '', "
            "'system', 'entity', %s, '', '{}', '' FROM generate_series(1, %s)",
            [str(record.pk), EVIDENCE_BATCH + 1],
        )
    _, url = start(world, [{"entity": str(record.pk)}])
    made = BundleExport.objects.get(pk=url.rsplit("/", 1)[1])
    batches = InspectionBatch.objects.filter(export=made)
    assert batches.count() == 2
    assert not batches.exclude(entity_id=record.pk).exists()
    assert batches.filter(ids__len=EVIDENCE_BATCH).exists()
    assert InspectionBatch._meta.db_table not in standby_publisher.LOCAL_TABLES
    exports._failed(made, "Request ended.")
    assert not batches.exists()


def test_freezing_more_records_of_the_same_type_takes_no_more_queries(world: World) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from iki_server.bundles import inspection

    admin = world.users["admin"]
    records = [
        inspection.Pick(
            str(
                services.create(
                    admin, "acme/protein.Protein", world.project, {"sequence": "MA" + code}
                ).entity.pk
            )
        )
        for code in "ACDEFGHIKLMN"
    ]

    def count(selected: list[inspection.Pick]) -> int:
        with CaptureQueriesContext(connection) as queries:
            made = inspection.start(
                admin,
                world.project,
                kind="pack",
                entities=selected,
                linked=False,
                reason="Query count",
            )
        assert len(made.picked) == len(selected)
        return len(queries)

    one = count(records[:1])
    assert count(records) <= one


@pytest.mark.django_db(transaction=True)
def test_an_edit_and_legal_hold_can_commit_during_the_freeze(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connection, transaction

    from iki_server.bundles import inspection_batches
    from iki_server.bundles.models import BundleExport
    from iki_server.org import holds

    admin = world.users["admin"]
    saved = services.create(admin, "acme/protein.Lot", world.project, {"label": "Original"})
    record = Entity.objects.get(pk=saved.entity.pk)

    def edit_and_hold() -> None:
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                services.update(admin, record, {"label": "Edited"}, expected_revision=1)
                holds.place(world.users["org_admin"], world.project, "Internal review")
        finally:
            connection.close()

    freeze = inspection_batches.freeze

    def while_open(*args: Any, **kwargs: Any) -> int:
        count = freeze(*args, **kwargs)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(edit_and_hold).result(timeout=30)
        assert not holds.is_held(world.project)
        assert Entity.objects.get(pk=record.pk).revision == 1
        return count

    monkeypatch.setattr(inspection_batches, "freeze", while_open)
    _, url = start(world, [{"entity": str(record.pk)}])
    assert holds.is_held(world.project)
    assert Entity.objects.get(pk=record.pk).revision == 2
    made = BundleExport.objects.get(pk=url.rsplit("/", 1)[1])
    assert made.inspection_plan()["pins"][0]["revision"] == 1


@pytest.mark.scale
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("per_record", [10, 1000])
def test_a_maximum_inspection_request(world: World, per_record: int) -> None:
    from time import perf_counter

    from django.db import connection, transaction

    from iki_server.bundles.inspection import MAX_RECORDS
    from iki_server.bundles.models import BundleExport

    with transaction.atomic():
        records = [
            services.create(
                world.users["admin"], "acme/protein.Lot", world.project, {"label": f"Lot {i}"}
            ).entity.pk
            for i in range(MAX_RECORDS)
        ]
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO iki_audit_event (id, action, actor_label, via, target_type, target_id,"
            " target_label, project_id, data, request_id) SELECT public.iki_uuidv7(),"
            " 'entity.linked', '', 'system', 'entity', record::text, '', %s, '{}', ''"
            " FROM unnest(%s::uuid[]) AS record CROSS JOIN generate_series(1, %s)",
            [world.project.pk, records, per_record],
        )
        assert cursor.rowcount == MAX_RECORDS * per_record
        cursor.execute("ANALYZE iki_audit_event")
        cursor.execute("SELECT pg_total_relation_size('iki_inspection_batch')")
        empty_size = cursor.fetchone()[0]
    selection = [{"entity": str(pk)} for pk in records]
    before = perf_counter()
    _, url = start(world, selection)
    elapsed = perf_counter() - before
    made = BundleExport.objects.get(pk=url.rsplit("/", 1)[1])
    assert len(made.picked) == MAX_RECORDS
    assert made.inspection_plan()["evidence_count"] == MAX_RECORDS * per_record
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*), sum(cardinality(ids)), sum(pg_column_size(ids))"
            " FROM iki_inspection_batch WHERE export_id = %s",
            [made.pk],
        )
        batches, items, size = cursor.fetchone()
        cursor.execute("SELECT pg_total_relation_size('iki_inspection_batch')")
        total = cursor.fetchone()[0]
    assert items == made.inspection_plan()["evidence_count"]
    print(  # noqa: T201 - scale measurement
        f"Inspection request: {elapsed:.3f}s for {len(records)} records, {items} IDs, "
        f"{batches} batches, {size} array bytes, {total} bytes on disk ({empty_size} empty)"
    )


def test_a_held_copy_keeps_the_correction_frozen_at_selection(world: World) -> None:
    from django.utils import timezone
    from test_notebook_entries import choose, save
    from test_signatures import ready, second_factor_provider

    from iki_server.bundles import exports
    from iki_server.bundles.models import BundleExport
    from iki_server.org import holds

    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    author = world.users["editor"]
    then = author.name
    editor = Api(world.browser("editor"))
    entry = make(world, title="Readings", body=[section()])
    path = draft_path(entry)
    draft = response(editor.get(path + "/draft"))
    reason = "Corrected the instrument number"
    saved = response(save(editor, path, draft, [prose("Instrument 25")], reason=reason))
    response(
        editor.post(
            path + "/checkpoints", {"edit": saved["edit"], "reason": reason}, headers=seen(1)
        )
    )
    author.name = "New editor name"
    author.save(update_fields=["name"])
    api, url = start(world, [{"entity": entry["id"]}], "copy")
    record = Entity.objects.get(pk=entry["id"])
    later = "Amended the title after selection"
    services.update(author, record, {"title": "Later title"}, expected_revision=2, reason=later)
    content, _ = download(api, url)
    text = _text(content)
    assert text.count(reason) == 1 and later not in text
    corrected = record.revisions.get(number=2)
    at = corrected.created_at
    heading = f"Revision 2 · Edited · {at.day} {at:%b %Y, %H:%M:%S} UTC"
    history = text.split("Revision history", 1)[1].split("Audit trail", 1)[0]
    assert f"{heading} By {then} (current name: {author.name})" in history
    assert reason in history.split(heading, 1)[1]

    made = BundleExport.objects.get(pk=url.rsplit("/", 1)[1])
    key = storage.bundle_key(made.pk)
    admin = world.users["org_admin"]
    hold = holds.place(admin, world.project, "Inspect the correction")
    made.expires_at = timezone.now()
    made.save(update_fields=["expires_at"])
    assert exports.expire() == 0 and storage.exists(key)
    holds.release(admin, hold, reason="Inspection finished")
    assert exports.expire() == 1 and not storage.exists(key)


@pytest.mark.parametrize(
    ("reasons", "expected"),
    [
        (["Répétition", "Calibration", "Répétition"], [[2, 4], [3]]),
        (["Répétition", "Répétition", "Calibration"], [[2, 3], [4]]),
        (["Répétition\nCalibration"], [[2]]),
    ],
)
def test_inspection_pairs_each_reason_with_the_edits_that_gave_it(
    world: World, tmp_path: Path, reasons: list[str], expected: list[list[int]]
) -> None:
    from test_notebook_entries import save

    from iki_server.entities.models import NotebookEdit

    entry = make(world, title="Paired reasons", body=[section()])
    editor = Api(world.browser("editor"))
    other = Api(world.browser("via_team"))
    path = draft_path(entry)
    draft = response(editor.get(path + "/draft"))
    block = draft["body"][0]["block_id"]
    hidden = None
    for i, reason in enumerate(reasons):
        body = [{**draft["body"][0], "heading": f"Pass {i}"}]
        if i == 0 and len(reasons) > 1:
            body.append(prose("Unpublished working text"))
        draft = response(save(other if i == 1 else editor, path, draft, body, reason=reason))
        if len(draft["body"]) > 1:
            hidden = draft["body"][1]["block_id"]
    stored = response(
        editor.post(
            path + "/checkpoints",
            {"edit": draft["edit"], "reason": reasons[0]},
            headers=seen(draft["revision"]),
        )
    )
    api, url = start(world, [{"entity": entry["id"]}])
    writer = world.users["editor"]
    name = writer.name
    writer.name = "Renamed writer"
    writer.save(update_fields=["name"])
    response(save(editor, path, stored, [section("Later draft text")], reason="Later explanation"))
    data, _ = download(api, url)
    archive = tmp_path / "reasons.tar.gz"
    archive.write_bytes(data)
    bundle = reading.read(archive, TRUSTED, limit=1024**3)
    (history,) = bundle.records("entities.ndjson")
    (copy,) = bundle.lines("inspection.ndjson")
    first, step = history["revisions"]
    assert "edit_reasons" not in first
    assert step["reason"] == "Répétition\nCalibration"
    groups = step["edit_reasons"]
    assert [step["reason"][g["start"] : g["end"]] for g in groups] == list(dict.fromkeys(reasons))
    assert [[r["sequence"] for r in g["edits"]] for g in groups] == expected
    assert [g["checkpoint"] for g in groups] == [True] + [False] * (len(groups) - 1)
    for group in groups:
        for ref in group["edits"]:
            edit = NotebookEdit.objects.get(entity_id=entry["id"], sequence=ref["sequence"])
            assert ref["user"] == str(edit.user_id)
            assert ref["user_name"] == (
                world.users["via_team"].name if edit.sequence == 3 else name
            )
            assert ref["created_at"] == edit.created_at.isoformat()
            assert ref["block_ids"] == [block]
    assert sum(e["action"] == "notebook.autosaved" for e in copy["audit"]) == len(reasons)
    with tarfile.open(archive) as tar:
        stream = tar.extractfile(copy["path"])
        assert stream
        text = _text(stream.read())
    assert text.count("Répétition") == text.count("Calibration") == 1
    stamp = Entity.objects.get(pk=entry["id"]).revisions.get(number=2).created_at
    marker = (
        f"Checkpoint · {stamp.day} {stamp:%b %Y, %H:%M:%S} UTC · "
        f"By {name} (current name: Renamed writer)"
    )
    assert text.count("Checkpoint ·") == 1 and marker in text
    assert text.index(f"Edit {expected[0][-1]} ·") < text.index(marker)
    if len(expected) == 2:
        assert text.index(marker) < text.index("Reason 2")
    assert text.count(f"Blocks changed: Section “Pass {len(reasons) - 1}”") == len(reasons)
    assert block not in text and "Block IDs:" not in text
    assert ("Reason 2" in text) == (len(expected) == 2)
    for sequence in range(2, 2 + len(reasons)):
        assert text.count(f"Edit {sequence} ·") == 1
    for excluded in (hidden, "Later draft text", "Later explanation", "Unpublished working text"):
        if excluded:
            assert excluded not in str(history) + str(copy) + text


def test_edit_reason_limits_count_exact_bytes_and_fail_instead_of_truncating(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_notebook_entries import checkpoint, save

    from iki_server.bundles import inspection_reasons

    editor = Api(world.browser("editor"))
    records = []
    for title in ("Day one", "Day two"):
        entry = make(world, title=title, body=[section()])
        path = draft_path(entry)
        draft = response(editor.get(path + "/draft"))
        draft = response(save(editor, path, draft, [section("Done")], reason="Follow-up"))
        checkpoint(editor, path, draft)
        records.append({"entity": entry["id"]})
    api, url = start(world, records)
    data, _ = download(api, url)
    archive = tmp_path / "size.tar.gz"
    archive.write_bytes(data)
    sizes = {}
    for history in reading.read(archive, TRUSTED, limit=1024**3).records("entities.ndjson"):
        size = len(export._line(history))
        del history["revisions"][-1]["edit_reasons"]
        sizes[history["hrid"]] = size - len(export._line(history))
    assert len(sizes) == 2
    largest, total = max(sizes.values()), sum(sizes.values())
    for record_limit, total_limit in ((largest, total), (largest - 1, total), (largest, total - 1)):
        monkeypatch.setattr(inspection_reasons, "RECORD_BYTES", record_limit)
        monkeypatch.setattr(inspection_reasons, "REQUEST_BYTES", total_limit)
        api, url = start(world, records)
        assert run_tasks() == 1
        result = response(api.get(url))
        if record_limit < largest:
            assert result["state"] == "failed"
            assert result["error"] in {
                f"{hrid}: the edits behind its reasons take more than 1 MiB, the limit for "
                "one notebook entry in an inspection export. Choose an earlier revision."
                for hrid, size in sizes.items()
                if size > record_limit
            }
        elif total_limit < total:
            assert result["state"] == "failed"
            assert result["error"] == (
                "The edits behind the reasons in these notebook entries take more than 16 MiB, "
                "the limit for one inspection export. Export fewer notebook entries at a time."
            )
        else:
            assert result["state"] == "ready"


def test_a_reason_mismatch_names_the_revision_without_repeating_the_text() -> None:
    from iki_server.bundles import inspection_reasons

    step = {"number": 4, "reason": "Different"}
    with pytest.raises(export.ExportError) as error:
        inspection_reasons._groups("NBK-000002", step, {}, "Original")
    assert str(error.value) == (
        "NBK-000002 revision 4: its reason doesn't match the reasons saved with "
        "its edits, so Iki can't show who gave each one. Tell your administrator."
    )


def test_signed_notebook_edit_detail_requires_access_to_the_owner_project(
    world: World, tmp_path: Path
) -> None:
    from test_notebook_entries import save

    from iki_server.entities.models import ProjectLink

    editor = Api(world.browser("editor"))
    entry = make(world, title="Signed analysis", body=[section()])
    path = draft_path(entry)
    draft = response(editor.get(path + "/draft"))
    saved = response(save(editor, path, draft, [section("Updated")], reason="New analysis"))
    response(
        editor.post(
            path + "/checkpoints",
            {"edit": saved["edit"], "reason": "Checked analysis"},
            headers=seen(draft["revision"]),
        )
    )
    assert signed(world, "editor", entry["id"], "signed", field="review").signature
    shared = Project.objects.create(team=world.team, name="Inspection team")
    admin = world.users["admin"]
    shared.memberships.create(user=admin, role=ProjectRole.ADMIN)
    ProjectLink.objects.create(entity_id=entry["id"], project=shared)
    api = Api(world.browser("admin"))

    def request_copy() -> str:
        result = response(
            api.post(
                f"/projects/{shared.pk}/inspection-exports",
                {"kind": "pack", "entities": [{"entity": entry["id"]}], "reason": "Verify"},
            ),
            202,
        )
        return f"/inspection-exports/{result['id']}"

    def revision(url: str, *, withheld: bool) -> dict[str, Any]:
        data, ready = download(api, url)
        note = (
            "Some notebook reasons are shown without the edits that gave them, "
            "because the exporter can't read the entry's owning project."
        )
        assert ("notebook_edits_withheld" in ready["result"]["omissions"]) == withheld
        archive = tmp_path / "verified.tar.gz"
        archive.write_bytes(data)
        bundle = reading.read(archive, TRUSTED, limit=1024**3)
        verified = offline.verify(bundle)
        assert verified and all(check.valid for check in verified)
        (history,) = bundle.records("entities.ndjson")
        (copy,) = bundle.lines("inspection.ndjson")
        with tarfile.open(archive) as tar:
            stream = tar.extractfile(copy["path"])
            assert stream
            text = _text(stream.read())
        assert (note in text.split("Completeness")[-1]) == withheld
        assert ("Nothing in this export was withheld or omitted." in text) != withheld
        if withheld:
            assert "New analysis Checked analysis" in text and "Checkpoint ·" not in text
        else:
            assert "Reason 1 · New analysis Edit 2 ·" in text
            assert "Reason 2 · Checked analysis Checkpoint ·" in text
        return cast("dict[str, Any]", history["revisions"][1])

    complete = request_copy()
    first, last = revision(complete, withheld=False)["edit_reasons"]
    assert not first["checkpoint"] and len(first["edits"]) == 1
    assert last["checkpoint"] and last["edits"] == []
    pending = request_copy()
    world.project.memberships.filter(user=admin).delete()
    problem(api.get(complete + "/content-url"), 409, "refused")
    assert "edit_reasons" not in revision(pending, withheld=True)
    restricted = request_copy()
    world.project.memberships.create(user=admin, role=ProjectRole.ADMIN)
    assert "edit_reasons" not in revision(restricted, withheld=True)


def test_each_reason_names_blocks_as_of_its_revision_including_a_removed_block(
    world: World,
) -> None:
    from test_notebook_entries import checkpoint, save

    api = Api(world.browser("editor"))
    entry = make(world, title="Changing labels", body=[section("First"), prose("Wash twice")])
    path = draft_path(entry)
    initial = response(api.get(path + "/draft"))
    transient = response(
        save(
            api,
            path,
            initial,
            [*initial["body"], prose("Only in a draft")],
            reason="Check dilution",
        )
    )
    heading = initial["body"][0]
    updated = response(
        save(api, path, transient, [{**heading, "heading": "Second"}], reason="Check steps")
    )
    saved = checkpoint(api, path, updated)
    changed = response(
        save(api, path, saved, [{**heading, "heading": "Third"}], reason="Final pass")
    )
    checkpoint(api, path, changed)
    data, _ = download(*start(world, [{"entity": entry["id"]}], "copy"))
    text = _text(data)
    second, third = text.split("Revision 2 ·")[1].split("Revision 3 ·")
    assert "Only in a draft" not in text and "Block IDs:" not in text
    assert "Blocks changed:" not in second.split("Reason 2")[0]
    assert "Blocks changed: Section “Second”, Text “Wash twice”" in second
    assert "Blocks changed: Section “Third”" in third
    assert "Checkpoint ·" not in text

"""Frozen inspection copies and packs through the API and the task runner."""

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import requests
from api_client import Api, problem
from django.conf import settings
from org_world import World
from PIL import Image
from pypdf import PdfReader
from scan_fixtures import clean_blob
from test_bundle_exports import TRUSTED, run_tasks
from test_notebook_capture import row, submit, table
from test_notebook_capture import world as world
from test_notebook_entries import draft_path, make, prose, response, section
from test_oauth import bearer, signed_in_token
from test_signatures import signed

from iki_server.audit.models import AuditEvent
from iki_server.bundles import reading
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.files import storage
from iki_server.files.models import File
from iki_server.org.models import Project, ProjectRole
from iki_server.signatures import offline, proof

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("s3")]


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
            {"kind": kind, "records": records, "reason": "Internal QA", "linked": linked},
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
    api, url = start(world, [{"record": entry["id"]}], "copy", user="viewer")
    problem(api.get(url + "/content"), 409, "refused")
    content, ready = download(api, url)
    assert ready["media_type"] == "application/pdf"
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
        "Comment threads are unavailable",
    ):
        assert value in text
    assert AuditEvent.objects.filter(action="inspection.downloaded").count() == 1


def test_pack_and_pdf_agree_at_the_frozen_signed_revision(world: World, tmp_path: Path) -> None:
    author = Api(world.browser("editor"))
    root = make(world, title="Frozen µL observations", body=[prose("Observed endpoint")])
    entry = make(
        world,
        title="Captured result",
        part_of=root["id"],
        body=[{"kind": "table", "table": table(row(1250, "Original sample", None, 98.5, None))}],
    )
    draft = response(author.get(draft_path(entry) + "/draft"))
    target = f"{draft_path(entry)}/result-tables/{draft['body'][0]['block_id']}"
    capture = response(submit(author, target, draft, str(uuid4())))
    captured = Entity.objects.get(pk=capture["rows"][0]["record"]["id"])
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    api, url = start(world, [{"record": root["id"]}], linked=True)
    services.update(world.users["admin"], captured, {"label": "A later edit"}, expected_revision=1)
    data, ready = download(api, url)
    archive = tmp_path / "inspection.iki-bundle.tar.gz"
    archive.write_bytes(data)
    bundle = reading.read(archive, TRUSTED, limit=1024**3)
    assert bundle.trusted_as == "test"
    assert bundle.manifest["inspection"] == ready["result"]
    assert ready["result"]["records"] == 3
    copies = list(bundle.lines("inspection.ndjson"))
    shown = {c["record"]: c for c in copies}
    assert shown[str(captured.pk)]["revision"] == 1
    assert shown[str(captured.pk)]["content"]["values"]["label"] == "Original sample"
    verification = offline.verify(bundle)
    assert verification and all(v.valid for v in verification)
    with tarfile.open(archive) as tar:
        for copy in copies:
            stream = tar.extractfile(copy["path"])
            assert stream is not None
            text = _text(stream.read())
            assert f"Revision {copy['revision']}" in text
            assert "A later edit" not in text
            if copy["record"] == entry["id"]:
                assert "Original sample" in text and "ug/mL" in text
                assert proof.manifestation(json.loads(signature.document)) in text
            if copy["record"] == str(captured.pk):
                assert "Original sample" in text
    with pytest.raises(reading.BundleError, match="changed"):
        altered = tmp_path / "altered.tar.gz"
        with tarfile.open(archive) as original, tarfile.open(altered, "w:gz") as modified:
            for member in original:
                stream = original.extractfile(member)
                assert stream is not None
                payload = stream.read()
                if member.name == copies[0]["path"]:
                    payload = b"?" + payload[1:]
                modified.addfile(member, io.BytesIO(payload))
        reading.read(altered, TRUSTED, limit=1024**3)


def test_withheld_records_and_post_export_permissions(world: World, tmp_path: Path) -> None:
    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Private materials")
    role = other.memberships.create(user=admin, role=ProjectRole.ADMIN)
    private = services.create(
        admin, "acme/protein.Lot", other, {"label": "Sensitive sample"}
    ).entity
    public = make(world, title="Readable anchor")
    api, url = start(world, [{"record": public["id"]}, {"record": str(private.pk)}])
    data, ready = download(api, url)
    assert ready["result"]["withheld"] == 1
    assert ready["result"]["records"] == 1
    path = tmp_path / "pack.tar.gz"
    path.write_bytes(data)
    with tarfile.open(path) as tar:
        for member in tar:
            stream = tar.extractfile(member)
            assert stream is not None
            assert str(private.pk).encode() not in stream.read()
    assert "Sensitive sample" not in str(ready)
    problem(Api(world.browser("viewer")).get(url), 404, "not_found")
    problem(api.get(f"/bundles/{ready['id']}"), 404, "not_found")

    related = services.create(
        admin,
        "acme/protein.Protein",
        world.project,
        {"sequence": "MAAA", "source": str(private.pk)},
    ).entity
    api, url = start(world, [{"record": str(related.pk)}])
    download(api, url)
    role.delete()
    denied = problem(api.get(url + "/content-url"), 409, "refused")
    assert str(private.pk) not in str(denied)
    api, url = start(world, [{"record": str(related.pk)}, {"record": public["id"]}])
    _, ready = download(api, url)
    assert ready["result"]["withheld"] == 1 and ready["result"]["records"] == 1


def test_pack_needs_admin_and_the_background_job_keeps_token_limits(world: World) -> None:
    public = make(world, title="Requester scope")
    path = f"/projects/{world.project.pk}/inspection-exports"
    body = {"kind": "pack", "records": [{"record": public["id"]}], "reason": "Internal QA"}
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
    body["records"] = [{"record": str(linked.pk)}]
    started = response(bearer(token, "POST", path, body), 202)
    assert run_tasks() == 1
    ready = response(bearer(token, "GET", f"/inspection-exports/{started['id']}"))
    assert ready["state"] == "ready"
    assert ready["result"]["records"] == 0
    assert ready["result"]["withheld"] == 1

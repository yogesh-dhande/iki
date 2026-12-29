"""Files: uploads in parts, checked against their SHA-256, stored once, read and downloaded."""

import hashlib
from datetime import datetime, timedelta
from typing import Any
from unittest import mock

import pytest
import requests
from api_client import Api, problem
from cleanup_fixtures import refused_cleanup
from django.db import transaction
from django.utils import timezone
from org_world import World, build_world
from test_oauth import bearer, signed_in_token

from iki_server.audit.models import AuditEvent
from iki_server.entities import services as entities
from iki_server.files import instrument_collection, services, storage
from iki_server.files.models import Blob, File, Registration, Upload, UploadKind, UploadState
from iki_server.files.scan_recovery import scan_existing_blob, scan_kept_upload
from iki_server.files.tasks import LARGE_FILE, check_registration, check_upload
from iki_server.oauth.models import Consent
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.tasks.models import TaskRecord
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db

PDB = b"HEADER    TEST STRUCTURE\nATOM      1  N   MET A   1\nEND\n"


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def small_parts(monkeypatch: pytest.MonkeyPatch) -> int:
    """Parts of S3's smallest size, so a few MiB make a multipart upload."""
    monkeypatch.setattr(storage, "DEFAULT_PART_SIZE", storage.MIN_PART_SIZE)
    return storage.MIN_PART_SIZE


def api_as(world: World, principal: str = "editor") -> Api:
    return Api(world.browser(principal))


def run_tasks() -> int:
    return Runner(queues=["default"]).run_ready()


def start(api: Api, world: World, data: bytes, *, name: str = "1abc.pdb", **overrides: Any) -> Any:
    body = {
        "project": str(world.project.pk),
        "name": name,
        "media_type": "chemical/x-pdb",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        **overrides,
    }
    return api.post("/uploads", body)


def send(started: dict[str, Any], data: bytes) -> None:
    offset = 0
    for part in started["parts"]:
        chunk = data[offset : offset + part["size"]]
        offset += part["size"]
        response = requests.put(part["url"], data=chunk, timeout=30)
        assert response.status_code == 200, response.text


def add(api: Api, world: World, data: bytes, **kw: Any) -> dict[str, Any]:
    """Uploads the bytes all the way: start, send, complete, check."""
    started = start(api, world, data, **kw)
    assert started.status_code == 201, started.content
    send(started.json(), data)
    completed = api.post(f"/uploads/{started.json()['id']}/complete")
    assert completed.status_code == 202, completed.content
    assert completed.json()["state"] == "checking"
    run_tasks()
    upload: dict[str, Any] = api.get(f"/uploads/{started.json()['id']}").json()
    assert upload["state"] == "ready", upload
    return upload


def keys(s3: Any) -> list[str]:
    from django.conf import settings

    listed = s3.list_objects_v2(
        Bucket=settings.IKI_FILES_BUCKET, Prefix=settings.IKI_FILES_PREFIX + "/"
    )
    return sorted(
        o["Key"].removeprefix(settings.IKI_FILES_PREFIX + "/") for o in listed.get("Contents", [])
    )


# --- Uploading ---------------------------------------------------------------------------------


def test_an_upload_becomes_a_file_stored_under_its_content(world: World, s3: Any) -> None:
    api = api_as(world)
    upload = add(api, world, PDB)
    file = upload["file"]
    sha = hashlib.sha256(PDB).hexdigest()
    assert file["name"] == "1abc.pdb" and file["media_type"] == "chemical/x-pdb"
    assert file["size"] == len(PDB) and file["sha256"] == sha
    assert file["project"]["id"] == str(world.project.pk) and not file["external"]
    assert file["created_by"]["email"] == "editor@example.com"
    # Only the checked content is kept: the staging object is gone.
    assert keys(s3) == [f"blobs/sha256/{sha[:2]}/{sha}"]
    event = AuditEvent.objects.get(action="file.added")
    assert event.target_id == file["id"] and event.project_id == world.project.pk
    assert event.actor_id == world.users["editor"].pk
    assert event.data == {"sha256": sha, "size": len(PDB), "media_type": "chemical/x-pdb"}


@pytest.mark.parametrize("kind", [UploadKind.FILE, UploadKind.ARTIFACT])
def test_rolling_back_a_finish_preserves_the_staged_input_for_a_retry(
    world: World, s3: Any, kind: UploadKind
) -> None:
    digest = hashlib.sha256(PDB).hexdigest()
    upload = services.start(
        world.users["editor"],
        world.project,
        name="result.pdb",
        media_type="chemical/x-pdb",
        size=len(PDB),
        sha256=digest,
        kind=kind,
    )
    send({"parts": services.parts(upload)}, PDB)
    services.complete(upload)
    with transaction.atomic():
        assert services.check(str(upload.pk)) == "ready"
        assert storage.digest(upload.staging_key) == (digest, len(PDB))
        transaction.set_rollback(True)
    upload.refresh_from_db()
    assert upload.state == UploadState.CHECKING
    assert storage.digest(upload.staging_key) == (digest, len(PDB))
    assert not File.objects.exists()
    # The queued check can finish the upload from the same staged input.
    run_tasks()
    upload.refresh_from_db()
    assert upload.state == UploadState.READY
    kept = storage.blob_key(digest) if kind == UploadKind.FILE else storage.artifact_key(upload.pk)
    assert storage.digest(kept) == (digest, len(PDB))
    assert not storage.exists(upload.staging_key)


def test_upload_recognises_bytes_before_the_name_and_uses_the_registered_reader(
    world: World, s3: Any
) -> None:
    from test_file_acquired import realistic_ab1

    added = add(
        api_as(world),
        world,
        realistic_ab1(),
        name="download.csv",
        media_type="application/octet-stream",
    )
    assert added["media_type"] == added["file"]["media_type"] == "application/x-abi"
    assert added["file"]["acquired"]["source"] == "abif"


@pytest.mark.parametrize(
    ("name", "sent", "expected"),
    [
        ("RESULT.MOL", "application/octet-stream", "chemical/x-mdl-molfile"),
        ("result.FA", "chemical/seq-aa-fasta", "chemical/seq-aa-fasta"),
        ("result.fa", "text/plain", "text/plain"),
        ("result.fasta", "text/x-fasta", "text/x-fasta"),
        ("result.faa", "text/plain", "chemical/seq-aa-fasta"),
        ("result.fna", "text/plain", "chemical/seq-na-fasta"),
        ("report.lab-report", "application/x-lab-report", "application/octet-stream"),
        ("structure.pdb", "application/vnd.palm", "chemical/x-pdb"),
        ("page.html", "application/octet-stream", "application/octet-stream"),
        ("data:report,summary", "application/octet-stream", "application/octet-stream"),
    ],
)
def test_an_empty_upload_uses_the_same_registry_fallbacks(
    world: World, s3: Any, name: str, sent: str, expected: str
) -> None:
    api = api_as(world)
    started = start(api, world, b"", name=name, media_type=sent)
    assert started.status_code == 201, started.content
    body = started.json()
    assert body["media_type"] == expected and body["state"] == "scanning" and body["file"] is None
    run_tasks()
    finished = api.get(f"/uploads/{body['id']}").json()
    assert finished["state"] == "ready" and finished["file"]["scan"]["usable"]
    assert finished["media_type"] == finished["file"]["media_type"] == expected


def test_browser_media_type_without_a_format_is_stored_as_unknown(world: World, s3: Any) -> None:
    added = add(
        api_as(world),
        world,
        b"unclassified file",
        name="camera.raw",
        media_type="image/x-panasonic-rw",
    )
    assert added["media_type"] == added["file"]["media_type"] == "application/octet-stream"


@pytest.mark.parametrize(
    ("data", "name", "media_type", "why"),
    [
        (b"ABIF" + bytes(64), "download", "text/csv", "application/x-abi"),
        (b"not an ABI trace", "download", "application/x-abi", "signature"),
        (b"not an ABI trace", "A01.ab1", "application/octet-stream", "signature"),
    ],
)
def test_format_mismatch_is_terminal_and_discards_the_staged_object(
    world: World, s3: Any, data: bytes, name: str, media_type: str, why: str
) -> None:
    api = api_as(world)
    started = start(api, world, data, name=name, media_type=media_type).json()
    send(started, data)
    api.post(f"/uploads/{started['id']}/complete")
    run_tasks()
    upload = api.get(f"/uploads/{started['id']}").json()
    assert upload["state"] == "failed" and upload["file"] is None
    assert why in upload["error"]
    assert keys(s3) == [] and not Blob.objects.exists()
    assert services.check(started["id"]) == "nothing to check"


def test_large_files_go_in_parts(world: World, s3: Any, small_parts: int) -> None:
    data = bytes(range(256)) * (small_parts * 2 // 256) + b"tail"
    api = api_as(world)
    started = start(api, world, data).json()
    assert started["part_size"] == small_parts and started["part_count"] == 3
    assert [p["size"] for p in started["parts"]] == [small_parts, small_parts, 4]
    # Parts can go in any order.
    for part in reversed(started["parts"]):
        start_at = (part["number"] - 1) * small_parts
        chunk = data[start_at : start_at + part["size"]]
        assert requests.put(part["url"], data=chunk, timeout=30).status_code == 200
    assert api.post(f"/uploads/{started['id']}/complete").status_code == 202
    run_tasks()
    upload = api.get(f"/uploads/{started['id']}").json()
    assert upload["state"] == "ready" and upload["file"]["size"] == len(data)


@pytest.mark.parametrize("outcome", ["valid", "wrong_hash", "cancel"])
def test_complete_after_the_store_lost_its_reply(world: World, s3: Any, outcome: str) -> None:
    correct = outcome != "wrong_hash"
    api = api_as(world)
    started = start(api, world, PDB).json()
    send(started, PDB if correct else PDB.replace(b"MET", b"ALA"))
    upload = Upload.objects.get(pk=started["id"])
    assemble = storage.complete_multipart

    def lost_reply(key: str, upload_id: str, etags: dict[int, str]) -> None:
        assemble(key, upload_id, etags)
        raise TimeoutError

    with mock.patch.object(storage, "complete_multipart", lost_reply), pytest.raises(TimeoutError):
        services.complete(upload)
    upload.refresh_from_db()
    assert upload.state == UploadState.PENDING
    assert storage.exists(upload.staging_key)
    if outcome == "cancel":
        assert api.delete(f"/uploads/{upload.pk}").status_code == 204
        assert not storage.exists(upload.staging_key)
        return
    assert instrument_collection.parts(upload, [1]) == []
    with (
        mock.patch.object(
            storage, "uploaded_parts", side_effect=storage.StorageError(503, "Busy", "")
        ),
        mock.patch.object(storage, "head") as head,
        pytest.raises(storage.StorageError),
    ):
        services.complete(upload)
    head.assert_not_called()
    before = TaskRecord.objects.count()
    for _ in range(2):
        response = api.post(f"/uploads/{upload.pk}/complete")
        assert response.status_code == 202, response.content
        assert response.json()["state"] == "checking"
    assert TaskRecord.objects.count() == before + 1
    run_tasks()
    upload.refresh_from_db()
    assert upload.state == (UploadState.READY if correct else UploadState.FAILED)
    assert File.objects.count() == int(correct)
    if not correct:
        assert "SHA-256" in upload.error


@pytest.mark.parametrize("size", [None, 1, len(PDB)])
def test_complete_checks_the_staged_size_when_cloud_storage_reports_no_upload(
    world: World, s3: Any, size: int | None
) -> None:
    api = api_as(world)
    started = start(api, world, PDB).json()
    upload = Upload.objects.get(pk=started["id"])
    storage.abort_multipart(upload.staging_key, upload.multipart_id)
    if size is not None:
        s3.put_object(Bucket=storage.bucket(), Key=upload.staging_key, Body=PDB[:size])
    gone = storage.StorageError(404, "NoSuchUpload", "No such upload")
    with mock.patch.object(storage, "uploaded_parts", side_effect=gone):
        response = api.post(f"/uploads/{upload.pk}/complete")
    if size == len(PDB):
        assert response.status_code == 202
        return
    problem(response, 409, "refused")
    assert not File.objects.exists()
    Upload.objects.filter(pk=upload.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    assert services.expire() == 1
    assert not storage.exists(upload.staging_key)


def test_bytes_that_dont_match_the_hash_are_refused(world: World, s3: Any) -> None:
    api = api_as(world)
    started = start(api, world, PDB).json()
    send(started, PDB.replace(b"MET", b"ALA"))
    api.post(f"/uploads/{started['id']}/complete")
    run_tasks()
    upload = api.get(f"/uploads/{started['id']}").json()
    assert upload["state"] == "failed" and upload["file"] is None
    assert "don't match the SHA-256" in upload["error"]
    assert keys(s3) == []
    assert not File.objects.exists() and not Blob.objects.exists()


def test_the_same_content_is_stored_once(world: World, s3: Any) -> None:
    api = api_as(world)
    first = add(api, world, PDB)["file"]
    second = add(api_as(world, "admin"), world, PDB, name="copy.pdb")["file"]
    assert first["id"] != second["id"] and second["name"] == "copy.pdb"
    assert Blob.objects.count() == 1
    assert len(keys(s3)) == 1


def test_complete_needs_every_part_at_its_size(world: World, s3: Any, small_parts: int) -> None:
    data = b"x" * (small_parts + 10)
    api = api_as(world)
    started = start(api, world, data).json()
    first, second = started["parts"]
    requests.put(first["url"], data=data[:small_parts], timeout=30)
    body = problem(api.post(f"/uploads/{started['id']}/complete"), 409, "refused")
    assert body["detail"] == "Some parts haven't arrived yet: 2."
    requests.put(second["url"], data=b"short", timeout=30)
    body = problem(api.post(f"/uploads/{started['id']}/complete"), 409, "refused")
    assert "aren't the size this upload needs: 2" in body["detail"]
    requests.put(second["url"], data=data[small_parts:], timeout=30)
    assert api.post(f"/uploads/{started['id']}/complete").status_code == 202
    # Finishing again changes nothing.
    assert api.post(f"/uploads/{started['id']}/complete").json()["state"] == "checking"


def test_parts_can_be_signed_again(world: World, s3: Any, small_parts: int) -> None:
    data = b"y" * (small_parts + 1)
    api = api_as(world)
    started = start(api, world, data).json()
    again = api.post(f"/uploads/{started['id']}/parts", {"numbers": [2]})
    assert [p["number"] for p in again.json()] == [2] and again.json()[0]["size"] == 1
    assert len(api.post(f"/uploads/{started['id']}/parts", {}).json()) == 2
    problem(api.post(f"/uploads/{started['id']}/parts", {"numbers": [3]}), 409, "refused")


def test_an_empty_file_is_scanned_without_sending_parts(world: World, s3: Any) -> None:
    response = start(api_as(world), world, b"", name="empty.txt", media_type="text/plain")
    assert response.status_code == 201, response.content
    assert response.json()["state"] == "scanning" and response.json()["parts"] == []
    run_tasks()
    upload = api_as(world).get(f"/uploads/{response.json()['id']}").json()
    assert upload["state"] == "ready" and upload["file"]["size"] == 0
    wrong = start(api_as(world), world, b"", sha256="0" * 64)
    assert problem(wrong, 422, "validation_failed")["errors"][0]["pointer"] == "#/sha256"


def test_cancelling_deletes_what_arrived(world: World, s3: Any, small_parts: int) -> None:
    data = b"z" * (small_parts + 1)
    api = api_as(world)
    started = start(api, world, data).json()
    requests.put(started["parts"][0]["url"], data=data[:small_parts], timeout=30)
    assert api.delete(f"/uploads/{started['id']}").status_code == 204
    assert api.get(f"/uploads/{started['id']}").json()["state"] == "cancelled"
    assert api.post(f"/uploads/{started['id']}/complete").json()["state"] == "cancelled"
    problem(api.post(f"/uploads/{started['id']}/parts", {}), 409, "refused")
    assert keys(s3) == []


def test_abandoned_uploads_expire(world: World, s3: Any) -> None:
    api = api_as(world)
    started = start(api, world, PDB).json()
    Upload.objects.filter(pk=started["id"]).update(
        expires_at=Upload.objects.get().created_at - timedelta(seconds=1)
    )
    with refused_cleanup(Upload):
        services.expire()

    def offline(key: str, upload_id: str) -> None:
        assert storage.cleanup_timeout() is None
        raise ConnectionError("Store offline")

    with mock.patch.object(storage, "abort_multipart", offline):
        assert services.expire() == 0
    assert services.expire() == 1
    upload = api.get(f"/uploads/{started['id']}").json()
    assert upload["state"] == "expired" and upload["error"] == "It wasn't finished in time."
    assert services.expire() == 0


def test_names_and_media_types_are_cleaned_and_checked(world: World, s3: Any) -> None:
    api = api_as(world)
    started = start(api, world, PDB, name="../../etc/passwd", media_type="Chemical/X-PDB; x=1")
    assert started.json()["name"] == "passwd" and started.json()["media_type"] == "chemical/x-pdb"
    assert start(api, world, PDB, name="C:\\data\\1abc.pdb").json()["name"] == "1abc.pdb"
    for field, value in (("name", "../"), ("media_type", "pdb"), ("sha256", "g" * 64)):
        body = problem(start(api, world, PDB, **{field: value}), 422, "validation_failed")
        assert body["errors"][0]["pointer"] == f"#/{field}"


@pytest.mark.parametrize(("size", "long"), [(LARGE_FILE - 1, False), (LARGE_FILE, True)])
def test_reading_a_large_file_is_a_long_task(world: World, size: int, long: bool) -> None:
    owner = {"project": world.project, "created_by": world.users["editor"], "name": "reads.bam"}
    kept = {"media_type": "application/octet-stream", "size": size}
    later = timezone.now() + timedelta(days=1)
    upload = Upload.objects.create(
        **owner, **kept, sha256="a" * 64, part_size=size, expires_at=later
    )
    registration = Registration.objects.create(
        **owner, **kept, storage_uri="s3://lab/reads.bam", object_version="1", expires_at=later
    )
    blob = Blob.objects.create(sha256="a" * 64, size=size, storage_uri="s3://iki/reads")
    check_upload.enqueue(str(upload.pk))
    check_registration.enqueue(str(registration.pk))
    scan_kept_upload.enqueue(str(upload.pk))
    scan_existing_blob.enqueue(str(blob.pk))
    assert list(TaskRecord.objects.values_list("long_running", flat=True)) == [long] * 4


def test_uploads_are_limited_in_size(world: World, s3: Any, settings: Any) -> None:
    settings.IKI_FILES_MAX_UPLOAD_BYTES = 10
    body = problem(start(api_as(world), world, PDB), 422, "validation_failed")
    assert body["errors"] == [
        {"pointer": "#/size", "detail": "Files can be at most 10 bytes here."}
    ]


def test_part_sizes_keep_under_ten_thousand_parts() -> None:
    assert storage.part_size_for(1) == 64 * 1024**2
    big = 1024**4  # 1 TiB
    size = storage.part_size_for(big)
    assert storage.part_count(big, size) <= storage.MAX_PARTS and size % 1024**2 == 0


# --- Who sees what -----------------------------------------------------------------------------


def test_uploads_are_their_makers_and_files_their_projects(world: World, s3: Any) -> None:
    upload = add(api_as(world), world, PDB)
    file_id = upload["file"]["id"]
    problem(api_as(world, "admin").get(f"/uploads/{upload['id']}"), 404, "not_found")
    assert api_as(world, "admin").get("/uploads").json()["items"] == []
    for principal in ("viewer", "admin", "via_team"):
        assert api_as(world, principal).get(f"/files/{file_id}").status_code == 200
    for principal in ("outsider", "org_admin", "team_member"):
        problem(api_as(world, principal).get(f"/files/{file_id}"), 404, "not_found")
        problem(api_as(world, principal).get(f"/files/{file_id}/content"), 404, "not_found")
        problem(api_as(world, principal).get(f"/files/{file_id}/content-url"), 404, "not_found")
    assert not AuditEvent.objects.filter(action="file.download_link_issued").exists()
    listed = api_as(world, "viewer").get("/files", project=str(world.project.pk)).json()
    assert [f["id"] for f in listed["items"]] == [file_id]
    problem(start(api_as(world, "viewer"), world, PDB), 403, "forbidden")
    problem(start(api_as(world, "outsider"), world, PDB), 404, "not_found")


def test_upload_history_follows_current_project_and_file_access(world: World, s3: Any) -> None:
    api = api_as(world)
    pending = start(api, world, PDB).json()
    private = start(api, world, b"", name="private.pdb").json()
    shared = start(api, world, b"", name="shared.pdb").json()
    run_tasks()
    private = api.get(f"/uploads/{private['id']}").json()
    shared = api.get(f"/uploads/{shared['id']}").json()
    assert private["file"]["scan"]["decision_id"] == shared["file"]["scan"]["decision_id"]
    scanning = start(api, world, b"", name="waiting.pdb").json()
    assert scanning["state"] == "scanning"

    editor = world.users["editor"]
    other = Project.objects.create(team=world.team, name="Structures")
    ProjectMembership.objects.create(user=editor, project=other, role=ProjectRole.EDITOR)
    entities.create(
        editor, "acme/protein.ProteinStructure", other, {"structure": shared["file"]["id"]}
    )
    ProjectMembership.objects.filter(user=editor, project=world.project).delete()

    listed = {u["id"]: u for u in api.get("/uploads").json()["items"]}
    for job in (pending, scanning, private):
        status = api.get(f"/uploads/{job['id']}").json()
        assert (
            status
            == listed[job["id"]]
            == {
                "id": job["id"],
                "state": job["state"],
                "created_at": job["created_at"],
                "expires_at": job["expires_at"],
                "file": None,
                "error": "",
            }
        )
    waiting = api.post(f"/uploads/{scanning['id']}/complete")
    assert waiting.status_code == 202 and waiting.json() == listed[scanning["id"]]
    readable = api.get(f"/uploads/{shared['id']}").json()
    assert readable == listed[shared["id"]]
    assert readable["name"] == "shared.pdb" and readable["file"]["id"] == shared["file"]["id"]
    assert readable["project"] is None and readable["file"]["project"] is None
    assert "scan" not in readable and readable["file"]["scan"] == shared["file"]["scan"]


def test_downloads_redirect_to_a_short_lived_link_under_the_files_name(
    world: World, s3: Any
) -> None:
    upload = add(api_as(world), world, PDB, name="résumé 1abc.pdb")
    response = api_as(world, "viewer").get(f"/files/{upload['file']['id']}/content")
    assert response.status_code == 302 and response["Cache-Control"] == "no-store"
    event = AuditEvent.objects.get(action="file.download_link_issued")
    assert (event.actor, event.agent, event.project) == (world.users["viewer"], None, world.project)
    assert (event.target_type, event.target_id) == ("file", upload["file"]["id"])
    fetched = requests.get(response["Location"], timeout=30)
    assert fetched.content == PDB
    assert fetched.headers["Content-Type"] == "chemical/x-pdb"
    assert fetched.headers["Content-Disposition"] == (
        "attachment; filename=\"r_sum_ 1abc.pdb\"; filename*=UTF-8''r%C3%A9sum%C3%A9%201abc.pdb"
    )


def test_pages_that_read_a_file_get_a_link_and_the_hash_to_check(world: World, s3: Any) -> None:
    """The structure viewer reads files itself, so it needs the link, not a redirect."""
    upload = add(api_as(world), world, PDB)
    file_id = upload["file"]["id"]
    client, tokens = signed_in_token(world, "viewer", scope="read", projects=[world.project])
    before = timezone.now()
    response = bearer(tokens["access_token"], "GET", f"/files/{file_id}/content-url")
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    body = response.json()
    assert body["sha256"] == hashlib.sha256(PDB).hexdigest()
    expires = datetime.fromisoformat(body["expires_at"])
    assert timedelta(minutes=4) < expires - before <= timedelta(minutes=5, seconds=5)
    event = AuditEvent.objects.get(action="file.download_link_issued")
    assert (event.actor, event.project, event.target_id) == (
        world.users["viewer"],
        world.project,
        file_id,
    )
    assert event.via == "api" and event.agent is not None
    assert event.agent.client_id == client.client_id
    assert event.agent.grant == Consent.objects.get(client=client, user=world.users["viewer"]).grant
    assert event.data == {"sha256": body["sha256"], "expires_at": expires.isoformat()}
    assert requests.get(body["url"], timeout=30).content == PDB


def test_without_storage_the_files_api_says_so(world: World) -> None:
    body = problem(start(api_as(world), world, PDB), 503, "storage_not_configured")
    assert "IKI_FILES_BUCKET" in body["detail"]


def test_files_are_listed_newest_first_or_oldest(world: World) -> None:
    from iki_server.files.models import Blob, File

    blob = Blob.objects.create(sha256="a" * 64, size=10, storage_uri="s3://iki/a")
    made = [
        str(
            File.objects.create(
                blob=blob, name=f"{n}.txt", media_type="text/plain", project=world.project
            ).pk
        )
        for n in range(3)
    ]
    viewer = api_as(world, "viewer")
    query = {"project": str(world.project.pk), "limit": 2}
    first = viewer.get("/files", **query).json()
    assert [f["id"] for f in first["items"]] == made[:0:-1]
    rest = viewer.get("/files", cursor=first["next_cursor"], **query).json()
    assert [f["id"] for f in rest["items"]] == made[:1]
    oldest = viewer.get("/files", sort="created_at", **query).json()
    assert [f["id"] for f in oldest["items"]] == made[:2]

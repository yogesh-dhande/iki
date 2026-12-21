"""The organization activity CSV shares record exports' task, limits and file lifetime."""

import csv
import hashlib
from collections.abc import Iterator
from datetime import datetime, timedelta
from io import StringIO

import pytest
from activity_csv import PATH, ask, download
from org_world import build_world, post

from iki_server.audit import log
from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import clock
from iki_server.entities import record_exports
from iki_server.entities.models import RecordExport
from iki_server.org import holds
from iki_server.org.models import OrgRole, OrgRoleAssignment
from iki_server.tasks.runner import Runner

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("s3")]


def test_pending_csvs_share_the_limit_and_reuse_a_recent_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world()
    auditor = world.browser("auditor")
    log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    auditor.cookies["iki_time_zone"] = "Europe/London"
    first = ask(auditor)
    assert ask(auditor, tz="Europe/London") == first
    second = ask(auditor, tz="Asia/Tokyo")
    assert second != first
    assert auditor.get(first).context["activity_export"].state == "queued"
    assert auditor.get(first + "download/").status_code == 409
    RecordExport.objects.update(created_at=clock.now() - timedelta(seconds=61))
    third = ask(auditor)
    assert third != first and ask(auditor) == third
    assert post(auditor, PATH + "?tz=UTC").status_code == 429
    assert AuditEvent.objects.filter(action="audit.export_requested").count() == 3
    assert Runner(queues=["default"]).run_ready() == 3
    assert RecordExport.objects.filter(state="ready").count() == 3
    assert ask(auditor) != third


def test_activity_files_require_the_requesting_auditor(monkeypatch: pytest.MonkeyPatch) -> None:
    world = build_world()
    auditor = world.browser("auditor")
    by = world.users["auditor"]
    log.record("project.created", project=world.project)
    ready = ask(auditor)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    pending = ask(auditor)
    OrgRoleAssignment.objects.create(user=world.users["admin"], role=OrgRole.AUDITOR)
    another = world.browser("admin")
    assert not record_exports.theirs(by).exists()
    for url in (ready, ready + "download/"):
        assert another.get(url).status_code == 404
    OrgRoleAssignment.objects.filter(user=by, role=OrgRole.AUDITOR).delete()
    assert auditor.get(ready).status_code == 403
    assert auditor.get(ready + "download/").status_code == 403
    assert Runner(queues=["default"]).run_ready() == 1
    failed = RecordExport.objects.get(background=True)
    assert failed.state == "failed" and "Auditor" in failed.error
    assert str(failed.pk) in pending


def test_only_projects_in_the_file_hold_it_past_expiry() -> None:
    world = build_world()
    by = world.users["org_admin"]
    auditor = world.browser("auditor")
    log.record("project.created", project=world.project)
    first = ask(auditor)
    log.record(
        "entities.exported", data={"projects": [str(world.archived.pk), str(world.project.pk)]}
    )
    second = ask(auditor)
    made = auditor.get(first).context["activity_export"]
    assert made.projects == [world.project.pk]
    assert made.expires_at == made.finished_at + timedelta(days=7)
    hold = holds.place(by, world.archived, "Keep these records.")
    assert not auditor.get(second).context["export_held"]
    RecordExport.objects.update(expires_at=clock.now() - timedelta(seconds=1))
    assert record_exports.expire() == 1
    assert auditor.get(first).context["activity_export"].state == "expired"
    assert auditor.get(first + "download/").status_code == 409
    assert auditor.get(second).context["export_held"]
    download(auditor, second)
    holds.release(by, hold, reason="Review complete.")
    assert record_exports.expire() == 1


def test_worker_uses_the_request_time_and_records_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    world = build_world()
    auditor = world.browser("auditor")
    event = log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    url = ask(auditor, action=event.action)
    requested = AuditEvent.objects.get(action="audit.export_requested")
    later = log.record(event.action, project=world.project)
    assert Runner(queues=["default"]).run_ready() == 1
    ready = AuditEvent.objects.get(action="audit.export_ready")
    data = download(auditor, url)
    [row] = csv.DictReader(StringIO(data.decode()))
    assert row["Event ID"] == str(event.pk)
    assert row["Recorded through (UTC)"] == requested.data["through"] == ready.data["through"]
    assert row["Snapshot (UTC)"] == ready.data["snapshot"]
    assert (
        datetime.fromisoformat(ready.data["through"])
        < later.occurred_at
        <= datetime.fromisoformat(ready.data["snapshot"])
    )
    assert ready.data["count"] == 1 and ready.data["size"] == len(data)
    assert ready.data["sha256"] == hashlib.sha256(data).hexdigest()
    downloaded = AuditEvent.objects.get(action="audit.exported")
    assert downloaded.data == ready.data
    for action in (requested, ready, downloaded):
        assert action.actor == world.users["auditor"] and action.via == "web"
        assert action.target_id in url


@pytest.mark.django_db(transaction=True)
def test_a_writer_committing_between_the_snapshot_and_the_csv_reads_is_excluded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import connection, transaction
    from django.db.models import QuerySet

    from iki_server.audit import exports
    from iki_server.audit.filters import FilterForm, filtered
    from iki_server.entities import services
    from iki_server.entities.models import Revision

    world = build_world()
    auditor = world.browser("auditor")
    early = log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    inserted, finish = Event(), Event()

    def writer() -> None:
        try:
            with transaction.atomic():
                services.create(
                    world.users["editor"],
                    "acme/protein.Protein",
                    world.project,
                    {"name": "Late", "sequence": "MKV"},
                )
                log.record("project.updated", project=world.project)
                inserted.set()
                assert finish.wait(30)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        done = pool.submit(writer)
        try:
            assert inserted.wait(30)
            url = ask(auditor, project=str(world.project.pk))

            def after_commit(form: FilterForm) -> tuple[QuerySet[AuditEvent], QuerySet[Revision]]:
                finish.set()
                done.result(timeout=30)
                return filtered(form)

            with monkeypatch.context() as patch:
                patch.setattr(exports, "filtered", after_commit)
                assert Runner(queues=["default"]).run_ready() == 1
        finally:
            finish.set()
    late = AuditEvent.objects.get(action="project.updated")
    changes = Revision.objects.filter(entity__owner_project=world.project)
    assert changes.exists()
    cutoff = RecordExport.objects.get().created_at
    assert late.occurred_at <= cutoff and not changes.filter(created_at__gt=cutoff).exists()
    rows = list(csv.DictReader(StringIO(download(auditor, url).decode())))
    assert {r["Event ID"] for r in rows} == {str(early.pk)}
    later = ask(auditor, project=str(world.project.pk))
    assert Runner(queues=["default"]).run_ready() == 1
    after = csv.DictReader(StringIO(download(auditor, later).decode()))
    ids = {r["Event ID"] for r in after}
    assert {str(late.pk), *(str(change.pk) for change in changes)} <= ids


def test_activity_memory_stays_bounded_as_parts_accumulate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sample the Python heap at the same point in successive 8 MiB uploads."""
    import tracemalloc

    from iki_server.files import storage

    world = build_world()
    for _ in range(10):
        AuditEvent.objects.bulk_create(
            [
                AuditEvent(
                    action="project.created",
                    via="system",
                    project=world.project,
                    data={"note": "x" * 4096},
                )
                for _ in range(1000)
            ]
        )
    auditor = world.browser("auditor")
    url = ask(auditor, action="project.created")
    samples = []
    original = storage.upload_part

    def measure(key: str, multipart_id: str, number: int, body: bytes) -> str:
        assert len(body) <= storage.READ_CHUNK
        if len(body) == storage.READ_CHUNK:
            samples.append(tracemalloc.get_traced_memory()[0])
        return original(key, multipart_id, number, body)

    monkeypatch.setattr(storage, "upload_part", measure)
    tracemalloc.start()
    try:
        assert Runner(queues=["default"]).run_ready() == 1
    finally:
        tracemalloc.stop()
    made = auditor.get(url).context["activity_export"]
    assert made.done == 10_000 and made.state == "ready"
    assert len(samples) >= 5
    # Allow a cursor batch and allocation noise, never another part per upload.
    assert max(samples) - min(samples) < storage.READ_CHUNK, samples
    assert max(samples) < made.size, samples
    print("Activity CSV bytes, traced heap per full part", made.size, samples)  # noqa: T201 - measured memory on the test runner


def test_an_ended_attempt_releases_its_pins_and_unfinished_transfer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.tasks import TaskResultStatus

    from iki_server.audit.models import ActivityBatch
    from iki_server.files import storage
    from iki_server.tasks.models import TaskRecord

    world = build_world()
    auditor = world.browser("auditor")
    event = log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    ask(auditor)
    made = RecordExport.objects.get()
    task = TaskRecord.objects.get(pk=made.writer["task"])
    key = storage.record_export_key(made.pk)
    upload = storage.start_multipart(key)
    storage.upload_part(key, upload, 1, b"interrupted")
    made.writer["upload"] = upload
    made.state = "writing"
    made.save(update_fields=["writer", "state"])
    batch = ActivityBatch.objects.create(export=made, position=0, events=[event.pk], revisions=[])
    assert record_exports.interrupted() == 0
    assert storage.uploaded_parts(key, upload)
    task.status = TaskResultStatus.FAILED
    task.finished_at = clock.now()
    task.attempts = task.max_attempts
    task.save(update_fields=["status", "finished_at", "attempts"])
    assert record_exports.interrupted() == 1
    made.refresh_from_db()
    assert made.state == "failed" and "upload" not in made.writer
    assert not ActivityBatch.objects.filter(pk=batch.pk).exists()
    assert (
        not storage.client()
        .list_multipart_uploads(Bucket=storage.bucket(), Prefix=key)
        .get("Uploads")
    )


@pytest.mark.parametrize("already_gone", [True, False])
def test_redelivery_aborts_the_previous_attempt_before_starting_another(
    monkeypatch: pytest.MonkeyPatch, already_gone: bool
) -> None:
    from iki_server.audit.models import ActivityBatch
    from iki_server.files import storage

    world = build_world()
    auditor = world.browser("auditor")
    event = log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    url = ask(auditor)
    made = RecordExport.objects.get()
    key = storage.record_export_key(made.pk)
    previous = storage.start_multipart(key)
    storage.upload_part(key, previous, 1, b"old")
    if already_gone:
        storage.abort_multipart(key, previous)
    made.writer["upload"] = previous
    made.state = "writing"
    made.save(update_fields=["writer", "state"])
    ActivityBatch.objects.create(export=made, position=0, events=[event.pk], revisions=[])
    original = storage.start_multipart

    def check_start(key: str, *, media_type: str = "") -> str:
        assert not ActivityBatch.objects.filter(export=made).exists()
        assert (
            not storage.client()
            .list_multipart_uploads(Bucket=storage.bucket(), Prefix=key)
            .get("Uploads")
        )
        return original(key, media_type=media_type)

    monkeypatch.setattr(storage, "start_multipart", check_start)
    assert Runner(queues=["default"]).run_ready() == 1
    assert str(event.pk).encode() in download(auditor, url)
    assert not ActivityBatch.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_a_slow_writer_holds_no_transaction_and_maintenance_leaves_it_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connection

    from iki_server.audit.models import ActivityBatch
    from iki_server.files import storage

    world = build_world()
    auditor = world.browser("auditor")
    event = log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    url = ask(auditor, action=event.action)
    original = storage.upload_part

    def inspect(upload_id: str) -> None:
        try:
            assert RecordExport.objects.get().writer["upload"] == upload_id
            assert ActivityBatch.objects.get().events == [event.pk]
            assert record_exports.interrupted() == 0
        finally:
            connection.close()

    def send(key: str, multipart_id: str, number: int, body: bytes) -> str:
        assert connection.get_autocommit() and not connection.in_atomic_block
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(inspect, multipart_id).result(timeout=15)
        return original(key, multipart_id, number, body)

    monkeypatch.setattr(storage, "upload_part", send)
    assert Runner(queues=["default"]).run_ready() == 1
    assert str(event.pk).encode() in download(auditor, url)
    assert not ActivityBatch.objects.exists()


def test_permission_lost_during_upload_keeps_the_file_private(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iki_server.audit.models import ActivityBatch
    from iki_server.files import storage

    world = build_world()
    auditor = world.browser("auditor")
    log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    ask(auditor)
    original = storage.upload_part

    def revoke(key: str, multipart_id: str, number: int, body: bytes) -> str:
        OrgRoleAssignment.objects.filter(role=OrgRole.AUDITOR).delete()
        return original(key, multipart_id, number, body)

    monkeypatch.setattr(storage, "upload_part", revoke)
    assert Runner(queues=["default"]).run_ready() == 1
    made = RecordExport.objects.get()
    assert made.state == "failed" and "Auditor" in made.error
    assert not ActivityBatch.objects.exists()
    assert not storage.exists(storage.record_export_key(made.pk))
    assert not AuditEvent.objects.filter(action="audit.export_ready").exists()


def test_a_missing_row_forces_a_fresh_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    from uuid import uuid4

    from iki_server.audit import export_batches
    from iki_server.audit.models import ActivityBatch
    from iki_server.tasks.models import TaskRecord

    world = build_world()
    auditor = world.browser("auditor")
    event = log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    url = ask(auditor, action=event.action)
    original = export_batches.read

    def missing(made: RecordExport, pages: int) -> Iterator[AuditEvent]:
        ActivityBatch.objects.filter(export=made).update(events=[uuid4()])
        yield from original(made, pages)

    with monkeypatch.context() as patch:
        patch.setattr(export_batches, "read", missing)
        assert Runner(queues=["default"]).run_ready() == 1
    assert not ActivityBatch.objects.exists()
    assert not AuditEvent.objects.filter(action="audit.export_ready").exists()
    task = TaskRecord.objects.get(pk=RecordExport.objects.get().writer["task"])
    assert task.attempts == 1 and task.errors
    task.run_after = clock.now()
    task.save(update_fields=["run_after"])
    assert Runner(queues=["default"]).run_ready() == 1
    assert str(event.pk).encode() in download(auditor, url)


def test_a_part_timeout_names_the_file_store_and_keeps_no_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iki_server.audit.models import ActivityBatch
    from iki_server.files import storage

    world = build_world()
    auditor = world.browser("auditor")
    log.record("project.created", project=world.project)

    def timeout(key: str, multipart_id: str, number: int, body: bytes) -> str:
        raise TimeoutError

    monkeypatch.setattr(storage, "upload_part", timeout)
    url = ask(auditor)
    made = auditor.get(url).context["activity_export"]
    assert made.state == "failed" and "file store did not respond in time" in made.error
    assert not ActivityBatch.objects.exists()
    assert not storage.exists(storage.record_export_key(made.pk))


def test_a_rolled_back_ready_event_releases_the_unpublished_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    from iki_server.audit.models import ActivityBatch
    from iki_server.files import storage

    world = build_world()
    auditor = world.browser("auditor")
    log.record("project.created", project=world.project)
    original = log.record
    stored = []

    def record(action: str, **kwargs: Any) -> AuditEvent:
        event = original(action, **kwargs)
        if action == "audit.export_ready":
            stored.append(storage.exists(storage.record_export_key(kwargs["target"].pk)))
            raise RuntimeError("publication interrupted")
        return event

    monkeypatch.setattr(log, "record", record)
    url = ask(auditor)
    made = auditor.get(url).context["activity_export"]
    assert stored == [True]
    assert made.error == (
        "Something went wrong while writing the file. Export again, "
        "and tell your administrator if it keeps failing."
    )
    assert made.state == "failed" and "upload" not in made.writer
    assert not AuditEvent.objects.filter(action="audit.export_ready").exists()
    assert not ActivityBatch.objects.exists()
    assert not storage.exists(storage.record_export_key(made.pk))


def test_failed_writes_free_their_places_before_the_store_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iki_server.audit.models import ActivityBatch
    from iki_server.files import storage
    from iki_server.tasks.models import TaskRecord

    world = build_world()
    auditor = world.browser("auditor")
    log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    monkeypatch.setattr(record_exports, "MOST_WAITING", 2)
    first = ask(auditor)
    ask(auditor, action="project.created")
    TaskRecord.objects.filter(
        pk__in=[made.writer["task"] for made in RecordExport.objects.all()]
    ).update(
        attempts=record_exports.ATTEMPTS - 1,
        worker_ids=["previous"] * (record_exports.ATTEMPTS - 1),
    )

    def timeout(key: str, multipart_id: str, number: int, body: bytes) -> str:
        raise TimeoutError

    abort = storage.abort_multipart
    blocked: set[str] = set()

    def unavailable(key: str, multipart_id: str) -> None:
        made = RecordExport.objects.get(writer__upload=multipart_id)
        assert made.state == "failed"
        assert not ActivityBatch.objects.filter(export=made).exists()
        blocked.add(multipart_id)
        raise ConnectionError

    with monkeypatch.context() as patch:
        patch.setattr(storage, "upload_part", timeout)
        patch.setattr(storage, "abort_multipart", unavailable)
        assert Runner(queues=["default"]).run_ready() == 2
        assert len(blocked) == 2
        assert RecordExport.objects.filter(state="failed", writer__has_key="upload").count() == 2
        page = auditor.get(first)
        assert "The file store did not respond in time." in page.text
        assert ask(auditor) != first
        ask(auditor, action="project.created")
    assert not ActivityBatch.objects.exists()

    # One abort still fails. The next succeeds in the same maintenance pass.
    attempted: list[str] = []

    def recovering(key: str, multipart_id: str) -> None:
        attempted.append(multipart_id)
        if len(attempted) == 1:
            raise ConnectionError
        abort(key, multipart_id)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "abort_multipart", recovering)
        record_exports.interrupted()
    assert set(attempted) == blocked
    assert RecordExport.objects.get(writer__has_key="upload").writer["upload"] == attempted[0]
    record_exports.interrupted()
    assert not RecordExport.objects.filter(writer__has_key="upload").exists()
    assert (
        not storage.client()
        .list_multipart_uploads(Bucket=storage.bucket(), Prefix=storage.record_export_key(""))
        .get("Uploads")
    )

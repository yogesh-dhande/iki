"""The organization activity CSV shares record exports' task, limits and file lifetime."""

import csv
import hashlib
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

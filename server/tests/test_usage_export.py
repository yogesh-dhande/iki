import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from api_client import problem
from django.core.management import call_command
from django.db import ProgrammingError, connection, transaction
from django.test import Client, override_settings
from django.utils import timezone
from org_world import World, build_world
from test_oauth import basic, bearer, form_post
from test_workers import queued

from iki_server.accounts import service_accounts
from iki_server.audit.models import AuditEvent
from iki_server.core.models import UsageJournal, UsagePage, UsageRevision, UsageStorageOpening
from iki_server.oauth import services
from iki_server.org.models import OrgRole
from iki_server.org.services import set_org_roles
from iki_server.runs import launches
from iki_server.runs.models import Job, JobState, LaunchState, SlurmJob, UsagePendingAttempt, Worker
from iki_server.usage import attempts, execution, journal, storage


def sample(day: str, size: int | None = None) -> dict[str, object]:
    return {
        "kind": "storage",
        "id": f"storage:{day}",
        "day": day,
        "bucket_bytes": size,
        "database_bytes": 0,
    }


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def stream() -> UsageJournal:
    row, _ = UsageJournal.objects.get_or_create(pk=1)
    return row


@pytest.mark.django_db(transaction=True)
def test_pages_keep_their_boundaries_while_writers_commit(stream: UsageJournal) -> None:
    start, later = sample("2025-01-01"), sample("2025-01-02")
    assert journal.read()["records"] == []
    assert journal.append([start]) == 1
    first = journal.read()
    caught_up = journal.read(first["next_cursor"])
    assert caught_up["cursor"] == caught_up["next_cursor"]
    assert caught_up["records"] == []
    ready = Barrier(2)

    def publish(item: dict[str, object]) -> int:
        try:
            ready.wait(timeout=10)
            return journal.append([item])
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = [workers.submit(publish, item) for item in [later, sample("2025-01-03")]]
        assert [future.result(timeout=20) for future in pending] == [1, 1]
    assert journal.read() == first
    second = journal.read(first["next_cursor"])
    third = journal.read(second["next_cursor"])
    assert {page["records"][0]["day"] for page in [second, third]} == {"2025-01-02", "2025-01-03"}
    assert journal.read(first["next_cursor"]) == second
    assert journal.read(third["next_cursor"])["next_cursor"] == third["next_cursor"]


@pytest.mark.django_db
def test_revisions_and_retractions_preserve_published_pages(stream: UsageJournal) -> None:
    original = sample("2025-01-01")
    assert journal.append([original]) == 1
    first = journal.read()
    assert journal.append([original]) == 0
    assert journal.append([{**original, "bucket_bytes": 0}]) == 1
    correction = journal.read(first["next_cursor"])
    void = {"id": original["id"], "kind": "storage", "void": True}
    assert journal.append([void]) == 1
    last = journal.read(correction["next_cursor"])
    assert first["records"] == [{**original, "revision": 1}]
    assert correction["records"] == [{**original, "bucket_bytes": 0, "revision": 2}]
    assert last["records"] == [{**void, "revision": 3}]
    assert journal.append([void]) == 0
    assert journal.read() == first
    with pytest.raises(ValueError, match="earlier revision"):
        journal.append([{**void, "id": "storage:2025-01-02"}])
    with pytest.raises(ProgrammingError, match="append-only"), transaction.atomic():
        UsageRevision.objects.update(fact={})
    with pytest.raises(ProgrammingError, match="append-only"), transaction.atomic():
        UsagePage.objects.all().update(previous="rewritten")


def operator_token(world: World, scope: str, *, operator: bool) -> str:
    admin = world.users["org_admin"]
    scope_label = "usage" if scope == "usage:read" else "general"
    role_label = "operator" if operator else "member"
    account = service_accounts.create(f"{scope_label} export {role_label}", "", by=admin)
    if operator:
        set_org_roles(account, {OrgRole.AUDITOR}, by=admin)
    credential = services.create_credential(account, "Usage reader", [scope], by=admin)
    response = form_post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": scope},
        Authorization=basic(credential.client.client_id, credential.secret),
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


@pytest.mark.django_db
def test_export_requires_a_deployment_role_and_narrow_scope(
    world: World, stream: UsageJournal
) -> None:
    assert Client().get("/api/v1/usage", secure=True).status_code == 401
    client = Client()
    client.force_login(world.users["org_admin"])
    assert client.get("/api/v1/usage", secure=True).status_code == 401
    problem(
        bearer(operator_token(world, "read", operator=True), "GET", "/usage"),
        403,
        "insufficient_scope",
    )
    assert (
        bearer(operator_token(world, "usage:read", operator=False), "GET", "/usage").status_code
        == 403
    )

    token = operator_token(world, "usage:read", operator=True)
    journal.append([sample("2025-01-01", 0)])
    response = bearer(token, "GET", "/usage")
    assert response.status_code == 200, response.content
    assert response.json() == journal.read()
    assert response["Cache-Control"] == "private, no-store"
    problem(bearer(token, "GET", "/usage?cursor=expired"), 410, "usage_cursor_unavailable")
    assert bearer(token, "GET", "/projects").json()["items"] == []


@pytest.mark.django_db
def test_attempts_use_the_execution_span_and_pinned_allocation(
    world: World, stream: UsageJournal
) -> None:
    run = queued(world)
    job = Job.objects.get(run_id=run["id"])
    now = timezone.now()
    launch, _ = launches.create(
        template="operator-private-pool",
        provisioner="kubernetes",
        environment="private.environment",
        plugin_sha="a" * 40,
        image="private.example/image",
        namespace="private-namespace",
        once=True,
        allocation={"cpu": 2.25, "memory": 3 * 2**30, "gpu_count": 1},
    )
    launch.state = LaunchState.ENDED
    launch.ended_at = now - timedelta(seconds=1)
    launch.ended_reason = "node_loss"
    launch.save(update_fields=["state", "ended_at", "ended_reason"])
    worker = Worker.objects.create(
        name="private-machine",
        tier="container",
        launch=launch,
        version="test",
    )
    job.tier = "container"
    job.worker = worker
    job.started_at = now - timedelta(seconds=90)
    job.save(update_fields=["tier", "worker", "started_at"])
    began = now - timedelta(seconds=60)
    ended = now - timedelta(seconds=2)

    def microseconds(value: datetime) -> int:
        return (value - execution.EPOCH) // timedelta(microseconds=1)

    execution.note(job, execution.Span(microseconds(began), microseconds(ended), None))
    # A later worker message cannot change an already recorded process interval.
    execution.note(job, execution.Span(microseconds(began), microseconds(now), 7))
    job.error = {"code": "worker_lost", "message": "private result or subject name"}
    job.finished_at = now
    job.state = JobState.INTERRUPTED
    job.save(update_fields=["state", "finished_at", "error"])
    retry = Job.objects.create(
        run_id=job.run_id,
        attempt=2,
        state=JobState.CANCELLED,
        tier=job.tier,
        project_id=job.project_id,
        environment=job.environment,
        finished_at=now,
    )
    Job.objects.create(
        run_id=job.run_id,
        attempt=3,
        state=JobState.SUCCEEDED,
        tier=job.tier,
        project_id=job.project_id,
        environment=job.environment,
        finished_at=now,
        packed_into=job,
    )

    assert attempts.collect() == 2
    exported = journal.read()["records"]
    facts = {fact["id"]: fact for fact in exported}
    assert facts[str(job.pk)] == {
        "id": str(job.pk),
        "run_id": str(job.run_id),
        "revision": 1,
        "kind": "attempt",
        "retry_of": None,
        "pool": "managed",
        "pool_id": facts[str(job.pk)]["pool_id"],
        "cpu_millis": 2250,
        "memory_bytes": 3 * 2**30,
        "gpus": 1,
        "start": began.isoformat().replace("+00:00", "Z"),
        "end": ended.isoformat().replace("+00:00", "Z"),
        "outcome": "failed",
        "failure_reason": "node_loss",
    }
    assert facts[str(retry.pk)]["retry_of"] == str(job.pk)
    assert facts[str(retry.pk)]["start"] is None
    assert "private" not in json.dumps(exported)
    assert not UsagePendingAttempt.objects.exists()


@pytest.mark.django_db
def test_late_slurm_accounting_publishes_only_when_the_allocation_is_known(
    world: World, stream: UsageJournal
) -> None:
    run = queued(world)
    now = timezone.now()
    job = Job.objects.get(run_id=run["id"])
    job.tier = "container"
    job.state = JobState.INTERRUPTED
    job.started_at = now - timedelta(minutes=3)
    job.finished_at = now
    job.save(update_fields=["tier", "state", "started_at", "finished_at"])
    placed = SlurmJob.objects.create(
        job=job,
        cluster="private-cluster",
        partition="private-partition",
        account="private-account",
        state="PREEMPTED",
        started_at=now - timedelta(seconds=35),
        ended_at=now,
    )
    assert attempts.collect() == 0
    assert UsagePendingAttempt.objects.get(pk=job.pk).checked_at is not None
    assert journal.read()["records"] == []

    placed.usage = {"alloc": {"cpu": 2, "memory": 2**30, "gpu_count": 0}}
    placed.save(update_fields=["usage"])
    assert attempts.collect() == 1
    (fact,) = journal.read()["records"]
    assert (fact["pool"], fact["cpu_millis"], fact["failure_reason"]) == (
        "self_hosted",
        2000,
        "preemption",
    )
    assert "private" not in json.dumps(fact)


@pytest.mark.django_db
def test_storage_check_includes_the_opening_window_and_each_unpublished_day(
    stream: UsageJournal,
) -> None:
    now = timezone.now().replace(hour=0, minute=0, second=0) - timedelta(days=2)
    stream.opened_on = now.date()
    stream.save(update_fields=["opened_on"])
    assert UsageJournal.objects.filter(storage.due(now)).exists()
    UsageStorageOpening.objects.create(day=now.date())
    assert not UsageJournal.objects.filter(storage.due(now)).exists()
    tomorrow = now + timedelta(days=1, hours=1)
    assert UsageJournal.objects.filter(storage.due(tomorrow)).exists()
    assert storage.publish(tomorrow.date()) == 1
    assert not UsageJournal.objects.filter(storage.due(tomorrow)).exists()
    assert UsageJournal.objects.filter(storage.due(tomorrow + timedelta(days=1))).exists()


@pytest.mark.django_db
def test_storage_waits_for_day_end_and_keeps_missing_measurements(
    stream: UsageJournal,
) -> None:
    stream.opened_on = date(2025, 1, 1)
    stream.save(update_fields=["opened_on"])
    UsageStorageOpening.objects.create(
        day=stream.opened_on, sampled_at=timezone.now(), bucket_bytes=0, database_bytes=105
    )
    assert storage.publish(stream.opened_on) == 0
    assert storage.publish(date(2025, 1, 3)) == 2
    assert storage.publish(date(2025, 1, 3)) == 0
    first, second = journal.read()["records"]
    assert (first["bucket_bytes"], first["database_bytes"]) == (0, 105)
    assert (second["bucket_bytes"], second["database_bytes"]) == (None, None)


@override_settings(IKI_FILES_PREFIX="installation")
def test_storage_counts_versions_but_leaves_out_staged_uploads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        storage,
        "_sizes",
        lambda prefix: [
            (prefix + "blobs/a", 5),
            (prefix + "blobs/a", 2),
            ("different-installation/blobs/a", 100),
            (prefix + "uploads/pending", 20),
        ],
    )
    assert storage._bucket_bytes() == 7


@pytest.mark.django_db
def test_an_operator_can_reconcile_a_missing_measurement(
    stream: UsageJournal, tmp_path: Path
) -> None:
    original = sample("2025-01-01")
    journal.append([original])
    revised = {**original, "bucket_bytes": 1024}
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(revised), encoding="utf-8")
    for _ in range(2):
        call_command("record_usage_revision", str(path), operator="operator", reason="Inventory")
    first = journal.read()
    assert journal.read(first["next_cursor"])["records"] == [{**revised, "revision": 2}]
    event = AuditEvent.objects.get(action="usage.reconciled")
    assert event.actor_label == "operator"
    assert event.data["reason"] == "Inventory"

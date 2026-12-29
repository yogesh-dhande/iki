"""A receipt store can stall while a worker report or email holds row locks."""

import socket
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any
from uuid import UUID

import pytest
from django.core import mail
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone
from org_world import build_world
from structlog.testing import capture_logs
from test_notifications import email_on, inbox, send_emails
from test_run_batches import batch, output
from test_workers import worker

from iki_server.core import recovery_mode, recovery_receipts, recovery_reconcile
from iki_server.core.models import RecoveryKind, RecoveryOutcome
from iki_server.files import storage
from iki_server.org import services as org
from iki_server.org.models import ProjectRole
from iki_server.runs import queue
from iki_server.runs.models import ActionRun, Job, RunOutput, Worker

__all__ = ["email_on"]
pytestmark = pytest.mark.django_db(transaction=True)


@contextmanager
def unavailable(*, stall: bool) -> Iterator[socket.socket]:
    """A loopback port that either refuses connections or receives them and stays silent."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        if stall:
            sock.listen(100)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        with override_settings(IKI_FILES_ENDPOINT_URL=url):
            storage.reset()
            try:
                yield sock
            finally:
                storage.reset()


def connections(sock: socket.socket) -> int:
    sock.setblocking(False)
    count = 0
    while True:
        try:
            client, _ = sock.accept()
        except BlockingIOError:
            return count
        client.close()
        count += 1


def lease_pack(size: int) -> tuple[Worker, Job, UUID]:
    world = build_world()
    batch(world, size)
    worker(world)
    pod = Worker.objects.get()
    leased = queue.lease(pod)
    assert leased is not None
    job, inputs = leased
    assert len(inputs["pack"]) == size
    assert job.lease_token is not None
    return pod, job, job.lease_token


def available_rows(cursor: Any) -> tuple[int, int]:
    cursor.execute("SELECT id FROM iki_job FOR UPDATE SKIP LOCKED")
    jobs = len(cursor.fetchall())
    cursor.execute("SELECT id FROM iki_action_run FOR UPDATE SKIP LOCKED")
    return jobs, len(cursor.fetchall())


@pytest.mark.parametrize("backend", ["s3", "gcs"])
def test_each_attempt_keeps_its_own_receipt_across_a_rollback(
    request: pytest.FixtureRequest, backend: str
) -> None:
    request.getfixturevalue(backend)
    pod, job, token = lease_pack(3)
    with transaction.atomic():
        queue.complete(pod, job.pk, token, output())
        transaction.set_rollback(True)
    assert not RunOutput.objects.exists()
    for pk in Job.objects.values_list("pk", flat=True):
        receipt = recovery_receipts.read(storage.recovery_receipt_key(RecoveryKind.JOB, pk, "done"))
        assert receipt is not None and receipt.object_id == pk
        assert receipt.reference == "worker completion"


@pytest.mark.usefixtures("s3")
def test_a_hundred_runs_share_one_deadline_while_their_rows_are_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pod, job, token = lease_pack(100)
    put = storage.put_recovery_receipt
    samples: list[tuple[int, int]] = []
    started: list[float] = []
    finished: list[float] = []

    with closing(connection.copy()) as other, other.cursor() as cursor:
        assert available_rows(cursor) == (100, 100)

        def observe(key: str, document: bytes) -> None:
            samples.append(available_rows(cursor))
            started.append(time.monotonic())
            try:
                put(key, document)
            finally:
                finished.append(time.monotonic())

        monkeypatch.setattr(storage, "put_recovery_receipt", observe)
        with unavailable(stall=True) as sock, capture_logs() as logs:
            before = time.monotonic()
            queue.complete(pod, job.pk, token, output(metrics={"proteins": 100}))
            assert available_rows(cursor) == (100, 100)
            assert time.monotonic() - before < 60
            assert connections(sock) == len(samples)

    assert 1 <= len(samples) <= 3
    assert samples == [(0, 0)] * len(samples)
    assert finished[-1] - started[0] < 6
    warnings = [entry for entry in logs if entry["event"] == "recovery_receipt_unavailable"]
    assert len(warnings) == len(samples) + 1
    assert warnings[0]["object_id"] == str(job.pk)
    assert warnings[-1]["job_id"] == str(job.pk)
    assert warnings[-1]["skipped"] == 100 - len(samples)
    assert ActionRun.objects.filter(status="succeeded").count() == 100
    assert RunOutput.objects.values("run_id").distinct().count() == RunOutput.objects.count() == 100


@pytest.mark.usefixtures("s3")
def test_a_refused_failure_report_shares_the_deadline_and_leaves_recovery_unresolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pod, job, token = lease_pack(3)
    now = 0.0
    monkeypatch.setattr(recovery_receipts, "monotonic", lambda: now)
    put = storage.put_recovery_receipt

    def refuse(key: str, document: bytes) -> None:
        nonlocal now
        now += recovery_receipts.REPORT_SECONDS / 2
        put(key, document)

    monkeypatch.setattr(storage, "put_recovery_receipt", refuse)
    with transaction.atomic(), unavailable(stall=False), capture_logs() as logs:
        queue.fail(pod, job.pk, token, "failed", "ValueError")
        assert ActionRun.objects.filter(status="failed").count() == 3
        transaction.set_rollback(True)
    warnings = [entry for entry in logs if entry["event"] == "recovery_receipt_unavailable"]
    assert [entry["error_type"] for entry in warnings] == [
        "EndpointConnectionError",
        "EndpointConnectionError",
        "DeadlineExceeded",
    ]
    assert warnings[-1]["skipped"] == 1
    session = recovery_mode.enable(
        restored_at=timezone.now(), explanation="Restored", operator="Operator"
    )
    recovery_reconcile.reconcile(operator="Operator", explanation="Check receipts")
    item = session.items.get(kind=RecoveryKind.JOB, object_id=job.pk)
    assert item.outcome == RecoveryOutcome.UNRESOLVED


@pytest.mark.parametrize("backend", ["s3", "gcs"])
@pytest.mark.usefixtures("email_on")
def test_an_email_waits_for_a_single_receipt_attempt(
    request: pytest.FixtureRequest, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Count just the receipt upload. The GCS tracing extension can also open
    # an independent connection to read bucket metadata in a background thread.
    monkeypatch.setenv("DISABLE_GCS_PYTHON_CLIENT_OTEL_BUCKET_METADATA", "true")
    request.getfixturevalue(backend)
    world = build_world()
    org.grant_project_role(
        world.project, ProjectRole.EDITOR, user=world.users["outsider"], by=world.users["admin"]
    )
    with unavailable(stall=True) as sock, capture_logs() as logs:
        before = time.monotonic()
        assert send_emails() == 1
        assert time.monotonic() - before < 5
        assert connections(sock) == 1
    (note,) = inbox(world, "outsider")
    assert note.emailed_at is not None
    assert len(mail.outbox) == 1
    (warning,) = [entry for entry in logs if entry["event"] == "recovery_receipt_unavailable"]
    assert warning["kind"] == RecoveryKind.EMAIL
    assert warning["object_id"] == str(note.pk)

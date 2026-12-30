"""The operator's pause composes with read-only mode and leaves export tasks available."""

from datetime import timedelta
from io import StringIO
from uuid import uuid4

import pytest
from api_client import Api, problem
from deploy.installer.upgrade import EXPIRE_RESTORED_LEASES
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from org_world import build_world
from test_bundle_exports import made, run_tasks
from test_run_results import output, weight
from test_workers import queued, worker

from iki_server.audit.models import AuditEvent
from iki_server.core.models import DeploymentMode
from iki_server.runs import queue
from iki_server.runs.models import Job, JobState
from iki_server.tasks.models import TaskRecord

pytestmark = pytest.mark.django_db
WHY = "Checking the restored deployment"


def enable() -> None:
    call_command("recovery_mode", "enable", "--reason", WHY, "--operator", "Operator")


def _switch(command: str, action: str) -> str:
    warnings = StringIO()
    call_command(command, action, operator="Operator", reason=WHY, stderr=warnings)
    return warnings.getvalue()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "command,code",
    [
        ("read_only_mode", "deployment_read_only"),
        ("recovery_mode", "deployment_recovery_mode"),
    ],
)
@pytest.mark.parametrize("outcome", ["complete", "fail"])
def test_a_write_window_preserves_the_attempt(command: str, code: str, outcome: str) -> None:
    world = build_world()
    run = queued(world)
    pod = worker(world)
    lease = pod.lease().json()
    job = Job.objects.get()
    assert pod.beat(lease, state="running").status_code == 200
    body = (
        {"output": output(updates=weight(run))} if outcome == "complete" else {"reason": "failed"}
    )
    assert "1 running job" in _switch(command, "enable")
    problem(pod.report(lease, outcome, **body), 409, code)

    # Move the pause and lease back together, past the original expiry.
    now = timezone.now()
    DeploymentMode.objects.update(worker_paused_at=now - timedelta(seconds=90))
    Job.objects.update(lease_expires_at=now - timedelta(seconds=50))
    watched = {str(job.pk): lease["job"]["lease_token"]}
    assert pod.post("/watch?wait=0", {"jobs": watched}).json() == {
        "cancel_requested": [],
        "stale": [],
    }
    made_up = {str(job.pk): str(uuid4())}
    assert pod.post("/watch?wait=0", {"jobs": made_up}).json()["stale"] == [str(job.pk)]
    _switch(command, "disable")
    job.refresh_from_db()
    assert job.lease_expires_at is not None and job.lease_expires_at > now + timedelta(seconds=39)
    assert queue.recover_expired() == 0
    answer = pod.report(lease, outcome, **body)
    assert answer.status_code == 200
    assert answer.json()["run_status"] == ("succeeded" if outcome == "complete" else "failed")
    problem(pod.report(lease, outcome, **body), 409, "stale_lease")
    assert Job.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_rollback_expires_the_restored_attempt_before_reopening() -> None:
    world = build_world()
    pod = worker(world)
    queued(world)
    lease = pod.lease().json()
    _switch("read_only_mode", "enable")
    with connection.cursor() as cursor:
        cursor.execute(EXPIRE_RESTORED_LEASES)
        expired = Job.objects.get().lease_expires_at
        cursor.execute(EXPIRE_RESTORED_LEASES)
    _switch("read_only_mode", "disable")
    job = Job.objects.get()
    assert job.lease_token is None and job.lease_expires_at == expired
    problem(pod.report(lease, "fail", reason="failed"), 409, "stale_lease")
    assert queue.recover_expired() == 1
    job.refresh_from_db()
    assert job.error and job.error["code"] == "worker_lost"


@pytest.mark.django_db(transaction=True)
def test_overlapping_windows_credit_a_live_lease_once() -> None:
    world = build_world()
    pod = worker(world)
    queued(world)
    queued(world)
    expired = pod.lease().json()
    live = pod.lease().json()
    now = timezone.now()
    deadline = now - timedelta(minutes=3)
    Job.objects.filter(pk=expired["job"]["id"]).update(lease_expires_at=deadline)
    assert "1 running job" in _switch("read_only_mode", "enable")
    DeploymentMode.objects.update(worker_paused_at=now - timedelta(seconds=90))
    Job.objects.filter(pk=live["job"]["id"]).update(lease_expires_at=now - timedelta(seconds=50))
    _switch("recovery_mode", "enable")
    _switch("read_only_mode", "disable")
    assert Job.objects.get(pk=live["job"]["id"]).lease_expires_at == now - timedelta(seconds=50)
    _switch("recovery_mode", "disable")
    expires = Job.objects.get(pk=live["job"]["id"]).lease_expires_at
    assert expires and timedelta(seconds=39) < expires - timezone.now() <= timedelta(seconds=40)
    assert Job.objects.get(pk=expired["job"]["id"]).lease_expires_at == deadline
    problem(pod.report(expired, "fail", reason="failed"), 409, "stale_lease")


@pytest.mark.django_db(transaction=True)
def test_worker_dispatch_and_reports_pause_until_recovery_ends() -> None:
    world = build_world()
    queued(world)
    first = worker(world)
    leased = first.lease()
    assert leased.status_code == 200
    queued(world)
    enable()
    problem(first.lease(), 409, "deployment_recovery_mode")
    problem(first.report(leased.json(), "complete", output={}), 409, "deployment_recovery_mode")
    assert Job.objects.filter(state=JobState.QUEUED).count() == 1

    call_command("recovery_mode", "disable", "--reason", "Checked", "--operator", "Operator")
    assert first.report(leased.json(), "complete", output={}).status_code == 200
    assert first.lease().status_code == 200


@pytest.mark.usefixtures("s3")
def test_recovery_leaves_reads_and_bundle_exports_available() -> None:
    world = build_world()
    row = made(world, {"sequence": "MKT", "name": "ABL1"})
    api = Api(world.browser("admin"))
    recovery_task = TaskRecord.objects.create(
        task_path="iki_server.runs.tasks.fire_trigger", queue_name="default"
    )
    enable()
    assert api.get(f"/entities/{row.hrid}").status_code == 200
    bundle = api.post(
        f"/projects/{world.project.pk}/bundles",
        {"entities": [row.hrid], "reason": "Recovery review"},
    )
    assert bundle.status_code == 202
    assert run_tasks() == 1
    assert api.get(f"/bundles/{bundle.json()['id']}").json()["state"] == "ready"
    recovery_task.refresh_from_db()
    assert recovery_task.attempts == 0


def test_audited_recovery_and_read_only_are_independent() -> None:
    world = build_world()
    api = Api(world.browser("admin"))
    payload = {
        "type": "acme/protein.Protein",
        "project": str(world.project.pk),
        "values": {"sequence": "MKT", "name": "ABL1"},
    }
    enable()
    enable()
    assert AuditEvent.objects.get(action="deployment.recovery_mode_enabled").data == {
        "operator": "Operator",
        "reason": WHY,
        "restored": False,
    }
    assert api.post("/entities", payload).status_code == 201
    call_command(
        "read_only_mode", "enable", "--reason", "Checking writes", "--operator", "Operator"
    )
    call_command("recovery_mode", "disable", "--reason", "Checked", "--operator", "Operator")
    event = AuditEvent.objects.get(action="deployment.recovery_mode_disabled")
    assert event.data == {"operator": "Operator", "reason": "Checked"}
    problem(api.post("/entities", payload), 409, "deployment_read_only")


@pytest.mark.usefixtures("s3")
@pytest.mark.django_db(transaction=True)
def test_reports_and_delivery_receipts_survive_a_database_rewind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import transaction
    from django.utils import timezone

    from iki_server.core import crypto, recovery_mode, recovery_reconcile
    from iki_server.core.models import RecoveryKind, RecoveryOutcome
    from iki_server.webhooks import sender, signing
    from iki_server.webhooks.models import Delivery, DeliveryStatus, Webhook
    from iki_server.webhooks.tasks import deliver

    world = build_world()
    queued(world)
    registered = worker(world)
    lease = registered.lease().json()
    job = Job.objects.get()
    hook = Webhook.objects.create(
        url="https://example.test/hook",
        events=["webhook.ping"],
        secret=crypto.encrypt(signing.new_secret()),
    )
    delivery = Delivery.objects.create(
        webhook=hook, message_id="msg_recovery", event="webhook.ping", payload={"type": "ping"}
    )
    sent = []

    def post(url: str, body: bytes, headers: dict[str, str]) -> sender.Result:
        sent.append(headers["webhook-id"])
        return sender.Result(204, "", 1)

    monkeypatch.setattr(sender, "post", post)
    deliver.enqueue(str(delivery.pk))
    with transaction.atomic():
        assert registered.report(lease, "complete", output={}).status_code == 200
        assert run_tasks() >= 1
        assert Delivery.objects.get(pk=delivery.pk).status == DeliveryStatus.SUCCEEDED
        transaction.set_rollback(True)

    job.refresh_from_db()
    delivery.refresh_from_db()
    assert job.state in (JobState.LEASED, JobState.STAGING)
    assert delivery.status == DeliveryStatus.PENDING
    session = recovery_mode.enable(restored_at=timezone.now(), explanation=WHY, operator="Operator")
    recovery_reconcile.reconcile(operator="Operator", explanation="Read durable receipts")
    checked = AuditEvent.objects.get(action="deployment.recovery_evidence_checked")
    assert checked.actor_label == "Operator"
    assert set(session.items.values_list("kind", "outcome")) == {
        (RecoveryKind.JOB, RecoveryOutcome.DONE),
        (RecoveryKind.WEBHOOK, RecoveryOutcome.DONE),
    }
    recovery_mode.disable(operator="Operator", explanation="Verified")
    job.refresh_from_db()
    delivery.refresh_from_db()
    assert job.state == JobState.REJECTED
    assert job.error and job.error["code"] == "recovery_replay_held"
    problem(registered.report(lease, "complete", output={}), 409, "stale_lease")
    event = AuditEvent.objects.get(action="run.ended", target_id=str(job.run_id))
    assert event.data["error_code"] == "recovery_replay_held"
    assert delivery.status == DeliveryStatus.SUCCEEDED
    assert registered.lease().status_code == 204
    assert run_tasks() == 1
    assert sent == ["msg_recovery"]


@pytest.mark.django_db(transaction=True)
def test_resume_requires_dispositions_and_releases_only_work_proven_safe() -> None:
    from django.utils import timezone

    from iki_server.core import recovery_mode, recovery_reconcile
    from iki_server.core.models import RecoveryOutcome

    world = build_world()
    queued(world)
    registered = worker(world)
    lease = registered.lease().json()
    first = Job.objects.get(pk=lease["job"]["id"])
    queued(world)
    second = Job.objects.exclude(pk=first.pk).get()
    session = recovery_mode.enable(restored_at=timezone.now(), explanation=WHY, operator="Operator")
    problem(registered.report(lease, "complete", output={}), 409, "deployment_recovery_mode")
    watched = {lease["job"]["id"]: lease["job"]["lease_token"]}
    assert registered.post("/watch?wait=0", {"jobs": watched}).json()["stale"] == [
        lease["job"]["id"]
    ]
    recovery_reconcile.reconcile(operator="Operator", explanation="No authoritative receipts")
    assert session.items.filter(outcome=RecoveryOutcome.UNRESOLVED).count() == 2
    with pytest.raises(ValueError, match="explicitly accepted"):
        recovery_mode.disable(operator="Operator", explanation="Resume")
    first_item = session.items.get(object_id=first.pk)
    recovery_reconcile.settle(
        first_item.pk,
        RecoveryOutcome.NOT_DONE,
        operator="Operator",
        explanation="Worker never received the job",
        evidence="worker allocation report 42",
    )
    decision = AuditEvent.objects.get(
        action="deployment.recovery_item_settled", data__object=str(first.pk)
    )
    assert decision.actor_label == "Operator"
    second_item = session.items.get(object_id=second.pk)
    with pytest.raises(ValueError, match="explicitly accepted"):
        recovery_mode.disable(operator="Operator", explanation="Resume", accept={first_item.pk})
    assert recovery_mode.reason() == WHY

    recovery_mode.disable(
        operator="Operator", explanation="Archive unknowns", accept={second_item.pk}
    )
    second.refresh_from_db()
    assert second.state == JobState.REJECTED
    replacement = registered.lease().json()
    assert replacement["job"]["id"] == str(first.pk)
    assert replacement["job"]["lease_token"] != lease["job"]["lease_token"]
    problem(registered.report(lease, "fail", reason="failed"), 409, "stale_lease")
    settled = AuditEvent.objects.get(
        action="deployment.recovery_item_settled", data__object=str(second.pk)
    )
    assert settled.data["outcome"] == "accepted"
    assert settled.data["reason"] == "Archive unknowns"


def test_recovery_pauses_maintenance_before_any_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    from iki_server.runs import artifacts

    monkeypatch.setattr(artifacts, "delete_expired", lambda *, cleanup: pytest.fail("cleanup ran"))
    enable()
    call_command("maintain")


def test_a_failed_restore_check_leaves_the_pause_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from django.core.management import CommandError
    from django.utils import timezone

    from iki_server.core import recovery_mode, restore

    point = timezone.now()
    data_until = restore.data_until(point)

    def check(**options: object) -> restore.Report:
        assert options["restored_at"] == point
        assert recovery_mode.reason() == "Verify restored data before resuming work."
        result = restore.Check("Database schema")
        result.problem("an expected migration is missing")
        return restore.Report(checks=[result], data_until=None, counts={})

    monkeypatch.setattr(restore, "check", check)
    with pytest.raises(CommandError, match="isn't whole"):
        call_command("check_restore", "--restored-at", point.isoformat(), "--operator", "Operator")
    assert recovery_mode.reason()
    assert restore.data_until(point) == data_until


@pytest.mark.usefixtures("s3")
@pytest.mark.django_db(transaction=True)
def test_a_newer_releases_receipts_are_read_and_unreadable_ones_wait_for_the_operator() -> None:
    """A database restored to an earlier release reads the receipts its newer writer kept:
    one with a field it doesn't know reads as done. One it can't read waits for a
    decision, settled or accepted by name, before work resumes."""
    import json
    import uuid

    from django.utils import timezone

    from iki_server.core import recovery_mode, recovery_reconcile
    from iki_server.core.models import RecoveryKind, RecoveryOutcome
    from iki_server.files import storage

    world = build_world()
    queued(world)
    job = Job.objects.get()
    point = timezone.now()
    session = recovery_mode.enable(restored_at=point, explanation=WHY, operator="Operator")

    def keep(kind: str, object_id: uuid.UUID, document: bytes) -> str:
        key = storage.recovery_receipt_key(kind, object_id, "done")
        storage.put_recovery_receipt(key, document)
        return key

    newer = {
        "version": 1,
        "kind": "job",
        "object_id": str(job.pk),
        "result": "done",
        "observed_at": timezone.now().isoformat(),
        "reference": "worker completion",
        "job_id": None,
        # What a later release added: this one reads the rest.
        "attempt_digest": "sha256:" + "a" * 64,
    }
    keep("job", job.pk, json.dumps(newer).encode())
    later = keep(
        "webhook",
        uuid.uuid4(),
        json.dumps({**newer, "version": 2, "kind": "webhook"}).encode(),
    )
    malformed = keep("email", uuid.uuid4(), b'{"version": 1, "kind": "email"')

    recovery_reconcile.reconcile(operator="Operator", explanation="Read durable receipts")
    assert session.items.get(kind=RecoveryKind.JOB, object_id=job.pk).outcome == (
        RecoveryOutcome.DONE
    )
    unread = {i.reference: i for i in session.items.filter(kind=RecoveryKind.RECEIPT)}
    assert set(unread) == {later, malformed}
    assert {i.outcome for i in unread.values()} == {RecoveryOutcome.UNRESOLVED}
    checked = AuditEvent.objects.get(action="deployment.recovery_evidence_checked")
    assert checked.data["unreadable"] == 2
    # Reconciling again finds the same ones, not more.
    recovery_reconcile.reconcile(operator="Operator", explanation="Read them again")
    assert session.items.filter(kind=RecoveryKind.RECEIPT).count() == 2

    with pytest.raises(ValueError, match="explicitly accepted"):
        recovery_mode.disable(operator="Operator", explanation="Resume")
    recovery_reconcile.settle(
        unread[malformed].pk,
        RecoveryOutcome.NOT_DONE,
        operator="Operator",
        explanation="The mail provider has no message for it",
        evidence="provider search 7",
    )
    with pytest.raises(ValueError, match="explicitly accepted"):
        recovery_mode.disable(operator="Operator", explanation="Resume")
    recovery_mode.disable(
        operator="Operator", explanation="Kept for review", accept={unread[later].pk}
    )
    assert recovery_mode.active() is None
    job.refresh_from_db()
    assert job.state == JobState.REJECTED

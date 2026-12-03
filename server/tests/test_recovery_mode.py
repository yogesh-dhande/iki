"""The operator's pause composes with read-only mode and leaves export tasks available."""

import pytest
from api_client import Api, problem
from django.core.management import call_command
from org_world import build_world
from test_bundle_exports import made, run_tasks
from test_workers import queued, worker

from iki_server.audit.models import AuditEvent
from iki_server.runs.models import Job, JobState
from iki_server.tasks.models import TaskRecord

pytestmark = pytest.mark.django_db
WHY = "Checking the restored deployment"


def enable() -> None:
    call_command("recovery_mode", "enable", "--reason", WHY, "--operator", "Operator")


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
    problem(first.report(leased.json(), "complete", outputs={}), 409, "deployment_recovery_mode")
    assert Job.objects.filter(state=JobState.QUEUED).count() == 1

    call_command("recovery_mode", "disable", "--reason", "Checked", "--operator", "Operator")
    assert first.report(leased.json(), "complete", outputs={}).status_code == 200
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

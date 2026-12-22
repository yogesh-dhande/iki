"""The operator fence through REST, worker protocol, maintenance and exports."""

from datetime import timedelta

import pytest
from activity_csv import exported_csv
from api_client import Api, problem
from browser import Browser, complete_setup, sign_in
from django.core.management import call_command
from django.utils import timezone
from fake_idp import FakeIdP
from org_world import build_world
from test_bundle_exports import made, run_tasks
from test_inspection_exports import start as start_inspection
from test_workers import queued, worker

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.core import read_only
from iki_server.runs import approvals, artifacts
from iki_server.runs.models import Job, JobState
from iki_server.tasks.models import TaskRecord

pytestmark = pytest.mark.django_db
WHY = "Validation window for the December deployment"


def enable() -> None:
    call_command("read_only_mode", "enable", "--reason", WHY, "--operator", "Release engineering")


def test_operator_enables_and_disables_audited_write_fence() -> None:
    world = build_world()
    browser = world.browser("admin")
    api = Api(browser)
    first = made(world, {"sequence": "MKT", "name": "ABL1"})
    payload = {
        "type": "acme/protein.Protein",
        "project": str(world.project.pk),
        "values": {"sequence": "MKA", "name": "ABL2"},
    }
    enable()
    enable()
    event = AuditEvent.objects.get(action="deployment.read_only_enabled")
    assert event.data == {"operator": "Release engineering", "reason": WHY, "previous_reason": ""}
    assert event.via == "cli"
    assert problem(api.post("/entities", payload), 409, "deployment_read_only")["detail"].endswith(
        WHY
    )
    assert api.get(f"/entities/{first.hrid}").status_code == 200
    assert api.post("/entities/search", {"type": first.type}).status_code == 200
    checked = api.post(
        "/actions/acme/protein.compute_properties/runs/check",
        {"project": str(world.project.pk), "inputs": {"protein": str(first.pk)}},
    )
    assert checked.status_code == 200, checked.content
    assert browser.get("/oauth/authorize/").status_code == 409

    call_command(
        "read_only_mode",
        "disable",
        "--reason",
        "Validation complete",
        "--operator",
        "Release engineering",
    )
    resumed = AuditEvent.objects.get(action="deployment.read_only_disabled")
    assert resumed.data["reason"] == "Validation complete"
    assert resumed.data["previous_reason"] == WHY
    assert api.post("/entities", payload).status_code == 201


@pytest.mark.django_db(transaction=True)
def test_workers_cannot_lease_or_report_results_in_read_only_mode() -> None:
    world = build_world()
    queued(world)
    first = worker(world)
    lease = first.lease()
    assert lease.status_code == 200
    job = lease.json()
    queued(world)
    enable()
    problem(first.lease(), 409, "deployment_read_only")
    problem(first.report(job, "complete", outputs={}), 409, "deployment_read_only")
    assert Job.objects.exclude(pk=job["job"]["id"]).get().state == JobState.QUEUED
    assert first.call("GET", "/me").status_code == 200


@pytest.mark.usefixtures("s3")
def test_queued_bundle_and_inspection_exports_still_finish() -> None:
    world = build_world()
    first = made(world, {"sequence": "MKT", "name": "ABL1"})
    api = Api(world.browser("admin"))
    enable()
    bundle = api.post(
        f"/projects/{world.project.pk}/bundles",
        {"entities": [first.hrid], "reason": "Maintenance inspection"},
    )
    assert bundle.status_code == 202, bundle.content
    bundle_url = f"/bundles/{bundle.json()['id']}"
    _, inspection_url = start_inspection(world, [{"record": str(first.pk), "revision": 1}])
    assert run_tasks() == 2
    assert api.get(bundle_url).json()["state"] == "ready"
    assert api.get(bundle_url + "/content").status_code == 302
    assert api.get(inspection_url).json()["state"] == "ready"
    assert api.get(inspection_url + "/content").status_code == 302
    assert b"deployment.read_only_enabled" in exported_csv(world.browser("auditor"))


@pytest.mark.usefixtures("s3")
def test_maintenance_preserves_retention_work_and_defers_application_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[str] = []

    def saw(name: str) -> int:
        observed.append(name)
        return 0

    monkeypatch.setattr(artifacts, "delete_expired", lambda *, cleanup: saw("artifact_retention"))
    monkeypatch.setattr(approvals, "expire", lambda: saw("approval_expiry"))
    task = TaskRecord.objects.create(
        task_path="iki_server.runs.tasks.fire_trigger",
        queue_name="default",
        run_after=timezone.now() - timedelta(seconds=1),
    )
    enable()
    call_command("maintain")
    assert observed == ["artifact_retention"]
    assert run_tasks() == 0
    task.refresh_from_db()
    assert task.attempts == 0
    assert read_only.reason() == WHY


def test_existing_sso_sign_in_still_works_without_creating_new_accounts(
    fake_idp: FakeIdP,
) -> None:
    admin = {"sub": "admin", "email": "admin@example.test", "name": "Admin"}
    complete_setup(Browser(), fake_idp, admin)
    enable()
    new = {"sub": "new", "email": "new@example.test", "name": "New account"}
    assert sign_in(Browser(), fake_idp, new).status_code == 409
    browser = Browser()
    assert sign_in(browser, fake_idp, {**admin, "name": "Updated at the IdP"}).status_code == 302
    assert Api(browser).get("/me").json()["name"] == "Admin"
    assert not User.objects.filter(email=new["email"]).exists()

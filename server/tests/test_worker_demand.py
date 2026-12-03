"""The sleeping backend pool's demand comes from jobs it can lease."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone
from org_world import build_world
from test_workers import ROOMY, queued, worker

from iki_server.runs.demand import backend_demand
from iki_server.runs.models import Job, RunQuota, Worker

pytestmark = pytest.mark.django_db


@pytest.mark.django_db(transaction=True)
def test_only_jobs_this_backend_pool_can_lease_are_demand() -> None:
    world = build_world()
    plugins = [{"name": "acme/protein", "sha": "", "environments": ["protein-tools"]}]
    assert backend_demand(ROOMY, plugins) == 0

    queued(world)
    job = Job.objects.get()
    assert not Worker.objects.exists()
    assert backend_demand(ROOMY, plugins) == 1
    assert backend_demand({"cpu": 0.25, "memory": ROOMY["memory"]}, plugins) == 0
    assert backend_demand(ROOMY, [{**plugins[0], "sha": "a" * 40}]) == 0
    assert backend_demand(ROOMY, [{**plugins[0], "environments": ["other-tools"]}]) == 0

    Job.objects.filter(pk=job.pk).update(queued_at=timezone.now() + timedelta(minutes=1))
    assert backend_demand(ROOMY, plugins) == 0
    Job.objects.filter(pk=job.pk).update(queued_at=timezone.now(), tier="vm")
    assert backend_demand(ROOMY, plugins) == 0
    Job.objects.filter(pk=job.pk).update(tier="backend", scan_wait_started_at=timezone.now())
    assert backend_demand(ROOMY, plugins) == 0
    Job.objects.filter(pk=job.pk).update(scan_wait_ended_at=timezone.now())
    quota = RunQuota.objects.create(
        project=job.project, tier="backend", max_running=0, created_by=world.users["compute_admin"]
    )
    assert backend_demand(ROOMY, plugins) == 0
    quota.delete()
    assert backend_demand(ROOMY, plugins) == 1
    assert worker(world).lease().status_code == 200
    assert backend_demand(ROOMY, plugins) == 0


def test_worker_demand_respects_both_deployment_modes() -> None:
    world = build_world()
    queued(world)
    plugins = [{"name": "acme/protein", "environments": ["protein-tools"]}]
    assert backend_demand(ROOMY, plugins) == 1
    call_command("read_only_mode", "enable", operator="Test", reason="Maintenance")
    assert backend_demand(ROOMY, plugins) == 0
    call_command("read_only_mode", "disable", operator="Test", reason="Done")
    assert backend_demand(ROOMY, plugins) == 1
    call_command("recovery_mode", "enable", operator="Test", reason="Verifying")
    assert backend_demand(ROOMY, plugins) == 0

"""A receiver can follow a workflow and its runs using only project notifications."""

import json

import pytest
from django.db import transaction
from django.utils import timezone
from org_world import World
from test_api_entities import api_as
from test_webhooks import Receiver, deliveries, local, receiver, run_tasks
from test_workers import keep_connection, queued, worker, world
from test_workflows import WEIGH_AND_ALIGN, complete, started, weigh

from iki_server.runs.models import FINISHED, WORKFLOW_FINISHED
from iki_server.tasks.models import TaskRecord
from iki_server.webhooks import payloads, services, signing
from iki_server.webhooks.models import DeliveryStatus

pytestmark = pytest.mark.django_db

__all__ = ["keep_connection", "local", "receiver", "world"]


def test_the_two_contracts_cover_every_terminal_status() -> None:
    for builder, statuses in (
        (payloads.HookRunEnded, FINISHED),
        (payloads.HookWorkflowEnded, WORKFLOW_FINISHED),
    ):
        assert frozenset(builder.model_json_schema()["properties"]["status"]["enum"]) == statuses


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_a_workflow_and_its_step_each_notify_their_own_project(
    world: World, receiver: tuple[Receiver, str], status: str
) -> None:
    _, url = receiver
    events = ["run.ended", "workflow.ended"]
    hook, _ = services.create(
        project=world.project, url=url, description="", chosen=events, by=world.users["admin"]
    )
    elsewhere, _ = services.create(
        project=world.archived, url=url, description="", chosen=events, by=world.users["admin"]
    )
    workflow = started(world, reason="Private rationale")
    assert not deliveries(hook)
    if status == "failed":
        pod = worker(world)
        pod.report(pod.lease().json(), "fail", reason="failed", message="Private worker output")
    else:
        path = f"/workflow-runs/{workflow['hrid']}/cancel"
        assert api_as(world).post(path, {"reason": "Private reason"}).status_code == 200
    run_tasks()
    assert not deliveries(elsewhere)
    assert len(deliveries(hook)) == 2
    for event in events:
        body = hook.deliveries.get(event=event).payload
        assert "Private" not in str(body)
        data = body["data"]
        assert data["status"] == status
        assert data["project"] == {"id": str(world.project.pk)}
        if event == "run.ended":
            step = workflow["steps"][0]["run"]
            assert data["run"] == {
                "id": step["id"],
                "hrid": step["hrid"],
                "action": "acme/protein.compute_properties",
            }
            if status == "failed":
                assert data["error_code"] == "failed"
        else:
            assert data["workflow_run"] == {
                "id": workflow["id"],
                "hrid": workflow["hrid"],
                "workflow": WEIGH_AND_ALIGN,
            }
            assert data["error_code"] == ("step_failed" if status == "failed" else None)


def test_a_workflow_notifies_once_after_both_steps_succeed(
    world: World, receiver: tuple[Receiver, str]
) -> None:
    _, url = receiver
    hook, _ = services.create(
        project=world.project,
        url=url,
        description="",
        chosen=["run.ended", "workflow.ended"],
        by=world.users["admin"],
    )
    workflow = started(world)
    pod = worker(world)
    weigh(pod)
    run_tasks()
    assert [d.event for d in deliveries(hook)] == ["run.ended"]
    complete(pod)
    run_tasks()
    messages = deliveries(hook)
    assert [d.event for d in messages] == ["run.ended", "run.ended", "workflow.ended"]
    assert messages[-1].payload["data"]["workflow_run"]["id"] == workflow["id"]
    for message in messages:
        assert message.payload["data"]["status"] == "succeeded"
        assert message.payload["data"]["error_code"] is None


def test_a_committed_run_end_keeps_its_signed_message_on_retry_and_replay(
    world: World, receiver: tuple[Receiver, str]
) -> None:
    found, url = receiver
    hook, secret = services.create(
        project=world.project,
        url=url,
        description="",
        chosen=["run.ended"],
        by=world.users["admin"],
    )
    run_tasks()
    found.requests.clear()
    run = queued(world)
    path = f"/runs/{run['hrid']}/cancel"
    api = api_as(world)
    with transaction.atomic():
        assert api.post(path, {}).status_code == 200
        assert len(deliveries(hook)) == 1
        transaction.set_rollback(True)
    assert not deliveries(hook)
    assert api.post(path, {}).status_code == 200
    found.status = 503
    run_tasks()
    (sent,) = deliveries(hook)
    assert sent.status == DeliveryStatus.PENDING
    found.status = 204
    TaskRecord.objects.filter(args=[str(sent.pk)]).update(run_after=timezone.now())
    run_tasks()
    sent.refresh_from_db()
    assert sent.status == DeliveryStatus.SUCCEEDED
    services.redeliver(sent, by=world.users["admin"])
    run_tasks()
    assert len(found.requests) == 3
    for request in found.requests:
        headers = {k.lower(): v for k, v in request["headers"].items()}
        assert signing.verify(secret, headers, request["body"])
        assert headers["webhook-id"] == sent.message_id
        assert json.loads(request["body"]) == sent.payload

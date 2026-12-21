"""A run keeps its launch attribution when the person changes the grant."""

import pytest
from org_world import World
from test_api_entities import api_as
from test_oauth import bearer, signed_in_token
from test_runs import protein
from test_workers import keep_connection, worker, world
from test_workflows import WEIGH_AND_ALIGN, get, run_tasks, steps

from iki_server.entities.models import Revision
from iki_server.oauth import services
from iki_server.oauth.models import Consent
from iki_server.runs.models import ActionRun

pytestmark = pytest.mark.django_db
__all__ = ["keep_connection", "world"]


@pytest.mark.parametrize("change", ["revoke", "narrow"])
@pytest.mark.parametrize("finish", ["complete", "interrupt"])
def test_grant_changes_during_a_workflow(world: World, change: str, finish: str) -> None:
    api = api_as(world, "editor")
    query = protein(api, world.project, "kit")
    target = protein(api, world.project, "met")
    client, tokens = signed_in_token(world, scope="read write run")
    made = bearer(
        tokens["access_token"],
        "POST",
        f"/workflows/{WEIGH_AND_ALIGN}/runs",
        {
            "project": str(world.project.pk),
            "inputs": {"query": query["id"], "target": target["id"]},
        },
    )
    assert made.status_code == 201, made.content
    run = ActionRun.objects.get()
    consent = Consent.objects.get(client=client)
    assert run.agent and run.agent.grant == consent.grant
    pod = worker(world)
    job = pod.lease().json()
    editor = world.users["editor"]
    if change == "revoke":
        services.revoke_consent(consent, by=editor)
    else:
        services.grant(editor, client, services.Grant(["read"], True, []))
    if finish == "interrupt":
        assert pod.report(job, "fail", reason="interrupted").json()["run_status"] == "failed"
        return
    result = pod.report(
        job,
        "complete",
        output={
            "apiVersion": "iki/v1",
            "kind": "RunOutput",
            "updates": {"protein": [{"entity": query["id"], "values": {"molecular_weight": 1.5}}]},
        },
    )
    assert result.json()["run_status"] == "succeeded", result.content
    assert Revision.objects.get(entity_id=query["id"], number=2).user == editor
    run_tasks()
    assert steps(get(world, made.json())) == {"weigh": "succeeded", "align": "failed"}
    assert ActionRun.objects.count() == 1
    shown = api.get(f"/runs/{run.hrid}").json()
    assert shown["grant_restriction"]["narrowed"] == (change == "narrow")
    assert shown["grant_restriction"]["at"]
    assert get(world, made.json())["grant_restriction"] == shown["grant_restriction"]
    assert shown["can"]["reproduce"] is False
    refused = api.post(f"/runs/{run.hrid}/reproduce", {"reason": "Check"})
    assert refused.status_code == 409 and "grant" in refused.json()["detail"]


def test_a_narrowing_ends_queued_work_even_after_access_is_restored(world: World) -> None:
    from test_runs import COMPUTE

    editor = world.users["editor"]
    source = protein(api_as(world, "editor"), world.project, "kit")
    client, tokens = signed_in_token(world, scope="read write run")

    def launch() -> ActionRun:
        made = bearer(
            tokens["access_token"],
            "POST",
            f"/actions/{COMPUTE}/runs",
            {"project": str(world.project.pk), "inputs": {"protein": source["id"]}},
        )
        assert made.status_code == 201, made.content
        return ActionRun.objects.get(pk=made.json()["id"])

    first = launch()
    scopes = ["read", "write", "run"]
    services.grant(editor, client, services.Grant(scopes, False, [world.project]))
    services.grant(editor, client, services.Grant(scopes, True, []))
    second = launch()
    pod = worker(world)
    pod.lease()
    first.refresh_from_db()
    assert first.status == "rejected"
    second.refresh_from_db()
    if second.status == "queued":
        pod.lease()
        second.refresh_from_db()
    assert second.status == "running"

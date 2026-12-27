"""Workflows: steps that are ordinary runs, launched as their starter, each once the steps it
takes from have succeeded (ADR 0079)."""

from typing import Any
from uuid import UUID

import pytest
from api_client import Api, problem
from org_world import World
from test_api_entities import api_as, create
from test_run_projects import elsewhere
from test_runs import protein
from test_workers import WorkerClient, keep_connection, worker, world

from iki_server.audit.models import AuditEvent
from iki_server.notifications.models import Notification
from iki_server.runs import services, workflows
from iki_server.runs.models import (
    ActionRun,
    EffectKind,
    RunEffect,
    RunStatus,
    WorkflowRun,
    WorkflowStep,
)
from iki_server.tasks.models import TaskRecord
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db

__all__ = ["keep_connection", "world"]  # fixtures, from test_workers

WEIGH_AND_ALIGN = "acme/protein.weigh_and_align"
RELAX_TWICE = "acme/protein.relax_twice"
IMPORT_AND_WEIGH = "acme/protein.import_and_weigh"
ALIGN_THEN_WEIGH = "acme/protein.align_then_weigh"
REVIEW_THEN_WEIGH = "acme/protein.review_then_weigh"


def run_tasks() -> int:
    return Runner(queues=["default"]).run_ready()


def start(
    api: Api, world: World, inputs: dict[str, Any], name: str = WEIGH_AND_ALIGN, **kw: Any
) -> Any:
    return api.post(
        f"/workflows/{name}/runs", {"project": str(world.project.pk), "inputs": inputs, **kw}
    )


def started(world: World, **kw: Any) -> dict[str, Any]:
    """A run of weigh_and_align, started by the editor on two proteins."""
    editor = api_as(world, "editor")
    query, target = protein(editor, world.project, "kit"), protein(editor, world.project, "met")
    made = start(editor, world, {"query": query["hrid"], "target": target["id"]}, **kw)
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def steps(body: dict[str, Any]) -> dict[str, str]:
    return {s["id"]: s["state"] for s in body["steps"]}


def get(world: World, body: dict[str, Any], who: str = "editor") -> dict[str, Any]:
    found: dict[str, Any] = api_as(world, who).get(f"/workflow-runs/{body['hrid']}").json()
    return found


def complete(pod: WorkerClient, document: dict[str, Any] | None = None) -> dict[str, Any]:
    job = pod.lease().json()
    answer = pod.report(
        job, "complete", output={"apiVersion": "iki/v1", "kind": "RunOutput", **(document or {})}
    )
    assert answer.status_code == 200, answer.content
    return job  # type: ignore[no-any-return]


def weigh(pod: WorkerClient) -> dict[str, Any]:
    """Completes the leased compute_properties job, weighing its protein."""
    job = pod.lease().json()
    (entity,) = job["inputs"]["protein"]
    document = {
        "apiVersion": "iki/v1",
        "kind": "RunOutput",
        "updates": {"protein": [{"entity": entity["id"], "values": {"molecular_weight": 1.5}}]},
    }
    answer = pod.report(job, "complete", output=document)
    assert answer.status_code == 200, answer.content
    return job  # type: ignore[no-any-return]


# --- The catalog -------------------------------------------------------------------------------


def test_lists_installed_workflows(world: World) -> None:
    viewer = api_as(world, "viewer")
    listed = viewer.every("/workflows")
    names = [
        ALIGN_THEN_WEIGH,
        IMPORT_AND_WEIGH,
        RELAX_TWICE,
        "acme/protein.release_then_weigh",
        REVIEW_THEN_WEIGH,
        WEIGH_AND_ALIGN,
    ]
    assert [w["name"] for w in listed] == names
    found = viewer.get(f"/workflows/{WEIGH_AND_ALIGN}").json()
    assert found == listed[5]
    assert found["updates"] == [{"input": "query", "fields": ["molecular_weight"], "appends": []}]
    assert (found["label"], found["plugin"]) == ("Weigh and align", "acme/protein")
    assert [i["name"] for i in found["inputs"]] == ["query", "target"]
    assert found["params"][0]["name"] == "mode"
    assert found["params"][0]["default"] == "local"
    assert "mode" in found["params_schema"]["properties"]
    assert found["steps"] == [
        {
            "id": "weigh",
            "label": "Weigh",
            "action": "acme/protein.compute_properties",
            "inputs": {"protein": "$inputs.query"},
            "params": {},
            "after": [],
            "each": None,
            "when": [],
            "approval": None,
        },
        {
            "id": "align",
            "label": "Align",
            "action": "acme/protein.align_pair",
            "inputs": {"query": "$steps.weigh.inputs.protein", "target": "$inputs.target"},
            "params": {"mode": "$params.mode"},
            "after": ["weigh"],
            "each": None,
            "when": [],
            "approval": None,
        },
    ]
    assert found["available"] is True
    assert found["tiers"] == ["backend"]
    problem(viewer.get("/workflows/acme/protein.nope"), 404, "not_found")
    conditional = listed[0]["steps"][1]
    assert (conditional["id"], conditional["after"]) == ("weigh", ["align"])
    assert listed[4]["steps"][1]["approval"] == {
        "role": "runner",
        "approver": "a Runner or above",
        "instructions": "Check the alignment before the target is weighed.",
    }
    assert listed[3]["steps"][1]["approval"] == {
        "role": "acme/protein.qa",
        "approver": "someone with the QA role",
        "instructions": "Release the alignment before the target is weighed.",
    }
    assert conditional["when"] == [
        {
            "value": "$steps.align.metrics.score",
            "operator": "at_least",
            "operand": "$params.min_score",
        }
    ]


# --- Starting ----------------------------------------------------------------------------------


def test_a_workflow_can_be_read_while_a_step_waits_on_an_outside_api(world: World) -> None:
    body = started(world)
    step = body["steps"][0]["run"]
    ActionRun.objects.filter(pk=step["id"]).update(status=RunStatus.PARKED)
    shown = api_as(world, "viewer").get(f"/workflow-runs/{body['id']}")
    assert shown.status_code == 200, shown.content
    assert shown.json()["steps"][0]["run"]["status"] == "parked"


def test_retrying_a_workflow_returns_the_same_run_and_steps(world: World) -> None:
    api = api_as(world, "editor")
    query, target = protein(api, world.project, "kit"), protein(api, world.project, "met")
    path = f"/workflows/{WEIGH_AND_ALIGN}/runs"
    body = {
        "project": str(world.project.pk),
        "inputs": {"query": query["id"], "target": target["id"]},
    }
    headers = {"Idempotency-Key": "panel"}
    first = api.post(path, body, headers=headers)
    replay = api.post(path, body, headers=headers)
    assert replay.status_code == first.status_code == 201
    assert replay["Idempotent-Replayed"] == "true"
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["steps"][0]["run"]["id"] == first.json()["steps"][0]["run"]["id"]


def test_starting_a_workflow_launches_its_first_steps(world: World) -> None:
    body = started(world, reason="Kinase panel")
    assert body["hrid"].startswith("WF-")
    assert (body["workflow"], body["label"], body["status"]) == (
        WEIGH_AND_ALIGN,
        "Weigh and align",
        "running",
    )
    assert body["reason"] == "Kinase panel"
    assert body["params"] == {"mode": "local"}
    assert [i["name"] for i in body["inputs"]] == ["query", "target"]
    assert body["requested_by"]["name"] == world.users["editor"].name
    assert steps(body) == {"weigh": "running", "align": "waiting"}
    weigh_run = body["steps"][0]["run"]
    assert weigh_run["status"] == "queued"
    assert body["steps"][1]["run"] is None
    assert body["can"] == {"cancel": True, "rerun": False}

    run = ActionRun.objects.get(pk=weigh_run["id"])
    assert (run.workflow_id, run.workflow_step) == (WorkflowRun.objects.get().pk, "weigh")
    assert run.requested_by == world.users["editor"]
    assert run.via == WorkflowRun.objects.get().via == "web"
    assert run.reason == f"Step `weigh` of {body['hrid']}: Kinase panel"
    assert run.change_reason == "Kinase panel"
    event = AuditEvent.objects.get(action="workflow.started")
    assert (event.target_label, event.data["steps"]) == (body["hrid"], 2)
    launched = AuditEvent.objects.get(action="run.launched")
    assert (launched.data["workflow"], launched.data["step"]) == (body["hrid"], "weigh")

    viewer = api_as(world, "viewer")
    assert get(world, body, "viewer") == {**body, "can": {"cancel": False, "rerun": False}}
    runs = viewer.get("/runs", workflow_run=body["hrid"]).json()["items"]
    assert [r["id"] for r in runs] == [weigh_run["id"]]
    # Named, since its plugin may not be the step's action's (ADR 0298).
    assert runs[0]["workflow_run"] == {
        "id": body["id"],
        "hrid": body["hrid"],
        "name": "acme/protein.weigh_and_align",
        "step": "weigh",
    }
    listed = viewer.get("/workflow-runs", project=str(world.project.pk)).json()["items"]
    assert [w["hrid"] for w in listed] == [body["hrid"]]
    assert viewer.get("/workflow-runs", status="failed").json()["items"] == []

    outsider = api_as(world, "outsider")
    problem(outsider.get(f"/workflow-runs/{body['hrid']}"), 404, "not_found")
    problem(outsider.get("/runs", workflow_run=body["hrid"]), 404, "not_found")
    assert outsider.get("/workflow-runs").json()["items"] == []


def test_workflow_run_inputs_follow_the_readers_current_projects(world: World) -> None:
    editor = api_as(world, "editor")
    private = protein(editor, elsewhere(world), "kit")
    shared = protein(editor, world.project, "met")
    made = start(
        editor, world, {"query": shared["id"], "target": private["id"]}, add_to_project=True
    )
    assert made.status_code == 201, made.content
    workflow = made.json()
    assert (
        editor.delete(f"/entities/{private['id']}/projects/{world.project.pk}").status_code == 204
    )
    assert get(world, workflow)["inputs"] == workflow["inputs"]
    weigh(worker(world))
    run_tasks()
    history = get(world, workflow, "viewer")
    query, target = history["inputs"]
    assert query == workflow["inputs"][0]
    assert target == {
        "name": "target",
        "entity": None,
        "hrid": None,
        "revision": None,
        "amendment_chain": None,
    }
    assert history["status"] == "failed" and history["error"]["step"] == "align"
    assert private["id"] not in str(history) and private["hrid"] not in str(history)
    # The runner has launch rights in the workflow project and can see its history.
    runner = api_as(world, "runner")
    assert get(world, workflow, "runner")["can"]["rerun"] is False
    refused = runner.post(f"/workflow-runs/{workflow['hrid']}/rerun", {"reason": "Verify"})
    assert refused.status_code == 403, refused.content
    assert private["id"].encode() not in refused.content


def test_a_workflow_moves_on_as_its_steps_succeed(world: World) -> None:
    body = started(world, params={"mode": "global"})
    pod = worker(world)
    weighed = weigh(pod)
    # The run's end queued a task that moves the workflow on.
    assert steps(get(world, body)) == {"weigh": "running", "align": "waiting"}
    assert run_tasks() >= 1
    now = get(world, body)
    assert steps(now) == {"weigh": "succeeded", "align": "running"}
    align = ActionRun.objects.get(workflow_step="align")
    assert align.params == {"mode": "global"}
    given = {i.name: i.entity_id for i in align.inputs.all()}
    query = weighed["inputs"]["protein"][0]["id"]
    assert str(given["query"]) == query
    assert {str(given["target"])} == {i["entity"] for i in body["inputs"] if i["name"] == "target"}

    complete(pod)
    run_tasks()
    done = get(world, body)
    assert done["status"] == "succeeded"
    event = AuditEvent.objects.get(action="workflow.ended", target_id=done["id"])
    assert event.data["outcome"] == "succeeded"
    assert done["finished_at"] is not None
    assert steps(done) == {"weigh": "succeeded", "align": "succeeded"}
    assert done["can"] == {"cancel": False, "rerun": False}
    assert done["error"] is None


def test_starting_again_reuses_steps_that_succeeded(
    world: World, monkeypatch: pytest.MonkeyPatch, s3: Any
) -> None:
    # Built from a lockfile: only then are results reused (ADR 0057).
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: "a" * 40)
    body = started(world)
    built = {"protein-tools": "sha256:" + "b" * 64}
    pod = worker(world, plugins=[{"name": "acme/protein", "sha": "a" * 40, "environments": built}])
    weigh(pod)
    run_tasks()
    complete(pod)
    run_tasks()
    assert get(world, body)["status"] == "succeeded"

    editor = api_as(world, "editor")
    inputs = {i["name"]: i["entity"] for i in body["inputs"]}
    again = start(editor, world, inputs).json()
    # Weighing changed the query since, so it's weighed again: to the same weight, which
    # changes nothing. The alignment then reads what the first one did, and is reused.
    assert steps(again) == {"weigh": "running", "align": "waiting"}
    weigh(pod)
    run_tasks()
    done = get(world, again)
    assert done["status"] == "succeeded"
    align = ActionRun.objects.get(pk=done["steps"][1]["run"]["id"])
    assert align.reused_from == ActionRun.objects.get(pk=get(world, body)["steps"][1]["run"]["id"])


def test_a_failed_step_fails_the_workflow(world: World) -> None:
    body = started(world)
    pod = worker(world)
    job = pod.lease().json()
    pod.report(job, "fail", reason="failed", message="ValueError: bad sequence")
    run_tasks()
    failed = get(world, body)
    assert failed["status"] == "failed"
    assert steps(failed) == {"weigh": "failed", "align": "skipped"}
    weigh_step, align_step = failed["steps"]
    hrid = weigh_step["run"]["hrid"]
    assert weigh_step["error"] == {
        "code": "run_failed",
        "message": f"Its run, {hrid}, failed. ValueError: bad sequence",
    }
    assert align_step["error"]["message"] == "It didn't start: an earlier step didn't succeed."
    assert failed["error"]["step"] == "weigh"
    assert failed["error"]["message"].startswith("Step `weigh` didn't succeed.")


def test_a_step_that_cant_launch_fails_the_workflow(world: World) -> None:
    body = started(world)
    # The editor loses Editor before the second step: it can't launch as them.
    from iki_server.org.models import ProjectMembership

    pod = worker(world)
    weigh(pod)
    ProjectMembership.objects.filter(project=world.project, user=world.users["editor"]).delete()
    run_tasks()
    failed = WorkflowRun.objects.get(pk=body["id"])
    assert failed.status == "failed"
    step = WorkflowStep.objects.get(workflow=failed, step="align")
    assert step.state == "failed"
    assert step.error is not None
    assert step.error["code"] == "launch_failed"
    assert "can no longer run its action" in step.error["message"]


def test_cancelling_a_workflow(world: World) -> None:
    body = started(world)
    viewer = api_as(world, "viewer")
    problem(viewer.post(f"/workflow-runs/{body['hrid']}/cancel", {}), 403, "forbidden")
    editor = api_as(world, "editor")
    cancelled = editor.post(f"/workflow-runs/{body['hrid']}/cancel", {"reason": "Wrong pair"})
    assert cancelled.status_code == 200, cancelled.content
    out = cancelled.json()
    # Its queued run was cancelled at once, so it ended.
    assert out["status"] == "cancelled"
    assert steps(out) == {"weigh": "cancelled", "align": "skipped"}
    assert out["cancel_requested_at"] is not None
    run = ActionRun.objects.get(pk=body["steps"][0]["run"]["id"])
    assert run.status == RunStatus.CANCELLED
    event = AuditEvent.objects.get(action="workflow.cancelled")
    assert event.data == {"reason": "Wrong pair"}
    problem(editor.post(f"/workflow-runs/{body['hrid']}/cancel", {}), 409, "refused")


def test_cancelling_waits_for_running_steps(world: World) -> None:
    body = started(world)
    pod = worker(world)
    job = pod.lease().json()
    out = api_as(world, "editor").post(f"/workflow-runs/{body['hrid']}/cancel", {}).json()
    assert out["status"] == "running"
    assert steps(out) == {"weigh": "running", "align": "skipped"}
    # Its worker stops it.
    pod.report(job, "fail", reason="cancelled", message="Cancelled.")
    run_tasks()
    ended = get(world, body)
    assert ended["status"] == "cancelled"
    assert steps(ended) == {"weigh": "cancelled", "align": "skipped"}


def test_a_lost_task_is_made_up_for(world: World) -> None:
    body = started(world)
    weigh(worker(world))
    TaskRecord.objects.all().delete()  # as if the task was lost
    assert workflows.recover() == 0  # moved on, not ended
    assert steps(get(world, body)) == {"weigh": "succeeded", "align": "running"}


# --- What's checked ----------------------------------------------------------------------------


def _pointers(response: Any) -> list[str]:
    return [e["pointer"] for e in problem(response, 422, "validation_failed")["errors"]]


def test_inputs_and_params_are_checked(world: World) -> None:
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    assert _pointers(start(editor, world, {"query": kit["id"]})) == ["#/inputs/target"]
    bad = start(editor, world, {"query": kit["id"], "target": kit["id"]}, params={"mode": "x"})
    assert _pointers(bad) == ["#/params/mode"]
    assert WorkflowRun.objects.count() == 0


def test_starting_takes_the_role_each_step_needs(world: World) -> None:
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    inputs = {"query": kit["id"], "target": kit["id"]}
    problem(start(api_as(world, "viewer"), world, inputs), 403, "forbidden")
    problem(start(api_as(world, "outsider"), world, inputs), 404, "not_found")
    assert WorkflowRun.objects.count() == 0


# --- Created entities --------------------------------------------------------------------------


def test_a_step_takes_what_an_earlier_step_created(world: World, s3: Any) -> None:
    editor = api_as(world, "editor")
    abl = protein(editor, world.project)
    upload = _empty_file(world)
    values = {"structure": upload, "method": "xray", "chains": [abl["id"]]}
    structure = create(editor, world.project, values, "acme/protein.ProteinStructure").json()
    relaxed = create(editor, world.project, values, "acme/protein.ProteinStructure").json()
    body = start(editor, world, {"structure": structure["id"]}, RELAX_TWICE).json()
    assert steps(body) == {"first": "running", "second": "waiting"}

    # The first relax "creates" `relaxed`: as its worker's output would have.
    first = ActionRun.objects.get(pk=body["steps"][0]["run"]["id"])
    RunEffect.objects.create(run=first, entity_id=relaxed["id"], kind=EffectKind.CREATED)
    ActionRun.objects.filter(pk=first.pk).update(status=RunStatus.SUCCEEDED)
    workflows.advance(body["id"])
    second = ActionRun.objects.get(workflow_step="second")
    assert [str(i.entity_id) for i in second.inputs.all()] == [relaxed["id"]]


def test_a_step_with_nothing_created_to_take_fails(world: World, s3: Any) -> None:
    editor = api_as(world, "editor")
    abl = protein(editor, world.project)
    values = {"structure": _empty_file(world), "method": "xray", "chains": [abl["id"]]}
    structure = create(editor, world.project, values, "acme/protein.ProteinStructure").json()
    body = start(editor, world, {"structure": structure["id"]}, RELAX_TWICE).json()
    first = ActionRun.objects.get(pk=body["steps"][0]["run"]["id"])
    ActionRun.objects.filter(pk=first.pk).update(status=RunStatus.SUCCEEDED)
    workflows.advance(body["id"])
    step = WorkflowStep.objects.get(step="second")
    assert step.state == "failed"
    assert step.error is not None
    assert step.error["message"] == (
        "Its run couldn't start: step `first` created no `acme/protein.ProteinStructure` for it "
        "to take."
    )


# --- Once for each entity ----------------------------------------------------------------------


def imported(world: World, pod: WorkerClient, *sequences: str) -> dict[str, Any]:
    """Complete the import step with one protein per sequence."""
    editor = api_as(world, "editor")
    fasta = _empty_file(world, "panel.fasta", "chemical/seq-aa-fasta")
    body: dict[str, Any] = start(editor, world, {}, IMPORT_AND_WEIGH, params={"file": fasta}).json()
    assert steps(body) == {"import": "running", "weigh": "waiting"}
    creates = [
        {"type": "acme/protein.Protein", "values": {"sequence": sequence}} for sequence in sequences
    ]
    job = complete(pod, {"creates": creates})
    assert job["params"]["file"] == fasta
    run_tasks()
    return body


def test_a_step_runs_once_for_each_entity_an_earlier_one_created(world: World, s3: Any) -> None:
    pod = worker(world)
    body = imported(world, pod, "KIT", "MET")
    now = get(world, body)
    assert steps(now) == {"import": "succeeded", "weigh": "running"}
    weigh_step = now["steps"][1]
    assert weigh_step["each"] == "protein"
    assert weigh_step["run"] is None
    batch = weigh_step["batch"]
    assert (batch["size"], batch["statuses"]) == (2, {"queued": 2})
    runs = api_as(world, "viewer").get("/runs", batch=batch["hrid"]).json()["items"]
    assert [r["workflow_run"]["step"] for r in runs] == ["weigh", "weigh"]

    # The batch's runs go in one job (compute_properties is batchable).
    job = pod.lease().json()
    document = {
        "apiVersion": "iki/v1",
        "kind": "RunOutput",
        "updates": {
            "protein": [
                {"entity": e["id"], "values": {"molecular_weight": 1.5}}
                for e in job["inputs"]["protein"]
            ]
        },
    }
    assert pod.report(job, "complete", output=document).status_code == 200
    run_tasks()
    done = get(world, body)
    assert done["status"] == "succeeded"
    assert done["steps"][1]["batch"]["statuses"] == {"succeeded": 2}

    viewer = api_as(world, "viewer")
    import_id = done["steps"][0]["run"]["id"]
    created = viewer.get(f"/runs/{import_id}").json()["effects"]
    weighed = {r["inputs"][0]["entity"]: r["id"] for r in runs}
    assert set(weighed) == {effect["entity"] for effect in created}
    for entity, run_id in weighed.items():
        provenance = viewer.get(f"/entities/{entity}/provenance").json()
        assert provenance["sequence"]["run"]["id"] == import_id
        assert provenance["molecular_weight"]["run"]["id"] == run_id


def test_a_step_run_for_each_fails_if_any_of_its_runs_does(world: World, s3: Any) -> None:
    body = imported(world, worker(world), "KIT", "MET")
    first, second = ActionRun.objects.filter(workflow_step="weigh").order_by("id")
    ActionRun.objects.filter(pk=first.pk).update(status=RunStatus.SUCCEEDED)
    ActionRun.objects.filter(pk=second.pk).update(
        status=RunStatus.FAILED, error={"code": "failed", "message": "Bad residue X"}
    )
    workflows.advance(body["id"])
    failed = get(world, body)
    assert failed["status"] == "failed"
    assert failed["steps"][1]["error"] == {
        "code": "run_failed",
        "message": f"1 of its 2 runs didn't succeed. {second.hrid} failed. Bad residue X",
    }


def test_a_step_run_for_each_waits_for_all_its_runs(world: World, s3: Any) -> None:
    body = imported(world, worker(world), "KIT", "MET")
    first = ActionRun.objects.filter(workflow_step="weigh").order_by("id").first()
    assert first is not None
    ActionRun.objects.filter(pk=first.pk).update(status=RunStatus.SUCCEEDED)
    workflows.advance(body["id"])
    assert steps(get(world, body)) == {"import": "succeeded", "weigh": "running"}


def test_a_step_run_for_each_with_none_to_run_on_fails(world: World, s3: Any) -> None:
    body = imported(world, worker(world))
    failed = get(world, body)
    assert failed["status"] == "failed"
    assert failed["steps"][1]["error"]["message"] == (
        "Its run couldn't start: step `import` created no `acme/protein.Protein` for it to take."
    )


def _empty_file(world: World, name: str = "abl.pdb", media_type: str = "chemical/x-pdb") -> str:
    from iki_server.files import services as files

    upload = files.start(
        world.users["editor"],
        world.project,
        name=name,
        media_type=media_type,
        size=0,
        sha256="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    )
    run_tasks()
    upload.refresh_from_db()
    return str(upload.file_id)


# --- Conditions --------------------------------------------------------------------------------


def aligned(world: World, pod: WorkerClient, score: float | None, **kw: Any) -> dict[str, Any]:
    """A run of align_then_weigh whose alignment reported `score`, or no score: its weighing
    runs if the score is at least `min_score` (10 unless given)."""
    editor = api_as(world, "editor")
    kit, met = protein(editor, world.project, "kit"), protein(editor, world.project, "met")
    inputs = {"query": kit["id"], "target": met["id"]}
    body: dict[str, Any] = start(editor, world, inputs, ALIGN_THEN_WEIGH, **kw).json()
    assert steps(body) == {"align": "running", "weigh": "waiting", "weigh_again": "waiting"}
    complete(pod, {} if score is None else {"metrics": {"score": score}})
    run_tasks()
    return get(world, body)


def test_a_step_runs_when_its_condition_holds(world: World) -> None:
    pod = worker(world)
    body = aligned(world, pod, 12.5)
    assert steps(body) == {"align": "succeeded", "weigh": "running", "weigh_again": "waiting"}
    assert body["steps"][1]["error"] is None
    weigh(pod)
    run_tasks()
    weigh(pod)
    run_tasks()
    assert get(world, body)["status"] == "succeeded"


def test_a_step_whose_condition_doesnt_hold_is_skipped_and_so_are_those_after_it(
    world: World,
) -> None:
    body = aligned(world, worker(world), 3)
    # Skipping isn't failing: the workflow did what it says.
    assert body["status"] == "succeeded"
    assert body["error"] is None
    assert steps(body) == {"align": "succeeded", "weigh": "skipped", "weigh_again": "skipped"}
    _, weigh_step, again = body["steps"]
    assert weigh_step["error"] == {
        "code": "condition_false",
        "message": "Its condition didn't hold: `$steps.align.metrics.score` is 3, and it must "
        "be at least 10.",
    }
    assert (weigh_step["run"], weigh_step["started_at"]) == (None, None)
    assert again["error"] == {
        "code": "skipped",
        "message": "It didn't start: step `weigh` was skipped.",
    }
    assert ActionRun.objects.filter(workflow_step__in=["weigh", "weigh_again"]).count() == 0


def test_a_metric_equal_to_the_workflows_minimum_passes(world: World) -> None:
    body = aligned(world, worker(world), 2.5, params={"min_score": 2.5})
    assert steps(body) == {"align": "succeeded", "weigh": "running", "weigh_again": "waiting"}


def test_a_condition_on_a_metric_that_wasnt_reported_fails_the_step(world: World) -> None:
    body = aligned(world, worker(world), None)
    # Not taken as false: whether it should have run isn't known.
    assert body["status"] == "failed"
    assert steps(body) == {"align": "succeeded", "weigh": "failed", "weigh_again": "skipped"}
    assert body["steps"][1]["error"] == {
        "code": "condition_unknown",
        "message": "Its condition couldn't be decided: step `align`'s run didn't report `score`.",
    }
    assert body["error"]["step"] == "weigh"


def test_a_condition_reads_the_metrics_of_results_reused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: "a" * 40)
    built = {"protein-tools": "sha256:" + "b" * 64}
    pod = worker(world, plugins=[{"name": "acme/protein", "sha": "a" * 40, "environments": built}])
    first = aligned(world, pod, 3)
    assert first["status"] == "succeeded"

    # The same alignment again is reused, so it reports nothing itself: its score is the
    # first's.
    editor = api_as(world, "editor")
    inputs = {i["name"]: i["entity"] for i in first["inputs"]}
    again = start(editor, world, inputs, ALIGN_THEN_WEIGH, params={"min_score": 2}).json()
    align = ActionRun.objects.get(pk=again["steps"][0]["run"]["id"])
    assert align.reused_from_id == UUID(first["steps"][0]["run"]["id"])
    assert steps(again) == {"align": "succeeded", "weigh": "running", "weigh_again": "waiting"}
    stricter = start(editor, world, inputs, ALIGN_THEN_WEIGH, params={"min_score": 4}).json()
    assert steps(stricter) == {"align": "succeeded", "weigh": "skipped", "weigh_again": "skipped"}
    assert "is 3, and it must be at least 4." in stricter["steps"][1]["error"]["message"]


# --- Approval ----------------------------------------------------------------------------------


def reviewing(world: World) -> dict[str, Any]:
    """A run of review_then_weigh, started by the editor, whose alignment succeeded: its
    weighing waits for a Runner or Admin other than the editor to approve it."""
    editor = api_as(world, "editor")
    kit, met = protein(editor, world.project, "kit"), protein(editor, world.project, "met")
    inputs = {"query": kit["id"], "target": met["id"]}
    body: dict[str, Any] = start(editor, world, inputs, REVIEW_THEN_WEIGH).json()
    complete(worker(world))
    run_tasks()
    return get(world, body)


def decide(world: World, body: dict[str, Any], who: str, verb: str, note: str = "") -> Any:
    path = f"/workflow-runs/{body['hrid']}/steps/weigh/{verb}"
    return api_as(world, who).post(path, {"note": note})


def test_a_step_waits_for_approval(world: World) -> None:
    body = reviewing(world)
    assert body["status"] == "running"
    assert steps(body) == {"align": "succeeded", "weigh": "awaiting_approval"}
    weigh_step = body["steps"][1]
    assert weigh_step["run"] is None
    assert weigh_step["approval"]["role"] == "runner"
    assert weigh_step["approval_requested_at"] is not None
    assert weigh_step["approval_expires_at"] is not None
    assert weigh_step["decision"] is None
    # Whoever started it can't approve its steps; those with the role can.
    assert weigh_step["can"] == {"decide": False}
    assert get(world, body, "runner")["steps"][1]["can"] == {"decide": True}
    assert get(world, body, "via_team")["steps"][1]["can"] == {"decide": False}  # an Editor
    told = Notification.objects.filter(kind="workflow.approval_requested")
    assert sorted(n.recipient.name for n in told) == ["Admin", "Runner"]
    assert {n.path for n in told} == {f"/workflow-runs/{body['hrid']}/"}
    assert "Check the alignment" in told[0].body
    event = AuditEvent.objects.get(action="workflow.approval_requested")
    assert event.data == {"step": "weigh", "role": "runner"}


def test_approving_starts_the_step_as_whoever_started_the_workflow(world: World) -> None:
    body = reviewing(world)
    refused = problem(decide(world, body, "editor", "approve"), 409, "refused")
    assert "whoever started a workflow can't approve its steps" in refused["detail"]
    too_low = problem(decide(world, body, "via_team", "approve"), 403, "forbidden")
    assert too_low["detail"] == "It needs someone who is Runner or above in the project."
    problem(decide(world, body, "outsider", "approve"), 404, "not_found")

    approved = decide(world, body, "runner", "approve", "  Alignment looks right.  ")
    assert approved.status_code == 200, approved.content
    out = approved.json()
    assert steps(out) == {"align": "succeeded", "weigh": "running"}
    decision = out["steps"][1]["decision"]
    assert (decision["approved"], decision["by"]["name"], decision["note"]) == (
        True,
        "Runner",
        "Alignment looks right.",
    )
    run = ActionRun.objects.get(workflow_step="weigh")
    assert run.requested_by == world.users["editor"]
    event = AuditEvent.objects.get(action="workflow.step_approved")
    assert event.actor == world.users["runner"]
    assert event.data == {"step": "weigh", "note": "Alignment looks right."}
    problem(decide(world, body, "admin", "approve"), 409, "refused")  # decided already


def test_declining_fails_the_workflow(world: World) -> None:
    body = reviewing(world)
    problem(decide(world, body, "admin", "decline", "   "), 422, "validation_failed")
    declined = decide(world, body, "admin", "decline", "The alignment has a gap at the hinge.")
    assert declined.status_code == 200, declined.content
    out = declined.json()
    assert out["status"] == "failed"
    assert steps(out) == {"align": "succeeded", "weigh": "declined"}
    assert out["steps"][1]["error"] == {
        "code": "declined",
        "message": "Admin declined it: The alignment has a gap at the hinge.",
    }
    assert out["steps"][1]["decision"]["approved"] is False
    assert out["error"]["code"] == "step_declined"
    assert out["error"]["message"].startswith("Step `weigh` wasn't approved.")
    assert ActionRun.objects.filter(workflow_step="weigh").count() == 0
    (told,) = Notification.objects.filter(kind="workflow.step_declined")
    assert told.recipient == world.users["editor"]
    assert AuditEvent.objects.get(action="workflow.step_declined").actor == world.users["admin"]


def test_a_step_nobody_approves_in_time_is_declined(world: World) -> None:
    from datetime import timedelta

    from django.utils import timezone

    body = reviewing(world)
    WorkflowStep.objects.filter(step="weigh").update(
        approval_expires_at=timezone.now() - timedelta(seconds=1)
    )
    # Deciding one that's due finds it expired.
    problem(decide(world, body, "runner", "approve"), 409, "refused")
    out = get(world, body)
    assert out["status"] == "failed"
    assert out["steps"][1]["error"]["code"] == "approval_expired"
    assert AuditEvent.objects.filter(action="workflow.approval_expired").count() == 1


def test_expired_approvals_are_found_by_housekeeping(world: World) -> None:
    from datetime import timedelta

    from django.utils import timezone

    body = reviewing(world)
    WorkflowStep.objects.filter(step="weigh").update(
        approval_expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert workflows.recover() == 1
    assert steps(get(world, body)) == {"align": "succeeded", "weigh": "declined"}


def test_cancelling_a_workflow_ends_a_step_waiting_for_approval(world: World) -> None:
    body = reviewing(world)
    out = api_as(world, "editor").post(f"/workflow-runs/{body['hrid']}/cancel", {}).json()
    assert out["status"] == "cancelled"
    assert steps(out) == {"align": "succeeded", "weigh": "skipped"}
    problem(decide(world, body, "runner", "approve"), 409, "refused")


def test_steps_are_approved_only_in_the_web_app(world: World) -> None:
    from test_oauth import bearer, signed_in_token

    body = reviewing(world)
    _, tokens = signed_in_token(world, "runner")
    where = f"/workflow-runs/{body['hrid']}"
    assert bearer(tokens["access_token"], "GET", where).json()["steps"][1]["can"] == {
        "decide": False
    }
    for verb in ("approve", "decline"):
        refused = bearer(
            tokens["access_token"], "POST", f"{where}/steps/weigh/{verb}", {"note": "x"}
        )
        assert refused.status_code == 403, refused.content
        assert refused.json()["code"] == "web_only"
    assert steps(get(world, body)) == {"align": "succeeded", "weigh": "awaiting_approval"}


def test_an_unknown_step_isnt_found(world: World) -> None:
    body = reviewing(world)
    path = f"/workflow-runs/{body['hrid']}/steps/nope/approve"
    problem(api_as(world, "runner").post(path, {}), 404, "not_found")


# --- What an approval covers ----------------------------------------------------------------------


def test_a_step_whose_action_changed_since_the_workflow_started_fails(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step runs the code its workflow started with, approved or not: once its plugin has
    moved on, it fails rather than run other code (ADR 0079's 2026-12-11 amendment)."""
    body = reviewing(world)  # started at the plugin's local code, its weighing awaiting approval
    run = WorkflowRun.objects.get(pk=body["id"])
    pins = run.spec["tiers"]
    assert pins["weigh"] == {
        "action": "acme/protein.compute_properties",
        "tier": "backend",
        "sha": "",
    }
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: "b" * 40)  # an upgrade

    approved = decide(world, body, "runner", "approve", "Alignment looks right.")
    assert approved.status_code == 200, approved.content
    out = approved.json()
    assert out["status"] == "failed"
    assert steps(out) == {"align": "succeeded", "weigh": "failed"}
    message = (
        "`acme/protein.compute_properties` changed since this workflow started (commit local "
        "code → bbbbbbbbbbbb), so it didn't run. Re-run the workflow to run it as it is now, "
        "with its approvals asked again."
    )
    assert out["steps"][1]["error"] == {"code": "action_changed", "message": message}
    assert out["steps"][1]["decision"]["approved"] is True  # the approval is kept on record
    assert out["error"] == {
        "code": "step_failed",
        "step": "weigh",
        "message": f"Step `weigh` didn't succeed. {message}",
    }
    assert not ActionRun.objects.filter(workflow_step="weigh").exists()


def test_a_step_still_to_start_fails_if_its_action_changed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = started(world)
    pod = worker(world)
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: "c" * 40)
    weigh(pod)  # its run was launched at the start, and runs the code it was launched with
    run_tasks()
    out = get(world, body)
    assert steps(out) == {"weigh": "succeeded", "align": "failed"}
    assert out["steps"][1]["error"]["code"] == "action_changed"
    assert (
        "`acme/protein.align_pair` changed since this workflow started"
        in (out["steps"][1]["error"]["message"])
    )
    assert not ActionRun.objects.filter(workflow_step="align").exists()


def test_a_workflow_stored_before_steps_were_pinned_runs_its_steps(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workflow saved in format 1 before its steps carried a commit (ADR 0383) has nothing
    to hold them to: they run the code installed, as then, and preflight doesn't list them."""
    from iki_server.plugins import preflight

    body = reviewing(world)
    run = WorkflowRun.objects.get(pk=body["id"])
    tiers = {
        i: {k: v for k, v in pin.items() if k != "sha"} for i, pin in run.spec["tiers"].items()
    }
    WorkflowRun.objects.filter(pk=run.pk).update(spec={**run.spec, "tiers": tiers})
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: "b" * 40)  # an upgrade

    assert preflight.waiting("acme/protein", "b" * 40) == []
    approved = decide(world, body, "runner", "approve").json()
    assert steps(approved) == {"align": "succeeded", "weigh": "running"}
    assert ActionRun.objects.get(workflow=run, workflow_step="weigh").plugin_sha == "b" * 40


def test_a_rerun_pins_what_runs_again_and_keeps_where_it_came_from(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-running is the fresh decision: its steps still to run are pinned to the code
    installed now, and approved again; those carried over keep what they ran. The re-run
    runs the workflow as it was, so it keeps the original's version and commit."""
    body = reviewing(world)
    original = WorkflowRun.objects.get(pk=body["id"])
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: "b" * 40)
    decide(world, body, "runner", "approve")
    assert get(world, body)["status"] == "failed"

    made = api_as(world, "editor").post(f"/workflow-runs/{body['hrid']}/rerun", {})
    assert made.status_code == 201, made.content
    again = made.json()
    rerun = WorkflowRun.objects.get(pk=again["id"])
    assert (rerun.plugin_version, rerun.plugin_sha) == (
        original.plugin_version,
        original.plugin_sha,
    )
    assert rerun.plugin_sha == ""  # not the commit installed now
    assert rerun.spec["workflow"] == original.spec["workflow"]
    assert rerun.spec["tiers"]["align"] == original.spec["tiers"]["align"]  # carried over
    assert rerun.spec["tiers"]["weigh"]["sha"] == "b" * 40
    assert steps(again) == {"align": "succeeded", "weigh": "awaiting_approval"}

    approved = decide(world, again, "runner", "approve").json()
    assert steps(approved) == {"align": "succeeded", "weigh": "running"}
    launched = ActionRun.objects.get(workflow=rerun, workflow_step="weigh")
    assert launched.plugin_sha == "b" * 40


def test_preflight_names_work_waiting_on_the_plugins_commit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deploying a new commit of a plugin fails the work asked for at the old one when its
    turn comes. Preflight warns of it, naming it, without blocking."""
    from test_run_approvals import as_agent

    from iki_server.entities import registry
    from iki_server.plugins import preflight
    from iki_server.runs import approvals

    body = reviewing(world)  # its weighing awaits approval
    editor = api_as(world, "editor")
    query, target = protein(editor, world.project, "dyn"), protein(editor, world.project, "wnt")
    second = start(editor, world, {"query": query["id"], "target": target["id"]}).json()
    assert steps(second) == {"weigh": "running", "align": "waiting"}  # its alignment is to start
    monkeypatch.setattr(approvals, "APPROVAL_TIERS", approvals.APPROVAL_TIERS | {"backend"})
    (held,) = as_agent(world)

    # The same commit changes nothing.
    assert preflight.waiting("acme/protein", "") == []
    assert preflight.waiting("acme/other", None) == []
    found = {(f.kind, f.subject): f for f in preflight.waiting("acme/protein", "e" * 40)}
    assert set(found) == {
        ("run_awaiting_approval", "acme/protein.compute_properties"),
        ("step_awaiting_approval", "acme/protein.compute_properties"),
        ("step_not_started", "acme/protein.align_pair"),
    }
    run = found["run_awaiting_approval", "acme/protein.compute_properties"]
    assert (run.count, run.examples, run.blocking) == (1, [held.hrid], False)
    assert run.message == (
        "1 run of `acme/protein.compute_properties` awaiting approval, asked for at local "
        "code. Approved after this plugin's commit changes, a run ends with `action_changed`, "
        "to be launched again."
    )
    step = found["step_awaiting_approval", "acme/protein.compute_properties"]
    assert (step.count, step.examples) == (1, [f"{body['hrid']} step weigh"])
    assert "a step fails with `action_changed`, and its workflow is re-run" in step.message
    later = found["step_not_started", "acme/protein.align_pair"]
    assert later.examples == [f"{second['hrid']} step align"]
    assert "`action_changed` when its turn comes" in later.message

    # A plugin's report carries them as a warning: they never block.
    plugins = registry.plugins()
    report = preflight.compare(plugins, plugins, "lock", plugins["acme/protein"], commit="e" * 40)
    assert report.waiting == sorted(found.values(), key=lambda f: (f.kind, f.subject))
    assert not report.blocking
    assert report.as_dict()["waiting"][0]["kind"] == "run_awaiting_approval"


# --- Re-running ----------------------------------------------------------------------------------


def failed_at_align(world: World) -> tuple[dict[str, Any], WorkerClient]:
    """A run of weigh_and_align whose weighing succeeded and whose alignment failed."""
    body = started(world)
    pod = worker(world)
    weigh(pod)
    run_tasks()
    job = pod.lease().json()
    pod.report(job, "fail", reason="failed", message="ValueError: no overlap")
    run_tasks()
    failed = get(world, body)
    assert failed["status"] == "failed"
    return failed, pod


def test_rerunning_carries_over_the_steps_that_succeeded(world: World) -> None:
    failed, _ = failed_at_align(world)
    assert failed["can"]["rerun"] is True
    assert get(world, failed, "viewer")["can"]["rerun"] is False
    problem(
        api_as(world, "viewer").post(f"/workflow-runs/{failed['hrid']}/rerun", {}), 403, "forbidden"
    )

    made = api_as(world, "runner").post(
        f"/workflow-runs/{failed['hrid']}/rerun", {"reason": "  After fixing the target  "}
    )
    assert made.status_code == 201, made.content
    again = made.json()
    assert again["hrid"] != failed["hrid"]
    assert again["rerun_of"] == {"id": failed["id"], "hrid": failed["hrid"]}
    assert again["requested_by"]["name"] == "Runner"
    assert again["reason"] == "After fixing the target"
    assert (again["params"], again["workflow"]) == (failed["params"], failed["workflow"])
    assert steps(again) == {"weigh": "succeeded", "align": "running"}
    weigh_step, align_step = again["steps"]
    # The weighing is the first run's: carried over, with its run.
    assert weigh_step["carried_from"] == {"id": failed["id"], "hrid": failed["hrid"]}
    assert weigh_step["run"] == failed["steps"][0]["run"]
    assert align_step["carried_from"] is None
    align = ActionRun.objects.get(pk=align_step["run"]["id"])
    assert align.requested_by == world.users["runner"]
    assert str(align.workflow_id) == again["id"]
    query = ActionRun.objects.get(pk=weigh_step["run"]["id"]).inputs.get().entity_id
    assert align.inputs.get(name="query").entity_id == query
    assert get(world, failed)["reruns"] == [{"id": again["id"], "hrid": again["hrid"]}]
    event = AuditEvent.objects.filter(action="workflow.started").order_by("id").last()
    assert event is not None
    assert event.data["rerun_of"] == failed["hrid"]
    assert event.data["carried"] == ["weigh"]


def test_a_rerun_of_a_rerun_carries_from_where_steps_ran(world: World) -> None:
    failed, pod = failed_at_align(world)
    again = api_as(world, "editor").post(f"/workflow-runs/{failed['hrid']}/rerun", {}).json()
    job = pod.lease().json()
    pod.report(job, "fail", reason="failed", message="ValueError: still no overlap")
    run_tasks()
    assert get(world, again)["status"] == "failed"
    third = api_as(world, "editor").post(f"/workflow-runs/{again['hrid']}/rerun", {}).json()
    assert third["rerun_of"]["hrid"] == again["hrid"]
    assert third["steps"][0]["carried_from"]["hrid"] == failed["hrid"]
    assert third["steps"][0]["run"] == failed["steps"][0]["run"]


def test_only_a_failed_or_cancelled_run_is_rerun(world: World) -> None:
    body = started(world)
    assert body["can"]["rerun"] is False
    refused = problem(
        api_as(world, "editor").post(f"/workflow-runs/{body['hrid']}/rerun", {}), 409, "refused"
    )
    assert "only a workflow run that failed or was cancelled is re-run" in refused["detail"]
    cancelled = api_as(world, "editor").post(f"/workflow-runs/{body['hrid']}/cancel", {}).json()
    assert cancelled["can"]["rerun"] is True
    again = api_as(world, "editor").post(f"/workflow-runs/{body['hrid']}/rerun", {}).json()
    # Nothing succeeded, so nothing's carried over.
    assert steps(again) == {"weigh": "running", "align": "waiting"}


# --- Agents ------------------------------------------------------------------------------------


@pytest.mark.parametrize("via", ["api", "mcp", "web"])
def test_later_steps_are_launched_as_the_workflow_was_started(
    world: World, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    """By the agent that started it, through MCP: so a step on a tier that needs approval
    waits for it, as a run the agent launched would (ADR 0013)."""
    from iki_server.audit import log as audit
    from iki_server.runs import approvals

    editor = api_as(world, "editor")
    kit, met = protein(editor, world.project, "kit"), protein(editor, world.project, "met")
    agent = audit.AgentInfo(client_id="notebook", client_name="Notebook", model="claude")
    with audit.using(audit.Context(via=via, oauth_client="Notebook", agent=agent)):
        run = workflows.start(
            world.users["editor"],
            workflows.workflow(WEIGH_AND_ALIGN),  # type: ignore[arg-type]
            world.project,
            {"query": [UUID(kit["id"])], "target": [UUID(met["id"])]},
            {},
        )
    assert run.via == via
    monkeypatch.setattr(approvals, "APPROVAL_TIERS", {"backend"})
    assert run.agent is not None
    weigh(worker(world))
    run_tasks()  # as the system: not in the agent's request
    align = ActionRun.objects.get(workflow_step="align")
    assert (align.via, align.client, align.agent_id) == (via, "Notebook", run.agent.pk)
    assert align.status == RunStatus.AWAITING_APPROVAL and align.approval_id is not None


@pytest.mark.parametrize("end", ["covered", "spent", "revoked", "expired_token"])
def test_a_later_step_checks_live_launch_authority(
    world: World, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    from preauthorisation_fixtures import PATH, budget, on_container
    from test_oauth import bearer, signed_in_token

    of = workflows.workflow(WEIGH_AND_ALIGN)
    assert of is not None
    on_container(monkeypatch, of.steps["align"].action)
    runner = api_as(world, "runner")
    kit, met = protein(runner, world.project, "kit"), protein(runner, world.project, "met")
    _, tokens = signed_in_token(world, "runner", scope="read write run")
    given = budget(runner, "grant", "0.50" if end == "spent" else "1", kinds=("container",))
    launched = bearer(
        tokens["access_token"],
        "POST",
        f"/workflows/{WEIGH_AND_ALIGN}/runs",
        {"project": str(world.project.pk), "inputs": {"query": kit["id"], "target": met["id"]}},
    )
    assert launched.status_code == 201, launched.content
    if end == "expired_token":
        from datetime import timedelta

        from django.utils import timezone

        from iki_server.oauth.services import AccessToken

        AccessToken.objects.filter(user=world.users["runner"]).update(
            expires=timezone.now() - timedelta(seconds=1)
        )
    if end == "revoked":
        assert runner.delete(f"{PATH}/{given['credential']}").status_code == 204
    weigh(worker(world))
    run_tasks()
    align = ActionRun.objects.get(workflow_step="align")
    assert align.status == ("queued" if end == "covered" else "awaiting_approval")

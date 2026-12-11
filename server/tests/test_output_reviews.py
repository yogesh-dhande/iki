"""Run admission and record creation use the same project review choices."""

from dataclasses import replace
from typing import Any

import pytest
from api_client import problem
from org_world import World
from test_api_entities import api_as
from test_bulk_imports import finished, lines, upload
from test_review_pins import CASE, FINDING, PURITY, chosen
from test_run_approvals import as_agent, held_backend
from test_run_results import output
from test_runs import COMPUTE, launch, protein
from test_triggers import NEW, on, run_tasks
from test_workers import keep_connection, worker, world
from test_workflows import start, weigh

from iki_server.entities.models import Entity
from iki_server.runs import catalog
from iki_server.runs.models import (
    ActionRun,
    FiringState,
    Job,
    JobState,
    RunBatch,
    TriggerFiring,
    WorkflowRun,
)
from iki_spec.model import Creates

pytestmark = pytest.mark.django_db
__all__ = ["held_backend", "keep_connection", "world"]


def set_outputs(monkeypatch: pytest.MonkeyPatch, name: str, *types: str) -> None:
    actions = catalog.actions()
    actions[name] = replace(actions[name], creates=tuple(Creates(t, "many") for t in types))
    monkeypatch.setattr(catalog, "actions", lambda: actions)


def clear_choice(world: World) -> None:
    result = api_as(world, "admin").post(
        f"/review-choices/{PURITY}/clear?project={world.project.pk}", {}
    )
    assert result.status_code == 200, result.content


def test_preview_and_launch_report_all_output_types_needing_a_choice(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_outputs(monkeypatch, COMPUTE, PURITY, CASE, FINDING, "acme/protein.Protein")
    editor = api_as(world)
    source = protein(editor, world.project)
    path = f"/actions/{COMPUTE}/output-review"

    def preview() -> dict[str, Any]:
        answer = editor.get(path, project=str(world.project.pk))
        assert answer.status_code == 200, answer.content
        body: dict[str, Any] = answer.json()
        return body

    blockers = [
        {
            "type": PURITY,
            "detail": f"Purity check has no review procedure in {world.project.name}. A project "
            "Admin chooses one in Project settings → Starters, from “Purity checks”.",
        },
        {
            "type": CASE,
            "detail": f"Release case has no review procedure in {world.project.name}. A project "
            "Admin chooses one in Project settings → Starters.",
        },
    ]
    assert preview() == {"blockers": blockers}
    single = launch(editor, world.project, {"protein": source["id"]})
    batch = editor.post(
        f"/actions/{COMPUTE}/runs/batch",
        {"project": str(world.project.pk), "each": "protein", "entities": [source["id"]]},
    )
    for answer in (single, batch):
        refused = problem(answer, 409, "output_review_unready")
        assert refused["output_review_blockers"] == blockers
        assert refused["detail"] == " ".join(b["detail"] for b in blockers)
    assert not (ActionRun.objects.exists() or RunBatch.objects.exists() or Job.objects.exists())

    chosen(world, "research", project=False, reason="Review all purity results.")
    assert preview() == {"blockers": blockers[1:]}
    chosen(world, "research", type_name=CASE)
    assert preview() == {"blockers": []}
    assert launch(editor, world.project, {"protein": source["id"]}).status_code == 201


def test_trigger_preflight_and_firing_use_current_review_setup(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_outputs(monkeypatch, COMPUTE, PURITY)
    enable = f"/projects/{world.project.pk}/triggers/{NEW}/enable"
    refused = problem(api_as(world, "admin").post(enable, {}), 409, "refused")
    assert "Purity check has no review procedure" in refused["detail"]

    chosen(world, "research")
    on(world)
    clear_choice(world)
    protein(api_as(world), world.project)
    run_tasks()
    firing = TriggerFiring.objects.get()
    assert firing.state == FiringState.FAILED and firing.run_id is None and firing.error is not None
    assert firing.error["code"] == "launch_failed"
    assert refused["detail"] in firing.error["message"]
    assert not (ActionRun.objects.exists() or Job.objects.exists())


@pytest.mark.usefixtures("held_backend")
def test_approval_checks_the_review_choice_before_releasing_held_runs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_outputs(monkeypatch, COMPUTE, PURITY)
    chosen(world, "research")
    (run,) = as_agent(world)
    clear_choice(world)
    refused = problem(
        api_as(world).post(f"/run-approvals/{run.approval_id}/approve"),
        409,
        "output_review_unready",
    )
    assert refused["output_review_blockers"][0]["type"] == PURITY
    assert Job.objects.get(run=run).state == JobState.AWAITING_APPROVAL
    assert worker(world).lease().status_code == 204


def test_workflow_checks_later_steps_before_start_and_again_at_step_launch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_outputs(monkeypatch, "acme/protein.align_pair", PURITY)
    editor = api_as(world)
    query, target = protein(editor, world.project, "kit"), protein(editor, world.project, "met")
    inputs = {"query": query["id"], "target": target["id"]}
    refused = problem(start(editor, world, inputs), 409, "output_review_unready")
    assert refused["output_review_blockers"][0]["type"] == PURITY
    assert not (WorkflowRun.objects.exists() or ActionRun.objects.exists() or Job.objects.exists())

    chosen(world, "research")
    answer = start(editor, world, inputs)
    assert answer.status_code == 201, answer.content
    clear_choice(world)
    weigh(worker(world))
    run_tasks()
    flow = WorkflowRun.objects.get(pk=answer.json()["id"])
    step = flow.steps.get(step="align")
    assert flow.status == "failed" and step.error is not None
    assert step.error == {
        "code": "launch_failed",
        "message": f"Its run couldn't start: {refused['detail']}",
    }
    assert ActionRun.objects.count() == Job.objects.count() == 1


@pytest.mark.parametrize("staged", [False, True], ids=["inline", "file"])
def test_result_import_checks_the_review_choice_after_launch(
    world: World, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, staged: bool
) -> None:
    if staged:
        request.getfixturevalue("s3")
    set_outputs(monkeypatch, COMPUTE, PURITY)
    chosen(world, "research")
    editor = api_as(world)
    source = protein(editor, world.project)
    answer = launch(editor, world.project, {"protein": source["id"]})
    assert answer.status_code == 201, answer.content
    run = answer.json()
    pod = worker(world)
    job = pod.lease().json()
    record = {"type": PURITY, "values": {"purity": 98.2}}
    document = (
        output(creates_file=upload(pod, job, lines(record))) if staged else output(creates=[record])
    )
    clear_choice(world)
    preview = editor.get(f"/actions/{COMPUTE}/output-review", project=str(world.project.pk))
    detail = preview.json()["blockers"][0]["detail"]
    reported = pod.report(job, "complete", output=document)
    assert reported.status_code == 200, reported.content
    seen = finished(world, run)
    assert seen["status"] == "rejected"
    assert seen["error"] == {
        "code": "conflict",
        "message": detail,
        "service": None,
        "retryable": None,
        "errors": [],
    }
    assert not Entity.objects.filter(type=PURITY).exists()

"""A reader gets the same wording for a status wherever that status is shown."""

from collections.abc import Iterable
from typing import Any

import pytest
from api_client import Api
from org_world import build_world
from test_requests import ask, build_lab, submit, takes
from test_workflows import started

from iki_server.entities import registry
from iki_server.entities.requests import SubmissionStatus
from iki_server.entities.values import shape
from iki_server.reviews import sync
from iki_server.runs.models import ActionRun, RunStatus, StepState, WorkflowRun, WorkflowStatus
from iki_server.status import DescribedStatus

pytestmark = pytest.mark.django_db


def assert_state_catalog(api: Api) -> None:
    """Compare the API to each deployed type's effective state declarations."""
    types = {t["name"]: t for t in api.every("/entity-types")}
    assert types.keys() == registry.types().keys() - {"iki/core.Entity"}
    procedures = sync.declared()
    shown_procedures = {p["id"]: p for p in api.every("/review-procedures")}
    assert shown_procedures.keys() == procedures.keys()
    for name, procedure in procedures.items():
        shown = {s["id"]: s for s in shown_procedures[name]["states"]}
        assert shown.keys() == procedure.states.keys(), name
        for key, state in procedure.states.items():
            assert state.label.strip() and state.description and state.description.strip(), (
                name,
                key,
            )
            assert (shown[key]["label"], shown[key]["description"]) == (
                state.label,
                state.description,
            ), (name, key)
    for name, entity_type in types.items():
        declared = {
            field.name: field for field in shape(name).fields().values() if field.type == "state"
        }
        returned = {f["name"]: f for f in entity_type["fields"] if f["type"] == "state"}
        assert declared.keys() == returned.keys(), name
        for field, spec in declared.items():
            if spec.procedure:
                assert returned[field]["values"] == list(spec.live_states), (name, field)
                assert returned[field]["states"] == [], (name, field)
                flow = api.get(f"/entity-types/{name}/flow")
                assert flow.status_code == 200, flow.content
                for option in flow.json()["review"]["flows"]:
                    procedure = procedures[option["procedure"]]
                    for shown_state in option["field"]["states"]:
                        source = procedure.states[shown_state["name"]]
                        assert (shown_state["label"], shown_state["description"]) == (
                            source.label,
                            source.description,
                        ), (name, field, option["procedure"], shown_state["name"])
                continue
            present = {state["name"]: state for state in returned[field]["states"]}
            assert set(present) == set(spec.live_states), (name, field)
            for key in spec.live_states:
                declared_state = spec.states[key]
                assert (
                    declared_state.label.strip()
                    and declared_state.description
                    and declared_state.description.strip()
                ), (
                    name,
                    field,
                    key,
                )
                assert (present[key]["label"], present[key]["description"]) == (
                    declared_state.label,
                    declared_state.description,
                ), (name, field, key)


def test_every_entity_state_is_described_by_its_type() -> None:
    world = build_world()
    assert_state_catalog(Api(world.browser("viewer")))


def assert_wording(found: dict[str, Any], status: DescribedStatus) -> None:
    assert status.label.strip() and status.description.strip(), status.value
    assert found == {"name": status.value, "label": status.label, "description": status.description}


def test_a_run_and_its_workflow_step_return_the_same_status_wording() -> None:
    world = build_world()
    flow = started(world)
    api = Api(world.browser("editor"))
    path = f"/workflow-runs/{flow['id']}"
    step = next(s for s in flow["steps"] if s["run"])
    run = ActionRun.objects.filter(pk=step["run"]["id"])
    # Keep one run and visit its stored statuses. The endpoints read the real database
    # and serialize the result even for short-lived states such as a parked run.
    for status in RunStatus:
        assert run.update(status=status) == 1
        response = api.get(f"/runs/{step['run']['id']}")
        assert response.status_code == 200, (status, response.content)
        assert response.json()["status"] == status.value
        assert_wording(response.json()["status_info"], status)
        workflow = api.get(path)
        assert workflow.status_code == 200, (status, workflow.content)
        other = next(s for s in workflow.json()["steps"] if s["id"] == step["id"])["run"]
        assert other["status"] == status.value
        assert_wording(other["status_info"], status)


def test_workflow_and_step_states_have_their_own_wording() -> None:
    world = build_world()
    made = started(world)
    api = Api(world.browser("editor"))
    path = f"/workflow-runs/{made['id']}"
    workflow = WorkflowRun.objects.get(pk=made["id"])
    first = made["steps"][0]["id"]
    steps = workflow.steps.filter(step=first)
    cases: Iterable[tuple[WorkflowStatus, StepState]] = (
        (status, state) for status in WorkflowStatus for state in StepState
    )
    for status, state in cases:
        WorkflowRun.objects.filter(pk=workflow.pk).update(status=status)
        assert steps.update(state=state) == 1
        response = api.get(path)
        assert response.status_code == 200, (status, state, response.content)
        body = response.json()
        assert body["status"] == status.value
        assert_wording(body["status_info"], status)
        step = next(s for s in body["steps"] if s["id"] == first)
        assert step["state"] == state.value
        assert_wording(step["state_info"], state)


def test_a_request_shows_its_submission_wording_before_and_after_sending() -> None:
    lab = build_lab(build_world())
    takes(lab)
    ref = ask(lab)["id"]
    api = lab.api("editor")
    for status in SubmissionStatus:
        if status == SubmissionStatus.SENT:
            sent = submit(lab, ref)
            assert sent.status_code == 200, sent.content
        response = api.get(f"/entities/{ref}/request")
        assert response.status_code == 200, response.content
        info = response.json()["request"]["request"]
        assert info["submitted"] is (status == SubmissionStatus.SENT)
        assert_wording(info["submission_info"], status)

"""`run-spec/v1` says what a run keeps of its action or workflow, as the model writes it
(ADR 0413): each attribute's name, whether it's required, and its default."""

import dataclasses
import json
from typing import Any

import pytest

from iki_spec import model, schemas
from iki_spec.model import (
    CONDITION_OPERATORS,
    FIELD_TYPES,
    TIERS,
    Action,
    Field,
    Resources,
    Workflow,
    action_from_dict,
    action_to_dict,
    workflow_from_dict,
    workflow_to_dict,
)

#: Each of the schema's definitions, by the dataclass it describes.
DEFINITIONS = {
    model.Action: "action",
    model.Input: "input",
    model.DerivedFrom: "derivedFrom",
    model.Field: "param",
    model.Creates: "creates",
    model.Updates: "updates",
    model.HoldEffect: "hold",
    model.Keeps: "keeps",
    model.Resources: "resources",
    model.Secret: "secret",
    model.ApiUse: "apiUse",
    model.OutsideApi: "outsideApi",
    model.ApiCredential: "apiCredential",
    model.ApiJobs: "apiJobs",
    model.ApiWebhook: "apiWebhook",
    model.Metric: "metric",
    model.Software: "software",
    model.LaunchCheck: "launchCheck",
    model.Workflow: "workflow",
    model.WorkflowStep: "workflowStep",
    model.Condition: "condition",
    model.Approval: "approval",
}


def _default(f: dataclasses.Field[Any]) -> Any:
    if f.default is not dataclasses.MISSING:
        value = f.default
    else:
        assert f.default_factory is not dataclasses.MISSING
        value = f.default_factory()
    return json.loads(json.dumps(model._to_json(value)))


@pytest.mark.parametrize("cls", DEFINITIONS, ids=lambda c: c.__name__)
def test_each_definition_is_its_dataclass(cls: type) -> None:
    definition = schemas.load("run-spec")["$defs"][DEFINITIONS[cls]]
    declared = {f.name: f for f in dataclasses.fields(cls)}
    assert definition["additionalProperties"] is False
    assert list(definition["properties"]) == list(declared)
    required = [
        n
        for n, f in declared.items()
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    ]
    assert definition.get("required", []) == required
    for name, f in declared.items():
        if name not in required:
            # The default a dump that leaves it out reads as: part of format 1.
            assert definition["properties"][name]["default"] == _default(f), name
        assert definition["properties"][name]["description"], name
    assert definition["description"]


def test_its_values_are_the_models() -> None:
    defs = schemas.load("run-spec")["$defs"]
    # A worker's tier, or Iki's own task runner's.
    assert defs["action"]["properties"]["tier"]["enum"] == [*TIERS, "server"]
    assert defs["stepPin"]["properties"]["tier"]["enum"] == list(TIERS)
    assert defs["condition"]["properties"]["operator"]["enum"] == list(CONDITION_OPERATORS)
    # Iki's own actions keep params of any field type, not only those a plugin declares.
    assert defs["param"]["properties"]["type"]["enum"] == list(FIELD_TYPES)


def test_a_dump_leaves_out_what_is_at_its_default() -> None:
    action = Action(
        plugin="acme/lab", name="weigh", tier="backend", environment="tools", command=("weigh",)
    )
    assert action_to_dict(action) == {
        "plugin": "acme/lab",
        "name": "weigh",
        "tier": "backend",
        "environment": "tools",
        "command": ["weigh"],
    }
    assert action_from_dict(action_to_dict(action)) == action
    # A value of another type is never its default, however Python compares them.
    sized = dataclasses.replace(action, resources=Resources(gpu_count=1), batchable=True)
    assert action_to_dict(sized)["resources"] == {"gpu_count": 1}
    assert action_to_dict(sized)["batchable"] is True
    workflow = Workflow(plugin="acme/lab", name="weigh_all", params={"n": Field("n", "int")})
    assert workflow_to_dict(workflow) == {
        "plugin": "acme/lab",
        "name": "weigh_all",
        "params": {"n": {"name": "n", "type": "int"}},
    }
    assert workflow_from_dict(workflow_to_dict(workflow)) == workflow


def test_each_dump_follows_it() -> None:
    action = Action(
        plugin="acme/lab", name="weigh", tier="backend", environment="tools", command=("weigh",)
    )
    assert not schemas.check("run-spec", action_to_dict(action))
    assert schemas.check("run-spec", {**action_to_dict(action), "tier": "laptop"})
    workflow = Workflow(plugin="acme/lab", name="weigh_all")
    assert not schemas.check("run-spec", {"workflow": workflow_to_dict(workflow), "tiers": {}})

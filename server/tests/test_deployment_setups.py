"""A deployment's advertised capabilities agree with what its APIs let people do."""

import pytest
from api_client import Api, problem
from deployment_setups import (
    CALCULATION_REASON,
    DeploymentSetup,
    calculation_path,
)
from deployment_setups import (
    deployment_setup as deployment_setup,
)
from test_provisioning import provision, scim
from test_runs import protein
from test_signatures import at_idp, lot, start
from test_slurm import COLABFOLD, login_node
from test_workers import keep_connection as keep_connection

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("deployment_setup", ["scim"], indirect=True)
def test_scim_owns_a_provisioned_persons_activation(deployment_setup: DeploymentSetup) -> None:
    world = deployment_setup.world
    token = deployment_setup.scim_token
    assert token is not None
    person = provision(token, "operator@example.com", "Instrument Operator")
    admin, editor = Api(world.browser("org_admin")), Api(world.browser("editor"))
    assert admin.get("/me").json()["can"]["manage_org"] is True
    assert editor.get("/me").json()["can"]["manage_org"] is False
    assert admin.get(f"/users/{person}").json()["active"] is True
    refused = problem(admin.patch(f"/users/{person}", {"active": False}), 409, "refused")
    assert "managed by your identity provider" in refused["detail"]
    problem(editor.patch(f"/users/{person}", {"active": False}), 403, "forbidden")
    updated = scim(
        token,
        "PATCH",
        f"/Users/{person}",
        {
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
            "Operations": [{"op": "replace", "path": "active", "value": False}],
        },
    )
    assert updated["active"] is False
    assert admin.get(f"/users/{person}").json()["active"] is False


@pytest.mark.parametrize("deployment_setup", ["second-factor"], indirect=True)
def test_a_signing_requires_the_second_factor_the_api_reports(
    deployment_setup: DeploymentSetup,
) -> None:
    world, idp = deployment_setup.world, deployment_setup.idp
    assert idp is not None
    editor, viewer = Api(world.browser("editor")), Api(world.browser("viewer"))
    record = lot(world)
    ref = record["id"]
    offered = editor.get("/me/signing").json()
    assert offered["can_sign"] is True and offered["requires_second_factor"] is True
    assert any(s["allowed"] for s in record["can"]["sign"] if s["to"] == "in_review")
    assert not any(
        s["allowed"]
        for s in viewer.get(f"/entities/{ref}").json()["can"]["sign"]
        if s["to"] == "in_review"
    )
    rejected = start(editor, ref, "in_review")
    at_idp(editor, idp, rejected, sub="uid-editor", amr=["pwd"])
    failed = editor.get(f"/signings/{rejected['id']}").json()
    assert failed["status"] == "failed" and "second factor" in failed["message"]
    assert editor.get(f"/entities/{ref}").json()["revision"] == record["revision"]
    signed = start(editor, ref, "in_review")
    at_idp(editor, idp, signed, sub="uid-editor", amr=["pwd", "otp"])
    done = editor.get(f"/signings/{signed['id']}").json()
    assert done["status"] == "signed" and done["set"] is True
    proof = editor.get(f"/signatures/{done['signature']}").json()["authentication"]
    assert proof["assurance"] == "oidc_amr" and proof["methods"] == ["pwd", "otp"]


@pytest.mark.parametrize("deployment_setup", ["calculation-off"], indirect=True)
def test_a_disabled_calculation_reports_why_and_waits_for_an_admin(
    deployment_setup: DeploymentSetup,
) -> None:
    world = deployment_setup.world
    admin, editor = Api(world.browser("admin")), Api(world.browser("editor"))
    path = calculation_path(world)
    state = admin.get(path)
    assert state.json()["enabled"] is False and state.json()["reason"] == CALCULATION_REASON
    assert state.json()["can"] == {"enable": True, "disable": False}
    assert editor.get(path).json()["can"] == {"enable": False, "disable": False}
    headers = {"If-Match": state["ETag"]}
    problem(editor.post(f"{path}/enable", headers=headers), 403, "forbidden")
    record = protein(editor, world.project)
    (pending,) = editor.get(f"/entities/{record['id']}").json()["needs_recalculation"]
    assert pending["turned_off"] == CALCULATION_REASON and pending["run"] is None
    assert admin.post(f"{path}/enable", headers=headers).status_code == 200
    (pending,) = editor.get(f"/entities/{record['id']}").json()["needs_recalculation"]
    assert pending["turned_off"] is None and pending["run"] is not None


@pytest.mark.parametrize("deployment_setup", ["slurm"], indirect=True)
def test_a_slurm_binding_the_api_offers_places_the_run_on_that_cluster(
    deployment_setup: DeploymentSetup,
) -> None:
    world = deployment_setup.world
    runner, viewer = Api(world.browser("runner")), Api(world.browser("viewer"))
    action = runner.get(f"/actions/{COLABFOLD}").json()
    assert action["available"] is True and action["unavailable_reason"] is None
    assert f"{action['plugin']}.{action['environment']}" == "acme/prediction.colabfold"
    clusters = Api(world.browser("compute_admin")).every("/compute/slurm-clusters")
    (cluster,) = clusters
    assert cluster["name"] == "hpc1"
    (template,) = cluster["templates"]
    assert template["name"] == "hpc-gpu"
    record = protein(runner, world.project)
    launch = {"project": str(world.project.pk), "inputs": {"protein": record["id"]}}
    problem(viewer.post(f"/actions/{COLABFOLD}/runs", launch), 403, "forbidden")
    result = runner.post(f"/actions/{COLABFOLD}/runs", launch)
    assert result.status_code == 201, result.content
    leased = login_node(world).lease()
    assert leased.status_code == 200, leased.content
    placed = leased.json()["job"]["slurm"]
    assert (placed["cluster"], placed["template"], placed["partition"]) == (
        cluster["name"],
        template["name"],
        template["partition"],
    )
    assert runner.get(f"/runs/{result.json()['id']}").json()["status"] == "running"

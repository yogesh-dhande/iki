"""Bench work done from a notebook entry's step (ADR 0335): stock drawn for the step and the
analysis launched from it, each recorded once against the step whatever its retries."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from api_client import Api, problem
from django.db import connection
from org_world import World, build_world
from test_amounts import sample
from test_notebook_entries import AUTHOR, choose, response, section
from test_notebook_protocols import approve, protocol, publish, start_with, step
from test_runs import COMPUTE, protein
from test_signatures import ready
from test_states import roles

from iki_server.amounts.models import Amount, Movement
from iki_server.audit.models import AuditEvent
from iki_server.entities import protocols, services
from iki_server.entities.models import Entity, NotebookStepWork
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.reviews import choices
from iki_server.runs import catalog
from iki_server.runs.models import ActionRun, RunBatch

pytestmark = pytest.mark.django_db

APPROVER = "iki/core.protocol_approver"
PUBLISHER = "iki/core.protocol_publisher"


def _world() -> World:
    catalog.compute.cache_clear()
    world = build_world()
    roles(world, editor=(AUTHOR,), admin=(APPROVER, PUBLISHER), viewer=(PUBLISHER,))
    ready(world)
    choose(world, "author_signed")
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    return world


@pytest.fixture
def world() -> Iterator[World]:
    yield _world()
    catalog.compute.cache_clear()


def api(world: World, who: str = "editor") -> Api:
    return Api(world.browser(who))


def bench_entry(world: World) -> tuple[dict[str, Any], list[str]]:
    """An entry running a published method with two steps: it, and its steps' block IDs."""
    _, version = protocol(
        world,
        body=[
            section("Purification"),
            step("Thaw the lysate on ice."),
            step("Run the purity assay.", required=False),
        ],
    )
    approve(world, version)
    response(publish(world, version))
    entry = response(start_with(world, version, title="ABL1 purification, batch 7"), 201)
    steps = [b["block_id"] for b in entry["values"]["body"] if b["kind"] == "step"]
    assert len(steps) == 2
    return entry, steps


def given_step(entry: dict[str, Any], block: str, key: str) -> dict[str, Any]:
    return {"entry": entry["hrid"], "block_id": block, "idempotency_key": key}


def draw(
    world: World, record: dict[str, Any], step_in: dict[str, Any], who: str = "editor", **kw: Any
) -> Any:
    return api(world, who).post(
        f"/entities/{record['id']}/amount/draw",
        {"amount": {"value": "10", "unit": "uL"}, "reason": "Lysate for the assay", **kw}
        | {"step": step_in},
    )


def test_a_draw_for_a_step_is_recorded_once_whatever_its_retries(world: World) -> None:
    entry, (thaw, assay) = bench_entry(world)
    lysate = sample(world, "ABL1 lysate", {"value": "100", "unit": "uL"})
    key = str(uuid4())

    first = response(draw(world, lysate, given_step(entry, thaw, key)))
    retried = response(draw(world, lysate, given_step(entry, thaw, key)))
    assert retried["movement"]["id"] == first["movement"]["id"]
    assert first["movement"]["used_in"] == entry["id"]
    assert Movement.objects.filter(entity_id=lysate["id"], kind="drawn").count() == 1
    assert Amount.objects.get(entity_id=lysate["id"]).value == Decimal(90)
    assert NotebookStepWork.objects.filter(entity_id=entry["id"]).count() == 1
    events = AuditEvent.objects.filter(action="notebook.step_work_recorded", target_id=entry["id"])
    assert [(e.data["kind"], e.data["step"]) for e in events] == [("draw", thaw)]

    # The entry's own receipt of the draw, part of what its signature covers, names the step.
    made = Entity.objects.get(pk=entry["id"])
    values = services.current_values_of([made])[made.pk]
    (receipt,) = values["material_draws"]
    assert receipt["step"] == thaw and receipt["movement"] == first["movement"]["id"]

    # The key is the step's piece of work: another step, record or kind of work can't take
    # it, and a new key is new work.
    for wrong in (
        draw(world, lysate, given_step(entry, assay, key)),
        draw(
            world,
            sample(world, "Other", {"value": "5", "unit": "uL"}),
            given_step(entry, thaw, key),
        ),
        api(world).post(
            f"/actions/{COMPUTE}/runs",
            {
                "project": str(world.project.pk),
                "inputs": {"protein": protein(api(world), world.project)["id"]},
                "step": given_step(entry, thaw, key),
            },
        ),
    ):
        assert "#/step/idempotency_key" in {
            e["pointer"] for e in problem(wrong, 422, "validation_failed")["errors"]
        }
    response(draw(world, lysate, given_step(entry, thaw, str(uuid4()))))
    assert Amount.objects.get(entity_id=lysate["id"]).value == Decimal(80)

    listed = response(api(world, "viewer").get(f"/notebook-entries/{entry['id']}/step-work"))
    assert [(w["kind"], w["step"]) for w in listed["items"]] == [("draw", thaw), ("draw", thaw)]
    shown = listed["items"][0]
    assert shown["draw"]["record"] == lysate["id"] and shown["draw"]["amount"] == "10"
    assert shown["draw"]["unit_symbol"] == "μL" and shown["user"]["name"] == "Editor"
    assert listed["refs"][lysate["id"]]["hrid"] == lysate["hrid"]


def test_a_run_launched_from_a_step_is_recorded_once(world: World) -> None:
    entry, (thaw, assay) = bench_entry(world)
    made = protein(api(world), world.project)
    key = str(uuid4())
    body = {
        "project": str(world.project.pk),
        "inputs": {"protein": made["id"]},
        "step": given_step(entry, assay, key),
    }
    first = response(api(world).post(f"/actions/{COMPUTE}/runs", body), 201)
    retried = response(api(world).post(f"/actions/{COMPUTE}/runs", body), 201)
    assert retried["id"] == first["id"]
    assert ActionRun.objects.filter(action=COMPUTE).count() == 1

    batch = {
        "project": str(world.project.pk),
        "each": "protein",
        "entities": [made["id"], protein(api(world), world.project, "src")["id"]],
        "step": given_step(entry, assay, str(uuid4())),
    }
    launched = response(api(world).post(f"/actions/{COMPUTE}/runs/batch", batch), 201)
    again = response(api(world).post(f"/actions/{COMPUTE}/runs/batch", batch), 201)
    assert again["batch"]["id"] == launched["batch"]["id"]
    assert [r["id"] for r in again["runs"]] == [r["id"] for r in launched["runs"]]
    assert RunBatch.objects.count() == 1 and ActionRun.objects.count() == 3

    listed = response(api(world).get(f"/notebook-entries/{entry['hrid']}/step-work"))
    assert [(w["kind"], w["step"]) for w in listed["items"]] == [
        ("run", assay),
        ("batch", assay),
    ]
    assert listed["items"][0]["run"]["hrid"] == first["hrid"]
    assert listed["items"][1]["batch"]["size"] == 2

    # A step's analysis runs in the entry's project.
    elsewhere = Project.objects.create(team=world.team, name="Assay development")
    ProjectMembership.objects.create(
        project=elsewhere, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    moved = {**body, "project": str(elsewhere.pk), "step": given_step(entry, thaw, str(uuid4()))}
    refused = problem(api(world).post(f"/actions/{COMPUTE}/runs", moved), 422, "validation_failed")
    assert {e["pointer"] for e in refused["errors"]} == {"#/step/entry"}
    assert ActionRun.objects.count() == 3


def test_work_is_recorded_only_from_a_step_its_editors_can_change(world: World) -> None:
    entry, (thaw, _) = bench_entry(world)
    lysate = sample(world, "ABL1 lysate", {"value": "100", "unit": "uL"})
    prose_block = next(b["block_id"] for b in entry["values"]["body"] if b["kind"] != "step")

    not_a_step = problem(
        draw(world, lysate, given_step(entry, prose_block, str(uuid4()))), 422, "validation_failed"
    )
    assert {e["pointer"] for e in not_a_step["errors"]} == {"#/step/block_id"}
    unknown = {"entry": "NBK-999999", "block_id": thaw, "idempotency_key": str(uuid4())}
    assert {
        e["pointer"]
        for e in problem(draw(world, lysate, unknown), 422, "validation_failed")["errors"]
    } == {"#/step/entry"}
    # A Viewer of the project can't draw into its entry; nor an outsider read what it did.
    assert draw(world, lysate, given_step(entry, thaw, str(uuid4())), "viewer").status_code == 403
    assert (
        api(world, "outsider").get(f"/notebook-entries/{entry['id']}/step-work").status_code == 404
    )

    # Once its review locks it, work is no longer recorded against it.
    Entity.objects.filter(pk=entry["id"]).update(locked_by=["review"])
    locked = draw(world, lysate, given_step(entry, thaw, str(uuid4())))
    assert locked.status_code == 409, locked.content
    assert not Movement.objects.filter(entity_id=lysate["id"], kind="drawn").exists()
    assert not NotebookStepWork.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_the_same_key_sent_twice_at_once_draws_once() -> None:
    world = _world()
    entry, (thaw, _) = bench_entry(world)
    lysate = sample(world, "ABL1 lysate", {"value": "100", "unit": "uL"})
    key = str(uuid4())
    meet = Barrier(2)

    def attempt(_: int) -> str:
        try:
            meet.wait()
            return str(
                response(draw(world, lysate, given_step(entry, thaw, key)))["movement"]["id"]
            )
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        ids = set(pool.map(attempt, range(2)))
    assert len(ids) == 1
    assert Movement.objects.filter(entity_id=lysate["id"], kind="drawn").count() == 1
    assert Amount.objects.get(entity_id=lysate["id"]).value == Decimal(90)
    assert NotebookStepWork.objects.count() == 1
    catalog.compute.cache_clear()

"""Holds (ADR 0321): who sets a container's hold, who lifts it and what it stops, through
the API; and the stock made from a withdrawn container, held as it was, only when it was
made from it."""

import json
import os
import runpy
import sys
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from api_client import Api, problem
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from first_party_dependencies import PLUGINS, ROOT, build_order
from org_world import build_world
from test_plugin_migrations import database, django, iki, migrate, sync

from iki_server.accounts.models import User
from iki_server.amounts import services as amounts
from iki_server.amounts.models import Amount
from iki_server.audit.log import AgentInfo
from iki_server.audit.models import Agent
from iki_server.entities import holding, search, services
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.runs import catalog, queue, results, triggers
from iki_server.runs import services as runs
from iki_server.runs.models import ActionRun, FiringState, Job, TriggerFiring
from iki_spec.compute import Binding

__all__ = ["database"]

PLUGIN = PLUGINS / "inventory"
COORDINATOR, QA = "iki/lab_roles.coordinator", "iki/lab_roles.qa"
#: A 2–8 °C fridge's alarm, as a deviation records it.
EXCURSION = "Fridge FR-04 (2–8 °C) alarmed at 14 °C for 3 h overnight; DEV-2026-041 open."


def test_a_hold_says_who_lifts_it_and_stops_what_it_says(tmp_path: Path, database: str) -> None:
    build = tmp_path / "build"
    built = iki("plugin", "build", *build_order(PLUGIN), "--output", build, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    checked = django(
        build,
        database,
        "-c",
        "import django; django.setup(); "
        "from test_record_holds import exercise_holds; "
        "exercise_holds()",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def grant(project: Project, user: User, *roles: str) -> None:
    membership = ProjectMembership.objects.get(project=project, user=user)
    for role in roles:
        LabRoleGrant.objects.create(membership=membership, role=role)
    permissions.forget(user)


def exercise_holds() -> None:
    world = build_world()
    # Mia coordinates the lab's stock; Quinn is QA, and coordinates it too.
    mia, quinn = world.users["editor"], world.users["admin"]
    grant(world.project, mia, COORDINATOR)
    grant(world.project, quinn, QA, COORDINATOR)
    as_mia, as_quinn = Api(world.browser("editor")), Api(world.browser("admin"))
    viewer = Api(world.browser("viewer"))

    def make(fields: Mapping[str, Any]) -> Entity:
        made = services.create(mia, "iki/inventory.Tube", world.project, fields).entity
        return Entity.objects.get(pk=made.pk)

    antibody = services.create(
        mia, "iki/core.Collection", world.project, {"name": "mAb-17 drug substance, lot 4471"}
    ).entity
    fields = {"name": "mAb-17 2 mg/mL", "contents": str(antibody.pk)}
    vial = make(fields)
    amounts.record(mia, vial, amounts.Given.of({"value": 2000, "unit": "uL"}))
    bench = make({**fields, "name": "mAb-17 working stock"})
    amounts.record(mia, bench, amounts.Given.of({"value": 100, "unit": "uL"}))
    path = f"/entities/{vial.pk}"
    fifty = amounts.Given.of({"value": 50, "unit": "uL"})

    # Its type says who may hold it, and as which roles: Quinn holds two, so says which.
    read = as_quinn.get(path)
    assert read.json()["hold"] is None
    can = read.json()["can"]["hold"]
    assert (can["set"], [r["name"] for r in can["set_as"]], can["lift"]) == (
        True,
        [COORDINATOR, QA],
        False,
    )
    assert viewer.get(path).json()["can"]["hold"]["set"] is False
    etag = {"If-Match": read["ETag"]}
    needs_role = problem(
        as_quinn.post(f"{path}/hold", {"reason": EXCURSION}, headers=etag),
        422,
        "hold_role_required",
    )
    assert [e["pointer"] for e in needs_role["errors"]] == ["#/role"]
    problem(
        as_quinn.post(
            f"{path}/hold", {"reason": EXCURSION, "role": QA}, headers={"If-Match": '"9"'}
        ),
        412,
        "stale",
    )
    # Held for its fridge's excursion, as QA, in the web app.
    held = as_quinn.post(f"{path}/hold", {"reason": EXCURSION, "role": QA}, headers=etag)
    assert held.status_code == 200, held.content
    hold = held.json()["hold"]
    assert (hold["reason"], hold["held_as"], hold["held_as_label"], hold["via"]) == (
        EXCURSION,
        QA,
        "Sample and result QA",
        "web",
    )
    assert hold["held_by"]["id"] == str(quinn.pk)
    assert [r["name"] for r in hold["lifted_by"]] == [QA]
    assert hold["blocks"] == ["draw", "transfer", "split"]
    assert held.json()["values"]["on_hold"] is True
    revision = Revision.objects.get(entity=vial, number=held.json()["revision"])
    assert (revision.kind, revision.reason) == ("held", EXCURSION)
    problem(
        as_quinn.post(f"{path}/hold", {"reason": EXCURSION, "role": QA}, headers=seen(held)),
        409,
        "already_on_hold",
    )

    # Nothing is drawn, transferred or split from it, nor transferred into it, and each
    # refusal says why.
    vial.refresh_from_db()
    for refused in (
        lambda: amounts.draw(mia, vial, fifty, confirm=vial.hrid),
        lambda: amounts.transfer(mia, vial, bench, fifty),
        lambda: amounts.split(mia, vial, 2, fifty),
        lambda: amounts.transfer(mia, bench, vial, fifty),
    ):
        with pytest.raises(amounts.Wrong, match="DEV-2026-041"):
            refused()
    assert Amount.objects.get(entity=vial).value == 2000

    # An edit doesn't set or lift it: only a hold does.
    for values in ({"on_hold": False}, {"hold_reason": "Fine"}, {"held_as": COORDINATOR}):
        edited = as_quinn.patch(
            path, {"values": values, "reason": "Excursion assessed"}, headers=seen(held)
        )
        assert edited.status_code == 422, edited.content
        [pointer] = [e["pointer"] for e in edited.json()["errors"]]
        assert pointer == f"#/values/{next(iter(values))}"
    # Mia coordinates, so lifts a coordinator's hold, but not QA's.
    theirs = as_mia.get(path).json()
    assert theirs["can"]["hold"]["lift"] is False
    assert "QA" in theirs["can"]["hold"]["lift_why_not"]
    not_hers = as_mia.post(f"{path}/hold/lift", {"reason": "Looks fine"}, headers=seen(held))
    assert not_hers.status_code == 403, not_hers.content
    # QA lifts it, saying why; nothing else changes.
    lifted = as_quinn.post(
        f"{path}/hold/lift",
        {"reason": "Stability data support 3 h at ≤ 25 °C; DEV-2026-041 closed, no impact."},
        headers=seen(held),
    )
    assert lifted.status_code == 200, lifted.content
    assert lifted.json()["hold"] is None
    assert lifted.json()["values"]["on_hold"] is False
    assert lifted.json()["values"].get("hold_reason") is None
    assert lifted.json()["values"]["name"] == "mAb-17 2 mg/mL"
    problem(
        as_quinn.post(f"{path}/hold/lift", {"reason": "Again"}, headers=seen(lifted)),
        409,
        "not_on_hold",
    )
    vial.refresh_from_db()
    amounts.draw(mia, vial, fifty, confirm=vial.hrid, reason="Binding assay")
    # A coordinator's hold, Mia's for a smudged label, is lifted by a coordinator or QA.
    vial.refresh_from_db()
    holding.hold(mia, vial, "Label smudged; barcode unreadable.", expected_revision=vial.revision)
    vial.refresh_from_db()
    assert services.current_values_of([vial])[vial.pk]["held_as"] == COORDINATOR
    holding.lift(quinn, vial, "Relabelled and scanned.", expected_revision=vial.revision)
    # One search finds what's on hold.
    bench.refresh_from_db()
    holding.hold(mia, bench, "Cloudy after thawing.", expected_revision=bench.revision)
    on_hold = search.Search(
        type="iki/inventory.Container",
        project=world.project.pk,
        where={"field": "on_hold", "op": "eq", "value": True},
    )
    assert [e.hrid for e in search.queryset(mia, on_hold)] == [bench.hrid]

    _derived_holds(world, mia, quinn)


def seen(response: Any) -> dict[str, str]:
    return {"If-Match": response["ETag"]}


def _derived_holds(world: Any, mia: User, quinn: User) -> None:
    """A split and a transfer make two aliquots of a vial QA holds. Mia, a coordinator,
    holds the split one by the action, and the trigger, turned on by Ada, a project admin
    with no lab role, holds the other. Each hold names who extended it, as their own role
    or none, says it's held because the vial is, as QA, with QA's reason, and is lifted
    only by QA. A tube of the same material that wasn't made from the vial isn't held: an
    action given it is refused as it's launched."""
    portion = amounts.Given.of({"value": 100, "unit": "uL"})
    ada = User.objects.create_user("ada.lindqvist@example.com", "Ada Lindqvist")
    ProjectMembership.objects.create(project=world.project, user=ada, role=ProjectRole.ADMIN)
    permissions.forget(ada)

    def make(name: str) -> Entity:
        made = services.create(
            mia,
            "iki/inventory.Tube",
            world.project,
            {"name": name, "contents": str(material.pk)},
        ).entity
        return Entity.objects.get(pk=made.pk)

    material = services.create(
        mia, "iki/core.Collection", world.project, {"name": "Anti-CD3 OKT3, lot 0112"}
    ).entity
    source = make("OKT3 1 mg/mL")
    amounts.record(mia, source, amounts.Given.of({"value": 1000, "unit": "uL"}))
    (aliquot,) = amounts.split(mia, source, 1, portion).aliquots
    working = make("OKT3 working dilution")
    amounts.transfer(mia, source, working, portion)
    other_lot = make("OKT3 lot 0131")
    env = "iki/inventory.stock-tools"
    catalog.compute().bindings[env] = Binding(environment=env, templates=(("backend-small", 0),))
    action = catalog.action("iki/inventory.hold_withdrawn")
    assert action is not None

    def execute(run: ActionRun) -> dict[str, Any]:
        """Runs it as the worker does, and returns its output."""
        job = Job.objects.get(run=run)
        job.lease_token, job.lease_expires_at = uuid4(), timezone.now() + queue.LEASE_TTL
        with TemporaryDirectory() as tmp:
            input_file, output_file = Path(tmp) / "input.json", Path(tmp) / "output.json"
            given = queue.payload(job, run)
            assert {e["derived_from"] for e in given["inputs"]["tubes"]} == {str(source.pk)}
            input_file.write_text(json.dumps(given))
            # As the worker runs it: its directory first, for the action helper beside it.
            scripts = str(PLUGIN / "scripts")
            with (
                patch.dict(os.environ, IKI_INPUT=str(input_file), IKI_OUTPUT=str(output_file)),
                patch.object(sys, "path", [scripts, *sys.path]),
            ):
                runpy.run_path(str(PLUGIN / "scripts" / "hold.py"), run_name="__main__")
            output: dict[str, Any] = json.loads(output_file.read_text())
            return output

    def commit(run: ActionRun, output: dict[str, Any]) -> None:
        with transaction.atomic():
            results.commit(ActionRun.objects.select_for_update().get(pk=run.pk), output)

    # QA holds the vial.
    source.refresh_from_db()
    holding.hold(quinn, source, EXCURSION, expected_revision=source.revision, role=QA)
    source.refresh_from_db()
    held_at = source.revision
    why = f"Held because {source.hrid} is on hold (Sample and result QA: {EXCURSION})"

    # Given a tube that wasn't split or transferred from it, the run isn't launched.
    with pytest.raises(Invalid) as stray:
        runs.launch(
            mia, action, world.project, {"source": [source.pk], "tubes": [other_lot.pk]}, {}
        )
    assert stray.value.errors == {
        "inputs/tubes": [f"{other_lot.hrid} wasn't made from {source.hrid}, up to 10 steps on."]
    }

    # Mia holds the aliquot by the action, with her reason after QA's.
    run = runs.launch(
        mia,
        action,
        world.project,
        {"source": [source.pk], "tubes": [aliquot.pk]},
        {},
        reason="Aliquot AL-3 was split from it before the alarm.",
    )
    # Her lab's MCP client asked for it: the hold names the agent, and her as its person.
    identity = AgentInfo(client_id="lab-notebook", client_name="Lab notebook assistant")
    agent = Agent.objects.create(key=identity.key(), **asdict(identity))
    ActionRun.objects.filter(pk=run.pk).update(agent=agent)
    run.refresh_from_db()
    commit(run, execute(run))
    aliquot.refresh_from_db()
    mine = services.current_values_of([aliquot])[aliquot.pk]
    assert (mine["on_hold"], mine["held_as"]) == (True, COORDINATOR)
    assert mine["hold_reason"] == f"{why} Aliquot AL-3 was split from it before the alarm."
    assert (mine["held_because"], mine["held_because_revision"]) == (source.pk, held_at)
    held = Revision.objects.get(entity=aliquot, number=aliquot.revision)
    assert (held.kind, held.user_id, held.via, held.agent_id) == ("held", mia.pk, "run", agent.pk)
    shown = Api(world.browser("editor")).get(f"/entities/{aliquot.pk}").json()["hold"]
    assert (shown["held_by"]["id"], shown["held_as"], shown["agent"]) == (
        str(mia.pk),
        COORDINATOR,
        "Lab notebook assistant",
    )
    because = shown["because"]
    assert (because["hrid"], because["revision"], because["held_as"]) == (
        source.hrid,
        held_at,
        QA,
    )
    assert (because["reason"], because["held_by"]["id"]) == (EXCURSION, str(quinn.pk))
    assert [r["name"] for r in shown["lifted_by"]] == [QA]
    assert because["lifted"] is None
    # QA lifts the vial's hold: the aliquot's stays, and says the hold it extends was lifted,
    # by whom and at which revision.
    source.refresh_from_db()
    holding.lift(quinn, source, "Excursion assessed: no impact.", expected_revision=source.revision)
    source.refresh_from_db()
    still = Api(world.browser("editor")).get(f"/entities/{aliquot.pk}").json()["hold"]
    assert still["because"]["revision"] == held_at
    assert still["because"]["lifted"]["revision"] == source.revision
    assert still["because"]["lifted"]["lifted_by"]["id"] == str(quinn.pk)
    holding.hold(quinn, source, EXCURSION, expected_revision=source.revision, role=QA)
    # It extends QA's hold, so Mia, a coordinator, doesn't lift it, though she set it.
    with pytest.raises(PermissionDenied, match="extends one set as Sample and result QA"):
        holding.lift(mia, aliquot, "Not needed", expected_revision=aliquot.revision)
    holding.lift(
        quinn,
        aliquot,
        "AL-3 assessed with the vial: no impact.",
        expected_revision=aliquot.revision,
    )

    # The trigger, turned on by Ada, holds the working dilution as no role: she holds none.
    trigger = triggers.enable(ada, world.project, "iki/inventory.hold_derived_tubes")

    def fire() -> ActionRun:
        source.refresh_from_db()
        if not holding.is_held(source):
            holding.hold(quinn, source, EXCURSION, expected_revision=source.revision, role=QA)
            source.refresh_from_db()
        firing = TriggerFiring.objects.get(trigger=trigger, entity=source, revision=source.revision)
        triggers.fire(str(firing.pk))
        firing.refresh_from_db()
        assert firing.state == FiringState.LAUNCHED, firing.error
        launched = firing.run
        assert launched is not None
        assert {(i.name, i.entity_id) for i in launched.inputs.all()} == {
            ("source", source.pk),
            ("tubes", aliquot.pk),
            ("tubes", working.pk),
        }
        return launched

    # QA lifts the vial's hold before the run's results come back: nothing is held.
    source.refresh_from_db()
    holding.lift(
        quinn, source, "Re-assessing with the stock trigger on.", expected_revision=source.revision
    )
    stale = fire()
    output = execute(stale)
    source.refresh_from_db()
    holding.lift(quinn, source, "Excursion assessed: no impact.", expected_revision=source.revision)
    with pytest.raises(results.Rejected, match="changed after"):
        commit(stale, output)
    assert not any(v["on_hold"] for v in services.current_values_of([aliquot, working]).values())

    fresh = fire()
    commit(fresh, execute(fresh))
    values = services.current_values_of([aliquot, working, other_lot])
    assert not values[other_lot.pk]["on_hold"]
    for tube in (aliquot, working):
        mine = values[tube.pk]
        assert (mine["on_hold"], mine["held_as"]) == (True, None)
        # A trigger's run has no launcher's words to add.
        assert mine["hold_reason"] == why
        tube.refresh_from_db()
        assert Revision.objects.get(entity=tube, number=tube.revision).user_id == ada.pk
        # Held as no role, it's lifted as the vial's hold is: by QA.
        with pytest.raises(PermissionDenied):
            holding.lift(mia, tube, "Not needed", expected_revision=tube.revision)
        holding.lift(quinn, tube, "Excursion assessed: no impact.", expected_revision=tube.revision)
    assert {e.entity_id for e in fresh.effects.all()} >= {aliquot.pk, working.pk}

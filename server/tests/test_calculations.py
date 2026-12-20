"""Calculations (ADR 0310): actions that keep a record's values current by themselves, as it's
made and whenever what they read changes, run as whoever made the change, where they may.
An Admin may turn one off in a project, with a reason; a record whose calculation couldn't
run says so, and why."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from api_client import problem
from org_world import World
from test_api_entities import api_as, create, patch
from test_protein_actions import script
from test_runs import COMPUTE, protein
from test_triggers import weigh
from test_workers import keep_connection, worker, world

from iki_server.audit.models import AuditEvent, Via
from iki_server.entities import services as entity_services
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.runs import approvals, calculations, catalog, triggers
from iki_server.runs.models import ActionRun, Recalculation, RunBatch, TriggerFiring
from iki_spec.model import Keeps

pytestmark = pytest.mark.django_db

__all__ = ["keep_connection", "world"]  # fixtures, from test_workers

MEASURE = "acme/protein.measure_purity"
PROTEIN = "acme/protein.Protein"
SAMPLE = "acme/protein.Sample"
FLAG = "acme/protein.flag_samples_of_changed_proteins"
LABEL = "Compute properties"


def _keeping(monkeypatch: pytest.MonkeyPatch, **changes: dict[str, Any]) -> None:
    """The fixture plugin's actions, as if it declared each of ``changes``' as a
    calculation: by name, the action's fields to replace, ``keeps`` among them."""
    actions = catalog.actions

    def kept() -> dict[str, Any]:
        found = dict(actions())
        for name, fields in changes.items():
            found[name] = replace(found[name], **fields)
        return found

    monkeypatch.setattr(catalog, "actions", kept)


def _weighing(monkeypatch: pytest.MonkeyPatch, *reads: str, **more: dict[str, Any]) -> None:
    """Proteins' weights worked out from their sequence, and whatever else ``reads`` says."""
    _keeping(
        monkeypatch,
        **{COMPUTE: {"keeps": Keeps(input="protein", reads=("sequence", *reads))}},
        **more,
    )


def _measuring() -> dict[str, Any]:
    """A sample's purity worked out from its label and its protein's weight."""
    measure = catalog.actions()[MEASURE]
    sample = replace(measure.inputs["sample"], include=("protein",))
    return {
        MEASURE: {
            "inputs": {**measure.inputs, "sample": sample},
            "keeps": Keeps(input="sample", reads=("label", "protein.molecular_weight")),
        }
    }


def runs_of(record: dict[str, Any], action: str = COMPUTE) -> list[ActionRun]:
    """Calculations' runs working ``record`` out, oldest first."""
    return list(
        ActionRun.objects.filter(action=action, via=Via.CALCULATION, inputs__entity_id=record["id"])
        .select_related("requested_by", "follows")
        .order_by("created_at")
    )


def flag(record: dict[str, Any], action: str = COMPUTE) -> Recalculation:
    return Recalculation.objects.select_related("run").get(entity_id=record["id"], action=action)


def sample(world: World, of: dict[str, Any], label: str = "S-1") -> dict[str, Any]:
    made = create(api_as(world), world.project, {"label": label, "protein": of["id"]}, SAMPLE)
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


# --- When they run -----------------------------------------------------------------------------


def test_a_costly_calculation_waits_for_approval(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _weighing(monkeypatch)
    monkeypatch.setattr(approvals, "APPROVAL_TIERS", {"backend"})
    [run] = runs_of(protein(api_as(world), world.project))
    assert run.status == "awaiting_approval"
    assert run.approval is not None and run.approval.requested_by == world.users["editor"]


def test_a_new_record_is_worked_out_as_whoever_made_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _weighing(monkeypatch)
    kit = protein(api_as(world, "editor"), world.project, "kit")
    [run] = runs_of(kit)
    assert (run.requested_by, run.project, run.via) == (
        world.users["editor"],
        world.project,
        "calculation",
    )
    assert run.reason == f"Calculation “{LABEL}”: {kit['hrid']} was created."
    launched = AuditEvent.objects.get(action="run.launched", target_id=run.pk)
    assert (launched.actor, launched.via) == (world.users["editor"], Via.CALCULATION)
    # Until its run is done, the record says its values are being worked out.
    shown = api_as(world, "viewer").get(f"/entities/{kit['id']}").json()
    assert shown["needs_recalculation"] == [
        {
            "calculation": COMPUTE,
            "label": LABEL,
            "run": {"id": str(run.pk), "hrid": run.hrid, "status": "queued"},
            "why": "",
            "turned_off": None,
        }
    ]
    assert api_as(world, "viewer").get(f"/runs/{run.hrid}").json()["via"] == "calculation"
    # Its run works it out: the flag goes.
    weigh(worker(world))
    assert not Recalculation.objects.filter(entity_id=kit["id"]).exists()
    assert api_as(world).get(f"/entities/{kit['id']}").json()["values"]["molecular_weight"] == 1.5


def test_an_edit_of_what_it_reads_works_it_out_again_and_no_other_does(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _weighing(monkeypatch, "host")
    editor = api_as(world)
    kit = protein(editor, world.project, "kit")
    weigh(worker(world))
    unread = patch(editor, kit["id"], {"values": {"lims_id": "LIMS-7"}}, '"2"')
    assert unread.status_code == 200, unread.content
    assert len(runs_of(kit)) == 1
    read = patch(editor, kit["id"], {"values": {"host": "Homo sapiens"}}, '"3"')
    assert read.status_code == 200, read.content
    _, again = runs_of(kit)
    assert again.inputs.get().revision == 4
    assert again.reason == (f"Calculation “{LABEL}”: {kit['hrid']} revision 4 changed host.")
    # A write needs the record's ETag.
    problem(
        patch(editor, kit["id"], {"values": {"host": "E. coli"}}, None),
        428,
        "precondition_required",
    )


def test_calculated_protein_properties_are_read_from_each_saved_revision(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _weighing(monkeypatch, "host")
    schedule = Mock(wraps=calculations._launch)
    monkeypatch.setattr(calculations, "_launch", schedule)
    editor, viewer = api_as(world, "editor"), api_as(world, "viewer")
    protein_record = protein(editor, world.project, name="kit")
    ref = protein_record["id"]
    pod = worker(world)
    compute = Mock(wraps=script)

    def finish() -> float:
        leased = pod.lease()
        assert leased.status_code == 200, leased.content
        job = leased.json()
        process, result = compute(tmp_path, "proteins.py", job, "properties")
        assert process.returncode == 0 and result, process.stderr
        values = result["updates"]["protein"][0]["values"]
        weight = float(values["molecular_weight"])
        # The fixture type declares just this subset of the shipped script's output.
        result["updates"]["protein"][0]["values"] = {"molecular_weight": weight}
        report = pod.report(job, "complete", output=result)
        assert report.status_code == 200 and report.json()["run_status"] == "succeeded", (
            report.content
        )
        return weight

    def reads(path: str, expected: float, host: str | None) -> None:
        for _ in range(3):
            response = viewer.get(path)
            assert response.status_code == 200, response.content
            body = response.json()
            record = body.get("record", body)
            assert record["values"]["molecular_weight"] == expected
            assert record["values"].get("host") == host
            assert not record.get("needs_recalculation")

    def calls(budget: int) -> None:
        launched = len(runs_of(protein_record))
        assert (compute.call_count, schedule.call_count, launched) == (budget, budget, budget), (
            f"{COMPUTE}: budget {budget} worker calls, scheduling calls and launches; "
            f"measured {compute.call_count}, {schedule.call_count} and {launched}"
        )

    first = finish()
    saved = viewer.get(f"/entities/{ref}").json()
    at = saved["revision"]
    original_host = saved["values"].get("host")
    history = f"/entities/{ref}/revisions/{at}"
    page = f"/entities/{ref}/page"
    reads(page, first, original_host)
    reads(history, first, original_host)
    calls(1)

    edited_host = "Escherichia coli"
    changed = patch(editor, ref, {"values": {"host": edited_host}}, f'"{at}"')
    assert changed.status_code == 200, changed.content
    second = finish()
    reads(page, second, edited_host)
    reads(history, first, original_host)
    calls(2)


def test_a_change_to_what_it_reads_through_a_reference_works_out_the_records_referring(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sample's purity reads its protein's weight: a change of the weight, and only of
    what it reads, works out each sample of that protein in the project."""
    _weighing(monkeypatch, "host", **_measuring())
    editor = api_as(world)
    kit, other = (protein(editor, world.project, n) for n in ("kit", "src"))
    mine, unrelated = sample(world, kit, "S-1"), sample(world, other, "S-2")
    assert [len(runs_of(s, MEASURE)) for s in (mine, unrelated)] == [1, 1]
    entity = Entity.objects.get(pk=kit["id"])
    entity_services.update(
        world.users["editor"],
        entity,
        {"molecular_weight": 30123.4},
        expected_revision=entity.revision,
        by_run=True,
    )
    _, again = runs_of(mine, MEASURE)
    assert again.reason == (
        f"Calculation “Measure purity”: {kit['hrid']} revision 2 changed molecular_weight."
    )
    assert len(runs_of(unrelated, MEASURE)) == 1
    # Its host, which the protein's own calculation reads, isn't what samples read.
    changed = patch(editor, kit["id"], {"values": {"host": "Homo sapiens"}}, '"2"')
    assert changed.status_code == 200, changed.content
    assert len(runs_of(mine, MEASURE)) == 2


def test_a_calculations_results_work_out_what_reads_them_and_fire_no_trigger(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calculations chain, as the same person: a protein's weight, worked out as it's
    made, works out its samples. An automation trigger on the protein's weight doesn't
    fire on a calculation's results, only on a person's change."""
    _weighing(monkeypatch, **_measuring())
    installed = triggers.triggers
    flag = installed()[FLAG]
    watching = replace(flag, when=replace(flag.when, fields=("molecular_weight", "host")))
    monkeypatch.setattr(triggers, "triggers", lambda: {**installed(), FLAG: watching})
    turned_on = api_as(world, "admin").post(
        f"/projects/{world.project.pk}/triggers/{FLAG}/enable", {}
    )
    assert turned_on.status_code == 200, turned_on.content
    editor = api_as(world)
    kit = protein(editor, world.project, "kit")
    mine = sample(world, kit)
    pod = worker(world)
    weigh(pod)
    [weighed] = runs_of(kit)
    _, worked_out = runs_of(mine, MEASURE)
    assert (worked_out.requested_by, worked_out.follows) == (world.users["editor"], weighed)
    assert worked_out.reason.endswith(f"{kit['hrid']} revision 2 changed molecular_weight.")
    shown = api_as(world, "viewer").get(f"/runs/{worked_out.hrid}").json()
    assert shown["follows"] == {"id": str(weighed.pk), "hrid": weighed.hrid, "action": COMPUTE}
    assert TriggerFiring.objects.count() == 0
    # A person's change fires it.
    edited = patch(editor, kit["id"], {"values": {"host": "Homo sapiens"}}, '"2"')
    assert edited.status_code == 200, edited.content
    assert TriggerFiring.objects.filter(trigger__trigger=FLAG).count() == 1


def test_a_calculation_of_registry_facts_runs_once_as_the_identity_is_registered(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All it writes is the entry's: another project's record of the same protein reads
    what the registration worked out."""
    _keeping(
        monkeypatch,
        **{
            COMPUTE: {
                "keeps": Keeps(input="protein", reads=("sequence",)),
                "updates": tuple(
                    replace(u, fields=("residues",)) for u in catalog.actions()[COMPUTE].updates
                ),
            }
        },
    )
    rival = Project.objects.create(team=world.team, name="Rival Screens")
    ProjectMembership.objects.create(
        project=rival, user=world.users["outsider"], role=ProjectRole.ADMIN
    )
    registered = protein(api_as(world), world.project, "kit")
    [run] = runs_of(registered)
    assert run.reason == f"Calculation “{LABEL}”: {registered['hrid']} was registered."
    again = protein(api_as(world, "outsider"), rival, "kit")
    assert again["entry"]["id"] == registered["entry"]["id"]
    assert runs_of(again) == []
    assert not Recalculation.objects.filter(entity_id=again["id"]).exists()


def test_an_edit_of_what_a_recheck_reads_clears_its_result_in_the_same_revision(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.entities.models import Revision

    actions = catalog.actions()
    noted = tuple(replace(u, fields=(*u.fields, "summary")) for u in actions[COMPUTE].updates)
    _keeping(
        monkeypatch,
        **{
            COMPUTE: {
                "keeps": Keeps(input="protein", reads=("sequence", "host"), recheck="summary"),
                "updates": noted,
            }
        },
    )
    editor = api_as(world)
    kit = protein(editor, world.project, "kit")
    entity = Entity.objects.get(pk=kit["id"])
    entity_services.update(
        world.users["editor"],
        entity,
        {"molecular_weight": 30123.4, "summary": "Weighed"},
        expected_revision=entity.revision,
        by_run=True,
    )
    changed = patch(editor, kit["id"], {"values": {"host": "Homo sapiens"}}, '"2"')
    assert changed.status_code == 200, changed.content
    values = changed.json()["values"]
    assert (values["molecular_weight"], values["summary"]) == (None, "Needs re-verification")
    latest = Revision.objects.filter(entity_id=kit["id"]).latest("number")
    assert latest.number == changed.json()["revision"] == 3
    assert latest.changed_fields == ["host", "molecular_weight", "summary"]
    assert runs_of(kit)[-1].inputs.get().revision == 3


# --- Whose credential, and where it's off -----------------------------------------------------


def test_a_change_by_someone_who_cant_run_it_flags_the_record(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It runs within the credential the change was made with: a token that may write
    records, and not run actions, leaves the record flagged, saying why."""
    _weighing(monkeypatch)
    editor = world.users["editor"]
    permissions.limit_to(editor, permissions.TokenLimits(scopes=frozenset({"read", "write"})))
    try:
        made = entity_services.create(editor, PROTEIN, world.project, {"sequence": "MKVKIT"}).entity
    finally:
        permissions.limit_to(editor, None)
    assert not ActionRun.objects.filter(action=COMPUTE).exists()
    found = flag({"id": made.pk})
    assert found.run is None
    assert found.why == (
        f"{editor.name} can't run {LABEL} in its project, so it waits for someone who can."
    )
    shown = api_as(world, "viewer").get(f"/entities/{made.pk}").json()["needs_recalculation"]
    assert [(f["calculation"], f["run"], f["why"]) for f in shown] == [(COMPUTE, None, found.why)]


def calculations_of(world: World, who: str = "viewer") -> dict[str, dict[str, Any]]:
    found = api_as(world, who).get(f"/projects/{world.project.pk}/calculations")
    assert found.status_code == 200, found.content
    # A page, by name: the fixture plugins have fewer than a page's worth.
    assert found.json()["next_cursor"] is None
    return {c["name"]: c for c in found.json()["items"]}


def test_turning_a_calculation_back_on_batches_the_records_that_waited(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _weighing(monkeypatch)
    listed = calculations_of(world)[COMPUTE]
    assert (listed["enabled"], listed["revision"], listed["reason"]) == (True, None, "")
    assert (listed["type"], listed["input"], listed["reads"], listed["writes"]) == (
        PROTEIN,
        "protein",
        ["sequence"],
        ["molecular_weight"],
    )
    assert listed["can"] == {"disable": False, "enable": False}
    assert calculations_of(world, "admin")[COMPUTE]["can"] == {"disable": True, "enable": False}
    url = f"/projects/{world.project.pk}/calculations/{COMPUTE}"
    admin = api_as(world, "admin")
    reason = {"reason": "Weights come from the LIMS during the migration"}
    problem(
        api_as(world, "editor").post(f"{url}/disable", reason, headers={"If-None-Match": "*"}),
        403,
        "forbidden",
    )
    problem(admin.post(f"{url}/disable", reason), 428, "precondition_required")
    problem(
        admin.post(f"{url}/disable", {"reason": ""}, headers={"If-None-Match": "*"}),
        422,
        "validation_failed",
    )
    # A reason of nothing but spaces isn't one.
    problem(
        admin.post(f"{url}/disable", {"reason": "   "}, headers={"If-None-Match": "*"}),
        409,
        "refused",
    )
    off = admin.post(f"{url}/disable", reason, headers={"If-None-Match": "*"})
    assert off.status_code == 200, off.content
    assert off["ETag"] == '"1"'
    body = off.json()
    assert (body["enabled"], body["reason"], body["changed_by"]["id"]) == (
        False,
        reason["reason"],
        str(world.users["admin"].pk),
    )
    event = AuditEvent.objects.get(action="calculation.disabled")
    assert (event.actor, event.project, event.data["reason"]) == (
        world.users["admin"],
        world.project,
        reason["reason"],
    )
    # Off, a new record is flagged with the Admin's reason, and nothing runs.
    kit = protein(api_as(world), world.project, "kit")
    assert runs_of(kit) == []
    assert flag(kit).why == f"It's turned off in {world.project.name}: {reason['reason']}"
    # The record says it's off there now, so a page can say so and offer to run it.
    [shown] = api_as(world, "viewer").get(f"/entities/{kit['id']}").json()["needs_recalculation"]
    assert (shown["run"], shown["turned_off"]) == (None, reason["reason"])
    cal = protein(api_as(world), world.project, "cal")
    assert runs_of(cal) == []
    assert calculations_of(world)[COMPUTE]["flagged"] == 2
    # Turned on again, from the setting as it is.
    problem(admin.post(f"{url}/enable", headers={"If-Match": '"7"'}), 412, "stale")
    on = admin.post(f"{url}/enable", headers={"If-Match": off["ETag"]})
    assert on.status_code == 200, on.content
    assert (on.json()["enabled"], on.json()["reason"], on["ETag"]) == (True, "", '"2"')
    assert AuditEvent.objects.get(action="calculation.enabled").actor == world.users["admin"]
    batch = RunBatch.objects.get(action=COMPUTE, project=world.project)
    assert (batch.size, batch.via, batch.requested_by) == (2, Via.CALCULATION, world.users["admin"])
    for record in (kit, cal):
        [run] = runs_of(record)
        waiting = flag(record)
        assert (run.batch_id, waiting.run_id, waiting.why) == (batch.pk, run.pk, "")
        assert not waiting.blocked_by_setting
    # It's no longer off there: the page shows the queued run, not the old reason.
    [shown] = api_as(world, "viewer").get(f"/entities/{kit['id']}").json()["needs_recalculation"]
    assert shown["turned_off"] is None
    again = admin.post(f"{url}/enable", headers={"If-Match": on["ETag"]})
    assert again.status_code == 200
    assert RunBatch.objects.count() == 1
    problem(
        admin.get(f"/projects/{world.project.pk}/calculations/acme/protein.nothing"),
        404,
        "not_found",
    )


def test_calculation_spends_under_the_writers_grant(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preauthorisation_fixtures import budget, on_container
    from test_oauth import bearer, signed_in_token

    _weighing(monkeypatch)
    on_container(monkeypatch, COMPUTE)
    _, tokens = signed_in_token(world, "runner", scope="read write run")
    budget(api_as(world, "runner"), "grant", kinds=("container",))
    for sequence, expected in (("MKVAAA", "queued"), ("MKVCCC", "awaiting_approval")):
        made = bearer(
            tokens["access_token"],
            "POST",
            "/entities",
            {"type": PROTEIN, "project": str(world.project.pk), "values": {"sequence": sequence}},
        )
        assert made.status_code == 201, made.content
        [run] = runs_of(made.json())
        assert run.status == expected
